"""Small native FFmpeg fixtures exercise real seek and sample boundaries."""

import json
import subprocess
from fractions import Fraction

import pytest

from media_preview_generator.reprise.identity import media_version
from media_preview_generator.reprise.media import DecodeError, audio_pcm, probe, video_frames


def execute(*args):
    return subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-threads", "1", *args])


def assert_generated_video_format(path, pix="yuv420p"):
    info = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_streams",
                "-show_frames",
                "-show_entries",
                "stream=pix_fmt,chroma_location:frame=pix_fmt,chroma_location",
                "-of",
                "json",
                str(path),
            ]
        )
    )
    streams, frames = info.get("streams", []), info.get("frames", [])
    actual_streams = [(s.get("pix_fmt"), s.get("chroma_location")) for s in streams]
    actual_frames = {(f.get("pix_fmt"), f.get("chroma_location")) for f in frames}
    assert actual_streams == [(pix, "left")] and frames and actual_frames == {(pix, "left")}, (
        f"generated video fixture has unexpected pixel format/chroma: expected ({pix}, left), "
        f"streams={actual_streams}, frame_values={actual_frames}, frame_count={len(frames)}"
    )


def test_generated_video_fixture_precondition_reports_actual_format(tmp_path):
    path = tmp_path / "fixture.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=2:duration=1",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    with pytest.raises(AssertionError, match="yuv422p.*yuv420p"):
        assert_generated_video_format(path, "yuv422p")


def assert_generated_audio_gap(path):
    info = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_frames",
                "-show_entries",
                "frame=pts_time,nb_samples",
                "-of",
                "json",
                str(path),
            ]
        )
    )
    frames = info["frames"]
    gaps = [
        Fraction(b["pts_time"]) - Fraction(a["pts_time"]) - Fraction(int(a["nb_samples"]), 48000)
        for a, b in zip(frames, frames[1:], strict=False)
    ]
    assert gaps and max(gaps) > Fraction(1, 10), f"generated audio gap missing: max={max(gaps, default=None)}"


@pytest.mark.parametrize("explicit", [False, True])
def test_selected_ffmpeg_and_sibling_probe_are_used_for_all_media_reads(
    tmp_path, monkeypatch, explicit, ac3_native_audio
):
    import shutil

    from media_preview_generator.reprise import media

    path = tmp_path / "paired.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=400:sample_rate=48000:duration=2",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-chroma_sample_location",
        "left",
        "-c:a",
        "pcm_s16le",
        "-y",
        str(path),
    )
    item = media_version(str(path), 2000, json.dumps({"audio_streams": [{"plex_id": "a", "index": 1}]}))
    video_path = tmp_path / "video.mp4"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(video_path),
    )
    native_video = media_version(str(video_path), 2000, "{}")
    bindir = tmp_path / "selected"
    bindir.mkdir()
    ffmpeg = bindir / "ffmpeg"
    ffprobe = bindir / "ffprobe"
    ffmpeg.symlink_to(shutil.which("ffmpeg"))
    ffprobe.symlink_to(shutil.which("ffprobe"))
    monkeypatch.setattr(media, "ffmpeg_binary", lambda: str(tmp_path / "wrong" / "ffmpeg") if explicit else str(ffmpeg))
    launched = []
    real_popen = subprocess.Popen

    def popen(command, *args, **kwargs):
        launched.append(command[0])
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", popen)
    kw = {"ffmpeg_path": str(ffmpeg)} if explicit else {}

    def no():
        return False

    video, tracks, origin = media.probe(item, no, no, **kw)
    assert media.video_frames(item, video, 0, 1000, no, no, 1, **kw)
    assert media.audio_pcm(item, tracks[0], 0, 1000, origin, no, no, 1, **kw)
    with media.native_frames(native_video, 0, 0, 1000, no, no, 1, **kw) as reader:
        assert list(reader)
    with media.native_audio_chunks(ac3_native_audio, 0, 0, 1000, no, no, 1, **kw) as reader:
        assert list(reader)
    assert str(ffmpeg) in launched and str(ffprobe) in launched
    assert set(launched) == {str(ffmpeg), str(ffprobe)}


def test_selected_ffmpeg_without_sibling_probe_fails_closed(tmp_path):
    import shutil

    from media_preview_generator.reprise import media

    selected = tmp_path / "ffmpeg"
    selected.symlink_to(shutil.which("ffmpeg"))
    assert shutil.which("ffprobe")
    with pytest.raises(DecodeError, match="no matching sibling"):
        media.paired_ffprobe(str(selected))


@pytest.fixture(params=[0, 5], ids=["zero-origin", "offset-origin"])
def native_media(tmp_path, request):
    path = tmp_path / "native.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=24:duration=6",
        "-f",
        "lavfi",
        "-i",
        "aevalsrc=0.3*sin(2*PI*(200*t+13*t*t)):s=48000:d=6",
        "-filter:v",
        "settb=1/1000,setpts=PTS+375+floor(N/2)*5",
        "-fps_mode",
        "passthrough",
        "-enc_time_base",
        "1:1000",
        "-c:v",
        "ffv1",
        "-c:a",
        "pcm_s16le",
        "-output_ts_offset",
        str(request.param),
        "-y",
        str(path),
    )
    item = media_version(str(path), 7000, json.dumps({"audio_streams": [{"plex_id": "a", "index": 1}]}))
    return item


def timing(path):
    return json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_frames",
                "-show_entries",
                "format=start_time:frame=best_effort_timestamp_time",
                "-of",
                "json",
                path,
            ]
        )
    )


def test_seek_vfr_offset_overlap_and_partial_eof(native_media):
    item = native_media
    info = timing(item.canonical_path)
    origin = Fraction(info["format"]["start_time"])
    expected = [(Fraction(frame["best_effort_timestamp_time"]) - origin) * 1000 for frame in info["frames"]]
    assert len({b - a for a, b in zip(expected, expected[1:], strict=False)}) > 1
    windows = [(0, 4000), (3000, 5000), (4500, 8000), (3123, 4871)]
    decoded = []
    for start, end in windows:
        frames = video_frames(item, 0, start, end, lambda: False, lambda: False, 1)
        assert [pts for pts, _ in frames] == [pts for pts in expected if start <= pts < end]
        decoded.append(dict(frames))
    for first, second in zip(decoded[:3], decoded[1:3], strict=False):
        overlap = first.keys() & second.keys()
        assert overlap
        assert all(first[pts] == second[pts] for pts in overlap)
    with pytest.raises(DecodeError, match="Missing or non-monotonic"):
        video_frames(item, 0, 8000, 9000, lambda: False, lambda: False, 1)


def test_audio_sample_bounds_and_eof(native_media):
    item = native_media
    _, tracks, origin = probe(item, lambda: False, lambda: False)
    full = execute("-i", item.canonical_path, "-map", "0:1", "-c:a", "pcm_s32le", "-f", "s32le", "-")
    assert len(full) == 6 * 48000 * 4
    for start, end in [(0, 1000), (123, 2123), (3000, 5000), (4000, 6000)]:
        result = audio_pcm(item, tracks[0], start, end, origin, lambda: False, lambda: False, 1)
        assert result == full[start * 48 * 4 : end * 48 * 4]
    with pytest.raises(DecodeError):
        audio_pcm(item, tracks[0], 5000, 7000, origin, lambda: False, lambda: False, 1)


def test_audio_gap_is_not_silently_filled(tmp_path):
    path = tmp_path / "gap.mka"
    execute(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=6",
        "-af",
        "asetpts='PTS+if(gte(T,2),0.2/TB,0)'",
        "-c:a",
        "pcm_s16le",
        "-y",
        str(path),
    )
    assert_generated_audio_gap(path)
    item = media_version(str(path), 6000, "{}")
    with pytest.raises(DecodeError, match="continuous sample clock"):
        audio_pcm(item, ("a", 0, 48000, 1), 1000, 4000, Fraction(0), lambda: False, lambda: False, 1)


@pytest.mark.parametrize("codec", ["ffv1", "libx264"])
def test_native_close_pts_preserve_every_frame_and_pixel(tmp_path, codec):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "close-pts.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=24:duration=2",
        "-vf",
        "settb=1/1000,setpts=PTS*0.4",
        "-fps_mode",
        "passthrough",
        "-enc_time_base",
        "1:1000",
        "-c:v",
        codec,
        "-threads:v",
        "1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    info = timing(str(path))
    origin = Fraction(info["format"]["start_time"])
    expected = [(Fraction(frame["best_effort_timestamp_time"]) - origin) * 1000 for frame in info["frames"]]
    assert len(expected) == 48
    assert all(0 < b - a < Fraction(1000, 24) for a, b in zip(expected, expected[1:], strict=False))
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    with native_frames(item, 0, 0, 2000, lambda: False, lambda: False, 1) as reader:
        args = reader.proc.args
        assert args[args.index("-enc_time_base") + 1] == "1:1000"
        frames = list(reader)
        assert reader.termination == "eof"
    assert [frame.pts_ms for frame in frames] == expected
    actual = b"".join(plane.data for frame in frames for plane in frame.planes)
    original = execute(
        "-i",
        str(path),
        "-fps_mode",
        "passthrough",
        "-enc_time_base",
        "1:1000",
        "-pix_fmt",
        "yuv420p",
        "-f",
        "rawvideo",
        "-",
    )
    assert actual == original


