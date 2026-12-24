"""Does somebody of the episode talk under a skip? Decided from the subtitle lines inside it.

A skip may not contain a spoken line of the episode or a gag. Songs of the show (the theme and the ending song, also with
words), the next-episode preview and the talk around it, trailers, promos, captions, sound descriptions and website names
are not story. The words alone do not tell these apart reliably, the season does, so in this order:

1. A line that crosses the skip's start with more than a moment of its voice is talk under the skip, whatever the show.
2. What the text says by itself: note signs, romaji lyrics, sound descriptions, caption credits, subtitle styles named
   for songs, "next time on" and what follows it.
3. What the season shows: lines that other episodes have in the same part (the theme or ending song), and what the
   owner's confirmed skips have at the same place (talk there in most of them is the show's habit, a preview or a
   trailer; silence there makes this talk a finding).
4. Only what is still open is put to the local model, as "talking or a song?". Without its answer there is no answer.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Collection, Sequence
from difflib import SequenceMatcher
from typing import NamedTuple

from .subtitlelines import Line

END_MS = 350  # a line that starts in the last this much of the skip does not count
TAIL_MS = 350  # a line that began before the skip and runs at most this much into it does not count ...
VOICE_MS = 300  # ... nor one whose voice is over within this much: a subtitle stays on longer than the voice ...
CHARS_PER_S = 14  # ... which lasts about a second for this many characters
THEME_EPISODES = 2  # the same words in the same part of this many other episodes are the show's theme ...
THEME_LINES = 2  # ... when this many lines of the part are like that: one line alone is a narrator's closing words
THEME_CHARS = 8  # shorter lines ("Yeah.") repeat by chance, unless they stand at the same place:
PLACE_MS = 3000  # ... within this much of the same time after the skip's start ...
ALIKE = 0.6  # ... with words at least this alike: automatic subtitles write a sung line differently every time
TAG_EPISODES = 3  # one line alone is the show's tag when this many others have it at the same place ...
TAG_AFTER_MS = 4000  # ... this far into the part: at its very start it may be a narrator's usual closing words
SUNG_WORDS = 4  # a shout this short between two sung lines belongs to the song ...
SUNG_GAP_MS = 4000  # ... when they are no further off than this
TO_END_MS = 10_000  # a skip that ends this close to the file's end runs to its end
MIN_SKIP_MS = 10_000  # less than this left is no skip
HABIT_MIN = 3  # this many confirmed skips of the season (else of the show) reach the same place ...
HABIT_SHARE = 0.7  # ... and when this share of them have talk there, talk there is what the show does ...
SILENT_SHARE = 0.5  # ... and below this share they are silent there
CROSS_MS = 200  # a line that began more than this before the skip runs over its start
HABIT_NEAR_MS = 5000  # talk this close to the place is talk there
NEXT_BEFORE_MS = 10_000  # "next time on" said this shortly before the skip already makes it a preview
BLOCK_GAP_MS = 4000  # lines closer than this are one block for the model ...
BLOCK_LINES = 30  # ... of at most this many
EDGE_SLACK_MS = 2000
THROUGH_LINES = 4  # this many spoken lines inside a confirmed opening, filling this much of it, are no story but
THROUGH_SHARE = 0.3  # a track out of step

_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)")
_ASTERISKS = re.compile(r"\*[^*]*\*")
_SPEAKER = re.compile(r"(^|[-–]\s*)[A-Z][A-Z0-9 .'&#]{0,30}:")
# Note signs, also as subtitles read off pictures spell them: "j”", "#" or a lone "*".
_NOTES = re.compile(r"[♪♫¶]|^\s*#|#\s*$|(^|\s)[jJ][“”\"](\s|$)|(^|[-:]\s*)\*\s|\s\*\s*($|-)")
_CAPTION = re.compile(
    r"captioned|captioning|closed caption|captions? (paid for|made possible|by)\b|sub(title)?s? by|synced|"
    r"corrected by|ripped by|sponsored by|translator:|translation editor|www\.|https?:|\.(com|org|net)\b|"
    r"psdh|opensubtitles",
    re.IGNORECASE,
)
_SPONSOR = re.compile(r"^and [A-Z][A-Z0-9 .&'\[\]]*[A-Z\]][.\]]?$")  # "and NICKELODEON": a credit's second half
_SONG_STYLE = re.compile(r"\b(op|ed|opening|ending|song|lyrics?|romaji|kanji|karaoke)\b")
_WORD = re.compile(r"[^\W_]+")
_HALF_BRACKET = re.compile(r"^[^\[(]*[\])]|[\[(][^\])]*$")  # a sound description split over two subtitles
# One Japanese syllable written in Latin letters, and the short words that look like one but are English.
_ROMAJI = re.compile(
    r"(?:(?:sh|ch|ts|[kgnhbpmr]y|[kstp](?=[kstp]))?(?:[kgsztdnhbpmyrwfjc]?[aeiou])|n(?![aeiouy])|[kstpc](?=[kstc]))+"
)
_ENGLISH = frozenset("a i be he me we no so do go to on one oh ah ha haha yeah hey wow mama papa banana".split())
# Where a preview or a network's promo announces itself: it and all that follows are no story. The first pattern counts
# for every skip, the second only for a skip that runs to the file's end.
_NEXT_TIME_ON = re.compile(r"\b(next time,? on|this season on|next week( on)?)\b", re.IGNORECASE)
_NEXT = re.compile(
    r"\bnext time\b[,:.!]? *(on\b|[\"“'])|\bnext time[:,]|\bon the next\b|\bnext,? episode\b|\bnext (week )?on\b|"
    r"\bpreview\b|\btaisho\b|次回|\bshows to check out\b|\bto learn more\b|\bnext on\b|\bjust watched\b|"
    r"\bdone (hanging|watching)\b|\bstick around\b|\ball[- ]new,|\bfunniest night on television\b|"
    r"\b(sun|mon|tues|wednes|thurs|fri|satur)days? (nights? )?on (fox|nbc|abc|cbs|hbo|amc)\b",
    re.IGNORECASE,
)


def _spoken_part(text: str) -> str:
    """The text without speaker names, sound descriptions and dashes."""
    text = _SPEAKER.sub(r"\1", _HALF_BRACKET.sub(" ", _BRACKETS.sub(" ", text)))
    return " ".join(text.split()).strip(" -–.…\"'")


def said(line: Line) -> str:
    """The words of a line, for comparing one line with another."""
    return " ".join(_WORD.findall(_spoken_part(line.text).lower()))


def _romaji(line: Line) -> bool:
    """A Japanese lyric written in Latin letters: nobody of an English subtitle track talks like that."""
    words = said(line).split()
    if len(words) < 2 or not all(_ROMAJI.fullmatch(word) for word in words):
        return False
    return sum(word not in _ENGLISH for word in words) >= 2 and sum(map(len, words)) >= 8


def sung(line: Line) -> bool:
    """Whether the line says by itself that it is a song."""
    if _NOTES.search(line.text) or _SONG_STYLE.search(line.style.lower().replace("_", " ").replace("-", " ")):
        return True
    bare = _spoken_part(line.text)
    if len(bare.split()) > 2 and bare.startswith("*") and bare.endswith("*"):
        return True
    return _romaji(line)


def speech(line: Line) -> bool:
    """Whether the line by itself can be somebody talking: not sung, not a sound description, not a caption credit."""
    if sung(line) or _CAPTION.search(line.text) or _SPONSOR.match(line.text):
        return False
    return bool(_WORD.search(_ASTERISKS.sub(" ", _spoken_part(line.text))))


def _around(lines: Sequence[Line]) -> set[Line]:
    """The lines that what stands around them rules out: the translation shown together with a romaji lyric, a short
    shout between two sung lines, and the second half of a caption credit ("and TOYOTA.")."""
    romaji = [line.start_ms for line in lines if _romaji(line)]
    found = {line for line in lines if any(abs(line.start_ms - at) <= 150 for at in romaji)}
    for before, line in zip(lines, lines[1:], strict=False):
        if _CAPTION.search(before.text) and said(line).startswith("and ") and line.start_ms - before.end_ms <= 500:
            found.add(line)
    for before, line, after in zip(lines, lines[1:], lines[2:], strict=False):
        if (
            len(said(line).split()) <= SUNG_WORDS
            and sung(before)
            and sung(after)
            and line.start_ms - before.end_ms <= SUNG_GAP_MS
            and after.start_ms - line.end_ms <= SUNG_GAP_MS
        ):
            found.add(line)
    return found


def theme(lines: Sequence[Line], start_ms: int, others: Sequence[tuple[Sequence[Line], int]]) -> set[Line]:
    """The lines that other episodes of the show have in the same part, ``others`` being each one's ``(lines, start of
    that part)``: the show's theme or ending song. A line counts when at least ``THEME_EPISODES`` of them have it, the
    same words anywhere or words alike at the same place."""
    theirs = [
        (
            {words for line in found if len(words := said(line)) >= THEME_CHARS},
            [(said(x), x.start_ms - at) for x in found],
        )
        for found, at in others
    ]
    if len(theirs) < THEME_EPISODES:
        return set()
    found = set()
    for line in lines:
        words, place = said(line), line.start_ms - start_ms
        if not words or _CAPTION.search(line.text):
            continue
        matcher = SequenceMatcher(autojunk=False)
        matcher.set_seq2(words)
        episodes = 0
        for exact, placed in theirs:
            if words in exact:
                episodes += 1
                continue
            for other, at in placed:
                if abs(at - place) <= PLACE_MS and other:
                    matcher.set_seq1(other)
                    if matcher.quick_ratio() >= ALIKE and matcher.ratio() >= ALIKE:
                        episodes += 1
                        break
        if episodes >= THEME_EPISODES:
            found.add(line)
    if len(found) >= THEME_LINES:
        return found
    # One line alone is the show's tag when most others have it word for word at the same place, well inside the part.
    heard = [{(said(x), (x.start_ms - at) // 2000) for x in other} for other, at in others]
    return {
        line
        for line in lines
        if line.start_ms - start_ms >= TAG_AFTER_MS
        and sum(any((said(line), (line.start_ms - start_ms) // 2000 + d) in one for d in (-1, 0, 1)) for one in heard)
        >= TAG_EPISODES
    }


def counts(line: Line, start_ms: int, end_ms: int) -> bool:
    """Whether enough of the line lies inside the skip for it to be talk under the skip."""
    if line.start_ms >= end_ms - END_MS or line.end_ms <= start_ms:
        return False
    if line.start_ms >= start_ms:
        return True
    return line.end_ms - start_ms > TAIL_MS and _voice_end(line) - start_ms > VOICE_MS


def _voice_end(line: Line) -> int:
    return min(line.end_ms, line.start_ms + len(_spoken_part(line.text)) * 1000 // CHARS_PER_S)


def _crosses(line: Line, start_ms: int) -> bool:
    return line.start_ms < start_ms - CROSS_MS


class Answered(NamedTuple):
    """Another episode's skip that the owner confirmed, with the lines inside it."""

    lines: Sequence[Line]
    start_ms: int
    end_ms: int
    duration_ms: int


