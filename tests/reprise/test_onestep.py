"""Setting one skip in one step: POST/GET ``/api/reprise/skips`` and its undo, against a real Plex database file."""

# ruff: noqa: F811 - the fixtures are imported from the approvals tests

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from media_preview_generator.reprise import approvals, autosend, chapters, credits_rules, onestep
from media_preview_generator.reprise.autosend import QueuedSender
from media_preview_generator.reprise.localvision import HIGH
from media_preview_generator.reprise.models import chapter_says_story
from tests.reprise.test_approvals import analyse, client, lab, owner_spans  # noqa: F401 - fixtures
from tests.reprise.test_autosend import DURATION, _marker_times, _plex

SKIPS = "/api/reprise/skips"


@pytest.fixture
def held(lab):
    """Someone is watching while ``held["why"]`` is set."""
    state = {}
    playback = SimpleNamespace(send_hold=lambda: state.get("why"))
    lab.service.autopilot = SimpleNamespace(playback=playback)
    return state


def next_pass(lab, held, at=10):
    """A new sender on the same database (as after a restart) makes one pass."""
    lab.clock.now = at
    sender = QueuedSender(
        lab.service,
        lab.concerns,
        lab.state,
        config_dir=str(lab.dir),
        clock=lab.clock,
        backup=lab.backups,
        hold=lambda: held.get("why"),
    )
    return sender.sweep(at)


def post(client, ep, kind="intro", **body):
    return client.post(SKIPS, json={"media_version_id": ep.vid, "kind": kind, **body})


def intro(client, ep, start=5_000, end=20_000, **body):
    return post(client, ep, start_ms=start, end_ms=end, **body)


def take_back(client, answer):
    return client.post(f"{SKIPS}/undo", json={"undo": answer.get_json()["undo"]})


def row_of(start_ms, end_ms):
    """What Plex's row holds for a credits skip it serves as ``start_ms``-``end_ms``."""
    return (start_ms - 2_000, end_ms + 2_000)


def times(lab, kind="intro", item=1):
    return [tuple(row) for row in _marker_times(lab.plex, kind, item)]


def test_a_skip_set_on_a_never_analysed_episode_is_in_plex_at_once_and_shown_as_yours(client, lab, held):
    ep = lab.episode(1)

    answer = intro(client, ep)

    assert answer.status_code == 200
    body = answer.get_json()
    assert (body["state"], body["skip"]) == ("in_plex", {"kind": "intro", "start_ms": 5_000, "end_ms": 20_000})
    assert times(lab) == [(5_000, 20_000)] and len(lab.backups.calls) == 1
    lab.plex_markers["1"] = [{"kind": "intro", "start_ms": 5_000, "end_ms": 20_000}]
    seen = client.get(f"{SKIPS}?media_version_id={ep.vid}").get_json()
    assert seen["episode"] == {
        "title": "Episode 1",
        "show": "Community",
        "season": 1,
        "episode": 1,
        "duration_ms": DURATION,
    }
    assert seen["revision"] == body["revision"]
    assert seen["skips"] == [
        {"kind": "intro", "start_ms": 5_000, "end_ms": 20_000, "set_by": "you", "state": "in_plex"}
    ]


def test_credits_that_stop_just_before_the_end_need_your_word_that_a_scene_follows(client, lab, held, monkeypatch):
    monkeypatch.setattr(credits_rules, "SHORT_FILE_MS", 60_000)  # the fixture's files run 100 seconds
    ep = lab.episode(1)
    end = DURATION - 12_000

    refused = post(client, ep, "credits", start_ms=70_000, end_ms=end)

    assert refused.status_code == 422
    assert (refused.get_json()["error"], refused.get_json()["ask"]) == ("near_end", "scene_follows")
    assert times(lab, "credits") == [] and lab.store.get_result(ep.vid) is None

    accepted = post(client, ep, "credits", start_ms=70_000, end_ms=end, scene_follows=True)

    assert accepted.get_json()["state"] == "in_plex"
    assert times(lab, "credits") == [row_of(70_000, end)]
    # Plex loses the marker: the same approval is sent again, past the same checks
    with_marker_gone(lab)
    result = lab.store.get_result(ep.vid)
    status, detail = approvals._send_one(lab.service, ep.vid)
    assert status == "sent", detail
    assert times(lab, "credits") == [row_of(70_000, end)]
    assert lab.store.get_result(ep.vid) == result
    with pytest.raises(approvals.ReviewRefused, match="scene follows"):
        approvals.add_correction(lab.service, ep.vid, "credits", 70_000, DURATION)
    assert not lab.store.add_correction(ep.vid, "credits", 70_000, DURATION, (70_000, end), "x", "y", 1.0)