def test_native_h264_b_frames_partial_windows(tmp_path):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "bframes.mp4"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=24:duration=12",
        "-c:v",
        "libx264",
        "-threads:v",
        "1",
        "-g",
        "48",
        "-bf",
        "3",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 12000, "{}")
    info = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_frames",
                "-show_entries",
                "frame=pts,pict_type:stream=time_base",
                "-of",
                "json",
                str(path),
            ]
        )
    )
    assert any(frame["pict_type"] == "B" for frame in info["frames"])
    time_base = Fraction(info["streams"][0]["time_base"]) * 1000
    expected = [frame["pts"] * time_base for frame in info["frames"]]
    decoded = []
    for start, end in ((0, 8000), (4000, 12000)):
        with native_frames(item, 0, start, end, lambda: False, lambda: False, 1) as reader:
            frames = list(reader)
        expected_window = [pts for pts in expected if start <= pts < end]
        later = next((pts for pts in expected if pts >= end), None)
        if later is not None:
            expected_window.append(later)
        assert [frame.pts_ms for frame in frames] == expected_window
        decoded.append({frame.pts_ms: b"".join(plane.data for plane in frame.planes) for frame in frames})
    overlap = decoded[0].keys() & decoded[1].keys()
    assert overlap and all(decoded[0][pts] == decoded[1][pts] for pts in overlap)


@pytest.mark.parametrize(
    "pix,dx,dy,sample",
    [
        ("yuv420p", 2, 2, 1),
        ("yuv422p", 2, 1, 1),
        ("yuv444p", 1, 1, 1),
        ("yuv420p10le", 2, 2, 2),
        ("yuv422p10le", 2, 1, 2),
        ("yuv444p10le", 1, 1, 2),
    ],
)
def test_native_planes_pts_and_boundary(tmp_path, pix, dx, dy, sample):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "frames.mkv"
    execute(
        "-filter_threads",
        "1",
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=3",
        "-pix_fmt",
        pix,
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path, pix)
    item = media_version(str(path), 3000, "{}")
    with native_frames(item, 0, 1000, 2000, lambda: False, lambda: False, 1) as reader:
        frames = list(reader)
        assert reader.termination == "boundary"
        assert reader.observed_end == 2000
    assert [frame.pts_ms for frame in frames] == [1000, 1250, 1500, 1750, 2000]
    frame = frames[0]
    assert frame.pixel_format == pix
    assert frame.bit_depth == (8 if sample == 1 else 10)
    assert frame.chroma_location == "left"
    assert frame.chroma_provenance == "audited-window-constant"
    assert frame.sample_aspect_ratio == Fraction(1) and frame.interpretation_flags == ()
    assert [(p.width, p.height, p.stride_bytes, p.sample_bytes) for p in frame.planes] == [
        (64, 48, 64 * sample, sample),
        (64 // dx, 48 // dy, 64 // dx * sample, sample),
        (64 // dx, 48 // dy, 64 // dx * sample, sample),
    ]
    assert all(p.data.readonly and len(p.data) == p.stride_bytes * p.height for p in frame.planes)
    expected = execute("-i", str(path), "-pix_fmt", pix, "-f", "rawvideo", "-")
    frame_size = sum(len(p.data) for p in frame.planes)
    assert b"".join(p.data for p in frame.planes) == expected[4 * frame_size : 5 * frame_size]


def test_native_eof_abandon_and_cancel(tmp_path):
    from media_preview_generator.reprise.media import Cancelled, native_frames

    path = tmp_path / "frames.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    with native_frames(item, 0, 1000, 3000, lambda: False, lambda: False, 1) as reader:
        assert len(list(reader)) == 4
        assert reader.termination == "eof"
    with pytest.raises(DecodeError, match="not exhausted"):
        with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            next(reader)
            proc = reader.proc
    assert proc.poll() is not None
    assert reader.termination is None
    cancelled = False
    with pytest.raises(Cancelled):
        with native_frames(item, 0, 0, 1000, lambda: cancelled, lambda: False, 1) as reader:
            next(reader)
            proc = reader.proc
            cancelled = True
            next(reader)
    assert proc.poll() is not None


def test_native_vfr_nonzero_origin_and_lookahead_cap(tmp_path):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "sparse.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=1:duration=7",
        "-vf",
        r"select=eq(n\,0)+eq(n\,5)",
        "-fps_mode",
        "passthrough",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-output_ts_offset",
        "5",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 7000, "{}")
    with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
        frames = list(reader)
        assert [frame.pts_ms for frame in frames] == [0]
        assert reader.termination == "lookahead_cap"
        assert reader.observed_end is None
        assert list(reader) == []


def test_native_reads_an_undeclared_chroma_location_and_reaps_on_exception(tmp_path):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "unknown.mkv"
    execute("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4:duration=2", "-c:v", "ffv1", "-y", str(path))
    item = media_version(str(path), 2000, "{}")
    # Most real files declare no chroma location. The canonical picture averages whole cells, where the siting (half
    # a pixel) is an eighth of a cell, so such a file is read and its frames say what the file said.
    with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
        frames = list(reader)
    assert frames and len({frame.chroma_location for frame in frames}) == 1
    path = tmp_path / "known.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    with pytest.raises(RuntimeError, match="consumer"):
        with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            next(reader)
            proc = reader.proc
            raise RuntimeError("consumer")
    assert proc.poll() is not None
    assert reader.termination is None


@pytest.mark.parametrize("offset", [0, 5])
def test_native_vfr_seek_preserves_exact_timestamps(tmp_path, offset):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "vfr.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=10:duration=6",
        "-vf",
        "settb=1/1000,setpts=PTS+floor(N/2)*20",
        "-fps_mode",
        "passthrough",
        "-enc_time_base",
        "1:1000",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-output_ts_offset",
        str(offset),
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 7000, "{}")
    info = timing(str(path))
    origin = Fraction(info["format"]["start_time"])
    times = [(Fraction(frame["best_effort_timestamp_time"]) - origin) * 1000 for frame in info["frames"]]
    expected = [point for point in times if 3000 <= point < 5000]
    expected.append(next(point for point in times if point >= 5000))
    with native_frames(item, 0, 3000, 5000, lambda: False, lambda: False, 1) as reader:
        assert [frame.pts_ms for frame in reader] == expected
        assert reader.termination == "boundary"


def test_native_pause_and_changed_file_fail_closed(tmp_path):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "changing.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    states = iter([True, True, False])

    def paused():
        return next(states, False)

    with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
        reader.pause = paused
        assert next(reader).pts_ms == 0
        assert list(reader)
        assert reader.termination == "boundary"
    with pytest.raises(DecodeError, match="Media changed"):
        with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            next(reader)
            with path.open("ab") as output:
                output.write(b"changed")
            list(reader)


