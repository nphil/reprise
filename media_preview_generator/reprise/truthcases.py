"""Cases (see ``replay``) made from the store: what Reprise knew about an episode, next to what the owner decided.

Only the owner's own word counts as the right answer: an exact skip they set, or a skip they approved. A skip Reprise
approved and sent by itself is Reprise's own decision, so it never counts (it would only grade itself). Plex's marker is
read as it was before anything was written to Plex (the ``before`` side of the first journaled change), because after a
send or an approval Plex holds Reprise's or the owner's own answer, which would be no independent witness.

The reads are plain SQL on a connection, so the same code reads the live store (a low-priority nightly job) and a copy
of it (the replay's own command).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable, Sequence
from typing import Any

from . import chapters
from .models import CandidateWindow
from .replay import KINDS, Case

MARKER_TAG_ID = 3137  # Plex's tag for a marker (intro, credits, commercial) in its own database
CUT_MARGIN_MS = 6000  # the picture's cuts are saved this far around every time that matters
CUT_WINDOW_MS = 30000  # ... in stretches no longer than ``frames.MAX_CUT_WINDOW_MS``
OWNER, AUTO = "owner", "reprise-auto"


def case_id(version_id: str) -> str:
    return hashlib.sha256(version_id.encode()).hexdigest()[:12]


def _json(value: str | None) -> Any:
    return json.loads(value) if value else None


def truth_of(conn: sqlite3.Connection, version_id: str) -> dict[str, list[int]]:
    """``{kind: [start_ms, end_ms]}`` the owner decided for this episode: their exact skip now in force, else the skip they
    approved (also one set aside since because the file or its analysis changed: it was still their answer). Reprise
    keeps the exact skips it sends by itself as the owner's kind of range too, under its own name: those are no answer."""
    found: dict[str, list[int]] = {}
    own = {
        row["range_id"]
        for row in conn.execute(
            "SELECT range_id FROM reprise_manual_overrides WHERE version_id=? AND actor=?", (version_id, AUTO)
        )
    }
    for row in conn.execute("SELECT id,data FROM reprise_ranges WHERE version_id=?", (version_id,)):
        if row["id"] in own:
            continue
        r = json.loads(row["data"])
        if r["kind"] in KINDS and r["action"] == "skip" and r["review_status"] == "approved" and r["origin"] == OWNER:
            span = found.setdefault(r["kind"], [r["start_ms"], r["end_ms"]])
            span[0], span[1] = min(span[0], r["start_ms"]), max(span[1], r["end_ms"])
    for row in conn.execute(
        "SELECT data FROM reprise_manual_overrides WHERE version_id=? AND actor=? ORDER BY quarantined",
        (version_id, OWNER),
    ):
        r = json.loads(row["data"])
        if r["kind"] in KINDS and r["action"] == "skip" and r["review_status"] == "approved":
            found.setdefault(r["kind"], [r["start_ms"], r["end_ms"]])
    return found


def versions_with_truth(conn: sqlite3.Connection) -> list[str]:
    """The files that are in the library now and have an answer from the owner."""
    live = {r[0] for r in conn.execute("SELECT DISTINCT version_id FROM reprise_bindings WHERE active=1")}
    owned = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT version_id FROM reprise_manual_overrides WHERE actor=? UNION "
            'SELECT DISTINCT version_id FROM reprise_ranges WHERE data LIKE \'%"origin":"owner"%\'',
            (OWNER,),
        )
    }
    return sorted(v for v in live & owned if truth_of(conn, v))


def plex_before_any_write(conn: sqlite3.Connection, version_id: str, meta: dict) -> list[dict]:
    """Plex's own intro and credits markers for the episode as they were before Reprise or the owner wrote to Plex."""
    try:
        first = conn.execute(
            "SELECT payload FROM reprise_publication_changes WHERE media_version_id=? AND state='applied' "
            "ORDER BY created_at LIMIT 1",
            (version_id,),
        ).fetchone()
    except sqlite3.OperationalError:  # nothing has ever been sent: the journal does not exist yet
        first = None
    if first is None:
        return [w for w in meta.get("candidates", []) if w.get("kind") in KINDS]
    before = (json.loads(first["payload"]).get("before") or {}).get("taggings") or []
    return [
        {"kind": t["text"], "start_ms": t["time_offset"], "end_ms": t["end_time_offset"], "source": "plex"}
        for t in before
        if t.get("tag_id") == MARKER_TAG_ID
        and t.get("text") in KINDS
        and t.get("time_offset") is not None
        and t.get("end_time_offset") is not None
    ]


def _evidence_metrics(metrics: dict) -> dict:
    """The part of one evidence window's metrics the rules read."""
    out: dict[str, Any] = {}
    model = metrics.get("local_model")
    if isinstance(model, dict) and model.get("confidence"):
        out["local_model"] = {"confidence": model["confidence"]}
    consensus = metrics.get("consensus")
    if isinstance(consensus, dict):
        out["consensus"] = {
            "sure": consensus.get("sure"),
            "signals": [
                {k: s[k] for k in ("role", "name", "start_ms", "end_ms")} for s in consensus.get("signals", ()) if s
            ],
        }
    return out