def with_marker_gone(lab):
    with _plex(lab.plex) as db:
        db.execute("DELETE FROM taggings WHERE text='credits'")
        db.execute("UPDATE media_parts SET extra_data=''")


def test_a_change_made_while_someone_watches_is_sent_by_the_next_pass(client, lab, held):
    ep = lab.episode(1)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."

    answer = intro(client, ep).get_json()

    assert answer["state"] == "waiting" and "playing" in answer["message"]
    assert times(lab) == []
    assert client.get(f"{SKIPS}?media_version_id={ep.vid}").get_json()["skips"][0]["state"] == "waiting"
    assert next_pass(lab, held) == 0 and times(lab) == []
    held.clear()
    lab.switch["on"] = False  # "only when I say so" says nothing about what you changed yourself
    assert next_pass(lab, held) == 1
    assert times(lab) == [(5_000, 20_000)]
    assert next_pass(lab, held) == 0


def test_with_sending_switched_off_the_change_is_saved_and_goes_out_once_it_is_on(client, lab, held):
    ep = lab.episode(1)
    lab.publisher.writes_enabled = False

    assert intro(client, ep).get_json()["state"] == "saved"
    assert times(lab) == []
    lab.publisher.writes_enabled = True
    assert next_pass(lab, held) == 1
    assert times(lab) == [(5_000, 20_000)]


def test_only_the_last_of_two_waiting_changes_is_sent(client, lab, held):
    ep = lab.episode(1)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    first = intro(client, ep)
    intro(client, ep, 6_000, 22_000)
    held.clear()

    assert take_back(client, first).status_code == 409
    assert next_pass(lab, held) == 1
    assert times(lab) == [(6_000, 22_000)]


def test_undo_takes_a_sent_skip_back_out_of_plex_and_can_itself_be_undone(client, lab, held):
    ep = lab.episode(1)
    before = lab.rows()
    set_ = intro(client, ep)

    undone = take_back(client, set_)

    assert undone.status_code == 200 and undone.get_json()["state"] == "in_plex"
    assert times(lab) == [] and owner_spans(lab, ep) == []
    assert lab.rows()["taggings"] == before["taggings"]
    assert lab.rows()["media_parts"] == before["media_parts"]
    assert take_back(client, set_).status_code == 409
    assert take_back(client, undone).get_json()["state"] == "in_plex"
    assert times(lab) == [(5_000, 20_000)]


def test_undo_of_a_change_that_still_waited_writes_nothing(client, lab, held):
    ep = lab.episode(1)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    answer = intro(client, ep)
    held.clear()

    assert take_back(client, answer).status_code == 200
    assert owner_spans(lab, ep) == []
    assert next_pass(lab, held) == 0 and times(lab) == [] and lab.applied()["n"] == 0


def test_undo_of_a_newer_time_puts_the_earlier_one_back(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep)
    newer = intro(client, ep, 6_000, 22_000)

    assert take_back(client, newer).get_json()["skip"] == {"kind": "intro", "start_ms": 5_000, "end_ms": 20_000}
    assert times(lab) == [(5_000, 20_000)]


