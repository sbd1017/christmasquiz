"""Questions, pictures, clips and answers on the display."""

import pytest

from conftest import ORIGIN
from quiz.media import sniff
from test_scoring import FILMS, run_round

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
MP3 = b"ID3\x04" + b"\0" * 400


def send(quiz, client, qid, kind, data, name="file"):
    return client.post(f"/quiz/api/admin/media/{qid}/{kind}", content=data, headers={
        "origin": ORIGIN, "x-csrf-token": client.csrf, "content-type": "application/octet-stream", "x-file-name": name})


def shown(client):
    return client.get("/quiz/api/display/state").json()


def slides(host):
    return host.get("/quiz/api/host/state").json()["slides"]


def show(quiz, host, rid, part="questions"):
    return quiz.post(host, "/quiz/api/host/slides/show", {"round_id": rid, "part": part})


def move(quiz, host, action="next", slide=None, **body):
    return quiz.post(host, f"/quiz/api/host/slides/{action}",
                     {"slide": slides(host)["id"] if slide is None else slide, **body})


def question_ids(quiz, title=FILMS):
    return [r["id"] for r in quiz.conn().execute(
        "SELECT q.id FROM questions q JOIN rounds r ON r.id = q.round_id WHERE r.title = ? ORDER BY q.position", (title,))]


def test_host_steps_through_questions_then_answers_once_locked(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    rid, count = quiz.round_id(FILMS), len(question_ids(quiz))
    assert shown(display)["mode"] == "waiting"
    assert show(quiz, host, rid).status_code == 200
    first = shown(display)
    assert first["mode"] == "slide" and first["slide"]["kind"] == "round" and first["slide"]["questions"] == count
    assert show(quiz, host, rid, "answers").status_code == 409
    kinds = []
    while slides(host)["next"]["action"] != "lock":
        assert move(quiz, host).status_code == 200
        s = shown(display)["slide"]
        assert "answers" not in s and s["open"]                      # Next opened the round with question 1
        kinds.append(s["kind"])
    assert kinds == ["question"] * count + ["recap"]
    move(quiz, host, "back")
    assert shown(display)["slide"]["number"] == count
    move(quiz, host)

    # Nobody may still be answering when the answers go up.
    assert show(quiz, host, rid, "answers").status_code == 409
    assert move(quiz, host).status_code == 400                       # locking has to be confirmed
    assert move(quiz, host, confirm=True).json()["action"] == "lock"
    s = shown(display)["slide"]
    assert s["kind"] == "answers" and "answers" not in s
    move(quiz, host)
    s = shown(display)["slide"]
    assert s["kind"] == "answer" and s["answers"][0]["answer"] == quiz.components(FILMS)[0]["answer"]


def test_reopening_a_team_takes_the_answers_down(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    rid, _ = run_round(quiz, host, FILMS, {})
    show(quiz, host, rid, "answers")
    tid = quiz.team_id("sample-team-a")
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{tid}/reopen", {"confirm": True})
    assert shown(display)["mode"] != "slide"
    assert show(quiz, host, rid, "answers").status_code == 409


def test_two_devices_pressing_next_move_it_once(quiz):
    host = quiz.role("host")
    show(quiz, host, quiz.round_id(FILMS))
    seen = slides(host)["id"]
    assert move(quiz, host, slide=seen).status_code == 200
    assert move(quiz, host, slide=seen).status_code == 409
    assert slides(host)["current"]["number"] == 2


def test_publishing_replaces_the_slide_with_the_standings(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    rid, _ = run_round(quiz, host, FILMS, {})
    show(quiz, host, rid, "answers")
    assert shown(display)["mode"] == "slide"
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True}).status_code == 200
    assert shown(display)["mode"] == "leaderboard"
    show(quiz, host, rid, "answers")
    move(quiz, host, "hide")
    assert shown(display)["mode"] == "leaderboard"


def test_a_slide_can_follow_the_final_standings(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    rid, _ = run_round(quiz, host, FILMS, {})
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True})
    quiz.post(host, "/quiz/api/host/display", {"final": True})
    assert shown(display)["mode"] == "final"
    show(quiz, host, rid, "answers")
    assert shown(display)["mode"] == "slide"


