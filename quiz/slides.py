"""What the host puts on the display: a round's questions, then (once it is locked) its answers.

The position is stored by round and question id, so it survives a restart and reordering.
"""

import json
from datetime import datetime, timezone

from . import db, game
from .content import load_content
from .errors import Conflict, NotFound, QuizError

PARTS = ("questions", "answers")


def _worth_a_recap(questions) -> bool:
    return len(questions) > 1 and all(q["image"] or q["prompt"] for q in questions)


def section(rnd, part) -> list[tuple]:
    """The slides of one part of a round, as (kind, question or None)."""
    questions = rnd["questions"]
    if part == "answers":
        return [("answers", None), *(("answer", q) for q in questions)]
    slides = [("round", None), *(("question", q) for q in questions)]
    return slides + ([("recap", None)] if _worth_a_recap(questions) else [])


def answers_blocked(conn, rnd) -> str:
    """Why a round's answers can't be shown yet, or ''. Nobody may still be able to write an answer down."""
    if rnd["state"] in ("WAITING", "OPEN"):
        return "Lock the round first"
    reopened = game.reopened_teams(conn, rnd["id"])
    if reopened:
        return "Lock the round again for " + ", ".join(t["name"] for t in reopened)
    return ""


def _key(rnd, part, slide) -> dict:
    kind, q = slide
    return {"round_id": rnd["id"], "part": part, "kind": kind, "question_id": q["id"] if q else None}


def _find(conn):
    """(round, part, slides, index) of the slide on screen, or None if there is none or it no longer exists."""
    stored = db.get_settings(conn).get("slide")
    if not stored:
        return None
    key = json.loads(stored)
    rnd = next((r for r in load_content(conn) if r["id"] == key["round_id"] and r["enabled"]), None)
    if rnd is None or (key["part"] == "answers" and answers_blocked(conn, rnd)):
        return None
    slides = section(rnd, key["part"])
    for i, slide in enumerate(slides):
        if _key(rnd, key["part"], slide) == key:
            return rnd, key["part"], slides, i
    return None


def slide_id(conn) -> str:
    """Names the slide on screen, or '' for none."""
    found = _find(conn)
    if not found:
        return ""
    rnd, part, slides, i = found
    q = slides[i][1]
    return f"{rnd['id']}-{part}-{slides[i][0]}-{q['id'] if q else 0}"


def _put(conn, key):
    if key and db.get_settings(conn)["display_final"] == "1":
        game.stop_final(conn)
    db.set_setting(conn, "slide", json.dumps(key) if key else "")
    db.set_setting(conn, "clip_at", "")


def hide(conn):
    _put(conn, None)


def show_section(conn, round_id, part):
    rnd = next((r for r in load_content(conn) if r["id"] == round_id), None)
    if rnd is None or part not in PARTS:
        raise NotFound("No such round")
    if not rnd["enabled"]:
        raise Conflict("This round is disabled")
    if not rnd["questions"]:
        raise Conflict("This round has no questions")
    if part == "answers" and (why := answers_blocked(conn, rnd)):
        raise Conflict(f"{why} to show the answers")
    _put(conn, _key(rnd, part, section(rnd, part)[0]))


def token(conn) -> str:
    """Where the quiz has got to. Next names the token it was pressed on, so two presses move things once."""
    states = "".join(f"{r['id']}{r['state'][:2]}" for r in conn.execute("SELECT id, state FROM rounds ORDER BY position"))
    snap = conn.execute("SELECT COALESCE(MAX(id), 0) FROM snapshots").fetchone()[0]
    return f"{slide_id(conn) or 'none'}.{states}.{snap}.{db.get_settings(conn)['display_final']}"


def back(conn, seen: str):
    found = _find(conn)
    if seen != token(conn) or not found or found[3] == 0:
        raise Conflict("The quiz had already moved on, so nothing was changed")
    rnd, part, slides, i = found
    _put(conn, _key(rnd, part, slides[i - 1]))


def _scores_blocked(conn, round_id) -> str:
    waiting = len(game.to_check(conn, round_id))
    if waiting:
        return f"{waiting} answer{'' if waiting == 1 else 's'} to check first"
    unmarked = game.unmarked_teams(conn, round_id)
    return "Finish marking " + ", ".join(unmarked) if unmarked else ""


def next_step(conn):
    """What Next does now: each round's questions, then its answers, then the leaderboard, then the next round.

    The host can still go anywhere with show_section; this carries on from wherever that leaves the quiz.
    """
    def do(action, label, rnd=None, blocked=""):
        return {"action": action, "label": label, "round_id": rnd["id"] if rnd else None, "blocked": blocked}

    off = "" if db.get_settings(conn)["event_enabled"] == "1" else "Enable the event first, so teams can sign in"
    found = _find(conn)
    if found:
        rnd, part, slides, i = found
        last = i + 1 == len(slides)
        if part == "questions":
            if rnd["state"] == "WAITING" and (i == 0 or last):
                return do("open", "Open the round", rnd, off)
            if not last:
                return do("step", "Next", rnd)
            if rnd["state"] == "OPEN":
                return do("lock", "Lock the round", rnd)
            return do("answers", "Show the answers", rnd, answers_blocked(conn, rnd))
        if not last:
            return do("step", "Next", rnd)
        if rnd["state"] in ("LOCKED", "SCORING"):
            return do("publish", "Show the leaderboard", rnd, _scores_blocked(conn, rnd["id"]))
        return do("standings", "Show the leaderboard", rnd)
    if db.get_settings(conn)["display_final"] == "1":
        return None
    if game.final_ready(conn):
        return do("final", "Show the final standings")
    for rnd in load_content(conn):
        if not rnd["enabled"] or not rnd["questions"] or rnd["state"] in ("PUBLISHED", "FINISHED"):
            continue
        if rnd["state"] in ("LOCKED", "SCORING"):
            return do("answers", f"Answers: {rnd['title']}", rnd, answers_blocked(conn, rnd))
        return do("round", f"Start: {rnd['title']}", rnd)
    return None


