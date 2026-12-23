"""The newer abilities: what the picture and sound checks decide (with a scripted model), how a decision is judged against
the owner's answer, and how an ability earns, loses and is told about its right to act."""

import json

import numpy as np
import pytest

from media_preview_generator.markers.store import MarkerStore
from media_preview_generator.reprise import creditveto, examine, postcredits, refine, shadow, signals
from media_preview_generator.reprise.replay import Answer
from media_preview_generator.reprise.shadow import (
    AGREED,
    AUDIT,
    BOUNDARY,
    CHAPTER_FIT,
    CLOSE,
    ESCALATE,
    POST_CREDITS,
    SHOW_PATTERN,
    SILENT,
    STORY_CUT,
    TEXT_VETO,
    WRONG,
    judge_row,
)
from media_preview_generator.reprise.store import RepriseStore

DAY = 86400
DUR = 1_400_000


# ── the picture and sound ───────────────────────────────────────────────────────────────────────────────────────


def _talk_after_music(seconds=10):
    rate, rng = signals.SAMPLE_RATE, np.random.default_rng(1)
    t = np.arange(rate * seconds) / rate
    music = 0.3 * np.sin(2 * np.pi * 220 * t) + 0.2 * np.sin(2 * np.pi * 330 * t)
    talk = rng.normal(0, 0.15, len(t)) * 0.5 * (1 + np.sin(2 * np.pi * 4 * t))
    return np.concatenate([music, talk]).astype(np.float32)


def test_sound_events_find_talk_after_music_and_no_event_in_steady_music():
    found = signals.sound_events(_talk_after_music(), 100_000)
    assert [e.kind for e in found] == ["to_speech"]
    assert abs(found[0].at_ms - 110_000) <= 1500
    rate = signals.SAMPLE_RATE
    music = 0.3 * np.sin(2 * np.pi * 220 * np.arange(rate * 12) / rate)
    assert signals.sound_events(music.astype(np.float32), 0) == []


def test_speech_runs_ignore_short_talk_and_report_long_talk():
    audio = _talk_after_music()
    (run,) = signals.speech_runs(audio, 0, minimum_ms=3000)
    assert abs(run[0] - 10_000) <= 1500
    assert signals.speech_runs(audio, 0, minimum_ms=15_000) == []


def test_moments_join_a_picture_event_and_a_sound_event_that_are_close():
    events = [signals.Event(10_000, "black_in"), signals.Event(10_400, "to_music"), signals.Event(30_000, "cut")]
    found = signals.moments(events)
    assert [m.families for m in found] == [frozenset({"picture", "sound"}), frozenset({"picture"})]


# ── one edge ────────────────────────────────────────────────────────────────────────────────────────────────────


class Scripted:
    """Eyes whose picture events, sound events and model answers are given."""

    def __init__(self, picture=(), sound=(), scenes=None, budget=16):
        self._picture, self._sound, self._scenes = list(picture), list(sound), scenes or {}
        self.frames, self.budget = 0, budget
        self.model = True

    def pictures(self, lo, hi):
        return None

    def sound(self, lo, hi):
        return [e for e in self._sound if lo <= e.at_ms <= hi]

    def samples(self, lo, hi):
        return np.zeros(0, dtype=np.float32)

    def scenes(self, times):
        if self.frames + len(times) > self.budget:
            raise refine.OutOfBudget
        self.frames += len(times)
        return [self._scenes[t] if t in self._scenes else self._scenes.get("default") for t in times]


@pytest.fixture
def pictures(monkeypatch):
    def use(events):
        monkeypatch.setattr(refine.signals, "picture_events", lambda _frames: list(events))

    return use


def test_an_edge_the_picture_and_sound_both_show_is_confirmed_without_the_model(pictures):
    pictures([signals.Event(90_000, "cut")])
    eyes = Scripted(sound=[signals.Event(90_100, "to_music")])
    one = refine.refine_edge(eyes, "end", 90_010, DUR)
    assert one.status == refine.CONFIRMED and one.at_ms == 90_010 and eyes.frames == 0


def test_a_small_move_needs_both_signals_and_a_larger_one_also_needs_the_model_to_confirm(pictures):
    pictures([signals.Event(91_000, "black_in")])
    eyes = Scripted(sound=[signals.Event(91_100, "to_music")])
    one = refine.refine_edge(eyes, "end", 90_000, DUR)
    assert (one.status, one.at_ms, one.was_ms) == (refine.MOVED, 91_000, 90_000) and one.claims and eyes.frames == 0
    pictures([signals.Event(92_000, "black_in")])
    unasked = Scripted(sound=[signals.Event(92_100, "to_music")])
    assert not refine.refine_edge(unasked, "end", 90_000, DUR).claims
    shown = {90_500: ("credits", True), 91_500: ("credits", True), 92_500: ("story", False), 93_500: ("story", False)}
    asked = Scripted(sound=[signals.Event(92_100, "to_music")], scenes=shown)
    one = refine.refine_edge(asked, "end", 90_000, DUR)
    assert (one.status, one.at_ms) == (refine.MOVED, 92_000) and asked.frames == 4


