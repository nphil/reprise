"""The subtitle lines of one stretch of an episode, without reading the video around them.

An MKV's index (Cues) lists every subtitle block with its place in the file, so the lines of a stretch are read one block
at a time: a few hundred kilobytes and well under a second, where ffmpeg would read every stream of the stretch (hundreds
of megabytes). ffmpeg is used only where there is no such index: an MP4 (cheap there, it skips the other streams), or an
MKV muxed without subtitle entries in its index (only the first and last ``EDGE_MS`` of a long stretch). A subtitle file
beside the episode (``.srt``, ``.ass``) is read when the episode has no suitable track of its own.

The track taken is English before unnamed before another language, never a forced, signs, songs or commentary track,
and SDH before plain. Picture subtitles (PGS, VobSub) cannot be read.

A media file is untrusted input: every read is bounded in size, count and time, and anything unexpected ends in "no
answer" (None), never in an error.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import time
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from typing import NamedTuple

logger = logging.getLogger(__name__)

EDGE_MS = 12_000  # an MKV without a subtitle index: ffmpeg reads this much at each end of the stretch
BEFORE_MS = 12_000  # a line shown in the stretch may have started this long before it
MAX_ELEMENT = 16 << 20  # the track list or the index, at most
MAX_BLOCK = 64 << 10  # one line's block
MAX_READ = 48 << 20  # bytes read from one MKV
MAX_LINES = 800  # lines of one stretch
MAX_TEXT = 300  # characters kept of one line
MAX_SIDECAR = 4 << 20
DEADLINE_S = 30
FFMPEG_TIMEOUT_S = 180


class Line(NamedTuple):
    """One subtitle line as it is shown: when, the words (without markup) and the name of its ASS style ("" otherwise)."""

    start_ms: int
    end_ms: int
    text: str
    style: str = ""


class NoAnswer(Exception):
    """The lines cannot be read."""


class NoIndex(NoAnswer):
    """The MKV is readable but its index does not list this subtitle track."""


@dataclass(frozen=True)
class Track:
    number: int  # MKV track number, or the stream index ffmpeg maps
    codec: str
    language: str  # "en", "fr", "" when unnamed
    name: str
    forced: bool = False
    hearing_impaired: bool = False
    commentary: bool = False
    compression: tuple[int, bytes] | None = None  # MKV ContentCompression: (algorithm, stripped header)
    path: str = ""  # a subtitle file beside the episode


_TEXT_CODECS = frozenset(
    "S_TEXT/UTF8 S_TEXT/ASS S_TEXT/SSA S_TEXT/WEBVTT S_ASS S_SSA subrip ass ssa mov_text webvtt text srt".split()
)
_UNWANTED = re.compile(r"\b(forced|signs?|songs?|lyrics|karaoke|commentary)\b", re.IGNORECASE)
_SDH = re.compile(r"\b(sdh|cc|hearing impaired|hi)\b", re.IGNORECASE)


def _language(code: str) -> str:
    code = code.strip().lower().split("-")[0]
    if code in ("en", "eng"):
        return "en"
    return "" if code in ("", "und") else code


def _rank(track: Track) -> tuple | None:
    """Where a track stands (lowest first), or None for one that is never read."""
    if track.codec not in _TEXT_CODECS or track.forced or track.commentary or _UNWANTED.search(track.name):
        return None
    language = {"en": 0, "": 1}.get(track.language, 2)
    sdh = track.hearing_impaired or bool(_SDH.search(track.name.replace("_", " ")))
    return language, not sdh, bool(track.path), track.number


def choose(tracks: list[Track]) -> Track | None:
    ranked = sorted((rank, i) for i, t in enumerate(tracks) if (rank := _rank(t)) is not None)
    return tracks[ranked[0][1]] if ranked else None


# ── text ─────────────────────────────────────────────────────────────────────────────────────────────────────────

_TAGS = re.compile(r"<[^<>]{0,120}>|\{[^{}]{0,200}\}")
_DRAWING = re.compile(r"^m -?\d")  # an ASS drawing, not words


def _clean(text: str) -> str:
    text = text.replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
    text = " ".join(_TAGS.sub("", text[: MAX_TEXT * 4]).split())
    return "" if _DRAWING.match(text) else text[:MAX_TEXT]


_STAMP = r"(?:(\d{1,3}):)?(\d{1,2}):(\d{1,2})[,.](\d{1,3})"
_CUE = re.compile(rf"{_STAMP}[ \t]*-->[ \t]*{_STAMP}[^\n]*\n((?:[^\n]*\S[^\n]*\n?)*)")
_ASS = re.compile(
    r"^Dialogue:[^,\n]*,(\d+):(\d+):([\d.]+),(\d+):(\d+):([\d.]+),([^,\n]*),(?:[^,\n]*,){5}([^\n]*)$", re.M
)


def _ms(hours: str | None, minutes: str, seconds: str, fraction: str) -> int:
    return (int(hours or 0) * 3600 + int(minutes) * 60 + int(seconds)) * 1000 + int(fraction.ljust(3, "0"))


def parse_text(text: str) -> list[Line]:
    """The lines of an SRT, WebVTT or ASS document."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out = []
    if "[Events]" in text:
        for m in _ASS.finditer(text):
            start = (int(m[1]) * 3600 + int(m[2]) * 60) * 1000 + round(float(m[3]) * 1000)
            end = (int(m[4]) * 3600 + int(m[5]) * 60) * 1000 + round(float(m[6]) * 1000)
            if words := _clean(m[8]):
                out.append(Line(start, end, words, m[7].strip()))
    else:
        for m in _CUE.finditer(text):
            if words := _clean(m[9].replace("\n", " ")):
                out.append(Line(_ms(m[1], m[2], m[3], m[4]), _ms(m[5], m[6], m[7], m[8]), words))
    return out


