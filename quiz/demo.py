"""Public demo: python -m quiz.demo

One page with the host's phone, the big screen and a team's phone side by side. Every visitor gets a quiz of
their own: a copy of a ready-made database under an address nobody can guess, deleted when they stop using it.
The other teams are played by the demo. Nothing here reads or writes a real quiz, and the pages that change
settings, teams or questions, export data or make backups can't be reached.
"""

import asyncio
import json
import logging
import os
import re
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import uvicorn
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, PlainTextResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from . import content, db, game, media, slides
from .app import CSP, HERE, SECURITY_HEADERS, asset_version, create_app
from .config import Settings, load_settings
from .deps import client_ip, origin_ok
from .security import COOKIE_NAMES, create_session

log = logging.getLogger("quiz.demo")
QUIZ = HERE.parent / "sample" / "demo"

MAX_VISITS = 24          # quizzes at once
MAX_PER_ADDRESS = 6      # from one address: an office can share one
IDLE = 30 * 60           # seconds without a press or an answer before a quiz is deleted
LONGEST = 3 * 3600
SPARE_IDLE = 3 * 60      # when the demo is full, a quiz left alone this long makes way
MAX_BODY = 8_000
ANSWER_GAP = 2.5         # seconds between the other teams' answers

# Everything a visitor's pages use. All else (admin, exports, backups, reset, sign-in) is refused.
ALLOWED = {
    "GET": re.compile(r"/(host|display|team/[a-z0-9-]+|api/host/state|api/display/state|api/team/state|api/live/poll"
                      r"|api/scorer/rounds/\d+|api/media/[0-9a-f]{32}\.[a-z0-9]{3,4})"),
    "POST": re.compile(r"/(api/team/answers|api/host/slides/[a-z]+|api/host/display|api/host/display/reveal"
                       r"|api/scorer/rounds/\d+/check)"),
    "websocket": re.compile(r"/api/live/ws"),
}
VISIT_RE = re.compile(r"/s/([0-9a-f]{32})(/.*)")

DEMO_CSP = CSP + "; frame-src 'self'"
HEADERS = {**SECURITY_HEADERS, "Content-Security-Policy": DEMO_CSP, "Cache-Control": "no-store"}


@dataclass
class Visit:
    id: str
    app: object
    folder: Path
    ip: str
    team: str
    rivals: dict                  # (round id) -> [(team id, component id, answer)], taken as each round opens
    cookies: bytes = b""
    started: float = field(default_factory=time.monotonic)
    used: float = field(default_factory=time.monotonic)
    live: set = field(default_factory=set)       # tasks holding a live connection open
    answering: object = None
    left: list = field(default_factory=list)     # answers the other teams still have to enter


