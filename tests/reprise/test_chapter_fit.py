"""A whole opening or ending, not a piece of one. The real numbers are My Hero Academia S2E22, where the detector's
67 second match (20.7 to 88.0 s) of a 90 second opening (chapter 20.0 to 110.0 s) was sent by Reprise as the whole
opening, and the owner's other confirmed episodes of the season (the chapters they confirmed as the opening)."""

import pytest

from media_preview_generator.reprise import chapterfit, credits_rules, examine, replay, shadow
from media_preview_generator.reprise.chapterfit import Peer, complete, extends, peers_agree, piece_problem
from media_preview_generator.reprise.shadow import AGREED, CHAPTER_FIT, CLOSE, STORY_CUT, WRONG, judge_row

DUR = 1_432_896
CHAPTERS = [
    ("", 41, 20_019),
    ("", 20_019, 110_026),
    ("", 110_026, 607_022),
    ("", 607_022, 1_228_980),
    ("", 1_228_980, 1_318_980),
    ("", 1_318_980, 1_400_020),
    ("", 1_400_020, 1_430_930),
]
NATIVE = (20_733, 88_009)  # the detector's match: 67 s of the 90 s chapter
PLEX = (18_322, 106_063)  # what Plex had before Reprise replaced it
ONLINE = (21_317, 107_486)
WHOLE = (20_019, 110_026)

# The owner's confirmed openings of the other episodes of S2 (chapter edges the owner confirmed, to the ms they set):
# E10, E13, E18 are exactly their chapter, E21's ends 4 s after it.
PEERS = [
    Peer({"intro": [65_945, 155_951]}, [("Chapter 1", 41, 65_940), ("Chapter 2", 65_940, 155_946)], 1_430_934),
    Peer(
        {"intro": [36_959, 126_923]}, [("Chapter 2", 36_954, 126_918), ("Chapter 5", 1_260_968, 1_350_933)], 1_430_977
    ),
    Peer({"intro": [78_958, 168_964]}, [("Chapter 1", 41, 78_953), ("Chapter 2", 78_953, 168_959)], 1_430_934),
    Peer({"intro": [84_944, 179_042]}, [("Chapter 1", 0, 85_002), ("Chapter 2", 85_002, 175_050)], 1_431_102),
]


# ── the hard limit: a piece of a chapter is never sent as the whole ─────────────────────────────────────────────


def test_the_67_second_match_of_a_90_second_opening_is_left_for_the_owner():
    why = piece_problem("intro", *NATIVE, DUR, CHAPTERS)
    assert why and "67 seconds" in why and "90 second chapter" in why
    assert credits_rules.automatic_problem("intro", *NATIVE, DUR, CHAPTERS) == why


def test_the_whole_chapter_or_a_span_a_few_seconds_short_of_it_is_sent_as_before():
    assert piece_problem("intro", *WHOLE, DUR, CHAPTERS) is None
    assert piece_problem("intro", 20_019, 105_000, DUR, CHAPTERS) is None  # 5 s short: a black frame after the song
    assert credits_rules.automatic_problem("intro", 20_019, 105_000, DUR, CHAPTERS) is None


@pytest.mark.parametrize(
    ("title", "start", "end", "marks_start", "marks_end"),
    [
        ("Part A", 20_019, 88_009, 20_019, 110_026),  # a chapter named like story is not an opening
        ("Preview", 20_019, 88_009, 20_019, 110_026),
        ("", 20_019, 88_009, 20_019, 140_000),  # 120 s: not an opening's length
        ("", 40_000, 88_009, 20_019, 110_026),  # does not start where the chapter starts: a cold open is in it
    ],
)
def test_only_a_span_that_starts_with_a_typical_unnamed_or_opening_chapter_is_a_piece(
    title, start, end, marks_start, marks_end
):
    assert piece_problem("intro", start, end, DUR, [(title, marks_start, marks_end)]) is None


def test_without_chapters_nothing_is_checked():
    assert piece_problem("intro", *NATIVE, DUR, None) is None
    assert piece_problem("intro", *NATIVE, DUR, []) is None
    assert piece_problem("intro", *NATIVE, 0, CHAPTERS) is None