def test_no_intro_takes_plexs_own_out_of_a_never_analysed_episode_and_undo_puts_it_back(client, lab, held):
    plex_own = lab.episode(1)
    intro(client, plex_own)  # a marker for Plex to hold
    lab.store.delete_owner_change(lab.store.owner_changes(*_key(lab, plex_own))[0]["id"])
    second = lab.episode(2)
    intro(client, second)
    rows = lab.rows()

    removed = post(client, second, none=True)

    assert removed.get_json()["state"] == "in_plex" and removed.get_json()["skip"] is None
    assert times(lab, item=2) == [] and times(lab, item=1) == [(5_000, 20_000)]
    assert "intro" in lab.store.no_skip([second.vid])[second.vid]
    assert take_back(client, removed).get_json()["state"] == "in_plex"
    assert times(lab, item=2) == [(5_000, 20_000)]
    assert lab.store.no_skip([second.vid]) == {}
    assert lab.rows()["taggings"] == rows["taggings"] and lab.rows()["media_parts"] == rows["media_parts"]


def _key(lab, ep):
    return lab.store.episode_keys([ep.vid])[ep.vid], "intro"


def test_none_on_an_episode_with_no_analysis_and_nothing_in_plex_is_recorded(client, lab, held):
    ep = lab.episode(1)

    answer = post(client, ep, "credits", none=True)

    assert answer.status_code == 200 and answer.get_json()["state"] == "in_plex"
    assert answer.get_json()["revision"] == 1
    assert "credits" in lab.store.no_skip([ep.vid])[ep.vid]


def test_every_copy_of_the_episode_takes_the_answer_and_its_undo(client, lab, held):
    first = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, HIGH))
    second = lab.copy_of(first)

    answer = intro(client, first, 6_000, 21_000)

    assert answer.get_json()["state"] == "in_plex"
    assert [(r.start_ms, r.end_ms) for r in owner_spans(lab, second)] == [(6_000, 21_000)]
    assert times(lab) == [(6_000, 21_000)]
    take_back(client, answer)
    assert owner_spans(lab, first) == [] and owner_spans(lab, second) == [] and times(lab) == []


def test_an_answer_that_changed_since_it_was_read_is_refused(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep, expected_revision=0)

    refused = intro(client, ep, 6_000, 22_000, expected_revision=0)

    assert (refused.status_code, refused.get_json()["error"]) == (409, "changed")
    assert times(lab) == [(5_000, 20_000)]


def test_a_change_is_made_on_top_of_the_answer_it_names_or_not_at_all(client, lab, held):
    ep = lab.episode(1)

    def shown(kind):
        return onestep.seen(lab.service, ep.vid, kind)

    empty = shown("intro")
    first = intro(client, ep, seen=empty).get_json()
    assert first["seen"] == shown("intro") != empty

    assert intro(client, ep, 5_000, 20_500, seen=empty).status_code == 409  # half a second is another answer too
    assert post(client, ep, none=True, seen=empty).status_code == 409
    assert times(lab) == [(5_000, 20_000)]

    # the credits are an answer of their own
    assert post(client, ep, "credits", start_ms=70_000, end_ms=DURATION, seen=shown("credits")).status_code == 200
    again = intro(client, ep, 5_000, 20_500, seen=first["seen"])
    assert again.status_code == 200 and times(lab) == [(5_000, 20_500)]
    back = take_back(client, again).get_json()
    assert back["seen"] == first["seen"] == shown("intro")


def test_of_changes_at_the_same_moment_one_counts_and_the_others_are_told(client, lab, held):
    first = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, HIGH))
    copies = [first.vid, lab.copy_of(first).vid]
    shown = {v: onestep.seen(lab.service, v, "intro") for v in copies}

    def answer(n):
        version_id = copies[n % 2]
        try:
            if n % 3 == 0:
                onestep.remove_skip(lab.service, version_id, "intro", on_top_of=shown[version_id])
            else:
                onestep.set_skip(lab.service, version_id, "intro", 1_000 * n, 30_000, on_top_of=shown[version_id])
        except onestep.Refused as refused:
            return refused.code
        return n

    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(answer, range(8)))

    (kept,) = [a for a in answers if a != "changed"]
    spans = [] if kept % 3 == 0 else [(1_000 * kept, 30_000)]
    for version_id in copies:
        stored = lab.store.get_result(version_id)
        assert [(r.start_ms, r.end_ms) for r in stored.ranges if r.review_status == "approved"] == spans
        assert ("intro" in lab.store.no_skip([version_id]).get(version_id, {})) == (not spans)


