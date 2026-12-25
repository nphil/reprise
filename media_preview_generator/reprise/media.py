"""Bounded, cancellable local media decoding. No media is sent off-host.

Video checksums are over complete decoded frames, not resized thumbnails. Timestamp
values come from the decoder's presentation timestamps, never frame counts/FPS.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import queue
import re
import select
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from fractions import Fraction

from loguru import logger

from ..gpu.ffmpeg_capabilities import ffmpeg_binary
from ..markers.probe import ffprobe_path_for
from . import acceleration, canonical, reduction
from .identity import is_current
from .verification_profile import PROFILE_SPEC

MAX_OUTPUT = 128 * 1024 * 1024


class DecodeError(Exception):
    pass


class Cancelled(DecodeError):
    pass


def paired_ffprobe(ffmpeg_path):
    """Require the selected FFmpeg's sibling rather than a PATH fallback."""
    ffprobe = ffprobe_path_for(ffmpeg_path)
    ffmpeg = shutil.which(ffmpeg_path) or ffmpeg_path
    if os.path.dirname(os.path.abspath(ffprobe)) != os.path.dirname(os.path.abspath(ffmpeg)):
        raise DecodeError("Selected FFmpeg has no matching sibling ffprobe")
    return ffprobe


def check_current(media):
    if not is_current(media):
        raise DecodeError("Media changed since registration")


_DIAGNOSTIC = re.compile(r"^(?:\[[^\]\r\n]*\]\s*)?\[(?:warning|error|fatal|panic)\]")
_UNSIZED_STREAM = re.compile(r"^\[[^\]\r\n]*\]\s*\[warning\]\s*Could not find codec parameters for stream (\d+) \(")
# Warnings about a file's packaging that say nothing about the decoded picture or sound: a PCM track without a
# declared layout (FFmpeg assumes the one for its channel count, as the reader does), a Dolby Vision block the
# Matroska reader does not know, an MP4 user-data box it reads the other way.
_HARMLESS = re.compile(
    r"^(?:\[[^\]\r\n]*\]\s*)?\[warning\]\s*(?:"
    r"Guessed Channel Layout(?: for Input Stream #\d+\.\d+ )?: |"  # FFmpeg 7 and later, and its older wording
    r"Invalid Block Addition value \S+ for unknown Block Addition Mapping type |"
    r"UDTA parsing failed retrying raw$)"
)


def is_fatal_diagnostic(line, decoded_stream):
    """Whether an FFmpeg log line fails a decode: every warning and error does, except the demuxer saying it could
    not size a stream this command never decodes (a Blu-ray rip's PGS subtitles, an anime rip's attached fonts) and
    the packaging warnings in ``_HARMLESS``."""
    if not _DIAGNOSTIC.match(line):
        return False
    unsized = _UNSIZED_STREAM.match(line)
    if unsized:
        return int(unsized.group(1)) == decoded_stream
    return not _HARMLESS.match(line)


_TIMESCALE_UNSET = re.compile(r"^(?:\[[^\]\r\n]*\]\s*)?\[warning\]\s*stream (\d+), timescale not set$")


def attached_pictures(streams):
    """How many of a file's streams (``ffprobe -show_streams``) are attached pictures: an MP4's cover art."""
    return sum(1 for s in streams if (s.get("disposition") or {}).get("attached_pic") == 1)


class DiagnosticFilter:
    """Which FFmpeg log lines fail one decode: ``is_fatal_diagnostic``, plus the one warning that has to be counted.

    An MP4's cover art (its ``covr`` box) becomes a stream of its own that FFmpeg never numbers or gives a timescale,
    so opening the file logs "stream 0, timescale not set" once per picture, whatever its real tracks are. A real
    track that lacks its timescale logs the same line under its own number, so for the decoded stream the line passes
    only as many times as the file has attached pictures, and only as stream 0 (the number the pictures are logged
    under); a stream this command does not decode never matters."""

    def __init__(self, decoded_stream, attached):
        self.decoded_stream = decoded_stream
        self.cover_warnings = attached

    def fatal(self, line):
        unset = _TIMESCALE_UNSET.match(line)
        if unset is None:
            return is_fatal_diagnostic(line, self.decoded_stream)
        stream = int(unset.group(1))
        if stream != self.decoded_stream:
            return False
        if stream == 0 and self.cover_warnings > 0:
            self.cover_warnings -= 1
            return False
        return True


def diagnostic_text(line):
    """An FFmpeg log line as one short piece of an error message. The address FFmpeg prints after a component's name
    ("[rawvideo @ 0x5598a60c62c0]") changes every run and says nothing."""
    return re.sub(r" @ 0x[0-9a-fA-F]+", "", line).strip()[:240]


def run(command, cancel_check, pause_check, limit=MAX_OUTPUT, *, reject_stderr=False, capture_stderr=False):
    """Capture stdout to a bounded temporary file and drain bounded diagnostics."""
    with tempfile.TemporaryFile() as output:
        proc = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.PIPE, start_new_session=True, bufsize=0
        )
        errors = bytearray()
        failed = threading.Event()

        def drain():
            line_size = 0
            while True:
                chunk = os.read(proc.stderr.fileno(), 4096)
                if not chunk:
                    return
                if len(errors) + len(chunk) > 16 * 1024 * 1024:
                    failed.set()
                    return
                for part in chunk.splitlines(keepends=True):
                    line_size += len(part)
                    if line_size > 65536:
                        failed.set()
                        return
                    if part.endswith((b"\n", b"\r")):
                        line_size = 0
                errors.extend(chunk)
                if reject_stderr:
                    failed.set()
                    return

        reader = threading.Thread(target=drain, name="reprise-diagnostics", daemon=True)
        paused = False
        try:
            reader.start()
            while proc.poll() is None:
                if cancel_check():
                    raise Cancelled("Analysis cancelled")
                if failed.is_set():
                    raise DecodeError("Decoder diagnostics failed or exceeded resource limit")
                want_pause = bool(pause_check())
                if want_pause != paused:
                    os.killpg(proc.pid, signal.SIGSTOP if want_pause else signal.SIGCONT)
                    paused = want_pause
                if output.tell() > limit:
                    raise DecodeError("Decode output exceeded resource limit")
                time.sleep(0.05)
            reader.join()
            if cancel_check():
                raise Cancelled("Analysis cancelled")
            if failed.is_set() or proc.returncode or (reject_stderr and errors):
                raise DecodeError("Media decoder failed: " + bytes(errors[:512]).decode("utf-8", "replace"))
            output.seek(0, os.SEEK_END)
            if output.tell() > limit:
                raise DecodeError("Decode output exceeded resource limit")
            output.seek(0)
            data = output.read()
            return (data, bytes(errors)) if capture_stderr else data
        finally:
            if proc.poll() is None:
                if paused:
                    os.killpg(proc.pid, signal.SIGCONT)
                os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            if reader.ident is not None:
                reader.join()
            proc.stderr.close()


def probe(media, cancel_check, pause_check, *, ffmpeg_path=None):
    check_current(media)
    selected = ffmpeg_path if ffmpeg_path is not None else ffmpeg_binary()
    raw = run(
        [paired_ffprobe(selected), "-v", "error", "-show_streams", "-show_format", "-of", "json", media.canonical_path],
        cancel_check,
        pause_check,
        2 * 1024 * 1024,
    )
    info = json.loads(raw)
    signature = json.loads(media.stream_signature)
    tracks = signature.get("audio_streams")
    if not isinstance(tracks, list) or not tracks:
        raise DecodeError("No verified audio track mapping")
    audio = {s["index"]: s for s in info["streams"] if s.get("codec_type") == "audio"}
    ids, indices, result = set(), set(), []
    for item in tracks:
        raw_id, idx = item.get("plex_id"), item.get("index")
        track_id = str(raw_id) if raw_id is not None else ""
        if not track_id or not isinstance(idx, int) or idx in indices or track_id in ids or idx not in audio:
            raise DecodeError("Ambiguous or invalid audio track mapping")
        s = audio[idx]
        rate, channels = int(s.get("sample_rate", 0)), int(s.get("channels", 0))
        if not 0 < rate <= 96000 or not 0 < channels <= 8:
            raise DecodeError("Unsupported audio format")
        ids.add(track_id)
        indices.add(idx)
        tags = s.get("tags")
        language = str(tags.get("language", "")).lower() if isinstance(tags, dict) else ""
        result.append((track_id, idx, rate, channels, "" if language == "und" else language))
    if indices != set(audio):
        raise DecodeError("Not every audio stream has a verified Plex mapping")
    videos = [
        s
        for s in info["streams"]
        if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
    ]
    if len(videos) != 1:
        raise DecodeError("Expected one unambiguous video stream")
    origin = Fraction(str(info.get("format", {}).get("start_time", "0")))
    return videos[0]["index"], result, origin


def video_frames(media, stream, start, end, cancel_check, pause_check, threads, *, ffmpeg_path=None):
    # With copyts, the output endpoint is on the normalized media timeline.
    # A duration limit can cut off a nonzero seek before any frames appear.
    command = [
        ffmpeg_path if ffmpeg_path is not None else ffmpeg_binary(),
        "-nostdin",
        "-v",
        "error",
        "-threads",
        str(threads),
        "-copyts",
        "-start_at_zero",
        "-ss",
        f"{start / 1000:.3f}",
        "-i",
        media.canonical_path,
        "-to",
        f"{end / 1000:.3f}",
        "-map",
        f"0:{stream}",
        "-an",
        "-sn",
        "-dn",
        "-fps_mode",
        "passthrough",
        "-enc_time_base",
        "-1",
        "-f",
        "framemd5",
        "-",
    ]
    lines = run(command, cancel_check, pause_check, 16 * 1024 * 1024).decode("ascii").splitlines()
    tb = None
    frames = []
    for line in lines:
        if line.startswith("#tb 0:"):
            tb = Fraction(line.split(":", 1)[1].strip())
        elif not line.startswith("#") and line.strip():
            if tb is None:
                raise DecodeError("Missing video time base")
            fields = [s.strip() for s in line.split(",")]
            pts = Fraction(int(fields[2])) * tb * 1000
            frames.append((pts, fields[5]))
    if not frames or any(a[0] >= b[0] for a, b in zip(frames, frames[1:], strict=False)):
        raise DecodeError("Missing or non-monotonic video presentation timestamps")
    return frames