def test_pictures_and_clips_reach_the_display_but_never_teams(quiz):
    host, display, team = quiz.role("host"), quiz.role("display"), quiz.team()
    qid = question_ids(quiz)[0]
    name = send(quiz, host, qid, "image", PNG, "gremlins%20poster.png").json()
    assert name["original"] == "gremlins poster.png" and name["name"].endswith(".png")
    clip = send(quiz, host, qid, "audio", MP3).json()["name"]
    assert shown(display)["has_clips"] is True

    show(quiz, host, quiz.round_id(FILMS))
    assert shown(display)["slide"]["preload"] == [name["name"], clip]
    assert move(quiz, host, "play").status_code == 409                # the round's title has no clip
    move(quiz, host)
    s = shown(display)["slide"]
    assert s["image"] == name["name"] and s["audio"] == clip and "clip" not in s
    move(quiz, host, "play")
    assert 0 <= shown(display)["slide"]["clip"]["elapsed"] < 5000
    move(quiz, host, "stop")
    assert "clip" not in shown(display)["slide"]
    move(quiz, host, "play")
    assert "clip" in shown(display)["slide"]
    move(quiz, host)
    move(quiz, host, "back")
    assert "clip" not in shown(display)["slide"]                      # moving on stops it

    url = f"/quiz/api/media/{name['name']}"
    r = display.get(url)
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"].startswith("private") and r.headers["x-content-type-options"] == "nosniff"
    assert display.get(f"/quiz/api/media/{clip}", headers={"range": "bytes=0-9"}).status_code == 206
    for client in (team, quiz.role("scorer"), quiz.browser()):
        assert client.get(url).status_code == 401
    assert name["name"] not in team.get("/quiz/api/team/state").text
    assert display.get("/quiz/api/media/..%2Fquiz.sqlite3").status_code == 404
    assert display.get(f"/quiz/api/media/{'0' * 32}.png").status_code == 404

    assert quiz.post(host, f"/quiz/api/admin/media/{qid}/image/remove").status_code == 200
    assert shown(display)["slide"]["image"] is None


def test_uploads_are_checked(quiz):
    host, team = quiz.role("host"), quiz.team()
    qid = question_ids(quiz)[0]
    assert send(quiz, team, qid, "image", PNG).status_code == 401
    assert send(quiz, host, qid, "image", b"<svg onload=alert(1)>").status_code == 400
    assert send(quiz, host, qid, "image", MP3).status_code == 400
    assert send(quiz, host, qid, "audio", PNG).status_code == 400
    assert send(quiz, host, 9999, "image", PNG).status_code == 404
    assert send(quiz, host, qid, "image", PNG + b"\0" * 10_000_000).status_code == 413
    assert send(quiz, host, qid, "video", PNG).status_code in (404, 413)
    assert quiz.conn().execute("SELECT COUNT(*) FROM media").fetchone()[0] == 0
    # Other requests keep the small limit.
    r = host.post("/quiz/api/admin/rounds", content=b"x" * 1_100_000, headers={"origin": ORIGIN, "x-csrf-token": host.csrf})
    assert r.status_code == 413


@pytest.mark.parametrize("data,kind", [
    (b"\xff\xd8\xff\xe0", "image"), (b"GIF89a", "image"), (b"RIFF\0\0\0\0WEBP", "image"), (b"RIFF\0\0\0\0WAVE", "audio"),
    (b"\0\0\0\x20ftypM4A ", "audio"), (b"OggS", "audio"), (b"\xff\xfb\x90\x00", "audio"), (b"\0\0\0\x18ftypheic", None),
    (b"", None), (b"%PDF-1.7", None)])
def test_file_types_come_from_the_content(data, kind):
    assert sniff(data)[0] == kind


def test_export_and_import_keep_pictures_the_server_has(quiz):
    host = quiz.role("host")
    qid = question_ids(quiz)[0]
    name = send(quiz, host, qid, "image", PNG).json()["name"]
    config = host.get("/quiz/api/admin/export.json").json()
    assert config["rounds"][0]["questions"][0]["image"] == name
    config["rounds"][0]["questions"][1]["image"] = "0" * 32 + ".png"
    assert quiz.post(host, "/quiz/api/admin/import/validate", {"config": config}).json()["missing_media"] == 1
    assert quiz.post(host, "/quiz/api/admin/import", {"config": config}).status_code == 200
    images = [r[0] for r in quiz.conn().execute("SELECT image FROM questions ORDER BY id LIMIT 2")]
    assert images == [name, None]


def test_editing_the_wording_keeps_the_picture(quiz):
    host = quiz.role("host")
    qid = question_ids(quiz)[0]
    name = send(quiz, host, qid, "image", PNG).json()["name"]
    r = quiz.post(host, f"/quiz/api/admin/questions/{qid}", {"question": {"type": "text", "prompt": "New wording"}})
    assert r.status_code == 200
    assert quiz.conn().execute("SELECT prompt, image FROM questions WHERE id = ?", (qid,)).fetchone()["image"] == name
