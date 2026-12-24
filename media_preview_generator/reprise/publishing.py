"""Reviewed Plex publication with a durable, deliberately non-atomic app journal.

The app and Plex are separate databases. An intent is committed in markers.db
before Plex can commit. Interrupted intents are classified by exact snapshots;
recovery never repeats a write. Plex's version number is never a reason to refuse: only a database that proves the
representation Reprise relies on (``_snapshot`` and ``_plan``) is written. The old publisher's broad replacement and version-winner logic are
not authorization and are not used here.
"""

from __future__ import annotations

import copy
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from urllib.parse import urlsplit

from loguru import logger

from ..markers.models import Marker, MarkerType
from ..markers.publishers import plex_db
from ..markers.publishers.base import Capability
from . import chapters, credits_rules
from .admission import stable_metadata
from .identity import is_current, one_look, realpath
from .models import (
    AUTO_ACTOR,
    READS_AGAIN,
    NothingToPublish,
    PlaybackIdentity,
    PublicationRefused,
    chapter_says_story,
    is_owner_span,
    scene_follows,
)
from .review import NO_CURRENT_ANALYSIS, plex_projection
from .store import RevisionConflict


class PublicationConflict(RevisionConflict, ValueError):
    """The reviewed state or the external database no longer matches."""


# How long a queued send waits before its first retry, doubling after each failure up to the longest wait.
QUEUE_RETRY_S = 5 * 60
QUEUE_RETRY_MAX_S = 6 * 3600

COPIES_DISAGREE = "Playable versions, audio tracks, or shared-file siblings disagree"

# What the owner is told when sending to Plex is refused. The refusals above and in ``review.py`` are worded for the
# code (they name generations, bindings and revisions); each group of them is one sentence here that says what happened
# and what to do. Keyed by the exact refusal text, without its final full stop.
_CHANGED_SINCE_REVIEW = f"This episode's file or analysis changed meanwhile. {READS_AGAIN}"
_NO_MATCH = f"Plex's entry for this episode no longer matches the file Reprise read. {READS_AGAIN}"
_FILE_CHANGED = f"The file's size or length changed in Plex. {READS_AGAIN}"
_CONNECTIONS = "Settings, Servers and sources"
_SETTINGS_CHANGED = f"The Plex server or library settings in Reprise changed. Check {_CONNECTIONS}, then try again."
_UNREADABLE_MARKER = (
    "Plex has a skip marker here that Reprise can't read, so it left it alone. "
    "Remove or fix that marker in Plex, then try again."
)
_UNKNOWN_DATABASE = (
    "Plex's database is laid out differently from what Reprise expects (Plex may have changed it in an update), "
    "so Reprise didn't change it. Nothing was sent."
)
_PLEX_ROWS_CHANGED = "Plex's rows for the item changed since the send; undo refused"
_NOT_UNDOABLE = "The change is not in an applied state"
_UNCERTAIN = "The change is uncertain; check Plex again before retrying"
_DATABASE_MOVED = "Plex's database changed while Reprise was working, so nothing was sent. Try again."
_WHICH_COPY = f"Reprise doesn't know which copy of this file in Plex to use. {READS_AGAIN}"
_OWNER_SENTENCES = {
    "Reprise Plex writes are disabled": "Sending to Plex is turned off. Turn it on in Settings, Skips, then try again.",
    "A trusted service actor is required": "Only Reprise itself can send this. Try again from Reprise.",
    "The bound Plex server is not enabled": f"This episode's Plex server isn't turned on in Reprise. Turn it on in {_CONNECTIONS}.",
    "Publication requires the local Plex database": "Reprise can't see Plex's database folder. Check Settings, Expert, Limits.",
    "The local database belongs to a different Plex server": (
        "The Plex database Reprise can see belongs to a different Plex server. Check the folder in Settings, Expert, Limits."
    ),
    "The connected Plex server identity changed": (
        f"The Plex server behind this connection has changed. Check {_CONNECTIONS}."
    ),
    "Plex no longer resolves the exact metadata item": (
        f"Plex no longer lists this episode the way it did. {READS_AGAIN}"
    ),
    "Plex no longer resolves the exact single-part media version": (
        f"Plex no longer lists this file the way it did. {READS_AGAIN}"
    ),
    "Plex playback part, duration, size, or selected audio changed": (
        f"The file's length, size or audio changed in Plex. {READS_AGAIN}"
    ),
    "The local Plex database did not pass its safety checks": (
        "Plex's database failed Reprise's safety checks, so nothing was changed. Try again later."
    ),
    "An exact playback identity is required": _WHICH_COPY,
    "An exact playback identity and revision are required": _WHICH_COPY,
    "The publication target is not current and uniquely bound": (
        f"Reprise can't be sure which Plex item this is. {READS_AGAIN}"
    ),
    "The selected library or path mapping is no longer authorized": (
        f"This library or folder isn't set up in Reprise any more. Check {_CONNECTIONS}, then try again."
    ),
    "Plex no longer has the selected part": "Plex no longer has this file.",
    "Plex metadata is missing or deleted": "Plex no longer has this episode.",
    "The Plex database schema is unsupported": _UNKNOWN_DATABASE,
    "Plex tagging columns differ from the verified representation": _UNKNOWN_DATABASE,
    "Shared-file metadata is too ambiguous to publish": (
        "Several Plex items share this file, and Reprise can't tell which one to change. Nothing was sent."
    ),
    "Stacked or missing playable parts are unsupported": "Reprise can't send skips for a file that is split into parts.",
    "Every playable version and shared-file sibling needs an unambiguous reviewed binding": (
        f"Reprise has not read every copy of this episode yet. {READS_AGAIN}"
    ),
    "A playable media version or its evidence is no longer current": _CHANGED_SINCE_REVIEW,
    "The reviewed revision changed": _CHANGED_SINCE_REVIEW,
    "The approved revision, evidence, or track bindings changed": _CHANGED_SINCE_REVIEW,
    "Every playable audio track must be bound and reviewed": (
        f"Reprise has not read every audio track of this file yet. {READS_AGAIN}"
    ),
    "The selected audio stream generation changed": _CHANGED_SINCE_REVIEW,
    "The media file generation changed": _CHANGED_SINCE_REVIEW,
    "Plex media size or duration changed": _FILE_CHANGED,
    "Plex part duration changed": _FILE_CHANGED,
    "The bound server configuration disappeared": _SETTINGS_CHANGED,
    "The bound library, path mapping, or authorization changed": _SETTINGS_CHANGED,
    "Plex now points to a different media file": (f"Plex now points to a different file. {READS_AGAIN}"),
    "The exact playback binding changed": _NO_MATCH,
    "Playback identity differs from the reviewed file": _NO_MATCH,
    "The selected exact playback identity is not current": _NO_MATCH,
    "The selected playback identity is not uniquely bound": _NO_MATCH,
    "The playback binding generation changed": _NO_MATCH,
    "The part key is not an exact token-free playback path": "Plex gave a file address Reprise can't use. Nothing was sent.",
    COPIES_DISAGREE: ("The copies of this episode in Plex don't agree with each other. Nothing was sent."),
    "Plex must have exactly one existing marker tag": _UNREADABLE_MARKER,
    "Existing Plex marker representation is unsupported": _UNREADABLE_MARKER,
    "Existing Plex marker encoding is unsupported": _UNREADABLE_MARKER,
    "Existing Plex marker bounds are unsupported": _UNREADABLE_MARKER,
    "Existing Plex part encoding is unsupported": _UNREADABLE_MARKER,
    "Existing Plex part markers are unsupported": _UNREADABLE_MARKER,
    "The Plex database file was replaced": _DATABASE_MOVED,
    "Plex database generation changed": _DATABASE_MOVED,
    "Plex rows or part generation changed; publication refused": _DATABASE_MOVED,
    "Plex did not retain the exact planned state": (
        "Plex didn't keep the change exactly as Reprise sent it. Check the episode in Plex."
    ),
    "Publication is not in the required state; recover interrupted intents instead of replaying": (
        "This change was interrupted. Check what happened instead of sending it again."
    ),
    "The publication intent was already recovered": "This interrupted change was already checked.",
    _PLEX_ROWS_CHANGED: (
        "Plex's skip markers for this episode have changed since Reprise sent them (Plex or someone else edited "
        "them), so Undo left them alone and nothing was changed."
    ),
    _NOT_UNDOABLE: "This change isn't applied, so there is nothing to undo.",
    _UNCERTAIN: ("Reprise can't tell whether Plex took this change. Look at the episode in Plex."),
    "Plex's rows match neither the state before nor after this change": (
        "Plex's markers for this episode match neither what they were before this change nor what Reprise sent, "
        "so Reprise can't settle it. Nothing was changed."
    ),
}


