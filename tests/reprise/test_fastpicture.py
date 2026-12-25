"""The compiled picture code gives the bytes numpy gives, for every kind of frame and framing a comparison meets."""

import ctypes
import shutil
import subprocess
from fractions import Fraction

import numpy as np
import pytest

from media_preview_generator.reprise import canonical, fastpicture, media, recurrence

pytestmark = pytest.mark.skipif(shutil.which("cc") is None, reason="needs a C compiler")


@pytest.fixture(scope="module")
def compiled(tmp_path_factory):
    return fastpicture.load(fastpicture.build(tmp_path_factory.mktemp("native") / "libpicture.so"))


@pytest.fixture
def both(monkeypatch, compiled):
    """Runs a call with the compiled code and with numpy; numpy is made to fail in the first run, so a silent fallback
    cannot pass for equality."""
    assert compiled is not None

    def run(call):
        def used(*_args, **_kwargs):
            raise AssertionError("numpy was used where the compiled code should be")

        with monkeypatch.context() as patch:
            patch.setattr(fastpicture, "library", compiled)
            patch.setattr(canonical, "_area_means", used)
            patch.setattr(recurrence, "_plane_metrics", used)
            fast = call()
        with monkeypatch.context() as patch:
            patch.setattr(fastpicture, "library", None)
            return fast, call()

    return run


