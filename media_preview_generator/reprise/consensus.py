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
* a *lesson* (see ``patterns``: what the owner's confirmed episodes of this show taught) may place an edge where the
  owner's own spans always are, and, once it moved an edge, counts as one more signal; it never makes a span by itself;
* it is *sure* when at least :data:`SURE_SIGNALS` sources agree, no source that starts and ends elsewhere contradicts it,
  the comparison found nothing in the way, the sources are within :data:`EDGE_MS` of each other at each edge (unless a
  lesson settles that edge) and the span is not shorter than :data:`MIN_SURE_MS`.

It decides nothing about Plex and sends nothing: the caller turns a pick into a suggestion the owner can approve in
one tap, and the automatic sender treats a sure one like any other confident suggestion, under the owner's switches.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import NamedTuple

from . import chapters, localvision, reviewrules
from .models import SUGGESTION_ORIGINS, CandidateWindow, Lesson

SOURCE_NAME = "Cross-check"  # as a suggestion's ``suggested_by``
DISPLAY_NAME = "Cross-checked"  # what the owner reads in its place
SOURCE_REASON = "several sources that agree"  # the same, in the sentence "Suggested by ..."
LOGIC = "cross-check-4"  # changes whenever the rules below do: episodes are looked at again with the new ones

CHAPTER, ONLINE, VISION, PLEX = "chapter", "online", "vision", "plex"
PATTERN = "pattern"  # what the owner's confirmed episodes of the show have in common (see ``showpattern``): it only backs a reading
PICTURES = "pictures"  # the season's ending song, found by its pictures: only ever a skip where nothing else has one
RANK = {CHAPTER: 0, ONLINE: 1, VISION: 2, PLEX: 3, PATTERN: 4}  # whose edges a span takes when several agree
HABIT_NAME = "Your confirmed episodes"

TOLERANCE_MS = 4000  # two sources agree when both their ends are this close
SNAP_MS = 1500  # an edge moves onto a hard cut this close to it
END_SNAP_MS = 2500  # credits ending this close to the end of the file end with it
SAME_MS = 1000  # an existing skip this close to a pick at both ends is the same skip
MIN_CONFIRMED_MS = 8000  # what the comparison must have confirmed inside a span, at least, to back it ...
MIN_CONFIRMED_SHARE = 0.1  # ... and at least this much of it
UNCONFIRMED_INTRO_MS = 5000  # an intro is sure only if the comparison left no more than this (or a tenth) unconfirmed
MIN_SURE_MS = {"intro": 15000, "credits": 10000}  # a shorter span is never sure: a few seconds are easy to misplace
SURE_SIGNALS = 3  # sources that must agree, the comparison counting as one, for a pick to be sure
SURE_SOURCES = 2  # ... of which this many must be other than the comparison
PREVIEW_MS = 1500  # a source's credits end this close to where the chapters' preview begins is the chapters' credits
TAUGHT_MS = 20000  # what a lesson may move an edge by, at most
EDGE_MS = 1500  # a pick is sure only where its sources (and the confirmed stretch) are this close at each edge
HABIT_MS = EDGE_MS  # a reading backs, and is backed by, the show's pattern where each of its edges is this close to it
SETTLES = 0.7  # a lesson settles an edge (no second opinion needed) only if it can be counted on to hold at least this often (``Lesson.floor``)
PAUSED_NOTE = (
    "Reprise's own spans for this show were wrong on episodes you confirmed lately, so it waits for your approval."
)
RUN = "run"  # the comparison's confirmed stretch, as one more opinion a lesson may be about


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
    learned: bool = False  # an edge follows what the owner's confirmed episodes of the show taught

    @property
    def patterned(self) -> bool:
        """The show's confirmed pattern is one of the sources behind it (and so is a reading of this very episode)."""
        return any(s.role == PATTERN for s in self.agree)


@dataclass(frozen=True)
class Habit:
    """Where the owner's confirmed episodes of a show put one kind, on this file's clock (``showpattern`` makes it)."""

    start_ms: int
    end_ms: int


def _close(a: Source, b: Source) -> bool:
    return abs(a.start_ms - b.start_ms) <= TOLERANCE_MS and abs(a.end_ms - b.end_ms) <= TOLERANCE_MS


def merged(spans: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    out: list[list[int]] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1]:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return [(a, b) for a, b in out]


def _overlap(spans: Sequence[tuple[int, int]], lo: int, hi: int) -> int:
    return sum(max(0, min(b, hi) - max(a, lo)) for a, b in merged(spans))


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
    lessons: Sequence[Lesson] = (),
    marks: Sequence[tuple[str, int, int]] = (),
    habit: Habit | None = None,
) -> Pick | None:
    """The span the sources agree on for ``kind``, or None when no two of them (the comparison counting as one) agree.

    ``sources`` are the opinions of the chapters, online databases, the model and Plex; ``story_from_ms`` is where the
    story resumes after the ending when the chapters show it (nothing the credits cover may reach past it);
    ``confirmed`` are the stretches the comparison with other episodes confirmed and ``unconfirmed`` those it could not
    (for an intro, much of the span unconfirmed keeps it from being sure); ``cuts(lo, hi)`` returns the hard cuts of the
    picture between two times; ``lessons`` are what the show taught (see ``patterns``); ``marks`` are the file's chapters
    (title, start, end), whose named boundaries the edges are put on in the end (see ``reviewrules.snap_to_chapters``).

    ``habit`` is where the owner's confirmed episodes of the show put this kind. It never makes a span: it is a second
    opinion for a reading of this very episode (the model's, or the comparison's confirmed stretch) that lies at it at
    both ends, within ``HABIT_MS``. Without such a reading, or when the sources already make a sure pick, it is not used."""
    if habit is not None:
        plain = decide(
            kind,
            duration_ms,
            sources,
            story_from_ms=story_from_ms,
            confirmed=confirmed,
            unconfirmed=unconfirmed,
            cuts=cuts,
            lessons=lessons,
            marks=marks,
        )
        if (plain is not None and plain.sure) or not _read_like(kind, duration_ms, sources, confirmed, habit):
            return plain
        backed = decide(
            kind,
            duration_ms,
            [*sources, Source(PATTERN, HABIT_NAME, habit.start_ms, habit.end_ms)],
            story_from_ms=story_from_ms,
            confirmed=confirmed,
            unconfirmed=unconfirmed,
            cuts=cuts,
            lessons=lessons,
            marks=marks,
        )
        return backed if backed is not None and backed.sure and backed.patterned else plain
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
    pieces = merged(confirmed)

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
    learned, settled = False, [False, False]
    if lessons:
        start, end, taught, settled = _taught(
            lessons,
            kind,
            duration_ms,
            agree,
            (pieces[0][0], pieces[-1][1]) if pieces else None,
            start,
            end,
            story_from_ms is None,
        )
        notes.extend(taught)
        learned = bool(taught)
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
    run = (pieces[0][0], pieces[-1][1]) if pieces else None
    unsettled = [
        name
        for at, name in enumerate(("start", "end"))
        if not settled[at] and _spread(agree, run, at, end if at else start) > EDGE_MS
    ]
    if unsettled:
        notes.append(
            f"The sources are more than {EDGE_MS / 1000:g} s apart on the {' and '.join(unsettled)}, "
            "so this needs a look."
        )
    loose = False
    if kind == "intro":
        left = _overlap(unconfirmed, start, end)
        loose = left > max(UNCONFIRMED_INTRO_MS, 0.1 * (end - start))
        if loose:
            notes.append("Much of the intro was not found in other episodes, so this needs a look.")
    short = end - start < MIN_SURE_MS[kind]
    if short:
        notes.append(
            f"The {kind} would be only {(end - start) / 1000:.0f} s long, too short for Reprise to send by itself, "
            "so this needs a look."
        )
    patterned = any(s.role == PATTERN for s in agree)
    if patterned:
        notes.append(
            f"Your confirmed episodes of this show have their {kind} at about this place too, which backs the reading."
        )
    # the show's pattern is the second signal for a reading of this episode (the model's, or the comparison's stretch)
    read = patterned and (compared or any(s.role == VISION for s in agree))
    sure = (
        (len(agree) + compared + learned >= SURE_SIGNALS and len(agree) >= SURE_SOURCES or read)
        and not dissent
        and not conflict
        and not loose
        and not unsettled
        and not short
        and not any(s.role != PLEX for s in capped)
    )
    if marks:
        start, end, moved = reviewrules.snap_to_chapters(start, end, marks, duration_ms=duration_ms)
        if moved:
            notes.extend(moved)
            final = credits and end >= duration_ms
            sure = sure and end - start >= MIN_SURE_MS[kind]
    return Pick(kind, start, end, final, sure, tuple(agree), compared, dissent, tuple(notes), learned)