def audio_pcm(media, track, start, end, origin, cancel_check, pause_check, threads, *, ffmpeg_path=None):
    selected = ffmpeg_path if ffmpeg_path is not None else ffmpeg_binary()
    _, idx, rate, channels = track[:4]  # a track as ``probe`` gives it also carries its language
    # Raw PCM has no timestamps; independently check the input timeline.
    # A start timestamp causes a seek, which can skip the first decoded frame.
    interval = f"%{float(origin + Fraction(end, 1000)):.6f}"
    cmd = [
        paired_ffprobe(selected),
        "-v",
        "error",
        "-select_streams",
        str(idx),
        "-read_intervals",
        interval,
        "-show_frames",
        "-show_entries",
        "frame=best_effort_timestamp_time,nb_samples",
        "-of",
        "json",
        media.canonical_path,
    ]
    parsed = json.loads(run(cmd, cancel_check, pause_check, 4 * 1024 * 1024))
    spans = []
    for frame in parsed.get("frames", []):
        try:
            p = Fraction(frame["best_effort_timestamp_time"]) - origin
            spans.append((p, p + Fraction(int(frame["nb_samples"]), rate)))
        except (KeyError, ValueError, ZeroDivisionError) as exc:
            raise DecodeError("Missing audio presentation timing") from exc
    cursor = Fraction(0)
    for lo, hi in spans:
        if abs(lo - cursor) > Fraction(1, 1000):
            raise DecodeError("Audio timestamps do not follow a continuous sample clock")
        cursor += hi - lo
    if not spans or cursor < Fraction(end, 1000) or (start * rate) % 1000 or (end * rate) % 1000:
        raise DecodeError("Audio timing does not continuously cover the window")
    # Sample-count trimming avoids losing/duplicating samples when container
    # timestamps have coarser precision than the audio sample clock.
    trim = f"atrim=start_sample={start * rate // 1000}:end_sample={end * rate // 1000},asetpts=PTS-STARTPTS"
    command = [
        selected,
        "-nostdin",
        "-v",
        "error",
        "-threads",
        str(threads),
        "-i",
        media.canonical_path,
        "-map",
        f"0:{idx}",
        "-vn",
        "-sn",
        "-dn",
        "-af",
        trim,
        "-c:a",
        "pcm_s32le",
        "-f",
        "s32le",
        "-",
    ]
    expected = (end - start) * rate * channels * 4 // 1000
    if expected > MAX_OUTPUT:
        raise DecodeError("Audio window exceeds resource limit")
    data = run(command, cancel_check, pause_check, min(MAX_OUTPUT, expected + rate * channels * 4))
    if len(data) != expected:
        raise DecodeError("Incomplete or discontinuous audio window")
    return data


@dataclass(frozen=True)
class NativePlane:
    data: memoryview
    width: int
    height: int
    stride_bytes: int
    sample_bytes: int


@dataclass(frozen=True)
class NativeFrame:
    # Planes retain their own immutable bytes and remain valid after advancing.
    pts_ms: Fraction
    planes: tuple[NativePlane, ...]
    width: int
    height: int
    pixel_format: str
    bit_depth: int
    color_range: str
    color_space: str
    color_primaries: str
    color_transfer: str
    chroma_location: str
    sample_aspect_ratio: Fraction
    interpretation_flags: tuple[str, ...]
    chroma_provenance: str = "audited-window-constant"
    # A frame the GPU reduced to its canonical grid before it was downloaded (``reduction``) carries those cells and
    # no planes; ``canonical.picture`` reads either.
    cells: canonical.Cells | None = None


_NATIVE_FORMATS = {
    "yuv420p": (2, 2, 1),
    "yuv422p": (2, 1, 1),
    "yuv444p": (1, 1, 1),
    "yuvj420p": (2, 2, 1),  # the same layouts declared full range
    "yuvj422p": (2, 1, 1),
    "yuvj444p": (1, 1, 1),
    "yuv420p10le": (2, 2, 2),
    "yuv422p10le": (2, 1, 2),
    "yuv444p10le": (1, 1, 2),
}
_CHROMA_LOCATIONS = {"left", "center", "topleft", "top", "bottomleft", "bottom", "unspecified"}
# Side data that describes a picture or how a display should show it and never changes the decoded samples the
# comparison reads: HDR mastering and light levels, Dolby Vision and HDR10+ dynamic metadata, timecodes, captions.
# Anything else (a rotation, 3D packing, a crop) changes what the samples mean and is refused.
STREAM_SIDE_DATA = frozenset(
    {
        "DOVI configuration record",
        "Mastering display metadata",
        "Content light level metadata",
        "Ambient viewing environment",
        "CPB properties",
    }
)
_FRAME_SIDE_DATA = frozenset(
    {
        "H.26[45] User Data Unregistered SEI message",
        "Mastering display metadata",
        "Content light level metadata",
        "Dolby Vision Metadata",
        "Dolby Vision RPU Data",
        "HDR Dynamic Metadata SMPTE2094-40 (HDR10+)",
        "HDR Dynamic Metadata CUVA 005.1 2021 (Vivid)",
        "Ambient viewing environment",
        "SMPTE 12-1 timecode",
        "GOP timecode",
        "ATSC A53 Part 4 Closed Captions",
        "Active format description",
    }
)
_NATIVE_FRAME_LIMIT = 64 * 1024 * 1024
_NATIVE_PROTOCOL_TIMEOUT = 30.0  # Fail closed if paired decoder pipes stop making progress.
# The decoder logs a frame's showinfo record before it writes the frame's pixels and runs about 15 frames ahead of what
# the reader has taken. A reader that stops taking the log while it waits for pixels (a full queue did that) deadlocks
# with the decoder: the decoder blocks writing a log pipe nobody reads, so the pixels never come ("Native frame payload
# stalled", seen with FFmpeg 5.1 and 8.1 on a host whose pipes hold 8 KB). So the log is always drained: records wait
# unread in an unbounded queue (under 1 KB each), at most this many; a decoder further ahead than that is not behaving
# like FFmpeg and fails closed.
_NATIVE_METADATA_BACKLOG = 1024


class _PendingAudit:
    """The audit's frame timestamps while ffprobe is still reading them.

    The audit is a second full decode of the window, so it runs beside the reader's decode instead of before it (a
    quarter of a scan's time). Nothing is accepted earlier than before: the reader compares the timestamps it saw with
    these when the stream ends and a failed audit raises its own error there, or at exit if the stream was never read,
    and every consumer takes frames only from a reader that exited without an error. Whoever created the audit closes it.
    """

    def __init__(self, work):
        self._future = _AUDIT_POOL.submit(work)

    def result(self):
        return self._future.result()

    def __contains__(self, item):
        return item in self.result()

    def __iter__(self):
        return iter(self.result())

    def raise_if_failed(self):
        if self._future.done():
            self._future.result()

    def close(self):
        """Do not leave ffprobe running behind an abandoned reader: wait for it (cancel and pause still reach it)."""
        self._future.cancel()
        with contextlib.suppress(Exception):
            self._future.exception()


def _close_audit(audit):
    pending = audit[10] if audit else None
    if isinstance(pending, _PendingAudit):
        pending.close()


def _raise_failed_audit(audit):
    pending = audit[10] if audit else None
    if isinstance(pending, _PendingAudit):
        pending.raise_if_failed()


_AUDIT_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="reprise-audit")


def _native_audit(media, stream, start, end, cancel, pause, threads, ffmpeg_path):
    """Verify one window-constant chroma location; this does not pair frames."""
    check_current(media)
    versions = []
    ffprobe = paired_ffprobe(ffmpeg_path)
    for binary in (ffmpeg_path, ffprobe):
        lines = run([binary, "-version"], cancel, pause, 65536, reject_stderr=True).decode("utf-8").splitlines()
        try:
            versions.append(
                (
                    lines[0].split()[2],
                    next(line for line in lines if line.startswith("configuration:")),
                    tuple(line for line in lines if line.startswith(("libavutil ", "libavcodec ", "libavformat "))),
                )
            )
        except (IndexError, StopIteration) as exc:
            raise DecodeError("Cannot verify FFmpeg build compatibility") from exc
    if versions[0] != versions[1]:
        raise DecodeError("FFmpeg and ffprobe builds differ")
    probing = [ffprobe, "-v", "error", "-err_detect", "explode", "-threads", str(threads)]
    base = [*probing, "-select_streams", str(stream)]
    info = json.loads(
        run(
            # Every stream is listed, not only the selected one: the attached pictures among them decide which
            # decoder warnings are about the file's cover art and which are about the picture being decoded.
            probing + ["-show_streams", "-show_format", "-of", "json", media.canonical_path],
            cancel,
            pause,
            2 * 1024 * 1024,
            reject_stderr=True,
        )
    )
    try:
        selected = [s for s in info["streams"] if s["index"] == stream][0]
        attached = attached_pictures(info["streams"])
        origin = Fraction(info["format"]["start_time"])
        tb = Fraction(selected["time_base"])
        chroma = selected.get("chroma_location") or "unspecified"
        pix = selected["pix_fmt"]
        width, height = int(selected["width"]), int(selected["height"])
        sar = Fraction(selected["sample_aspect_ratio"].replace(":", "/"))
        stream_side_data = selected.get("side_data_list", [])
        tags = selected.get("tags", {})
        if not isinstance(stream_side_data, list) or not isinstance(tags, dict):
            raise DecodeError("Invalid stream interpretation metadata")
        if any(
            not isinstance(side, dict) or side.get("side_data_type") not in STREAM_SIDE_DATA | {"Display Matrix"}
            for side in stream_side_data
        ):
            raise DecodeError("Unsupported stream interpretation side data")
        flags = tuple(
            sorted(
                {"display_matrix" for side in stream_side_data if side.get("side_data_type") == "Display Matrix"}
                | ({"rotation"} if "rotate" in tags else set())
            )
        )
    except (KeyError, IndexError, ValueError, ZeroDivisionError) as exc:
        raise DecodeError("Missing native video format or timing metadata") from exc
    if pix not in _NATIVE_FORMATS or chroma not in _CHROMA_LOCATIONS:
        raise DecodeError("Unsupported native pixel format or chroma location")
    if width <= 0 or height <= 0 or tb <= 0 or sar <= 0:
        raise DecodeError("Invalid native video dimensions or time base")
    dx, dy, sample = _NATIVE_FORMATS[pix]
    cw, ch = (width + dx - 1) // dx, (height + dy - 1) // dy
    size = (width * height + 2 * cw * ch) * sample
    if size > _NATIVE_FRAME_LIMIT:
        raise DecodeError("Native frame exceeds resource limit")
    # The start may seek to an earlier keyframe. Every selected decoded frame
    # must be covered by this independently decoded superset and be uniform.
    first = origin + Fraction(max(0, start - 2000), 1000)
    # ffprobe stops on packet timestamps, before delayed B-frames are emitted.
    # Decode additional packets beyond the output cap; membership stays exact.
    last = origin + Fraction(end + 4000, 1000)
    interval = f"{float(first):.6f}%{float(last):.6f}"
    command = base + [
        "-read_intervals",
        interval,
        "-show_frames",
        "-show_entries",
        "frame=pts,chroma_location,decode_error_flags,width,height,interlaced_frame,sample_aspect_ratio,crop_top,crop_bottom,crop_left,crop_right:frame_side_data=side_data_type",
        "-of",
        "json",
        media.canonical_path,
    ]

    def audited_timestamps():
        try:
            output = run(command, cancel, pause, 16 * 1024 * 1024, reject_stderr=True)
        except Cancelled:
            raise
        except DecodeError:
            check_current(media)  # a file that changed while it was read is the reason, not its decoder
            raise
        parsed = json.loads(output)
        if not isinstance(parsed.get("frames"), list) or len(parsed["frames"]) > 100000:
            raise DecodeError("Native video audit record limit exceeded or invalid")
        pts = set()
        try:
            for frame in parsed["frames"]:
                point = (int(frame["pts"]) * tb - origin) * 1000
                if (
                    point in pts
                    or (frame.get("chroma_location") or "unspecified") != chroma
                    or int(frame.get("decode_error_flags", 0))
                ):
                    raise DecodeError("Ambiguous native video chroma audit")
                frame_sar = Fraction(frame["sample_aspect_ratio"].replace(":", "/"))
                side_data = frame.get("side_data_list", [])
                # Some ffprobe versions omit crop fields altogether. Reject any
                # reported crop, but do not claim omission proves uncropped input.
                if (
                    frame_sar != sar
                    or int(frame["interlaced_frame"]) != 0
                    or (int(frame["width"]), int(frame["height"])) != (width, height)
                    or any(int(frame.get(key, 0)) for key in ("crop_top", "crop_bottom", "crop_left", "crop_right"))
                    or not isinstance(side_data, list)
                    # FFmpeg 8 also attaches the stream display matrix to decoded
                    # frames. Allow it only when the stream is already flagged;
                    # consumers reject that flag rather than interpreting pixels.
                    or any(
                        not isinstance(side, dict)
                        or not (
                            side.get("side_data_type") in _FRAME_SIDE_DATA
                            or (side.get("side_data_type") == "3x3 displaymatrix" and "display_matrix" in flags)
                        )
                        for side in side_data
                    )
                ):
                    raise DecodeError("Unsupported native frame interpretation metadata")
                pts.add(point)
        except (KeyError, TypeError, ValueError) as exc:
            raise DecodeError("Missing native video chroma audit metadata") from exc
        if not pts:
            raise DecodeError("Empty native video chroma audit")
        check_current(media)
        return pts

    # ffprobe's decode of the window runs while the reader's ffmpeg decodes it too; see _PendingAudit.
    pts = _PendingAudit(audited_timestamps)
    return (
        pix,
        width,
        height,
        sample,
        cw,
        ch,
        size,
        chroma,
        sar,
        flags,
        pts,
        tb,
        selected.get("codec_name"),
        selected.get("profile"),
        attached,
    )


