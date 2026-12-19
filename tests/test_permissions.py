"""Roles, team isolation, CSRF and what each role can see."""

import json
from pathlib import Path

import pytest

from conftest import ORIGIN

FILMS = "Christmas Film Posters"
STATIC = Path(__file__).resolve().parent.parent / "quiz" / "static"

HOST_ACTIONS = [
    ("/quiz/api/host/event", {"enabled": True}),
    ("/quiz/api/host/display", {"final": True}),
    ("/quiz/api/host/rounds/1/open", {}),
    ("/quiz/api/host/rounds/1/lock", {"confirm": True}),
    ("/quiz/api/host/rounds/1/publish", {"confirm": True, "allow_unmarked": True}),
    ("/quiz/api/host/rounds/1/teams/1/reopen", {"confirm": True}),
    ("/quiz/api/host/reset", {"confirm": "RESET"}),
    ("/quiz/api/host/backups", {}),
    ("/quiz/api/admin/settings", {"title": "x", "show_question_text": True, "closed_text": "x",
                                  "team_waiting_text": "x", "display_waiting_text": "x"}),
    ("/quiz/api/admin/teams", {"name": "Intruders"}),
    ("/quiz/api/admin/teams/1/pin", {"pin": "9999"}),
    ("/quiz/api/admin/rounds", {"title": "Extra"}),
    ("/quiz/api/admin/import", {"config": {}}),
    ("/quiz/api/host/slides/show", {"round_id": 1, "part": "questions"}),
    ("/quiz/api/host/slides/next", {"slide": ""}),
    ("/quiz/api/admin/media/1/image/remove", {}),
    ("/quiz/api/admin/teams/1/link", {}),
]
HOST_READS = ["/quiz/api/host/state", "/quiz/api/host/answers.csv", "/quiz/api/host/scores.csv",
              "/quiz/api/host/backup.sqlite3", "/quiz/api/admin/content", "/quiz/api/admin/export.json"]


@pytest.mark.parametrize("role", ["scorer", "display", "team"])
def test_only_the_host_can_run_the_quiz(quiz, role):
    client = quiz.team() if role == "team" else quiz.role(role)
    for path, body in HOST_ACTIONS:
        r = quiz.post(client, path, body)
        assert r.status_code == 401, (path, r.status_code)
    for path in HOST_READS:
        assert client.get(path).status_code == 401, path
    assert quiz.conn().execute("SELECT COUNT(*) FROM rounds WHERE state != 'WAITING'").fetchone()[0] == 0


@pytest.mark.parametrize("role", ["display", "team"])
def test_only_scorer_and_host_can_mark(quiz, role):
    client = quiz.team() if role == "team" else quiz.role(role)
    assert client.get("/quiz/api/scorer/state").status_code == 401
    assert client.get("/quiz/api/scorer/rounds/1").status_code == 401
    r = quiz.post(client, "/quiz/api/scorer/marks", {"team_id": 1, "component_id": 1, "points": 1})
    assert r.status_code == 401


def test_host_can_also_mark(quiz):
    host = quiz.role("host")
    assert host.get("/quiz/api/scorer/state").status_code == 200


def test_signed_out_visitors_get_nothing(quiz):
    anon = quiz.browser()
    for path in HOST_READS + ["/quiz/api/team/state", "/quiz/api/scorer/state", "/quiz/api/display/state"]:
        assert anon.get(path).status_code == 401, path
    assert anon.get("/quiz/api/live/poll?role=host").status_code == 401
    # Role pages show a sign-in form, not the dashboard.
    assert 'data-role="host"' in anon.get("/quiz/host").text and "host-app" not in anon.get("/quiz/host").text


def test_team_cannot_reach_another_teams_answers(quiz):
    host = quiz.role("host")
    a, b = quiz.team("sample-team-a"), quiz.team("sample-team-b")
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    quiz.post(a, "/quiz/api/team/answers", {"component_id": cid, "value": "Secret answer"})
    # B's state never contains A's answer, whatever B asks for.
    assert "Secret answer" not in b.get("/quiz/api/team/state").text
    assert "Secret answer" not in b.get("/quiz/api/team/state?team_id=1&team=sample-team-a").text
    # A team id smuggled into the body is ignored: the write lands on B's own sheet.
    quiz.post(b, "/quiz/api/team/answers", {"component_id": cid, "value": "B's answer", "team_id": quiz.team_id("sample-team-a")})
    assert a.get("/quiz/api/team/state").json()["rounds"][0]["answers"][str(cid)]["value"] == "Secret answer"
    # B's session doesn't open A's page: it gets the PIN form.
    page = b.get("/quiz/team/sample-team-a").text
    assert "Enter team PIN" in page and "team-app" not in page
    # B can't listen to A's live channel either.
    assert quiz.post(a, "/quiz/api/team/answers", {"component_id": cid, "value": "Another"}).status_code == 200
    r = b.get("/quiz/api/live/poll?role=team&boot=x&after=0")
    assert "Another" not in r.text