@pytest.mark.parametrize("rate,layout,channels", [(48000, "stereo", 2), (44100, "stereo", 2), (48000, "5.1", 6)])
def test_native_audio_all_channels_and_fractional_boundaries(tmp_path, rate, layout, channels):
    import numpy as np

    from media_preview_generator.reprise.media import native_audio_pcm

    path = tmp_path / "channels.mka"
    expressions = "|".join(f"0.1*sin(2*PI*{300 + 75 * i}*t)" for i in range(channels))
    execute("-f", "lavfi", "-i", f"aevalsrc={expressions}:s={rate}:d=3:c={layout}", "-c:a", "flac", "-y", str(path))
    item = media_version(str(path), 3000, "{}")
    start, end = Fraction(1, 3), Fraction(4501, 3)
    result = native_audio_pcm(item, 0, start, end, lambda: False, lambda: False, 1)
    first = -(-(start * rate / 1000).numerator // (start * rate / 1000).denominator)
    last = (end * rate / 1000).numerator // (end * rate / 1000).denominator
    reference = np.frombuffer(execute("-i", str(path), "-c:a", "pcm_f64le", "-f", "f64le", "-"), dtype="<f8").reshape(
        -1, channels
    )
    assert result.data.shape == (last - first, channels)
    assert not result.data.flags.writeable
    assert np.array_equal(result.data, reference[first:last])
    assert result.sample_rate == rate and result.channel_layout == layout
    assert len(result.channel_ids) == channels
    assert result.support_start_ms == Fraction(first * 1000, rate)
    assert result.support_end_ms == Fraction(last * 1000, rate)
    assert start <= result.support_start_ms < result.support_end_ms <= end
    with pytest.raises(DecodeError, match="cover"):
        native_audio_pcm(item, 0, 2500, 4000, lambda: False, lambda: False, 1)


@pytest.mark.parametrize("offset", [0, 5])
def test_streamed_native_audio_global_grid_with_container_origin(tmp_path, offset):
    import numpy as np

    from media_preview_generator.reprise.media import native_audio_pcm

    path = tmp_path / "offset.mka"
    execute(
        "-f",
        "lavfi",
        "-i",
        "aevalsrc=0.1*sin(2*PI*377*t)|0.1*sin(2*PI*613*t):s=48000:d=3:c=stereo",
        "-c:a",
        "flac",
        "-output_ts_offset",
        str(offset),
        "-y",
        str(path),
    )
    item = media_version(str(path), 3000, "{}")
    result = native_audio_pcm(item, 0, 1000, 2000, lambda: False, lambda: False, 1)
    reference = np.frombuffer(execute("-i", str(path), "-c:a", "pcm_f64le", "-f", "f64le", "-"), dtype="<f8").reshape(
        -1, 2
    )
    assert result.support_start_ms == 1000 and result.support_end_ms == 2000
    assert np.array_equal(result.data, reference[48000:96000])


def test_native_audio_rejects_gap_and_reads_an_undeclared_mono_layout(tmp_path):
    from media_preview_generator.reprise.media import native_audio_pcm

    path = tmp_path / "gap.mka"
    execute(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=3",
        "-af",
        "asetpts='PTS+if(gte(T,1),0.2/TB,0)'",
        "-c:a",
        "flac",
        "-y",
        str(path),
    )
    assert_generated_audio_gap(path)
    item = media_version(str(path), 3000, "{}")
    with pytest.raises(DecodeError, match="discontinuous"):
        native_audio_pcm(item, 0, 0, 2500, lambda: False, lambda: False, 1)
    path = tmp_path / "unknown.mka"
    execute(
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2", "-c:a", "pcm_s16le", "-y", str(path)
    )
    item = media_version(str(path), 2000, "{}")
    # one channel with no declared layout is read as FFmpeg reads it: mono
    assert native_audio_pcm(item, 0, 0, 1000, lambda: False, lambda: False, 1).channel_ids == ("FC",)


@pytest.mark.parametrize("shift_ms,accepted", [(0, True), (1, True), (3, True), (20, False)])
def test_native_audio_tolerates_the_timestamp_error_containers_have_and_no_more(tmp_path, shift_ms, accepted):
    """MKV timestamps are whole milliseconds, and those of frames laced into one block are the demuxer's estimates:
    real files stray from the sample grid by up to 5.7 ms (measured over 127 library files), a gap by a whole frame.

    Every Community episode of the live library failed analysis because of a one-millisecond wobble.
    """
    from media_preview_generator.reprise.media import native_audio_pcm

    base, path = tmp_path / "base.mka", tmp_path / "wobble.mka"
    execute("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3", "-c:a", "ac3", "-y", str(base))
    shifted = f"if(gte(PTS,1000),PTS-{shift_ms},PTS)"
    execute("-i", str(base), "-c", "copy", "-bsf:a", f"setts=pts='{shifted}':dts='{shifted}'", "-y", str(path))
    item = media_version(str(path), 3000, "{}")
    if accepted:
        assert native_audio_pcm(item, 0, 0, 2500, lambda: False, lambda: False, 1).data is not None
    else:
        with pytest.raises(DecodeError, match="discontinuous"):
            native_audio_pcm(item, 0, 0, 2500, lambda: False, lambda: False, 1)


@pytest.mark.parametrize("codec", ["flac", "ac3"])
def test_a_window_may_run_past_the_end_of_the_sound_only_when_the_caller_allows_it(tmp_path, codec):
    """Plex ends a marker at the file's last millisecond, past where the sound stops (an AC-3 stream ends on a whole
    frame, here 3.008 s, so no two of the live files agree): a caller that allows it gets the window cut at the end."""
    import numpy as np

    from media_preview_generator.reprise.media import native_audio_chunks, native_audio_pcm

    path = tmp_path / f"{codec}.mka"
    source = "aevalsrc=0.3*sin(2*PI*(200*t+13*t*t))|0.3*sin(2*PI*(310*t+7*t*t)):s=48000:d=3:c=stereo"
    execute("-f", "lavfi", "-i", source, "-c:a", codec, "-y", str(path))
    item = media_version(str(path), 4000, "{}")
    full = np.frombuffer(execute("-i", str(path), "-c:a", "pcm_f64le", "-f", "f64le", "-"), dtype="<f8").reshape(-1, 2)
    end_ms = Fraction(len(full) * 1000, 48000)
    assert 3000 <= end_ms <= 3100

    def read(start, end, to_end):
        return native_audio_pcm(item, 0, start, end, lambda: False, lambda: False, 1, to_end=to_end)

    for start in (2500, 2990):
        with pytest.raises(DecodeError, match="cover"):
            read(start, 4000, False)
        clipped = read(start, 4000, True)
        assert (clipped.support_start_ms, clipped.support_end_ms) == (start, end_ms)
        assert np.array_equal(clipped.data, full[start * 48 :])
    inside = read(1000, 2000, True)  # a window the sound holds is read exactly as before
    assert (inside.support_start_ms, inside.support_end_ms) == (1000, 2000)
    assert np.array_equal(inside.data, full[48000:96000])
    for to_end in (False, True):  # a window that starts after the sound has ended is no window at all
        with pytest.raises(DecodeError):
            read(3500, 4000, to_end)
    with native_audio_chunks(
        item, 0, 1500, 4000, lambda: False, lambda: False, 1, chunk_samples=48000, to_end=True
    ) as reader:
        chunks = list(reader)
    assert [c.support_start_ms for c in chunks] == [1500, 2500]
    assert [c.support_end_ms for c in chunks] == [2500, end_ms]  # only the last chunk is short
    assert np.array_equal(np.concatenate([c.data for c in chunks]), full[1500 * 48 :])


def test_running_to_the_end_of_the_sound_never_hides_a_gap_or_a_truncated_file(tmp_path):
    from media_preview_generator.reprise.media import native_audio_pcm

    gap = tmp_path / "gap.mka"
    execute(
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=3",
        "-af",
        "asetpts='PTS+if(gte(T,1),0.2/TB,0)'",
        "-c:a",
        "flac",
        "-y",
        str(gap),
    )
    assert_generated_audio_gap(gap)
    item = media_version(str(gap), 4000, "{}")
    with pytest.raises(DecodeError, match="discontinuous"):
        native_audio_pcm(item, 0, 0, 4000, lambda: False, lambda: False, 1, to_end=True)
    whole = tmp_path / "whole.mka"
    execute("-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3", "-c:a", "flac", "-y", str(whole))
    cut = tmp_path / "cut.mka"
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size * 6 // 10])
    item = media_version(str(cut), 4000, "{}")
    with pytest.raises(DecodeError):
        native_audio_pcm(item, 0, 500, 4000, lambda: False, lambda: False, 1, to_end=True)


SUBTITLE_WARNING = (
    "[in#0/matroska,webm @ 0x55d0] [warning] Could not find codec parameters for stream 3 "
    "(Subtitle: hdmv_pgs_subtitle (pgssub)): unspecified size"
)


AUDIO_WARNING = "[in#0/matroska,webm @ 0x55d0] [warning] Could not find codec parameters for stream 1 (Audio: ac3)"


@pytest.mark.parametrize(
    "line,decoded,fatal",
    [
        (SUBTITLE_WARNING, 0, False),  # a Blu-ray rip's PGS subtitles are never decoded here
        (SUBTITLE_WARNING, 3, True),  # but the decoded stream itself must be understood
        (AUDIO_WARNING, 0, False),  # whatever kind of stream it is, as long as this command does not decode it
        (AUDIO_WARNING, 1, True),  # ... and that track fails when it is the one decoded
        ("[hevc @ 0x55d0] [error] Error splitting the input into NAL units", 0, True),
        ("[Parsed_showinfo_0 @ 0x55d0] [info] n:0 pts:0", 0, False),
        ("[warning] Guessed Channel Layout for Input Stream #0.0 : mono", 0, False),  # FFmpeg 5 and 6
        ("[in#0/wav @ 0x55d0] [warning] Guessed Channel Layout: mono", 0, False),  # FFmpeg 7 and later
        ("[warning] Guessed something else", 0, True),
    ],
)
def test_only_packaging_warnings_and_the_unsized_warning_of_an_undecoded_stream_are_tolerated(line, decoded, fatal):
    from media_preview_generator.reprise.media import is_fatal_diagnostic

    assert is_fatal_diagnostic(line, decoded) is fatal


def unset_timescale(stream):
    return f"[in#0/mov,mp4,m4a,3gp,3g2,mj2 @ 0x55d0] [warning] stream {stream}, timescale not set"


@pytest.mark.parametrize(
    "streams,decoded,pictures,fatal",
    [
        ([0], 0, 1, False),  # the cover picture FFmpeg logs as stream 0
        ([0, 0], 0, 1, True),  # a second one is the decoded track itself lacking its timescale
        ([0], 0, 0, True),  # no picture to account for it: the decoded track lacks its timescale
        ([0, 0], 0, 2, False),  # one line per cover picture
        ([0], 1, 0, False),  # stream 0 is not what this command decodes
        ([3], 0, 0, False),  # neither is stream 3
        ([2], 2, 1, True),  # a track under its own number is never the cover art, which is logged as stream 0
    ],
)
def test_the_cover_art_timescale_warning_passes_once_per_attached_picture(streams, decoded, pictures, fatal):
    from media_preview_generator.reprise.media import DiagnosticFilter

    gate = DiagnosticFilter(decoded, pictures)
    assert any([gate.fatal(unset_timescale(stream)) for stream in streams]) is fatal
    assert gate.fatal("[in#0 @ 0x55d0] [warning] Guessed something else")  # everything else is as before


def cover_picture(tmp_path):
    path = tmp_path / "cover.png"
    execute("-f", "lavfi", "-i", "testsrc2=size=64x48:rate=1:duration=1", "-frames:v", "1", "-y", str(path))
    return path


def assert_logs_the_cover_warning(path):
    log = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "level+info", "-i", str(path), "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=True,
    ).stderr
    assert "stream 0, timescale not set" in log, f"generated cover fixture no longer logs the warning: {log}"


