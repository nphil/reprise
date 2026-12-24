"""Talk under a skip: the rules (``reprise.talk``) and what they lead to (``reprise.talkunder``): the line written
down, an automatic send held back for the owner while the ability watches, and moved off the talk once it is on."""

import pytest

from media_preview_generator.reprise import approvals, credits_rules, shadow, talk, talkunder
from media_preview_generator.reprise.autosend import TalkSender
from media_preview_generator.reprise.subtitlelines import Line
from tests.reprise.test_autosend import (  # noqa: F401  (``lab`` is a fixture)
    T0,
    _marker_rows,
    _marker_times,
    _seed_marker,
    confirmed,
    lab,
    suggestion,
)

LENGTH = 1_300_000
START, END = 1_200_000, LENGTH  # a credits skip that runs to the file's end


def line(at_s, text, secs=2.0, style=""):
    """A line ``at_s`` seconds into the skip."""
    start = START + int(at_s * 1000)
    return Line(start, start + int(secs * 1000), text, style)


def found(lines, ask=lambda q, s: {"answer": "talking"}, **rules):
    out, complete = talk.story(lines, START, END, LENGTH, ask, **rules)
    return [x.line.text for x in out] if out or complete else None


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

    (first, second), _ = talk.story(lines, START, END, LENGTH, lambda q, s: None, answered=silent)

    assert (first.why, first.certain) == (talk.CROSSES, True)
    assert (second.why, second.reached, second.certain) == (talk.SILENT, 4, False)


def test_a_track_talking_through_a_confirmed_opening_is_out_of_step():
    lines = [line(i * 5, f"Somebody says sentence number {i}.", secs=4) for i in range(1, 7)]

    assert talk.out_of_step(lines, START, START + 40_000)
    assert not talk.out_of_step(lines[:2], START, START + 40_000)


@pytest.mark.parametrize(
    "said,stretch",
    [
        ([line(-1, "in front")], (START + 1_000, END)),
        ([line(95, "behind")], (START, START + 95_000)),
        ([line(20, "in the middle")], (START + 22_000, END)),
        # in front, in the middle and behind: the longest stretch between them
        ([line(-1, "a"), line(30, "b"), line(70, "c"), line(95, "d")], (START + 32_000, START + 70_000)),
        ([line(8, "a"), line(17, "b"), line(26, "c"), line(35, "d")], (START + 37_000, END)),
        # two lines at once, the longer one ending last
        ([line(0, "a", secs=20), line(5, "b")], (START + 20_000, END)),
    ],
)
def test_the_stretch_a_skip_is_moved_to_holds_none_of_the_talk(said, stretch):
    assert talk.free_stretch(said, START, END) == stretch


def test_no_stretch_is_left_of_a_skip_with_talk_all_through_it():
    assert talk.free_stretch([line(n, "a") for n in range(1, 100, 9)], START, START + 100_000) is None


def test_the_record_is_right_only_when_the_owners_skip_leaves_the_line_out():
    would = {"line": [1_250_000, 1_253_000, "We need to talk about your mother."]}

    assert shadow.judge_row(shadow.TALK_INSIDE, would, None, [1_255_000, LENGTH], LENGTH) == shadow.AGREED
    assert shadow.judge_row(shadow.TALK_INSIDE, would, None, [START, LENGTH], LENGTH) == shadow.WRONG


class State(dict):
    put = dict.__setitem__


def watcher(lab, said, record=None, ask=lambda q, s: {"answer": "talking"}, cuts=()):  # noqa: F811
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
        ask=ask,
        read=read,
        cuts=lambda version_id: lambda lo, hi: [c for c in cuts if lo <= c <= hi],
        model_on=lambda: True,
    )
    return under, record, reads


def test_a_send_with_somebody_still_talking_waits_for_the_owner_and_the_rest_goes(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "intro", 10_000, 20_000), confirmed(ep, "credits", 80_000, 95_000))
    said = Line(79_000, 82_000, "I never want to see you again, never!")
    under, record, _ = watcher(lab, [said])
    lab.sender.talk = under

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

    assert under.apply([ep.vid], "credits", 80_000, 95_000).action == "keep"
    assert record.turn_on(shadow.TALK_INSIDE)
    # it stood when the ability was turned on: held for him as before, and not moved
    assert under.apply([ep.vid], "credits", 80_000, 95_000).action == "hold"