def _announced_ms(lines: Sequence[Line]) -> float:
    return min((x.start_ms for x in lines if _NEXT_TIME_ON.search(x.text) or _NEXT.search(x.text)), default=math.inf)


def habit(line: Line, start_ms: int, duration_ms: int, answered: Sequence[Answered]) -> tuple[bool | None, int]:
    """What the owner's confirmed skips say about ``line``: True when it is the show's habit (so no story), False when
    they are silent where it stands (so it is), None when too few of them reach that place or they differ. With it,
    how many of them reach that place.

    The same words in ``HABIT_MIN`` confirmed skips are the show's tag. Else the place counts, from the skip's start and
    from the file's end. Talk another episode announced ("next time on") is not counted: it says nothing about talk
    that comes without the announcement, such as a last scene after the story."""
    words = said(line)
    if len(words) >= THEME_CHARS and sum(any(said(x) == words for x in o.lines) for o in answered) >= HABIT_MIN:
        return True, len(answered)
    shares, reached = [], 0
    for place in (
        lambda other: other.start_ms + line.start_ms - start_ms,
        lambda other: other.duration_ms - duration_ms + line.start_ms,
    ):
        covering = [other for other in answered if other.start_ms <= place(other) < other.end_ms]
        if len(covering) < HABIT_MIN:
            continue
        talking = 0
        for other in covering:
            announced = _announced_ms(other.lines)
            talking += any(
                x.start_ms < announced and abs(x.start_ms - place(other)) <= HABIT_NEAR_MS and speech(x)
                for x in other.lines
            )
        shares.append(talking / len(covering))
        reached = max(reached, len(covering))
    if not shares:
        return None, 0
    if max(shares) >= HABIT_SHARE:
        return True, reached
    return (False if max(shares) < SILENT_SHARE else None), reached


