"""Scorer API (the host may use it too). Scorers mark answers; they can't run rounds or publish."""

from fastapi import APIRouter, Body, Depends, Request

from .. import db, game
from ..content import load_content
from ..deps import get_conn, require

router = APIRouter(prefix="/api/scorer")
scorer = require("scorer", "host")


@router.get("/state")
def state(request: Request, session=Depends(scorer), conn=Depends(get_conn)):
    teams = game.active_teams(conn)
    rounds = []
    for rnd in load_content(conn):
        if not rnd["enabled"]:
            continue
        rounds.append({
            "id": rnd["id"], "title": rnd["title"], "state": rnd["state"], "points": rnd["points"],
            "counts_in_total": rnd["counts_in_total"],
            "markable": rnd["state"] in game.MARKABLE_STATES,
            "teams": {str(t["id"]): {"points": game.draft_points(conn, t["id"], rnd["id"]),
                                     "marked": game.team_is_marked(conn, t["id"], rnd["id"]),
                                     "reopened": bool(game.team_round(conn, t["id"], rnd["id"])["reopened"])}
                      for t in teams} if rnd["state"] != "WAITING" else {},
        })
    return {"title": db.get_settings(conn)["title"], "role": session["role"],
            "teams": [{"id": t["id"], "name": t["name"]} for t in teams], "rounds": rounds,
            "live": request.app.state.hub.cursor()}


@router.get("/rounds/{round_id}")
def round_detail(round_id: int, session=Depends(scorer), conn=Depends(get_conn)):
    rnd = game.get_round(conn, round_id)
    if rnd["state"] not in game.MARKABLE_STATES + ("FINISHED",):
        return {"id": round_id, "title": rnd["title"], "state": rnd["state"], "questions": [], "teams": []}
    content = load_content(conn, round_id)[0]
    teams = []
    for t in game.active_teams(conn):
        answers = game.team_answers(conn, t["id"], round_id)
        marks = {r["component_id"]: dict(r) for r in conn.execute(
            "SELECT m.* FROM marks m JOIN components c ON c.id = m.component_id "
            "JOIN questions q ON q.id = c.question_id WHERE m.team_id = ? AND q.round_id = ?", (t["id"], round_id))}
        tr = game.team_round(conn, t["id"], round_id)
        teams.append({
            "id": t["id"], "name": t["name"], "note": tr["note"], "reopened": bool(tr["reopened"]),
            "marked": game.team_is_marked(conn, t["id"], round_id),
            "points": game.draft_points(conn, t["id"], round_id),
            "answers": {str(c): a["value"] for c, a in answers.items()},
            "marks": {str(c): {"points": m["points"], "auto": bool(m["auto"])} for c, m in marks.items()},
        })
    for q in content["questions"]:
        for c in q["components"]:
            c["allowed"] = game.allowed_points(c) if c["points"] > 0 else []
    return {"id": round_id, "title": rnd["title"], "state": rnd["state"], "points": content["points"],
            "editable": rnd["state"] in game.MARKABLE_STATES, "questions": content["questions"], "teams": teams,
            "to_check": game.to_check(conn, round_id) if rnd["state"] in game.MARKABLE_STATES else [],
            "near_matches": game.near_matches(conn, round_id),
            "tiebreak": game.tiebreak_results(conn) if any(q["type"] == "tiebreaker" for q in content["questions"])
            else None}


def _changed(request, team_id=None):
    request.app.state.hub.publish({"scorer", "host"}, {"type": "marks", "team_id": team_id})


@router.post("/marks")
def set_mark(request: Request, team_id: int = Body(), component_id: int = Body(), points: float = Body(),
             session=Depends(scorer), conn=Depends(get_conn)):
    with db.transaction(conn):
        result = game.set_mark(conn, team_id, component_id, points, actor=session["role"])
    _changed(request, team_id)
    return {"ok": True, **result}


@router.post("/rounds/{round_id}/check")
def check_answer(round_id: int, request: Request, component_id: int = Body(), value: str = Body(max_length=500),
                 points: float = Body(), session=Depends(scorer), conn=Depends(get_conn)):
    """Mark one unchecked answer, for every team that gave it."""
    with db.transaction(conn):
        teams = game.mark_same(conn, round_id, component_id, value, points, actor=session["role"])
    _changed(request)
    return {"ok": True, "teams": teams}


@router.post("/rounds/{round_id}/teams/{team_id}/marked")
def set_marked(round_id: int, team_id: int, request: Request, marked: bool = Body(embed=True),
               session=Depends(scorer), conn=Depends(get_conn)):
    with db.transaction(conn):
        game.set_team_marked(conn, team_id, round_id, marked, actor=session["role"])
    _changed(request, team_id)
    return {"ok": True}


@router.post("/rounds/{round_id}/teams/{team_id}/note")
def set_note(round_id: int, team_id: int, request: Request, note: str = Body(embed=True, max_length=500),
             session=Depends(scorer), conn=Depends(get_conn)):
    with db.transaction(conn):
        game.set_note(conn, team_id, round_id, note, actor=session["role"])
    _changed(request, team_id)
    return {"ok": True}
