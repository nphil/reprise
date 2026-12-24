"""What Reprise's own pages read and do (``/api/app``): one request per screen, one per tap.

Made for the pages in ``web/`` and changed together with them. Scripts and other apps use the documented addresses in
``docs/reprise-api.md``.
"""

from __future__ import annotations

import os
import threading
from dataclasses import asdict

import requests
from flask import Blueprint, Response, jsonify, request
from loguru import logger

from ...reprise import acceleration, approvals, folders, onestep, screens, shadow
from ...reprise.models import ReviewRefused
from ...servers.plex import PlexServer
from ...servers.registry import server_config_from_dict
from ..auth import (
    AccountError,
    auth_file_unreadable,
    create_account,
    get_username,
    is_auth_external,
    is_authenticated,
    is_setup_required,
    setup_or_auth_required,
    start_signed_in_session,
)
from ..settings_manager import get_settings_manager
from ._helpers import limiter
from .api_extras import add_extras, folders_of, server_payload
from .api_plex import account_servers
from .api_reprise import _body, _query_int, owner_only
from .api_servers import add_server, change_server
from .api_system import version_facts

PICTURES = {"poster": ("thumb", 320, 480), "still": ("thumb", 640, 360), "backdrop": ("art", 640, 360)}
PICTURE_LIMIT = 4 * 1024 * 1024
_picture_slots = threading.BoundedSemaphore(4)  # a wall of posters must not take every thread of the server
SENDING = {"never", "ask", "auto"}
WATCHING = {"never", "transcodes", "any"}


class _SendAll:
    """Sends everything he already said yes to, and what is sure, one season after the other in the background."""

    def __init__(self, service):
        self.service, self.left, self._thread, self._lock = service, 0, None, threading.Lock()

    def start(self):
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            work = [
                (season["show"], season["season"], scope, season[count])
                for show in approvals.queue_view(self.service)["shows"]
                for season in show["seasons"]
                for scope, count in (("approved", "ready"), ("sure", approvals.SURE))
                if season[count]
            ]
            self.left = sum(row[3] for row in work)
            self._thread = threading.Thread(target=self._run, args=(work,), name="reprise-send-all", daemon=True)
            self._thread.start()

    def _run(self, work):
        for show, season, scope, count in work:
            try:
                approvals.send(self.service, show, season, scope)
            except ReviewRefused as refused:
                logger.info("Reprise left a season out while sending: {}", refused)
            except Exception:
                logger.exception("Reprise could not send a season")
            self.left = max(0, self.left - count)
            approvals.invalidate(self.service)
        self.left = 0


def _plex_server(settings):
    """The Plex server Reprise works with: its saved entry, or None before the first one is connected."""
    servers = settings.get("media_servers") or []
    return next(
        (s for s in servers if isinstance(s, dict) and s.get("type") == "plex" and s.get("enabled", True)), None
    )


def _introdb(settings):
    return next((s for s in (settings.get("markers") or {}).get("sources", []) if s.get("id") == "theintrodb"), None)


def _reachable(server):
    """The first address of a Plex server that answers from here, at home before outside; None when none does."""
    for place in sorted(server["connections"], key=lambda c: (c["relay"], not c["local"])):
        try:
            if place["uri"] and requests.get(f"{place['uri']}/identity", timeout=3).ok:
                return place["uri"]
        except requests.RequestException:
            continue
    return None


def _own_server(url, token, plex=None, verify_ssl=True):
    """Refuse an address that is not one of his own Plex servers. It is asked who it is without the sign-in, so the
    sign-in only ever goes to a server of his. A new address of ``plex``, the server that is connected, needs no answer
    from plex.tv."""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        raise ValueError("The address starts with http:// or https://.")
    try:
        answer = requests.get(
            f"{url.rstrip('/')}/identity",
            headers={"Accept": "application/json"},
            timeout=5,
            verify=verify_ssl,
            allow_redirects=False,
        )
    except requests.RequestException:
        raise ValueError("Plex did not answer at that address.") from None
    try:
        found = answer.json()["MediaContainer"]["machineIdentifier"]
    except (ValueError, KeyError, TypeError):
        found = None
    if found and found == (plex or {}).get("server_identity"):
        return
    try:
        his = account_servers(get_settings_manager(), token) if found else []
    except requests.RequestException:
        raise ValueError("plex.tv did not answer.") from None
    if found not in {server["machine_id"] for server in his if server["owned"]}:
        raise ValueError("That is not one of your Plex servers.")


