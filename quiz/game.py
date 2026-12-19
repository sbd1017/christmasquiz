"""Round lifecycle, answers, marking and published snapshots. Callers own the transaction."""

import json
import math
from datetime import datetime, timezone

from . import db, matching
from .content import FACT_FICTION
from .errors import Conflict, Forbidden, NotFound, QuizError
from .ranking import leaderboard, tiebreak_distance

MAX_ANSWER_LENGTH = 200
# Rounds a scorer can mark in. PUBLISHED is allowed so a mistake can be corrected and republished.
MARKABLE_STATES = ("LOCKED", "SCORING", "PUBLISHED")


def audit(conn, actor, action, team_id=None, round_id=None, detail=""):
    conn.execute("INSERT INTO audit (at, actor, action, team_id, round_id, detail) VALUES (?, ?, ?, ?, ?, ?)",
                 (db.now(), actor, action, team_id, round_id, detail))


def get_round(conn, round_id):
    row = conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()
    if row is None:
        raise NotFound("No such round")
    return row


def get_team(conn, team_id):
    row = conn.execute("SELECT * FROM teams WHERE id = ?", (team_id,)).fetchone()
    if row is None:
        raise NotFound("No such team")
    return row


def active_teams(conn):
    return conn.execute("SELECT * FROM teams WHERE active = 1 ORDER BY position").fetchall()


def round_components(conn, round_id):
    return conn.execute(
        "SELECT c.*, q.type, q.id AS question_id, q.round_id FROM components c "
        "JOIN questions q ON q.id = c.question_id WHERE q.round_id = ? ORDER BY q.position, c.position",
        (round_id,)).fetchall()


def team_round(conn, team_id, round_id):
    row = conn.execute("SELECT * FROM team_rounds WHERE team_id = ? AND round_id = ?", (team_id, round_id)).fetchone()
    return dict(row) if row else {"team_id": team_id, "round_id": round_id, "marked": 0, "marked_at": None,
                                  "note": "", "reopened": 0, "reopened_at": None}


def _upsert_team_round(conn, team_id, round_id, **fields):
    conn.execute("INSERT OR IGNORE INTO team_rounds (team_id, round_id) VALUES (?, ?)", (team_id, round_id))
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE team_rounds SET {sets} WHERE team_id = ? AND round_id = ?",
                 (*fields.values(), team_id, round_id))


def team_can_edit(conn, team_id, rnd) -> bool:
    if rnd["state"] == "OPEN":
        return True
    if rnd["state"] in MARKABLE_STATES:
        return bool(team_round(conn, team_id, rnd["id"])["reopened"])
    return False


# ---- answers -----------------------------------------------------------------------------------

def clean_answer(qtype, value):
    if not isinstance(value, str):
        raise QuizError("Answer must be text")
    value = value.strip()
    if len(value) > MAX_ANSWER_LENGTH:
        raise QuizError(f"Answers are limited to {MAX_ANSWER_LENGTH} characters")
    if qtype == "fact_fiction":
        value = value.upper()
        if value not in FACT_FICTION + ("",):
            raise QuizError("Choose FACT or FICTION")
    elif qtype == "tiebreaker" and value:
        try:
            number = float(value.replace(",", ""))
        except ValueError:
            raise QuizError("The tie-breaker answer must be a number") from None
        if not math.isfinite(number):
            raise QuizError("The tie-breaker answer must be a number")
        value = value.replace(",", "")
    return value


