"""The five things beside skips (``/api/app/extras``): preview pictures, loudness, scheduled scans, helper machines,
and Emby and Jellyfin. One read says how each stands; every change goes at once and answers with what is set now."""

from __future__ import annotations

import os
import re
import threading
import uuid
from datetime import datetime, timedelta

from flask import jsonify

from ...jobs.schedule_text import DAYS, cron_of, plan_of
from ...nodes.mappings import default_mappings_for
from ...nodes.protocol import ROLE_PLEX_DB, ROLE_WORKER
from ...nodes.registry import get_registry
from ...nodes.settings import find_node
from ..scheduler import get_schedule_manager
from ..settings_manager import get_settings_manager
from .api_reprise import _body
from .api_servers import add_server, change_server, refresh_server_libraries

ALWAYS = {"mode": "always", "windows": []}
HELPS_WITH = {"cpu": ["previews", "loudness"], "gpu": ["previews"]}
RANGES = {"every": (1, 60), "quality": (1, 10)}
HDR = ("hable", "mobius", "reinhard", "clip", "gamma", "linear")
SAVED_AS = {"every": "thumbnail_interval", "quality": "thumbnail_quality", "hdr": "tonemap_algorithm"}


def _servers():
    return [s for s in get_settings_manager().get("media_servers") or [] if isinstance(s, dict) and s.get("type")]


def _server(server_id):
    found = next((s for s in _servers() if s["id"] == server_id), None)
    if found is None:
        raise KeyError(server_id)
    return found


def main_plex():
    """The Plex server Reprise works with; None before one is connected."""
    return next((s for s in _servers() if s["type"] == "plex" and s.get("enabled", True)), None)


def change(server_id, payload):
    """Save ``payload`` on one server, or say why not. A function of the saved entry changes one item of a list or block
    and leaves the others as they are at that moment (see ``change_server``)."""
    entry, error, status = change_server(server_id, payload)
    if status == 404:
        raise KeyError(server_id)
    if entry is None:
        raise ValueError(error)


def _set_output(server_id, **switches):
    """Set some switches of one server's output block and leave the others."""
    change(server_id, lambda entry: {"output": {**(entry.get("output") or {}), **switches}})


def _remote_folder(pair):
    return pair.get("remote_prefix") or pair.get("plex_prefix") or ""


def folders_of(entry):
    """The folder pairs as the pages show them. ``was`` says which saved pair a row is, so changing either folder keeps
    what else the pair holds."""
    return [
        {"plex": _remote_folder(pair), "here": pair.get("local_prefix", ""), "was": _remote_folder(pair)}
        for pair in entry.get("path_mappings") or []
    ]


def _saved_pairs(entry, rows):
    """For each row the saved pair it is, ``{}`` for a new one. Of several pairs for one server folder, a row takes the
    one with its folder here."""
    left = list(entry.get("path_mappings") or [])

    def take(row, here_too):
        for pair in left:
            if _remote_folder(pair) == row.get("was") and (not here_too or pair.get("local_prefix") == row["here"]):
                left.remove(pair)
                return pair
        return None

    exact = [take(row, True) for row in rows]
    return [found or take(row, False) or {} for row, found in zip(rows, exact, strict=True)]


def server_payload(entry, value):
    """``{"url", "verify_ssl", "on", "libraries": {id: on}, "folders": [{"plex", "here", "was"}], "were": [the same]}``
    as the entry saves it. What is not named stays exactly as saved. ``were`` is the list of folders the change was made
    to: one that is no longer the saved one is refused, or a pair changed on another page would be lost."""
    payload = {k: value[k] for k in ("url", "verify_ssl") if k in value}
    if "on" in value:
        payload["enabled"] = bool(value["on"])
    if "libraries" in value:
        wanted, payload["libraries"] = value["libraries"], []
        for item in entry.get("libraries") or []:
            now = bool(item.get("enabled", True))  # as the registry reads a library saved without the switch
            on = bool(wanted.get(str(item["id"]), now))
            payload["libraries"].append(item if on == now else {**item, "enabled": on})
    if "folders" in value:
        if value.get("were", folders_of(entry)) != folders_of(entry):
            raise ValueError("The folders were changed somewhere else. Open this page again.")
        rows = [row for row in value["folders"] if row.get("plex") and row.get("here")]
        lost = next(
            (row["here"] for row in value["folders"] if row.get("here") and not os.path.isdir(row["here"])), None
        )
        if lost:
            raise ValueError(f"Reprise can't see {lost}.")
        payload["path_mappings"] = []
        for row, saved in zip(rows, _saved_pairs(entry, rows), strict=True):
            if saved and (row["plex"], row["here"]) == (_remote_folder(saved), saved.get("local_prefix")):
                payload["path_mappings"].append(saved)
                continue
            pair = {**saved, "plex_prefix": row["plex"], "local_prefix": row["here"]}
            if "remote_prefix" in saved or not saved:
                pair["remote_prefix"] = row["plex"]
            payload["path_mappings"].append(pair)
    return payload


