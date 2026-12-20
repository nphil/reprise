"""The video file's own chapter marks as suggested intro and credits times.

Many releases carry chapters titled "Opening", "Ending", "Preview". They are read with ffprobe and offered like an
online database's times: a suggestion the owner approves, never a skip by themselves (the comparison of episodes may
confirm the same stretch, and then it is an ordinary finding). A show whose episodes mostly have the chapter, with
lengths that cluster, flags the episode whose chapter is a different length so the owner looks at it.
"""

from __future__ import annotations

import json
import re
import statistics
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import NamedTuple

from .models import OnlineWindow
from .verification_profile import PROFILE_SPEC

SOURCE_NAME = "Chapter marks"  # shown as "Chapter marks suggestion"
SOURCE_REASON = "the file's own chapter marks"  # the same, in the sentence "Suggested by ..."
AGREE_MS = PROFILE_SPEC["online"]["agree_ms"]
END_SLACK_MS = 1000  # a last chapter may end up to a second off the file's end
AGREEMENT_SHARE = 0.8  # of a show's episodes with the chapter, for its length to count as the show's
AGREEMENT_MIN_FILES = 3
CLUSTER_MS = 2000  # a chapter this close to the show's usual length is not an outlier
PROBE_TIMEOUT = 30

_INTRO = {
    "opening",
    "op",
    "intro",
    "introduction",
    "openingcredits",
    "titlesequence",
    "maintitles",
    "openingtheme",
    "openingsong",
    "vorspann",
    "abertura",
    "apertura",
    "オープニング",
    "オープニングテーマ",
    "片头",
    "片頭",
    "오프닝",
}
_CREDITS = {
    "ending",
    "ed",
    "credits",
    "endcredits",
    "endingcredits",
    "outro",
    "closing",
    "closingcredits",
    "endingtheme",
    "endingsong",
    "endtitles",
    "closingtitles",
    "finalcredits",
    "staffroll",
    "endroll",
    "abspann",
    "nachspann",
    "creditos",
    "créditos",
    "creditosfinales",
    "encerramento",
    "エンディング",
    "エンディングテーマ",
    "スタッフロール",
    "片尾",
    "엔딩",
}
# What follows an ending without being part of the story: the next episode's preview, in the usual languages.
_AFTER_CREDITS = re.compile(
    r"^(preview|nextep|next|comingup|comingnext|comingsoon|trailer|teaser|sneakpeek|vorschau|anteprima|previa|prévia"
    r"|avance|adelanto|prochain|proximo|próximo|次回|予告|预告|預告|예고|다음)"
)


# A chapter named like a part of the story: "Part A", "Part 02", "Scene 3", "Avant", "Prologue", "Epilogue" ...
_STORY = re.compile(
    r"^\W*(part|act|scene|avant|prologue|epilogue|cold[\W_]*open|coda|aftermath|stinger|tag|post[\W_]*credits?"
    r"|after[\W_]*credits?|bonus[\W_]*scene|main[\W_]*story)(?![^\W\d_])",
    re.IGNORECASE,
)
# What a release calls a chapter it did not name: "Chapter 3", "Untitled", nothing at all.
_GENERIC = re.compile(r"^(chapter|chap|kapitel|capitulo|capítulo|chapitre|track|untitled|unnamed|chpt)?$")
GAP_MIN_MS = 10_000  # a stretch between two story chapters is credits only from this long ...
GAP_MAX_MS = 300_000  # ... to this long
POST_CREDITS_FROM = 0.8  # a post-credits chapter starts in the last fifth of the file


def _key(title: str) -> str:
    """A chapter title reduced to its letters, lower case, without a trailing number ("Ending 2" is "ending")."""
    return re.sub(r"[\W_]", "", title.casefold()).rstrip("0123456789")


def is_story_title(title: str) -> bool:
    """Whether the chapter is named like a part of the story (Part A, Scene 3, Avant, Prologue, Epilogue ...)."""
    return bool(_STORY.match(title))


def is_after_credits(title: str) -> bool:
    """Whether the chapter is named like what follows an ending without being story (a preview of the next episode)."""
    return bool(_AFTER_CREDITS.match(_key(title)))


_NUMBERED = re.compile(r"^\W*(scene|part|act|chapter|chap|chapitre|kapitel)\W*\d+\W*$", re.IGNORECASE)


def is_numbered(title: str) -> bool:
    """Whether a chapter's name is only an automatic count ("Scene 2", "Part 3"): it says nothing about the story, a
    studio logo or a production card can be that chapter. "Part A", "Epilogue" and "Preview" are not."""
    return bool(_NUMBERED.match(title))


def is_named(title: str) -> bool:
    """Whether the release gave the chapter a name of its own (not empty and not "Chapter 3")."""
    return not _GENERIC.match(_key(title))


