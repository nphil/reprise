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


# The Legend of Kitchen Soldier: every episode has a chapter called "Credits" at 0:06 to 0:47, which is the opening. On
# 2026-12-11 Reprise sent the left-over of a match over that opening as "credits" to Plex (S01E07 and S01E11).
KS_E7_END, KS_E11_END = 3645952, 3382176
KS_CHAPTERS = [("Chapter 1", 0, 6006), ("Credits", 6006, 47006), ("Chapter 2", 47006, KS_E7_END)]


@pytest.mark.parametrize(
    ("kind", "start", "end", "duration"),
    [
        ("credits", 45153, 46171, KS_E7_END),  # S01E07: the 1.0 s sliver that was sent
        ("credits", 46143, 46171, KS_E11_END),  # S01E11: the 28 ms sliver that was sent
        ("credits", 1420002, 1420669, 1420669),  # Attack on Titan S03E17: 0.7 s at the very end
        ("credits", 8175, 46171, KS_E7_END),  # long enough, but in the first minute
        ("credits", 600_000, 1_400_000, 1_400_000),  # long, but it starts before half of the file
        ("intro", 1245000, 1335000, 1435030),  # an intro that ends after half of the file
    ],
)
def test_an_automatic_send_must_be_long_enough_and_on_the_right_side_of_the_middle(kind, start, end, duration):
    assert credits_rules.automatic_problem(kind, start, end, duration)


@pytest.mark.parametrize(
    ("kind", "start", "end", "duration"),
    [
        ("credits", 3593356, 3617356, KS_E7_END),  # the real ending of S01E07
        ("credits", 3630000, KS_E7_END, KS_E7_END),
        ("credits", 1290000, 1300000, 1400000),  # exactly ten seconds
        ("intro", 990, 45153, KS_E7_END),
        ("intro", 700_000, 1_400_000, 2_800_000),  # ends exactly at half
        ("credits", 45153, 46171, 0),  # nothing is checked while the length is unknown
    ],
)
def test_the_limit_for_automatic_sends_lets_ordinary_spans_through(kind, start, end, duration):
    assert credits_rules.automatic_problem(kind, start, end, duration) is None


def test_the_publisher_refuses_a_wrong_automatic_send_whoever_found_it():
    class Version:
        duration_ms = KS_E7_END

    with pytest.raises(PublicationRefused, match="shorter than 10 seconds"):
        ReprisePublisher._check_automatic([("credits", 45153, 46171)], Version())
    with pytest.raises(PublicationRefused, match="second half"):
        ReprisePublisher._check_automatic([("intro", 1_900_000, 2_000_000)], Version())
    ReprisePublisher._check_automatic([("intro", 990, 45153), ("credits", 3593356, 3617356)], Version())
    ReprisePublisher._check_automatic([("credits", 45153, 46171)], None)


def test_a_chapter_named_credits_in_the_opening_is_not_the_ending():
    assert chapters.layout(KS_CHAPTERS, KS_E7_END) == {}
    assert chapters.story_after(KS_CHAPTERS, KS_E7_END) == []
    # the old reading made the chapter after it "story" and every real ending an "over story" problem
    assert chapters.story_after(KS_CHAPTERS) == [(47006, KS_E7_END)]
    assert codes([(3593356, KS_E7_END)], KS_E7_END, KS_CHAPTERS) == []
    # a real ending later in the same file is the ending
    both = [*KS_CHAPTERS[:2], ("Chapter 2", 47006, 3593356), ("Credits", 3593356, KS_E7_END)]
    assert chapters.layout(both, KS_E7_END)["credits"].start_ms == 3593356


# Atlanta S2E8 (F7): the ending runs to the end of the file; its last chapter is only numbered ("Scene 2") and shows the
# Georgia film logo, the production card and the FX logo
ATLANTA_END = 1_636_639
ATLANTA_CHAPTERS = [("Scene 1", 0, 1_578_700), ("Credits", 1_578_700, 1_617_530), ("Scene 2", 1_617_530, ATLANTA_END)]


def test_a_chapter_that_is_only_numbered_after_the_ending_does_not_stop_the_owners_approved_credits():
    spans = [(1_575_144, ATLANTA_END)]
    assert [p.code for p in credits_rules.problems(spans, ATLANTA_END, ATLANTA_CHAPTERS)] != []  # automatic: strict
    assert credits_rules.problems(spans, ATLANTA_END, ATLANTA_CHAPTERS, owner_confirmed=True) == []


def test_an_epilogue_after_the_ending_still_stops_the_owners_credits():
    marks = [("Part 1", 0, 1_578_700), ("Credits", 1_578_700, 1_617_530), ("Epilogue", 1_617_530, ATLANTA_END)]
    assert credits_rules.problems([(1_575_144, ATLANTA_END)], ATLANTA_END, marks, owner_confirmed=True) != []


OPM_S1E11_MARKS = [("Title Sequence", 156031, 246037), ("Scene 1", 246037, 1371036), ("End Credits", 1371036, 1472064)]
MHA_S4E14_MARKS = [("Chapter 04", 854103, 1310935), ("Chapter 05", 1310935, 1400983), ("Chapter 06", 1400983, 1431973)]


@pytest.mark.parametrize(
    ("start", "end", "duration", "marks"),
    [
        (1418876, 1447237, 1472064, OPM_S1E11_MARKS),  # One-Punch Man S01E11: a piece of the ending, 25 s from the end
        (1310872, 1402946, 1432013, MHA_S4E14_MARKS),  # My Hero Academia S04E14: two seconds into the next preview
    ],
)
def test_real_endings_the_replay_wrongly_sent_are_refused_when_the_files_chapters_are_known(
    start, end, duration, marks
):
    assert credits_rules.automatic_problem("credits", start, end, duration, marks)


@pytest.mark.parametrize(
    ("start", "end", "duration", "marks"),
    [
        (1371040, 1472064, 1472064, OPM_S1E11_MARKS),  # the owner's One-Punch Man ending
        (1310900, 1400900, 1432013, MHA_S4E14_MARKS),  # the owner's My Hero Academia ending
        (1418876, 1447237, 1472064, None),  # chapters not read yet: the publisher checks them at write time
    ],
)
def test_the_owners_real_endings_pass_and_unknown_chapters_are_left_to_the_publisher(start, end, duration, marks):
    assert credits_rules.automatic_problem("credits", start, end, duration, marks) is None
