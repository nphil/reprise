"""Fitted pictures: one footage, framed or graded a little differently in two files.

Two encodes of one episode often differ in more than codec: one is shifted a few pixels or scaled a percent or two
(another crop of the broadcast frame, another overscan), and one is brighter, flatter or less saturated (another
transfer or grading). The strict comparison (``canonical.regions`` and ``recurrence.picture_excess``) refuses those
pairs: nothing there moves or regrades a picture.

This module measures such a difference once per pair of files, from a few instants of footage the sound already says
is shared, as a ``Fit``: where the target's picture lies in the reference's frame (a shift and a scale per axis, from
the frames' own luma edge profiles, inside each frame's content: black bars are left out) and the straight line
(gain and offset, per plane) that maps the reference's code values onto the target's. The fit is only a proposal. It is
applied to every frame of the stretch and each pair is then judged by the same limits as ever, so a fit can make two
frames of one footage agree, and cannot make different footage agree: that needs every frame of a stretch to agree.

Pure numpy on decoded frames; nothing here decides anything about skips (see ``analysis._fitted_support``).
"""

from __future__ import annotations

import functools
import math
from collections.abc import Sequence
from fractions import Fraction
from typing import NamedTuple

import numpy as np

from . import canonical
from . import recurrence as verify
from .verification_profile import PROFILE_SPEC

FIT = PROFILE_SPEC["fitted_picture"]
SCALE_SPAN = float(Fraction(FIT["scale_span"]))
SHIFT_SPAN = float(Fraction(FIT["shift_span"]))
PROFILE_MARGIN = float(Fraction(FIT["profile_margin"]))
INSET = Fraction(FIT["inset"])
MIN_SPREAD = FIT["min_plane_spread"]
GAINS = ((Fraction(FIT["luma_gain"][0]), Fraction(FIT["luma_gain"][1])),) + (
    (Fraction(FIT["chroma_gain"][0]), Fraction(FIT["chroma_gain"][1])),
) * 2
OFFSETS = (FIT["luma_offset"], FIT["chroma_offset"], FIT["chroma_offset"])
ACCEPT_RATIO = verify.NEAR_RATIO
ACCEPT_SHARE = Fraction(FIT["accept_share"])
_DENOMINATOR = 100000  # geometry is kept as exact fractions of the frame, to this resolution


class Axis(NamedTuple):
    """Where the target's picture lies in the reference's along one axis, in fractions of the frame: the target's
    position ``u`` is the reference's ``scale * (u - 1/2) + 1/2 + shift``, for ``u`` from ``low`` to ``high``."""

    scale: Fraction
    shift: Fraction
    low: Fraction
    high: Fraction


class Fit(NamedTuple):
    """The geometry (``x``, ``y``) and colour (per plane ``(gain, offset)``: reference = gain x target + offset) that
    make a reference's pictures the target's."""

    x: Axis
    y: Axis
    colour: tuple[tuple[float, float], ...]

    def describe(self):
        """A short, stable text of the fit for the evidence it supports."""
        return {
            "shift_x": round(float(self.x.shift), 4),
            "shift_y": round(float(self.y.shift), 4),
            "scale_x": round(float(self.x.scale), 4),
            "scale_y": round(float(self.y.scale), 4),
            "colour": [[round(g, 3), round(o, 1)] for g, o in self.colour],
        }


class Sample(NamedTuple):
    """One decoded target frame and the reference frame the clock pairs it with."""

    target: object
    reference: object


def _luma(frame):
    """A frame's luma on the 8-bit scale, as float64 (scaled in place: one array, not two)."""
    luma = canonical.plane_array(frame.planes[0]).astype(np.float64)
    luma *= 2.0 ** (8 - frame.bit_depth)
    return luma


def sample_bytes(sample):
    """The bytes the two decoded frames of ``sample`` hold."""
    return sum(plane.data.nbytes for frame in sample for plane in frame.planes)


def _read(luma):
    """What a fit is measured from in one frame, per axis (columns, then rows): ``(content range, edge profile)``."""
    return tuple((_content(luma, axis), _profile(luma, axis)) for axis in (1, 0))


def _measure(sample):
    """``(target reading, reference reading)`` of one pair (see ``_read``), or None when either frame is dark. A frame's
    luma, which is eight times the size of its picture's bytes, lives only while it is read: holding every pair's at
    once took more than a gigabyte for one fit of full-HD frames."""
    luma = _luma(sample.target)
    if luma.mean() < FIT["dark_level"]:
        return None
    target = _read(luma)
    luma = _luma(sample.reference)
    if luma.mean() < FIT["dark_level"]:
        return None
    return target, _read(luma)


