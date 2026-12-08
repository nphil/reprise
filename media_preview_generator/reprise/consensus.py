"""One answer for where an intro or the credits are, from every source that has an opinion.

Reprise has several independent witnesses for an intro or an ending: the file's own chapter marks, Plex's marker, the
times an online database gives, the local vision model, and the comparison with other episodes (which confirms the
stretches whose picture and sound repeat, often in fragments). None is right every time: a marker may be late, the
comparison confirms an ending song in pieces, a chapter list may put a closing shot or a preview inside the ending. This
module weighs them against each other and says, for one kind in one episode, either nothing or a single span with the
sources that agree on it:

* the sources agree when both ends are within :data:`TOLERANCE_MS` of each other; the span takes the edges of the
  best-ranked source among those that agree (chapters, then online databases, then the model, then Plex) and moves each
  edge onto a hard cut of the picture when one lies close (:data:`SNAP_MS`);
* the comparison backs a span when what it confirmed lies inside it and amounts to a real stretch; the holes between
  confirmed fragments are then part of one continuous ending (or intro), not separate pieces;
* credits run to the end of the file (and are then final) when only a preview, a closing shot or nothing follows them;
  when the chapters show story after the ending (a Part C, an epilogue, a scene after the credits) the span stops at
  the ending's chapter and is never final, whatever any other source says;
* it is *sure* when at least :data:`SURE_SIGNALS` sources agree, no source that starts and ends elsewhere contradicts it,
  and the comparison found nothing in the way.

It decides nothing about Plex and sends nothing: the caller turns a pick into a suggestion the owner can approve in
one tap, and the automatic sender treats a sure one like any other confident suggestion, under the owner's switches.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from . import localvision
from .models import SUGGESTION_ORIGINS

SOURCE_NAME = "Cross-check"  # as a suggestion's ``suggested_by``
DISPLAY_NAME = "Cross-checked"  # what the owner reads in its place
SOURCE_REASON = "several sources that agree"  # the same, in the sentence "Suggested by ..."
LOGIC = "cross-check-1"  # changes whenever the rules below do: episodes are looked at again with the new ones

CHAPTER, ONLINE, VISION, PLEX = "chapter", "online", "vision", "plex"
RANK = {CHAPTER: 0, ONLINE: 1, VISION: 2, PLEX: 3}  # whose edges a span takes when several agree

TOLERANCE_MS = 4000  # two sources agree when both their ends are this close
SNAP_MS = 1500  # an edge moves onto a hard cut this close to it
END_SNAP_MS = 2500  # credits ending this close to the end of the file end with it
SAME_MS = 1000  # an existing skip this close to a pick at both ends is the same skip
MIN_CONFIRMED_MS = 8000  # what the comparison must have confirmed inside a span, at least, to back it ...
MIN_CONFIRMED_SHARE = 0.1  # ... and at least this much of it
UNCONFIRMED_INTRO_MS = 5000  # an intro is sure only if the comparison left no more than this (or a tenth) unconfirmed
SURE_SIGNALS = 3  # sources that must agree, the comparison counting as one, for a pick to be sure
SURE_SOURCES = 2  # ... of which this many must be other than the comparison


@dataclass(frozen=True)
class Source:
    """One source's opinion of a kind: who, in what role, and where (on this file's clock)."""

    role: str
    name: str
    start_ms: int
    end_ms: int


@dataclass(frozen=True)
class Pick:
    kind: str
    start_ms: int
    end_ms: int
    final: bool  # credits that run to the very end of the file
    sure: bool
    agree: tuple[Source, ...]  # the sources behind it, best first
    compared: bool  # the comparison with other episodes backs it
    dissent: tuple[Source, ...]  # sources that agree on one end but not the other
    notes: tuple[str, ...]  # plain sentences about what was snapped, capped or doubtful


def _close(a: Source, b: Source) -> bool:
    return abs(a.start_ms - b.start_ms) <= TOLERANCE_MS and abs(a.end_ms - b.end_ms) <= TOLERANCE_MS


def _merged(spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(a, b) for a, b in out]


def _overlap(spans: Sequence[tuple[int, int]], lo: int, hi: int) -> int:
    return sum(max(0, min(b, hi) - max(a, lo)) for a, b in _merged(spans))


def _nearest(cuts: Sequence[int], near: int) -> int | None:
    return min(cuts, key=lambda t: (abs(t - near), t)) if cuts else None


def _clock(ms: int) -> str:
    total = max(0, ms) / 1000
    minutes, seconds = divmod(total, 60)
    return f"{int(minutes)}:{seconds:04.1f}"


def decide(
    kind: str,
    duration_ms: int,
    sources: Sequence[Source],
    *,
    story_from_ms: int | None = None,
    confirmed: Sequence[tuple[int, int]] = (),
    unconfirmed: Sequence[tuple[int, int]] = (),
    cuts: Callable[[int, int], Sequence[int]] | None = None,
) -> Pick | None:
    """The span the sources agree on for ``kind``, or None when no two of them (the comparison counting as one) agree.

    ``sources`` are the opinions of the chapters, online databases, the model and Plex; ``story_from_ms`` is where the
    story resumes after the ending when the chapters show it (nothing the credits cover may reach past it);
    ``confirmed`` are the stretches the comparison with other episodes confirmed and ``unconfirmed`` those it could not
    (for an intro, much of the span unconfirmed keeps it from being sure); ``cuts(lo, hi)`` returns the hard cuts of the
    picture between two times."""
    credits = kind == "credits"
    notes: list[str] = []
    opinions: list[Source] = []
    for s in sorted(sources, key=lambda s: (RANK[s.role], s.name, s.start_ms, s.end_ms)):
        end = duration_ms if credits and s.end_ms >= duration_ms - END_SNAP_MS else min(s.end_ms, duration_ms)
        start = max(0, s.start_ms)
        if end > start:
            opinions.append(Source(s.role, s.name, start, end))
    capped: list[Source] = []
    if story_from_ms is not None:
        capped = [s for s in opinions if s.end_ms > story_from_ms + TOLERANCE_MS]
        opinions = [s for s in opinions if s not in capped]
        if capped:
            notes.append(
                f"{_names(capped)} put the end of the credits after {_clock(story_from_ms)}, but the chapters show the "
                "story carrying on there, so the credits stop at the end of their chapter."
            )
    pieces = _merged(confirmed)

    def backing(span: Source) -> tuple[bool, bool]:
        """(the comparison backs ``span``, something it confirmed contradicts it)."""
        lo, hi = span.start_ms - TOLERANCE_MS, span.end_ms + TOLERANCE_MS
        inside = [(a, b) for a, b in pieces if a >= lo and b <= hi]
        if len(inside) != len(pieces):
            return False, bool(pieces)
        total = sum(b - a for a, b in inside)
        return total >= max(MIN_CONFIRMED_MS, MIN_CONFIRMED_SHARE * (span.end_ms - span.start_ms)), False

    best = None
    for candidate in opinions:
        agree = [s for s in opinions if _close(candidate, s)]
        compared, conflict = backing(candidate)
        score = (len(agree) + compared, -min(RANK[s.role] for s in agree))
        if best is None or score > best[0]:
            best = (score, agree, compared, conflict)
    if best is None:
        return None
    (total, _), agree, compared, conflict = best
    if total < 2:
        return None
    edge = agree[0]
    start, end = edge.start_ms, edge.end_ms
    snapped = []
    if cuts is not None:
        if not (kind == "intro" and start <= SNAP_MS):
            cut = _nearest(cuts(max(0, start - SNAP_MS), min(duration_ms, start + SNAP_MS)), start)
            if cut is not None and cut != start and cut < end:
                start = cut
                snapped.append("start")
        if end < duration_ms:
            cut = _nearest(cuts(max(0, end - SNAP_MS), min(duration_ms, end + SNAP_MS)), end)
            if cut is not None and cut != end and cut > start:
                end = cut
                snapped.append("end")
    if snapped:
        notes.append(
            f"The {' and '.join(snapped)} moved onto the nearest cut of the picture (now {_clock(start)} to {_clock(end)})."
        )
    final = credits and end >= duration_ms
    dissent = tuple(
        s
        for s in opinions
        if s.role != PLEX
        and s not in agree
        and (abs(s.start_ms - start) <= TOLERANCE_MS) != (abs(s.end_ms - end) <= TOLERANCE_MS)
    )
    if dissent:
        notes.append(f"{_names(dissent)} agree on one end but not the other, so this needs a look.")
    if conflict:
        notes.append(
            "The comparison with other episodes confirmed something outside this stretch, so this needs a look."
        )
    loose = False
    if kind == "intro":
        left = _overlap(unconfirmed, start, end)
        loose = left > max(UNCONFIRMED_INTRO_MS, 0.1 * (end - start))
        if loose:
            notes.append("Much of the intro was not found in other episodes, so this needs a look.")
    sure = (
        len(agree) + compared >= SURE_SIGNALS
        and len(agree) >= SURE_SOURCES
        and not dissent
        and not conflict
        and not loose
        and not any(s.role != PLEX for s in capped)
    )
    return Pick(kind, start, end, final, sure, tuple(agree), compared, dissent, tuple(notes))


def _names(sources: Sequence[Source]) -> str:
    names = list(dict.fromkeys(s.name for s in sources))
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def same_span(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    """Whether two spans are one skip for any practical purpose (within a second at both ends)."""
    return abs(a_start - b_start) <= SAME_MS and abs(a_end - b_end) <= SAME_MS


def disputed(
    start_ms: int, end_ms: int, confirmed: Sequence[tuple[int, int]], spans: Sequence[tuple[int, int]]
) -> bool:
    """Whether what the other sources found speaks against a span only the model suggested: a span several of them
    agree on (``spans``, see :func:`decide`) that is not this one at both ends, or a stretch the comparison confirmed
    beyond it (the conflict :func:`decide` looks for). The model's word alone does not outweigh either, so such a span
    is never sent by itself."""
    if any(abs(a - start_ms) > TOLERANCE_MS or abs(b - end_ms) > TOLERANCE_MS for a, b in spans):
        return True
    lo, hi = start_ms - TOLERANCE_MS, end_ms + TOLERANCE_MS
    return any(a < lo or b > hi for a, b in _merged(confirmed))


def drafted(kind: str, ranges, evidence) -> tuple[list[Source], list[tuple[int, int]], list[tuple[int, int]]]:
    """What a draft's own ranges say about ``kind``, as ``(the model's opinions, confirmed stretches, unconfirmed
    stretches)``: the model's suggestions rated high or medium (also the one an earlier cross-check took into itself), the skips the comparison confirmed (a hole filled
    between two of them counts), and the keeps it left because it could not confirm them."""
    grades = {e.id: (e.metrics.get("local_model") or {}).get("confidence") for e in evidence}
    signals = {e.id: (e.metrics.get("consensus") or {}).get("signals", ()) for e in evidence}
    vision: list[Source] = []
    confirmed: list[tuple[int, int]] = []
    unconfirmed: list[tuple[int, int]] = []
    for r in ranges:
        if r.kind != kind or r.review_status == "rejected":
            continue
        if r.suggested_by == (SOURCE_NAME,) and r.review_status == "proposed":
            # an earlier cross-check took the model's suggestion into itself: the model's opinion stays one of the signals
            vision.extend(
                Source(VISION, localvision.DISPLAY_NAME, s["start_ms"], s["end_ms"])
                for i in r.evidence_ids
                for s in signals.get(i, ())
                if s["role"] == VISION
            )
            continue
        if r.origin == "detector":
            if r.action == "skip":
                confirmed.append((r.start_ms, r.end_ms))
            elif r.reason_code == "native_signal_unknown":
                unconfirmed.append((r.start_ms, r.end_ms))
        elif r.action == "skip" and r.origin in SUGGESTION_ORIGINS and localvision.SOURCE_NAME in r.suggested_by:
            grade = next((grades.get(i) for i in r.evidence_ids if grades.get(i)), None)
            if r.suggested_by == (localvision.SOURCE_NAME,) and grade not in (localvision.HIGH, localvision.MEDIUM):
                continue
            vision.append(Source(VISION, localvision.DISPLAY_NAME, r.start_ms, r.end_ms))
    return vision, confirmed, unconfirmed
