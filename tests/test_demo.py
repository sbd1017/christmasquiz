"""The public demo: each visitor's quiz is their own, and only the quiz itself can be reached."""

import json
import re
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from quiz import content, db, demo as demo_module
from quiz.config import Settings
from quiz.demo import QUIZ, create_demo

ORIGIN = "http://testserver"
BASE = "/quiz-demo"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(demo_module, "ANSWER_GAP", 0.01)
    settings = Settings(data_dir=tmp_path, base_path=BASE, public_origin=ORIGIN, secret_key="x" * 40,
                        host_password_hash="", scorer_password_hash="", display_code_hash="", cookie_secure=False,
                        trusted_proxies=("testclient",), backup_keep=3)
    app = create_demo(settings)
    with TestClient(app, base_url=ORIGIN) as c:
        c.demo = app.demo
        yield c


class Visitor:
    def __init__(self, client, ip="10.0.0.1"):
        res = client.post(f"{BASE}/api/start", json={}, headers={"Origin": ORIGIN, "X-Real-IP": ip})
        assert res.status_code == 200, res.text
        self.client, self.id, self.team = client, res.json()["id"], res.json()["team"]
        self.root = f"{BASE}/s/{self.id}"
        self.csrf = {page: re.search(r'csrf-token" content="([^"]+)"', client.get(self.root + path).text).group(1)
                     for page, path in (("host", "/host"), ("team", f"/team/{self.team}"))}

    def get(self, path):
        return self.client.get(self.root + path)

    def post(self, path, body=None, page="host"):
        return self.client.post(self.root + path, json=body or {}, headers={"Origin": ORIGIN, "X-CSRF-Token": self.csrf[page]})

    def state(self):
        return self.get("/api/host/state").json()

    def next(self):
        s = self.state()["slides"]
        res = self.post("/api/host/slides/next", {"slide": s["id"], "confirm": True})
        assert res.status_code == 200, res.text
        return s["next"]["action"]

    def upto(self, action):
        while self.state()["slides"]["next"]["action"] != action:
            self.next()


def test_the_demo_quiz_is_a_valid_quiz_with_an_answer_for_every_field():
    data = json.loads((QUIZ / "quiz.json").read_text())
    files, others = data.pop("files"), data.pop("other_teams")
    cfg = content.QuizConfig.model_validate(data)
    assert len(cfg.teams) == len(others) + 1
    for rnd in cfg.rounds:
        fields = sum(len(q.components) for q in rnd.questions)
        assert all(len(answers[rnd.title]) == fields for answers in others.values())
        assert all((QUIZ / name).is_file() for name in files.get(rnd.title, []))


def test_a_whole_quiz_from_start_to_final_reveal(client):
    v = Visitor(client)
    assert v.state()["slides"]["next"]["label"] == "Start: Christmas Film Posters"
    actions, right = [], iter(["The Polar Express", "gremlins", "Nightmare before Christmas", "jingle bells",
                               "We wish you a merry christmas", "FACT", "FICTION", "FACT"])
    for _ in range(80):
        step = v.state()["slides"]["next"]
        if step is None:
            break
        if step["blocked"]:
            rid = v.state()["slides"]["to_check_round"]
            for item in v.get(f"/api/scorer/rounds/{rid}").json()["to_check"]:
                assert v.post(f"/api/scorer/rounds/{rid}/check", {"component_id": item["component_id"],
                                                                  "value": item["value"], "points": 0}).status_code == 200
        if step["action"] == "lock":
            rnd = next(r for r in v.get("/api/team/state").json()["rounds"] if r["editable"])
            for q in rnd["questions"]:
                for c in q["components"]:
                    assert v.post("/api/team/answers", {"component_id": c["id"], "value": next(right)}, "team").status_code == 200
        actions.append(v.next())
    state = v.state()
    assert state["display_final"] and state["leaderboard"][0]["name"] == "The Mince Spies"
    assert state["leaderboard"][0]["total"] == 8 and actions.count("publish") == 3
    # The other teams had finished every round by the time it was locked.
    assert all(t["answered"] == r["fields"] for r in state["rounds"][:3] for t in r["teams"])


