"""Talk under a skip: the rules (``reprise.talk``) and what they lead to (``reprise.talkunder``): the line written
down, and an automatic send held back for the owner."""

import pytest

from media_preview_generator.reprise import shadow, talk, talkunder
from media_preview_generator.reprise.subtitlelines import Line
from tests.reprise.test_autosend import T0, _marker_times, confirmed, lab  # noqa: F401  (fixture)

LENGTH = 1_300_000
START, END = 1_200_000, LENGTH  # a credits skip that runs to the file's end


def line(at_s, text, secs=2.0, style=""):
    """A line ``at_s`` seconds into the skip."""
    start = START + int(at_s * 1000)
    return Line(start, start + int(secs * 1000), text, style)


def found(lines, ask=lambda q, s: {"answer": "talking"}, **rules):
    out = talk.story(lines, START, END, LENGTH, ask, **rules)
    return None if out is None else [x.text for x in out]


@pytest.mark.parametrize(
    "lyric",
    [
        "♪ and the night goes on ♪",
        "* Are you the one? *",
        "kimi no namae wo yobu koe",
        "[upbeat music playing]",
        "Captioned by Someone",
        "and NICKELODEON",
        "Visit www.example.com",
    ],
)
def test_what_the_text_says_is_not_talk_is_never_talk(lyric):
    assert found([line(5, lyric)]) == []


def test_next_time_on_ends_the_story_also_when_said_just_before_the_skip():
    lines = [line(-6, "Next time on The Show."), line(3, "You ruined my wedding!"), line(9, "How could you?")]

    assert found(lines) == []


def test_a_line_running_over_the_start_is_talk_whatever_the_season_says():
    crossing = Line(START - 1500, START + 1500, "And I never want to see you again, do you hear me?")
    answered = [talk.Answered([crossing], START, END, LENGTH)] * 3

    assert found([crossing], ask=lambda q, s: None, answered=answered, repeated={crossing}) == [crossing.text]


def test_the_shows_theme_is_recognised_by_other_episodes_having_it():
    theme = [line(2, "Adventure time, come on grab your friends"), line(6, "We will go to very distant lands")]
    others = [(theme, START), (theme, START)]

    assert found(theme, repeated=talk.theme(theme, START, others)) == []


def confirmed_skips(say, count=4):
    """``count`` other episodes' confirmed skips; ``say(i)`` are the lines of each."""
    return [talk.Answered(say(i), START, END, LENGTH) for i in range(count)]


@pytest.mark.parametrize(
    "say,expected",
    [
        # most have talk at this place: a preview is what the show does there
        (lambda i: [line(40, f"Coming up, something else {i}")], []),
        # they are silent there: this talk is a finding, without asking the model
        (lambda i: [line(2, f"Words elsewhere {i}")], ["I still love you, you know."]),
        # theirs was announced, which says nothing about talk that comes unannounced
        (lambda i: [line(38, "Next time on the show."), line(40, "He did what?")], ["I still love you, you know."]),
    ],
    ids=["habit", "silent", "announced"],
)
def test_the_owners_confirmed_skips_say_whether_talk_at_a_place_is_usual(say, expected):
    assert found([line(40, "I still love you, you know.")], ask=lambda q, s: None, answered=confirmed_skips(say)) == (
        expected
    )


def test_only_the_model_can_tell_without_answered_skips_and_without_it_there_is_no_answer():
    lines = [line(40, "Under the pale moon we ran")]

    assert found(lines, ask=lambda q, s: {"answer": "song"}) == []
    assert found(lines, ask=lambda q, s: None) is None


def test_a_confirmed_opening_counts_only_what_runs_over_its_edges():
    lines = [
        line(10, "Wrong episode's dialogue in the middle"),
        Line(START - 1500, START + 1500, "Wait, come back here, please do not go!"),
    ]

    assert found(lines, edges_only=True) == ["Wait, come back here, please do not go!"]


def test_a_track_talking_through_a_confirmed_opening_is_out_of_step():
    lines = [line(i * 5, f"Somebody says sentence number {i}.", secs=4) for i in range(1, 7)]

    assert talk.out_of_step(lines, START, START + 40_000)
    assert not talk.out_of_step(lines[:2], START, START + 40_000)


def test_the_skip_that_leaves_the_talk_alone():
    assert talk.shortened([line(1, "a")], START, END) == (line(1, "a").end_ms, END)
    assert talk.shortened([line(95, "a")], START, END) == (START, line(95, "a").start_ms)
    assert talk.shortened([line(5, "a"), line(94, "b")], START, START + 100_000) is None


def test_the_record_is_right_only_when_the_owners_skip_leaves_the_line_out():
    would = {"line": [1_250_000, 1_253_000, "We need to talk about your mother."]}

    assert shadow.judge_row(shadow.TALK_INSIDE, would, None, [1_255_000, LENGTH], LENGTH) == shadow.AGREED
    assert shadow.judge_row(shadow.TALK_INSIDE, would, None, [START, LENGTH], LENGTH) == shadow.WRONG


class State(dict):
    put = dict.__setitem__


def test_a_send_with_talk_under_its_credits_waits_for_the_owner_and_the_rest_goes(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "intro", 10_000, 20_000), confirmed(ep, "credits", 80_000, 95_000))
    said = Line(79_000, 82_000, "I never want to see you again, never!")
    record = shadow.Shadow(lab.service)

    def read(path, start_ms, end_ms, *, ffmpeg):
        return [said] if start_ms <= said.start_ms < end_ms else []

    under = talkunder.TalkUnder(lab.service, State(), record, clock=lambda: T0, ffmpeg=lambda: "ffmpeg", read=read)
    lab.sender.talk_under = under.hold

    assert lab.sweep(T0) == 1

    assert _marker_times(lab.plex, "intro") == [(10_000, 20_000)]
    assert _marker_times(lab.plex, "credits") == []
    assert lab.ranges(ep)["credits-80000"].review_status == "proposed"
    [row] = record.rows_of(ep.vid, (shadow.TALK_INSIDE,))
    assert row["would"] == {"span": [80_000, 95_000], "new": [82_000, 95_000], "line": [79_000, 82_000, said.text]}

    record.keep_off(shadow.TALK_INSIDE)

    assert under.hold(ep.vid, "credits", 80_000, 95_000) is None
