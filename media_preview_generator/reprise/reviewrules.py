"""Review stays short: what is worth a person's time, and what Reprise settles or holds on its own.

"To approve" is for true edge cases. A proposal reaches the owner only when it is one of these:

* **story**: a skip Plex serves, or Reprise would send, runs over story (Plex's credits skip covers a scene, or a scene
  the owner protected would be cut);
* **different**: at least two independent sources that are not the AI model agree on a different stretch than the skip
  Plex already has;
* **correction**: the owner's own approved skip is more than :data:`OWNER_EDGE_MS` off what at least two independent
  sources agree on, or it runs into story (see ``corrections``);
* **blocked**: a sure skip Reprise would send by itself but something the owner kept or locked stands in the way.

Everything else is held without a word: the proposal stays in the analysis and is visible on the episode's own page, it
just is not a question. This module holds the rules as plain functions of plain values (no store, no Plex), so each is
tested with real numbers and the "review pile" replay can run them over a saved list of what was waiting:

* :func:`snap_to_chapters` puts an edge on a named chapter boundary, and never lets a skip run into a story chapter
  because of a rounding difference (R4);
* :func:`screen` is the decision for one proposal (R2, R3, R6, R7);
* :func:`correction_wanted` is the threshold for correcting the owner's own skip (R3b);
* :func:`is_refinement` is the test for the same-segment refinement that Reprise learns to apply itself (R3, see
  ``shadow``).

The chapter gap for credits that sit between a story part and a post-credits scene lives with the chapter code
(``chapters.credits_gap``, R5).
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass

from . import chapters

SAME_SEGMENT = (
    0.5  # a proposal that overlaps a marker of the same kind by this much of the shorter one is the same stretch
)
REFINE_OVERLAP = 0.6  # a refinement overlaps Plex's marker by at least this much of the shorter one
REFINE_AGREE_MS = 2000  # the sources behind a refinement agree this closely at both ends
REFINE_FIT_MS = 3000  # a refinement is as long as the season's usual one to within this
REFINE_MIN_SOURCES = 2  # independent sources (not the AI model) that must agree
SEASON_MIN_EPISODES = 3  # episodes it takes to know a season's usual length
OWNER_EDGE_MS = 5000  # the owner's own skip is only questioned when an edge is more than this off
SNAP_MS = 4000  # an edge moves onto a story chapter's boundary this close to it ...
SNAP_MIN_MS = 2000  # ... and this far from it at least: closer is a rounding difference the owner's own answers show
MIN_RAISE_MS = {"intro": 8000, "credits": 10000}  # a shorter proposal is never a question
REPOSITION_MS = 5000  # a proposal this close to Plex's marker in length, at another offset, is a release's own timing
PARTIAL_SHARE = 0.7  # a piece the comparison confirmed that is shorter than this much of the season's length is partial

STORY, DIFFERENT, CORRECTION, BLOCKED, REDETECTED = "story", "different", "correction", "blocked", "redetected"
TALK = "talk"
HELD = {
    "short": "too short to be a skip",
    "weak": "Plex has the same stretch and nothing but the AI model, or one source, says otherwise",
    "refine": "a refinement of Plex's own skip that Reprise is still learning to apply",
    "same": "the same stretch as Plex's skip",
    "partial": "only a piece of what the season's episodes show",
    "offset": "the same length as Plex's skip and the season's, at another offset, and nothing in this file's own pictures backs it",
    "single": "only one source, and it is not on the stretch Plex has",
    "waits": "Reprise's own to send, nothing is in its way that needs the owner",
    "none": "Plex has no skip here and this one is not sure yet",
}


WHY = {
    STORY: "Skipping this would run over a scene of the story, so it needs your eyes.",
    DIFFERENT: "Two independent sources agree on a different stretch than the skip Plex has.",
    CORRECTION: "What two independent sources agree on is clearly different from the skip you approved.",
    BLOCKED: "Reprise is sure of this one, but something you kept or locked is in the way.",
    REDETECTED: "Plex put a skip back that you removed. Nothing was changed.",
    TALK: "Skipping this may cut what somebody says, so it needs your eyes.",
}


@dataclass(frozen=True)
class Proposal:
    """One proposed skip and everything that decides whether it is a question.

    ``sources`` are the stretches of the independent sources behind it that are not the AI model and not Plex's own
    marker (the file's chapters, each online database, and the comparison with other episodes at the proposal's own
    stretch); ``marker`` is the skip of the same kind Plex serves that is not the owner's or Reprise's (None when Plex
    has none); ``season_ms`` is the season's usual length of this kind when it is known (``season_length``)."""

    kind: str
    start_ms: int
    end_ms: int
    duration_ms: int = 0
    sure: bool = False
    ai_only: bool = False
    compared: bool = False  # the comparison with other episodes of this file confirmed this stretch
    compared_only: bool = False  # the comparison with other episodes is the only thing behind it
    sources: tuple[tuple[int, int], ...] = ()
    story: bool = False
    blocked: bool = False
    marker: tuple[int, int] | None = None
    own_marker: bool = False  # the marker is one Reprise or the owner sent: never something to refine
    season_ms: tuple[int, ...] = ()

    @property
    def length(self) -> int:
        return self.end_ms - self.start_ms