def advance(conn, seen: str, confirm=False) -> dict:
    step = next_step(conn)
    if seen != token(conn):
        raise Conflict("The quiz had already moved on, so nothing was changed")
    if step is None:
        raise Conflict("That was the end of the quiz")
    if step["blocked"]:
        raise Conflict(step["blocked"])
    action, round_id = step["action"], step["round_id"]
    if action == "lock" and not confirm:
        raise QuizError("Please confirm locking the round")
    if action == "open":
        game.open_round(conn, round_id)
    if action in ("open", "step"):
        rnd, part, slides, i = _find(conn)
        if i + 1 < len(slides):
            _put(conn, _key(rnd, part, slides[i + 1]))
    elif action == "lock":
        game.lock_round(conn, round_id)
        show_section(conn, round_id, "answers")
    elif action == "answers":
        show_section(conn, round_id, "answers")
    elif action == "round":
        show_section(conn, round_id, "questions")
    elif action == "publish":
        step["final"] = game.publish_round(conn, round_id)["final"]
    elif action == "standings":
        hide(conn)
    elif action == "final":
        game.start_final(conn)
    return step


def set_clip(conn, playing: bool):
    found = _find(conn)
    q = found and found[2][found[3]][1]
    if not q or not q["audio"]:
        raise Conflict("This slide has no clip")
    db.set_setting(conn, "clip_at", db.now() if playing else "")


def _label(slide) -> str:
    kind, q = slide
    if kind == "round":
        return "Round title"
    if kind == "recap":
        return "All the questions together"
    if kind == "answers":
        return "The answers"
    name = f"Question {q['number']}" if kind == "question" else f"Answer {q['number']}"
    return f"{name}: {q['prompt']}" if q["prompt"] else name


def host_view(conn) -> dict:
    """For the host page: the slide on screen, what Next does, and every part that can be shown."""
    found, current = _find(conn), None
    if found:
        rnd, part, slides, i = found
        q = slides[i][1]
        current = {"round_id": rnd["id"], "title": rnd["title"], "part": part, "label": _label(slides[i]),
                   "number": i + 1, "count": len(slides), "has_clip": bool(q and q["audio"]),
                   "coming": _label(slides[i + 1]) if i + 1 < len(slides) else None}
    marking = next((r["id"] for r in conn.execute("SELECT id FROM rounds WHERE enabled = 1 AND state IN "
                                                  "('LOCKED', 'SCORING') ORDER BY position")
                    if game.to_check(conn, r["id"])), None)
    return {"id": token(conn), "current": current, "next": next_step(conn), "to_check_round": marking,
            "rounds": [{"id": r["id"], "title": r["title"], "answers_blocked": answers_blocked(conn, r)}
                       for r in load_content(conn) if r["enabled"] and r["questions"]]}


def has_clips(conn) -> bool:
    return conn.execute("SELECT EXISTS(SELECT 1 FROM questions q JOIN rounds r ON r.id = q.round_id "
                        "WHERE q.audio IS NOT NULL AND r.enabled = 1)").fetchone()[0] == 1


def display_view(conn):
    """The slide for the display, or None. Answers are in it only on an answer slide."""
    found = _find(conn)
    if not found:
        return None
    rnd, part, slides, i = found
    kind, q = slides[i]
    view = {"id": slide_id(conn), "kind": kind, "round_title": rnd["title"], "open": rnd["state"] == "OPEN",
            "questions": len(rnd["questions"]), "points": rnd["points"] if rnd["counts_in_total"] else None}
    if q:
        view.update(number=q["number"], prompt=q["prompt"], image=q["image"], audio=q["audio"],
                    fields=[c["label"] for c in q["components"]] if q["type"] == "multi_text" else [],
                    fact_fiction=q["type"] == "fact_fiction")
        started = db.get_settings(conn)["clip_at"]
        if started and q["audio"]:
            elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(started)
            view["clip"] = {"started": started, "elapsed": max(int(elapsed.total_seconds() * 1000), 0)}
    if kind == "answer":
        view["answers"] = [{"label": c["label"] if len(q["components"]) > 1 else "", "answer": c["answer"]}
                           for c in q["components"]]
    if kind == "recap":
        view["recap"] = [{"number": x["number"], "prompt": x["prompt"], "image": x["image"]} for x in rnd["questions"]]
    ahead = slides[i + 1][1] if i + 1 < len(slides) else None
    view["preload"] = [n for n in (ahead["image"], ahead["audio"]) if n] if ahead else []
    return view
