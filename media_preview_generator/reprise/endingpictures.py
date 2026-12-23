"""The whole ending of an episode, from the first and last picture of the season's ending song.

Within a season (or a run of its episodes: a season can have two ending songs) the song starts and stops on the same
pictures and is the same length, while the time of day it starts moves by minutes. The owner's confirmed endings of the
season say what the song looks like; two of them that show the same song (:func:`same_song`) are needed before anything
is proposed for another episode.

In the other episode a sparse look at the last part of the file votes for where the song starts, then the pictures around
both ends are compared closely. A span is proposed only when the first pictures and the last pictures both match, the
known length apart, the pictures just before and just after are not the song's, and the middle matches too. The end is
never taken from the length: a shortened finale song, or story running under the credits, gives no answer.

Pictures that carry no detail (black, white, a plain sky) prove nothing alone, so each end is widened until it holds
enough detailed pictures. Nothing here reads a file or the store: the caller hands over the pictures."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import NamedTuple

import numpy as np

from . import visionmatch as vm

LOGIC = "ending-pictures-2"  # change it when the rules change: episodes are then looked at again
MIN_SONG_MS, MAX_SONG_MS = 60_000, 150_000
PAD_MS = 4_000  # pictures kept either side of a reference's song
SCAN_MS = 7 * 60_000  # the last part of a file looked at sparsely (never past its middle)
EDGE_MS = 2_000  # pictures compared at each end of the song ...
MAX_EDGE_MS = 8_000  # ... widened up to this when they are plain
DETAIL_MS = 1_000  # ... until this much of them carries detail
SEARCH_MS = 750  # an end may sit this far from where the votes put it
STEP_MS = 125
OUT_MS = (400, 3_000)  # "just before" and "just after" the song
OUT_SHARE = 0.2  # of the detailed pictures there, at most this share may be the song's
EDGE_SHARE = 0.8  # of the pictures at an end that must match
MIDDLE_SHARE = 0.6  # of the sparse pictures in the middle that must match
MIN_VOTES = 3  # sparse pictures that must agree on where the song starts
VOTE_BIN_MS = 200
TRIES = 3  # best-voted places looked at closely
SAME_SPAN_MS = 500  # two references must put the ending this close together

Dense = Callable[[int, int], vm.Frames]


class Song(NamedTuple):
    frames: vm.Frames  # times are relative to the song's start, ``PAD_MS`` of the episode around it
    length_ms: int


class Found(NamedTuple):
    start_ms: int
    end_ms: int


class Confirmed(NamedTuple):
    """An ending the owner confirmed, of the season's episode ``episode``."""

    version_id: str
    start_ms: int
    end_ms: int
    duration_ms: int
    episode: int

    @property
    def length_ms(self) -> int:
        return self.end_ms - self.start_ms


def references(confirmed: Iterable[Confirmed], episode: int, most: int) -> list[Confirmed]:
    """The confirmed endings that can say something about ``episode``, nearest episode first, at most ``most``: one per
    other episode (a second file of an episode is the same pictures again, not a second witness), of an ending song's
    length, and only those with another one of the same length to agree with (see :func:`same_song`)."""
    nearest: list[Confirmed] = []
    seen = {episode}
    for ref in sorted(confirmed, key=lambda r: (abs(r.episode - episode), r.version_id)):
        if ref.episode not in seen and MIN_SONG_MS <= ref.length_ms <= MAX_SONG_MS:
            seen.add(ref.episode)
            nearest.append(ref)
    paired = [a for a in nearest if any(a is not b and abs(a.length_ms - b.length_ms) <= SEARCH_MS for b in nearest)]
    return paired[:most]


def _take(frames: vm.Frames, keep) -> vm.Frames:
    return vm.Frames(frames.t[keep], frames.unit[keep], frames.mean[keep], frames.flat[keep])