def _plex_listing(url):
    """The film and TV libraries of the Plex at ``url``, asked with the sign-in from the first step."""
    settings = get_settings_manager()
    token = settings.plex_sign_in
    if not token:
        raise ValueError("Sign in at Plex first.")
    plex = _plex_server(settings) or {}
    verify_ssl = plex.get("verify_ssl", True)
    _own_server(url, token, plex, verify_ssl)
    config = server_config_from_dict(
        {
            "id": "new",
            "type": "plex",
            "name": "Plex",
            "url": url,
            "auth": {"token": token},
            "timeout": 10,
            "verify_ssl": verify_ssl,
        }
    )
    # What plexapi calls them: a film library holds "movie", a TV library "episode".
    found = [item for item in PlexServer(config).list_libraries() if item.kind in ("movie", "episode")]
    if not found:
        raise ValueError("Plex did not answer at that address.")
    return found


def _library_row(item):
    return {"id": str(item.id), "name": item.name, "films": item.kind == "movie"}


def _missing_folders(config, libraries):
    """One sentence per folder Plex plays from that Reprise can't see."""
    seen = (folder for item in libraries for folder in folders.library_folders(config, item))
    return [folders.folder_sentence(folder) for folder in seen if folder["issue"]]


def _with_plex_folder(output):
    """The output block, with Plex's own folder filled in when it is shared and none is set."""
    output = dict(output or {})
    if not output.get("plex_config_folder") and os.path.isdir(folders.SUGGESTED_PLEX_FOLDER):
        output["plex_config_folder"] = folders.SUGGESTED_PLEX_FOLDER
    return output


