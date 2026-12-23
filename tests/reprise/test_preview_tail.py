"""Credits that run on through the next-episode preview (``previewtail``). The numbers are My Hero Academia: a 1431 s
episode whose 90 s ending song stops 31 s before the end, then a preview that opens and closes on a title card. In S7E4
a story scene comes between the song and the preview."""

import json

import numpy as np
import pytest

from media_preview_generator.markers.store import MarkerStore
from media_preview_generator.reprise import examine, previewtail, replay, shadow, signals
from media_preview_generator.reprise.models import Lesson
from media_preview_generator.reprise.store import RepriseStore

DUR = 1_431_102
SONG = (1_310_100, 1_400_100)
ANSWER = replay.Answer(*SONG, "suggested", False, "online")
# what 94 of the show's confirmed episodes taught: the owner runs on to the end when the databases stop this far short
TAUGHT = Lesson("credits", "edge", "end", "online", final=True, gap_lo_ms=29_334, gap_hi_ms=32_733, episodes=94, of=94)


def case(number=1, *, duration=DUR, song=SONG, truth=None):
    online = {"kind": "credits", "start_ms": song[0], "end_ms": song[1], "sources": ["theintrodb"]}
    plex = {"kind": "credits", "start_ms": song[0], "end_ms": song[1], "source": "plex"}
    truths = {"credits": truth} if truth else {}
    return replay.Case(f"c{number}", "plex:mha", 2, number, duration, [], [plex], [online], [], [], [], truths)