def save_answer(conn, team_id, component_id, value) -> dict:
    """The team comes from the session, never from the request, so a team can only write its own sheet."""
    if db.get_settings(conn)["event_enabled"] != "1":
        raise Forbidden("The quiz is not currently open")
    comp = conn.execute("SELECT c.id, q.type, q.round_id FROM components c JOIN questions q ON q.id = c.question_id "
                        "WHERE c.id = ?", (component_id,)).fetchone()
    if comp is None:
        raise NotFound("No such answer field")
    rnd = get_round(conn, comp["round_id"])
    if not rnd["enabled"] or rnd["state"] == "WAITING":
        raise Conflict("This round isn't open")
    if not team_can_edit(conn, team_id, rnd):
        raise Conflict("The round is locked")
    value = clean_answer(comp["type"], value)
    saved_at = db.now()
    if rnd["state"] != "OPEN":
        # A reopened team: a mark belongs to the answer it was given for, so a new answer is marked afresh.
        old = conn.execute("SELECT value FROM answers WHERE team_id = ? AND component_id = ?",
                           (team_id, component_id)).fetchone()
        if (old["value"] if old else "") != value:
            conn.execute("DELETE FROM marks WHERE team_id = ? AND component_id = ?", (team_id, component_id))
    if value == "":
        conn.execute("DELETE FROM answers WHERE team_id = ? AND component_id = ?", (team_id, component_id))
    else:
        conn.execute("INSERT INTO answers (team_id, component_id, value, saved_at) VALUES (?, ?, ?, ?) "
                     "ON CONFLICT(team_id, component_id) DO UPDATE SET value = excluded.value, "
                     "saved_at = excluded.saved_at", (team_id, component_id, value, saved_at))
    return {"component_id": component_id, "value": value, "saved_at": saved_at, "round_id": rnd["id"]}


def team_answers(conn, team_id, round_id):
    return {r["component_id"]: dict(r) for r in conn.execute(
        "SELECT a.* FROM answers a JOIN components c ON c.id = a.component_id "
        "JOIN questions q ON q.id = c.question_id WHERE a.team_id = ? AND q.round_id = ?", (team_id, round_id))}


# ---- lifecycle ---------------------------------------------------------------------------------

def _require_state(rnd, *states):
    if rnd["state"] not in states:
        raise Conflict(f"'{rnd['title']}' is {rnd['state'].lower()}, so that can't be done now")


def open_round(conn, round_id, actor="host"):
    rnd = get_round(conn, round_id)
    _require_state(rnd, "WAITING")
    if not rnd["enabled"]:
        raise Conflict("This round is disabled")
    if not round_components(conn, round_id):
        raise Conflict("This round has no questions")
    if rnd["counts_in_total"]:
        other = conn.execute("SELECT title FROM rounds WHERE state = 'OPEN' AND counts_in_total = 1 AND id != ?",
                             (round_id,)).fetchone()
        if other:
            raise Conflict(f"Lock '{other['title']}' before opening another round")
    conn.execute("UPDATE rounds SET state = 'OPEN', opened_at = ? WHERE id = ?", (db.now(), round_id))
    audit(conn, actor, "open round", round_id=round_id, detail=rnd["title"])


def lock_round(conn, round_id, actor="host"):
    rnd = get_round(conn, round_id)
    _require_state(rnd, "OPEN")
    conn.execute("UPDATE rounds SET state = 'LOCKED', locked_at = ? WHERE id = ?", (db.now(), round_id))
    auto_mark(conn, round_id)
    audit(conn, actor, "lock round", round_id=round_id, detail=rnd["title"])


def start_scoring(conn, round_id, actor="host"):
    rnd = get_round(conn, round_id)
    _require_state(rnd, "LOCKED")
    conn.execute("UPDATE rounds SET state = 'SCORING' WHERE id = ?", (round_id,))
    audit(conn, actor, "start scoring", round_id=round_id, detail=rnd["title"])


def finish_round(conn, round_id, actor="host"):
    rnd = get_round(conn, round_id)
    _require_state(rnd, "PUBLISHED")
    if reopened_teams(conn, round_id):
        raise Conflict("A team is still reopened in this round: lock it again first")
    conn.execute("UPDATE rounds SET state = 'FINISHED' WHERE id = ?", (round_id,))
    audit(conn, actor, "finish round", round_id=round_id, detail=rnd["title"])


def reopened_teams(conn, round_id):
    return conn.execute("SELECT t.id, t.name FROM team_rounds tr JOIN teams t ON t.id = tr.team_id "
                        "WHERE tr.round_id = ? AND tr.reopened = 1 ORDER BY t.position", (round_id,)).fetchall()