def test_talk_that_is_not_certain_is_written_down_and_sent(lab):  # noqa: F811
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))
    under, record, _ = watcher(lab, [Line(85_000, 88_000, "I never want to see you again, never!")])
    lab.sender.talk = under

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


SPOKEN = "I never want to see you again, never!"


def turned_on(lab, said, **options):  # noqa: F811
    """A watcher of ``said`` whose ability was turned on before anything was analysed, sending with the lab's sender."""
    under, record, _ = watcher(lab, said, **options)
    assert record.turn_on(shadow.TALK_INSIDE)
    assert under.moving()
    lab.sender.talk = under
    return under, record


def approved(lab, ep, kind="credits"):  # noqa: F811
    return [(r.start_ms, r.end_ms) for r in lab.ranges(ep).values() if r.kind == kind and r.review_status == "approved"]


@pytest.mark.parametrize(
    "credits,said,cuts,sent",
    [
        # talk in front: it starts after the line, and goes on to the next cut of the picture
        ((60_000, 100_000), (59_000, 62_000), (62_600,), (62_600, 100_000)),
        ((60_000, 100_000), (59_000, 62_000), (64_000,), (62_000, 100_000)),
        # talk behind: it ends before the line (or the cut before it), and is no longer credits to the end of the file
        ((60_000, 100_000), (93_000, 96_000), (), (60_000, 93_000)),
        ((60_000, 100_000), (93_000, 96_000), (92_400,), (60_000, 92_400)),
        # talk too close to the end for Plex to hold: it ends far enough from the file's end not to run to it
        ((60_000, 100_000), (98_500, 100_000), (), (60_000, 97_999)),
        # talk in the middle: the longer side
        ((60_000, 100_000), (70_000, 72_000), (), (72_000, 100_000)),
    ],
)
def test_a_skip_that_comes_up_is_moved_off_the_talk(lab, credits, said, cuts, sent):  # noqa: F811
    under, record = turned_on(lab, [Line(*said, SPOKEN)], cuts=cuts)
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", *credits))

    assert lab.sweep(T0) == 1

    assert approved(lab, ep) == [sent]
    assert len(_marker_rows(lab.plex, "credits")) == 1
    assert record.row(shadow.TALK_INSIDE, ep.vid, "credits")["acted"]  # his undoing it counts against the ability


def test_the_other_kind_goes_in_the_same_change(lab):  # noqa: F811
    turned_on(lab, [Line(59_000, 62_000, SPOKEN)])
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "intro", 10_000, 20_000), confirmed(ep, "credits", 60_000, 100_000))

    assert lab.sweep(T0) == 1

    assert (approved(lab, ep, "intro"), approved(lab, ep)) == ([(10_000, 20_000)], [(62_000, 100_000)])
    assert lab.applied() == {"n": 1, "episodes": 1}


def test_a_moved_skip_that_is_undone_is_not_sent_again(lab):  # noqa: F811
    turned_on(lab, [Line(59_000, 62_000, SPOKEN)])
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 60_000, 100_000))
    before = lab.rows()
    assert lab.sweep(T0) == 1
    [change] = lab.query("SELECT id FROM reprise_publication_changes")

    lab.publisher.undo(change["id"], "owner")

    assert lab.sweep(T0 + 3600) == 0
    assert _marker_rows(lab.plex, "credits") == [] and lab.rows()["taggings"] == before["taggings"]


def test_every_file_of_the_episode_gets_the_same_moved_skip(lab):  # noqa: F811
    turned_on(lab, [Line(95_500, 96_900, SPOKEN)])
    ep = lab.episode(1)
    copy = lab.copy_of(ep, duration=97_000)  # the shorter file sets how late the credits may still end
    for file in (ep, copy):
        lab.analyse(file, confirmed(file, "credits", 60_000, 96_000))

    assert lab.sweep(T0) == 1

    assert approved(lab, ep) == approved(lab, copy) == [(60_000, 94_999)]


