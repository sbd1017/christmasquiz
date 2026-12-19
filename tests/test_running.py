"""Running the whole quiz with one Next button, and joining with a link."""

from conftest import ORIGIN, PINS
from test_scoring import FILMS, reveal_over, run_round
from test_slides import move, show, shown, slides


def keep_rounds(quiz, *titles, teams=("sample-team-a", "sample-team-b")):
    conn = quiz.conn()
    conn.execute(f"UPDATE rounds SET enabled = 0 WHERE title NOT IN ({','.join('?' * len(titles))})", titles)
    conn.execute(f"UPDATE teams SET active = 0 WHERE slug NOT IN ({','.join('?' * len(teams))})", teams)
    conn.close()


def answer(quiz, title, slug, value, index=0):
    r = quiz.post(quiz.team(slug), "/quiz/api/team/answers",
                  {"component_id": quiz.components(title)[index]["id"], "value": value})
    assert r.status_code == 200, r.text


def press_until(quiz, host, action):
    """Press Next until it is about to do `action`; returns what was pressed on the way."""
    done = []
    while (step := slides(host)["next"])["action"] != action:
        assert not step["blocked"], step
        r = move(quiz, host, confirm=step["action"] == "lock")
        assert r.status_code == 200, r.text
        done.append(step["action"])
        assert len(done) < 60
    return [a for i, a in enumerate(done) if a != "step"]