def test_an_ending_that_starts_a_chapter_and_stops_short_is_a_piece_too():
    assert piece_problem("credits", 1_228_980, 1_290_000, DUR, CHAPTERS)
    assert piece_problem("credits", 1_228_980, 1_318_980, DUR, CHAPTERS) is None


# ── the ability: complete a piece to its chapter ────────────────────────────────────────────────────────────────


def test_the_readings_of_s2e22_complete_the_opening_to_its_chapter():
    found = complete("intro", [NATIVE, PLEX, ONLINE], CHAPTERS, DUR, PEERS)
    assert found == chapterfit.Completion(*WHOLE, ("start", "end"), (), (4, 4))
    assert extends(found, (ONLINE[0], ONLINE[1])) and extends(found, NATIVE)


def test_the_match_and_plexs_own_skip_alone_are_enough_when_both_stand_on_the_edges():
    # what was there when it was sent (2026-12-06): no online window yet
    assert complete("intro", [NATIVE, PLEX], CHAPTERS, DUR, PEERS).end_ms == 110_026


def test_a_match_alone_needs_the_picture_and_the_sound_to_confirm_the_edge_no_reading_reaches():
    asked = []

    def yes(edge, ms):
        asked.append((edge, ms))
        return True

    assert complete("intro", [NATIVE], CHAPTERS, DUR, PEERS) is None
    assert complete("intro", [NATIVE], CHAPTERS, DUR, PEERS, lambda edge, ms: False) is None
    found = complete("intro", [NATIVE], CHAPTERS, DUR, PEERS, yes)
    assert (found.anchored, found.confirmed, asked) == (("start",), ("end",), [("end", 110_026)])


def test_nothing_is_completed_unless_the_owners_other_episodes_show_the_chapter_is_the_opening():
    assert complete("intro", [NATIVE, PLEX], CHAPTERS, DUR, PEERS[:2]) is None  # two episodes are not a habit
    elsewhere = [Peer({"intro": [30_000, 95_000]}, p.chapters, p.duration_ms) for p in PEERS]
    assert complete("intro", [NATIVE, PLEX], CHAPTERS, DUR, elsewhere) is None  # their openings are not these chapters
    assert peers_agree("intro", WHOLE, PEERS) == (4, 4)
    assert peers_agree("intro", WHOLE, []) == (0, 0)


def test_a_reading_that_runs_out_of_the_chapter_or_covers_too_little_of_it_stops_the_completion():
    assert complete("intro", [NATIVE, PLEX, (30_000, 116_000)], CHAPTERS, DUR, PEERS) is None  # 6 s past the end
    assert complete("intro", [(20_700, 60_000), PLEX], CHAPTERS, DUR, PEERS) is not None  # 66 % of it: fine
    assert complete("intro", [(20_700, 50_000)], CHAPTERS, DUR, PEERS, lambda *_: True) is None  # a third of it


def test_a_completion_only_makes_a_span_longer_and_never_cuts_into_what_was_found():
    # S2E21: the owner's opening runs 4 s past its chapter; completing it to the chapter would shorten a right answer
    assert not extends(chapterfit.Completion(85_002, 175_050, ("start", "end"), (), (4, 4)), (84_944, 179_042))
    assert not extends(chapterfit.Completion(*WHOLE, ("start", "end"), (), (4, 4)), WHOLE)


# ── the record, the judging and acting on it ────────────────────────────────────────────────────────────────────


def _case(ranges=None, plex=True, online=True):
    keep = {"action": "keep", "origin": "detector", "reason_code": "native_signal_unknown", "review_status": "proposed"}
    skip = {"action": "skip", "origin": "detector", "reason_code": "native_signal_match", "review_status": "proposed"}
    return replay.Case(
        "e22",
        "plex-home:14416",
        2,
        22,
        DUR,
        [list(c) for c in CHAPTERS],
        [{"kind": "intro", "start_ms": PLEX[0], "end_ms": PLEX[1], "source": "plex"}] if plex else [],
        [{"kind": "intro", "start_ms": ONLINE[0], "end_ms": ONLINE[1], "sources": ["SkipDB", "IntroDB"], "dissent": []}]
        if online
        else [],
        ranges
        or [
            {"id": "r1", "kind": "intro", "start_ms": NATIVE[0], "end_ms": NATIVE[1], **skip},
            {"id": "r2", "kind": "intro", "start_ms": 88_009, "end_ms": 106_063, **keep},
            {"id": "r3", "kind": "intro", "start_ms": 18_322, "end_ms": 20_733, **keep},
        ],
        [],
        [],
        {"intro": list(WHOLE)},
    )