def credits_gap(chapters: Sequence[tuple[str, int, int]], duration_ms: int) -> tuple[int, int] | None:
    """``(start_ms, end_ms)`` of the credits that lie between a story chapter and a post-credits story chapter: the stretch
    from the end of the last story chapter before them to the start of the story chapter that follows (an Epilogue, a
    Part C), whether the release gave it a chapter of its own (unnamed, or named like credits) or left it as a gap. None
    unless the chapters read exactly so: story, then only unnamed, credits-named or preview chapters for
    :data:`GAP_MIN_MS` to :data:`GAP_MAX_MS`, then a story chapter that starts in the last fifth of the file."""
    story = [(i, s, e) for i, (title, s, e) in enumerate(chapters) if is_story_title(title)]
    for (i, _, end), (j, start, _) in reversed(list(zip(story, story[1:], strict=False))):
        between = chapters[i + 1 : j]
        if (
            GAP_MIN_MS <= start - end <= GAP_MAX_MS
            and duration_ms > 0
            and start >= POST_CREDITS_FROM * duration_ms
            and all(not is_named(t) or _key(t) in _CREDITS or _AFTER_CREDITS.match(_key(t)) for t, _, _ in between)
        ):
            return end, start
    return None


def read(ffprobe: str, path: str) -> list[tuple[str, int, int]]:
    """The file's chapters as ``(title, start_ms, end_ms)``; empty when it has none or cannot be read."""
    try:
        raw = subprocess.run(
            [ffprobe, "-v", "error", "-show_chapters", "-of", "json", path],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROBE_TIMEOUT,
            check=True,
        ).stdout
        items = json.loads(raw).get("chapters", [])
        return [
            (
                str((c.get("tags") or {}).get("title", "")),
                round(float(c["start_time"]) * 1000),
                round(float(c["end_time"]) * 1000),
            )
            for c in items
        ]
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return []


class Mark(NamedTuple):
    """One kind's chapter as a skip: ``start_ms`` to ``stop_ms`` (the file's end for credits only previews follow),
    ``chapter_ms`` is the chapter's own length (which is what a show's episodes are compared by), ``end_ms`` its own end,
    and ``follows`` (credits only) what comes after it: ``nothing``, only a ``preview``, or ``story`` (an epilogue, a
    Part C, a post-credits scene: anything that is not a preview, so the credits are never the last thing)."""

    start_ms: int
    stop_ms: int
    chapter_ms: int
    end_ms: int
    follows: str = ""


def _in_first_half(start_ms: int, duration_ms: int) -> bool:
    """Whether a chapter that starts here begins in the first half of a file of this length (``duration_ms`` 0: unknown)."""
    return duration_ms > 0 and start_ms * 2 < duration_ms


def layout(
    chapters: Sequence[tuple[str, int, int]], duration_ms: int, known: Mapping[str, int] | None = None
) -> dict[str, Mark]:
    """``{kind: Mark}`` the chapters propose for a file of this length. ``known`` is the season's usual length of an
    opening or ending (``{kind: ms}``, from the owner's approved skips): an unnamed chapter of that length, within
    :data:`KNOWN_FIT_MS`, is the opening or ending where no named chapter is (see :func:`_by_length`).

    The opening is its chapter; the first one of that name. The ending starts at the last chapter titled like credits
    and runs to the end of the file when nothing follows it but previews (or nothing at all), otherwise to its own
    end. A chapter called "Credits" that starts in the first half of the file is not the ending (one release names
    its opening that way, at 0:06 to 0:47, in every episode): an ending is never in the first half.
    """
    found = {}
    last = len(chapters) - 1
    for i, (title, start, end) in enumerate(chapters):
        name = _key(title)
        follows = ""
        if name in _INTRO and "intro" not in found:
            kind, stop = "intro", end
        elif name in _CREDITS and not _in_first_half(start, duration_ms):
            kind = "credits"
            if i == last:
                follows = "nothing"
            elif all(_AFTER_CREDITS.match(_key(t)) for t, _, _ in chapters[i + 1 :]):
                follows = "preview"
            else:
                follows = "story"
            stop = end if follows == "story" else duration_ms
        else:
            continue
        if kind == "credits" and stop > duration_ms - END_SLACK_MS and stop != duration_ms:
            stop = duration_ms
        if 0 <= start < stop <= duration_ms:
            found[kind] = Mark(start, stop, end - start, end, follows)
    if "credits" not in found and (gap := credits_gap(chapters, duration_ms)) is not None:
        found["credits"] = Mark(gap[0], gap[1], gap[1] - gap[0], gap[1], "story")
    for kind, mark in _by_length(chapters, duration_ms, known or {}, found).items():
        found[kind] = mark
    return found


KNOWN_FIT_MS = 1000  # an unnamed chapter is the season's opening or ending when it is this close to its usual length