def test_an_mp4_with_cover_art_is_decoded_despite_the_warning_its_cover_stream_logs(tmp_path):
    """Every episode of a release whose MP4s embed a cover picture failed analysis: FFmpeg logs "stream 0, timescale
    not set" for the picture's stream, and any warning failed the decode."""
    from media_preview_generator.reprise.media import native_audio_pcm, native_frames

    path = tmp_path / "episode.mp4"
    execute(
        "-f", "lavfi", "-i", "testsrc2=size=64x48:rate=4:duration=3",
        "-f", "lavfi", "-i", "sine=frequency=400:sample_rate=48000:duration=3",
        "-i", str(cover_picture(tmp_path)),
        "-map", "0:v", "-map", "1:a", "-map", "2:v",
        "-c:v:0", "libx264", "-threads", "1", "-chroma_sample_location:v:0", "left",
        "-c:a", "aac", "-c:v:1", "png", "-disposition:v:1", "attached_pic",
        "-y", str(path),
    )  # fmt: skip
    assert_logs_the_cover_warning(path)
    item = media_version(str(path), 3000, "{}")
    with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
        assert len(list(reader)) >= 4
    assert native_audio_pcm(item, 1, 0, 1000, lambda: False, lambda: False, 1).data is not None


def test_the_only_stream_of_an_audio_file_with_cover_art_is_decoded_too(tmp_path):
    """The picture is logged as stream 0, which is also the sound's number here: the one picture accounts for it."""
    from media_preview_generator.reprise.media import native_audio_pcm

    path = tmp_path / "song.m4a"
    execute(
        "-f", "lavfi", "-i", "sine=frequency=400:sample_rate=48000:duration=3",
        "-i", str(cover_picture(tmp_path)),
        "-map", "0:a", "-map", "1:v", "-c:a", "aac", "-c:v", "png", "-disposition:v:0", "attached_pic",
        "-y", str(path),
    )  # fmt: skip
    assert_logs_the_cover_warning(path)
    item = media_version(str(path), 3000, "{}")
    assert native_audio_pcm(item, 0, 0, 1000, lambda: False, lambda: False, 1).data is not None


def test_native_audio_preserves_opposite_phase_channels(tmp_path):
    import numpy as np

    from media_preview_generator.reprise.media import native_audio_pcm

    results = []
    for amplitude in ("0.1", "0.2"):
        path = tmp_path / f"{amplitude}.mka"
        signal = f"trunc({amplitude}*sin(2*PI*440*t)*32768)/32768"
        execute(
            "-f", "lavfi", "-i", f"aevalsrc={signal}|-{signal}:s=48000:d=2:c=stereo", "-c:a", "flac", "-y", str(path)
        )
        item = media_version(str(path), 2000, "{}")
        results.append(native_audio_pcm(item, 0, 0, 1000, lambda: False, lambda: False, 1).data)
    assert np.array_equal(results[0].sum(axis=1), results[1].sum(axis=1))
    assert not np.array_equal(results[0], results[1])


def test_native_uses_unrotated_pixels(tmp_path):
    from media_preview_generator.reprise.media import native_frames

    original, rotated = tmp_path / "original.mp4", tmp_path / "rotated.mp4"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "libx264",
        "-threads",
        "1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(original),
    )
    help_text = subprocess.check_output(["ffmpeg", "-hide_banner", "-h", "full"], stderr=subprocess.STDOUT)
    if b"-display_rotation" in help_text:
        execute("-display_rotation", "180", "-i", str(original), "-c", "copy", "-y", str(rotated))
    else:
        execute("-i", str(original), "-c", "copy", "-metadata:s:v:0", "rotate=180", "-y", str(rotated))
    details = json.loads(
        subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_streams",
                "-show_entries",
                "stream_side_data=side_data_type,rotation",
                "-of",
                "json",
                str(rotated),
            ]
        )
    )
    side_data = details["streams"][0].get("side_data_list", [])
    assert any(s.get("side_data_type") == "Display Matrix" and abs(s.get("rotation", 0)) == 180 for s in side_data), (
        f"generated rotation fixture lacks 180-degree display matrix: {side_data}"
    )
    assert_generated_video_format(rotated)
    item = media_version(str(rotated), 2000, "{}")
    with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
        frames = list(reader)
    actual = b"".join(p.data for p in frames[0].planes)
    unrotated = execute(
        "-noautorotate", "-i", str(rotated), "-frames:v", "1", "-pix_fmt", "yuv420p", "-f", "rawvideo", "-"
    )
    assert actual == unrotated
    assert frames[0].interpretation_flags == ("display_matrix",)


@pytest.mark.parametrize(
    "stream_matrix,frame_type,allowed",
    [
        (True, "3x3 displaymatrix", True),
        (False, "3x3 displaymatrix", False),
        (True, "unknown frame interpretation", False),
    ],
)
def test_frame_display_matrix_needs_stream_rejection_flag(tmp_path, monkeypatch, stream_matrix, frame_type, allowed):
    from media_preview_generator.reprise import media

    path = tmp_path / "matrix.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    real_run = media.run

    def inject(command, *args, **kwargs):
        data = real_run(command, *args, **kwargs)
        if "-show_streams" in command:
            parsed = json.loads(data)
            if stream_matrix:
                parsed["streams"][0]["side_data_list"] = [{"side_data_type": "Display Matrix"}]
            return json.dumps(parsed).encode()
        if "-show_frames" in command:
            parsed = json.loads(data)
            parsed["frames"][0].setdefault("side_data_list", []).append({"side_data_type": frame_type})
            return json.dumps(parsed).encode()
        return data

    monkeypatch.setattr(media, "run", inject)
    if allowed:
        with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            frames = list(reader)
        assert frames and all(frame.interpretation_flags == ("display_matrix",) for frame in frames)
        from media_preview_generator.reprise import canonical

        with pytest.raises(ValueError, match="Unsupported native picture"):
            canonical.picture(frames[0])  # a rotated picture is read but never compared
    else:
        with pytest.raises(DecodeError, match="Unsupported native frame interpretation metadata"):
            with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1):
                pass


@pytest.mark.parametrize("fault", ["missing-frame-fields", "zero-exit-error", "warning", "tail"])
def test_native_protocol_failure_never_commits(tmp_path, monkeypatch, fault):
    import signal

    from media_preview_generator.reprise import media

    path = tmp_path / "fault.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    original = media._bounded_log_lines

    def injected(pipe):
        inserted = False
        for line in original(pipe):
            if fault == "missing-frame-fields" and not inserted and b"Parsed_showinfo_2" in line and b" n:" in line:
                yield b"[Parsed_showinfo_2 @ 0x1] [info] pts:0 broken"
                inserted = True
            elif fault == "warning" and not inserted and b"Parsed_showinfo_2" in line and b" n:" in line:
                yield b"[decoder @ 0x1] [warning] injected diagnostic"
                inserted = True
            else:
                yield line
        if fault == "zero-exit-error":
            yield b"[error] injected diagnostic after successful decoder exit"
        elif fault == "tail":
            raise DecodeError("injected truncated final record")

    monkeypatch.setattr(media, "_bounded_log_lines", injected)
    old = signal.getsignal(signal.SIGALRM)

    def timeout_handler(signum, frame):
        raise TimeoutError("native decoder protocol stalled")

    signal.signal(signal.SIGALRM, timeout_handler)
    signal.alarm(8)
    try:
        with pytest.raises(DecodeError, match="metadata failed"):
            with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
                proc = reader.proc
                list(reader)
        assert proc.poll() is not None
        assert reader.termination is None
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old)


def test_bounded_diagnostic_line_and_audit_stderr(tmp_path):
    import sys

    from media_preview_generator.reprise.media import _bounded_log_lines, run

    command = [sys.executable, "-c", "import sys; sys.stderr.write('x'*70000+'\\n')"]
    proc = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        with pytest.raises(DecodeError, match="line exceeds"):
            list(_bounded_log_lines(proc.stderr))
    finally:
        proc.kill()
        proc.wait()
        proc.stderr.close()
    with pytest.raises(DecodeError):
        run(command, lambda: False, lambda: False, reject_stderr=True)