def _read_like(
    kind: str, duration_ms: int, sources: Sequence[Source], confirmed: Sequence[tuple[int, int]], habit: Habit
) -> bool:
    """Whether a reading of this very episode (the model's, or the stretch the comparison confirmed) lies at the habit at
    both ends, within ``HABIT_MS`` (credits that run to the end of the file end with it)."""

    def end_of(end: int) -> int:
        return duration_ms if kind == "credits" and end >= duration_ms - END_SNAP_MS else min(end, duration_ms)

    readings = [(s.start_ms, s.end_ms) for s in sources if s.role == VISION]
    pieces = merged(confirmed)
    if pieces:
        readings.append((pieces[0][0], pieces[-1][1]))
    return any(
        abs(max(0, start) - habit.start_ms) <= HABIT_MS and abs(end_of(end) - habit.end_ms) <= HABIT_MS
        for start, end in readings
    )


_ROLE_WORDS = {
    CHAPTER: "the chapter marks",
    ONLINE: "the online databases",
    VISION: "the model",
    PLEX: "Plex",
    RUN: "the comparison with other episodes",
}


def _taught(
    lessons: Sequence[Lesson],
    kind: str,
    duration_ms: int,
    agree: Sequence[Source],
    run: tuple[int, int] | None,
    start: int,
    end: int,
    open_ended: bool,
) -> tuple[int, int, list[str], list[bool]]:
    """``(start, end, plain sentences, which edges a lesson settled)`` once what the show's lessons teach is applied to the edges of a pick. There are
    sentences only for what a lesson *changed*: an edge that merely follows a source the show's episodes showed to be
    exact says nothing new.

    A lesson speaks about an edge only through a source that is one of those that agree (or the comparison's confirmed
    stretch where it lies at the pick's own edge): the episode's own evidence has to say the same as the habit. An edge
    follows the source the lesson trusts, moved by what the owner's episodes taught; credits the owner always ran to the
    end of the file reach it (not where the chapters show a story after them, ``open_ended`` false); an intro of the
    show's usual length takes the other end from the edge that was taught."""
    edges = [start, end]
    placed = [False, False]  # an edge a lesson placed
    taught = [False, False]  # ... that the lesson held on so often that the edge needs no second opinion
    notes: list[str] = []
    for at, name in enumerate(("start", "end")):
        for lesson in lessons:
            if lesson.kind != kind or lesson.what != "edge" or lesson.edge != name or (lesson.final and not open_ended):
                continue
            if lesson.role == RUN:
                value = run[at] if run is not None and abs(run[at] - edges[at]) <= TOLERANCE_MS else None
            else:
                value = next((s.end_ms if at else s.start_ms for s in agree if s.role == lesson.role), None)
            if value is None:
                continue
            if lesson.final:
                if not lesson.gap_lo_ms <= duration_ms - value <= lesson.gap_hi_ms:
                    continue
                moved = duration_ms
                note = (
                    f"The credits run to the end of the file, as in {lesson.episodes} of the {lesson.of} episodes you "
                    f"confirmed where {_ROLE_WORDS[lesson.role]} stopped about {(duration_ms - value) / 1000:.0f} s short."
                )
            else:
                moved = value + lesson.delta_ms
                exact = abs(lesson.delta_ms) <= SAME_MS
                note = (
                    f"The {name} follows {_ROLE_WORDS[lesson.role]}, "
                    + (
                        "which matched"
                        if exact
                        else "which you moved by " + f"{lesson.delta_ms / 1000:+.1f} s to match"
                    )
                    + f" your times in {lesson.episodes} of the {lesson.of} episodes you confirmed."
                )
            candidate = [*edges]
            candidate[at] = moved
            if abs(moved - edges[at]) > TAUGHT_MS or not 0 <= candidate[0] < candidate[1] <= duration_ms:
                continue
            if abs(moved - edges[at]) > SAME_MS:
                notes.append(note)
            edges, placed[at], taught[at] = candidate, True, lesson.floor >= SETTLES
            break
    length = next((x for x in lessons if x.kind == kind and x.what == "length"), None)
    if length is not None and placed[0] != placed[1] and abs(edges[1] - edges[0] - length.length_ms) <= TOLERANCE_MS:
        at = 1 if placed[0] else 0
        moved = edges[0] + length.length_ms if at else edges[1] - length.length_ms
        candidate = [*edges]
        candidate[at] = moved
        if 0 <= candidate[0] < candidate[1] <= duration_ms:
            if abs(moved - edges[at]) > SAME_MS:
                notes.append(
                    f"The intro is {length.length_ms / 1000:.1f} s long, as in {length.episodes} of the {length.of} "
                    "episodes you confirmed."
                )
            edges, placed[at], taught[at] = candidate, True, taught[1 - at]
    return edges[0], edges[1], notes, taught


