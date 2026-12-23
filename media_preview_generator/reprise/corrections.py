"""Corrections: Reprise's suggestion that a skip the owner already approved is off.

The owner's approval is never changed by one. A correction is a proposal kept beside it, shown in "To approve" with both
versions, and it replaces the approval only when the owner approves it; "keep" leaves the approval as it is and the
same proposal is never suggested again. Two producers add them: the nightly self-check (:func:`propose`, run over the
owner's saved cases by ``learning``) and the owner or an agent by hand (the API).
"""

from __future__ import annotations

from collections.abc import Sequence

from . import consensus, policy, replay, reviewrules

RULE = "corrections-3"  # changes whenever the rule below does: the saved cases are looked at again with the new one
STRONG_SOURCES = 2  # independent sources that must agree on the other span
AGREE_MS = consensus.SAME_MS  # ... within this at both ends
DIFFERS_MS = (
    reviewrules.OWNER_EDGE_MS
)  # an edge must be farther than this from the approval for the proposal to be worth showing
MANUAL_PREFIX = "A correction was suggested for"  # how the reason of a hand-made one starts
STORY_NOTE = "The skip you approved runs over a scene of the story."  # ... unless the approval runs over story
MANUAL_DIFFERS_MS = consensus.SAME_MS  # a hand-made one must differ by more than a second at an edge
KINDS = ("intro", "credits")


class Proposal:
    """One correction proposed for an approved skip: ``kind`` should run ``start_ms`` to ``end_ms``."""

    __slots__ = ("kind", "start_ms", "end_ms", "names", "story")

    def __init__(self, kind: str, start_ms: int, end_ms: int, names: tuple[str, ...], story: bool = False):
        self.kind, self.start_ms, self.end_ms, self.names, self.story = kind, start_ms, end_ms, names, story

    def __repr__(self):
        return f"Proposal({self.kind}, {self.start_ms}, {self.end_ms}, {self.names}, story={self.story})"