def test_a_move_further_than_the_cross_checks_tolerance_is_never_made(pictures):
    pictures([signals.Event(96_000, "cut")])
    eyes = Scripted(sound=[signals.Event(96_100, "to_music")])
    one = refine.refine_edge(eyes, "end", 91_500, DUR)
    assert one.at_ms == 91_500 and one.status != refine.MOVED


def test_two_different_moments_are_left_to_the_owner_even_when_the_model_picks_one(pictures):
    pictures([signals.Event(88_000, "cut"), signals.Event(92_500, "cut")])
    sound = [signals.Event(88_050, "to_music"), signals.Event(92_550, "to_music")]
    story, credits = ("story", False), ("credits", True)
    # for an end: credits before the moment and story after it
    answers = {t: credits for t in (91_000, 92_000)} | {t: story for t in (93_000, 94_000)}
    one = refine.refine_edge(Scripted(sound=sound, scenes=answers), "end", 90_000, DUR)
    # exactly one moment holds up to the model, and still the edge stays where it was: the owner decides
    assert (one.status, one.at_ms, one.basis) == (refine.DISPUTED, 90_000, ())
    assert 92_500 in one.candidates and not one.claims
    every_frame_story = Scripted(sound=sound, scenes={"default": story})
    one = refine.refine_edge(every_frame_story, "end", 90_000, DUR)
    assert one.status == refine.DISPUTED and set(one.candidates) >= {88_000, 90_000, 92_500}
    assert not one.claims


def test_the_model_budget_ends_in_unresolved_not_a_guess(pictures):
    pictures([signals.Event(88_000, "cut"), signals.Event(92_500, "cut")])
    eyes = Scripted(sound=[signals.Event(88_050, "to_music"), signals.Event(92_550, "to_music")], budget=2)
    one = refine.refine_edge(eyes, "end", 90_000, DUR)
    assert one.status == refine.UNRESOLVED and not one.claims


# ── story after the credits ─────────────────────────────────────────────────────────────────────────────────────


def test_story_after_credits_needs_two_kinds_of_evidence_and_the_picture_can_veto(monkeypatch):
    marks = [("Credits", 1_300_000, 1_340_000), ("Scene", 1_340_000, 1_400_000)]
    monkeypatch.setattr(postcredits, "sound_candidate", lambda eyes, start, dur: 1_341_000)
    story = {"default": ("story", False)}
    found = postcredits.detect(marks, 1_300_000, DUR, Scripted(scenes=story))
    assert found is not None and found.from_ms == 1_340_000 and found.basis == ("chapters", "sound")
    preview = {"default": ("preview", False)}
    assert postcredits.detect(marks, 1_300_000, DUR, Scripted(scenes=preview)) is None
    monkeypatch.setattr(postcredits, "sound_candidate", lambda eyes, start, dur: None)
    assert postcredits.detect([("Credits", 1_300_000, 1_400_000)], 1_300_000, DUR, Scripted(scenes=story)) is None


def test_story_found_by_sound_alone_must_come_out_of_the_credits(monkeypatch):
    # Talk over frames that were already story is the story, not the story returning; talk right after credits is.
    monkeypatch.setattr(postcredits, "sound_candidate", lambda eyes, start, dur: 1_341_000)
    after = {1_341_000 + d: ("story", False) for d in postcredits.LOOK_MS}
    already = Scripted(scenes={**after, 1_341_000 - postcredits.BEFORE_MS: ("story", False)})
    assert postcredits.detect([], 1_300_000, DUR, already) is None
    out_of_credits = Scripted(scenes={**after, 1_341_000 - postcredits.BEFORE_MS: ("credits", True)})
    found = postcredits.detect([], 1_300_000, DUR, out_of_credits)
    assert found is not None and found.basis == ("sound", "picture")
    # a chapter that starts before the credits do is not story after them
    assert postcredits.chapter_candidate([("Credits", 0, 50_000), ("Opening", 47_006, 90_000)], 1_300_000) is None


# ── the credit text check ───────────────────────────────────────────────────────────────────────────────────────


def test_credit_text_is_vetoed_only_when_no_frame_after_the_start_shows_credits():
    wrong = Scripted(scenes={"default": ("story", False)})
    assert creditveto.check(wrong, 1_000_000, DUR) == creditveto.Look(True, 5, 0)
    right = Scripted(scenes={1_000_500: ("story", False), 1_002_500: ("credits", True), "default": ("story", False)})
    assert creditveto.check(right, 1_000_000, DUR).veto is False
    over_story = Scripted(scenes={"default": ("story", True)})  # credits rolling over a still of the story
    assert creditveto.check(over_story, 1_000_000, DUR) == creditveto.Look(False, 5, 5)
    unreadable = Scripted(scenes={"default": None})
    assert creditveto.check(unreadable, 1_000_000, DUR) is None
    assert creditveto.check(Scripted(scenes={"default": ("story", False)}), DUR - 1_000, DUR) is None


def test_a_failing_handler_keeps_the_text_start():
    def broken(path, start, duration):
        raise RuntimeError("boom")

    creditveto.install(broken)
    try:
        assert creditveto.review("/a.mkv", 1, DUR) is False
    finally:
        creditveto.install(None)
    assert creditveto.review("/a.mkv", 1, DUR) is False


# ── judging a decision against the owner's answer ───────────────────────────────────────────────────────────────


