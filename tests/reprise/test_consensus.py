"""Cross-checking an intro or the credits from every source, with the real numbers of the Apothecary Diaries survey."""

from media_preview_generator.reprise import consensus
from media_preview_generator.reprise.consensus import CHAPTER, ONLINE, PLEX, VISION, Source, decide

# The ending song of every season 3 episode starts at 1335.0; the file ends a moment after 24:00.
S3_DURATION = {"e07": 1440112, "e09": 1440085, "e10": 1440042}
S3_FRAGMENTS = {
    # what the comparison with other episodes confirmed of the ending, in pieces, with holes between them
    "e07": [(1348098, 1350475), (1362905, 1377211), (1377211, 1384968), (1388889, 1409201), (1413288, 1424007)],
    "e09": [(1392850, 1399023), (1399023, 1399607), (1399607, 1409241), (1413287, 1424298)],
    "e10": [(1348055, 1350432), (1362861, 1368909), (1372913, 1380963), (1388804, 1409199), (1413245, 1423213)],
}


def chapter(a, b):
    return Source(CHAPTER, "Chapter marks", a, b)


def online(a, b):
    return Source(ONLINE, "IntroDB", a, b)


def vision(a, b):
    return Source(VISION, "AI model", a, b)


def plex(a, b):
    return Source(PLEX, "Plex", a, b)


def test_a_season_three_ending_found_in_pieces_is_one_final_skip_from_1335_to_the_end_of_the_file():
    for name, end in S3_DURATION.items():
        pick = decide(
            "credits",
            end,
            [chapter(1335000, end), vision(1335022, end)],
            confirmed=S3_FRAGMENTS[name],
        )
        assert (pick.start_ms, pick.end_ms, pick.final, pick.sure) == (1335000, end, True, True), name
        assert pick.compared and [s.role for s in pick.agree] == [CHAPTER, VISION]


def test_a_plex_marker_that_starts_late_does_not_stop_the_ending_being_sure():
    end = S3_DURATION["e09"]
    pick = decide(
        "credits",
        end,
        [chapter(1335000, end), online(1335000, end), vision(1335024, end), plex(1392100, 1440100)],
        confirmed=S3_FRAGMENTS["e09"],
    )
    assert (pick.start_ms, pick.end_ms, pick.final, pick.sure) == (1335000, end, True, True)
    assert plex(1392100, 1440100) not in pick.agree and not pick.dissent


def test_the_online_time_and_the_chapters_alone_are_a_suggestion_not_a_sure_one():
    end = S3_DURATION["e10"]
    pick = decide("credits", end, [chapter(1335000, end), online(1335000, end)])
    assert (pick.start_ms, pick.end_ms, pick.final, pick.sure) == (1335000, end, True, False)
    assert decide("credits", end, [chapter(1335000, end)]) is None


def test_credits_that_stopped_short_of_a_wordless_closing_shot_run_to_the_end_of_the_file():
    # season 2 episode 23: Plex had 1323.07 to 1416.58, but the closing shot and the preview follow
    end = 1441024
    pick = decide(
        "credits",
        end,
        [chapter(1323000, end), plex(1323070, 1416580), vision(1323070, 1441000)],
        confirmed=[(1323070, 1380000), (1390000, 1416580)],
        cuts=lambda lo, hi: [t for t in (1323070,) if lo <= t <= hi],
    )
    assert (pick.start_ms, pick.end_ms, pick.final, pick.sure) == (1323070, end, True, True)


def test_credits_followed_by_a_story_chapter_stop_at_their_chapter_and_are_never_final():
    # season 2 episode 24: the ending is 1234.4 to 1322.8, then Part C (1323 to 1424) is story
    end = 1441024
    pick = decide(
        "credits",
        end,
        [chapter(1234400, 1322800), plex(1234400, 1322800), online(1234400, end), vision(1234400, end)],
        story_from_ms=1322800,
        confirmed=[(1240000, 1300000)],
    )
    assert (pick.start_ms, pick.end_ms, pick.final) == (1234400, 1322800, False)
    assert not pick.sure  # sources that put the end after the story are doubted, not obeyed
    assert any("story carrying on" in note for note in pick.notes)


def test_credits_followed_by_story_that_everything_agrees_on_are_sure_but_still_not_final():
    pick = decide(
        "credits",
        1441024,
        [chapter(1234400, 1322800), plex(1234400, 1322800), vision(1234400, 1322800)],
        story_from_ms=1322800,
        confirmed=[(1234400, 1300000)],
    )
    assert (pick.end_ms, pick.final, pick.sure) == (1322800, False, True)


def test_an_intro_after_a_cold_open_starts_at_its_chapter_and_snaps_to_the_cuts():
    # season 3 episode 1: cold open, then the opening 62.98 to 153.03; Plex has 64.0 to 149.7
    pick = decide(
        "intro",
        1440084,
        [chapter(63000, 153000), plex(64000, 149700)],
        confirmed=[(95053, 149730)],
        unconfirmed=[(63996, 95053)],
        cuts=lambda lo, hi: [t for t in (62980, 153030) if lo <= t <= hi],
    )
    assert (pick.start_ms, pick.end_ms, pick.final) == (62980, 153030, False)
    assert not pick.sure  # a third of it was not found in other episodes: a person looks