def _spread(agree: Sequence[Source], run: tuple[int, int] | None, at: int, edge: int) -> int:
    """How far the agreeing sources' edge ``at`` (0 start, 1 end), and the comparison's confirmed stretch where it lies
    at that edge, are from ``edge``, at most."""
    found = [s.end_ms if at else s.start_ms for s in agree]
    if run is not None and abs(run[at] - edge) <= 2 * TOLERANCE_MS:
        found.append(run[at])
    return max(abs(x - edge) for x in found)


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
    agree on (``spans``, see :func:`decide`) that is not this one at both ends (within ``TOLERANCE_MS``), or that this
    one runs past by more than ``EDGE_MS``, the slack sources need to agree at all (a skip two seconds past where they
    end is how it takes in the next episode's preview), or a stretch the comparison confirmed beyond it (the conflict
    :func:`decide` looks for). The model's word alone does not outweigh either, so such a span is never sent by itself."""
    if any(
        abs(a - start_ms) > TOLERANCE_MS or abs(b - end_ms) > TOLERANCE_MS or end_ms > b + EDGE_MS for a, b in spans
    ):
        return True
    lo, hi = start_ms - TOLERANCE_MS, end_ms + TOLERANCE_MS
    return any(a < lo or b > hi for a, b in merged(confirmed))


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


