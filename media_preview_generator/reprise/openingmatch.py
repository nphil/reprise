"""The exact opening of an episode, from the confirmed openings of other episodes of its season.

An opening plays the same sound and the same pictures in every episode, while the time of day it starts moves by
minutes and an episode may get a shorter or longer version of it. Plex's guess is typically a couple of seconds off at
both ends. The owner's confirmed openings are exact, so the opening of another episode is found by its sound and then
set to its pictures:

* A reference (one confirmed opening) counts for an episode only when nearly all of it sounds alike at one place there,
  with no unlike stretch anywhere in it, its first and last second included. That catches a shorter version, another
  opening and story that only shares the background music.
* Two that match must put both edges at the same place.
* The answer is the nearest reference's own start and end, moved by the lag, then set to the picture: a detailed picture
  just inside each edge must show what the reference shows there. Pictures are compared by shape, never brightness.
  Only the end may differ, on a title card that differs between the references too, and then only at a hard cut.

In doubt there is no answer. Nothing here reads a file or the store: the caller hands over the sound and pictures."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import NamedTuple

import numpy as np

from . import visionmatch as vm

LOGIC = "opening-match-1"  # change it when the rules change: episodes are then looked at again
MIN_OPENING_MS, MAX_OPENING_MS = 4_000, 180_000
AROUND_PLEX_MS = 20_000  # the look at each side of the span Plex holds ...
AROUND_SEASON_MS = 60_000  # ... or, when it holds none, of where the season's confirmed openings sit ...
MAX_WINDOW_MS = 6 * 60_000  # ... but never longer than this
LEAD_MS = 5_000  # an opening may start this much before the file does

SOUND_RATE = 8000  # of the samples handed in
RATE = SOUND_RATE // 2
WINDOW = 256  # samples
HOP = 100  # samples
STEP_MS = 1000 * HOP // RATE
BANDS = np.unique(np.round(np.geomspace(60, 2000, 15) * WINDOW / RATE).astype(int))  # 14 log-spaced pitch bands
ALIKE_FRAMES = 800 // STEP_MS  # compared over this much sound ...
ALIKE_EVERY = 100 // STEP_MS  # ... every this often
ALIKE = 0.33  # correlation above this is the same sound
ALIKE_SHARE = 0.9  # of a reference's opening must be alike
UNLIKE_MS = 1_000  # and no unlike stretch this long may lie in it
TRIES = 3  # best places the sound is looked at closely
APART_MS = 2_000  # ... this far apart
SAME_SPAN_MS = 250  # two references must put both edges this close together

PICTURE_MS = 1_000 // vm.FPS
SHAPE = 0.88  # correlation of two thumbnails above this is the same picture
EDGE_READ_MS = 8_000  # pictures read inside each edge ...
OUT_READ_MS = 1_000  # ... and this much outside it
NEAR_EDGE_MS = 6_000  # a detailed picture must lie this close inside an edge
JUDGED = 8  # detailed pictures nearest an edge: they place it, and ...
JUDGED_SHARE = 0.5  # ... at least this share of them must show the same
SEARCH_MS = 375  # an edge may sit this far (in picture steps) from where the sound puts it
BETTER = 0.1  # the picture moves an edge only when clearly better than leaving it
CUT_MS = 400  # a hard cut this close to an edge stands in for a title card, or for an edge that changes nothing
BESIDE_MS = 420  # the picture must change between this much before an edge and this much after it:
HELD_SHAPE = 0.9  # two detailed pictures more alike in shape than this ...
HELD_MEAN = 12.0  # ... and no further apart in brightness are one shot

Sound = Callable[[int, int], np.ndarray]  # ``lo, hi`` ms: samples at ``SOUND_RATE``
Pictures = Callable[[int, int], vm.Frames]  # ``lo, hi`` ms: thumbnails with their times


class Confirmed(NamedTuple):
    """An opening the owner confirmed, of the season's episode ``episode``."""

    version_id: str
    start_ms: int
    end_ms: int
    duration_ms: int
    episode: int

    @property
    def length_ms(self) -> int:
        return self.end_ms - self.start_ms


