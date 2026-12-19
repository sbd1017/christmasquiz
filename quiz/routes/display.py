"""Scoreboard display API: public information only, from published snapshots."""

from fastapi import APIRouter, Depends, Request

from .. import db, game, slides
from ..content import team_mascots
from ..deps import get_conn, require

router = APIRouter()


def display_board(conn, snap):
    """The published standings as the display may show them: no team ids, each team's character."""
    if not snap:
        return None
    mascots = team_mascots(conn)
    return [{**{k: row.get(k) for k in ("rank", "name", "round_points", "total", "movement")},
             "mascot": mascots.get(row["team_id"], "santa")}
            for row in snap["leaderboard"]]


def display_state(conn) -> dict:
    settings = db.get_settings(conn)
    rounds = conn.execute("SELECT id, title, state, counts_in_total, opened_at, locked_at FROM rounds "
                          "WHERE enabled = 1 ORDER BY position").fetchall()
    snap = game.latest_snapshot(conn)
    board = display_board(conn, snap)
    # Standings published after a round opened or locked are the latest news, so they stay on screen
    # (the host may publish round 1 while round 2 is still being marked).
    since = snap["published_at"] if snap else ""
    open_rounds = [r["title"] for r in rounds if r["state"] == "OPEN" and (r["opened_at"] or "") > since]
    checking = [r["title"] for r in rounds if r["state"] in ("LOCKED", "SCORING") and (r["locked_at"] or "") > since]
    final = game.final_state(conn) if board else None
    slide = slides.display_view(conn)
    if final:
        mode = "final"
    elif slide:
        mode = "slide"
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
        "slide": slide if mode == "slide" else None,
        "has_clips": slides.has_clips(conn),
        "reveal": game.reveal_state(conn, board) if mode == "leaderboard" else None,
    }


@router.get("/api/display/state")
def state(request: Request, session=Depends(require("display")), conn=Depends(get_conn)):
    return {**display_state(conn), "live": request.app.state.hub.cursor()}