class Opinions(NamedTuple):
    """What every source says about one kind of one episode, before the sources are weighed."""

    sources: list[Source]  # the chapters, Plex's markers, the online databases and the model
    mark: chapters.Mark | None  # the chapters' own ending or opening, when they have one
    confirmed: list[tuple[int, int]]  # what the comparison with other episodes confirmed ...
    unconfirmed: list[tuple[int, int]]  # ... and what it could not


def opinions(
    kind: str,
    duration_ms: int,
    layout: Mapping[str, chapters.Mark],
    plex: Sequence[CandidateWindow],
    online: Sequence,
    ranges,
    evidence,
) -> Opinions:
    """The opinions of every source about ``kind`` (see :func:`picks` for where they come from)."""
    sources, mark = [], layout.get(kind)
    if mark is not None:
        sources.append(Source(CHAPTER, chapters.SOURCE_NAME, mark.start_ms, mark.stop_ms))
    vision, confirmed, unconfirmed = drafted(kind, ranges, evidence)
    pieces = []
    for window in plex:
        end = min(window.end_ms, duration_ms)
        if window.kind == kind and 0 <= window.start_ms < end:
            pieces.append((window.start_ms, end))
    if kind == "credits":
        pieces = _one_ending(pieces, mark, confirmed)
    sources.extend(Source(PLEX, "Plex", start, end) for start, end in pieces)
    for window in online:
        names = [name for name in window.sources if name != chapters.SOURCE_NAME]
        if window.kind == kind and names and not window.dissent:
            sources.append(Source(ONLINE, ", ".join(names), window.start_ms, window.end_ms))
    return Opinions([*sources, *vision], mark, confirmed, unconfirmed)


