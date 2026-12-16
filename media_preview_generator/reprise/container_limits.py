"""What the container the engine runs in allows, so parallel work never asks for more than it has.

A container started with a process limit (Docker's ``--pids-limit``) counts every thread of every process against it,
FFmpeg's and Python's alike. Past the limit a thread cannot start, FFmpeg logs an error ("Resource temporarily
unavailable", "ff_frame_thread_encoder_init failed"), and a decode has to treat that as fatal like any other log error:
the analysis then ends with "Native frame metadata failed".

A container started with a memory limit (``--memory``) loses its biggest process to the kernel when its programs hold
more than that, so ``memory_limit`` and ``memory_in_use`` let an analysis stop itself first (see ``memory``).
"""

from __future__ import annotations

_CGROUP = "/sys/fs/cgroup"


def _read(path):
    try:
        with open(path, encoding="ascii") as handle:
            return handle.read().strip()
    except OSError:
        return None


def process_headroom():
    """How many more processes and threads this container may start, or ``None`` when it has no limit (or the limit
    cannot be read, which is taken as none)."""
    for root in (_CGROUP, f"{_CGROUP}/pids"):  # cgroup v2 as a container sees it, then cgroup v1
        limit = _read(f"{root}/pids.max")
        if limit is None:
            continue
        used = _read(f"{root}/pids.current")
        if not limit.isdigit() or used is None or not used.isdigit():
            return None
        return max(0, int(limit) - int(used))
    return None


def _bytes(path):
    text = _read(path)
    return int(text) if text is not None and text.isdigit() else None


def _stat(path):
    found = {}
    for line in (_read(path) or "").splitlines():
        name, _, value = line.partition(" ")
        if value.isdigit():
            found[name] = int(value)
    return found


def memory_limit():
    """The container's memory limit in bytes, or ``None`` when it has none (or it cannot be read, which is taken as
    none: a limit of a few exabytes, which is how cgroup v1 says "none", counts as none too)."""
    for path in (f"{_CGROUP}/memory.max", f"{_CGROUP}/memory/memory.limit_in_bytes"):  # cgroup v2, then v1
        limit = _bytes(path)
        if limit is not None:
            return limit if limit < 1 << 50 else None
    return None


def memory_in_use():
    """The bytes the container's programs hold that only swap could take from it, in memory or swapped out (the page
    cache is not counted: the kernel gives it back when it needs the room), or ``None`` when that cannot be read."""
    stat = _stat(f"{_CGROUP}/memory.stat")
    if stat:
        return stat.get("anon", 0) + stat.get("kernel", 0) + (_bytes(f"{_CGROUP}/memory.swap.current") or 0)
    stat = _stat(f"{_CGROUP}/memory/memory.stat")
    return stat["rss"] + stat.get("swap", 0) if "rss" in stat else None
