"""Scenes of the episode with names over them under Plex's credits skip (``shadow.STORY_INSIDE``): the My Hero Academia
finales that decided the rule, written down while watching and put to the owner only once the ability is on. The model's
answers and the episodes' pictures are stand-ins (its answers per tenth of the skip as measured on the real files); the
store, the analysis, the approval cards and the sender are real."""

import json
from types import SimpleNamespace

import numpy as np
import pytest

from media_preview_generator.reprise import approvals, examine, localvision, shadow, storyunder
from media_preview_generator.reprise import visionmatch as vm
from media_preview_generator.reprise.eyes import OutOfBudget
from media_preview_generator.reprise.shadow import STORY_INSIDE
from tests.reprise.test_approvals import analyse, lab, plex_credits, ranges_of, totals  # noqa: F401  (lab: fixture)
from tests.reprise.test_autosend import T0

# (Plex's credits skip, the model's "scene" (S) or "artwork" (a) at each tenth of it)
S2E25 = ((1_276_963, 1_352_963), "SSSSSSSSSS")  # the closing ceremony, names beside it
S8E9 = ((1_314_440, 1_398_440), "SSSSSaSSSS")  # the epilogue with names, then the ending song
S8E11 = ((1_254_072, 1_400_085), "SSSSSSSSSS")  # the "8 years later" cards
S6E25 = ((1_339_764, 1_401_960), "SSaaSaaaSa")  # eight seconds of scene, then the names over the sky


def scene(seed):
    v = np.random.default_rng(seed).normal(size=64)
    return (v - v.mean()) / np.linalg.norm(v - v.mean())


class Seen:
    """One file as the check sees it: ``look(t)`` seeds the picture at ``t``; ``answers`` is the model's reading of the
    spots, in order (None: the model is off or fails)."""

    def __init__(self, look, answers="", *, model=True, out_of_budget=False, readable=True):
        self.look, self.answers, self.model, self.out_of_budget = look, answers, model, out_of_budget
        self.readable = readable
        self.asked = 0

    def pictures(self, lo, hi):
        times = np.arange(max(0, lo), hi if self.readable else 0, 1_000)
        unit = np.array([scene(self.look(int(t))) for t in times], dtype=np.float32).reshape(-1, 64)
        return vm.Frames(times, unit, np.zeros(len(times)), np.zeros(len(times), dtype=bool))

    def underneath(self, times):
        if self.out_of_budget:
            raise OutOfBudget
        self.asked += len(times)
        return [{"S": True, "a": False}.get(a) for a in self.answers[: len(times)].ljust(len(times), "?")]


def own(t):
    return t // 4_000  # this episode's own scenes


def other(t):
    return 100_000 + t // 4_000


def tails(look=other, count=3, duration=1_401_000):
    return [Seen(look).pictures(duration - storyunder.TAIL_MS, duration) for _ in range(count)]


@pytest.mark.parametrize(
    ("finale", "story"), [(S2E25, True), (S8E9, True), (S8E11, True), (S6E25, False)], ids=["s2", "s8e9", "s8e11", "s6"]
)
def test_a_finale_whose_skip_shows_its_own_scenes_is_told_from_one_that_rolls_names_over_the_sky(finale, story):
    marker, answers = finale

    found = storyunder.names_over_story(marker, Seen(own, answers), tails)

    assert found.story is story and found.seen == answers.count("S")


def test_an_ordinary_ending_sequence_is_never_shown_to_the_model():
    marker = (1_310_900, 1_400_900)
    eyes = Seen(own, "SSSSSSSSSS")  # the model would call the animation a scene

    found = storyunder.names_over_story(marker, eyes, lambda: tails(own, duration=1_432_000))

    assert not found.story and eyes.asked == 0


@pytest.mark.parametrize(
    ("eyes", "others"),
    [
        (Seen(own, "SSSSSSSSSS"), lambda: []),
        (Seen(own, "SSSSSSSSSS", readable=False), tails),
        (Seen(own, "SSSSSSSSSS", model=False), tails),
        (Seen(own, "SSSSSSSS??"), tails),
        (Seen(own, out_of_budget=True), tails),
    ],
    ids=["no other episode", "unreadable file", "model off", "model fails twice", "no budget"],
)
def test_nothing_is_concluded_when_it_cannot_be_told(eyes, others):
    assert storyunder.names_over_story(S2E25[0], eyes, others) is None


@pytest.mark.parametrize(
    ("answer", "scene_under"), [("scene", True), ("artwork", False), ("credits", None), (None, None)]
)
def test_the_models_picture_answer_is_read(monkeypatch, answer, scene_under):
    content = json.dumps({"picture": answer} if answer else {})
    monkeypatch.setattr(localvision, "_open", lambda request, timeout: {"choices": [{"message": {"content": content}}]})

    assert localvision.judge_underneath(localvision.Config(True), b"jpeg") is scene_under


# ── the ability ─────────────────────────────────────────────────────────────────────────────────────────────────

SKIP = (30_000, 60_000)  # Plex's skip over the finale's closing scenes; the files run 100 seconds
ENDING = (80_000, 100_000)  # and over its credits


