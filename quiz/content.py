"""Quiz content: the JSON configuration format, import/export and the admin editing rules."""

import json
import re
import secrets
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import db, media
from .errors import Conflict, NotFound, QuizError
from .security import generate_pin, hash_secret

FORMAT = "christmasquiz/1"
QUESTION_TYPES = ("text", "multi_text", "fact_fiction", "tiebreaker")
FACT_FICTION = ("FACT", "FICTION")
# Characters that stand on the scoreboard podium, one per team. Teams without a choice take them in turn.
MASCOTS = {"santa": "Father Christmas", "elf": "Elf", "mcclane": "John McClane"}
Mascot = Literal["santa", "elf", "mcclane"]

SLUG_RE = r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$"


class Component(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = Field(min_length=1, max_length=80, description="Field label shown to teams, e.g. 'Song title'.")
    points: float = Field(ge=0, le=100, description="Maximum points for this field.")
    step: Optional[float] = Field(default=None, gt=0, le=100,
                                  description="Scoring increment. 0.5 on a 1-point field allows 0, 0.5 and 1.")
    answer: str = Field(default="", max_length=500, description="Correct answer. Never shown to teams.")
    accepted: list[str] = Field(default_factory=list, max_length=50, description="Other answers to accept.")

    @field_validator("label", "answer")
    @classmethod
    def _strip(cls, v):
        return v.strip()

    @field_validator("accepted")
    @classmethod
    def _variants(cls, v):
        v = [s.strip() for s in v if s.strip()]
        if any(len(s) > 200 for s in v):
            raise ValueError("each accepted answer must be 200 characters or fewer")
        return v


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["text", "multi_text", "fact_fiction", "tiebreaker"]
    prompt: str = Field(default="", max_length=1000,
                        description="Question text. Shown to teams only when show_question_text is on.")
    components: Optional[list[Component]] = Field(default=None, max_length=10,
                                                  description="Answer fields. Optional for text, fact_fiction and "
                                                              "tiebreaker questions; required for multi_text.")
    image: Optional[str] = Field(default=None, pattern=media.NAME_RE,
                                 description="Picture for the display, as exported. Must already be on the server.")
    audio: Optional[str] = Field(default=None, pattern=media.NAME_RE,
                                 description="Sound clip for the display, as exported. Must already be on the server.")

    @model_validator(mode="after")
    def _check_type(self):
        comps = self.components
        if self.type == "text":
            comps = comps or [Component(label="Answer", points=1)]
            if len(comps) != 1:
                raise ValueError("a text question has exactly one answer field (use multi_text for more)")
        elif self.type == "multi_text":
            if not comps or len(comps) < 2:
                raise ValueError("a multi_text question needs at least two answer fields")
        elif self.type == "fact_fiction":
            comps = comps or [Component(label="Fact or fiction", points=1, answer="")]
            if len(comps) != 1:
                raise ValueError("a fact_fiction question has exactly one answer field")
            c = comps[0]
            c.answer = c.answer.upper()
            if c.answer not in FACT_FICTION:
                raise ValueError("a fact_fiction answer must be FACT or FICTION")
            c.accepted = []
            c.step = c.points or 1
        elif self.type == "tiebreaker":
            comps = comps or [Component(label="Your answer", points=0)]
            if len(comps) != 1:
                raise ValueError("a tiebreaker question has exactly one answer field")
            c = comps[0]
            if c.points != 0:
                raise ValueError("a tiebreaker scores no points (points must be 0)")
            try:
                float(c.answer)
            except ValueError:
                raise ValueError("a tiebreaker answer must be a number") from None
            c.step = 1
        for c in comps:
            if c.step is None:
                c.step = 0.5 if c.points else 1
            if c.points and abs(c.points / c.step - round(c.points / c.step)) > 1e-9:
                raise ValueError(f"'{c.label}': points ({c.points:g}) must be a whole number of steps ({c.step:g})")
        self.components = comps
        return self


class Round(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    counts_in_total: bool = Field(default=True, description="False for a tie-breaker round.")
    questions: list[Question] = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def _strip(cls, v):
        return v.strip()

    @model_validator(mode="after")
    def _tiebreak_round(self):
        has_tiebreak = any(q.type == "tiebreaker" for q in self.questions)
        if has_tiebreak and self.counts_in_total:
            raise ValueError(f"round '{self.title}': a round with a tiebreaker must have counts_in_total false")
        return self


class Team(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    slug: Optional[str] = Field(default=None, pattern=SLUG_RE, description="Used in the team's address.")
    active: bool = True
    pin: Optional[str] = Field(default=None, pattern=r"^\d{4,8}$",
                               description="4-8 digits. Leave out to keep a team's PIN or have one generated.")
    mascot: Optional[Mascot] = Field(default=None, description="Podium character: " + ", ".join(
        f"{k} ({v})" for k, v in MASCOTS.items()) + ". Leave out to keep the current one or use the default.")

    @field_validator("name")
    @classmethod
    def _strip(cls, v):
        return v.strip()


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    show_question_text: bool = False
    closed_text: str = Field(default=db.DEFAULT_SETTINGS["closed_text"], min_length=1, max_length=200)
    team_waiting_text: str = Field(default=db.DEFAULT_SETTINGS["team_waiting_text"], min_length=1, max_length=200)
    display_waiting_text: str = Field(default=db.DEFAULT_SETTINGS["display_waiting_text"], min_length=1,
                                      max_length=200)


class QuizConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", title="Christmas quiz configuration")

    format: Literal["christmasquiz/1"]
    title: str = Field(min_length=1, max_length=100)
    settings: Settings = Field(default_factory=Settings)
    teams: Optional[list[Team]] = Field(default=None, max_length=100,
                                        description="Leave out to keep the current teams.")
    rounds: list[Round] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def _whole_quiz(self):
        tiebreaks = sum(q.type == "tiebreaker" for r in self.rounds for q in r.questions)
        if tiebreaks > 1:
            raise ValueError("only one tiebreaker question is allowed")
        if self.teams:
            slugs = [t.slug or slugify(t.name) for t in self.teams]
            dupes = sorted({s for s in slugs if slugs.count(s) > 1})
            if dupes:
                raise ValueError("team slugs must be unique: " + ", ".join(dupes))
        return self


def slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-")
    return slug or "team"


def validation_errors(exc) -> list:
    out = []
    for err in exc.errors():
        where = ".".join(str(p) for p in err["loc"])
        msg = err["msg"].removeprefix("Value error, ")
        out.append(f"{where}: {msg}" if where else msg)
    return out


def summarise(cfg: QuizConfig) -> dict:
    return {
        "title": cfg.title,
        "teams": None if cfg.teams is None else len(cfg.teams),
        "rounds": [{"title": r.title, "questions": len(r.questions),
                    "points": sum(c.points for q in r.questions for c in q.components) if r.counts_in_total else 0}
                   for r in cfg.rounds],
        "total_points": sum(c.points for r in cfg.rounds if r.counts_in_total for q in r.questions
                            for c in q.components),
    }


def has_results(conn) -> bool:
    return bool(conn.execute("SELECT EXISTS(SELECT 1 FROM answers) OR EXISTS(SELECT 1 FROM marks) "
                             "OR EXISTS(SELECT 1 FROM snapshots)").fetchone()[0])


def import_config(conn, cfg: QuizConfig, clear_results=False) -> dict:
    """Replace the quiz content. Call inside a transaction. Returns PINs that were generated."""
    if has_results(conn) and not clear_results:
        raise Conflict("The quiz already has answers or scores. Importing replaces them: confirm clearing them first.")
    conn.execute("DELETE FROM answers")
    conn.execute("DELETE FROM marks")
    conn.execute("DELETE FROM team_rounds")
    conn.execute("DELETE FROM snapshots")
    conn.execute("DELETE FROM rounds")
    db.set_setting(conn, "title", cfg.title)
    db.set_setting(conn, "show_question_text", int(cfg.settings.show_question_text))
    db.set_setting(conn, "closed_text", cfg.settings.closed_text)
    db.set_setting(conn, "team_waiting_text", cfg.settings.team_waiting_text)
    db.set_setting(conn, "display_waiting_text", cfg.settings.display_waiting_text)
    db.set_setting(conn, "display_final", 0)
    db.set_setting(conn, "final_at", "")
    db.set_setting(conn, "reveal_at", "")
    db.set_setting(conn, "slide", "")

    new_pins = {}
    if cfg.teams is not None:
        old = {r["slug"]: r["pin_hash"] for r in conn.execute("SELECT slug, pin_hash FROM teams")}
        old_mascots = {r["slug"]: r["mascot"] for r in conn.execute("SELECT slug, mascot FROM teams")}
        old_links = {r["slug"]: r["join_nonce"] for r in conn.execute("SELECT slug, join_nonce FROM teams")}
        conn.execute("DELETE FROM teams")
        for pos, team in enumerate(cfg.teams, 1):
            slug = team.slug or slugify(team.name)
            if team.pin:
                pin_hash = hash_secret(team.pin)
            elif old.get(slug):
                pin_hash = old[slug]   # re-importing an edited file keeps existing PINs
            else:
                pin = generate_pin()
                new_pins[slug] = {"name": team.name, "pin": pin}
                pin_hash = hash_secret(pin)
            conn.execute("INSERT INTO teams (slug, name, pin_hash, active, position, created_at, mascot, join_nonce) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                         (slug, team.name, pin_hash, int(team.active), pos, db.now(),
                          team.mascot or old_mascots.get(slug), old_links.get(slug, secrets.token_hex(8))))

    for pos, rnd in enumerate(cfg.rounds, 1):
        cur = conn.execute("INSERT INTO rounds (position, title, enabled, counts_in_total) VALUES (?, ?, ?, ?)",
                           (pos, rnd.title, int(rnd.enabled), int(rnd.counts_in_total)))
        for qpos, q in enumerate(rnd.questions, 1):
            _insert_question(conn, cur.lastrowid, qpos, q)
    return new_pins


def missing_media(conn, cfg: QuizConfig) -> int:
    """Pictures and clips the file names that aren't on this server: they are left out of an import."""
    return sum(1 for r in cfg.rounds for q in r.questions for kind in media.KINDS
               if getattr(q, kind) and not media.known(conn, getattr(q, kind), kind))


def _insert_question(conn, round_id, position, q: Question):
    files = [getattr(q, kind) if media.known(conn, getattr(q, kind), kind) else None for kind in media.KINDS]
    cur = conn.execute("INSERT INTO questions (round_id, position, type, prompt, image, audio) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (round_id, position, q.type, q.prompt, *files))
    for cpos, c in enumerate(q.components, 1):
        conn.execute("INSERT INTO components (question_id, position, label, points, step, answer, accepted) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)",
                     (cur.lastrowid, cpos, c.label, c.points, c.step, c.answer, json.dumps(c.accepted)))
    return cur.lastrowid


def export_config(conn) -> dict:
    settings = db.get_settings(conn)
    content = load_content(conn)
    return {
        "format": FORMAT,
        "title": settings["title"],
        "settings": {
            "show_question_text": settings["show_question_text"] == "1",
            "closed_text": settings["closed_text"],
            "team_waiting_text": settings["team_waiting_text"],
            "display_waiting_text": settings["display_waiting_text"],
        },
        "teams": [{"name": t["name"], "slug": t["slug"], "active": bool(t["active"]),
                   **({"mascot": t["mascot"]} if t["mascot"] else {})}
                  for t in conn.execute("SELECT * FROM teams ORDER BY position")],
        "rounds": [{
            "title": r["title"], "enabled": r["enabled"], "counts_in_total": r["counts_in_total"],
            "questions": [{
                "type": q["type"], "prompt": q["prompt"], **{k: q[k] for k in media.KINDS if q[k]},
                "components": [{k: c[k] for k in ("label", "points", "step", "answer", "accepted")}
                               for c in q["components"]],
            } for q in r["questions"]],
        } for r in content],
    }


def load_content(conn, round_id=None) -> list:
    """Rounds with their questions and components (answers included: never send this to teams)."""
    where, args = ("WHERE id = ?", (round_id,)) if round_id else ("", ())
    rounds = [dict(r) for r in conn.execute(f"SELECT * FROM rounds {where} ORDER BY position", args)]
    for r in rounds:
        r["enabled"] = bool(r["enabled"])
        r["counts_in_total"] = bool(r["counts_in_total"])
        r["questions"] = [dict(q) for q in conn.execute(
            "SELECT * FROM questions WHERE round_id = ? ORDER BY position", (r["id"],))]
        for number, q in enumerate(r["questions"], 1):
            q["number"] = number
            q["components"] = [dict(c) for c in conn.execute(
                "SELECT * FROM components WHERE question_id = ? ORDER BY position", (q["id"],))]
            for c in q["components"]:
                c["accepted"] = json.loads(c["accepted"])
        r["points"] = sum(c["points"] for q in r["questions"] for c in q["components"])
    return rounds


# ---- admin editing -----------------------------------------------------------------------------

def _round(conn, round_id):
    row = conn.execute("SELECT * FROM rounds WHERE id = ?", (round_id,)).fetchone()
    if row is None:
        raise NotFound("No such round")
    return row


def round_has_answers(conn, round_id) -> bool:
    return bool(conn.execute(
        "SELECT EXISTS(SELECT 1 FROM answers a JOIN components c ON c.id = a.component_id "
        "JOIN questions q ON q.id = c.question_id WHERE q.round_id = ?)", (round_id,)).fetchone()[0])


def structure_editable(conn, round_id) -> bool:
    """Questions can be added, removed or re-pointed only before a round has been opened."""
    return _round(conn, round_id)["state"] == "WAITING" and not round_has_answers(conn, round_id)


def _check_tiebreak(conn, q: Question, exclude_question=None):
    if q.type != "tiebreaker":
        return
    n = conn.execute("SELECT COUNT(*) FROM questions WHERE type = 'tiebreaker' AND id IS NOT ?",
                     (exclude_question,)).fetchone()[0]
    if n:
        raise Conflict("There is already a tiebreaker question")


def create_round(conn, title, counts_in_total=True) -> int:
    title = title.strip()
    if not title or len(title) > 100:
        raise QuizError("Round title must be 1-100 characters")
    pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM rounds").fetchone()[0]
    return conn.execute("INSERT INTO rounds (position, title, counts_in_total) VALUES (?, ?, ?)",
                        (pos, title, int(counts_in_total))).lastrowid


def update_round(conn, round_id, title=None, enabled=None, counts_in_total=None):
    r = _round(conn, round_id)
    if title is not None:
        title = title.strip()
        if not title or len(title) > 100:
            raise QuizError("Round title must be 1-100 characters")
        conn.execute("UPDATE rounds SET title = ? WHERE id = ?", (title, round_id))
    if enabled is not None and bool(enabled) != bool(r["enabled"]):
        if r["state"] != "WAITING":
            raise Conflict("Only a round that hasn't been opened can be enabled or disabled")
        conn.execute("UPDATE rounds SET enabled = ? WHERE id = ?", (int(enabled), round_id))
    if counts_in_total is not None and bool(counts_in_total) != bool(r["counts_in_total"]):
        if not structure_editable(conn, round_id):
            raise Conflict("This round has started: whether it counts can't be changed now")
        has_tb = conn.execute("SELECT EXISTS(SELECT 1 FROM questions WHERE round_id = ? AND type = 'tiebreaker')",
                              (round_id,)).fetchone()[0]
        if counts_in_total and has_tb:
            raise Conflict("A round with a tiebreaker can't count towards the total")
        conn.execute("UPDATE rounds SET counts_in_total = ? WHERE id = ?", (int(counts_in_total), round_id))


def delete_round(conn, round_id):
    if not structure_editable(conn, round_id):
        raise Conflict("This round has started and can't be deleted (reset the quiz first)")
    conn.execute("DELETE FROM rounds WHERE id = ?", (round_id,))
    _renumber(conn, "rounds")


def move(conn, table, item_id, direction, scope_column=None):
    """Swap an item with its neighbour. table is one of our own table names, never user input."""
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (item_id,)).fetchone()
    if row is None:
        raise NotFound("Not found")
    scope = f"AND {scope_column} = {int(row[scope_column])}" if scope_column else ""
    op, order = ("<", "DESC") if direction == "up" else (">", "ASC")
    other = conn.execute(f"SELECT id, position FROM {table} WHERE position {op} ? {scope} "
                         f"ORDER BY position {order} LIMIT 1", (row["position"],)).fetchone()
    if other:
        conn.execute(f"UPDATE {table} SET position = ? WHERE id = ?", (other["position"], item_id))
        conn.execute(f"UPDATE {table} SET position = ? WHERE id = ?", (row["position"], other["id"]))


def _renumber(conn, table, scope_column=None, scope_value=None):
    where, args = (f"WHERE {scope_column} = ?", (scope_value,)) if scope_column else ("", ())
    ids = [r["id"] for r in conn.execute(f"SELECT id FROM {table} {where} ORDER BY position", args)]
    for pos, item_id in enumerate(ids, 1):
        conn.execute(f"UPDATE {table} SET position = ? WHERE id = ?", (pos, item_id))


def create_question(conn, round_id, q: Question) -> int:
    r = _round(conn, round_id)
    if not structure_editable(conn, round_id):
        raise Conflict("This round has started: questions can't be added now")
    if q.type == "tiebreaker" and r["counts_in_total"]:
        raise Conflict("Put the tiebreaker in a round that doesn't count towards the total")
    _check_tiebreak(conn, q)
    pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM questions WHERE round_id = ?",
                       (round_id,)).fetchone()[0]
    return _insert_question(conn, round_id, pos, q)


def update_question(conn, question_id, q: Question):
    row = conn.execute("SELECT * FROM questions WHERE id = ?", (question_id,)).fetchone()
    if row is None:
        raise NotFound("No such question")
    comps = conn.execute("SELECT * FROM components WHERE question_id = ? ORDER BY position", (question_id,)).fetchall()
    if structure_editable(conn, row["round_id"]):
        r = _round(conn, row["round_id"])
        if q.type == "tiebreaker" and r["counts_in_total"]:
            raise Conflict("Put the tiebreaker in a round that doesn't count towards the total")
        _check_tiebreak(conn, q, exclude_question=question_id)
        conn.execute("UPDATE questions SET type = ?, prompt = ? WHERE id = ?", (q.type, q.prompt, question_id))
        conn.execute("DELETE FROM components WHERE question_id = ?", (question_id,))
        for cpos, c in enumerate(q.components, 1):
            conn.execute("INSERT INTO components (question_id, position, label, points, step, answer, accepted) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (question_id, cpos, c.label, c.points, c.step, c.answer, json.dumps(c.accepted)))
        return
    # Started: wording, labels and answers can still be corrected; the shape and scoring can't.
    same_shape = q.type == row["type"] and len(q.components) == len(comps) and all(
        c.points == old["points"] and c.step == old["step"] for c, old in zip(q.components, comps))
    if not same_shape:
        raise Conflict("This round has started: only wording, labels and answers can be changed")
    conn.execute("UPDATE questions SET prompt = ? WHERE id = ?", (q.prompt, question_id))
    for c, old in zip(q.components, comps):
        conn.execute("UPDATE components SET label = ?, answer = ?, accepted = ? WHERE id = ?",
                     (c.label, c.answer, json.dumps(c.accepted), old["id"]))


def delete_question(conn, question_id):
    row = conn.execute("SELECT round_id FROM questions WHERE id = ?", (question_id,)).fetchone()
    if row is None:
        raise NotFound("No such question")
    if not structure_editable(conn, row["round_id"]):
        raise Conflict("This round has started: questions can't be removed now")
    conn.execute("DELETE FROM questions WHERE id = ?", (question_id,))
    _renumber(conn, "questions", "round_id", row["round_id"])


def create_team(conn, name, slug=None, pin=None) -> tuple:
    team = Team(name=name, slug=slug or None, pin=pin or None)
    slug = team.slug or slugify(team.name)
    if conn.execute("SELECT 1 FROM teams WHERE slug = ?", (slug,)).fetchone():
        raise Conflict(f"A team already uses the address '{slug}'")
    pin = team.pin or generate_pin()
    pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 FROM teams").fetchone()[0]
    team_id = conn.execute("INSERT INTO teams (slug, name, pin_hash, active, position, created_at, join_nonce) "
                           "VALUES (?, ?, ?, 1, ?, ?, ?)", (slug, team.name, hash_secret(pin), pos, db.now(),
                                                            secrets.token_hex(8))).lastrowid
    return team_id, pin


def team_mascots(conn) -> dict:
    """Every team's podium character: its own choice, or the default for its place in the list."""
    order = list(MASCOTS)
    return {t["id"]: t["mascot"] if t["mascot"] in MASCOTS else order[i % len(order)]
            for i, t in enumerate(conn.execute("SELECT id, mascot FROM teams ORDER BY position"))}


def update_team(conn, team_id, name=None, active=None, mascot=None):
    if conn.execute("SELECT 1 FROM teams WHERE id = ?", (team_id,)).fetchone() is None:
        raise NotFound("No such team")
    if mascot is not None:
        if mascot not in MASCOTS:
            raise QuizError("Unknown character")
        conn.execute("UPDATE teams SET mascot = ? WHERE id = ?", (mascot, team_id))
    if name is not None:
        name = Team(name=name).name
        conn.execute("UPDATE teams SET name = ? WHERE id = ?", (name, team_id))
    if active is not None:
        conn.execute("UPDATE teams SET active = ? WHERE id = ?", (int(bool(active)), team_id))
        if not active:
            conn.execute("DELETE FROM sessions WHERE team_id = ?", (team_id,))


def set_team_pin(conn, team_id, pin=None) -> str:
    if conn.execute("SELECT 1 FROM teams WHERE id = ?", (team_id,)).fetchone() is None:
        raise NotFound("No such team")
    pin = Team(name="x", pin=pin or None).pin or generate_pin()
    conn.execute("UPDATE teams SET pin_hash = ? WHERE id = ?", (hash_secret(pin), team_id))
    conn.execute("DELETE FROM sessions WHERE team_id = ?", (team_id,))   # signed-in devices must use the new PIN
    return pin


def new_join_link(conn, team_id):
    """End the team's old link and sign out whoever used it."""
    if conn.execute("UPDATE teams SET join_nonce = ? WHERE id = ?", (secrets.token_hex(8), team_id)).rowcount == 0:
        raise NotFound("No such team")
    conn.execute("DELETE FROM sessions WHERE team_id = ?", (team_id,))


def delete_team(conn, team_id):
    if conn.execute("SELECT EXISTS(SELECT 1 FROM answers WHERE team_id = ?) OR "
                    "EXISTS(SELECT 1 FROM marks WHERE team_id = ?)", (team_id, team_id)).fetchone()[0]:
        raise Conflict("This team has answers: disable it instead")
    conn.execute("DELETE FROM teams WHERE id = ?", (team_id,))
    _renumber(conn, "teams")
