"""Request helpers shared by the routes: database connection, sessions, role and CSRF checks."""

import hmac
import ipaddress

from fastapi import Depends, HTTPException, Request

from . import db
from .security import COOKIE_NAMES, load_session

UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def get_conn(request: Request):
    conn = db.connect(request.app.state.settings.db_path)
    try:
        yield conn
    finally:
        conn.close()


def client_ip(request) -> str:
    """The visitor's address. X-Real-IP is believed only from the local reverse proxy."""
    peer = request.client.host if request.client else ""
    if peer in request.app.state.settings.trusted_proxies:
        forwarded = request.headers.get("x-real-ip", "").strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
    return peer


def origin_ok(request) -> bool:
    origin = request.headers.get("origin")
    if origin is None:
        return True   # same-origin GET/HEAD; mutations also need the CSRF header, which a form can't send
    settings = request.app.state.settings
    scheme = {"ws": "http", "wss": "https"}.get(request.url.scheme, request.url.scheme)
    expected = settings.public_origin or f"{scheme}://{request.headers.get('host', '')}"
    return origin == expected


def session_for(request, conn, role):
    token = request.cookies.get(COOKIE_NAMES[role])
    return load_session(conn, request.app.state.settings.secret_key, role, token)


def require(*roles):
    """Dependency: the first of `roles` this browser is signed in as, with CSRF checked on writes."""

    def dependency(request: Request, conn=Depends(get_conn)):
        for role in roles:
            session = session_for(request, conn, role)
            if session:
                break
        else:
            raise HTTPException(401, "Please sign in again")
        if request.method in UNSAFE_METHODS:
            sent = request.headers.get("x-csrf-token", "")
            if not origin_ok(request) or not hmac.compare_digest(sent, session["csrf"]):
                raise HTTPException(403, "This page is out of date: reload it and try again")
        return session

    return dependency


def check_login_request(request):
    """Sign-in has no session yet: require our own Origin and the JSON header a plain form can't send."""
    if not origin_ok(request) or request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(403, "Sign-in must come from the quiz page")