class Eyes:
    """Sound of the length asked for, and the frames of an episode: a title card for ``card_ms`` from ``card_at``, story
    footage otherwise, and the closing card in the last three seconds."""

    def __init__(self, *, card_at=SONG[1], card_ms=2_500, duration=DUR, heard=True, model=True, dead=()):
        self.card, self.duration, self.heard, self.model, self.dead = (
            (card_at, card_at + card_ms),
            duration,
            heard,
            model,
            dead,
        )
        self.frames, self.unanswered = 0, False

    def samples(self, lo, hi):
        return np.zeros((hi - lo) * signals.SAMPLE_RATE // 1000 if self.heard else 0, dtype=np.float32)

    def scene(self, ms):
        if ms in self.dead:
            self.unanswered = True
            return None
        if self.card[0] <= ms < self.card[1] or ms >= self.duration - 3_000:
            return "preview", True
        return ("credits", True) if ms < SONG[1] else ("story", False)

    def scenes(self, times):
        if not self.model:
            raise previewtail.refine.OutOfBudget
        self.frames += len(times)
        return [self.scene(t) for t in times]


def test_a_gap_the_shows_confirmed_episodes_run_through_is_taught():
    assert previewtail.taught(case(), ANSWER, [TAUGHT]) == TAUGHT


@pytest.mark.parametrize(
    ("duration", "end_ms"),
    [
        (1_431_400, 1_390_000),  # S7E4: song, story scene, preview: 41 s short
        (1_431_500, 1_386_400),  # S4E1: 45 s short
        (1_420_000, 1_400_100),  # 20 s short is what the ordinary lesson already moves
        (1_461_000, 1_400_100),  # more than a preview
    ],
)
def test_a_gap_the_lesson_does_not_cover_is_not_claimed(duration, end_ms):
    song = (end_ms - 90_000, end_ms)
    answer = replay.Answer(*song, "suggested", False, "online")
    assert previewtail.taught(case(duration=duration, song=song), answer, [TAUGHT]) is None


@pytest.mark.parametrize(
    "lesson",
    [
        Lesson("credits", "edge", "end", "online", final=True, gap_lo_ms=29_334, gap_hi_ms=32_733, episodes=4, of=4),
        Lesson("credits", "edge", "end", "online", final=True, gap_lo_ms=29_334, gap_hi_ms=32_733, episodes=5, of=12),
        Lesson("credits", "edge", "end", "vision", final=True, gap_lo_ms=29_334, gap_hi_ms=32_733, episodes=35, of=35),
        Lesson("credits", "edge", "end", "online", delta_ms=31_000, episodes=94, of=94),
    ],
    ids=["too few episodes", "not dependable", "of a source that says nothing", "not a run-to-the-end lesson"],
)
def test_no_lesson_no_claim(lesson):
    assert previewtail.taught(case(), ANSWER, [lesson]) is None


def test_a_start_only_one_source_stands_on_is_not_claimed():
    # S3E17: only the databases put the start there (Plex's marker 5.6 s later); it is 1.6 s early
    alone = case()
    alone.plex = [{**alone.plex[0], "start_ms": SONG[0] + 5_642}]
    assert previewtail.taught(alone, ANSWER, [TAUGHT]) is None


def test_a_stretch_that_opens_and_ends_on_the_preview_is_no_story():
    assert previewtail.look([], *SONG, DUR, Eyes()) is True


def test_a_card_already_up_when_the_answer_ends_counts():
    # S2E18: the answer ends 2 s late, so the card is gone half a second after it
    assert previewtail.look([], *SONG, DUR, Eyes(card_at=SONG[1] - 2_000)) is True


@pytest.mark.parametrize(
    ("marks", "eyes"),
    [
        ([], Eyes(card_at=1_410_000)),  # S7E4: the story carries on before the preview's card
        ([], Eyes(card_ms=0)),  # a story scene instead of a preview: no card
        ([["Ending", 1_310_000, 1_400_100], ["Epilogue", 1_400_100, DUR]], Eyes()),
        ([], Eyes(duration=DUR + 60_000)),  # the file ends on story footage
    ],
    ids=["story before the card", "no card", "story chapter", "ends on story"],
)
def test_story_in_the_stretch_is_never_added(marks, eyes):
    assert previewtail.look(marks, *SONG, DUR, eyes) is False


@pytest.mark.parametrize(
    "eyes",
    [Eyes(model=False), Eyes(heard=False), Eyes(dead=(1_400_600,))],
    ids=["no model", "unreadable sound", "a frame not answered"],
)
def test_a_stretch_that_cannot_be_seen_is_neither_claimed_nor_refused(eyes):
    assert previewtail.look([], *SONG, DUR, eyes) is None


def test_the_story_after_the_credits_check_still_has_the_last_word(monkeypatch):
    monkeypatch.setattr(previewtail.postcredits, "detect", lambda *a: object())
    assert previewtail.look([], *SONG, DUR, Eyes()) is False


def test_acting_it_moves_only_the_end_never_makes_a_pick_sure_and_an_escalation_still_wins(monkeypatch):
    monkeypatch.setattr(examine, "replace", lambda pick, **kw: Pick(**{**vars(pick), **kw}))

    class Pick:
        def __init__(self, start_ms, end_ms, final=False, sure=False, notes=()):
            self.start_ms, self.end_ms, self.final, self.sure, self.notes = start_ms, end_ms, final, sure, notes

    tail = {
        "name": shadow.PREVIEW_TAIL,
        "kind": "credits",
        "would": {"span": [SONG[0], DUR]},
        "actual": {"span": list(SONG)},
        "claim": 1,
    }
    ask = {**tail, "name": shadow.ESCALATE, "would": {"escalate": "edges"}}
    picks = {"credits": Pick(*SONG, sure=True)}
    out, used = examine.apply(picks, [ask, tail], lambda name: True, DUR)
    moved = out["credits"]
    assert (moved.start_ms, moved.end_ms, moved.final, moved.sure) == (SONG[0], DUR, True, False)
    assert [r["name"] for r in used] == [shadow.PREVIEW_TAIL, shadow.ESCALATE]
    out, _ = examine.apply({"credits": Pick(*SONG)}, [tail], lambda name: True, DUR)
    assert not out["credits"].sure


def test_the_owners_answer_judges_it_and_a_run_over_story_is_a_story_cut():
    would, actual = {"span": [SONG[0], DUR]}, {"span": list(SONG)}
    assert shadow.judge_row(shadow.PREVIEW_TAIL, would, actual, [SONG[0], DUR], DUR) == shadow.AGREED
    assert shadow.judge_row(shadow.PREVIEW_TAIL, would, actual, list(SONG), DUR) == shadow.STORY_CUT


# ── the pass over the owner-answered episodes ───────────────────────────────────────────────────────────────────


class _State(dict):
    def put(self, key, value):
        self[key] = json.loads(json.dumps(value))


class _Media:
    canonical_path = "/tv/MHA/S02E01.mkv"
    duration_ms = DUR


def _reliance(tmp_path, monkeypatch, answered, eyes):
    class Svc:
        store = RepriseStore(MarkerStore(str(tmp_path / "m.db")))

    for i in range(answered):
        one = case(i, truth=[SONG[0], DUR])
        Svc.store.save_truth_case(f"v{i}", one.show, one.truth, i, json.dumps(one.to_json()))
    Svc.store.get_media = lambda version_id: _Media()
    monkeypatch.setattr(examine.localvision, "config", lambda: examine.localvision.Config(True, "http://m/v1", "m"))
    monkeypatch.setattr(examine.localvision, "model_ready", lambda cfg, timeout=5: True)
    record = shadow.Shadow(Svc())
    return examine.SelfReliance(Svc(), _State(), record, make_eyes=lambda path, cfg: eyes), record


def test_an_answered_episode_is_tested_with_the_lessons_of_the_others_only(tmp_path, monkeypatch):
    reliance, record = _reliance(tmp_path, monkeypatch, 5, Eyes())  # four others: one short of a lesson
    assert reliance.watch_previews(0.0) is False
    assert record.rows_of("v0") == []


def test_each_answered_episode_the_others_teach_is_looked_at_once_and_judged(tmp_path, monkeypatch):
    reliance, record = _reliance(tmp_path, monkeypatch, 6, Eyes())
    assert [reliance.watch_previews(0.0) for _ in range(7)] == [True] * 6 + [False]
    (row,) = record.rows_of("v0")
    assert row["name"] == shadow.PREVIEW_TAIL and row["would"] == {"span": [SONG[0], DUR]} and row["claim"]


def test_an_answered_episode_that_cannot_be_seen_is_tried_again_later(tmp_path, monkeypatch):
    eyes = Eyes(heard=False)
    reliance, record = _reliance(tmp_path, monkeypatch, 6, eyes)
    assert [reliance.watch_previews(0.0) for _ in range(7)] == [True] * 6 + [False]
    assert record.rows_of("v0") == []
    eyes.heard = True
    assert reliance.watch_previews(examine.RETRY_S + 1.0) is True
    assert record.rows_of("v0")