@dataclass(frozen=True)
class Verdict:
    """``raised`` says the proposal is a question for the owner and ``rule`` which of :data:`STORY`, :data:`DIFFERENT`,
    :data:`CORRECTION`, :data:`BLOCKED` made it one, or else which :data:`HELD` rule keeps it quiet."""

    raised: bool
    rule: str

    @property
    def held(self) -> bool:
        return not self.raised


def overlap_share(a: tuple[int, int], b: tuple[int, int]) -> float:
    """How much of the shorter of two spans the other covers, 0 to 1 (1 when one contains the other)."""
    shorter = min(a[1] - a[0], b[1] - b[0])
    if shorter <= 0:
        return 0.0
    return max(0, min(a[1], b[1]) - max(a[0], b[0])) / shorter


def season_length(lengths: Sequence[int]) -> int | None:
    """The season's usual length of a kind, from ``lengths`` of episodes whose answer is certain (the owner's own
    approved skips): their median, once there are :data:`SEASON_MIN_EPISODES` of them, else None."""
    return round(statistics.median(lengths)) if len(lengths) >= SEASON_MIN_EPISODES else None


def is_refinement(p: Proposal) -> bool:
    """Whether ``p`` only makes Plex's own skip more exact (R3): at least :data:`REFINE_MIN_SOURCES` independent sources
    that are not the AI model agree on it to within :data:`REFINE_AGREE_MS` at both ends, it overlaps Plex's marker by
    :data:`REFINE_OVERLAP` of the shorter, its length fits the season's usual to within :data:`REFINE_FIT_MS`, and no
    story is involved."""
    if p.marker is None or p.own_marker or p.story or p.ai_only:
        return False
    agreeing = [
        s for s in p.sources if abs(s[0] - p.start_ms) <= REFINE_AGREE_MS and abs(s[1] - p.end_ms) <= REFINE_AGREE_MS
    ]
    usual = season_length(p.season_ms)
    return (
        len(agreeing) >= REFINE_MIN_SOURCES
        and overlap_share((p.start_ms, p.end_ms), p.marker) >= REFINE_OVERLAP
        and usual is not None
        and abs(p.length - usual) <= REFINE_FIT_MS
    )


def screen(p: Proposal) -> Verdict:
    """Whether ``p`` is a question for the owner (R2, R3, R6, R7 and F6, in this order)."""
    if p.story:
        return Verdict(True, STORY)
    if p.length < MIN_RAISE_MS.get(p.kind, 0):
        return Verdict(False, "short")
    independent = len(p.sources)
    if p.marker is not None and overlap_share((p.start_ms, p.end_ms), p.marker) >= SAME_SEGMENT:
        if p.ai_only or independent < REFINE_MIN_SOURCES:
            return Verdict(False, "weak")
        return Verdict(False, "refine" if is_refinement(p) else "same")
    if p.marker is None:  # Plex has no skip: nothing to differ from, the episode has none until this one is sure
        return Verdict(True, BLOCKED) if p.sure and p.blocked else Verdict(False, "waits" if p.sure else "none")
    usual = season_length(p.season_ms)
    if p.compared_only and usual is not None and p.length < PARTIAL_SHARE * usual:
        return Verdict(False, "partial")
    if (
        usual is not None
        and not p.compared
        and abs((p.marker[1] - p.marker[0]) - usual) <= REFINE_FIT_MS
        and abs(p.length - (p.marker[1] - p.marker[0])) <= REPOSITION_MS
    ):
        # F6: online databases and chapters time a release, not this file (it may open with a content warning): Plex's
        # skip already has the season's length, so a stretch of that length at another offset needs this file's own
        # pictures to back it, or it is not a question
        return Verdict(False, "offset")
    if independent >= REFINE_MIN_SOURCES and not p.ai_only:
        return Verdict(True, DIFFERENT)
    if p.sure and p.blocked:
        return Verdict(True, BLOCKED)
    return Verdict(False, "waits" if p.sure else "single")


