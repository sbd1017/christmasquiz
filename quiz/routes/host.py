"""Host API: event switch, round lifecycle, emergency reopening, reset, backups and exports."""

import csv
import io
import logging

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse, Response

from .. import db, game, slides
from ..content import load_content
from ..deps import get_conn, require
from .display import display_board

router = APIRouter()
log = logging.getLogger("quiz")
host_only = require("host")
EVERYONE = {"teams", "host", "scorer", "display"}


def backup(request, reason):
    s = request.app.state.settings
    path = db.backup(s.db_path, s.backup_dir, reason, s.backup_keep)
    log.info("backup written: %s", path.name)
    return path


def host_state(conn, hub, backup_dir) -> dict:
    settings = db.get_settings(conn)
    teams = [dict(t) for t in conn.execute("SELECT id, slug, name, active FROM teams ORDER BY position")]
    devices = hub.device_counts()
    rounds = []
    for rnd in load_content(conn):
        comps = [c for q in rnd["questions"] for c in q["components"]]
        team_rows = []
        for t in teams:
            if not t["active"]:
                continue
            answers = game.team_answers(conn, t["id"], rnd["id"])
            tr = game.team_round(conn, t["id"], rnd["id"])
            team_rows.append({
                "team_id": t["id"],
                "answered": len(answers),
                "last_saved": max((a["saved_at"] for a in answers.values()), default=None),
                "marked": game.team_is_marked(conn, t["id"], rnd["id"]),
                "reopened": bool(tr["reopened"]),
                "reopened_at": tr["reopened_at"],
            })
        rounds.append({
            "id": rnd["id"], "title": rnd["title"], "state": rnd["state"], "enabled": rnd["enabled"],
            "counts_in_total": rnd["counts_in_total"], "points": rnd["points"], "fields": len(comps),
            "questions": len(rnd["questions"]), "opened_at": rnd["opened_at"], "locked_at": rnd["locked_at"],
            "published_at": rnd["published_at"], "teams": team_rows,
        })
    snap = game.latest_snapshot(conn)
    playing = game.final_state(conn) or game.reveal_state(conn, display_board(conn, snap)) if snap else None
    return {
        "title": settings["title"],
        "event_enabled": settings["event_enabled"] == "1",
        "display_final": settings["display_final"] == "1",
        "final": game.final_state(conn),
        "slides": slides.host_view(conn),
        "reveal_left_ms": max(playing["done_at"] - playing["elapsed"], 0) if playing else 0,
        "show_question_text": settings["show_question_text"] == "1",
        "teams": [{**t, "devices": devices.get(t["id"], 0)} for t in teams],
        "rounds": rounds,
        "tiebreak": game.tiebreak_results(conn),
        "leaderboard": snap["leaderboard"] if snap else None,
        "audit": [dict(r) for r in conn.execute("SELECT * FROM audit ORDER BY id DESC LIMIT 40")],
        "backups": [p.name for p in db.list_backups(backup_dir)][:10],
    }


