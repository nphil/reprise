"""Review stays short: the rules of ``reviewrules`` and the chapter gap, with the real numbers of the 2026-12-17 triage."""

import pytest

from media_preview_generator.reprise import chapters, reviewrules
from media_preview_generator.reprise.reviewrules import Proposal, screen, snap_to_chapters

# ── R4: a skip never runs into a story-named chapter because of a rounding difference ───────────────────────────────


def test_summer_time_rendering_intro_ends_where_part_a_starts():
    marks = [("Part A", 376_961, 841_342)]

    start, end, notes = snap_to_chapters(291_041, 380_463, marks, duration_ms=1_424_000)

    assert (start, end) == (291_041, 376_961)  # 6:16.9, not 6:20.5
    assert notes and "6:16" in notes[0]


@pytest.mark.parametrize("end", [376_961, 376_000, 378_500 - 400, 372_000])
def test_an_edge_within_two_seconds_or_beyond_four_is_left_alone(end):
    assert snap_to_chapters(291_041, end, [("Part A", 376_961, 841_342)])[:2] == (291_041, end)


def test_chapters_nobody_named_a_story_do_not_move_an_edge():
    assert snap_to_chapters(30_000, 93_000, [("Opening", 0, 90_000), ("Chapter 2", 90_000, 600_000)])[:2] == (
        30_000,
        93_000,
    )


# ── R5: the credits between a story part and the post-credits scene ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("marks", "duration", "gap"),
    [
        # S1E2: a literal gap between Part 2 and the Epilogue
        (
            [("Part 1", 0, 600_000), ("Part 2", 600_000, 1_246_660), ("Epilogue", 1_276_650, 1_318_485)],
            1_318_485,
            (1_246_660, 1_276_650),
        ),
        # S1E9: a middle chapter named "Credits"
        (
            [("Part 2", 525_942, 1_270_980), ("Credits", 1_270_980, 1_301_760), ("Epilogue", 1_301_760, 1_340_010)],
            1_340_095,
            (1_270_980, 1_301_760),
        ),
        # S1E11
        (
            [("Part 2", 600_000, 1_275_000), ("Credits", 1_275_000, 1_305_890), ("Epilogue", 1_305_890, 1_341_525)],
            1_341_525,
            (1_275_000, 1_305_890),
        ),
    ],
)
def test_credits_between_the_last_part_and_the_epilogue_are_that_stretch(marks, duration, gap):
    assert chapters.credits_gap(marks, duration) == gap
    assert chapters.layout(marks, duration)["credits"].start_ms == gap[0]
    assert chapters.layout(marks, duration)["credits"].follows == "story"


def test_no_credits_gap_when_the_story_runs_on_without_a_post_credits_scene():
    assert chapters.credits_gap([("Part 1", 0, 600_000), ("Part 2", 600_000, 1_300_000)], 1_340_000) is None
    assert (
        chapters.credits_gap(
            [("Part 1", 0, 600_000), ("Part 2", 600_000, 1_000_000), ("Epilogue", 1_005_000, 1_100_000)], 1_340_000
        )
        is None
    )


# ── R2, R7: what is never a question ───────────────────────────────────────────────────────────────────────────────


def test_my_hero_academia_s2e4_an_ai_only_intro_beside_plexs_is_never_a_question():
    p = Proposal("intro", 0, 117_060, 1_400_000, ai_only=True, marker=(990, 113_491))

    assert screen(p) == reviewrules.Verdict(False, "weak")


@pytest.mark.parametrize(
    ("kind", "length", "raised"),
    [("credits", 9_000, False), ("credits", 10_000, True), ("intro", 7_000, False), ("intro", 8_000, True)],
)
def test_a_proposal_shorter_than_a_skip_can_be_is_recorded_silently(kind, length, raised):
    p = Proposal(
        kind,
        100_000,
        100_000 + length,
        1_400_000,
        sources=((100_000, 100_000 + length),) * 2,
        marker=(900_000, 1_000_000),
    )

    assert screen(p).raised is raised


def test_two_independent_sources_on_a_different_stretch_than_plexs_skip_are_a_question():
    p = Proposal(
        "credits",
        1_300_000,
        1_390_000,
        1_400_000,
        sources=((1_300_500, 1_390_000), (1_299_000, 1_389_000)),
        marker=(1_000_000, 1_100_000),
    )

    assert screen(p) == reviewrules.Verdict(True, reviewrules.DIFFERENT)


def test_a_skip_that_runs_over_story_is_always_a_question_and_a_sure_one_the_owner_blocks_too():
    assert (
        screen(Proposal("credits", 1_300_000, 1_390_000, story=True, marker=(1_300_000, 1_390_000))).rule
        == reviewrules.STORY
    )
    blocked = Proposal("intro", 5_000, 20_000, 1_400_000, sure=True, blocked=True)
    assert screen(blocked) == reviewrules.Verdict(True, reviewrules.BLOCKED)
    assert screen(Proposal("intro", 5_000, 20_000, 1_400_000, sure=True)).raised is False  # Reprise's own to send