def test_a_boundary_decision_is_agreed_close_wrong_or_a_cut_into_the_story():
    would = lambda span: {"span": span}  # noqa: E731
    truth = [1_000, 90_000]
    assert judge_row(BOUNDARY, would([1_000, 90_300]), {"span": [1_000, 90_300]}, truth, DUR) == AGREED
    assert judge_row(BOUNDARY, would([1_000, 87_500]), {"span": [1_000, 87_500]}, truth, DUR) == CLOSE
    assert judge_row(BOUNDARY, would([1_000, 95_000]), None, truth, DUR) == STORY_CUT
    assert judge_row(BOUNDARY, would([1_000, 85_000]), None, truth, DUR) == WRONG


def test_post_credits_is_wrong_when_it_says_story_follows_but_the_owner_ends_the_credits_at_the_end():
    final = [1_300_000, DUR]
    assert judge_row(POST_CREDITS, {"final": True}, None, final, DUR) == AGREED
    assert judge_row(POST_CREDITS, {"final": False, "end_ms": 1_350_000}, None, final, DUR) == WRONG
    assert judge_row(POST_CREDITS, {"final": True}, None, [1_300_000, 1_350_000], DUR) == SILENT
    assert judge_row(POST_CREDITS, {"final": False, "end_ms": 1_351_000}, None, [1_300_000, 1_350_000], DUR) == AGREED


def test_a_veto_of_a_start_the_owner_uses_is_wrong_and_of_a_start_they_moved_is_right():
    wrong_start = {"veto": True, "start_ms": 500_000}
    assert judge_row(TEXT_VETO, wrong_start, None, [1_300_000, DUR], DUR) == AGREED
    assert judge_row(TEXT_VETO, {"veto": True, "start_ms": 1_300_500}, None, [1_300_000, DUR], DUR) == WRONG
    assert judge_row(TEXT_VETO, {"veto": False, "start_ms": 500_000}, None, [1_300_000, DUR], DUR) == SILENT


def test_escalation_is_right_when_the_answer_it_held_back_was_wrong():
    held = {"span": [1_000, 95_000]}
    assert judge_row(ESCALATE, {"escalate": "edges"}, held, [1_000, 90_000], DUR) == AGREED
    assert judge_row(ESCALATE, {"escalate": "edges"}, held, [1_000, 95_200], DUR) == CLOSE


def test_the_audit_waits_for_the_owner_when_it_disagrees_and_the_approval_is_unchanged():
    approved = [1_000, 90_000]
    suggestion = {"span": [1_000, 94_500]}
    assert judge_row(AUDIT, suggestion, {"span": approved}, approved, DUR) == shadow.PENDING
    assert judge_row(AUDIT, {"span": approved}, {"span": approved}, approved, DUR) == AGREED
    # the owner later moved it to where the audit said: it was right
    assert judge_row(AUDIT, suggestion, {"span": approved}, [1_000, 94_500], DUR) == AGREED
    # and elsewhere: it was wrong
    assert judge_row(AUDIT, suggestion, {"span": approved}, [1_000, 98_000], DUR) == WRONG


# ── the record, promotion and rollback ──────────────────────────────────────────────────────────────────────────


class Svc:
    def __init__(self, tmp_path):
        self.store = RepriseStore(MarkerStore(str(tmp_path / "m.db")))


class Clock:
    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def lab(tmp_path):
    clock = Clock()
    record = shadow.Shadow(Svc(tmp_path), clock=clock)
    told, warned = [], []

    def tell(spec, figures):
        told.append((spec.name, figures))
        return True

    return record, clock, told, warned, tell, lambda spec, why: warned.append((spec.name, why))


def _fill(record, count, *, name=BOUNDARY, off=0, miss_at=None):
    """``count`` episodes whose edge check agreed with the owner (``miss_at``: the index that did not)."""
    truths, durations = {}, {}
    for i in range(count):
        version = f"v{off + i}"
        would = {"span": [1_000, 90_000 if i != miss_at else 95_000]}
        record.record(name, version, "credits", "t", would, {"span": [1_000, 90_000]}, claim=True)
        truths[version], durations[version] = {"credits": [1_000, 90_000]}, DUR
    record.resolve(truths, durations)


def test_an_ability_does_nothing_but_watch_until_its_record_is_long_and_clean(lab):
    record, clock, told, warned, tell, warn = lab
    _fill(record, 29)
    clock.now += 8 * DAY
    record.maintain(clock.now, tell, warn)
    assert not record.acting(BOUNDARY) and told == []  # 29 is not enough
    _fill(record, 1, off=100)
    record.maintain(clock.now - 6 * DAY, tell, warn)
    assert told == []  # a week has not passed
    record.maintain(clock.now, tell, warn)
    assert [n for n, _ in told] == [BOUNDARY] and told[0][1]["checked"] == 30
    assert record.state(BOUNDARY)["state"] == shadow.READY and not record.acting(BOUNDARY)


def test_the_owner_is_told_once_and_the_ability_turns_on_a_day_later_not_before(lab):
    record, clock, told, warned, tell, warn = lab
    _fill(record, 30)
    clock.now += 8 * DAY
    record.maintain(clock.now, tell, warn)
    record.maintain(clock.now + 3600, tell, warn)
    assert len(told) == 1 and not record.acting(BOUNDARY)
    record.maintain(clock.now + shadow.PROMOTE_AFTER_S + 1, tell, warn)
    assert record.acting(BOUNDARY) and len(told) == 1