class Demo:
    def __init__(self, settings: Settings, quiz: Path = QUIZ):
        self.settings = settings
        self.base = settings.base_path
        self.seed = settings.data_dir / "seed"
        self.folder = settings.data_dir / "visits"
        self.visits = {}
        self.starting = 0
        self.loop = None
        # Only copies live here, so what an earlier run left behind can go.
        shutil.rmtree(self.seed, ignore_errors=True)
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True)
        self._make_seed(quiz)

    def _make_seed(self, quiz):
        data = json.loads((quiz / "quiz.json").read_text())
        files, self.answers = data.pop("files"), data.pop("other_teams")
        path = replace(self.settings, data_dir=self.seed).db_path
        db.migrate(path)
        conn = db.connect(path)
        try:
            with db.transaction(conn):
                content.import_config(conn, content.QuizConfig.model_validate(data))
                db.set_setting(conn, "event_enabled", 1)
                for rnd in content.load_content(conn):
                    for q, name in zip(rnd["questions"], files.get(rnd["title"], [])):
                        kind = media.sniff((quiz / name).read_bytes())[0]
                        media.attach(conn, q["id"], kind, media.store(
                            conn, self.seed / "media", kind, (quiz / name).read_bytes(), name))
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()

    # ---- a visitor's quiz ----

    def _build(self, ip) -> Visit:
        visit_id = secrets.token_hex(16)
        folder = self.folder / visit_id
        folder.mkdir(mode=0o700)
        settings = replace(self.settings, data_dir=folder, base_path=f"{self.base}/s/{visit_id}", backup_keep=3,
                           secret_key=secrets.token_hex(32), host_password_hash="", scorer_password_hash="",
                           display_code_hash="")
        shutil.copyfile(self.seed / "quiz.sqlite3", settings.db_path)
        settings.media_dir.symlink_to(self.seed / "media")
        app = create_app(settings, demo_assets=self.base)
        conn = db.connect(settings.db_path)
        try:
            teams = game.active_teams(conn)
            mine = next(t for t in teams if t["slug"] not in self.answers)
            rivals = {}
            for rnd in content.load_content(conn):
                fields = [c["id"] for q in rnd["questions"] for c in q["components"]]
                # Question by question, as teams answer them.
                rivals[rnd["id"]] = [(t["id"], fields[i], self.answers[t["slug"]][rnd["title"]][i])
                                     for i in range(len(fields)) for t in teams if t["slug"] in self.answers]
            with db.transaction(conn):
                tokens = {role: create_session(conn, settings.secret_key, role, mine["id"] if role == "team" else None)[0]
                          for role in ("team", "host", "display")}
        finally:
            conn.close()
        cookies = "; ".join(f"{COOKIE_NAMES[role]}={token}" for role, token in tokens.items()).encode()
        return Visit(visit_id, app, folder, ip, mine["slug"], rivals, cookies)

    async def start(self, ip) -> Visit:
        """A new quiz, or None when the demo is full of people using theirs."""
        mine = sorted((v for v in self.visits.values() if v.ip == ip), key=lambda v: v.used)
        for visit in mine[:max(len(mine) - MAX_PER_ADDRESS + 1, 0)]:
            self.end(visit)
        if len(self.visits) + self.starting >= MAX_VISITS:
            oldest = min(self.visits.values(), key=lambda v: v.used, default=None)
            if oldest is None or time.monotonic() - oldest.used < SPARE_IDLE:
                return None
            self.end(oldest)
        self.starting += 1
        try:
            visit = await run_in_threadpool(self._build, ip)
        finally:
            self.starting -= 1
        visit.app.state.hub.attach(asyncio.get_running_loop())
        self.visits[visit.id] = visit
        log.info("demo started: %d running", len(self.visits))
        return visit

    def end(self, visit):
        self.visits.pop(visit.id, None)
        if visit.answering:
            visit.answering.cancel()
        for task in list(visit.live):
            task.cancel()
        shutil.rmtree(visit.folder, ignore_errors=True)   # its media folder is a link, which is removed, not followed

    def tidy(self):
        now = time.monotonic()
        for visit in list(self.visits.values()):
            if now - visit.used > IDLE or now - visit.started > LONGEST:
                self.end(visit)
            else:
                visit.app.state.hub.prune()

    # ---- the other teams ----

    def _enter(self, visit, entries):
        conn = db.connect(visit.app.state.settings.db_path)
        try:
            with db.transaction(conn):
                for team_id, component_id, value in entries:
                    game.save_answer(conn, team_id, component_id, value)
        finally:
            conn.close()
        visit.app.state.hub.publish({"host"}, {"type": "progress"})

    def _step(self, visit):
        conn = db.connect(visit.app.state.settings.db_path)
        try:
            return slides.next_step(conn)
        finally:
            conn.close()

    def _opened(self, visit):
        """The other teams' answers for a round that has just opened."""
        conn = db.connect(visit.app.state.settings.db_path)
        try:
            opened = [r["id"] for r in conn.execute("SELECT id FROM rounds WHERE state = 'OPEN'")]
        finally:
            conn.close()
        return [entry for round_id in opened for entry in visit.rivals.pop(round_id, [])]

    async def _answer(self, visit):
        while visit.left:
            await asyncio.sleep(ANSWER_GAP)
            if visit.left:
                await run_in_threadpool(self._enter, visit, [visit.left.pop(0)])

    async def _before_next(self, visit):
        # Locking mustn't catch the other teams half way: they finish as the round is locked.
        if visit.left and ((await run_in_threadpool(self._step, visit)) or {}).get("action") == "lock":
            entries, visit.left = visit.left, []
            await run_in_threadpool(self._enter, visit, entries)

    async def _after_move(self, visit):
        visit.left += await run_in_threadpool(self._opened, visit)
        if visit.left and (visit.answering is None or visit.answering.done()):
            visit.answering = asyncio.create_task(self._answer(visit))

    # ---- requests for one visitor's quiz ----

    async def serve(self, scope, receive, send, visit_id, path):
        websocket = scope["type"] == "websocket"
        visit = self.visits.get(visit_id)
        method = "websocket" if websocket else {"HEAD": "GET"}.get(scope["method"], scope["method"])
        if visit is None or not (method in ALLOWED and ALLOWED[method].fullmatch(path)):
            if websocket:
                await receive()
                return await send({"type": "websocket.close", "code": 1008})
            response = (JSONResponse({"error": "This demo has ended: start a new one"}, 410, HEADERS) if visit is None
                        else JSONResponse({"error": "That part is switched off in the demo"}, 403, HEADERS))
            return await response(scope, receive, send)
        headers = dict(scope["headers"])
        length = headers.get(b"content-length", b"0")
        if not length.isdigit() or int(length) > MAX_BODY or b"transfer-encoding" in headers:
            return await PlainTextResponse("Request too large", 413, HEADERS)(scope, receive, send)
        if method == "POST" or path in ("/host", "/display"):
            visit.used = time.monotonic()
        # The visitor holds no cookies: their address is the key, and the sign-ins stay here.
        scope = {**scope, "headers": [(k, v) for k, v in scope["headers"] if k != b"cookie"] + [(b"cookie", visit.cookies)]}
        if path.startswith("/api/live/"):
            return await self._live(visit, scope, receive, send)
        if path == "/api/host/slides/next":
            await self._before_next(visit)
        await visit.app(scope, receive, send)
        if path == "/api/host/slides/next":
            await self._after_move(visit)


    async def _live(self, visit, scope, receive, send):
        """A connection that stays open, and ends when the quiz is deleted."""
        answered = False

        async def watched(message):
            nonlocal answered
            answered = True
            await send(message)

        task = asyncio.ensure_future(visit.app(scope, receive, watched))
        visit.live.add(task)
        try:
            await task
        except asyncio.CancelledError:
            if not task.cancelled():      # the server is stopping, rather than this quiz being deleted
                task.cancel()
                raise
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1001})
            elif not answered:
                await JSONResponse({"error": "This demo has ended: start a new one"}, 410, HEADERS)(scope, receive, send)
        finally:
            visit.live.discard(task)