# ── preview pictures ─────────────────────────────────────────────────────────────────────────────────────────────


def _makes_previews(entry):
    return (entry.get("output") or {}).get("preview_thumbnails") is not False


def _previews():
    settings, plex = get_settings_manager(), main_plex()
    return {
        "servers": [
            {"id": s["id"], "name": s["name"], "on": _makes_previews(s)} for s in _servers() if s.get("enabled", True)
        ],
        "chapters": bool((plex.get("output") or {}).get("chapter_thumbnails")) if plex else None,
        **{
            name: settings.get(key, default)
            for (name, key), default in zip(SAVED_AS.items(), (10, 4, "hable"), strict=True)
        },
    }


def _set_previews(value):
    settings = get_settings_manager()
    for name, (low, high) in RANGES.items():
        if name in value and not (type(value[name]) is int and low <= value[name] <= high):
            raise ValueError(f"Pick a number from {low} to {high}.")
    if "hdr" in value and value["hdr"] not in HDR:
        raise ValueError("Pick one of these.")
    for server_id, on in (value.get("servers") or {}).items():
        _set_output(server_id, preview_thumbnails=bool(on))
    if "chapters" in value:
        plex = main_plex()
        if plex is None:
            raise ValueError("Connect Plex first.")
        _set_output(plex["id"], chapter_thumbnails=bool(value["chapters"]))
    for name, key in SAVED_AS.items():
        if name in value:
            settings.set(key, value[name])
    if "every" in value:
        # Each server has a number of its own that wins over the shared one.
        for entry in _servers():
            _set_output(entry["id"], frame_interval=value["every"])


# ── loudness ─────────────────────────────────────────────────────────────────────────────────────────────────────


def _loudness(entry=None):
    from ...loudness.settings import DEFAULT_KINDS, library_chosen, load_server_loudness
    from ...servers.registry import server_config_from_dict

    entry = entry or main_plex()
    if entry is None:
        return None
    config = server_config_from_dict(entry)
    now = load_server_loudness(config)
    return {
        "on": now.enabled,
        "libraries": [
            {"id": lib.id, "name": lib.name, "on": library_chosen(now, library_id=lib.id, kind=lib.kind)}
            for lib in config.libraries
            if lib.kind in DEFAULT_KINDS
        ],
    }


def _set_loudness(value):
    plex = main_plex()
    if plex is None:
        raise ValueError("Connect Plex first.")

    def payload(entry):
        block = {}
        if "on" in value:
            block["enabled"] = bool(value["on"])
        if "libraries" in value:
            wanted = value["libraries"]
            block["library_ids"] = [
                lib["id"] for lib in _loudness(entry)["libraries"] if wanted.get(lib["id"], lib["on"])
            ]
        return {"loudness": block}

    change(plex["id"], payload)


# ── running them now ─────────────────────────────────────────────────────────────────────────────────────────────


def _unfinished(kind):
    from ..jobs import JobStatus, get_job_manager

    return any(
        j.kind == kind and j.status in (JobStatus.PENDING, JobStatus.RUNNING) for j in get_job_manager().get_all_jobs()
    )


def _make(what):
    if what not in ("previews", "loudness"):
        raise ValueError("Pick preview pictures or loudness.")
    if _unfinished(what):
        raise ValueError("That is already under way.")
    if what == "loudness":
        from ...loudness.job import create_loudness_job

        if not (_loudness() or {}).get("on"):
            raise ValueError("Loudness is off.")
        create_loudness_job(library_name="Loudness", priority=3, source="manual")
        return
    from .api_jobs import _create_scan_job

    picks = [
        {"server_id": s["id"], "library_id": str(lib["id"])}
        for s in _servers()
        if s.get("enabled", True) and _makes_previews(s)
        for lib in s.get("libraries") or []
        if lib.get("enabled", True)
    ]
    if not picks:
        raise ValueError("No library is on.")
    servers = {pick["server_id"] for pick in picks}
    one = servers.pop() if len(servers) == 1 else None
    ids = [pick["library_id"] for pick in picks] if one else []
    _create_scan_job({"priority": 3}, {}, [], one, ids, "Preview pictures", picks=None if one else picks)


