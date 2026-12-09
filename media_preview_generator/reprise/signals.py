"""What the picture and the sound do around an edge: the plain arithmetic behind the boundary check.

A skip's edge usually coincides with something that can be measured without understanding the show: the picture
cuts to a new scene, fades to black, or the sound changes from talking to music (or back). This module turns a few
seconds of small grey thumbnails and of mono audio into those events. It reads no file and asks no model: callers hand
in the thumbnails (``visionmatch.Frames``) and the samples.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

import numpy as np

from . import visionmatch as vm

BLACK_MEAN = 24.0  # a plain picture this dark is black (a fade's end, a black card)
SAME_MOMENT_MS = 700  # picture events this close are one moment (a fade's last frame and the cut after it)
SOUND_PAIR_MS = (
    2500  # a change in the sound is paired with a picture moment this close: the sound is only good to a second or so
)
SAMPLE_RATE = 8000  # audio is read as 8 kHz mono: enough for speech against music, and cheap
HOP_MS = 500  # the sound is judged every half second ...
WINDOW_MS = 2000  # ... over this much of it
SILENCE_DB = -50.0  # quieter than this (against full scale) is silence
MOD_SPEECH = 0.34  # a loudness that rises and falls like syllables (2.5 to 7 times a second) at least this much is talk
ENVELOPE_HZ = 100

FAMILY = {"cut": "picture", "black_in": "picture", "black_out": "picture", "to_speech": "sound", "to_music": "sound"}


class Event(NamedTuple):
    at_ms: int
    kind: str  # cut, black_in (the first black picture), black_out (the first picture after black), to_speech, to_music

    @property
    def family(self) -> str:
        return FAMILY[self.kind]


def picture_events(pictures: vm.Frames) -> list[Event]:
    """Hard cuts and the edges of black stretches in a run of thumbnails, in time order."""
    found: list[Event] = []
    count = len(pictures)
    dark = pictures.flat & (pictures.mean < BLACK_MEAN) if count else np.zeros(0, bool)
    for i in range(1, count):
        if vm.hard_cut(pictures, i):
            found.append(Event(int(pictures.t[i]), "cut"))
        if dark[i] and not dark[i - 1]:
            found.append(Event(int(pictures.t[i]), "black_in"))
        elif dark[i - 1] and not dark[i]:
            found.append(Event(int(pictures.t[i]), "black_out"))
    return found


def sound_levels(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> tuple[np.ndarray, np.ndarray]:
    """Per window (``WINDOW_MS`` long, every ``HOP_MS``): the level in dB against full scale and how syllable-like the
    loudness is, from 0 (steady or beating like a drum) to 1 (speech-like). Both arrays have one value per window."""
    x = np.asarray(samples, dtype=np.float32)
    block = sample_rate // ENVELOPE_HZ
    blocks = len(x) // block
    if blocks < ENVELOPE_HZ * WINDOW_MS // 1000:
        return np.zeros(0), np.zeros(0)
    power = (x[: blocks * block].reshape(blocks, block) ** 2).mean(axis=1) + 1e-12
    window, hop = ENVELOPE_HZ * WINDOW_MS // 1000, ENVELOPE_HZ * HOP_MS // 1000
    freqs = np.fft.rfftfreq(window, 1 / ENVELOPE_HZ)
    band = (freqs >= 2.5) & (freqs <= 7.0)
    total = (freqs >= 0.5) & (freqs <= 25.0)
    taper = np.hanning(window)
    levels, mods = [], []
    for a in range(0, blocks - window + 1, hop):
        seg = power[a : a + window]
        levels.append(10 * np.log10(seg.mean()))
        loud = np.log(seg)
        spectrum = np.abs(np.fft.rfft((loud - loud.mean()) * taper)) ** 2
        whole, voiced = float(spectrum[total].sum()), float(spectrum[band].sum())
        mods.append(voiced / whole if whole > 0 else 0.0)
    return np.asarray(levels), np.asarray(mods)


def sound_labels(levels: np.ndarray, mods: np.ndarray) -> list[str]:
    """``silence``, ``speech`` or ``music`` for each window of ``sound_levels``, smoothed over three windows so a
    single odd half second does not make an event."""
    raw = [
        "silence" if lv < SILENCE_DB else "speech" if m >= MOD_SPEECH else "music"
        for lv, m in zip(levels, mods, strict=True)
    ]
    smooth = list(raw)
    for i in range(1, len(raw) - 1):
        if raw[i - 1] == raw[i + 1] != raw[i]:
            smooth[i] = raw[i - 1]
    return smooth


def sound_events(samples: np.ndarray, start_ms: int, sample_rate: int = SAMPLE_RATE) -> list[Event]:
    """Where talk turns into music (``to_music``) or music into talk (``to_speech``), in time order; silence between
    them is skipped over. ``start_ms`` is where ``samples`` begin in the file. A window covers ``WINDOW_MS``, so a
    change is placed at the middle of the first window that holds the new sound."""
    levels, mods = sound_levels(samples, sample_rate)
    labels = sound_labels(levels, mods)
    found: list[Event] = []
    last = None
    for i, label in enumerate(labels):
        if label == "silence":
            continue
        if last is not None and label != last:
            found.append(
                Event(start_ms + i * HOP_MS + WINDOW_MS // 2 - HOP_MS, "to_speech" if label == "speech" else "to_music")
            )
        last = label
    return found


def speech_runs(
    samples: np.ndarray, start_ms: int, sample_rate: int = SAMPLE_RATE, minimum_ms: int = 3000
) -> list[tuple[int, int]]:
    """The stretches of at least ``minimum_ms`` where people are talking, as ``(start ms, end ms)`` in the file."""
    levels, mods = sound_levels(samples, sample_rate)
    labels = sound_labels(levels, mods)
    runs: list[tuple[int, int]] = []
    begin = None
    for i, label in enumerate([*labels, "end"]):
        if label == "speech" and begin is None:
            begin = i
        elif label != "speech" and begin is not None:
            a, b = start_ms + begin * HOP_MS, start_ms + (i - 1) * HOP_MS + WINDOW_MS
            if b - a >= minimum_ms:
                runs.append((a, b))
            begin = None
    return runs


class Moment(NamedTuple):
    """Events that happen at one moment: the same edge seen by more than one kind of measurement."""

    at_ms: int
    events: tuple[Event, ...]

    @property
    def families(self) -> frozenset[str]:
        return frozenset(e.family for e in self.events)


def moments(events: Sequence[Event], within_ms: int = SAME_MOMENT_MS, sound_ms: int = SOUND_PAIR_MS) -> list[Moment]:
    """Group events into moments. Picture events within ``within_ms`` of the one before are one moment (a fade's last
    frame and the cut after it), placed at the first, because the picture is exact to a frame. A sound event, which is
    only good to a second or so, joins the nearest picture moment within ``sound_ms``; one with none near stands alone."""
    groups: list[list[Event]] = []
    for event in sorted(e for e in events if e.family == "picture"):
        if groups and event.at_ms - groups[-1][-1].at_ms <= within_ms:
            groups[-1].append(event)
        else:
            groups.append([event])
    loose: list[list[Event]] = []
    for event in sorted(e for e in events if e.family == "sound"):
        near = min(groups, key=lambda g: abs(g[0].at_ms - event.at_ms), default=None)
        if near is not None and abs(near[0].at_ms - event.at_ms) <= sound_ms:
            near.append(event)
        else:
            loose.append([event])
    return sorted((Moment(g[0].at_ms, tuple(g)) for g in (*groups, *loose)), key=lambda m: m.at_ms)