def candidates(
    lines: Sequence[Line],
    start_ms: int,
    end_ms: int,
    duration_ms: int,
    *,
    repeated: Collection[Line] = frozenset(),
    edges_only: bool = False,
) -> list[Line]:
    """The lines inside the skip that the text and the season's theme cannot rule out.

    ``repeated`` are the lines other episodes have too (``theme``). ``edges_only`` is for a
    skip that pictures or sound confirm as a whole (a season's opening): words in its middle are then the subtitle file's
    mistake (another episode's text, or out of step), and only a voice that runs over its start or its end counts. A line
    that crosses the start is ruled out by the text alone, never by the season."""
    lines = sorted(lines)
    out = [line for line in lines if counts(line, start_ms, end_ms) and speech(line)]
    at_end = duration_ms - end_ms <= TO_END_MS
    announced = next(
        (
            line.start_ms
            for line in lines
            if line.start_ms >= start_ms - NEXT_BEFORE_MS
            and (_NEXT_TIME_ON.search(line.text) or (at_end and _NEXT.search(line.text)))
        ),
        None,
    )
    if announced is not None:
        out = [line for line in out if line.start_ms < announced]
    if edges_only:
        out = [line for line in out if _crosses(line, start_ms) or _voice_end(line) > end_ms]
    around = _around(lines)
    return [line for line in out if line not in around and (_crosses(line, start_ms) or line not in repeated)]


