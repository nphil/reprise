"""Story after the credits: does the episode carry on with the story once the ending song and the names are over?

Some episodes end the credits with an epilogue, a Part C, or a scene after them. A skip that runs from the start of the
credits to the very end of the file ("final": a player skips on to the next episode by itself) would then cut that story
off. Three things show it, and two of them must agree before Reprise says so:

* the file's **chapters** put story chapters after the ending chapter (a preview or a short closing shot does not count),
* the **sound**: people start talking again, for several seconds, after the music of the ending,
* the **picture**, as the local vision model reads it: frames after that moment show the story, not credits, a preview or
  a closing shot.

It decides where the story resumes and nothing more. Whether that changes what Reprise does is ``shadow``'s business.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import cast

from . import chapters, refine, signals
from .eyes import Eyes, OutOfBudget

MIN_STORY_MS = 15_000  # story after the credits must run this long to be one
TAIL_MS = 240_000  # how much of the end of the file the sound is read for
MIN_TALK_MS = 6_000  # talking shorter than this after the music is a voice in the song, not a scene
AGREE_MS = 8_000  # two signals name the same moment when they are this close
LEAD_MS = 20_000  # talk this soon after the credits begin is the credits' own
LOOK_MS = (2_000, 5_000, 9_000, 13_000)  # where the model looks after a candidate moment
MIN_STORY_FRAMES = 2  # frames of those that must show the story


@dataclass(frozen=True)
class Story:
    """Story after the credits from ``from_ms`` on. ``basis`` lists what said so: chapters, sound, picture."""

    from_ms: int
    basis: tuple[str, ...]
    asked: int = 0


def chapter_candidate(marks: Sequence[tuple[str, int, int]], credits_start_ms: int) -> int | None:
    """Where the file's chapters say story resumes after the ending, or None."""
    for start, end in chapters.story_after(marks):
        if end - start >= MIN_STORY_MS and end > credits_start_ms:
            return start
    return None


def sound_candidate(eyes: Eyes, credits_start_ms: int, duration_ms: int) -> int | None:
    """Where talking returns for several seconds after the music of the ending, or None. Only talk that starts well
    after the credits begin counts: the first seconds of an ending have its own voices."""
    lo = max(credits_start_ms, duration_ms - TAIL_MS)
    runs = signals.speech_runs(eyes.samples(lo, duration_ms), lo, minimum_ms=MIN_TALK_MS)
    later = [a for a, _ in runs if a >= credits_start_ms + LEAD_MS]
    return later[0] if later else None


def picture_shows_story(eyes: Eyes, moment_ms: int, duration_ms: int) -> bool | None:
    """Whether most frames a few seconds after ``moment_ms`` show the story. None when the model cannot be asked."""
    times = [t for t in (moment_ms + d for d in LOOK_MS) if t < duration_ms - 500]
    if len(times) < MIN_STORY_FRAMES:
        return False
    try:
        scenes = eyes.scenes(times)
    except OutOfBudget:
        return None
    # Words on the picture do not matter here: the scene label already says story, and subtitles are words too.
    return sum(1 for s in scenes if s and s[0] == refine.STORY) >= MIN_STORY_FRAMES


def detect(marks: Sequence[tuple[str, int, int]], credits_start_ms: int, duration_ms: int, eyes: Eyes) -> Story | None:
    """The story that follows the credits of this episode, or None. ``credits_start_ms`` is where the credits begin."""
    before = eyes.frames
    heard = sound_candidate(eyes, credits_start_ms, duration_ms)
    written = chapter_candidate(marks, credits_start_ms)
    basis: list[str] = []
    moment: int | None = None
    if written is not None and heard is not None and abs(written - heard) <= AGREE_MS:
        basis, moment = ["chapters", "sound"], written
    elif written is not None or heard is not None:
        moment = written if written is not None else cast(int, heard)
        shows = picture_shows_story(eyes, moment, duration_ms)
        if shows:
            basis = ["chapters" if written is not None else "sound", "picture"]
    if not basis or moment is None:
        return None
    if "picture" not in basis and picture_shows_story(eyes, moment, duration_ms) is False:
        return None  # the frames after it are credits or a preview: the other two were fooled by a song with voices
    return Story(moment, tuple(basis), eyes.frames - before)
