"""A show's usual intro and credits timing, as the owner's confirmed episodes show it.

Many shows put the intro at the same place in every episode (0:00 to 0:48) and the credits the same distance before the
end of the file. When the owner has confirmed enough episodes of a show that all agree, a lone reading of another episode
(the local model's, or the stretch the comparison with other episodes confirmed) that lies where they put it is backed
by them: ``consensus.decide`` counts the pattern as its second signal. A pattern never makes a span by itself, and every
other rule that stops an automatic send (minimum lengths, chapters, the story after the credits, a show on hold) still
applies, because the backed span goes through the same cross-check as any other.

A pattern is learned from the owner's *earliest* confirmed episodes of the show (``WINDOW`` of them, in the order they
were confirmed), so that the episodes after those are a fair test of it: it is never judged on the episodes it came
from. It forms when at least ``MIN_EPISODES`` of them lie within ``SPREAD_MS`` of each other at both ends and make at
least ``SHARE`` of the window, and it stays only while at least ``SHARE`` of all the owner's confirmed episodes of the
show (in the same scope) still lie that close to it: a show whose episodes stopped agreeing has no pattern.

An intro is measured from the start of the file, credits from the end of the file (their start, and their end when they
stop short of it), because the episodes differ in length. A pattern covers a whole show when the episodes it came from
span at least two seasons, otherwise only the one season they are in. Nothing here reads a file or the store."""

from __future__ import annotations

import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import product
from typing import NamedTuple

from . import consensus

KINDS = ("intro", "credits")
MIN_EPISODES = 5  # episodes that must agree before the show has a pattern
WINDOW = 8  # the owner's earliest confirmed episodes the pattern is learned from
SPREAD_MS = 2000  # episodes agree when they lie this close at both ends (largest minus smallest)
SHARE = 0.6  # of the window, and later of all confirmed episodes, that must lie at the pattern


class Confirmed(NamedTuple):
    """One confirmed episode: where the owner put each kind, and how long the file is."""

    id: str
    season: int
    duration_ms: int
    spans: Mapping[str, tuple[int, int]]


def confirmed(case) -> Confirmed | None:
    """The part of a replay ``Case`` the pattern reads (None for a movie, or an episode with no answer)."""
    spans = {
        kind: (int(truth[0]), int(truth[1]))
        for kind in KINDS
        if (truth := case.truth.get(kind)) and len(truth) == 2 and truth[1] > truth[0]
    }
    if case.movie or not spans:
        return None
    return Confirmed(case.id, case.season, case.duration_ms, spans)


def offsets(kind: str, duration_ms: int, start_ms: int, end_ms: int) -> tuple[int, int]:
    """Where a span lies as the pattern sees it: an intro's start and end from the start of the file; the credits'
    start and end as distances from the end of the file (0: they run to the end)."""
    if kind == "intro":
        return start_ms, end_ms
    return duration_ms - start_ms, 0 if end_ms >= duration_ms - consensus.END_SNAP_MS else duration_ms - end_ms


@dataclass(frozen=True)
class Pattern:
    kind: str
    scope: str  # "show" or "season"
    season: int | None  # the season a "season" pattern covers
    first_ms: int  # intro: start; credits: how long before the end they start
    second_ms: int  # intro: end; credits: how long before the end they stop (0: at the end)
    episodes: int  # confirmed episodes that agree
    of: int  # episodes it was learned from (the window)
    window: tuple[str, ...]  # their ids: an episode in it is never judged against its own pattern

    def habit(self, duration_ms: int) -> consensus.Habit | None:
        """Where this pattern puts the span in a file of ``duration_ms``."""
        if self.kind == "intro":
            return consensus.Habit(self.first_ms, self.second_ms) if self.second_ms < duration_ms else None
        start = duration_ms - self.first_ms
        end = duration_ms - self.second_ms
        return consensus.Habit(start, end) if 0 <= start < end else None

    def fits(self, kind_offsets: tuple[int, int]) -> bool:
        return abs(kind_offsets[0] - self.first_ms) <= SPREAD_MS and abs(kind_offsets[1] - self.second_ms) <= SPREAD_MS


def _cluster(points: Sequence[tuple[int, int]]) -> list[int]:
    """The indexes of the most points that lie within ``SPREAD_MS`` of each other on both axes (the first such group
    when equal)."""
    best: list[int] = []
    for lo_a, lo_b in product(sorted({a for a, _ in points}), sorted({b for _, b in points})):
        group = [
            i for i, (a, b) in enumerate(points) if lo_a <= a <= lo_a + SPREAD_MS and lo_b <= b <= lo_b + SPREAD_MS
        ]
        if len(group) > len(best):
            best = group
    return best


def _learn(episodes: Sequence[Confirmed], kind: str, scope: str, season: int | None) -> Pattern | None:
    seen = [(e, offsets(kind, e.duration_ms, *e.spans[kind])) for e in episodes if kind in e.spans]
    window = seen[:WINDOW]
    if len(window) < MIN_EPISODES:
        return None
    group = _cluster([o for _, o in window])
    if len(group) < MIN_EPISODES or len(group) < SHARE * len(window):
        return None
    if scope == "show" and len({window[i][0].season for i in group}) < 2:
        return None
    first = round(statistics.median(window[i][1][0] for i in group))
    second = round(statistics.median(window[i][1][1] for i in group))
    found = Pattern(kind, scope, season, first, second, len(group), len(window), tuple(e.id for e, _ in window))
    if sum(found.fits(o) for _, o in seen) < SHARE * len(seen):
        return None  # the episodes confirmed since do not agree with it
    return found


def patterns_for(episodes: Iterable[Confirmed], season: int) -> dict[str, Pattern]:
    """``{kind: Pattern}`` for an episode of ``season`` of a show, from the show's confirmed ``episodes`` (oldest
    confirmation first). A pattern of the whole show (several seasons agreeing) comes first, and is used for a season
    unless that season's own confirmed episodes (at least three) contradict it; otherwise the season's own pattern."""
    every = list(episodes)
    own = [e for e in every if e.season == season]
    found: dict[str, Pattern] = {}
    for kind in KINDS:
        pattern = _learn(every, kind, "show", None)
        if pattern is not None:
            here = [offsets(kind, e.duration_ms, *e.spans[kind]) for e in own if kind in e.spans]
            if len(here) >= 3 and sum(pattern.fits(o) for o in here) < SHARE * len(here):
                pattern = None
        if pattern is None:
            pattern = _learn(own, kind, "season", season)
        if pattern is not None:
            found[kind] = pattern
    return found


def habits(found: Mapping[str, Pattern], duration_ms: int, episode_id: str = "") -> dict[str, consensus.Habit]:
    """The habits of the patterns for a file of ``duration_ms``. A pattern is not applied to an episode it was learned
    from (``episode_id`` in its window)."""
    out = {}
    for kind, pattern in found.items():
        habit = None if episode_id in pattern.window else pattern.habit(duration_ms)
        if habit is not None:
            out[kind] = habit
    return out