def reopen_team(conn, round_id, team_id, override=False, actor="host"):
    """Emergency: let one team change its answers in a closed round. Nobody else is affected."""
    rnd = get_round(conn, round_id)
    team = get_team(conn, team_id)
    if rnd["state"] == "FINISHED":
        raise Conflict("This round is finished and can't be reopened")
    if rnd["state"] == "PUBLISHED" and not override:
        raise Conflict("Scores for this round are published: reopening needs the override")
    _require_state(rnd, "LOCKED", "SCORING", "PUBLISHED")
    if team_round(conn, team_id, round_id)["reopened"]:
        raise Conflict(f"{team['name']} is already reopened")
    _upsert_team_round(conn, team_id, round_id, reopened=1, reopened_at=db.now(), marked=0, marked_at=None)
    audit(conn, actor, "reopen round for team (override after publishing)" if rnd["state"] == "PUBLISHED"
          else "reopen round for team", team_id=team_id, round_id=round_id, detail=f"{rnd['title']} / {team['name']}")


def relock_team(conn, round_id, team_id, actor="host"):
    rnd = get_round(conn, round_id)
    team = get_team(conn, team_id)
    if not team_round(conn, team_id, round_id)["reopened"]:
        raise Conflict(f"{team['name']} isn't reopened in this round")
    _upsert_team_round(conn, team_id, round_id, reopened=0)
    auto_mark(conn, round_id, team_id)
    audit(conn, actor, "lock round for team", team_id=team_id, round_id=round_id,
          detail=f"{rnd['title']} / {team['name']}")


# ---- marking -----------------------------------------------------------------------------------

def markable(comp) -> bool:
    return comp["points"] > 0


def auto_mark(conn, round_id, team_id=None):
    """Mark what needs no judgement: Fact or Fiction, blank fields (0) and typed answers that clearly match.

    A scorer's own mark is never overwritten. Any other typed answer is left for the scorer, and a team
    with nothing left to check is signed off.
    """
    comps = [c for c in round_components(conn, round_id) if markable(c)]
    teams = [get_team(conn, team_id)] if team_id else active_teams(conn)
    for team in teams:
        answers = team_answers(conn, team["id"], round_id)
        for c in comps:
            existing = conn.execute("SELECT auto FROM marks WHERE team_id = ? AND component_id = ?",
                                    (team["id"], c["id"])).fetchone()
            if existing and not existing["auto"]:
                continue
            given = answers.get(c["id"], {}).get("value", "")
            if c["type"] == "fact_fiction":
                points = c["points"] if given == c["answer"] else 0
            elif not given:
                points = 0
            elif matching.matches(given, c["answer"], c["accepted"]):
                points = c["points"]
            else:
                conn.execute("DELETE FROM marks WHERE team_id = ? AND component_id = ?", (team["id"], c["id"]))
                continue
            conn.execute("INSERT INTO marks (team_id, component_id, points, auto, marked_by, marked_at) "
                         "VALUES (?, ?, ?, 1, 'auto', ?) ON CONFLICT(team_id, component_id) DO UPDATE SET "
                         "points = excluded.points, auto = 1, marked_by = 'auto', marked_at = excluded.marked_at",
                         (team["id"], c["id"], points, db.now()))
        if comps:
            sign_off_if_complete(conn, team["id"], round_id)


def sign_off_if_complete(conn, team_id, round_id):
    if not team_round(conn, team_id, round_id)["reopened"] and not missing_marks(conn, team_id, round_id):
        _upsert_team_round(conn, team_id, round_id, marked=1, marked_at=db.now())


def to_check(conn, round_id) -> list[dict]:
    """Typed answers nobody has marked, the same answer from several teams together. Reopened teams wait."""
    found = []
    teams = [t for t in active_teams(conn) if not team_round(conn, t["id"], round_id)["reopened"]]
    answers = {t["id"]: team_answers(conn, t["id"], round_id) for t in teams}
    missing = {t["id"]: set(missing_marks(conn, t["id"], round_id)) for t in teams}
    for c in round_components(conn, round_id):
        groups = []
        for t in teams:
            given = answers[t["id"]].get(c["id"], {}).get("value", "")
            if not given or c["id"] not in missing[t["id"]]:
                continue
            group = next((g for g in groups if matching.same(g["value"], given)), None)
            if group:
                group["teams"].append(t["id"])
            else:
                groups.append({"component_id": c["id"], "value": given, "teams": [t["id"]]})
        found += groups
    return found