def _decode(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", "replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


# ── Matroska ─────────────────────────────────────────────────────────────────────────────────────────────────────

_EBML, _SEGMENT, _SEEKHEAD, _INFO, _TRACKS, _CUES, _CLUSTER = (
    0x1A45DFA3,
    0x18538067,
    0x114D9B74,
    0x1549A966,
    0x1654AE6B,
    0x1C53BB6B,
    0x1F43B675,
)


def _number(data: bytes, at: int, keep: bool = False) -> tuple[int, int]:
    """An EBML variable-length number at ``at``: ``(value, bytes used)``; -1 for "size unknown"."""
    first = data[at]
    if not first:
        raise NoAnswer("bad number")
    length = 9 - first.bit_length()
    value = first if keep else first & ((0x80 >> (length - 1)) - 1)
    for k in range(1, length):
        value = value << 8 | data[at + k]
    if not keep and value == (1 << (7 * length)) - 1:
        value = -1
    return value, length


def _children(data: bytes, start: int = 0, end: int | None = None) -> Iterator[tuple[int, int, int]]:
    """``(id, start, end)`` of each element inside ``data[start:end]``."""
    end = len(data) if end is None else end
    while start < end:
        ident, n = _number(data, start, True)
        size, m = _number(data, start + n)
        start += n + m
        if size < 0 or start + size > end:
            raise NoAnswer("broken element")
        yield ident, start, start + size
        start += size


def _uint(data: bytes) -> int:
    if len(data) > 8:
        raise NoAnswer("broken number")
    return int.from_bytes(data, "big")


class _File:
    """Small bounded reads of one file."""

    def __init__(self, fd: int) -> None:
        self.fd, self.read, self.deadline = fd, 0, time.monotonic() + DEADLINE_S

    def at(self, position: int, size: int) -> bytes:
        if size < 0 or size > MAX_ELEMENT or position < 0:
            raise NoAnswer("too large")
        if self.read + size > MAX_READ or time.monotonic() > self.deadline:
            raise NoAnswer("too much to read")
        data = os.pread(self.fd, size, position)
        self.read += len(data)
        return data

    def element(self, position: int) -> tuple[int, int, int]:
        """``(id, start of its data, size)`` of the element at ``position``."""
        head = self.at(position, 12)
        ident, n = _number(head, 0, True)
        size, m = _number(head, n)
        return ident, position + n + m, size

    def body(self, position: int, wanted: int) -> bytes:
        ident, start, size = self.element(position)
        if ident != wanted or size < 0:
            raise NoAnswer("not at its listed place")
        data = self.at(start, size)
        if len(data) != size:
            raise NoAnswer("cut off")
        return data


def _layout(file: _File) -> tuple[int, dict[int, int]]:
    """``(where the segment's data starts, {element id: its position})`` for Info, Tracks and Cues."""
    ident, start, size = file.element(0)
    if ident != _EBML or size < 0:
        raise NoAnswer("not a Matroska file")
    ident, base, _size = file.element(start + size)
    if ident != _SEGMENT:
        raise NoAnswer("no segment")
    found: dict[int, int] = {}
    heads: set[int] = set()

    def seek_head(position: int) -> None:
        heads.add(position)
        data = file.body(position, _SEEKHEAD)
        for ident, i, e in _children(data):
            if ident != 0x4DBB:
                continue
            entry = {k: data[j:f] for k, j, f in _children(data, i, e)}
            if 0x53AB not in entry or 0x53AC not in entry:
                continue
            target, where = _uint(entry[0x53AB]), base + _uint(entry[0x53AC])
            if target == _SEEKHEAD and where not in heads and len(heads) < 3:
                seek_head(where)
            else:
                found.setdefault(target, where)

    position = base
    for _ in range(64):  # the elements before the first cluster
        ident, start, size = file.element(position)
        if ident == _CLUSTER or size < 0:
            break
        if ident == _SEEKHEAD:
            seek_head(position)
        elif ident in (_INFO, _TRACKS, _CUES):
            found.setdefault(ident, position)
        if _INFO in found and _TRACKS in found and _CUES in found:
            break
        position = start + size
    return base, found


def _compression(data: bytes, start: int, end: int) -> tuple[int, bytes] | None:
    out = None
    for ident, i, e in _children(data, start, end):
        if ident != 0x6240:
            continue
        for k, j, f in _children(data, i, e):
            if k == 0x5035:
                raise NoAnswer("encrypted")
            if k == 0x5034:
                values = {k3: data[j3:f3] for k3, j3, f3 in _children(data, j, f)}
                if out is not None:
                    raise NoAnswer("compressed twice")
                out = (_uint(values.get(0x4254, b"\0")), values.get(0x4255, b""))
    return out


def _mkv_tracks(file: _File, found: dict[int, int]) -> list[Track]:
    if _TRACKS not in found:
        raise NoAnswer("no track list")
    data = file.body(found[_TRACKS], _TRACKS)
    tracks = []
    for ident, i, e in _children(data):
        if ident != 0xAE:
            continue
        fields = {k: (j, f) for k, j, f in _children(data, i, e)}

        def get(key: int, fields=fields) -> bytes:
            return data[slice(*fields[key])] if key in fields else b""

        if _uint(get(0x83)) != 0x11:  # not a subtitle track
            continue
        language = get(0x22B59D) or get(0x22B59C) or b"eng"  # Matroska's own default
        tracks.append(
            Track(
                _uint(get(0xD7)),
                get(0x86).rstrip(b"\0").decode("ascii", "replace"),
                _language(language.rstrip(b"\0").decode("ascii", "replace")),
                get(0x536E).rstrip(b"\0").decode("utf-8", "replace")[:200],
                forced=_uint(get(0x55AA)) == 1,
                hearing_impaired=_uint(get(0x55AB)) == 1,
                commentary=_uint(get(0x55AF)) == 1,
                compression=_compression(data, *fields[0x6D80]) if 0x6D80 in fields else None,
            )
        )
    return tracks


def _indexed(file: _File, base: int, found: dict[int, int], track: Track, start_ms: int, end_ms: int) -> list[Line]:
    """The lines of one track read through the file's index."""
    if _CUES not in found:
        raise NoIndex("no index")
    scale = 1_000_000
    if _INFO in found:
        data = file.body(found[_INFO], _INFO)
        for ident, i, e in _children(data):
            if ident == 0x2AD7B1:
                scale = _uint(data[i:e])
    ms = scale / 1e6
    data = file.body(found[_CUES], _CUES)
    wanted, listed = [], 0
    for ident, i, e in _children(data):
        if ident != 0xBB:
            continue
        at, positions = 0.0, []
        for key, j, f in _children(data, i, e):
            if key == 0xB3:
                at = _uint(data[j:f]) * ms
            elif key == 0xB7:
                values = {k: _uint(data[a:b]) for k, a, b in _children(data, j, f) if k in (0xF7, 0xF1, 0xF0, 0xB2)}
                if values.get(0xF7) == track.number:
                    positions.append(values)
        listed += len(positions)
        if start_ms - BEFORE_MS <= at < end_ms:
            wanted += [(at, values) for values in positions]
    if listed < 8:  # an index of video keyframes only, or of too few lines to be this track's
        raise NoIndex("the index does not list this track")
    if len(wanted) > MAX_LINES:
        raise NoAnswer("too many lines")
    out, clusters = [], {}
    for at, values in wanted:
        if 0xF0 not in values or 0xF1 not in values:
            raise NoIndex("no positions inside the clusters")
        cluster = values[0xF1]
        if cluster not in clusters:
            ident, inside, _size = file.element(base + cluster)
            if ident != _CLUSTER:
                raise NoAnswer("no cluster at the indexed place")
            clusters[cluster] = inside
        ident, inside, size = file.element(clusters[cluster] + values[0xF0])
        if not 0 <= size <= MAX_BLOCK:
            raise NoAnswer("block too large")
        data = file.at(inside, size)
        duration = values.get(0xB2)
        block = data if ident == 0xA3 else None
        if ident == 0xA0:
            for key, j, f in _children(data):
                if key == 0xA1:
                    block = data[j:f]
                elif key == 0x9B:
                    duration = _uint(data[j:f])
        if block is None:
            raise NoAnswer("no block at the indexed place")
        number, n = _number(block, 0)
        if number != track.number:
            raise NoAnswer("another track at the indexed place")
        payload = block[n + 3 :]
        if track.compression is not None:
            algorithm, stripped = track.compression
            if algorithm == 0:
                payload = zlib.decompressobj().decompress(payload, MAX_BLOCK)
            elif algorithm == 3:
                payload = stripped + payload
            else:
                raise NoAnswer("unknown compression")
        words, style = payload[: MAX_TEXT * 4].decode("utf-8", "replace"), ""
        if track.codec in ("S_TEXT/ASS", "S_TEXT/SSA", "S_ASS", "S_SSA"):
            fields = words.split(",", 8)
            if len(fields) < 9:
                continue
            style, words = fields[2].strip(), fields[8]
        if words := _clean(words):
            lasting = duration * ms if duration else 3000
            out.append(Line(round(at), round(at + lasting), words, style))
    return out


# ── ffmpeg and files beside the episode ──────────────────────────────────────────────────────────────────────────


def _run(command: list[str]) -> bytes:
    nice = shutil.which("nice")
    done = subprocess.run(
        [*([nice, "-n", "10"] if nice else []), *command],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=FFMPEG_TIMEOUT_S,
        check=False,
    )
    if done.returncode:
        raise NoAnswer("ffmpeg could not read it")
    return done.stdout[:MAX_SIDECAR]


def _ffprobe_tracks(path: str, ffprobe: str) -> list[Track]:
    out = _run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "s",
            "-show_entries",
            "stream=index,codec_name:stream_tags=language,title,handler_name:stream_disposition",
            "-of",
            "json",
            path,
        ]
    )
    tracks = []
    for stream in json.loads(out).get("streams") or ():
        tags, flags = stream.get("tags") or {}, stream.get("disposition") or {}
        tracks.append(
            Track(
                int(stream["index"]),
                str(stream.get("codec_name")),
                _language(str(tags.get("language", ""))),
                str(tags.get("title") or tags.get("handler_name") or "")[:200],
                forced=bool(flags.get("forced")),
                hearing_impaired=bool(flags.get("hearing_impaired")),
                commentary=bool(flags.get("comment")),
            )
        )
    return tracks


