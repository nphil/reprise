"""The whole ending of an episode, from the first and last picture of the season's ending song.

Within a season (or a run of its episodes: a season can have two ending songs) the song starts and stops on the same
pictures and is the same length, while the time of day it starts moves by minutes. The owner's confirmed endings of the
season say what the song looks like. A confirmed skip may run on past the song, through a next-episode preview that
differs in every episode, so the song is what two of them go on showing together from their starts
(:func:`shared_ms`); two such references are needed before anything is proposed for another episode. The proposal stops
with the song found there, and runs to the end of the file only where both references do and no more is left after the
song than after theirs.

In the other episode a sparse look at the last part of the file votes for where the song starts, then the pictures around
both ends are compared closely. A span is proposed only when the first pictures and the last pictures both match, the
known length apart, the pictures just before and just after are not the song's, and the middle matches too. The end is
never taken from the length: a shortened finale song, or story running under the credits, gives no answer. A last shot
of the references that this episode does not show (a next-episode card before a preview, where story follows here) is
left out of its song.

Pictures that carry no detail (black, white, a plain sky) prove nothing alone, so each end is widened until it holds
enough detailed pictures. Nothing here reads a file or the store: the caller hands over the pictures."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import NamedTuple

import numpy as np

from . import consensus
from . import visionmatch as vm

LOGIC = "ending-pictures-3"  # change it when the rules change: episodes are then looked at again
MIN_SONG_MS, MAX_SONG_MS = 60_000, 150_000
MAX_AFTER_MS = 60_000  # most that may follow the song in a skip that runs to the end of its file (a preview)
AFTER_SLACK_MS = 3_000  # previews differ by about this much in length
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
    after_ms: int | None = None  # of the file after it; None where the owner's skip stops before the end of the file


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
    other episode (a second file of an episode is the same pictures again, not a second witness), long enough for an
    ending song and no longer than one followed by a preview."""
    nearest: list[Confirmed] = []
    seen = {episode}
    for ref in sorted(confirmed, key=lambda r: (abs(r.episode - episode), r.version_id)):
        if ref.episode not in seen and MIN_SONG_MS <= ref.length_ms <= MAX_SONG_MS + MAX_AFTER_MS:
            seen.add(ref.episode)
            nearest.append(ref)
    return nearest[:most]


def _take(frames: vm.Frames, keep) -> vm.Frames:
    return vm.Frames(frames.t[keep], frames.unit[keep], frames.mean[keep], frames.flat[keep])


def read_song(pictures: Dense, start_ms: int, end_ms: int, duration_ms: int) -> Song | None:
    """The pictures of a confirmed ending ``start_ms``..``end_ms`` (the song, and whatever the skip runs on through),
    or None when its length cannot hold an ending song."""
    if not MIN_SONG_MS <= end_ms - start_ms <= MAX_SONG_MS + MAX_AFTER_MS:
        return None
    seen = pictures(max(0, start_ms - PAD_MS), min(duration_ms, end_ms + PAD_MS))
    if len(seen) == 0:
        return None
    after = duration_ms - end_ms if end_ms >= duration_ms - consensus.END_SNAP_MS else None
    return Song(vm.Frames(seen.t - start_ms, seen.unit, seen.mean, seen.flat), end_ms - start_ms, after)


def _gap(frames: vm.Frames) -> float:
    return float(np.median(np.diff(frames.t))) if len(frames) > 1 else 1000.0 / vm.FPS


def _body(song: Song) -> vm.Frames:
    """The detailed pictures of the song itself."""
    t = song.frames.t
    return _take(song.frames, (t >= 0) & (t < song.length_ms) & ~song.frames.flat)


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


