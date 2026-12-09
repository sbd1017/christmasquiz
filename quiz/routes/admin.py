"""Content management for the host: settings, teams, PINs, rounds, questions, JSON import/export."""

import json

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import ValidationError

from .. import content, db, game
from ..content import Question, QuizConfig
from ..deps import get_conn, require
from .host import EVERYONE, backup

router = APIRouter(prefix="/api/admin")
host_only = require("host")


def _changed(request):
    request.app.state.hub.publish(EVERYONE, {"type": "state"})


def _question(data) -> Question:
    try:
        return Question.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(400, "; ".join(content.validation_errors(exc))) from None


@router.get("/content")
def get_content(session=Depends(host_only), conn=Depends(get_conn)):
    settings = db.get_settings(conn)
    rounds = content.load_content(conn)
    for r in rounds:
        r["structure_editable"] = content.structure_editable(conn, r["id"])
    mascots = content.team_mascots(conn)
    return {
        "settings": {k: settings[k] for k in ("title", "show_question_text", "closed_text", "team_waiting_text",
                                              "display_waiting_text")},
        "teams": [{**dict(t), "has_pin": bool(t["pin_hash"]), "pin_hash": None, "mascot": mascots[t["id"]]}
                  for t in conn.execute("SELECT * FROM teams ORDER BY position")],
        "mascots": content.MASCOTS,
        "rounds": rounds,
        "has_results": content.has_results(conn),
    }


@router.post("/settings")
def save_settings(request: Request, title: str = Body(min_length=1, max_length=100),
                  show_question_text: bool = Body(), closed_text: str = Body(min_length=1, max_length=200),
                  team_waiting_text: str = Body(min_length=1, max_length=200),
                  display_waiting_text: str = Body(min_length=1, max_length=200),
                  session=Depends(host_only), conn=Depends(get_conn)):
    with db.transaction(conn):
        for key, value in (("title", title.strip()), ("show_question_text", int(show_question_text)),
                           ("closed_text", closed_text.strip()), ("team_waiting_text", team_waiting_text.strip()),
                           ("display_waiting_text", display_waiting_text.strip())):
            db.set_setting(conn, key, value)
        game.audit(conn, "host", "edit settings")
    _changed(request)
    return {"ok": True}


# ---- teams ----

@router.post("/teams")
def create_team(request: Request, name: str = Body(max_length=60), slug: str = Body(default="", max_length=40),
                pin: str = Body(default="", max_length=8), session=Depends(host_only), conn=Depends(get_conn)):
    try:
        with db.transaction(conn):
            team_id, pin = content.create_team(conn, name, slug, pin)
            game.audit(conn, "host", "add team", team_id=team_id, detail=name)
    except ValidationError as exc:
        raise HTTPException(400, "; ".join(content.validation_errors(exc))) from None
    _changed(request)
    return {"ok": True, "id": team_id, "pin": pin}


@router.post("/teams/{team_id}")
def update_team(team_id: int, request: Request, name: str = Body(default=None, max_length=60),
                active: bool = Body(default=None), mascot: str = Body(default=None, max_length=20),
                session=Depends(host_only), conn=Depends(get_conn)):
    try:
        with db.transaction(conn):
            content.update_team(conn, team_id, name, active, mascot)
            game.audit(conn, "host", "edit team", team_id=team_id,
                       detail=", ".join(f for f, v in (("name", name), ("active", active), ("character", mascot))
                                        if v is not None))
    except ValidationError as exc:
        raise HTTPException(400, "; ".join(content.validation_errors(exc))) from None
    _changed(request)
    return {"ok": True}


@router.post("/teams/{team_id}/pin")
def set_pin(team_id: int, request: Request, pin: str = Body(default="", embed=True, max_length=8),
            session=Depends(host_only), conn=Depends(get_conn)):
    try:
        with db.transaction(conn):
            pin = content.set_team_pin(conn, team_id, pin)
            game.audit(conn, "host", "change team PIN", team_id=team_id)
    except ValidationError:
        raise HTTPException(400, "A PIN is 4 to 8 digits") from None
    request.app.state.hub.publish({f"team:{team_id}", "host"}, {"type": "state"})
    return {"ok": True, "pin": pin}