class State(dict):
    put = dict.__setitem__


@pytest.fixture
def show(lab, monkeypatch):  # noqa: F811
    """A season of two episodes, Plex with a credits skip on each; only the last one's shows its own scenes."""
    monkeypatch.setattr(localvision, "config", lambda: localvision.Config(True))
    monkeypatch.setattr(localvision, "model_ready", lambda cfg, timeout=5: True)
    monkeypatch.setattr(lab.service, "queue_episode_analysis", lambda version_id: queued.append(version_id))
    queued, seen, answers = [], {}, {}
    episodes = []
    for number in (1, 2):
        ep = lab.episode(number)
        found = {"kind": "credits", "start_ms": SKIP[0], "end_ms": SKIP[1], "source": "plex"}
        lab.refresh(ep, candidates=[found])
        episodes.append(ep)
        answers[str(ep.path)] = "SSSSSSSSSS" if number == 2 else "aaaaaaaaaa"

    def make_eyes(path, cfg):
        number = sum(path.encode())  # each file shows its own scenes

        def look(t):  # one ending sequence for all of them
            return t // 4_000 if t >= ENDING[0] else number * 100_000 + t // 4_000

        seen[path] = Seen(look, answers.get(path, ""))
        return seen[path]

    record = shadow.Shadow(lab.service)
    lab.service.selfreliance = reliance = examine.SelfReliance(lab.service, State(), record, make_eyes=make_eyes)
    return SimpleNamespace(
        first=episodes[0], last=episodes[1], record=record, reliance=reliance, queued=queued, answers=answers
    )


def analysed(lab, ep):  # noqa: F811
    analyse(lab, ep, others=[plex_credits(ep, *SKIP), plex_credits(ep, *ENDING)])
    lab.plex_markers[str(ep.number)] = [
        {"kind": "credits", "start_ms": start, "end_ms": end} for start, end in (SKIP, ENDING)
    ]


def untouched(lab, ep):  # noqa: F811
    """Nothing was approved, so nothing was sent: every skip of the episode is still only proposed."""
    return {r.review_status for r in ranges_of(lab, ep, "credits")} == {"proposed"}


def test_the_finale_is_looked_at_first_and_only_written_down_while_watching(lab, show):  # noqa: F811
    analysed(lab, show.last)

    assert show.reliance.watch_stories(T0)

    [row] = show.record.rows_of(show.last.vid)
    assert row["name"] == STORY_INSIDE and row["would"]["span"] == list(SKIP) and row["claim"]
    show.reliance.raise_stories(T0)
    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 0} and show.queued == [] and untouched(lab, show.last)

    assert show.reliance.watch_stories(T0)  # the other episode: nothing to say
    assert show.record.rows_of(show.first.vid) == [] and not show.reliance.watch_stories(T0)


def test_it_steps_aside_while_episodes_wait_for_their_own_look(lab, show, monkeypatch):  # noqa: F811
    looked, waiting = [], ["episode"]
    for name in ("_hold", "_paused"):
        monkeypatch.setattr(show.reliance, name, lambda: False)
    for name in ("settle", "look", "watch_pictures", "fill_next", "raise_stories", "watch_previews"):
        monkeypatch.setattr(show.reliance, name, lambda *_: None)
    monkeypatch.setattr(show.reliance, "_next", lambda now: waiting[0] if waiting else None)
    due = (show.first.vid, SKIP, False, [show.last.vid], "always one more")
    monkeypatch.setattr(show.reliance, "_story_due", lambda now: due)
    nothing = storyunder.Check(False, "", None, 0)
    monkeypatch.setattr(storyunder, "names_over_story", lambda *_: looked.append(1) or nothing)

    start = 1e9
    show.reliance.run(start)  # the first look comes at once
    show.reliance.run(start + 120)
    assert len(looked) == 1
    show.reliance.run(start + examine.STORY_GAP_S)
    assert len(looked) == 2
    waiting.clear()  # nothing else to look at: one every pass
    show.reliance.run(start + examine.STORY_GAP_S + 120)
    assert len(looked) == 3


def test_the_episodes_ordinary_ending_does_not_take_back_what_was_found_earlier_in_it(lab, show):  # noqa: F811
    spans = (SKIP, ENDING)
    lab.refresh(
        show.last, candidates=[{"kind": "credits", "start_ms": a, "end_ms": b, "source": "plex"} for a, b in spans]
    )

    while show.reliance.watch_stories(T0):
        pass

    [row] = show.record.rows_of(show.last.vid)
    assert row["would"]["span"] == list(SKIP)


def test_once_on_it_asks_with_the_story_card_and_sends_nothing(lab, show):  # noqa: F811
    analysed(lab, show.last)
    show.reliance.watch_stories(T0)
    show.record.turn_on(STORY_INSIDE)

    show.reliance.raise_stories(T0)

    assert totals(lab) == {"sure": 0, "needs": 1, "ready": 0}
    [item] = approvals.season_plan(lab.service, "Community", 1)["needs"]
    assert item["story"] == {"start_ms": SKIP[0], "end_ms": SKIP[1]} and item["how_sure"] is None
    assert (item["start_ms"], item["end_ms"]) == ENDING  # what approving would leave: the real credits alone
    assert item["reason"].startswith("Plex's credits skip covers a story scene (0:30 to 1:00).")
    assert untouched(lab, show.last)


