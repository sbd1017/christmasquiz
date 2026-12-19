"""Signing in and out. Team and role PINs are checked against scrypt hashes."""

import hmac

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import db
from ..deps import check_login_request, client_ip, get_conn, require
from ..game import audit
from ..security import COOKIE_NAMES, create_session, delete_session, hash_secret, join_token, verify_secret

router = APIRouter()

# Compared against when there is nothing to check, so a wrong team or role takes as long as a wrong PIN.
DUMMY_HASH = hash_secret("not-a-real-secret")


def _signed_in(request, conn, role, team_id=None, body=None):
    settings = request.app.state.settings
    with db.transaction(conn):
        token, max_age = create_session(conn, settings.secret_key, role, team_id)
    response = JSONResponse(body or {"ok": True})
    response.set_cookie(COOKIE_NAMES[role], token, max_age=max_age, path=settings.base_path or "/",
                        secure=settings.cookie_secure, httponly=True, samesite="lax")
    return response


def _too_many(limiter, ip, target):
    if limiter.blocked(ip, target):
        raise HTTPException(429, "Too many wrong attempts. Wait a few minutes and try again.")


@router.post("/api/team/login")
def team_login(request: Request, slug: str = Body(max_length=40), pin: str = Body(max_length=20),
               conn=Depends(get_conn)):
    check_login_request(request)
    limiter, ip = request.app.state.limiter, client_ip(request)
    _too_many(limiter, ip, f"team:{slug}")
    if db.get_settings(conn)["event_enabled"] != "1":
        raise HTTPException(403, db.get_settings(conn)["closed_text"])
    team = conn.execute("SELECT id, slug, pin_hash FROM teams WHERE slug = ? AND active = 1", (slug,)).fetchone()
    ok = verify_secret(pin.strip(), team["pin_hash"] if team and team["pin_hash"] else DUMMY_HASH)
    if not (team and team["pin_hash"] and ok):
        limiter.failed(ip, f"team:{slug}")
        raise HTTPException(401, "That PIN isn't right for this team")
    return _signed_in(request, conn, "team", team["id"], {"ok": True, "url": f"{request.app.state.settings.base_path}/team/{team['slug']}"})


def team_for_link(conn, secret_key, token):
    """The active team whose join link this is, or None."""
    found = None
    for team in conn.execute("SELECT id, slug, name, join_nonce FROM teams WHERE active = 1").fetchall():
        if hmac.compare_digest(join_token(secret_key, team["slug"], team["join_nonce"]).encode(), token.encode()):
            found = team
    return found


@router.post("/api/team/join")
def team_join(request: Request, token: str = Body(embed=True, max_length=60), conn=Depends(get_conn)):
    """Sign in with a join link. The page asks for a press first, so link previews and scanners don't sign in."""
    check_login_request(request)
    limiter, ip = request.app.state.limiter, client_ip(request)
    _too_many(limiter, ip, "join")
    settings = request.app.state.settings
    if db.get_settings(conn)["event_enabled"] != "1":
        raise HTTPException(403, db.get_settings(conn)["closed_text"])
    team = team_for_link(conn, settings.secret_key, token)
    if team is None:
        limiter.failed(ip, "join")
        raise HTTPException(401, "This link no longer works. Ask the quiz host for a new one.")
    return _signed_in(request, conn, "team", team["id"], {"ok": True, "url": f"{settings.base_path}/team/{team['slug']}"})


@router.post("/api/login/{role}")
def role_login(role: str, request: Request, password: str = Body(embed=True, max_length=200),
               conn=Depends(get_conn)):
    check_login_request(request)
    settings = request.app.state.settings
    stored = {"host": settings.host_password_hash, "scorer": settings.scorer_password_hash,
              "display": settings.display_code_hash}.get(role)
    if stored is None:
        raise HTTPException(404, "Not found")
    limiter, ip = request.app.state.limiter, client_ip(request)
    _too_many(limiter, ip, role)
    if not (verify_secret(password.strip(), stored or DUMMY_HASH) and stored):
        limiter.failed(ip, role)
        raise HTTPException(401, "That PIN isn't right")
    if role != "display":
        with db.transaction(conn):
            audit(conn, role, "sign in")
    return _signed_in(request, conn, role)


@router.post("/api/logout/{role}")
def logout(role: str, request: Request, conn=Depends(get_conn)):
    if role not in COOKIE_NAMES:
        raise HTTPException(404, "Not found")
    require(role)(request, conn)   # signed in as this role, with the CSRF token
    settings = request.app.state.settings
    with db.transaction(conn):
        delete_session(conn, settings.secret_key, request.cookies.get(COOKIE_NAMES[role]))
    response = JSONResponse({"ok": True, "url": settings.base_path or "/"})
    response.delete_cookie(COOKIE_NAMES[role], path=settings.base_path or "/", secure=settings.cookie_secure,
                           httponly=True, samesite="lax")
    return response