def out_of_step(lines: Sequence[Line], opening_start_ms: int, opening_end_ms: int) -> bool:
    """Whether the subtitle track talks straight through an opening that pictures or sound confirm, so that its times
    (or its whole text) belong to something else and it answers nothing about this file."""
    inside = [
        line
        for line in lines
        if line.start_ms >= opening_start_ms + EDGE_SLACK_MS
        and line.end_ms <= opening_end_ms - EDGE_SLACK_MS
        and speech(line)
    ]
    covered = sum(line.end_ms - line.start_ms for line in inside)
    return len(inside) >= THROUGH_LINES and covered >= THROUGH_SHARE * (opening_end_ms - opening_start_ms)


QUESTION = (
    "Subtitle lines from one stretch of a TV episode:\n{}\n\nAre these people talking, or the lyrics of a song? "
    "Answer with only the JSON object."
)
SCHEMA = {
    "type": "object",
    "properties": {"answer": {"type": "string", "enum": ["talking", "song"]}},
    "required": ["answer"],
    "additionalProperties": False,
}

# ``(question, schema) -> the model's JSON object, or None``
Ask = Callable[[str, dict], "dict | None"]

# Why a line counts as talk of the episode.
CROSSES = "crosses the start"
RUNS_OVER = "runs over the end"  # of an opening that pictures, sound or the season confirm
SILENT = "the season's confirmed skips are silent there"
MODEL = "the model says it is talk"
# The reasons sure enough to hold a send back on. Measured on skips the owner judged, only a line that crosses the start
# stays under 2 false alarms in 100 on clean credits and on openings; the others are written down only (DESIGN.md).
CERTAIN = frozenset({CROSSES})


class Talk(NamedTuple):
    """A line of talk under a skip: what says so, and for ``SILENT`` how many confirmed skips reach its place."""

    line: Line
    why: str
    reached: int = 0

    @property
    def certain(self) -> bool:
        return self.why in CERTAIN


def _blocks(lines: Sequence[Line]) -> list[list[Line]]:
    out: list[list[Line]] = []
    for line in lines:
        if out and line.start_ms - out[-1][-1].end_ms <= BLOCK_GAP_MS and len(out[-1]) < BLOCK_LINES:
            out[-1].append(line)
        else:
            out.append([line])
    return out


def story(
    lines: Sequence[Line],
    start_ms: int,
    end_ms: int,
    duration_ms: int,
    ask: Ask,
    *,
    answered: Sequence[Answered] = (),
    **rules,
) -> tuple[list[Talk], bool]:
    """``(talk, complete)``: the lines of talk that belong to the episode inside the skip, each with what says so, in
    time order. ``complete`` is False when only the model could tell about some lines and it gave no answer: ``talk``
    is then only what was found without it. ``rules`` are ``candidates``' keywords."""
    found: list[Talk] = []
    open_lines: list[Line] = []
    for line in candidates(lines, start_ms, end_ms, duration_ms, **rules):
        if _crosses(line, start_ms):
            found.append(Talk(line, CROSSES))
        elif rules.get("edges_only"):
            found.append(Talk(line, RUNS_OVER))
        else:
            usual, reached = habit(line, start_ms, duration_ms, answered)
            if usual is False:
                found.append(Talk(line, SILENT, reached))
            elif usual is None:
                open_lines.append(line)
    for block in _blocks(open_lines):
        answer = ask(QUESTION.format("\n".join(line.text[:160] for line in block)), SCHEMA)
        if not answer or answer.get("answer") not in ("talking", "song"):
            return sorted(found), False
        if answer["answer"] == "talking":
            found += [Talk(line, MODEL) for line in block]
    return sorted(found), True


def free_stretch(talk: Sequence[Line], start_ms: int, end_ms: int) -> tuple[int, int] | None:
    """The longest stretch of the skip that holds none of the ``talk``: it starts after the last line in front of it and
    ends before the first line behind it, so it is never wider than the skip at either end. None when no stretch of
    ``MIN_SKIP_MS`` is left (talk all through it)."""
    best, free_from = (start_ms, start_ms), start_ms
    for line in sorted(talk):
        best = max(best, (free_from, min(line.start_ms, end_ms)), key=lambda span: span[1] - span[0])
        free_from = max(free_from, line.end_ms)
    best = max(best, (free_from, end_ms), key=lambda span: span[1] - span[0])
    return best if best[1] - best[0] >= MIN_SKIP_MS else None