def clock(ms: int) -> str:
    seconds = round(ms / 1000)
    hours, rest = divmod(seconds, 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"


def _names(names: Sequence[str]) -> str:
    names = list(dict.fromkeys(names))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _by(ms: int) -> str:
    seconds = round(abs(ms) / 1000)
    return f"{seconds} second{'' if seconds == 1 else 's'}"


def _change(approved: tuple[int, int], proposed: tuple[int, int]) -> str:
    moves = []
    for edge, then, now in (("starts", approved[0], proposed[0]), ("ends", approved[1], proposed[1])):
        if abs(now - then) >= 1000:
            moves.append(f"{edge} {_by(now - then)} {'earlier' if now < then else 'later'}")
    return " and ".join(moves) if moves else "differs slightly"


def reason(
    kind: str, approved: tuple[int, int], proposed: tuple[int, int], names: Sequence[str], story: bool = False
) -> str:
    """The plain sentence that says who disagrees with the approval and how (and that it runs over story)."""
    what = "the intro" if kind == "intro" else "the credits"
    text = (
        f"{_names(names)} agree {what} runs {clock(proposed[0])} to {clock(proposed[1])}. "
        f"You approved {clock(approved[0])} to {clock(approved[1])}; their version {_change(approved, proposed)}."
    )
    return f"{text} {STORY_NOTE}" if story else text


def by_self_check(reason: str) -> bool:
    """Whether the nightly self-check made the suggestion with this reason (:func:`reason` wrote it): not the owner, an
    agent, a new look at the episode, or the check of the picture and the sound."""
    return any(f" agree {what} runs " in reason for what in ("the intro", "the credits"))


def manual_reason(kind: str, approved: tuple[int, int], proposed: tuple[int, int], note: str | None) -> str:
    what = "the intro" if kind == "intro" else "the credits"
    text = (
        f"{MANUAL_PREFIX} {what}: {clock(proposed[0])} to {clock(proposed[1])}. "
        f"You approved {clock(approved[0])} to {clock(approved[1])}; the suggestion {_change(approved, proposed)}."
    )
    return f"{text} {note.strip()}" if note and note.strip() else text


def propose(case: replay.Case) -> list[Proposal]:
    """The corrections the saved ``case`` supports, one per kind at most: where the owner's approved span (``case.truth``)
    disagrees by more than ``DIFFERS_MS`` at an edge with a span that at least ``STRONG_SOURCES`` independent sources
    (different names: the chapters, a database, Plex before anything was written, the model) agree on within
    ``AGREE_MS`` at both ends. Nothing may speak against it: no other source that overlaps the span and is not within
    ``AGREE_MS`` of it, nothing the comparison confirmed beyond it, no source the chapters' story stops short of; and it
    never reaches into the story the chapters show after the credits. Credits the owner runs to the end of the file are
    not questioned for that end alone unless the chapters show story there: a database lists the song, and the owner
    skips the preview of the next episode after it too. The case holds what was known before the owner decided anything,
    so none of it is the owner's own word."""
    if not case.truth:
        return []
    _, layout, plex, online, ranges, evidence = replay._inputs(case)
    found = []
    for kind in KINDS:
        truth = case.truth.get(kind)
        if not truth:
            continue
        proposal = _proposal(case, kind, truth, layout, plex, online, ranges, evidence)
        if proposal is not None:
            found.append(proposal)
    return found


def _proposal(case, kind, truth, layout, plex, online, ranges, evidence) -> Proposal | None:
    duration = case.duration_ms
    heard = consensus.opinions(kind, duration, layout, plex, online, ranges, evidence)
    mark, credits = heard.mark, kind == "credits"
    story = mark.stop_ms if mark is not None and mark.follows == "story" else None
    sources = list(heard.sources)
    if mark is not None and mark.follows == "preview":
        sources = [
            consensus.Source(s.role, s.name, s.start_ms, mark.stop_ms)
            if s.role != consensus.CHAPTER and abs(s.end_ms - mark.end_ms) <= consensus.PREVIEW_MS
            else s
            for s in sources
        ]
    spans = []
    for s in sorted(sources, key=lambda s: (consensus.RANK[s.role], s.name, s.start_ms, s.end_ms)):
        end = duration if credits and s.end_ms >= duration - consensus.END_SNAP_MS else min(s.end_ms, duration)
        start = max(0, s.start_ms)
        if end > start:
            spans.append(consensus.Source(s.role, s.name, start, end))
    if story is not None and any(s.end_ms > story + consensus.TOLERANCE_MS for s in spans):
        return None  # a source puts the credits over the story: the sources do not agree on where they end
    best: list[consensus.Source] = []
    for candidate in spans:
        cluster = [s for s in spans if _same(s, candidate)]
        if len({s.name for s in cluster if s.role != consensus.VISION}) >= STRONG_SOURCES and len(cluster) > len(best):
            best = cluster
    if not best:
        return None
    start, end = best[0].start_ms, best[0].end_ms
    if story is not None and end > story + AGREE_MS:
        return None
    if any(s not in best and s.start_ms < end and start < s.end_ms and not _same(s, best[0]) for s in spans):
        return None
    if consensus.disputed(start, end, heard.confirmed, ()):
        return None
    over_story = story is not None and truth[1] > story + replay.STORY_MS  # the approval itself runs over story
    if credits and not over_story and end < truth[1] and truth[1] >= duration - consensus.END_SNAP_MS:
        end = truth[1]  # they stop with the song: what follows it is the preview, which the owner skips too
    if not over_story and max(abs(e) for e in replay.edge_errors(duration, truth, (start, end))) <= DIFFERS_MS:
        return None
    if over_story and max(abs(e) for e in replay.edge_errors(duration, truth, (start, end))) <= MANUAL_DIFFERS_MS:
        return None
    if policy.span_limit(kind, start, end, duration, owner=True):
        return None
    return Proposal(kind, start, end, tuple(dict.fromkeys(s.name for s in best)), over_story)


def _same(a, b) -> bool:
    return abs(a.start_ms - b.start_ms) <= AGREE_MS and abs(a.end_ms - b.end_ms) <= AGREE_MS