@router.get("/api/host/state")
def get_state(request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    hub = request.app.state.hub
    return {**host_state(conn, hub, request.app.state.settings.backup_dir), "live": hub.cursor()}


@router.post("/api/host/event")
def set_event(request: Request, enabled: bool = Body(embed=True), session=Depends(host_only),
              conn=Depends(get_conn)):
    with db.transaction(conn):
        db.set_setting(conn, "event_enabled", int(enabled))
        game.audit(conn, "host", "enable event" if enabled else "disable event")
    request.app.state.hub.publish(EVERYONE, {"type": "state"})
    return {"ok": True}


@router.post("/api/host/display")
def set_display(request: Request, final: bool = Body(embed=True), session=Depends(host_only),
                conn=Depends(get_conn)):
    """Show the final standings now (their reveal plays from the start) or go back to round standings."""
    with db.transaction(conn):
        if final:
            if game.latest_snapshot(conn) is None:
                raise HTTPException(409, "Publish a round first: there are no standings to show")
            game.start_final(conn)
        else:
            game.stop_final(conn)
    request.app.state.hub.publish(EVERYONE, {"type": "state"})
    return {"ok": True}


@router.post("/api/host/display/reveal")
def replay_reveal(request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    """Fade the latest standings in on the display again."""
    with db.transaction(conn):
        if game.latest_snapshot(conn) is None:
            raise HTTPException(409, "Publish a round first: there are no standings to show")
        game.start_reveal(conn, detail="replayed by the host")
    request.app.state.hub.publish(EVERYONE, {"type": "state"})
    return {"ok": True}


@router.post("/api/host/slides/show")
def show_slides(request: Request, round_id: int = Body(), part: str = Body(max_length=20),
                session=Depends(host_only), conn=Depends(get_conn)):
    """Put the first slide of a round's questions or answers on the display."""
    with db.transaction(conn):
        slides.show_section(conn, round_id, part)
    request.app.state.hub.publish({"host", "display"}, {"type": "state"})
    return {"ok": True}


@router.post("/api/host/slides/{action}")
def slide_action(action: str, request: Request, slide: str = Body(default="", max_length=1000),
                 confirm: bool = Body(default=False), session=Depends(host_only), conn=Depends(get_conn)):
    """next and back name the point they move on from; play and stop are for the slide's sound clip."""
    done = {}
    with db.transaction(conn):
        if action == "next":
            done = slides.advance(conn, slide, confirm)
        elif action == "back":
            slides.back(conn, slide)
        elif action in ("play", "stop"):
            slides.set_clip(conn, action == "play")
        elif action == "hide":
            slides.hide(conn)
        else:
            raise HTTPException(404, "Not found")
    if done.get("action") == "lock":
        backup(request, f"lock-round-{done['round_id']}")
    to = EVERYONE if done.get("action") in ("open", "lock", "publish", "final") else {"host", "display"}
    request.app.state.hub.publish(to, {"type": "state"})
    return {"ok": True, **done}


@router.post("/api/host/rounds/{round_id}/{action}")
def round_action(round_id: int, action: str, request: Request, confirm: bool = Body(default=False),
                 allow_unmarked: bool = Body(default=False), session=Depends(host_only),
                 conn=Depends(get_conn)):
    needs_confirm = {"lock", "publish", "finish"}
    if action in needs_confirm and not confirm:
        raise HTTPException(400, "Please confirm this action")
    result = {"ok": True}
    with db.transaction(conn):
        if action == "open":
            game.open_round(conn, round_id)
        elif action == "lock":
            game.lock_round(conn, round_id)
        elif action == "score":
            game.start_scoring(conn, round_id)
        elif action == "publish":
            result.update(game.publish_round(conn, round_id, allow_unmarked=allow_unmarked))
        elif action == "finish":
            game.finish_round(conn, round_id)
        else:
            raise HTTPException(404, "Not found")
    if action == "lock":
        result["backup"] = backup(request, f"lock-round-{round_id}").name
    request.app.state.hub.publish(EVERYONE, {"type": "state", "round_id": round_id, "action": action})
    return result


@router.post("/api/host/rounds/{round_id}/teams/{team_id}/reopen")
def reopen_team(round_id: int, team_id: int, request: Request, confirm: bool = Body(default=False),
                override: str = Body(default="", max_length=20), session=Depends(host_only),
                conn=Depends(get_conn)):
    if not confirm:
        raise HTTPException(400, "Please confirm this action")
    with db.transaction(conn):
        game.reopen_team(conn, round_id, team_id, override=override == "OVERRIDE")
    request.app.state.hub.publish({f"team:{team_id}", "host", "scorer"}, {"type": "state"})
    return {"ok": True}


@router.post("/api/host/rounds/{round_id}/teams/{team_id}/relock")
def relock_team(round_id: int, team_id: int, request: Request, session=Depends(host_only),
                conn=Depends(get_conn)):
    with db.transaction(conn):
        game.relock_team(conn, round_id, team_id)
    path = backup(request, f"relock-round-{round_id}-team-{team_id}")
    request.app.state.hub.publish({f"team:{team_id}", "host", "scorer"}, {"type": "state"})
    return {"ok": True, "backup": path.name}


@router.post("/api/host/reset")
def reset(request: Request, confirm: str = Body(embed=True, max_length=20), session=Depends(host_only),
          conn=Depends(get_conn)):
    if confirm != "RESET":
        raise HTTPException(400, "Type RESET to confirm")
    path = backup(request, "before-reset")
    with db.transaction(conn):
        game.reset_quiz(conn)
    request.app.state.hub.publish(EVERYONE, {"type": "state"})
    return {"ok": True, "backup": path.name}


@router.post("/api/host/backups")
def make_backup(request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    path = backup(request, "manual")
    with db.transaction(conn):
        game.audit(conn, "host", "backup", detail=path.name)
    return {"ok": True, "backup": path.name}


@router.get("/api/host/backup.sqlite3")
def download_backup(request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    path = backup(request, "download")
    with db.transaction(conn):
        game.audit(conn, "host", "download backup", detail=path.name)
    return FileResponse(path, media_type="application/vnd.sqlite3", filename=path.name)


def _csv(rows, header, filename):
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(header)
    for row in rows:
        # Stop spreadsheet apps treating an answer like "=SUM(...)" as a formula.
        writer.writerow(["'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" else v for v in row])
    return Response(out.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/api/host/answers.csv")
def answers_csv(session=Depends(host_only), conn=Depends(get_conn)):
    teams = conn.execute("SELECT id, name FROM teams ORDER BY position").fetchall()
    rows = []
    for rnd in load_content(conn):
        snap = game.latest_snapshot(conn, rnd["id"])
        for q in rnd["questions"]:
            for c in q["components"]:
                for t in teams:
                    a = conn.execute("SELECT value, saved_at FROM answers WHERE team_id = ? AND component_id = ?",
                                     (t["id"], c["id"])).fetchone()
                    m = conn.execute("SELECT points, auto FROM marks WHERE team_id = ? AND component_id = ?",
                                     (t["id"], c["id"])).fetchone()
                    published = snap["teams"].get(str(t["id"]), {}).get("marks", {}).get(str(c["id"])) if snap else None
                    rows.append([rnd["title"], q["number"], c["label"], t["name"], a["value"] if a else "",
                                 a["saved_at"] if a else "", c["answer"], "" if m is None else m["points"],
                                 "" if m is None else ("auto" if m["auto"] else "scorer"),
                                 "" if published is None else published, c["points"]])
    header = ["Round", "Question", "Field", "Team", "Answer", "Saved at (UTC)", "Correct answer", "Draft points",
              "Marked by", "Published points", "Available"]
    return _csv(rows, header, "quiz-answers.csv")


@router.get("/api/host/scores.csv")
def scores_csv(session=Depends(host_only), conn=Depends(get_conn)):
    rounds = [r for r in load_content(conn) if r["counts_in_total"]]
    teams = conn.execute("SELECT id, name FROM teams WHERE active = 1 ORDER BY position").fetchall()
    rows = []
    for t in teams:
        draft = [game.draft_points(conn, t["id"], r["id"]) for r in rounds]
        published = []
        for r in rounds:
            snap = game.latest_snapshot(conn, r["id"])
            published.append(snap["teams"].get(str(t["id"]), {}).get("points", "") if snap else "")
        rows.append([t["name"], *draft, sum(draft), *published,
                     sum(p for p in published if p != "")])
    header = ["Team", *[f"{r['title']} (draft)" for r in rounds], "Total (draft)",
              *[f"{r['title']} (published)" for r in rounds], "Total (published)"]
    return _csv(rows, header, "quiz-scores.csv")
