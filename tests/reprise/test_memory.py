"""An analysis stays inside the container's memory: a fit holds one frame's working arrays at a time, only a few fits
run at once and each takes a bounded share of frames, and an analysis that finds the container nearly out of memory
stops with a plain reason instead of the kernel stopping the whole app."""

import threading
import tracemalloc
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

from media_preview_generator.reprise import analysis, container_limits, media, memory, registration

GIB = 1024**3


@pytest.fixture(autouse=True)
def fresh_memory_state():
    """Nothing asked of the cgroup or reported before the test."""
    memory._state.update({"asked": 0.0, "share": 0.0, "relieved": -1.0, "reported": -memory._REPORT_EVERY_S})
    yield


@pytest.fixture
def cgroup(tmp_path, monkeypatch):
    """A cgroup v2 directory the container reads its memory from: ``set(limit, anon, swap)`` writes its files."""
    monkeypatch.setattr(container_limits, "_CGROUP", str(tmp_path))

    def set(limit, anon, swap=0):  # noqa: A001
        (tmp_path / "memory.max").write_text("max" if limit is None else str(limit))
        (tmp_path / "memory.stat").write_text(f"anon {anon}\nfile 123\nkernel 1000\nshmem 5\n")
        (tmp_path / "memory.swap.current").write_text(str(swap))

    return SimpleNamespace(set=set, path=tmp_path)


def test_the_container_memory_is_what_its_programs_hold_in_memory_and_in_swap(cgroup):
    cgroup.set(6 * GIB, anon=2 * GIB, swap=GIB)

    assert container_limits.memory_limit() == 6 * GIB
    assert container_limits.memory_in_use() == 3 * GIB + 1000  # the page cache ("file") is not counted


