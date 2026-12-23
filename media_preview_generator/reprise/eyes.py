"""One episode's picture, sound and the local model's reading of single frames, counted.

``refine`` and the other background checks ask three things of a file: small grey thumbnails of a stretch, the sound of
a stretch, and what the local vision model says a frame shows. This class answers them through ``localvision``'s ffmpeg
reader and model, remembers what it was asked so nothing is read twice, and counts the model's frames and the seconds
spent, so a check can be held to a budget and its cost can be reported.
"""

from __future__ import annotations

import time
from collections.abc import Callable

import numpy as np

from . import localvision, signals
from . import visionmatch as vm


class OutOfBudget(Exception):
    """The check has used the model frames it was allowed."""


class Eyes:
    def __init__(
        self,
        path: str,
        source: localvision.Source,
        cfg: localvision.Config,
        *,
        budget: int = 16,
        judge: Callable[[localvision.Config, bytes], tuple[str, bool] | None] = localvision.judge,
        judge_underneath: Callable[[localvision.Config, bytes], bool | None] = localvision.judge_underneath,
    ) -> None:
        self.path, self.source, self.cfg, self.budget, self._judge = path, source, cfg, budget, judge
        self._judge_underneath = judge_underneath
        self._underneath: dict[int, bool | None] = {}
        self.frames = 0  # frames shown to the model
        self.reads = 0  # stretches of picture or sound read from the file
        self.seconds = 0.0  # time spent reading and asking
        self._scenes: dict[int, tuple[str, bool] | None] = {}
        self._pictures: dict[tuple[int, int], vm.Frames] = {}
        self._sound: dict[tuple[int, int], np.ndarray] = {}

    @property
    def model(self) -> bool:
        """Whether the model may be asked at all."""
        return self.cfg.enabled

    def pictures(self, lo: int, hi: int) -> vm.Frames:
        """Thumbnails of ``lo``..``hi`` ms, ``vm.FPS`` a second, with their times."""
        lo = max(0, lo)
        if (lo, hi) not in self._pictures:
            began = time.monotonic()
            raw = self.source.gray(self.path, lo, hi)
            self.reads += 1
            size = vm.THUMB_W * vm.THUMB_H
            count = len(raw) // size
            times = [lo + round(i * 1000 / vm.FPS) for i in range(count)]
            self._pictures[(lo, hi)] = vm.frames_from_raw(times, raw)
            self.seconds += time.monotonic() - began
        return self._pictures[(lo, hi)]

    def sparse(self, lo: int, hi: int) -> vm.Frames:
        """Thumbnails of the keyframes of ``lo``..``hi`` ms, at least ``1.5 s`` apart: a cheap look at a long stretch."""
        began = time.monotonic()
        times, raw = self.source.sparse(self.path, max(0, lo), hi)
        self.reads += 1
        self.seconds += time.monotonic() - began
        return vm.frames_from_raw(times, raw)

    def samples(self, lo: int, hi: int) -> np.ndarray:
        """The sound of ``lo``..``hi`` ms as floats from -1 to 1 (empty when the file has none)."""
        lo = max(0, lo)
        if (lo, hi) not in self._sound:
            began = time.monotonic()
            audio = getattr(self.source, "audio", None)
            raw = audio(self.path, lo, hi) if audio is not None else b""
            self.reads += 1
            self._sound[(lo, hi)] = np.frombuffer(raw[: len(raw) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
            self.seconds += time.monotonic() - began
        return self._sound[(lo, hi)]

    def sound(self, lo: int, hi: int) -> list[signals.Event]:
        return signals.sound_events(self.samples(lo, hi), max(0, lo))

    @property
    def unanswered(self) -> bool:
        """Whether a frame it showed the model got no answer."""
        return None in self._scenes.values()

    def scenes(self, times: list[int]) -> list[tuple[str, bool] | None]:
        """``(scene, overlay text)`` for the frame at each time, or None where the frame or the model failed. Raises
        ``OutOfBudget`` before asking for more frames than the check may."""
        return self._ask(times, self._scenes, self._judge)

    def underneath(self, times: list[int]) -> list[bool | None]:
        """Whether the picture under any names at each time is a moment of the story, or None where the frame or the
        model failed. Raises ``OutOfBudget`` like ``scenes``, from the same allowance."""
        return self._ask(times, self._underneath, self._judge_underneath)

    def _ask(self, times: list[int], known: dict, judge: Callable) -> list:
        fresh = [t for t in dict.fromkeys(times) if t not in known]
        if not self.cfg.enabled or self.frames + len(fresh) > self.budget:
            if fresh:
                raise OutOfBudget
        for t in fresh:
            began = time.monotonic()
            try:
                answer = judge(self.cfg, self.source.still(self.path, t))
            except (OSError, ValueError):
                answer = None
            self.frames += 1
            self.seconds += time.monotonic() - began
            known[t] = answer
        return [known.get(t) for t in times]