def test_an_episode_without_an_analysis_of_that_skip_is_analysed_first(lab, show):  # noqa: F811
    lab.plex_markers[str(show.last.number)] = [{"kind": "credits", "start_ms": SKIP[0], "end_ms": SKIP[1]}]
    show.reliance.watch_stories(T0)
    show.record.turn_on(STORY_INSIDE)

    show.reliance.raise_stories(T0)
    show.reliance.raise_stories(T0)

    assert show.queued == [show.last.vid]  # asked for once
    analysed(lab, show.last)
    show.reliance.raise_stories(T0)
    assert totals(lab)["needs"] == 1


def test_a_skip_the_owner_kept_is_not_asked_about_again(lab, show):  # noqa: F811
    analysed(lab, show.last)
    lab.store.save_story_under(show.last.vid, *SKIP, 100_000, story=True, basis="picture", from_ms=None, seen=3, now=T0)
    approvals.decide(lab.service, show.last.vid, lab.revision(show.last), "credits", "keep")
    show.reliance.watch_stories(T0)
    show.record.turn_on(STORY_INSIDE)

    show.reliance.raise_stories(T0)

    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 0}


def test_an_episode_the_owner_answered_for_is_not_asked_about(lab, show):  # noqa: F811
    analysed(lab, show.last)
    approvals.decide(
        lab.service, show.last.vid, lab.revision(show.last), "credits", "skip", start_ms=ENDING[0], end_ms=ENDING[1]
    )
    show.reliance.watch_stories(T0)
    show.record.turn_on(STORY_INSIDE)
    before = totals(lab)

    show.reliance.raise_stories(T0)

    assert totals(lab) == before and lab.store.story_under_open([show.last.vid]) == {}


def found(lab, show, number, seen, *, finale=False):  # noqa: F811
    """An analysed episode the watching pass wrote a finding down for."""
    ep = lab.episode(number)
    analysed(lab, ep)
    would = {"span": list(SKIP), "seen": seen, "finale": finale}
    show.record.record(STORY_INSIDE, ep.vid, "credits", storyunder.NAMED_BASIS, would, None, claim=True)
    return ep


def asked_about(lab, show):  # noqa: F811
    """The episodes with a story card, after one more pass."""
    show.reliance.raise_stories(T0)
    plan = approvals.season_plan(lab.service, "Community", 1)
    return {item["episode"] for item in plan["needs"] if item.get("story")}


def test_at_most_three_cards_wait_at_once_the_clearest_first(lab, show):  # noqa: F811
    episodes = {
        3: found(lab, show, 3, 8, finale=True),
        4: found(lab, show, 4, 10),
        5: found(lab, show, 5, 9, finale=True),
        6: found(lab, show, 6, 9),
    }
    show.record.turn_on(STORY_INSIDE)

    assert asked_about(lab, show) == {4, 5, 6}
    assert asked_about(lab, show) == {4, 5, 6}

    approvals.decide(lab.service, episodes[4].vid, lab.revision(episodes[4]), "credits", "keep")

    assert asked_about(lab, show) == {3, 5, 6}


def test_a_card_plex_no_longer_serves_the_skip_of_makes_room(lab, show):  # noqa: F811
    for number, seen in ((3, 10), (4, 10), (5, 10), (6, 8)):
        found(lab, show, number, seen)
    show.record.turn_on(STORY_INSIDE)
    assert asked_about(lab, show) == {3, 4, 5}

    lab.plex_markers["3"] = [{"kind": "credits", "start_ms": ENDING[0], "end_ms": ENDING[1]}]

    assert asked_about(lab, show) == {4, 5, 6}


def test_never_a_card_where_the_owner_set_or_removed_the_credits_skip(lab, show):  # noqa: F811
    mine = found(lab, show, 3, 10)
    removed = found(lab, show, 4, 10)
    left = found(lab, show, 5, 8)
    approvals.decide(lab.service, mine.vid, lab.revision(mine), "credits", "skip", start_ms=ENDING[0], end_ms=ENDING[1])
    lab.store.save_no_skip([removed.vid], "credits", "change", [SKIP], T0)
    show.record.turn_on(STORY_INSIDE)

    show.reliance.raise_stories(T0)

    assert set(lab.store.story_under_open([mine.vid, removed.vid, left.vid])) == {left.vid}


@pytest.mark.parametrize(
    ("truth", "state"),
    [([1_358_750, 1_399_940], shadow.AGREED), ([1_314_440, 1_398_440], shadow.WRONG)],
    ids=["the owner's credits start after the scenes", "the owner kept Plex's skip"],
)
def test_a_written_down_skip_is_judged_by_where_the_owners_credits_start(truth, state):
    would = {"span": list(S8E9[0])}

    assert shadow.judge_row(STORY_INSIDE, would, None, truth, 1_431_600) == state