def _one_ending(pieces: Sequence[tuple[int, int]], mark: chapters.Mark | None, confirmed: Sequence[tuple[int, int]]):
    """Plex's credits as one piece per ending. A detector often marks an ending in fragments (the song, then the cast
    list, then the last seconds); those are one ending, not several opinions. Pieces are joined when the file's chapters
    show them inside one ending that only a preview (or nothing) follows, or when the comparison with other episodes
    confirmed the whole hole between two of them. A piece outside the ending's chapter, or a hole nothing vouches for,
    is left alone: story may lie in it."""
    ordered = sorted(pieces)
    if len(ordered) < 2:
        return ordered
    inside = mark is not None and mark.follows in ("preview", "nothing")
    runs = merged(confirmed)
    joined = [ordered[0]]
    for start, end in ordered[1:]:
        first, last = joined[-1]
        chaptered = inside and mark is not None and first >= mark.start_ms - TOLERANCE_MS and start >= first
        vouched = any(a <= last + TOLERANCE_MS and b >= start - TOLERANCE_MS for a, b in runs)
        if start <= last or chaptered or vouched:
            joined[-1] = (first, max(last, end))
        else:
            joined.append((start, end))
    return joined


def picks(
    kinds: Sequence[str],
    duration_ms: int,
    layout: Mapping[str, chapters.Mark],
    plex: Sequence[CandidateWindow],
    online: Sequence,
    ranges,
    evidence,
    cuts: Callable[[int, int], Sequence[int]] | None = None,
    lessons: Sequence[Lesson] = (),
    marks: Sequence[tuple[str, int, int]] = (),
    habits: Mapping[str, Habit] | None = None,
) -> tuple[dict[str, Pick], dict[str, int]]:
    """``({kind: Pick}, {kind: where a story chapter follows})``: the spans the sources agree on for each of ``kinds``.

    The sources are the file's chapters (``layout``, see ``chapters.layout``), Plex's markers (``plex``), the online
    databases' windows (``online``, see ``online.OnlineLookups.windows``) and what the draft's ``ranges`` and
    ``evidence`` say (the local vision model and the comparison with other episodes, see :func:`drafted`), with the hard
    ``cuts`` of the picture to put the edges on, the file's chapter ``marks`` to put them on in the end, and what the
    owner's confirmed episodes of the show taught (``lessons``, see ``patterns``). Nothing but these arguments is read, so what the live pass decides can be decided again from what
    was saved (see ``replay``)."""
    found: dict[str, Pick] = {}
    stories: dict[str, int] = {}
    for kind in kinds:
        heard = opinions(kind, duration_ms, layout, plex, online, ranges, evidence)
        mark, sources = heard.mark, heard.sources
        story = mark.stop_ms if mark is not None and mark.follows == "story" else None
        if story is not None:
            stories[kind] = story
        if mark is not None and mark.follows == "preview":
            # the chapters carry the credits through the preview, so a source whose credits stop where the preview begins
            # (the usual way databases list them) agrees with them
            sources = [
                Source(s.role, s.name, s.start_ms, mark.stop_ms)
                if s.role != CHAPTER and abs(s.end_ms - mark.end_ms) <= PREVIEW_MS
                else s
                for s in sources
            ]
        pick = decide(
            kind,
            duration_ms,
            sources,
            story_from_ms=story,
            confirmed=heard.confirmed,
            unconfirmed=heard.unconfirmed,
            cuts=cuts,
            lessons=lessons,
            marks=marks,
            habit=habits.get(kind) if habits else None,
        )
        if pick is not None:
            found[kind] = pick
    return found, stories