@router.post("/teams/{team_id}/delete")
def delete_team(team_id: int, request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    backup(request, f"before-delete-team-{team_id}")
    with db.transaction(conn):
        content.delete_team(conn, team_id)
        game.audit(conn, "host", "delete team", team_id=team_id)
    _changed(request)
    return {"ok": True}


@router.post("/teams/{team_id}/move")
def move_team(team_id: int, request: Request, direction: str = Body(embed=True, pattern="^(up|down)$"),
              session=Depends(host_only), conn=Depends(get_conn)):
    with db.transaction(conn):
        content.move(conn, "teams", team_id, direction)
    _changed(request)
    return {"ok": True}


# ---- rounds and questions ----

@router.post("/rounds")
def create_round(request: Request, title: str = Body(max_length=100), counts_in_total: bool = Body(default=True),
                 session=Depends(host_only), conn=Depends(get_conn)):
    with db.transaction(conn):
        round_id = content.create_round(conn, title, counts_in_total)
        game.audit(conn, "host", "add round", round_id=round_id, detail=title)
    _changed(request)
    return {"ok": True, "id": round_id}


@router.post("/rounds/{round_id}")
def update_round(round_id: int, request: Request, title: str = Body(default=None, max_length=100),
                 enabled: bool = Body(default=None), counts_in_total: bool = Body(default=None),
                 session=Depends(host_only), conn=Depends(get_conn)):
    with db.transaction(conn):
        content.update_round(conn, round_id, title, enabled, counts_in_total)
        game.audit(conn, "host", "edit round", round_id=round_id)
    _changed(request)
    return {"ok": True}


@router.post("/rounds/{round_id}/delete")
def delete_round(round_id: int, request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    backup(request, f"before-delete-round-{round_id}")
    with db.transaction(conn):
        content.delete_round(conn, round_id)
        game.audit(conn, "host", "delete round", round_id=round_id)
    _changed(request)
    return {"ok": True}


@router.post("/rounds/{round_id}/move")
def move_round(round_id: int, request: Request, direction: str = Body(embed=True, pattern="^(up|down)$"),
               session=Depends(host_only), conn=Depends(get_conn)):
    with db.transaction(conn):
        content.move(conn, "rounds", round_id, direction)
    _changed(request)
    return {"ok": True}


@router.post("/rounds/{round_id}/questions")
def create_question(round_id: int, request: Request, question: dict = Body(embed=True),
                    session=Depends(host_only), conn=Depends(get_conn)):
    q = _question(question)
    with db.transaction(conn):
        question_id = content.create_question(conn, round_id, q)
        game.audit(conn, "host", "add question", round_id=round_id)
    _changed(request)
    return {"ok": True, "id": question_id}


@router.post("/questions/{question_id}")
def update_question(question_id: int, request: Request, question: dict = Body(embed=True),
                    session=Depends(host_only), conn=Depends(get_conn)):
    q = _question(question)
    with db.transaction(conn):
        content.update_question(conn, question_id, q)
        row = conn.execute("SELECT round_id FROM questions WHERE id = ?", (question_id,)).fetchone()
        game.audit(conn, "host", "edit question", round_id=row["round_id"], detail=f"question {question_id}")
    _changed(request)
    return {"ok": True}


@router.post("/questions/{question_id}/delete")
def delete_question(question_id: int, request: Request, session=Depends(host_only), conn=Depends(get_conn)):
    backup(request, f"before-delete-question-{question_id}")
    with db.transaction(conn):
        content.delete_question(conn, question_id)
        game.audit(conn, "host", "delete question", detail=f"question {question_id}")
    _changed(request)
    return {"ok": True}


@router.post("/questions/{question_id}/move")
def move_question(question_id: int, request: Request, direction: str = Body(embed=True, pattern="^(up|down)$"),
                  session=Depends(host_only), conn=Depends(get_conn)):
    with db.transaction(conn):
        content.move(conn, "questions", question_id, direction, scope_column="round_id")
    _changed(request)
    return {"ok": True}


# ---- JSON import and export ----

@router.get("/export.json")
def export_json(session=Depends(host_only), conn=Depends(get_conn)):
    data = json.dumps(content.export_config(conn), indent=2, ensure_ascii=False)
    return Response(data, media_type="application/json",
                    headers={"Content-Disposition": 'attachment; filename="quiz-config.json"'})


@router.get("/schema.json")
def schema(session=Depends(host_only)):
    return QuizConfig.model_json_schema()


def _parse(config):
    try:
        return QuizConfig.model_validate(config), []
    except ValidationError as exc:
        return None, content.validation_errors(exc)


@router.post("/import/validate")
def validate_import(config: dict = Body(embed=True), session=Depends(host_only)):
    cfg, errors = _parse(config)
    if errors:
        return {"valid": False, "errors": errors}
    return {"valid": True, "summary": content.summarise(cfg)}


@router.post("/import")
def import_config(request: Request, config: dict = Body(embed=True), clear_results: bool = Body(default=False),
                  session=Depends(host_only), conn=Depends(get_conn)):
    cfg, errors = _parse(config)
    if errors:
        raise HTTPException(400, "The file isn't valid: " + "; ".join(errors[:5]))
    path = backup(request, "before-import")
    with db.transaction(conn):
        pins = content.import_config(conn, cfg, clear_results=clear_results)
        game.audit(conn, "host", "import quiz", detail=f"{cfg.title}; backup {path.name}")
    _changed(request)
    return {"ok": True, "new_pins": pins, "backup": path.name, "summary": content.summarise(cfg)}
