"""Live update endpoints: a WebSocket, and HTTP long-polling for networks that block WebSockets."""

import asyncio

from fastapi import APIRouter, HTTPException, Query, Request, WebSocket
from starlette.concurrency import run_in_threadpool

from .. import db
from ..deps import origin_ok, session_for

router = APIRouter(prefix="/api/live")
POLL_SECONDS = 25   # well inside Cloudflare's 100 s limit for a response to start


def _channels(app, role, cookies_request):
    """Look up the session for a live connection and the channels it may hear."""
    conn = db.connect(app.state.settings.db_path)
    try:
        session = session_for(cookies_request, conn, role) if role in ("team", "host", "scorer", "display") else None
        if session is None and role == "scorer":
            session = session_for(cookies_request, conn, "host")
    finally:
        conn.close()
    if session is None:
        return None, None
    if role == "team":
        return session, {f"team:{session['team_id']}", "teams"}
    return session, {role}


@router.get("/poll")
async def poll(request: Request, role: str = Query(max_length=10), boot: str = Query(default="", max_length=20),
               after: int = Query(default=0, ge=0), device: str = Query(default="", max_length=40)):
    session, channels = await run_in_threadpool(_channels, request.app, role, request)
    if session is None:
        raise HTTPException(401, "Please sign in again")
    hub = request.app.state.hub
    if role == "team":
        hub.device_seen(session["team_id"], device)
    events, reset, seq = await hub.wait(channels, boot, after, POLL_SECONDS)
    return {"boot": hub.boot, "v": hub.version, "seq": seq, "events": events, "reset": reset}


@router.websocket("/ws")
async def websocket(ws: WebSocket, role: str = Query(max_length=10), boot: str = Query(default="", max_length=20),
                    after: int = Query(default=0, ge=0), device: str = Query(default="", max_length=40)):
    # Browsers always send Origin on a WebSocket; checking it stops other sites riding the cookie.
    if not origin_ok(ws):
        await ws.close(code=1008)
        return
    session, channels = await run_in_threadpool(_channels, ws.app, role, ws)
    if session is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    hub = ws.app.state.hub
    team_id = session["team_id"] if role == "team" else None
    if team_id:
        hub.device_seen(team_id, device, websocket=True)
    receiver = asyncio.ensure_future(ws.receive())
    waiter = None
    try:
        while True:
            if waiter is None:
                waiter = asyncio.ensure_future(hub.wait(channels, boot, after, POLL_SECONDS))
            done, _ = await asyncio.wait({receiver, waiter}, return_when=asyncio.FIRST_COMPLETED)
            if receiver in done:
                if receiver.result()["type"] == "websocket.disconnect":
                    break
                receiver = asyncio.ensure_future(ws.receive())   # client keep-alives; nothing to do
            if waiter in done:
                events, reset, after = waiter.result()
                waiter = None
                await ws.send_json({"boot": hub.boot, "v": hub.version, "seq": after, "events": events, "reset": reset})
                if reset:
                    boot = hub.boot
    except Exception:
        pass   # the client went away mid-send; it reconnects by itself
    finally:
        receiver.cancel()
        if waiter:
            waiter.cancel()
        if team_id:
            hub.device_gone(team_id, device)
