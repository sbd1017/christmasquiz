"""HTML pages. Each page is a shell; its script fetches state from the API."""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from .. import db
from ..deps import get_conn, session_for
from .auth import team_for_link

router = APIRouter()


def render(request, name, **context):
    settings = db.get_settings(context.pop("conn"))
    return request.app.state.templates.TemplateResponse(request, name, {"title": settings["title"],
                                                                        "settings": settings, **context})


@router.get("")
def landing(request: Request, conn=Depends(get_conn)):
    enabled = db.get_settings(conn)["event_enabled"] == "1"
    teams = conn.execute("SELECT slug, name FROM teams WHERE active = 1 ORDER BY position").fetchall() if enabled else []
    return render(request, "landing.html", conn=conn, enabled=enabled, teams=teams)


@router.get("/")
def landing_slash(request: Request):
    return RedirectResponse(request.app.state.settings.base_path or "/", status_code=308)


@router.get("/team/{slug}")
def team_page(slug: str, request: Request, conn=Depends(get_conn)):
    team = conn.execute("SELECT id, slug, name FROM teams WHERE slug = ? AND active = 1", (slug,)).fetchone()
    if team is None:
        return render(request, "message.html", conn=conn, heading="Team not found",
                      message="That team isn't taking part. Go back and choose your team.")
    session = session_for(request, conn, "team")
    if session and session["team_id"] == team["id"]:
        return render(request, "team.html", conn=conn, team=team, csrf=session["csrf"], page="team")
    return render(request, "team_login.html", conn=conn, team=team, page="team-login")


@router.get("/join/{token}")
def join_page(token: str, request: Request, conn=Depends(get_conn)):
    settings = request.app.state.settings
    team = team_for_link(conn, settings.secret_key, token)
    if team is None:
        page = render(request, "message.html", conn=conn, heading="This link no longer works",
                      message="Ask the quiz host for a new one, or choose your team and enter its PIN.")
        page.status_code = 404
        return page
    session = session_for(request, conn, "team")
    if session and session["team_id"] == team["id"]:
        return RedirectResponse(f"{settings.base_path}/team/{team['slug']}", status_code=303)
    return render(request, "join.html", conn=conn, team=team, token=token, page="team-login")


def _role_page(request, conn, role, template, accept=None):
    for r in accept or (role,):
        session = session_for(request, conn, r)
        if session:
            return render(request, template, conn=conn, csrf=session["csrf"], page=template.removesuffix(".html"),
                          role=r)
    labels = {"host": "Host sign-in", "scorer": "Scorer sign-in", "display": "Scoreboard display"}
    return render(request, "role_login.html", conn=conn, role=role, heading=labels[role], page="role-login")


@router.get("/host")
def host_page(request: Request, conn=Depends(get_conn)):
    return _role_page(request, conn, "host", "host.html")


@router.get("/admin")
def admin_page(request: Request, conn=Depends(get_conn)):
    return _role_page(request, conn, "host", "admin.html")


@router.get("/scorer")
def scorer_page(request: Request, conn=Depends(get_conn)):
    return _role_page(request, conn, "scorer", "scorer.html", accept=("scorer", "host"))


@router.get("/display")
def display_page(request: Request, conn=Depends(get_conn)):
    return _role_page(request, conn, "display", "display.html")