# A showinfo line that belongs to a frame's side data: the record itself or one of the lines it continues on (the hex
# payload of an H.264/HEVC user-data SEI, a Dolby Vision frame's mappings). Some encodes write kilobytes of them per
# frame (a 4.7 KB x264 SEI on every frame of one Blu-ray rip: 15 MB over a 97-s window), and the reader ignores them,
# so they do not count towards the diagnostics cap; every other line does, and every line keeps the per-line bound.
_SIDE_DATA_LINE = re.compile(rb"^\[Parsed_showinfo_\d+ @ [^\]]+\] \[info\](?!\s*(?:n:|color_range:|config ))")


# A pipe holds 64 KB unless told otherwise, and a full-HD frame is 3 MB. Each part costs the reader three turns at the
# interpreter (is the job paused, is there data, read it), and every turn waits for the threads that are comparing:
# most of an analysis was spent handing frames over in small parts. 1 MB is the most Linux gives without privileges.
_PIPE_BYTES = 1024 * 1024


def _widen(pipe):
    """Let ``pipe`` hold more of a decoder's output; one that may not (the user's limit on pipe memory) stays as it is."""
    with contextlib.suppress(OSError, AttributeError):
        fcntl.fcntl(pipe.fileno(), fcntl.F_SETPIPE_SZ, _PIPE_BYTES)


def _bounded_log_lines(pipe, total_limit=16 * 1024 * 1024, *, uncounted=None):
    """Read records with bounded lines and an optional total byte cap. Lines ``uncounted`` accepts are not charged
    to the cap (they still may not exceed the per-line bound), so a known, ignorable per-frame payload cannot trip
    it while a runaway diagnostic stream still does."""
    buffer = bytearray()
    total = 0
    while True:
        chunk = os.read(pipe.fileno(), 4096)
        if not chunk:
            if buffer:
                raise DecodeError("Truncated decoder diagnostic record")
            return
        buffer.extend(chunk)
        while True:
            index = buffer.find(b"\n")
            if index < 0:
                if len(buffer) > 65536:
                    raise DecodeError("Decoder diagnostic line exceeds resource limit")
                break
            if index > 65536:
                raise DecodeError("Decoder diagnostic line exceeds resource limit")
            line = bytes(buffer[:index])
            del buffer[: index + 1]
            if uncounted is None or not uncounted(line):
                total += index + 1
                if total_limit is not None and total > total_limit:
                    raise DecodeError("Decoder diagnostics exceed resource limit")
            yield line