def _through_ffmpeg(path: str, ffmpeg: str, index: int, windows: list[tuple[int, int]]) -> list[Line]:
    """The lines of each window, with the times the file gives them. ``-copyts`` is what keeps them: without it ffmpeg
    counts from the packet its seek landed on, which lies seconds before the asked time. ``-to`` on the output ends the
    read; the input's ``-t`` does not hold for subtitles."""
    out = []
    for first, last in windows:
        raw = _run(
            [
                ffmpeg,
                "-nostdin",
                "-v",
                "error",
                "-copyts",
                "-start_at_zero",
                "-ss",
                f"{first / 1000:.3f}",
                "-i",
                path,
                "-map",
                f"0:{index}",
                "-to",
                f"{last / 1000:.3f}",
                "-f",
                "srt",
                "-",
            ]
        )
        out += parse_text(_decode(raw))
    return out


def _sidecars(path: str) -> list[Track]:
    """Subtitle files beside the episode: ``<name>.srt``, ``<name>.en.sdh.ass`` and the like."""
    folder, name = os.path.split(path)
    stem = os.path.splitext(name)[0]
    try:
        names = sorted(os.listdir(folder or "."))
    except OSError:
        return []
    tracks: list[Track] = []
    for other in names:
        rest, extension = os.path.splitext(other)
        if extension.lower() not in (".srt", ".ass", ".ssa", ".vtt") or not (
            rest == stem or rest.startswith(stem + ".")
        ):
            continue
        tags = rest[len(stem) :].lower().split(".")[1:]
        codes = [t.split("-")[0] for t in tags if len(t.split("-")[0]) in (2, 3) and t not in ("sdh", "cc", "hi")]
        tracks.append(
            Track(
                len(tracks),
                "srt" if extension.lower() in (".srt", ".vtt") else "ass",
                _language(codes[0]) if codes else "",
                " ".join(tags),
                path=os.path.join(folder, other),
            )
        )
    return tracks


