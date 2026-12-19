"""Marking, publishing, ranking and the tie-breaker."""

import pytest

from quiz.ranking import competition_rank, leaderboard, tiebreak_distance

FILMS = "Christmas Film Posters"
FF = "Fact or Fiction"


def run_round(quiz, host, title, answers_by_team, end="lock"):
    """Open a round, save answers {slug: {component index: value}}, then lock it."""
    rid = quiz.round_id(title)
    comps = quiz.components(title)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    for slug, answers in answers_by_team.items():
        team = quiz.team(slug)
        for index, value in answers.items():
            r = quiz.post(team, "/quiz/api/team/answers", {"component_id": comps[index]["id"], "value": value})
            assert r.status_code == 200, r.text
    if end:
        assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/lock", {"confirm": True}).status_code == 200
    return rid, comps


def reveal_over(quiz):
    conn = quiz.conn()
    conn.execute("UPDATE settings SET value = '2026-12-01T12:00:00.000+00:00' WHERE key = 'reveal_at'")
    conn.close()


def mark_all(quiz, scorer, rid, comps, slug, points):
    tid = quiz.team_id(slug)
    for c in comps:
        r = quiz.post(scorer, "/quiz/api/scorer/marks", {"team_id": tid, "component_id": c["id"], "points": points})
        assert r.status_code == 200, r.text
    assert quiz.post(scorer, f"/quiz/api/scorer/rounds/{rid}/teams/{tid}/marked", {"marked": True}).status_code == 200


def test_fact_or_fiction_is_marked_automatically(quiz):
    host = quiz.role("host")
    comps = quiz.components(FF)
    # Sample answers alternate FACT, FICTION, ... Team A gets the first three right and the fourth wrong.
    answers = {0: "FACT", 1: "fiction", 2: "FACT", 3: "FACT"}
    rid, _ = run_round(quiz, host, FF, {"sample-team-a": answers})
    conn = quiz.conn()
    marks = {r["component_id"]: (r["points"], r["auto"]) for r in conn.execute(
        "SELECT * FROM marks WHERE team_id = ?", (quiz.team_id("sample-team-a"),))}
    assert [marks[c["id"]] for c in comps[:5]] == [(1, 1), (1, 1), (1, 1), (0, 1), (0, 1)]
    # An all-automatic round needs no manual sign-off.
    assert conn.execute("SELECT marked FROM team_rounds WHERE round_id = ? AND team_id = ?",
                        (rid, quiz.team_id("sample-team-a"))).fetchone()[0] == 1


def test_fact_or_fiction_only_accepts_the_two_choices(quiz):
    host, team = quiz.role("host"), quiz.team()
    rid = quiz.round_id(FF)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    cid = quiz.components(FF)[0]["id"]
    assert quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "MAYBE"}).status_code == 400


def test_scorer_can_override_an_automatic_mark(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, FF, {"sample-team-a": {0: "FICTION"}})
    tid = quiz.team_id("sample-team-a")
    r = quiz.post(scorer, "/quiz/api/scorer/marks", {"team_id": tid, "component_id": comps[0]["id"], "points": 1})
    assert r.status_code == 200
    row = quiz.conn().execute("SELECT points, auto, marked_by FROM marks WHERE team_id = ? AND component_id = ?",
                              (tid, comps[0]["id"])).fetchone()
    assert tuple(row) == (1, 0, "scorer")
    assert quiz.conn().execute("SELECT COUNT(*) FROM audit WHERE action = 'mark'").fetchone()[0] == 1


@pytest.mark.parametrize("points,ok", [(0, True), (0.5, True), (1, True), (0.25, False), (1.5, False), (-0.5, False)])
def test_text_answers_take_zero_half_or_full_points(quiz, points, ok):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Elf"}})
    r = quiz.post(scorer, "/quiz/api/scorer/marks",
                  {"team_id": quiz.team_id("sample-team-a"), "component_id": comps[0]["id"], "points": points})
    assert (r.status_code == 200) is ok, r.text