def read_song(pictures: Dense, start_ms: int, end_ms: int, duration_ms: int) -> Song | None:
    """The song of a confirmed ending ``start_ms``..``end_ms``, or None when it is not the length of an ending song."""
    if not MIN_SONG_MS <= end_ms - start_ms <= MAX_SONG_MS:
        return None
    seen = pictures(max(0, start_ms - PAD_MS), min(duration_ms, end_ms + PAD_MS))
    if len(seen) == 0:
        return None
    return Song(vm.Frames(seen.t - start_ms, seen.unit, seen.mean, seen.flat), end_ms - start_ms)


def _gap(frames: vm.Frames) -> float:
    return float(np.median(np.diff(frames.t))) if len(frames) > 1 else 1000.0 / vm.FPS


def _body(song: Song) -> vm.Frames:
    """The detailed pictures of the song itself."""
    t = song.frames.t
    return _take(song.frames, (t >= 0) & (t <= song.length_ms) & ~song.frames.flat)


def votes(keys: vm.Frames, song: Song) -> list[int]:
    """Where the song may start, best first: every sparse picture that is one of the song's pictures says the song
    started that long before it; places at least ``MIN_VOTES`` different pictures agree on are kept."""
    body, keys = _body(song), _take(keys, ~keys.flat)
    if len(body) == 0 or len(keys) == 0:
        return []
    key, at = np.nonzero(keys.unit @ body.unit.T >= vm.SAME)
    if len(key) == 0:
        return []
    starts = keys.t[key] - body.t[at]
    low = starts.min()
    bins = ((starts - low) // VOTE_BIN_MS).astype(int) + 1
    hit = np.zeros((bins.max() + 2, len(keys)), bool)
    hit[bins, key] = True
    window = hit.copy()
    window[1:] |= hit[:-1]
    window[:-1] |= hit[1:]
    count = window.sum(axis=1)
    found: list[int] = []
    for b in np.argsort(-count, kind="stable"):
        if count[b] < MIN_VOTES or len(found) == TRIES:
            break
        near = starts[np.abs(bins - b) <= 1]
        if len(near) == 0:
            continue
        start = int(np.median(near))
        if all(abs(start - other) > 2 * SEARCH_MS for other in found):
            found.append(start)
    return found


def _edge(seen: vm.Frames, song: Song, start_ms: int, head: bool) -> int | None:
    """How far from where ``start_ms`` puts it the song's first (``head``) or last pictures really are in ``seen`` (ms,
    within ``SEARCH_MS``), or None when they are not there, or the pictures just outside are the song's too."""
    ref, gap = song.frames, _gap(song.frames)
    anchor, inward = (0, 1) if head else (song.length_ms, -1)
    depth = (ref.t - anchor) * inward
    for width in range(EDGE_MS, MAX_EDGE_MS + 1, 1000):
        part = (depth >= 0) & (depth <= width)
        if (part & ~ref.flat).sum() * gap >= DETAIL_MS:
            break
    else:
        return None
    if len(seen) < 2:
        return None
    mine, body = _take(ref, part), _body(song)
    best: tuple[float, int] | None = None
    seen_gap = max(_gap(seen), gap)
    for shift in sorted(range(-SEARCH_MS, SEARCH_MS + 1, STEP_MS), key=abs):
        times = start_ms + shift + mine.t
        at = np.clip(np.searchsorted(seen.t, times), 1, len(seen) - 1)
        at -= times - seen.t[at - 1] < seen.t[at] - times
        there = np.abs(seen.t[at] - times) <= seen_gap
        similar = np.einsum("ij,ij->i", mine.unit, seen.unit[at])
        match = there & np.where(
            mine.flat,
            seen.flat[at] & (np.abs(seen.mean[at] - mine.mean) < vm.FLAT_MEAN_GAP),
            ~seen.flat[at] & (similar >= vm.SAME),
        )
        detail = ~mine.flat
        if match.mean() < EDGE_SHARE or match[detail].mean() < EDGE_SHARE:
            continue
        away = (seen.t - (start_ms + shift + anchor)) * -inward
        outside = (away >= OUT_MS[0]) & (away <= OUT_MS[1]) & ~seen.flat
        if outside.any() and (seen.unit[outside] @ body.unit.T >= vm.SAME).any(axis=1).mean() > OUT_SHARE:
            continue
        score = float(similar[detail].mean())
        if best is None or score > best[0] + 1e-4:
            best = score, shift
    return None if best is None else best[1]


def _middle(keys: vm.Frames, song: Song, start_ms: int) -> bool:
    """Whether the sparse pictures between the two ends are the song's, each at its own place."""
    offset = keys.t - start_ms
    inside = _take(keys, (offset >= EDGE_MS) & (offset <= song.length_ms - EDGE_MS) & ~keys.flat)
    if len(inside) < MIN_VOTES:
        return False
    body = _body(song)
    near = np.abs((inside.t - start_ms)[:, None] - body.t[None, :]) <= SEARCH_MS
    return bool(((inside.unit @ body.unit.T >= vm.SAME) & near).any(axis=1).mean() >= MIDDLE_SHARE)


def find(keys: vm.Frames, pictures: Dense, song: Song, earliest_ms: int, latest_ms: int) -> Found | None:
    """Where ``song`` plays in an episode, or None. ``keys`` are sparse pictures of its last part, ``pictures`` reads a
    stretch closely; the song may start no earlier than ``earliest_ms`` and end no later than ``latest_ms``."""
    found: list[Found] = []
    lead, trail = SEARCH_MS + OUT_MS[1], SEARCH_MS + MAX_EDGE_MS
    for start in votes(keys, song):
        end = start + song.length_ms
        if start < earliest_ms or end > latest_ms + SEARCH_MS:
            continue
        head = _edge(pictures(max(0, start - lead), start + trail), song, start, True)
        if head is None:
            continue
        tail = _edge(pictures(max(0, end - trail), end + lead), song, start, False)
        if tail is None or abs(head - tail) > SAME_SPAN_MS or not _middle(keys, song, start + (head + tail) // 2):
            continue
        found.append(Found(start + head, min(end + tail, latest_ms)))
    return found[0] if len(found) == 1 else None


def same_song(a: Song, b: Song) -> bool:
    """Whether two confirmed endings are one song: the same length, and ``a``'s ends are found in ``b``'s pictures
    where ``b``'s owner put them."""
    if abs(a.length_ms - b.length_ms) > SEARCH_MS:
        return False
    # ``b``'s pictures as a little episode of their own: its song starts ``PAD_MS`` in
    there = vm.Frames(b.frames.t + PAD_MS, b.frames.unit, b.frames.mean, b.frames.flat)
    inside = np.flatnonzero((b.frames.t >= 0) & (b.frames.t <= b.length_ms))
    keys = _take(there, inside[:: max(1, round(2000 / _gap(there)))])

    def pictures(lo: int, hi: int) -> vm.Frames:
        return _take(there, (there.t >= lo) & (there.t <= hi))

    found = find(keys, pictures, a, PAD_MS - SEARCH_MS, PAD_MS + b.length_ms + SEARCH_MS)
    return found is not None and abs(found.start_ms - PAD_MS) <= SEARCH_MS


def propose(songs: Iterable[Song], keys: vm.Frames, pictures: Dense, duration_ms: int) -> Found | None:
    """The whole ending of an episode, from confirmed songs of its season (nearest episodes first, read only as far as
    needed): where two of them that show one song both find it in this episode. None when no two do, or when two put it
    in different places."""
    groups: list[tuple[list[Song], list[Found]]] = []
    for song in songs:
        group = next((g for g in groups if same_song(g[0][0], song)), None)
        if group is None:
            groups.append(([song], []))
            continue
        known, seen = group
        known.append(song)
        for one in known if len(known) == 2 else (song,):
            found = find(keys, pictures, one, duration_ms // 2, duration_ms)
            if found is None:
                continue
            if any(
                abs(found.start_ms - f.start_ms) > SAME_SPAN_MS or abs(found.end_ms - f.end_ms) > SAME_SPAN_MS
                for f in seen
            ):
                return None
            seen.append(found)
        if len(seen) >= 2:
            return seen[0]
    return None