def test_keeping_it_off_stops_the_turning_on_and_it_never_turns_itself_on_again(lab):
    record, clock, told, warned, tell, warn = lab
    _fill(record, 30)
    clock.now += 8 * DAY
    record.maintain(clock.now, tell, warn)
    assert record.keep_off(BOUNDARY, clock.now)
    record.maintain(clock.now + 2 * shadow.PROMOTE_AFTER_S, tell, warn)
    assert not record.acting(BOUNDARY) and len(told) == 1
    panel = {p["name"]: p for p in record.panel(clock.now)}
    assert panel[BOUNDARY]["status"] == "kept_off"


def test_one_wrong_decision_keeps_an_ability_from_ever_being_offered(lab):
    record, clock, told, warned, tell, warn = lab
    _fill(record, 40, miss_at=3)
    clock.now += 8 * DAY
    record.maintain(clock.now, tell, warn)
    assert told == [] and record.tally(BOUNDARY).harmful == 1


def test_an_ability_that_acts_and_is_then_corrected_drops_back_and_alerts_once(lab):
    record, clock, told, warned, tell, warn = lab
    _fill(record, 30)
    clock.now += 8 * DAY
    record.maintain(clock.now, tell, warn)
    record.maintain(clock.now + shadow.PROMOTE_AFTER_S + 1, tell, warn)
    assert record.acting(BOUNDARY)
    clock.now += shadow.PROMOTE_AFTER_S + 2
    record.record(
        BOUNDARY,
        "live",
        "credits",
        "t",
        {"span": [1_000, 95_000], "moved": True},
        {"span": [1_000, 90_000]},
        claim=True,
    )
    assert record.acting(BOUNDARY)
    record.resolve({"live": {"credits": [1_000, 90_000]}}, {"live": DUR})
    record.maintain(clock.now, tell, warn)
    assert not record.acting(BOUNDARY) and [n for n, _ in warned] == [BOUNDARY]
    record.maintain(clock.now + 3600, tell, warn)
    assert len(warned) == 1 and record.state(BOUNDARY)["state"] == shadow.WATCHING
    assert {p["name"]: p for p in record.panel(clock.now)}[BOUNDARY]["status"] == "turned_off"
    assert record.tally(BOUNDARY).checked == 0  # its record starts again


def test_an_ability_that_cannot_act_yet_is_never_offered_or_turned_on(lab):
    record, clock, told, warned, tell, warn = lab
    _fill(record, 40, name=shadow.REPLACE)
    clock.now += 9 * DAY
    record.maintain(clock.now, tell, warn)
    assert told == [] and record.turn_on(shadow.REPLACE) is False


# ── acting on a stored decision ─────────────────────────────────────────────────────────────────────────────────


class Pick:
    def __init__(self, start_ms, end_ms, final=False, sure=True, notes=()):
        self.start_ms, self.end_ms, self.final, self.sure, self.notes = start_ms, end_ms, final, sure, notes

    def _replace(self, **kw):
        new = Pick(self.start_ms, self.end_ms, self.final, self.sure, self.notes)
        for k, v in kw.items():
            setattr(new, k, v)
        return new


@pytest.fixture
def patch_replace(monkeypatch):
    monkeypatch.setattr(examine, "replace", lambda pick, **kw: pick._replace(**kw))


def _row(name, kind, would, was, claim=1):
    return {"name": name, "kind": kind, "would": would, "actual": {"span": was}, "claim": claim}


def test_only_abilities_that_are_on_change_the_picks_and_a_stale_decision_is_ignored(patch_replace):
    picks = {"credits": Pick(1_300_000, DUR, final=True)}
    rows = [_row(POST_CREDITS, "credits", {"final": False, "end_ms": 1_340_000}, [1_300_000, DUR])]
    out, used = examine.apply(picks, rows, lambda name: False, DUR)
    assert out["credits"].final and used == []
    out, used = examine.apply(picks, rows, lambda name: name == POST_CREDITS, DUR)
    assert (out["credits"].end_ms, out["credits"].final, out["credits"].sure) == (
        1_340_000,
        False,
        False,
    ) and used == rows
    stale = [_row(POST_CREDITS, "credits", {"final": False, "end_ms": 1_340_000}, [1_200_000, DUR])]
    out, used = examine.apply(picks, stale, lambda name: True, DUR)
    assert out["credits"].final and used == []


def test_an_edge_check_that_is_on_moves_the_edge_and_an_escalation_only_makes_it_not_sure(patch_replace):
    picks = {"intro": Pick(0, 90_000)}
    move = _row(BOUNDARY, "intro", {"span": [0, 91_000], "moved": True}, [0, 90_000])
    out, _ = examine.apply(picks, [move], lambda name: name == BOUNDARY, DUR)
    assert out["intro"].end_ms == 91_000 and out["intro"].sure
    hard = _row(ESCALATE, "intro", {"escalate": "edges"}, [0, 90_000])
    out, _ = examine.apply(picks, [hard], lambda name: name == ESCALATE, DUR)
    assert (out["intro"].end_ms, out["intro"].sure) == (90_000, False)
    assert examine.NOTE_DISPUTED in out["intro"].notes