class NativeFrameReader:
    """Bounded stream; accept results only after normal exhaustion and context exit.

    Frames own immutable payloads. The first frame at/after request_end_ms is
    lookahead, not part of the half-open request. termination is boundary,
    eof or lookahead_cap only after all output was checked. Abandoning the
    iterator leaves termination unset and kills/reaps the decoder on exit.
    """

    def __init__(
        self, media, stream, start, end, cancel, pause, threads, ffmpeg_path, accel=None, audit=None, reduce=None
    ):
        if not (0 <= start < end) or threads < 1:
            raise DecodeError("Invalid native frame window")
        self.media, self.stream = media, stream
        self.request_start_ms, self.request_end_ms = start, end
        self.cancel, self.pause, self.threads = cancel, pause, threads
        self.ffmpeg_path = ffmpeg_path if ffmpeg_path is not None else ffmpeg_binary()
        self.termination = None
        self.observed_end = None
        self.proc = None
        self.worker = None
        self.stop = threading.Event()
        self.events = queue.Queue()  # never blocks the metadata thread: see _NATIVE_METADATA_BACKLOG
        self.paused = False
        self.pre_count = 0
        self.pre_in_cap_count = 0
        self.post_count = 0
        self.worker_error = None
        self.reached = False
        self.previous = None
        self.color = None
        self.seen_pts = set()
        # The GPU decode to try (acceleration.Accelerator) and whether this stream actually uses it: a codec,
        # profile or size the hardware is not verified for decodes on the CPU exactly as before.
        self.accel = accel
        self.accelerated = False
        self.showinfo = {"0": "0", "2": "2"}  # FFmpeg's showinfo instance numbers -> the reader's pre/post labels
        self.audit = audit  # _native_audit's answer when a wrapper already ran it: its repeats must not run it again
        self._owns_audit = audit is None  # whoever ran the audit closes it
        # With a CUDA GPU decode the GPU can also take each frame to the canonical grid before it is downloaded
        # (``reduction``): True reduces the whole frame, a ``canonical.Region`` that one region, and only a stream and
        # region the reduction suits is. ``plan`` is set when this reader does; ``wire`` is what FFmpeg then reports.
        self.reduce = reduce
        self.plan = None
        self.wire = None  # the pixel format and size showinfo must report for every frame
        self.wire_planes = 3  # and how many planes it checksums

    def __enter__(self):
        try:
            return self._start()
        except BaseException:
            if self._owns_audit:
                _close_audit(self.audit)
            raise

    def _start(self):
        (
            self.pix,
            self.width,
            self.height,
            self.sample,
            self.cw,
            self.ch,
            self.size,
            self.chroma,
            self.sar,
            self.interpretation_flags,
            self.audit_pts,
            self.time_base,
            codec,
            profile,
            attached,
        ) = self.audit = self.audit or _native_audit(
            self.media,
            self.stream,
            self.request_start_ms,
            self.request_end_ms,
            self.cancel,
            self.pause,
            self.threads,
            self.ffmpeg_path,
        )
        check_current(self.media)
        cap = (self.request_end_ms + 2000) / 1000
        self.codec, self.profile = codec, profile
        self.diagnostics = DiagnosticFilter(self.stream, attached)
        graph = f"showinfo,trim=end={cap:.3f},showinfo"
        hardware = []
        self.wire = (self.pix, self.width, self.height)
        if self.accel is not None and acceleration.eligible(
            self.accel, self.ffmpeg_path, codec, profile, self.pix, self.width, self.height
        ):
            self.accelerated = True
            hardware = list(self.accel.args)
            plan = None
            if self.reduce:
                region = None if self.reduce is True else self.reduce
                plan = acceleration.reduction_plan(
                    self.accel, self.ffmpeg_path, codec, profile, self.pix, self.width, self.height, self.sar, region
                )
            if plan is None:
                # Same command, GPU decoder: FFmpeg downloads each surface and the native-format conversion runs
                # ahead of both showinfo taps (they number 1 and 3 then), so every GPU frame meets the CPU frame's
                # checks.
                graph = f"format={self.pix},{graph}"
                self.showinfo = {"1": "0", "3": "2"}
            else:
                # The surface never leaves the GPU until it is the canonical grid's cells: the taps follow the plan's
                # filters (numbered from 0), and what is checked and read is the reduced frame, two planes of it.
                self.plan = plan
                hardware += ["-hwaccel_output_format", "cuda"]
                count = len(plan.filters)
                graph = ",".join(plan.filters) + f",{graph}"
                self.showinfo = {str(count): "0", str(count + 2): "2"}
                self.wire = (plan.pix, plan.region.columns, plan.region.rows)
                self.wire_planes = 2
                self.size = plan.size
        command = [
            self.ffmpeg_path,
            "-nostdin",
            "-nostats",
            "-hide_banner",
            "-loglevel",
            "level+info",
            "-xerror",
            "-err_detect",
            "explode",
            "-threads",
            str(self.threads),
            "-copyts",
            "-start_at_zero",
            "-noautorotate",
            *hardware,
            "-ss",
            f"{self.request_start_ms / 1000:.3f}",
            "-i",
            self.media.canonical_path,
            "-map",
            f"0:{self.stream}",
            "-an",
            "-sn",
            "-dn",
            "-vf",
            graph,
            "-fps_mode",
            "passthrough",
            "-enc_time_base",
            f"{self.time_base.numerator}:{self.time_base.denominator}",
            "-pix_fmt",
            self.wire[0],
            # The output side too: the "-threads" above limits only the decoder. A bare output defaults to one
            # rawvideo encoder thread per CPU of the host, which made one decode 37 threads (55 on the GPU, 16 CPUs)
            # and a container capped at 128 processes could not start the threads of decodes running together.
            "-threads",
            "1",
            "-f",
            "rawvideo",
            "-",
        ]
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        _widen(self.proc.stdout)
        self.worker = threading.Thread(target=self._metadata, name="reprise-frame-metadata", daemon=True)
        try:
            self.worker.start()
        except BaseException:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait()
            self.proc.stdout.close()
            self.proc.stderr.close()
            raise
        return self

    def _metadata(self):
        bases = {}
        pending = {}
        side_data = {"0": False, "2": False}
        try:
            for raw in _bounded_log_lines(self.proc.stderr, uncounted=_SIDE_DATA_LINE.match):
                if self.stop.is_set():
                    return
                line = raw.decode("utf-8", "replace")
                if self.diagnostics.fatal(line):
                    raise DecodeError(f"Native decoder reported a diagnostic: {diagnostic_text(line)}")
                source = re.match(r"^\[Parsed_showinfo_(\d+)\s+@[^]]+\]\s+\[info\]\s?(.*)$", line)
                if not source or source.group(1) not in self.showinfo:
                    if line.startswith("[Parsed_showinfo_"):
                        raise DecodeError("Malformed native showinfo record")
                    continue
                number, text = self.showinfo[source.group(1)], source.group(2)
                text = text.strip()
                if text.startswith("config in time_base:"):
                    match = re.fullmatch(r"config in time_base:\s*(\d+/\d+),\s*frame_rate:\s*\d+/\d+", text)
                    if not match or number in bases:
                        raise DecodeError("Invalid native video filter time base")
                    bases[number] = Fraction(match.group(1))
                    if bases[number] <= 0:
                        raise DecodeError("Invalid native video filter time base")
                elif text.startswith("config out time_base:"):
                    if not re.fullmatch(r"config out time_base:\s*\d+/\d+,\s*frame_rate:\s*\d+/\d+", text):
                        raise DecodeError("Invalid native video output time base")
                elif text.startswith("n:"):
                    match = re.match(
                        r"n:\s*(\d+)\s+pts:\s*(-?\d+).*?\bfmt:(\S+).*?\bsar:(\S+).*?\bs:(\d+)x(\d+)\s+i:(\S+).*?plane_checksum:\[([^]]+)\]",
                        text,
                    )
                    if not match or number in pending or number not in bases:
                        raise DecodeError("Malformed native frame metadata")
                    ordinal, pts, pix, sar, width, height, interlace, checks = match.groups()
                    if Fraction(sar) != self.sar or interlace != "P":
                        raise DecodeError("Dynamic or interlaced native video")
                    expected = self.pre_count if number == "0" else self.post_count
                    if int(ordinal) != expected or expected >= 100000:
                        raise DecodeError("Missing or excessive native frame metadata")
                    if number == "0":
                        self.pre_count += 1
                        if Fraction(int(pts)) * bases[number] * 1000 < self.request_end_ms + 2000:
                            self.pre_in_cap_count += 1
                    else:
                        if bases.get("0") != bases["2"]:
                            raise DecodeError("Native filter time bases differ")
                        self.post_count += 1
                    pending[number] = (
                        Fraction(int(pts)) * bases[number] * 1000,
                        pix,
                        int(width),
                        int(height),
                        checks.split(),
                    )
                    side_data[number] = False
                elif text.startswith("color_range:"):
                    match = re.fullmatch(
                        r"color_range:(\S+) color_space:(\S+) color_primaries:(\S+) color_trc:(\S+)", text
                    )
                    if number not in pending or not match:
                        raise DecodeError("Missing native frame color metadata")
                    if number == "2":
                        if self.events.qsize() >= _NATIVE_METADATA_BACKLOG:
                            raise DecodeError("Native frame metadata ran too far ahead of its payload")
                        self.events.put((pending[number], match.groups()))
                    del pending[number]
                    side_data[number] = False
                elif number in pending and text.startswith("side data - "):
                    side_data[number] = True
                elif number in pending and side_data[number]:
                    continue  # the lines a side data record continues on; the audit decides which records are allowed
                else:
                    raise DecodeError("Unrecognized native showinfo record")
            if pending:
                raise DecodeError("Incomplete native frame metadata")
        except Exception as exc:
            self.worker_error = exc
        finally:
            self.events.put(None)

    def _metadata_error(self):
        return DecodeError(f"Native frame metadata failed: {self.worker_error}")

    def _signal(self, sig):
        try:
            os.killpg(self.proc.pid, sig)
        except ProcessLookupError:
            pass

    def _control(self):
        if self.cancel():
            raise Cancelled("Analysis cancelled")
        wanted = bool(self.pause())
        was_paused = wanted
        if self.proc.poll() is None and wanted != self.paused:
            self._signal(signal.SIGSTOP if wanted else signal.SIGCONT)
            self.paused = wanted
        while wanted:
            time.sleep(0.05)
            if self.cancel():
                raise Cancelled("Analysis cancelled")
            wanted = bool(self.pause())
        if self.paused and self.proc.poll() is None:
            self._signal(signal.SIGCONT)
            self.paused = False
        return was_paused

    def _read_frame(self):
        # One buffer for the whole frame: growing one chunk by chunk left a hole in memory behind every frame.
        payload = bytearray(self.size)
        view = memoryview(payload)
        got = 0
        fd = self.proc.stdout.fileno()
        last_progress = time.monotonic()
        while got < self.size:
            if self._control():
                last_progress = time.monotonic()
            if self.worker_error:
                check_current(self.media)
                raise self._metadata_error() from self.worker_error
            if not select.select([fd], [], [], 0.05)[0]:
                if time.monotonic() - last_progress > _NATIVE_PROTOCOL_TIMEOUT:
                    raise DecodeError("Native frame payload stalled")
                continue
            count = os.readv(fd, [view[got : got + min(1024 * 1024, self.size - got)]])
            if not count:
                raise DecodeError("Truncated native frame payload")
            got += count
            last_progress = time.monotonic()
        return bytes(payload)

    def _wait_for_exit(self):
        deadline = time.monotonic() + _NATIVE_PROTOCOL_TIMEOUT
        fd = self.proc.stdout.fileno()
        eof = False
        while True:
            if self._control():
                deadline = time.monotonic() + _NATIVE_PROTOCOL_TIMEOUT
            if not eof and select.select([fd], [], [], 0.05)[0]:
                if os.read(fd, 1):
                    raise DecodeError("Native decoder returned extra data")
                eof = True
            if eof and self.proc.poll() is not None:
                if self.proc.returncode:
                    raise DecodeError("Native decoder failed")
                return
            if time.monotonic() > deadline:
                raise DecodeError("Native decoder did not terminate")
            if eof:
                time.sleep(0.05)

    def __iter__(self):
        return self

    def __next__(self):
        if self.termination is not None:
            raise StopIteration
        stalled_since = None

        while True:
            if self._control():
                stalled_since = None
            try:
                event = self.events.get(timeout=0.05)
            except queue.Empty:
                if self.worker_error:
                    check_current(self.media)
                    raise self._metadata_error() from self.worker_error
                if stalled_since is None:
                    stalled_since = time.monotonic()
                elif time.monotonic() - stalled_since > _NATIVE_PROTOCOL_TIMEOUT:
                    raise DecodeError("Native frame metadata stalled") from None
                continue
            if event is None:
                if self.worker_error:
                    check_current(self.media)
                    raise self._metadata_error() from self.worker_error
                self._wait_for_exit()
                if self.pre_in_cap_count != self.post_count:
                    raise DecodeError("Native frame count mismatch")
                expected = {pts for pts in self.audit_pts if self.request_start_ms <= pts < self.request_end_ms + 2000}
                if self.seen_pts != expected:
                    raise DecodeError("Native frame timeline does not match chroma audit")
                check_current(self.media)
                self.termination = (
                    "boundary" if self.reached else ("lookahead_cap" if self.pre_count > self.post_count else "eof")
                )
                raise StopIteration
            (pts, pix, width, height, checks), color = event
            if (pix, width, height) != self.wire:
                raise DecodeError("Dynamic or unsupported native video format")
            if len(checks) != self.wire_planes or (self.previous is not None and pts <= self.previous):
                raise DecodeError("Missing, unaudited or non-monotonic native frame timestamp")
            if self.color is not None and color != self.color:
                raise DecodeError("Dynamic native video color metadata")
            self.color = color
            self.previous = pts
            self.seen_pts.add(pts)
            data = self._read_frame()
            if self.plan is None:
                planes, cells = self._native_planes(data, checks), None
            else:
                planes, cells = (), self._reduced_cells(data, checks, color)
            if self.reached:
                continue
            if pts >= self.request_end_ms:
                self.reached = True
                self.observed_end = pts
            return NativeFrame(
                pts,
                planes,
                self.width,
                self.height,
                self.pix,
                8 if self.sample == 1 else 10,
                *color,
                self.chroma,
                self.sar,
                self.interpretation_flags,
                cells=cells,
            )

    def _native_planes(self, data, checks):
        """The three planes of a frame decoded whole, each held to the checksum FFmpeg reported for it."""
        sizes = (
            self.width * self.height * self.sample,
            self.cw * self.ch * self.sample,
            self.cw * self.ch * self.sample,
        )
        planes = []
        offset = 0
        for size, width, height, checksum in zip(
            sizes, (self.width, self.cw, self.cw), (self.height, self.ch, self.ch), checks, strict=True
        ):
            view = memoryview(data)[offset : offset + size]
            if zlib.adler32(view, 0) != int(checksum, 16):
                raise DecodeError("Native frame payload and metadata do not match")
            planes.append(NativePlane(view, width, height, width * self.sample, self.sample))
            offset += size
        return tuple(planes)

    def _reduced_cells(self, data, checks, color):
        """The cells of a frame the GPU reduced: its bytes must be what FFmpeg's checksums say it wrote, and every sum
        one the reduction makes exactly (``reduction.frame_cells``), or the window is decoded again on the CPU."""
        luma = 2 * self.plan.region.rows * self.plan.region.columns
        view = memoryview(data)
        if (zlib.adler32(view[:luma], 0), zlib.adler32(view[luma:], 0)) != tuple(int(c, 16) for c in checks):
            raise DecodeError("Native frame payload and metadata do not match")
        try:
            return reduction.frame_cells(data, self.plan, canonical.full_range(color[0]))
        except ValueError as exc:
            raise DecodeError(f"GPU reduced frame rejected: {exc}") from exc

    def _audit_result(self):
        """Raise the audit's own error if it failed (the timestamps come from ffprobe, possibly still running)."""
        pending = self.audit[10]
        if isinstance(pending, _PendingAudit):
            pending.result()

    def __exit__(self, exc_type, exc, traceback):
        try:
            self.stop.set()
            if self.proc is not None:
                if self.proc.poll() is None:
                    if self.paused:
                        self._signal(signal.SIGCONT)
                    self._signal(signal.SIGKILL)
                self.proc.wait()
                if self.worker is not None:
                    self.worker.join()
                self.proc.stdout.close()
                self.proc.stderr.close()
            if exc_type is None:
                self._audit_result()
                if self.termination is None:
                    raise DecodeError("Native frame verification was not exhausted")
                check_current(self.media)
            return False
        finally:
            if self._owns_audit:
                _close_audit(self.audit)


def _signature(frame, plan):
    """What a repeat of a window must reproduce of a frame already delivered: its timestamp and the checksums of what
    it carries. A reduced frame carries cells; a whole frame, replayed against one that was reduced under ``plan``, is
    reduced the same way (in numpy) first."""
    if frame.cells is not None:
        return frame.pts_ms, reduction.fingerprint(frame.cells)
    if plan is not None:
        arrays = tuple(canonical.plane_array(plane) for plane in frame.planes)
        return frame.pts_ms, reduction.fingerprint(reduction.reduce_planes(arrays, plan))
    return frame.pts_ms, tuple(zlib.adler32(plane.data) for plane in frame.planes)


