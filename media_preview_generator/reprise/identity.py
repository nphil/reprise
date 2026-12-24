"""File generation identity. Stat identity is explicitly not a content digest.

A generation is the file's path, size, modification time, duration and stream layout. The change time
(ctime), device number and inode are recorded but are not part of it: a permissions, hard-link or mover
pass moves the change time, Unraid's user-share mount comes back from a reboot with a new device number
(every file in one library read as "changed" after one), and its mover gives a file moved between the
cache and the array a new inode, all without touching the content. A real replacement or edit changes
the size or the modification time, and those still start a new generation.
"""

import contextlib
import hashlib
import json
import os
import threading

from .models import MediaVersion


def media_version(path: str, duration_ms: int, stream_signature: str, *, digest: str | None = None) -> MediaVersion:
    path = os.path.realpath(path)
    st = os.stat(path)
    if duration_ms <= 0 or not stream_signature:
        raise ValueError("duration and stream timing are required")
    # The digest, when supplied, is historical evidence, not a live verification.
    fields = [
        path,
        st.st_size,
        st.st_mtime_ns,
        duration_ms,
        stream_signature,
        ["sha256", digest] if digest else ["stat-only", None],
    ]
    identifier = hashlib.sha256(json.dumps(fields, separators=(",", ":")).encode()).hexdigest()
    return MediaVersion(
        identifier,
        path,
        st.st_size,
        st.st_mtime_ns,
        st.st_ctime_ns,
        duration_ms,
        stream_signature,
        st.st_dev,
        st.st_ino,
        "sha256-recorded" if digest else "stat-only",
        digest,
    )


_look = threading.local()


@contextlib.contextmanager
def one_look():
    """Within the block this thread examines each file once. A block inside another one shares what it has seen. Put it
    only around a pass that reads: a write inside it would not be seen by the pass's own later reads.

    A season's review asks about the same few files hundreds of times (every result re-checks its references), and each
    look is several system calls. While an analysis runs in the same process every one of them waits its turn again, so
    a 2 s read took 25 s. The block is one read of a few seconds; nothing is remembered after it.
    """
    outer = getattr(_look, "seen", None)
    _look.seen = {} if outer is None else outer
    try:
        yield
    finally:
        _look.seen = outer


def remember(key, value):
    """Within a ``one_look`` block, hand over something already read so the block's later reads of it cost nothing."""
    seen = getattr(_look, "seen", None)
    if seen is not None:
        seen.setdefault(key, value)


def _once(key, look):
    seen = getattr(_look, "seen", None)
    if seen is None:
        return look()
    if key not in seen:
        seen[key] = look()
    return seen[key]


def realpath(path: str) -> str:
    """``os.path.realpath``, looked up once inside a ``one_look`` block: it is one system call for every folder."""
    return _once(("realpath", path), lambda: os.path.realpath(path))


def currency(version: MediaVersion) -> str | None:
    """None while the file at the recorded path is the file that was read; otherwise why not.

    ``"missing"``: nothing is at that path any more (renamed, replaced or deleted, as a Sonarr or Radarr upgrade does).
    ``"unreachable"``: the path can't be read right now (storage not mounted, an I/O error, permissions).
    ``"moved"``: the path now resolves somewhere else. ``"changed"``: the size or modification time differs.
    """
    return _once((version.canonical_path, version.size_bytes, version.mtime_ns), lambda: _currency(version))


def _currency(version):
    try:
        st = os.stat(version.canonical_path)
    except (FileNotFoundError, NotADirectoryError):
        return "missing"
    except OSError:
        return "unreachable"
    if realpath(version.canonical_path) != version.canonical_path:
        return "moved"
    if (st.st_size, st.st_mtime_ns) != (version.size_bytes, version.mtime_ns):
        return "changed"
    return None


def is_current(version: MediaVersion) -> bool:
    return currency(version) is None


def same_file(left: MediaVersion, right: MediaVersion) -> bool:
    """Whether two current versions are one file on disk right now (a hard link, or the same path twice): the live
    device and inode, compared at the same moment, since the recorded ones may predate a reboot or a mover pass."""
    return _once((left.canonical_path, right.canonical_path), lambda: _same_file(left, right))


def _same_file(left, right):
    try:
        return os.path.samefile(left.canonical_path, right.canonical_path)
    except OSError:
        return False