def test_an_intro_extends_past_plexs_marker_to_the_hard_cut_the_chapter_points_at():
    # season 3: the opening is 0 to 90.0 with a hard cut at 90.01; Plex ends 86.7 to 88.7
    for plex_end in (86712, 88672, 88700):
        pick = decide(
            "intro",
            1440112,
            [chapter(0, 90000), plex(1001, plex_end)],
            confirmed=[(1001, plex_end)],
            unconfirmed=[(990, 1001), (plex_end, plex_end + 38)],
            cuts=lambda lo, hi: [t for t in (90010,) if lo <= t <= hi],
        )
        # sure only where the sources and the confirmed stretch end within 1.5 s of each other; 3.3 s apart waits
        assert (pick.start_ms, pick.end_ms, pick.sure) == (0, 90010, plex_end > 88000), plex_end
        assert pick.sure or any("1.5 s apart on the end" in note for note in pick.notes), plex_end


def test_an_intro_does_not_stretch_to_a_cut_when_no_other_source_reaches_it():
    pick = decide(
        "intro",
        1440112,
        [plex(1001, 86712)],
        confirmed=[(1001, 86712)],
        cuts=lambda lo, hi: [t for t in (90010,) if lo <= t <= hi],
    )
    assert (pick.start_ms, pick.end_ms) == (1001, 86712)
    assert not pick.sure


def test_a_source_that_agrees_on_one_end_only_keeps_a_pick_from_being_sure():
    end = 1440112
    pick = decide(
        "credits",
        end,
        [chapter(1335000, end), vision(1335022, end), online(1335000, 1425000)],
        confirmed=S3_FRAGMENTS["e07"],
    )
    assert (pick.start_ms, pick.end_ms, pick.sure) == (1335000, end, False)
    assert [s.name for s in pick.dissent] == ["IntroDB"]


def test_what_the_comparison_confirmed_outside_the_stretch_keeps_a_pick_from_being_sure():
    end = 1440112
    pick = decide(
        "credits",
        end,
        [chapter(1335000, end), vision(1335022, end)],
        confirmed=[(1200000, 1215000), *S3_FRAGMENTS["e07"]],
    )
    assert not pick.sure and not pick.compared


def test_the_comparison_cannot_back_a_span_on_a_few_seconds():
    end = 1440112
    assert decide("credits", end, [chapter(1335000, end)], confirmed=[(1348098, 1350475)]) is None


def test_the_sure_threshold_is_three_signals_of_which_two_are_not_the_comparison():
    assert consensus.SURE_SIGNALS == 3 and consensus.SURE_SOURCES == 2


# My Hero Academia season 3 episode 22: the comparison confirmed the ending in pieces from 22:03 to 23:18, yet the model
# alone put it on the last 5 seconds of the file (23:46 to 23:51), and that was sent to Plex by itself.
MHA_S3E22_PIECES = [(1323160, 1326914), (1341679, 1347601), (1351105, 1381677), (1385723, 1397985)]


def test_a_model_ending_that_lies_where_the_comparison_confirmed_nothing_while_it_confirmed_the_ending_elsewhere_is_disputed():
    assert consensus.disputed(1425956, 1431143, MHA_S3E22_PIECES, [])


def test_a_model_ending_the_other_sources_put_somewhere_else_is_disputed_even_without_comparison_pieces():
    assert consensus.disputed(1425956, 1431143, [], [(1316028, 1398028)])


def test_the_real_apothecary_endings_are_not_disputed_by_the_pieces_or_the_cross_checked_span_inside_them():
    for name, end in S3_DURATION.items():
        assert not consensus.disputed(1335022, end, S3_FRAGMENTS[name], []), name
    # episode 9's cross-check chose 22:16.45 where the model said 22:15.0: within the tolerance, so still the same span
    assert not consensus.disputed(1335022, 1440085, S3_FRAGMENTS["e09"], [(1336450, 1440085)])


def test_a_model_ending_running_two_seconds_past_where_the_other_sources_agree_is_disputed():
    # My Hero Academia S04E14: the sources agree the ending stops at 23:20.98, the model runs 1.96 s on into the preview
    assert consensus.disputed(1310872, 1402946, [], [(1310935, 1400983)])


def test_a_model_pick_that_starts_late_or_early_within_four_seconds_of_the_agreed_span_is_not_disputed():
    assert not consensus.disputed(1502568, 1531029, [], [(1498956, 1531029)])  # South Park S28E5, 3.6 s late
    assert not consensus.disputed(1405884, 1496937, [], [(1408951, 1496937)])  # Summer Time S01E01, 3.1 s early
    assert not consensus.disputed(1310872, 1400983 + consensus.EDGE_MS, [], [(1310935, 1400983)])
