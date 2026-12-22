"""The whole ending from the season's pattern. The numbers are My Hero Academia season 1: a 1461 s episode whose ending
song starts at 1343 s and stops 28 s before the end (preview and dub cards follow), so the 90 s window at the end of a
file without a Plex marker sees only pieces of it."""

import pytest

from media_preview_generator.reprise import consensus, credits_rules, examine, replay
from media_preview_generator.reprise.seasonending import propose
from media_preview_generator.reprise.shadow import SEASON_ENDING

DUR = 1_461_120
ENDING = consensus.Habit(1_343_000, 1_433_000)
CARD = (1_451_000, 1_461_120)  # the ten second card after the preview
FRAGMENT = (1_371_100, 1_391_000)  # the part of the song the comparison matched
ONLINE = (1_343_100, 1_433_100)


def test_a_piece_of_the_ending_that_another_source_reaches_across_becomes_the_whole_ending():
    found = propose(FRAGMENT, [FRAGMENT, ONLINE], ENDING)
    assert (found.start_ms, found.end_ms) == (1_343_000, 1_433_000)
    assert found.anchored == ("start", "end") and found.confirmed == ()


def test_an_end_card_answer_is_replaced_only_when_something_reads_the_song():
    assert propose(CARD, [CARD, ONLINE], ENDING).start_ms == 1_343_000
    assert propose(CARD, [CARD], ENDING) is None  # the pattern alone never makes a skip


def test_a_reading_of_any_length_outside_the_pattern_stops_it():
    assert propose(FRAGMENT, [ONLINE, (1_300_000, 1_390_000)], ENDING) is None


def test_a_reading_of_ending_length_that_stops_earlier_means_this_episode_differs():
    # The Apothecary Diaries S3E01: its own 85 s ending stops 20 s before the season's, story follows
    season = consensus.Habit(1_334_102, 1_440_084)
    own, card = (1_335_043, 1_420_170), (1_425_000, 1_440_084)
    assert propose(own, [own, card], season) is None


def test_an_edge_no_reading_reaches_needs_the_picture_and_the_sound():
    start_only = [(1_343_200, 1_391_000)]
    assert propose(start_only[0], start_only, ENDING) is None
    assert propose(start_only[0], start_only, ENDING, lambda edge, ms: False) is None
    found = propose(start_only[0], start_only, ENDING, lambda edge, ms: (edge, ms) == ("end", 1_433_000))
    assert found.anchored == ("start",) and found.confirmed == ("end",)


def test_an_answer_that_is_already_whole_or_a_short_pattern_change_nothing():
    assert propose(ONLINE, [ONLINE], ENDING) is None
    assert propose(CARD, [CARD, ONLINE], consensus.Habit(1_420_000, 1_461_120)) is None


@pytest.mark.parametrize(
    ("start", "end", "duration", "held"),
    [
        (*CARD, DUR, True),  # 10.1 s card at the very end
        (1_451_000, 1_461_120, 170_000, False),  # a short file has no "end card" rule
        (1_343_000, 1_461_120, DUR, False),
    ],
)
def test_a_lone_end_card_is_never_sent_as_the_credits(start, end, duration, held):
    why = credits_rules.automatic_problem("credits", start, end, duration, [])
    assert bool(why and "card" in why) == held


def _case(number: int, *, plex=()):
    piece = {
        "id": "r1",
        "kind": "credits",
        "action": "skip",
        "start_ms": CARD[0],
        "end_ms": CARD[1],
        "origin": "online",
        "reason_code": "online_suggestion",
        "suggested_by": ["Local model"],
        "evidence_ids": [],
    }
    return replay.case_from_json(
        {
            "id": f"c{number}",
            "show": "s",
            "season": 1,
            "episode": number,
            "duration_ms": DUR,
            "movie": False,
            "chapters": [],
            "plex": list(plex),
            "online": [],
            "ranges": [piece],
            "evidence": [],
            "cuts": [],
            "truth": {},
            "extra": {},
        }
    )


def test_an_episode_with_a_plex_credits_marker_is_left_alone(monkeypatch):
    monkeypatch.setattr(examine, "_readings", lambda *args: [ONLINE])
    shown = {"credits": examine.showpattern.Pattern("credits", "season", 1, 118_120, 28_120, 6, 8, ())}
    answers = {"credits": replay.Answer(*CARD, "suggested", False, "vision")}
    found = examine.ending_finding(_case(1), answers, shown)
    assert found.name == SEASON_ENDING and found.would["span"] == [1_343_000, 1_433_000]
    marker = {"kind": "credits", "start_ms": CARD[0], "end_ms": CARD[1], "source": "plex"}
    assert examine.ending_finding(_case(1, plex=[marker]), answers, shown) is None
