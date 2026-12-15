"""Fitted pictures: footage shifted, cropped, scaled or graded differently in two files still matches, other footage
never does. Synthetic scenes of rectangles stand in for cartoon frames; every number is deterministic."""

from fractions import Fraction

import numpy as np
import pytest

from media_preview_generator.reprise import canonical, media, recurrence, registration

WIDTH, HEIGHT = 640, 480


def scene(seed, height=HEIGHT + 120, width=WIDTH + 160):
    """A master picture with edges at many places and scales (the frames below are windows of it), as three planes
    of 8-bit limited-range code values: luma, then the two colour planes at half the size."""
    rng = np.random.default_rng(seed)
    planes = []
    for plane_height, plane_width, base in (
        (height, width, 90),
        (height // 2, width // 2, 128),
        (height // 2, width // 2, 128),
    ):
        plane = np.full((plane_height, plane_width), float(base))
        for _ in range(70):
            h = int(rng.integers(plane_height // 12, plane_height // 3))
            w = int(rng.integers(plane_width // 12, plane_width // 3))
            top, left = int(rng.integers(0, plane_height - h)), int(rng.integers(0, plane_width - w))
            plane[top : top + h, left : left + w] += rng.integers(-60, 61) if base == 90 else rng.integers(-25, 26)
        planes.append(np.clip(plane, 16, 235))
    return planes


def native(planes, pts=0):
    arrays = [np.round(p).astype(np.uint8) for p in planes]
    frame_planes = tuple(
        media.NativePlane(memoryview(a.tobytes()), a.shape[1], a.shape[0], a.shape[1], 1) for a in arrays
    )
    height, width = arrays[0].shape
    return media.NativeFrame(
        Fraction(pts),
        frame_planes,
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


def window(
    master, left=80, top=60, width=WIDTH, height=HEIGHT, scale=1.0, gain=(1.0, 1.0, 1.0), offset=(0.0, 0.0, 0.0)
):
    """The frame showing ``width`` x ``height`` of ``master`` from ``left``, ``top`` (scaled about its centre by
    ``scale``: above 1 shows less of the scene) and graded by ``gain`` and ``offset`` per plane."""
    out = []
    for index, plane in enumerate(master):
        k = 1 if index == 0 else 2
        w, h = width // k, height // k
        xs = (left / k) + (np.arange(w) + 0.5 - w / 2) / scale + w / 2 - 0.5
        ys = (top / k) + (np.arange(h) + 0.5 - h / 2) / scale + h / 2 - 0.5
        rows = np.stack([np.interp(xs, np.arange(plane.shape[1]), r) for r in plane[: plane.shape[0]]])
        values = np.stack([np.interp(ys, np.arange(plane.shape[0]), rows[:, c]) for c in range(rows.shape[1])], axis=1)
        out.append(np.clip(values * gain[index] + offset[index], 0, 255))
    return out


def pairs(target_view, reference_view, count=4):
    found = []
    for seed in range(1, count + 1):
        master = scene(seed)
        found.append(registration.Sample(native(target_view(master)), native(reference_view(master))))
    return found


def excess_under(fit, sample):
    region, other = registration.regions(fit, sample.target, sample.reference)
    a = canonical.picture(sample.target, region)
    b = registration.compensate(canonical.picture(sample.reference, other), fit)
    return recurrence.picture_excess(a, b)


def strict_excess(sample):
    framing = canonical.regions((WIDTH, HEIGHT, Fraction(1)), (WIDTH, HEIGHT, Fraction(1)))
    region, other = canonical.registered(framing, sample.target, sample.reference)
    return recurrence.picture_excess(
        canonical.picture(sample.target, region), canonical.picture(sample.reference, other)
    )


def plain(master):
    return window(master)


def test_identical_pictures_fit_with_no_movement_and_no_regrade():
    found = pairs(plain, plain)
    fit = registration.estimate(found)
    assert fit is not None
    assert abs(float(fit.x.shift)) < 0.003 and abs(float(fit.y.shift)) < 0.003
    assert abs(float(fit.x.scale) - 1) < 0.004
    assert all(abs(gain - 1) < 0.02 and abs(offset) < 2 for gain, offset in fit.colour)


@pytest.mark.parametrize("shift_px", [6, 14, -10])
def test_a_shifted_picture_is_found_and_then_agrees_where_the_strict_comparison_does_not(shift_px):
    found = pairs(plain, lambda m: window(m, left=80 + shift_px))
    assert all(strict_excess(sample) > recurrence.NEAR_RATIO for sample in found)
    fit = registration.estimate(found)
    assert fit is not None
    assert abs(float(fit.x.shift) * WIDTH + shift_px) < 1.5
    assert all(excess_under(fit, sample) <= 1 for sample in found)


def test_a_vertical_shift_and_a_scale_are_found():
    found = pairs(plain, lambda m: window(m, left=84, top=55, scale=1.03))
    fit = registration.estimate(found)
    assert fit is not None
    assert abs(float(fit.x.scale) - 1.03) < 0.01
    assert all(excess_under(fit, sample) <= 1 for sample in found)


def test_a_picture_with_black_bars_is_compared_inside_them():
    def barred(master):
        planes = window(master)
        planes[0][:40], planes[0][-40:] = 16, 16
        planes[0][:, :30], planes[0][:, -30:] = 16, 16
        return planes

    found = pairs(plain, barred)
    fit = registration.estimate(found)
    assert fit is not None
    assert fit.y.low >= Fraction(40, HEIGHT) and fit.x.low >= Fraction(30, WIDTH)
    assert all(excess_under(fit, sample) <= 1 for sample in found)


def test_a_regraded_picture_agrees_after_its_colour_is_fitted():
    found = pairs(plain, lambda m: window(m, left=83, gain=(0.94, 1.15, 0.8), offset=(4.0, -20.0, 18.0)))
    assert all(strict_excess(sample) > recurrence.NEAR_RATIO for sample in found)
    fit = registration.estimate(found)
    assert fit is not None
    assert all(excess_under(fit, sample) <= 1 for sample in found)


def test_other_footage_has_no_fit():
    other = [
        registration.Sample(native(window(scene(seed))), native(window(scene(seed + 50), left=84)))
        for seed in range(1, 5)
    ]
    assert registration.estimate(other) is None


def test_a_fit_cannot_make_other_footage_agree():
    found = pairs(plain, lambda m: window(m, left=85))
    fit = registration.estimate(found)
    assert fit is not None
    different = registration.Sample(native(window(scene(21))), native(window(scene(22), left=85)))
    assert excess_under(fit, different) > recurrence.NEAR_RATIO


def test_a_shift_beyond_what_a_re_framing_makes_is_not_fitted():
    found = pairs(plain, lambda m: window(m, left=80 + int(WIDTH * 0.09)))
    assert registration.estimate(found) is None


def test_flat_frames_have_no_fit():
    picture = [np.full((HEIGHT, WIDTH), 120.0)] + [np.full((HEIGHT // 2, WIDTH // 2), 128.0)] * 2
    flat = [registration.Sample(native(picture), native(picture)) for _ in range(4)]
    assert registration.estimate(flat) is None