def test_where_plex_has_no_skip_nothing_unsure_is_raised():
    assert screen(Proposal("intro", 5_000, 20_000, 1_400_000, sources=((5_000, 20_000),) * 2)) == reviewrules.Verdict(
        False, "none"
    )


# ── R3: same-segment refinement ────────────────────────────────────────────────────────────────────────────────────

SEASON = (90_000, 91_000, 89_500)


def refinement(**changes):
    base = {
        "kind": "intro",
        "start_ms": 10_000,
        "end_ms": 100_000,
        "duration_ms": 1_400_000,
        "sources": ((10_500, 100_800), (9_500, 99_500)),
        "marker": (9_000, 98_000),
        "season_ms": SEASON,
    }
    return Proposal(**{**base, **changes})


def test_two_sources_a_marker_on_the_same_stretch_and_the_season_length_make_a_refinement_that_is_not_raised():
    assert reviewrules.is_refinement(refinement())
    assert screen(refinement()) == reviewrules.Verdict(False, "refine")


@pytest.mark.parametrize(
    "changes",
    [
        {"sources": ((10_500, 100_800),)},  # one source
        {"sources": ((10_500, 100_800), (14_000, 100_000))},  # the second is 4 s off
        {"ai_only": True},  # the AI model alone
        {"story": True},
        {"own_marker": True},  # Plex's marker is the one Reprise or the owner sent
        {"end_ms": 90_000, "sources": ((10_000, 90_000), (10_200, 90_200))},  # 80 s in a 90 s season
        {"season_ms": (90_000, 91_000)},  # two episodes do not make a season
        {"marker": (300_000, 390_000)},  # not the same stretch
    ],
)
def test_what_is_not_a_refinement(changes):
    assert not reviewrules.is_refinement(refinement(**changes))


# ── R3b: the owner's own skips ─────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("proposed", "sources", "story", "wanted"),
    [
        ((15_500, 100_000), 2, False, True),
        ((14_900, 100_000), 2, False, False),
        ((15_500, 100_000), 1, False, False),
        ((10_000, 100_000), 1, True, True),
    ],
)
def test_the_owners_skip_is_corrected_only_for_over_five_seconds_with_two_sources_or_story(
    proposed, sources, story, wanted
):
    assert reviewrules.correction_wanted((10_000, 100_000), proposed, sources=sources, story=story) is wanted


# ── R6: partial pieces ─────────────────────────────────────────────────────────────────────────────────────────────


def test_my_hero_academia_a_piece_of_the_ending_the_comparison_alone_confirmed_is_held_not_raised():
    season = (90_000, 91_000, 90_500)
    piece = Proposal(
        "credits",
        1_380_000,
        1_411_000,
        1_440_000,
        compared_only=True,
        sources=((1_380_000, 1_411_000),),
        marker=(1_000_000, 1_100_000),
        season_ms=season,
    )
    whole = Proposal(
        "credits",
        1_321_000,
        1_411_000,
        1_440_000,
        compared_only=True,
        sources=((1_321_000, 1_411_000), (1_320_500, 1_411_000)),
        marker=(1_000_000, 1_100_000),
        season_ms=season,
    )

    assert screen(piece) == reviewrules.Verdict(False, "partial")
    assert screen(whole).raised is True


# ── R3: the ability that is watched before it acts ─────────────────────────────────────────────────────────────────


def refine_case(**changes):
    from media_preview_generator.reprise.replay import Case

    base = {
        "id": "e1",
        "show": "s",
        "season": 1,
        "episode": 1,
        "duration_ms": 1_400_000,
        "chapters": [["Intro", 9_500, 99_500], ["Part A", 99_500, 700_000]],
        "plex": [{"kind": "intro", "start_ms": 9_000, "end_ms": 98_000}],
        "online": [{"kind": "intro", "start_ms": 10_500, "end_ms": 100_800, "sources": ["skipdb"]}],
        "ranges": [],
        "evidence": [],
        "cuts": [],
        "truth": {},
    }
    return Case(**{**base, **changes})


OWNED = {"intro": [[10_000, 100_000, 1_400_000], [9_000, 99_000, 1_400_000], [10_500, 100_500, 1_400_000]]}


def test_a_refinement_of_plexs_intro_is_written_down_as_what_the_ability_would_do_and_is_judged_by_the_owners_answer():
    from media_preview_generator.reprise import examine, shadow
    from media_preview_generator.reprise.replay import Answer

    found = examine.refine_finding(
        refine_case(), "intro", Answer(10_000, 100_000, "suggested", False, "chapter+online"), OWNED
    )

    assert found is not None and (found.name, found.would["span"], found.actual["span"]) == (
        shadow.SAME_SEGMENT,
        [10_000, 100_000],
        [9_000, 98_000],
    )
    assert (
        shadow.judge_row(shadow.SAME_SEGMENT, found.would, found.actual, [10_200, 100_100], 1_400_000) == shadow.AGREED
    )
    assert (
        shadow.judge_row(shadow.SAME_SEGMENT, found.would, found.actual, [10_200, 140_000], 1_400_000) == shadow.WRONG
    )