# ── scheduled scans ──────────────────────────────────────────────────────────────────────────────────────────────


def _scan(schedule):
    config = schedule.get("config") or {}
    kinds = config.get("job_kinds") or []
    return {
        "id": schedule["id"],
        "on": bool(schedule.get("enabled")),
        "previews": "previews" in kinds,
        "loudness": "loudness" in kinds,
        "new_only": config.get("job_type") == "recently_added",
        "stop": schedule.get("stop_time") or "",
        "next": schedule.get("next_run"),
        **plan_of(schedule["trigger_type"], schedule["trigger_value"]),
    }


def _scans():
    return [_scan(s) for s in get_schedule_manager().get_all_schedules()]


_scan_changes = threading.Lock()  # a scan is read, changed and saved whole: two quick changes go one after the other


def _lookback_hours(trigger):
    """The longest time between two runs of ``trigger``, and an hour for a run that starts late."""
    first = last = trigger.get_next_fire_time(None, datetime.now().astimezone())
    longest, runs = timedelta(0), 0
    while runs < 40 or last - first < timedelta(days=8):  # a whole week, so every gap between chosen days is seen
        after = trigger.get_next_fire_time(last, last + timedelta(seconds=1))
        longest, last, runs = max(longest, after - last), after, runs + 1
    return round(longest.total_seconds() / 3600 + 1, 2)


def _save_scan(value, schedule_id=None):
    """Make or change one. What a script set that has no place on the page (a library, an order) stays as it is."""
    with _scan_changes:
        _write_scan(get_schedule_manager(), value, schedule_id)


def _write_scan(manager, value, schedule_id):
    stored = manager.get_schedule(schedule_id) if schedule_id else None
    if schedule_id and stored is None:
        raise KeyError(schedule_id)
    now = _scan(stored) if stored else {"on": True, "new_only": False, "stop": "", "time": "02:00", "days": list(DAYS)}
    want = {**now, **value}
    kinds = [kind for kind in ("previews", "loudness") if want.get(kind)]
    config = dict((stored or {}).get("config") or {})
    kept = [k for k in config.get("job_kinds") or [] if k not in ("previews", "loudness")]
    if not kinds + kept:
        raise ValueError("Pick at least one thing to do.")
    fields = {
        "config": {
            **config,
            "job_kinds": kinds + kept,
            "job_type": "recently_added" if want["new_only"] else "full_library",
        },
        "enabled": bool(want["on"]),
        "stop_time": want["stop"],
    }
    if stored is None or "time" in value or "days" in value:
        fields["cron_expression"] = cron_of(want["time"] or "02:00", want["days"] or list(DAYS))
    # "Only new ones" covers all that came since the run before. A look-back a script chose is left alone.
    if want["new_only"] and config.get("lookback_hours") in (None, config.get("screen_lookback")):
        kind, when = (
            ("cron", fields["cron_expression"])
            if "cron_expression" in fields
            else (stored["trigger_type"], stored["trigger_value"])
        )
        hours = _lookback_hours(manager._build_trigger(kind, when))
        fields["config"] |= {"lookback_hours": hours, "screen_lookback": hours}
    if stored:
        manager.update_schedule(schedule_id, **fields)
    else:
        manager.create_schedule(name="Scheduled scan", library_name="Scheduled scan", **fields)


# ── helper machines ──────────────────────────────────────────────────────────────────────────────────────────────


def _members(groups, node_id):
    return [m for g in groups for m in g["members"] if m.get("node") == node_id]