def test_marks_cannot_be_given_before_locking(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Elf"}}, end=None)
    r = quiz.post(scorer, "/quiz/api/scorer/marks",
                  {"team_id": quiz.team_id("sample-team-a"), "component_id": comps[0]["id"], "points": 1})
    assert r.status_code == 409


def test_team_cannot_be_completed_with_missing_marks(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Elf"}})
    tid = quiz.team_id("sample-team-a")
    r = quiz.post(scorer, f"/quiz/api/scorer/rounds/{rid}/teams/{tid}/marked", {"marked": True})
    assert r.status_code == 409


def test_draft_scores_stay_hidden_until_published(quiz):
    host, scorer, display = quiz.role("host"), quiz.role("scorer"), quiz.role("display")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Elf"}, "sample-team-b": {0: "Jingle"},
                                               "sample-team-c": {0: "Scrooged"}, "sample-team-d": {0: "Scrooged"}})
    team_a = quiz.team("sample-team-a")
    mark_all(quiz, scorer, rid, comps, "sample-team-a", 1)
    mark_all(quiz, scorer, rid, comps, "sample-team-b", 0.5)

    state = team_a.get("/quiz/api/team/state").json()
    assert state["rounds"][0]["result"] is None and state["standing"] is None
    shown = display.get("/quiz/api/display/state").json()
    assert shown["leaderboard"] is None and shown["mode"] == "checking"

    # Two teams are unmarked, so publishing needs the explicit allowance.
    r = quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True})
    assert r.status_code == 409 and "Sample Team C" in r.json()["error"]
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish",
                     {"confirm": True, "allow_unmarked": True}).status_code == 200

    reveal_over(quiz)   # phones hold positions back while the display fades the standings in
    state = team_a.get("/quiz/api/team/state").json()
    assert state["rounds"][0]["result"]["points"] == 8
    assert state["standing"] == {"rank": 1, "total": 8, "teams": 4}
    board = display.get("/quiz/api/display/state").json()["leaderboard"]
    assert [(r["rank"], r["name"], r["total"]) for r in board] == [
        (1, "Sample Team A", 8), (2, "Sample Team B", 4), (3, "Sample Team C", 0), (3, "Sample Team D", 0)]


def test_snapshot_is_frozen_until_republished(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Elf"}})
    for slug in ("sample-team-a", "sample-team-b", "sample-team-c", "sample-team-d"):
        mark_all(quiz, scorer, rid, comps, slug, 0)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True})
    team = quiz.team("sample-team-a")
    # A correction after publishing is a draft: teams keep seeing the published figure.
    quiz.post(scorer, "/quiz/api/scorer/marks",
              {"team_id": quiz.team_id("sample-team-a"), "component_id": comps[0]["id"], "points": 1})
    assert team.get("/quiz/api/team/state").json()["rounds"][0]["result"]["points"] == 0
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True, "allow_unmarked": True})
    assert team.get("/quiz/api/team/state").json()["rounds"][0]["result"]["points"] == 1
    assert quiz.conn().execute("SELECT COUNT(*) FROM snapshots WHERE round_id = ?", (rid,)).fetchone()[0] == 2


def test_movement_and_cumulative_totals(quiz):
    host, scorer, display = quiz.role("host"), quiz.role("scorer"), quiz.role("display")
    rid, comps = run_round(quiz, host, FILMS, {})
    for slug, p in (("sample-team-a", 1), ("sample-team-b", 0.5), ("sample-team-c", 0), ("sample-team-d", 0)):
        mark_all(quiz, scorer, rid, comps, slug, p)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True})
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/finish", {"confirm": True})

    rid2, comps2 = run_round(quiz, host, "Christmas Connections", {})
    for slug, p in (("sample-team-a", 0), ("sample-team-b", 0), ("sample-team-c", 1), ("sample-team-d", 0.5)):
        mark_all(quiz, scorer, rid2, comps2, slug, p)
    quiz.post(host, f"/quiz/api/host/rounds/{rid2}/publish", {"confirm": True})
    board = display.get("/quiz/api/display/state").json()["leaderboard"]
    # A: 8, B: 4, C: 8, D: 4 -> A and C share first, B and D share third.
    assert [(r["rank"], r["name"], r["round_points"], r["total"], r["movement"]) for r in board] == [
        (1, "Sample Team A", 0, 8, 0),
        (1, "Sample Team C", 8, 8, 2),
        (3, "Sample Team B", 0, 4, -1),
        (3, "Sample Team D", 4, 4, 0),
    ]


