"""The owner-confirmed show pattern: when several episodes the owner confirmed of a show put the intro or the credits at the
same place, a lone reading of another episode that lies there is sure. The real numbers are the 15 Hey Arnold! episodes
whose intro and credits were checked frame by frame (three of them have credits that do not follow the show's usual),
and the shows whose episodes do not repeat their timing (a cold open of any length) must not make a pattern at all."""

from pathlib import Path

import pytest

from media_preview_generator.reprise import consensus, replay, shadow, showpattern
from media_preview_generator.reprise.consensus import CHAPTER, VISION, Source, decide
from media_preview_generator.reprise.shadow import AGREED, CLOSE, SHOW_PATTERN, STORY_CUT, WRONG, judge_row
from media_preview_generator.reprise.showpattern import Confirmed, offsets, patterns_for

FIXTURE = Path(__file__).parent / "data" / "replay-cases.json.gz"
DUR = 1_400_000

# Hey Arnold!, in the order they were confirmed: (episode, duration s, intro start s, intro end s, credits start s).
# The credits of every episode run to the end of the file (S03E13's stop 2.2 s short of it).
ARNOLD = [
    ("S01E03", 1406.037, 0.0, 48.282, 1359.548),
    ("S01E19", 1416.938, 1.188, 48.282, 1370.308),
    ("S01E34", 1415.936, 0.0, 48.282, 1369.308),
    ("S02E03", 1415.850, 0.0, 48.532, 1369.432),
    ("S02E19", 1416.192, 0.0, 48.386, 1395.206),  # credits 21 s long
    ("S02E30", 1416.192, 0.0, 48.282, 1370.058),
    ("S03E02", 1468.928, 2.461, 4.129, 1454.990),  # the detector's 1.7 s piece of an intro; credits 14 s
    ("S03E13", 1422.975, 0.562, 50.302, 1373.194),
    ("S03E24", 1418.984, 0.0, 48.474, 1412.046),  # credits 7 s long
    ("S04E03", 1413.760, 0.0, 48.282, 1367.306),
    ("S04E17", 1416.639, 0.0, 48.962, 1370.058),
    ("S04E29", 1417.301, 0.0, 48.760, 1370.682),
    ("S05E03", 1417.557, 0.0, 48.734, 1370.434),
    ("S05E15", 1415.765, 0.0, 48.926, 1409.578),  # credits 6 s long
    ("S05E29", 1418.218, 0.0, 49.156, 1370.560),
]
ENDS_SHORT = {"S03E13": 1420.754}


def _ms(seconds):
    return round(seconds * 1000)


def _arnold(rows=ARNOLD):
    episodes = []
    for name, duration, intro_start, intro_end, credits_start in rows:
        end = ENDS_SHORT.get(name, duration)
        spans = {"intro": (_ms(intro_start), _ms(intro_end)), "credits": (_ms(credits_start), _ms(end))}
        episodes.append(Confirmed(name, int(name[1:3]), _ms(duration), spans))
    return episodes


def _episode(name):
    return next(row for row in ARNOLD if row[0] == name)


def _reading(kind, name, *, start=None, end=None):
    """What the local model reads for an Arnold episode: the owner's own span (it matches the frames) unless given."""
    _, duration, intro_start, intro_end, credits_start = _episode(name)
    if kind == "intro":
        return Source(
            VISION, "AI model", _ms(intro_start if start is None else start), _ms(intro_end if end is None else end)
        )
    return Source(
        VISION, "AI model", _ms(credits_start if start is None else start), _ms(duration if end is None else end)
    )


def _habit(kind, name, season=4):
    found = patterns_for(_arnold()[:8], season)
    return found[kind].habit(_ms(_episode(name)[1]))


# ── the pattern is learned from the episodes that agree ─────────────────────────────────────────────────────────


def test_hey_arnold_has_a_pattern_for_its_intro_and_its_credits_across_seasons():
    found = patterns_for(_arnold(), 4)
    intro, credits = found["intro"], found["credits"]
    assert (intro.scope, credits.scope) == ("show", "show")
    assert (intro.first_ms, intro.second_ms) == (0, 48_282)
    assert 46_000 <= credits.first_ms <= 46_700 and credits.second_ms == 0  # 46.5 s before the end, to the end
    assert intro.episodes >= showpattern.MIN_EPISODES and credits.episodes >= showpattern.MIN_EPISODES