def _helpers():
    from .api_nodes import _node_row

    settings, registry = get_settings_manager(), get_registry()
    plex = main_plex() or {}
    agent = (((plex.get("markers") or {}).get("plex")) or {}).get("agent") or {}
    rows = []
    for record in settings.nodes:
        row = _node_row(record, registry.details(record["id"]))
        rows.append(
            {
                "id": row["id"],
                "name": row["name"],
                "url": row["url"],
                "on": row["enabled"],
                "state": "checking" if row["checking"] else row["state"],
                "reason": row["reason"],
                "works": ROLE_WORKER in row["roles"],
                "files": sum(m["count"] for m in _members(settings.worker_groups, record["id"])),
                "folders": row["path_mappings"],
                "writes": ROLE_PLEX_DB in row["roles"] or agent.get("node_id") == record["id"],
                "writing": bool(agent.get("enabled")) and agent.get("node_id") == record["id"],
            }
        )
    return rows


def _set_helper(node_id, value, cards=None):
    from .api_worker_groups import reconcile_group_settings

    settings = get_settings_manager()
    if find_node(settings.nodes, node_id) is None:
        raise KeyError(node_id)
    if "writing" in value:
        plex = main_plex()
        if plex is None:
            raise ValueError("Connect Plex first.")
        change(plex["id"], {"markers": {"plex": {"agent": {"enabled": bool(value["writing"]), "node_id": node_id}}}})
    if "files" not in value:
        return
    files = value["files"]
    if type(files) is not int or not 0 <= files <= 16:
        raise ValueError("Pick a number from 0 to 16.")
    _set_files(node_id, files, cards)
    reconcile_group_settings(settings)


def _set_files(node_id, files, cards=None):
    """How many files the helper works on at once, saved in the worker groups; 0 takes it out of them."""
    settings = get_settings_manager()
    with settings.locked():
        groups = settings.worker_groups
        mine = _members(groups, node_id)
        if not files:
            for group in groups:
                group["members"] = [m for m in group["members"] if m.get("node") != node_id]
            groups = [g for g in groups if g["members"]]
        elif mine:
            rest = sum(m["count"] for m in mine[1:])
            mine[0]["count"] = max(1, files - rest)
        else:
            if cards is None:
                details = get_registry().details(node_id)
                cards = details.gpus if details else []
            groups = [*groups, _helper_group(node_id, files, cards)]
        settings.update_worker_groups(groups)


def _add_helper(value):
    """Ask the machine who it is, add it with the folders both sides know, and give it one file at a time."""
    from .api_nodes import _probe, add_node

    settings = get_settings_manager()
    url, key = str(value.get("url") or "").strip(), str(value.get("key") or "").strip()
    if not url or not key:
        raise ValueError("Fill in the address and the key.")
    found = _probe(url, key)
    if not found["ok"]:
        raise ValueError(found["error"]["message"])
    info = found["info"]
    answer, status = add_node(
        {
            "name": info["node"].get("name") or re.sub(r"^https?://|:\d+/?$", "", url),
            "url": url,
            "key": key,
            "enabled": True,
            "path_mappings": default_mappings_for(settings.get("media_servers") or []),
        }
    )
    if status != 201:
        raise ValueError(answer.get_json()["error"])
    if ROLE_WORKER in info["node"]["roles"]:
        _set_helper(answer.get_json()["id"], {"files": 1}, (info["worker"] or {}).get("gpus") or [])


def _remove_helper(node_id):
    """Take the helper out of the worker groups and forget it, or change nothing at all."""
    from .api_nodes import _used_by, delete_node
    from .api_worker_groups import reconcile_group_settings

    settings = get_settings_manager()
    with settings.locked():  # nothing changes between looking and removing
        if find_node(settings.nodes, node_id) is None:
            raise KeyError(node_id)
        if _used_by(node_id)["servers"]:  # any Plex server, switched off ones too: ``delete_node`` counts them all
            raise ValueError("Reprise writes to Plex through it. Switch that off first.")
        before = settings.worker_groups
        _set_files(node_id, 0)
        answer = delete_node(node_id)
        if isinstance(answer, tuple):
            settings.update_worker_groups(before)
            raise ValueError(answer[0].get_json()["error"])
    reconcile_group_settings(settings)


def _helper_group(node_id, files, cards):
    card = next((g["device"] for g in cards if g.get("device")), None)
    member = {"node": node_id, "resource": "gpu" if card else "cpu", "device": card, "count": files}
    record = find_node(get_settings_manager().nodes, node_id)
    return {
        "id": f"helper-{uuid.uuid4().hex[:8]}",
        "name": record["name"],
        "enabled": True,
        "availability": ALWAYS,
        "members": [{"id": "m1", **member, "job_types": HELPS_WITH[member["resource"]]}],
    }