def test_competition_ranking():
    rows = [{"n": "a", "p": 10}, {"n": "b", "p": 8}, {"n": "c", "p": 8}, {"n": "d", "p": 5}, {"n": "e", "p": 5}]
    assert [r["rank"] for r in competition_rank(rows, key=lambda r: -r["p"])] == [1, 2, 2, 4, 4]


def test_tiebreak_distance():
    assert tiebreak_distance("1200", "1234") == 34
    assert tiebreak_distance("1300.5", "1234") == 66.5
    assert tiebreak_distance(None, "1234") is None
    assert tiebreak_distance("lots", "1234") is None


def test_leaderboard_uses_tiebreak_only_for_teams_level_on_points():
    names = {1: "A", 2: "B", 3: "C", 4: "D"}
    board = leaderboard({1: 10, 2: 10, 3: 10, 4: 12}, names, {1: 50, 2: 5, 3: None, 4: 1000})
    assert [(r["name"], r["rank"]) for r in board] == [("D", 1), ("B", 2), ("A", 3), ("C", 4)]
    board = leaderboard({1: 10, 2: 10}, {1: "A", 2: "B"}, {1: 5, 2: 5})
    assert [r["rank"] for r in board] == [1, 1]


def test_tiebreaker_round_finds_the_closest_team(quiz):
    host = quiz.role("host")
    rid, comps = run_round(quiz, host, "Tie-breaker", {"sample-team-a": {0: "1000"}, "sample-team-b": {0: "1,250"},
                                                       "sample-team-c": {0: "1200"}})
    tb = host.get("/quiz/api/host/state").json()["tiebreak"]
    assert tb["correct"] == "1234"
    assert [(r["name"], r["distance"]) for r in tb["results"]] == [
        ("Sample Team B", 16), ("Sample Team C", 34), ("Sample Team A", 234), ("Sample Team D", None)]
    # Not part of the ordinary total, and teams can publish it without manual marking.
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True}).status_code == 200


def test_tiebreaker_answer_must_be_a_number(quiz):
    host, team = quiz.role("host"), quiz.team()
    rid = quiz.round_id("Tie-breaker")
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/open")
    cid = quiz.components("Tie-breaker")[0]["id"]
    assert quiz.post(team, "/quiz/api/team/answers", {"component_id": cid, "value": "about a thousand"}).status_code == 400


def test_blank_text_answers_score_zero_automatically(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, "Christmas Music", {"sample-team-a": {0: "Something else"}})
    tid = quiz.team_id("sample-team-a")
    marks = {r["component_id"]: tuple(r) for r in quiz.conn().execute(
        "SELECT component_id, points, auto FROM marks WHERE team_id = ?", (tid,))}
    assert comps[0]["id"] not in marks                       # an actual answer waits for the scorer
    assert marks[comps[1]["id"]] == (comps[1]["id"], 0, 1)   # blank: 0, automatically
    quiz.post(scorer, "/quiz/api/scorer/marks", {"team_id": tid, "component_id": comps[0]["id"], "points": 1})
    assert quiz.post(scorer, f"/quiz/api/scorer/rounds/{rid}/teams/{tid}/marked", {"marked": True}).status_code == 200


def only_films_and_tiebreaker(quiz, teams=("sample-team-a", "sample-team-b", "sample-team-c")):
    """A short quiz: Film Posters, then the tie-breaker; only the given teams take part."""
    conn = quiz.conn()
    conn.execute("UPDATE rounds SET enabled = 0 WHERE title NOT IN (?, 'Tie-breaker')", (FILMS,))
    conn.execute(f"UPDATE teams SET active = 0 WHERE slug NOT IN ({','.join('?' * len(teams))})", teams)
    conn.close()


def publish_films(quiz, marks):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    rid, comps = run_round(quiz, host, FILMS, {})
    for slug, p in marks.items():
        mark_all(quiz, scorer, rid, comps, slug, p)
    return quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True}).json()