def _sidecar_lines(track: Track) -> list[Line]:
    with open(track.path, "rb") as handle:
        raw = handle.read(MAX_SIDECAR + 1)
    if len(raw) > MAX_SIDECAR:
        raise NoAnswer("subtitle file too large")
    return parse_text(_decode(raw))


# ── the stretch ──────────────────────────────────────────────────────────────────────────────────────────────────


def _read(path: str, start_ms: int, end_ms: int, ffmpeg: str) -> list[Line] | None:
    beside = _sidecars(path)
    with open(path, "rb") as handle:
        file = _File(handle.fileno())
        matroska = os.pread(file.fd, 4, 0) == _EBML.to_bytes(4, "big")
        if matroska:
            base, found = _layout(file)
            own = _mkv_tracks(file, found)
        else:
            own = _ffprobe_tracks(path, os.path.join(os.path.dirname(ffmpeg), "ffprobe"))
        track = choose([*own, *beside])
        if track is None:
            return None
        if track.path:
            return _sidecar_lines(track)
        if not matroska:
            return _through_ffmpeg(path, ffmpeg, track.number, [(max(0, start_ms - BEFORE_MS), end_ms)])
        try:
            return _indexed(file, base, found, track, start_ms, end_ms)
        except NoIndex:
            # ffmpeg counts streams, not Matroska track numbers: subtitle streams stand in the order of their tracks.
            nth = [t.number for t in own].index(track.number)
    listed = _ffprobe_tracks(path, os.path.join(os.path.dirname(ffmpeg), "ffprobe"))
    if len(listed) != len(own):
        return None
    long = end_ms - start_ms > 2 * EDGE_MS
    windows = [(start_ms, start_ms + EDGE_MS), (end_ms - EDGE_MS, end_ms)] if long else [(start_ms, end_ms)]
    return _through_ffmpeg(path, ffmpeg, listed[nth].number, windows)


def read(path: str, start_ms: int, end_ms: int, *, ffmpeg: str) -> list[Line] | None:
    """The lines on screen somewhere between ``start_ms`` and ``end_ms``, in time order; None when there is no answer
    (no text subtitles, picture subtitles, a file that cannot be read)."""
    try:
        lines = _read(path, start_ms, end_ms, ffmpeg)
    except Exception as exc:  # a media file is untrusted input
        logger.info("Subtitle lines could not be read: %s", type(exc).__name__)
        return None
    if lines is None:
        return None
    out: list[Line] = []
    for line in sorted(set(lines)):
        if line.end_ms <= start_ms or line.start_ms >= end_ms:
            continue
        if out and out[-1].text == line.text and line.start_ms - out[-1].start_ms < 400:
            continue  # the same words drawn twice (layers, outlines)
        out.append(line)
    return out[:MAX_LINES]