class Opening(NamedTuple):
    """What a reference sounds and looks like; picture times are from the opening's start."""

    length_ms: int
    sound: np.ndarray  # one row of band loudness per ``STEP_MS``
    head: vm.Frames
    tail: vm.Frames


class Found(NamedTuple):
    start_ms: int
    end_ms: int


def references(confirmed: Iterable[Confirmed], episode: int, most: int) -> list[Confirmed]:
    """The confirmed openings that can say something about ``episode``, nearest episode first, at most ``most``: one per
    other episode, long enough to be an opening and no longer than one."""
    nearest: list[Confirmed] = []
    seen = {episode}
    for ref in sorted(confirmed, key=lambda r: (abs(r.episode - episode), r.version_id)):
        if ref.episode not in seen and MIN_OPENING_MS <= ref.length_ms <= MAX_OPENING_MS:
            seen.add(ref.episode)
            nearest.append(ref)
    return nearest[:most]


def window(plex: Sequence[int] | None, refs: Sequence[Confirmed], duration_ms: int) -> tuple[int, int] | None:
    """The stretch of an episode looked at: around Plex's opening, or else around where the season's confirmed
    openings sit."""
    if plex:
        lo, hi = plex[0] - AROUND_PLEX_MS, plex[1] + AROUND_PLEX_MS
    elif refs:
        lo = min(r.start_ms for r in refs) - AROUND_SEASON_MS
        hi = max(r.end_ms for r in refs) + AROUND_SEASON_MS
    else:
        return None
    lo = max(0, lo)
    hi = min(hi, duration_ms, lo + MAX_WINDOW_MS)
    return (lo, hi) if hi - lo >= MIN_OPENING_MS else None


