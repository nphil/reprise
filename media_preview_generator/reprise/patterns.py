"""What the owner's confirmed episodes of a show teach about reading its sources.

The cross-check weighs the sources against each other the same way for every show. Shows differ: one show's online
times always stop four seconds late, another's chapters are exact to the frame, a third always runs its credits through
the next episode's preview that its database leaves out. Every intro or credits skip the owner has set or approved is
the right answer for that episode, so these habits can be read off them: for each source and edge, how far the owner's
edge usually lies from the source's (often not at all, which makes that source the one to trust at that edge), whether
the owner's credits always run to the end of the file, and how long an intro usually is.

A lesson needs :data:`MIN_EPISODES` episodes where it held and has to hold in :data:`HOLDS` of the episodes it could be
checked in. It only ever adjusts an edge of a span the sources already agree on (see ``consensus.decide``): it never
offers a span by itself, and it counts as one more signal for a pick to be sure, never as one of the sources.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from . import consensus
from .models import Lesson

RUN = consensus.RUN
ROLES = (consensus.CHAPTER, consensus.ONLINE, consensus.VISION, consensus.PLEX, RUN)
PAUSE_WINDOW = 10  # how many of a show's latest sends are looked at for a wrong one
MIN_EPISODES = 3  # confirmed episodes a habit has to have held on
HOLDS = 0.8
SPREAD_MS = 700  # edges (and lengths) this close count as one value
GAP_WINDOW_MS = 2000  # credits the source ends this much apart before the end of the file are one habit
_EDGES = ("start", "end")


@dataclass(frozen=True)
class Sample:
    """One confirmed episode, for one kind: what every source said (``(role, start_ms, end_ms)``) and the owner's span."""

    kind: str
    duration_ms: int
    truth: tuple[int, int]
    opinions: tuple[tuple[str, int, int], ...]


def views(found: consensus.Opinions) -> tuple[tuple[str, int, int], ...]:
    """``(role, start_ms, end_ms)`` for every source, and for the comparison's confirmed stretch (``RUN``)."""
    said = [(s.role, s.start_ms, s.end_ms) for s in found.sources]
    pieces = consensus.merged(found.confirmed)
    if pieces:
        said.append((RUN, pieces[0][0], pieces[-1][1]))
    return tuple(said)


def sample(kind: str, duration_ms: int, truth: Sequence[int], found: consensus.Opinions) -> Sample:
    """The sample of an episode the owner answered ``truth`` for, from what :func:`consensus.opinions` found for it."""
    return Sample(kind, duration_ms, (int(truth[0]), int(truth[1])), views(found))


def learn(samples: Iterable[Sample]) -> tuple[Lesson, ...]:
    """The lessons ``samples`` teach, most dependable first within each kind and edge."""
    groups: dict[str, list[Sample]] = defaultdict(list)
    for item in samples:
        groups[item.kind].append(item)
    lessons: list[Lesson] = []
    for kind, group in sorted(groups.items()):
        for edge in _EDGES:
            lessons.extend(sorted(_edge_lessons(kind, edge, group), key=_dependable))
        lessons.extend(_length_lessons(kind, group))
    return tuple(lessons)


def _dependable(lesson: Lesson) -> tuple[int, float, int]:
    """Sort key: the tightest habit first, then the one that held more often, then on more episodes."""
    return lesson.spread_ms // 250, -lesson.episodes / lesson.of, -lesson.episodes


def _edge_lessons(kind: str, edge: str, group: Sequence[Sample]) -> list[Lesson]:
    at = 0 if edge == "start" else 1
    found: list[Lesson] = []
    for role in ROLES:
        rows: list[tuple[Sample, int]] = []  # each episode where the role had an opinion about this edge
        for item in group:
            mine = [int(o[1 + at]) for o in item.opinions if o[0] == role]
            if mine:
                rows.append((item, min(mine, key=lambda e: abs(e - item.truth[at]))))
        if len(rows) < MIN_EPISODES:
            continue
        if kind == "credits" and edge == "end":
            lesson = _final_lesson(role, rows)
            if lesson is not None:
                found.append(lesson)
                continue
        offsets = [item.truth[at] - value for item, value in rows]
        centre = statistics.median(offsets)
        held = [o for o in offsets if abs(o - centre) <= SPREAD_MS]
        if len(held) >= MIN_EPISODES and len(held) / len(rows) >= HOLDS:
            found.append(
                Lesson(kind, "edge", edge, role, round(statistics.median(held)), episodes=len(held), of=len(rows))
            )
    return found


def _final_lesson(role: str, rows: Sequence[tuple[Sample, int]]) -> Lesson | None:
    """Credits that run to the end of the file although the source stops short of it by about the same time each time."""
    short = [
        (item.duration_ms - value, item.truth[1] >= item.duration_ms - consensus.END_SNAP_MS) for item, value in rows
    ]
    short = [(gap, final) for gap, final in short if gap > consensus.END_SNAP_MS]
    members = sorted(gap for gap, final in short if final)
    best: list[int] = []
    for i, low in enumerate(members):
        window = [g for g in members[i:] if g - low <= GAP_WINDOW_MS]
        if len(window) > len(best):
            best = window
    if len(best) < MIN_EPISODES:
        return None
    lo, hi = best[0] - SPREAD_MS, best[-1] + SPREAD_MS
    inside = [final for gap, final in short if lo <= gap <= hi]
    if sum(inside) / len(inside) < HOLDS:
        return None
    return Lesson(
        "credits", "edge", "end", role, 0, True, lo, hi, episodes=sum(inside), of=len(inside), spread_ms=hi - lo
    )


def _length_lessons(kind: str, group: Sequence[Sample]) -> list[Lesson]:
    if kind != "intro" or len(group) < MIN_EPISODES:
        return []
    lengths = [item.truth[1] - item.truth[0] for item in group]
    centre = statistics.median(lengths)
    held = [x for x in lengths if abs(x - centre) <= SPREAD_MS]
    if len(held) < MIN_EPISODES or len(held) / len(lengths) < HOLDS:
        return []
    return [Lesson(kind, "length", length_ms=round(statistics.median(held)), episodes=len(held), of=len(lengths))]


def show_of(server_id, meta) -> str:
    """What groups an episode with the rest of its show: ``server:show key``."""
    return f"{server_id}:{meta.get('show_key')}"


def paused(sends: Sequence[bool]) -> bool:
    """Whether a show's automatic sends of one kind should wait for the owner: ``sends`` says, oldest first, whether each
    span Reprise's rules would have sent for the show's owner-confirmed episodes turned out wrong (an edge more than a
    second and a half from the owner's, the cross-check's own slack, which is also where a span runs on into the story).
    One wrong span among the latest few is enough: what Reprise reads off its sources does not fit how this owner
    marks this show, and a wrong send costs more than a missed one."""
    return any(sends[-PAUSE_WINDOW:])


def comparison_off(runs: Sequence[bool]) -> bool:
    """Whether a span found only by comparing episodes should wait for the owner: ``runs`` says, oldest first, whether
    each span the comparison confirmed for the show's owner-confirmed episodes (sent or not) was off (as for
    :func:`paused`). More than half of the latest ones off means the comparison cuts this show somewhere else than the
    owner does, so its word alone is not enough. Unlike :func:`paused` this does not rest on a single episode, so it
    outlives one file of the show being replaced."""
    recent = runs[-PAUSE_WINDOW:]
    return 2 * sum(recent) > len(recent)