def near_matches(conn, round_id) -> list[dict]:
    """Answers accepted automatically although the spelling differs, so the scorer can look them over."""
    return [{"component_id": r["component_id"], "team_id": r["team_id"], "value": r["value"]}
            for r in conn.execute(
                "SELECT a.*, c.answer, c.accepted FROM marks m JOIN answers a ON a.team_id = m.team_id AND "
                "a.component_id = m.component_id JOIN components c ON c.id = m.component_id "
                "JOIN questions q ON q.id = c.question_id JOIN teams t ON t.id = m.team_id WHERE q.round_id = ? "
                "AND m.auto = 1 AND m.points > 0 AND q.type != 'fact_fiction' AND t.active = 1 "
                "ORDER BY q.position, c.position, t.position", (round_id,))
            if not matching.exact(r["value"], r["answer"], r["accepted"])]


def mark_same(conn, round_id, component_id, value, points, actor) -> list[int]:
    """Give every unchecked team with this answer the same mark."""
    group = next((g for g in to_check(conn, round_id)
                  if g["component_id"] == component_id and matching.same(g["value"], value)), None)
    if group is None:
        raise Conflict("That answer has already been marked")
    for team_id in group["teams"]:
        set_mark(conn, team_id, component_id, points, actor)
    return group["teams"]


def allowed_points(comp):
    steps = round(comp["points"] / comp["step"])
    return [round(i * comp["step"], 4) for i in range(steps + 1)]


def set_mark(conn, team_id, component_id, points, actor) -> dict:
    comp = conn.execute("SELECT c.*, q.round_id, q.type FROM components c JOIN questions q ON q.id = c.question_id "
                        "WHERE c.id = ?", (component_id,)).fetchone()
    if comp is None:
        raise NotFound("No such answer field")
    get_team(conn, team_id)
    rnd = get_round(conn, comp["round_id"])
    if rnd["state"] not in MARKABLE_STATES:
        raise Conflict("Marks can only be changed once a round is locked and before it is finished")
    if not markable(comp):
        raise Conflict("This field isn't marked")
    if not isinstance(points, (int, float)) or isinstance(points, bool) or \
            not any(abs(points - p) < 1e-9 for p in allowed_points(comp)):
        raise QuizError("Points must be one of " + ", ".join(f"{p:g}" for p in allowed_points(comp)))
    old = conn.execute("SELECT points FROM marks WHERE team_id = ? AND component_id = ?",
                       (team_id, component_id)).fetchone()
    conn.execute("INSERT INTO marks (team_id, component_id, points, auto, marked_by, marked_at) "
                 "VALUES (?, ?, ?, 0, ?, ?) ON CONFLICT(team_id, component_id) DO UPDATE SET "
                 "points = excluded.points, auto = 0, marked_by = excluded.marked_by, marked_at = excluded.marked_at",
                 (team_id, component_id, float(points), actor, db.now()))
    before = "unmarked" if old is None else f"{old['points']:g}"
    audit(conn, actor, "mark", team_id=team_id, round_id=rnd["id"],
          detail=f"field {component_id}: {before} -> {float(points):g}")
    if old is None:
        sign_off_if_complete(conn, team_id, rnd["id"])
    return {"round_id": rnd["id"], "points": float(points)}


def missing_marks(conn, team_id, round_id):
    return [c["id"] for c in round_components(conn, round_id) if markable(c) and conn.execute(
        "SELECT 1 FROM marks WHERE team_id = ? AND component_id = ?", (team_id, c["id"])).fetchone() is None]


def set_team_marked(conn, team_id, round_id, marked, actor):
    rnd = get_round(conn, round_id)
    team = get_team(conn, team_id)
    if rnd["state"] not in MARKABLE_STATES:
        raise Conflict("This round isn't being scored")
    if marked:
        if team_round(conn, team_id, round_id)["reopened"]:
            raise Conflict(f"{team['name']} is reopened in this round: it can be marked once locked again")
        missing = missing_marks(conn, team_id, round_id)
        if missing:
            raise Conflict(f"{len(missing)} answer field(s) still need a mark")
    _upsert_team_round(conn, team_id, round_id, marked=int(bool(marked)), marked_at=db.now() if marked else None)
    audit(conn, actor, "team marked complete" if marked else "team marked unfinished", team_id=team_id,
          round_id=round_id, detail=rnd["title"])


