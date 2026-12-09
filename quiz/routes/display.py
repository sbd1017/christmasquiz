"""Scoreboard display API: public information only, from published snapshots."""

from fastapi import APIRouter, Depends, Request

from .. import db, game
from ..content import team_mascots
from ..deps import get_conn, require

router = APIRouter()


def display_state(conn) -> dict:
    settings = db.get_settings(conn)
    rounds = conn.execute("SELECT id, title, state, counts_in_total FROM rounds WHERE enabled = 1 "
                          "ORDER BY position").fetchall()
    snap = game.latest_snapshot(conn)
    board = None
    if snap:
        mascots = team_mascots(conn)
        board = [{**{k: row.get(k) for k in ("rank", "name", "round_points", "total", "movement")},
                  "mascot": mascots.get(row["team_id"], "santa")}
                 for row in snap["leaderboard"]]
    open_rounds = [r["title"] for r in rounds if r["state"] == "OPEN"]
    checking = [r["title"] for r in rounds if r["state"] in ("LOCKED", "SCORING")]
    final = game.final_state(conn) if board else None
    if final:
        mode = "final"
    elif open_rounds:
        mode = "in_progress"
    elif checking:
        mode = "checking"
    elif board:
        mode = "leaderboard"
    else:
        mode = "waiting"
    return {
        "title": settings["title"],
        "mode": mode,
        "waiting_text": settings["display_waiting_text"],
        "open_rounds": open_rounds,
        "checking_rounds": checking,
        "snapshot": {"id": snap["id"], "round_title": snap["round_title"],
                     "counts_in_total": snap.get("counts_in_total", True)} if snap else None,
        "leaderboard": board,
        "final": final,
    }


@router.get("/api/display/state")
def state(request: Request, session=Depends(require("display")), conn=Depends(get_conn)):
    return {**display_state(conn), "live": request.app.state.hub.cursor()}
