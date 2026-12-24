"""``reprise.subtitlelines``: the lines of a file's text subtitles in a stretch of it, against files ffmpeg makes."""

import shutil
import subprocess

import pytest

from media_preview_generator.reprise import subtitlelines

FFMPEG = shutil.which("ffmpeg")
pytestmark = pytest.mark.skipif(not FFMPEG or not shutil.which("ffprobe"), reason="needs ffmpeg and ffprobe")

SPOKEN = [(2000, "Early line."), (9000, "Just before."), (14_000, "Inside the stretch."), (55_000, "Late line.")]
FORCED = "1\n00:00:14,000 --> 00:00:15,000\nOnly a sign.\n"


def _srt(lines) -> str:
    def at(ms):
        return f"00:00:{ms // 1000:02d},{ms % 1000:03d}"

    return "".join(f"{i}\n{at(start)} --> {at(start + 1500)}\n{text}\n\n" for i, (start, text) in enumerate(lines, 1))


def _make(tmp_path, name: str, *extra: str, forced_first=False) -> str:
    spoken = tmp_path / "spoken.srt"
    spoken.write_text(_srt(SPOKEN))
    out = tmp_path / name
    inputs, maps = ["-i", str(spoken)], ["-map", "0:v", "-map", "1"]
    if forced_first:
        sign = tmp_path / "forced.srt"
        sign.write_text(FORCED)
        inputs = ["-i", str(sign), "-i", str(spoken)]
        maps = ["-map", "0:v", "-map", "1", "-map", "2", "-disposition:s:0", "forced"]
    subprocess.run(
        [FFMPEG, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=60:s=64x36:r=5", *inputs, *maps,
         "-c:v", "mpeg4", "-g", "50", "-c:s", "mov_text" if name.endswith(".mp4") else "srt", *extra, str(out)],
        check=True,
        timeout=60,
    )  # fmt: skip
    return str(out)


def _read(path, start=12_000, end=30_000):
    found = subtitlelines.read(path, start, end, ffmpeg=FFMPEG)
    return None if found is None else [(line.start_ms, line.text) for line in found]


@pytest.mark.parametrize(
    "name,extra",
    [("indexed.mkv", ()), ("no-index.mkv", ("-f", "matroska", "-live", "1")), ("movie.mp4", ())],
)
def test_lines_keep_their_own_times_however_the_file_is_read(tmp_path, name, extra):
    # A file without a track index, and an MP4, go through ffmpeg with a seek: without -copyts every time would be
    # counted from where the seek landed and the line at 14 s would come back seconds earlier.
    assert _read(_make(tmp_path, name, *extra)) == [(14_000, "Inside the stretch.")]


def test_a_forced_signs_track_is_not_the_dialogue(tmp_path):
    assert _read(_make(tmp_path, "two.mkv", forced_first=True)) == [(14_000, "Inside the stretch.")]


def test_a_sidecar_serves_a_file_without_a_text_track(tmp_path):
    subprocess.run(
        [FFMPEG, "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=d=60:s=64x36:r=5",
         "-c:v", "mpeg4", str(tmp_path / "show.mkv")],
        check=True,
        timeout=60,
    )  # fmt: skip
    (tmp_path / "show.en.srt").write_text(_srt(SPOKEN))

    assert _read(str(tmp_path / "show.mkv")) == [(14_000, "Inside the stretch.")]


def test_a_broken_file_gives_no_answer(tmp_path):
    broken = tmp_path / "broken.mkv"
    broken.write_bytes(b"\x1a\x45\xdf\xa3" + b"\xff" * 4096)

    assert _read(str(broken)) is None