def _by_length(chapters, duration_ms, known, found) -> dict[str, Mark]:
    """The opening or ending an unnamed chapter is, by length: a release that numbers its chapters or leaves them
    blank still marks the opening and the ending with chapters, and those are exactly as long as the season's own
    (My Hero Academia S4: 90.0 s at 21:50.9). Only kinds no named chapter gave, only an unnamed chapter, and an opening
    only in the first half of the file, an ending only after it."""
    made: dict[str, Mark] = {}
    for kind in ("intro", "credits"):
        length = known.get(kind)
        if kind in found or not length:
            continue
        for i, (title, start, end) in enumerate(chapters):
            if is_named(title) or abs((end - start) - length) > KNOWN_FIT_MS:
                continue
            if _in_first_half(start, duration_ms) != (kind == "intro"):
                continue
            if kind == "intro":
                made[kind] = Mark(start, end, end - start, end, "")
            else:
                if i + 1 == len(chapters):
                    follows = "nothing"
                elif all(_AFTER_CREDITS.match(_key(t)) for t, _, _ in chapters[i + 1 :]):
                    follows = "preview"
                else:
                    follows = "story"
                stop = end if follows == "story" else duration_ms
                made[kind] = Mark(start, stop, end - start, end, follows)
            break
    return made


STORY_MIN_MS = 5000  # what follows an ending counts as story only from this long (a closing shot is not)


def story_after(
    chapters: Sequence[tuple[str, int, int]], duration_ms: int = 0, *, numbered_is_story: bool = True
) -> list[tuple[int, int]]:
    """The chapters that carry story after the last ending chapter (an epilogue, a Part C, a scene after the credits):
    every one that is neither a preview nor a closing shot shorter than :data:`STORY_MIN_MS`. Empty without an ending.
    With the file's length (``duration_ms``), a chapter titled like credits in the first half of the file is not an
    ending (see ``layout``). With ``numbered_is_story`` False a chapter that is only numbered ("Scene 2") is not counted."""
    last = max(
        (
            i
            for i, (title, start, _) in enumerate(chapters)
            if _key(title) in _CREDITS and not _in_first_half(start, duration_ms)
        ),
        default=None,
    )
    if last is None:
        return []
    return [
        (start, end)
        for title, start, end in chapters[last + 1 :]
        if not _AFTER_CREDITS.match(_key(title))
        and end - start >= STORY_MIN_MS
        and (numbered_is_story or not is_numbered(title))
    ]


def spans(chapters: Sequence[tuple[str, int, int]], duration_ms: int) -> dict[str, tuple[int, int, int]]:
    """``{kind: (start_ms, end_ms, chapter_ms)}`` the chapters propose for a file of this length (see ``layout``)."""
    return {kind: (m.start_ms, m.stop_ms, m.chapter_ms) for kind, m in layout(chapters, duration_ms).items()}


def windows(
    chapters: Mapping[str, Sequence[tuple[str, int, int]]],
    durations: Mapping[str, int],
    target: str,
    *,
    kinds: Sequence[str] = ("intro", "credits"),
) -> dict[str, tuple[OnlineWindow, ...]]:
    """The chapter windows of each file in ``chapters`` (``{media version id: chapters}``) as online-style
    suggestions, naming this source. The ``target`` episode's window carries a note when the show's episodes mostly
    have the chapter and its length is not the length they cluster on."""
    per_file = {mid: spans(c, durations[mid]) for mid, c in chapters.items()}
    result = {}
    for mid, found in per_file.items():
        out = []
        for kind in kinds:
            if kind not in found:
                continue
            start, end, length = found[kind]
            note = (
                _outlier_note(
                    kind, length, [f[kind][2] for m, f in per_file.items() if m != mid and kind in f], len(per_file) - 1
                )
                if mid == target
                else ""
            )
            out.append(OnlineWindow(kind, start, end, (SOURCE_NAME,), note=note))
        if out:
            result[mid] = tuple(out)
    return result


def _outlier_note(kind: str, length: int, others: list[int], other_files: int) -> str:
    """A sentence when most episodes have this chapter at one usual length and this one's differs, else empty."""
    if other_files + 1 < AGREEMENT_MIN_FILES or (len(others) + 1) / (other_files + 1) < AGREEMENT_SHARE:
        return ""
    usual = statistics.median(others)
    if abs(length - usual) <= CLUSTER_MS or sum(abs(x - usual) <= CLUSTER_MS for x in others) < AGREEMENT_SHARE * len(
        others
    ):
        return ""
    return (
        f"This episode's {kind} chapter is {length / 1000:.1f} s long, but in {len(others)} other episodes it is "
        f"about {usual / 1000:.1f} s, so check it."
    )


def merge(found: dict[str, tuple[OnlineWindow, ...]], chapter_windows: Mapping[str, Sequence[OnlineWindow]]) -> dict:
    """``found`` (what the online databases gave) with the chapter windows added. Where a database gave the same
    kind, the chapter marks join its names when they agree within ``AGREE_MS`` at both ends and are left out when they
    do not: the database's times are the suggestion."""
    merged = {mid: list(ws) for mid, ws in found.items()}
    for mid, extra in chapter_windows.items():
        mine = merged.setdefault(mid, [])
        for window in extra:
            same = next((i for i, w in enumerate(mine) if w.kind == window.kind), None)
            if same is None:
                mine.append(window)
            elif (
                abs(mine[same].start_ms - window.start_ms) <= AGREE_MS
                and abs(mine[same].end_ms - window.end_ms) <= AGREE_MS
            ):
                mine[same] = replace(mine[same], sources=(*mine[same].sources, SOURCE_NAME))
    return {mid: tuple(ws) for mid, ws in merged.items() if ws}
