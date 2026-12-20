"""FastAPI application: everything lives under the base path (default /quiz)."""

import asyncio
import hashlib
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException

from . import db, media
from .config import Settings, load_settings
from .errors import QuizError
from .live import Hub
from .routes import admin, auth, display, host, live, pages, scorer, team
from .security import LoginLimiter

HERE = Path(__file__).resolve().parent
MAX_BODY = 1_000_000   # bytes; the JSON import is the largest request apart from pictures and clips
MAX_UPLOAD = max(media.MAX_SIZE.values())

# Pages and API are same-origin only. connect-src 'self' covers the WebSocket in current browsers.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; media-src 'self'; "
       "connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Robots-Tag": "noindex, nofollow",
}


def asset_version() -> str:
    digest = hashlib.sha256()
    for path in sorted((HERE / "static").rglob("*")):
        if path.is_file():
            digest.update(path.name.encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


def create_app(settings: Settings = None, demo_assets: str = None) -> FastAPI:
    """demo_assets is set only by the public demo (quiz/demo.py): where it serves the static files from.

    The demo shows these pages side by side in frames on its own page, so they may be framed by this site.
    """
    settings = settings or load_settings()
    demo = demo_assets is not None
    security_headers = SECURITY_HEADERS if not demo else {
        **SECURITY_HEADERS, "X-Frame-Options": "SAMEORIGIN",
        "Content-Security-Policy": CSP.replace("frame-ancestors 'none'", "frame-ancestors 'self'")}
    db.migrate(settings.db_path)
    version = asset_version()
    hub = Hub(version=version)

    @asynccontextmanager
    async def lifespan(app):
        hub.attach(asyncio.get_running_loop())

        async def prune():
            while True:
                await asyncio.sleep(10)
                hub.prune()

        task = asyncio.create_task(prune())
        yield
        task.cancel()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.settings = settings
    app.state.hub = hub
    app.state.limiter = LoginLimiter()
    app.state.templates = Jinja2Templates(directory=HERE / "templates")
    app.state.templates.env.globals.update(base=settings.base_path, v=version, demo=demo,
                                             assets=settings.base_path if not demo else demo_assets)

    base = settings.base_path
    static_prefix = f"{base}/static/"
    upload_prefix = f"{base}/api/admin/media/"
    media_prefix = f"{base}/api/media/"

    @app.middleware("http")
    async def headers(request: Request, call_next):
        length = request.headers.get("content-length")
        limit = MAX_UPLOAD if request.url.path.startswith(upload_prefix) else MAX_BODY
        if length and (not length.isdigit() or int(length) > limit):
            return PlainTextResponse("Request too large", status_code=413)
        response = await call_next(request)
        for name, value in security_headers.items():
            response.headers.setdefault(name, value)
        if settings.cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        if request.url.path.startswith(static_prefix) and request.query_params.get("v"):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        elif not (request.url.path.startswith(media_prefix) and response.status_code in (200, 206, 304)):
            # Live quiz state must never come from a cache.
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(QuizError)
    async def quiz_error(request, exc: QuizError):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code, headers=exc.headers)

    @app.get(f"{base}/health")
    def health():
        conn = db.connect(settings.db_path)
        try:
            conn.execute("SELECT 1 FROM rounds LIMIT 1").fetchall()
        finally:
            conn.close()
        return {"status": "ok"}

    for module in (pages, auth, team, host, admin, scorer, display, live):
        app.include_router(module.router, prefix=base)
    app.include_router(admin.media_router, prefix=base)
    app.mount(static_prefix.rstrip("/"), StaticFiles(directory=HERE / "static"), name="static")
    return app