def test_a_send_that_fails_leaves_the_answer_given_meanwhile_alone(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    intro(client, ep)
    send = onestep._send_one

    def refused(*_args, **_kwargs):
        monkeypatch.setattr(onestep, "_send_one", send)
        onestep.set_skip(lab.service, ep.vid, "intro", 7_000, 23_000)  # on another page, while this one is sent
        return "failed", "Plex no longer has this file."

    monkeypatch.setattr(onestep, "_send_one", refused)
    older = intro(client, ep, 6_000, 22_000)

    assert (older.status_code, older.get_json()["error"]) == (409, "changed")
    assert [(r.start_ms, r.end_ms) for r in owner_spans(lab, ep)] == [(7_000, 23_000)]
    assert next_pass(lab, held) == 1
    assert times(lab) == [(7_000, 23_000)]


def test_a_send_refused_only_because_the_other_skip_was_set_meanwhile_is_made_again(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    prepare = lab.publisher.prepare

    def overtaken(*args, **kwargs):
        change = prepare(*args, **kwargs)
        monkeypatch.setattr(lab.publisher, "prepare", prepare)
        onestep.set_skip(lab.service, ep.vid, "credits", 70_000, DURATION)
        return change

    monkeypatch.setattr(lab.publisher, "prepare", overtaken)

    assert intro(client, ep).get_json()["state"] == "in_plex"
    assert times(lab) == [(5_000, 20_000)] and len(times(lab, "credits")) == 1
    assert onestep.pending(lab.service) == []


def test_an_older_no_intro_does_not_take_out_the_skip_set_after_it(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    push = onestep._push

    def late(*args):
        monkeypatch.setattr(onestep, "_push", push)
        intro_now = onestep.set_skip(lab.service, ep.vid, "intro", 6_000, 21_000)
        assert intro_now["state"] == "in_plex"
        return push(*args)

    monkeypatch.setattr(onestep, "_push", late)

    assert post(client, ep, none=True).status_code == 409
    assert times(lab) == [(6_000, 21_000)] and lab.store.no_skip([ep.vid]) == {}


def test_a_no_intro_overtaken_at_the_last_moment_leaves_plex_alone(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    intro(client, ep)
    send = onestep._send_one

    def overtaken(*args, **kwargs):
        monkeypatch.setattr(onestep, "_send_one", send)
        onestep.set_skip(lab.service, ep.vid, "intro", 6_000, 21_000)
        return send(*args, **kwargs)

    monkeypatch.setattr(onestep, "_send_one", overtaken)

    assert post(client, ep, none=True).status_code == 409
    assert times(lab) == [(5_000, 20_000)] and lab.store.no_skip([ep.vid]) == {}
    assert next_pass(lab, held) == 1
    assert times(lab) == [(6_000, 21_000)]


def test_every_copy_takes_an_answer_or_none_does(client, lab, held):
    long = lab.episode(1)
    short = lab.copy_of(long, duration=DURATION - 5_000)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    assert (
        post(client, long, "credits", start_ms=60_000, end_ms=DURATION - 5_000, scene_follows=True).status_code == 200
    )
    before = onestep.seen(lab.service, long.vid, "credits")

    refused = post(client, long, "credits", start_ms=70_000, end_ms=DURATION)

    assert refused.status_code == 422 and "another version" in refused.get_json()["message"]
    assert onestep.seen(lab.service, short.vid, "credits") == before
    for copy in (long, short):
        assert [(r.start_ms, r.end_ms) for r in owner_spans(lab, copy)] == [(60_000, DURATION - 5_000)]


def test_what_he_said_about_another_copy_is_shown_and_not_replaced_unseen(client, lab, held):
    from media_preview_generator.reprise import screens

    ep = lab.episode(1)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    intro(client, ep)
    later = lab.copy_of(ep)  # added to Plex after he answered
    shown = screens.episode(lab.service, later.vid)
    (skip,) = [s for s in shown["skips"] if s["kind"] == "intro"]
    assert (skip["start_ms"], skip["end_ms"], skip["state"]) == (5_000, 20_000, "waiting")

    intro(client, ep, 6_000, 21_000)

    assert intro(client, later, 7_000, 22_000, seen=shown["seen"]["intro"]).status_code == 409


def test_a_page_never_reads_a_change_half_made(client, lab, held, monkeypatch):
    from media_preview_generator.reprise import screens

    ep = lab.episode(1)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    post(client, ep, none=True)  # still to be taken out of Plex when he sets one after all
    record, reads = onestep._record, []
    with ThreadPoolExecutor(1) as another:

        def between(*args, **kwargs):
            reads.append(another.submit(screens.episode, lab.service, ep.vid))
            with pytest.raises(TimeoutError):
                reads[0].result(timeout=0.3)
            return record(*args, **kwargs)

        monkeypatch.setattr(onestep, "_record", between)
        intro(client, ep)
        page = reads[0].result()

    assert [(s["start_ms"], s["end_ms"]) for s in page["skips"] if s["kind"] == "intro"] == [(5_000, 20_000)]
    assert page["seen"]["intro"] == onestep.seen(lab.service, ep.vid, "intro")


def test_what_plex_said_while_the_episode_was_changed_is_not_shown(client, lab, held, monkeypatch):
    from media_preview_generator.reprise import screens

    ep = lab.episode(1)
    intro(client, ep)
    asked = []

    def plex(_service, _asked):
        asked.append(1)
        start = 5_000
        if len(asked) == 1:  # on another page, both while this one waits for Plex
            take_back(client, intro(client, ep, 8_000, 23_000))
            start = 8_000
        return {ep.vid: [{"kind": "intro", "start_ms": start, "end_ms": start + 15_000}]}, {}, set()

    monkeypatch.setattr(approvals, "_plex_view", plex)

    page = screens.episode(lab.service, ep.vid)

    assert [(s["start_ms"], s["end_ms"]) for s in page["skips"] if s["kind"] == "intro"] == [(5_000, 20_000)]
    assert len(asked) == 2 and page["seen"]["intro"] == onestep.seen(lab.service, ep.vid, "intro")


def test_a_removal_settled_late_does_not_say_none_over_a_newer_skip(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep)
    post(client, ep, none=True)
    removal = lab.store.no_skip([ep.vid])[ep.vid]["intro"]["change_id"]
    intro(client, ep, 6_000, 21_000)

    lab.publisher.sync_no_skip(removal)

    assert lab.store.no_skip([ep.vid]) == {}


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"media_version_id": "nobody", "kind": "intro", "start_ms": 1, "end_ms": 2}, 404),
        ({"kind": "intro", "start_ms": 9_000, "end_ms": 1_000}, 400),
        ({"kind": "intro", "start_ms": 1_000, "end_ms": DURATION + 1}, 400),
        ({"kind": "recap", "start_ms": 1_000, "end_ms": 9_000}, 400),
        ({"kind": "intro", "none": True, "start_ms": 1_000}, 400),
    ],
)
def test_a_request_that_cannot_be_carried_out_says_why(client, lab, held, body, status):
    ep = lab.episode(1)

    answer = client.post(SKIPS, json={"media_version_id": ep.vid, **body})

    assert answer.status_code == status
    assert answer.get_json()["error"] and answer.get_json()["message"].endswith(".")


