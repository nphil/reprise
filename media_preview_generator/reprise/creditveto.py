"""Is the credit text the detector found really credit text? A second opinion from the local vision model.

The detector that reads on-screen text for the start of the credits sometimes starts on something else: a title card, a
caption, a sign in the story, subtitles. Looking at a few frames just after its start tells them apart: the credits are
credits for a long stretch, so some frame within ten seconds of a true start shows credit text, and the frames after a
false one never do. Tried on 220 episodes this took back 11 wrong starts and none of the 56 right ones.

This is only a veto: it can take a text start away, never add or move one. The detector calls ``review`` for each start it
found; what happens next depends on whether the ability is on (see ``shadow``): while it only watches, the answer is
always "keep it" and the decision is written down.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

from loguru import logger

from .eyes import Eyes, OutOfBudget

LOOK_MS = (500, 2500, 5000, 7500, 9500)  # where the model looks after the start: five frames across ten seconds
MIN_READ = 3  # frames that must be readable for a veto
CREDITS = "credits"


class Look(NamedTuple):
    veto: bool  # none of the frames shows credit text
    frames: int  # frames shown to the model
    seen: int  # of those, how many showed credit text


def check(eyes: Eyes, start_ms: int, duration_ms: int) -> Look | None:
    """What the model says of the frames just after ``start_ms``; None when it cannot be asked."""
    times = [t for t in (start_ms + d for d in LOOK_MS) if t < duration_ms - 200]
    if len(times) < MIN_READ:
        return None
    try:
        scenes = eyes.scenes(times)
    except OutOfBudget:
        return None
    read = [s for s in scenes if s is not None]
    if len(read) < MIN_READ:
        return None
    # A frame counts when the model calls it credits or sees words laid over the picture: credits that roll over a
    # still of the story are read as story, but they have words on them, and the frames of a false start have none.
    seen = sum(1 for s in read if s[0] == CREDITS or s[1])
    return Look(seen == 0, len(read), seen)


_handler: Callable[[str, int, int], bool] | None = None


def install(handler: Callable[[str, int, int], bool] | None) -> None:
    """Let the app say what to do with a start the detector found: ``handler(path, start_ms, duration_ms)`` returns
    True to drop it."""
    global _handler
    _handler = handler


def review(path: str, start_ms: int, duration_ms: int) -> bool:
    """Whether to drop the credit text start the detector found at ``start_ms``. Never raises, and keeps the start
    whenever the model cannot be asked."""
    if _handler is None:
        return False
    try:
        return bool(_handler(path, start_ms, duration_ms))
    except Exception as exc:
        logger.warning("The credit text check failed: {}", type(exc).__name__)
        return False
