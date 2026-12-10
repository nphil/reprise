"""Credits that Plex holds in pieces, and the check that keeps a set the player would get wrong out of Plex.

The numbers are real: One-Punch Man S1E9 (Plex 15505) serves its ending as two markers, the first not final, and The
Apothecary Diaries S2E24 has a Part C of story after its ending."""

import pytest

from media_preview_generator.reprise import chapters, consensus, credits_rules
from media_preview_generator.reprise.models import CandidateWindow, PublicationRefused
from media_preview_generator.reprise.publishing import ReprisePublisher

OPM_END = 1462060
OPM_CHAPTERS = [
    ("Intro", 112000, 187000),
    ("Episode", 187000, 1320000),
    ("End Credits", 1320000, 1409000),
    ("Preview", 1409000, OPM_END),
]
OPM_PLEX = [CandidateWindow("credits", 1323854, 1363854, "plex"), CandidateWindow("credits", 1443854, OPM_END, "plex")]

APO_END = 1441024
APO_CHAPTERS = [
    ("Episode", 0, 1234400),
    ("Ending", 1234400, 1322800),
    ("Part C", 1322800, 1424000),
    ("Preview", 1424000, APO_END),
]


def credits_pick(chapter_list, end, plex):
    layout = chapters.layout(chapter_list, end)
    found, _ = consensus.picks(("credits",), end, layout, plex, (), (), ())
    return found.get("credits")


def test_the_two_markers_plex_had_for_one_punch_man_s1e9_are_one_final_ending_from_the_chapter():
    pick = credits_pick(OPM_CHAPTERS, OPM_END, OPM_PLEX)
    assert (pick.start_ms, pick.end_ms, pick.final) == (1320000, OPM_END, True)
    assert [s.role for s in pick.agree] == [consensus.CHAPTER, consensus.PLEX]


def test_plex_pieces_are_not_joined_when_the_chapters_show_story_after_the_ending():
    pieces = [
        CandidateWindow("credits", 1240000, 1280000, "plex"),
        CandidateWindow("credits", 1290000, 1322800, "plex"),
    ]
    pick = credits_pick(APO_CHAPTERS, APO_END, pieces)
    assert pick is None or (pick.end_ms, pick.final) == (1322800, False)
    opinions = consensus.opinions("credits", APO_END, chapters.layout(APO_CHAPTERS, APO_END), pieces, (), (), ())
    assert [s.role for s in opinions.sources if s.role == consensus.PLEX] == [consensus.PLEX, consensus.PLEX]


def test_a_part_c_ending_stays_not_final_and_stops_at_its_chapter():
    pick = credits_pick(APO_CHAPTERS, APO_END, [CandidateWindow("credits", 1234400, 1322800, "plex")])
    assert pick is None or (pick.end_ms, pick.final) == (1322800, False)
    assert credits_rules.problems([(1234400, 1322800)], APO_END, APO_CHAPTERS) == []


def test_a_hole_the_comparison_confirmed_joins_two_plex_pieces_without_chapters():
    joined = consensus._one_ending([(1323854, 1363854), (1380000, OPM_END)], None, [(1360000, 1385000)])
    assert joined == [(1323854, OPM_END)]
    assert len(consensus._one_ending([(1323854, 1363854), (1380000, OPM_END)], None, [])) == 2


def codes(spans, end, chapter_list):
    return [p.code for p in credits_rules.problems(spans, end, chapter_list)]


def test_the_split_ending_plex_served_is_refused_and_the_one_stretch_is_fine():
    assert codes([(1323854, 1363854), (1443854, OPM_END)], OPM_END, OPM_CHAPTERS) == ["split", "preview_only"]
    assert codes([(1320000, OPM_END)], OPM_END, OPM_CHAPTERS) == []