# ── Emby and Jellyfin ────────────────────────────────────────────────────────────────────────────────────────────


def _others():
    return [
        {
            "id": s["id"],
            "type": s["type"],
            "name": s["name"],
            "url": s["url"],
            "on": bool(s.get("enabled", True)),
            "verify_ssl": bool(s.get("verify_ssl", True)),
            "libraries": [
                {"id": str(lib["id"]), "name": lib.get("name", ""), "on": bool(lib.get("enabled", True))}
                for lib in s.get("libraries") or []
            ],
            "folders": folders_of(s),
        }
        for s in _servers()
        if s["type"] in ("emby", "jellyfin")
    ]


def _connect(value):
    from ...servers.emby_auth import authenticate_emby_with_password
    from ...servers.jellyfin_auth import authenticate_jellyfin_with_password

    kind, url = value.get("type"), str(value.get("url") or "").strip().rstrip("/")
    sign_in = {"emby": authenticate_emby_with_password, "jellyfin": authenticate_jellyfin_with_password}.get(kind)
    if sign_in is None:
        raise ValueError("Pick Emby or Jellyfin.")
    if not re.match(r"https?://[^/]", url):
        raise ValueError("The address starts with http:// or https://.")
    if not str(value.get("username") or "").strip():
        raise ValueError("Fill in the name you sign in with.")
    found = sign_in(base_url=url, username=value["username"].strip(), password=str(value.get("password") or ""))
    if not found.ok:
        raise ValueError(found.message or f"{kind.title()} did not let Reprise in.")
    if any(s.get("server_identity") == found.server_id for s in _servers() if found.server_id):
        raise ValueError("That server is already here.")
    entry, error, _ = add_server(
        {
            "type": kind,
            "name": found.server_name or kind.title(),
            "url": url,
            "auth": {"method": "password", "access_token": found.access_token, "user_id": found.user_id},
            "server_identity": found.server_id,
        }
    )
    if entry is None:
        raise ValueError(error)
    refresh_server_libraries(entry["id"])  # a list it can't read now is asked again from its own page


def add_extras(bp, owner):
    """The routes, on the pages' own blueprint; ``ValueError`` and ``KeyError`` are answered there."""

    def state():
        return jsonify(previews=_previews(), loudness=_loudness(), scans=_scans(), helpers=_helpers(), others=_others())

    @bp.get("/extras")
    @owner
    def extras():
        return state()

    @bp.patch("/extras")
    @owner
    def change_extras():
        data = _body({"previews", "loudness"})
        if "previews" in data:
            _set_previews(data["previews"])
        if "loudness" in data:
            _set_loudness(data["loudness"])
        return state()

    @bp.post("/extras/make")
    @owner
    def make():
        _make(_body({"what"}).get("what"))
        return state()

    fields = {"on", "previews", "loudness", "new_only", "stop", "time", "days"}

    @bp.post("/extras/scans")
    @owner
    def new_scan():
        _save_scan(_body(fields))
        return state()

    @bp.patch("/extras/scans/<scan_id>")
    @owner
    def change_scan(scan_id):
        _save_scan(_body(fields), scan_id)
        return state()

    @bp.delete("/extras/scans/<scan_id>")
    @owner
    def remove_scan(scan_id):
        if not get_schedule_manager().delete_schedule(scan_id):
            raise KeyError(scan_id)
        return state()

    @bp.patch("/extras/helpers/<node_id>")
    @owner
    def change_helper(node_id):
        _set_helper(node_id, _body({"files", "writing"}))
        return state()

    @bp.post("/extras/helpers")
    @owner
    def new_helper():
        _add_helper(_body({"url", "key"}))
        return state()

    @bp.delete("/extras/helpers/<node_id>")
    @owner
    def remove_helper(node_id):
        _remove_helper(node_id)
        return state()

    @bp.post("/extras/servers")
    @owner
    def connect_other():
        _connect(_body({"type", "url", "username", "password"}))
        return state()

    @bp.patch("/extras/servers/<server_id>")
    @owner
    def change_other(server_id):
        value = _body({"on", "url", "verify_ssl", "libraries", "folders", "were"})
        if _server(server_id)["type"] not in ("emby", "jellyfin"):
            raise KeyError(server_id)  # Plex is changed with the other settings, where a new address is checked first
        change(server_id, lambda entry: server_payload(entry, value))
        return state()
