"""The "To approve" queue: what Reprise is waiting on the owner for, by show and season, and the one-click send.

Everything here is a view over what the store already holds plus a few actions (approve and send the sure ones, send
what the owner approved, decide one suggestion, undo any of them). A decision is saved with the same review and
publication calls the Library uses, so each keeps the checks it has there. Three groups of work wait for the owner,
and only the first can ever be approved in bulk:

* **needs you** and **sure**: a proposal is a card only when ``reviewrules.screen`` says it is a question for the owner
  (a Plex or Reprise skip that covers story, at least two independent sources that are not the AI model agreeing on a
  different stretch than the skip Plex has, a correction of the owner's own skip, or a sure skip an owner lock or
  hold blocks). Everything else is held without a word: it stays with the analysis, is visible on the episode's own
  page and counted in ``_Groups.held`` (an AI-only or single-source guess on a stretch Plex already has, a credits
  skip under 10 s or an intro under 8 s, the refinement of Plex's own skip that Reprise is still learning to apply
  by itself, a partial piece of what the season shows, a sure one Reprise sends by itself). A Medium or Low guess of
  the local model that nothing else backs is not listed either. Each card carries ``rule`` and ``human``, one plain
  sentence on why it needs a person. Plex's own marker is never a card: confirming it would change nothing, and nor is
  a suggestion Plex already serves. Where Plex has no skip of the kind at all, an unsure suggestion is not listed:
  the episode has none until it is sure. Files Plex lists under one episode (a second audio track, a 1080p next to a
  4K) are one card per kind: ``copies`` names the other files, and deciding the card decides them all (see ``decide``).
  A **correction** is one of these too: Reprise's proposal to change a skip the owner already approved (see
  ``corrections``), shown only when an edge differs by more than 5 s or the approval covers story. It shows both
  versions, changes the approval only if the owner approves it, and never reaches Plex by itself.
  A **story item** is the one exception to "Plex's own marker is not a decision": when the story check (see
  ``storyunder``) found that a credits skip Plex serves covers a scene of the story, the episode is listed with the
  reason, the credits skip Reprise would send instead (the stretch between the last story part and a post-credits
  scene when the chapters show one, else its own pick, else another credits skip of Plex's) and never in the bulk
  approval. It stays until Plex stops serving that skip or the owner keeps Plex's skip (which is remembered, and
  undone by ``undo``). Nothing is sent without the owner approving it.
* **ready**: skips the owner approved that Plex does not have yet. A skip Plex already serves exactly is not waiting,
  whether Reprise sent it, an older version of Reprise did, or Plex found it itself.

What Plex serves is read in a few batched calls (one per 40 episodes) each time the queue is built, so a show that is
finished in Plex is never listed as work. When Plex cannot be read nothing is taken out: the episodes stay listed.

Films are not here: the comparisons, the local model's grading and the sender all work on episodes.
"""

from __future__ import annotations

import inspect
import json
import sqlite3
import statistics
import threading
import time
from collections import Counter, defaultdict
from dataclasses import replace

from loguru import logger

from ..markers.publishers import plex_db
from . import chapters, consensus, patterns, plexbackup, queuewatch, reviewrules
from . import corrections as corrections_of
from .consensus import DISPLAY_NAME as CROSS_CHECK_DISPLAY
from .consensus import PATTERN as PATTERN_ROLE
from .consensus import PLEX as PLEX_ROLE
from .consensus import SOURCE_NAME as CROSS_CHECK
from .consensus import VISION as VISION_ROLE
from .identity import one_look
from .localvision import display_names
from .models import (
    AUTO_ACTOR,
    ORIGIN_PLEX,
    SUGGESTION_ORIGINS,
    NothingToPublish,
    ReviewRefused,
    chapter_says_story,
    is_owner_span,
    scene_follows,
)
from .policy import END_MARGIN_MS, OWNER_TAIL_MS, blocked_sentence, end_in_file, owner_blockers, span_limit
from .publishing import owner_sentence, worth_trying_again
from .replay import NEAR_MS
from .report import PLEX_BATCH, TOLERANCE_MS, _hidden_kinds, _pick_show, _protected, read_plex_markers
from .store import RevisionConflict

OWNER = "owner"
KINDS = ("intro", "credits")
KIND_WORD = {"intro": "Intro", "credits": "Credits"}
SURE, NEEDS = "sure", "needs"
CORRECTION_DECISIONS = ("correct", "keep_approval", "revert_correction", "reopen_correction")
# the owner takes Plex's own skip of one kind out of an episode, and the answers around it (see ``_decide_removal``)
REMOVAL_DECISIONS = ("remove", "restore_plex_skip", "accept_plex_skip", "reopen_plex_skip")
MIN_CREDITS_MS = 10_000  # credits shorter than this are never sent by Reprise, so a Plex marker like that is suspect
SAME_MS = (
    2000  # a suggestion this close to what Plex serves is not worth a decision: nobody would notice the difference
)
BIG_MOVE_MS = 30000  # a skip that moves this far from Plex's is worth a look before it is sent
NOTHING_TO_SEND = "Plex already has these skips. Nothing to send."
STORY_CHECK = "Reprise's story check"
TALK_CHECK = "Reprise's talk check"


# ── words ────────────────────────────────────────────────────────────────────────────────────────────────────────