def test_a_container_without_a_limit_has_none(cgroup):
    cgroup.set(None, anon=GIB)
    assert container_limits.memory_limit() is None
    (cgroup.path / "memory.max").unlink()
    (cgroup.path / "memory").mkdir()
    (cgroup.path / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712")  # cgroup v1's "none"
    assert container_limits.memory_limit() is None


def test_cgroup_v1_is_read_too(cgroup):
    (cgroup.path / "memory").mkdir()
    (cgroup.path / "memory" / "memory.limit_in_bytes").write_text(str(4 * GIB))
    (cgroup.path / "memory" / "memory.stat").write_text(f"cache 99\nrss {GIB}\nswap {GIB // 2}\n")

    assert container_limits.memory_limit() == 4 * GIB
    assert container_limits.memory_in_use() == GIB + GIB // 2


def tick():
    """A clock that is a minute further every time it is read, so no answer of the cgroup is reused."""
    now = [100.0]

    def clock():
        now[0] += 60
        return now[0]

    return clock


def test_an_analysis_below_the_line_goes_on(cgroup):
    cgroup.set(6 * GIB, anon=3 * GIB)
    memory.check(clock=tick())


def test_an_analysis_over_the_line_stops_with_a_plain_reason(cgroup):
    cgroup.set(6 * GIB, anon=int(5.6 * GIB))

    with pytest.raises(memory.MemoryLimit) as stopped:
        memory.check(clock=tick())

    text = str(stopped.value)
    assert "nearly out of memory (5.6 of 6.0 GB in use)" in text
    assert "keeps the app and the others running" in text


def test_memory_in_swap_counts_as_held(cgroup):
    """The container's memory limit does not stop a program that has swap: it swaps, for hours, until the host's
    swap is full. What is in swap is held all the same."""
    cgroup.set(6 * GIB, anon=2 * GIB, swap=4 * GIB)

    with pytest.raises(memory.MemoryLimit):
        memory.check(clock=tick())


def test_memory_the_app_only_holds_is_given_back_before_an_analysis_stops(cgroup, monkeypatch):
    cgroup.set(6 * GIB, anon=int(5.6 * GIB))
    trims = []
    monkeypatch.setattr(memory, "trim", lambda: trims.append(cgroup.set(6 * GIB, anon=2 * GIB)))

    memory.check(clock=tick())

    assert len(trims) == 1


def test_a_container_without_a_limit_is_never_stopped(cgroup):
    cgroup.set(None, anon=100 * GIB)
    memory.check(clock=tick())


def test_the_cgroup_is_not_asked_for_every_frame(cgroup):
    cgroup.set(6 * GIB, anon=GIB)
    memory.check(clock=lambda: 1000.0)
    cgroup.set(6 * GIB, anon=int(5.9 * GIB))  # over the line now, but the answer a moment ago is still the answer

    memory.check(clock=lambda: 1000.2)

    with pytest.raises(memory.MemoryLimit):
        memory.check(clock=lambda: 1002.0)


def test_picture_fits_run_a_few_at_a_time(cgroup):
    cgroup.set(6 * GIB, anon=GIB)
    assert memory.fit_slots() == 2
    cgroup.set(16 * GIB, anon=GIB)
    assert memory.fit_slots() == 4
    cgroup.set(GIB, anon=0)
    assert memory.fit_slots() == 1
    cgroup.set(None, anon=0)
    assert memory.fit_slots() == 4

    cgroup.set(6 * GIB, anon=GIB)
    inside, peak, lock = [0], [0], threading.Lock()
    release = threading.Event()

    def fit():
        with memory.fit_slot(lambda: False):
            with lock:
                inside[0] += 1
                peak[0] = max(peak[0], inside[0])
            release.wait(0.3)
            with lock:
                inside[0] -= 1

    threads = [threading.Thread(target=fit) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    assert peak[0] == 2 and inside[0] == 0


def test_a_cancelled_analysis_does_not_wait_for_a_fit_slot(cgroup):
    cgroup.set(GIB, anon=0)  # one slot
    with memory.fit_slot(lambda: False):
        with pytest.raises(media.Cancelled), memory.fit_slot(lambda: True):
            pass
    with memory.fit_slot(lambda: False):  # the slot of the cancelled wait was never taken
        pass


def fake_pair(size):
    plane = SimpleNamespace(data=memoryview(bytes(size // 2)))
    return registration.Sample(SimpleNamespace(planes=(plane,)), SimpleNamespace(planes=(plane,)))


def test_a_fit_takes_instants_until_the_frames_it_holds_are_enough(monkeypatch):
    """Instants after the frames held pass ``FIT_FRAME_BYTES`` are not taken (a 4K, high frame rate file would hold gigabytes
    for one fit), and the frames are freed when the fit is, not when the pass that follows it ends."""
    taken, estimated = [], []
    monkeypatch.setattr(memory, "FIT_FRAME_BYTES", 1000)
    monkeypatch.setattr(analysis, "_fit_instants", lambda missing: [0, 1, 2, 3])
    monkeypatch.setattr(analysis, "_fit_frames", lambda *args, **kwargs: taken.append(args[4]) or [fake_pair(600)])
    monkeypatch.setattr(registration, "estimate", lambda samples: estimated.append(len(samples)) or "fit")

    fit = analysis._measured_fit([], None, None, None, None, None, None, lambda: False, None, 1, None)

    assert fit == "fit"
    assert taken == [0, 1]  # 600 bytes held after the first instant, 1200 after the second
    assert estimated == [1, 2]  # the early check after the first instant, the fit over what was taken


def test_a_fit_with_no_structure_stops_after_the_first_instant(monkeypatch):
    taken = []
    monkeypatch.setattr(analysis, "_fit_instants", lambda missing: [0, 1, 2, 3])
    monkeypatch.setattr(analysis, "_fit_frames", lambda *args, **kwargs: taken.append(args[4]) or [fake_pair(10)])
    monkeypatch.setattr(registration, "estimate", lambda samples: None)

    assert analysis._measured_fit([], None, None, None, None, None, None, lambda: False, None, 1, None) is None
    assert taken == [0]


def frame(seed, width=640, height=480):
    rng = np.random.default_rng(seed)
    arrays = [
        rng.integers(40, 200, size=(height, width), dtype=np.uint8),
        rng.integers(40, 200, size=(height // 2, width // 2), dtype=np.uint8),
        rng.integers(40, 200, size=(height // 2, width // 2), dtype=np.uint8),
    ]
    planes = tuple(media.NativePlane(memoryview(a.tobytes()), a.shape[1], a.shape[0], a.shape[1], 1) for a in arrays)
    return media.NativeFrame(
        Fraction(0),
        planes,
        width,
        height,
        "yuv420p",
        8,
        "tv",
        "unknown",
        "unknown",
        "unknown",
        "left",
        sample_aspect_ratio=Fraction(1),
        interpretation_flags=(),
    )


def peak_of_estimate(count, monkeypatch):
    """The most memory ``registration.estimate`` holds at once over ``count`` pairs, up to the colour fit (which
    works on the small pictures, not the frames, and has its own steady cost)."""
    monkeypatch.setattr(registration, "_colour", lambda pictures: None)
    samples = [registration.Sample(frame(1), frame(2)) for _ in range(count)]
    tracemalloc.start()
    try:
        registration.estimate(samples)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_a_fit_does_not_hold_a_luma_per_pair_while_it_measures(monkeypatch):
    """The working arrays of a fit (a frame's luma as float64, eight times its bytes) lived for every pair at once:
    24 pairs of full-HD frames held more than a gigabyte, for every search that fitted at the same time."""
    luma = 640 * 480 * 8
    held = peak_of_estimate(24, monkeypatch)

    assert held < 24 * luma  # one luma and what measuring it makes, plus the small pictures; it was 48 lumas and more
