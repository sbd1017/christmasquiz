"""Automatic marking of typed answers, and the list of answers left for the scorer."""

import pytest

from quiz.matching import exact, matches
from test_scoring import FILMS, run_round


@pytest.mark.parametrize("given,answer", [
    ("gremlins", "Gremlins"),
    ("Christmas Cronicles", "The Christmas Chronicles"),
    ("polar expresss", "The Polar Express"),
    ("The Polar-Express!", "Polar Express"),
    ("Tchaikowsky", "Tchaikovsky"),
    ("Kylie Minouge", "Kylie Minogue"),
    ("Shakin’ Stevens", "Shakin' Stevens"),
    ("Merry Xmas Everyone", "Merry Christmas Everyone"),
    ("Jingle all theway", "Jingle All the Way"),
    ("2nd world war", "The Second World War"),
    ("World War 2", "World War Two"),
    ("Beyonce", "Beyoncé"),
    ("Simon and Garfunkel", "Simon & Garfunkel"),
    ("Dont let the bells end", "Christmas Time (Don't Let the Bells End)"),
    ("The The", "The The"),
])
def test_clear_matches(given, answer):
    assert matches(given, answer)


@pytest.mark.parametrize("given,answer", [
    ("Merry Xmas Everybody", "Merry Christmas Everyone"),      # Slade, not Shakin' Stevens
    ("First World War", "Second World War"),
    ("World War One", "World War Two"),
    ("WW1", "WW2"),
    ("Home Alone", "Home Alone 2"),
    ("Home Alone 3", "Home Alone 2"),
    ("1984", "1985"),
    ("Iraq", "Iran"),
    ("Austria", "Australia"),
    ("Slovakia", "Slovenia"),
    ("Zambia", "Gambia"),
    ("Dancer", "Prancer"),
    ("Elk", "Elf"),
    ("Christmas", "Christmas (Baby Please Come Home)"),
    ("Gremlins or Elf", "Gremlins"),                           # two guesses
    ("not Gremlins", "Gremlins"),
    ("Bad Santa", "Violent Night"),
    ("", "Gremlins"),
    ("???", "Gremlins"),
    ("anything", ""),
])
def test_anything_doubtful_is_left_for_the_scorer(given, answer):
    assert not matches(given, answer)


def test_accepted_wordings_count_and_exact_spots_the_misspelt_ones():
    assert matches("four holidays", "Four Christmases", '["Four Holidays"]')
    assert exact("THE polar express", "Polar Express") and not exact("polar expresss", "Polar Express")


def detail(client, rid):
    return client.get(f"/quiz/api/scorer/rounds/{rid}").json()


def points(quiz, slug, comp):
    row = quiz.conn().execute("SELECT points, auto FROM marks WHERE team_id = ? AND component_id = ?",
                              (quiz.team_id(slug), comp["id"])).fetchone()
    return tuple(row) if row else None


def set_key(quiz, comp, answer):
    conn = quiz.conn()
    conn.execute("UPDATE components SET answer = ? WHERE id = ?", (answer, comp["id"]))
    conn.close()


def test_one_mark_covers_every_team_with_the_same_answer_and_signs_them_off(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    set_key(quiz, quiz.components(FILMS)[0], "Gremlins")
    rid, comps = run_round(quiz, host, FILMS, {
        "sample-team-a": {0: "Gremlims"}, "sample-team-b": {0: "The Furby film"},
        "sample-team-c": {0: "furby film"}, "sample-team-d": {0: "???"}})
    a, b, c, d = (quiz.team_id(f"sample-team-{x}") for x in "abcd")
    first = detail(scorer, rid)
    assert points(quiz, "sample-team-a", comps[0]) == (1, 1)
    assert [(i["value"], i["teams"]) for i in first["to_check"]] == [("The Furby film", [b, c]), ("???", [d])]
    assert [(i["value"], i["team_id"]) for i in first["near_matches"]] == [("Gremlims", a)]
    assert {t["id"]: t["marked"] for t in first["teams"]} == {a: True, b: False, c: False, d: False}

    url, body = f"/quiz/api/scorer/rounds/{rid}/check", {"component_id": comps[0]["id"], "value": "The Furby film"}
    assert quiz.post(scorer, url, {**body, "points": 0.25}).status_code == 400
    assert quiz.post(scorer, url, {**body, "points": 0.5}).json()["teams"] == [b, c]
    assert points(quiz, "sample-team-b", comps[0]) == points(quiz, "sample-team-c", comps[0]) == (0.5, 0)
    assert quiz.post(scorer, url, {**body, "points": 1}).status_code == 409      # already marked
    assert quiz.post(scorer, url, {**body, "value": "???", "points": 0}).status_code == 200
    last = detail(scorer, rid)
    assert last["to_check"] == [] and all(t["marked"] for t in last["teams"])


def test_teams_cannot_use_the_check_list(quiz):
    host, team = quiz.role("host"), quiz.team("sample-team-b")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Wrong"}})
    r = quiz.post(team, f"/quiz/api/scorer/rounds/{rid}/check",
                  {"component_id": comps[0]["id"], "value": "Wrong", "points": 1})
    assert r.status_code in (401, 403)


def test_a_reopened_teams_new_answer_is_marked_afresh(quiz):
    host, scorer = quiz.role("host"), quiz.role("scorer")
    set_key(quiz, quiz.components(FILMS)[0], "Gremlins")
    rid, comps = run_round(quiz, host, FILMS, {"sample-team-a": {0: "Furbies", 1: "Keep me"}})
    tid = quiz.team_id("sample-team-a")
    for comp, p in ((comps[0], 0), (comps[1], 1)):
        quiz.post(scorer, "/quiz/api/scorer/marks", {"team_id": tid, "component_id": comp["id"], "points": p})
    team = quiz.team("sample-team-a")
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{tid}/reopen", {"confirm": True}).status_code == 200
    quiz.post(team, "/quiz/api/team/answers", {"component_id": comps[0]["id"], "value": "Gremlins"})
    assert detail(scorer, rid)["to_check"] == []                                  # waits until it is locked again
    assert quiz.post(host, f"/quiz/api/host/rounds/{rid}/teams/{tid}/relock", {}).status_code == 200
    assert points(quiz, "sample-team-a", comps[0]) == (1, 1)
    assert points(quiz, "sample-team-a", comps[1]) == (1, 0)                      # unchanged answer keeps its mark