def test_final_standings_come_up_by_themselves_after_the_last_round(quiz):
    only_films_and_tiebreaker(quiz)
    display, team = quiz.role("display"), quiz.team("sample-team-a")
    # No tie, so the tie-breaker isn't needed: the last counting round brings up the final standings.
    assert publish_films(quiz, {"sample-team-a": 1, "sample-team-b": 0.5, "sample-team-c": 0})["final"] is True
    state = display.get("/quiz/api/display/state").json()
    assert state["mode"] == "final"
    assert [r["name"] for r in state["leaderboard"]] == ["Sample Team A", "Sample Team B", "Sample Team C"]
    assert [r["mascot"] for r in state["leaderboard"]] == ["santa", "elf", "mcclane"]
    final = state["final"]
    assert final["running"] and [s["rank"] for s in final["steps"]] == [3, 2, 1]
    assert [s["at"] for s in final["steps"]] == [2500, 6000, 10500] and final["done_at"] == 13500
    # Team pages hold back positions until the winner is on the screen.
    team_state = team.get("/quiz/api/team/state").json()
    assert team_state["standing"] is None and 0 < team_state["standing_held_ms"] <= 13500
    conn = quiz.conn()
    conn.execute("UPDATE settings SET value = '2026-12-01T12:00:00.000+00:00' WHERE key = 'final_at'")
    conn.close()
    assert display.get("/quiz/api/display/state").json()["final"]["running"] is False
    assert team.get("/quiz/api/team/state").json()["standing"]["rank"] == 1


def test_a_tie_waits_for_the_tiebreaker(quiz):
    only_films_and_tiebreaker(quiz)
    host, display = quiz.role("host"), quiz.role("display")
    assert publish_films(quiz, {"sample-team-a": 1, "sample-team-b": 0.5, "sample-team-c": 0.5})["final"] is False
    assert display.get("/quiz/api/display/state").json()["mode"] == "leaderboard"
    rid, comps = run_round(quiz, host, "Tie-breaker", {"sample-team-b": {0: "360"}, "sample-team-c": {0: "300"}})
    res = quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True, "allow_unmarked": True}).json()
    assert res["final"] is True
    state = display.get("/quiz/api/display/state").json()
    assert state["mode"] == "final" and [r["rank"] for r in state["leaderboard"]] == [1, 2, 3]


def test_level_teams_share_a_podium_step():
    from quiz.game import final_plan
    plan = final_plan([{"rank": 1}, {"rank": 2}, {"rank": 2}, {"rank": 4}])
    assert plan["steps"] == [{"rank": 2, "at": 2500}, {"rank": 1, "at": 7000}] and plan["done_at"] == 10000


def test_host_can_show_and_hide_the_final_standings(quiz):
    only_films_and_tiebreaker(quiz)
    host, display = quiz.role("host"), quiz.role("display")
    publish_films(quiz, {"sample-team-a": 1, "sample-team-b": 0.5, "sample-team-c": 0.5})
    quiz.post(host, "/quiz/api/host/display", {"final": True})
    assert display.get("/quiz/api/display/state").json()["mode"] == "final"
    assert host.get("/quiz/api/host/state").json()["final"]["running"] is True
    quiz.post(host, "/quiz/api/host/display", {"final": False})
    assert display.get("/quiz/api/display/state").json()["mode"] == "leaderboard"
    assert host.get("/quiz/api/host/state").json()["final"] is None


def test_host_picks_each_team_character(quiz):
    host = quiz.role("host")
    tid = quiz.team_id("sample-team-a")
    assert quiz.post(host, f"/quiz/api/admin/teams/{tid}", {"mascot": "mcclane"}).status_code == 200
    assert quiz.post(host, f"/quiz/api/admin/teams/{tid}", {"mascot": "grinch"}).status_code == 400
    teams = host.get("/quiz/api/admin/content").json()["teams"]
    assert [t["mascot"] for t in teams][:3] == ["mcclane", "elf", "mcclane"]
    exported = host.get("/quiz/api/admin/export.json").json()
    assert exported["teams"][0]["mascot"] == "mcclane" and "mascot" not in exported["teams"][1]