def test_a_skip_with_talk_all_through_it_is_not_sent(lab):  # noqa: F811
    turned_on(lab, [Line(n, n + 3_000, SPOKEN) for n in range(80_000, 95_000, 6_000)])
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))
    before = lab.rows()

    assert lab.sweep(T0) == 0

    assert lab.rows() == before
    assert lab.ranges(ep)["credits-80000"].review_status == "proposed"


def test_without_the_model_s_answer_the_skip_waits(lab):  # noqa: F811
    turned_on(lab, [Line(85_000, 88_000, "Under the pale moon we ran")], ask=lambda q, s: None)
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))

    assert lab.sweep(T0) == 0

    assert [a["outcome"] for a in lab.attempts(ep)] == ["retry"]
    assert _marker_rows(lab.plex, "credits") == []


def plex_credits(lab, start=70_000, end=100_000):  # noqa: F811
    """An episode where Plex has a credits skip and Reprise found nothing of its own, and the sender that moves it."""
    ep = lab.episode(1)
    _seed_marker(lab.plex, "credits", start, end, 0)
    lab.refresh(ep, candidates=[{"kind": "credits", "start_ms": start, "end_ms": end}])
    lab.analyse(ep, suggestion(ep, "credits", start, end))
    sender = TalkSender(
        lab.service,
        lab.concerns,
        lab.state,
        config_dir=str(lab.dir),
        kinds=lambda: ("credits",),
        others=(),
        clock=lab.clock,
        backup=lab.backups,
    )
    return ep, sender


def test_plex_s_own_skip_is_moved_off_the_talk(lab):  # noqa: F811
    under, record = turned_on(lab, [Line(69_000, 74_000, SPOKEN)])
    ep, sender = plex_credits(lab)
    sender.talk, sender.plex_kinds = under, sender.offered
    under.watch(T0)

    assert lab.sweep(T0, sender) == 1

    assert approved(lab, ep) == [(74_000, 100_000)]
    assert len(_marker_rows(lab.plex, "credits")) == 1
    assert record.row(shadow.TALK_INSIDE, ep.vid, "credits")["acted"]


def test_plex_s_skip_that_stood_when_the_ability_was_turned_on_stays(lab):  # noqa: F811
    under, record, _ = watcher(lab, [Line(69_000, 74_000, SPOKEN)])
    ep, sender = plex_credits(lab)
    sender.talk, sender.plex_kinds = under, sender.offered
    record.turn_on(shadow.TALK_INSIDE)
    under.watch(T0)
    before = lab.rows()

    assert lab.sweep(T0, sender) == 0

    assert lab.rows() == before


def test_plex_s_skip_with_talk_all_through_it_is_asked_about_once(lab):  # noqa: F811
    under, _ = turned_on(lab, [Line(n, n + 3_000, SPOKEN) for n in range(70_000, 100_000, 6_000)])
    ep, sender = plex_credits(lab)
    sender.talk, sender.plex_kinds = under, sender.offered
    under.watch(T0)
    before = lab.rows()

    assert lab.sweep(T0, sender) == 0

    def cards():
        group = approvals._scan(lab.service, plex=False)
        return [i for buckets in group.values() for i in buckets["needs"]]

    [card] = cards()
    assert (card["kind"], card["start_ms"], card["end_ms"], card["rule"]) == ("credits", 70_000, 100_000, "talk")
    assert SPOKEN in card["reason"]
    assert lab.rows() == before

    answer = approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "keep")

    assert cards() == []
    assert lab.sweep(T0 + 3600, sender) == 0
    assert cards() == []
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", **_undo(answer))
    assert [c["rule"] for c in cards()] == ["talk"]


def _undo(answer):
    undo = dict(answer["undo"])
    undo.pop("copies", None)
    undo.pop("kind")
    return undo


def test_a_skip_moved_off_the_talk_is_not_held_back_for_being_a_piece_of_its_chapter():
    marks = [("Chapter 6", 1_700_000, 1_790_000)]
    moved = ("credits", 1_700_000, 1_760_000, 1_800_000, marks)

    assert credits_rules.automatic_problem(*moved, scene_follows=True)
    assert not credits_rules.automatic_problem(*moved, scene_follows=True, unmoved=(1_700_000, 1_790_000))
    # it was a piece of the chapter before anything was taken off it
    assert credits_rules.automatic_problem(*moved, scene_follows=True, unmoved=(1_700_000, 1_770_000))
