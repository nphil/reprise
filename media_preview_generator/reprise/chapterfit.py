"""A whole opening or ending, not a piece of one.

An opening or an ending is one chapter of its file in most releases, 60 to 110 seconds long, and the detector that
compares episodes finds only the part of it that is the same in the other episodes: a 67 second match of a 90 second
opening (My Hero Academia S2E22: 20.7 to 88.0 s of the chapter 20.0 to 110.0 s). Nothing about such a match says that
the opening goes on, so it looked complete and was sent by itself, and the player skipped into the middle of the song.

Two rules come out of that, both reading only the chapters and the other sources, never a file:

* :func:`piece_problem` is a hard limit every automatic send keeps (``credits_rules.automatic_problem``): a span that
  starts where one such chapter starts and stops 8 seconds or more before its end is a piece, and a piece is never sent
  as the whole thing, however sure the finder was. It is left for the owner.
* :func:`complete` is the ability "whole opening or ending" (``shadow.CHAPTER_FIT``): when the readings of the episode
  (the detector's match, Plex's own marker, the online databases, the model) lie inside that one chapter and between them
  stand on both of its edges (or the picture and the sound confirm the edge no reading reaches), and the owner's own
  confirmed episodes of the same season show that this chapter is the opening or ending there, the span is the whole
  chapter. Without those it stays what it was.

Nothing here reads a file or the database: the caller gives the chapters, the readings and the owner's other episodes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import NamedTuple

from . import chapters, consensus

TYPICAL_MS = (60_000, 110_000)  # the length of a chapter that is an opening or an ending
ANCHOR_MS = 2_500  # a span starts where a chapter starts when it is this close to it
LEFT_OUT_MS = 8_000  # a span that leaves this much or more of its chapter out at the end is a piece of it
EDGE_MS = consensus.TOLERANCE_MS  # a reading stands on a chapter's edge when it is this close to it
MIN_SHARE = 0.5  # some reading covers at least this share of the chapter
MIN_PEERS = 3  # owner-confirmed episodes of the season that show the chapter is the opening or ending ...
PEER_SHARE = 0.8  # ... and at least this share of those that have such a chapter at all
PEER_LENGTH_MS = 2_000  # a chapter of another episode is "the same" chapter within this length
EXACT_MS = 1_000  # a completion that changes neither edge by more than this changes nothing

LOGIC = "chapter-fit-1"  # change it when the rules change: the ability's record is then made again
Marks = Sequence[tuple[str, int, int]]


def _clock(ms: int) -> str:
    return f"{max(0, ms) // 60000}:{max(0, ms) // 1000 % 60:02d}"


def typical(kind: str, marks: Marks, duration_ms: int) -> list[tuple[int, int]]:
    """The chapters of one file that can be an opening (``intro``, first half of the file) or an ending (``credits``,
    second half): of an opening's or ending's usual length and not named like story or like a preview."""
    if duration_ms <= 0:
        return []
    return [
        (int(a), int(b))
        for title, a, b in marks
        if TYPICAL_MS[0] <= b - a <= TYPICAL_MS[1]
        and (a * 2 < duration_ms) == (kind == "intro")
        and not chapters.is_story_title(str(title))
        and not chapters.is_after_credits(str(title))
    ]


def piece_problem(kind: str, start_ms: int, end_ms: int, duration_ms: int, marks: Marks | None) -> str | None:
    """Why a ``kind`` span must not be sent by itself as the whole opening or ending, or None: it starts where one
    typical-length chapter starts and stops ``LEFT_OUT_MS`` or more short of the chapter's end."""
    for a, b in typical(kind, marks or (), duration_ms):
        if abs(start_ms - a) <= ANCHOR_MS and start_ms < end_ms < b - LEFT_OUT_MS:
            return (
                f"This {kind} ({_clock(start_ms)} to {_clock(end_ms)}) is only the first {(end_ms - start_ms) / 1000:.0f} "
                f"seconds of a {(b - a) / 1000:.0f} second chapter ({_clock(a)} to {_clock(b)}), so it may be a piece "
                "of it and is left for you."
            )
    return None


