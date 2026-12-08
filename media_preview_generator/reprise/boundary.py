"""Short, independently seekable review windows. Never transcode a whole episode."""

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from loguru import logger

from . import acceleration
from .jump_preview import _CONTAINERS, JumpPreviewBusy

WINDOW_MS = 10000
# "Skip starts here" plays from the proposed start itself and on for at least 8 s: its video begins at the grid step at or
# before the start (at most 4 s earlier) and lasts 12 s. "Playback resumes here" keeps the 10 s window around its edge.
START_WINDOW_MS = 12000
WINDOWS = (WINDOW_MS, START_WINDOW_MS)
GRID_MS = 4000
BUDGET = 512 * 1024 * 1024
_NICE = shutil.which("nice")
_thread = threading.local()


def origin(at_ms):
    """Where the video around a skip's end begins (and the strip of pictures around either edge)."""
    return max(0, at_ms - 3000) // GRID_MS * GRID_MS


def start_origin(at_ms):
    """Where the video of a skip's start begins: the grid step at or before the start."""
    return max(0, at_ms) // GRID_MS * GRID_MS


@contextlib.contextmanager
def background():
    """Previews made ahead of time yield to everything else; one a person is waiting for does not."""
    _thread.background = True
    try:
        yield
    finally:
        _thread.background = False


def polite():
    """The command prefix for this thread's ffmpeg: lowest CPU priority for background work."""
    return [_NICE, "-n", "19"] if _NICE and getattr(_thread, "background", False) else []


class BoundaryCache:
    def __init__(self, directory, budget=BUDGET):
        self.directory = Path(directory)
        self.budget = budget
        self.lock = threading.Lock()
        self.building: dict[str, threading.Event] = {}
        # A process killed during an encode cannot run its finally block.
        for abandoned in self.directory.glob("*.part"):
            abandoned.unlink(missing_ok=True)

    def open(self, file, version, start, ffmpeg, window=WINDOW_MS):
        if start < 0 or start >= version.duration_ms or start % GRID_MS or window not in WINDOWS:
            raise ValueError("Choose a time inside this episode.")
        # The 10 s videos keep the key they always had; the longer start video is a new kind, so it has its own.
        kind = f"1:{version.id}:{version.size_bytes}:{version.mtime_ns}:{start}"
        key = hashlib.sha256((kind if window == WINDOW_MS else f"2:{kind[2:]}:{window}").encode()).hexdigest()
        path = self.directory / (key + ".mp4")
        with self.lock:
            try:
                os.utime(path)
                return path.open("rb")
            except FileNotFoundError:
                pass
            pending = self.building.get(key)
            if pending is None:
                if len(self.building) >= 3:
                    raise JumpPreviewBusy
                self.building[key] = threading.Event()
        if pending is not None:
            if not pending.wait(16):
                raise JumpPreviewBusy
            return path.open("rb")
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.directory, suffix=".part", delete=False) as temporary:
                temp = Path(temporary.name)
            try:
                self._encode(file, start, version, temp, ffmpeg, window)
                info = os.fstat(file.fileno())
                if (info.st_size, info.st_mtime_ns) != (version.size_bytes, version.mtime_ns):
                    raise FileNotFoundError("The episode changed while preparing the short video.")
                with self.lock:
                    os.replace(temp, path)
                    self._prune()
                    return path.open("rb")
            finally:
                temp.unlink(missing_ok=True)
        finally:
            with self.lock:
                self.building.pop(key).set()

    def _prune(self):
        files = [(s.st_mtime_ns, p, s.st_size) for p in self.directory.glob("*.mp4") for s in (p.stat(),)]
        size = sum(row[2] for row in files)
        if size > self.budget:
            for _, path, length in sorted(files):
                path.unlink(missing_ok=True)
                size -= length
                if size <= self.budget:
                    break

    @staticmethod
    def _encode(file, start, version, output, ffmpeg, window=WINDOW_MS):
        streams = json.loads(version.stream_signature)["streams"]
        tracks = [s for s in streams if s["codec_type"] == "audio"]
        track = next((s for s in tracks if s.get("disposition", {}).get("default")), tracks[0] if tracks else None)
        video = next((s for s in streams if s["codec_type"] == "video"), {})
        threads = "1" if polite() else "2"
        source = [
            "-ss",
            f"{start / 1000:.3f}",
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            _CONTAINERS,
            "-i",
            f"/proc/self/fd/{file.fileno()}",
            "-t",
            f"{min(window, version.duration_ms - start) / 1000:.3f}",
            "-map",
            "0:V:0",
            *(["-map", f"0:{track['index']}"] if track else []),
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-sn",
            "-dn",
            "-filter_threads",
            "1",
            "-vf",
            "fps=24,scale=w='max(2,trunc(min(480,270*dar)/2)*2)':h='max(2,trunc(min(270,480/dar)/2)*2)'"
            ":flags=fast_bilinear,setsar=1",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-threads",
            threads,
            "-preset",
            "ultrafast",
            "-crf",
            "26",
            "-g",
            "12",
            "-bf",
            "0",
            "-maxrate",
            "700k",
            "-bufsize",
            "350k",
            "-c:a",
            "aac",
            "-b:a",
            "64k",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            "-f",
            "mp4",
            str(output),
        ]
        # Measured on the loaded server: a verified GPU decodes a window 2 to 5 times sooner than the CPU (10-bit and
        # 4K most of all). As for analysis, a GPU that fails is noted and the window is made on the CPU.
        devices = [
            a
            for a in acceleration.plan(ffmpeg)
            if acceleration.eligible(
                a,
                ffmpeg,
                video.get("codec_name"),
                video.get("profile"),
                str(video.get("pix_fmt")),
                int(video.get("width") or 0),
                int(video.get("height") or 0),
            )
        ][:1]
        for device in [*devices, None]:
            command = [*polite(), ffmpeg, "-nostdin", "-v", "error", "-y", "-threads", threads]
            command += [*(device.args if device else ()), *source]
            try:
                subprocess.run(command, pass_fds=(file.fileno(),), capture_output=True, check=True, timeout=25)
                return
            except subprocess.SubprocessError as exc:
                if device is None:
                    raise OSError("The short video could not be prepared. You can still review the pictures.") from exc
                reason = (getattr(exc, "stderr", None) or b"").decode(errors="replace")[-200:] or type(exc).__name__
                logger.warning("Review window decode on {} failed ({}); retrying on the CPU", device.label, reason)
                acceleration.record_fallback(device, reason)
