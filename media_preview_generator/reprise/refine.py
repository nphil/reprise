"""The boundary check: is an edge where the picture and the sound say it is, and if they disagree, what does the model see?

Reprise's cross-check (``consensus``) puts an edge from what chapters, Plex, the online databases and the picture's cuts
say. This check looks at the frames themselves around each edge, the way a person scrubbing the file would:

* the **picture** cuts to a new scene or fades to black there, and
* the **sound** turns from talk to music (or back) there.

When both say the same moment the edge is **confirmed** there, or **moved** to it if it was a little off. When they
disagree, or one is missing, the local vision model is asked one narrow question about three to five frames at each
disputed moment: is the picture before it the story, and the one after it not (or the other way round for an end)? When
even that does not settle it the edge is left as it is and marked **disputed**, for the owner to look at in Review.

Nothing here reads a file or calls a model directly: ``Eyes`` does, so the whole decision runs on scripted pictures in
tests. This module only decides.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from . import consensus, signals
from .eyes import Eyes, OutOfBudget

WINDOW_MS = 5000  # how far from Reprise's edge a moment may be and still be a candidate for it
SPLIT_MS = 1500  # candidate moments further apart than this are different edges
MOVE_MS = consensus.TOLERANCE_MS  # an edge is never moved further than the cross-check's own tolerance
SAME_MS = 600  # an edge this close to a moment is on it
BUSY = 3  # this many picture moments within ``SPLIT_MS`` of an edge make the picture too busy to confirm it alone
ASK_BEFORE_MS = (-1500, -500)  # frames the model sees before a moment ...
ASK_AFTER_MS = (500, 1500)  # ... and after it

CONFIRMED = "confirmed"  # the picture and the sound agree with the edge
MOVED = "moved"  # they agree on a moment a little away from it
DISPUTED = "disputed"  # they disagree and the model could not tell: the owner must look
UNRESOLVED = "unresolved"  # nothing measurable near the edge, and no model to ask

STORY = "story"
NOT_STORY = frozenset({"credits", "preview", "black_logo"})


@dataclass(frozen=True)
class Refinement:
    at_ms: int  # the edge to use (the old one unless ``status`` is moved)
    was_ms: int
    status: str
    basis: tuple[str, ...] = ()  # what stands behind it: "picture", "sound", "model"
    asked: int = 0  # frames shown to the model for this edge
    candidates: tuple[int, ...] = field(default=())  # the moments that were in dispute (for the Review clips)

    @property
    def claims(self) -> bool:
        """Whether the check stands behind an answer for this edge."""
        return self.status in (CONFIRMED, MOVED)


def transition_ok(role: str, scenes: list[tuple[str, bool] | None]) -> bool | None:
    """Whether four frames (two before a moment, two after) show an edge there: for a start, story before and something
    else after; for an end, the other way round. None when a frame could not be read."""
    if len(scenes) != 4 or any(s is None for s in scenes):
        return None
    before = [s[0] for s in scenes[:2] if s]
    after = [s[0] for s in scenes[2:] if s]
    if role == "start":
        return all(s == STORY for s in before) and all(s in NOT_STORY for s in after)
    return all(s in NOT_STORY for s in before) and all(s == STORY for s in after)


def _ask(eyes: Eyes, role: str, moment_ms: int, duration_ms: int) -> bool | None:
    times = [min(max(0, moment_ms + d), max(0, duration_ms - 1)) for d in (*ASK_BEFORE_MS, *ASK_AFTER_MS)]
    return transition_ok(role, eyes.scenes(times))


def refine_edge(eyes: Eyes, role: str, at_ms: int, duration_ms: int) -> Refinement:
    """Check one edge (``role`` is ``start`` or ``end``) of a skip against the frames around it."""
    lo, hi = max(0, at_ms - WINDOW_MS), min(duration_ms, at_ms + WINDOW_MS)
    before = eyes.frames
    events = [*signals.picture_events(eyes.pictures(lo, hi)), *eyes.sound(lo, hi)]
    found = [m for m in signals.moments(events) if abs(m.at_ms - at_ms) <= WINDOW_MS]
    # A busy picture (a montage, an opening's fast cuts) puts a cut near almost any time: a cut proves nothing there.
    busy = sum(1 for m in found if "picture" in m.families and abs(m.at_ms - at_ms) <= SPLIT_MS) >= BUSY
    both = sorted((m for m in found if m.families >= {"picture", "sound"}), key=lambda m: abs(m.at_ms - at_ms))
    try:
        if both:
            if not [m for m in both if abs(m.at_ms - both[0].at_ms) > SPLIT_MS]:
                best = both[0]
                gap = abs(best.at_ms - at_ms)
                if gap <= SAME_MS and not busy:
                    # A start is also looked at by the model: a cut and a change of music a little before the real
                    # start of the credits are common (a scene ends, a title card follows).
                    if role == "end" or _ask(eyes, role, at_ms, duration_ms):
                        basis = ("picture", "sound") if role == "end" else ("picture", "sound", "model")
                        return Refinement(at_ms, at_ms, CONFIRMED, basis, eyes.frames - before)
                    return _dispute(eyes, role, at_ms, duration_ms, [m.at_ms for m in both], before)
                if gap <= MOVE_MS and ((gap <= SPLIT_MS and not busy) or _ask(eyes, role, best.at_ms, duration_ms)):
                    if gap <= SAME_MS:
                        return Refinement(at_ms, at_ms, CONFIRMED, ("picture", "sound", "model"), eyes.frames - before)
                    return Refinement(best.at_ms, at_ms, MOVED, ("picture", "sound"), eyes.frames - before)
            return _dispute(eyes, role, at_ms, duration_ms, [m.at_ms for m in both], before)
        near = [m for m in found if "picture" in m.families and abs(m.at_ms - at_ms) <= SAME_MS]
        if near and _ask(eyes, role, near[0].at_ms, duration_ms):
            return Refinement(at_ms, at_ms, CONFIRMED, ("picture", "model"), eyes.frames - before)
        if not near and _ask(eyes, role, at_ms, duration_ms):
            return Refinement(at_ms, at_ms, CONFIRMED, ("model",), eyes.frames - before)
        return _dispute(eyes, role, at_ms, duration_ms, [m.at_ms for m in found], before)
    except OutOfBudget:
        return Refinement(at_ms, at_ms, UNRESOLVED, (), eyes.frames - before)


def _dispute(eyes: Eyes, role: str, at_ms: int, duration_ms: int, moments: list[int], before: int) -> Refinement:
    """The measurements do not settle the edge: ask the model about each moment in dispute (and the edge itself) and
    take the one the frames confirm, if exactly one is."""
    options = sorted(sorted({*moments, at_ms}, key=lambda t: abs(t - at_ms))[:3])
    passing = [t for t in options if _ask(eyes, role, t, duration_ms)]
    asked = eyes.frames - before
    if len(passing) == 1:
        chosen = passing[0]
        if abs(chosen - at_ms) <= SAME_MS:
            return Refinement(at_ms, at_ms, CONFIRMED, ("model",), asked)
        # A move the model alone chose is never taken: it is a question for the owner (the options say where). In the
        # replay over the owner's answers the one such move took an edge away from the owner's answer.
    return Refinement(at_ms, at_ms, DISPUTED, (), asked, tuple(options))