def set_note(conn, team_id, round_id, note, actor):
    if not isinstance(note, str) or len(note) > 500:
        raise QuizError("Notes are limited to 500 characters")
    get_round(conn, round_id)
    get_team(conn, team_id)
    _upsert_team_round(conn, team_id, round_id, note=note.strip())


def team_is_marked(conn, team_id, round_id) -> bool:
    if not any(markable(c) for c in round_components(conn, round_id)):
        return True
    return bool(team_round(conn, team_id, round_id)["marked"])


def draft_points(conn, team_id, round_id) -> float:
    return conn.execute(
        "SELECT COALESCE(SUM(m.points), 0) FROM marks m JOIN components c ON c.id = m.component_id "
        "JOIN questions q ON q.id = c.question_id WHERE m.team_id = ? AND q.round_id = ?",
        (team_id, round_id)).fetchone()[0]


# ---- tie-breaker -------------------------------------------------------------------------------

def tiebreak_component(conn):
    return conn.execute("SELECT c.*, q.round_id FROM components c JOIN questions q ON q.id = c.question_id "
                        "JOIN rounds r ON r.id = q.round_id WHERE q.type = 'tiebreaker' AND r.enabled = 1").fetchone()


def tiebreak_results(conn):
    """Every active team's tie-breaker answer and its distance from the correct figure, closest first."""
    comp = tiebreak_component(conn)
    if comp is None:
        return None
    rows = []
    for team in active_teams(conn):
        a = conn.execute("SELECT value FROM answers WHERE team_id = ? AND component_id = ?",
                         (team["id"], comp["id"])).fetchone()
        answer = a["value"] if a else None
        rows.append({"team_id": team["id"], "name": team["name"], "answer": answer,
                     "distance": tiebreak_distance(answer, comp["answer"])})
    rows.sort(key=lambda r: (r["distance"] is None, r["distance"] or 0, r["name"].lower()))
    return {"round_id": comp["round_id"], "correct": comp["answer"], "results": rows}


# ---- publishing --------------------------------------------------------------------------------

def latest_snapshot(conn, round_id=None):
    if round_id is None:
        row = conn.execute("SELECT * FROM snapshots ORDER BY id DESC LIMIT 1").fetchone()
    else:
        row = conn.execute("SELECT * FROM snapshots WHERE round_id = ? ORDER BY id DESC LIMIT 1",
                           (round_id,)).fetchone()
    if row is None:
        return None
    return {"id": row["id"], "round_id": row["round_id"], "published_at": row["published_at"],
            **json.loads(row["data"])}


def unmarked_teams(conn, round_id):
    return [t["name"] for t in active_teams(conn) if not team_is_marked(conn, t["id"], round_id)]