class Peer(NamedTuple):
    """One of the owner's confirmed episodes of the season: its answers, its chapters and its length."""

    truth: Mapping[str, Sequence[int]]
    chapters: Marks
    duration_ms: int


def peers_agree(kind: str, chapter: tuple[int, int], peers: Sequence[Peer]) -> tuple[int, int]:
    """``(episodes whose confirmed span is their chapter (both edges within ``EDGE_MS``), episodes that have such a chapter at all)`` among the
    owner's other confirmed episodes, for a chapter of this one's length. An episode counts as having it when a chapter
    of the same length (``PEER_LENGTH_MS``) holds most of the span the owner confirmed."""
    length = chapter[1] - chapter[0]
    equal = relevant = 0
    for peer in peers:
        span = peer.truth.get(kind)
        if not span:
            continue
        for a, b in typical(kind, peer.chapters, peer.duration_ms):
            if abs((b - a) - length) > PEER_LENGTH_MS:
                continue
            if min(span[1], b) - max(span[0], a) < (b - a) / 2:
                continue
            relevant += 1
            equal += abs(span[0] - a) <= EDGE_MS and abs(span[1] - b) <= EDGE_MS
            break
    return equal, relevant


class Completion(NamedTuple):
    start_ms: int
    end_ms: int  # the whole chapter
    anchored: tuple[str, ...]  # the edges (``start`` / ``end``) some reading already stood on
    confirmed: tuple[str, ...]  # the edges only the picture and the sound confirmed
    peers: tuple[int, int]  # see ``peers_agree``


def complete(
    kind: str,
    readings: Sequence[tuple[int, int]],
    marks: Marks,
    duration_ms: int,
    peers: Sequence[Peer],
    confirm: Callable[[str, int], bool] | None = None,
) -> Completion | None:
    """The whole chapter the readings of one episode are the opening or ending of, or None. ``readings`` are the
    ``(start, end)`` of every opinion about it (not the chapter's own); ``confirm(edge, ms)`` says whether the picture and the
    sound confirm a chapter edge (``refine``): it stands in for a reading on an edge none reaches, and is asked only for
    those, and only when everything else holds. The chapter is the typical-length
    one that some reading covers at least half of. No reading may run more than ``EDGE_MS`` outside it (then it is not one
    chapter), every edge needs a reading or a confirmation, and the owner's episodes of the season must show this chapter
    is the whole opening or ending there."""
    best = None
    for a, b in typical(kind, marks, duration_ms):
        covered = max((min(e, b) - max(s, a) for s, e in readings), default=0)
        if covered >= MIN_SHARE * (b - a) and (best is None or covered > best[0]):
            best = covered, a, b
    if best is None:
        return None
    _, a, b = best
    inside = [(s, e) for s, e in readings if min(e, b) > max(s, a)]
    if any(s < a - EDGE_MS or e > b + EDGE_MS for s, e in inside):
        return None
    anchored = tuple(
        name
        for name, hit in (
            ("start", any(abs(s - a) <= EDGE_MS for s, _ in inside)),
            ("end", any(abs(e - b) <= EDGE_MS for _, e in inside)),
        )
        if hit
    )
    if not anchored:
        return None
    equal, relevant = peers_agree(kind, (a, b), peers)
    if equal < MIN_PEERS or equal < PEER_SHARE * relevant:
        return None
    loose = [(edge, a if edge == "start" else b) for edge in ("start", "end") if edge not in anchored]
    if loose and confirm is None:
        return None
    confirmed = tuple(edge for edge, ms in loose if confirm(edge, ms))  # type: ignore[misc]
    if len(confirmed) != len(loose):
        return None
    return Completion(a, b, anchored, confirmed, (equal, relevant))


def extends(found: Completion, span: Sequence[int]) -> bool:
    """Whether the completion only makes ``span`` longer: it holds all of it (within ``EXACT_MS``) and is more than
    ``EXACT_MS`` longer at an edge. A completion that would cut into what was found is not a completion."""
    return (
        found.start_ms <= span[0] + EXACT_MS
        and found.end_ms >= span[1] - EXACT_MS
        and (span[0] - found.start_ms > EXACT_MS or found.end_ms - span[1] > EXACT_MS)
    )
