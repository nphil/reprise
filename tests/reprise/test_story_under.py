"""Does Plex's credits skip cover story? The Atlanta cases that decided the rules: season 2 episode 8's skip over a
convenience-store scene is flagged, and the credits skips of the other episodes that were checked are not."""

import numpy as np
import pytest

from media_preview_generator.reprise import postcredits, storyunder
from media_preview_generator.reprise.eyes import OutOfBudget

CREDITS = ("credits", True)  # what the model reads in rolling credits: the picture and words on it
STORY = ("story", False)  # a scene of the story: no words on the picture


class FakeEyes:
    """The model's reading of frames: ``pictures`` is ``[(from_ms, (scene, words))]``; a frame shows the last picture at
    or before it. Nothing is audible (the sound is set apart where a test needs it)."""

    def __init__(self, pictures, *, model=True, answers=None, out_of_budget=False):
        self.pictures, self.model, self.answers, self.out_of_budget, self.frames = (
            pictures,
            model,
            answers,
            out_of_budget,
            0,
        )

    def samples(self, lo, hi):
        return np.zeros(0, dtype=np.float32)

    def scenes(self, times):
        if self.out_of_budget:
            raise OutOfBudget
        self.frames += len(times)
        found = [next((p for f, p in reversed(self.pictures) if f <= t), None) for t in times]
        return found if self.answers is None else [s if i < self.answers else None for i, s in enumerate(found)]


def chapters_of(credits_start, scene_two, duration):
    return [("Credits", credits_start, scene_two), ("Scene 2", scene_two, duration)]


# (what Plex's final marker starts at, the "Scene 2" chapter, where talking returns, the file's length)
ATLANTA_FINAL = {
    "S1E10": (1_503_340, 1_544_330, None, 1_568_255),
    "S2E1": (1_748_000, 1_788_290, 1_783_500, 1_808_159),
    "S2E2": (1_529_900, 1_568_650, 1_554_900, 1_588_000),
    "S2E4": (1_505_380, 1_544_130, None, 1_563_488),
    "S2E6": (2_036_910, 2_075_409, None, 2_095_008),
    "S2E7": (1_585_900, 1_584_420, 1_617_500, 1_642_144),
    "S2E8": (1_575_144, 1_617_530, None, 1_636_639),
    "S2E9": (1_831_750, 1_871_620, 1_852_750, 1_892_064),
}


@pytest.mark.parametrize("episode", ATLANTA_FINAL)
def test_a_final_credits_skip_over_a_studio_logo_tail_is_not_questioned(episode, monkeypatch):
    start, scene_two, heard, duration = ATLANTA_FINAL[episode]
    monkeypatch.setattr(postcredits, "sound_candidate", lambda eyes, credits_start, length: heard)
    eyes = FakeEyes([(start, CREDITS)])  # the picture is credits to the end: "Scene 2" is only the logo

    found = storyunder.check((start, duration), duration, chapters_of(start, scene_two, duration), eyes)

    assert found is not None and not found.story


def test_a_final_skip_over_story_that_starts_well_after_it_does_is_flagged_where_the_story_starts(monkeypatch):
    start, duration, scene_two = 1_575_144, 1_636_639, 1_617_530
    monkeypatch.setattr(postcredits, "sound_candidate", lambda eyes, credits_start, length: None)
    eyes = FakeEyes([(start, CREDITS), (scene_two, STORY)])

    found = storyunder.check((start, duration), duration, chapters_of(start, scene_two, duration), eyes)

    assert found is not None and found.story and found.from_ms == scene_two and "chapters" in found.basis


def test_story_right_at_the_start_of_a_final_skip_is_not_a_skip_that_cut_it(monkeypatch):
    start, duration = 1_575_144, 1_636_639
    monkeypatch.setattr(postcredits, "sound_candidate", lambda eyes, credits_start, length: None)
    eyes = FakeEyes([(start, STORY)])

    found = storyunder.check((start, duration), duration, chapters_of(start, start + 2_000, duration), eyes)

    assert found is not None and not found.story