def create_app_blueprint(service):
    bp = Blueprint("app_api", __name__, url_prefix="/api/app")
    owner = owner_only(service.store)
    watched = screens.Watched(service)
    send_all = _SendAll(service)

    @bp.after_request
    def _after(response):
        if "Cache-Control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        if request.method != "GET" and response.status_code < 400:
            approvals.invalidate(service)
        return response

    def refuse(message, status=400):
        return jsonify(error="refused", message=message), status

    @bp.errorhandler(KeyError)
    @bp.errorhandler(FileNotFoundError)
    def _missing(_error):
        return refuse("Reprise doesn't have that any more.", 404)

    @bp.errorhandler(ReviewRefused)
    @bp.errorhandler(ValueError)
    def _refused(error):
        return refuse(str(error))

    @bp.errorhandler(Exception)
    def _failed(error):
        from werkzeug.exceptions import HTTPException

        if isinstance(error, HTTPException):
            return refuse(error.name, error.code)
        if type(error).__name__ in {"RevisionConflict", "PublicationConflict", "ConflictError"}:
            return refuse("This changed in the meantime. Open it again.", 409)
        logger.exception("A page's request failed")
        return refuse("Something went wrong in Reprise.", 500)

    # ── who is there ─────────────────────────────────────────────────────────────────────────────────────────────

    @bp.get("/me")
    def me():
        """The first thing every page asks, signed in or not."""
        signed_in = is_authenticated()
        settings = get_settings_manager()
        return jsonify(
            signed_in=signed_in,
            needs_account=is_setup_required(),
            damaged=auth_file_unreadable(),
            external=is_auth_external(),
            username=get_username() if signed_in else None,
            ready=settings.is_setup_complete() or settings.is_configured(),
            version=version_facts()["label"] if signed_in else None,
        )

    @bp.post("/account")
    @limiter.limit("10 per minute")
    def account():
        """The first run: make the one owner account and sign in as it. Closed for good once there is one."""
        if not is_setup_required():
            return refuse("There is an account already. Sign in with it.", 403)
        data = _body({"username", "password"}, {"username", "password"})
        try:
            create_account(data["username"], data["password"])
        except AccountError as error:
            return refuse(str(error))
        except OSError:
            logger.exception("Could not save the owner account")
            return refuse("Reprise can't write to its config folder.", 500)
        start_signed_in_session(remember=True)
        return jsonify({})

    # ── the first run: sign in at Plex (``/api/plex/auth/pin``), pick a server, pick libraries ────────────────────────

    @bp.get("/plex/servers")
    @setup_or_auth_required
    def plex_servers():
        """His own servers, each with the first address of it that answers from here."""
        settings = get_settings_manager()
        if not settings.plex_sign_in:
            return refuse("Sign in at Plex first.", 409)
        try:
            found = account_servers(settings, settings.plex_sign_in)
        except requests.RequestException as error:
            logger.warning("Reprise could not ask plex.tv for the servers: {}", type(error).__name__)
            return refuse("plex.tv did not answer.", 502)
        return jsonify(
            servers=[{"id": s["machine_id"], "name": s["name"], "url": _reachable(s)} for s in found if s["owned"]]
        )

    @bp.post("/plex/libraries")
    @setup_or_auth_required
    def plex_libraries():
        data = _body({"url"}, {"url"})
        return jsonify(libraries=[_library_row(item) for item in _plex_listing(data["url"])])

    @bp.post("/plex/connect")
    @setup_or_auth_required
    def connect():
        """The end of the first run: save the server with the chosen libraries and start reading them."""
        data = _body({"url", "name", "libraries"}, {"url", "libraries"})
        settings, wanted = get_settings_manager(), {str(i) for i in data["libraries"]}
        listing = _plex_listing(data["url"])
        libraries = [{**asdict(item), "enabled": str(item.id) in wanted} for item in listing]
        if not any(item["enabled"] for item in libraries):
            raise ValueError("Pick at least one library.")
        for item in libraries:
            item["remote_paths"] = list(item["remote_paths"])
        now, auth = _plex_server(settings), {"token": settings.plex_sign_in}
        if now is None:
            entry, error, status = add_server(
                {
                    "type": "plex",
                    "name": data.get("name") or "Plex",
                    "url": data["url"],
                    "auth": auth,
                    "libraries": libraries,
                    # Skips are what it is for; the preview pictures are one switch in Settings.
                    "output": _with_plex_folder({"preview_thumbnails": False}),
                }
            )
            if entry is None:
                return refuse(error, status)
        else:  # the sign-in alone already made an entry when Reprise restarted halfway
            entry = now
            _change_plex(
                service,
                lambda saved: {
                    "url": data["url"],
                    "auth": auth,
                    "libraries": libraries,
                    "output": _with_plex_folder(saved.get("output")),
                },
            )
        settings.complete_setup()
        config = service.registry.get_config(entry["id"])
        chosen = [item for item in config.libraries if item.enabled]
        for item in chosen:
            service.enqueue_refresh(entry["id"], str(item.id))
        return jsonify(missing=_missing_folders(config, chosen))

    @bp.post("/plex/renew")
    @owner
    def renew():
        """He signed in at Plex again: use the new sign-in for the server that is connected."""
        settings = get_settings_manager()
        token = settings.plex_sign_in
        if _plex_server(settings) is None or not token:
            return refuse("Sign in at Plex first.", 409)
        _change_plex(service, {"auth": {"token": token}})
        return jsonify({})

    # ── home and questions ───────────────────────────────────────────────────────────────────────────────────────

    @bp.get("/home")
    @owner
    def home():
        settings = get_settings_manager()
        seen = watched()
        found = screens.episodes(service, [version_id for version_id, _, _ in seen], live=True)
        view = approvals.queue_view(service, wait_s=0)
        problems = screens.problems(service)
        sending = _sending(service)
        return jsonify(
            problems=problems,
            sending=sending,
            watched=[{**found[i], "at": at, "playing": playing} for i, at, playing in seen if i in found],
            questions=screens.questions(service, view),
            sure=(view.get("totals") or {}).get(approvals.SURE, 0) if sending == "ask" else 0,
            sends_left=send_all.left,
            connected=_plex_server(settings) is not None,
            looked=service.store.has_media(),
            paused=settings.processing_pause_reasons,
        )

    @bp.post("/send-sure")
    @owner
    def send_sure():
        state = approvals.sending(service)
        if not state["enabled"]:
            return refuse("Sending to Plex is off.")
        send_all.start()
        return jsonify(sends_left=send_all.left)

    @bp.get("/episode/<version_id>")
    @owner
    def episode(version_id):
        # What a change made on this page is made on top of. Read first: a change made while the rest is read is then
        # refused, never missed.
        seen = {kind: onestep.seen(service, version_id, kind) for kind in screens.KINDS}
        found = screens.episodes(service, [version_id], live=True)[version_id]
        asked = screens.questions(service, about=version_id)
        return jsonify(
            **found,
            seen=seen,
            questions=[{k: v for k, v in q.items() if k != "episode"} for q in asked],
            sending=approvals.sending(service)["enabled"],
        )

    @bp.post("/leave")
    @owner
    def leave():
        """He keeps the skip he set himself, and is not asked about it again. What undoes that comes back with it."""
        names = {"id", "kind", "start_ms", "end_ms", "seen"}
        data = _body(names, names)
        undo = screens.leave(service, data["id"], data["kind"], data["start_ms"], data["end_ms"], data["seen"])
        if undo is None:
            return jsonify(error="changed", message="This question changed in the meantime. Look again."), 409
        return jsonify(undo=undo)

    @bp.post("/leave/undo")
    @owner
    def leave_undo():
        data = _body({"id", "undo"}, {"id", "undo"})
        undo = data["undo"]
        if not isinstance(undo, dict) or set(undo) - approvals.UNDO_CARRIES or not {"decision", "kind"} <= set(undo):
            raise ValueError("That can't be undone any more.")
        kind, decision = undo["kind"], undo["decision"]
        rest = {k: v for k, v in undo.items() if k not in ("kind", "decision")}
        approvals.decide(service, data["id"], _revision(service, data["id"]), kind, decision, **rest)
        return jsonify({})

    # ── library ──────────────────────────────────────────────────────────────────────────────────────────────────

    @bp.get("/library")
    @owner
    def library():
        return jsonify(screens.library(service))

    @bp.get("/show")
    @owner
    def show():
        return jsonify(screens.show(service, request.args.get("id", ""), request.args.get("season", type=int)))

    @bp.post("/first")
    @owner
    def first():
        data = _body({"id", "on"}, {"id", "on"})
        screens.put_first(service, str(data["id"]), data["on"] is True)
        return jsonify({})

    # ── pictures ─────────────────────────────────────────────────────────────────────────────────────────────────

    @bp.get("/<any(poster,still,backdrop):shape>/<server_id>/<int:rating_key>")
    @owner
    def picture(shape, server_id, rating_key):
        """A poster or a wide picture, from Plex, small enough for a phone."""
        kind, width, height = PICTURES[shape]
        server = next((s for cfg, s in service.autopilot._plex_servers() if cfg.id == server_id), None)
        if server is None or not _picture_slots.acquire(timeout=20):
            return Response(status=404)
        try:
            answer = server._plex_http(
                "get",
                "/photo/:/transcode",
                params={
                    "url": f"/library/metadata/{rating_key}/{kind}",
                    "width": width,
                    "height": height,
                    "minSize": 1,
                    "upscale": 0,
                },
            )
            data, mimetype = answer.content, answer.headers.get("Content-Type", "").partition(";")[0]
        except Exception as error:
            logger.debug("Plex gave no picture for {}: {}", rating_key, type(error).__name__)
            return Response(status=404)
        finally:
            _picture_slots.release()
        if not data or len(data) > PICTURE_LIMIT or mimetype not in ("image/jpeg", "image/png", "image/webp"):
            return Response(status=404)
        return Response(data, mimetype=mimetype, headers={"Cache-Control": "private, max-age=604800"})

    @bp.get("/edge/<version_id>")
    @owner
    def edge(version_id):
        """The small pictures and changes of scene around one end of a skip (``wide``: rough, but further)."""
        frames, version = service.picture_source(version_id)
        found = frames.edge(version, _query_int("at", 0, max(version.duration_ms, 1)), wide="wide" in request.args)
        return jsonify({"url": f"/api/app/sheet/{found.pop('name')}", **found})

    @bp.get("/sheet/<name>")
    @owner
    def sheet(name):
        data = service.frames().sheet(name)
        if data is None:
            return Response(status=404)
        return Response(data, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400, immutable"})

    # ── activity ─────────────────────────────────────────────────────────────────────────────────────────────────

    @bp.get("/activity")
    @owner
    def activity():
        return jsonify(now=screens.work(service), problems=screens.problems(service), done=screens.automatic(service))

    @bp.post("/take-back")
    @owner
    def take_back():
        reason = screens.take_back(service, str(_body({"id"}, {"id"})["id"]))
        return refuse(reason, 409) if reason else jsonify({})

    @bp.post("/settle")
    @owner
    def settle():
        screens.settle(service, str(_body({"id"}, {"id"})["id"]))
        return jsonify({})

    # ── settings ─────────────────────────────────────────────────────────────────────────────────────────────────

    def options():
        settings, autopilot = get_settings_manager(), service.autopilot
        automatic, plex = autopilot.settings(), _plex_server(settings)
        phone = autopilot.notifier.settings()
        introdb = _introdb(settings)
        return {
            "send": _sending(service),
            "whole": automatic["backfill"],
            "online": service.online_lookups_enabled(),
            "introdb_key": bool(introdb and introdb.get("api_key")),
            "vision": asdict(service.local_vision()),
            "plex": plex
            and {
                "id": plex["id"],
                "name": plex.get("name") or "Plex",
                "url": plex.get("url") or "",
                "verify_ssl": plex.get("verify_ssl", True),
                "libraries": [
                    {"id": str(item["id"]), "name": item.get("name", ""), "on": bool(item.get("enabled", True))}
                    for item in plex.get("libraries") or []
                ],
                "folders": folders_of(plex),
            },
            "watching": automatic["pause_mode"] if automatic["pause_while_watching"] else "never",
            "gpu": bool(acceleration.status().get("enabled")),
            "alerts": automatic["alerts"],
            "phone": phone,
        }

    @bp.get("/settings")
    @owner
    def settings():
        return jsonify(options())

    @bp.patch("/settings")
    @owner
    def change_settings():
        """Take one choice at once and answer with what is set now, read back from where the work reads it."""
        data = _body({*CHANGES})
        if not data:
            raise ValueError("Nothing to change.")
        for name, value in data.items():
            CHANGES[name](service, value)
        return jsonify(options())

    @bp.get("/settings/expert")
    @owner
    def expert():
        settings = get_settings_manager()
        plex = _plex_server(settings) or {}
        return jsonify(
            workers=_workers(settings),
            gpu_memory=acceleration.vram_cap_mb(),
            gpu_memory_range=acceleration.VRAM_CAP_RANGE_MB,
            gpu_name=acceleration.status().get("label"),
            log_level=str(settings.get("log_level", "INFO")).upper(),
            plex_folder=(plex.get("output") or {}).get("plex_config_folder", ""),
            abilities=[
                {
                    "name": a["name"],
                    "title": a["title"],
                    "text": a["text"],
                    # One that holds sends back while it watches counts as on until it is kept off.
                    "on": a["status"] == "on" if a["acts"] else a["status"] != shadow.KEPT_OFF,
                }
                for a in service.autopilot.abilities()
                if a["can_keep_off"]
            ],
            jobs=screens.jobs(service),
        )

    add_extras(bp, owner)
    return bp


def _revision(service, version_id):
    stored = service.store.get_result(version_id)
    if stored is None:
        raise KeyError(version_id)
    return stored.result_revision


# ── one function per choice in Settings ──────────────────────────────────────────────────────────────────────────


def _sending(service):
    """``never``, ``ask`` or ``auto``; ``some`` when only a part goes by itself (set before there was one choice)."""
    if not approvals.sending(service)["enabled"]:
        return "never"
    now = service.autopilot.settings()
    alone = [now[name] for name in ("auto_send", "auto_send_endings", "auto_send_intros") if name in now]
    return "auto" if all(alone) else "some" if now["auto_send"] else "ask"


def _set_sending(service, value):
    if value not in SENDING:
        raise ValueError("Pick one of the three.")
    service.set_writes_enabled(value != "never")
    if value == "never":
        return
    names = [n for n in ("auto_send", "auto_send_endings", "auto_send_intros") if n in service.autopilot.settings()]
    service.autopilot.update_settings(dict.fromkeys(names, value == "auto"))


def _set_watching(service, value):
    if value not in WATCHING:
        raise ValueError("Pick one of the three.")
    choice = {} if value == "never" else {"pause_mode": value}
    service.autopilot.update_settings({**choice, "pause_while_watching": value != "never"})


def _set_introdb_key(service, value):
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError("That is not a key.")
    settings = get_settings_manager()
    with settings.locked():
        markers = dict(settings.get("markers") or {})
        sources = [dict(s) for s in markers.get("sources") or []]
        entry = next((s for s in sources if s.get("id") == "theintrodb"), None)
        if entry is None:
            entry = {"id": "theintrodb"}
            sources.append(entry)
        entry.update(enabled=True, api_key=value.strip())
        settings.set("markers", {**markers, "sources": sources})


def _set_vision(service, value):
    if not isinstance(value, dict) or set(value) - {"enabled", "base_url", "model"}:
        raise ValueError("That is not a picture check.")
    with get_settings_manager().locked():  # each of the three can be changed by itself
        now = service.local_vision()
        service.set_local_vision(
            value.get("enabled", now.enabled), value.get("base_url", now.base_url), value.get("model", now.model)
        )


def _change_plex(_service, payload):
    plex = _plex_server(get_settings_manager())
    if plex is None:
        raise ValueError("Reprise is not connected to Plex yet.")
    entry, error, _status = change_server(plex["id"], payload)
    if entry is None:
        raise ValueError(error)


def _set_plex(service, value):
    """``{"url"}``, ``{"verify_ssl"}``, ``{"libraries": {id: on}}``, ``{"folders": [{"plex", "here", "was"}], "were"}``."""
    if not isinstance(value, dict) or set(value) - {"url", "verify_ssl", "libraries", "folders", "were", "database"}:
        raise ValueError("That can't be changed here.")
    plex = _plex_server(get_settings_manager())
    if plex is None:
        raise ValueError("Reprise is not connected to Plex yet.")
    if "url" in value and value["url"] != plex.get("url"):
        verify_ssl = value.get("verify_ssl", plex.get("verify_ssl", True))
        _own_server(value["url"], (plex.get("auth") or {}).get("token"), plex, verify_ssl)

    def payload(saved):
        found = server_payload(saved, value)
        if "database" in value:
            found["output"] = {**(saved.get("output") or {}), "plex_config_folder": str(value["database"]).strip()}
        return found

    _change_plex(service, payload)


def _set_workers(service, value):
    from .api_worker_groups import reconcile_group_settings, scale_saved_group

    settings = get_settings_manager()
    with settings.locked():  # the step is from what is set now, not from what was set when the request arrived
        now = _workers(settings)
        if now is None or type(value) is not int or not 1 <= value <= 64:
            raise ValueError("Pick a number from 1 to 64.")
        if value != now:
            scale_saved_group(_own_groups(settings)[0]["id"], delta=value - now)
    reconcile_group_settings(settings)


def _own_groups(settings):
    """The groups that work on this machine; what a helper machine does is set on its own page."""
    return [g for g in settings.worker_groups if any(not m.get("node") for m in g["members"])]


def _workers(settings):
    """How many files are read at once, when that is one number; None when an earlier setup splits it over groups."""
    groups = _own_groups(settings)
    if len(groups) != 1 or len(groups[0]["members"]) != 1:
        return None
    return groups[0]["members"][0]["count"] if groups[0]["enabled"] else 0


def _on_off(change):
    def take(service, value):
        if type(value) is not bool:
            raise ValueError("Pick on or off.")
        change(service, value)

    return take


def _automatic(name):
    return _on_off(lambda service, value: service.autopilot.update_settings({name: value}))


def _set_gpu_memory(_service, value):
    low, high = acceleration.VRAM_CAP_RANGE_MB
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"Pick a number from {low} to {high}.")
    acceleration.set_vram_cap_mb(value)


CHANGES = {
    "send": _set_sending,
    "whole": _automatic("backfill"),
    "online": _on_off(lambda service, value: service.set_online_lookups_enabled(value)),
    "introdb_key": _set_introdb_key,
    "vision": _set_vision,
    "plex": _set_plex,
    "watching": _set_watching,
    "gpu": _on_off(lambda _service, value: acceleration.set_enabled(value)),
    "alerts": _automatic("alerts"),
    "phone": lambda service, value: service.autopilot.notifier.update_settings(value),
    "workers": _set_workers,
    "gpu_memory": _set_gpu_memory,
}