def correction_wanted(
    approved: tuple[int, int], proposed: tuple[int, int], *, sources: int, story: bool = False
) -> bool:
    """Whether to question the owner's own approved skip (R3b): at least two independent sources agree on ``proposed`` and
    an edge differs from ``approved`` by more than :data:`OWNER_EDGE_MS`, or the approved skip covers story."""
    moved = max(abs(approved[0] - proposed[0]), abs(approved[1] - proposed[1]))
    return story or (sources >= REFINE_MIN_SOURCES and moved > OWNER_EDGE_MS)


# ── chapter boundaries (R4) ──────────────────────────────────────────────────────────────────────────────────────


def _boundaries(marks: Sequence[tuple[str, int, int]]) -> list[tuple[int, str | None, str | None]]:
    """``[(time, title before, title after)]`` of every place a chapter starts or ends; a title is None where the file has
    no chapter on that side (a gap, the start or the end of the file)."""
    found: dict[int, list] = {}
    for i, (title, start, end) in enumerate(marks):
        before = marks[i - 1] if i else None
        after = marks[i + 1] if i + 1 < len(marks) else None
        found.setdefault(start, [None, None])[1] = title
        if before is not None and abs(before[2] - start) <= 1000:
            found[start][0] = before[0]
        found.setdefault(end, [None, None])[0] = title
        if after is not None and abs(after[1] - end) <= 1000:
            found[end][1] = after[0]
    return sorted((t, pair[0], pair[1]) for t, pair in found.items())


def _story(title: str | None) -> bool:
    return title is not None and chapters.is_story_title(title)


def snap_to_chapters(
    start_ms: int, end_ms: int, marks: Sequence[tuple[str, int, int]], *, duration_ms: int = 0
) -> tuple[int, int, list[str]]:
    """``(start, end, plain sentences)``: a proposal's edges put on the named chapter boundaries within
    :data:`SNAP_MS` of them, and more than :data:`SNAP_MIN_MS` (R4).

    An edge that lies inside a story-named chapter (Part A, Scene 3, Avant, Prologue, Epilogue ...) by no more than
    :data:`SNAP_MS` moves out of it, whichever other boundary is nearer: a skip never runs into the story because of a
    rounding difference. Otherwise an end takes the nearest boundary where a story-named chapter starts and a start the nearest where
    one ends (an intro that stops where Part A starts, credits that begin where the last part stops), and never one
    that would stretch the skip over a story-named chapter. Other chapter boundaries are left alone: the owner's own
    answers do not sit on those (a credits chapter that starts a second and a half after the credits do). A skip that
    would end up empty is left as it was."""
    notes: list[str] = []
    bounds = _boundaries([m for m in marks if m[2] > m[1]])

    def clock(ms: int) -> str:
        return f"{ms // 60000}:{ms % 60000 // 100 / 10:04.1f}"

    new_start, new_end = start_ms, end_ms
    # the end
    out = [
        b
        for b, before, after in bounds
        if _story(after) and start_ms < b < end_ms and SNAP_MIN_MS < end_ms - b <= SNAP_MS
    ]
    if out:
        new_end = min(out)
    else:
        near = [
            (abs(b - end_ms), b)
            for b, before, after in bounds
            if _story(after)
            and SNAP_MIN_MS < abs(b - end_ms) <= SNAP_MS
            and b > start_ms
            and (b <= end_ms or not _story(before))
        ]
        if near:
            new_end = min(near)[1]
    # the start
    out = [
        b
        for b, before, after in bounds
        if _story(before) and start_ms < b < end_ms and SNAP_MIN_MS < b - start_ms <= SNAP_MS
    ]
    if out:
        new_start = max(out)
    else:
        near = [
            (abs(b - start_ms), b)
            for b, before, after in bounds
            if _story(before)
            and SNAP_MIN_MS < abs(b - start_ms) <= SNAP_MS
            and b < new_end
            and (b >= start_ms or not _story(after))
        ]
        if near:
            new_start = min(near)[1]
    if duration_ms and new_end > duration_ms:
        new_end = duration_ms
    if not 0 <= new_start < new_end:
        return start_ms, end_ms, []
    for edge, before, after in (("start", start_ms, new_start), ("end", end_ms, new_end)):
        if before != after:
            notes.append(f"The {edge} moved from {clock(before)} to {clock(after)}, onto a chapter boundary.")
    return new_start, new_end, notes