def test_first_standings_introduce_the_characters_and_later_ones_fade_in_from_last_place(quiz):
    only_films_and_tiebreaker(quiz)
    host, display, team = quiz.role("host"), quiz.role("display"), quiz.team("sample-team-a")
    # A tie, so the final standings wait for the tie-breaker and the podium shows round standings.
    publish_films(quiz, {"sample-team-a": 0.5, "sample-team-b": 1, "sample-team-c": 0.5})
    state = display.get("/quiz/api/display/state").json()
    assert [(r["name"], r["mascot"]) for r in state["leaderboard"]] == [
        ("Sample Team B", "elf"), ("Sample Team A", "santa"), ("Sample Team C", "mcclane")]
    reveal = state["reveal"]
    # First standings of the quiz: Father Christmas, the Elf, then John McClane, whatever their places.
    assert reveal["intro"] is True
    assert [s["names"] for s in reveal["steps"]] == [["Sample Team A"], ["Sample Team B"], ["Sample Team C"]]
    assert [s["at"] for s in reveal["steps"]] == [1000, 3500, 5500] and reveal["done_at"] == 7000
    # Phones keep positions back until every team is on screen.
    team_state = team.get("/quiz/api/team/state").json()
    assert team_state["standing"] is None and team_state["held_for"] == "standings"
    assert 0 < team_state["standing_held_ms"] <= 7000
    # Later standings: from the bottom of the table up, one team at a time even when level on points,
    # the leader last and a touch sooner.
    rid = quiz.round_id(FILMS)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True})
    reveal = display.get("/quiz/api/display/state").json()["reveal"]
    assert reveal["intro"] is False
    board = [r["name"] for r in display.get("/quiz/api/display/state").json()["leaderboard"]]
    assert [s["names"] for s in reveal["steps"]] == [[n] for n in reversed(board)]
    assert [s["at"] for s in reveal["steps"]] == [1000, 3500, 5500] and reveal["done_at"] == 7000
    # Once it's over everything shows straight away, and phones get their position.
    conn = quiz.conn()
    conn.execute("UPDATE settings SET value = '2026-12-01T12:00:00.000+00:00' WHERE key = 'reveal_at'")
    conn.close()
    assert display.get("/quiz/api/display/state").json()["reveal"] is None
    assert team.get("/quiz/api/team/state").json()["standing"]["rank"] == 2
    # The host can play it again.
    assert quiz.post(host, "/quiz/api/host/display/reveal").status_code == 200
    assert display.get("/quiz/api/display/state").json()["reveal"]["steps"]
    # A reset means the next quiz starts with the character intro again.
    assert quiz.post(host, "/quiz/api/host/reset", {"confirm": "RESET"}).status_code == 200
    conn = quiz.conn()
    assert conn.execute("SELECT value FROM settings WHERE key = 'reveal_at'").fetchone()[0] == ""
    conn.close()


def test_teams_below_the_podium_come_in_before_the_characters():
    from quiz.game import reveal_plan
    board = [{"rank": 1, "name": "A", "mascot": "mcclane"}, {"rank": 2, "name": "B", "mascot": "santa"},
             {"rank": 3, "name": "C", "mascot": "mcclane"}, {"rank": 4, "name": "D", "mascot": "elf"}]
    assert [s["names"] for s in reveal_plan(board, intro=True)["steps"]] == [["D"], ["B"], ["C"], ["A"]]
    assert [s["names"] for s in reveal_plan(board)["steps"]] == [["D"], ["C"], ["B"], ["A"]]


def test_no_replay_before_any_scores(quiz):
    host = quiz.role("host")
    assert quiz.post(host, "/quiz/api/host/display/reveal").status_code == 409


def test_standings_stay_up_while_the_next_round_is_marked(quiz):
    import time
    host, scorer, display = quiz.role("host"), quiz.role("scorer"), quiz.role("display")
    films, comps = run_round(quiz, host, FILMS, {})
    run_round(quiz, host, FF, {})   # marked before the films' scores are shown
    for slug in ("sample-team-a", "sample-team-b", "sample-team-c"):
        mark_all(quiz, scorer, films, comps, slug, 1)
    time.sleep(0.01)
    assert quiz.post(host, f"/quiz/api/host/rounds/{films}/publish", {"confirm": True, "allow_unmarked": True}).status_code == 200
    state = display.get("/quiz/api/display/state").json()
    assert state["mode"] == "leaderboard" and state["snapshot"]["round_title"] == FILMS
    time.sleep(0.01)
    run_round(quiz, host, "Christmas Music", {}, end=None)
    assert display.get("/quiz/api/display/state").json()["mode"] == "in_progress"
    time.sleep(0.01)
    quiz.post(host, f"/quiz/api/host/rounds/{quiz.round_id('Christmas Music')}/lock", {"confirm": True})
    assert display.get("/quiz/api/display/state").json()["checking_rounds"] == ["Christmas Music"]