# Refusals that say nothing about the approval itself: Plex's database was in the way (a busy or moving file, a layout
# Reprise doesn't know yet). The approval stays and is sent again by itself later (``ReprisePublisher.queue_send``).
_TRY_AGAIN_LATER = frozenset(
    {_UNKNOWN_DATABASE, _DATABASE_MOVED, _OWNER_SENTENCES["The local Plex database did not pass its safety checks"]}
)


def plex_moved_on(exc):
    """Whether a send was refused, before anything was written, only because Plex wrote to its database meanwhile (its
    nightly work adds over a hundred entries a minute): the same send works a moment later."""
    return owner_sentence(exc) == _DATABASE_MOVED


def worth_trying_again(exc):
    """Whether a refused send is worth repeating later with no change from the owner: Plex or its database could not
    be reached or read right now, or its layout is one this Reprise does not know (a later Reprise may)."""
    state = getattr(exc, "state", None)
    return (
        isinstance(exc, OSError | sqlite3.OperationalError)
        or state in (Capability.UNSUPPORTED_SCHEMA, Capability.UNREACHABLE)
        or owner_sentence(exc) in _TRY_AGAIN_LATER
    )


# Refusals that say the episode moved on since its analysis was read: the file, its Plex item, one of its copies or the
# analysis itself is no longer what was reviewed. That approval can never go through as it stands, whatever is tried
# again, and a fresh analysis (which Reprise starts by itself) is the cure, so there is nothing for the owner to do.
_STALE_ANALYSIS = frozenset(
    {
        _CHANGED_SINCE_REVIEW,
        _NO_MATCH,
        _FILE_CHANGED,
        _OWNER_SENTENCES["Every playable version and shared-file sibling needs an unambiguous reviewed binding"],
        NO_CURRENT_ANALYSIS,
    }
)


def needs_fresh_analysis(exc):
    """Whether a refused send says only that the episode changed since it was analysed (its file, its Plex item, one of
    its copies or the analysis itself): the same approval can never be sent, and nothing the owner does helps."""
    return owner_sentence(exc) in _STALE_ANALYSIS


def owner_sentence(exc):
    """Why a send, or an undo, was refused, as one plain sentence with what to do next. A refusal this table does not
    know is already worded for the owner (the limits in ``policy.py`` and ``review.py``, Plex's own database errors)
    and is shown as it came."""
    if getattr(exc, "state", None) is Capability.UNSUPPORTED_SCHEMA:  # what the database writer found in Plex's tables
        return _UNKNOWN_DATABASE
    text = str(exc).strip().rstrip(".") or type(exc).__name__
    return _OWNER_SENTENCES.get(text) or f"{text}."


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _rows(conn, sql, args=()):
    cursor = conn.execute(sql, args)
    names = [x[0] for x in cursor.description]
    return [dict(zip(names, row, strict=False)) for row in cursor.fetchall()]


def _selected(conn, table, column, values):
    # All identifiers are fixed call-site constants, never request data.
    if not values:
        return []
    marks = ",".join("?" for _ in values)
    return _rows(conn, f'SELECT * FROM "{table}" WHERE "{column}" IN ({marks}) ORDER BY id', tuple(values))


def _live(row):
    return row.get("deleted_at") is None


def _marker_view(snapshot):
    """The part of a snapshot an undo or a recovery compares: the item's skip-marker rows, its media parts and the
    table layout. The rest of what Plex keeps for the item (ratings, cast, chapters, other tags, analysis of the
    streams) is Plex's own, changes on every refresh and is never written by a publication, so it never decides
    whether Plex still holds what Reprise sent."""
    marker_tags = {t["id"] for t in snapshot["tags"] if t["tag_type"] == 12}
    return {
        "taggings": [t for t in snapshot["taggings"] if t["tag_id"] in marker_tags],
        "media_parts": snapshot["media_parts"],
        "schema": snapshot["schema"],
    }


def _served_spans(snapshot, kind):
    """The ``(start_ms, end_ms)`` Plex serves for ``kind`` in a snapshot, each once, in order."""
    tags = {t["id"] for t in snapshot["tags"] if t["tag_type"] == 12}
    spans = set()
    for row in snapshot["taggings"]:
        if row["tag_id"] in tags and row["text"] == kind:
            spans.add(
                plex_db._served_times(
                    MarkerType(kind),
                    row["time_offset"],
                    row["end_time_offset"],
                    plex_db._row_is_final(row["extra_data"]),
                )
            )
    return sorted(spans)


def _projection(ranges):
    return [(r.kind, r.start_ms, r.end_ms) for r in ranges]


def _plex_skips(snapshot):
    """``{(kind, start_ms, end_ms)}``: each intro or credits Plex serves right now that is the only one of its kind on
    every item of the snapshot, with the same times on all of them. A kind with several markers is left out, and so is
    everything when a row cannot be read (the plan refuses such a row)."""
    tags = {t["id"] for t in snapshot["tags"] if t["tag_type"] == 12}
    items = {m["id"] for m in snapshot["metadata_items"] if _live(m)}
    held = {}  # (item, kind) -> the served (start_ms, end_ms) of each row
    for row in snapshot["taggings"]:
        if row["tag_id"] not in tags or row["metadata_item_id"] not in items:
            continue
        try:
            fields, _ = plex_db.decode_extra_data(row["extra_data"])
            served = plex_db._served_times(
                MarkerType(row["text"]), row["time_offset"], row["end_time_offset"], fields.get("pv:final") == "1"
            )
        except (plex_db.PublishError, ValueError, TypeError):
            return frozenset()
        held.setdefault((row["metadata_item_id"], row["text"]), []).append(served)
    same = set()
    for kind in {kind for _, kind in held}:
        per_item = [held.get((item, kind), []) for item in items]
        if len(per_item[0]) == 1 and all(markers == per_item[0] for markers in per_item):
            same.add((kind, *per_item[0][0]))
    return frozenset(same)


# The index of the changes that are being written holds only those, and SQLite uses it for these very words only.
_UNFINISHED = "state IN ('applying','undoing')"