@pytest.mark.parametrize("safety_first", [True, False])
def test_what_keeps_story_in_or_asks_the_owner_has_the_last_word_over_the_whole_ending(patch_replace, safety_first):
    was = [1_310_000, DUR]
    whole = _row(CHAPTER_FIT, "credits", {"span": [1_300_000, DUR]}, was)
    story = _row(POST_CREDITS, "credits", {"final": False, "end_ms": 1_390_000}, was)
    ask = _row(ESCALATE, "credits", {"escalate": "edges"}, was)
    picks = {"credits": Pick(*was, final=True)}

    for safety, end in ((story, 1_390_000), (ask, DUR)):
        rows = [safety, whole] if safety_first else [whole, safety]
        out, used = examine.apply(picks, rows, lambda name: True, DUR)
        assert (out["credits"].start_ms, out["credits"].end_ms, out["credits"].sure) == (1_300_000, end, False)
        assert len(used) == 2


# ── findings for one episode ────────────────────────────────────────────────────────────────────────────────────


def test_findings_check_each_answers_edges_but_not_the_start_of_the_file_or_a_final_end(pictures):
    pictures([signals.Event(90_000, "cut")])
    eyes = Scripted(sound=[signals.Event(90_050, "to_music")])
    answer = Answer(0, 90_000, "sent", True, "x")
    first_frame = [{"kind": "intro", "start_ms": 0, "end_ms": 90_000}]  # Plex's own marker starts there too
    (found,) = examine.edge_findings("intro", answer.span(), answer.how, DUR, eyes, plex=first_frame)
    assert found.name == BOUNDARY and found.claim and found.would["moved"] is False
    pictures([signals.Event(1_300_000, "cut")])
    start = {1_300_000 + d: ("story", False) for d in refine.ASK_BEFORE_MS}
    start |= {1_300_000 + d: ("credits", True) for d in refine.ASK_AFTER_MS}
    (credits,) = examine.edge_findings(
        "credits", [1_300_000, DUR], "sent", DUR, Scripted(sound=[signals.Event(1_300_100, "to_music")], scenes=start)
    )
    assert credits.claim and credits.would["span"] == [1_300_000, DUR]  # a final end has no edge to check


def test_a_start_the_cut_and_the_music_show_is_not_confirmed_when_the_model_sees_story_still_playing(pictures):
    pictures([signals.Event(1_300_000, "cut")])
    story_still = Scripted(sound=[signals.Event(1_300_100, "to_music")], scenes={"default": ("story", False)})
    one = refine.refine_edge(story_still, "start", 1_300_050, DUR)
    assert not one.claims and story_still.frames > 0
    no_model = Scripted(sound=[signals.Event(1_300_100, "to_music")], budget=0)
    assert refine.refine_edge(no_model, "start", 1_300_050, DUR).status == refine.UNRESOLVED


def test_an_ending_with_story_chapter_after_it_has_no_end_edge_to_confirm(pictures):
    marks = [["Credits", 1_300_000, 1_340_000], ["Scene 5", 1_340_000, 1_400_000]]
    pictures([signals.Event(1_340_000, "cut")])
    sound = [signals.Event(1_340_050, "to_music")]
    start = {1_300_000 + d: ("story", False) for d in refine.ASK_BEFORE_MS}
    start |= {1_300_000 + d: ("credits", True) for d in refine.ASK_AFTER_MS}
    kept = examine.edge_findings(
        "credits", [1_300_000, 1_340_000], "sent", DUR, Scripted(sound=sound, scenes=start), marks
    )
    assert [f.would["span"] for f in kept] == [[1_300_000, 1_340_000]] and kept[0].would["moved"] is False
    assert examine._story_follows("credits", 1_340_000, marks, DUR)
    assert not examine._story_follows("intro", 1_340_000, marks, DUR)


# What the owner approved for the rest of the season (real numbers): Community season 5 has seven-second credits that
# end with the file, and The Office season 2 has intros that begin well after the first frame.
COMMUNITY_5 = {
    "credits": [
        [1_287_369, 1_294_400, 1_294_400],
        [1_281_614, 1_288_640, 1_288_640],
        [1_229_729, 1_236_800, 1_236_800],
        [1_286_535, 1_293_568, 1_293_568],
        [1_288_871, 1_295_904, 1_295_904],
        [1_286_285, 1_293_344, 1_293_344],
    ],
}
OFFICE_2 = {
    "intro": [[50_551, 83_709, 1_293_125], [55_013, 87_087, 1_291_499], [90_424, 124_625, 1_319_652]],
    "credits": [
        [1_259_341, 1_293_125, 1_293_125],
        [1_257_423, 1_291_499, 1_291_499],
        [1_285_284, 1_319_652, 1_319_652],
    ],
}


def _closing_scene(pictures, at):
    """A cut and a change of sound at ``at``: what a scene change leading into the credits looks like."""
    pictures([signals.Event(at, "cut")])
    return Scripted(sound=[signals.Event(at + 50, "to_music")])


