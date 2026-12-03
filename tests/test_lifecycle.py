"""Round states, locking, emergency reopening and restarts."""

from fastapi.testclient import TestClient

from quiz import db
from quiz.app import create_app

FILMS = "Christmas Film Posters"
MUSIC = "Christmas Music"


def test_round_moves_through_every_state(quiz):
    host = quiz.role("host")
    rid = quiz.round_id(FILMS)
    states = []
    for action in ("open", "lock", "score", "publish", "finish"):
        r = quiz.post(host, f"/quiz/api/host/rounds/{rid}/{action}",
                      {"confirm": True, "allow_unmarked": True})
        assert r.status_code == 200, r.text
        states.append(quiz.conn().execute("SELECT state FROM rounds WHERE id = ?", (rid,)).fetchone()[0])
    assert states == ["OPEN", "LOCKED", "SCORING", "PUBLISHED", "FINISHED"]


def test_invalid_transitions_are_refused(quiz):
    host = quiz.role("host")
    rid = quiz.round_id(FILMS)
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/lock", {"confirm": True}).status_code == 409
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True}).status_code == 409
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/open").status_code == 409
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/finish", {"confirm": True}).status_code == 409


def test_lock_publish_and_finish_need_confirmation(quiz):
    host = quiz.role("host")
    rid = quiz.round_id(FILMS)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    r = quiz.post(host, f"/quiz/api/host/rounds/{rid}/lock")
    assert r.status_code == 400
    assert quiz.conn().execute("SELECT state FROM rounds WHERE id = ?", (rid,)).fetchone()[0] == "OPEN"


def test_only_one_ordinary_round_open_at_a_time(quiz):
    host = quiz.role("host")
    assert quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(FILMS)}/open").status_code == 200
    r = quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id(MUSIC)}/open")
    assert r.status_code == 409
    assert "Lock" in r.json()["error"]
    # The tie-breaker doesn't count towards the total, so it may run alongside.
    assert quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id('Tie-breaker')}/open").status_code == 200


def test_waiting_round_rejects_answers(quiz):
    team = quiz.team()
    cid = quiz.components(FILMS)[0]["id"]
    r = quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "x"})
    assert r.status_code == 409
    state = team.get("/quiz/api/team/state").json()
    assert state["rounds"] == []   # nothing about an unopened round reaches the team


def test_locking_blocks_updates_and_writes_a_backup(quiz):
    host, team = quiz.role("host"), quiz.team()
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    assert quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "Elf"}).status_code == 200
    r = quiz.post(host, f"/quiz/api/host/rounds/{rid}/lock", {"confirm": True})
    assert r.status_code == 200
    assert (quiz.settings.backup_dir / r.json()["backup"]).exists()
    r = quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "Changed"})
    assert r.status_code == 409
    state = team.get("/quiz/api/team/state").json()
    round_ = state["rounds"][0]
    assert round_["editable"] is False and round_["label"] == "Answers locked"
    assert round_["answers"][str(cid)]["value"] == "Elf"   # still visible, read-only


def test_disabled_event_rejects_answers_and_sign_in(quiz):
    host, team = quiz.role("host"), quiz.team()
    rid = quiz.round_id(FILMS)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    quiz.post(host, "/quiz/api/host/event", {"enabled": False})
    cid = quiz.components(FILMS)[0]["id"]
    assert quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "x"}).status_code == 403
    other = quiz.browser()
    r = other.post("/quiz/api/team/login", json={"slug": "sample-team-b", "pin": "2222"},
                   headers={"origin": "http://testserver"})
    assert r.status_code == 403
    assert "not currently open" in other.get("/quiz").text


def test_emergency_reopen_affects_one_team_only(quiz):
    host, a, b = quiz.role("host"), quiz.team("sample-team-a"), quiz.team("sample-team-b")
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/lock", {"confirm": True})
    a_id = quiz.team_id("sample-team-a")
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{a_id}/reopen").status_code == 400   # unconfirmed
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{a_id}/reopen", {"confirm": True}).status_code == 200
    assert quiz.post(a, "/quiz/api/team/answers", {"component_id": cid, "value": "Late"}).status_code == 200
    assert quiz.post(b, "/quiz/api/team/answers", {"component_id": cid, "value": "Late"}).status_code == 409
    # Recorded in the audit log and shown on the dashboard.
    audit = quiz.conn().execute("SELECT * FROM audit WHERE action LIKE 'reopen%'").fetchone()
    assert audit["team_id"] == a_id and audit["round_id"] == rid and audit["actor"] == "host"
    state = host.get("/quiz/api/host/state").json()
    row = next(t for r in state["rounds"] if r["id"] == rid for t in r["teams"] if t["team_id"] == a_id)
    assert row["reopened"] is True
    # Publishing waits until the team is locked again.
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish",
                     {"confirm": True, "allow_unmarked": True}).status_code == 409
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{a_id}/relock").status_code == 200
    assert quiz.post(a, "/quiz/api/team/answers", {"component_id": cid, "value": "Later"}).status_code == 409


def test_reopen_after_publishing_needs_override_and_never_after_finish(quiz):
    host = quiz.role("host")
    rid = quiz.round_id(FILMS)
    a_id = quiz.team_id("sample-team-a")
    for action in ("open", "lock", "publish"):
        quiz.post(host, f"/quiz/api/host/rounds/{rid}/{action}", {"confirm": True, "allow_unmarked": True})
    path = f"/quiz/api/host/rounds/{rid}/teams/{a_id}/reopen"
    r = quiz.post(host, path, {"confirm": True})
    assert r.status_code == 409 and "override" in r.json()["error"]
    assert quiz.post(host, path, {"confirm": True, "override": "OVERRIDE"}).status_code == 200
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{a_id}/relock")
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/finish", {"confirm": True})
    assert quiz.post(host, path, {"confirm": True, "override": "OVERRIDE"}).status_code == 409


def test_state_survives_a_restart(quiz):
    host, team = quiz.role("host"), quiz.team()
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "Home Alone"})
    # A new app on the same data directory stands in for a service restart. Sessions are in the database,
    # so the same browser carries on.
    with TestClient(create_app(quiz.settings), base_url="http://testserver") as restarted:
        restarted.cookies = team.cookies
        state = restarted.get("/quiz/api/team/state").json()
    assert state["rounds"][0]["state"] == "OPEN"
    assert state["rounds"][0]["answers"][str(cid)]["value"] == "Home Alone"


def test_reset_clears_results_and_keeps_content(quiz):
    host, team = quiz.role("host"), quiz.team()
    rid = quiz.round_id(FILMS)
    cid = quiz.components(FILMS)[0]["id"]
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "x"})
    assert quiz.post(host, "/quiz/api/host/reset", {"confirm": "yes"}).status_code == 400
    r = quiz.post(host, "/quiz/api/host/reset", {"confirm": "RESET"})
    assert r.status_code == 200
    conn = quiz.conn()
    assert conn.execute("SELECT COUNT(*) FROM answers").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM rounds WHERE state != 'WAITING'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM questions").fetchone()[0] == 28
    assert db.list_backups(quiz.settings.backup_dir)