def test_next_runs_round_answers_leaderboard_and_repeats(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    ff = "Fact or Fiction"
    keep_rounds(quiz, FILMS, ff)
    key = quiz.components(FILMS)[0]["answer"]

    assert slides(host)["next"]["label"] == f"Start: {FILMS}"
    assert press_until(quiz, host, "lock") == ["round", "open"]
    answer(quiz, FILMS, "sample-team-a", key)
    answer(quiz, FILMS, "sample-team-b", "Something doubtful")
    assert press_until(quiz, host, "publish") == ["lock"]

    # The doubtful answer holds the leaderboard up until it is marked.
    state = slides(host)
    assert state["next"]["blocked"] == "1 answer to check first" and state["to_check_round"] == quiz.round_id(FILMS)
    assert move(quiz, host).status_code == 409 and shown(display)["mode"] == "slide"
    r = quiz.post(host, f"/quiz/api/scorer/rounds/{quiz.round_id(FILMS)}/check",
                  {"component_id": quiz.components(FILMS)[0]["id"], "value": "Something doubtful", "points": 0})
    assert r.status_code == 200
    assert slides(host)["next"]["blocked"] == "" and slides(host)["to_check_round"] is None
    assert move(quiz, host).json()["action"] == "publish"
    assert shown(display)["mode"] == "leaderboard"
    left = host.get("/quiz/api/host/state").json()["reveal_left_ms"]
    assert 0 < left < 10000
    reveal_over(quiz)
    assert host.get("/quiz/api/host/state").json()["reveal_left_ms"] == 0

    # Then the next round, all the way to the final standings.
    assert slides(host)["next"]["label"] == f"Start: {ff}"
    assert press_until(quiz, host, "publish") == ["round", "open", "lock"]
    assert move(quiz, host).json()["final"] is True
    assert shown(display)["mode"] == "final" and slides(host)["next"] is None
    assert move(quiz, host).status_code == 409


def test_level_teams_go_on_to_the_tie_breaker(quiz):
    host, display = quiz.role("host"), quiz.role("display")
    keep_rounds(quiz, FILMS, "Tie-breaker")
    press_until(quiz, host, "publish")
    assert move(quiz, host).json()["final"] is False                   # both on nothing
    assert slides(host)["next"]["label"] == "Start: Tie-breaker"
    press_until(quiz, host, "lock")
    correct = float(quiz.components("Tie-breaker")[0]["answer"])
    answer(quiz, "Tie-breaker", "sample-team-a", f"{correct:g}")
    answer(quiz, "Tie-breaker", "sample-team-b", f"{correct + 50:g}")
    press_until(quiz, host, "publish")
    assert move(quiz, host).json()["final"] is True
    assert [r["rank"] for r in shown(display)["leaderboard"]] == [1, 2]


def test_next_picks_up_after_the_host_goes_elsewhere(quiz):
    host = quiz.role("host")
    keep_rounds(quiz, FILMS, "Fact or Fiction")
    run_round(quiz, host, FILMS, {})                                    # opened and locked from the rounds table
    assert slides(host)["next"]["action"] == "answers"
    press_until(quiz, host, "publish")
    move(quiz, host)
    show(quiz, host, quiz.round_id(FILMS), "answers")                   # looking back at a published round
    press_until(quiz, host, "standings")
    move(quiz, host)
    assert slides(host)["current"] is None and slides(host)["next"]["label"] == "Start: Fact or Fiction"


def test_next_does_not_open_a_round_while_teams_cannot_sign_in(quiz):
    host = quiz.role("host")
    quiz.post(host, "/quiz/api/host/event", {"enabled": False})
    move(quiz, host)
    assert slides(host)["next"]["blocked"].startswith("Enable the event")
    assert move(quiz, host).status_code == 409


def test_two_presses_on_the_last_answer_publish_once(quiz):
    host = quiz.role("host")
    keep_rounds(quiz, FILMS, "Fact or Fiction")
    press_until(quiz, host, "publish")
    seen = slides(host)["id"]
    assert move(quiz, host, slide=seen).status_code == 200
    assert move(quiz, host, slide=seen).status_code == 409
    assert quiz.conn().execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1


# ---- join links ----

def links(host):
    return {t["slug"]: t["join_path"] for t in host.get("/quiz/api/admin/content").json()["teams"]}


def join(client, path):
    return client.post("/quiz/api/team/join", json={"token": path.rsplit("/", 1)[1]}, headers={"origin": ORIGIN})


def test_a_join_link_signs_a_team_in_after_one_press(quiz):
    host, phone = quiz.role("host"), quiz.browser()
    paths = links(host)
    assert len(set(paths.values())) == len(PINS)
    page = phone.get(paths["sample-team-b"])
    assert page.status_code == 200 and "Sample Team B" in page.text and "Join the quiz" in page.text
    assert phone.get("/quiz/api/team/state").status_code == 401         # opening it, as a preview would, isn't enough
    assert join(phone, paths["sample-team-b"]).json()["url"] == "/quiz/team/sample-team-b"
    assert phone.get("/quiz/api/team/state").json()["team"]["name"] == "Sample Team B"
    assert phone.get(paths["sample-team-b"], follow_redirects=False).headers["location"] == "/quiz/team/sample-team-b"


def test_a_new_link_ends_the_old_one(quiz):
    host, phone = quiz.role("host"), quiz.browser()
    old, other = links(host)["sample-team-a"], links(host)["sample-team-b"]
    join(phone, old)
    assert quiz.post(host, f"/quiz/api/admin/teams/{quiz.team_id('sample-team-a')}/link").status_code == 200
    assert phone.get("/quiz/api/team/state").status_code == 401
    assert join(phone, old).status_code == 401 and phone.get(old).status_code == 404
    assert join(phone, links(host)["sample-team-a"]).status_code == 200
    assert links(host)["sample-team-b"] == other


def test_join_links_respect_the_event_and_the_login_rules(quiz):
    host, phone = quiz.role("host"), quiz.browser()
    path = links(host)["sample-team-a"]
    assert phone.post("/quiz/api/team/join", json={"token": path.rsplit("/", 1)[1]},
                      headers={"origin": "https://elsewhere.example"}).status_code == 403
    quiz.post(host, "/quiz/api/host/event", {"enabled": False})
    assert join(phone, path).status_code == 403 and "Join the quiz" not in phone.get(path).text
    quiz.post(host, "/quiz/api/host/event", {"enabled": True})
    for _ in range(8):
        assert join(phone, "/quiz/join/not-a-link").status_code == 401
    assert join(phone, "/quiz/join/not-a-link").status_code == 429
    quiz.conn().execute("UPDATE teams SET active = 0 WHERE slug = 'sample-team-a'")
    assert phone.get(path).status_code == 404


def test_links_survive_re_importing_the_same_teams(quiz):
    host = quiz.role("host")
    before = links(host)
    config = host.get("/quiz/api/admin/export.json").json()
    assert "join" not in str(config["teams"])
    config["teams"].reverse()
    assert quiz.post(host, "/quiz/api/admin/import", {"config": config}).status_code == 200
    assert links(host) == before