@pytest.mark.parametrize(
    ("start", "end", "duration"),
    [
        (1_215_350, 1_292_704, 1_292_704),  # Community S05E02: 20:15 to the end, the owner's is the last 7 s
        (1_239_730, 1_295_456, 1_295_456),  # Community S05E08: 20:39 to the end, the owner's is the last 7 s
    ],
)
def test_credits_much_longer_than_the_seasons_approved_ones_are_held_back_and_sent_to_review(
    start, end, duration, pictures
):
    eyes = _closing_scene(pictures, start + 750)
    answer = [start, end]
    assert examine.held_reason("credits", answer, duration, COMMUNITY_5, []) == examine.LONG
    found = {f.name: f for f in examine.edge_findings("credits", answer, "sent", duration, eyes, owned=COMMUNITY_5)}
    assert found[BOUNDARY].claim is False and found[BOUNDARY].would["held"] == examine.LONG
    assert found[ESCALATE].claim and found[ESCALATE].would["escalate"] == examine.LONG
    # a span the length of the season's own is not held for its length
    assert examine.held_reason("credits", [end - 7_040, end], duration, COMMUNITY_5, []) is None
    # one sibling is too few to say what is usual
    assert examine.held_reason("credits", answer, duration, {"credits": COMMUNITY_5["credits"][:1]}, []) is None


def test_a_credits_start_only_a_cut_and_a_change_of_sound_show_has_no_second_witness(pictures):
    eyes = _closing_scene(pictures, 1_215_350)
    (found,) = examine.edge_findings("credits", [1_214_600, 1_292_704], "sent", 1_292_704, eyes)
    assert found.claim is False and found.would["held"] == examine.NO_WITNESS
    # the picture recurring in other episodes is a witness
    (found,) = examine.edge_findings("credits", [1_214_600, 1_292_704], "sent", 1_292_704, eyes, basis="compared")
    assert found.claim and found.would["span"] == [1_215_350, 1_292_704]
    # so is the model's look at the frames
    start = {1_215_350 + d: ("story", False) for d in refine.ASK_BEFORE_MS}
    start |= {1_215_350 + d: ("credits", True) for d in refine.ASK_AFTER_MS}
    pictures([signals.Event(1_215_350, "cut")])
    seen = Scripted(sound=[signals.Event(1_215_400, "to_music")], scenes=start)
    (found,) = examine.edge_findings("credits", [1_215_350, 1_292_704], "sent", 1_292_704, seen)
    assert found.claim and "model" in found.would["basis"]


@pytest.mark.parametrize(
    ("end", "duration"),
    [(34_034, 1_257_472), (34_076, 1_298_005)],  # The Office S02E01 and S02E02: Reprise said 0:00, the owner 0:01.96
)
def test_an_intro_that_starts_at_the_first_frame_is_held_back_unless_the_season_starts_there(end, duration, pictures):
    pictures([signals.Event(end, "cut")])
    eyes = Scripted(sound=[signals.Event(end + 40, "to_music")])
    assert examine.held_reason("intro", [0, end], duration, OFFICE_2, []) == examine.FIRST_FRAME
    (found,) = examine.edge_findings("intro", [0, end], "sent", duration, eyes, owned=OFFICE_2)
    assert found.name == BOUNDARY and found.claim is False and found.would["held"] == examine.FIRST_FRAME
    # a show whose approved intros start at the first frame, or with none approved a Plex marker that does, is accepted
    opens_at_zero = {"intro": [[0, 90_000, duration], [200, 91_000, duration]]}
    assert examine.held_reason("intro", [0, end], duration, opens_at_zero, []) is None
    plex = [{"kind": "intro", "start_ms": 0, "end_ms": end}]
    assert examine.held_reason("intro", [0, end], duration, {}, plex) is None
    assert examine.held_reason("intro", [0, end], duration, {}, []) == examine.FIRST_FRAME
    # an intro that starts later is not looked at for this
    assert examine.held_reason("intro", [1_960, end], duration, OFFICE_2, []) is None


def test_an_edge_in_dispute_is_a_finding_for_review_with_the_moments_to_show(pictures):
    pictures([signals.Event(88_000, "cut"), signals.Event(92_500, "cut")])
    eyes = Scripted(
        sound=[signals.Event(88_050, "to_music"), signals.Event(92_550, "to_music")],
        scenes={"default": ("story", False)},
    )
    names = {f.name: f for f in examine.edge_findings("intro", [0, 90_000], "suggested", DUR, eyes)}
    assert names[ESCALATE].would["escalate"] == "edges" and 88_000 in names[ESCALATE].would["clips"]
    assert names[BOUNDARY].claim is False


# ── the pass itself ─────────────────────────────────────────────────────────────────────────────────────────────


class _State(dict):
    def put(self, key, value):
        self[key] = value


class _Media:
    canonical_path = "/tv/Show/S01E01.mkv"
    duration_ms = DUR


def _reliance(lab, monkeypatch, *, loaded=True, scenes=None, **kw):
    record, clock, _told, _warned, _tell, _warn = lab
    svc = record.service
    svc.store.version_id_at = lambda path: "v1" if path == _Media.canonical_path else None
    svc.store.get_media = lambda version_id: _Media()
    monkeypatch.setattr(examine.localvision, "config", lambda: examine.localvision.Config(True, "http://m/v1", "m"))
    monkeypatch.setattr(examine.localvision, "model_ready", lambda cfg, timeout=5: loaded)
    eyes = Scripted(scenes=scenes or {"default": ("story", False)})
    return examine.SelfReliance(svc, _State(), record, clock=clock, make_eyes=lambda p, c: eyes, **kw), record