class ReprisePublisher:
    def __init__(self, store, registry, service, *, writes_enabled=False):
        self.store, self.registry, self.service = store, registry, service
        self.writes_enabled = writes_enabled is True
        with self._journal() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS reprise_publication_changes (
                id TEXT PRIMARY KEY, media_version_id TEXT NOT NULL,
                state TEXT NOT NULL, actor TEXT NOT NULL, updated_actor TEXT NOT NULL,
                created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL,
                payload TEXT NOT NULL)""")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS reprise_publication_media ON reprise_publication_changes(media_version_id,created_at)"
            )
            # Nearly every change is "applied": an index that starts with the state led the pages through all of them.
            conn.execute("DROP INDEX IF EXISTS reprise_publication_recent")
            conn.execute(
                "CREATE INDEX IF NOT EXISTS reprise_publication_sent ON reprise_publication_changes(actor,updated_at) "
                "WHERE state='applied'"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS reprise_publication_unfinished ON reprise_publication_changes(state) "
                f"WHERE {_UNFINISHED}"
            )
            # Approvals Reprise could not send yet (Plex or its database was in the way). They stay approved; the
            # queue only says which ones to send again by itself, and when.
            conn.execute("""CREATE TABLE IF NOT EXISTS reprise_send_queue (
                media_version_id TEXT PRIMARY KEY, reason TEXT NOT NULL, queued_at INTEGER NOT NULL,
                tries INTEGER NOT NULL, retry_after INTEGER NOT NULL)""")

    @contextmanager
    def _journal(self):
        # MarkerStore normally uses NORMAL for analysis throughput. A publish
        # intent must be fsynced before the independent Plex database commits.
        marker = self.store.marker_store
        with marker._lock:
            previous = marker._conn.execute("PRAGMA synchronous").fetchone()[0]
            marker._conn.execute("PRAGMA synchronous=FULL")
            try:
                with self.store.transaction() as conn:
                    yield conn
            finally:
                marker._conn.execute(f"PRAGMA synchronous={int(previous)}")

    def _enabled(self):
        if not self.writes_enabled:
            raise ValueError("Reprise Plex writes are disabled")

    @staticmethod
    def _actor(actor):
        # HTTP adapters supply the authenticated owner; never accept an actor
        # from the request body. This check is not an authentication mechanism.
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("A trusted service actor is required")

    def _database_for(self, server_id, identity):
        cfg = self.registry.get_config(server_id)
        server = self.registry.get(server_id)
        if not cfg or not cfg.enabled or getattr(cfg.type, "value", cfg.type) != "plex" or not server:
            raise ValueError("The bound Plex server is not enabled")
        folder = str((cfg.output or {}).get("plex_config_folder") or "").strip()
        path = plex_db.PlexMarkerPublisher.db_path_for(cfg)
        if not folder or not path:
            raise ValueError("Publication requires the local Plex database")
        if plex_db.plex_machine_identifier(folder) != identity.plex_machine_identifier:
            raise PublicationConflict("The local database belongs to a different Plex server")
        live = server._plex_http("get", "/identity").json()["MediaContainer"]
        if str(live.get("machineIdentifier", "")) != identity.plex_machine_identifier:
            raise PublicationConflict("The connected Plex server identity changed")
        items = (
            server._plex_http("get", f"/library/metadata/{identity.rating_key}")
            .json()["MediaContainer"]
            .get("Metadata", [])
        )
        items = [item for item in items if str(item.get("ratingKey")) == identity.rating_key]
        if len(items) != 1:
            raise PublicationConflict("Plex no longer resolves the exact metadata item")
        media = [m for m in items[0].get("Media", []) if str(m.get("id")) == identity.media_id]
        if len(media) != 1 or len(media[0].get("Part", [])) != 1:
            raise PublicationConflict("Plex no longer resolves the exact single-part media version")
        part = media[0]["Part"][0]
        audio = [
            s
            for s in part.get("Stream", [])
            if str(s.get("streamType")) == "2" and str(s.get("id")) == identity.audio_stream_id
        ]
        if (
            str(part.get("id")) != identity.part_id
            or urlsplit(str(part.get("key", ""))).path != identity.part_key
            or int(part.get("size") or 0) != identity.part_size_bytes
            or int(media[0].get("duration") or items[0].get("duration") or 0) != identity.duration_ms
            or len(audio) != 1
        ):
            raise PublicationConflict("Plex playback part, duration, size, or selected audio changed")
        db = plex_db.LocalPlexDb(lambda: path)
        report = db.file_checks(deadline=time.monotonic() + 10)
        if not report.ready:
            raise ValueError("The local Plex database did not pass its safety checks")
        return db

    def validate_target(self, media_version_id, identity):
        """Read-only prerequisite check for the owner's publication switch."""
        if not isinstance(identity, PlaybackIdentity):
            raise ValueError("An exact playback identity is required")
        version = self.store.resolve_binding(identity)
        bindings = [b for b in self.store.get_bindings(media_version_id) if b[0] == identity]
        if not version or version.id != media_version_id or not is_current(version) or len(bindings) != 1:
            raise PublicationConflict("The publication target is not current and uniquely bound")
        if not self.service._valid_binding(version, *bindings[0]):
            raise PublicationConflict("The selected library or path mapping is no longer authorized")
        server_id = bindings[0][1]
        db = self._database_for(server_id, identity)
        with db._database(read_only=True, deadline=time.monotonic() + 10) as conn:
            conn.execute("BEGIN")
            snapshot = self._snapshot(conn, identity)
            if not any(str(p["id"]) == identity.part_id and _live(p) for p in snapshot["media_parts"]):
                raise PublicationConflict("Plex no longer has the selected part")
        return {"ready": True, "server_id": server_id, "machine_identifier": identity.plex_machine_identifier}

    def _snapshot(self, conn, identity):
        try:
            plex_db.LocalPlexDb._check_schema(conn)
        except plex_db.PublishError as exc:
            raise ValueError("The Plex database schema is unsupported") from exc
        # Include the entire shared-file component, not just siblings selected
        # by the legacy writer's same-version-files heuristic.
        keys = {int(identity.rating_key)}
        while True:
            metadata = _selected(conn, "metadata_items", "id", sorted(keys))
            media = _selected(conn, "media_items", "metadata_item_id", sorted(keys))
            parts = _selected(conn, "media_parts", "media_item_id", [m["id"] for m in media])
            files = sorted({p["file"] for p in parts if _live(p) and p.get("file")})
            siblings = _selected(conn, "media_parts", "file", files)
            sibling_media = _selected(conn, "media_items", "id", sorted({p["media_item_id"] for p in siblings}))
            expanded = keys | {m["metadata_item_id"] for m in sibling_media}
            if expanded == keys:
                break
            if len(expanded) > 100:
                raise ValueError("Shared-file metadata is too ambiguous to publish")
            keys = expanded
        streams = _selected(conn, "media_streams", "media_item_id", [m["id"] for m in media])
        taggings = _selected(conn, "taggings", "metadata_item_id", sorted(keys))
        tags = _rows(
            conn,
            "SELECT * FROM tags WHERE tag_type=12 OR id IN (SELECT tag_id FROM taggings WHERE metadata_item_id IN ("
            + ",".join("?" for _ in keys)
            + ")) ORDER BY id",
            tuple(sorted(keys)),
        )
        schema = _rows(
            conn,
            "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE tbl_name IN ('tags','taggings','metadata_items','media_items','media_parts','media_streams') ORDER BY type,name",
        )
        sequence = _rows(conn, "SELECT name,seq FROM sqlite_sequence WHERE name='taggings' ORDER BY name")
        return {
            "metadata_items": metadata,
            "media_items": media,
            "media_parts": parts,
            "media_streams": streams,
            "taggings": taggings,
            "tags": tags,
            "schema": schema,
            "tagging_sequence": sequence,
        }

    @one_look()
    def _canonical(
        self, snapshot, identity, media_version_id, expected_revision, actor=AUTO_ACTOR, remove=(), restore=None
    ):
        """What every playable version of the item says it should hold: ``(canonical, projection)``. A ``remove``
        (kinds the owner takes out of Plex altogether) or a ``restore`` (an owner's change taken back) projects
        nothing: what Plex will hold does not come from the analysis, so the versions have nothing to disagree about."""
        media = [m for m in snapshot["media_items"] if _live(m)]
        metadata = {m["id"]: m for m in snapshot["metadata_items"]}
        if not media or any(not _live(m) for m in metadata.values()):
            raise PublicationConflict("Plex metadata is missing or deleted")
        if {m["metadata_item_id"] for m in media} != set(metadata):
            raise PublicationConflict("Plex metadata is missing or deleted")
        plex_now = _plex_skips(snapshot)
        # Only this item's bindings (by the primary key): reading every file of the server took most of a send, since
        # each row fetched waits for the interpreter while an analysis runs in this process.
        items = sorted({str(m["metadata_item_id"]) for m in media})
        with self.store.marker_store._reading(snapshot=True) as conn:
            bindings = _rows(
                conn,
                "SELECT * FROM reprise_bindings WHERE machine=? AND active=1 "  # noqa: S608 - only "?" marks
                f"AND rating_key IN ({','.join('?' * len(items))}) "
                "ORDER BY rating_key,media_id,part_id,audio_id,version_id",
                (identity.plex_machine_identifier, *items),
            )
        canonical, wanted, own, lengths, scene_ends, over_chapter = [], None, None, set(), set(), set()
        selected_found = False
        for item in media:
            parts = [p for p in snapshot["media_parts"] if p["media_item_id"] == item["id"] and _live(p)]
            if len(parts) != 1:
                raise ValueError("Stacked or missing playable parts are unsupported")
            part = parts[0]
            matches = [
                b
                for b in bindings
                if (b["rating_key"], b["media_id"], b["part_id"])
                == (str(item["metadata_item_id"]), str(item["id"]), str(part["id"]))
            ]
            version_ids = {b["version_id"] for b in matches}
            if len(version_ids) != 1:
                raise ValueError("Every playable version and shared-file sibling needs an unambiguous reviewed binding")
            version_id = version_ids.pop()
            version = self.store.get_media(version_id)
            result = self.store.get_result(version_id)
            stale = "A playable media version or its evidence is no longer current"
            if not version or not is_current(version) or not result:
                raise PublicationConflict(stale)
            # A removal or a restore is a person's and takes nothing from the analysis.
            from_owner = bool(remove or restore)
            # Without an analysis that counts, a send by a person still writes the exact skips a person set.
            unbacked = actor != AUTO_ACTOR and not from_owner and not self.service.analysis_sound(result)
            if result.freshness != "current" and not (unbacked or from_owner):
                raise PublicationConflict(stale)
            scene_ends.update(r.end_ms for r in result.ranges if scene_follows(r) and r.review_status == "approved")
            over_chapter.update(
                (r.start_ms, r.end_ms) for r in result.ranges if chapter_says_story(r) and r.review_status == "approved"
            )
            if version_id == media_version_id and result.result_revision != expected_revision:
                raise PublicationConflict("The reviewed revision changed")
            audio = [
                s for s in snapshot["media_streams"] if s["media_part_id"] == part["id"] and s["stream_type_id"] == 2
            ]
            track_ids = {str(s["id"]) for s in audio}
            signature = json.loads(version.stream_signature)
            tracks = signature.get("audio_streams", [])
            if (
                not track_ids
                or {b["audio_id"] for b in matches} != track_ids
                or {str(t["plex_id"]) for t in tracks} != track_ids
                or len(matches) != len(track_ids)
            ):
                raise ValueError("Every playable audio track must be bound and reviewed")
            for stream in audio:
                track = next(t for t in tracks if str(t["plex_id"]) == str(stream["id"]))
                if int(track["index"]) != stream["index"]:
                    raise PublicationConflict("The selected audio stream generation changed")
            if part.get("size") != version.size_bytes or item.get("duration") != version.duration_ms:
                raise PublicationConflict("Plex media size or duration changed")
            if part.get("duration") not in (None, version.duration_ms):
                raise PublicationConflict("Plex part duration changed")
            from ..servers.ownership import apply_path_mappings

            for server_id in {b["server_id"] for b in matches}:
                cfg = self.registry.get_config(server_id)
                if not cfg:
                    raise PublicationConflict("The bound server configuration disappeared")
                candidates = apply_path_mappings(part["file"], cfg.path_mappings)
                if version.canonical_path not in {realpath(p) for p in candidates}:
                    raise PublicationConflict("Plex now points to a different media file")
            for binding in matches:
                bound = PlaybackIdentity(**json.loads(binding["identity"]))
                if self.store.resolve_binding(bound) != version:
                    raise PublicationConflict("The exact playback binding changed")
                if (bound.part_size_bytes, bound.duration_ms) != (version.size_bytes, version.duration_ms):
                    raise PublicationConflict("Playback identity differs from the reviewed file")
                if (
                    not bound.part_key.startswith(f"/library/parts/{part['id']}/")
                    or "?" in bound.part_key
                    or "#" in bound.part_key
                ):
                    raise ValueError("The part key is not an exact token-free playback path")
                if from_owner:
                    projection = []
                else:
                    if unbacked:
                        sendable = self.service.sendable_ranges(result, bound)
                        if not sendable:
                            raise PublicationConflict(stale)
                    else:
                        sendable = self.service.eligible_ranges(result, bound)
                    projected = plex_projection(
                        result,
                        bound,
                        sendable,
                        plex_now,
                        self.store.chapters_of([version_id]).get(version_id, ()),
                        spans_only=unbacked,
                    )
                    projection = _projection(projected)
                # credits that run to the end of each file are one skip, however long each file is
                shape = [
                    (kind, start, None if kind == "credits" and end >= version.duration_ms else end)
                    for kind, start, end in projection
                ]
                if wanted is None:
                    wanted = shape
                elif shape != wanted:
                    raise ValueError(COPIES_DISAGREE)
                if bound == identity and version_id == media_version_id:
                    selected_found, own = True, projection
            lengths.add(version.duration_ms)
            canonical.append({"version": asdict(version), "result": asdict(result), "bindings": matches})
        if not selected_found:
            raise PublicationConflict("The selected exact playback identity is not current")
        if any(end is None for _, _, end in wanted) and max(lengths) - min(lengths) > plex_db.FINAL_TOLERANCE_MS:
            raise ValueError(COPIES_DISAGREE)  # Plex could not hold one end as the end of both files
        if actor == AUTO_ACTOR:
            self._check_automatic(own, self.store.get_media(media_version_id))
        self._check_credits(
            own,
            self.store.get_media(media_version_id),
            owner_confirmed=actor != AUTO_ACTOR,
            scene_ends=scene_ends,
            over_chapter=over_chapter,
        )
        wanted = [(kind, start, min(lengths) if end is None else end) for kind, start, end in wanted]
        # Stable JSON shape avoids tuple/list differences after durable reload.
        return json.loads(_json(canonical)), wanted

    @staticmethod
    def _check_credits(projection, version, owner_confirmed=False, scene_ends=(), over_chapter=()):
        """Refuse a credits set that would leave the player not knowing what to do (see ``credits_rules``): the
        approval is taken back to the owner's list with the reason instead of reaching Plex. Only the credits that
        are being written are looked at: they replace every credits marker Plex holds for the episode. Credits that
        end at one of ``scene_ends`` end where the owner said a scene follows; credits inside one of the
        ``over_chapter`` spans are ones the owner set knowing the chapters call part of them story."""
        spans = [(start, end) for kind, start, end in projection or () if kind == "credits"]
        if not spans or version is None:
            return
        from ..gpu.ffmpeg_capabilities import ffmpeg_binary
        from .media import paired_ffprobe

        marks = chapters.read(paired_ffprobe(ffmpeg_binary()), version.canonical_path)
        found = credits_rules.problems(
            spans,
            version.duration_ms,
            marks,
            owner_confirmed=owner_confirmed,
            scene_follows=max(end for _, end in spans) in scene_ends,
            chapter_says_story=all(any(a <= start and end <= b for a, b in over_chapter) for start, end in spans),
        )
        if found:
            raise PublicationRefused(" ".join(p.sentence for p in found))

    @staticmethod
    def _check_automatic(projection, version):
        """The limit every send Reprise makes by itself passes, whoever found it (see ``credits_rules``): credits at
        least ten seconds long that start in the second half of the file, an intro that ends in the first half. A send
        that breaks it is refused here, in the last place before Plex, so a wrong finder cannot get past it."""
        if version is None:
            return
        for kind, start, end in projection or ():
            why = credits_rules.automatic_problem(kind, start, end, version.duration_ms)
            if why:
                raise PublicationRefused(why)

    @staticmethod
    def _plan_restore(conn, before, source, written, kind):
        """``before`` with its ``kind`` markers as they were before the change ``source`` (that change's journalled
        payload), rows and part entry alike; every other marker stays. Refused when Plex's markers of the kind are no
        longer what ``written`` (the same change, or a later one of the owner's) wrote."""
        if _served_spans(before, kind) != _served_spans(written["after"], kind):
            raise PublicationConflict(_PLEX_ROWS_CHANGED)
        marker_tags = {t["id"] for t in before["tags"] if t["tag_type"] == 12}

        def ours(row):
            return row["tag_id"] in marker_tags and row["text"] == kind

        after = copy.deepcopy(before)
        replaced = {r["id"] for r in after["taggings"] if ours(r)}  # their ids are free for the rows put back
        after["taggings"] = [r for r in after["taggings"] if not ours(r)]
        sequence = before["tagging_sequence"]
        last_id = sequence[0]["seq"] if sequence else 0
        highest = conn.execute("SELECT COALESCE(MAX(id),0) FROM taggings").fetchone()[0]
        next_id = max(last_id, highest) + 1
        used = {r["id"] for r in after["taggings"]}
        items = {m["id"] for m in before["metadata_items"]}
        inserted = []
        for row in source["before"]["taggings"]:
            if not ours(row) or row["metadata_item_id"] not in items:
                continue
            row = dict(row)
            taken = (
                row["id"] not in replaced and conn.execute("SELECT 1 FROM taggings WHERE id=?", (row["id"],)).fetchone()
            )
            if row["id"] in used or taken:
                row["id"], next_id = next_id, next_id + 1
            used.add(row["id"])
            inserted.append(row["id"])
            after["taggings"].append(row)
        for key in items:  # one contiguous run per item, ordered by type then time, as ``_plan`` numbers them
            run = sorted(
                (r for r in after["taggings"] if r["metadata_item_id"] == key and r["tag_id"] in marker_tags),
                key=lambda r: (r["text"], r["time_offset"], r["end_time_offset"]),
            )
            for index, row in enumerate(run):
                row["index"] = index
        after["taggings"].sort(key=lambda r: r["id"])
        field = "pv:" + ("intros" if kind == "intro" else "credits")
        earlier = {p["id"]: p for p in source["before"]["media_parts"]}
        for part in after["media_parts"]:
            if not _live(part) or part["id"] not in earlier:
                continue
            try:
                fields, url_form = plex_db.decode_extra_data(part["extra_data"])
                old_fields, _ = plex_db.decode_extra_data(earlier[part["id"]]["extra_data"])
            except plex_db.PublishError as exc:
                raise ValueError("Existing Plex part encoding is unsupported") from exc
            if fields.get(field) == old_fields.get(field):
                continue
            rest = {k: v for k, v in old_fields.items() if k != "url"}  # "url" only repeats the other fields
            if field in old_fields:
                fields[field] = old_fields[field]
            else:
                del fields[field]
            # nothing else differs from then: the very text Plex had
            part["extra_data"] = (
                earlier[part["id"]]["extra_data"]
                if {k: v for k, v in fields.items() if k != "url"} == rest
                else plex_db.encode_extra_data(fields, url_form=url_form)
            )
        if inserted:  # AUTOINCREMENT moves to the highest id ever inserted
            after["tagging_sequence"] = [{"name": "taggings", "seq": max(last_id, *inserted)}]
        return after

    @staticmethod
    def _plan(conn, before, projection, remove=()):
        after = copy.deepcopy(before)
        tags = [t for t in before["tags"] if t["tag_type"] == 12 and t["tag"] == ""]
        if len(tags) != 1:
            raise ValueError("Plex must have exactly one existing marker tag")
        tag_id = tags[0]["id"]
        marker_tags = {t["id"] for t in before["tags"] if t["tag_type"] == 12}
        old = [r for r in before["taggings"] if r["tag_id"] in marker_tags]
        if any(r["tag_id"] != tag_id or r["text"] not in ("intro", "credits") for r in old):
            raise ValueError("Existing Plex marker representation is unsupported")
        # Only approved kinds are replaced. A row of one of them whose span is empty or runs backwards plays nothing in
        # Plex (a failed credits detection left one on Community S02E11): it goes with the rest of its kind, and the
        # change's `before` snapshot keeps it as it was, so undo puts it back byte for byte.
        approved_kinds = {kind for kind, _, _ in projection} | set(remove)
        for row in old:
            try:
                fields, _ = plex_db.decode_extra_data(row["extra_data"])
            except plex_db.PublishError as exc:
                raise ValueError("Existing Plex marker encoding is unsupported") from exc
            version = plex_db.INTRO_JSON_VERSION if row["text"] == "intro" else plex_db.CREDITS_JSON_VERSION
            if (
                str(fields.get("pv:version")) != str(version)
                or set(fields) - {"pv:version", "pv:final", "url"}
                or ("pv:final" in fields and (row["text"] != "credits" or str(fields["pv:final"]) != "1"))
                or type(row["time_offset"]) is not int
                or type(row["end_time_offset"]) is not int
            ):
                raise ValueError("Existing Plex marker encoding is unsupported")
            start, end = plex_db._served_times(
                MarkerType(row["text"]), row["time_offset"], row["end_time_offset"], fields.get("pv:final") == "1"
            )
            if not 0 <= start < end and row["text"] not in approved_kinds:
                raise ValueError("Existing Plex marker bounds are unsupported")
        # Rows and part payloads of any other kind stay exactly as Plex has them (they were still validated above), so
        # fixing credits never touches Plex's intro, and the reverse.
        columns = [r[1] for r in conn.execute("PRAGMA table_info(taggings)")]
        known = {
            "id",
            "metadata_item_id",
            "tag_id",
            "index",
            "text",
            "time_offset",
            "end_time_offset",
            "thumb_url",
            "created_at",
            "extra_data",
        }
        if set(columns) != known:
            raise ValueError("Plex tagging columns differ from the verified representation")
        # `after` is a deep copy: rewrite its own rows, never `before`'s.
        after["taggings"] = [
            r for r in after["taggings"] if r["tag_id"] not in marker_tags or r["text"] not in approved_kinds
        ]
        sequence = before["tagging_sequence"]
        last_id = sequence[0]["seq"] if sequence else 0
        next_id = max(last_id, conn.execute("SELECT COALESCE(MAX(id),0) FROM taggings").fetchone()[0]) + 1
        now = int(time.time())
        markers = [Marker(MarkerType(kind), start, end, ("reprise-reviewed",)) for kind, start, end in projection]
        durations = {m["id"]: m["duration"] for m in before["media_items"] if _live(m)}
        metadata_ids = sorted({m["metadata_item_id"] for m in before["media_items"] if _live(m)})
        for key in metadata_ids:
            duration = next(m["duration"] for m in before["media_items"] if m["metadata_item_id"] == key and _live(m))
            new_rows = []
            for marker in markers:
                start, end, extra = plex_db._stored_row(marker, duration)
                new_rows.append(
                    dict(
                        id=next_id,
                        metadata_item_id=key,
                        tag_id=tag_id,
                        index=0,
                        text=marker.type.value,
                        time_offset=start,
                        end_time_offset=end,
                        thumb_url="",
                        created_at=now,
                        extra_data=extra,
                    )
                )
                next_id += 1
            kept = [r for r in after["taggings"] if r["metadata_item_id"] == key and r["tag_id"] in marker_tags]
            if kept:
                # Same numbering as the legacy writer: one contiguous run per item, ordered by type then time.
                # A kept row changes only its `index` (when that run needs it); id, times and extra_data never.
                for index, row in enumerate(
                    sorted(kept + new_rows, key=lambda r: (r["text"], r["time_offset"], r["end_time_offset"]))
                ):
                    row["index"] = index
            else:
                for index, row in enumerate(new_rows):
                    row["index"] = index
            after["taggings"].extend(new_rows)
        after["taggings"].sort(key=lambda r: r["id"])
        for part in after["media_parts"]:
            if not _live(part) or part["media_item_id"] not in durations:
                continue
            try:
                fields, url_form = plex_db.decode_extra_data(part["extra_data"])
            except plex_db.PublishError as exc:
                raise ValueError("Existing Plex part encoding is unsupported") from exc
            changed = False
            for kind in ("intro", "credits"):
                key = "pv:" + ("intros" if kind == "intro" else "credits")
                if key in fields:
                    try:
                        plex_db._check_marker_array(key, fields[key])
                    except plex_db.PublishError as exc:
                        raise ValueError("Existing Plex part markers are unsupported") from exc
                mtype = MarkerType(kind)
                selected = [m for m in markers if m.type == mtype]
                if not selected:
                    if kind in remove and key in fields:  # the owner took this kind out: the part serves none either
                        del fields[key]
                        changed = True
                    continue
                fields[key] = plex_db._part_payload(mtype, selected, durations[part["media_item_id"]])
                changed = True
            if changed:
                part["extra_data"] = plex_db.encode_extra_data(fields, url_form=url_form)
        if next_id > 1:  # a table that never held a tag has no sequence, and none appears by writing nothing
            after["tagging_sequence"] = [{"name": "taggings", "seq": next_id - 1}]
        return after

    def prepare(self, media_version_id, expected_revision, identity, actor, remove=(), restore=None):
        """Journal what Plex will hold after the change, without writing to it. ``remove`` (``intro`` and/or
        ``credits``) is the owner's removal of Plex's own skips of that kind from the episode: nothing is projected, and
        the item's rows and part entry of that kind are taken out (``NothingToPublish`` when Plex holds none).
        ``restore`` ``(change_id, kind, written_id)`` puts that kind back to what Plex held before ``change_id``,
        provided Plex still holds of it what ``written_id`` wrote."""
        self._actor(actor)
        remove = sorted(set(remove))
        if remove and (actor == AUTO_ACTOR or not set(remove) <= {"intro", "credits"}):
            raise ValueError("Only the owner can remove an intro or a credits skip from Plex")
        if restore and (actor == AUTO_ACTOR or remove or restore[1] not in ("intro", "credits")):
            raise ValueError("Only the owner can take a change to Plex back")
        source = self._load(restore[0])["payload"] if restore else None
        written = self._load(restore[2])["payload"] if restore else None
        if not isinstance(identity, PlaybackIdentity) or type(expected_revision) is not int:
            raise ValueError("An exact playback identity and revision are required")
        bindings = [b for b in self.store.get_bindings(media_version_id) if b[0] == identity]
        if len(bindings) != 1:
            raise PublicationConflict("The selected playback identity is not uniquely bound")
        version = self.store.get_media(media_version_id)
        if not version or not self.service._valid_binding(version, *bindings[0]):
            raise PublicationConflict("The selected library or path mapping is no longer authorized")
        server_id = bindings[0][1]
        db = self._database_for(server_id, identity)
        with self._journal() as app:
            with db._database(read_only=True, deadline=time.monotonic() + 10) as conn:
                conn.execute("BEGIN")
                before = self._snapshot(conn, identity)
                canonical, projection = self._canonical(
                    before, identity, media_version_id, expected_revision, actor, remove, restore
                )
                if restore:
                    after = self._plan_restore(conn, before, source, written, restore[1])
                    if _marker_view(after) == _marker_view(before):
                        raise NothingToPublish("Plex already holds what it held before")
                else:
                    after = self._plan(conn, before, projection, remove)
                if remove and after == before:
                    raise NothingToPublish(
                        f"Plex has no {' or '.join(remove)} skip here, so there is nothing to remove"
                    )
                db_identity = list(db.trust_key()[1])
            payload = dict(
                server_id=server_id,
                identity=asdict(identity),
                revision=expected_revision,
                canonical=canonical,
                projection=projection,
                remove=remove,
                before=before,
                after=after,
                db_identity=db_identity,
            )
            if restore:
                payload["restore"] = list(restore)
            change_id, now = uuid.uuid4().hex, int(time.time())
            app.execute(
                "INSERT INTO reprise_publication_changes VALUES (?,?,?,?,?,?,?,?)",
                (change_id, media_version_id, "prepared", actor, actor, now, now, _json(payload)),
            )
        return self._public(self._load(change_id))

    def _load(self, change_id):
        with self.store.marker_store._reading() as conn:
            row = conn.execute("SELECT * FROM reprise_publication_changes WHERE id=?", (change_id,)).fetchone()
        if row is None:
            raise KeyError(change_id)
        result = dict(row)
        result["payload"] = json.loads(result["payload"])
        return result

    @staticmethod
    def _public(row):
        answer = {
            "id": row["id"],
            "change_id": row["id"],
            "media_version_id": row["media_version_id"],
            "state": row["state"],
            "status": row["state"],
            "revision": row["payload"]["revision"],
            "actor": row["actor"],
            "updated_actor": row["updated_actor"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "removed": row["payload"].get("remove", []),
        }
        for side, other in (("before", "after"), ("after", "before")):
            snapshot = row["payload"][side]
            # A marker row the change leaves exactly as Plex has it (same row, times and data) is flagged, so a kind
            # that was not approved reads as unchanged.
            kept = {
                (r["id"], r["time_offset"], r["end_time_offset"], r["extra_data"])
                for r in row["payload"][other]["taggings"]
            }
            tags = {t["id"] for t in snapshot["tags"] if t["tag_type"] == 12}
            markers = []
            for marker in snapshot["taggings"]:
                if marker["tag_id"] not in tags or marker["text"] not in ("intro", "credits"):
                    continue
                start, end = plex_db._served_times(
                    MarkerType(marker["text"]),
                    marker["time_offset"],
                    marker["end_time_offset"],
                    plex_db._row_is_final(marker["extra_data"]),
                )
                markers.append(
                    {
                        "type": marker["text"],
                        "start_ms": start,
                        "end_ms": end,
                        "rating_key": str(marker["metadata_item_id"]),
                        "unchanged": (
                            marker["id"],
                            marker["time_offset"],
                            marker["end_time_offset"],
                            marker["extra_data"],
                        )
                        in kept,
                    }
                )
            answer[side + "_markers"] = markers
        answer["identity"] = row["payload"]["identity"]
        return answer

    def list_changes(self, media_version_id):
        with self.store.marker_store._reading() as conn:
            ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM reprise_publication_changes WHERE media_version_id=? ORDER BY created_at DESC,id DESC",
                    (media_version_id,),
                )
            ]
        return [self._public(self._load(i)) for i in ids]

    def _latest_settled(self, media_version_ids):
        """``{media_version_id: (state, revision, actor)}`` for each version's latest applied-or-undone change in the
        journal. One read of the journal: the Plex report asks for a whole season at once."""
        ids = list(dict.fromkeys(media_version_ids))
        latest = {}
        with self.store.marker_store._reading() as conn:
            for start in range(0, len(ids), 400):
                chunk = ids[start : start + 400]
                rows = conn.execute(
                    "SELECT media_version_id,state,actor,json_extract(payload,'$.revision') AS revision "
                    "FROM reprise_publication_changes WHERE state IN ('applied','undone') "
                    f"AND media_version_id IN ({','.join('?' for _ in chunk)}) ORDER BY created_at,rowid",
                    chunk,
                ).fetchall()
                for row in rows:
                    latest[row["media_version_id"]] = (row["state"], row["revision"], row["actor"])
        return latest

    def published_versions(self, media_version_ids):
        """``{media_version_id: revision}`` for each version whose latest settled change in the journal is an applied
        one (a later undo clears it)."""
        latest = self._latest_settled(media_version_ids)
        return {version: revision for version, (state, revision, _) in latest.items() if state == "applied"}

    def settled_states(self, media_version_ids):
        """``{media_version_id: (state, revision)}`` for each version's latest applied-or-undone change in the journal
        ("applied" or "undone"), read once for a whole season."""
        return {
            version: (state, revision)
            for version, (state, revision, _) in self._latest_settled(media_version_ids).items()
        }

    def automatically_published(self, media_version_ids):
        """The versions among these whose latest settled change is an applied one Reprise made by itself."""
        latest = self._latest_settled(media_version_ids)
        return {version for version, (state, _, actor) in latest.items() if state == "applied" and actor == AUTO_ACTOR}

    def automatic_hold(self, media_version_id):
        """Why Reprise must not send this episode by itself, as a plain sentence; None when nothing stands in the way.
        A change already sent (by anyone), undone or left unfinished is a decision the owner takes from there; one that
        never reached Plex (``not_applied``) counts for nothing."""
        with self.store.marker_store._reading() as conn:
            rows = conn.execute(
                "SELECT state,actor FROM reprise_publication_changes WHERE media_version_id=?", (media_version_id,)
            ).fetchall()
        for row in rows:
            if row["state"] == "applied":
                return "It was already sent to Plex" + (" automatically." if row["actor"] == AUTO_ACTOR else " by you.")
            if row["state"] == "undone":
                return "A change sent to Plex for it was undone, so what happens next is yours to decide."
            if row["state"] != "not_applied":
                return "An earlier change to Plex for it is not finished."
        return None

    def journal_mark(self):
        """Where the journal stands now, for ``first_change_since``."""
        with self.store.marker_store._reading() as conn:
            return conn.execute("SELECT COALESCE(MAX(rowid),0) FROM reprise_publication_changes").fetchone()[0]

    def first_change_since(self, mark, media_version_ids, kind):
        """The id of the first change after ``mark`` that altered what Plex holds of ``kind`` for these files and
        stands, or None: what Plex held before it is what an undo of that time puts back."""
        ids = list(media_version_ids)
        with self.store.marker_store._reading() as conn:
            rows = conn.execute(
                "SELECT id,payload FROM reprise_publication_changes WHERE rowid>? AND state='applied' "
                f"AND media_version_id IN ({','.join('?' * len(ids))}) ORDER BY rowid",  # noqa: S608 - only "?"
                (mark, *ids),
            ).fetchall()
        for row in rows:
            payload = json.loads(row["payload"])
            if _served_spans(payload["before"], kind) != _served_spans(payload["after"], kind):
                return row["id"]
        return None

    def sent_spans(self, media_version_ids):
        """``[(kind, start_ms, end_ms, actor)]`` of what the latest standing change of these files projected."""
        ids = list(media_version_ids)
        with self.store.marker_store._reading() as conn:
            rows = conn.execute(
                "SELECT actor,json_extract(payload,'$.projection') AS projection FROM reprise_publication_changes "
                f"WHERE state='applied' AND media_version_id IN ({','.join('?' * len(ids))}) ORDER BY rowid DESC",  # noqa: S608
                ids,
            ).fetchall()
        found: dict[str, list] = {}
        for row in rows:
            spans = json.loads(row["projection"] or "[]")
            for kind in {s[0] for s in spans} - set(found):
                found[kind] = [(kind, start, end, row["actor"]) for k, start, end in spans if k == kind]
        return [span for spans in found.values() for span in spans]

    def queue_send(self, media_version_id, reason, now=None):
        """Keep an approval that could not be sent to be sent again by itself: at the next pass, then after
        ``QUEUE_RETRY_S``, then later and later (up to ``QUEUE_RETRY_MAX_S``). ``reason`` is the sentence that says why
        it could not go."""
        now = int(time.time() if now is None else now)
        with self._journal() as conn:
            row = conn.execute(
                "SELECT tries FROM reprise_send_queue WHERE media_version_id=?", (media_version_id,)
            ).fetchone()
            tries = (row["tries"] if row else 0) + 1
            wait = 0 if tries == 1 else min(QUEUE_RETRY_S * 2 ** (tries - 2), QUEUE_RETRY_MAX_S)
            conn.execute(
                "INSERT INTO reprise_send_queue VALUES (?,?,?,?,?) ON CONFLICT(media_version_id) DO UPDATE SET "
                "reason=excluded.reason, tries=excluded.tries, retry_after=excluded.retry_after",
                (media_version_id, reason, now, tries, now + wait),
            )

    def unqueue_send(self, media_version_id):
        """Forget a queued send: it reached Plex, Plex already holds it, or nothing is approved any more."""
        with self._journal() as conn:
            conn.execute("DELETE FROM reprise_send_queue WHERE media_version_id=?", (media_version_id,))

    def queued_sends(self):
        """``[{"media_version_id", "reason", "queued_at", "tries", "retry_after"}]``, oldest first."""
        with self.store.marker_store._reading() as conn:
            rows = conn.execute("SELECT * FROM reprise_send_queue ORDER BY queued_at, media_version_id").fetchall()
        return [dict(row) for row in rows]

    def unfinished_writes(self):
        """How many changes are being written to Plex right now or were cut off mid-write (``applying``/``undoing``).
        An ``uncertain`` one is not counted: it is final, and nothing resolves it from here."""
        with self.store.marker_store._reading() as conn:
            return conn.execute(f"SELECT COUNT(*) FROM reprise_publication_changes WHERE {_UNFINISHED}").fetchone()[0]

    def abandon(self, change_id, actor):
        """Give up a prepared change that was never applied: Plex was not touched and the change is no longer offered."""
        self._actor(actor)
        self._intent(change_id, "prepared", "not_applied", actor)

    def _set_state(self, change_id, state, actor):
        with self._journal() as conn:
            conn.execute(
                "UPDATE reprise_publication_changes SET state=?,updated_actor=?,updated_at=? WHERE id=?",
                (state, actor, int(time.time()), change_id),
            )

    def _intent(self, change_id, source, target, actor):
        with self._journal() as conn:
            row = self._load(change_id)
            if row["state"] != source:
                if source == "applied" and row["state"] == "uncertain":
                    raise PublicationConflict(_UNCERTAIN)
                if source == "applied" and row["state"] in ("prepared", "undone", "not_applied"):
                    raise PublicationConflict(_NOT_UNDOABLE)
                raise PublicationConflict(
                    "Publication is not in the required state; recover interrupted intents instead of replaying"
                )
            conn.execute(
                "UPDATE reprise_publication_changes SET state=?,updated_actor=?,updated_at=? WHERE id=?",
                (target, actor, int(time.time()), change_id),
            )
        return row

    @staticmethod
    def _restore_rows(conn, source, target):
        # Only rows this publication owns are deleted/inserted. Metadata, tags,
        # streams, unrelated taggings, and part generation fields are untouched.
        old = {r["id"]: r for r in source["taggings"]}
        new = {r["id"]: r for r in target["taggings"]}
        for key, row in old.items():
            if row != new.get(key):
                conn.execute("DELETE FROM taggings WHERE id=?", (key,))
        for key, row in new.items():
            if row != old.get(key):
                columns = list(row)
                conn.execute(
                    "INSERT INTO taggings ("
                    + ",".join('"' + c + '"' for c in columns)
                    + ") VALUES ("
                    + ",".join("?" for _ in columns)
                    + ")",
                    tuple(row[c] for c in columns),
                )
        prior_parts = {p["id"]: p for p in source["media_parts"]}
        for part in target["media_parts"]:
            if prior_parts[part["id"]]["extra_data"] != part["extra_data"]:
                conn.execute("UPDATE media_parts SET extra_data=? WHERE id=?", (part["extra_data"], part["id"]))
        # AUTOINCREMENT is an owned side effect too. It moves only while it is still where this publication's source
        # state left it: after another writer inserted a tagging (Plex does, constantly) it is left alone rather than
        # rewound over that writer's rows.
        if (
            _rows(conn, "SELECT name,seq FROM sqlite_sequence WHERE name='taggings' ORDER BY name")
            != source["tagging_sequence"]
        ):
            return
        if target["tagging_sequence"]:
            conn.execute(
                "UPDATE sqlite_sequence SET seq=? WHERE name='taggings'", (target["tagging_sequence"][0]["seq"],)
            )
        else:
            conn.execute("DELETE FROM sqlite_sequence WHERE name='taggings'")

    @one_look()
    def _generation_current(self, payload):
        for entry in payload["canonical"]:
            version = self.store.get_media(entry["version"]["id"])
            if not version or asdict(version) != entry["version"] or not is_current(version):
                raise PublicationConflict("The media file generation changed")
            for binding in entry["bindings"]:
                identity = PlaybackIdentity(**json.loads(binding["identity"]))
                if self.store.resolve_binding(identity) != version:
                    raise PublicationConflict("The playback binding generation changed")
                current = [b for b in self.store.get_bindings(version.id) if b[0] == identity]
                if (
                    len(current) != 1
                    or current[0][1] != binding["server_id"]
                    or stable_metadata(current[0][2]) != stable_metadata(json.loads(binding["metadata"]))
                    or not self.service._valid_binding(version, *current[0])
                ):
                    raise PublicationConflict("The bound library, path mapping, or authorization changed")

    def _undo_authorized(self, payload):
        """What an undo still needs from Reprise's own records: the library and folder the change was sent through are
        still set up and authorized. The media-file and playback-binding records may have been refreshed since (a
        re-analysis or library refresh), which says nothing about Plex's rows, so they are not compared: Undo checks
        Plex's actual rows instead."""
        for entry in payload["canonical"]:
            version = self.store.get_media(entry["version"]["id"])
            if version is None:
                continue
            for binding in entry["bindings"]:
                identity = PlaybackIdentity(**json.loads(binding["identity"]))
                for current in self.store.get_bindings(version.id):
                    if current[0] == identity and not self.service._valid_binding(version, *current):
                        raise PublicationConflict("The bound library, path mapping, or authorization changed")

    def _roll_back_intent(self, change_id, intent_state, source_state, actor):
        """Put a change back to the state it had before a send or an undo began, when that was refused before anything was
        written to Plex. Only if the journal still says it is under way (a recovery may have settled it)."""
        try:
            with self._journal() as conn:
                conn.execute(
                    "UPDATE reprise_publication_changes SET state=?,updated_actor=?,updated_at=? WHERE id=? AND state=?",
                    (source_state, actor, int(time.time()), change_id, intent_state),
                )
        except Exception:
            logger.opt(exception=True).warning("Reprise could not return a refused change to its earlier state")

    def _execute(self, change_id, actor, *, undo, still=None):
        self._enabled()
        self._actor(actor)
        row = self._load(change_id)
        payload = row["payload"]
        identity = PlaybackIdentity(**payload["identity"])
        if undo:
            self._undo_authorized(payload)
        else:
            self._generation_current(payload)
        db = self._database_for(payload["server_id"], identity)
        if not undo and list(db.trust_key()[1]) != payload["db_identity"]:
            raise PublicationConflict("The Plex database file was replaced")
        source_state, intent_state = ("applied", "undoing") if undo else ("prepared", "applying")
        self._intent(change_id, source_state, intent_state, actor)
        before, after = (payload["after"], payload["before"]) if undo else (payload["before"], payload["after"])
        committing = False
        try:
            # Hold the canonical store writer lock from revalidation through Plex
            # commit. Its earlier intent is already durable on another transaction.
            with self._journal():
                if self._load(change_id)["state"] != intent_state:
                    raise PublicationConflict("The publication intent was already recovered")
                if still is not None and not still():
                    raise PublicationConflict("The reviewed revision changed")
                if undo:
                    self._undo_authorized(payload)
                else:
                    self._generation_current(payload)
                with db._database(read_only=False, deadline=time.monotonic() + 10) as conn:
                    conn.execute("PRAGMA synchronous=FULL")
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        current = self._snapshot(conn, identity)
                        if (_marker_view(current) != _marker_view(before)) if undo else (current != before):
                            raise PublicationConflict(
                                _PLEX_ROWS_CHANGED
                                if undo
                                else "Plex rows or part generation changed; publication refused"
                            )
                        if not undo:
                            canonical, projection = self._canonical(
                                current,
                                identity,
                                row["media_version_id"],
                                payload["revision"],
                                row["actor"],
                                payload.get("remove", ()),
                                payload.get("restore"),
                            )
                            if (
                                canonical != payload["canonical"]
                                or json.loads(_json(projection)) != payload["projection"]
                            ):
                                raise PublicationConflict("The approved revision, evidence, or track bindings changed")
                        self._enabled()
                        self._restore_rows(conn, before, after)
                        written = self._snapshot(conn, identity)
                        if (_marker_view(written) != _marker_view(after)) if undo else (written != after):
                            raise PublicationConflict("Plex did not retain the exact planned state")
                        if undo:
                            self._undo_authorized(payload)
                        else:
                            self._generation_current(payload)
                        self._enabled()
                        committing = True
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
        except BaseException:
            # Refused before the commit began: nothing reached Plex, so the change is exactly as it was and can be
            # tried again. A failure during or after the commit may have written, and stays for recovery.
            if not committing:
                self._roll_back_intent(change_id, intent_state, source_state, actor)
            raise
        # If this journal update fails, the earlier intent survives. Never
        # pretend the app/Plex commits were atomic or blindly run them again.
        self._set_state(change_id, "undone" if undo else "applied", actor)
        self.sync_no_skip(change_id)
        return self._public(self._load(change_id))

    def sync_no_skip(self, change_id):
        """Keep the owner's "no skip here" record (``store.no_skip``) in step with the journal: a removal that is applied
        is recorded for every copy of the episode, one that is undone (or never applied) is forgotten. Safe to repeat;
        a change that removes nothing is ignored, and so is a copy where the owner has set a skip since."""
        try:
            row = self._load(change_id)
            payload = row["payload"]
            remove = payload.get("remove")
            if not remove:
                return
            if row["state"] in ("undone", "not_applied"):
                self.store.forget_no_skip(change_id)
            elif row["state"] == "applied":
                versions = {e["version"]["id"] for e in payload["canonical"]}
                versions |= {c for v in tuple(versions) for c in self.store.other_copies(v)}
                with self.store.locked():
                    for kind in remove:
                        bare = [v for v in sorted(versions) if not self._owner_skip(v, kind)]
                        self.store.save_no_skip(
                            bare, kind, change_id, _served_spans(payload["before"], kind), time.time()
                        )
        except Exception:
            logger.opt(exception=True).warning("Reprise could not record a removed Plex skip")

    def _owner_skip(self, version_id, kind):
        stored = self.store.get_result(version_id)
        return any(
            is_owner_span(r) and r.kind == kind and r.review_status == "approved"
            for r in (stored.ranges if stored else ())
        )

    def apply(self, change_id, actor, still=None):
        """Write a prepared change to Plex. ``still()`` says, in the same turn as the write (``store.locked``), whether
        it is still wanted."""
        return self._execute(change_id, actor, undo=False, still=still)

    def undo(self, change_id, actor):
        return self._execute(change_id, actor, undo=True)

    def _classify(self, payload, identity, db, *, owned_rows_only=False):
        """Which recorded state Plex's rows for the item are in right now: ``"after"``, ``"before"`` or None when they
        match neither. Reads Plex only, and compares Plex's actual rows, not Reprise's own bookkeeping. With
        ``owned_rows_only`` only the rows a publication writes count (``_marker_view``), as for an undo."""
        with db._database(read_only=True, deadline=time.monotonic() + 10) as conn:
            conn.execute("BEGIN")
            current = self._snapshot(conn, identity)
        same = (lambda a, b: _marker_view(a) == _marker_view(b)) if owned_rows_only else (lambda a, b: a == b)
        if same(current, payload["after"]):
            return "after"
        if same(current, payload["before"]):
            return "before"
        return None

    def recover(self, change_id, actor="recovery"):
        """Classify an interrupted intent without ever writing to Plex."""
        self._actor(actor)
        row = self._load(change_id)
        if row["state"] not in ("applying", "undoing"):
            return self._public(row)
        payload = row["payload"]
        identity = PlaybackIdentity(**payload["identity"])
        db = self._database_for(payload["server_id"], identity)
        with self._journal() as app:
            row = self._load(change_id)
            if row["state"] not in ("applying", "undoing"):
                return self._public(row)
            state = "uncertain"
            try:
                found = self._classify(payload, identity, db)
                if found == "before":
                    state = "undone" if row["state"] == "undoing" else "not_applied"
                elif found == "after":
                    state = "applied"
            except (ValueError, OSError, sqlite3.Error):
                state = "uncertain"
            app.execute(
                "UPDATE reprise_publication_changes SET state=?,updated_actor=?,updated_at=? WHERE id=?",
                (state, actor, int(time.time()), change_id),
            )
        self.sync_no_skip(change_id)
        return self._public(self._load(change_id))

    def resolve(self, change_id, actor="recovery"):
        """Settle an ``uncertain`` change from Plex's actual rows, without writing to Plex: rows exactly as Reprise sent
        them make it ``applied``; rows exactly as they were before make it ``undone``. Anything else is refused and the
        change stays ``uncertain``."""
        self._actor(actor)
        row = self._load(change_id)
        if row["state"] != "uncertain":
            return self._public(row)
        payload = row["payload"]
        identity = PlaybackIdentity(**payload["identity"])
        db = self._database_for(payload["server_id"], identity)
        with self._journal() as app:
            row = self._load(change_id)
            if row["state"] != "uncertain":
                return self._public(row)
            found = self._classify(payload, identity, db, owned_rows_only=True)
            if found is None:
                raise PublicationConflict("Plex's rows match neither the state before nor after this change")
            app.execute(
                "UPDATE reprise_publication_changes SET state=?,updated_actor=?,updated_at=? WHERE id=? AND state='uncertain'",
                ("applied" if found == "after" else "undone", actor, int(time.time()), change_id),
            )
        self.sync_no_skip(change_id)
        return self._public(self._load(change_id))
