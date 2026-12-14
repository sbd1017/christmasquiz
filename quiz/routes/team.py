"""Team API. The team is always the one in the session; no request names a team."""

from fastapi import APIRouter, Body, Depends, Request

from .. import db, game
from ..content import load_content
from ..deps import get_conn, require
from .display import display_board

router = APIRouter()

TEAM_STATE_LABELS = {
    "OPEN": "Round open",
    "LOCKED": "Answers locked",
    "SCORING": "Scores are being checked",
    "PUBLISHED": "Scores published",
    "FINISHED": "Scores published",
}


def team_state(conn, hub, team_id) -> dict:
    settings = db.get_settings(conn)
    team = game.get_team(conn, team_id)
    state = {
        "title": settings["title"],
        "team": {"name": team["name"], "slug": team["slug"]},
        "event_enabled": settings["event_enabled"] == "1",
        "closed_text": settings["closed_text"],
        "waiting_text": settings["team_waiting_text"],
        "devices": hub.device_count(team_id),
        "rounds": [],
        "standing": None,
    }
    if not state["event_enabled"]:
        return state
    show_text = settings["show_question_text"] == "1"
    for rnd in load_content(conn):
        if not rnd["enabled"] or rnd["state"] == "WAITING":
            continue   # nothing about a round reaches teams before it opens
        tr = game.team_round(conn, team_id, rnd["id"])
        editable = game.team_can_edit(conn, team_id, rnd)
        snap = game.latest_snapshot(conn, rnd["id"]) if rnd["state"] in ("PUBLISHED", "FINISHED") else None
        result = None
        if snap:
            mine = snap["teams"].get(str(team_id), {"points": 0, "marks": {}})
            result = {"points": mine["points"], "marks": mine["marks"]}
            if snap.get("tiebreak"):
                result["tiebreak"] = snap["tiebreak"]["teams"].get(str(team_id))
        answers = game.team_answers(conn, team_id, rnd["id"])
        state["rounds"].append({
            "id": rnd["id"],
            "title": rnd["title"],
            "state": rnd["state"],
            "label": "Round reopened for your team" if tr["reopened"] and editable else TEAM_STATE_LABELS[rnd["state"]],
            "editable": editable,
            "counts_in_total": rnd["counts_in_total"],
            "points": rnd["points"],
            "questions": [{
                "id": q["id"], "number": q["number"], "type": q["type"],
                "prompt": q["prompt"] if show_text else None,
                # Deliberately only these keys: the correct answers stay on the server.
                "components": [{"id": c["id"], "label": c["label"], "points": c["points"]} for c in q["components"]],
            } for q in rnd["questions"]],
            "answers": {str(cid): {"value": a["value"], "saved_at": a["saved_at"]} for cid, a in answers.items()},
            "result": result,
        })
    snap = game.latest_snapshot(conn)
    final = game.final_state(conn)
    reveal = None if final else game.reveal_state(conn, display_board(conn, snap))
    if final and final["running"]:
        # The display is revealing the final standings: positions wait until the winner is on screen.
        state["standing_held_ms"] = final["done_at"] - final["elapsed"]
        state["held_for"] = "final"
    elif reveal:
        # The display is fading the standings in: positions wait until every team is on screen.
        state["standing_held_ms"] = reveal["done_at"] - reveal["elapsed"]
        state["held_for"] = "standings"
    elif snap:
        row = next((r for r in snap["leaderboard"] if r["team_id"] == team_id), None)
        if row:
            state["standing"] = {"rank": row["rank"], "total": row["total"], "teams": len(snap["leaderboard"])}
    return state


@router.get("/api/team/state")
def get_state(request: Request, session=Depends(require("team")), conn=Depends(get_conn)):
    hub = request.app.state.hub
    return {**team_state(conn, hub, session["team_id"]), "live": hub.cursor()}


@router.post("/api/team/answers")
def save_answer(request: Request, component_id: int = Body(), value: str = Body(max_length=1000),
                device: str = Body(default="", max_length=40), session=Depends(require("team")),
                conn=Depends(get_conn)):
    team_id = session["team_id"]
    with db.transaction(conn):
        saved = game.save_answer(conn, team_id, component_id, value)
    hub = request.app.state.hub
    hub.publish({f"team:{team_id}"}, {"type": "answer", **saved, "device": device})
    hub.publish({"host"}, {"type": "progress", "team_id": team_id})
    return saved