def test_a_text_start_the_model_rejects_is_written_down_but_only_dropped_once_the_ability_is_on(lab, monkeypatch):
    reliance, record = _reliance(lab, monkeypatch)
    assert reliance.text_start(_Media.canonical_path, 1_000_000, DUR) is False  # watching: the start is kept
    (row,) = record.rows_of("v1")
    assert row["name"] == TEXT_VETO and row["would"]["veto"] is True and row["claim"]
    record.turn_on(TEXT_VETO)
    assert reliance.text_start(_Media.canonical_path, 1_000_000, DUR) is True


def test_without_the_model_loaded_or_for_a_file_not_in_the_library_nothing_is_asked_or_written(lab, monkeypatch):
    reliance, record = _reliance(lab, monkeypatch, loaded=False)
    assert reliance.text_start(_Media.canonical_path, 1_000_000, DUR) is False
    reliance, record = _reliance(lab, monkeypatch)
    assert reliance.text_start("/tv/other.mkv", 1_000_000, DUR) is False
    assert record.rows_of("v1") == []


def test_the_pass_looks_at_nothing_while_plex_plays_or_processing_is_paused(lab, monkeypatch):
    seen = []
    for hold, paused in ((lambda: "plex", lambda: False), (lambda: None, lambda: True)):
        reliance, _ = _reliance(lab, monkeypatch, hold=hold, paused=paused)
        monkeypatch.setattr(reliance, "_next", lambda now: seen.append(now) or None)
        reliance.run(1_800_000_000.0)
    assert seen == []
    reliance, _ = _reliance(lab, monkeypatch)
    monkeypatch.setattr(reliance, "_next", lambda now: seen.append(now) or None)
    reliance.run(1_800_000_000.0)
    assert seen == [1_800_000_000.0]


# ── replacing Reprise's own earlier send ────────────────────────────────────────────────────────────────────────


def _decided(span, *, claim=True):
    return examine.Finding(
        BOUNDARY, "credits", {"span": span, "moved": False, "basis": ["picture"], "asked": 0}, None, claim
    )


def test_an_earlier_send_is_replaced_only_by_a_strictly_longer_answer_that_covers_it_and_the_edges_stand_behind():
    own = (1_000_000, 1_200_000)
    found = examine.replace_finding("credits", own, [_decided([1_000_000, 1_400_000])])
    assert found.name == shadow.REPLACE and found.would["replaces"] == [1_000_000, 1_200_000] and found.claim
    assert examine.replace_finding("credits", own, [_decided([1_000_000, 1_201_000])]) is None  # not longer enough
    assert examine.replace_finding("credits", own, [_decided([1_050_000, 1_400_000])]) is None  # leaves out its start
    assert examine.replace_finding("credits", own, [_decided([1_000_000, 1_400_000], claim=False)]) is None
    disputed = examine.Finding(ESCALATE, "credits", {"escalate": "edges"}, None, True)
    assert examine.replace_finding("credits", own, [_decided([1_000_000, 1_400_000]), disputed]) is None


def _journal(store, rows, first=0):
    with store.transaction() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS reprise_publication_changes (id INTEGER PRIMARY KEY, media_version_id TEXT, "
            "state TEXT, actor TEXT, updated_actor TEXT, created_at REAL, updated_at REAL, payload TEXT)"
        )
        for i, (state, actor, updated, projection) in enumerate(rows, first):
            conn.execute(
                "INSERT INTO reprise_publication_changes VALUES (?,?,?,?,?,?,?,?)",
                (i, "v1", state, actor, updated, 1.0, 1.0, json.dumps({"projection": json.loads(projection)})),
            )


def test_a_send_counts_as_reprises_own_only_while_no_one_else_has_touched_the_episode(tmp_path):
    store = Svc(tmp_path).store
    assert store.own_sends("v1", "auto") == {}  # nothing has ever been sent
    _journal(store, [("applied", "auto", "auto", '[["credits", 1000000, 1200000]]')])
    assert store.own_sends("v1", "auto") == {"credits": (1_000_000, 1_200_000)}
    _journal(store, [("applied", "owner", "owner", '[["intro", 1000, 2000]]')], first=5)
    assert store.own_sends("v1", "auto") == {}


def test_the_edge_checks_record_starts_again_once_when_its_rules_change_and_the_ability_stays_off(tmp_path):
    service, clock = Svc(tmp_path), Clock()
    record = shadow.Shadow(service, clock=clock)
    with service.store.transaction() as conn:  # the database as the version before the rules change left it
        conn.execute("DELETE FROM reprise_capability_reset")
        conn.execute("UPDATE reprise_capability SET state=? WHERE name=?", (shadow.READY, BOUNDARY))
    _fill(record, 6)
    assert record.tally(BOUNDARY).checked == 6 and record.state(BOUNDARY)["generation"] == 1
    clock.now += DAY
    again = shadow.Shadow(service, clock=clock)
    assert again.tally(BOUNDARY).checked == 0  # what it stood behind under the old rules no longer counts
    state = again.state(BOUNDARY)
    assert (state["state"], state["generation"], state["since"]) == (shadow.WATCHING, 2, clock.now)
    assert not again.acting(BOUNDARY)
    other = again.state(POST_CREDITS)
    assert other["generation"] == 1  # the other abilities keep their records
    _fill(again, 2, off=50)
    assert shadow.Shadow(service, clock=clock).tally(BOUNDARY).checked == 2  # once, not on every start