def frame(rng, width, height, *, depth=8, chroma=(2, 2), color_range="tv", padding=0, noise=True):
    size = 1 if depth == 8 else 2
    planes = []
    for across, down in ((1, 1), chroma, chroma):
        w, h = -(-width // across), -(-height // down)
        stride = (w + padding) * size
        rows = rng.integers(0, 1 << depth, (h, w + padding)) if noise else np.full((h, w + padding), 1 << (depth - 1))
        data = rows.astype("u1" if size == 1 else "<u2").tobytes()
        planes.append(media.NativePlane(memoryview(data), w, h, stride, size))
    return media.NativeFrame(
        *(Fraction(0), tuple(planes), width, height, "test", depth, color_range),
        *("unknown", "unknown", "unknown", "left"),
        sample_aspect_ratio=Fraction(1),
        interpretation_flags=(),
    )


def same(pictures):
    fast, slow = pictures
    for a, b in zip(fast, slow, strict=True):
        assert a.dtype == b.dtype and a.shape == b.shape and a.tobytes() == b.tobytes()


@pytest.mark.parametrize("size", [(1920, 1080), (1918, 1078), (3840, 2160), (1280, 720), (720, 480), (853, 481)])
@pytest.mark.parametrize("depth", [8, 10])
@pytest.mark.parametrize("color_range", ["tv", "pc"])
def test_a_frame_is_the_same_picture(both, size, depth, color_range):
    made = frame(np.random.default_rng(1), *size, depth=depth, color_range=color_range, padding=depth)
    same(both(lambda: canonical.picture(made)))


def test_a_fitted_region_is_the_same_picture(both):
    """Regions cut anywhere, as a measured fit gives them: cells of a fraction of a sample up to many samples."""
    rng = np.random.default_rng(2)
    for _ in range(60):
        width, height = int(rng.integers(320, 2200)), int(rng.integers(240, 1300))
        chroma = [(2, 2), (2, 1), (1, 1)][rng.integers(3)]
        made = frame(rng, width, height, depth=int(rng.choice([8, 10, 12])), chroma=chroma, color_range="pc")
        left, top = (Fraction(int(rng.integers(0, 40000)), 999) for _ in range(2))
        wide, tall = (Fraction(int(rng.integers(500, 1000)), 1000) * (n - 41) for n in (width, height))
        rows, columns = int(rng.integers(20, min(271, int(tall)))), int(rng.integers(20, min(481, int(wide))))
        region = canonical.Region(left, top, wide, tall, rows, columns)
        same(both(lambda made=made, region=region: canonical.picture(made, region)))


def test_a_region_that_ends_with_the_frame(both):
    made = frame(np.random.default_rng(3), 1921, 1081)
    for region in (
        canonical.Region(0, 0, 1921, 1081, 31, 31),
        canonical.Region(0, 0, 1921, 1081, 271, 481),
        canonical.Region(Fraction(1, 3), Fraction(1, 7), 1920, 1080, 270, 480),
    ):
        same(both(lambda region=region: canonical.picture(made, region)))


def test_very_tall_cells_are_left_to_numpy(monkeypatch, compiled):
    made = frame(np.random.default_rng(4), 640, 1400)
    region = canonical.Region(0, Fraction(1, 3), 640, 1390, 8, 40)
    monkeypatch.setattr(fastpicture, "library", None)
    slow = canonical.picture(made, region)
    monkeypatch.setattr(fastpicture, "library", compiled)
    same((canonical.picture(made, region), slow))


def test_two_pictures_are_as_far_apart(both):
    """Noise of every strength, a patch, an even shift: each metric decides some of the pairs, on both sides of the
    limits, and the number is the same where the work stopped early too."""
    rng = np.random.default_rng(5)
    seen = []
    for number in range(150):
        shape = (266, 476) if number % 3 else (int(rng.integers(64, 271)), int(rng.integers(64, 481)))
        half = tuple(-(-n // 2) for n in shape)
        planes = [rng.uniform(16, 235, s).astype(np.float32) for s in (shape, half, half)]
        others = [p + rng.normal(0, rng.uniform(0, 6), p.shape).astype(np.float32) for p in planes]
        if number % 4 == 1:
            y, x, n = int(rng.integers(0, 30)), int(rng.integers(0, 30)), int(rng.integers(1, 30))
            others[number % 3][y : y + n, x : x + n] += np.float32(rng.uniform(-40, 40))
        if number % 4 == 2:
            others[number % 3] += np.float32(rng.uniform(-8, 8))
        fast, slow = both(lambda a=planes, b=others: recurrence.picture_excess(a, b))
        assert fast == slow
        seen.append(slow)
    assert min(seen) < 1 < max(seen) and any(1 < s <= 2 for s in seen)


def test_a_picture_has_the_same_hints(both, monkeypatch):
    """The tile means and the spread that say where a frame may recur, for pictures of real frames and odd shapes."""
    rng = np.random.default_rng(8)
    for number in range(40):
        size = (1920, 1080) if number % 2 else (int(rng.integers(64, 700)), int(rng.integers(64, 500)))
        with monkeypatch.context() as patch:
            patch.setattr(fastpicture, "library", None)
            picture = canonical.picture(frame(rng, *size, depth=10 if number % 3 else 8, noise=number % 5 != 4))
        fast, slow = both(lambda p=picture: (recurrence.descriptor(p), recurrence.spatial_information(p)))
        assert fast[0].dtype == slow[0].dtype and fast[0].tobytes() == slow[0].tobytes()
        assert fast[1] == slow[1]


def test_values_whose_sum_is_not_exact_are_left_to_numpy(compiled):
    plane = np.full((40, 40), 20, dtype=np.float32)
    plane[3, 3] = 1e-7
    found, means = ctypes.c_double(), np.empty(16, dtype=np.float32)
    assert compiled.reprise_deviation(plane.ctypes.data, 40, 40, ctypes.byref(found))
    assert compiled.reprise_tiles(plane.ctypes.data, 40, 40, means.ctypes.data)


def test_small_and_transposed_planes(compiled, monkeypatch):
    rng = np.random.default_rng(6)
    small = [rng.uniform(16, 235, s).astype(np.float32) for s in ((40, 60), (20, 30), (20, 30))]
    other = [p + np.float32(1) for p in small]
    monkeypatch.setattr(fastpicture, "library", None)
    slow = recurrence.picture_excess(small, other)
    monkeypatch.setattr(fastpicture, "library", compiled)
    assert recurrence.picture_excess(small, other) == slow
    large = [rng.uniform(16, 235, (64, 90)).astype(np.float32) for _ in range(3)]
    near = [p + np.float32(3) for p in large]
    turned = recurrence.picture_excess([p.T for p in large], [p.T for p in near])
    monkeypatch.setattr(fastpicture, "library", None)
    assert turned == recurrence.picture_excess([p.T for p in large], [p.T for p in near])


def test_without_the_library_numpy_answers(monkeypatch, tmp_path):
    assert fastpicture.load(tmp_path / "missing.so") is None
    (tmp_path / "broken.so").write_bytes(b"not a library")
    assert fastpicture.load(tmp_path / "broken.so") is None
    monkeypatch.setenv(fastpicture.KILL_SWITCH, "0")
    assert fastpicture.load() is None
    monkeypatch.setenv("CC", "false")
    with pytest.raises(subprocess.CalledProcessError):
        fastpicture.build(tmp_path / "x.so")
