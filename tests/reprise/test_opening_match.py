"""The exact opening from the season's confirmed ones (``openingmatch``), one test per way it could be led astray.

Episodes are made up from "material": every source has its own tune (two new tones every 0.2 s) and its own pictures (a
new one every half second), so two different moments never look or sound alike and one moment is the same wherever it is
played."""

import json
import zlib
from functools import cache

import numpy as np
import pytest

from media_preview_generator.reprise import examine, shadow
from media_preview_generator.reprise import openingmatch as om
from media_preview_generator.reprise import visionmatch as vm

RATE = om.SOUND_RATE
DUR = 1_300_000
OP_MS = 30_000


def seed(*parts) -> int:
    return zlib.crc32(repr(parts).encode())


@cache
def tune(name: str) -> np.ndarray:
    """100 s of a source's sound."""
    rng = np.random.default_rng(seed(name, "sound"))
    step = RATE // 5
    t = np.arange(step) / RATE
    notes = [
        sum(np.sin(2 * np.pi * f * t + rng.uniform(0, 6)) * rng.uniform(0.1, 0.3) for f in rng.uniform(80, 1900, 3))
        for _ in range(500)
    ]
    return np.concatenate(notes).astype(np.float32)


def picture(name: str, ms: int) -> np.ndarray:
    return np.random.default_rng(seed(name, ms // 500)).integers(20, 235, vm.THUMB_W * vm.THUMB_H).astype(np.float32)


BLACK = np.full(vm.THUMB_W * vm.THUMB_H, 3.0, np.float32)


class Episode:
    """An episode as ``[(at_ms, until_ms, sound source, its ms, picture source, its ms)]``; anywhere else it plays its
    own story."""

    def __init__(
        self, own: str, *parts, level: float = 1.0, noise: float = 0.0, black=(), held=(), duration_ms: int = DUR
    ):
        self.own, self.parts, self.black, self.held = own, parts, black, held
        self.level, self.noise, self.duration_ms = level, noise, duration_ms

    def _at(self, ms: int, sound: bool) -> tuple[str, int]:
        for at, until, s_name, s_from, p_name, p_from in self.parts:
            if at <= ms < until:
                return (s_name, s_from + ms - at) if sound else (p_name, p_from + ms - at)
        return self.own, ms % 90_000

    def samples(self, lo: int, hi: int) -> np.ndarray:
        lo, hi = max(0, lo), min(hi, self.duration_ms)
        out = np.zeros(max(0, (hi - lo) * RATE // 1000), np.float32)
        edges = sorted({lo, hi, *(e for p in self.parts for e in p[:2] if lo < e < hi)})
        for a, b in zip(edges[:-1], edges[1:], strict=True):
            name, start = self._at(a, True)
            first = (a - lo) * RATE // 1000
            count = min((b - a) * RATE // 1000, len(out) - first)
            out[first : first + count] = np.resize(tune(name)[start * RATE // 1000 :], count)
        if self.noise:
            out += np.random.default_rng(seed(self.own, lo)).normal(0, self.noise, len(out)).astype(np.float32)
        return out * self.level

    def pictures(self, lo: int, hi: int) -> vm.Frames:
        times = np.arange(max(0, lo), min(hi, self.duration_ms), 1000 // vm.FPS)
        if not len(times):
            return vm.frames(times, np.zeros((0, vm.THUMB_W * vm.THUMB_H)))
        frames = [self._picture(int(t)) for t in times]
        return vm.frames(times, np.stack(frames))

    def _picture(self, ms: int) -> np.ndarray:
        if any(a <= ms < b for a, b in self.black):
            return BLACK
        if any(a <= ms < b for a, b in self.held):
            return picture(self.own, -1)
        return picture(*self._at(ms, False))


def played(at: int, length: int = OP_MS, start: int = 0, source: str = "op", pictures: str | None = None):
    """The stretch ``start``..``start + length`` of an opening, played at ``at``."""
    return (at, at + length, source, start, pictures or source, start)


def confirmed(n: int, at: int, length: int = OP_MS, *parts, black=(), episode: int = 0):
    ep = Episode(f"story{n}", *(parts or (played(at, length),)), black=black)
    return ep, om.Confirmed(f"v{n}", at, at + length, DUR, episode or n)


def answer(target: Episode, refs, plex=(80_000, 108_000)):
    files = {r.version_id: e for e, r in refs}
    openings = (om.read_opening(files[r.version_id].samples, files[r.version_id].pictures, r) for _, r in refs)
    look = om.window(plex, [r for _, r in refs], target.duration_ms)
    return om.find(openings, target.samples, target.pictures, look, target.duration_ms)


def season():
    return [confirmed(1, 60_000), confirmed(2, 95_000)]


def near(found, start: int, end: int, within: int = 150) -> bool:
    return found is not None and abs(found.start_ms - start) <= within and abs(found.end_ms - end) <= within


def test_the_opening_is_found_exactly_whatever_the_mix_and_level_of_the_episode():
    target = Episode("mine", played(83_425), level=-0.2, noise=0.02)

    assert near(answer(target, season()), 83_425, 83_425 + OP_MS)


def test_an_episode_with_a_shorter_version_of_the_opening_gets_no_answer():
    short = (played(83_000, 12_000), played(95_000, 10_000, start=20_000))

    assert answer(Episode("mine", *short), season()) is None


def test_an_episode_with_a_longer_version_is_never_cut_into_its_story():
    inserted = (played(83_000, 15_000), played(98_000, 8_000, start=40_000), played(106_000, 15_000, start=15_000))

    assert answer(Episode("mine", *inserted), season()) is None


def test_a_teaser_where_the_references_have_their_opening_is_left_alone():
    target = Episode("mine", played(97_000))  # story from 80 s, where Plex puts the opening

    assert near(answer(target, season()), 97_000, 127_000)


def test_without_a_title_card_the_skip_still_stops_where_the_story_starts():
    target = Episode("mine", played(83_000))

    found = answer(target, season())

    assert found is not None and found.end_ms <= 83_000 + OP_MS + 150


def test_story_shown_while_the_opening_music_still_plays_gets_no_answer():
    target = Episode("mine", played(83_000, OP_MS - 4_000), (109_000, 113_000, "op", 26_000, "mine", 5_000))

    assert answer(target, season()) is None


def card(n: int, at: int):
    """An opening that ends on a title card with the episode's name."""
    return (played(at, OP_MS - 3_000), (at + OP_MS - 3_000, at + OP_MS, "op", OP_MS - 3_000, f"card{n}", 0))


def test_a_title_card_with_the_episodes_name_ends_at_its_cut():
    refs = [confirmed(1, 60_000, OP_MS, *card(1, 60_000)), confirmed(2, 95_000, OP_MS, *card(2, 95_000))]

    found = answer(Episode("mine", *card(3, 83_000)), refs)

    assert near(found, 83_000, 113_000, within=200)


def test_two_openings_in_one_season_do_not_mix():
    def other(n, at, episode):
        return confirmed(n, at, OP_MS, played(at, source="second"), episode=episode)

    refs = [confirmed(1, 60_000), other(2, 70_000, 2), confirmed(3, 95_000), other(4, 75_000, 4)]

    assert near(answer(Episode("mine", played(83_000, source="second")), refs), 83_000, 113_000)
    assert near(answer(Episode("mine", played(83_000)), refs), 83_000, 113_000)


def test_a_longer_version_in_one_reference_does_not_silence_the_two_that_agree():
    longer = confirmed(3, 70_000, OP_MS + 2_000)

    assert near(answer(Episode("mine", played(83_000)), [*season(), longer]), 83_000, 113_000)


def test_an_edge_inside_one_held_story_shot_gets_no_answer():
    target = Episode("mine", played(83_000), held=((82_000, 83_500),))  # one shot before and after where it starts

    assert answer(target, season()) is None


def test_one_reference_alone_is_no_answer():
    refs = [confirmed(1, 60_000), confirmed(2, 70_000, OP_MS, played(70_000, source="second"))]

    assert answer(Episode("mine", played(83_000)), refs) is None


def test_titles_starting_on_black_are_placed_from_the_first_detailed_picture():
    def black(at):
        return ((at, at + 2_000),)

    refs = [confirmed(1, 60_000, black=black(60_000)), confirmed(2, 95_000, black=black(95_000))]

    assert near(answer(Episode("mine", played(83_000), black=black(83_000)), refs), 83_000, 113_000)


def test_an_opening_that_began_before_the_file_skips_from_the_start():
    target = Episode("mine", (0, OP_MS - 2_000, "op", 2_000, "op", 2_000))

    assert near(answer(target, season(), plex=(0, 27_000)), 0, OP_MS - 2_000)


def test_without_a_plex_marker_it_looks_where_the_seasons_openings_sit():
    refs = [r for _, r in season()]

    assert om.window(None, refs, DUR) == (0, 185_000)
    assert om.window((500_000, 530_000), refs, DUR) == (480_000, 550_000)
    assert om.window(None, [refs[0], refs[1]._replace(start_ms=900_000, end_ms=930_000)], DUR) == (0, 360_000)


def test_references_are_the_nearest_other_episodes_one_each():
    def ref(v, episode, length=OP_MS):
        return om.Confirmed(v, 0, length, DUR, episode)

    found = om.references([ref("a", 1), ref("b", 2), ref("c", 4), ref("c2", 4), ref("d", 9, 2_000), ref("e", 3)], 3, 3)

    assert [r.version_id for r in found] == ["b", "c", "a"]


class Files:
    """A store that knows three episodes of one season, two of them confirmed; Plex has a marker for the third."""

    def __init__(self):
        self.episodes = {
            "v1": confirmed(1, 60_000)[0],
            "v2": confirmed(2, 95_000)[0],
            "v3": Episode("mine", played(83_000)),
        }
        self.marker_store = self

    def truth_cases(self):
        return [
            (v, "plex:7", {"intro": [at, at + OP_MS]}, 0.0, json.dumps({"season": 1, "episode": n, "duration_ms": DUR}))
            for n, (v, at) in enumerate((("v1", 60_000), ("v2", 95_000)), 1)
        ]

    def catalogue(self):
        return [
            {"version_id": v, "server_id": "plex", "metadata": {"show_key": "7", "season": 1, "episode": n}}
            for n, v in enumerate(self.episodes, 1)
        ]

    def get_media(self, version_id):
        return type("Media", (), {"canonical_path": version_id, "duration_ms": DUR})()

    def _reading(self):
        import contextlib
        import sqlite3

        return contextlib.closing(sqlite3.connect(":memory:"))


class Record:
    def __init__(self):
        self.rows = []

    def record(self, name, version_id, kind, logic, would, actual, *, claim, acted):
        assert acted is False  # written down here, acted on only once the second look puts it in a pick
        self.rows.append((name, version_id, kind, would, actual, claim))

    def acting(self, name):
        return False

    def drop_unacted(self, name, versions, keep):
        pass


def test_the_pass_writes_down_the_exact_opening_next_to_plexs_and_looks_once(monkeypatch):
    files, record, state = Files(), Record(), {}
    meta = {"candidates": [{"kind": "intro", "start_ms": 85_000, "end_ms": 110_000, "source": "plex"}]}
    service = type("Service", (), {"store": files, "_bindings": lambda self, v: [("id", "plex", meta)]})()
    reliance = examine.SelfReliance(
        service,
        type("State", (), {"get": state.get, "put": state.__setitem__})(),
        record,
        make_eyes=lambda path, cfg: files.episodes[path],
    )
    monkeypatch.setattr(
        reliance,
        "_opening_standing",
        lambda version_id, span, plex: (shadow.OPENING_MATCH, {"span": plex, "how": "plex"}),
    )
    while reliance.watch_openings(1.0):
        pass

    # the confirmed episodes have only one other to learn from, so nothing is said about them
    ((name, version_id, kind, would, actual, claim),) = record.rows
    assert (name, version_id, kind, claim) == (shadow.OPENING_MATCH, "v3", "intro", True)
    assert near(om.Found(*would["span"]), 83_000, 113_000)
    assert actual["span"] == [85_000, 110_000]


@pytest.mark.parametrize(
    ("would", "verdict"),
    [([83_000, 113_000], shadow.AGREED), ([83_000, 118_000], shadow.STORY_CUT)],
    ids=["exact", "into the story"],
)
def test_an_opening_is_judged_against_the_owners_answer_edge_by_edge(would, verdict):
    for name in (shadow.OPENING_MATCH, shadow.OPENING_FILL):
        assert shadow.judge_row(name, {"span": would}, None, [83_000, 113_000], DUR) == verdict