def _matches(mine: vm.Frames, seen: vm.Frames, start_ms: int, gap: float) -> tuple[np.ndarray, np.ndarray]:
    """For each picture of ``mine``, whether ``seen`` shows it ``start_ms`` later (within ``gap``), and how alike."""
    times = start_ms + mine.t
    at = np.clip(np.searchsorted(seen.t, times), 1, len(seen) - 1)
    at -= times - seen.t[at - 1] < seen.t[at] - times
    there = np.abs(seen.t[at] - times) <= gap
    similar = np.einsum("ij,ij->i", mine.unit, seen.unit[at])
    match = there & np.where(
        mine.flat,
        seen.flat[at] & (np.abs(seen.mean[at] - mine.mean) < vm.FLAT_MEAN_GAP),
        ~seen.flat[at] & (similar >= vm.SAME),
    )
    return match, similar


def _together(match: np.ndarray, detail: np.ndarray) -> bool:
    """Whether enough of a stretch of pictures matches, the detailed ones included."""
    return bool(match.mean() >= EDGE_SHARE and detail.any() and match[detail].mean() >= EDGE_SHARE)


def _edge(seen: vm.Frames, song: Song, start_ms: int, head: bool) -> int | None:
    """How far from where ``start_ms`` puts it the song's first (``head``) or last pictures really are in ``seen`` (ms,
    within ``SEARCH_MS``), or None when they are not there, or the pictures just outside are the song's too."""
    ref, gap = song.frames, _gap(song.frames)
    anchor, inward = (0, 1) if head else (song.length_ms, -1)
    depth = (ref.t - anchor) * inward
    for width in range(EDGE_MS, MAX_EDGE_MS + 1, 1000):
        part = (depth >= 0) & (depth <= width) & (ref.t < song.length_ms)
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
        match, similar = _matches(mine, seen, start_ms + shift, seen_gap)
        detail = ~mine.flat
        if not _together(match, detail):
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


def shared_ms(a: Song, b: Song) -> int | None:
    """How long two confirmed endings go on showing the same pictures at the same offset from their starts: the song
    they share. The preview after it differs from episode to episode, while a few names that differ inside the song
    pass (shorter than ``MAX_EDGE_MS``). None when they do not start on the same pictures, when they match again after
    differing for longer than that (other than on the card a preview closes on), when what they share is not the length of an ending song or stops well short of an
    owner's end that is before the end of its file, or when they still match where one of the two stops being known."""
    known = min(a.length_ms, b.length_ms) + PAD_MS
    mine = _take(a.frames, (a.frames.t >= 0) & (a.frames.t <= known))
    if len(mine) < 2 or len(b.frames) < 2:
        return None
    gap = max(_gap(mine), _gap(b.frames))
    shifts = sorted(range(-SEARCH_MS, SEARCH_MS + 1, STEP_MS), key=abs)
    match = max((_matches(mine, b.frames, shift, gap)[0] for shift in shifts), key=np.count_nonzero)
    detail = ~mine.flat
    for width in range(EDGE_MS, MAX_EDGE_MS + 1, 1000):
        head = mine.t <= width
        if detail[head].sum() * gap >= DETAIL_MS:
            break
    else:
        return None
    if not _together(match[head], detail[head]):
        return None
    last = float(mine.t[head][-1])
    # previews close on the same card: matching again that late in a skip that runs to its file's end is that card
    ends = [one.length_ms + one.after_ms for one in (a, b) if one.after_ms is not None]
    card_from = min(ends, default=known) - MAX_EDGE_MS
    for at in mine.t[match & detail]:
        window = (mine.t > at - EDGE_MS) & (mine.t <= at)
        if detail[window].sum() * gap >= DETAIL_MS and _together(match[window], detail[window]):
            if at - last > MAX_EDGE_MS:
                if at - EDGE_MS >= card_from:
                    break
                return None  # the same pictures again later: the song had not ended where they first differed
            last = max(last, float(at))
    length = round(last + gap)
    if last >= known - DETAIL_MS or not MIN_SONG_MS <= length <= MAX_SONG_MS:
        return None
    # a skip that stops before the end of its file was ended where the song ends: sharing much less is not the song
    if any(one.after_ms is None and length < one.length_ms - MAX_EDGE_MS for one in (a, b)):
        return None
    return length


