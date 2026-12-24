"""The one page every address of the interface opens, and where the addresses from before it lead now.

The page is built from ``web/`` into ``PAGES`` (a stage of the Docker image) and does the rest in the
browser: who is signed in, the first run and every screen come from ``/api/app``.
"""

import os

from flask import Response, redirect, request, url_for
from flask_wtf.csrf import generate_csrf

from . import main

_WEB = os.path.dirname(os.path.dirname(__file__))
PAGES = os.path.join(_WEB, "pages")
if not os.path.isdir(PAGES):  # a checkout: what `npm run build` left in web/dist
    PAGES = os.path.join(os.path.dirname(os.path.dirname(_WEB)), "web", "dist")
_TOKEN = "__CSRF_TOKEN__"
_POLICY = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
    "media-src 'self' blob:; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)

# Bookmarks, and links in messages already on his phone.
MOVED = {
    "/reprise": "/library",
    "/reprise/report": "/library",
    "/reprise/sharing": "/settings/skips",
    "/dashboard": "/activity",
    "/servers": "/settings/plex",
    "/automation": "/settings/plex?part=sources",
    "/webhooks": "/settings/plex?part=sources",
    "/schedules": "/settings/scans",
    "/webhook-activity": "/settings/expert?part=messages",
    "/logs": "/settings/expert?part=log",
    "/nodes": "/settings/helpers",
    "/inspector": "/library",
    "/bif-viewer": "/library",
    "/library-health": "/library",
    "/setup": "/",
    "/setup-guide": "/",
    "/welcome": "/",
    "/login": "/",
    "/logout": "/settings/app?part=account",
}


@main.route("/")
@main.route("/library")
@main.route("/library/<path:_rest>")
@main.route("/skip/<path:_rest>")
@main.route("/activity")
@main.route("/settings")
@main.route("/settings/<path:_rest>")
def page(_rest=None):
    """The interface, whatever the address: it reads the address itself."""
    try:
        with open(os.path.join(PAGES, "index.html"), encoding="utf-8") as handle:
            html = handle.read()
    except FileNotFoundError:
        return Response(
            "The interface is not built. Run: cd web && npm ci && npm run build", 503, mimetype="text/plain"
        )
    return Response(
        html.replace(_TOKEN, generate_csrf()),
        mimetype="text/html",
        headers={"Cache-Control": "no-store", "Content-Security-Policy": _POLICY},
    )


@main.route("/site.webmanifest")
def manifest():
    """The home screen icon on a phone; asked for without the cookie, so nothing in it is his."""
    return redirect(url_for("static", filename="site.webmanifest"))


@main.route("/reprise/approve")
def question():
    """Where phone messages sent before they linked to ``/skip/<id>`` lead: the episode they name, else Home."""
    episode = request.args.get("episode_id", "")
    return redirect(f"/skip/{episode}" if episode.isalnum() else "/")


def _moved():
    return redirect(MOVED[request.path])


for _address in MOVED:
    main.add_url_rule(_address, f"moved_{_address.strip('/').replace('/', '_').replace('-', '_')}", _moved)