def test_per_frame_sei_payload_does_not_count_towards_the_diagnostics_cap_but_diagnostics_do(tmp_path):
    """One real Blu-ray rip carries a 4.7 KB user-data SEI on every frame; showinfo prints its hex and the reader
    ignores it, so it must not exhaust the cap. The same volume of anything else still must, and a single
    oversized payload line still trips the per-line bound."""
    import sys

    from media_preview_generator.reprise.media import _SIDE_DATA_LINE, _bounded_log_lines

    payload = b"[Parsed_showinfo_1 @ 0x1486bc003280] [info] User Data=" + b"78" * 2350
    other = b"[Parsed_showinfo_1 @ 0x1486bc003280] [info] n:1 pts:42 " + b"x" * 4700
    frames = 3600  # about 17 MB of each kind
    script = f"import sys\nsys.stdout.buffer.write((sys.argv[1].encode() + b'\\n') * {frames})\n"
    pipe_limit = 16 * 1024 * 1024

    def lines(kind):
        proc = subprocess.Popen(
            [sys.executable, "-c", script, kind.decode()], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        try:
            return list(_bounded_log_lines(proc.stdout, pipe_limit, uncounted=_SIDE_DATA_LINE.match))
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()

    assert len(lines(payload)) == frames
    with pytest.raises(DecodeError, match="exceed resource limit"):
        lines(other)
    with pytest.raises(DecodeError, match="line exceeds"):
        lines(payload[:60] + b"78" * 40000)


def test_missing_complete_metadata_pair_times_out_and_reaps(tmp_path, monkeypatch):
    import sys
    import time

    from media_preview_generator.reprise import media

    path = tmp_path / "omitted.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=320x180:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    real_popen = media.subprocess.Popen
    lines = (
        "[Parsed_showinfo_0 @ 0x1] [info] config in time_base: 1/1000, frame_rate: 4/1\n"
        "[Parsed_showinfo_2 @ 0x1] [info] config in time_base: 1/1000, frame_rate: 4/1\n"
        "[Parsed_showinfo_0 @ 0x1] [info] n:0 pts:0 fmt:yuv420p sar:1/1 s:320x180 i:P plane_checksum:[0 0 0]\n"
        "[Parsed_showinfo_0 @ 0x1] [info] color_range:unknown color_space:unknown color_primaries:unknown color_trc:unknown\n"
    )
    script = f"import os,time; os.write(2,{lines.encode()!r}); os.write(1,b'x'*1048576); time.sleep(10)"

    def replacement(command, *args, **kwargs):
        if "-vf" in command:
            command = [sys.executable, "-u", "-c", script]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", replacement)
    monkeypatch.setattr(media, "_NATIVE_PROTOCOL_TIMEOUT", 0.3)
    before = time.monotonic()
    with pytest.raises(DecodeError, match="metadata stalled"):
        with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            proc = reader.proc
            list(reader)
    assert time.monotonic() - before < 8
    assert proc.poll() is not None and not reader.worker.is_alive()


def test_metadata_error_interrupts_partial_payload(tmp_path, monkeypatch):
    import sys
    import time

    from media_preview_generator.reprise import media

    path = tmp_path / "partial.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    real_popen = media.subprocess.Popen
    config = "config in time_base: 1/1000, frame_rate: 4/1"
    frame = "n:0 pts:0 pts_time:0 fmt:yuv420p sar:1/1 s:64x48 i:P plane_checksum:[0 0 0]"
    color = "color_range:unknown color_space:unknown color_primaries:unknown color_trc:unknown"
    lines = "".join(
        f"[Parsed_showinfo_{i} @ 0x1] [info] {text}\n"
        for i, text in ((0, config), (2, config), (0, frame), (0, color), (2, frame), (2, color))
    )
    script = (
        f"import os,time; os.write(2,{lines.encode()!r}); os.write(1,b'x'); "
        "time.sleep(0.2); os.write(2,b'[error] partial frame failure\\n'); time.sleep(10)"
    )

    def replacement(command, *args, **kwargs):
        if "-vf" in command:
            command = [sys.executable, "-u", "-c", script]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", replacement)
    before = time.monotonic()
    with pytest.raises(DecodeError, match="metadata failed"):
        with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            proc = reader.proc
            next(reader)
    assert time.monotonic() - before < 8
    assert proc.poll() is not None and not reader.worker.is_alive()


def test_native_video_decoder_limits_the_threads_of_its_encoder_too(tmp_path, monkeypatch):
    """FFmpeg's "-threads" before "-i" limits only the decoder. The rawvideo encoder behind it took one thread per CPU
    of the host: one decode held 37 threads on the NAS's 16 CPUs (55 on its GPU), and a container allowed 128 ran out
    of them when three references were searched together, which ended an analysis in 'Native frame metadata failed'.
    The output side has to name its limit too."""
    from media_preview_generator.reprise import media

    item = make_clip_of_many_frames(tmp_path)
    real_popen = media.subprocess.Popen
    commands = []

    def record(command, *args, **kwargs):
        if "-vf" in command:
            commands.append(list(command))
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", record)
    with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
        frames = list(reader)
    assert frames and reader.termination is not None  # the real FFmpeg accepts the command and decodes with it
    (command,) = commands
    muxer = command.index("-f")
    assert command[muxer : muxer + 2] == ["-f", "rawvideo"]
    assert command[muxer - 2 : muxer] == ["-threads", "1"]  # after "-i": the output's
    assert command.index("-threads") < command.index("-i") < muxer - 2  # the decoder's own stays ahead of it


@pytest.mark.parametrize(
    "line",
    [
        # Three searches decoding on the GPU at once, in a container that allows 128 processes (FFmpeg 8.1, Tesla P40):
        "[swscaler @ 0x151200007980] [error] Failed initializing scaling graph (Resource temporarily unavailable): "
        "fmt:p010le csp:bt709 prim:bt709 trc:bt709 -> fmt:yuv420p10le csp:bt709 prim:bt709 trc:bt709",
        # Two searches decoding on the CPU at once, in the same container:
        "[rawvideo @ 0x5598a60c62c0] [error] ff_frame_thread_encoder_init failed",
    ],
    ids=["gpu-scaler", "cpu-encoder"],
)
def test_a_decoder_that_could_not_start_its_threads_fails_closed_and_the_failure_names_the_line(
    tmp_path, monkeypatch, line
):
    """The lines FFmpeg logged when the Reprise container ran out of processes, which ended the analysis of Community
    S1E03 in 'Native frame metadata failed' with no word of why. The reader is right to refuse them: a decode that could
    not start its threads has not decoded what it claims. What the failure says is what changed."""
    import re
    import sys
    import time

    from media_preview_generator.reprise import media

    item = make_clip_of_many_frames(tmp_path)
    real_popen = media.subprocess.Popen
    script = f"import os,time; os.write(2,{(line + chr(10)).encode()!r}); time.sleep(10)"

    def replacement(command, *args, **kwargs):
        if "-vf" in command:
            command = [sys.executable, "-u", "-c", script]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", replacement)
    before = time.monotonic()
    with pytest.raises(DecodeError, match="Native frame metadata failed") as failure:
        with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            proc = reader.proc
            list(reader)
    assert time.monotonic() - before < 8
    assert re.sub(r" @ 0x[0-9a-f]+", "", line) in str(failure.value)  # the line, without the address that changes
    assert proc.poll() is not None and not reader.worker.is_alive()
    assert reader.termination is None  # nothing it produced is taken


@pytest.mark.parametrize("extra", [True, False])
def test_stderr_eof_does_not_stall_decoder_cleanup(tmp_path, monkeypatch, extra):
    import sys
    import time

    from media_preview_generator.reprise import media

    path = tmp_path / "early-eof.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=4:duration=2",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    real_popen = media.subprocess.Popen
    script = "import os,time; os.close(2); " + ("os.write(1,b'x'*1048576); " if extra else "") + "time.sleep(10)"

    def replacement(command, *args, **kwargs):
        if "-vf" in command:
            command = [sys.executable, "-u", "-c", script]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", replacement)
    monkeypatch.setattr(media, "_NATIVE_PROTOCOL_TIMEOUT", 0.3)
    before = time.monotonic()
    with pytest.raises(DecodeError, match="extra data|did not terminate"):
        with media.native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1) as reader:
            proc = reader.proc
            list(reader)
    assert time.monotonic() - before < 8
    assert proc.poll() is not None and not reader.worker.is_alive()


def decoder_records_before_pixels(monkeypatch, tmp_path, media, item, end_ms):
    """Make every later decode of this window log everything it will ever log before it writes its first pixel.

    FFmpeg 7 and later filter, encode and write on separate threads, so a frame's showinfo record can reach stderr
    many frames before its pixels reach stdout. This replays the real decoder's own stderr and stdout in that order
    (all of the first, then all of the second) so the ordering never depends on timing. Returns what the real
    decoder gave (frames and termination) and how many bytes it logged.
    """
    import sys

    real_popen = media.subprocess.Popen
    commands = []

    def record(command, *args, **kwargs):
        if "-vf" in command:
            commands.append(command)
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", record)
    with media.native_frames(item, 0, 0, end_ms, lambda: False, lambda: False, 1) as reader:
        frames = [(frame.pts_ms, [bytes(plane.data) for plane in frame.planes]) for frame in reader]
    given = frames, reader.termination
    captured = subprocess.run(commands[0], stdin=subprocess.DEVNULL, capture_output=True, check=True)
    (tmp_path / "decoder.err").write_bytes(captured.stderr)
    (tmp_path / "decoder.out").write_bytes(captured.stdout)
    script = (
        "import sys\n"
        "err, out = (open(path, 'rb').read() for path in sys.argv[1:3])\n"
        "sys.stderr.buffer.write(err)\n"  # blocks while the reader leaves stderr unread
        "sys.stderr.buffer.flush()\n"
        "sys.stdout.buffer.write(out)\n"
        "sys.stdout.buffer.flush()\n"
    )

    def replay(command, *args, **kwargs):
        if "-vf" in command:
            command = [sys.executable, "-u", "-c", script, str(tmp_path / "decoder.err"), str(tmp_path / "decoder.out")]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", replay)
    return given, len(captured.stderr)


