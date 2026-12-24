"""The whole ending from the season's first and last picture (``endingpictures``), built from the numbers of My Hero
Academia (checked on frames): an 89.97 s song starting anywhere from 18:42 to 21:51, a story scene right after it in
S4E23, a finale with only the last 41 s of it (S8E9, 22:38.75 to 23:19.94) and boundary pictures that are almost blank.

Pictures are made up: each "shot" is its own random thumbnail held for two seconds, so two different moments never
look alike and one moment looks the same wherever it is played."""

import json

import numpy as np
import pytest

from media_preview_generator.reprise import endingpictures as ep
from media_preview_generator.reprise import examine, shadow
from media_preview_generator.reprise import visionmatch as vm

SONG_MS = 89_970
DUR = 1_430_000
FPS = vm.FPS


def shot(seed: int) -> np.ndarray:
    return np.random.default_rng(seed).integers(20, 235, vm.THUMB_W * vm.THUMB_H).astype(np.float32)


BLANK = np.full(vm.THUMB_W * vm.THUMB_H, 250.0, np.float32)


def scene(seed: int):
    """A stretch of its own story: a new picture every two seconds."""
    return lambda ms: shot(seed * 10_000 + ms // 2000)


def song(seed: int = 1, blank_first_ms: int = 0):
    return lambda ms: BLANK if ms < blank_first_ms else shot(seed * 10_000 + 5000 + ms // 2000)


class Episode:
    """An episode as ``[(from_ms, until_ms, pictures, at_ms_of_the_pictures)]``."""

    def __init__(self, *parts, duration_ms: int = DUR):
        self.parts, self.duration_ms = parts, duration_ms

    def frame(self, ms: int) -> np.ndarray:
        for start, end, pictures, offset in self.parts:
            if start <= ms < end:
                return pictures(ms - start + offset)
        return shot(999_999_000 + ms // 2000)

    def _frames(self, times) -> vm.Frames:
        return vm.frames(times, np.stack([self.frame(int(t)) for t in times]) if len(times) else np.zeros((0, 576)))

    def pictures(self, lo: int, hi: int) -> vm.Frames:
        step = 1000 // FPS
        return self._frames(np.arange(max(0, lo), min(hi, self.duration_ms), step))

    def sparse(self, lo: int, hi: int) -> vm.Frames:
        return self._frames(np.arange(max(0, lo) + 400, min(hi, self.duration_ms), 3100))


def episode(start_ms: int, *, seed: int = 1, story: int = 3, blank: int = 0, song_ms: int = SONG_MS, skip: int = 0):
    """Story, the song from ``start_ms`` (its first ``skip`` ms left out), then other pictures."""
    return Episode(
        (0, start_ms, scene(story), 0),
        (start_ms, start_ms + song_ms - skip, song(seed, blank), skip),
        (start_ms + song_ms - skip, DUR, scene(story + 50), 0),
    )


def reference(start_ms: int, **kw) -> ep.Song:
    return ep.read_song(episode(start_ms, **kw).pictures, start_ms, start_ms + SONG_MS, DUR)


def refs(**kw) -> list[ep.Song]:
    return [reference(1_310_063, story=11, **kw), reference(1_282_119, story=12, **kw)]


def ask(target: Episode, songs) -> ep.Found | None:
    keys = target.sparse(max(target.duration_ms // 2, target.duration_ms - ep.SCAN_MS), target.duration_ms)
    return ep.propose(iter(songs), keys, target.pictures, target.duration_ms)


def close(found: ep.Found, start: int, end: int) -> bool:
    return abs(found.start_ms - start) <= 500 and abs(found.end_ms - end) <= 500


@pytest.mark.parametrize("start", [1_122_000, 1_310_981])
def test_the_whole_ending_is_found_wherever_in_the_file_it_starts(start):
    assert close(ask(episode(start), refs()), start, start + SONG_MS)


def test_a_story_scene_right_after_the_song_is_not_taken_in():
    # S4E23: the ending is 20:23.06 to 21:52.98 and a story scene follows at once
    found = ask(episode(1_223_060), refs())
    assert close(found, 1_223_060, 1_312_980)


def test_a_finale_with_only_the_end_of_the_song_gives_no_proposal():
    # S8E9: only 22:38.75 to 23:19.94 of the song plays; an end taken from the length would skip 48 s of story
    assert ask(episode(1_358_750, skip=SONG_MS - 41_190), refs()) is None


def test_story_shown_under_the_end_of_the_credits_gives_no_proposal():
    start = 1_310_000
    covered = Episode(
        (0, start, scene(3), 0),
        (start, start + SONG_MS - 15_000, song(), 0),
        (start + SONG_MS - 15_000, DUR, scene(70), 0),
    )
    assert ask(covered, refs()) is None


def test_a_song_still_on_screen_after_the_known_length_gives_no_proposal():
    start = 1_300_000
    held = Episode(
        (0, start, scene(3), 0),
        (start, start + SONG_MS, song(), 0),
        (start + SONG_MS, DUR, lambda ms: song()(SONG_MS - 500), 0),  # its last picture stays up
    )
    assert ask(held, refs()) is None


def test_a_song_starting_on_an_almost_blank_picture_is_found_from_the_detail_after_it():
    songs = refs(blank=1500)
    assert close(ask(episode(1_310_000, blank=1500), songs), 1_310_000, 1_310_000 + SONG_MS)


def test_an_edge_that_stays_blank_too_long_is_never_guessed():
    songs = refs(blank=10_000)
    assert ask(episode(1_310_000, blank=10_000), songs) is None


def test_another_song_is_no_match():
    assert ask(episode(1_310_000, seed=2), refs()) is None


def test_one_confirmed_episode_or_two_that_disagree_propose_nothing():
    assert ask(episode(1_310_000), refs()[:1]) is None
    assert ask(episode(1_310_000), [refs()[0], reference(1_300_000, seed=2, story=13)]) is None


def test_a_season_with_two_ending_songs_uses_the_one_this_episode_plays():
    songs = [reference(1_310_000, seed=2, story=21), *refs(), reference(1_200_000, seed=2, story=22)]
    assert close(ask(episode(1_250_000, seed=2), songs), 1_250_000, 1_250_000 + SONG_MS)
    assert close(ask(episode(1_250_000), songs), 1_250_000, 1_250_000 + SONG_MS)


def test_two_confirmed_episodes_must_both_find_the_song_in_the_episode(monkeypatch):
    songs, target = [*refs(), reference(1_200_000, story=22)], episode(1_250_000)
    where = {id(songs[0].frames): ep.Found(1_250_000, 1_339_970), id(songs[2].frames): ep.Found(1_250_100, 1_340_000)}
    monkeypatch.setattr(ep, "shared_ms", lambda a, b: SONG_MS)
    monkeypatch.setattr(ep, "find", lambda keys, pictures, song, earliest, latest: where.get(id(song.frames)))

    assert ask(target, songs[:2]) is None  # one of the two did not see it
    assert ask(target, songs) == ep.Found(1_250_000, 1_339_970)  # a third did
    where[id(songs[2].frames)] = ep.Found(1_250_000, 1_360_000)
    assert ask(target, songs) is None  # ... unless it puts it somewhere else


def test_only_other_episodes_with_an_ending_that_can_hold_the_song_are_witnesses():
    def confirmed(name, episode_number, length=SONG_MS):
        return ep.Confirmed(name, 1_300_000, 1_300_000 + length, DUR, episode_number)

    near, far, copy = confirmed("near", 3), confirmed("far", 9), confirmed("near-4k", 3, SONG_MS + 1)
    itself = confirmed("other file of episode 2", 2)
    short, longer = confirmed("short", 4, 30_000), confirmed("through the preview", 5, SONG_MS + 31_000)

    assert ep.references([far, copy, longer, near, itself, short], 2, 6) == [near, longer, far]
    assert ep.references([far, near, confirmed("x", 4)], 2, 2) == [near, confirmed("x", 4)]  # the nearest ones
    assert ep.references([near, copy], 2, 6) == [near]  # a second file of an episode is no second witness
    assert ep.references([confirmed("x", 4, SONG_MS + 130_000)], 2, 6) == []  # too long for a song and a preview


def test_an_ending_in_the_first_half_of_the_file_is_never_proposed():
    assert ask(episode(500_000), refs()) is None


def test_a_reference_that_is_not_the_length_of_an_ending_song_is_not_one():
    assert ep.read_song(episode(1_400_000).pictures, 1_400_000, 1_410_000, DUR) is None


# -- skips that run on through the next-episode preview -------------------------------------------------------------

CARD_MS = 2_000  # the "next episode" card every preview opens with


def card(ms: int) -> np.ndarray:
    return shot(888_888)


def followed(start_ms: int, after_ms: int, *, story: int, preview: bool = True, names=None, closing=False) -> Episode:
    """Story, the song, then ``after_ms`` more: the card and this episode's own preview, or a story scene."""
    end = start_ms + SONG_MS
    opening = [(end, end + CARD_MS, card, 0)] if preview else []
    sung = [(start_ms, end, song(), 0)]
    if names:
        a, b = names
        sung.insert(0, (start_ms + a, start_ms + b, scene(story + 70), 0))
    last = [(end + after_ms - 4_000, end + after_ms, card, 0)] if closing else []
    return Episode(
        (0, start_ms, scene(story), 0),
        *sung,
        *opening,
        *last,
        (end + (CARD_MS if preview else 0), end + after_ms, scene(story + 50), 0),
        duration_ms=end + after_ms,
    )


def to_the_end(start_ms: int, after_ms: int, **kw) -> ep.Song:
    """A confirmed skip that runs through the preview to the end of its file."""
    e = followed(start_ms, after_ms, **kw)
    return ep.read_song(e.pictures, start_ms, e.duration_ms, e.duration_ms)


def previews(**kw) -> list[ep.Song]:
    return [to_the_end(1_310_063, 31_030, story=11, **kw), to_the_end(1_282_119, 32_700, story=12, **kw)]


def test_two_previews_share_the_song_and_the_card_they_open_with():
    a, b = previews()
    assert abs(ep.shared_ms(a, b) - (SONG_MS + CARD_MS)) <= 250
    a, b = previews(preview=False)
    assert abs(ep.shared_ms(a, b) - SONG_MS) <= 250


def test_names_that_differ_for_a_while_inside_the_song_do_not_end_it():
    a = to_the_end(1_310_063, 31_030, story=11, preview=False, names=(44_000, 49_000))
    b = to_the_end(1_282_119, 32_700, story=12, preview=False)
    assert abs(ep.shared_ms(a, b) - SONG_MS) <= 250


def test_previews_that_close_on_the_same_card_still_share_only_the_song():
    a = to_the_end(1_310_063, 31_030, story=11, closing=True)
    b = to_the_end(1_282_119, 31_030, story=12, closing=True)
    assert abs(ep.shared_ms(a, b) - (SONG_MS + CARD_MS)) <= 250


def test_a_song_that_matches_again_after_differing_for_long_is_not_cut_there():
    # JUJUTSU KAISEN: 60 s in, two references differ for longer than a name does, then show the same pictures again
    a = to_the_end(1_310_063, 16_000, story=11, preview=False, names=(62_000, 76_000))
    b = to_the_end(1_282_119, 16_000, story=12, preview=False)
    assert ep.shared_ms(a, b) is None


def test_sharing_much_less_than_an_owner_end_inside_the_file_says_nothing():
    a = to_the_end(1_310_063, 31_030, story=11, preview=False, names=(62_000, SONG_MS))
    b = ep.read_song(episode(1_282_119, story=12).pictures, 1_282_119, 1_282_119 + SONG_MS, DUR)
    assert ep.shared_ms(a, b) is None


def test_skips_that_stop_short_of_the_song_end_say_nothing_about_where_it_ends():
    short = [
        ep.read_song(episode(start, story=seed).pictures, start, start + 70_000, DUR)
        for start, seed in ((1_310_063, 11), (1_282_119, 12))
    ]
    assert ep.shared_ms(*short) is None


@pytest.mark.parametrize(("after", "preview"), [(29_300, True), (32_700, True), (31_030, False)])
def test_a_preview_after_the_song_is_skipped_to_the_end_of_the_file(after, preview):
    target = followed(1_300_000, after, story=13, preview=preview)
    assert close(ask(target, previews()), 1_300_000, target.duration_ms)


@pytest.mark.parametrize("after", [45_000, 57_000, 120_000])  # S5E16, S7E4: story follows the song
def test_a_story_scene_after_the_song_stops_the_skip_with_the_song(after):
    target = followed(1_233_000, after, story=13, preview=False)
    assert close(ask(target, previews()), 1_233_000, 1_233_000 + SONG_MS)


def test_references_that_stop_with_the_song_never_reach_the_end_of_the_file():
    songs = [*refs()[:1], to_the_end(1_282_119, 31_030, story=12)]
    target = followed(1_300_000, 31_030, story=13)
    assert close(ask(target, songs), 1_300_000, 1_300_000 + SONG_MS)


# -- the background pass --------------------------------------------------------------------------------------------


class Files:
    """A store that knows three episodes of one season, two of them confirmed by the owner."""

    def __init__(self):
        self.episodes = {
            "a": episode(1_310_063, story=11),
            "b": episode(1_282_119, story=12),
            "c": episode(1_122_000, story=13),
        }
        self.truth = [
            (
                v,
                "plex:7",
                {"credits": [start, start + SONG_MS]},
                0.0,
                json.dumps({"season": 2, "episode": n, "duration_ms": DUR}),
            )
            for n, (v, start) in enumerate((("a", 1_310_063), ("b", 1_282_119)), 1)
        ]

    def truth_cases(self):
        return self.truth

    def catalogue(self):
        return [
            {"version_id": v, "server_id": "plex", "metadata": {"show_key": "7", "season": 2, "episode": n}}
            for n, v in enumerate("abc", 1)
        ]

    def get_media(self, version_id):
        return type("Media", (), {"canonical_path": version_id, "duration_ms": DUR})()

    def analysed_ids(self):
        return []


class Record:
    def __init__(self):
        self.rows, self.on = [], False

    def record(self, name, version_id, kind, logic, would, actual, *, claim, acted):
        assert acted is False  # written down here, acted on only once it changes a pick
        self.rows.append((name, version_id, kind, would, claim))

    def drop_unacted(self, name, versions, keep):
        pass

    def waiting_to_act(self, name):
        return []

    def acting(self, name):
        return self.on


def test_the_pictures_wait_when_plex_starts_playing_while_an_episode_is_looked_at(monkeypatch):
    state, playing, looked = {"self_reliance_resolve": 9e9}, [], []
    reliance = examine.SelfReliance(
        type("Service", (), {"store": Files()})(),
        type("State", (), {"get": lambda self, k, d=None: state.get(k, d), "put": lambda self, k, v: None})(),
        Record(),
        hold=lambda: bool(playing),
    )
    monkeypatch.setattr(reliance, "_next", lambda now: "c")
    monkeypatch.setattr(reliance, "watch_pictures", lambda now: looked.append(now))
    monkeypatch.setattr(reliance, "watch_previews", lambda now: looked.append(now))
    monkeypatch.setattr(reliance.talk, "watch", lambda now: looked.append(now))
    monkeypatch.setattr(reliance, "look", lambda version_id, now: None)
    reliance.run(1e9)
    assert looked == [1e9, 1e9, 1e9]
    monkeypatch.setattr(reliance, "look", lambda version_id, now: playing.append(True))
    reliance.run(2e9)
    assert looked == [1e9, 1e9, 1e9]


def test_a_file_that_cannot_be_read_is_tried_again_later_not_taken_for_one_without_the_song(monkeypatch):
    files, record, state = Files(), Record(), {}
    files.episodes["c"].sparse = lambda lo, hi: (_ for _ in ()).throw(OSError("no pictures could be read"))
    reliance = examine.SelfReliance(
        type("Service", (), {"store": files})(),
        type("State", (), {"get": state.get, "put": state.__setitem__})(),
        record,
        make_eyes=lambda path, cfg: files.episodes[path],
    )
    assert reliance.watch_pictures(1.0) is False and state == {}
    assert reliance._pictures_due(2.0) is None  # other episodes come first ...
    assert reliance._pictures_due(1.0 + examine.RETRY_S)[0] == "c"  # ... and it gets another try


@pytest.mark.parametrize(
    ("standing", "written"),
    [
        ((shadow.ENDING_PICTURES, None), shadow.ENDING_PICTURES),
        ((shadow.ENDING_FILL, None), shadow.ENDING_FILL),
        (None, None),
    ],
    ids=["a skip to correct", "a missing skip", "neither"],
)
def test_the_pass_writes_down_what_it_would_skip_looks_once_and_changes_nothing(monkeypatch, standing, written):
    files, record, state = Files(), Record(), {}
    reliance = examine.SelfReliance(
        type("Service", (), {"store": files})(),
        type("State", (), {"get": state.get, "put": state.__setitem__})(),
        record,
        make_eyes=lambda path, cfg: files.episodes[path],
    )
    monkeypatch.setattr(reliance, "_standing", lambda version_id, span: standing)
    monkeypatch.setattr(reliance, "_second_look", lambda version_id: pytest.fail("watching only"))
    while reliance.watch_pictures(1.0):
        pass
    if written is None:
        assert record.rows == []
        return
    # the confirmed episodes have only one other to learn from, so nothing is said about them
    ((name, version_id, kind, would, claim),) = record.rows
    assert (name, version_id, kind, claim) == (written, "c", "credits", True)
    assert abs(would["span"][0] - 1_122_000) <= 500 and abs(would["span"][1] - (1_122_000 + SONG_MS)) <= 500
    assert not shadow.CAPABILITIES[written].model
