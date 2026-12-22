"""The replay benchmark: Reprise's rules run again on saved, anonymised real cases and scored against the owner's answers.

The fixture holds 239 episodes of seven shows (364 intros and endings the owner set or approved): what every source said
and what the owner decided. The gate is the one that matters for automatic sending: no span the rules would send by
themselves may be wrong, and none may cut into the story.
"""

import json
from pathlib import Path

from media_preview_generator.reprise import patterns, replay

FIXTURE = Path(__file__).parent / "data" / "replay-cases.json.gz"


def _report(**kwargs):
    return replay.replay(replay.load_cases(FIXTURE), **kwargs)


def test_the_rules_send_nothing_wrong_and_nothing_into_the_story():
    total = _report().total
    assert total.n == 364
    assert (total.wrong_sends, total.story_cuts) == (0, 0)
    assert total.sent >= 30  # it must still send what is right, not hold everything back


def test_every_send_is_within_a_second_or_close_to_it():
    total = _report().total
    assert total.sent_exact >= total.sent - 3


def test_a_show_whose_sources_are_dependable_is_found_exactly():
    shows = _report().by_show
    # Show F (an anime with chapters, online times and a preview after the ending) and the shows with few episodes.
    assert shows["Show F"].rate >= 0.72
    assert shows["Show C"].rate >= 0.85 and shows["Show D"].rate == 1.0
    assert shows["Show F"].wrong_sends == 0


def test_what_the_owner_confirmed_lets_more_right_spans_be_sent_and_loses_no_exact_answer():
    learned, plain = _report().total, _report(learn=False).total
    assert learned.exact >= plain.exact + 3
    assert learned.sent_exact >= plain.sent_exact + 10
    assert learned.wrong_sends == plain.wrong_sends == 0


def test_without_the_learned_brake_one_shows_intros_would_be_sent_wrong_and_the_brake_holds_them():
    # The owner's intro in Show G ends 3 to 12 seconds after every source puts it: nothing in an episode's own
    # evidence says so. Only what the owner confirmed on the other episodes does, and it holds the sends back.
    free, braked = _report(brake=False), _report()
    assert free.total.wrong_sends > 0
    assert braked.total.wrong_sends == 0
    paused = replay.paused_kinds(free)
    assert paused["Show G"] == ["intro"] and all(kinds == ["intro"] for kinds in paused.values())
    assert braked.by_show["Show G"].held > 0


def test_a_short_ending_is_never_sent_by_itself():
    # Show E's S1E3 ending is six seconds long and its true start is three seconds after what every source says.
    cases = [c for c in replay.load_cases(FIXTURE) if c.show == "Show E"]
    short = next(c for c in cases if c.truth.get("credits") and c.truth["credits"][1] - c.truth["credits"][0] < 5000)
    answers = replay.decide_case(short)
    assert answers.get("credits") is None or answers["credits"].how != "sent"


def test_the_fixture_holds_no_paths_titles_or_ids():
    text = json.dumps([c.to_json() for c in replay.load_cases(FIXTURE)])
    assert "/" not in text and "\\" not in text
    assert {c.title for c in replay.load_cases(FIXTURE)} == {f"Show {x}" for x in "ABCDEFG"}


def test_the_command_exits_with_an_error_when_a_send_would_be_wrong(capsys):
    assert replay.main([str(FIXTURE)]) == 0
    assert replay.main([str(FIXTURE), "--no-brake"]) == 1
    assert "wrong" in capsys.readouterr().out


def test_a_send_two_seconds_off_counts_against_its_show_so_the_next_episodes_wait_for_the_owner():
    # The Apothecary Diaries S03E10: Reprise's intro send was 2.17 s late; the next episode's would have been wrong too.
    case = replay.Case("e10", "Show", 3, 10, 1_440_000, [], [], [], [], [], [], {"intro": [0, 90_007]})
    assert replay.edge_errors(case.duration_ms, case.truth["intro"], [0, 92_176]) == (0, 2169)
    assert replay._was_wrong(case, "intro", replay.Answer(0, 92_176, "sent", True, "matches"))
    assert not replay._was_wrong(case, "intro", replay.Answer(0, 91_400, "sent", True, "matches"))
    assert patterns.paused([False, True])


def _comparison_case(episode, run, truth, *, agreeing=False):
    """An episode the comparison confirmed ``run`` for. With ``agreeing`` Plex and the database both have the intro the
    owner confirmed, so what would be sent for it is theirs, not the comparison's."""
    found = {"id": "run", "kind": "intro", "action": "skip", "start_ms": run[0], "end_ms": run[1]}
    found |= {"origin": "detector", "reason_code": "native_signal_match"}
    span = {"kind": "intro", "start_ms": 0, "end_ms": 90_000}
    plex = [span | {"source": "plex"}] if agreeing else []
    online = [span | {"sources": ["IntroDB"], "dissent": []}] if agreeing else []
    return replay.Case(
        f"e{episode}", "Show", 3, episode, 1_440_000, [], plex, online, [found], [], [], {"intro": list(truth)}
    )


def test_a_show_the_comparison_usually_cuts_elsewhere_is_not_sent_on_the_comparisons_word_alone():
    # The Apothecary Diaries: the comparison ran 3 s short of the 90 s intro on episode after episode (others' spans
    # were sent for those), and the one episode whose send would have shown it left the library with its file. The
    # next comparison-only intro (0.8 to 89.3 s against the owner's 2.3 to 93.0 s) then went out.
    short = [_comparison_case(n, (1_126, 86_712), (0, 90_000), agreeing=True) for n in range(1, 5)]
    lone = _comparison_case(11, (792, 89_256), (2_252, 93_010))
    report = replay.replay([*short, lone])
    assert report.answers["e11"]["intro"].basis == "matches"
    assert report.total.wrong_sends == 0
    assert [(miss["episode"], miss["how"]) for miss in report.total.misses] == [(11, "suggested")]
    assert replay.compared_off(short) == {"Show": frozenset({"intro"})}


def test_the_comparison_is_still_sent_alone_where_it_is_off_on_no_more_than_half_of_a_shows_episodes():
    right = [_comparison_case(n, (0, 90_000), (0, 90_000)) for n in range(1, 3)]
    short = [_comparison_case(n, (1_126, 86_712), (0, 90_000), agreeing=True) for n in range(3, 5)]
    assert replay.compared_off([*right, *short]) == {}
    assert patterns.comparison_off([False] * 5 + [True] * 6) and not patterns.comparison_off([False] * 5 + [True] * 5)