def make_clip_of_many_frames(tmp_path):
    path = tmp_path / "many.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=50:duration=6",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    return media_version(str(path), 6000, "{}")


def test_records_logged_far_ahead_of_their_pixels_never_stall_the_decoder(tmp_path, monkeypatch):
    """A reader that stops taking the decoder's log while it waits for pixels deadlocks with it: the decoder blocks
    writing a log pipe nobody reads, so the pixels never come (seen as 'Native frame payload stalled' on a busy NAS,
    on FFmpeg 8.1 with 8 KB pipes). Reading must go on whatever the consumer is doing."""
    from media_preview_generator.reprise import media

    item = make_clip_of_many_frames(tmp_path)
    (expected, termination), logged = decoder_records_before_pixels(monkeypatch, tmp_path, media, item, 6000)
    assert len(expected) == 300 and logged > 2 * 65536  # more than twice what a pipe holds, so the decoder must block
    monkeypatch.setattr(media, "_NATIVE_PROTOCOL_TIMEOUT", 10.0)  # a stalled reader would wait out the full 30 s
    with media.native_frames(item, 0, 0, 6000, lambda: False, lambda: False, 1) as reader:
        frames = [(frame.pts_ms, [bytes(plane.data) for plane in frame.planes]) for frame in reader]
    assert frames == expected and reader.termination == termination


def test_a_decoder_logging_past_the_backlog_cap_fails_closed_and_is_reaped(tmp_path, monkeypatch):
    from media_preview_generator.reprise import media

    item = make_clip_of_many_frames(tmp_path)
    decoder_records_before_pixels(monkeypatch, tmp_path, media, item, 6000)
    monkeypatch.setattr(media, "_NATIVE_METADATA_BACKLOG", 16)
    with pytest.raises(DecodeError, match="metadata failed") as failure:
        with media.native_frames(item, 0, 0, 6000, lambda: False, lambda: False, 1) as reader:
            proc = reader.proc
            list(reader)
    assert "too far ahead" in str(failure.value.__cause__)
    assert proc.poll() is not None and not reader.worker.is_alive()


def test_native_rejects_actual_interlaced_frames(tmp_path):
    from media_preview_generator.reprise.media import native_frames

    path = tmp_path / "interlaced.mkv"
    execute(
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=64x48:rate=8:duration=2",
        "-vf",
        "tinterlace=mode=interleave_top",
        "-c:v",
        "ffv1",
        "-chroma_sample_location",
        "left",
        "-y",
        str(path),
    )
    assert_generated_video_format(path)
    item = media_version(str(path), 2000, "{}")
    with pytest.raises(DecodeError, match="interpretation"):
        with native_frames(item, 0, 0, 1000, lambda: False, lambda: False, 1):
            pass


def test_native_audio_rejects_nonfinite_samples(tmp_path):
    from media_preview_generator.reprise.media import native_audio_pcm

    path = tmp_path / "nonfinite.mov"
    execute(
        "-f",
        "lavfi",
        "-i",
        r"aevalsrc=if(eq(n\,10)\,NAN\,0)|0|0|0|0|0:s=48000:d=1:c=5.1",
        "-c:a",
        "pcm_f64le",
        "-y",
        str(path),
    )
    item = media_version(str(path), 1000, "{}")
    with pytest.raises(DecodeError, match="nonfinite"):
        native_audio_pcm(item, 0, 0, 1000, lambda: False, lambda: False, 1)


@pytest.fixture
def ac3_native_audio(tmp_path):
    path = tmp_path / "surround.mp4"
    signals = "|".join(f"0.1*sin(2*PI*{300 + 75 * i}*t)" for i in range(6))
    execute(
        "-f",
        "lavfi",
        "-i",
        f"aevalsrc={signals}:s=48000:d=2:c=5.1(side)",
        "-c:a",
        "ac3",
        "-b:a",
        "384k",
        "-y",
        str(path),
    )
    return media_version(str(path), 2000, "{}")


def test_ac3_native_declarations_and_channels(ac3_native_audio):
    import numpy as np

    from media_preview_generator.reprise.media import native_audio_pcm

    item = ac3_native_audio
    decoded = native_audio_pcm(item, 0, 0, 1000, lambda: False, lambda: False, 1)
    reference = np.frombuffer(
        execute("-i", item.canonical_path, "-c:a", "pcm_f64le", "-f", "f64le", "-"), dtype="<f8"
    ).reshape(-1, 6)
    assert decoded.data.shape == (48000, 6)
    assert np.array_equal(decoded.data, reference[:48000])
    # what the frames say about themselves, by kind: recorded, never compared
    assert "downmix" in decoded.declarations
    assert set(decoded.declarations) <= {"audio service type", "matrix encoding", "downmix"}


def test_native_audio_decoder_limits_the_threads_of_its_encoder_too(ac3_native_audio, monkeypatch):
    """As for video: an audio decode held 21 threads on the NAS, 6 with its output limited."""
    from media_preview_generator.reprise import media

    real_popen = media.subprocess.Popen
    commands = []

    def record(command, *args, **kwargs):
        if "-af" in command:
            commands.append(list(command))
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(media.subprocess, "Popen", record)
    decoded = media.native_audio_pcm(ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1)
    assert decoded.data.shape == (48000, 6)
    (command,) = commands
    muxer = command.index("-f")
    assert command[muxer : muxer + 2] == ["-f", "f64le"]
    assert command[muxer - 2 : muxer] == ["-threads", "1"]
    assert command.index("-threads") < command.index("-i") < muxer - 2


def with_test_audio_declarations(lines):
    """Insert known records into real decoder logs for cross-version fault injection."""
    output = []
    frames = 0
    for line in lines:
        if b"side data - matrix encoding:" in line or b"side data - audio service type:" in line:
            continue
        output.append(line)
        if b"Parsed_ashowinfo_" in line and b" n:" in line:
            frames += 1
            prefix = line.split(b" n:", 1)[0] + b" "
            if frames == 1:
                output.append(prefix + b"side data - audio service type: Main Audio Service\n")
            output.append(prefix + b"side data - matrix encoding: none\n")
    assert frames >= 2
    return output


def intercept_audio_records(monkeypatch, transform):
    from media_preview_generator.reprise import media

    original = media._AudioLines.next_line
    pending = {}

    def altered(self, *args, **kwargs):
        if "-af" not in self.proc.args:
            return original(self, *args, **kwargs)
        if self not in pending:
            lines = []
            while True:
                line = original(self, *args, **kwargs)
                if line is None:
                    break
                lines.append(line + b"\n")
            pending[self] = iter(transform(lines))
        return next(pending[self], None)

    monkeypatch.setattr(media._AudioLines, "next_line", altered)


def test_sequential_native_audio_chunks_are_provisional_and_exact(ac3_native_audio):
    import numpy as np

    from media_preview_generator.reprise.media import native_audio_chunks

    item = ac3_native_audio
    with native_audio_chunks(item, 0, 125, 1125, lambda: False, lambda: False, 1, chunk_samples=4800) as reader:
        chunks = list(reader)
        assert reader.declarations is None
    assert reader.declarations is not None
    assert len(chunks) == 10
    assert all(not chunk.data.flags.writeable and chunk.data.shape == (4800, 6) for chunk in chunks)
    assert [chunk.support_start_ms for chunk in chunks] == list(range(125, 1125, 100))
    assert chunks[-1].support_end_ms == 1125
    reference = np.frombuffer(
        execute("-i", item.canonical_path, "-c:a", "pcm_f64le", "-f", "f64le", "-"), dtype="<f8"
    ).reshape(-1, 6)
    assert np.array_equal(np.concatenate([chunk.data for chunk in chunks]), reference[6000:54000])


def test_sequential_audio_abandon_and_consumer_error_invalidate(ac3_native_audio):
    from media_preview_generator.reprise.media import native_audio_chunks

    with pytest.raises(DecodeError, match="not exhausted"):
        with native_audio_chunks(
            ac3_native_audio, 0, 0, 1500, lambda: False, lambda: False, 1, chunk_samples=4800
        ) as reader:
            next(reader)
    assert reader.declarations is None
    with pytest.raises(RuntimeError, match="consumer"):
        with native_audio_chunks(
            ac3_native_audio, 0, 0, 1500, lambda: False, lambda: False, 1, chunk_samples=4800
        ) as reader:
            next(reader)
            raise RuntimeError("consumer")
    assert reader.declarations is None


def test_sequential_audio_final_exit_honors_pause_and_cancel(ac3_native_audio):
    from media_preview_generator.reprise import media

    state = {"final": False, "pauses": 0, "cancel": False}

    def pause():
        if state["final"]:
            state["pauses"] += 1
            return state["pauses"] <= 2
        return False

    with media.native_audio_chunks(
        ac3_native_audio, 0, 0, 1000, lambda: state["cancel"], pause, 1, chunk_samples=4800
    ) as reader:
        assert list(reader)
        state["final"] = True
    assert state["pauses"] >= 3 and reader.declarations is not None

    state.update(final=False, cancel=False)
    with pytest.raises(media.Cancelled):
        with media.native_audio_chunks(
            ac3_native_audio, 0, 0, 1000, lambda: state["cancel"], pause, 1, chunk_samples=4800
        ) as reader:
            assert list(reader)
            state["cancel"] = True
    assert reader.declarations is None