class _FallbackFrames:
    """The native frame reader on the first usable GPU, with the CPU as the repeat.

    A decode that fails on the GPU, at the start or half way, is repeated on the CPU, which also settles whose fault
    it was: a file the CPU cannot decode either fails with the CPU's error as without a GPU and costs the device
    nothing, and the window is not spent again on a second GPU first. Frames already handed to the consumer are never
    delivered twice: the repeat's first frames must equal them (timestamp and plane checksums) and are skipped, so the
    consumer sees one decode whichever decoder finished it. A repeat that disagrees fails the analysis, stops using
    the device involved for that codec, and leaves the CPU to decode the next window.

    When the consumer asks for reduced frames (``reduce``) the first decode is the GPU's with the reduction. If it
    fails the window is repeated by the same GPU without the reduction, and then by the CPU: the frames delivered
    reduced are matched by reducing the repeat's whole frames the same way.
    """

    def __init__(self, media, stream, start_ms, end_ms, cancel, pause, threads, ffmpeg_path, attempts, reduce=None):
        self._args = (media, stream, start_ms, end_ms, cancel, pause, threads, ffmpeg_path)
        self._attempts = [*attempts, None]  # the devices to choose from; once entered, the (device, reduce) decodes
        self._reduce = reduce
        self._step = 0
        self._reader = None
        self._delivered = []  # (reduction plan or None, (timestamp, checksums)) of every frame already handed on
        self._replay = 0  # delivered frames the current reader must still reproduce
        self._failed = []  # (device, reason, was reducing) of the GPU decodes that did not finish this window
        self._audit = None
        self._closed = False

    def __getattr__(self, name):
        # Only reached for names this wrapper lacks: the reader's own (proc, termination, observed_end, ...).
        reader = self.__dict__.get("_reader")
        if reader is None:
            raise AttributeError(name)
        return getattr(reader, name)

    def _open(self):
        device, reduce = self._attempts[self._step]
        reader = NativeFrameReader(*self._args, accel=device, audit=self._audit, reduce=reduce)
        reader.__enter__()  # a failure here is the file's (spawn) and would be the CPU's too
        self._reader = reader

    def __enter__(self):
        # The audit decodes the whole window in ffprobe once; the repeat reuses it. It also names the stream's codec,
        # so only a device verified for that codec is tried, the best one first.
        audit = self._audit = _native_audit(*self._args)
        try:
            pix, width, height, sar, codec, profile = audit[0], audit[1], audit[2], audit[8], audit[12], audit[13]
            ffmpeg = self._args[7]
            usable = [
                a
                for a in self._attempts
                if a is not None and acceleration.eligible(a, ffmpeg, codec, profile, pix, width, height)
            ]
            device = usable[0] if usable else None
            region = None if self._reduce is True else self._reduce
            reducing = (
                bool(self._reduce)
                and device is not None
                and acceleration.reduction_plan(device, ffmpeg, codec, profile, pix, width, height, sar, region)
            )
            self._attempts = [
                *([(device, self._reduce)] if reducing else []),
                *([(device, None)] if device is not None else []),
                (None, None),
            ]
            self._open()
        except BaseException:
            _close_audit(audit)
            raise
        return self

    def __iter__(self):
        return self

    def _disagree(self, why):
        reader = self._reader
        ffmpeg = self._args[7]
        family = acceleration.family_of(reader.codec, reader.profile, reader.pix, reader.width, reader.height)
        reducing = (
            reader.plan is not None
            or any(plan is not None for plan, _ in self._delivered)
            or any(was for _, _, was in self._failed)
        )
        for accel in [a for a, _, _ in self._failed] + ([reader.accel] if reader.accelerated else []):
            if reducing:
                acceleration.withdraw_reduced(accel, ffmpeg, family, why)
            # The CPU is the reference: its repeat of reduced frames implicates only the reduction.
            if not reducing or reader.accelerated:
                acceleration.withdraw(accel, ffmpeg, family, why)
        raise DecodeError("GPU and CPU decodes of the same window disagree: " + why)

    def _retry(self, exc):
        # A decode that ended on the audit's own failure is not the GPU's: repeating it would only reach the same end.
        _raise_failed_audit(self._audit)
        failed = self._attempts[self._step][0]
        reader, self._reader = self._reader, None
        self._failed.append((failed, str(exc), reader.plan is not None))
        reader.__exit__(type(exc), exc, exc.__traceback__)  # kills and reaps the failed decoder
        self._step += 1  # the reducing GPU decode is followed by the plain one, the plain one by the CPU
        logger.warning(
            "Reprise {} on {} failed ({}); repeating the window {}",
            "GPU reduction" if reader.plan is not None else "decode",
            failed.label,
            str(exc)[:200],
            "without the reduction" if self._attempts[self._step][0] is not None else "on the CPU",
        )
        self._replay = len(self._delivered)
        self._open()

    def __next__(self):
        while True:
            try:
                frame = next(self._reader)
            except StopIteration:
                if self._replay:
                    self._disagree("the repeat ended before reproducing the frames already delivered")
                raise
            except Cancelled:
                raise
            except DecodeError as exc:
                if not self._reader.accelerated:
                    raise
                self._retry(exc)
                continue
            if self._replay:
                plan, expected = self._delivered[len(self._delivered) - self._replay]
                if _signature(frame, plan) != expected:
                    self._disagree("a repeated frame differs from the one already delivered")
                self._replay -= 1
                continue
            plan = self._reader.plan if frame.cells is not None else None
            self._delivered.append((plan, _signature(frame, plan)))
            return frame

    def __exit__(self, exc_type, exc, traceback):
        try:
            reader = self._reader
            if reader is None or self._closed:
                return False
            self._closed = True
            result = reader.__exit__(exc_type, exc, traceback)
            if exc_type is None:
                # Finished and exhausted. Whoever completed it, the devices that failed first are at fault, not the file.
                family = acceleration.family_of(reader.codec, reader.profile, reader.pix, reader.width, reader.height)
                if reader.accelerated:
                    acceleration.record_gpu(reader.accel, family, reduced=reader.plan is not None)
                else:
                    acceleration.record_cpu()
                for accel, reason, reducing in self._failed:
                    if reducing:
                        acceleration.record_reduction_failure(accel, self._args[7], family, reason)
                    else:
                        acceleration.record_fallback(accel, reason)
            return result
        finally:
            _close_audit(self._audit)


def native_frames(
    media, stream, start_ms, end_ms, cancel_check, pause_check, threads, *, ffmpeg_path=None, reduce=None
):
    """The window's frames as an iterator. ``reduce`` (True: whole frames; or one ``canonical.Region``) lets a CUDA GPU
    decode deliver them already reduced to the canonical grid (``NativeFrame.cells``, no planes); any frame it cannot
    reduce, and every CPU decode, comes whole, and ``canonical.picture`` reads either."""
    selected = ffmpeg_path if ffmpeg_path is not None else ffmpeg_binary()
    attempts = acceleration.order(acceleration.plan(selected))
    if not attempts:
        acceleration.record_cpu()
        return NativeFrameReader(media, stream, start_ms, end_ms, cancel_check, pause_check, threads, selected)
    return _FallbackFrames(
        media, stream, start_ms, end_ms, cancel_check, pause_check, threads, selected, attempts, reduce
    )


@dataclass(frozen=True)
class NativeAudio:
    # Immutable, interleaved native channels as normalized float64 samples.
    data: object
    sample_rate: int
    channel_layout: str
    channel_ids: tuple[str, ...]
    support_start_ms: Fraction
    support_end_ms: Fraction
    declarations: tuple[str, ...]


_AUDIO_LAYOUTS = {
    "mono": ("FC",),
    "stereo": ("FL", "FR"),
    "2.1": ("FL", "FR", "LFE"),
    "3.0": ("FL", "FR", "FC"),
    "3.1": ("FL", "FR", "FC", "LFE"),
    "4.0": ("FL", "FR", "FC", "BC"),
    "4.1": ("FL", "FR", "FC", "LFE", "BC"),
    "quad": ("FL", "FR", "BL", "BR"),
    "5.0": ("FL", "FR", "FC", "BL", "BR"),
    "5.0(side)": ("FL", "FR", "FC", "SL", "SR"),
    "5.1": ("FL", "FR", "FC", "LFE", "BL", "BR"),
    "5.1(side)": ("FL", "FR", "FC", "LFE", "SL", "SR"),
    "6.0": ("FL", "FR", "FC", "BC", "SL", "SR"),
    "6.1": ("FL", "FR", "FC", "LFE", "BC", "SL", "SR"),
    "7.0": ("FL", "FR", "FC", "BL", "BR", "SL", "SR"),
    "7.1": ("FL", "FR", "FC", "LFE", "BL", "BR", "SL", "SR"),
}
# A track that declares no layout (PCM in Matroska) is read as FFmpeg reads it: the standard layout of its channels.
_UNDECLARED_LAYOUTS = {1: "mono", 2: "stereo"}
# How far a frame's container timestamp may sit from where the count of decoded samples puts it. Matroska stores one
# timestamp per block and the demuxer estimates those of the other frames laced into it: measured over 127 library
# files the estimates stray up to 5.7 ms (Vorbis; DTS, AAC and FLAC about 2 ms) and never accumulate. Timestamps can
# attest continuity only to this precision; a shorter gap moves the sound after it off the reference's, where the
# sample comparison stops matching.
_AUDIO_TIMESTAMP_SLACK = Fraction(PROFILE_SPEC["audio"]["timestamp_slack_ms"], 1000)