def test_wrong_pin_and_rate_limit(quiz):
    client = quiz.browser()
    for _ in range(8):
        r = client.post("/quiz/api/team/login", json={"slug": "sample-team-a", "pin": "0000"}, headers={"origin": ORIGIN})
        assert r.status_code == 401
    r = client.post("/quiz/api/team/login", json={"slug": "sample-team-a", "pin": "1111"}, headers={"origin": ORIGIN})
    assert r.status_code == 429
    # Other teams from the same address (a shared office connection) can still sign in.
    r = client.post("/quiz/api/team/login", json={"slug": "sample-team-b", "pin": "2222"}, headers={"origin": ORIGIN})
    assert r.status_code == 200


def test_writes_need_csrf_token_and_our_origin(quiz):
    host = quiz.role("host")
    r = host.post("/quiz/api/host/event", json={"enabled": False}, headers={"origin": ORIGIN})
    assert r.status_code == 403
    r = host.post("/quiz/api/host/event", json={"enabled": False},
                  headers={"origin": "https://evil.example", "x-csrf-token": host.csrf})
    assert r.status_code == 403
    r = quiz.browser().post("/quiz/api/login/host", json={"password": "482913"},
                            headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_session_cookies_are_http_only_and_scoped(quiz):
    client = quiz.browser()
    r = client.post("/quiz/api/login/host", json={"password": "482913"}, headers={"origin": ORIGIN})
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Path=/quiz" in cookie and "SameSite=lax" in cookie
    # The cookie is a random token; the database only has its HMAC.
    token = cookie.split(";")[0].split("=", 1)[1]
    assert quiz.conn().execute("SELECT COUNT(*) FROM sessions WHERE token_hash = ?", (token,)).fetchone()[0] == 0


def test_changing_a_pin_signs_out_that_teams_devices(quiz):
    host, team = quiz.role("host"), quiz.team("sample-team-a")
    assert team.get("/quiz/api/team/state").status_code == 200
    r = quiz.post(host, f"/quiz/api/admin/teams/{quiz.team_id('sample-team-a')}/pin", {})
    assert r.status_code == 200 and len(r.json()["pin"]) == 6
    assert team.get("/quiz/api/team/state").status_code == 401


def test_team_never_receives_correct_answers(quiz):
    host, team = quiz.role("host"), quiz.team()
    for title in (FILMS, "Fact or Fiction", "Tie-breaker"):
        quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(title)}/open")
        if title != "Tie-breaker":
            quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(title)}/lock", {"confirm": True})
    text = team.get("/quiz/api/team/state").text
    for secret in ("Sample film", "Sample film no.", "1234", "SAMPLE poster", "accepted", '"answer"'):
        assert secret not in text, secret
    data = json.loads(text)
    assert all(q["prompt"] is None for r in data["rounds"] for q in r["questions"])


def test_question_text_setting_shows_prompts_but_never_answers(quiz):
    host, team = quiz.role("host"), quiz.team()
    quiz.post(host, "/quiz/api/admin/settings", {"title": "Quiz", "show_question_text": True, "closed_text": "Closed",
                                                 "team_waiting_text": "Wait", "display_waiting_text": "Soon"})
    quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(FILMS)}/open")
    text = team.get("/quiz/api/team/state").text
    assert "SAMPLE poster 1" in text and "Sample film" not in text


def test_display_sees_only_public_information(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    rid = quiz.round_id(FILMS)
    team = quiz.team()
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    quiz.post(team, "/quiz/api/team/answers", {"component_id": quiz.components(FILMS)[0]["id"], "value": "Private"})
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/lock", {"confirm": True})
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True, "allow_unmarked": True})
    text = display.get("/quiz/api/display/state").text
    for secret in ("Private", "Sample film", "pin", "csrf", "audit", "team_id", "slug"):
        assert secret not in text, secret
    assert display.get("/quiz/api/team/state").status_code == 401


def test_static_files_hold_no_quiz_content():
    files = [p for p in STATIC.rglob("*") if p.is_file()]
    assert all(p.suffix in (".js", ".css", ".png") for p in files), "check new kinds of static file here"
    text = "".join(p.read_text() for p in files if p.suffix != ".png")
    for secret in ("Sample film", "Sample song", "1234", "SAMPLE"):
        assert secret not in text


def test_security_headers_and_no_caching(quiz):
    r = quiz.browser().get("/quiz")
    assert "script-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["cache-control"] == "no-store"
    css = quiz.browser().get("/quiz/static/css/quiz.css?v=1")
    assert "immutable" in css.headers["cache-control"]


def test_health_endpoint_says_little(quiz):
    r = quiz.browser().get("/quiz/health")
    assert r.status_code == 200 and r.json() == {"status": "ok"}