def test_a_credits_skip_inside_the_episode_whose_frames_show_story_is_flagged():
    start, end, duration = 1_477_144, 1_507_144, 1_636_639  # Atlanta season 2 episode 8's skip over the store scene
    eyes = FakeEyes([(0, STORY)])

    found = storyunder.check((start, end), duration, [], eyes)

    assert found is not None and found.story and found.seen == 3 and found.basis == storyunder.STORY_BASIS


@pytest.mark.parametrize(
    "pictures",
    [
        [(0, STORY), (1_483_000, CREDITS), (1_493_000, CREDITS)],  # one frame of three: not enough
        [(0, ("story", True))],  # credits rolling over footage have words on the picture
        [(0, ("black_logo", False))],
    ],
)
def test_a_credits_skip_inside_the_episode_needs_two_frames_of_story_without_words(pictures):
    found = storyunder.check((1_477_144, 1_507_144), 1_636_639, [], FakeEyes(pictures))

    assert found is not None and not found.story


@pytest.mark.parametrize(
    "eyes",
    [
        FakeEyes([(0, STORY)], model=False),
        FakeEyes([(0, STORY)], out_of_budget=True),
        FakeEyes([(0, STORY)], answers=1),
    ],
)
def test_nothing_is_concluded_when_the_model_cannot_answer(eyes):
    assert storyunder.check((1_477_144, 1_507_144), 1_636_639, [], eyes) is None


def test_a_final_skip_is_not_checked_without_the_model():
    assert storyunder.check((1_575_144, 1_636_639), 1_636_639, [], FakeEyes([], model=False)) is None


class Pictures:
    """Pictures by time: ``look(t)`` is the unit vector of the picture at ``t`` (two episodes that show the same scene
    at the same offset give the same vector)."""

    def __init__(self, look):
        self.look = look

    def pictures(self, lo, hi):
        from media_preview_generator.reprise import visionmatch as vm

        times = np.arange(lo, hi, 125)
        unit = np.array([self.look(int(t)) for t in times], dtype=np.float32)
        return vm.Frames(times, unit, np.zeros(len(times)), np.zeros(len(times), dtype=bool))


class Seen(Pictures):
    """Frames the model reads as story, and the pictures of the same file."""

    model = True
    frames = 0
    out_of_budget = False

    def samples(self, lo, hi):
        return np.zeros(0, dtype=np.float32)

    def scenes(self, times):
        return [STORY for _ in times]


def scene(seed):
    v = np.random.default_rng(seed).normal(size=64)
    return (v - v.mean()) / np.linalg.norm(v - v.mean())


def test_an_ending_the_model_calls_story_is_not_story_when_the_same_pictures_come_back_in_other_episodes():
    # My Hero Academia S4: the ending animation sits at the same offset in every episode and the model reads it as story
    marker = (1_310_900, 1_400_900)
    animation = Pictures(lambda t: scene(t // 30_000))  # a scene that changes every 30 s, at the same offset everywhere
    eyes = Seen(animation.look)

    found = storyunder.check(marker, 1_432_000, [], eyes, lambda: [Pictures(animation.look)] * 3)

    assert found is not None and not found.story and found.seen == 3


def test_a_stretch_no_other_episode_shows_is_still_story_and_a_season_without_other_episodes_proves_nothing():
    marker = (1_477_144, 1_507_144)
    mine = Pictures(lambda t: scene(t // 30_000))
    eyes = Seen(mine.look)
    elsewhere = Pictures(lambda t: scene(10_000 + t // 7_000))  # other scenes entirely

    assert storyunder.check(marker, 1_636_639, [], eyes, lambda: [elsewhere] * 3).story
    assert storyunder.check(marker, 1_636_639, [], eyes, lambda: []).story