class _AudioLines:
    """Drain a child protocol through a bounded queue; output remains file-bounded."""

    def __init__(self, command, *, decoder, output=None):
        self.stop = threading.Event()
        self.events = queue.Queue(maxsize=16)
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output if decoder else subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            bufsize=0,
        )
        if output == subprocess.PIPE:
            _widen(self.proc.stdout)
        self.paused = False
        self.error = None
        self.threads = []
        protocol = self.proc.stderr if decoder else self.proc.stdout

        def produce():
            try:
                for line in _bounded_log_lines(protocol, None):
                    if not self._put(line):
                        return
                self._put(None)
            except Exception as exc:
                self._put(exc)

        def reject_probe_errors():
            try:
                for raw in _bounded_log_lines(self.proc.stderr):
                    error = DecodeError(
                        f"Native audio probe reported an error: {diagnostic_text(raw.decode('utf-8', 'replace'))}"
                    )
                    self.error = error
                    self._put(error)
                    return
            except Exception as exc:
                self.error = exc
                self._put(exc)

        self.threads.append(threading.Thread(target=produce, daemon=True))
        if not decoder:
            self.threads.append(threading.Thread(target=reject_probe_errors, daemon=True))
        started = []
        try:
            for thread in self.threads:
                thread.start()
                started.append(thread)
        except BaseException:
            self.threads = started
            self.close()
            raise

    def _put(self, event):
        while not self.stop.is_set():
            try:
                self.events.put(event, timeout=0.05)
                return True
            except queue.Full:
                pass
        return False

    def next_line(self, processes, cancel, pause, output=None, limit=0):
        deadline = time.monotonic() + 30
        while True:
            if cancel():
                raise Cancelled("Analysis cancelled")
            want_pause = bool(pause())
            if want_pause:
                deadline = time.monotonic() + 30
            elif time.monotonic() > deadline:
                raise DecodeError("Native audio metadata stalled")
            for process in processes:
                if process.proc.poll() is None and want_pause != process.paused:
                    try:
                        os.killpg(process.proc.pid, signal.SIGSTOP if want_pause else signal.SIGCONT)
                    except ProcessLookupError:
                        pass
                    process.paused = want_pause
            if want_pause:
                time.sleep(0.05)
                continue
            if output is not None and os.fstat(output.fileno()).st_size > limit:
                raise DecodeError("Decode output exceeded resource limit")
            try:
                event = self.events.get(timeout=0.05)
            except queue.Empty:
                continue
            if isinstance(event, Exception):
                raise DecodeError("Native audio streaming protocol failed") from event
            return event

    def finish(self, processes, cancel, pause, output=None, limit=0):
        deadline = time.monotonic() + 30
        while True:
            if cancel():
                raise Cancelled("Analysis cancelled")
            want_pause = bool(pause())
            if not want_pause and self.proc.poll() is not None:
                break
            if want_pause:
                deadline = time.monotonic() + 30
            elif time.monotonic() > deadline:
                raise DecodeError("Native audio subprocess did not terminate")
            for process in processes:
                if process.proc.poll() is None and want_pause != process.paused:
                    try:
                        os.killpg(process.proc.pid, signal.SIGSTOP if want_pause else signal.SIGCONT)
                    except ProcessLookupError:
                        pass
                    process.paused = want_pause
            if output is not None and os.fstat(output.fileno()).st_size > limit:
                raise DecodeError("Decode output exceeded resource limit")
            time.sleep(0.05)
        for thread in self.threads:
            while thread.is_alive():
                if cancel():
                    raise Cancelled("Analysis cancelled")
                if time.monotonic() > deadline:
                    raise DecodeError("Native audio diagnostics did not terminate")
                thread.join(timeout=0.05)
        if cancel():
            raise Cancelled("Analysis cancelled")
        if self.error is not None or self.proc.returncode:
            raise DecodeError("Native audio subprocess failed") from self.error

    def close(self):
        self.stop.set()
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        self.proc.wait()
        for thread in self.threads:
            thread.join(timeout=1)
        if self.proc.stdout is not None:
            self.proc.stdout.close()
        self.proc.stderr.close()


@dataclass(frozen=True)
class NativeAudioChunk:
    """Provisional native PCM; accept only after the reader context succeeds."""

    data: object
    sample_rate: int
    channel_layout: str
    channel_ids: tuple[str, ...]
    support_start_ms: Fraction
    support_end_ms: Fraction