def test_the_credits_that_run_5_to_20_seconds_and_the_intro_piece_do_not_fit_the_pattern():
    found = patterns_for(_arnold(), 4)
    by_name = {e.id: e for e in _arnold()}
    for name in ("S02E19", "S03E24", "S05E15", "S03E02"):
        episode = by_name[name]
        assert not found["credits"].fits(offsets("credits", episode.duration_ms, *episode.spans["credits"])), name
    fragment = by_name["S03E02"]
    assert not found["intro"].fits(offsets("intro", fragment.duration_ms, *fragment.spans["intro"]))
    # ... and the ones that agree do
    typical = by_name["S04E17"]
    assert found["credits"].fits(offsets("credits", typical.duration_ms, *typical.spans["credits"]))
    assert found["intro"].fits(offsets("intro", typical.duration_ms, *typical.spans["intro"]))


def test_a_pattern_needs_five_confirmed_episodes_that_agree():
    assert patterns_for(_arnold()[:4], 4) == {}
    assert set(patterns_for(_arnold()[:6], 4)) == {"intro", "credits"}  # the 5th credits are an outlier


def test_a_pattern_is_not_used_for_an_episode_it_was_learned_from():
    found = patterns_for(_arnold(), 4)
    duration = _ms(_episode("S04E17")[1])
    assert showpattern.habits(found, duration, "S04E17") != {}
    first = found["intro"].window[0]
    assert showpattern.habits(found, duration, first).get("intro") is None


def test_a_pattern_stops_when_the_episodes_confirmed_since_do_not_agree():
    later = [
        Confirmed(f"L{i}", 5, _ms(1415), {"intro": (0, _ms(80 + 9 * i)), "credits": (_ms(1300 - 8 * i), _ms(1415))})
        for i in range(14)
    ]
    assert patterns_for(_arnold()[:8], 4) != {}
    assert patterns_for([*_arnold()[:8], *later], 4) == {}


def test_a_pattern_of_one_season_is_not_a_pattern_of_the_show_and_covers_only_that_season():
    one_season = [
        Confirmed(f"E{i}", 2, _ms(1400), {"intro": (0, _ms(48.3)), "credits": (_ms(1354), _ms(1400))}) for i in range(6)
    ]
    found = patterns_for(one_season, 2)
    assert found["intro"].scope == "season" and found["intro"].season == 2
    assert patterns_for(one_season, 3) == {}


COMMUNITY_S3_INTRO = [
    (1273457, 154076, 170926),
    (1282975, 133437, 159537),
    (1286053, 147000, 172900),
    (1279421, 174513, 185524),
    (1288764, 130093, 155572),
    (1249916, 87504, 111612),
    (1286220, 227315, 238994),
    (1282745, 111491, 138310),
]
OFFICE_S2_INTRO = [
    (1274912, 68193, 100267),
    (1298560, 32950, 66441),
    (1271562, 77536, 109610),
    (1272939, 167626, 200784),
    (1262887, 90799, 122873),
    (1285326, 102352, 134426),
]
MHA_S4_CREDITS = [
    (1431972, 1310893, 1400941),
    (1432138, 1275107, 1365072),
    (1431472, 1296378, 1386427),
    (1432138, 1310226, 1401108),
    (1432013, 1264972, 1354937),
    (1431973, 1310893, 1400941),
]
RICK_AND_MORTY_INTRO = [
    (1320000 + 700 * i, s * 1000, s * 1000 + 33000) for i, s in enumerate((45, 120, 18, 95, 70, 150, 31, 88))
]


@pytest.mark.parametrize(
    ("kind", "rows"),
    [
        ("intro", COMMUNITY_S3_INTRO),
        ("intro", OFFICE_S2_INTRO),
        ("credits", MHA_S4_CREDITS),
        ("intro", RICK_AND_MORTY_INTRO),
    ],
    ids=["community-cold-opens", "the-office-cold-opens", "my-hero-academia-s4-endings", "rick-and-morty-cold-opens"],
)
def test_shows_whose_episodes_do_not_repeat_their_timing_make_no_pattern(kind, rows):
    episodes = [Confirmed(f"e{i}", 3, duration, {kind: (start, end)}) for i, (duration, start, end) in enumerate(rows)]
    assert kind not in patterns_for(episodes, 3)


# ── a lone reading backed by the pattern ────────────────────────────────────────────────────────────────────────


def test_a_medium_reading_that_lies_where_the_episodes_put_it_is_sure_and_without_the_pattern_it_is_nothing():
    duration = _ms(_episode("S04E17")[1])
    for kind in ("intro", "credits"):
        reading = _reading(kind, "S04E17")
        assert decide(kind, duration, [reading]) is None
        pick = decide(kind, duration, [reading], habit=_habit(kind, "S04E17"))
        assert pick is not None and pick.sure and pick.patterned
        assert (pick.start_ms, pick.end_ms) == (reading.start_ms, reading.end_ms)  # the edges are the reading's own
        assert pick.final is (kind == "credits")


