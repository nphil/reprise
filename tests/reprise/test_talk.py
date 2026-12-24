"""Talk under a skip: the rules (``reprise.talk``) and what they lead to (``reprise.talkunder``): the line written
down, and an automatic send held back for the owner."""

import pytest

from media_preview_generator.reprise import shadow, talk, talkunder
from media_preview_generator.reprise.subtitlelines import Line
from tests.reprise.test_autosend import T0, _marker_rows, _marker_times, confirmed, lab  # noqa: F401  (fixture)

LENGTH = 1_300_000
START, END = 1_200_000, LENGTH  # a credits skip that runs to the file's end


def line(at_s, text, secs=2.0, style=""):
    """A line ``at_s`` seconds into the skip."""
    start = START + int(at_s * 1000)
    return Line(start, start + int(secs * 1000), text, style)


def found(lines, ask=lambda q, s: {"answer": "talking"}, **rules):
    out = talk.story(lines, START, END, LENGTH, ask, **rules)
    return None if out is None else [x.line.text for x in out]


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


def test_each_line_says_why_it_counts_and_only_a_crossing_one_is_certain():
    crossing = Line(START - 1500, START + 1500, "And I never want to see you again, do you hear me?")
    lines = [crossing, line(40, "I still love you, you know.")]
    silent = confirmed_skips(lambda i: [line(2, f"Words elsewhere {i}")])

    first, second = talk.story(lines, START, END, LENGTH, lambda q, s: None, answered=silent)

    assert (first.why, first.certain) == (talk.CROSSES, True)
    assert (second.why, second.reached, second.certain) == (talk.SILENT, 4, False)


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


def watcher(lab, said, record=None):  # noqa: F811
    """A ``TalkUnder`` over the lab's library whose every file has the subtitle lines ``said``."""
    reads = []

    def read(path, start_ms, end_ms, *, ffmpeg):
        reads.append((start_ms, end_ms))
        return [x for x in said if x.end_ms > start_ms and x.start_ms < end_ms]

    record = record or shadow.Shadow(lab.service)
    under = talkunder.TalkUnder(
        lab.service,
        State(),
        record,
        clock=lambda: T0,
        ffmpeg=lambda: "ffmpeg",
        ask=lambda q, s: {"answer": "talking"},
        read=read,
    )
    return under, record, reads


def test_a_send_with_somebody_still_talking_waits_for_the_owner_and_the_rest_goes(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "intro", 10_000, 20_000), confirmed(ep, "credits", 80_000, 95_000))
    said = Line(79_000, 82_000, "I never want to see you again, never!")
    under, record, _ = watcher(lab, [said])
    lab.sender.talk_under = under.hold

    assert lab.sweep(T0) == 1

    assert _marker_times(lab.plex, "intro") == [(10_000, 20_000)]
    assert _marker_times(lab.plex, "credits") == []
    assert lab.ranges(ep)["credits-80000"].review_status == "proposed"
    assert lab.post.calls == []  # the skip waits in "To approve" like any other: no message of its own
    [row] = record.rows_of(ep.vid, (shadow.TALK_INSIDE,))
    assert row["would"] == {
        "span": [80_000, 95_000],
        "new": [82_000, 95_000],
        "line": [79_000, 82_000, said.text],
        "why": talk.CROSSES,
        "certain": True,
    }

    record.keep_off(shadow.TALK_INSIDE)

    assert under.hold(ep.vid, "credits", 80_000, 95_000) is None
    assert record.turn_on(shadow.TALK_INSIDE)
    assert under.hold(ep.vid, "credits", 80_000, 95_000) is not None


def test_talk_that_is_not_certain_is_written_down_and_sent(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))
    under, record, _ = watcher(lab, [Line(85_000, 88_000, "I never want to see you again, never!")])
    lab.sender.talk_under = under.hold

    assert lab.sweep(T0) == 1

    assert len(_marker_rows(lab.plex, "credits")) == 1
    [row] = record.rows_of(ep.vid, (shadow.TALK_INSIDE,))
    assert (row["would"]["why"], row["would"]["certain"]) == (talk.MODEL, False)
    # Sent on Reprise's own authority: that is no answer of the owner's.
    assert lab.store.unanswered_skips() == {(ep.vid, "credits"): (80_000, 95_000)}


def test_the_watch_looks_at_plex_s_own_skip_until_reprise_has_one(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.refresh(ep, candidates=[{"kind": "credits", "start_ms": 70_000, "end_ms": 95_000}])
    assert lab.store.unanswered_skips() == {(ep.vid, "credits"): (70_000, 95_000)}

    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))

    assert lab.store.unanswered_skips() == {(ep.vid, "credits"): (80_000, 95_000)}


def test_the_watch_judges_a_skip_once_and_again_only_when_it_changes(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))
    under, record, reads = watcher(lab, [Line(79_000, 82_000, "I never want to see you again, never!")])

    def judged():
        """How often the watch read subtitles since it was last asked."""
        reads.clear()
        under._reads.clear()
        under.watch(T0)
        return len(reads)

    assert judged()
    assert [r["would"]["span"] for r in record.rows_of(ep.vid, (shadow.TALK_INSIDE,))] == [[80_000, 95_000]]
    assert not judged()
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))  # the same skip again
    assert not judged()

    lab.store.save_no_skip([ep.vid], "credits", "change", [(80_000, 95_000)], T0)  # answered: no skip here
    assert not judged()
    lab.store.forget_no_skip("change")  # the answer taken back
    assert judged()
    assert not judged()

    lab.analyse(ep, confirmed(ep, "credits", 70_000, 95_000))  # a new proposal
    assert judged()
    assert [r["would"]["span"] for r in record.rows_of(ep.vid, (shadow.TALK_INSIDE,))] == [[70_000, 95_000]]

    lab.owner_review(ep, [{"range_id": "credits-70000", "review_status": "approved"}])
    assert not judged() and lab.store.unanswered_skips() == {}