def _cut(song: Song, length_ms: int) -> Song:
    """``song`` ending after ``length_ms``."""
    after = None if song.after_ms is None else song.length_ms - length_ms + song.after_ms
    return Song(song.frames, length_ms, after)


def _locate(keys: vm.Frames, pictures: Dense, song: Song, duration_ms: int) -> Found | None:
    """Where ``song`` plays in the episode. Its last shot may be one this episode does not have (the next-episode card
    every preview opens with, where story follows here instead): the song then ends at the cut before it, but only if
    the pictures of that shot really are not there."""
    found = find(keys, pictures, song, duration_ms // 2, duration_ms)
    if found is not None:
        return found
    ref = _take(song.frames, (song.frames.t >= song.length_ms - MAX_EDGE_MS) & (song.frames.t <= song.length_ms))
    similar = np.einsum("ij,ij->i", ref.unit[1:], ref.unit[:-1])
    cuts = ref.t[1:][(similar < vm.CUT_SIMILARITY) & ~ref.flat[1:] & ~ref.flat[:-1]]
    for cut in sorted((int(t) for t in cuts if t <= song.length_ms - OUT_MS[0] - DETAIL_MS), reverse=True):
        found = find(keys, pictures, _cut(song, cut), duration_ms // 2, duration_ms)
        if found is None:
            continue
        rest = _take(ref, (ref.t >= cut + OUT_MS[0]) & (ref.t <= cut + OUT_MS[1]) & ~ref.flat)
        seen = pictures(found.end_ms, min(duration_ms, found.end_ms + OUT_MS[1] + SEARCH_MS))
        if len(rest) and len(seen) > 1:
            if _matches(rest, seen, found.start_ms, max(_gap(seen), _gap(ref)))[0].mean() > OUT_SHARE:
                continue
        return found
    return None


def propose(songs: Iterable[Song], keys: vm.Frames, pictures: Dense, duration_ms: int) -> Found | None:
    """The whole ending of an episode, from confirmed endings of its season (nearest episodes first, read only as far
    as needed): where two of them that share one song both find it in this episode. None when no two do, or when two put
    it in different places. It runs to the end of the file when both references do and as much is left after the song
    here as there (a preview), and stops with the song otherwise (a story scene follows)."""
    alone: list[Song] = []  # endings no other one has shared a song with yet
    # per song: a whole ending that has it, its length, and the references that found it here
    groups: list[tuple[Song, int, list[tuple[Song, Found]]]] = []
    for song in songs:
        for group in groups:
            first, length, seen = group
            if (shared_ms(first, song) or 0) >= length - SEARCH_MS:
                fresh = [_cut(song, length)]
                break
        else:
            for other in alone:
                shared = shared_ms(other, song)
                if shared is not None:
                    alone.remove(other)
                    fresh, seen = [_cut(other, shared), _cut(song, shared)], []
                    groups.append((other, shared, seen))
                    break
            else:
                alone.append(song)
                continue
        for one in fresh:
            found = _locate(keys, pictures, one, duration_ms)
            if found is None:
                continue
            if any(
                abs(found.start_ms - f.start_ms) > SAME_SPAN_MS or abs(found.end_ms - f.end_ms) > SAME_SPAN_MS
                for _, f in seen
            ):
                return None
            seen.append((one, found))
        if len(seen) >= 2:
            found = seen[0][1]
            after = duration_ms - found.end_ms
            theirs = [one.after_ms for one, _ in seen[:2] if one.after_ms is not None]
            if (
                len(theirs) == 2
                and after <= MAX_AFTER_MS
                and min(theirs) - AFTER_SLACK_MS <= after <= max(theirs) + AFTER_SLACK_MS
            ):
                return Found(found.start_ms, duration_ms)
            return found
    return None