def test_the_ai_models_one_label_alone_never_makes_a_refinement():
    from media_preview_generator.reprise import examine
    from media_preview_generator.reprise.replay import Answer

    ai = Answer(10_000, 100_000, "suggested", True, "vision")
    assert examine.refine_finding(refine_case(), "intro", ai, OWNED) is None
    assert examine.refine_finding(refine_case(online=[], chapters=[]), "intro", ai, OWNED) is None


# ── F1: credits the owner approved a few seconds short of the end ──────────────────────────────────────────────────

# (show, start, file length): the approved span ended 2.5 s before the end of the file, as the owner's answers did
SHORT_OF_THE_END = [
    ("Atlanta S2E8", 1_575_144, 1_636_639),
    ("Futurama S10E3", 1_430_000, 1_468_000),
    ("Futurama S10E6", 1_423_000, 1_475_000),
    ("Futurama S10E7", 1_425_000, 1_477_000),
]


@pytest.mark.parametrize(("show", "start", "duration"), SHORT_OF_THE_END)
def test_credits_approved_two_and_a_half_seconds_short_of_the_end_go_out_as_the_final_credits(show, start, duration):
    from media_preview_generator.reprise import policy

    end = duration - 2500
    assert policy.span_limit("credits", start, end, duration, owner=True) is None
    assert policy.final_credits_end("credits", end, duration, True) == duration
    # an owner's credits that stop earlier than the tail, or any intro, are left where the owner put them
    assert policy.final_credits_end("credits", duration - 5100, duration, True) == duration - 5100
    assert policy.final_credits_end("intro", end, duration, True) == end
    assert policy.final_credits_end("credits", end, duration, False) == end


def test_a_story_chapter_that_starts_in_the_last_seconds_keeps_the_credits_from_being_final_and_ends_them_there():
    from media_preview_generator.reprise import policy

    duration = 1_636_639
    marks = [("Scene 1", 0, 1_578_700), ("Credits", 1_578_700, 1_634_000), ("Scene 2", 1_634_000, duration)]
    assert policy.final_credits_end("credits", 1_633_000, duration, True, marks) == 1_634_000
    # Atlanta S2E8's Scene 2 starts well before the approved end: it is not in the tail, the credits are final
    atlanta = [("Scene 1", 0, 1_578_700), ("Scene 2", 1_617_530, duration)]
    assert policy.final_credits_end("credits", duration - 2500, duration, True, atlanta) == duration


# ── F6: a release's own timings against this file ─────────────────────────────────────────────────────────────────

MAD_MEN = {
    "kind": "intro",
    "start_ms": 0,
    "end_ms": 38_747,
    "duration_ms": 2_884_800,
    "sources": ((0, 38_000), (0, 37_000)),
    "marker": (30_578, 64_837),
    "season_ms": (34_259,) * 12,
}


def test_a_release_that_times_the_intro_at_another_offset_does_not_outvote_plexs_matched_marker():
    # Mad Men S3E3 opens with a 30 s content warning: chapters and online say 0:00-0:38, Plex's 0:30.6-1:04.8 is right
    assert screen(Proposal(**MAD_MEN)) == reviewrules.Verdict(False, "offset")


def test_the_other_offset_is_a_question_when_this_files_own_pictures_back_it_or_the_lengths_differ():
    assert screen(Proposal(**{**MAD_MEN, "compared": True})).raised
    assert screen(
        Proposal(**{**MAD_MEN, "start_ms": 100_000, "end_ms": 160_000, "sources": ((100_000, 160_000),) * 2})
    ).raised
    assert screen(Proposal(**{**MAD_MEN, "marker": (30_578, 50_000)})).raised  # Plex's is not the season's length
    assert screen(Proposal(**{**MAD_MEN, "season_ms": ()})).raised  # the season's length is not known


# ── F4: unnamed chapters as long as the season's ──────────────────────────────────────────────────────────────────


def test_an_unnamed_chapter_as_long_as_the_seasons_ending_is_the_ending():
    # My Hero Academia S4E14: exact 90.0 s chapters, no names
    marks = [("", 854_100, 1_310_900), ("", 1_310_900, 1_400_900), ("", 1_400_900, 1_431_900)]
    duration = 1_432_000
    assert "credits" not in chapters.layout(marks, duration)
    found = chapters.layout(marks, duration, {"credits": 90_000})["credits"]
    assert (found.start_ms, found.stop_ms, found.follows) == (1_310_900, 1_400_900, "story")
    # 1.1 s off the season's length is not that chapter, and a named chapter always wins
    assert "credits" not in chapters.layout(marks, duration, {"credits": 91_100})
    named = [("Ending", 1_300_000, 1_390_000), *marks[1:]]
    assert chapters.layout(named, duration, {"credits": 90_000})["credits"].start_ms == 1_300_000