def test_one_visitor_never_moves_another(client):
    a, b = Visitor(client), Visitor(client, "10.0.0.2")
    a.next()
    a.next()
    assert a.state()["rounds"][0]["state"] == "OPEN"
    assert b.state()["rounds"][0]["state"] == "WAITING" and b.state()["slides"]["next"]["action"] == "round"


@pytest.mark.parametrize("path", ["/admin", "/scorer", "/join/x", "/api/admin/export.json", "/api/admin/content", "/health",
                                  "/api/host/backup.sqlite3", "/api/host/answers.csv", "/api/host/scores.csv", "/static/js/host.js", "/"])
def test_pages_that_are_switched_off(client, path):
    assert Visitor(client).get(path).status_code == 403


@pytest.mark.parametrize("path", ["/api/host/reset", "/api/host/backups", "/api/host/event", "/api/admin/settings", "/api/admin/import",
                                  "/api/admin/media/1/image", "/api/login/host", "/api/logout/host", "/api/host/rounds/1/open"])
def test_actions_that_are_switched_off(client, path):
    assert Visitor(client).post(path, {"confirm": "RESET"}).status_code == 403


def test_guessing_and_other_sites_get_nothing(client):
    v = Visitor(client)
    assert client.get(f"{BASE}/s/{'0' * 32}/host").status_code == 410
    assert client.post(v.root + "/api/host/slides/next", json={}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert client.post(f"{BASE}/api/start", json={}, headers={"Origin": "https://elsewhere.example"}).status_code == 403
    assert client.post(v.root + "/api/team/answers", content="x" * 9000, headers={"Origin": ORIGIN}).status_code == 413
    res = v.get("/host")
    assert "set-cookie" not in res.headers and res.headers["x-frame-options"] == "SAMEORIGIN"
    assert "frame-ancestors 'self'" in res.headers["content-security-policy"]


def test_cookies_from_a_real_quiz_are_ignored(client):
    v = Visitor(client)
    res = client.get(v.root + "/api/host/state", headers={"Cookie": "quiz_host=somebody-elses"})
    assert res.status_code == 200


def test_ended_quizzes_are_deleted_and_close_their_connections(client):
    v = Visitor(client)
    visit = client.demo.visits[v.id]
    with client.websocket_connect(f"{v.root}/api/live/ws?role=host", headers={"Origin": ORIGIN}) as ws:
        ws.receive_json()
        visit.used -= demo_module.IDLE + 1
        client.portal.call(client.demo.tidy)
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert not visit.folder.exists() and (client.demo.seed / "media").is_dir()
    assert any((client.demo.seed / "media").iterdir())
    assert client.get(f"{BASE}/api/alive/{v.id}").json() == {"alive": False}
    assert v.get("/api/host/state").status_code == 410


def test_limits(client, monkeypatch):
    monkeypatch.setattr(demo_module, "MAX_VISITS", 3)
    monkeypatch.setattr(demo_module, "MAX_PER_ADDRESS", 2)
    first = Visitor(client)
    Visitor(client)
    third = Visitor(client)                                 # the address's least recently used makes way
    assert first.id not in client.demo.visits and third.id in client.demo.visits
    Visitor(client, "10.0.0.2")
    busy = client.post(f"{BASE}/api/start", json={}, headers={"Origin": ORIGIN, "X-Real-IP": "10.0.0.3"})
    assert busy.status_code == 503 and "busy" in busy.json()["error"]
    client.demo.visits[third.id].used -= demo_module.SPARE_IDLE + 1
    Visitor(client, "10.0.0.3")
    assert third.id not in client.demo.visits and len(client.demo.visits) == 3


def test_a_restart_starts_clean(client, tmp_path):
    Visitor(client)
    again = create_demo(replace(client.demo.settings))
    assert again.demo.visits == {} and list((tmp_path / "visits").iterdir()) == []
    conn = db.connect(again.demo.seed / "quiz.sqlite3")
    assert conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0] == 0
    conn.close()


def test_the_real_quiz_pages_still_cannot_be_framed(quiz):
    res = quiz.browser().get("/quiz")
    assert res.headers["x-frame-options"] == "DENY" and "frame-ancestors 'none'" in res.headers["content-security-policy"]