def publish_round(conn, round_id, allow_unmarked=False, actor="host") -> dict:
    """Freeze the round's marks into a snapshot and work out the new leaderboard from snapshots only."""
    rnd = get_round(conn, round_id)
    _require_state(rnd, "LOCKED", "SCORING", "PUBLISHED")
    reopened = reopened_teams(conn, round_id)
    if reopened:
        raise Conflict("Lock the round again for " + ", ".join(t["name"] for t in reopened) + " first")
    unmarked = unmarked_teams(conn, round_id)
    if unmarked and not allow_unmarked:
        raise Conflict("Not every team is marked: " + ", ".join(unmarked))

    teams = active_teams(conn)
    names = {t["id"]: t["name"] for t in teams}
    marks = {}
    for t in teams:
        marks[t["id"]] = {str(r["component_id"]): r["points"] for r in conn.execute(
            "SELECT m.component_id, m.points FROM marks m JOIN components c ON c.id = m.component_id "
            "JOIN questions q ON q.id = c.question_id WHERE m.team_id = ? AND q.round_id = ?", (t["id"], round_id))}
    data = {
        "round_title": rnd["title"],
        "counts_in_total": bool(rnd["counts_in_total"]),
        "teams": {str(t): {"points": sum(m.values()), "marks": m} for t, m in marks.items()},
    }
    tb = tiebreak_results(conn)
    if tb and tb["round_id"] == round_id:
        data["tiebreak"] = {"correct": tb["correct"],
                            "teams": {str(r["team_id"]): {"answer": r["answer"], "distance": r["distance"]}
                                      for r in tb["results"]}}

    # Totals from the latest snapshot of every counting round, with this round's new one in place.
    totals = {t: 0.0 for t in names}
    distances = None
    published_rounds = conn.execute("SELECT DISTINCT round_id FROM snapshots").fetchall()
    round_ids = {r["round_id"] for r in published_rounds} | {round_id}
    for rid in round_ids:
        snap = data if rid == round_id else latest_snapshot(conn, rid)
        if snap.get("counts_in_total"):
            for t in totals:
                totals[t] += snap["teams"].get(str(t), {}).get("points", 0)
        if snap.get("tiebreak"):
            distances = {t: snap["tiebreak"]["teams"].get(str(t), {}).get("distance") for t in names}

    previous = latest_snapshot(conn)
    prev_rank = {row["team_id"]: row["rank"] for row in previous["leaderboard"]} if previous else {}
    board = leaderboard(totals, names, distances)
    for row in board:
        row["round_points"] = data["teams"][str(row["team_id"])]["points"] if rnd["counts_in_total"] else None
        row["previous_rank"] = prev_rank.get(row["team_id"])
        row["movement"] = None if row["previous_rank"] is None else row["previous_rank"] - row["rank"]
    data["leaderboard"] = board

    published_at = db.now()
    snap_id = conn.execute("INSERT INTO snapshots (round_id, published_at, data) VALUES (?, ?, ?)",
                           (round_id, published_at, json.dumps(data))).lastrowid
    first = rnd["state"] != "PUBLISHED"
    conn.execute("UPDATE rounds SET state = 'PUBLISHED', published_at = ? WHERE id = ?", (published_at, round_id))
    audit(conn, actor, "publish scores" if first else "republish scores", round_id=round_id,
          detail=rnd["title"] + (f" (unmarked: {', '.join(unmarked)})" if unmarked else ""))
    final = db.get_settings(conn)["display_final"] != "1" and final_ready(conn)
    if final:
        start_final(conn, actor, detail="automatically, after the last round was published")
    start_reveal(conn, actor)
    return {"snapshot_id": snap_id, "unmarked": unmarked, "final": final}


def reset_quiz(conn, actor="host"):
    """Clear every answer, mark and result and put all rounds back to WAITING. Content and teams stay."""
    for table in ("answers", "marks", "team_rounds", "snapshots"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("UPDATE rounds SET state = 'WAITING', opened_at = NULL, locked_at = NULL, published_at = NULL")
    db.set_setting(conn, "display_final", 0)
    db.set_setting(conn, "final_at", "")
    db.set_setting(conn, "reveal_at", "")
    db.set_setting(conn, "slide", "")
    audit(conn, actor, "reset quiz")


# ---- standings reveal --------------------------------------------------------------------------
# Each time scores are published the display fades the teams in one at a time, the table row, podium
# name and character together: from the bottom of the table up, the leader last and a little sooner
# than the rest. The very first standings of a quiz introduce the characters instead: teams below the
# podium, then Father Christmas, the Elf and John McClane in that order. Team pages hold back positions
# until it's over.

INTRO_ORDER = ("santa", "elf", "mcclane")
REVEAL_FIRST_AT = 1000   # first team
REVEAL_GAP = 2500        # between teams
REVEAL_LAST_GAP = 2000   # before the last team (the leader), a touch quicker
REVEAL_SETTLE = 1500     # after the last team appears


def reveal_plan(board, intro=False) -> dict:
    """board: rows with rank, name and mascot, best first. One team at a time, even when level on points."""
    order = list(reversed(board))   # bottom of the table first
    if intro:
        below = list(reversed(board[PODIUM_PLACES:]))
        podium = list(reversed(board[:PODIUM_PLACES]))
        order = below + sorted(podium, key=lambda r: INTRO_ORDER.index(r["mascot"])
                               if r["mascot"] in INTRO_ORDER else len(INTRO_ORDER))
    steps, at = [], REVEAL_FIRST_AT
    for i, row in enumerate(order):
        if i:
            at += REVEAL_LAST_GAP if i == len(order) - 1 else REVEAL_GAP
        steps.append({"names": [row["name"]], "at": at})
    return {"intro": intro, "steps": steps, "done_at": (steps[-1]["at"] if steps else 0) + REVEAL_SETTLE}


def reveal_state(conn, board):
    """The reveal's plan and how far into it we are while it plays; None when nothing is playing."""
    started_at = db.get_settings(conn).get("reveal_at") or ""
    try:
        started = datetime.fromisoformat(started_at)
    except ValueError:
        return None
    if not board:
        return None
    elapsed = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    first = conn.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0] == 1
    plan = reveal_plan(board, intro=first)
    if not 0 <= elapsed < plan["done_at"]:
        return None
    return {**plan, "started": started_at, "elapsed": elapsed}


