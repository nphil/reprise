"""Reprise data in the existing MarkerStore database and transaction lifecycle."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import uuid
from dataclasses import asdict, replace
from datetime import datetime

from loguru import logger

from .admission import pair_provenance, restamp_provenance, stable_metadata
from .identity import _once, is_current, remember
from .models import (
    AUTO_ACTOR,
    ORIGIN_OWNER,
    ORIGIN_PLEX,
    SUGGESTION_ORIGINS,
    AnalysisResult,
    ClientPrincipal,
    DecisionRange,
    Evidence,
    MediaVersion,
    PlaybackIdentity,
    ReviewRefused,
    chapter_says_story,
    is_owner_span,
    owner_reason,
    scene_follows,
)
from .policy import blocked_sentence, final_credits_end, owner_blockers, span_limit
from .recovery import INTERRUPTED_REASON
from .uniqueness import COMPARISON_KEY
from .verification_profile import ACCEPTED_POLICY_VERSIONS, POLICY_VERSION, is_accepted_policy, is_current_profile

# The one-time repair of results that overlap an owner's lock (see ``RepriseStore._repair_locked_overlaps``).
LOCK_REPAIR = "locked-overlap-1"
# The one-time repairs that follow from a binding no longer counting what Plex changes by itself (see
# ``RepriseStore._repair_owner_spans`` and ``RepriseStore._repair_provenance``).
OWNER_SPAN_REPAIR = "owner-span-approval-1"
PROVENANCE_REPAIR = "stable-provenance-1"

DEFAULT_SCOPES = ("results:read", "jobs:read")
ALLOWED_SCOPES = frozenset((*DEFAULT_SCOPES, "analysis:request"))
# Review keys, not stored: the client's deliberate "yes" to approving a range someone suggested (Plex, or an online
# database) and Reprise did not confirm. ``acknowledge_plex_suggestion`` is the key from before online suggestions
# existed and is still accepted for any suggestion.
SUGGESTION_ACKNOWLEDGMENT = "acknowledge_suggestion"
LEGACY_PLEX_ACKNOWLEDGMENT = "acknowledge_plex_suggestion"
NEEDS_ACKNOWLEDGMENT = (
    "A suggested range needs a deliberate approval: send acknowledge_suggestion: true with that range."
)
# Review key, not stored: the owner's deliberate "yes" to an exact skip of their own (see ``is_owner_span``), sent with
# a new span and with any later change to, or fresh approval of, an existing one. Nothing confirmed such a skip, so a
# bulk or older client cannot make one by accident.
OWNER_SPAN_ACKNOWLEDGMENT = "acknowledge_owner_span"
NEEDS_OWNER_SPAN_ACKNOWLEDGMENT = "An exact skip needs a deliberate yes: send acknowledge_owner_span: true with it."


STORY_PICTURE_ONLY = "picture"  # the basis a story verdict had before ``storyunder.repeats`` (looked at again once)


class RevisionConflict(Exception):
    pass


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


_ACCEPTED_MARKS = ",".join("?" for _ in ACCEPTED_POLICY_VERSIONS)
# Whether the file ``b`` has a range the owner decided (see ``_owner_decided``) or approved in Review: the upgrade to a
# newer method never replaces the analysis of such a file by itself, because a new analysis would reset the approval;
# it is looked at again only to suggest corrections (``upgrade_mode``).
_OWNER_DECIDED_SQL = (
    "SELECT 1 FROM reprise_ranges g WHERE g.version_id=b.version_id AND ("
    "json_extract(g.data,'$.review_status')='approved' OR json_extract(g.data,'$.locked')=1 "
    "OR json_extract(g.data,'$.origin') IN ('manual','owner') "
    "OR (json_extract(g.data,'$.action')='keep' AND json_extract(g.data,'$.review_status')<>'proposed') "
    "OR EXISTS (SELECT 1 FROM reprise_manual_overrides o WHERE o.version_id=g.version_id AND o.range_id=g.id))"
)
_OWNER_DECIDED_RESULT_SQL = _OWNER_DECIDED_SQL.replace("b.version_id", "r.version_id")


def _id():
    return uuid.uuid4().hex


def _generation(version_data):
    """What makes a version the version its ID names: everything but the change time, device number and inode,
    which move without the content (a permissions or mover pass, a reboot of the user-share mount)."""
    return {key: value for key, value in version_data.items() if key not in ("ctime_ns", "device", "inode")}


def _range(data):
    data = dict(data)
    data["evidence_ids"] = tuple(data["evidence_ids"])
    data["audio_stream_ids"] = tuple(data["audio_stream_ids"])
    data["suggested_by"] = tuple(data.get("suggested_by", ()))
    return DecisionRange(**data)


def _owner_decided(r, override_ids):
    """Whether a range is the owner's: made or locked by them, overridden by them, or a keep they have reviewed.
    A new analysis preserves these ranges."""
    return (
        r.origin in ("manual", ORIGIN_OWNER)
        or r.locked
        or r.id in override_ids
        or (r.action == "keep" and r.review_status != "proposed")
    )


def _validate_range(r, duration):
    if (
        r.kind not in ("intro", "credits", "recap", "preview")
        or r.action not in ("skip", "keep")
        or r.review_status not in ("proposed", "approved", "rejected")
        or r.origin not in ("manual", ORIGIN_OWNER, "detector", *SUGGESTION_ORIGINS)
        or type(r.start_ms) is not int
        or type(r.end_ms) is not int
        or not 0 <= r.start_ms < r.end_ms <= duration
        or type(r.locked) is not bool
        or type(r.terminal) is not bool
    ):
        raise ValueError("invalid decision range")


def _merged(spans):
    """Overlapping or touching ``(start, end)`` spans as one, in order."""
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _cut_back_to_locks(ranges, locks):
    """``ranges`` with what overlaps a locked skip of the same kind cut away: the owner's lock wins, so a new run's
    pieces never overlap it. A range wholly inside a lock goes; one it overlaps keeps the rest (a lock in its middle
    leaves two, the second with ``<id>~1``); a cut approval falls back to proposed, since the range changed."""
    locked = {
        kind: _merged((r.start_ms, r.end_ms) for r in locks if r.kind == kind) for kind in {r.kind for r in locks}
    }
    cut = []
    for r in ranges:
        pieces = [(r.start_ms, r.end_ms)]
        for lo, hi in locked.get(r.kind, ()):
            pieces = [p for a, b in pieces for p in ((a, min(b, lo)), (max(a, hi), b)) if p[0] < p[1]]
        if pieces == [(r.start_ms, r.end_ms)]:
            cut.append(r)
            continue
        for number, (start, end) in enumerate(pieces):
            cut.append(
                replace(
                    r,
                    id=r.id if number == 0 else f"{r.id}~{number}",
                    start_ms=start,
                    end_ms=end,
                    terminal=r.terminal and end == r.end_ms,
                    review_status="proposed" if r.review_status == "approved" else r.review_status,
                )
            )
    return cut


SAME_PROPOSAL_MS = 1000  # a correction this close to one the owner turned down, at both ends, is that same one


class RepriseStore:
    def __init__(self, existing_marker_store):
        self.marker_store = existing_marker_store
        # The analyses being carried out in this process right now. A row that says "running" and is not among them was
        # cut off (the app stopped or restarted mid-analysis), and nothing will ever finish it.
        self._live_runs = set()
        self._live_lock = threading.Lock()
        with self.transaction() as c:
            for sql in (
                "CREATE TABLE IF NOT EXISTS reprise_media_versions (id TEXT PRIMARY KEY, data TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_bindings (machine TEXT NOT NULL, rating_key TEXT NOT NULL, media_id TEXT NOT NULL, part_id TEXT NOT NULL, audio_id TEXT NOT NULL, version_id TEXT NOT NULL REFERENCES reprise_media_versions(id), server_id TEXT NOT NULL, identity TEXT NOT NULL, metadata TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, PRIMARY KEY(machine,rating_key,media_id,part_id,audio_id,version_id))",
                'CREATE TABLE IF NOT EXISTS reprise_analysis_runs (id TEXT PRIMARY KEY, version_id TEXT NOT NULL, job_id TEXT NOT NULL, signature TEXT NOT NULL, status TEXT NOT NULL, reason TEXT NOT NULL DEFAULT "")',
                "CREATE TABLE IF NOT EXISTS reprise_decision_results (version_id TEXT PRIMARY KEY, analysis_id TEXT NOT NULL, revision INTEGER NOT NULL, signature TEXT NOT NULL, policy_version TEXT NOT NULL, status TEXT NOT NULL, reasons TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_evidence_windows (version_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(version_id,id))",
                "CREATE TABLE IF NOT EXISTS reprise_ranges (version_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(version_id,id))",
                "CREATE TABLE IF NOT EXISTS reprise_analysis_proposals (version_id TEXT NOT NULL, id TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(version_id,id))",
                "CREATE TABLE IF NOT EXISTS reprise_manual_overrides (version_id TEXT NOT NULL, range_id TEXT NOT NULL, data TEXT NOT NULL, actor TEXT NOT NULL, quarantined INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(version_id,range_id))",
                "CREATE TABLE IF NOT EXISTS reprise_api_clients (id TEXT PRIMARY KEY, name TEXT NOT NULL, scopes TEXT NOT NULL, token_hash TEXT NOT NULL UNIQUE, revoked INTEGER NOT NULL DEFAULT 0)",
                "CREATE TABLE IF NOT EXISTS reprise_online_answers (source TEXT NOT NULL, lookup_key TEXT NOT NULL, status TEXT NOT NULL, candidates TEXT NOT NULL, parser_version INTEGER NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY(source,lookup_key))",
                "CREATE TABLE IF NOT EXISTS reprise_repairs (name TEXT PRIMARY KEY)",
                "CREATE TABLE IF NOT EXISTS reprise_cross_checks (version_id TEXT PRIMARY KEY, logic TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_chapters (version_id TEXT PRIMARY KEY, duration_ms INTEGER NOT NULL, chapters TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_upgrade_checks (version_id TEXT PRIMARY KEY, policy_version TEXT NOT NULL, at REAL NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_truth_cases (version_id TEXT PRIMARY KEY, show_key TEXT NOT NULL, truth TEXT NOT NULL, confirmed_at REAL NOT NULL, data TEXT NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_corrections (version_id TEXT NOT NULL, kind TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, approved_start INTEGER NOT NULL, approved_end INTEGER NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL, reason TEXT NOT NULL, created_at REAL NOT NULL, decided_at REAL, PRIMARY KEY (version_id, kind, start_ms, end_ms))",
                "CREATE TABLE IF NOT EXISTS reprise_queue_snapshot (id INTEGER PRIMARY KEY CHECK (id=1), data TEXT NOT NULL, computed_at REAL NOT NULL)",
                "CREATE TABLE IF NOT EXISTS reprise_replay_scores (id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, logic TEXT NOT NULL, report TEXT NOT NULL)",
                # The skips that stood when ability ``talk_inside`` last started to act: they are never moved.
                "CREATE TABLE IF NOT EXISTS reprise_talk_standing (version_id TEXT NOT NULL, kind TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, PRIMARY KEY (version_id, kind, start_ms, end_ms))",
                # The skips of Plex's with talk all through them, put to the owner once each.
                "CREATE TABLE IF NOT EXISTS reprise_talk_asked (version_id TEXT NOT NULL, kind TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, line_ms INTEGER NOT NULL, line TEXT NOT NULL, asked_at REAL NOT NULL, status TEXT NOT NULL, PRIMARY KEY (version_id, kind, start_ms, end_ms))",
                "CREATE TABLE IF NOT EXISTS reprise_story_under (version_id TEXT NOT NULL, kind TEXT NOT NULL, start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL, duration_ms INTEGER NOT NULL, story INTEGER NOT NULL, basis TEXT NOT NULL, from_ms INTEGER, seen INTEGER NOT NULL, checked_at REAL NOT NULL, status TEXT NOT NULL, PRIMARY KEY (version_id, kind, start_ms, end_ms))",
                "CREATE TABLE IF NOT EXISTS reprise_no_skip (version_id TEXT NOT NULL, kind TEXT NOT NULL, change_id TEXT NOT NULL, spans TEXT NOT NULL, accepted TEXT NOT NULL, removed_at REAL NOT NULL, PRIMARY KEY (version_id, kind))",
                "CREATE TABLE IF NOT EXISTS reprise_owner_changes (id TEXT PRIMARY KEY, episode TEXT NOT NULL, kind TEXT NOT NULL, version_id TEXT NOT NULL, at REAL NOT NULL, pending TEXT, superseded INTEGER NOT NULL DEFAULT 0, tries INTEGER NOT NULL DEFAULT 0, retry_after REAL NOT NULL DEFAULT 0, reason TEXT NOT NULL DEFAULT '', data TEXT NOT NULL)",
                # A number that goes up whenever what the library holds changes, so pages can keep the list they worked
                # out from it (see ``catalogue_stamp``). The database counts it itself, whoever writes the bindings.
                "CREATE TABLE IF NOT EXISTS reprise_catalogue_stamp (id INTEGER PRIMARY KEY CHECK (id=1), value INTEGER NOT NULL)",
                "INSERT OR IGNORE INTO reprise_catalogue_stamp VALUES (1,0)",
                "CREATE TRIGGER IF NOT EXISTS reprise_binding_added AFTER INSERT ON reprise_bindings BEGIN UPDATE reprise_catalogue_stamp SET value=value+1; END",
                "CREATE TRIGGER IF NOT EXISTS reprise_binding_removed AFTER DELETE ON reprise_bindings BEGIN UPDATE reprise_catalogue_stamp SET value=value+1; END",
                "CREATE TRIGGER IF NOT EXISTS reprise_binding_changed AFTER UPDATE ON reprise_bindings "
                "WHEN old.version_id<>new.version_id OR old.server_id<>new.server_id OR old.metadata<>new.metadata "
                "OR old.active<>new.active OR old.rating_key<>new.rating_key "
                "BEGIN UPDATE reprise_catalogue_stamp SET value=value+1; END",
            ):
                c.execute(sql)
            # Every status lookup asks for one version's bindings. Without this the answer was a scan of every binding
            # (about 40 ms at 4,000 episodes), which made a 100-row Library page cost seconds once rows had results.
            c.execute("CREATE INDEX IF NOT EXISTS reprise_bindings_version ON reprise_bindings(version_id, active)")

        self._repair_locked_overlaps()
        self._repair_provenance()
        self._repair_owner_spans()

    def _repair_locked_overlaps(self):
        """Once, cut back what an earlier re-analysis left overlapping an owner's lock: it kept the locked range and
        added the new run's pieces of the same kind beside it. Only ranges the owner did not decide are cut (an
        approval of a range that has to change falls back to proposed); locks, manual ranges, overrides and keeps the
        owner reviewed are untouched. A result that changes gets a new revision."""
        try:
            with self.transaction() as c:
                if c.execute("SELECT 1 FROM reprise_repairs WHERE name=?", (LOCK_REPAIR,)).fetchone():
                    return
                c.execute("INSERT INTO reprise_repairs VALUES (?)", (LOCK_REPAIR,))
                repaired = 0
                for row in c.execute(
                    "SELECT DISTINCT version_id FROM reprise_ranges WHERE data LIKE '%\"locked\":true%'"
                ).fetchall():
                    version_id = row["version_id"]
                    stored = [
                        _range(json.loads(x["data"]))
                        for x in c.execute("SELECT data FROM reprise_ranges WHERE version_id=?", (version_id,))
                    ]
                    locks = [r for r in stored if r.locked and r.action == "skip"]
                    overrides = self._override_ids(c, version_id)
                    loose = [r for r in stored if not _owner_decided(r, overrides)]
                    cut = _cut_back_to_locks(loose, locks)
                    if cut == loose:
                        continue
                    for r in loose:
                        c.execute("DELETE FROM reprise_ranges WHERE version_id=? AND id=?", (version_id, r.id))
                    for r in cut:
                        c.execute("INSERT INTO reprise_ranges VALUES (?,?,?)", (version_id, r.id, _json(asdict(r))))
                    c.execute(
                        "UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (version_id,)
                    )
                    repaired += 1
                if repaired:
                    logger.info(
                        "Reprise cut back the overlapping new pieces beside an owner's lock in {} results", repaired
                    )
        except Exception as exc:
            logger.warning("Reprise could not repair results that overlap an owner's lock: {}", exc)

    def _repair_provenance(self):
        """Once, stamp the comparisons made before a binding's metadata left out what Plex changes by itself (see
        ``stable_metadata``) with the provenance they carry now. One whose two episodes are exactly as they were
        compared (the stamp it has still matches them) is as current as it was and keeps reading current; one that
        changed since keeps its old stamp, which matches nothing, and reads as not current until it is analyzed
        again."""
        try:
            with self.transaction() as c:
                if c.execute("SELECT 1 FROM reprise_repairs WHERE name=?", (PROVENANCE_REPAIR,)).fetchone():
                    return
                c.execute("INSERT INTO reprise_repairs VALUES (?)", (PROVENANCE_REPAIR,))
                bindings, stamped = {}, 0
                for row in c.execute(
                    'SELECT version_id,id,data FROM reprise_evidence_windows WHERE data LIKE \'%"admission_provenance":"%\''
                ).fetchall():
                    evidence = json.loads(row["data"])
                    target_id, reference_id = row["version_id"], evidence.get("reference_version_id")
                    stamp = (evidence.get("metrics") or {}).get("admission_provenance")
                    if (
                        str(evidence.get("verdict")).lower() != "match"
                        or not reference_id
                        or not isinstance(stamp, str)
                    ):
                        continue
                    for version_id in (target_id, reference_id):
                        if version_id not in bindings:
                            bindings[version_id] = self._bindings_in_transaction(c, version_id)
                    restamped = restamp_provenance(
                        stamp, target_id, bindings[target_id], reference_id, bindings[reference_id]
                    )
                    if restamped is None:
                        continue
                    evidence["metrics"]["admission_provenance"] = restamped
                    c.execute(
                        "UPDATE reprise_evidence_windows SET data=? WHERE version_id=? AND id=?",
                        (_json(evidence), target_id, row["id"]),
                    )
                    stamped += 1
                if stamped:
                    logger.info(
                        "Reprise stamped {} comparisons with the provenance that ignores Plex's own changes", stamped
                    )
        except Exception as exc:
            logger.warning("Reprise could not restamp the comparisons it made earlier: {}", exc)

    def _repair_owner_spans(self):
        """Once, give the owner's exact skips back what a library refresh took from them. Whenever Plex described an
        episode differently (a marker Reprise had just sent was enough) it set every approval of the episode back to
        proposed and set aside every override, the owner's exact skips included, though the file was the one they set
        them for. Nothing else sets aside the override of an exact skip (setting, approving, rejecting or moving one
        records its override afresh), so one that is set aside was taken from them: a skip that fell back to proposed
        is approved again and every such override is restored. A result with a skip approved again gets a new
        revision. Plex is not touched, and a result that is not current stays so until it is analyzed again."""
        try:
            with self.transaction() as c:
                if c.execute("SELECT 1 FROM reprise_repairs WHERE name=?", (OWNER_SPAN_REPAIR,)).fetchone():
                    return
                c.execute("INSERT INTO reprise_repairs VALUES (?)", (OWNER_SPAN_REPAIR,))
                approved = set()
                for row in c.execute(
                    "SELECT r.version_id,r.data FROM reprise_ranges r "
                    "JOIN reprise_manual_overrides o ON o.version_id=r.version_id AND o.range_id=r.id "
                    "WHERE o.quarantined=1 AND r.data LIKE ?",
                    (f'%"origin":"{ORIGIN_OWNER}"%',),
                ).fetchall():
                    span = _range(json.loads(row["data"]))
                    if not is_owner_span(span):
                        continue
                    if span.review_status == "proposed":
                        c.execute(
                            "UPDATE reprise_ranges SET data=? WHERE version_id=? AND id=?",
                            (_json(asdict(replace(span, review_status="approved"))), row["version_id"], span.id),
                        )
                        approved.add(row["version_id"])
                    c.execute(
                        "UPDATE reprise_manual_overrides SET quarantined=0 WHERE version_id=? AND range_id=?",
                        (row["version_id"], span.id),
                    )
                for version_id in approved:
                    c.execute(
                        "UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (version_id,)
                    )
                if approved:
                    logger.info(
                        "Reprise approved again the exact skips a library refresh had set back, in {} results",
                        len(approved),
                    )
        except Exception as exc:
            logger.warning("Reprise could not restore the owner's exact skips: {}", exc)

    def transaction(self):
        return self.marker_store._tx()

    def locked(self):
        """``with store.locked():`` nobody else writes while the block looks at what is stored and changes it in several
        steps; the pages go on reading. Never talk to Plex inside it."""
        return self.marker_store._lock

    @staticmethod
    def _invalidate_binding_change(c, version_id):
        """What an analysis found about this file no longer holds, because the Plex binding it was made under changed
        or is gone: the result reads as needing a new analysis, the approvals of what the analysis found fall back to
        proposed and the owner's reviews of those proposals are set aside.

        What the owner decided about the file itself stays, since the file is the one they decided it for: their
        exact skips keep their approval, and these and every range they locked keep their overrides. A result that
        compared with this file is not touched: once the comparison no longer holds it reads as not current by itself
        (see ``pair_provenance``), and reads current again if it holds again."""
        if not c.execute("SELECT 1 FROM reprise_decision_results WHERE version_id=?", (version_id,)).fetchone():
            return
        decided = set()
        for row in c.execute("SELECT id,data FROM reprise_ranges WHERE version_id=?", (version_id,)).fetchall():
            item = _range(json.loads(row["data"]))
            if item.locked or is_owner_span(item):
                decided.add(item.id)
            if item.action == "skip" and item.review_status == "approved" and not is_owner_span(item):
                c.execute(
                    "UPDATE reprise_ranges SET data=? WHERE version_id=? AND id=?",
                    (_json(asdict(replace(item, review_status="proposed"))), version_id, item.id),
                )
        for row in c.execute(
            "SELECT range_id FROM reprise_manual_overrides WHERE version_id=?", (version_id,)
        ).fetchall():
            if row["range_id"] not in decided:
                c.execute(
                    "UPDATE reprise_manual_overrides SET quarantined=1 WHERE version_id=? AND range_id=?",
                    (version_id, row["range_id"]),
                )
        c.execute(
            "UPDATE reprise_decision_results SET policy_version=?,revision=revision+1 WHERE version_id=?",
            ("binding-changed", version_id),
        )

    def register_media(
        self, version: MediaVersion, identity: PlaybackIdentity, *, server_id: str, metadata: dict | None = None
    ) -> MediaVersion:
        if (
            not all(
                (
                    version.id,
                    version.canonical_path,
                    version.stream_signature,
                    server_id,
                    identity.plex_machine_identifier,
                    identity.rating_key,
                    identity.media_id,
                    identity.part_id,
                    identity.part_key,
                )
            )
            or identity.part_size_bytes != version.size_bytes
            or identity.duration_ms != version.duration_ms
        ):
            raise ValueError("incomplete or inconsistent binding")
        binding = (identity.plex_machine_identifier, identity.rating_key, identity.media_id, identity.part_id)
        with self.transaction() as c:
            old = c.execute("SELECT data FROM reprise_media_versions WHERE id=?", (version.id,)).fetchone()
            if old and _generation(json.loads(old["data"])) != _generation(asdict(version)):
                raise ValueError("media version IDs are immutable")
            c.execute("INSERT OR IGNORE INTO reprise_media_versions VALUES (?,?)", (version.id, _json(asdict(version))))
            prior = c.execute(
                "SELECT metadata,identity,active,server_id FROM reprise_bindings WHERE machine=? AND rating_key=? AND media_id=? AND part_id=? AND audio_id=? AND version_id=?",
                (*binding, identity.audio_stream_id, version.id),
            ).fetchone()
            prior_metadata = json.loads(prior["metadata"]) if prior else {}
            if old and (
                not prior
                or not prior["active"]
                or prior["server_id"] != server_id
                or prior["identity"] != _json(asdict(identity))
                or _json(stable_metadata(prior_metadata)) != _json(stable_metadata(metadata))
            ):
                self._invalidate_binding_change(c, version.id)
            keys = ("remote_part_path", "mapping_fingerprint")
            if prior and (
                not prior["active"]
                or prior["server_id"] != server_id
                or any(prior_metadata.get(k) != (metadata or {}).get(k) for k in keys)
            ):
                c.execute(
                    "UPDATE reprise_decision_results SET status=?,revision=revision+1,reasons=? WHERE version_id=?",
                    ("failed", _json(["Binding changed; reanalysis required"]), version.id),
                )
            old_ids = [
                r["version_id"]
                for r in c.execute(
                    "SELECT version_id FROM reprise_bindings WHERE machine=? AND rating_key=? AND media_id=? AND part_id=? AND active=1 AND version_id<>?",
                    (*binding, version.id),
                )
            ]
            for old_id in old_ids:
                self._invalidate_binding_change(c, old_id)
            c.execute(
                "UPDATE reprise_bindings SET active=0 WHERE machine=? AND rating_key=? AND media_id=? AND part_id=? AND version_id<>?",
                (*binding, version.id),
            )
            c.execute(
                "INSERT INTO reprise_bindings VALUES (?,?,?,?,?,?,?,?,?,1) ON CONFLICT(machine,rating_key,media_id,part_id,audio_id,version_id) DO UPDATE SET server_id=excluded.server_id,identity=excluded.identity,metadata=excluded.metadata,active=1",
                (
                    *binding,
                    identity.audio_stream_id,
                    version.id,
                    server_id,
                    _json(asdict(identity)),
                    _json(metadata or {}),
                ),
            )
        return version

    def reconcile_library(self, server_id, library_id, seen_identities, *, keep_rating_keys=frozenset()):
        """Deactivate bindings a complete scan of the library no longer lists.

        An episode whose media the scan could not read (``keep_rating_keys``) keeps its bindings: nothing can be said
        of it. Every other absent binding is gone from Plex, so one unreadable file no longer keeps every file a
        Sonarr upgrade replaced listed as a row nothing can clear."""
        seen = {_json(asdict(identity)) for identity in seen_identities}
        with self.transaction() as c:
            rows = c.execute(
                "SELECT rowid,version_id,rating_key,identity,metadata FROM reprise_bindings WHERE server_id=? AND active=1",
                (server_id,),
            ).fetchall()
            removed = 0
            for row in rows:
                if (
                    str(json.loads(row["metadata"]).get("library_id")) == str(library_id)
                    and row["identity"] not in seen
                    and row["rating_key"] not in keep_rating_keys
                ):
                    c.execute("UPDATE reprise_bindings SET active=0 WHERE rowid=?", (row["rowid"],))
                    self._invalidate_binding_change(c, row["version_id"])
                    removed += 1
            return removed

    def drop_unlisted_media(self, server_id, library_id, listed):
        """Deactivate the bindings of some episodes for media Plex no longer lists.

        ``listed`` maps a rating key to the (media id, part id) pairs Plex lists for it now. A scan of a few files
        registers only those, so it cannot tell what is gone from what it did not look at; this does, for the
        episodes it read in full."""
        removed = 0
        with self.transaction() as c:
            for rating_key, media in listed.items():
                for row in c.execute(
                    "SELECT rowid,version_id,media_id,part_id,metadata FROM reprise_bindings "
                    "WHERE server_id=? AND rating_key=? AND active=1",
                    (server_id, rating_key),
                ).fetchall():
                    in_library = str(json.loads(row["metadata"]).get("library_id")) == str(library_id)
                    if not in_library or (row["media_id"], row["part_id"]) in media:
                        continue
                    c.execute("UPDATE reprise_bindings SET active=0 WHERE rowid=?", (row["rowid"],))
                    self._invalidate_binding_change(c, row["version_id"])
                    removed += 1
        return removed

    def get_media(self, media_version_id):
        return _once(("media", media_version_id), lambda: self._read_media(media_version_id))

    def _read_media(self, media_version_id):
        with self.marker_store._reading() as c:
            row = c.execute("SELECT data FROM reprise_media_versions WHERE id=?", (media_version_id,)).fetchone()
        return MediaVersion(**json.loads(row["data"])) if row else None

    def get_bindings(self, media_version_id):
        return _once(("bindings", media_version_id), lambda: self._read_bindings(media_version_id))

    def _read_bindings(self, media_version_id):
        with self.marker_store._reading() as c:
            return self._bindings_in_transaction(c, media_version_id)

    @staticmethod
    def _bindings_in_transaction(c, media_version_id):
        rows = c.execute(
            "SELECT identity,server_id,metadata FROM reprise_bindings WHERE version_id=? AND active=1",
            (media_version_id,),
        ).fetchall()
        return [
            (PlaybackIdentity(**json.loads(r["identity"])), r["server_id"], json.loads(r["metadata"])) for r in rows
        ]

    def get_binding(self, media_version_id):
        rows = self.get_bindings(media_version_id)
        return rows[0] if len(rows) == 1 else None

    def other_copies(self, media_version_id):
        """The ids of the other files Plex lists under the same episode as this one (a second copy of it, a 1080p next
        to a 4K), in order; empty when this is the episode's only file. Plex keeps one set of skip markers for the
        episode whichever copy plays, so a skip for one copy is a skip for all of them."""
        return self.copies_of([media_version_id]).get(media_version_id, [])

    def replaced_a_file(self, media_version_id):
        """Whether Reprise knew an earlier file of this episode that Plex no longer lists."""
        with self.marker_store._reading() as c:
            row = c.execute(
                "SELECT 1 FROM reprise_bindings b JOIN reprise_bindings o "
                "ON o.machine=b.machine AND o.rating_key=b.rating_key AND o.version_id<>b.version_id AND o.active=0 "
                "WHERE b.version_id=? AND b.active=1 LIMIT 1",
                (media_version_id,),
            ).fetchone()
        return row is not None

    def copies_of(self, media_version_ids):
        """``{version_id: other_copies}`` for those of these files whose episode has more than one, in one statement."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT DISTINCT b.version_id AS one, o.version_id AS other FROM reprise_bindings b "
                "JOIN reprise_bindings o "
                "ON o.machine=b.machine AND o.rating_key=b.rating_key AND o.version_id<>b.version_id AND o.active=1 "
                "WHERE b.version_id IN (SELECT value FROM json_each(?)) AND b.active=1 ORDER BY o.version_id",
                (json.dumps(list(media_version_ids)),),
            ).fetchall()
        found = {}
        for row in rows:
            found.setdefault(row["one"], []).append(row["other"])
        return found

    def resolve_binding(self, identity: PlaybackIdentity):
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT b.identity,v.data FROM reprise_bindings b JOIN reprise_media_versions v ON v.id=b.version_id WHERE b.machine=? AND b.rating_key=? AND b.media_id=? AND b.part_id=? AND b.active=1",
                (identity.plex_machine_identifier, identity.rating_key, identity.media_id, identity.part_id),
            ).fetchall()
        matches = []
        for row in rows:
            saved = PlaybackIdentity(**json.loads(row["identity"]))
            if (saved.part_key, saved.part_size_bytes, saved.duration_ms, saved.audio_stream_id) == (
                identity.part_key,
                identity.part_size_bytes,
                identity.duration_ms,
                identity.audio_stream_id,
            ):
                matches.append(MediaVersion(**json.loads(row["data"])))
        return matches[0] if len(matches) == 1 else None

    def catalogue(self, server_id=None):
        """Every active binding's version id, server and Plex metadata in one pass, for Library filtering.

        Unlike ``list_media`` it never reads the media-version or identity documents, so filtering the whole
        catalogue costs one query and one metadata parse per row instead of three document parses. SQLite hands the
        whole list over as one row: each row fetched lets another thread run, and while an analysis runs in this
        process every such turn cost about a millisecond (6,000 episodes: 6 s and more before a page could answer)."""
        with self.marker_store._reading() as c:
            packed = c.execute(
                "SELECT json_group_array(json_array(rowid,version_id,server_id,metadata)) FROM reprise_bindings "
                "WHERE active=1 AND (? IS NULL OR server_id=?)",
                (server_id, server_id),
            ).fetchone()[0]
        return [
            {"version_id": version_id, "server_id": server, "metadata": json.loads(metadata)}
            for _, version_id, server, metadata in sorted(json.loads(packed), key=lambda row: row[0])
        ]

    def catalogue_stamp(self):
        """Goes up whenever anything ``catalogue`` answers from changes."""
        with self.marker_store._reading() as c:
            return c.execute("SELECT value FROM reprise_catalogue_stamp WHERE id=1").fetchone()[0]

    def skips_generation(self):
        """A number that moves whenever the library's files, their skips or the owner's answers change (counted since
        the app started), so what ``unanswered_skips`` said still holds while it stays the same."""
        return self.marker_store.reprise_skips_generation

    def unanswered_skips(self):
        """``{(version_id, kind): (start_ms, end_ms)}`` of every skip of the library's files that the owner has not
        answered: what Reprise proposes or sent by itself, else Plex's own marker; Reprise's first. One statement that
        packs its answer into one row (see ``catalogue``): a library of thousands of files costs a few milliseconds."""
        with self.marker_store._reading() as c:
            packed = c.execute(
                """
                WITH live AS (
                    SELECT version_id, MIN(rowid) AS seen, metadata FROM reprise_bindings WHERE active=1
                    GROUP BY version_id
                ),
                answered AS (
                    SELECT g.version_id, json_extract(g.data,'$.kind') AS kind FROM reprise_ranges g
                    WHERE json_extract(g.data,'$.origin')=:owner AND json_extract(g.data,'$.action')='skip'
                        AND json_extract(g.data,'$.review_status')='approved' AND NOT EXISTS (
                            SELECT 1 FROM reprise_manual_overrides o
                            WHERE o.version_id=g.version_id AND o.range_id=g.id AND o.actor=:auto
                        )
                    UNION SELECT version_id, json_extract(data,'$.kind') FROM reprise_manual_overrides
                    WHERE actor=:owner AND json_extract(data,'$.action')='skip'
                        AND json_extract(data,'$.review_status')='approved'
                    UNION SELECT version_id, kind FROM reprise_no_skip
                ),
                ours AS (
                    SELECT g.version_id, json_extract(g.data,'$.kind') AS kind,
                        MIN(json_extract(g.data,'$.start_ms')) AS a, MAX(json_extract(g.data,'$.end_ms')) AS b
                    FROM reprise_ranges g JOIN reprise_decision_results r ON r.version_id=g.version_id
                    WHERE r.status='complete' AND r.policy_version IN (SELECT value FROM json_each(:policies))
                        AND json_extract(g.data,'$.action')='skip'
                        AND json_extract(g.data,'$.review_status') IN ('proposed','approved')
                    GROUP BY 1, 2
                ),
                plex AS (
                    SELECT l.version_id, json_extract(w.value,'$.kind') AS kind,
                        json_extract(w.value,'$.start_ms') AS a, json_extract(w.value,'$.end_ms') AS b, MIN(w.key)
                    FROM live l, json_each(l.metadata,'$.candidates') w
                    GROUP BY 1, 2
                ),
                spans AS (
                    SELECT version_id, kind, a, b, 0 AS marker FROM ours
                    UNION ALL
                    SELECT version_id, kind, a, b, 1 FROM plex
                    WHERE version_id || kind NOT IN (SELECT version_id || kind FROM ours)
                )
                SELECT json_group_array(json_array(s.marker, l.seen, s.version_id, s.kind, s.a, s.b))
                FROM spans s JOIN live l ON l.version_id=s.version_id
                WHERE s.kind IN ('intro','credits') AND s.a IS NOT NULL AND s.b IS NOT NULL
                    AND s.version_id || s.kind NOT IN (SELECT version_id || kind FROM answered WHERE kind IS NOT NULL)
                """,
                {"owner": ORIGIN_OWNER, "auto": AUTO_ACTOR, "policies": json.dumps(ACCEPTED_POLICY_VERSIONS)},
            ).fetchone()[0]
        return {(version_id, kind): (int(a), int(b)) for _, _, version_id, kind, a, b in sorted(json.loads(packed))}

    def media_file_count(self):
        """How many distinct files Reprise has read from the media server: one indexed count, no document parsed."""
        with self.marker_store._reading() as c:
            return c.execute("SELECT COUNT(DISTINCT version_id) FROM reprise_bindings WHERE active=1").fetchone()[0]

    def versions_with_skips(self, review_status):
        """The ids of the media versions that hold at least one skip in this review status ("proposed", "approved"...),
        from one pass over the ranges: the approval queue looks only at these instead of every episode."""
        with self.marker_store._reading() as c:
            packed = c.execute(
                "SELECT json_group_array(DISTINCT version_id) FROM reprise_ranges "
                "WHERE json_extract(data,'$.action')='skip' AND json_extract(data,'$.review_status')=?",
                (review_status,),
            ).fetchone()[0]
        return set(json.loads(packed))

    @staticmethod
    def _documents(c, table, media_version_id):
        """One version's documents in id order, fetched as one row (see ``catalogue``). Each document travels as the
        text that was stored, so it is parsed exactly as before."""
        packed = c.execute(
            f"SELECT json_group_array(json_array(id,data)) FROM {table} WHERE version_id=?",  # noqa: S608
            (media_version_id,),
        ).fetchone()[0]
        return [json.loads(data) for _, data in sorted(json.loads(packed), key=lambda row: row[0])]

    def list_media(self, server_id=None, cursor=None, limit=50):
        if type(limit) is not int or not 1 <= limit <= 500:
            raise ValueError("invalid page size")
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT b.rowid,b.identity,b.server_id,b.metadata,v.data FROM reprise_bindings b JOIN reprise_media_versions v ON b.version_id=v.id WHERE b.active=1 AND b.rowid>? AND (? IS NULL OR b.server_id=?) ORDER BY b.rowid LIMIT ?",
                (int(cursor or 0), server_id, server_id, limit + 1),
            ).fetchall()
        return {
            "items": [
                {
                    "media_version": json.loads(r["data"]),
                    "identity": json.loads(r["identity"]),
                    "server_id": r["server_id"],
                    "metadata": json.loads(r["metadata"]),
                }
                for r in rows[:limit]
            ],
            "next_cursor": str(rows[limit - 1]["rowid"]) if len(rows) > limit else None,
        }

    def _result(self, c, media_version_id):
        r = c.execute("SELECT * FROM reprise_decision_results WHERE version_id=?", (media_version_id,)).fetchone()
        if not r:
            return None
        v = c.execute("SELECT data FROM reprise_media_versions WHERE id=?", (media_version_id,)).fetchone()

        def reference(reference_id):
            ref = c.execute(
                "SELECT data FROM reprise_media_versions WHERE id=? AND EXISTS (SELECT 1 FROM reprise_bindings WHERE version_id=? AND active=1)",
                (reference_id, reference_id),
            ).fetchone()
            return (ref["data"], self._bindings_in_transaction(c, reference_id)) if ref else None

        return self._assemble(
            media_version_id,
            r,
            self._documents(c, "reprise_evidence_windows", media_version_id),
            self._documents(c, "reprise_ranges", media_version_id),
            v["data"] if v else None,
            lambda version_id: self._bindings_in_transaction(c, version_id),
            reference,
        )

    @staticmethod
    def _assemble(media_version_id, r, evidence_documents, range_documents, media_data, bindings_of, reference_of):
        """One version's ``AnalysisResult`` from what was read for it: the result row ``r``, its evidence and range
        documents, the stored media version (None when there is none), ``bindings_of(version_id)`` its active
        bindings and ``reference_of(version_id)`` a reference episode's ``(media version text, bindings)`` (None when
        it is gone or unbound). Reading it a way that asks the database less often changes nothing here."""
        evidence = tuple(Evidence(**data) for data in evidence_documents)
        ranges = tuple(_range(data) for data in range_documents)
        target_bindings = bindings_of(media_version_id) if media_data else []
        freshness = (
            "current"
            if is_accepted_policy(r["policy_version"])
            and all(is_current_profile(entry.metrics) for entry in evidence)
            and media_data
            and is_current(MediaVersion(**json.loads(media_data)))
            and target_bindings
            else "stale"
        )
        if freshness == "current":
            target = MediaVersion(**json.loads(media_data))
            snapshots = {}  # several windows usually name the same reference episode
            for entry in evidence:
                if entry.verdict.lower() != "match":
                    continue
                reference_id = entry.reference_version_id
                if reference_id not in snapshots:
                    ref = reference_of(reference_id)
                    snapshots[reference_id] = (
                        pair_provenance(target, target_bindings, MediaVersion(**json.loads(ref[0])), ref[1])
                        if ref
                        else None
                    )
                snapshot = snapshots[reference_id]
                if not snapshot or entry.metrics.get("admission_provenance") != snapshot:
                    freshness = "stale"
                    break
        return AnalysisResult(
            media_version_id,
            r["analysis_id"],
            r["revision"],
            r["status"],
            freshness,
            r["signature"],
            r["policy_version"],
            ranges,
            evidence,
            tuple(json.loads(r["reasons"])),
        )

    def get_result(self, media_version_id):
        return _once(("result", media_version_id), lambda: self._read_result(media_version_id))

    def _read_result(self, media_version_id):
        with self.marker_store._reading(snapshot=True) as c:
            return self._result(c, media_version_id)

    def read_results(self, media_version_ids):
        """``{version_id: (MediaVersion, AnalysisResult)}`` for each of these versions that has both, read in a handful
        of statements however many there are. While an analysis runs in the same process, every statement waits its
        turn for the interpreter (several milliseconds each), so a screen that reads a hundred episodes one by one
        took fifteen seconds; each answer here is packed in one row (see ``catalogue``) so it costs one turn."""
        ids = list(media_version_ids)
        if not ids:
            return {}
        with self.marker_store._reading(snapshot=True) as c:
            results = {
                row[0]: {
                    "analysis_id": row[1],
                    "revision": row[2],
                    "status": row[3],
                    "signature": row[4],
                    "policy_version": row[5],
                    "reasons": row[6],
                }
                for row in self._packed(
                    c,
                    "SELECT json_group_array(json_array(version_id,analysis_id,revision,status,signature,policy_version,reasons)) "
                    "FROM reprise_decision_results WHERE version_id IN (SELECT value FROM json_each(?))",
                    ids,
                )
            }
            ids = [i for i in ids if i in results]
            if not ids:
                return {}
            documents = {}
            for table in ("reprise_evidence_windows", "reprise_ranges"):
                found = {}
                for version_id, document_id, data in self._packed(
                    c,
                    f"SELECT json_group_array(json_array(version_id,id,data)) FROM {table} "  # noqa: S608
                    "WHERE version_id IN (SELECT value FROM json_each(?))",
                    ids,
                ):
                    found.setdefault(version_id, []).append((document_id, json.loads(data)))
                documents[table] = {
                    v: [d for _, d in sorted(rows, key=lambda row: row[0])] for v, rows in found.items()
                }
            media, bindings = self._media_and_bindings(c, ids)
            references = {
                data["reference_version_id"]
                for version_id in ids
                for data in documents["reprise_evidence_windows"].get(version_id, ())
                if str(data.get("verdict", "")).lower() == "match"
            } - set(ids)
            if references:
                more_media, more_bindings = self._media_and_bindings(c, sorted(references))
                media.update(more_media)
                bindings.update(more_bindings)

        def reference(reference_id):
            data, active = media.get(reference_id), bindings.get(reference_id)
            return (data, active) if data and active else None

        found = {}
        for version_id in ids:
            if version_id not in media:
                continue
            result = self._assemble(
                version_id,
                results[version_id],
                documents["reprise_evidence_windows"].get(version_id, ()),
                documents["reprise_ranges"].get(version_id, ()),
                media[version_id],
                lambda i: bindings.get(i, []),
                reference,
            )
            found[version_id] = (MediaVersion(**json.loads(media[version_id])), result)
            remember(("result", version_id), result)
        for version_id, data in media.items():
            remember(("media", version_id), MediaVersion(**json.loads(data)))
            remember(("bindings", version_id), bindings.get(version_id, []))
        return found

    @staticmethod
    def _packed(c, sql, ids):
        """The rows a ``json_group_array`` statement packed into its one answer, over the ids in ``ids``."""
        return json.loads(c.execute(sql, (json.dumps(ids),)).fetchone()[0])

    def _media_and_bindings(self, c, ids, of_media="data"):
        """``({id: stored media version text}, {id: [(identity, server_id, metadata)] of its active bindings})``;
        ``of_media`` is the SQL of what is wanted instead of a version's whole text."""
        media = {
            version_id: data
            for version_id, data in self._packed(
                c,
                f"SELECT json_group_array(json_array(id,{of_media})) FROM reprise_media_versions "  # noqa: S608
                "WHERE id IN (SELECT value FROM json_each(?))",
                ids,
            )
        }
        bindings: dict[str, list] = {}
        for _, version_id, identity, server_id, metadata in sorted(
            self._packed(
                c,
                "SELECT json_group_array(json_array(rowid,version_id,identity,server_id,metadata)) FROM reprise_bindings "
                "WHERE active=1 AND version_id IN (SELECT value FROM json_each(?))",
                ids,
            ),
            key=lambda row: row[0],
        ):
            bindings.setdefault(version_id, []).append(
                (PlaybackIdentity(**json.loads(identity)), server_id, json.loads(metadata))
            )
        return media, bindings

    def places(self, media_version_ids):
        """``{version_id: (server_id, identity, metadata, duration_ms)}`` for the files a server still has."""
        ids = list(media_version_ids)
        with self.marker_store._reading(snapshot=True) as c:
            # Only the length: a version's whole text is twenty kilobytes of tracks and pictures.
            lengths, bindings = self._media_and_bindings(c, ids, "json_extract(data,'$.duration_ms')")
        found = {}
        for i in ids:
            remember(("bindings", i), bindings.get(i, []))
            if i in lengths and i in bindings:
                identity, server_id, metadata = bindings[i][0]
                found[i] = (server_id, identity, metadata, lengths[i])
        return found

    def has_media(self):
        """Whether a library was read yet."""
        with self.marker_store._reading() as c:
            return c.execute("SELECT 1 FROM reprise_bindings WHERE active=1 LIMIT 1").fetchone() is not None

    def files_of(self, server_id, rating_keys):
        """``{rating_key: version_id}`` for the items of one server Reprise knows (the first file of each)."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT rating_key,min(version_id) AS version_id FROM reprise_bindings "
                "WHERE active=1 AND server_id=? AND rating_key IN (SELECT value FROM json_each(?)) GROUP BY rating_key",
                (server_id, json.dumps([str(key) for key in rating_keys])),
            ).fetchall()
        return {row["rating_key"]: row["version_id"] for row in rows}

    @staticmethod
    def _override_ids(c, media_version_id):
        return {
            row["range_id"]
            for row in c.execute(
                "SELECT range_id FROM reprise_manual_overrides WHERE version_id=? AND quarantined=0",
                (media_version_id,),
            )
        }

    def person_range_ids(self, media_version_id):
        """The ranges a person (not Reprise by itself) set or changed, and whose review still stands."""
        with self.marker_store._reading() as c:
            return {
                row["range_id"]
                for row in c.execute(
                    "SELECT range_id FROM reprise_manual_overrides WHERE version_id=? AND quarantined=0 AND actor<>?",
                    (media_version_id, AUTO_ACTOR),
                )
            }

    def owner_keep_ranges(self, media_version_id):
        """The (start, end) of every range the owner keeps: added or locked by them, or a keep they reviewed. A new
        analysis preserves these, so it must not fill a gap across one."""
        with self.marker_store._reading(snapshot=True) as c:
            result = self._result(c, media_version_id)
            overrides = self._override_ids(c, media_version_id)
        return tuple(
            (r.start_ms, r.end_ms)
            for r in (result.ranges if result else ())
            if r.action == "keep" and _owner_decided(r, overrides)
        )

    def owner_decided_ids(self, media_version_id):
        """The ids of the ranges that are the owner's (made, locked, overridden or reviewed by them), as
        :meth:`owner_keep_ranges` reads them; empty when nothing is stored."""
        with self.marker_store._reading(snapshot=True) as c:
            result = self._result(c, media_version_id)
            overrides = self._override_ids(c, media_version_id)
        return frozenset(r.id for r in (result.ranges if result else ()) if _owner_decided(r, overrides))

    def bound_parts(self, server_id, library_id):
        """What Reprise has read from one Plex library, as ``{(rating key, media id, part id): (size, duration_ms)}``
        for every active binding: all a comparison with Plex's own listing needs, in one query."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT rating_key,media_id,part_id,identity,metadata FROM reprise_bindings WHERE active=1 AND server_id=?",
                (server_id,),
            ).fetchall()
        parts = {}
        for row in rows:
            if str(json.loads(row["metadata"]).get("library_id")) != str(library_id):
                continue
            identity = json.loads(row["identity"])
            parts[(row["rating_key"], row["media_id"], row["part_id"])] = (
                identity["part_size_bytes"],
                identity["duration_ms"],
            )
        return parts

    def unanalyzed(self):
        """The files Reprise has read that have no analysis that counts, oldest first: none yet, one that did not
        finish, or one made by an older method. Each is ``{"version_id", "server_id", "metadata", "upgrade",
        "suggest"}`` (a file with several audio tracks appears once); ``upgrade`` says it has a complete result an
        older but accepted method made, which stands until the new analysis replaces it. A file whose result holds
        something the owner decided or approved (``suggest``) is looked at again only to suggest corrections, once
        (see ``settle_upgrade_check``): a new analysis would reset the approval. An ``unsupported`` result is final
        and a ``running`` one is on its way, so neither is here."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT b.version_id AS version_id,b.server_id AS server_id,b.metadata AS metadata,"
                "MAX(r.status='complete') AS upgrade,"
                f"MAX(r.status='complete' AND r.policy_version IN ({_ACCEPTED_MARKS}) AND EXISTS ({_OWNER_DECIDED_SQL})) AS suggest "
                "FROM reprise_bindings b LEFT JOIN reprise_decision_results r ON r.version_id=b.version_id "
                "WHERE b.active=1 AND (r.version_id IS NULL OR r.status IN ('missing','failed','cancelled') "
                f"OR (r.status='complete' AND r.policy_version<>? AND (r.policy_version NOT IN ({_ACCEPTED_MARKS}) "
                f"OR NOT EXISTS ({_OWNER_DECIDED_SQL}) OR NOT EXISTS (SELECT 1 FROM reprise_upgrade_checks k "
                "WHERE k.version_id=b.version_id AND k.policy_version=?)))) "
                "GROUP BY b.version_id ORDER BY MIN(b.rowid)",
                (*ACCEPTED_POLICY_VERSIONS, POLICY_VERSION, *ACCEPTED_POLICY_VERSIONS, POLICY_VERSION),
            ).fetchall()
        return [
            {
                "version_id": r["version_id"],
                "server_id": r["server_id"],
                "metadata": json.loads(r["metadata"]),
                "upgrade": bool(r["upgrade"]),
                "suggest": bool(r["suggest"]),
            }
            for r in rows
        ]

    def upgrade_mode(self, media_version_id):
        """What the backfill does with this file: ``"replace"`` (analyse it again, the result an older accepted method
        made is replaced), ``"suggest"`` (the owner decided something in it: analyse it again only to suggest
        corrections) or None (nothing to do: it is current under the newest method or was looked at under it)."""
        with self.marker_store._reading() as c:
            row = c.execute(
                "SELECT r.policy_version AS policy,"
                f"EXISTS ({_OWNER_DECIDED_RESULT_SQL}) AS decided,"
                "EXISTS (SELECT 1 FROM reprise_upgrade_checks k WHERE k.version_id=r.version_id AND k.policy_version=?) AS looked "
                "FROM reprise_decision_results r WHERE r.version_id=? AND r.status='complete'",
                (POLICY_VERSION, media_version_id),
            ).fetchone()
        if row is None or row["policy"] == POLICY_VERSION:
            return None
        if not is_accepted_policy(row["policy"]) or not row["decided"]:
            return "replace"
        return None if row["looked"] else "suggest"

    def settle_upgrade_check(self, media_version_id, now):
        """Note that a file whose result stays as it is (the owner decided something in it) was looked at again under
        the newest method, so the backfill does not take it again."""
        with self.transaction() as c:
            c.execute(
                "INSERT OR REPLACE INTO reprise_upgrade_checks VALUES (?,?,?)", (media_version_id, POLICY_VERSION, now)
            )

    def upgrade_benefit(self):
        """``{show key: score}`` for the shows whose analysed episodes the newer picture comparison may confirm better
        (see ``backfill_order``): a show scores 1 when its files do not all share one picture size (releases framed
        or graded differently are what the comparison learned to match), plus the share of its analysed episodes
        with no confirmed skip (at least three analysed, at least half unconfirmed). Shows scoring 0 are absent."""
        shows: dict[str, list] = {}
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT b.metadata AS metadata,v.data AS data,EXISTS(SELECT 1 FROM reprise_ranges g "
                "WHERE g.version_id=b.version_id AND json_extract(g.data,'$.action')='skip' "
                "AND json_extract(g.data,'$.origin')='detector') AS confirmed "
                "FROM reprise_bindings b JOIN reprise_media_versions v ON v.id=b.version_id "
                "JOIN reprise_decision_results r ON r.version_id=b.version_id "
                "WHERE b.active=1 AND r.status='complete' GROUP BY b.version_id"
            ).fetchall()
        for row in rows:
            meta = json.loads(row["metadata"])
            key = meta.get("show_key")
            if meta.get("kind") == "movie" or not key:
                continue
            streams = json.loads(json.loads(row["data"])["stream_signature"]).get("streams", [])
            video = next((s for s in streams if s.get("codec_type") == "video"), {})
            entry = shows.setdefault(str(key), [0, 0, set()])
            entry[0] += 1
            entry[1] += 0 if row["confirmed"] else 1
            entry[2].add((video.get("width"), video.get("height")))
        scores = {}
        for key, (analysed, unconfirmed, sizes) in shows.items():
            score = (1 if len(sizes) > 1 else 0) + (
                unconfirmed / analysed if analysed >= 3 and unconfirmed * 2 >= analysed else 0
            )
            if score:
                scores[key] = score
        return scores

    def unchecked(self, logic):
        """The files with a complete, current-method analysis that the cross-check rules ``logic`` have not looked at
        yet, oldest first, shaped like :meth:`unanalyzed`'s entries."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT b.version_id AS version_id,b.server_id AS server_id,b.metadata AS metadata "
                "FROM reprise_bindings b JOIN reprise_decision_results r ON r.version_id=b.version_id "
                "LEFT JOIN reprise_cross_checks x ON x.version_id=b.version_id "
                f"WHERE b.active=1 AND r.status='complete' AND r.policy_version IN ({_ACCEPTED_MARKS}) "
                "AND (x.version_id IS NULL OR x.logic<>?) GROUP BY b.version_id ORDER BY MIN(b.rowid)",
                (*ACCEPTED_POLICY_VERSIONS, logic),
            ).fetchall()
        return [
            {"version_id": r["version_id"], "server_id": r["server_id"], "metadata": json.loads(r["metadata"])}
            for r in rows
        ]

    def version_id_at(self, path):
        """The id of the file at this path in the library, or None."""
        with self.marker_store._reading() as c:
            row = c.execute(
                "SELECT id FROM reprise_media_versions WHERE json_extract(data,'$.canonical_path')=? LIMIT 1", (path,)
            ).fetchone()
        return row["id"] if row else None

    def analysed_ids(self):
        """The files in the library with a complete, current-method analysis, in the order they were first seen."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT b.version_id FROM reprise_bindings b JOIN reprise_decision_results r ON r.version_id=b.version_id "
                f"WHERE b.active=1 AND r.status='complete' AND r.policy_version IN ({_ACCEPTED_MARKS}) "
                "GROUP BY b.version_id ORDER BY MIN(b.rowid)",
                ACCEPTED_POLICY_VERSIONS,
            ).fetchall()
        return [r["version_id"] for r in rows]

    # ── what the owner confirmed, kept as cases to learn from and to score the rules against (see ``learning``) ─────

    def truth_cases(self):
        """``[(version_id, show_key, truth, confirmed_at, case)]`` (``case`` as the JSON text ``replay.save_cases`` writes),
        oldest confirmation first."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT version_id,show_key,truth,confirmed_at,data FROM reprise_truth_cases ORDER BY confirmed_at,version_id"
            ).fetchall()
        return [(r["version_id"], r["show_key"], json.loads(r["truth"]), r["confirmed_at"], r["data"]) for r in rows]

    def written_spans(self, media_version_id):
        """``[(kind, start_ms, end_ms)]`` of every span sent to Plex for this file that is still in force (applied, not
        undone): what Plex's own marker now says is Reprise's or the owner's doing, not Plex's."""
        with self.marker_store._reading() as c:
            try:
                rows = c.execute(
                    "SELECT json_extract(payload,'$.projection') FROM reprise_publication_changes "
                    "WHERE media_version_id=? AND state='applied'",
                    (media_version_id,),
                ).fetchall()
            except sqlite3.OperationalError:  # nothing has ever been sent: the journal does not exist yet
                return []
        return [(kind, start, end) for row in rows if row[0] for kind, start, end in json.loads(row[0])]

    def written_spans_by_episode(self, version_ids):
        """``{version_id: [(kind, start_ms, end_ms)]}`` of everything written to Plex and not undone for each of these
        files' episodes, a send for any copy of an episode counting for all of them (see ``written_spans``)."""
        found = {}
        for version_id, spans in self._projections(version_ids):
            found.setdefault(version_id, []).extend(spans)
        return found

    def last_written(self, version_ids):
        """``{version_id: {kind: [(start_ms, end_ms)]}}``: what the latest of these writes put there of each kind."""
        found = {}
        for version_id, spans in self._projections(version_ids):
            for kind in {span[0] for span in spans}:
                found.setdefault(version_id, {})[kind] = [(start, end) for k, start, end in spans if k == kind]
        return found

    def _projections(self, version_ids):
        """``(version_id, [(kind, start_ms, end_ms)])`` of each write in force for these files' episodes, oldest first."""
        ids = list(version_ids)
        for at in range(0, len(ids), 400):
            chunk = ids[at : at + 400]
            marks = ",".join("?" * len(chunk))
            with self.marker_store._reading() as c:
                try:
                    rows = c.execute(
                        "SELECT b.version_id AS version_id, json_extract(c.payload,'$.projection') AS projection "
                        "FROM reprise_bindings b JOIN reprise_bindings o "
                        "ON o.machine=b.machine AND o.rating_key=b.rating_key AND o.active=1 "
                        "JOIN reprise_publication_changes c ON c.media_version_id=o.version_id AND c.state='applied' "
                        f"WHERE b.active=1 AND b.version_id IN ({marks}) ORDER BY c.rowid",
                        chunk,
                    ).fetchall()
                except sqlite3.OperationalError:  # nothing has ever been sent: the journal does not exist yet
                    return
            for row in rows:
                if row["projection"]:
                    yield row["version_id"], [tuple(span) for span in json.loads(row["projection"])]

    def episode_keys(self, version_ids):
        """``{version_id: key}`` where files Plex lists under one episode (copies of it) share the key."""
        keys = {}
        ids = list(version_ids)
        for at in range(0, len(ids), 400):
            chunk = ids[at : at + 400]
            marks = ",".join("?" * len(chunk))
            with self.marker_store._reading() as c:
                rows = c.execute(
                    "SELECT version_id, machine, rating_key FROM reprise_bindings "
                    f"WHERE active=1 AND version_id IN ({marks}) ORDER BY rowid",
                    chunk,
                ).fetchall()
            for row in rows:
                keys.setdefault(row["version_id"], f"{row['machine']}:{row['rating_key']}")
        return keys

    def own_sends(self, media_version_id, actor):
        """``{kind: (start_ms, end_ms)}`` of what ``actor`` (Reprise's own sender) has in force in Plex for this file, but
        only while no one else has changed anything for it: one change by, or touched by, anyone else makes it ``{}``."""
        with self.marker_store._reading() as c:
            try:
                rows = c.execute(
                    "SELECT actor,updated_actor,state,json_extract(payload,'$.projection') FROM reprise_publication_changes "
                    "WHERE media_version_id=? ORDER BY id",
                    (media_version_id,),
                ).fetchall()
            except sqlite3.OperationalError:  # nothing has ever been sent: the journal does not exist yet
                return {}
        if any(r[2] != "abandoned" and (r[0] != actor or r[1] != actor) for r in rows):
            return {}
        found = {}
        for row in rows:
            if row[2] == "applied" and row[3]:
                found.update({kind: (start, end) for kind, start, end in json.loads(row[3])})
        return found

    def owned_answers(self, show_key, season, exclude):
        """``{kind: [[start_ms, end_ms, file_duration_ms]]}`` of what the owner approved for the other episodes of this
        season of a show (every episode but ``exclude``): the show's own usual lengths and places for the edge check."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT truth,json_extract(data,'$.duration_ms') FROM reprise_truth_cases "
                "WHERE show_key=? AND json_extract(data,'$.season')=? AND version_id<>?",
                (show_key, season, exclude),
            ).fetchall()
        found: dict[str, list[list[int]]] = {}
        for truth, duration in rows:
            for kind, span in json.loads(truth).items():
                if span and duration:
                    found.setdefault(kind, []).append([int(span[0]), int(span[1]), int(duration)])
        return found

    def peer_cases(self, show_key, season, exclude):
        """``[(truth, chapters, duration_ms)]`` of the other episodes of this season of a show the owner confirmed (every
        episode but ``exclude``): their answers, their chapters and their lengths, for ``chapterfit``."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT truth,json_extract(data,'$.chapters'),json_extract(data,'$.duration_ms') "
                "FROM reprise_truth_cases WHERE show_key=? AND json_extract(data,'$.season')=? AND version_id<>?",
                (show_key, season, exclude),
            ).fetchall()
        return [(json.loads(t), json.loads(ch or "[]"), int(d or 0)) for t, ch, d in rows]

    def truth_stamp(self):
        """``[how many cases, when the latest was confirmed, how often one was kept again]``: it changes whenever the
        cases do."""
        with self.marker_store._reading() as c:
            row = c.execute("SELECT COUNT(*),MAX(confirmed_at),MAX(rowid) FROM reprise_truth_cases").fetchone()
        return [row[0], row[1], row[2]]

    def save_truth_case(self, media_version_id, show_key, truth, confirmed_at, data):
        """Keep (or replace) the case of one episode the owner has an answer for. A case built again for the same answer
        (its episode was analysed since) was still confirmed when it was: what a show's latest answers say must not
        change because Reprise looked at an old one again. Every save moves the row to the end, which is what tells
        ``truth_stamp`` of one that keeps its time."""
        with self.transaction() as c:
            last = c.execute("SELECT COALESCE(MAX(rowid),0) FROM reprise_truth_cases").fetchone()[0]
            c.execute(
                "INSERT INTO reprise_truth_cases (rowid,version_id,show_key,truth,confirmed_at,data) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(version_id) DO UPDATE SET rowid=excluded.rowid, "
                "show_key=excluded.show_key, "
                "confirmed_at=CASE WHEN truth=excluded.truth THEN confirmed_at ELSE excluded.confirmed_at END, "
                "truth=excluded.truth, data=excluded.data",
                (last + 1, media_version_id, show_key, json.dumps(truth, sort_keys=True), confirmed_at, data),
            )

    def forget_truth_cases(self, keep):
        """Drop the cases of every episode not in ``keep`` (gone from the library, or the owner took the answer back)."""
        with self.transaction() as c:
            have = [r[0] for r in c.execute("SELECT version_id FROM reprise_truth_cases")]
            for version_id in have:
                if version_id not in keep:
                    c.execute("DELETE FROM reprise_truth_cases WHERE version_id=?", (version_id,))

    # ── corrections: proposals to change a skip the owner approved, which it does only if the owner approves them ──

    def add_correction(self, media_version_id, kind, start_ms, end_ms, approved, source, reason, now):
        """Propose ``start_ms``-``end_ms`` for ``kind`` in place of the owner's approved ``approved`` ``(start, end)``.
        Returns False, adding nothing, when the owner already kept their approval against this proposal (a proposal
        within a second at both ends counts as the same), said a scene follows it and the proposal runs on into that
        scene, or set it over a chapter's story and the proposal is wider. Another open proposal for the same kind is
        replaced; the approval itself is never touched."""
        with self.transaction() as c:
            later, earlier = end_ms > approved[1], start_ms < approved[0]
            if later or earlier:
                result = self._result(c, media_version_id)
                if any(
                    r.kind == kind
                    and r.review_status == "approved"
                    and ((later and scene_follows(r)) or chapter_says_story(r))
                    for r in (result.ranges if result else ())
                ):
                    return False
            for row in c.execute(
                "SELECT start_ms,end_ms FROM reprise_corrections WHERE version_id=? AND kind=? AND status='kept'",
                (media_version_id, kind),
            ):
                if (
                    abs(row["start_ms"] - start_ms) <= SAME_PROPOSAL_MS
                    and abs(row["end_ms"] - end_ms) <= SAME_PROPOSAL_MS
                ):
                    return False
            c.execute(
                "DELETE FROM reprise_corrections WHERE version_id=? AND kind=? AND status='open' AND NOT (start_ms=? AND end_ms=?)",
                (media_version_id, kind, start_ms, end_ms),
            )
            c.execute(
                "INSERT INTO reprise_corrections VALUES (?,?,?,?,?,?,'open',?,?,?,NULL) ON CONFLICT(version_id,kind,start_ms,end_ms) "
                "DO UPDATE SET approved_start=excluded.approved_start, approved_end=excluded.approved_end, status='open', "
                "source=excluded.source, reason=excluded.reason, decided_at=NULL",
                (media_version_id, kind, start_ms, end_ms, approved[0], approved[1], source, reason, now),
            )
        return True

    def withdraw_corrections(self, keep, made_here):
        """Drop every open correction whose reason ``made_here`` knows as its own and that is not in ``keep``
        (``(version_id, kind, start_ms, end_ms)``): what the owner's answers or the evidence say now no longer supports
        it. Corrections from anywhere else stay. Returns how many were dropped."""
        with self.transaction() as c:
            gone = [
                row["rowid"]
                for row in c.execute(
                    "SELECT rowid,version_id,kind,start_ms,end_ms,reason FROM reprise_corrections WHERE status='open'"
                )
                if (row["version_id"], row["kind"], row["start_ms"], row["end_ms"]) not in keep
                and made_here(row["reason"])
            ]
            c.executemany("DELETE FROM reprise_corrections WHERE rowid=?", [(rowid,) for rowid in gone])
        return len(gone)

    def bump_revision(self, media_version_id):
        """Say that the owner's answer for this file changed although no range did (a skip taken out of an episode that
        was never analysed): anything that works from the old revision is told to look again."""
        with self.transaction() as c:
            c.execute(
                "INSERT OR IGNORE INTO reprise_decision_results VALUES (?,?,?,?,?,?,?)",
                (media_version_id, "", 0, "", POLICY_VERSION, "missing", "[]"),
            )
            c.execute("UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (media_version_id,))

    def save_owner_change(self, change):
        """Keep one change the owner made to one kind of one episode (see ``onestep``)."""
        with self.transaction() as c:
            c.execute(
                "INSERT INTO reprise_owner_changes (id,episode,kind,version_id,at,pending,data) VALUES (?,?,?,?,?,?,?)",
                (
                    change["id"],
                    change["episode"],
                    change["kind"],
                    change["version_id"],
                    change["at"],
                    change["pending"],
                    _json(change["data"]),
                ),
            )

    def owner_change(self, change_id):
        with self.marker_store._reading() as c:
            row = c.execute("SELECT * FROM reprise_owner_changes WHERE id=?", (change_id,)).fetchone()
        return None if row is None else {**dict(row), "data": json.loads(row["data"])}

    def owner_changes(self, episode=None, kind=None):
        """The changes not replaced by a newer one, oldest first: of one ``episode`` and ``kind``, else those still
        waiting to reach Plex."""
        where, args = "superseded=0 AND pending IS NOT NULL", []
        if episode is not None:
            where, args = "superseded=0 AND episode=?", [episode]
            if kind is not None:
                where, args = where + " AND kind=?", [episode, kind]
        with self.marker_store._reading() as c:
            rows = c.execute(f"SELECT * FROM reprise_owner_changes WHERE {where} ORDER BY at, rowid", args).fetchall()
        return [{**dict(row), "data": json.loads(row["data"])} for row in rows]

    def update_owner_change(self, change_id, **fields):
        """Set ``pending``, ``superseded``, ``tries``, ``retry_after`` or ``reason`` of one change."""
        if not fields or set(fields) - {"pending", "superseded", "tries", "retry_after", "reason"}:
            raise ValueError("unknown owner change field")
        with self.transaction() as c:
            c.execute(
                f"UPDATE reprise_owner_changes SET {','.join(f'{name}=?' for name in fields)} WHERE id=?",
                (*fields.values(), change_id),
            )

    def delete_owner_change(self, change_id):
        with self.transaction() as c:
            c.execute("DELETE FROM reprise_owner_changes WHERE id=?", (change_id,))

    def forget_no_skip_of(self, media_version_id, kind):
        with self.transaction() as c:
            c.execute("DELETE FROM reprise_no_skip WHERE version_id=? AND kind=?", (media_version_id, kind))

    def queue_snapshot(self):
        """The last "To approve" list that was worked out, as ``(json text, when)``, or None: the page shows it at once
        and is refreshed in place (see ``approvals.queue_view``)."""
        with self.marker_store._reading() as c:
            row = c.execute("SELECT data, computed_at FROM reprise_queue_snapshot WHERE id=1").fetchone()
        return (row[0], row[1]) if row else None

    def save_queue_snapshot(self, data, computed_at):
        with self.transaction() as c:
            c.execute(
                "INSERT INTO reprise_queue_snapshot (id, data, computed_at) VALUES (1, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET data=excluded.data, computed_at=excluded.computed_at",
                (data, computed_at),
            )

    def open_corrections(self):
        """``{version_id: [correction, ...]}`` for every correction waiting for the owner, in one statement (see
        ``read_results``)."""
        with self.marker_store._reading() as c:
            packed = c.execute(
                "SELECT json_group_array(json_object('version_id',version_id,'kind',kind,'start_ms',start_ms,"
                "'end_ms',end_ms,'approved_start',approved_start,'approved_end',approved_end,'source',source,"
                "'reason',reason)) FROM reprise_corrections WHERE status='open'"
            ).fetchone()[0]
        found: dict[str, list[dict]] = {}
        for row in sorted(json.loads(packed), key=lambda r: (r["version_id"], r["kind"])):
            found.setdefault(row["version_id"], []).append(row)
        return found

    def correction(self, media_version_id, kind, status="open", *, approved=None, proposed=None):
        """The latest correction of this kind in this state, or None. ``approved``: only one against this approved
        ``(start, end)``; ``proposed``: only the one that proposes exactly this ``(start, end)``."""
        sql, args = "version_id=? AND kind=? AND status=?", [media_version_id, kind, status]
        if approved is not None:
            sql, args = sql + " AND approved_start=? AND approved_end=?", [*args, *approved]
        if proposed is not None:
            sql, args = sql + " AND start_ms=? AND end_ms=?", [*args, *proposed]
        with self.marker_store._reading() as c:
            row = c.execute(
                f"SELECT * FROM reprise_corrections WHERE {sql} ORDER BY COALESCE(decided_at,created_at) DESC LIMIT 1",
                args,
            ).fetchone()
        return dict(row) if row else None

    def settle_correction(self, media_version_id, kind, start_ms, end_ms, status, now):
        """Move one correction to ``open``, ``kept`` (the owner turned it down) or ``applied`` (they approved it)."""
        with self.transaction() as c:
            c.execute(
                "UPDATE reprise_corrections SET status=?, decided_at=? WHERE version_id=? AND kind=? AND start_ms=? AND end_ms=?",
                (status, None if status == "open" else now, media_version_id, kind, start_ms, end_ms),
            )

    # ── Plex's credits skips that may cover story (see ``storyunder``) ───────────────────────────────────────────────

    def story_under_todo(self, run_to_end_ms, limit=20):
        """Plex's own credits skips, still proposed, of analysed episodes that nobody has checked for story yet, as
        ``[(version_id, start_ms, end_ms, duration_ms)]``. A skip that stops well before the end of the file goes first
        (``run_to_end_ms``: a skip ending closer than this to the end is one that runs to the end), then the rest in
        library order. A skip checked against another length of the same file counts as unchecked, and so does one found to
        cover story by the picture alone, before the check that the pictures do not repeat in other episodes existed."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT r.version_id, r.s, r.e, d.dur FROM "
                "(SELECT version_id, CAST(json_extract(data,'$.start_ms') AS INTEGER) AS s, "
                "CAST(json_extract(data,'$.end_ms') AS INTEGER) AS e FROM reprise_ranges "
                "WHERE json_extract(data,'$.action')='skip' AND json_extract(data,'$.kind')='credits' "
                "AND json_extract(data,'$.origin')=? AND json_extract(data,'$.review_status')='proposed') r "
                "JOIN (SELECT id, CAST(json_extract(data,'$.duration_ms') AS INTEGER) AS dur "
                "FROM reprise_media_versions) d ON d.id=r.version_id "
                "JOIN reprise_decision_results x ON x.version_id=r.version_id AND x.status='complete' "
                f"AND x.policy_version IN ({_ACCEPTED_MARKS}) "
                "JOIN reprise_bindings b ON b.version_id=r.version_id AND b.active=1 "
                "LEFT JOIN reprise_story_under u ON u.version_id=r.version_id AND u.kind='credits' "
                "AND u.start_ms=r.s AND u.end_ms=r.e AND u.duration_ms=d.dur "
                "WHERE (u.version_id IS NULL OR (u.story=1 AND u.status='open' AND u.basis=?)) AND r.e>r.s "
                "GROUP BY r.version_id, r.s, r.e "
                "ORDER BY (r.e < d.dur - ?) DESC, MIN(b.rowid) LIMIT ?",
                (ORIGIN_PLEX, *ACCEPTED_POLICY_VERSIONS, STORY_PICTURE_ONLY, run_to_end_ms, limit),
            ).fetchall()
        return [(r[0], r[1], r[2], r[3]) for r in rows]

    def story_flagged_without_chapters(self, limit=20):
        """The files with an open story flag whose chapters nobody has kept yet (``put_chapters``): the card for a credits
        skip over story offers the credits chapter, which needs them. ``[version_id]``."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT DISTINCT u.version_id FROM reprise_story_under u "
                "LEFT JOIN reprise_chapters k ON k.version_id=u.version_id "
                "WHERE u.story=1 AND u.status='open' AND k.version_id IS NULL LIMIT ?",
                (limit,),
            ).fetchall()
        return [r[0] for r in rows]

    def save_story_under(self, media_version_id, start_ms, end_ms, duration_ms, *, story, basis, from_ms, seen, now):
        """Keep what the story check found for Plex's credits skip ``start_ms``-``end_ms``: whether it covers ``story``,
        what ``basis`` says so, where the story ``from_ms`` begins (None for a skip inside the episode) and how many of
        the frames looked at (``seen``) showed it. A check made again starts open, unless the owner already answered to
        leave Plex's skip as it is."""
        with self.transaction() as c:
            c.execute(
                "INSERT INTO reprise_story_under (version_id,kind,start_ms,end_ms,duration_ms,story,basis,from_ms,seen,"
                "checked_at,status) VALUES (?,'credits',?,?,?,?,?,?,?,?,'open') "
                "ON CONFLICT(version_id,kind,start_ms,end_ms) DO UPDATE SET duration_ms=excluded.duration_ms,"
                "story=excluded.story,basis=excluded.basis,from_ms=excluded.from_ms,seen=excluded.seen,"
                "checked_at=excluded.checked_at,status=CASE WHEN status='kept' THEN 'kept' ELSE 'open' END",
                (media_version_id, start_ms, end_ms, duration_ms, 1 if story else 0, basis, from_ms, seen, now),
            )

    def story_under_open(self, media_version_ids):
        """``{version_id: [row, ...]}`` for these versions: Plex's credits skips found to cover story that the owner has
        not answered (a row has ``kind``, ``start_ms``, ``end_ms``, ``duration_ms``, ``basis``, ``from_ms``)."""
        ids = list(media_version_ids)
        found: dict[str, list[dict]] = {}
        if not ids:
            return found
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT version_id,kind,start_ms,end_ms,duration_ms,basis,from_ms FROM reprise_story_under "
                "WHERE story=1 AND status='open' AND version_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY version_id,start_ms",
                (json.dumps(ids),),
            ).fetchall()
        for row in rows:
            found.setdefault(row["version_id"], []).append(dict(row))
        return found

    def story_under_kept(self, media_version_ids):
        """Which of these versions the owner answered a story question about by keeping Plex's skip."""
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT DISTINCT version_id FROM reprise_story_under WHERE status='kept' "
                "AND version_id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(media_version_ids)),),
            ).fetchall()
        return {row["version_id"] for row in rows}

    def settle_story_under(self, media_version_id, kind, status):
        """The owner's answer to the credits skips of this episode found to cover story: ``kept`` (leave Plex as it is;
        they are not asked again) or ``open`` (asked again, the undo of ``kept``)."""
        was = "open" if status == "kept" else "kept"
        with self.transaction() as c:
            c.execute(
                "UPDATE reprise_story_under SET status=? WHERE version_id=? AND kind=? AND story=1 AND status=?",
                (status, media_version_id, kind, was),
            )

    # ── somebody talking under a skip (see ``talkunder``) ───────────────────────────────────────────────────────────

    def take_standing_skips(self):
        """Keep every skip that stands now, so it is never moved: each proposed or approved skip, each kind's stretch
        from its first to its last (of all of them, and of all but Plex's own) and each of Plex's markers."""
        with self.transaction() as c:
            c.execute("DELETE FROM reprise_talk_standing")
            c.execute(
                """
                WITH r AS (
                    SELECT version_id, json_extract(data,'$.kind') AS kind, json_extract(data,'$.start_ms') AS a,
                        json_extract(data,'$.end_ms') AS b, json_extract(data,'$.origin')=:plex AS plex
                    FROM reprise_ranges WHERE json_extract(data,'$.action')='skip'
                        AND json_extract(data,'$.review_status') IN ('proposed','approved')
                ),
                spans AS (
                    SELECT version_id, kind, a, b FROM r
                    UNION SELECT version_id, kind, MIN(a), MAX(b) FROM r GROUP BY 1, 2
                    UNION SELECT version_id, kind, MIN(a), MAX(b) FROM r WHERE NOT plex GROUP BY 1, 2
                    UNION SELECT l.version_id, json_extract(w.value,'$.kind'), json_extract(w.value,'$.start_ms'),
                        json_extract(w.value,'$.end_ms')
                    FROM reprise_bindings l, json_each(l.metadata,'$.candidates') w WHERE l.active=1
                )
                INSERT OR IGNORE INTO reprise_talk_standing
                SELECT version_id, kind, a, b FROM spans
                WHERE kind IN ('intro','credits') AND a IS NOT NULL AND b IS NOT NULL
                """,
                {"plex": ORIGIN_PLEX},
            )

    def is_standing_skip(self, media_version_ids, kind, start_ms, end_ms):
        """Whether this skip stood, on every one of these files, when the skips were last taken."""
        ids = list(media_version_ids)
        with self.marker_store._reading() as c:
            found = c.execute(
                "SELECT COUNT(*) FROM reprise_talk_standing WHERE kind=? AND start_ms=? AND end_ms=? "
                "AND version_id IN (SELECT value FROM json_each(?))",
                (kind, start_ms, end_ms, json.dumps(ids)),
            ).fetchone()[0]
        return found == len(ids)

    def ask_about_talk(self, media_version_id, kind, start_ms, end_ms, line_ms, line, now):
        """Put Plex's skip to the owner because of this line under it; asked once per skip, an answer stays."""
        with self.transaction() as c:
            c.execute(
                "INSERT OR IGNORE INTO reprise_talk_asked VALUES (?,?,?,?,?,?,?,'open')",
                (media_version_id, kind, start_ms, end_ms, line_ms, line, now),
            )

    def talk_asked_open(self, media_version_ids):
        """``{version_id: [row, ...]}`` for these versions: the skips of Plex's with talk under them that the owner has
        not answered (a row has ``kind``, ``start_ms``, ``end_ms``, ``line_ms``, ``line``)."""
        ids = list(media_version_ids)
        found: dict[str, list[dict]] = {}
        if not ids:
            return found
        with self.marker_store._reading() as c:
            rows = c.execute(
                "SELECT version_id,kind,start_ms,end_ms,line_ms,line FROM reprise_talk_asked "
                "WHERE status='open' AND version_id IN (SELECT value FROM json_each(?)) ORDER BY version_id,start_ms",
                (json.dumps(ids),),
            ).fetchall()
        for row in rows:
            found.setdefault(row["version_id"], []).append(dict(row))
        return found

    def talk_asked_kinds(self, media_version_id):
        """The kinds of this episode's skips the owner has been asked about for the talk under them, answered or not."""
        with self.marker_store._reading() as c:
            rows = c.execute("SELECT kind FROM reprise_talk_asked WHERE version_id=?", (media_version_id,)).fetchall()
        return {row["kind"] for row in rows}

    def settle_talk_asked(self, media_version_id, kind, status):
        """The owner's answer to the question about talk under this episode's skip: ``kept`` (leave Plex as it is) or
        ``open`` (ask again, the undo of ``kept``)."""
        was = "open" if status == "kept" else "kept"
        with self.transaction() as c:
            c.execute(
                "UPDATE reprise_talk_asked SET status=? WHERE version_id=? AND kind=? AND status=?",
                (status, media_version_id, kind, was),
            )

    def save_no_skip(self, media_version_ids, kind, change_id, spans, now):
        """The owner removed Plex's ``kind`` skip from these files (every copy of one episode): ``spans`` are the
        ``(start_ms, end_ms)`` Plex served, ``change_id`` the publication that took them out. Reprise never suggests or
        sends a skip of this kind there again, and the season pattern never learns one from it (nothing reads this
        table into the truth cases)."""
        with self.transaction() as c:
            c.executemany(
                "INSERT INTO reprise_no_skip (version_id,kind,change_id,spans,accepted,removed_at) VALUES (?,?,?,?,'[]',?) "
                "ON CONFLICT(version_id,kind) DO UPDATE SET change_id=excluded.change_id,spans=excluded.spans,"
                "accepted='[]',removed_at=excluded.removed_at",
                [(v, kind, change_id, json.dumps([list(s) for s in spans]), now) for v in media_version_ids],
            )

    def no_skip(self, media_version_ids=None):
        """``{version_id: {kind: {"change_id", "spans", "accepted", "removed_at"}}}`` for the files whose Plex skip the
        owner removed (all of them when ``media_version_ids`` is None). ``accepted`` are the skips Plex served again
        that the owner chose to keep."""
        sql = "SELECT version_id,kind,change_id,spans,accepted,removed_at FROM reprise_no_skip"
        args: tuple = ()
        if media_version_ids is not None:
            ids = list(media_version_ids)
            if not ids:
                return {}
            sql += " WHERE version_id IN (SELECT value FROM json_each(?))"
            args = (json.dumps(ids),)
        with self.marker_store._reading() as c:
            rows = c.execute(sql, args).fetchall()
        found: dict[str, dict[str, dict]] = {}
        for row in rows:
            found.setdefault(row["version_id"], {})[row["kind"]] = {
                "change_id": row["change_id"],
                "spans": [tuple(s) for s in json.loads(row["spans"])],
                "accepted": [tuple(s) for s in json.loads(row["accepted"])],
                "removed_at": row["removed_at"],
            }
        return found

    def forget_no_skip(self, change_id):
        """Take the owner's "no skip here" back for what one removal (``change_id``) wrote: that removal was undone."""
        with self.transaction() as c:
            c.execute("DELETE FROM reprise_no_skip WHERE change_id=?", (change_id,))

    def accept_no_skip_again(self, media_version_ids, kind, spans):
        """The owner keeps the skips Plex served again (``spans``) after removing them: they are not asked about again."""
        with self.transaction() as c:
            for v in media_version_ids:
                row = c.execute(
                    "SELECT accepted FROM reprise_no_skip WHERE version_id=? AND kind=?", (v, kind)
                ).fetchone()
                if row is None:
                    continue
                seen = {tuple(s) for s in json.loads(row["accepted"])} | {tuple(s) for s in spans}
                c.execute(
                    "UPDATE reprise_no_skip SET accepted=? WHERE version_id=? AND kind=?",
                    (json.dumps(sorted(list(s) for s in seen)), v, kind),
                )

    def reopen_no_skip(self, media_version_ids, kind, spans):
        """Take back ``accept_no_skip_again``: these skips are asked about again."""
        drop = {tuple(s) for s in spans}
        with self.transaction() as c:
            for v in media_version_ids:
                row = c.execute(
                    "SELECT accepted FROM reprise_no_skip WHERE version_id=? AND kind=?", (v, kind)
                ).fetchone()
                if row is None:
                    continue
                kept = [list(s) for s in json.loads(row["accepted"]) if tuple(s) not in drop]
                c.execute(
                    "UPDATE reprise_no_skip SET accepted=? WHERE version_id=? AND kind=?", (json.dumps(kept), v, kind)
                )

    def save_replay(self, at, logic, report):
        """Keep how the rules scored against the owner's cases just now; only the latest few are kept."""
        with self.transaction() as c:
            c.execute(
                "INSERT INTO reprise_replay_scores (at,logic,report) VALUES (?,?,?)", (at, logic, json.dumps(report))
            )
            c.execute(
                "DELETE FROM reprise_replay_scores WHERE id NOT IN (SELECT id FROM reprise_replay_scores ORDER BY id DESC LIMIT 30)"
            )

    def latest_replay(self):
        """``{"at", "logic", **report}`` of the latest score, or None before the first."""
        with self.marker_store._reading() as c:
            row = c.execute("SELECT at,logic,report FROM reprise_replay_scores ORDER BY id DESC LIMIT 1").fetchone()
        return None if row is None else {"at": row["at"], "logic": row["logic"], **json.loads(row["report"])}

    def put_chapters(self, media_version_id, duration_ms, marks):
        """Keep the file's chapters, ``[(title, start_ms, end_ms)]`` (empty when it has none), as the cross-check read them:
        the "To approve" list reads them from here and never opens a file."""
        with self.transaction() as c:
            c.execute(
                "INSERT INTO reprise_chapters VALUES (?,?,?) ON CONFLICT(version_id) DO UPDATE SET "
                "duration_ms=excluded.duration_ms, chapters=excluded.chapters",
                (media_version_id, duration_ms, json.dumps([list(m) for m in marks])),
            )

    def chapters_of(self, version_ids):
        """``{version_id: [(title, start_ms, end_ms)]}`` for the files whose chapters ``put_chapters`` kept, only while
        the kept duration is still the file's."""
        found = {}
        ids = list(version_ids)
        for at in range(0, len(ids), 400):
            chunk = ids[at : at + 400]
            marks = ",".join("?" * len(chunk))
            with self.marker_store._reading() as c:
                rows = c.execute(
                    "SELECT k.version_id, k.chapters FROM reprise_chapters k JOIN reprise_media_versions v ON v.id=k.version_id "
                    f"WHERE k.version_id IN ({marks}) AND k.duration_ms=json_extract(v.data,'$.duration_ms')",
                    chunk,
                ).fetchall()
            for version_id, data in rows:
                found[version_id] = [(str(t), int(a), int(b)) for t, a, b in json.loads(data)]
        return found

    def mark_cross_checked(self, media_version_id, logic):
        """Record that the cross-check rules ``logic`` have looked at this file."""
        with self.transaction() as c:
            self._mark_cross_checked(c, media_version_id, logic)

    @staticmethod
    def _mark_cross_checked(c, media_version_id, logic):
        c.execute(
            "INSERT INTO reprise_cross_checks VALUES (?,?) ON CONFLICT(version_id) DO UPDATE SET logic=excluded.logic",
            (media_version_id, logic),
        )

    def amend_cross_check(self, media_version_id, expected_revision, remove_ids, evidence, ranges, reasons, logic):
        """Swap the cross-check's suggestions on a complete, current result for the ones the rules ``logic`` give now,
        without analysing anything again: ``remove_ids`` (suggestions that are still proposed, and their evidence) go,
        ``evidence`` and ``ranges`` (proposed suggestions) come, and the proposals the next analysis is compared with
        follow. What the owner approved, locked or set, and every skip the comparison made, stays as it is. The
        revision changes only when something did. Returns the stored result."""
        remove, evidence, ranges = set(remove_ids), tuple(evidence), tuple(ranges)
        with self.transaction() as c:
            result = self._result(c, media_version_id)
            if (
                not result
                or result.result_revision != expected_revision
                or result.analysis_status != "complete"
                or result.freshness != "current"
            ):
                raise RevisionConflict("result changed or is not current")
            stored = {r.id: r for r in result.ranges}
            if any(
                rid in stored
                and (stored[rid].review_status != "proposed" or stored[rid].origin not in SUGGESTION_ORIGINS)
                for rid in remove
            ):
                raise RevisionConflict("only proposed suggestions can be swapped")
            duration = json.loads(
                c.execute("SELECT data FROM reprise_media_versions WHERE id=?", (media_version_id,)).fetchone()["data"]
            )["duration_ms"]
            for r in ranges:
                _validate_range(r, duration)
                if r.review_status != "proposed" or r.origin not in SUGGESTION_ORIGINS or r.locked:
                    raise ValueError("only proposed suggestions can be added")
            for e in evidence:
                if not is_current_profile(e.metrics) or not 0 <= e.start_ms < e.end_ms <= duration:
                    raise ValueError("invalid evidence")
            for rid in remove:
                for table in ("reprise_evidence_windows", "reprise_ranges", "reprise_analysis_proposals"):
                    c.execute(f"DELETE FROM {table} WHERE version_id=? AND id=?", (media_version_id, rid))
            for e in evidence:
                c.execute(
                    "INSERT INTO reprise_evidence_windows VALUES (?,?,?)",
                    (media_version_id, e.id, _json(asdict(e))),
                )
            for r in ranges:
                for table in ("reprise_ranges", "reprise_analysis_proposals"):
                    c.execute(f"INSERT INTO {table} VALUES (?,?,?)", (media_version_id, r.id, _json(asdict(r))))
            if remove or evidence or ranges or tuple(reasons) != result.reasons:
                c.execute(
                    "UPDATE reprise_decision_results SET revision=revision+1,reasons=? WHERE version_id=?",
                    (_json(list(reasons)), media_version_id),
                )
            self._mark_cross_checked(c, media_version_id, logic)
            return self._result(c, media_version_id)

    def online_answer(self, source, lookup_key):
        """What an online source answered for one episode, as ``online.OnlineLookups`` stored it; None when never asked."""
        with self.marker_store._reading(snapshot=True) as c:
            row = c.execute(
                "SELECT status,candidates,parser_version,fetched_at FROM reprise_online_answers WHERE source=? AND lookup_key=?",
                (source, lookup_key),
            ).fetchone()
        if row is None:
            return None
        return {
            "status": row["status"],
            "candidates": row["candidates"],
            "parser_version": row["parser_version"],
            "fetched_at": datetime.fromisoformat(row["fetched_at"]),
        }

    def save_online_answer(self, source, lookup_key, status, candidates, parser_version, fetched_at):
        """Remember an online source's answer ("ok", or "no_data" for no entry) for one episode."""
        with self.transaction() as c:
            c.execute(
                "INSERT INTO reprise_online_answers VALUES (?,?,?,?,?,?) ON CONFLICT(source,lookup_key) DO UPDATE SET "
                "status=excluded.status,candidates=excluded.candidates,parser_version=excluded.parser_version,"
                "fetched_at=excluded.fetched_at",
                (source, lookup_key, status, candidates, parser_version, fetched_at.isoformat()),
            )

    def begin_analysis(self, media_version_id, job_id, signature):
        if not signature or not job_id:
            raise ValueError("job and signature required")
        run = _id()
        # Live before its row exists, so a read that finds the row never takes it for one that was cut off.
        with self._live_lock:
            self._live_runs.add(run)
        try:
            with self.transaction() as c:
                if not c.execute(
                    "SELECT 1 FROM reprise_bindings WHERE version_id=? AND active=1", (media_version_id,)
                ).fetchone():
                    raise KeyError(media_version_id)
                c.execute(
                    "INSERT INTO reprise_analysis_runs(id,version_id,job_id,signature,status) VALUES (?,?,?,?,?)",
                    (run, media_version_id, job_id, signature, "running"),
                )
                previous = self._result(c, media_version_id)
                if previous:
                    c.execute(
                        "UPDATE reprise_decision_results SET status=?,analysis_id=? WHERE version_id=?",
                        ("running", run, media_version_id),
                    )
                else:
                    c.execute(
                        "INSERT INTO reprise_decision_results VALUES (?,?,?,?,?,?,?)",
                        (media_version_id, run, 0, signature, POLICY_VERSION, "running", "[]"),
                    )
        except BaseException:
            self.release_analysis(run)
            raise
        return run

    def release_analysis(self, analysis_id):
        """The run that began as ``analysis_id`` is over in this process, however it ended."""
        with self._live_lock:
            self._live_runs.discard(analysis_id)

    def fail_stale_analyses(self, media_version_id=None):
        """End, as cancelled, every analysis recorded as running that no run in this process is carrying out: the app
        was stopped or restarted mid-analysis, so nothing will ever finish it and its episode would read "Analyzing"
        for good. One episode's, or all of them. Returns how many it ended."""
        with self.marker_store._reading(snapshot=True) as c:
            running = [
                row["id"]
                for row in c.execute(
                    "SELECT id FROM reprise_analysis_runs WHERE status=? AND (? IS NULL OR version_id=?)",
                    ("running", media_version_id, media_version_id),
                )
            ]
        with self._live_lock:  # after the rows are read: a run is live before its row exists
            stale = [run for run in running if run not in self._live_runs]
        ended = 0
        for run in stale:
            try:
                self.fail_analysis(run, "cancelled", INTERRUPTED_REASON)
            except RevisionConflict:
                continue  # it finished, or another read ended it, since the rows were read
            ended += 1
        return ended

    def finished_in_job(self, job_id):
        """The episodes this job already analyzed to a result (not cut off, not refused): a job that carries on after
        a restart does not analyze them again."""
        with self.marker_store._reading(snapshot=True) as c:
            return {
                row["version_id"]
                for row in c.execute(
                    "SELECT DISTINCT version_id FROM reprise_analysis_runs WHERE job_id=? AND status=?",
                    (job_id, "complete"),
                )
            }

    def finish_analysis(self, analysis_id, evidence, ranges, expected_media_version, reasons=()):
        evidence, ranges, reasons = tuple(evidence), tuple(ranges), list(reasons)
        with self.transaction() as c:
            run = c.execute("SELECT * FROM reprise_analysis_runs WHERE id=?", (analysis_id,)).fetchone()
            if not run or run["status"] != "running" or run["version_id"] != expected_media_version:
                raise RevisionConflict("analysis is no longer current")
            version = c.execute(
                "SELECT data FROM reprise_media_versions WHERE id=?", (expected_media_version,)
            ).fetchone()
            if (
                not version
                or not is_current(MediaVersion(**json.loads(version["data"])))
                or not c.execute(
                    "SELECT 1 FROM reprise_bindings WHERE version_id=? AND active=1", (expected_media_version,)
                ).fetchone()
            ):
                raise RevisionConflict("media generation changed")
            duration = json.loads(version["data"])["duration_ms"]
            if len({e.id for e in evidence}) != len(evidence) or len({r.id for r in ranges}) != len(ranges):
                raise ValueError("duplicate evidence or range ID")
            for e in evidence:
                if not is_current_profile(e.metrics):
                    raise ValueError("evidence verification profile is not current")
                if (
                    type(e.start_ms) is not int
                    or type(e.end_ms) is not int
                    or not 0 <= e.start_ms < e.end_ms <= duration
                ):
                    raise ValueError("invalid evidence range")
            for r in ranges:
                _validate_range(r, duration)
                if r.review_status != "proposed" or r.origin not in ("detector", *SUGGESTION_ORIGINS) or r.locked:
                    raise ValueError("analysis produces proposals only")
            previous = self._result(c, expected_media_version)
            if not previous or previous.analysis_id != analysis_id or previous.analysis_status != "running":
                raise RevisionConflict("analysis superseded")

            def semantic_evidence(items):
                def meaning(e):
                    data = asdict(e)
                    del data["id"]
                    # Facts about what the comparison found, kept for the report: not what the evidence says.
                    data["metrics"] = {k: v for k, v in data["metrics"].items() if k != COMPARISON_KEY}
                    return _json(data)

                return sorted(meaning(e) for e in items)

            def semantic_ranges(items):
                return sorted(
                    _json(
                        {
                            k: v
                            for k, v in asdict(r).items()
                            if k not in ("id", "evidence_ids", "review_status", "locked")
                        }
                    )
                    for r in items
                    if r.origin in ("detector", *SUGGESTION_ORIGINS)
                )

            baseline = tuple(
                _range(json.loads(row["data"]))
                for row in c.execute(
                    "SELECT data FROM reprise_analysis_proposals WHERE version_id=?", (expected_media_version,)
                )
            )
            same = (
                previous
                and previous.result_revision > 0
                and previous.policy_version == POLICY_VERSION
                and previous.freshness == "current"
                and previous.evidence_signature == run["signature"]
                and semantic_evidence(previous.evidence) == semantic_evidence(evidence)
                and semantic_ranges(baseline) == semantic_ranges(ranges)
            )
            if same:
                c.execute(
                    "UPDATE reprise_decision_results SET status=?,analysis_id=?,reasons=? WHERE version_id=?",
                    ("complete", analysis_id, _json(reasons), expected_media_version),
                )
                # What the comparison found about each kind is no reason to start over (approvals stay), but the
                # stored evidence is refreshed with it.
                fresh = {e.id: e for e in evidence}
                for old in previous.evidence:
                    new = fresh.get(old.id)
                    if new is not None and new != old:
                        c.execute(
                            "UPDATE reprise_evidence_windows SET data=? WHERE version_id=? AND id=?",
                            (_json(asdict(new)), expected_media_version, old.id),
                        )
            else:
                override_ids = self._override_ids(c, expected_media_version)
                preserved = [r for r in (previous.ranges if previous else ()) if _owner_decided(r, override_ids)]
                # An owner's exact skip does not rest on what an analysis found, so its approval stays; every other
                # skip needs approving again.
                preserved = [
                    replace(r, review_status="proposed") if r.action == "skip" and not is_owner_span(r) else r
                    for r in preserved
                ]
                ids = {r.id for r in preserved}
                # A locked skip is the owner's decision and wins: the new run's pieces of its kind are cut back to
                # what lies outside it, so the result holds one consistent set and never two overlapping versions.
                locks = [r for r in preserved if r.locked and r.action == "skip"]
                combined = preserved + _cut_back_to_locks([r for r in ranges if r.id not in ids], locks)
                c.execute("DELETE FROM reprise_evidence_windows WHERE version_id=?", (expected_media_version,))
                c.execute("DELETE FROM reprise_ranges WHERE version_id=?", (expected_media_version,))
                c.execute("DELETE FROM reprise_analysis_proposals WHERE version_id=?", (expected_media_version,))
                for proposal in ranges:
                    c.execute(
                        "INSERT INTO reprise_analysis_proposals VALUES (?,?,?)",
                        (expected_media_version, proposal.id, _json(asdict(proposal))),
                    )
                for e in evidence:
                    c.execute(
                        "INSERT INTO reprise_evidence_windows VALUES (?,?,?)",
                        (expected_media_version, e.id, _json(asdict(e))),
                    )
                for r in combined:
                    c.execute(
                        "INSERT INTO reprise_ranges VALUES (?,?,?)", (expected_media_version, r.id, _json(asdict(r)))
                    )
                revision = (previous.result_revision if previous else 0) + 1
                c.execute(
                    "UPDATE reprise_decision_results SET analysis_id=?,revision=?,signature=?,policy_version=?,status=?,reasons=? WHERE version_id=?",
                    (
                        analysis_id,
                        revision,
                        run["signature"],
                        POLICY_VERSION,
                        "complete",
                        _json(reasons),
                        expected_media_version,
                    ),
                )
            c.execute("UPDATE reprise_analysis_runs SET status=? WHERE id=?", ("complete", analysis_id))
            return self._result(c, expected_media_version)

    def fail_analysis(self, analysis_id, status, reason):
        """Record why an analysis ended without a result: one sentence, or a headline followed by its details."""
        if status not in ("failed", "cancelled", "unsupported"):
            raise ValueError("invalid failure status")
        reasons = [reason] if isinstance(reason, str) else list(reason)
        with self.transaction() as c:
            run = c.execute("SELECT * FROM reprise_analysis_runs WHERE id=?", (analysis_id,)).fetchone()
            if not run or run["status"] != "running":
                raise RevisionConflict("analysis is no longer running")
            c.execute(
                "UPDATE reprise_analysis_runs SET status=?,reason=? WHERE id=?",
                (status, " | ".join(reasons), analysis_id),
            )
            current = self._result(c, run["version_id"])
            if (
                current
                and current.analysis_id == analysis_id
                and status != "unsupported"
                and current.policy_version != POLICY_VERSION
                and is_accepted_policy(current.policy_version)
            ):
                # The run was an upgrade of a result an older but accepted method made (``begin_analysis`` left that
                # result's ranges and evidence where they were): the result goes back to being the current one, so a
                # failed or cancelled upgrade costs the episode nothing. The next backfill pass tries it again.
                earlier = c.execute(
                    "SELECT id,status FROM reprise_analysis_runs WHERE version_id=? "
                    "AND rowid<(SELECT rowid FROM reprise_analysis_runs WHERE id=?) ORDER BY rowid DESC LIMIT 1",
                    (run["version_id"], analysis_id),
                ).fetchone()
                if earlier and earlier["status"] == "complete":
                    c.execute(
                        "UPDATE reprise_decision_results SET status='complete',analysis_id=? WHERE version_id=?",
                        (earlier["id"], run["version_id"]),
                    )
                    return
            if current and current.analysis_id == analysis_id:
                # A cut-off run leaves no result to approve against, so every approval falls back to proposed; the
                # owner's own exact skip rests on nothing the run found, so it stays (and stays inert until a run
                # completes: nothing is eligible or sent while the analysis is not complete).
                for item in current.ranges:
                    if item.action == "skip" and item.review_status == "approved" and not is_owner_span(item):
                        c.execute(
                            "UPDATE reprise_ranges SET data=? WHERE version_id=? AND id=?",
                            (_json(asdict(replace(item, review_status="proposed"))), run["version_id"], item.id),
                        )
                c.execute(
                    "UPDATE reprise_decision_results SET status=?,analysis_id=?,reasons=?,revision=revision+1 WHERE version_id=?",
                    (status, analysis_id, _json(reasons), run["version_id"]),
                )

    @staticmethod
    def _new_owner_span(c, media_version_id, rid, edit, duration_ms):
        """A new owner span from the type and times the owner gave: a skip, approved and locked, for every audio track
        the file can be played with (each one has a Plex binding). The owner may state those three facts, and that a
        scene follows (``scene_follows``) or that they skip what the chapters call story (``chapter_says_story``), both
        for credits, but they cannot be anything else."""
        if (
            set(edit)
            - {"kind", "start_ms", "end_ms", "action", "review_status", "locked", "scene_follows", "chapter_says_story"}
            or edit.get("action", "skip") != "skip"
            or edit.get("review_status", "approved") != "approved"
            or edit.get("locked", True) is not True
            or type(edit.get("scene_follows", False)) is not bool
            or type(edit.get("chapter_says_story", False)) is not bool
        ):
            raise ReviewRefused(
                "A skip you set is always approved and locked. Give only its type (intro or credits) and its start "
                "and end times."
            )
        if (
            edit.get("kind") not in ("intro", "credits")
            or type(edit.get("start_ms")) is not int
            or type(edit.get("end_ms")) is not int
        ):
            raise ReviewRefused("Say whether the skip is the intro or the credits, and where it starts and ends.")
        if not 0 <= edit["start_ms"] < edit["end_ms"] <= duration_ms:
            raise ReviewRefused("The skip must start before it ends, and both times must be inside the episode.")
        tracks = tuple(
            row["audio_id"]
            for row in c.execute(
                "SELECT DISTINCT audio_id FROM reprise_bindings WHERE version_id=? AND active=1 ORDER BY audio_id",
                (media_version_id,),
            )
        )
        if not tracks:
            raise ReviewRefused("This episode is not in the library right now, so a skip cannot be set for it.")
        return DecisionRange(
            rid,
            edit["kind"],
            "skip",
            edit["start_ms"],
            edit["end_ms"],
            "approved",
            True,
            ORIGIN_OWNER,
            owner_reason(
                edit["kind"] == "credits" and edit.get("scene_follows", False),
                edit["kind"] == "credits" and edit.get("chapter_says_story", False),
            ),
            "Set by you",
            (),
            tracks,
        )

    def save_review(self, media_version_id, expected_revision, edits, actor, *, spans_only=False):
        """Apply ``edits`` to the result at ``expected_revision`` (0 for an episode never analysed). The analysis must
        be complete and current, unless ``spans_only``: then only the exact skips a person sets may change (never on
        Reprise's own authority), and the caller has checked that the file is as it was read."""
        spans_only = spans_only and str(actor) != AUTO_ACTOR
        with self.transaction() as c:
            result = self._result(c, media_version_id)
            if (result.result_revision if result else 0) != expected_revision or not (
                spans_only or (result and result.analysis_status == "complete" and result.freshness == "current")
            ):
                raise RevisionConflict("result changed or is not current")
            if result is None:
                if not c.execute(
                    "SELECT 1 FROM reprise_bindings WHERE version_id=? AND active=1", (media_version_id,)
                ).fetchone():
                    raise KeyError(media_version_id)
                c.execute(
                    "INSERT INTO reprise_decision_results VALUES (?,?,?,?,?,?,?)",
                    (media_version_id, "", 0, "", POLICY_VERSION, "missing", "[]"),
                )
                result = self._result(c, media_version_id)
            version = MediaVersion(
                **json.loads(
                    c.execute("SELECT data FROM reprise_media_versions WHERE id=?", (media_version_id,)).fetchone()[
                        "data"
                    ]
                )
            )
            current = {r.id: r for r in result.ranges}
            explicit_approvals = {e.get("range_id") for e in edits if e.get("review_status") == "approved"}
            if edits:
                current = {
                    rid: replace(item, review_status="proposed")
                    if item.action == "skip"
                    and item.review_status == "approved"
                    and rid not in explicit_approvals
                    and not is_owner_span(item)
                    else item
                    for rid, item in current.items()
                }
            spans = []  # the owner's exact skips this review makes or changes
            for edit in edits:
                edit = dict(edit)
                supplied_id = edit.pop("range_id", None)
                acknowledged = edit.pop(SUGGESTION_ACKNOWLEDGMENT, None)
                legacy_acknowledged = edit.pop(LEGACY_PLEX_ACKNOWLEDGMENT, None)
                span_acknowledged = edit.pop(OWNER_SPAN_ACKNOWLEDGMENT, None)
                if supplied_id is not None and supplied_id not in current:
                    raise RevisionConflict("range no longer exists")
                rid = supplied_id if supplied_id is not None else _id()
                original = current.get(rid)
                existing = original is not None
                if supplied_id is None and (span_acknowledged is not None or edit.get("action") == "skip"):
                    if span_acknowledged is not True:
                        raise ReviewRefused(NEEDS_OWNER_SPAN_ACKNOWLEDGMENT)
                    original, edit = self._new_owner_span(c, media_version_id, rid, edit, version.duration_ms), {}
                elif supplied_id is None and edit.get("action", "keep") != "keep":
                    raise ValueError("new manual ranges must protect content")
                elif original is None:
                    original = DecisionRange(
                        rid, "intro", "keep", 0, 1, "proposed", False, "manual", "manual", "", (), ()
                    )
                allowed = {
                    "kind",
                    "action",
                    "start_ms",
                    "end_ms",
                    "review_status",
                    "locked",
                    "reason",
                    "reason_code",
                    "evidence_ids",
                    "audio_stream_ids",
                    "terminal",
                }
                if set(edit) - allowed:
                    raise ValueError("unknown review field")
                for key in ("evidence_ids", "audio_stream_ids"):
                    if key in edit:
                        edit[key] = tuple(edit[key])
                updated = replace(original, **edit)
                _validate_range(updated, version.duration_ms)
                if (
                    updated.origin in SUGGESTION_ORIGINS
                    and updated.action == "skip"
                    and updated.review_status == "approved"
                    and (original.review_status != "approved" or updated != original)
                    and acknowledged is not True
                    and legacy_acknowledged is not True
                ):
                    # Approving a range, or changing one already approved, is the owner's deliberate act for that
                    # range: nothing Reprise confirmed backs it, so a bulk or older client cannot do it by accident.
                    raise ReviewRefused(NEEDS_ACKNOWLEDGMENT)
                if existing and original.action == "keep" and updated.action != "keep":
                    raise ValueError("a protected keep cannot be implicitly removed")
                if existing and is_owner_span(original) and not is_owner_span(updated):
                    raise ReviewRefused("A skip you set stays a skip: reject it, or set it again.")
                if is_owner_span(updated) and (not existing or updated != original):  # one left as it is stays so
                    # "A scene follows" was said about that end: a new end is a new answer. So is widening a skip set
                    # over a chapter's story, which the owner spoke about only as far as it went.
                    if existing and (scene_follows(updated) or chapter_says_story(updated)):
                        updated = replace(
                            updated,
                            reason_code=owner_reason(
                                scene_follows(updated) and updated.end_ms == original.end_ms,
                                chapter_says_story(updated)
                                and original.start_ms <= updated.start_ms
                                and updated.end_ms <= original.end_ms,
                            ),
                        )
                    updated = replace(
                        updated,
                        locked=True,
                        end_ms=final_credits_end(
                            updated.kind,
                            updated.end_ms,
                            version.duration_ms,
                            not scene_follows(updated),
                            self.chapters_of([media_version_id]).get(media_version_id, ()),
                        ),
                    )
                    if updated.kind not in ("intro", "credits"):
                        raise ReviewRefused("Only an intro or credits skip can be set exactly.")
                    if updated.review_status == "approved" and (not existing or updated != original):
                        if span_acknowledged is not True:
                            raise ReviewRefused(NEEDS_OWNER_SPAN_ACKNOWLEDGMENT)
                        spans.append(updated)
                current[rid] = updated
                if not existing or updated != original:
                    c.execute(
                        "INSERT INTO reprise_manual_overrides VALUES (?,?,?,?,0) ON CONFLICT(version_id,range_id) DO UPDATE SET data=excluded.data,actor=excluded.actor,quarantined=0",
                        (media_version_id, rid, _json(asdict(updated)), str(actor)),
                    )
            kinds = [span.kind for span in spans]
            if len(set(kinds)) != len(kinds):
                raise ReviewRefused("Set one exact skip for the intro and one for the credits, not two of the same.")
            for span in spans:
                limit = span_limit(
                    span.kind, span.start_ms, span.end_ms, version.duration_ms, span.terminal, owner=True
                )
                if limit:
                    raise ReviewRefused(limit)
                # One exact skip per kind: the new one replaces the owner's earlier one.
                for rid, item in list(current.items()):
                    if rid != span.id and is_owner_span(item) and item.kind == span.kind:
                        del current[rid]
                        c.execute(
                            "DELETE FROM reprise_manual_overrides WHERE version_id=? AND range_id=?",
                            (media_version_id, rid),
                        )
            for item in current.values():
                # Every exact skip the owner has set must clear what they protect, whichever edit made the clash: a
                # skip set over a protected scene, or a scene to protect added over a skip already set.
                if is_owner_span(item) and item.review_status == "approved":
                    blockers = owner_blockers(list(current.values()), item)
                    if blockers:
                        raise ReviewRefused(blocked_sentence(item, blockers))
            if spans_only:
                before = {r.id: r for r in result.ranges}
                changed = (rid for rid in before.keys() | current.keys() if before.get(rid) != current.get(rid))
                if not all(is_owner_span(r) for rid in changed for r in (before.get(rid), current.get(rid)) if r):
                    raise RevisionConflict(
                        "There is no up-to-date analysis of this episode, so only a skip you set yourself can be saved."
                    )
            if str(actor) != AUTO_ACTOR:  # a person sets a skip there after all: their "no skip here" no longer stands
                c.executemany(
                    "DELETE FROM reprise_no_skip WHERE version_id=? AND kind=?",
                    [(media_version_id, span.kind) for span in spans],
                )
            if edits:
                c.execute("DELETE FROM reprise_ranges WHERE version_id=?", (media_version_id,))
                for r in current.values():
                    c.execute("INSERT INTO reprise_ranges VALUES (?,?,?)", (media_version_id, r.id, _json(asdict(r))))
                c.execute(
                    "UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (media_version_id,)
                )
            return self._result(c, media_version_id)

    def auto_approve(self, media_version_id, expected_revision, range_ids):
        """Approve ranges on Reprise's own authority, for the automatic sender: only skips a detector confirmed that are
        still proposed, unlocked and untouched by the owner, on a result that is complete, current and unchanged.
        Unlike :meth:`save_review` it records no owner override, so what the owner decided stays what tells their
        ranges apart. Returns the stored result."""
        wanted = set(range_ids)
        if not wanted:
            raise ValueError("no range to approve")
        with self.transaction() as c:
            result = self._result(c, media_version_id)
            if (
                not result
                or result.result_revision != expected_revision
                or result.analysis_status != "complete"
                or result.freshness != "current"
            ):
                raise RevisionConflict("result changed or is not current")
            overrides = self._override_ids(c, media_version_id)
            by_id = {r.id: r for r in result.ranges}
            for rid in wanted:
                r = by_id.get(rid)
                if (
                    r is None
                    or r.origin != "detector"
                    or r.action != "skip"
                    or r.review_status != "proposed"
                    or r.locked
                    or rid in overrides
                ):
                    raise RevisionConflict("range changed or is not for automatic approval")
            for rid in wanted:
                c.execute(
                    "UPDATE reprise_ranges SET data=? WHERE version_id=? AND id=?",
                    (_json(asdict(replace(by_id[rid], review_status="approved"))), media_version_id, rid),
                )
            c.execute("UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (media_version_id,))
            return self._result(c, media_version_id)

    def auto_unapprove(self, media_version_id, expected_revision, range_ids):
        """Take back :meth:`auto_approve` for ranges that were not sent after all. Only an approved, unlocked detector
        skip the owner never touched moves back to proposed; a result that changed since ``expected_revision`` is the
        owner's now and raises ``RevisionConflict``. Returns whether anything changed."""
        wanted = set(range_ids)
        with self.transaction() as c:
            result = self._result(c, media_version_id)
            if not result or result.result_revision != expected_revision:
                raise RevisionConflict("result changed")
            overrides = self._override_ids(c, media_version_id)
            moved = [
                r
                for r in result.ranges
                if r.id in wanted
                and r.origin == "detector"
                and r.action == "skip"
                and r.review_status == "approved"
                and not r.locked
                and r.id not in overrides
            ]
            for r in moved:
                c.execute(
                    "UPDATE reprise_ranges SET data=? WHERE version_id=? AND id=?",
                    (_json(asdict(replace(r, review_status="proposed"))), media_version_id, r.id),
                )
            if moved:
                c.execute(
                    "UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (media_version_id,)
                )
            return bool(moved)

    def discard_owner_spans(self, media_version_id, expected_revision, actor):
        """Remove the exact skips ``actor`` set (and their override rows), as if they had never been set: the automatic
        sender's way back when a send it started did not reach Plex. A skip someone else set is never touched. Nothing
        to remove returns ``None`` and changes nothing; a result that changed since ``expected_revision`` is the
        owner's now and raises ``RevisionConflict``. Returns the stored result after the removal."""
        with self.transaction() as c:
            result = self._result(c, media_version_id)
            mine = {
                row["range_id"]
                for row in c.execute(
                    "SELECT range_id FROM reprise_manual_overrides WHERE version_id=? AND actor=? AND quarantined=0",
                    (media_version_id, str(actor)),
                )
            }
            spans = [r.id for r in (result.ranges if result else ()) if r.id in mine and is_owner_span(r)]
            if not spans:
                return None
            if result.result_revision != expected_revision:
                raise RevisionConflict("result changed")
            for rid in spans:
                c.execute("DELETE FROM reprise_ranges WHERE version_id=? AND id=?", (media_version_id, rid))
                c.execute(
                    "DELETE FROM reprise_manual_overrides WHERE version_id=? AND range_id=?", (media_version_id, rid)
                )
            c.execute("UPDATE reprise_decision_results SET revision=revision+1 WHERE version_id=?", (media_version_id,))
            return self._result(c, media_version_id)

    def _new_client(self, c, name, scopes):
        if not isinstance(name, str) or not name.strip():
            raise ValueError("client name required")
        scopes = tuple(sorted(set(DEFAULT_SCOPES if scopes is None else scopes)))
        if not scopes or not set(scopes) <= ALLOWED_SCOPES:
            raise ValueError("invalid client scopes")
        client_id, secret = _id(), secrets.token_urlsafe(32)
        c.execute(
            "INSERT INTO reprise_api_clients VALUES (?,?,?,?,0)",
            (client_id, name.strip(), _json(scopes), hashlib.sha256(secret.encode()).hexdigest()),
        )
        return {"id": client_id, "name": name.strip(), "scopes": list(scopes), "secret": secret}

    def create_client(self, name, scopes=None):
        with self.transaction() as c:
            return self._new_client(c, name, scopes)

    def list_clients(self):
        with self.marker_store._reading() as c:
            rows = c.execute("SELECT id,name,scopes,revoked FROM reprise_api_clients ORDER BY rowid").fetchall()
        return [
            {"id": r["id"], "name": r["name"], "scopes": json.loads(r["scopes"]), "revoked": bool(r["revoked"])}
            for r in rows
        ]

    def revoke_client(self, client_id):
        with self.transaction() as c:
            if not c.execute(
                "UPDATE reprise_api_clients SET revoked=1 WHERE id=? AND revoked=0", (client_id,)
            ).rowcount:
                raise KeyError(client_id)

    def rotate_client(self, client_id):
        with self.transaction() as c:
            row = c.execute(
                "SELECT name,scopes FROM reprise_api_clients WHERE id=? AND revoked=0", (client_id,)
            ).fetchone()
            if not row:
                raise KeyError(client_id)
            c.execute("UPDATE reprise_api_clients SET revoked=1 WHERE id=?", (client_id,))
            return self._new_client(c, row["name"], json.loads(row["scopes"]))

    def authenticate_client(self, secret):
        if not isinstance(secret, str) or not secret:
            return None
        digest = hashlib.sha256(secret.encode()).hexdigest()
        with self.marker_store._reading() as c:
            row = c.execute(
                "SELECT id,name,scopes FROM reprise_api_clients WHERE token_hash=? AND revoked=0", (digest,)
            ).fetchone()
        return ClientPrincipal(row["id"], row["name"], tuple(json.loads(row["scopes"]))) if row else None