def test_undo_after_an_undo_that_still_waited_puts_plex_back_to_before_both(client, lab, held):
    ep = lab.episode(1)
    first = intro(client, ep)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    take_back(client, first)
    held.clear()
    second = intro(client, ep, 6_000, 22_000)

    assert take_back(client, second).get_json()["state"] == "in_plex"
    assert times(lab) == [] and owner_spans(lab, ep) == []


def test_a_change_a_restart_cut_off_while_writing_is_sent_again(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    execute = lab.publisher._execute

    def killed(change_id, actor, **_):
        lab.publisher._intent(change_id, "prepared", "applying", actor)
        raise SystemExit

    monkeypatch.setattr(lab.publisher, "_execute", killed)
    with pytest.raises(SystemExit):
        onestep.set_skip(lab.service, ep.vid, "intro", 5_000, 20_000)
    monkeypatch.setattr(lab.publisher, "_execute", execute)
    assert times(lab) == [] and lab.publisher.unfinished_writes() == 1

    monkeypatch.setattr(autosend, "CUT_OFF_S", -1)

    assert next_pass(lab, held) == 1
    assert times(lab) == [(5_000, 20_000)] and lab.publisher.unfinished_writes() == 0


# What We Do in the Shadows S6E7: "Credits" with the first names, then "Post-Credits Scene" to the end of the file, which
# holds the scene (30 s) and then the rest of the names. The owner's skip runs from the end of the scene, 23:31.7, to the
# end of the file, 24:22.7.
SHADOWS_DURATION = 1_462_700
SHADOWS_SKIP = (1_411_700, SHADOWS_DURATION)
SHADOWS_CHAPTERS = [("Credits", 1_373_700, 1_381_700), ("Post-Credits Scene", 1_381_700, SHADOWS_DURATION)]


def test_the_owners_exact_credits_over_a_chapters_story_are_refused_only_until_they_say_so():
    refused = credits_rules.problems([SHADOWS_SKIP], SHADOWS_DURATION, SHADOWS_CHAPTERS, owner_confirmed=True)

    assert [p.code for p in refused] == [credits_rules.OVER_STORY]
    assert credits_rules.skips_story(*SHADOWS_SKIP, SHADOWS_DURATION, SHADOWS_CHAPTERS)
    assert (
        credits_rules.problems(
            [SHADOWS_SKIP], SHADOWS_DURATION, SHADOWS_CHAPTERS, owner_confirmed=True, chapter_says_story=True
        )
        == []
    )
    # Reprise's own sends keep the rule as it was
    assert credits_rules.automatic_problem("credits", *SHADOWS_SKIP, SHADOWS_DURATION, SHADOWS_CHAPTERS)


# The same shape on the fixture's 100 s files: the story chapter runs to the end and the skip starts inside it.
LAB_CHAPTERS = [("Credits", 60_000, 68_000), ("Post-Credits Scene", 68_000, DURATION)]


@pytest.fixture
def shadows(monkeypatch):
    monkeypatch.setattr(chapters, "read", lambda ffprobe, path: LAB_CHAPTERS)


def test_credits_over_a_chapters_story_are_sent_once_you_say_so_and_stay_that_wide(client, lab, held, shadows):
    ep = lab.episode(1)

    refused = post(client, ep, "credits", start_ms=80_000, end_ms=DURATION)

    assert refused.status_code == 422
    assert (refused.get_json()["error"], refused.get_json()["ask"]) == ("chapter_story", "chapter_says_story")
    assert times(lab, "credits") == [] and lab.store.get_result(ep.vid) is None

    accepted = post(client, ep, "credits", start_ms=80_000, end_ms=DURATION, chapter_says_story=True)

    assert accepted.get_json()["state"] == "in_plex", accepted.get_json()
    sent = times(lab, "credits")
    assert sent != []
    # Plex loses the marker: the same approval is sent again, past the same checks, also by Reprise itself
    with_marker_gone(lab)
    status, detail = approvals._send_one(lab.service, ep.vid)
    assert status == "sent", detail
    assert times(lab, "credits") == sent
    with pytest.raises(approvals.ReviewRefused, match="not made any wider"):
        approvals.add_correction(lab.service, ep.vid, "credits", 70_000, DURATION)
    assert not lab.store.add_correction(ep.vid, "credits", 70_000, DURATION, (80_000, DURATION), "x", "y", 1.0)


def test_undo_of_a_later_time_brings_back_the_skip_over_a_chapters_story_with_your_word(client, lab, held, shadows):
    ep = lab.episode(1)
    post(client, ep, "credits", start_ms=80_000, end_ms=DURATION, chapter_says_story=True)
    newer = post(client, ep, "credits", start_ms=90_000, end_ms=DURATION, chapter_says_story=True)

    back = take_back(client, newer)

    assert back.get_json()["state"] == "in_plex", back.get_json()
    (span,) = owner_spans(lab, ep)
    assert (span.start_ms, chapter_says_story(span)) == (80_000, True)