def test_pieces_that_overlap_or_leave_a_gap_are_one_problem_and_pieces_that_touch_are_one_marker():
    assert codes([(1320000, 1400000), (1390000, OPM_END)], OPM_END, []) == ["split"]
    assert codes([(1320000, 1400000), (1400000, OPM_END)], OPM_END, []) == []


def test_a_non_final_ending_near_the_end_is_refused_unless_story_follows_it():
    assert codes([(1320000, 1440000)], OPM_END, OPM_CHAPTERS) == ["near_end"]
    assert codes([(1320000, 1440000)], OPM_END, []) == ["near_end"]
    assert codes([(1234400, 1322800)], APO_END, APO_CHAPTERS) == []
    assert codes([(1000000, 1100000)], OPM_END, OPM_CHAPTERS) == []


def test_a_final_ending_over_the_part_c_story_is_refused():
    assert codes([(1234400, APO_END)], APO_END, APO_CHAPTERS) == ["over_story"]
    assert codes([(1424000, APO_END)], APO_END, APO_CHAPTERS) == []  # only the preview


def test_the_publisher_refuses_a_set_the_player_would_get_wrong_with_the_reason(monkeypatch):
    monkeypatch.setattr(chapters, "read", lambda ffprobe, path: OPM_CHAPTERS)
    monkeypatch.setattr("media_preview_generator.reprise.media.paired_ffprobe", lambda ffmpeg: "ffprobe")
    monkeypatch.setattr("media_preview_generator.gpu.ffmpeg_capabilities.ffmpeg_binary", lambda: "ffmpeg")

    class Version:
        canonical_path = "/x.mkv"
        duration_ms = OPM_END

    with pytest.raises(PublicationRefused, match="separate pieces"):
        ReprisePublisher._check_credits([("credits", 1323854, 1363854), ("credits", 1443854, OPM_END)], Version())
    ReprisePublisher._check_credits([("credits", 1320000, OPM_END), ("intro", 112000, 187000)], Version())
    ReprisePublisher._check_credits([("intro", 112000, 187000)], Version())


def test_the_thirty_second_rule_does_not_apply_to_a_file_under_three_minutes():
    assert codes([(60000, 80000)], 100000, []) == []
    assert codes([(150000, 180000)], 200000, []) == ["near_end"]


def test_an_ending_the_owner_confirmed_may_stop_near_the_end_of_a_file_without_chapters_but_not_otherwise():
    spans = [(1295211, 1319235)]  # President Curtis: closing shot after the credits, 24 s before the end
    assert codes(spans, 1343000, []) == ["near_end"]  # automatic: the rule holds
    owner = credits_rules.problems(spans, 1343000, [], owner_confirmed=True)
    assert owner == []
    # the owner's word does not excuse a file whose chapters show story, a split ending, or a stop over story
    assert [
        p.code for p in credits_rules.problems([(1320000, 1440000)], OPM_END, OPM_CHAPTERS, owner_confirmed=True)
    ] == ["near_end"]
    assert [
        p.code
        for p in credits_rules.problems([(1323854, 1363854), (1443854, OPM_END)], OPM_END, [], owner_confirmed=True)
    ] == ["split"]


def test_the_publisher_lets_the_owners_own_near_end_credits_through_and_still_refuses_an_automatic_one(monkeypatch):
    monkeypatch.setattr(chapters, "read", lambda ffprobe, path: [])
    monkeypatch.setattr("media_preview_generator.reprise.media.paired_ffprobe", lambda ffmpeg: "ffprobe")
    monkeypatch.setattr("media_preview_generator.gpu.ffmpeg_capabilities.ffmpeg_binary", lambda: "ffmpeg")

    class Version:
        canonical_path = "/x.mkv"
        duration_ms = 1343000

    near = [("credits", 1295211, 1319235)]
    with pytest.raises(PublicationRefused, match="before the end of the file"):
        ReprisePublisher._check_credits(near, Version())
    ReprisePublisher._check_credits(near, Version(), owner_confirmed=True)
