"""Whether Reprise can see what it needs: the folders the libraries use, and Plex's own database.

Cheap and read-only: saved settings and a few ``stat`` calls. It never asks Plex anything and never opens its database.
"""

from __future__ import annotations

import os
from typing import Any

from ..config.paths import detect_unhealthy_media_mounts
from ..markers.fs import filesystem_type, is_network_filesystem
from ..markers.publishers.plex_db import plex_db_path, plex_machine_identifier
from ..servers.ownership import path_mapping_candidates

# Where Plex's whole config folder is shared with Reprise when nothing else is saved (what the docs and the template use).
SUGGESTED_PLEX_FOLDER = "/plex"

# Why Plex's database can't be used, as one plain sentence about the folder (the caller names the server).
_DATABASE_PROBLEMS = {
    "folder_unset": (
        "the Plex config folder isn't set in Reprise. Enter {suggested} in Settings, Expert, Plex's folder, "
        "and share Plex's whole “Plex Media Server” folder with Reprise at that path, read-write."
    ),
    "folder_missing": (
        "{folder} isn't there inside Reprise. Share Plex's whole “Plex Media Server” folder with Reprise at {folder}, "
        "read-write."
    ),
    "database_missing": (
        "{folder} is shared, but Plex's database isn't in it (Reprise looked for {database}). Only part of Plex's "
        "folder is shared, for example just Media/localhost. Share the whole “Plex Media Server” folder with Reprise, "
        "read-write."
    ),
    "identity_unreadable": (
        "Plex's Preferences.xml isn't in {folder}, so Reprise can't tell whose database this is. Share the whole "
        "“Plex Media Server” folder, not just a part of it."
    ),
    "identity_mismatch": (
        "the folder at {folder} belongs to a different Plex server than the one Reprise is connected to. Share the "
        "“Plex Media Server” folder of this Plex."
    ),
    "read_only": (
        "Plex's database is there, but Reprise isn't allowed to write to it. Share the folder read-write (without "
        "the read-only option) and run Reprise as the user that owns Plex's files (on Unraid that is usually PUID 99 "
        "and PGID 100)."
    ),
    "network_share": (
        "Plex's database is on a network share ({filesystem}). Reprise has to run on the same machine as Plex and see "
        "its folder directly, because SQLite can't share its file locks over a network."
    ),
}


def _folder_state(path: str) -> str:
    """``ok``, ``missing``, ``empty`` or ``unreadable``: the probes the media-mount banner uses, on one folder."""
    try:
        if not os.path.isdir(path):
            return "missing"
        with os.scandir(path) as entries:
            return "ok" if next(entries, None) is not None else "empty"
    except PermissionError:
        return "unreadable"
    except OSError:
        return "missing"


def library_folders(cfg: Any, library: Any) -> list[dict[str, Any]]:
    """What Reprise can see of each folder Plex reports for one library, after the server's path mappings."""
    folders = []
    for plex_path in library.remote_paths:
        states = [
            (local, prefix, _folder_state(local))
            for local, prefix in path_mapping_candidates(plex_path, cfg.path_mappings)
        ]
        local, prefix, issue = next((s for s in states if s[2] == "ok"), states[0])
        mount_issue = None
        if issue != "ok" and prefix is not None:
            mount_issue = next((i["issue"] for i in detect_unhealthy_media_mounts([{"local_prefix": prefix}])), None)
        folders.append(
            {
                "server_id": cfg.id,
                "server_name": cfg.name or "Plex",
                "library": library.name,
                "plex_path": plex_path,
                "container_path": local,
                "mount": prefix or plex_path,
                "mapped": prefix is not None,
                "issue": None if issue == "ok" else issue,
                "mount_issue": mount_issue,
            }
        )
    return folders


def folder_sentence(folder: dict[str, Any]) -> str:
    """One missing folder, in plain words: what Plex calls it, where Reprise looks, and which mount to add."""
    where, plex_path, local, mount = folder["library"], folder["plex_path"], folder["container_path"], folder["mount"]
    if folder["issue"] == "empty":
        return (
            f"{where}: {local} is there but empty. If your files are on a network share, it may not have been ready "
            "when Reprise started. Restart Reprise once the share is up."
        )
    if folder["issue"] == "unreadable":
        return (
            f"{where}: Reprise can't read {local}. Check the share's permissions for the user Reprise runs as "
            "(PUID and PGID)."
        )
    if not folder["mapped"]:
        return (
            f"{where}: Plex calls this folder {plex_path}. Reprise looks for the same path and finds nothing there. "
            f"Share it with Reprise at {plex_path}, read-only, or add a path mapping to where you did share it "
            "in Settings, Servers and sources, Folders."
        )
    if folder["mount_issue"] is None:
        return (
            f"{where}: Reprise looks for {plex_path} at {local}. {mount} is shared, but that folder isn't inside it. "
            "Check the folder name and the path mapping in Settings, Servers and sources, Folders."
        )
    return (
        f"{where}: Plex calls this folder {plex_path}. Reprise looks for it at {local} and finds nothing there. "
        f"Share the folder that holds it with Reprise at {mount}, read-only."
    )


def plex_database_findings(config: Any) -> dict[str, Any]:
    """Whether Plex's own database is visible to Reprise for one Plex server, and if not, exactly what is missing.

    The first three checks (config folder set, folder there, database file in it) are what turning sending on looks at
    before it tries an episode. The rest are what that episode check would later refuse for, read from the same files
    without opening the database: Plex's Preferences.xml, write access, a network share.

    Args:
        config: One Plex server's ``ServerConfig``.

    Returns:
        ``server_id``, ``server_name``, ``config_folder``, ``database_path``, ``database_found`` (the test for turning it on),
        ``problem`` (None when nothing is wrong, else a key of ``_DATABASE_PROBLEMS``) and ``message``, the plain
        sentence for that problem ("" when there is none).
    """
    folder = str((config.output or {}).get("plex_config_folder") or "").strip()
    database = plex_db_path(folder) if folder else ""
    found = bool(database) and os.path.isfile(database)
    filesystem = ""
    problem: str | None = None
    if not folder:
        problem = "folder_unset"
    elif not os.path.isdir(folder):
        problem = "folder_missing"
    elif not found:
        problem = "database_missing"
    else:
        identity = plex_machine_identifier(folder)
        if not identity:
            problem = "identity_unreadable"
        elif config.server_identity and identity != config.server_identity:
            problem = "identity_mismatch"
        else:
            filesystem = filesystem_type(os.path.realpath(database)) or ""
            files = [path for path in (database, f"{database}-wal", f"{database}-shm") if os.path.exists(path)]
            if is_network_filesystem(filesystem):
                problem = "network_share"
            elif not all(os.access(path, os.W_OK) for path in files) or not os.access(
                os.path.dirname(database), os.W_OK | os.X_OK
            ):
                problem = "read_only"
    message = (
        _DATABASE_PROBLEMS[problem].format(
            suggested=SUGGESTED_PLEX_FOLDER, folder=folder, database=database, filesystem=filesystem
        )
        if problem
        else ""
    )
    return {
        "server_id": config.id,
        "server_name": config.name or "Plex",
        "config_folder": folder,
        "database_path": database or None,
        "database_found": found,
        "problem": problem,
        "message": message,
    }


def sending_refusal(findings: list[dict[str, Any]]) -> str:
    """The refusal when no Plex database file is visible: the first server's specific problem."""
    why = findings[0]["message"] if findings and findings[0]["message"] else "no Plex server is connected."
    return f"Sending to Plex needs Plex's database, and Reprise can't see it: {why}"