def test_sequential_audio_rechecks_file_after_exhaustion(ac3_native_audio):
    from media_preview_generator.reprise.media import native_audio_chunks

    with pytest.raises(DecodeError, match="Media changed"):
        with native_audio_chunks(
            ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1, chunk_samples=4800
        ) as reader:
            assert list(reader)
            with open(ac3_native_audio.canonical_path, "ab") as output:
                output.write(b"changed")
    assert reader.declarations is None


def test_sequential_audio_late_fault_invalidates_provisional_chunks(ac3_native_audio, monkeypatch):
    from media_preview_generator.reprise.media import native_audio_chunks

    def alter(lines):
        lines.append(b"[error] injected late decoder diagnostic\n")
        return [line.rstrip(b"\n") for line in lines]

    intercept_audio_records(monkeypatch, alter)
    seen = []
    with pytest.raises(DecodeError, match="decoder reported an error: .*injected late decoder diagnostic"):
        with native_audio_chunks(
            ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1, chunk_samples=4800
        ) as reader:
            for chunk in reader:
                seen.append(chunk)
    assert seen and reader.declarations is None


def test_audio_child_start_failure_reaps_process(monkeypatch):
    import sys
    import threading

    from media_preview_generator.reprise import media

    created = []
    real_popen = media.subprocess.Popen
    real_start = threading.Thread.start
    calls = []

    def capture(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        created.append(process)
        return process

    def fail_second(thread):
        calls.append(thread)
        if len(calls) == 2:
            raise RuntimeError("thread startup")
        return real_start(thread)

    monkeypatch.setattr(media.subprocess, "Popen", capture)
    monkeypatch.setattr(threading.Thread, "start", fail_second)
    with pytest.raises(RuntimeError, match="thread startup"):
        media._AudioLines([sys.executable, "-c", "import time; time.sleep(60)"], decoder=False)
    assert len(created) == 1 and created[0].poll() is not None


def test_audio_pause_is_barrier_before_queued_record(monkeypatch):
    import sys

    from media_preview_generator.reprise import media

    child = media._AudioLines([sys.executable, "-c", "import time; time.sleep(60)"], decoder=False)
    child.events.put(b"ready")
    calls = []

    def pause():
        calls.append(True)
        return len(calls) < 3

    try:
        assert child.next_line([child], lambda: False, pause) == b"ready"
        assert len(calls) >= 3
    finally:
        child.close()


def test_streamed_audio_stall_is_bounded_and_reaped(monkeypatch):
    import sys
    import time
    from types import SimpleNamespace

    from media_preview_generator.reprise import media

    child = media._AudioLines([sys.executable, "-c", "import time; time.sleep(60)"], decoder=False)
    clock = iter((0, 31))
    monkeypatch.setattr(media, "time", SimpleNamespace(monotonic=lambda: next(clock), sleep=time.sleep))
    try:
        with pytest.raises(DecodeError, match="stalled"):
            child.next_line([child], lambda: False, lambda: False)
    finally:
        child.close()
    assert child.proc.poll() is not None


def test_streamed_native_audio_cancel_reaps_both_children(ac3_native_audio, monkeypatch):
    from media_preview_generator.reprise import media

    created = []
    original_init = media._AudioLines.__init__

    def capture(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        created.append(self.proc)

    monkeypatch.setattr(media._AudioLines, "__init__", capture)
    with pytest.raises(media.Cancelled):
        media.native_audio_pcm(ac3_native_audio, 0, 0, 1000, lambda: len(created) == 2, lambda: False, 1)
    assert len(created) == 2 and all(process.poll() is not None for process in created)


@pytest.mark.parametrize("fault", ["tail_error", "malformed_frame", "timestamp_mismatch"])
def test_streamed_native_audio_rejects_protocol_faults_and_reaps(ac3_native_audio, monkeypatch, fault):
    from media_preview_generator.reprise import media

    created = []
    original_init = media._AudioLines.__init__

    def capture(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        created.append(self.proc)

    def alter(lines):
        if fault == "tail_error":
            lines.append(b"[error] injected terminal decoder error\n")
        else:
            i = next(i for i, line in enumerate(lines) if b"Parsed_ashowinfo_" in line and b" n:" in line)
            if fault == "malformed_frame":
                lines[i] = lines[i].replace(b" n:", b" malformed:", 1)
            else:
                lines[i] = lines[i].replace(b"pts:0", b"pts:9999", 1)
        return [line.rstrip(b"\n") for line in lines]

    monkeypatch.setattr(media._AudioLines, "__init__", capture)
    intercept_audio_records(monkeypatch, alter)
    with pytest.raises(DecodeError):
        media.native_audio_pcm(ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1)
    assert len(created) == 2 and all(process.poll() is not None for process in created)


@pytest.mark.parametrize(
    "fault",
    [
        "valid",
        "duplicate",
        "missing",
        "dynamic",
        "dynamic_valid",
        "unknown",
        "malformed",
        "late_service",
        "before_frame",
        "order",
        "filter_id",
    ],
)
def test_ac3_declarations_are_recorded_by_kind_and_only_a_broken_log_is_refused(ac3_native_audio, monkeypatch, fault):
    from media_preview_generator.reprise import media

    def altered(lines):
        lines = with_test_audio_declarations(lines)
        matrices = [i for i, line in enumerate(lines) if b"side data - matrix encoding:" in line]
        services = [i for i, line in enumerate(lines) if b"side data - audio service type:" in line]
        assert len(matrices) >= 2 and len(services) == 1
        idx = matrices[1]
        if fault == "duplicate":
            lines.insert(idx, lines[idx])
        elif fault == "missing":
            lines.pop(idx)
        elif fault == "dynamic":
            lines[idx] = lines[idx].replace(b"matrix encoding: none", b"matrix encoding: dolby")
        elif fault == "dynamic_valid":
            idx = next(i for i, line in enumerate(lines) if i > matrices[1] and b"side data - downmix:" in line)
            lines[idx] = lines[idx].replace(b"0.594604", b"0.500000")
        elif fault == "unknown":
            lines[idx] = lines[idx].replace(b"matrix encoding: none", b"unknown declaration: value")
        elif fault == "malformed":
            lines[idx] = lines[idx].replace(b"matrix encoding: none", b"downmix: nan")
        elif fault == "late_service":
            lines.insert(idx, lines[services[0]])
        elif fault == "order":
            following = next(i for i, line in enumerate(lines) if i > idx and b"side data - downmix:" in line)
            lines[idx], lines[following] = lines[following], lines[idx]
        elif fault == "filter_id":
            lines[idx] = lines[idx].replace(b"Parsed_ashowinfo_1", b"Parsed_ashowinfo_9")
        elif fault == "before_frame":
            service = lines.pop(services[0])
            first_frame = next(i for i, line in enumerate(lines) if b"Parsed_ashowinfo_" in line and b" n:" in line)
            lines.insert(first_frame, service)
        return [line.rstrip(b"\n") for line in lines]

    intercept_audio_records(monkeypatch, altered)
    if fault in ("before_frame", "filter_id"):  # a log that is not what one decode of one stream writes
        with pytest.raises(DecodeError):
            media.native_audio_pcm(ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1)
    else:
        # What a frame says about itself (a downmix preference, a service type) is for a player and never changes the
        # decoded samples: every kind is recorded, none is compared, so none of these stops a decode.
        decoded = media.native_audio_pcm(ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1)
        assert decoded.data.shape == (48000, 6)
        assert {"audio service type", "downmix", "matrix encoding"} <= set(decoded.declarations)
        assert ("unknown declaration" in decoded.declarations) == (fault == "unknown")


@pytest.mark.parametrize(
    ("declaration", "other", "read"),
    [
        ((), (), True),
        (("matrix encoding",), ("matrix encoding",), True),
        (("matrix encoding",), (), True),  # what the frames declare is never compared: the samples are
        (("audio service type",), ("downmix", "matrix encoding"), True),
        (None, (), False),  # a reader that did not run to its end publishes nothing
        ((), None, False),
    ],
)
def test_native_audio_comparison_needs_both_readers_finished_not_equal_declarations(
    ac3_native_audio, monkeypatch, declaration, other, read
):
    from media_preview_generator.reprise import analysis, media

    original_reader = media.native_audio_chunks
    original_verifier = analysis.verify.AudioVerifier
    profiles = iter((declaration, other))
    finished = []

    class DeclaredReader:
        def __init__(self, inner, profile):
            self.inner = inner
            self.profile = profile
            self.declarations = None

        def __enter__(self):
            self.inner.__enter__()
            return self

        def __iter__(self):
            return self

        def __next__(self):
            return next(self.inner)

        def __exit__(self, exc_type, exc, tb):
            result = self.inner.__exit__(exc_type, exc, tb)
            if exc_type is None:
                self.declarations = self.profile
            return result

    class TrackingVerifier(original_verifier):
        def finish(self):
            finished.append(True)
            return super().finish()

    monkeypatch.setattr(
        media,
        "native_audio_chunks",
        lambda *args, **kwargs: DeclaredReader(original_reader(*args, **kwargs), next(profiles)),
    )
    monkeypatch.setattr(analysis.verify, "AudioVerifier", TrackingVerifier)
    item = ac3_native_audio
    same = (analysis.verify.Clock(Fraction(1), Fraction(0)), 1.0)  # the reference's sound clock and level
    tracks, others = [("a", 0, 48000, 6, None)], [("b", 0, 48000, 6, None)]
    args = (item, item, tracks, others, Fraction(0), Fraction(1000), [same], lambda: False, lambda: False, 1)
    if read:
        support, checked, levels = analysis._audio_support(*args)
        assert finished == [True] and support
        assert checked == {"a": ["FL", "FR", "FC", "SL", "SR"]} and levels == {"a": 1.0}
    else:
        with pytest.raises(DecodeError, match="not read to its end"):
            analysis._audio_support(*args)
        assert not finished


@pytest.mark.parametrize("repeat", [True, False])
def test_ac3_service_declarations_on_every_frame_or_on_some_are_one_kind(ac3_native_audio, monkeypatch, repeat):
    from media_preview_generator.reprise import media

    def altered(lines):
        lines = with_test_audio_declarations(lines)
        service = next(line for line in lines if b"side data - audio service type:" in line)
        output = []
        count = 0
        for line in lines:
            if b"side data - matrix encoding:" in line or b"side data - audio service type:" in line:
                continue
            output.append(line)
            if b"Parsed_ashowinfo_" in line and b" n:" in line:
                count += 1
                if repeat or count <= 2:
                    output.append(service)
        assert count > 2
        return [line.rstrip(b"\n") for line in output]

    intercept_audio_records(monkeypatch, altered)
    # on every frame or only on the first two: a kind is recorded once, and no scope is read into where it appears
    result = media.native_audio_pcm(ac3_native_audio, 0, 0, 1000, lambda: False, lambda: False, 1)
    assert "audio service type" in result.declarations and "matrix encoding" not in result.declarations
    assert "downmix" in result.declarations


def _surround(tmp_path, codec, layout="5.1(side)", channels=6):
    """Three seconds of sound: AC-3 (its decoder gives float32) or 32-bit PCM, silent for its first half second (so
    float32 holds the first samples and not the later ones)."""
    path = tmp_path / f"sound-{codec}.mka"
    signals = "|".join(f"if(lt(t\\,0.5)\\,0\\,0.1*sin(2*PI*{300 + 75 * i}*t))" for i in range(channels))
    execute("-f", "lavfi", "-i", f"aevalsrc={signals}:s=48000:d=3:c={layout}", "-c:a", codec, "-y", str(path))
    return media_version(str(path), 3000, "{}")


def _stored_chunks(item, start, end, chunk_samples, around=None):
    from media_preview_generator.reprise.media import native_audio_chunks

    with native_audio_chunks(
        item, 0, start, end, lambda: False, lambda: False, 1, chunk_samples=chunk_samples, to_end=True, around=around
    ) as reader:
        chunks = list(reader)
    assert reader.declarations is not None
    return [
        (
            chunk.data.tobytes(),
            chunk.data.dtype.str,
            chunk.data.shape,
            chunk.data.flags.writeable,
            chunk.data.flags.c_contiguous,
            chunk.sample_rate,
            chunk.channel_layout,
            chunk.channel_ids,
            chunk.support_start_ms,
            chunk.support_end_ms,
        )
        for chunk in chunks
    ]


def _count_decodes(monkeypatch):
    from media_preview_generator.reprise import media

    decodes = []
    original = media._native_audio_stream

    def counted(*args):
        decodes.append((args[2], args[3]))
        return original(*args)

    monkeypatch.setattr(media, "_native_audio_stream", counted)
    return decodes


# Windows inside the stretch, at the sound's start and past its end, on chunks of other sizes than the stretch's own.
STORED_WINDOWS = [(0, 1000, 4800), (125, 1125, 4800), (Fraction(1, 3), Fraction(4501, 3), 7000), (2500, 4000, 4800)]


@pytest.mark.parametrize(
    "codec,layout,channels,kept", [("ac3", "5.1(side)", 6, "<f4"), ("pcm_s32le", "stereo", 2, "<f8")]
)
def test_reads_inside_a_kept_stretch_get_exactly_what_their_own_decode_gives(
    tmp_path, monkeypatch, codec, layout, channels, kept
):
    """While an analysis runs, one decode of a stretch serves every read inside it: the same samples, bit for bit,
    cut at the same boundaries, in chunks of the same sizes with the same supports, the cut at the sound's end too.
    Float32 holds what a lossy decoder gives exactly; a 32-bit track is kept as float64 once a sample needs it."""
    import numpy as np

    from media_preview_generator.reprise import media

    item = _surround(tmp_path, codec, layout, channels)
    direct = [_stored_chunks(item, *window) for window in STORED_WINDOWS]
    decodes = _count_decodes(monkeypatch)
    monkeypatch.setattr(media, "_AUDIO_REGION_CHUNK", 4800)  # the stretch's own chunks: float64 needed midway
    with media.audio_regions():
        stored = [_stored_chunks(item, *window, around=(0, 4000)) for window in STORED_WINDOWS]
        sound = media.native_audio_pcm(
            item, 0, 125, 1125, lambda: False, lambda: False, 1, to_end=True, around=(0, 4000)
        )
        (region,) = media._audio_regions.kept
        assert region.dtype.str == kept
    assert stored == direct
    assert decodes == [(0, 4000)]
    expected = np.concatenate([np.frombuffer(chunk[0]).reshape(-1, channels) for chunk in direct[1]])
    assert np.array_equal(sound.data, expected) and not sound.data.flags.writeable
    assert sound.support_start_ms == 125 and sound.support_end_ms == 1125 and sound.declarations is not None
    assert region.file.closed and not media._audio_regions.kept and not media._audio_regions.settled


def test_a_read_no_kept_stretch_holds_decodes_itself(tmp_path, monkeypatch):
    """Outside an analysis, past its stretch, or with a stretch that could not be decoded, a read decodes itself: the
    stretch is not decoded again for every read that names it."""
    from media_preview_generator.reprise import media

    item = _surround(tmp_path, "ac3")
    window = (125, 1125, 4800)
    direct = _stored_chunks(item, *window)
    decodes = _count_decodes(monkeypatch)
    assert _stored_chunks(item, *window, around=(0, 4000)) == direct
    assert decodes == [(125, 1125)]
    decodes.clear()
    with media.audio_regions():
        assert _stored_chunks(item, *window, around=(0, 1000)) == direct
    assert decodes == [(0, 1000), (125, 1125)]
    decodes.clear()
    attempts = []

    def failing(*args):
        attempts.append(args)
        raise media.DecodeError("Native audio does not continuously cover the window")

    monkeypatch.setattr(media, "_decode_region", failing)
    with media.audio_regions():
        assert _stored_chunks(item, *window, around=(0, 4000)) == direct
        assert _stored_chunks(item, *window, around=(0, 4000)) == direct
    assert len(attempts) == 1 and decodes == [(125, 1125), (125, 1125)]


def test_reads_waiting_on_a_stretch_being_decoded_share_that_decode(tmp_path, monkeypatch):
    """Two searches reading inside one stretch at once decode it once: the second waits for the first's decode."""
    import threading

    from media_preview_generator.reprise import media

    item = _surround(tmp_path, "ac3")
    windows = [(125, 1125, 4800), (1500, 2500, 4800)]
    direct = [_stored_chunks(item, *window) for window in windows]
    decodes = _count_decodes(monkeypatch)
    started, release = threading.Event(), threading.Event()
    original = media._decode_region

    def held(*args):
        started.set()
        assert release.wait(30)
        return original(*args)

    monkeypatch.setattr(media, "_decode_region", held)
    results = {}

    def read(index):
        results[index] = _stored_chunks(item, *windows[index], around=(0, 4000))

    with media.audio_regions():
        first = threading.Thread(target=read, args=(0,))
        first.start()
        assert started.wait(30)
        second = threading.Thread(target=read, args=(1,))
        second.start()
        second.join(0.3)
        assert second.is_alive()  # waiting on the first one's decode
        release.set()
        first.join(30)
        second.join(30)
    assert results == {0: direct[0], 1: direct[1]}
    assert decodes == [(0, 4000)]


def test_a_decoder_hands_its_frames_over_in_large_parts(monkeypatch):
    """Each part costs the reader several turns at a busy interpreter: 64 KB parts made an analysis crawl."""
    import fcntl

    from media_preview_generator.reprise import media

    asked = []
    with subprocess.Popen(["true"], stdout=subprocess.PIPE) as decoder:

        def refuse(pipe, command, size):
            asked.append((pipe, command, size))
            raise PermissionError("this user holds as much pipe memory as it may")

        monkeypatch.setattr(fcntl, "fcntl", refuse)
        media._widen(decoder.stdout)  # and the pipe stays as it is
        assert asked == [(decoder.stdout.fileno(), fcntl.F_SETPIPE_SZ, 1024 * 1024)]