def draft_of(conn: sqlite3.Connection, version_id: str) -> tuple[list[dict], list[dict]]:
    """``(ranges, evidence)`` of the analysis as it proposed them (before anyone approved or set anything), reduced to
    what the rules read, with short ids."""
    names: dict[str, str] = {}

    def short(prefix: str, original: str) -> str:
        return names.setdefault(original, f"{prefix}{len(names)}")

    evidence = {}
    for row in conn.execute("SELECT data FROM reprise_evidence_windows WHERE version_id=? ORDER BY id", (version_id,)):
        e = json.loads(row["data"])
        evidence[e["id"]] = _evidence_metrics(e.get("metrics") or {})
    ranges = []
    for row in conn.execute(
        "SELECT data FROM reprise_analysis_proposals WHERE version_id=? ORDER BY id", (version_id,)
    ):
        r = json.loads(row["data"])
        if r["kind"] not in KINDS:
            continue
        ranges.append(
            {
                "id": short("r", r["id"]),
                "kind": r["kind"],
                "action": r["action"],
                "start_ms": r["start_ms"],
                "end_ms": r["end_ms"],
                "origin": r["origin"],
                "reason_code": r["reason_code"],
                "suggested_by": list(r.get("suggested_by") or ()),
                "evidence_ids": [short("e", i) for i in r.get("evidence_ids", ())],
            }
        )
    kept = {i for r in ranges for i in r["evidence_ids"]}
    out_evidence = [
        {"id": names[original], "metrics": metrics}
        for original, metrics in evidence.items()
        if original in names and names[original] in kept and metrics
    ]
    return ranges, out_evidence


def edge_times(case: Case) -> list[int]:
    """Every time of the case the rules may put an edge on: the owner's own, Plex's, the chapters', the online
    databases', the vision model's and the comparison's."""
    times: set[int] = set()
    for span in case.truth.values():
        times.update(span)
    for w in (*case.plex, *case.online):
        times.update((w["start_ms"], w["end_ms"]))
    for mark in chapters.layout(
        tuple((str(t), int(a), int(b)) for t, a, b in case.chapters), case.duration_ms
    ).values():
        times.update((mark.start_ms, mark.stop_ms, mark.end_ms))
    for r in case.ranges:
        times.update((r["start_ms"], r["end_ms"]))
    for e in case.evidence:
        for s in (e["metrics"].get("consensus") or {}).get("signals", ()):
            times.update((s["start_ms"], s["end_ms"]))
    return sorted(t for t in times if 0 < t < case.duration_ms)


def cut_windows(case: Case) -> list[tuple[int, int]]:
    """The stretches of the picture whose hard cuts a case needs: ``CUT_MARGIN_MS`` around every edge time, merged and
    cut into pieces the cut reader accepts."""
    merged: list[list[int]] = []
    for t in edge_times(case):
        lo, hi = max(0, t - CUT_MARGIN_MS), min(case.duration_ms, t + CUT_MARGIN_MS)
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    out: list[tuple[int, int]] = []
    for lo, hi in merged:
        while hi - lo > CUT_WINDOW_MS:
            out.append((lo, lo + CUT_WINDOW_MS))
            lo += CUT_WINDOW_MS
        out.append((lo, hi))
    return out


def analysed(conn: sqlite3.Connection, version_id: str) -> bool:
    """Whether an analysis of this episode ever finished (the owner may answer before one has)."""
    return bool(
        conn.execute(
            "SELECT 1 FROM reprise_analysis_runs WHERE version_id=? AND status='complete' LIMIT 1", (version_id,)
        ).fetchone()
    )


def make_case(
    conn: sqlite3.Connection,
    version_id: str,
    *,
    chapter_marks: Sequence[Sequence],
    online: Sequence[dict],
    cuts: Sequence[Sequence] = (),
    show: str | None = None,
    need_truth: bool = True,
) -> Case | None:
    """The case of one episode, or None when it has no binding to a show's episode or (unless ``need_truth`` is off, for
    an episode looked at before the owner has said anything) no answer from the owner."""
    version = conn.execute("SELECT data FROM reprise_media_versions WHERE id=?", (version_id,)).fetchone()
    binding = conn.execute(
        "SELECT metadata FROM reprise_bindings WHERE version_id=? AND active=1 ORDER BY rowid LIMIT 1", (version_id,)
    ).fetchone()
    truth = truth_of(conn, version_id)
    if version is None or binding is None or (need_truth and not truth):
        return None
    meta = json.loads(binding["metadata"])
    season, episode = meta.get("season"), meta.get("episode")
    if not isinstance(season, int) or not isinstance(episode, int):
        return None
    ranges, evidence = draft_of(conn, version_id)
    case = Case(
        case_id(version_id),
        show or str(meta.get("show_title") or ""),
        season,
        episode,
        json.loads(version["data"])["duration_ms"],
        [list(c) for c in chapter_marks],
        plex_before_any_write(conn, version_id, meta),
        list(online),
        ranges,
        evidence,
        [list(c) for c in cuts],
        truth,
        meta.get("kind") == "movie",
        analysed(conn, version_id),
    )
    return case


def online_dicts(windows: Sequence) -> list[dict]:
    """``OnlineWindow``s as plain dicts."""
    return [
        {
            "kind": w.kind,
            "start_ms": w.start_ms,
            "end_ms": w.end_ms,
            "sources": list(w.sources),
            "dissent": list(w.dissent),
        }
        for w in windows
    ]


def plex_windows(case: Case) -> list[CandidateWindow]:
    return [CandidateWindow(**w) for w in case.plex]


def cuts_from(reader: Callable[[int, int], Sequence[int]], case: Case) -> list[list]:
    """The saved cut lists of a case, read through ``reader(start_ms, end_ms)``."""
    return [[lo, hi, list(reader(lo, hi))] for lo, hi in cut_windows(case)]