def _secs(ms):
    """``12 s``, ``1 min 5 s``: whole seconds, for a plain sentence."""
    total = round(abs(ms) / 1000)
    if total < 60:
        return f"{total} s"
    minutes, rest = divmod(total, 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def _count(number, noun):
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


def _transient(exc):
    """True for a failure that says nothing about the episode: Plex or its database was busy or unreachable."""
    return isinstance(exc, OSError | sqlite3.OperationalError)


def season_label(season):
    return "Specials" if season == 0 else f"Season {season}" if season is not None else "Episodes"


def episode_label(meta):
    season, episode = meta.get("season"), meta.get("episode")
    if isinstance(season, int) and isinstance(episode, int):
        return f"S{season:02d}E{episode:02d}"
    return str(meta.get("title") or "an episode")


# ── what is waiting ──────────────────────────────────────────────────────────────────────────────────────────────


def _current(result):
    return bool(result) and result.analysis_status == "complete" and result.freshness == "current"


def _grades(evidence):
    """``{evidence id: rating}``: the cross-check's rating of its own suggestion, else the local model's ("high",
    "medium", "low"); nothing for any other source."""
    return {
        e.id: (e.metrics.get("consensus") or e.metrics.get("local_model") or {}).get("confidence") for e in evidence
    }


def _grade(r, grades):
    """The rating of a suggestion (see ``_grades``), None for a source that gives none."""
    return next((grades[e] for e in r.evidence_ids if grades.get(e)), None)


def _rank(r, sure_ids, grade, medium):
    """How much a candidate deserves to be the one shown for its kind: lower first."""
    if r.id in sure_ids:
        return 0
    if r.origin not in SUGGESTION_ORIGINS or r.suggested_by == (CROSS_CHECK,):
        return 1  # Reprise confirmed it by comparing episodes, or sources agree on all of it (the longer span first)
    if grade == medium:
        return 2
    return 3 if grade is None else 4  # chapter marks and online databases, then a Low guess


def _brief(text, limit=240):
    """The reason as whole sentences: one cut mid-word reads as a fault on the review card."""
    if len(text) <= limit:
        return text
    end = text.rfind(". ", 0, limit)
    return text[: end + 1] if end > 0 else text[: limit - 1].rstrip() + "…"


def _decisions(version_id, meta, result, duration_ms, flags=(), marks=(), removed=frozenset(), asked=()):
    """The decisions one analysis leaves for the owner, one per kind: ``[item]``. See the module docstring. ``flags`` are
    the credits skips of Plex's found to cover story (``store.story_under_open``); ``marks`` the file's chapters as the
    cross-check kept them (``store.chapters_of``). ``removed`` are the kinds whose skip the owner took out of Plex: they
    are the owner's answer ("no skip here"), so nothing is asked about them again (see ``_redetected``). ``asked`` are the
    skips of Plex's with talk all through them (``store.talk_asked_open``)."""
    if not _current(result):
        return []
    from .localvision import MEDIUM
    from .localvision import SOURCE_NAME as LOCAL_MODEL
    from .service import confident_picks

    sure_ids = {r.id for r in confident_picks(result.ranges, result.evidence)}
    owned = {r.kind for r in result.ranges if is_owner_span(r) and r.review_status == "approved"} | set(removed)
    grades = _grades(result.evidence)
    why = {e.id: e.reason for e in result.evidence if e.reason}
    checks = {e.id: e.metrics["consensus"] for e in result.evidence if e.metrics.get("consensus")}
    by_kind = defaultdict(list)
    for r in result.ranges:
        if (
            r.action == "skip"
            and r.review_status == "proposed"
            and r.kind in KINDS
            and r.kind not in owned
            and r.origin != ORIGIN_PLEX
            and not (r.id not in sure_ids and r.suggested_by == (LOCAL_MODEL,))  # a guess nothing else backs
        ):
            by_kind[r.kind].append(r)
    items = []
    for kind in KINDS:
        candidates = by_kind.get(kind)
        if not candidates:
            continue
        best = min(
            candidates, key=lambda r: (_rank(r, sure_ids, _grade(r, grades), MEDIUM), r.start_ms - r.end_ms, r.id)
        )
        grade = _grade(best, grades)
        check = next((checks[e] for e in best.evidence_ids if e in checks), {})
        items.append(
            {
                "media_version_id": version_id,
                "episode": meta.get("episode"),
                "title": meta.get("title", ""),
                "label": episode_label(meta),
                "kind": kind,
                "bucket": SURE if best.id in sure_ids else NEEDS,
                "start_ms": best.start_ms,
                "end_ms": best.end_ms,
                "duration_ms": duration_ms,
                "how_sure": "confirmed" if best.origin not in SUGGESTION_ORIGINS else grade,
                "source": " and ".join(
                    CROSS_CHECK_DISPLAY if name == CROSS_CHECK else display_names((name,)) for name in best.suggested_by
                )
                or "Reprise",
                "reason": _brief(best.reason or next((why[e] for e in best.evidence_ids if e in why), "")),
                "agreement": [display_names((s["name"],)) for s in check.get("signals", ())],
                "dissent": [display_names((s["name"],)) for s in check.get("dissent", ())],
                "range_ids": [r.id for r in candidates],
                "revision": result.result_revision,
                # what ``reviewrules.screen`` reads, dropped before the item leaves ``_scan``
                "_support": _support(best, check),
                "_sources": _independent(best, check),
                "_compared": bool(check.get("compared")) or (not check and best.origin not in SUGGESTION_ORIGINS),
                "_ai": best.suggested_by == (LOCAL_MODEL,),
                "_blocked": bool(owner_blockers(result.ranges, best)),
                "_keeps": [
                    (r.start_ms, r.end_ms)
                    for r in result.ranges
                    if r.action == "keep" and r.review_status != "rejected" and _protected(r)
                ],
            }
        )
    items = _story_items(version_id, meta, result, duration_ms, flags, items, owned, marks)
    return _talk_items(version_id, meta, result, duration_ms, asked, items, owned)


def _stamp(ms):
    """``24:37`` or ``1:02:03``: where in the episode, for a plain sentence."""
    seconds = int(ms // 1000)
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _story_items(version_id, meta, result, duration_ms, flags, items, owned, marks=()):
    """``items`` with the question about Plex's credits skip that covers story, when there is one: Plex's own markers
    are never a decision, but one that Reprise found (see ``storyunder``) to cut story is. The question is the episode's
    credits item (Reprise's own suggestion when it has one, else the other credits skip of Plex's, else the one that cuts
    story), with the reason first, and it stays until Plex no longer serves that skip or the owner answers. Nothing is
    ever sent without the owner approving it."""
    if "credits" in owned:
        return items
    spans = {
        (f["start_ms"], f["end_ms"]): f for f in flags if f["kind"] == "credits" and f["duration_ms"] == duration_ms
    }
    ranges = [r for r in result.ranges if r.action == "skip" and r.kind == "credits" and r.review_status == "proposed"]
    covering = sorted(
        (r for r in ranges if r.origin == ORIGIN_PLEX and (r.start_ms, r.end_ms) in spans), key=lambda r: r.start_ms
    )
    if not covering:
        return items
    flag = spans[(covering[0].start_ms, covering[0].end_ms)]
    if flag["from_ms"] is None:
        reason = (
            f"Plex's credits skip covers a story scene ({_stamp(covering[0].start_ms)} to {_stamp(covering[0].end_ms)}). "
            "Skipping it would cut story."
        )
    else:
        reason = f"Plex's credits skip runs over a story scene that starts at {_stamp(flag['from_ms'])}. Skipping it would cut story."
    story = {"start_ms": covering[0].start_ms, "end_ms": covering[0].end_ms}
    own = next((i for i in items if i["kind"] == "credits"), None)
    if own is not None:
        own["story"] = story
        own["rule"], own["human"] = reviewrules.STORY, reviewrules.WHY[reviewrules.STORY]
        own["bucket"] = NEEDS  # never in the bulk approval of the sure ones: the owner reads why first
        own["reason"] = _brief(f"{reason} {own['reason']}".strip())
        return items
    others = [r for r in ranges if (r.start_ms, r.end_ms) not in spans and r.end_ms - r.start_ms >= MIN_CREDITS_MS]
    gap = chapters.credits_gap(marks, duration_ms) if marks else None
    if gap is not None:
        # the chapters read story, credits, then a post-credits scene (an Epilogue, a Part C): the credits are that whole
        # chapter, its own start and its own end, wherever Plex's marker or markers sit
        start, end = gap
        tail = "Approving replaces Plex's credits skips with the credits chapter alone, so the story scenes stay."
    elif others:
        best = max(others, key=lambda r: (r.end_ms, r.end_ms - r.start_ms))
        start, end, tail = (
            best.start_ms,
            best.end_ms,
            "Approving and sending replaces every credits skip Plex has here with the one shown, so the skip over the story goes.",
        )
    elif flag["from_ms"] is not None and flag["from_ms"] - covering[0].start_ms >= MIN_CREDITS_MS:
        start, end = covering[0].start_ms, flag["from_ms"]
        tail = "Approving ends the credits skip where the story starts."
    else:
        start, end, tail = covering[0].start_ms, covering[0].end_ms, "Reprise has no other credits skip to offer here."
    return [
        *items,
        {
            "media_version_id": version_id,
            "episode": meta.get("episode"),
            "title": meta.get("title", ""),
            "label": episode_label(meta),
            "kind": "credits",
            "bucket": NEEDS,
            "start_ms": start,
            "end_ms": end,
            "duration_ms": duration_ms,
            "how_sure": None,
            "source": STORY_CHECK,
            "reason": f"{reason} {tail}".strip(),
            "agreement": [],
            "dissent": [],
            "range_ids": [r.id for r in covering],
            "revision": result.result_revision,
            "story": story,
            "rule": reviewrules.STORY,
            "human": reviewrules.WHY[reviewrules.STORY],
        },
    ]


def _independent(best, check):
    """The stretches of the independent sources behind a suggestion that are not the AI model and not Plex's own marker
    (the file's chapters, each online database, and the comparison with other episodes, at the suggestion's own
    stretch): what ``reviewrules.Proposal.sources`` is made of. A skip the comparison confirmed on its own is one."""
    if not check:
        return [] if best.origin in SUGGESTION_ORIGINS else [(best.start_ms, best.end_ms)]
    found = [
        (s["start_ms"], s["end_ms"])
        for s in check.get("signals", ())
        if s.get("role") not in (PLEX_ROLE, VISION_ROLE, PATTERN_ROLE)
    ]
    if check.get("compared"):
        found.append((best.start_ms, best.end_ms))
    return found


def _support(best, check):
    """How many independent sources stand behind a suggestion: those that agree in the cross-check other than Plex's
    own marker (which is what a suggestion is set against, not evidence against it), plus the comparison with other
    episodes. A span Reprise confirmed itself found the same picture and the same sound: two. The show's pattern (what
    the owner's other episodes have in common) is not a source: it only backs a reading."""
    if check:
        return sum(1 for s in check.get("signals", ()) if s.get("role") not in (PLEX_ROLE, PATTERN_ROLE)) + bool(
            check.get("compared")
        )
    return 1 if best.origin in SUGGESTION_ORIGINS else 2


def _corrections(version_id, meta, result, duration_ms, rows):
    """The corrections waiting for this episode's owner, as review items with the approval they would replace under
    ``approved``. One that no longer fits the approval (the owner moved it, or it was taken back) or that a scene the
    owner protects now blocks is not shown."""
    if not _current(result):
        return []
    items = []
    for row in rows:
        owned = [
            r for r in result.ranges if is_owner_span(r) and r.review_status == "approved" and r.kind == row["kind"]
        ]
        if len(owned) != 1 or (owned[0].start_ms, owned[0].end_ms) != (row["approved_start"], row["approved_end"]):
            continue
        if owner_blockers(result.ranges, replace(owned[0], start_ms=row["start_ms"], end_ms=row["end_ms"])):
            continue
        if not (
            row["reason"].startswith(corrections_of.MANUAL_PREFIX)  # asked for by the owner or an agent: always shown
            or corrections_of.STORY_NOTE in row["reason"]
            or reviewrules.correction_wanted(
                (row["approved_start"], row["approved_end"]),
                (row["start_ms"], row["end_ms"]),
                sources=reviewrules.REFINE_MIN_SOURCES,
            )
        ):
            continue  # two independent sources, and an edge more than 5 s off, or story: else the approval stands
        items.append(
            {
                "media_version_id": version_id,
                "episode": meta.get("episode"),
                "title": meta.get("title", ""),
                "label": episode_label(meta),
                "kind": row["kind"],
                "bucket": NEEDS,
                "type": "correction",
                "rule": reviewrules.CORRECTION,
                "human": reviewrules.WHY[reviewrules.CORRECTION],
                "start_ms": row["start_ms"],
                "end_ms": row["end_ms"],
                "approved": {"start_ms": row["approved_start"], "end_ms": row["approved_end"]},
                "duration_ms": duration_ms,
                "how_sure": "correction",
                "source": row["source"],
                "reason": row["reason"],
                "agreement": [],
                "dissent": [],
                "range_ids": [],
                "revision": result.result_revision,
            }
        )
    return items


def _joined(pieces):
    """The skips these approved pieces make, as Plex holds them: pieces of one kind that touch exactly are one skip."""
    skips = []
    for piece in pieces:
        if piece.kind not in KINDS:
            continue
        prior = next((s for s in reversed(skips) if s["kind"] == piece.kind), None)
        if prior and prior["end_ms"] == piece.start_ms:
            prior["end_ms"] = piece.end_ms
        else:
            skips.append({"kind": piece.kind, "start_ms": piece.start_ms, "end_ms": piece.end_ms})
    return skips


def _ready(service, version_id, meta, result, duration_ms, settled):
    """What the owner approved for this episode that Plex does not have yet, or None. An episode already sent (or sent
    and then undone on purpose) at this very revision has nothing left to send."""
    if not result:
        return None
    state = settled.get(version_id)
    if state and state[1] == result.result_revision:
        return None
    bindings = service._bindings(version_id)
    if not bindings:
        return None
    pieces = service.sendable_ranges(result, bindings[0][0])
    if not pieces:
        return None
    return {
        "media_version_id": version_id,
        "episode": meta.get("episode"),
        "title": meta.get("title", ""),
        "label": episode_label(meta),
        "duration_ms": duration_ms,
        "revision": result.result_revision,
        "skips": _joined(pieces),
    }


def _tv_rows(service):
    """``{version_id: catalogue row}`` for every episode, in library order."""
    rows = {}
    for row in service.store.catalogue():
        if row["metadata"].get("show_title") and row["version_id"] not in rows:
            rows[row["version_id"]] = row
    return rows


class _Groups(defaultdict):
    """What ``_scan`` found, by ``(show, season)``. ``plex`` is what Plex answered while it ran, ``(markers, hidden,
    errors)`` as ``_plex_view`` returns them (None when Plex was not asked)."""

    plex = None
    held: Counter = Counter()  # how many suggestions ``reviewrules`` kept quiet, by rule


def _empty():
    return {SURE: [], NEEDS: [], "ready": [], "already": []}


def _is_span(marker, kind, span, duration_ms=0):
    """Whether Plex's ``marker`` is the ``kind`` of skip at ``span`` (``start_ms``, ``end_ms``), to within
    ``TOLERANCE_MS``; the end of a marker past the end of the file counts as the end of the file."""
    end = min(marker["end_ms"], duration_ms) if duration_ms else marker["end_ms"]
    return (
        marker["kind"] == kind
        and abs(marker["start_ms"] - span["start_ms"]) <= TOLERANCE_MS
        and abs(end - span["end_ms"]) <= TOLERANCE_MS
    )


def _held(markers, hidden, skip, bad=(), duration_ms=0):
    """Whether Plex serves exactly this skip right now, and nothing it covers story with (``bad``: the open findings of
    the story check for this episode: the sender replaces every credits marker of an episode, so a skip Plex also has is
    still waiting to be sent while the marker that cuts story is there). An episode Plex did not answer for, or a kind
    its library hides, says nothing."""
    if markers is None or skip["kind"] in hidden:
        return False
    exact = (skip["start_ms"], skip["end_ms"])

    def same(m):
        return exact in (
            (m["start_ms"], m["end_ms"]),
            (m["start_ms"], end_in_file(m["kind"], m["end_ms"], duration_ms)),
        )

    if not any(m["kind"] == skip["kind"] and same(m) for m in markers):
        return False
    return not any(
        not same(m) and _is_span(m, b["kind"], b, b["duration_ms"])
        for m in markers
        for b in bad
        if b["kind"] == skip["kind"]
    )


def _story_gone(markers, hidden, item):
    """Whether Plex no longer serves the skip a story (or talk) item is about, so nothing is left to ask. An episode
    Plex did not answer for, or a kind its library hides, says nothing."""
    if markers is None or item["kind"] in hidden:
        return False
    span = item.get("story") or item["talk"]
    return not any(_is_span(m, item["kind"], span, item["duration_ms"]) for m in markers)


def story_skips_gone(service, skips):
    """Which of ``skips`` (``{version_id: (meta, start_ms, end_ms, duration_ms)}``, Plex credits skips a story question
    is about) Plex no longer serves, so there is nothing to ask. Plex is read once (see ``_story_gone``)."""
    markers, hidden, _ = _plex_view(service, [(version_id, skip[0]) for version_id, skip in skips.items()])
    return {
        version_id
        for version_id, (_, start_ms, end_ms, duration_ms) in skips.items()
        if _story_gone(
            markers.get(version_id),
            hidden.get(version_id, ()),
            {"kind": "credits", "story": {"start_ms": start_ms, "end_ms": end_ms}, "duration_ms": duration_ms},
        )
    }


def _negligible(verdict):
    """Whether Plex already serves this skip to within ``SAME_MS`` (see ``_compare``)."""
    if verdict["change"] == "same":
        return True
    return verdict["change"] == "moved" and max(abs(verdict["start_delta_ms"]), abs(verdict["end_delta_ms"])) <= SAME_MS


def _superseded(item, markers, hidden, written):
    """Whether a suggestion nobody is sure of describes a skip that was sent for this episode and that Plex still serves
    exactly, to within ``NEAR_MS``: the sent skip stands, so deciding on the suggestion would change nothing."""
    return any(
        kind == item["kind"]
        and abs(start - item["start_ms"]) <= NEAR_MS
        and abs(end - item["end_ms"]) <= NEAR_MS
        and _held(markers, hidden, {"kind": kind, "start_ms": start, "end_ms": end})
        for kind, start, end in written
    )


def _talk_items(version_id, meta, result, duration_ms, asked, items, owned):
    """``items`` with the question about a skip of Plex's that somebody talks under nearly all of (see ``talkunder``):
    there is no stretch of it to move the skip to, so the owner is asked once. The question is the episode's item of that
    kind, with what is said first, and it stays until Plex no longer serves the skip or the owner answers."""
    for ask in asked:
        kind = ask["kind"]
        covering = [
            r
            for r in result.ranges
            if r.kind == kind
            and r.action == "skip"
            and r.origin == ORIGIN_PLEX
            and r.review_status == "proposed"
            and abs(r.start_ms - ask["start_ms"]) <= TOLERANCE_MS
        ]
        if kind in owned or not covering:
            continue
        span = {"start_ms": covering[0].start_ms, "end_ms": covering[0].end_ms}
        word = "opening" if kind == "intro" else kind
        reason = (
            f"Somebody talks under nearly all of Plex's {word} skip (at {_stamp(ask['line_ms'])}: “{ask['line']}”). "
            "Skipping it cuts what is said."
        )
        said = {"talk": span, "rule": reviewrules.TALK, "human": reviewrules.WHY[reviewrules.TALK], "bucket": NEEDS}
        own = next((i for i in items if i["kind"] == kind), None)
        if own is not None:
            own.update(said, reason=_brief(f"{reason} {own['reason']}".strip()))
            continue
        items = [
            *items,
            {
                "media_version_id": version_id,
                "episode": meta.get("episode"),
                "title": meta.get("title", ""),
                "label": episode_label(meta),
                "kind": kind,
                **span,
                "duration_ms": duration_ms,
                "how_sure": None,
                "source": TALK_CHECK,
                "reason": reason,
                "agreement": [],
                "dissent": [],
                "range_ids": [r.id for r in covering],
                "revision": result.result_revision,
                **said,
            },
        ]
    return items


def _overlapping(start, end, spans):
    """Milliseconds of ``[start, end)`` inside ``spans`` (which do not overlap in practice)."""
    return sum(max(0, min(end, b) - max(start, a)) for a, b in spans)


def _prune(service, groups, rows, flags=None, *, screen=True):
    """Take out of ``groups`` what Plex already settles, and return Plex's answer for the rest. A suggestion Plex serves
    to within ``SAME_MS`` is no decision (confirming it would change nothing that matters), nor is one nobody is sure of
    that only restates a skip already sent and still served exactly (``_superseded``); an approved skip Plex serves
    exactly is not waiting to be sent, so its episode moves to ``already``. What Plex cannot answer for stays where it
    is."""
    versions = {
        item["media_version_id"]: rows[item["media_version_id"]]["metadata"]
        for group in groups.values()
        for bucket in (SURE, NEEDS, "ready")
        for item in group[bucket]
    }
    view = _plex_view(service, versions.items()) if versions else ({}, {}, set())
    markers, hidden, _ = view
    unsure = {
        item["media_version_id"] for group in groups.values() for bucket in (SURE, NEEDS) for item in group[bucket]
    }
    written = service.store.written_spans_by_episode(sorted(unsure)) if unsure else {}

    lengths = {}

    def season_ms(item):
        """The owner's approved lengths of this kind in this season's other episodes (for ``reviewrules``)."""
        version_id = item["media_version_id"]
        row = rows[version_id]
        key = (row["server_id"], row["metadata"].get("show_key"), row["metadata"].get("season"), version_id)
        if key not in lengths:
            owned = service.store.owned_answers(
                patterns.show_of(row["server_id"], row["metadata"]), row["metadata"].get("season"), version_id
            )
            lengths[key] = {kind: tuple(e - s for s, e, _ in spans) for kind, spans in owned.items()}
        return lengths[key].get(item["kind"], ())

    def settled(item):
        version_id = item["media_version_id"]
        verdict = _compare(
            item["kind"],
            item["start_ms"],
            item["end_ms"],
            markers.get(version_id),
            hidden.get(version_id, ()),
        )
        # a question about the skip Plex serves is never a restatement of it: it goes when Plex stops serving it
        if item.get("story") or item.get("talk"):
            return _story_gone(markers.get(version_id), hidden.get(version_id, ()), item)
        if item.get("type") == "correction":
            return verdict["change"] == "same"
        if _negligible(verdict):
            return True
        if _superseded(item, markers.get(version_id), hidden.get(version_id, ()), written.get(version_id, ())):
            return item["bucket"] == NEEDS
        if verdict["change"] == "unknown" or not screen:
            return False  # Plex could not be read for this episode: it stays listed as it was
        marker = verdict["plex"]
        duration = item["duration_ms"]
        own = marker is not None and any(
            kind == item["kind"]
            and abs(start - marker["start_ms"]) <= NEAR_MS
            and abs(end - marker["end_ms"]) <= NEAR_MS
            for kind, start, end in written.get(version_id, ())
        )
        proposal = reviewrules.Proposal(
            item["kind"],
            item["start_ms"],
            item["end_ms"],
            duration,
            sure=item["bucket"] == SURE,
            ai_only=item["_ai"],
            compared=item["_compared"],
            compared_only=item["_compared"] and len(item["_sources"]) <= 1,
            sources=tuple(item["_sources"]),
            story=marker is not None
            and _overlapping(
                marker["start_ms"], min(marker["end_ms"], duration) if duration else marker["end_ms"], item["_keeps"]
            )
            > NEAR_MS,
            blocked=item["_blocked"],
            marker=None
            if marker is None
            else (marker["start_ms"], min(marker["end_ms"], duration) if duration else marker["end_ms"]),
            own_marker=own,
            season_ms=season_ms(item),
        )
        answer = reviewrules.screen(proposal)
        if answer.raised:
            item["rule"], item["human"] = answer.rule, reviewrules.WHY[answer.rule]
            if answer.rule == reviewrules.BLOCKED:
                item["bucket"] = NEEDS  # never in the bulk approval: something the owner holds is in the way
            return False
        groups.held[answer.rule] += 1
        return True

    for group in groups.values():
        for bucket in (SURE, NEEDS):
            group[bucket] = [item for item in group[bucket] if not settled(item)]
        waiting = []
        for item in group["ready"]:
            version_id = item["media_version_id"]
            bad = (flags or {}).get(version_id, ())
            left = [
                s
                for s in item["skips"]
                if not _held(markers.get(version_id), hidden.get(version_id, ()), s, bad, item["duration_ms"])
            ]
            if left:
                waiting.append({**item, "skips": left})
            else:
                group["already"].append(item)
        group["ready"] = waiting
    return view


def _scan(service, show=None, season=None, *, plex=True, rows=None, screen=True):
    """Everything waiting, grouped: ``{(show, season): {"sure": [...], "needs": [...], "ready": [...], "already": [...]}}``.
    Only the episodes that hold a proposed or an approved skip are read, then Plex is asked once (in batches) what it
    serves for them and what it already has is taken out (see ``_prune``); ``plex=False`` leaves that out."""
    store, publisher = service.store, service.publisher
    if rows is None:
        rows = _tv_rows(service)

    def wanted(version_id):
        meta = (rows.get(version_id) or {}).get("metadata")
        if not meta:
            return False
        if show is not None and str(meta["show_title"]) != show:
            return False
        return season is None or meta.get("season") == season

    groups = _Groups(_empty)
    groups.held = Counter()
    proposed = {v for v in store.versions_with_skips("proposed") if wanted(v)}
    approved = {v for v in store.versions_with_skips("approved") if wanted(v)}
    settled = publisher.settled_states(sorted(approved)) if publisher is not None and approved else {}
    queued = {q["media_version_id"] for q in publisher.queued_sends()} if publisher is not None and approved else set()
    if approved:  # a one-step change that could not be sent yet goes by itself too
        queued |= {v for change in store.owner_changes() for v in change["data"]["copies"]}
    corrections = store.open_corrections() if approved else {}
    flags = store.story_under_open(sorted(proposed | approved))
    asked = store.talk_asked_open(sorted(proposed))
    marks = store.chapters_of(sorted(proposed))
    removed = store.no_skip(sorted(proposed))
    with one_look():
        loaded = store.read_results(sorted(proposed | approved))
        for version_id in sorted(loaded):
            meta = rows[version_id]["metadata"]
            version, result = loaded[version_id]
            key = (str(meta["show_title"]), meta.get("season"))
            if version_id in proposed:
                for item in _decisions(
                    version_id,
                    meta,
                    result,
                    version.duration_ms,
                    flags.get(version_id, ()),
                    marks.get(version_id, ()),
                    frozenset(removed.get(version_id, ())),
                    asked.get(version_id, ()),
                ):
                    groups[key][item["bucket"]].append(item)
            if version_id in approved:
                if version_id in corrections:
                    groups[key][NEEDS].extend(
                        _corrections(version_id, meta, result, version.duration_ms, corrections[version_id])
                    )
                ready = _ready(service, version_id, meta, result, version.duration_ms, settled)
                if ready:
                    groups[key]["ready"].append({**ready, "queued": version_id in queued})
    for group in groups.values():
        group[SURE].sort(key=lambda i: (i["episode"] or 0, i["kind"]))
        group[NEEDS].sort(key=lambda i: (i["episode"] or 0, i["kind"]))
        group["ready"].sort(key=lambda i: i["episode"] or 0)
    if plex:
        groups.plex = _prune(service, groups, rows, flags, screen=screen)
        _redetected(service, groups, rows, wanted)
    _merge_copies(store, groups)
    for group in groups.values():
        for item in (*group[SURE], *group[NEEDS]):
            for private in [k for k in item if k.startswith("_")]:
                del item[private]
    return groups


def _redetected(service, groups, rows, wanted):
    """The question for a skip Plex serves again after the owner removed it (``remove_plex_skip``): one card for the
    episode and kind, in "needs you", until the owner removes it again, keeps it (``accept_plex_skip``) or Plex stops
    serving it. Reprise never removes it by itself and never sends a skip of that kind there. Reads Plex only for the
    episodes the owner removed a skip from."""
    store = service.store
    removed = {v: kinds for v, kinds in store.no_skip().items() if v in rows and wanted(v)}
    if not removed:
        return
    markers, hidden, errors = groups.plex
    unsent = {f"owner:{change['id']}" for change in store.owner_changes()}  # Plex still holds these: not "again"
    missing = [(v, rows[v]["metadata"]) for v in sorted(removed) if v not in markers]
    if missing:
        found, kinds, problems = _plex_view(service, missing)
        markers.update(found)
        hidden.update(kinds)
        errors |= problems
    loaded = store.read_results(sorted(removed))
    for version_id in sorted(removed):
        if version_id not in loaded or version_id not in markers:
            continue
        version, result = loaded[version_id]
        meta = rows[version_id]["metadata"]
        for kind, record in removed[version_id].items():
            if kind in hidden.get(version_id, ()) or record["change_id"] in unsent:
                continue
            again = [
                m
                for m in markers[version_id]
                if m["kind"] == kind
                and not any(
                    abs(m["start_ms"] - s) <= TOLERANCE_MS and abs(m["end_ms"] - e) <= TOLERANCE_MS
                    for s, e in record["accepted"]
                )
            ]
            if not again:
                continue
            first = min(again, key=lambda m: m["start_ms"])
            where = ", ".join(
                f"{_stamp(m['start_ms'])} to {_stamp(m['end_ms'])}" for m in sorted(again, key=lambda m: m["start_ms"])
            )
            groups[(str(meta["show_title"]), meta.get("season"))][NEEDS].append(
                {
                    "media_version_id": version_id,
                    "episode": meta.get("episode"),
                    "title": meta.get("title", ""),
                    "label": episode_label(meta),
                    "kind": kind,
                    "bucket": NEEDS,
                    "start_ms": first["start_ms"],
                    "end_ms": first["end_ms"],
                    "duration_ms": version.duration_ms,
                    "how_sure": None,
                    "source": "Plex",
                    "reason": f"You removed Plex's {kind} skip here. Plex has a {kind} skip again ({where}). Nothing was changed.",
                    "agreement": [],
                    "dissent": [],
                    "range_ids": [],
                    "revision": result.result_revision,
                    "rule": reviewrules.REDETECTED,
                    "human": reviewrules.WHY[reviewrules.REDETECTED],
                    "redetected": True,
                }
            )
    for group in groups.values():
        group[NEEDS].sort(key=lambda i: (i["episode"] or 0, i["kind"]))


def _merge_copies(store, groups):
    """One card per episode and kind: files Plex lists under one episode (a second audio track, a 1080p next to a 4K) share
    one set of skips, so a card that is there for several of them is shown once, for the copy that needs the owner (else
    the lowest id), with the others named in ``copies``. Deciding it decides them all (see ``decide``)."""
    ids = {i["media_version_id"] for g in groups.values() for bucket in (SURE, NEEDS) for i in g[bucket]}
    keys = store.episode_keys(ids) if ids else {}
    for group in groups.values():
        cards = {}
        for bucket in (NEEDS, SURE):  # a copy the owner has to look at stands for a sure one
            for item in sorted(group[bucket], key=lambda i: i["media_version_id"]):
                key = (keys.get(item["media_version_id"], item["media_version_id"]), item["kind"])
                card = cards.get(key)
                if card is None:
                    cards[key] = {**item, "copies": []}
                    continue
                card["copies"].append(item["media_version_id"])
        group[SURE] = [c for c in cards.values() if c["bucket"] == SURE]
        group[NEEDS] = [c for c in cards.values() if c["bucket"] == NEEDS]
        for bucket in (SURE, NEEDS):
            group[bucket].sort(key=lambda i: (i["episode"] or 0, i["kind"]))


def sending(service):
    """Whether Reprise can send to Plex right now, with the sentence that says why not."""
    publisher = service.publisher
    if publisher is None:
        return {"available": False, "enabled": False, "message": "Sending to Plex is not available on this install."}
    if not publisher.writes_enabled:
        return {
            "available": True,
            "enabled": False,
            "message": "Sending to Plex is turned off. You can still approve; turn it on in Settings, Skips, to send.",
        }
    return {"available": True, "enabled": True, "message": None}


def show_watched(plays, row):
    """``(plays, last viewed)`` of the show of a catalogue ``row``, ``(0, 0)`` when nobody watched it."""
    meta = row["metadata"]
    return plays.get((row["server_id"], str(meta.get("library_id")), str(meta.get("show_key"))), (0, 0))


def _watched(rows, plays, group):
    """``(plays, last viewed)`` of the show a season group belongs to, ``(0, 0)`` when nobody watched it."""
    for bucket in (SURE, NEEDS, "ready"):
        for item in group[bucket]:
            row = rows.get(item["media_version_id"])
            if row:
                return show_watched(plays, row)
    return (0, 0)


def queue(service):
    """The whole queue for the "To approve" page: counts only, from the store and one batched read of what Plex serves
    (so a show that is already finished in Plex is not listed). Seasons are sorted by how much the show is watched (most
    plays first, then the most recently watched), so a short glance covers what matters most; ``items`` is how many
    skips need the owner (an episode with several copies counts once per kind)."""
    rows = _tv_rows(service)
    groups = _scan(service, rows=rows)
    autopilot = getattr(service, "autopilot", None)
    plays = autopilot.state.plays() if autopilot is not None else {}
    seasons = []
    for (show, number), group in groups.items():
        episodes = {i["media_version_id"] for bucket in (SURE, NEEDS, "ready") for i in group[bucket]}
        watched = _watched(rows, plays, group)
        seasons.append(
            {
                "show": show,
                "season": number,
                "label": season_label(number),
                "episodes": len(episodes),
                SURE: len(group[SURE]),
                NEEDS: len(group[NEEDS]),
                "ready": len(group["ready"]),
                "items": len(group[SURE]) + len(group[NEEDS]),  # one card each (``_merge_copies``): the number he sees
                "plays": watched[0],
                "kinds": {k: sum(1 for i in group[SURE] if i["kind"] == k) for k in KINDS},
                "_viewed": watched[1],
            }
        )
    seasons = [s for s in seasons if s[SURE] or s[NEEDS] or s["ready"]]
    seasons.sort(
        key=lambda s: (
            -s["plays"],
            -s["_viewed"],
            -s[NEEDS],
            -s[SURE],
            -s["ready"],
            s["show"].lower(),
            s["season"] or 0,
        )
    )
    for s in seasons:
        del s["_viewed"]
    shows = {}
    for s in seasons:
        shows.setdefault(s["show"], {"show": s["show"], SURE: 0, NEEDS: 0, "ready": 0, "items": 0, "seasons": []})
        entry = shows[s["show"]]
        entry["seasons"].append(s)
        for bucket in (SURE, NEEDS, "ready", "items"):
            entry[bucket] += s[bucket]
    return {
        "shows": list(shows.values()),
        # Every single one in that same order, for the pages that ask one question after the other.
        "cards": [
            {**card, "show": s["show"], "season": s["season"]}
            for s in seasons
            for bucket in (NEEDS, SURE)
            for card in groups[(s["show"], s["season"])][bucket]
        ],
        "totals": {
            SURE: sum(s[SURE] for s in seasons),
            NEEDS: sum(s[NEEDS] for s in seasons),
            "ready": sum(s["ready"] for s in seasons),
            "items": sum(s["items"] for s in seasons),
            "seasons": len(seasons),
        },
        "sending": sending(service),
    }


# ── the list, shown at once ──────────────────────────────────────────────────────────────────────────────────────

SNAPSHOT_FRESH_S = 30.0  # how old the saved list may be before it is worked out again in the background
SNAPSHOT_WAIT_S = 6.0  # after the owner's own change: how long to wait for the new list before showing the old one
SNAPSHOT_RETRY_S = 10.0  # after a refresh failed: how long before the next try


class _QueueView:
    """The "To approve" list, kept so the page never waits for it. Working it out reads every proposed and approved
    skip and asks Plex about them: seconds while an analysis runs in this process. So the last answer is served at
    once, saved in the database (the first visit after a restart is as quick), and worked out again in the background
    when it is older than ``SNAPSHOT_FRESH_S`` or after a change of the owner's own; the page swaps the new list in."""

    def __init__(self):
        self.lock = threading.Lock()
        self.loaded = False
        self.snapshot = None
        self.computed_at = 0.0
        self.generation = 0  # bumped by every change the owner makes: a list worked out before it is already old
        self.fresh_generation = 0
        self.thread = None
        self.failed_at = 0.0


def _view_of(service):
    view = getattr(service, "_queue_view", None)
    if view is None:
        view = service.__dict__.setdefault("_queue_view", _QueueView())
    return view


def invalidate(service):
    """The owner changed something the list shows: the next read starts a new one."""
    view = _view_of(service)
    with view.lock:
        view.generation += 1


def _refresh(service, view, generation):
    """Work the list out and keep it (in memory and in the database). Runs on its own thread, one at a time."""
    try:
        data = queue(service)
        now = time.time()
        text = json.dumps(data)
        with view.lock:
            view.snapshot, view.computed_at = data, now
            view.fresh_generation = generation
        try:
            service.store.save_queue_snapshot(text, now)
        except Exception:
            logger.opt(exception=True).debug("The saved To approve list could not be kept")
    except Exception:
        with view.lock:
            view.failed_at = time.time()
        logger.opt(exception=True).warning("The To approve list could not be refreshed")


def queue_view(service, *, wait_s=SNAPSHOT_WAIT_S):
    """``queue(service)`` without the wait: the last list worked out, with ``as_of`` (when), ``trend`` (how the number
    of skips that need the owner compares with a week ago) and ``refreshing`` (a newer one is on its way: ask again in
    a moment). Only the very first list ever has to be worked out while the page waits.
    ``sending`` is always the current answer, never the saved one."""
    view = _view_of(service)
    with view.lock:
        if not view.loaded:
            view.loaded = True
            saved = service.store.queue_snapshot()
            if saved:
                view.snapshot, view.computed_at = json.loads(saved[0]), saved[1]
                view.fresh_generation = -1  # the saved list is from before this start: it is shown, then replaced
        have = view.snapshot is not None
    if not have:
        _refresh(service, view, view.generation)
        with view.lock:
            if view.snapshot is None:
                raise RuntimeError("The To approve list could not be read")
    deadline = time.monotonic() + wait_s
    while True:
        with view.lock:
            now = time.time()
            owner_changed = view.fresh_generation != view.generation
            old = owner_changed or now - view.computed_at > SNAPSHOT_FRESH_S
            running = view.thread is not None and view.thread.is_alive()
            if old and not running and now - view.failed_at > SNAPSHOT_RETRY_S:
                view.thread = threading.Thread(
                    target=_refresh, args=(service, view, view.generation), name="reprise-queue", daemon=True
                )
                view.thread.start()
                running = True
            thread = view.thread
        # the owner just changed something: the headline must follow the cards, so wait for the list that has the change
        # (a list that was being worked out when it happened is already old: another starts as soon as it ends)
        if not (running and owner_changed and wait_s) or time.monotonic() >= deadline:
            break
        thread.join(max(0.0, deadline - time.monotonic()))
    with view.lock:
        owner_changed = view.fresh_generation != view.generation
        running = view.thread is not None and view.thread.is_alive()
        data = {**view.snapshot, "sending": sending(service), "as_of": view.computed_at}
        data["refreshing"] = bool(owner_changed or running)
    autopilot = getattr(service, "autopilot", None)
    if autopilot is not None and data["totals"].get("items") is not None:
        data["trend"] = queuewatch.trend(queuewatch.history(autopilot.state), data["totals"]["items"], time.time())
    return data


# ── what would change in Plex ────────────────────────────────────────────────────────────────────────────────────


def _closest(markers, kind, start_ms, end_ms):
    """The marker Plex serves for this kind that lines up best with the span, or None."""
    same = [m for m in markers if m["kind"] == kind]
    if not same:
        return None
    return max(
        same, key=lambda m: (min(m["end_ms"], end_ms) - max(m["start_ms"], start_ms), -abs(m["start_ms"] - start_ms))
    )


def _compare(kind, start_ms, end_ms, markers, hidden):
    """How one skip differs from what Plex has: ``{"plex": marker or None, "change": ...}`` where change is one of
    new (Plex has none), same (within a second), moved or unknown (Plex could not be read for it)."""
    if markers is None or kind in hidden:
        return {"plex": None, "change": "unknown"}
    marker = _closest(markers, kind, start_ms, end_ms)
    if marker is None:
        return {"plex": None, "change": "new"}
    start, end = start_ms - marker["start_ms"], end_ms - marker["end_ms"]
    plex = {"start_ms": marker["start_ms"], "end_ms": marker["end_ms"]}
    if abs(start) <= TOLERANCE_MS and abs(end) <= TOLERANCE_MS:
        return {"plex": plex, "change": "same", "start_delta_ms": start, "end_delta_ms": end}
    return {"plex": plex, "change": "moved", "start_delta_ms": start, "end_delta_ms": end}


def _changes(spans):
    """The plain account of what sending these skips does to Plex: ``{"lines": [...], "counts": {...}}``."""
    counts = {"new": 0, "same": 0, "moved": 0, "unknown": 0}
    lines = []
    for kind in KINDS:
        rows = [s for s in spans if s["kind"] == kind]
        if not rows:
            continue
        word = KIND_WORD[kind]
        for row in rows:
            counts[row["change"]] += 1
        new = [r for r in rows if r["change"] == "new"]
        same = [r for r in rows if r["change"] == "same"]
        moved = [r for r in rows if r["change"] == "moved"]
        unknown = [r for r in rows if r["change"] == "unknown"]
        if new:
            lines.append(f"{word} skip is added on {_count(len(new), 'episode')} where Plex has none.")
        for edge, noun in (("start", "starts"), ("end", "ends")):
            shifts = [r[f"{edge}_delta_ms"] for r in moved if abs(r[f"{edge}_delta_ms"]) > TOLERANCE_MS]
            for sign, direction in ((1, "later"), (-1, "earlier")):
                these = [abs(d) for d in shifts if d * sign > 0]
                if these:
                    lines.append(
                        f"{word} skip {noun} about {_secs(statistics.median(these))} {direction} "
                        f"on {_count(len(these), 'episode')}."
                    )
        if same:
            lines.append(f"{word} skip already matches Plex on {_count(len(same), 'episode')}.")
        if unknown:
            lines.append(
                f"Plex could not be read for {_count(len(unknown), 'episode')}, so what changes there is unknown."
            )
        big = [r for r in moved if max(abs(r["start_delta_ms"]), abs(r["end_delta_ms"])) > BIG_MOVE_MS]
        if big:
            lines.append(
                f"{_count(len(big), 'episode')} move by more than {_secs(BIG_MOVE_MS)}: check one before you send."
            )
    return {"lines": lines, "counts": counts}


def _plex_view(service, versions):
    """``(markers, hidden, errors)`` for these ``(version_id, meta)`` pairs: the markers Plex serves now per version
    (absent when Plex did not return that episode), the marker kinds each library hides, and why Plex could not be read."""
    entries = []
    for version_id, meta in versions:
        bindings = service._bindings(version_id)
        if bindings:
            identity, server_id, _ = bindings[0]
            entries.append((version_id, server_id, identity.rating_key, str(meta.get("library_id", ""))))
    markers, hidden, errors = {}, {}, set()
    for server_id in dict.fromkeys(e[1] for e in entries):
        group = [e for e in entries if e[1] == server_id]
        server = service.registry.get(server_id)
        if server is None:
            errors.add("Plex is not connected")
            continue
        found, error = {}, None
        keys = [e[2] for e in group]
        for start in range(0, len(keys), PLEX_BATCH):  # a Plex that does not answer is asked once, not once per batch
            part, error = read_plex_markers(server, keys[start : start + PLEX_BATCH])
            found.update(part)
            if error:
                break
        if error:
            errors.add(error)
        kinds = {library: _hidden_kinds(server, library) for library in {e[3] for e in group}}
        for version_id, _, rating_key, library in group:
            hidden[version_id] = kinds[library]
            if rating_key in found:
                markers[version_id] = found[rating_key]
    return markers, hidden, errors


def season_plan(service, show, season):
    """One season in detail: the sure ones, the ones that need the owner and the ones ready to send, each set against
    what Plex has now, and the plain account of what sending would change. Reads Plex (and only reads)."""
    rows = _tv_rows(service)
    titles = sorted({str(r["metadata"]["show_title"]) for r in rows.values()})
    title = _pick_show(titles, show)
    groups = _scan(service, title, season, rows=rows)
    group = groups.get((title, season)) or _empty()
    versions = {}
    for bucket in (SURE, NEEDS, "ready"):
        for item in group[bucket]:
            versions[item["media_version_id"]] = rows[item["media_version_id"]]["metadata"]
    markers, hidden, errors = groups.plex
    for bucket in (SURE, NEEDS):
        for item in group[bucket]:
            version_id = item["media_version_id"]
            item.update(
                _compare(
                    item["kind"], item["start_ms"], item["end_ms"], markers.get(version_id), hidden.get(version_id, ())
                )
            )
            # what "Remove Plex's skip" would take out: every marker of this kind Plex serves now (none when Plex could
            # not be read for the episode or its library hides the kind)
            item["plex_markers"] = [
                {"start_ms": m["start_ms"], "end_ms": m["end_ms"]}
                for m in sorted(markers.get(version_id) or (), key=lambda m: (m["start_ms"], m["end_ms"]))
                if m["kind"] == item["kind"] and item["kind"] not in hidden.get(version_id, ())
            ]
    ready_spans = []
    for item in group["ready"]:
        version_id = item["media_version_id"]
        for skip in item["skips"]:
            skip.update(
                _compare(
                    skip["kind"], skip["start_ms"], skip["end_ms"], markers.get(version_id), hidden.get(version_id, ())
                )
            )
            ready_spans.append(skip)
    unread = sum(1 for v in versions if v not in markers)
    plex = {
        "status": "unavailable" if versions and unread == len(versions) else "partly" if unread else "read",
        "message": "; ".join(sorted(errors)) or ("Some episodes are not in Plex any more." if unread else None),
    }
    return {
        "show": title,
        "season": season,
        "label": season_label(season),
        SURE: group[SURE],
        NEEDS: group[NEEDS],
        "ready": group["ready"],
        "plex": plex,
        "changes": {SURE: _changes(group[SURE]), "ready": _changes(ready_spans)},
        "sending": sending(service),
    }


# ── deciding one ─────────────────────────────────────────────────────────────────────────────────────────────────


def _hold_edits(ranges):
    """One edit per range that leaves it exactly as it is. A review that carries any edit takes back every approval it
    does not repeat, so a decision has to repeat all of them."""
    return {
        r.id: {
            "range_id": r.id,
            "action": r.action,
            "kind": r.kind,
            "start_ms": r.start_ms,
            "end_ms": r.end_ms,
            "review_status": r.review_status,
            "locked": r.locked,
            "reason": r.reason,
        }
        for r in ranges
    }


def decide(
    service,
    media_version_id,
    expected_revision,
    kind,
    decision,
    *,
    start_ms=None,
    end_ms=None,
    span_id=None,
    range_ids=(),
    copies=None,
    change_id=None,
    scene_follows=False,
    chapter_says_story=False,
):
    """Settle one suggestion. ``skip`` sets the owner's own exact skip at ``start_ms``-``end_ms`` (what the owner saw,
    or moved; ``scene_follows``: the owner said a scene comes after these credits); ``keep`` rejects the suggestions of
    this kind; ``restore`` takes either back (the ``undo`` that every
    answer carries). A correction is settled by ``correct`` (replace the approval with the proposal, or with
    ``start_ms``-``end_ms`` when the owner moved it) or ``keep_approval``; see ``_decide_correction``. Returns the new
    revision and the ``undo`` that reverses exactly this decision.

    Plex keeps one set of skips per episode whichever copy plays (a second audio track, a 1080p next to a 4K), so the
    same answer is given to every other copy of the episode: ``undo["copies"]`` says what each took, and the ``restore``
    that carries it back takes ``copies`` along. ``copies`` is None for a decision made here (it is passed on to the
    other copies) and a list for a ``restore`` (it is taken back on those)."""
    if kind not in KINDS:
        raise ReviewRefused("Only an intro or a credits skip can be decided here.")
    if decision in CORRECTION_DECISIONS:
        return _decide_correction(
            service,
            media_version_id,
            expected_revision,
            kind,
            decision,
            start_ms,
            end_ms,
            scene_follows,
            chapter_says_story,
        )
    if decision in REMOVAL_DECISIONS:
        return _decide_removal(
            service, media_version_id, expected_revision, kind, decision, start_ms, end_ms, change_id
        )
    stored = service.store.get_result(media_version_id)
    if stored is None and (decision != "skip" or service.store.get_media(media_version_id) is None):
        raise KeyError(media_version_id)
    ranges = stored.ranges if stored else ()  # none yet: an episode never analysed still takes the owner's own times
    edits = _hold_edits(ranges)
    by_id = {r.id: r for r in ranges}
    undo = {"decision": "restore", "kind": kind, "span_id": None, "range_ids": []}
    extra = []
    reviewed = True  # whether the decision changes anything in the analysis (answering a story item does not)
    story = _story_ranges(service, media_version_id, stored, kind) if stored else []
    talked = _talk_ranges(service, media_version_id, stored, kind) if stored else []
    reopen = False
    if decision == "skip":
        if type(start_ms) is not int or type(end_ms) is not int or not 0 <= start_ms < end_ms:
            raise ReviewRefused("Say where the skip starts and ends.")
        extra.append(_exact(kind, start_ms, end_ms, scene_follows, chapter_says_story))
        # What this answer replaces, which its undo puts back: the skip the owner had set (one Reprise set by itself is
        # no answer of theirs), or their "no skip here".
        before = _approved_span(stored, kind) if stored else None
        if before is not None and before.id in service.store.person_range_ids(media_version_id):
            undo.update(start_ms=before.start_ms, end_ms=before.end_ms, **_said(before))
        removal = service.store.no_skip([media_version_id]).get(media_version_id, {}).get(kind)
        if removal is not None:
            undo["change_id"] = removal["change_id"]
    elif decision == "keep":
        pending = [
            r.id
            for r in ranges
            if r.action == "skip" and r.kind == kind and r.review_status == "proposed" and r.origin != ORIGIN_PLEX
        ]
        if not pending and not story and not talked:
            raise ReviewRefused("There is nothing left to decide for this one.")
        for rid in pending:
            edits[rid]["review_status"] = "rejected"
        # Plex's own skips are asked about again, never edited
        undo["range_ids"] = [*pending, *dict.fromkeys(r.id for r in (*story, *talked))]
        reviewed = bool(pending)
    elif decision == "restore":
        spans = [by_id[span_id]] if span_id in by_id else []
        if span_id is not None and not spans:
            raise ReviewRefused("That decision no longer exists.")
        for span in spans:
            if not is_owner_span(span) or span.kind != kind:
                raise ReviewRefused("That is not a skip you set.")
            edits[span.id]["review_status"] = "rejected"
        if spans and type(start_ms) is int and type(end_ms) is int:  # the skip it had replaced takes its place again
            extra.append(_exact(kind, start_ms, end_ms, scene_follows, chapter_says_story))
        for rid in range_ids:
            if rid not in by_id or by_id[rid].kind != kind or by_id[rid].action != "skip":
                raise ReviewRefused("That suggestion no longer exists.")
            if by_id[rid].origin == ORIGIN_PLEX:
                reopen = True
            else:
                edits[rid]["review_status"] = "proposed"
        reviewed = bool(spans) or any(by_id[rid].origin != ORIGIN_PLEX for rid in range_ids)
    else:
        raise ReviewRefused("A decision is skip, keep or restore.")
    if reviewed:
        # A person's times (and taking them back) need no analysis; "keep" answers a suggestion, which does.
        saved = service.review(
            media_version_id, expected_revision, [*edits.values(), *extra], OWNER, own_times=decision != "keep"
        )
    elif stored.result_revision != expected_revision:
        raise RevisionConflict("result changed or is not current")
    else:
        saved = stored
    if decision == "restore" and change_id is not None and service.publisher is not None:
        service.publisher.sync_no_skip(change_id)  # the "no skip here" that skip had taken the place of
    if decision == "keep":
        if story:
            service.store.settle_story_under(media_version_id, kind, "kept")
        if talked:
            service.store.settle_talk_asked(media_version_id, kind, "kept")
    elif reopen:
        service.store.settle_story_under(media_version_id, kind, "open")
        service.store.settle_talk_asked(media_version_id, kind, "open")
    answer = {
        "media_version_id": media_version_id,
        "kind": kind,
        "decision": decision,
        "revision": saved.result_revision,
    }
    if decision == "skip":
        made = [r for r in saved.ranges if is_owner_span(r) and r.kind == kind and r.review_status == "approved"]
        undo["span_id"] = made[0].id if made else None
        answer.update(start_ms=start_ms, end_ms=end_ms, span_id=undo["span_id"])
    answer["undo"] = undo
    if decision == "restore":
        for other in copies or ():
            _on_copy(
                service,
                other["media_version_id"],
                kind,
                "restore",
                span_id=other.get("span_id"),
                range_ids=other.get("range_ids", ()),
                start_ms=other.get("start_ms"),
                end_ms=other.get("end_ms"),
                scene_follows=other.get("scene_follows", False),
                chapter_says_story=other.get("chapter_says_story", False),
            )
    elif copies is None:
        undo["copies"] = [
            {
                "media_version_id": other,
                **{
                    key: done[key]
                    for key in ("span_id", "range_ids", "start_ms", "end_ms", "scene_follows", "chapter_says_story")
                    if key in done
                },
            }
            for other in service.store.other_copies(media_version_id)
            if (
                done := _on_copy(
                    service,
                    other,
                    kind,
                    decision,
                    start_ms=start_ms,
                    end_ms=_end_on_copy(service, media_version_id, other, kind, end_ms),
                    scene_follows=scene_follows,
                    chapter_says_story=chapter_says_story,
                )
            )
            is not None
        ]
    return answer


# Every name the ``undo`` of a ``decide`` answer can carry: what ``decide`` takes beside the episode it is about.
UNDO_CARRIES = frozenset(inspect.signature(decide).parameters) - {"service", "media_version_id", "expected_revision"}


def _exact(kind, start_ms, end_ms, said_scene_follows=False, said_over_chapter=False):
    """The review edit that sets an exact skip of the owner's own."""
    edit = {
        "range_id": None,
        "kind": kind,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "review_status": "approved",
        "acknowledge_owner_span": True,
    }
    if said_scene_follows:
        edit["scene_follows"] = True
    if said_over_chapter:
        edit["chapter_says_story"] = True
    return edit


def _said(span):
    """What an undo carries to set ``span`` again beyond its times."""
    said = {"scene_follows": True} if scene_follows(span) else {}
    return {**said, "chapter_says_story": True} if chapter_says_story(span) else said


def _end_on_copy(service, media_version_id, other, kind, end_ms):
    """``end_ms`` of a skip as the ``other`` file of the episode has it. Two encodes of one episode are often a few
    milliseconds apart in length, so credits that run to the end of one run to the end of the other."""
    mine, its = service.store.get_media(media_version_id), service.store.get_media(other)
    if kind != "credits" or end_ms is None or mine is None or its is None:
        return end_ms
    if abs(mine.duration_ms - its.duration_ms) > END_MARGIN_MS or mine.duration_ms - end_ms >= OWNER_TAIL_MS:
        return end_ms
    return its.duration_ms - (mine.duration_ms - end_ms)


def _on_copy(service, media_version_id, kind, decision, **given):
    """The same decision for another copy of the episode, at that copy's own current revision: its ``undo`` entry, or
    None when the copy has nothing to decide (no result yet, nothing left of this kind to keep) or moved on meanwhile.
    A copy that cannot take it never stops the answer for the one the owner clicked."""
    stored = service.store.get_result(media_version_id)
    if stored is None and decision != "skip":
        return None
    revision = stored.result_revision if stored else 0
    try:
        return decide(service, media_version_id, revision, kind, decision, copies=(), **given)["undo"]
    except (ReviewRefused, RevisionConflict, KeyError) as exc:
        logger.info("Copy {} of an episode did not take the same answer: {}", media_version_id[:8], type(exc).__name__)
        return None


def _story_ranges(service, media_version_id, stored, kind):
    """The credits skips of Plex's, still proposed, that the story check found to cover story and the owner has not
    answered (see ``storyunder``)."""
    if kind != "credits":
        return []
    open_spans = {
        (f["start_ms"], f["end_ms"])
        for f in service.store.story_under_open([media_version_id]).get(media_version_id, ())
        if f["kind"] == kind
    }
    return [
        r
        for r in stored.ranges
        if r.origin == ORIGIN_PLEX
        and r.action == "skip"
        and r.kind == kind
        and r.review_status == "proposed"
        and (r.start_ms, r.end_ms) in open_spans
    ]


def _talk_ranges(service, media_version_id, stored, kind):
    """The skips of Plex's, still proposed, with talk all through them that the owner has not answered about."""
    starts = [
        a["start_ms"]
        for a in service.store.talk_asked_open([media_version_id]).get(media_version_id, ())
        if a["kind"] == kind
    ]
    return [
        r
        for r in stored.ranges
        if r.origin == ORIGIN_PLEX
        and r.action == "skip"
        and r.kind == kind
        and r.review_status == "proposed"
        and any(abs(r.start_ms - start) <= TOLERANCE_MS for start in starts)
    ]


def _approved_span(result, kind):
    """The one skip the owner approved for this kind, or None."""
    owned = [r for r in result.ranges if is_owner_span(r) and r.review_status == "approved" and r.kind == kind]
    return owned[0] if len(owned) == 1 else None


def _decide_correction(service, media_version_id, expected_revision, kind, decision, start_ms, end_ms, said, over):
    """Settle a correction (see ``corrections``). ``correct`` replaces the approved skip with the proposal; its undo,
    ``revert_correction``, sets the old approval back exactly and asks again. ``keep_approval`` leaves the approval as
    it is and the same proposal is never made again; its undo, ``reopen_correction``, asks again. Nothing here touches
    the suggestions of the analysis or sends anything to Plex."""
    store, now = service.store, time.time()
    stored = store.get_result(media_version_id)
    if stored is None:
        raise KeyError(media_version_id)
    answer = {"media_version_id": media_version_id, "kind": kind, "decision": decision}
    if decision in ("correct", "keep_approval"):
        row = store.correction(media_version_id, kind)
        approved = _approved_span(stored, kind)
        if (
            row is None
            or approved is None
            or (approved.start_ms, approved.end_ms)
            != (
                row["approved_start"],
                row["approved_end"],
            )
        ):
            raise ReviewRefused("There is nothing left to decide for this one.")
        if decision == "keep_approval":
            if stored.result_revision != expected_revision:
                raise RevisionConflict("result changed or is not current")
            store.settle_correction(media_version_id, kind, row["start_ms"], row["end_ms"], "kept", now)
            return {
                **answer,
                "revision": stored.result_revision,
                "undo": {
                    "decision": "reopen_correction",
                    "kind": kind,
                    "start_ms": row["start_ms"],
                    "end_ms": row["end_ms"],
                },
            }
        if start_ms is None and end_ms is None:
            start_ms, end_ms = row["start_ms"], row["end_ms"]
        saved = decide(
            service,
            media_version_id,
            expected_revision,
            kind,
            "skip",
            start_ms=start_ms,
            end_ms=end_ms,
            # what the owner said about a scene after the credits holds as long as they do not run further into it
            scene_follows=scene_follows(approved) and end_ms <= approved.end_ms,
            chapter_says_story=chapter_says_story(approved)
            and approved.start_ms <= start_ms
            and end_ms <= approved.end_ms,
        )
        store.settle_correction(media_version_id, kind, row["start_ms"], row["end_ms"], "applied", now)
        undo = {
            "decision": "revert_correction",
            "kind": kind,
            "start_ms": approved.start_ms,
            "end_ms": approved.end_ms,
            **_said(approved),
        }
        return {**saved, **answer, "undo": undo}
    if decision == "reopen_correction":
        row = store.correction(media_version_id, kind, "kept", proposed=(start_ms, end_ms))
        if row is None:
            raise ReviewRefused("That decision no longer exists.")
        store.settle_correction(media_version_id, kind, row["start_ms"], row["end_ms"], "open", now)
        return {**answer, "revision": stored.result_revision, "undo": {"decision": "keep_approval", "kind": kind}}
    row = store.correction(media_version_id, kind, "applied", approved=(start_ms, end_ms))
    saved = decide(
        service,
        media_version_id,
        expected_revision,
        kind,
        "skip",
        start_ms=start_ms,
        end_ms=end_ms,
        scene_follows=said,
        chapter_says_story=over,
    )
    undo = {"decision": "correct", "kind": kind}
    if row is not None:
        store.settle_correction(media_version_id, kind, row["start_ms"], row["end_ms"], "open", now)
    return {**saved, **answer, "undo": undo}


def _decide_removal(service, media_version_id, expected_revision, kind, decision, start_ms, end_ms, change_id):
    """The owner's answers about a skip of Plex's they do not want. ``remove`` takes every Plex marker of ``kind`` out
    of the episode, through the same owner publish path as an approval (backup first, journalled, read back after
    writing); its undo, ``restore_plex_skip`` (with the ``change_id``), puts Plex back as it was. ``accept_plex_skip``
    answers the question raised when Plex serves a removed skip again by keeping it (``start_ms``-``end_ms`` is the one
    shown); its undo is ``reopen_plex_skip``. Nothing here teaches the season pattern a skip."""
    store = service.store
    stored = store.get_result(media_version_id)
    if stored is None:
        raise KeyError(media_version_id)
    answer = {"media_version_id": media_version_id, "kind": kind, "decision": decision}
    if decision == "restore_plex_skip":
        if not isinstance(change_id, str) or service.publisher is None:
            raise ReviewRefused("Say which removal to take back.")
        try:
            service.publisher.undo(change_id, OWNER)
        except Exception as exc:
            raise ReviewRefused(_undo_reason(exc)) from exc
        return {**answer, "revision": stored.result_revision, "undo": {"decision": "remove", "kind": kind}}
    if stored.result_revision != expected_revision:
        raise RevisionConflict("result changed or is not current")
    if decision == "remove":
        return {**answer, **_remove_plex_skip(service, media_version_id, stored, kind)}
    if type(start_ms) is not int or type(end_ms) is not int:
        raise ReviewRefused("Say which skip.")
    copies = [media_version_id, *store.other_copies(media_version_id)]
    if decision == "accept_plex_skip":
        if kind not in store.no_skip([media_version_id]).get(media_version_id, {}):
            raise ReviewRefused("There is nothing left to decide for this one.")
        store.accept_no_skip_again(copies, kind, [(start_ms, end_ms)])
        undo = {"decision": "reopen_plex_skip", "kind": kind, "start_ms": start_ms, "end_ms": end_ms}
    else:
        store.reopen_no_skip(copies, kind, [(start_ms, end_ms)])
        undo = {"decision": "accept_plex_skip", "kind": kind, "start_ms": start_ms, "end_ms": end_ms}
    return {**answer, "revision": stored.result_revision, "undo": undo}


def _remove_plex_skip(service, media_version_id, stored, kind):
    """Take Plex's ``kind`` skip off the episode and record the owner's "no skip of this kind here". Refused, with the
    reason in plain words and nothing written to Plex, when sending is off, the owner approved a skip of this kind
    (undo that instead), Plex holds none, or today's backup of Plex's database cannot be made."""
    state = sending(service)
    if not state["enabled"]:
        raise ReviewRefused(state["message"])
    store = service.store
    for version_id in (media_version_id, *store.other_copies(media_version_id)):
        result = stored if version_id == media_version_id else store.get_result(version_id)
        if result is not None and any(
            is_owner_span(r) and r.review_status == "approved" and r.kind == kind for r in result.ranges
        ):
            raise ReviewRefused(f"You approved a {kind} skip for this episode. Undo that first, then remove Plex's.")
    backup = _backup(service, [media_version_id], None)
    status, detail = _send_one(service, media_version_id, remove=(kind,))
    if status != "sent":
        raise ReviewRefused(detail if status != "already" else f"Plex has no {kind} skip here. Nothing to remove.")
    service.publisher.sync_no_skip(detail["id"])
    removed = sorted(
        {(m["start_ms"], m["end_ms"]) for m in detail["before_markers"] if m["type"] == kind and not m["unchanged"]}
    )
    return {
        "revision": stored.result_revision,
        "change_id": detail["id"],
        "removed": [{"start_ms": s, "end_ms": e} for s, e in removed],
        "backup": backup,
        "undo": {"decision": "restore_plex_skip", "kind": kind, "change_id": detail["id"]},
    }


def add_correction(
    service, media_version_id, kind, start_ms, end_ms, note=None, *, source="Added by request", differs_ms=None
):
    """Propose ``start_ms``-``end_ms`` as a correction of the skip the owner approved for ``kind`` (an agent's or the
    owner's own suggestion). The approval stays as it is until the owner approves the correction in "To approve"."""
    if kind not in KINDS:
        raise ReviewRefused("Only an intro or a credits skip can be corrected.")
    if type(start_ms) is not int or type(end_ms) is not int or not 0 <= start_ms < end_ms:
        raise ReviewRefused("Say where the corrected skip starts and ends.")
    if note is not None and (not isinstance(note, str) or len(note) > 300):
        raise ReviewRefused("A note is at most 300 characters.")
    store = service.store
    version, stored = store.get_media(media_version_id), store.get_result(media_version_id)
    if version is None or stored is None:
        raise KeyError(media_version_id)
    if end_ms > version.duration_ms:
        raise ReviewRefused("The skip ends after the episode does.")
    approved = _approved_span(stored, kind)
    if approved is None:
        raise ReviewRefused(
            "You have not approved a skip of this kind for this episode, so there is nothing to correct."
        )
    if max(abs(start_ms - approved.start_ms), abs(end_ms - approved.end_ms)) <= (
        corrections_of.MANUAL_DIFFERS_MS if differs_ms is None else differs_ms
    ):
        raise ReviewRefused("That is the skip you approved already.")
    limit = span_limit(kind, start_ms, end_ms, version.duration_ms, owner=True)
    if limit:
        raise ReviewRefused(limit[0].upper() + limit[1:] + ".")
    blockers = owner_blockers(stored.ranges, replace(approved, start_ms=start_ms, end_ms=end_ms))
    if blockers:
        raise ReviewRefused(blocked_sentence(replace(approved, start_ms=start_ms, end_ms=end_ms), blockers))
    span = (approved.start_ms, approved.end_ms)
    if scene_follows(approved) and end_ms > approved.end_ms:
        raise ReviewRefused("You said a scene follows these credits, so they are not moved further into it.")
    if chapter_says_story(approved) and (start_ms < approved.start_ms or end_ms > approved.end_ms):
        raise ReviewRefused(
            "You set these credits over what the file's chapters call story, so they are not made any wider."
        )
    reason = corrections_of.manual_reason(kind, span, (start_ms, end_ms), note)
    if not store.add_correction(media_version_id, kind, start_ms, end_ms, span, source, reason, time.time()):
        raise ReviewRefused("You kept your approval against this suggestion already.")
    return {
        "media_version_id": media_version_id,
        "kind": kind,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "approved": {"start_ms": span[0], "end_ms": span[1]},
        "reason": reason,
    }


RELOOK_SOURCE = "Looked at again"
RELOOK_DIFFERS_MS = reviewrules.OWNER_EDGE_MS  # more than this of the song must lie outside the approved skip
RELOOK_REACH_MS = 15_000  # a confirmed stretch this close to the skip, or to the one before it, is the same song
RELOOK_NOTE = (
    "Found when Reprise looked at this episode again: the same sound and picture as in other episodes go on there."
)


def _goes_on(start_ms, end_ms, confirmed):
    """``(start, end)`` of an approved skip widened to where the song the comparison ``confirmed`` (its stretches) goes
    on right outside it, or None when it does not by more than ``RELOOK_DIFFERS_MS`` on either side. A comparison often
    confirms only pieces of a song, so what it did not confirm inside the skip says nothing against the skip, and a
    match far from it (the same logo at the end of every file) is something else."""
    pieces = consensus.merged(confirmed)
    if not any(a < end_ms and b > start_ms for a, b in pieces):
        return None
    low, early = start_ms, 0
    for a, b in reversed(pieces):
        if a >= start_ms:
            continue
        if low - min(b, start_ms) > RELOOK_REACH_MS:
            break
        low, early = a, early + min(b, start_ms) - a
    high, late = end_ms, 0
    for a, b in pieces:
        if b <= end_ms:
            continue
        if max(a, end_ms) - high > RELOOK_REACH_MS:
            break
        high, late = b, late + b - max(a, end_ms)
    wider = (low if early > RELOOK_DIFFERS_MS else start_ms, high if late > RELOOK_DIFFERS_MS else end_ms)
    return wider if wider != (start_ms, end_ms) else None


def suggest_corrections(service, media_version_id, draft):
    """Offer a correction where a new analysis (``draft``) shows that the song goes on outside the skip the owner
    approved (see ``_goes_on``). Only what the comparison itself confirmed counts (origin ``detector``), and every
    correction goes through ``add_correction``'s own checks. The approval and the stored result are not touched.
    Returns the kinds it suggested a correction for."""
    suggested = []
    stored = service.store.get_result(media_version_id) if draft.status == "complete" else None
    for kind in KINDS if stored else ():
        approved = _approved_span(stored, kind)
        if approved is None:
            continue
        wider = _goes_on(
            approved.start_ms,
            approved.end_ms,
            [
                (r.start_ms, r.end_ms)
                for r in draft.ranges
                if r.action == "skip" and r.origin == "detector" and r.kind == kind
            ],
        )
        if wider is not None and scene_follows(approved):
            wider = (wider[0], approved.end_ms)  # past that end is the scene the owner keeps
        if wider is None or wider == (approved.start_ms, approved.end_ms) or chapter_says_story(approved):
            continue  # a skip set over a chapter's story is as wide as the owner looked
        try:
            add_correction(
                service,
                media_version_id,
                kind,
                *wider,
                RELOOK_NOTE,
                source=RELOOK_SOURCE,
                differs_ms=RELOOK_DIFFERS_MS,
            )
        except ReviewRefused:
            continue
        suggested.append(kind)
    return suggested


# ── sending ──────────────────────────────────────────────────────────────────────────────────────────────────────


def _owner_spans(result):
    return [r for r in result.ranges if is_owner_span(r) and r.review_status == "approved"]


def _backup(service, versions, now):
    """Make sure today's backup of Plex's database exists before anything is written. Raises ``ReviewRefused`` (with
    the reason, in plain words) when it cannot be made: no backup, no write."""
    config_dir = getattr(service.job_manager, "config_dir", None)
    databases, files = [], []
    for version_id in versions:
        bindings = service._bindings(version_id)
        cfg = service.registry.get_config(bindings[0][1]) if bindings else None
        database = plex_db.PlexMarkerPublisher.db_path_for(cfg) if cfg else None
        if not database or not config_dir:
            raise ReviewRefused(
                "Nothing was sent. Reprise can't see Plex's database folder: check Settings, Expert, Limits."
            )
        if database not in databases:
            databases.append(database)
    created = False
    for database in databases:
        try:
            path, made = plexbackup.ensure_daily_backup(database, plexbackup.backup_dir(config_dir), now=now)
        except plexbackup.BackupFailed as exc:
            raise ReviewRefused(f"Nothing was sent. Reprise could not back up Plex's database first. {exc}") from exc
        except Exception as exc:
            logger.opt(exception=True).warning("The backup of Plex's database failed unexpectedly")
            raise ReviewRefused("Nothing was sent. Plex's database could not be backed up first.") from exc
        created = created or made
        files.append(path)
    return {"created": created, "files": [f.rsplit("/", 1)[-1] for f in files]}


def _send_one(service, version_id, remove=(), restore=None, still=None):
    """Prepare and apply one episode through the publisher, as a manual send does (``remove``: kinds to take out of
    Plex instead, see ``_remove_plex_skip``; ``restore``: an owner's change to take back, see
    ``ReprisePublisher.prepare``; ``still``: see ``ReprisePublisher.apply``). ``(state, detail)``: ``sent`` with
    the change, ``already`` (Plex holds exactly what was approved: nothing to send), ``failed`` with a reason (nothing
    reached Plex and only the owner can fix it), ``later`` with a reason (nothing reached Plex, but Plex's database was
    in the way and the same send may work later), ``unreachable`` (Plex could not be reached) or ``uncertain`` (nobody
    can tell whether Plex took it)."""
    publisher, store = service.publisher, service.store
    result = store.get_result(version_id)
    bindings = service._bindings(version_id)
    if result is None or not bindings:
        return "failed", "It is no longer in the library."
    try:
        change = publisher.prepare(
            version_id, result.result_revision, bindings[0][0], OWNER, remove=remove, restore=restore
        )
    except NothingToPublish as exc:
        return "already", (str(exc) if remove or restore else NOTHING_TO_SEND)
    except Exception as exc:
        if _transient(exc):
            return "unreachable", "Plex could not be reached."
        return ("later" if worth_trying_again(exc) else "failed"), owner_sentence(exc)
    try:
        return "sent", publisher.apply(change["id"], OWNER, still)
    except Exception as exc:
        try:
            settled = publisher.recover(change["id"], OWNER)
        except Exception:
            logger.opt(exception=True).warning("Reprise could not tell whether a change reached Plex")
            return "uncertain", "Reprise can't tell whether Plex took it. Check it in the Library."
        if settled["state"] == "applied":
            return "sent", settled
        if settled["state"] in ("prepared", "not_applied"):
            if settled["state"] == "prepared":
                try:
                    publisher.abandon(change["id"], OWNER)
                except Exception:
                    logger.opt(exception=True).warning("Reprise could not close a change that never started")
            if _transient(exc):
                return "unreachable", "Plex could not be reached."
            return ("later" if worth_trying_again(exc) else "failed"), owner_sentence(exc)
        return "uncertain", "Reprise can't tell whether Plex took it. Check it in the Library."


def _kept(why):
    """The sentence for an approval that stays approved and that Reprise will send again by itself: it says what held
    it up (``why`` is the refusal's own sentence)."""
    why = why.removeprefix("Nothing was sent. ").removesuffix("Nothing was sent.").strip()
    why = why if why.endswith((".", "!", "?")) else why + "."
    return f"Saved, not sent yet. {why} Reprise will send it to Plex by itself as soon as it can."


def _episode(rows, version_id):
    row = rows.get(version_id)
    if row is None:  # an id the caller named that is no longer an episode of the library
        return {"media_version_id": version_id, "episode": None, "label": "an episode"}
    meta = row["metadata"]
    return {"media_version_id": version_id, "episode": meta.get("episode"), "label": episode_label(meta)}


def send(service, show, season, scope, *, to_plex=True, now=None, only=None):
    """Approve and send one season. ``scope`` ``sure`` first approves the season's sure ones (and only those) as the
    owner's own exact skips; ``approved`` takes what the owner already approved. With ``to_plex`` they are then sent:
    Plex's database is backed up first (no backup, no write) and every change goes through the publisher's own checks,
    one episode at a time. Without it (sending is off) the sure ones are only approved. ``only`` (episode ids) limits
    all of this to those episodes: any other is never touched, and one of them that is not sure any more is reported
    in ``failed``. Returns what was approved, sent and left, with the ids ``undo`` needs. ``already`` lists the
    episodes where Plex holds exactly what was approved (nothing to send, not a failure); when that is all there was,
    ``message`` says so in plain words."""
    state = sending(service)
    if to_plex and not state["enabled"]:
        raise ReviewRefused(state["message"])
    if scope not in ("sure", "approved") or (scope == "approved" and not to_plex):
        raise ReviewRefused("Say whether to approve the sure ones or to send the ones you approved.")
    rows = _tv_rows(service)
    title = _pick_show(sorted({str(r["metadata"]["show_title"]) for r in rows.values()}), show)
    group = _scan(service, title, season, screen=False).get((title, season)) or _empty()
    wanted = None if only is None else set(only)
    if wanted is not None and scope == "sure":  # a card stands for every copy of its episode (see ``_merge_copies``)
        wanted |= {c for i in group[SURE] if i["media_version_id"] in wanted for c in i["copies"]}
    ids = {i["media_version_id"] for i in group[SURE if scope == "sure" else "ready"]}
    todo = sorted(ids if wanted is None else ids & wanted, key=lambda v: (rows[v]["metadata"].get("episode") or 0, v))
    already = []
    if scope == "approved":  # approved earlier, and Plex serves exactly that now: the scan took them out of the queue
        already = [
            {**_episode(rows, i["media_version_id"]), "kinds": sorted({s["kind"] for s in i["skips"]})}
            for i in group["already"]
            if wanted is None or i["media_version_id"] in wanted
        ]
    if not todo and not already:
        raise ReviewRefused(
            "There is nothing sure left to approve in this season."
            if scope == "sure"
            else "Nothing in this season is waiting to be sent."
        )
    if scope == "approved" and todo:
        todo = _one_unit(service, todo)
    try:
        backup = _backup(service, todo, now) if to_plex and todo else None
    except ReviewRefused as refused:
        if scope == "approved":  # already approved: it stays approved and is sent by itself once the backup works
            for version_id in todo:
                service.publisher.queue_send(version_id, str(refused), now)
            raise ReviewRefused(_kept(str(refused))) from refused
        raise
    approved, failed, spans_of = [], [], {}
    if scope == "sure":
        outcome = service.approve_confident(title, season, only=wanted)
        failed = [{**_episode(rows, s["id"]), "reason": s["reason"]} for s in outcome["skipped"]]
        kinds_of = {}
        for entry in outcome["approved"]:
            kinds_of.setdefault(entry["id"], set()).add(entry["kind"])
        for version_id, kinds in kinds_of.items():
            after = service.store.get_result(version_id)
            spans_of[version_id] = [r.id for r in _owner_spans(after) if r.kind in kinds] if after else []
            approved.append({**_episode(rows, version_id), "kinds": sorted(kinds), "span_ids": spans_of[version_id]})
        todo = [version_id for version_id in todo if version_id in kinds_of]
    else:
        kinds_of = {i["media_version_id"]: {s["kind"] for s in i["skips"]} for i in group["ready"]}
    sent, stopped = [], None
    for number, version_id in enumerate(todo if to_plex else ()):
        status, detail = _send_one(service, version_id)
        if status == "sent":
            sent.append(
                {
                    **_episode(rows, version_id),
                    "kinds": sorted(kinds_of.get(version_id, ())),
                    "change_id": detail["id"],
                    "span_ids": spans_of.get(version_id, []),
                }
            )
            continue
        if status == "already":
            already.append({**_episode(rows, version_id), "kinds": sorted(kinds_of.get(version_id, ()))})
            continue
        if status in ("later", "unreachable"):  # approved and kept; Reprise sends it again by itself
            service.publisher.queue_send(version_id, detail, now)
            failed.append({**_episode(rows, version_id), "reason": _kept(detail), "queued": True})
        else:
            failed.append({**_episode(rows, version_id), "reason": detail})
        if status in ("unreachable", "uncertain"):
            stopped = detail
            for v in todo[number + 1 :]:
                if status == "unreachable":
                    service.publisher.queue_send(v, detail, now)
                    failed.append({**_episode(rows, v), "reason": _kept(detail), "queued": True})
                else:
                    failed.append({**_episode(rows, v), "reason": "Not tried: sending stopped before it."})
            break
    return {
        "show": title,
        "season": season,
        "scope": scope,
        "approved": approved,
        "sent": sent,
        "failed": failed,
        "already": already,
        "stopped": stopped,
        "backup": backup,
        "message": NOTHING_TO_SEND if already and not (approved or sent or failed) else None,
    }


def _one_unit(service, todo):
    """``todo`` with every episode's copies made to agree first, and each episode once. Plex serves one set of skips for
    the episode whichever copy plays (a second audio track, a 1080p next to a 4K) and a send refuses when its copies
    disagree, so an approval given to one copy before decisions were shared (see ``decide``) is given to the copies that
    have none of that kind. A copy that holds its own approval of the kind is the owner's other answer and is left."""
    kept, seen = [], set()
    for version_id in todo:
        if version_id in seen:
            continue
        seen |= {version_id, *service.store.other_copies(version_id)}
        kept.append(version_id)
        stored = service.store.get_result(version_id)
        for span in _owner_spans(stored) if stored else ():
            if span.review_status != "approved":
                continue
            for other in service.store.other_copies(version_id):
                theirs = service.store.get_result(other)
                if theirs is not None and not any(
                    r.kind == span.kind and r.review_status == "approved" for r in _owner_spans(theirs)
                ):
                    end = _end_on_copy(service, version_id, other, span.kind, span.end_ms)
                    _on_copy(service, other, span.kind, "skip", start_ms=span.start_ms, end_ms=end)
    return kept


def undo(service, changes):
    """Take back what ``send`` did. ``changes`` is the ``sent`` entries it returned (Plex gets the markers it had
    before and the approval the click made is withdrawn so they wait again) or its ``approved`` entries when nothing
    was sent (only the approval is withdrawn). An episode that cannot be put back is reported and left alone."""
    publisher = service.publisher
    if publisher is None and any(change.get("change_id") for change in changes):
        raise ReviewRefused("Sending to Plex is not available on this install.")
    restored, failed = [], []
    for change in reversed(changes):  # newest first: each change's undo expects Plex as that change left it
        version_id, change_id = change["media_version_id"], change.get("change_id")
        label = change.get("label") or "an episode"
        if change_id:
            try:
                publisher.undo(change_id, OWNER)
            except Exception as exc:
                failed.append({"media_version_id": version_id, "label": label, "reason": _undo_reason(exc)})
                continue
        withdrawn = True
        for span_id in change.get("span_ids", []):
            stored = service.store.get_result(version_id)
            span = next((r for r in (stored.ranges if stored else ()) if r.id == span_id), None)
            if span is None or span.review_status != "approved":
                continue
            try:
                decide(service, version_id, stored.result_revision, span.kind, "restore", span_id=span_id)
            except Exception as exc:
                logger.warning("Reprise could not withdraw an approval after an undo: {}", exc)
                withdrawn = False
        restored.append({"media_version_id": version_id, "label": label, "withdrawn": withdrawn})
    restored.reverse()
    failed.reverse()
    return {"restored": restored, "failed": failed}


def _undo_reason(exc):
    if _transient(exc):
        return "Plex could not be reached."
    return owner_sentence(exc)


# ── what Reprise sent by itself ──────────────────────────────────────────────────────────────────────────────────


def automatic_sends(service, *, since=None, limit=50, exclude=()):
    """``[(change_id, media_version_id, sent_at, kinds, span_ids)]`` of what Reprise sent to Plex by itself that is still
    in Plex, newest first (``recent_automatic`` says what each of them is)."""
    if service.publisher is None:
        return []
    sql = "SELECT id,media_version_id,updated_at FROM reprise_publication_changes WHERE state='applied' AND actor=?"
    args = [AUTO_ACTOR]
    if since is not None:
        sql += " AND updated_at>=?"
        args.append(since)
    # What a send wrote never changes, and its record is a hundred kilobytes: each is read once.
    known = service.__dict__.setdefault("_automatic_sends", {})
    with service.store.marker_store._reading() as conn:
        rows = conn.execute(sql + " ORDER BY updated_at DESC,rowid DESC LIMIT ?", (*args, limit)).fetchall()
        rows = [row for row in rows if row["id"] not in exclude]
        for row in rows:
            if row["id"] not in known:
                known[row["id"]] = _what_was_sent(conn, row["id"], row["media_version_id"])
    return [(row["id"], row["media_version_id"], row["updated_at"], *known[row["id"]]) for row in rows]


def recent_automatic(service, *, since=None, limit=50, exclude=()):
    """What Reprise sent to Plex by itself that is still in Plex, newest first: ``[entry]`` for each applied change the
    journal names Reprise as the actor of (a later undo takes it out of the list). ``since`` is the earliest ``sent_at``
    (seconds since 1970), ``limit`` the most entries. An entry is ``{"change_id", "media_version_id", "show", "season",
    "episode", "label", "kinds", "sent_at", "span_ids", "origin"}``. ``span_ids`` are the exact skips to withdraw when
    the change is undone (what ``undo`` takes along with ``change_id``): the ones Reprise set from the local model's
    suggestions (``origin`` ``local_model``), none for a skip the detector confirmed (``origin`` ``sure``). ``exclude``
    holds change ids to leave out."""
    sends = automatic_sends(service, since=since, limit=limit, exclude=exclude)
    where = service.store.places({version_id for _, version_id, *_ in sends})
    found = []
    for change_id, version_id, sent_at, kinds, spans in sends:
        meta = where[version_id][2] if version_id in where else {}
        found.append(
            {
                "change_id": change_id,
                "media_version_id": version_id,
                "show": meta.get("show_title"),
                "season": meta.get("season"),
                "episode": meta.get("episode"),
                "label": episode_label(meta),
                "kinds": kinds,
                "sent_at": sent_at,
                "span_ids": spans,
                "origin": "local_model" if spans else "sure",
            }
        )
    return found


def _what_was_sent(conn, change_id, version_id):
    """``(kinds in their usual order, ids of the exact skips of Reprise's own among them)`` of one automatic send."""
    row = conn.execute(
        "SELECT json_extract(payload,'$.projection') AS projection,json_extract(payload,'$.canonical') AS canonical "
        "FROM reprise_publication_changes WHERE id=?",
        (change_id,),
    ).fetchone()
    kinds = {kind for kind, _start, _end in json.loads(row["projection"] or "[]")}
    entry = next((e for e in json.loads(row["canonical"] or "[]") if e["version"]["id"] == version_id), None)
    spans = [
        r["id"]
        for r in (entry["result"]["ranges"] if entry else ())
        if r["origin"] == "owner" and r["action"] == "skip" and r["review_status"] == "approved"
        if r["kind"] in kinds
    ]
    return [kind for kind in KINDS if kind in kinds], spans


def recent_removals(service, *, days=30, limit=50, exclude=()):
    """The skips the owner took out of Plex (``remove``) that are still out, newest first, so Recent changes keeps
    their Undo after a reload. An entry is ``{"change_id", "media_version_id", "show", "season", "episode", "label",
    "kinds", "sent_at"}``; a later undo takes it out of the list."""
    if service.publisher is None:
        return []
    sql = (
        "SELECT id,media_version_id,updated_at,json_extract(payload,'$.remove') AS removed "
        "FROM reprise_publication_changes WHERE state='applied' AND actor!=? "
        "AND json_array_length(json_extract(payload,'$.remove'))>0 AND updated_at>=? AND id NOT IN ("
        "SELECT json_extract(payload,'$.restore[0]') FROM reprise_publication_changes "
        "WHERE state='applied' AND json_extract(payload,'$.restore') IS NOT NULL) "  # taken back since
        "ORDER BY updated_at DESC,rowid DESC LIMIT ?"
    )
    with service.store.marker_store._reading() as conn:
        rows = conn.execute(sql, (AUTO_ACTOR, time.time() - days * 86400, limit)).fetchall()
    found = []
    for row in rows:
        if row["id"] in exclude:
            continue
        bindings = service._bindings(row["media_version_id"])
        meta = bindings[0][2] if bindings else {}
        found.append(
            {
                "change_id": row["id"],
                "media_version_id": row["media_version_id"],
                "show": meta.get("show_title"),
                "season": meta.get("season"),
                "episode": meta.get("episode"),
                "label": episode_label(meta),
                "kinds": [kind for kind in KINDS if kind in json.loads(row["removed"] or "[]")],
                "sent_at": row["updated_at"],
            }
        )
    return found


# ── the in-app list of what Reprise sent by itself: read, cleared, expiring ────────────────────────────────────────

NOTICE_DAYS = 30  # nothing older is listed
NOTICE_KEEP_READ_S = 7 * 86400  # a notice marked read goes this long after it was marked
NOTICE_LIMIT = 500


def _notice_states(conn, now):
    """``{change_id: (state, at)}`` for what the owner marked ``read`` or ``dismissed``. A mark older than the time
    window is forgotten: its change is no longer listed anyway."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS reprise_auto_notice ("
        "change_id TEXT PRIMARY KEY, state TEXT NOT NULL, at REAL NOT NULL)"
    )
    conn.execute("DELETE FROM reprise_auto_notice WHERE at<?", (now - NOTICE_DAYS * 86400,))
    return {r[0]: (r[1], r[2]) for r in conn.execute("SELECT change_id,state,at FROM reprise_auto_notice")}


def automatic_notices(service, *, days=NOTICE_DAYS, now=None):
    """What the owner still has to look at of what Reprise sent by itself: ``recent_automatic`` entries (newest first)
    without the cleared ones and without the read ones marked read over a week ago, each with ``read`` (true once
    marked read). The history itself (``recent_automatic``) is not touched by clearing."""
    now = time.time() if now is None else now
    if service.publisher is None:
        return []
    with service.store.transaction() as conn:
        marks = _notice_states(conn, now)
    gone = {i for i, (state, at) in marks.items() if state == "dismissed" or at < now - NOTICE_KEEP_READ_S}
    return [
        {**entry, "read": entry["change_id"] in marks}
        for entry in recent_automatic(service, since=now - days * 86400, limit=NOTICE_LIMIT, exclude=gone)
    ]


def mark_automatic(service, state, change_ids=None, *, now=None):
    """Mark notices ``read`` or ``dismissed`` (cleared). ``change_ids`` is the list to mark; ``None`` is every one still
    listed. An id that is not an automatic change is ignored, and a read mark never undoes a clear. Nothing in Plex or
    in the journal changes. Returns how many notices were marked."""
    now = time.time() if now is None else now
    listed = automatic_notices(service, now=now)
    if change_ids is None:
        wanted = [e["change_id"] for e in listed if state == "dismissed" or not e["read"]]
    else:
        known = {e["change_id"]: e for e in listed}
        wanted = [i for i in dict.fromkeys(change_ids) if i in known and (state == "dismissed" or not known[i]["read"])]
    if not wanted:
        return 0
    upsert = (
        "INSERT INTO reprise_auto_notice(change_id,state,at) VALUES (?,?,?) ON CONFLICT(change_id) DO UPDATE SET "
        "state=excluded.state, at=excluded.at"
    ) + ("" if state == "dismissed" else " WHERE reprise_auto_notice.state NOT IN ('dismissed','read')")
    with service.store.transaction() as conn:
        _notice_states(conn, now)
        conn.executemany(upsert, [(i, state, now) for i in wanted])
    return len(wanted)