def test_a_reading_that_lies_elsewhere_is_not_backed_for_the_outliers_and_nothing_is_sent():
    for name in ("S02E19", "S03E24", "S05E15"):
        duration = _ms(_episode(name)[1])
        assert decide("credits", duration, [_reading("credits", name)], habit=_habit("credits", name)) is None, name
    duration = _ms(_episode("S03E02")[1])
    assert decide("intro", duration, [_reading("intro", "S03E02")], habit=_habit("intro", "S03E02")) is None


def test_a_reading_off_the_pattern_by_more_than_a_second_and_a_half_is_not_backed():
    duration = _ms(_episode("S04E17")[1])
    late = _reading("intro", "S04E17", end=52.0)
    assert decide("intro", duration, [late], habit=_habit("intro", "S04E17")) is None
    early_credits = _reading("credits", "S04E17", start=1366.0)
    assert decide("credits", duration, [early_credits], habit=_habit("credits", "S04E17")) is None


def test_the_pattern_never_makes_a_span_by_itself():
    duration = _ms(_episode("S04E17")[1])
    habit = _habit("credits", "S04E17")
    assert decide("credits", duration, [], habit=habit) is None
    # a chapter or a database that happens to lie there is not a reading of the episode: still no span of its own making
    assert (
        decide("credits", duration, [Source(CHAPTER, "Chapter marks", habit.start_ms, habit.end_ms)], habit=habit)
        is None
    )


def test_a_backed_reading_still_stops_where_the_chapters_show_story_after_the_credits():
    duration = _ms(_episode("S04E17")[1])
    reading = _reading("credits", "S04E17")
    story_from = reading.start_ms + 20_000
    pick = decide("credits", duration, [reading], habit=_habit("credits", "S04E17"), story_from_ms=story_from)
    assert pick is None or not pick.sure


def test_a_backed_reading_of_a_credits_roll_too_short_to_send_is_still_not_sure():
    duration = _ms(1400)
    habit = consensus.Habit(duration - 8_000, duration)  # a show whose credits are 8 s long
    pick = decide("credits", duration, [Source(VISION, "AI model", duration - 8_100, duration)], habit=habit)
    assert pick is None  # not sure, so nothing beyond the reading alone, which is not sent


def test_a_sure_pick_the_sources_already_make_is_returned_untouched():
    duration = _ms(_episode("S04E17")[1])
    sources = [_reading("credits", "S04E17"), Source(CHAPTER, "Chapter marks", _ms(1370.2), duration)]
    confirmed = [(_ms(1371), _ms(1400)), (_ms(1400), duration)]
    plain = decide("credits", duration, sources, confirmed=confirmed)
    assert plain is not None and plain.sure and not plain.patterned
    assert decide("credits", duration, sources, confirmed=confirmed, habit=_habit("credits", "S04E17")) == plain


# ── what the record says about it ───────────────────────────────────────────────────────────────────────────────


def test_the_show_pattern_is_one_more_ability_and_may_act():
    assert len(shadow.CAPABILITIES) == 11 and shadow.CAPABILITIES[SHOW_PATTERN].acts


def test_a_send_the_pattern_made_possible_is_judged_by_the_owners_span_like_any_edge():
    would = {"span": [0, 48_962]}
    assert judge_row(SHOW_PATTERN, would, None, [0, 48_500], DUR) == AGREED
    assert judge_row(SHOW_PATTERN, would, None, [0, 51_000], DUR) == CLOSE
    assert judge_row(SHOW_PATTERN, would, None, [0, 40_000], DUR) == STORY_CUT
    assert judge_row(SHOW_PATTERN, would, None, [0, 60_000], DUR) == WRONG


def test_the_replay_with_the_pattern_sends_nothing_the_replay_without_it_did_not_and_nothing_wrong():
    cases = replay.load_cases(FIXTURE)
    plain, backed = replay.replay(cases), replay.replay(cases, show_patterns=True)
    assert (backed.total.wrong_sends, backed.total.story_cuts) == (0, 0)
    assert backed.total.sent >= plain.total.sent and backed.total.sent_exact >= plain.total.sent_exact
    for case_id, answers in plain.answers.items():
        for kind, answer in answers.items():
            if answer.how == "sent":
                assert backed.answers[case_id][kind].how == "sent"
                assert backed.answers[case_id][kind].span() == answer.span()