def test_s2e22_is_found_as_a_piece_of_its_chapter_whatever_the_rules_answered():
    case = _case()
    answer = replay.Answer(*NATIVE, "sent", True, "native")
    found = examine.chapter_finding(case, "intro", answer, PEERS)
    assert found.name == CHAPTER_FIT and found.claim
    assert found.would["span"] == list(WHOLE) and found.would["anchored"] == ["start", "end"]
    assert found.actual == {"span": list(NATIVE), "how": "sent"}
    assert examine.chapter_finding(case, "intro", replay.Answer(*WHOLE, "sent", True, "chapter"), PEERS) is None
    assert examine.chapter_finding(case, "intro", answer, PEERS[:2]) is None


def test_the_answer_the_rules_give_today_for_s2e22_is_never_sent_as_the_whole_opening():
    answers = replay.decide_case(_case(), ())
    assert answers["intro"].how != "sent" or answers["intro"].span() == list(WHOLE)


def test_the_ability_is_judged_against_the_owners_answer_like_the_other_edge_abilities():
    assert shadow.CAPABILITIES[CHAPTER_FIT].acts and shadow.CAPABILITIES[CHAPTER_FIT].model
    would = {"span": list(WHOLE)}
    assert judge_row(CHAPTER_FIT, would, {"span": list(NATIVE)}, list(WHOLE), DUR) == AGREED
    assert judge_row(CHAPTER_FIT, would, {"span": list(NATIVE)}, [20_019, 111_500], DUR) == CLOSE
    assert judge_row(CHAPTER_FIT, would, {"span": list(NATIVE)}, [20_019, 114_000], DUR) == WRONG  # 4 s short of it
    assert judge_row(CHAPTER_FIT, would, {"span": list(NATIVE)}, [20_019, 102_000], DUR) == STORY_CUT  # 8 s into story
    assert judge_row(CHAPTER_FIT, would, None, [20_019, 107_800], DUR) == STORY_CUT
    assert judge_row(CHAPTER_FIT, would, None, [20_019, 110_026], DUR) == AGREED


class Pick:
    def __init__(self, start_ms, end_ms, final=False, sure=False, notes=()):
        self.start_ms, self.end_ms, self.final, self.sure, self.notes = start_ms, end_ms, final, sure, notes

    def _replace(self, **kw):
        new = Pick(self.start_ms, self.end_ms, self.final, self.sure, self.notes)
        for k, v in kw.items():
            setattr(new, k, v)
        return new


def test_the_ability_makes_the_pick_the_whole_chapter_and_sure_only_while_it_is_on(monkeypatch):
    monkeypatch.setattr(examine, "replace", lambda pick, **kw: pick._replace(**kw))
    picks = {"intro": Pick(*ONLINE)}
    row = {
        "name": CHAPTER_FIT,
        "kind": "intro",
        "would": {"span": list(WHOLE)},
        "actual": {"span": list(ONLINE)},
        "claim": 1,
    }
    out, used = examine.apply(picks, [row], lambda name: False, DUR)
    assert (out["intro"].end_ms, out["intro"].sure, used) == (ONLINE[1], False, [])
    out, used = examine.apply(picks, [row], lambda name: name == CHAPTER_FIT, DUR)
    assert (out["intro"].start_ms, out["intro"].end_ms, out["intro"].sure) == (*WHOLE, True) and used == [row]
    assert examine.NOTE_CHAPTER in out["intro"].notes
    stale = {**row, "actual": {"span": [30_000, 100_000]}}
    assert examine.apply(picks, [stale], lambda name: True, DUR)[1] == []