class NativeAudioChunkReader:
    """One-pass bounded PCM stream; successful full context exit commits evidence.

    A window must be covered entirely, unless ``to_end`` says it may reach past the stream's own ends: then it is
    cut to them (``support_start_ms`` of the first chunk and ``support_end_ms`` of the last are where the sound
    really starts and ends) once the decode and the audit agree on that end sample for sample. A window that starts
    at or after the end is never covered."""

    def __init__(
        self, media, stream_index, start_ms, end_ms, cancel, pause, threads, chunk_samples, ffmpeg_path, to_end=False
    ):
        if not isinstance(chunk_samples, int) or chunk_samples <= 0 or chunk_samples > MAX_OUTPUT // 8:
            raise DecodeError("Invalid native audio chunk size")
        self.args = (media, stream_index, start_ms, end_ms, cancel, pause, threads)
        self.ffmpeg_path = ffmpeg_path if ffmpeg_path is not None else ffmpeg_binary()
        self.cancel, self.pause = cancel, pause
        self.to_end = to_end
        self.chunk_samples = chunk_samples
        self.events = queue.Queue(maxsize=2)
        self.stop = threading.Event()
        self.output_abort = threading.Event()
        self.process_lock = threading.Lock()
        self.processes = []
        self.worker = None
        self.output_worker = None
        self.output_error = None
        self.output_count = 0
        self._declarations = None
        self.declarations = None
        self.exhausted = False
        self.exited = False
        self.timing = None  # once verified: (first sample's time (s), rate, first sample, end sample, cut at end)

    def _put(self, value):
        while not self.stop.is_set() and (value[0] != "chunk" or not self.output_abort.is_set()):
            try:
                self.events.put(value, timeout=0.05)
                return
            except queue.Full:
                pass

    def _register(self, process):
        with self.process_lock:
            self.processes.append(process)
            if self.stop.is_set():
                try:
                    os.killpg(process.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

    def __enter__(self):
        if self.worker is not None:
            raise DecodeError("Native audio stream cannot be reused")

        def work():
            try:
                result = _native_audio_stream(*self.args, self, self.ffmpeg_path)
                self._put(("done", result))
            except BaseException as exc:
                if self.output_error is not None and str(exc) in {
                    "Native audio subprocess failed",
                    "Native audio output failed",
                }:
                    exc = self.output_error
                self._put(("error", exc))

        self.worker = threading.Thread(target=work, name="reprise-audio-stream", daemon=True)
        self.worker.start()
        return self

    def __iter__(self):
        return self

    def __next__(self):
        if self.exhausted:
            raise StopIteration
        if self.worker is None or self.exited:
            raise DecodeError("Native audio stream is not active")
        while True:
            if self.cancel():
                raise Cancelled("Analysis cancelled")
            if self.pause():
                time.sleep(0.05)
                continue
            try:
                kind, value = self.events.get(timeout=0.05)
                break
            except queue.Empty:
                if not self.worker.is_alive():
                    raise DecodeError("Native audio stream ended without final verification") from None
        if kind == "error":
            raise value
        if kind == "done":
            self._declarations = value
            self.exhausted = True
            raise StopIteration
        return value

    def _start_output(self, decoder, expected, rate, layout, ids, start):
        import numpy as np

        channels = len(ids)
        chunk_bytes = self.chunk_samples * channels * 8
        if chunk_bytes > MAX_OUTPUT:
            raise DecodeError("Native audio chunk exceeds resource limit")

        def drain():
            try:
                buffer = bytearray()
                total = 0
                while True:
                    part = os.read(decoder.proc.stdout.fileno(), min(_PIPE_BYTES, expected - total + 1))
                    if not part:
                        break
                    total += len(part)
                    if total > expected:
                        raise DecodeError("Decode output exceeded resource limit")
                    buffer.extend(part)
                    while len(buffer) >= chunk_bytes:
                        payload = bytes(buffer[:chunk_bytes])
                        del buffer[:chunk_bytes]
                        samples = np.frombuffer(payload, dtype="<f8").reshape(-1, channels)
                        if not np.isfinite(samples).all():
                            raise DecodeError("Native audio contains nonfinite samples")
                        first = self.output_count
                        self.output_count += len(samples)
                        self._put(
                            (
                                "chunk",
                                NativeAudioChunk(
                                    samples,
                                    rate,
                                    layout,
                                    ids,
                                    (start + Fraction(first, rate)) * 1000,
                                    (start + Fraction(self.output_count, rate)) * 1000,
                                ),
                            )
                        )
                        if self.stop.is_set():
                            return
                # With ``to_end`` the output may stop short of the window: how short is settled, against the audit,
                # once the decode is over (_finish_output), never here.
                if (total != expected and not self.to_end) or len(buffer) % (channels * 8):
                    raise DecodeError("Native audio output does not cover the window")
                if buffer:
                    samples = np.frombuffer(bytes(buffer), dtype="<f8").reshape(-1, channels)
                    if not np.isfinite(samples).all():
                        raise DecodeError("Native audio contains nonfinite samples")
                    first = self.output_count
                    self.output_count += len(samples)
                    self._put(
                        (
                            "chunk",
                            NativeAudioChunk(
                                samples,
                                rate,
                                layout,
                                ids,
                                (start + Fraction(first, rate)) * 1000,
                                (start + Fraction(self.output_count, rate)) * 1000,
                            ),
                        )
                    )
            except BaseException as exc:
                self.output_error = exc
                try:
                    os.killpg(decoder.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass

        self.output_worker = threading.Thread(target=drain, name="reprise-audio-output", daemon=True)
        self.output_worker.start()

    def _finish_output(self, expected, channels):
        deadline = time.monotonic() + 30
        while self.output_worker.is_alive():
            if self.stop.is_set() or self.cancel():
                raise Cancelled("Analysis cancelled")
            if self.pause() or self.events.full():
                deadline = time.monotonic() + 30
            elif time.monotonic() > deadline:
                raise DecodeError("Native audio output did not terminate")
            self.output_worker.join(timeout=0.05)
        if self.output_error is not None:
            raise DecodeError("Native audio output failed") from self.output_error
        if self.output_count * channels * 8 != expected:
            raise DecodeError("Incomplete native audio window")

    def __exit__(self, exc_type, exc, tb):
        self.exited = True
        if exc_type is not None or not self.exhausted:
            self.stop.set()
            self.output_abort.set()
            with self.process_lock:
                for process in self.processes:
                    if process.proc.poll() is not None:
                        continue
                    try:
                        os.killpg(process.proc.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
        if self.worker is not None:
            self.worker.join()
        if exc_type is not None:
            return False
        if not self.exhausted or self.worker is None or self.worker.is_alive() or self._declarations is None:
            raise DecodeError("Native audio stream not exhausted or verified")
        while self.pause():
            if self.cancel():
                raise Cancelled("Analysis cancelled")
            time.sleep(0.05)
        if self.cancel():
            raise Cancelled("Analysis cancelled")
        check_current(self.args[0])
        if self.cancel():
            raise Cancelled("Analysis cancelled")
        self.declarations = self._declarations
        return False


def native_audio_chunks(
    media,
    stream_index,
    start_ms,
    end_ms,
    cancel_check,
    pause_check,
    threads,
    *,
    chunk_samples=480000,
    ffmpeg_path=None,
    to_end=False,
    around=None,
):
    """A window's native chunks (see NativeAudioChunkReader). ``around`` names the stretch (ms) of the track a
    ``to_end`` read lies in, which the running analyses decode once for every read inside it (see AUDIO_REGION_BYTES).
    """
    reader = NativeAudioChunkReader(
        media, stream_index, start_ms, end_ms, cancel_check, pause_check, threads, chunk_samples, ffmpeg_path, to_end
    )
    return _StoredAudioChunks(reader, around) if around is not None and to_end else reader


def native_audio_pcm(
    media,
    stream_index,
    start_ms,
    end_ms,
    cancel_check,
    pause_check,
    threads,
    *,
    ffmpeg_path=None,
    to_end=False,
    around=None,
):
    """Collect a bounded native window after complete stream verification. With ``to_end`` a window that reaches
    past the sound's own start or end is cut there (see NativeAudioChunkReader); the support says where. ``around``:
    see ``native_audio_chunks``."""
    import numpy as np

    chunks = []
    with native_audio_chunks(
        media,
        stream_index,
        start_ms,
        end_ms,
        cancel_check,
        pause_check,
        threads,
        ffmpeg_path=ffmpeg_path,
        to_end=to_end,
        around=around,
    ) as reader:
        size = 0
        for chunk in reader:
            size += chunk.data.nbytes
            if size > MAX_OUTPUT:
                raise DecodeError("Native audio window exceeds resource limit")
            chunks.append(chunk)
    if not chunks:
        raise DecodeError("Incomplete native audio window")
    data = chunks[0].data if len(chunks) == 1 else np.concatenate([chunk.data for chunk in chunks])
    data.setflags(write=False)
    return NativeAudio(
        data,
        chunks[0].sample_rate,
        chunks[0].channel_layout,
        chunks[0].channel_ids,
        chunks[0].support_start_ms,
        chunks[-1].support_end_ms,
        reader.declarations,
    )


# A native audio read decodes its track from the file's start: only that counts its samples exactly and gives the
# decoder the state it has there (an AC-3 decoder's dither, for one, runs on from frame to frame), so a read late in an
# episode decodes all the sound before it once more. An analysis reads the same few stretches of a track many times
# (every proposal of every reference reads the target's window again, and the reference's around its match), so while
# analyses run (``audio_regions``) a ``to_end`` read that names the stretch it lies in (``around``) has that whole
# stretch decoded once, by the very same decode, into an unlinked temporary file, and takes its samples from there:
# the same samples, cut at the same boundaries, with the same supports. A read that no stored stretch holds, or whose
# stretch could not be decoded, decodes itself as before. The stretches go when the last running analysis ends.
AUDIO_REGION_BYTES = 3 * 1024**3  # the disk the stretches kept for the running analyses may take
_AUDIO_REGION_CHUNK = 480000  # samples per chunk while a stretch is decoded


class _AudioRegion:
    """A stretch of one track decoded from the file's start, in an unlinked temporary file: every channel's samples
    from sample ``lo`` of the track's own count up to ``hi`` (where the sound ends, when ``ends``), as float32 when
    that holds every one of them exactly (the decoders of lossy formats give float32), else as float64."""

    def __init__(self, key, file, dtype, timing, ids, layout, declarations):
        self.key, self.file, self.dtype = key, file, dtype
        self.first, self.rate, self.lo, self.hi, self.ends = timing
        self.ids, self.layout, self.declarations = ids, layout, declarations
        self.size = (self.hi - self.lo) * len(ids) * dtype.itemsize
        self.users = 0
        self.dropped = False

    def window(self, start_ms, end_ms):
        """The samples ``[first, last)`` a ``to_end`` read of the window delivers, from its own decode, or None when
        this stretch does not hold them all or the read fails (its own decode then says why)."""
        start_ms, end_ms = Fraction(start_ms), Fraction(end_ms)
        if not 0 <= start_ms < end_ms:
            return None
        first_sample, last_sample = _audio_window(start_ms, end_ms, self.first, self.rate, True)
        if first_sample < self.lo or last_sample <= first_sample:
            return None
        if last_sample <= self.hi:
            return first_sample, last_sample
        # A read past where the sound ends is cut there, as this stretch was.
        return (first_sample, self.hi) if self.ends and first_sample < self.hi else None

    def samples(self, first_sample, last_sample):
        """Samples ``[first_sample, last_sample)`` as their own decode delivers them: float64, read-only."""
        import numpy as np

        channels = len(self.ids)
        size = (last_sample - first_sample) * channels * self.dtype.itemsize
        at = (first_sample - self.lo) * channels * self.dtype.itemsize
        parts = []
        while size:
            part = os.pread(self.file.fileno(), size, at)
            if not part:
                raise DecodeError("Stored native audio is incomplete")
            parts.append(part)
            size, at = size - len(part), at + len(part)
        data = np.frombuffer(b"".join(parts), dtype=self.dtype).reshape(-1, channels)
        if self.dtype.itemsize != 8:
            data = data.astype("<f8")
            data.setflags(write=False)
        return data


class _AudioRegions:
    """The stretches kept for the running analyses (see AUDIO_REGION_BYTES), the least recently used first."""

    def __init__(self):
        self.lock = threading.Lock()
        self.analyses = 0
        self.kept = []
        self.size = 0
        self.decoding = {}  # a stretch being decoded: the event set once that is over
        self.settled = set()  # the stretches whose decode is over, kept or not

    def _drop(self, region):
        region.dropped = True
        if not region.users:
            region.file.close()

    def release(self, region):
        with self.lock:
            region.users -= 1
            if region.dropped and not region.users:
                region.file.close()

    def acquire(self, key, start_ms, end_ms, around, decode, cancel):
        """A kept stretch that holds the read, with the read's samples in it (in use until ``release``), after
        decoding ``around`` when none does; None when the read must decode itself."""
        flight = (key, around)
        while True:
            with self.lock:
                if not self.analyses:
                    return None
                for region in reversed(self.kept):
                    window = region.window(start_ms, end_ms) if region.key == key else None
                    if window is not None:
                        self.kept.remove(region)
                        self.kept.append(region)
                        region.users += 1
                        return region, window
                if flight in self.settled:
                    return None
                event = self.decoding.get(flight)
                owner = event is None
                if owner:
                    event = self.decoding[flight] = threading.Event()
            if not owner:
                # Another read is decoding this very stretch: wait for it, then look again.
                while not event.wait(0.05):
                    if cancel():
                        raise Cancelled("Analysis cancelled")
                continue
            region, settled = None, True
            try:
                region = decode()
            except Cancelled:
                settled = False  # a read that is not cancelled decodes it again
                raise
            except (DecodeError, OSError):
                pass  # each read decodes itself: what failed here fails it the same way, or not at all
            finally:
                with self.lock:
                    del self.decoding[flight]
                    if settled:
                        self.settled.add(flight)
                    if region is not None and not self.analyses:
                        self._drop(region)
                    elif region is not None:
                        self.kept.append(region)
                        self.size += region.size
                        while self.size > AUDIO_REGION_BYTES and len(self.kept) > 1:
                            evicted = self.kept.pop(0)
                            self.size -= evicted.size
                            self._drop(evicted)
                event.set()


_audio_regions = _AudioRegions()


@contextlib.contextmanager
def audio_regions():
    """Keep the stretches of sound the reads name (``around``) for as long as an analysis runs: the last one to end
    drops them all."""
    with _audio_regions.lock:
        _audio_regions.analyses += 1
    try:
        yield
    finally:
        with _audio_regions.lock:
            _audio_regions.analyses -= 1
            if not _audio_regions.analyses:
                for region in _audio_regions.kept:
                    _audio_regions._drop(region)
                _audio_regions.kept, _audio_regions.size = [], 0
                _audio_regions.settled.clear()


def _decode_region(key, media, stream_index, lo, hi, cancel, pause, threads, ffmpeg_path):
    """Decode the stretch ``[lo, hi]`` (ms) of a track for ``_AudioRegions``: the very decode a ``to_end`` read of it
    makes, with every check it makes."""
    import numpy as np

    reader = NativeAudioChunkReader(
        media, stream_index, lo, hi, cancel, pause, threads, _AUDIO_REGION_CHUNK, ffmpeg_path, True
    )
    file = tempfile.TemporaryFile()
    try:
        dtype, ids, layout = np.dtype("<f4"), None, None
        with reader:
            for chunk in reader:
                ids, layout = chunk.channel_ids, chunk.channel_layout
                if dtype.itemsize == 4:
                    narrow = chunk.data.astype("<f4")
                    if np.array_equal(narrow, chunk.data):
                        file.write(narrow)
                        continue
                    # A sample float32 cannot hold: the stretch is kept as float64, what is written so far widened.
                    file.flush()
                    file.seek(0)
                    held = np.frombuffer(file.read(), dtype="<f4").astype("<f8")
                    file.seek(0)
                    file.truncate()
                    file.write(held)
                    dtype = np.dtype("<f8")
                file.write(chunk.data)
        file.flush()
        return _AudioRegion(key, file, dtype, reader.timing, ids, layout, reader.declarations)
    except BaseException:
        file.close()
        raise


class _StoredAudioChunks:
    """A ``to_end`` read that names the stretch it lies in (see AUDIO_REGION_BYTES): served from that stretch when it
    is kept or can be, else by its own decode (``direct``). Either way it reads like that reader."""

    def __init__(self, direct, around):
        self.direct, self.around = direct, (Fraction(around[0]), Fraction(around[1]))
        self.region = None
        self.declarations = None
        self.exhausted = False

    def __enter__(self):
        media, stream_index, start_ms, end_ms, cancel, pause, threads = self.direct.args
        lo, hi = self.around
        key = (media, stream_index, threads, self.direct.ffmpeg_path)
        found = None
        if 0 <= lo < hi:
            found = _audio_regions.acquire(
                key,
                start_ms,
                end_ms,
                self.around,
                lambda: _decode_region(key, media, stream_index, lo, hi, cancel, pause, threads, key[3]),
                cancel,
            )
        if found is not None and self.direct.chunk_samples * len(found[0].ids) * 8 > MAX_OUTPUT:
            _audio_regions.release(found[0])  # its own decode refuses chunks this large
            found = None
        if found is None:
            self.direct.__enter__()
            return self
        self.region, (self.next, self.last) = found
        self.start = self.region.first + Fraction(self.next, self.region.rate)
        self.count = 0
        self.checked = False
        return self

    def __iter__(self):
        return self

    def __next__(self):
        if self.region is None:
            return next(self.direct)
        if self.exhausted:
            raise StopIteration
        while True:
            if self.direct.cancel():
                raise Cancelled("Analysis cancelled")
            if not self.direct.pause():
                break
            time.sleep(0.05)
        if not self.checked:
            check_current(self.direct.args[0])  # as its own decode does before it starts
            self.checked = True
        if self.next >= self.last:
            self.exhausted = True
            raise StopIteration
        region, end = self.region, min(self.next + self.direct.chunk_samples, self.last)
        data = region.samples(self.next, end)
        count = self.count + end - self.next
        chunk = NativeAudioChunk(
            data,
            region.rate,
            region.layout,
            region.ids,
            (self.start + Fraction(self.count, region.rate)) * 1000,
            (self.start + Fraction(count, region.rate)) * 1000,
        )
        self.next, self.count = end, count
        return chunk

    def __exit__(self, exc_type, exc, tb):
        if self.region is None:
            try:
                return self.direct.__exit__(exc_type, exc, tb)
            finally:
                self.declarations, self.exhausted = self.direct.declarations, self.direct.exhausted
        _audio_regions.release(self.region)
        if exc_type is not None:
            return False
        if not self.exhausted:
            raise DecodeError("Native audio stream not exhausted or verified")
        while self.direct.pause():
            if self.direct.cancel():
                raise Cancelled("Analysis cancelled")
            time.sleep(0.05)
        if self.direct.cancel():
            raise Cancelled("Analysis cancelled")
        check_current(self.direct.args[0])
        if self.direct.cancel():
            raise Cancelled("Analysis cancelled")
        self.declarations = self.region.declarations
        return False


def _audio_window(start_ms, end_ms, first, rate, to_end):
    """A window's samples ``[first_sample, last_sample)`` on inward sample boundaries, counted from the track's first
    sample, which is at ``first`` (s)."""
    start_fraction = (start_ms / 1000 - first) * rate
    first_sample = -(-start_fraction.numerator // start_fraction.denominator)
    if first_sample < 0 and to_end:
        # The sound starts inside the window (a track often begins a frame or two after the picture does). The
        # audit read the file from its start, so this is the track's very first sample: a clamp, as at its end.
        first_sample = 0
    end_fraction = (end_ms / 1000 - first) * rate
    return first_sample, end_fraction.numerator // end_fraction.denominator


def _native_audio_stream(media, stream_index, start_ms, end_ms, cancel_check, pause_check, threads, sink, ffmpeg_path):
    """Return all native channels on inward sample boundaries, or fail closed.

    Audit source timestamps at their native time base and check the very same
    FFmpeg decode's sample rate, channel layout, frame timing and count. A
    container timestamp can only attest continuity to its own tick precision.
    """
    original_cancel, original_pause = cancel_check, pause_check

    def cancel_check():
        return sink.stop.is_set() or original_cancel()

    def pause_check():
        return original_pause() or sink.events.full()

    start_ms, end_ms = Fraction(start_ms), Fraction(end_ms)
    if not (0 <= start_ms < end_ms) or threads < 1:
        raise DecodeError("Invalid native audio window")
    check_current(media)
    probing = [paired_ffprobe(ffmpeg_path), "-v", "error", "-err_detect", "explode", "-threads", str(threads)]
    base = [*probing, "-select_streams", str(stream_index)]
    info = json.loads(
        run(
            # Every stream is listed, as in the video audit: the attached pictures decide what a warning is about.
            probing + ["-show_streams", "-show_format", "-of", "json", media.canonical_path],
            cancel_check,
            pause_check,
            2 * 1024 * 1024,
            reject_stderr=True,
        )
    )
    try:
        stream = next((s for s in info["streams"] if s["index"] == stream_index), None)
        if stream is None or stream["codec_type"] != "audio":
            raise DecodeError("Selected stream is not native audio")
        diagnostics = DiagnosticFilter(stream_index, attached_pictures(info["streams"]))
        rate = int(stream["sample_rate"])
        channels = int(stream["channels"])
        declared = stream.get("channel_layout")
        layout = declared or _UNDECLARED_LAYOUTS[channels]
        ids = _AUDIO_LAYOUTS[layout]
        tb = Fraction(stream["time_base"])
        origin = Fraction(info["format"]["start_time"])
    except (KeyError, IndexError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise DecodeError("Missing or unsupported native audio layout or timing") from exc
    if not 0 < rate <= 192000 or len(ids) != channels or tb <= 0:
        raise DecodeError("Unsupported native audio rate or layout")
    audit_cmd = base + [
        "-read_intervals",
        f"%{float(origin + end_ms / 1000 + 1):.6f}",
        "-show_frames",
        "-show_entries",
        "frame=pts,nb_samples,channels,channel_layout,decode_error_flags:frame_side_data=",
        "-of",
        "compact=p=0",
        media.canonical_path,
    ]
    probe_stream = _AudioLines(audit_cmd, decoder=False)
    sink._register(probe_stream)
    processes = [probe_stream]
    decoder = None
    count = 0
    first = None
    separator_count = 0
    try:

        def audit_frames():
            nonlocal first, count, separator_count
            while True:
                line = probe_stream.next_line(processes, cancel_check, pause_check)
                if line is None:
                    return
                if not line:
                    separator_count += 1
                    if separator_count > 8:
                        raise DecodeError("Native audio probe protocol has excess separators")
                    continue
                separator_count = 0
                try:
                    fields = {}
                    for entry in line.decode("utf-8", "strict").rstrip("|").split("|"):
                        key, value = entry.split("=", 1)
                        if key in fields or key not in {
                            "pts",
                            "nb_samples",
                            "channels",
                            "channel_layout",
                            "decode_error_flags",
                        }:
                            raise ValueError("invalid frame field")
                        fields[key] = value
                    n = int(fields["nb_samples"])
                    if (
                        n <= 0
                        or int(fields["channels"]) != channels
                        or fields.get("channel_layout", "unknown") != (declared or "unknown")
                        or int(fields.get("decode_error_flags", 0))
                    ):
                        raise DecodeError("Dynamic or invalid native audio format")
                    # A frame the container gives no timestamp of its own (all but the first of a TrueHD access
                    # unit) is where the samples before it end.
                    stamped = fields["pts"] != "N/A"
                    if first is None:
                        if not stamped:
                            raise DecodeError("Missing native audio timing")
                        first = int(fields["pts"]) * tb - origin
                    predicted = first + Fraction(count, rate)
                    pts = int(fields["pts"]) * tb - origin if stamped else predicted
                    # Container timestamps are whole ticks while samples sit on an exact grid, the first frame is
                    # itself a rounded observation, and a laced frame's timestamp is the demuxer's estimate (see
                    # _AUDIO_TIMESTAMP_SLACK). A real gap or overlap is a whole frame.
                    if abs(pts - predicted) > max(tb, _AUDIO_TIMESTAMP_SLACK):
                        raise DecodeError("Native audio timestamps are discontinuous")
                    count += n
                    yield pts, n
                except (KeyError, TypeError, ValueError, UnicodeError) as exc:
                    raise DecodeError("Missing native audio frame timing or layout") from exc

        audit = audit_frames()
        first_frame = next(audit, None)
        if first_frame is None or first is None:
            raise DecodeError("Missing native audio timing")
        first_sample, last_sample = _audio_window(start_ms, end_ms, first, rate, sink.to_end)
        if first_sample < 0 or last_sample <= first_sample:
            raise DecodeError("Native audio does not continuously cover the window")
        expected = (last_sample - first_sample) * channels * 8
        check_current(media)
        command = [
            ffmpeg_path,
            "-nostdin",
            "-nostats",
            "-hide_banner",
            "-loglevel",
            "level+info",
            "-xerror",
            "-err_detect",
            "explode",
            "-threads",
            str(threads),
            "-copyts",
            "-start_at_zero",
            "-i",
            media.canonical_path,
            "-map",
            f"0:{stream_index}",
            "-vn",
            "-sn",
            "-dn",
            "-af",
            f"asettb=1/{rate},ashowinfo,atrim=start_sample={first_sample}:end_sample={last_sample}",
            "-c:a",
            "pcm_f64le",
            # The output side too, as in the video command: an audio decode was 21 threads, now 6.
            "-threads",
            "1",
            "-f",
            "f64le",
            "-",
        ]
        decoder = _AudioLines(command, decoder=True, output=subprocess.PIPE)
        processes.append(decoder)
        sink._register(decoder)
        sink._start_output(decoder, expected, rate, layout, ids, first + Fraction(first_sample, rate))
        decoded = 0
        decoded_samples = 0
        sample_format = None
        declarations = set()
        audio_filter_id = None
        other_bytes = 0

        while True:
            raw = decoder.next_line(processes, cancel_check, pause_check)
            if raw is None:
                break
            line = raw.decode("utf-8", "replace")
            if diagnostics.fatal(line):
                raise DecodeError(f"Native audio decoder reported an error: {diagnostic_text(line)}")
            if "Parsed_ashowinfo_" not in line:
                other_bytes += len(raw)
                if other_bytes > 16 * 1024 * 1024:
                    raise DecodeError("Native audio diagnostics exceed resource limit")
                continue
            source = re.fullmatch(r"\[Parsed_ashowinfo_(\d+)\s+@[^]]+\]\s+\[info\]\s?(.*)", line)
            if not source:
                raise DecodeError("Malformed native audio decoder metadata")
            if audio_filter_id is None:
                audio_filter_id = source.group(1)
            elif source.group(1) != audio_filter_id:
                raise DecodeError("Ambiguous native audio metadata source")
            text = source.group(2).strip()
            if text.startswith("side data - "):
                # What a frame says about itself (a downmix preference, a service type) describes the stream for a
                # player and never changes the decoded samples: recorded by kind, never compared.
                if not decoded:
                    raise DecodeError("Native audio declaration precedes its frame")
                declarations.add(text.removeprefix("side data - ").split(":", 1)[0])
                continue
            match = re.match(
                r"\bn:(\d+)\s+pts:(-?\d+).*?fmt:(\S+)\s+channels:(\d+)\s+chlayout:(\S+)\s+rate:(\d+)\s+nb_samples:(\d+)",
                text,
            )
            if not match:
                raise DecodeError("Malformed native audio decoder metadata")
            ordinal, pts, actual_format, actual_channels, actual_layout, actual_rate, n = match.groups()
            if sample_format is not None and actual_format != sample_format:
                raise DecodeError("Dynamic native audio sample format")
            sample_format = actual_format
            audited = first_frame if decoded == 0 else next(audit, None)
            if (
                audited is None
                or int(ordinal) != decoded
                or int(actual_channels) != channels
                or actual_layout != layout
                or int(actual_rate) != rate
                or int(n) != audited[1]
            ):
                raise DecodeError("Native audio decoder format or frame count changed")
            # The decoder smooths the estimated timestamps of laced frames onto the sample grid; the audit reads
            # them raw, so the two may differ by the same slack.
            if abs(Fraction(int(pts), rate) - audited[0]) > max(tb, _AUDIO_TIMESTAMP_SLACK) + Fraction(1, rate):
                raise DecodeError("Native audio decoder timeline disagrees with audit")
            decoded += 1
            decoded_samples += int(n)
        decoder.finish(processes, cancel_check, pause_check)
        for _ in audit:
            pass
        probe_stream.finish(processes, cancel_check, pause_check)
        covered = last_sample
        if not decoded:
            raise DecodeError("Native audio decoder did not cover the window")
        if decoded_samples < last_sample or count < last_sample:
            # The sound ends inside the window. That is a clamp, not a shortfall, only when the window may run to the
            # end of the sound and the decode and the audit both ran to the very same last sample, past the window's
            # start: a decoder that stopped short of what the container lists, or an end before the window, still fails.
            if not (sink.to_end and decoded_samples == count and count > first_sample):
                raise DecodeError("Native audio decoder did not cover the window")
            covered = count
        sink._finish_output((covered - first_sample) * channels * 8, channels)
        check_current(media)
        sink.timing = (first, rate, first_sample, covered, covered < last_sample)
        return tuple(sorted(declarations))
    except BaseException:
        sink.output_abort.set()
        raise
    finally:
        for process in reversed(processes):
            process.close()
        if sink.output_worker is not None and sink.output_worker.ident is not None:
            sink.output_worker.join(timeout=1)
