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
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Elf"}, "sample-team-b": {0: "Jingle"}})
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
    rid, comps = run_round(quiz, host, "Christmas Music", {"sample-team-a": {0: "Sample song 1"}})
    tid = quiz.team_id("sample-team-a")
    marks = {r["component_id"]: tuple(r) for r in quiz.conn().execute(
        "SELECT component_id, points, auto FROM marks WHERE team_id = ?", (tid,))}
    assert comps[0]["id"] not in marks                       # an actual answer waits for the scorer
    assert marks[comps[1]["id"]] == (comps[1]["id"], 0, 1)   # blank: 0, automatically
    quiz.post(scorer, "/quiz/api/scorer/marks", {"team_id": tid, "component_id": comps[0]["id"], "points": 1})
    assert quiz.post(scorer, f"/quiz/api/scorer/rounds/{rid}/teams/{tid}/marked", {"marked": True}).status_code == 200


def test_final_standings_are_revealed_from_last_place(quiz):
    host, scorer, display = quiz.role("host"), quiz.role("scorer"), quiz.role("display")
    rid, comps = run_round(quiz, host, FILMS, {})
    for slug, p in (("sample-team-a", 1), ("sample-team-b", 0.5), ("sample-team-c", 0.5), ("sample-team-d", 0)):
        mark_all(quiz, scorer, rid, comps, slug, p)
    quiz.post(host, f"/quiz/api/host/rounds/{rid}/publish", {"confirm": True})
    quiz.post(host, "/quiz/api/host/display", {"final": True})

    def shown():
        state = display.get("/quiz/api/display/state").json()
        assert state["mode"] == "final"
        return [None if row.get("hidden") else row["name"] for row in state["leaderboard"]], state

    names, state = shown()
    assert names == [None] * 4 and state["reveal"]["next_rank"] == 4
    # Hidden rows carry nothing a display could read.
    assert all(row == {"hidden": True} for row in state["leaderboard"])

    reveal = lambda action: quiz.post(host, "/quiz/api/host/display/reveal", {"action": action})
    assert reveal("next").json()["next_rank"] == 2
    assert shown()[0] == [None, None, None, "Sample Team D"]
    # B and C are level, so they come out together.
    assert reveal("next").json() == {"revealed": 3, "total": 4, "next_rank": 1}
    assert shown()[0] == [None, "Sample Team B", "Sample Team C", "Sample Team D"]
    reveal("next")
    assert shown()[0][0] == "Sample Team A"
    assert reveal("next").status_code == 409

    assert reveal("hide").json()["revealed"] == 0
    assert reveal("all").json()["revealed"] == 4
    assert host.get("/quiz/api/host/state").json()["final_reveal"]["revealed"] == 4
    # Showing the final standings again starts from hidden.
    quiz.post(host, "/quiz/api/host/display", {"final": False})
    assert display.get("/quiz/api/display/state").json()["mode"] == "leaderboard"
    quiz.post(host, "/quiz/api/host/display", {"final": True})
    assert shown()[0] == [None] * 4
    assert reveal("sideways").status_code == 400