def start_reveal(conn, actor="host", detail=""):
    db.set_setting(conn, "reveal_at", db.now())
    db.set_setting(conn, "slide", "")      # published standings take over from a question or answer slide
    if detail:
        audit(conn, actor, "replay the standings", detail=detail)


# ---- final standings ---------------------------------------------------------------------------
# When the last round is published the display reveals the final standings by itself: teams below the
# podium first, then the podium from third place up, the winner last with the trophy. Times are
# milliseconds from the start; the display follows this plan, and team pages hold back positions
# until it ends so a phone doesn't give the winner away first.

PODIUM_PLACES = 3
FINAL_OTHERS_AT = 1200       # teams below the podium
FINAL_FIRST_STEP_AT = 2500   # lowest podium place
FINAL_STEP_GAP = 3500        # between podium places
FINAL_WINNER_PAUSE = 1000    # extra suspense before the winner
FINAL_SETTLE = 3000          # trophy and winner's name after the winner lands


def final_plan(board) -> dict:
    """When each podium place appears, and when the whole reveal is over."""
    ranks = []
    for row in board[:PODIUM_PLACES]:
        if row["rank"] not in ranks:
            ranks.append(row["rank"])
    steps, at = [], FINAL_FIRST_STEP_AT
    for i, rank in enumerate(reversed(ranks)):
        if i and rank == ranks[0]:
            at += FINAL_WINNER_PAUSE
        steps.append({"rank": rank, "at": at})
        at += FINAL_STEP_GAP
    done = (steps[-1]["at"] if steps else 0) + FINAL_SETTLE
    return {"others_at": FINAL_OTHERS_AT, "steps": steps, "done_at": done}


def final_state(conn):
    """None unless the display shows the final standings; else the plan and how far into it we are."""
    settings = db.get_settings(conn)
    snap = latest_snapshot(conn)
    if settings.get("display_final") != "1" or snap is None:
        return None
    plan = final_plan(snap["leaderboard"])
    try:
        started = datetime.fromisoformat(settings.get("final_at") or "")
        elapsed = int((datetime.now(timezone.utc) - started).total_seconds() * 1000)
    except ValueError:
        elapsed = plan["done_at"]   # no start time: show the finished result
    return {**plan, "started": settings.get("final_at") or "", "elapsed": max(elapsed, 0),
            "running": 0 <= elapsed < plan["done_at"]}


def final_ready(conn) -> bool:
    """Every counting round is published, and so is the tie-breaker unless the standings have no tie."""
    rounds = conn.execute("SELECT id, state, counts_in_total FROM rounds WHERE enabled = 1").fetchall()
    done = ("PUBLISHED", "FINISHED")
    if not any(r["state"] in done for r in rounds):
        return False
    if any(r["counts_in_total"] and r["state"] not in done for r in rounds):
        return False
    tb = tiebreak_component(conn)
    tb_round = next((r for r in rounds if tb and r["id"] == tb["round_id"]), None)
    if tb_round is None or tb_round["state"] in done:
        return True
    ranks = [row["rank"] for row in latest_snapshot(conn)["leaderboard"]]
    return len(ranks) == len(set(ranks))


def start_final(conn, actor="host", detail=""):
    db.set_setting(conn, "slide", "")      # the standings are what should be on screen now
    db.set_setting(conn, "display_final", 1)
    db.set_setting(conn, "final_at", db.now())
    audit(conn, actor, "show final standings", detail=detail)


def stop_final(conn, actor="host"):
    db.set_setting(conn, "display_final", 0)
    db.set_setting(conn, "final_at", "")
    audit(conn, actor, "show round standings")
