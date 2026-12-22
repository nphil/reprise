"""The whole ending, from where the season's ending song starts.

When Plex has no credits marker the detector only looks at the last 90 seconds of the file. An ending song that starts
about two minutes before the end, with a preview after it, then comes out as fragments, or as the ten second card after
the preview. The season says more: the owner's confirmed episodes put the ending at the same distance from the end of the
file (``showpattern``), so the whole stretch of a new episode is known.

A pattern alone never makes a skip. The episode's own readings have to agree with it: none of any length may lie outside
the stretch, none as long as an ending may start or stop elsewhere, one has to cover a real part of it and stand on
one of its edges, and the picture and the sound have to
confirm an edge no reading reaches.

Nothing here reads a file or the store."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import NamedTuple

from . import consensus, credits_rules

LOGIC = "season-ending-1"  # change it when the rules change: the ability's record is then made again
MIN_ENDING_MS = 60_000  # shorter patterns are not an ending song
SHORTER_MS = 8_000  # an answer this much shorter than the pattern is a piece of it
MIN_OVERLAP_MS = 8_000  # one reading must cover at least this much of the stretch
EDGE_MS = consensus.TOLERANCE_MS


class Ending(NamedTuple):
    start_ms: int
    end_ms: int
    anchored: tuple[str, ...]  # the edges some reading already stood on
    confirmed: tuple[str, ...]  # the edges only the picture and the sound confirmed


def propose(
    answer: tuple[int, int],
    readings: Sequence[tuple[int, int]],
    habit: consensus.Habit,
    confirm: Callable[[str, int], bool] | None = None,
) -> Ending | None:
    """The whole ending of an episode whose ``answer`` is only a piece of it (or only an end card), or None. ``habit`` is
    where the season's pattern puts the ending in this file, ``readings`` every ``(start, end)`` opinion about it and
    ``confirm(edge, ms)`` whether the picture and the sound confirm an edge."""
    a, b = habit.start_ms, habit.end_ms
    if b - a < MIN_ENDING_MS or answer[1] - answer[0] > b - a - SHORTER_MS:
        return None
    # a card of a few seconds elsewhere (after the preview) says nothing about where the ending song is
    real = [(s, e) for s, e in readings if e - s >= credits_rules.END_CARD_MS]
    if any(s < a - EDGE_MS or e > b + EDGE_MS for s, e in real):
        return None
    # a reading of a whole ending's length that starts or stops elsewhere says this episode's ending is different
    if any(e - s >= MIN_ENDING_MS and (abs(s - a) > EDGE_MS or abs(e - b) > EDGE_MS) for s, e in real):
        return None
    inside = [(s, e) for s, e in real if min(e, b) - max(s, a) >= MIN_OVERLAP_MS]
    edges = {
        "start": any(abs(s - a) <= EDGE_MS for s, _ in inside),
        "end": any(abs(e - b) <= EDGE_MS for _, e in inside),
    }
    anchored = tuple(name for name, hit in edges.items() if hit)
    if not anchored:
        return None
    loose = [(name, a if name == "start" else b) for name, hit in edges.items() if not hit]
    if loose and (confirm is None or not all(confirm(name, ms) for name, ms in loose)):
        return None
    return Ending(a, b, anchored, tuple(name for name, _ in loose))