def _content(luma, axis):
    """The first and last index along ``axis`` (1: columns, 0: rows) that are not part of a black bar at the frame's
    edge, as fractions of its size (None when the whole frame is dark). A bar is a run of rows or columns, from the
    edge, that are nearly black and flat."""
    other = 1 - axis
    mean, spread = luma.mean(axis=other), luma.std(axis=other)
    live = (mean > FIT["bar_level"]) | (spread > FIT["bar_spread"])
    where = np.flatnonzero(live)
    if not len(where):
        return None
    return where[0] / len(live), (where[-1] + 1) / len(live)


def _profile(luma, axis):
    """How the luma changes along ``axis``: the differences of its mean over the other axis, lightly smoothed."""
    totals = luma.mean(axis=1 - axis)
    totals = np.convolve(np.pad(totals, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid")
    return np.diff(totals)


def _fit_axis(pairs):
    """The scale and shift of one axis that line up every pair's profiles best (``pairs``: ``(target profile,
    reference profile, target's content range, reference's content range)``); None when no pair has structure.

    The reference's profile is read at ``scale * (u - 1/2) + 1/2 + shift`` for the target's positions ``u``. A pair's
    error is the mean absolute difference of the two profiles on the positions both frames have content at, each
    scaled to the same total (a brighter or flatter encode scales its edges, it does not move them). The best is found
    on a coarse grid and then on a finer one around it."""
    usable = []
    for target, reference, (t_low, t_high), (r_low, r_high) in pairs:
        energy = float(np.abs(target).sum())
        if energy <= FIT["min_structure"] * len(target):
            continue
        u = (np.arange(len(target)) + 0.5) / len(target)
        keep = (u >= max(PROFILE_MARGIN, t_low + 0.01)) & (u <= min(1 - PROFILE_MARGIN, t_high - 0.01))
        if keep.sum() < 0.5 * len(target):
            continue
        usable.append(
            (u[keep], target[keep], reference, (np.arange(len(reference)) + 0.5) / len(reference), r_low, r_high)
        )
    if not usable:
        return None

    def cost(scales, shifts):
        total = np.zeros((len(scales), len(shifts)))
        for u, want, reference, positions, r_low, r_high in usable:
            for i, scale in enumerate(scales):
                at = scale * (u[None, :] - 0.5) + 0.5 + shifts[:, None]
                inside = (at > r_low + 0.01) & (at < r_high - 0.01)
                got = np.interp(at.ravel(), positions, reference).reshape(at.shape)
                count = inside.sum(axis=1)
                got_energy = (np.abs(got) * inside).sum(axis=1)
                gain = np.where(
                    got_energy > 0, (np.abs(want)[None, :] * inside).sum(axis=1) / np.maximum(got_energy, 1e-9), 0
                )
                error = (np.abs(got * gain[:, None] - want[None, :]) * inside).sum(axis=1) / np.maximum(count, 1)
                scale_energy = np.abs(want).mean()
                total[i] += np.where(count > 0.7 * len(u), error / scale_energy, 1e6)
        return total

    scales = np.arange(1 - SCALE_SPAN, 1 + SCALE_SPAN + 1e-9, 0.004)
    shifts = np.arange(-SHIFT_SPAN, SHIFT_SPAN + 1e-9, 0.002)
    total = cost(scales, shifts)
    i, j = np.unravel_index(int(np.argmin(total)), total.shape)
    scales = scales[i] + np.arange(-0.004, 0.004 + 1e-9, 0.0005)
    shifts = shifts[j] + np.arange(-0.003, 0.003 + 1e-9, 0.0002)
    total = cost(scales, shifts)
    i, j = np.unravel_index(int(np.argmin(total)), total.shape)
    if total[i, j] >= 1e5:
        return None
    return float(scales[i]), float(shifts[j])


def _exact(value):
    return Fraction(value).limit_denominator(_DENOMINATOR)


def _axis(scale, shift, target, reference):
    """The axis for the fitted ``scale`` and ``shift``: the target range (inside the target's content and the
    inset) whose image lies inside the reference's content, as exact fractions. None when nothing is left."""
    scale, shift = _exact(scale), _exact(shift)
    t_low, t_high = (_exact(x) for x in target)
    r_low, r_high = (_exact(x) for x in reference)
    low, high = max(INSET, t_low + INSET / 2), min(1 - INSET, t_high - INSET / 2)
    half = Fraction(1, 2)
    low = max(low, (r_low + INSET / 2 - half - shift) / scale + half)
    high = min(high, (r_high - INSET / 2 - half - shift) / scale + half)
    if high - low < Fraction(1, 2):
        return None
    return Axis(scale, shift, low, high)


def _image(axis, size):
    """The reference rectangle (start and length, in its samples) that is ``axis``'s target range."""
    half = Fraction(1, 2)
    return (axis.scale * (axis.low - half) + half + axis.shift) * size, axis.scale * (axis.high - axis.low) * size


def regions(fit, target, reference):
    """The regions of a target frame and a reference frame that show the same part of the footage under ``fit``: the
    target's rectangle and its image in the reference, on one grid."""
    return _regions(fit, target.width, target.height, target.sample_aspect_ratio, reference.width, reference.height)


@functools.lru_cache(maxsize=64)
def _regions(fit, width, height, aspect, other_width, other_height):
    left, region_width = fit.x.low * width, (fit.x.high - fit.x.low) * width
    top, region_height = fit.y.low * height, (fit.y.high - fit.y.low) * height
    other_left, other_region_width = _image(fit.x, other_width)
    other_top, other_region_height = _image(fit.y, other_height)
    rows, columns = (math.floor(n) for n in canonical.grid(region_width, region_height, aspect))
    return (
        canonical.Region(left, top, region_width, region_height, rows, columns),
        canonical.Region(other_left, other_top, other_region_width, other_region_height, rows, columns),
    )


def compensate(picture, fit):
    """A reference picture with the fit's colour taken out: what it would show if graded like the target."""
    return canonical.Picture(
        *[
            ((plane.astype(np.float64) - offset) / gain).astype(np.float32)
            for plane, (gain, offset) in zip(picture, fit.colour, strict=True)
        ]
    )


def _colour(pairs):
    """Per plane the line ``reference = gain x target + offset`` through all the cells of ``pairs`` (their pictures on
    one grid), refitted once without the cells that sit far from it (moving figures, text). Identity for a plane
    whose target cells hardly vary; None when a plane's line is not one a regrade would make."""
    found = []
    for number in range(3):
        x = np.concatenate([a[number].astype(np.float64).ravel() for a, _ in pairs])
        y = np.concatenate([b[number].astype(np.float64).ravel() for _, b in pairs])
        if x.std() < MIN_SPREAD:
            found.append((1.0, 0.0))
            continue
        keep = np.ones(len(x), bool)
        for _ in range(2):
            gain, offset = np.polyfit(x[keep], y[keep], 1)
            residual = y - (gain * x + offset)
            keep = np.abs(residual) <= 2.5 * max(residual[keep].std(), 0.5)
        low, high = GAINS[number]
        if not (float(low) <= gain <= float(high)) or abs(offset) > OFFSETS[number]:
            return None
        found.append((float(gain), float(offset)))
    return tuple(found)


def estimate(samples: Sequence[Sample]):
    """The ``Fit`` that makes the reference frames of ``samples`` the target frames (see the module doc), or None when
    there is none the profile accepts: no structure to line up, a shift or scale beyond the profile's span, a colour
    line a regrade would not make, or fewer than ``accept_share`` of the sample pairs within ``near_ratio`` of
    agreeing under the fit."""
    usable = []
    for sample in samples:
        measured = _measure(sample)
        if measured is not None:
            usable.append((sample, *measured))
    if len(usable) < FIT["min_pairs"]:
        return None
    fits, bounds = [], []
    for number in range(2):  # the columns, then the rows (see ``_read``)
        content = [(mine[number][0], theirs[number][0]) for _, mine, theirs in usable]
        keep = [(i, c) for i, c in enumerate(content) if c[0] is not None and c[1] is not None]
        if len(keep) < FIT["min_pairs"]:
            return None
        both = tuple(tuple(np.median([c[side][k] for _, c in keep]) for k in (0, 1)) for side in (0, 1))
        found = _fit_axis([(usable[i][1][number][1], usable[i][2][number][1], c[0], c[1]) for i, c in keep])
        if found is None:
            return None
        fits.append(found)
        bounds.append(both)
    x, y = (_axis(*found, *both) for found, both in zip(fits, bounds, strict=True))
    if x is None or y is None:
        return None
    fit = Fit(x, y, ((1.0, 0.0),) * 3)
    try:
        pictures = []
        for sample, _, _ in usable:
            region, other = regions(fit, sample.target, sample.reference)
            pictures.append((canonical.picture(sample.target, region), canonical.picture(sample.reference, other)))
        colour = _colour(pictures)
        if colour is None:
            return None
        fit = fit._replace(colour=colour)
        agree = sum(verify.picture_excess(a, compensate(b, fit)) <= ACCEPT_RATIO for a, b in pictures)
    except ValueError:
        return None
    if agree < math.ceil(ACCEPT_SHARE * len(pictures)):
        return None
    return fit


def _coarse(frame):
    """A frame's luma as a small standardised grid: what two encodes of one picture share whatever their grading."""
    luma = _luma(frame)
    rows, columns = (luma.shape[0] // 16) * 16, (luma.shape[1] // 16) * 16
    grid = luma[:rows, :columns].reshape(16, rows // 16, 16, columns // 16).mean(axis=(1, 3))
    return (grid - grid.mean()) / max(grid.std(), 1e-6)


def closest(frame, candidates):
    """The candidate that looks most like ``frame``: a target frame can have several reference frames to pair with
    when the files' cadences differ, and the fit is measured from the right one."""
    mine = _coarse(frame)
    return min(candidates, key=lambda other: float(np.abs(_coarse(other) - mine).mean()))
