"""Does Plex's own credits skip cover story? Reprise asks the owner about one only on strong evidence that it does.

Plex's markers are right far more often than not, so they are left alone (confirming one would change nothing). One
failure is worth a question, because a skip over story loses part of the episode: a credits marker that covers a scene.
Two cases, each with its own test:

* **A marker that runs to the end of the file** (the player then skips on to the next episode). The question is whether
  story follows the credits, which is the question ``postcredits.detect`` answers for Reprise's own picks: the chapters,
  the sound and the picture must agree. It counts only when the story starts more than ``LATE_MS`` after the marker
  does. A chapter name alone proves nothing: a "Scene 2" chapter after the ending is often a studio logo.
* **A marker that stops before the end of the file.** Frames from inside it are shown to the local model, and the marker
  is said to cover story when ``NEED`` of the ``FRAMES`` show a scene of the story with no words on the picture (credits
  have names, titles and logos on screen). The model calls an ending's animation story, so that is never enough: the
  same pictures at the same offset in other episodes of the season (``repeats``) prove it is the opening or ending, and
  story never repeats from one episode to the next.

The check reads a few seconds of picture, sound and frames of one episode at a time, in the background, only while
nobody is watching Plex and processing is not paused. What it found is saved (``RepriseStore.save_story_under``) and the
To approve list reads that: it never opens a file. Nothing here ever changes Plex.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from loguru import logger

from . import chapters, consensus, localvision, postcredits, refine
from . import visionmatch as vm
from .eyes import Eyes, OutOfBudget

PASS_GAP_S = 60  # one episode is checked at most this often
RETRY_S = 12 * 3600  # a marker that could not be checked is tried again after this
MODEL_WAIT_S = 600  # the model is not loaded: nothing can be told, so no marker is tried for this long
LATE_MS = 3_000  # story must start this much after the marker does for the marker to have cut it
FRAMES = 3  # frames inside a marker that stops before the end of the file ...
NEED = 2  # ... and how many of them must show the story
SPOTS = (20, 50, 80)  # where in the marker (percent of its length) the frames are taken
REPEAT_SLACK_MS = 1500  # the same picture may sit this much earlier or later in another episode
REPEAT_OTHERS = 3  # other episodes of the season looked at ...
REPEAT_NEED = 2  # ... of which this many must show the same pictures
STORY_BASIS = "picture, not repeated in the season"  # what a marker found to cover story by picture is saved with
OLD_BASIS = "picture"  # saved before the repeat check existed: looked at again once
PIECE_MS = 60_000  # long reads are cut up: 5 min of 1080p HEVC took 123 s on the busy NAS, past one read's 120 s limit
TAIL_MS = 300_000  # how much of the end of another episode a skip's pictures are looked for in
SHARED_SHARE = 0.5  # this share of a skip's pictures found there makes it the ending sequence
NAMED_SPOTS = (5, 15, 25, 35, 45, 55, 65, 75, 85, 95)  # where in the skip (percent of its length) the model looks ...
NAMED_NEED = 8  # ... and at how many of those the picture under the names must be a moment of the story
NAMED_BASIS = "scenes with names over them, not in other episodes"


@dataclass(frozen=True)
class Check:
    """What the check found for one marker. ``basis`` says what showed the story (``picture``, or what
    ``postcredits.detect`` agreed on); ``from_ms`` is where the story starts after a marker that runs to the end of the
    file (None for a marker inside the episode, which covers it from its own start); ``seen`` is how many frames showed
    story."""

    story: bool
    basis: str
    from_ms: int | None
    seen: int


def runs_to_end(end_ms: int, duration_ms: int) -> bool:
    """Whether a marker ending at ``end_ms`` runs to the end of the file (see ``consensus.END_SNAP_MS``)."""
    return end_ms >= duration_ms - consensus.END_SNAP_MS


def _alike(mine: vm.Frames, theirs: vm.Frames) -> bool:
    """Whether at least half of the picture frames of ``mine`` (the plain ones, black cards and fades, say nothing) have
    the same picture among ``theirs``."""
    keep = ~mine.flat
    if not keep.any() or len(theirs) == 0:
        return False
    other = theirs.unit[~theirs.flat]
    if len(other) == 0:
        return False
    best = (mine.unit[keep] @ other.T).max(axis=1)
    return bool((best >= vm.SAME).mean() >= 0.5)


def repeats(marker: tuple[int, int], eyes: Eyes, others: Sequence[Eyes]) -> bool:
    """Whether the pictures inside ``marker`` come back at the same place in the other episodes of the season: at each
    spot of the marker, the picture there is looked for within :data:`REPEAT_SLACK_MS` of it in each of ``others``. It
    repeats when at least :data:`REPEAT_NEED` of them (all of them when fewer were found) show it at :data:`NEED` of
    the :data:`SPOTS`. No other episode to look at is no proof."""
    start, end = marker
    times = sorted({start + (end - start) * spot // 100 for spot in SPOTS})
    same = 0
    for other in others:
        hits = sum(
            1
            for t in times
            if _alike(eyes.pictures(t - 500, t + 500), other.pictures(t - REPEAT_SLACK_MS, t + REPEAT_SLACK_MS))
        )
        same += hits >= NEED
    return bool(others) and same >= min(REPEAT_NEED, len(others))


def check(
    marker: tuple[int, int],
    duration_ms: int,
    marks: Sequence[Sequence],
    eyes: Eyes,
    others: Callable[[], Sequence[Eyes]] = lambda: (),
) -> Check | None:
    """Whether Plex's credits skip ``marker`` (``(start_ms, end_ms)``) covers story, or None when that cannot be told
    now (the model is not loaded or answered for too few frames): nothing is concluded from silence. ``marks`` are the
    file's chapters."""
    start, end = marker
    if not eyes.model:
        return None
    if runs_to_end(end, duration_ms):
        found = postcredits.detect([(str(t), int(a), int(b)) for t, a, b in marks], start, duration_ms, eyes)
        if found is None:
            return Check(False, "", None, 0)
        return Check(found.from_ms > start + LATE_MS, " and ".join(found.basis), found.from_ms, 0)
    times = sorted({start + (end - start) * spot // 100 for spot in SPOTS})
    if len(times) < NEED:
        return None
    try:
        scenes = eyes.scenes(times)
    except OutOfBudget:
        return None
    if sum(1 for s in scenes if s) < NEED:
        return None
    seen = sum(1 for s in scenes if s and s[0] == refine.STORY and not s[1])
    if seen >= NEED and repeats(marker, eyes, others()):
        return Check(False, "the same pictures in other episodes", None, seen)
    return Check(seen >= NEED, STORY_BASIS, None, seen)


def dense(eyes: Eyes, lo: int, hi: int) -> vm.Frames:
    """Every picture of ``lo``..``hi`` ms, read ``PIECE_MS`` at a time."""
    return vm.join([eyes.pictures(at, min(at + PIECE_MS, hi)) for at in range(lo, hi, PIECE_MS)])


def shared(marker: tuple[int, int], eyes: Eyes, tails: Sequence[vm.Frames]) -> float | None:
    """The share of the pictures inside ``marker`` that come anywhere in ``tails`` (the ends of other episodes), plain
    pictures aside; a skip of nothing but plain ones counts as all shared, there is no scene in it. None when no picture
    of the skip could be read, or the others are all plain."""
    mine = dense(eyes, *marker)
    if not len(mine):
        return None
    shown = mine.unit[~mine.flat]
    if not len(shown):
        return 1.0
    theirs = [t.unit[~t.flat] for t in tails]
    found = [(shown @ other.T).max(axis=1) >= vm.SAME for other in theirs if len(other)]
    if not found:
        return None
    return float(sum(found).astype(bool).mean())


def names_over_story(marker: tuple[int, int], eyes: Eyes, tails: Callable[[], Sequence[vm.Frames]]) -> Check | None:
    """Whether Plex's credits skip ``marker`` runs over scenes of this episode that have names on them, which ``check``
    cannot tell from credits (its question to the model calls words over footage credits): a season finale often rolls
    its names over an epilogue or a closing ceremony. An ending sequence shows the same pictures in every episode, story
    never does; only a skip whose pictures are mostly in no other episode's ending is shown to the model, asked what the
    picture under the words is, which must be a moment of the story at ``NAMED_NEED`` of the spots. None when that
    cannot be told now."""
    start, end = marker
    others = tails()
    if not eyes.model or not others:
        return None
    share = shared(marker, eyes, others)
    if share is None:
        return None
    if share >= SHARED_SHARE:
        return Check(False, "", None, 0)
    try:
        answers = eyes.underneath([start + (end - start) * spot // 100 for spot in NAMED_SPOTS])
    except OutOfBudget:
        return None
    if sum(1 for a in answers if a is not None) < len(NAMED_SPOTS) - 1:
        return None
    seen = sum(1 for a in answers if a)
    return Check(seen >= NAMED_NEED, NAMED_BASIS, None, seen)


def _open_eyes(path: str, cfg: localvision.Config) -> Eyes:
    from ..gpu.ffmpeg_capabilities import ffmpeg_binary

    return Eyes(path, localvision.FfmpegSource(ffmpeg_binary()), cfg)


def _read_chapters(path: str) -> list[tuple[str, int, int]]:
    from ..gpu.ffmpeg_capabilities import ffmpeg_binary
    from .media import paired_ffprobe

    return chapters.read(paired_ffprobe(ffmpeg_binary()), path)


class StoryUnder:
    """Checks Plex's credits skips of the library one at a time and keeps what it found."""

    def __init__(
        self,
        service,
        *,
        clock=time.time,
        hold: Callable[[], object] = lambda: None,
        paused: Callable[[], bool] = lambda: False,
        make_eyes: Callable[[str, localvision.Config], Eyes] = _open_eyes,
        read_marks: Callable[[str], list[tuple[str, int, int]]] = _read_chapters,
    ) -> None:
        self.service, self._clock, self._hold, self._paused = service, clock, hold, paused
        self._make_eyes, self._read_marks = make_eyes, read_marks
        self._lock = threading.Lock()
        self._not_before = 0.0
        self._later: dict[tuple[str, int, int], float] = {}  # a marker that could not be checked -> when to try again

    def run(self, now: float | None = None) -> None:
        """One pass, called every minute by the scheduler: check one more marker."""
        now = self._clock() if now is None else now
        if not self._lock.acquire(blocking=False):
            return
        try:
            if self._hold() or self._paused() or now < self._not_before:
                return
            self._backfill_marks()
            self._not_before = now + PASS_GAP_S
            todo = self.service.store.story_under_todo(consensus.END_SNAP_MS)
            pick = next((t for t in todo if self._later.get(t[:3], 0.0) <= now), None)
            if pick is not None:
                version_id, start_ms, end_ms, duration_ms = pick
                self.look(version_id, start_ms, end_ms, duration_ms, now)
        finally:
            self._lock.release()

    def _keep_marks(self, version_id, duration_ms, marks) -> None:
        """Keep the file's chapters for the "To approve" list, which never opens a file."""
        try:
            self.service.store.put_chapters(version_id, duration_ms, marks)
        except Exception as exc:
            logger.warning("Could not keep the chapters of {}: {}", version_id[:8], type(exc).__name__)

    def _backfill_marks(self) -> None:
        """Keep the chapters of the files that have a story flag and none yet: reading them opens only the file's header."""
        store = self.service.store
        for version_id in store.story_flagged_without_chapters():
            version = store.get_media(version_id)
            if version is None:
                continue
            try:
                marks = self._read_marks(version.canonical_path)
            except Exception as exc:
                logger.warning("Chapters of {} could not be read: {}", version_id[:8], type(exc).__name__)
                continue
            self._keep_marks(version_id, version.duration_ms, marks)

    def _others(self, version_id: str) -> list[str]:
        """The files of the nearest other episodes of this one's season, the ones the pictures are compared with."""
        store = self.service.store
        rows = store.catalogue()
        mine = next((r["metadata"] for r in rows if r["version_id"] == version_id), None)
        if not mine:
            return []
        near = sorted(
            {
                r["version_id"]: r["metadata"]
                for r in rows
                if r["version_id"] != version_id
                and r["metadata"].get("show_title") == mine.get("show_title")
                and r["metadata"].get("season") == mine.get("season")
                and isinstance(r["metadata"].get("episode"), int)
            }.items(),
            key=lambda kv: abs(kv[1]["episode"] - (mine.get("episode") or 0)),
        )
        paths = []
        for other_id, _ in near:
            media = store.get_media(other_id)
            if media is not None and media.canonical_path not in paths:
                paths.append(media.canonical_path)
            if len(paths) == REPEAT_OTHERS:
                break
        return paths

    def look(self, version_id: str, start_ms: int, end_ms: int, duration_ms: int, now: float) -> bool:
        """Check one marker and save the answer. Returns whether there was one to save."""
        store = self.service.store
        later = now + RETRY_S
        try:
            version = store.get_media(version_id)
            cfg = localvision.config()
            if version is None:
                self._later[(version_id, start_ms, end_ms)] = later
                return False
            if not (cfg.enabled and localvision.model_ready(cfg)):
                self._not_before = now + MODEL_WAIT_S  # nothing can be told without the model
                return False
            marks = self._read_marks(version.canonical_path)
            self._keep_marks(version_id, duration_ms, marks)
            found = check(
                (start_ms, end_ms),
                duration_ms,
                marks,
                self._make_eyes(version.canonical_path, cfg),
                lambda: [self._make_eyes(path, cfg) for path in self._others(version_id)],
            )
        except Exception as exc:
            logger.warning("A credits skip of Plex's could not be checked for story: {}", type(exc).__name__)
            found = None
        if found is None:
            self._later[(version_id, start_ms, end_ms)] = later
            return False
        store.save_story_under(
            version_id,
            start_ms,
            end_ms,
            duration_ms,
            story=found.story,
            basis=found.basis,
            from_ms=found.from_ms,
            seen=found.seen,
            now=now,
        )
        return True