def features(samples: np.ndarray) -> np.ndarray:
    """Loudness in the pitch bands every ``STEP_MS``, on a log scale: the same for the same music whatever the mix, the
    level or the encoding did to its waves."""
    half = samples[: len(samples) // 2 * 2].reshape(-1, 2).mean(axis=1, dtype=np.float32)
    if len(half) < WINDOW:
        return np.zeros((0, len(BANDS) - 1), np.float32)
    pieces = np.lib.stride_tricks.sliding_window_view(half, WINDOW)[::HOP] * np.hanning(WINDOW).astype(np.float32)
    power = np.abs(np.fft.rfft(pieces, axis=1)) ** 2
    bands = np.add.reduceat(power[:, : BANDS[-1]], BANDS[:-1], axis=1)
    return np.log(bands + 1e-7 * bands.max() + 1e-12).astype(np.float32)


def read_opening(sound: Sound, pictures: Pictures, ref: Confirmed) -> Opening | None:
    """The sound and edge pictures of a confirmed opening, or None when the file does not give them."""
    if not MIN_OPENING_MS <= ref.length_ms <= MAX_OPENING_MS:
        return None
    heard = features(sound(ref.start_ms, ref.end_ms))
    if len(heard) * STEP_MS < ref.length_ms - UNLIKE_MS:
        return None
    inside = min(EDGE_READ_MS, ref.length_ms)

    def seen(lo: int, hi: int) -> vm.Frames:
        got = pictures(max(0, lo), min(ref.duration_ms, hi))
        return vm.Frames(got.t - ref.start_ms, got.unit, got.mean, got.flat)

    head = seen(ref.start_ms - OUT_READ_MS, ref.start_ms + inside)
    tail = seen(ref.end_ms - inside, ref.end_ms + OUT_READ_MS)
    if len(head) == 0 or len(tail) == 0:
        return None
    return Opening(ref.length_ms, heard, head, tail)


def _flattened(heard: np.ndarray) -> np.ndarray:
    """``heard`` without each band's own running mean."""
    total = np.cumsum(np.vstack([np.zeros((1, heard.shape[1])), heard]), axis=0)
    at = np.arange(len(heard))
    lo, hi = np.maximum(0, at - ALIKE_FRAMES // 2), np.minimum(len(heard), at + ALIKE_FRAMES // 2)
    return heard - (total[hi] - total[lo]) / (hi - lo)[:, None]


def _alike(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Per 0.1 s of two stretches laid side by side, how alike they sound in the 0.8 s around it (0..1)."""
    n = min(len(a), len(b))
    if n < ALIKE_FRAMES:
        return np.zeros(0)
    starts = np.clip(np.arange(0, n, ALIKE_EVERY) + ALIKE_EVERY // 2 - ALIKE_FRAMES // 2, 0, n - ALIKE_FRAMES)
    x, y = (np.lib.stride_tricks.sliding_window_view(v[:n], ALIKE_FRAMES, axis=0)[starts] for v in (a, b))
    x = x - x.mean(axis=2, keepdims=True)
    y = y - y.mean(axis=2, keepdims=True)
    scale = np.sqrt((x * x).sum(axis=(1, 2)) * (y * y).sum(axis=(1, 2)))
    return np.clip((x * y).sum(axis=(1, 2)) / np.maximum(scale, 1e-9), 0, 1)


def _passes(alike: np.ndarray) -> bool:
    same = alike > ALIKE
    if len(same) == 0 or same.mean() < ALIKE_SHARE:
        return False
    run = 0
    for one in same:
        run = 0 if one else run + 1
        if run * ALIKE_EVERY * STEP_MS >= UNLIKE_MS:
            return False
    return True


def locate(opening: np.ndarray, heard: np.ndarray, lead: int = 0) -> int | None:
    """How many ms after the start of ``heard`` (band loudness) the reference's ``opening`` starts, or None when it is
    not there. It may start up to ``lead`` rows before ``heard`` does (that part is not compared)."""
    u, v = _flattened(opening), _flattened(heard)
    size = 1 << int(np.ceil(np.log2(len(u) + len(v))))
    cross = np.fft.irfft(
        (np.fft.rfft(v, size, axis=0) * np.conj(np.fft.rfft(u, size, axis=0))).sum(axis=1), size
    )  # cross[o]: opening row i beside heard row i + o
    offsets = np.arange(-lead, len(v) - len(u) + 1)
    if len(offsets) == 0:
        return None
    mine = np.concatenate([[0.0], np.cumsum((u * u).sum(axis=1))])
    theirs = np.concatenate([[0.0], np.cumsum((v * v).sum(axis=1))])
    skipped = np.maximum(0, -offsets)
    scale = (mine[-1] - mine[skipped]) * (theirs[offsets + len(u)] - theirs[np.maximum(0, offsets)])
    score = cross[offsets % size] / np.sqrt(np.maximum(scale, 1e-9))

    tried: list[int] = []
    best: tuple[float, int] | None = None
    for at in np.argsort(-score, kind="stable"):
        if len(tried) == TRIES or score[at] <= 0:
            break
        offset = int(offsets[at])
        if any(abs(offset - other) * STEP_MS < APART_MS for other in tried):
            continue
        tried.append(offset)
        for near in (offset, offset - 1, offset + 1):
            if not offsets[0] <= near <= offsets[-1]:
                continue
            alike = _alike(opening[max(0, -near) :], heard[max(0, near) :])
            if _passes(alike) and (best is None or alike.mean() > best[0]):
                best = float(alike.mean()), near
    if best is None:
        return None
    at = best[1] - int(offsets[0])
    part = 0.0
    if 0 < at < len(score) - 1:  # between two rows: where the peak of the three scores lies
        before, here, after = score[at - 1], score[at], score[at + 1]
        bend = before - 2 * here + after
        if bend < 0 and here >= before and here >= after:
            part = float(0.5 * (before - after) / bend)
    return round((best[1] + part) * STEP_MS)


def _judged(ref: vm.Frames, skip_ms: int, length_ms: int, head: bool) -> np.ndarray:
    """The detailed pictures of a reference just inside one edge, nearest the edge first (indexes)."""
    edge = skip_ms if head else length_ms
    depth = (ref.t - edge) * (1 if head else -1)
    inside = (depth >= (0 if head else 1)) & (depth <= NEAR_EDGE_MS) & ~ref.flat
    at = np.flatnonzero(inside)
    return at[np.argsort(depth[at], kind="stable")][:JUDGED]


def _beside(ref: vm.Frames, pick: np.ndarray, seen: vm.Frames, start_ms: int, slack: int = 1) -> np.ndarray:
    """How alike ``seen`` shows each picked picture of the reference ``start_ms`` later: the best of its pictures up to
    ``slack`` picture steps either side (two reads of moving pictures never sample quite the same frames), -1 where it
    has none."""
    if len(seen) == 0:
        return np.full(len(pick), -1.0)
    near = np.abs(seen.t[None, :] - (start_ms + ref.t[pick])[:, None]) <= slack * PICTURE_MS + PICTURE_MS // 2
    near &= ~seen.flat[None, :]
    return np.where(near, ref.unit[pick] @ seen.unit.T, -1.0).max(axis=1)


def _shows(similar: np.ndarray) -> bool:
    return bool(len(similar) and (similar >= SHAPE).mean() >= JUDGED_SHARE)


def _place(ref: vm.Frames, pick: np.ndarray, seen: vm.Frames, start_ms: int) -> int | None:
    """How far (ms) from where the sound put it the edge really is, by the pictures just inside it, or None when they
    are not there."""
    if len(pick) == 0:
        return None
    best: tuple[float, int] | None = None
    for shift in sorted(range(-SEARCH_MS, SEARCH_MS + 1, PICTURE_MS), key=abs):
        if not _shows(_beside(ref, pick, seen, start_ms + shift)):
            continue
        score = float(_beside(ref, pick, seen, start_ms + shift, 0).mean())
        if best is None or score > best[0] + BETTER:
            best = score, shift
    return None if best is None else best[1]


def _cut_at(seen: vm.Frames, at_ms: int) -> int | None:
    """The hard cut of ``seen`` nearest ``at_ms``, within ``CUT_MS``."""
    if len(seen) < 2:
        return None
    similar = np.einsum("ij,ij->i", seen.unit[1:], seen.unit[:-1])
    jump = np.abs(np.diff(seen.mean)) > vm.CUT_BRIGHTNESS
    cut = np.where(~seen.flat[1:] & ~seen.flat[:-1], similar < vm.CUT_SIMILARITY, jump)
    times = [int(t) for t in seen.t[1:][cut] if abs(t - at_ms) <= CUT_MS]
    return min(times, key=lambda t: abs(t - at_ms)) if times else None


def _changes(seen: vm.Frames, at_ms: int, duration_ms: int) -> bool:
    """Whether another picture shows after ``at_ms`` than before it: an edge inside one shot is not where the titles
    start or stop. At either end of the file there is nothing to compare."""
    if at_ms < BESIDE_MS or at_ms + BESIDE_MS > duration_ms or len(seen) == 0:
        return True
    a, b = (int(np.argmin(np.abs(seen.t - t))) for t in (at_ms - BESIDE_MS, at_ms + BESIDE_MS))
    if seen.flat[a] or seen.flat[b]:
        return True
    return float(seen.unit[a] @ seen.unit[b]) <= HELD_SHAPE or abs(float(seen.mean[a] - seen.mean[b])) >= HELD_MEAN


def _settled(seen: vm.Frames, at_ms: int, inward: int, duration_ms: int) -> int | None:
    """``at_ms`` when the picture changes there, else the hard cut nearest it on the side of the opening (``inward``: 1
    for its start, -1 for its end), which never skips more. None when there is neither."""
    if _changes(seen, at_ms, duration_ms):
        return at_ms
    cut = _cut_at(seen, at_ms)
    if cut is None or (cut - at_ms) * inward < 0 or not _changes(seen, cut, duration_ms):
        return None
    return cut


def _exact(opening: Opening, other: Opening, pictures: Pictures, start_ms: int, duration_ms: int) -> Found | None:
    """The opening whose sound starts at ``start_ms``, set to the pictures; ``other`` is the reference that agreed."""
    end_ms = start_ms + opening.length_ms
    inside = min(EDGE_READ_MS, opening.length_ms)
    head_seen = pictures(max(0, start_ms - OUT_READ_MS), min(duration_ms, start_ms + inside))
    pick = _judged(opening.head, max(0, -start_ms), opening.length_ms, True)
    head = _place(opening.head, pick, head_seen, start_ms)
    if head is None:
        return None
    tail_seen = pictures(max(0, end_ms - inside), min(duration_ms, end_ms + OUT_READ_MS))
    pick = _judged(opening.tail, 0, opening.length_ms, False)
    tail = _place(opening.tail, pick, tail_seen, start_ms)
    if tail is not None:
        end = end_ms + tail
    else:
        theirs = _beside(opening.tail, pick, other.tail, other.length_ms - opening.length_ms)
        cut = _cut_at(tail_seen, end_ms)
        if len(pick) == 0 or _shows(theirs) or cut is None:
            return None
        end = cut
    first = _settled(head_seen, max(0, start_ms + head), 1, duration_ms)
    last = _settled(tail_seen, min(end, duration_ms), -1, duration_ms)
    if first is None or last is None:
        return None
    return Found(first, last)


def find(
    openings: Iterable[Opening],
    sound: Sound,
    pictures: Pictures,
    look: tuple[int, int],
    duration_ms: int,
) -> Found | None:
    """The opening of an episode from the season's ``openings`` (nearest episodes first), looked for in ``look`` (see
    ``window``). Two that match by sound must put both edges at the same place, the pictures must bear it out
    and they must change at both edges. None otherwise."""
    lo, hi = look
    heard: np.ndarray | None = None
    matched: list[tuple[Opening, int]] = []  # references that matched, and where their opening starts here (ms)
    for opening in openings:
        if heard is None:
            heard = features(sound(lo, hi))
        lead = LEAD_MS // STEP_MS if lo == 0 else 0
        offset = locate(opening.sound, heard, lead) if len(heard) >= ALIKE_FRAMES else None
        if offset is not None:
            matched.append((opening, lo + offset))
    spans = [(at, at + opening.length_ms) for opening, at in matched]
    groups: list[list[int]] = []  # each: a reference first, then those putting both edges where it does
    for i, (start, end) in enumerate(spans):
        group = [i] + [
            k
            for k, (a, b) in enumerate(spans)
            if k != i and abs(a - start) <= SAME_SPAN_MS and abs(b - end) <= SAME_SPAN_MS
        ]
        if len(group) >= 2:
            groups.append(group)
    # The span most references agree on first (the shorter of two on a tie). Where they split, an answer stands only when
    # the pictures bear out one span and no other.
    groups.sort(key=lambda group: (-len(group), spans[group[0]][1] - spans[group[0]][0]))
    tried: list[tuple[int, int]] = []
    answer: Found | None = None
    for group in groups:
        (nearest, at), (other, _) = matched[group[0]], matched[group[1]]
        span = spans[group[0]]
        if any(_close(span, seen) for seen in tried):
            continue
        tried.append(span)
        found = _exact(nearest, other, pictures, at, duration_ms)
        if found is None:
            continue
        if answer is not None and not _close(answer, found):
            return None
        answer = answer or found
    return answer


def _close(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return abs(a[0] - b[0]) <= SAME_SPAN_MS and abs(a[1] - b[1]) <= SAME_SPAN_MS
