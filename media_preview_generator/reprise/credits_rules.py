"""What a credits set must look like before it is written to Plex, or when it is read back from it.

A player decides what to do at the end of an episode from the credits markers alone: a *final* one (reaching the end of
the file) is skipped by itself to the next episode, any other one is only a button, and a button cannot be pressed in
a small player. So a set that splits one ending into pieces, leaves a non-final piece at the very end, or runs a final
marker over story is one the player gets wrong. :func:`problems` names each of those; the publisher refuses to write a
set that has one, and the same check run over what Plex holds now lists the episodes that need a look. :func:`automatic_problem`
is the stricter rule for what Reprise sends by itself: the hard limit every automatic send passes, whatever found it."""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from . import chapterfit, chapters

NEAR_END_MS = 30_000  # a credits marker that stops short of the file's end by less than this is a button at the end
SHORT_FILE_MS = 180_000  # in a file this short 30 s is no "end of the file": the near-end rule does not apply
STORY_OVERLAP_MS = 2000  # a credits marker over this much of a story chapter cuts story
TOUCH_MS = 1500  # a chapter's end this close to a marker's end is where the marker stops
AUTO_MIN_CREDITS_MS = 10_000  # credits Reprise sends by itself are at least this long ...
END_CARD_MS = 15_000  # ... and are never a lone end card: this short at the very end of the file it is not the credits
AUTO_HALF = 0.5  # ... and start after this share of the file; an intro it sends by itself ends before that point

SPLIT, PREVIEW_ONLY, NEAR_END, OVER_STORY = "split", "preview_only", "near_end", "over_story"


class Problem(NamedTuple):
    code: str
    sentence: str


def _clock(ms: int) -> str:
    seconds = max(0, ms) // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"


def problems(
    spans: Sequence[tuple[int, int]],
    duration_ms: int,
    marks: Sequence[tuple[str, int, int]] = (),
    *,
    owner_confirmed: bool = False,
    scene_follows: bool = False,
    chapter_says_story: bool = False,
) -> list[Problem]:
    """The reasons this set of credits spans (``(start_ms, end_ms)`` each, as Plex would hold them) would leave a player
    in an ambiguous state, in plain words; empty when it is fine. ``marks`` are the file's chapters (empty when it has
    none): they say whether only a preview follows the ending and where story is. ``owner_confirmed``: the owner
    approved these very spans. Then a credits stretch that stops short of the end of a file *without chapters* is let
    through (a few files really end on a closing shot over which nothing skips by itself, and nothing in the file says
    so); an automatic send never gets this. ``scene_follows``: the owner said a scene comes after these credits, so
    stopping short of the end is what they meant, chapters or not; every other rule still holds.
    ``chapter_says_story``: the owner set these credits knowing the chapters call part of them story, so the chapter
    titles do not refuse them; every other rule still holds."""
    ordered = sorted(spans)
    joined: list[list[int]] = []
    for start, end in ordered:  # pieces that touch exactly are one marker
        if joined and start == joined[-1][1]:
            joined[-1][1] = end
        else:
            joined.append([start, end])
    mark = chapters.layout(marks, duration_ms).get("credits") if marks and duration_ms else None
    # the owner's own approval wins over a chapter that is only numbered ("Scene 2": often a studio logo)
    story = chapters.story_after(marks, duration_ms, numbered_is_story=not owner_confirmed) if marks else []
    found: list[Problem] = []
    if len(joined) > 1:
        shown = ", ".join(f"{_clock(a)} to {_clock(b)}" for a, b in joined)
        found.append(
            Problem(
                SPLIT,
                f"The credits would be in {len(joined)} separate pieces ({shown}), which a player cannot follow. "
                "They must be one stretch.",
            )
        )
        if mark is not None and mark.follows in ("preview", "nothing"):
            found.append(
                Problem(
                    PREVIEW_ONLY,
                    "There is more than one credits stretch although only a preview follows the ending. "
                    "It must be one stretch that runs to the end of the file.",
                )
            )
    for start, end in joined:
        if not scene_follows and not (owner_confirmed and not marks) and _stops_short(end, duration_ms, story):
            found.append(
                Problem(
                    NEAR_END,
                    f"The credits stop at {_clock(end)}, {(duration_ms - end) / 1000:.0f} s before the end of the file "
                    "with no story after them, so nothing would skip them by itself. They must run to the end.",
                )
            )
        if not chapter_says_story and _covers(start, end, story):
            found.append(
                Problem(
                    OVER_STORY,
                    f"The credits skip from {_clock(start)} to {_clock(end)} would also skip story that the file's "
                    "chapters show after the ending.",
                )
            )
    return found