def create_demo(settings: Settings = None, quiz: Path = None) -> Starlette:
    # Every quiz is given a key of its own, so there is none to keep.
    settings = settings or load_settings({"QUIZ_BASE_PATH": "/quiz-demo", **os.environ, "QUIZ_SECRET_KEY": secrets.token_hex(32)})
    quiz = quiz or Path(os.environ.get("QUIZ_DEMO_QUIZ") or QUIZ)   # a folder like sample/demo
    base, version = settings.base_path, asset_version()
    demo = Demo(settings, quiz)
    templates = Jinja2Templates(directory=HERE / "templates")
    home = os.environ.get("QUIZ_DEMO_HOME", "")       # where "More projects" leads, if anywhere

    async def page(request):
        return templates.TemplateResponse(request, "demo.html", {"base": base, "v": version, "home": home}, headers=HEADERS)

    async def start(request):
        if not origin_ok(request) or request.headers.get("content-type", "").split(";")[0] != "application/json":
            return JSONResponse({"error": "Start the demo from its own page"}, 403, HEADERS)
        visit = await demo.start(client_ip(request))
        if visit is None:
            return JSONResponse({"error": "The demo is busy just now. Try again in a few minutes."}, 503, HEADERS)
        return JSONResponse({"id": visit.id, "team": visit.team}, headers=HEADERS)

    async def alive(request):
        return JSONResponse({"alive": request.path_params["visit"] in demo.visits}, headers=HEADERS)

    async def health(request):
        return JSONResponse({"status": "ok", "running": len(demo.visits)}, headers=HEADERS)

    async def to_page(request):
        return RedirectResponse(f"{base}/", 308, HEADERS)

    @asynccontextmanager
    async def lifespan(app):
        async def tidy():
            while True:
                await asyncio.sleep(20)
                demo.tidy()
        task = asyncio.create_task(tidy())
        yield
        task.cancel()
        for visit in list(demo.visits.values()):
            demo.end(visit)

    outer = Starlette(lifespan=lifespan, routes=[
        Route(base, to_page), Route(f"{base}/", page), Route(f"{base}/health", health),
        Route(f"{base}/api/start", start, methods=["POST"]), Route(f"{base}/api/alive/{{visit}}", alive),
        Mount(f"{base}/static", StaticFiles(directory=HERE / "static")),
    ])
    outer.state.settings, outer.state.demo = settings, demo
    static = f"{base}/static/"

    async def app(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            match = VISIT_RE.fullmatch(scope["path"][len(base):]) if scope["path"].startswith(base) else None
            if match:
                return await demo.serve(scope, receive, send, *match.groups())
            if scope["type"] == "http" and scope["path"].startswith(static):
                return await outer(scope, receive, _static_headers(scope, send))
        await outer(scope, receive, send)

    app.demo = demo
    return app


def _static_headers(scope, send):
    cache = b"public, max-age=31536000, immutable" if scope["query_string"].startswith(b"v=") else b"no-cache"

    async def wrapped(message):
        if message["type"] == "http.response.start":
            extra = {k.lower().encode(): v.encode() for k, v in SECURITY_HEADERS.items()} | {b"cache-control": cache}
            message = {**message, "headers": [h for h in message["headers"] if h[0] not in extra] + list(extra.items())}
        await send(message)
    return wrapped


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    uvicorn.run(create_demo(), host=os.environ.get("QUIZ_HOST", "127.0.0.1"), port=int(os.environ.get("QUIZ_PORT", "8992")),
                proxy_headers=False, server_header=False, access_log=False, ws_ping_interval=20, ws_ping_timeout=20,
                timeout_graceful_shutdown=3)


if __name__ == "__main__":
    main()