def test_a_send_the_owner_corrected_takes_the_pattern_back_for_that_show(tmp_path):
    record = shadow.Shadow(Svc(tmp_path), clock=Clock())
    would = {"span": [0, 48_962], "basis": "vision+pattern"}
    record.record(SHOW_PATTERN, "v1", "intro", "t", would, None, claim=True, acted=True)
    assert record.failed_pattern_rows(SHOW_PATTERN) == []
    record.resolve({"v1": {"intro": [0, 60_000]}}, {"v1": DUR})
    assert record.failed_pattern_rows(SHOW_PATTERN) == [
        {"version_id": "v1", "kind": "intro", "why": "you corrected it"}
    ]
    assert record.voided("plex-home:23420") == frozenset()
    assert record.void_pattern("plex-home:23420", "intro", "you corrected it", 1.0) is True
    assert record.void_pattern("plex-home:23420", "intro", "you corrected it", 2.0) is False
    assert record.voided("plex-home:23420") == frozenset({"intro"})
    assert record.voided("other") == frozenset()


# ── the show pattern's record ──────────────────────────────────────────────────────────────────────────────────


def _arnold_credits_case(number, offset_ms, *, reading_offset_ms=None):
    """An episode of a show whose credits start ``offset_ms`` before the end; the local model read them (Medium)."""
    duration = 1_416_000 + 37 * number
    truth = [duration - offset_ms, duration]
    read = duration - (offset_ms if reading_offset_ms is None else reading_offset_ms)
    ranges = [
        {
            "id": "r1",
            "kind": "credits",
            "action": "skip",
            "start_ms": read,
            "end_ms": duration,
            "origin": "online",
            "reason_code": "online_suggestion",
            "suggested_by": ["Local model"],
            "evidence_ids": ["e1"],
        }
    ]
    evidence = [{"id": "e1", "metrics": {"local_model": {"confidence": "medium"}}}]
    return {
        "id": f"c{number}",
        "show": "plex-home:23420",
        "season": 1 + number % 3,
        "episode": number,
        "duration_ms": duration,
        "movie": False,
        "chapters": [],
        "plex": [],
        "online": [],
        "ranges": ranges,
        "evidence": evidence,
        "cuts": [],
        "truth": {"credits": truth},
        "extra": {"title": "Hey Arnold!"},
    }


def test_the_show_pattern_writes_down_each_send_it_alone_made_possible_and_only_for_episodes_it_did_not_learn_from(
    lab, monkeypatch
):
    reliance, record = _reliance(lab, monkeypatch)
    offsets = [46_480, 46_630, 46_420, 46_130, 46_560, 46_500, 46_610, 46_450, 46_540, 46_590, 21_000, 46_470]
    for number, offset in enumerate(offsets):
        case = _arnold_credits_case(number, offset, reading_offset_ms=offset)
        record.service.store.save_truth_case(
            f"va{number}", case["show"], case["truth"], float(number), json.dumps(case)
        )
    reliance.watch_patterns(1.0)
    rows = {r["version_id"]: r for r in record._query("SELECT * FROM reprise_shadow WHERE name=?", SHOW_PATTERN)}
    assert sorted(rows) == ["va11", "va8", "va9"]  # never the first eight it was learned from
    assert all(r["claim"] and r["kind"] == "credits" for r in rows.values())
    # va10's credits are 21 s long, nowhere near the pattern
    record.resolve({v: {"credits": [1_416_000 - 46_500, 1_416_000]} for v in rows}, {v: 1_416_000 for v in rows})
    assert record.tally(SHOW_PATTERN).harmful == 0
    stamp = dict(reliance.state)
    reliance.watch_patterns(1.0)
    assert dict(reliance.state) == stamp


def test_the_show_pattern_is_used_for_a_new_episode_only_while_the_ability_is_on_and_not_taken_back(lab, monkeypatch):
    from types import SimpleNamespace

    from media_preview_generator.reprise.learning import Learner

    reliance, record = _reliance(lab, monkeypatch)
    for number, offset in enumerate([46_480, 46_630, 46_420, 46_130, 46_560, 46_500, 46_610, 46_450, 46_540]):
        case = _arnold_credits_case(number, offset)
        record.service.store.save_truth_case(
            f"va{number}", case["show"], case["truth"], float(number), json.dumps(case)
        )
    learner = Learner(SimpleNamespace(store=record.service.store), None)
    learner.voided = record.voided
    reliance.service.learner = learner
    show, duration = "plex-home:23420", 1_416_500
    assert reliance.habits("new", show, 1, duration) == {}  # watching only
    assert record.turn_on(SHOW_PATTERN)
    (credits,) = reliance.habits("new", show, 1, duration).items()
    assert credits[0] == "credits" and abs(credits[1].start_ms - (duration - 46_500)) <= 100
    assert credits[1].end_ms == duration
    record.void_pattern(show, "credits", "you corrected it", 1.0)
    assert reliance.habits("new", show, 1, duration) == {}
    assert reliance.habits("new", "another show", 1, duration) == {}
