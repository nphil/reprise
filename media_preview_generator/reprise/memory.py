"""Keeping Reprise's analyses inside the container's memory.

A container that crosses its memory limit loses its biggest process to the kernel, and that is the app with every
analysis in it. Three things keep one analysis from costing the others that:

* ``fit_slot``: a picture fit holds full-size frames (and works on arrays several times their size), so only
  ``fit_slots()`` of them run at once, whatever the number of searches running;
* ``check``: an analysis asks, between its steps, whether the container is nearly out of memory (the memory in use
  and in swap, against the limit) and stops itself with a plain reason (``MemoryLimit``) instead of waiting for the
  kernel to stop the whole app;
* ``trim``: memory an analysis freed goes back to the system when it ends, instead of staying with the app as holes
  between the frames of the next one.

The numbers come from the container's own cgroup, so they hold on any host that sets a limit; a container with no
limit is never stopped by this.
"""

from __future__ import annotations

import contextlib
import ctypes
import gc
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterator

from loguru import logger

from . import container_limits
from .media import Cancelled

LINE = 0.88  # the share of the container's memory (in use plus swapped out) at which an analysis stops itself
FIT_FRAME_BYTES = 384 * 1024**2  # the decoded frames one picture fit may hold (more instants are not taken past it)
FIT_PEAK_BYTES = 900 * 1024**2  # what one picture fit holds at most: those frames and its working arrays
FIT_SHARE = 0.3  # the share of the container's memory all running picture fits together may take
_ASK_EVERY_S = 1.0  # the container is asked how much memory it holds at most this often
_REPORT_EVERY_S = 600  # what holds the memory is written to the log at most this often


class MemoryLimit(Exception):
    """An analysis stopped because the container was nearly out of memory. The text says so in plain words."""


def fit_slots() -> int:
    """How many picture fits may run at once: as many as ``FIT_SHARE`` of the container's memory holds, at least one
    and at most four."""
    cap = container_limits.memory_limit()
    return 4 if cap is None else max(1, min(4, int(FIT_SHARE * cap // FIT_PEAK_BYTES)))


class _Slots:
    """A counting lock that gives up when the analysis that waits for it is cancelled."""

    def __init__(self) -> None:
        self._lock = threading.Condition()
        self._taken = 0

    @contextlib.contextmanager
    def hold(self, cancel: Callable[[], bool]) -> Iterator[None]:
        with self._lock:
            while self._taken >= fit_slots():  # asked each time: the container's limit may be changed while it runs
                if cancel():
                    raise Cancelled("Analysis cancelled")
                self._lock.wait(0.1)
            self._taken += 1
        try:
            yield
        finally:
            with self._lock:
                self._taken -= 1
                self._lock.notify()


_slots = _Slots()


def fit_slot(cancel: Callable[[], bool]) -> contextlib.AbstractContextManager[None]:
    """Hold one of the picture-fit slots (see ``fit_slots``) for the ``with`` block, waiting for it while the others
    are taken. Raises ``Cancelled`` when ``cancel`` says so meanwhile."""
    return _slots.hold(cancel)


def trim() -> bool:
    """Give the system the memory the app freed but still holds (glibc keeps freed blocks between live ones). False
    where there is no such call to make."""
    try:
        return bool(ctypes.CDLL("libc.so.6").malloc_trim(0))
    except (OSError, AttributeError):
        return False


def _gigabytes(value: int) -> str:
    return f"{value / 1024**3:.1f}"


_state = {"asked": 0.0, "share": 0.0, "relieved": -_ASK_EVERY_S, "reported": -_REPORT_EVERY_S}
_state_lock = (
    threading.Lock()
)  # guards ``_state``: when the cgroup was last asked and what it said, the last relief and report
_relief = threading.Lock()  # one analysis at a time gives memory back; the others use what it found


def _share(now: float) -> tuple[float, int, int] | None:
    """``(share, bytes in use, limit)`` of the container's memory, or None when it has no limit."""
    cap = container_limits.memory_limit()
    used = container_limits.memory_in_use() if cap is not None else None
    found = None if cap is None or used is None else (used / cap, used, cap)
    with _state_lock:
        _state["asked"], _state["share"] = now, found[0] if found else 0.0
    return found


def check(*, clock: Callable[[], float] = time.monotonic) -> None:
    """Raise ``MemoryLimit`` when the container is nearly out of memory: an analysis calls this between its steps, so
    that the one that finds the memory gone stops, and the app with all its other analyses goes on. Memory the app
    holds without using is given back first (``trim``); only what is still over the line stops the analysis."""
    now = clock()
    with _state_lock:
        if now - _state["asked"] < _ASK_EVERY_S and _state["share"] < LINE:
            return
    found = _share(now)
    if found is None or found[0] < LINE:
        return
    with _relief:
        with _state_lock:
            due = clock() - _state["relieved"] >= _ASK_EVERY_S
        if due:
            gc.collect()
            trim()
            with _state_lock:
                _state["relieved"] = clock()
        found = _share(clock())
    if found is None or found[0] < LINE:
        return
    _, used, cap = found
    _report(now)
    raise MemoryLimit(
        f"Reprise stopped this analysis because the container was nearly out of memory ({_gigabytes(used)} of "
        f"{_gigabytes(cap)} GB in use). Stopping one analysis keeps the app and the others running. "
        "Analyze the episode again when fewer analyses are running."
    )


def _report(now: float) -> None:
    """Write what holds the app's memory to the log (the biggest kinds of object, and the arrays and frames among
    them), once in a while: the next time the line is crossed, the log says what was holding it."""
    with _state_lock:
        if now - _state["reported"] < _REPORT_EVERY_S:
            return
        _state["reported"] = now
    try:
        import numpy as np

        counts: Counter[str] = Counter()
        arrays = frames = 0
        for item in gc.get_objects():
            counts[type(item).__name__] += 1
            if isinstance(item, np.ndarray):
                arrays += item.nbytes if item.base is None else 0
            elif isinstance(item, bytes | bytearray) and len(item) >= 1 << 20:
                frames += len(item)
        top = ", ".join(f"{name} {count}" for name, count in counts.most_common(6))
        logger.warning(
            "Reprise memory is over its line: {} threads, arrays {} MB, buffers of 1 MB or more {} MB; "
            "most numerous objects: {}",
            threading.active_count(),
            arrays // 1024**2,
            frames // 1024**2,
            top,
        )
    except Exception:
        logger.opt(exception=True).debug("Reprise could not list what holds its memory")