def _covers(start_ms: int, end_ms: int, story: Sequence[tuple[int, int]]) -> bool:
    return any(min(end_ms, b) - max(start_ms, a) > STORY_OVERLAP_MS for a, b in story)


def skips_story(start_ms: int, end_ms: int, duration_ms: int, marks: Sequence[tuple[str, int, int]]) -> bool:
    """Whether the owner's own credits skip would cover what the file's chapters call story: their own skip that does
    needs their word that they mean it."""
    story = chapters.story_after(marks, duration_ms, numbered_is_story=False) if marks else []
    return _covers(start_ms, end_ms, story)


def _stops_short(end_ms: int, duration_ms: int, story: Sequence[tuple[int, int]]) -> bool:
    return (
        duration_ms >= SHORT_FILE_MS
        and duration_ms - NEAR_END_MS <= end_ms < duration_ms
        and not any(a >= end_ms - TOUCH_MS for a, _ in story)
    )


def stops_short(end_ms: int, duration_ms: int, marks: Sequence[tuple[str, int, int]] = ()) -> bool:
    """Whether credits ending at ``end_ms`` stop in the last seconds of the file with no chapter naming story after
    them: the owner's own skip that does needs their word that a scene follows."""
    story = chapters.story_after(marks, duration_ms, numbered_is_story=False) if marks else []
    return _stops_short(end_ms, duration_ms, story)


def automatic_problem(
    kind: str,
    start_ms: int,
    end_ms: int,
    duration_ms: int,
    marks: Sequence[tuple[str, int, int]] | None = None,
    *,
    scene_follows: bool = False,
    unmoved: tuple[int, int] | None = None,
) -> str | None:
    """Why Reprise must not send this ``kind`` span by itself, in plain words, or None. The limit holds for every
    automatic send, however sure the finder was: credits are at least ten seconds long and start after half of the
    file and are not just a card of a few seconds at
    its very end; an intro ends before half of it; and neither starts where a typical-length chapter starts and stops well short
    of its end (``chapterfit.piece_problem``: a piece of an opening or ending is never sent as the whole). Given the
    file's chapters ``marks`` (empty for a file with none; None while they are not known: the publisher then checks
    them itself, see ``problems``), credits also leave a player nothing to get wrong: no stop short of the end of the
    file with no story after it, no story under them. ``scene_follows``: the credits were ended early because somebody
    talks after them (see ``talkunder``), so stopping short of the end is what was meant. ``unmoved``: the span as it
    was found, before talk was taken off it. A moved span is meant to be only a part of what was found, so whether it
    is a piece of a chapter is asked of that one.
    Nothing is checked while the file's length is unknown."""
    if duration_ms <= 0:
        return None
    if kind == "credits":
        if end_ms - start_ms < AUTO_MIN_CREDITS_MS:
            return (
                f"These credits ({_clock(start_ms)} to {_clock(end_ms)}) are shorter than "
                f"{AUTO_MIN_CREDITS_MS // 1000} seconds, so they are left for you."
            )
        if duration_ms >= SHORT_FILE_MS and end_ms - start_ms < END_CARD_MS and end_ms >= duration_ms - END_CARD_MS:
            return (
                f"These credits ({_clock(start_ms)} to {_clock(end_ms)}) are only a card at the very end of the file, "
                "not the whole credits, so they are left for you."
            )
        if start_ms < duration_ms * AUTO_HALF:
            return (
                f"These credits start at {_clock(start_ms)}, in the first half of the file, so they are left for you."
            )
        if marks is not None and (
            found := problems([(start_ms, end_ms)], duration_ms, marks, scene_follows=scene_follows)
        ):
            return " ".join(p.sentence for p in found) + " They are left for you."
    elif kind == "intro" and end_ms > duration_ms * AUTO_HALF:
        return f"This intro ends at {_clock(end_ms)}, in the second half of the file, so it is left for you."
    return chapterfit.piece_problem(kind, *(unmoved or (start_ms, end_ms)), duration_ms, marks)
