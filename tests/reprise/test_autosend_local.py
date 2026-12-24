"""Sending the local vision model's High-confidence skips to Plex by itself (``LocalModelSender``), the history of what
Reprise sent by itself (``approvals.recent_automatic``) and its undo. Real store, publisher and Plex database file (the
``Lab`` of the automatic sender); only the clock, the alert post and the daily backup are stand-ins."""

import time
from types import SimpleNamespace

import pytest
from flask import Flask

from media_preview_generator.reprise import approvals, autosend, localvision, plexbackup
from media_preview_generator.reprise.autosend import LocalModelSender
from media_preview_generator.reprise.models import AUTO_ACTOR, PublicationRefused
from media_preview_generator.reprise.store import RevisionConflict
from media_preview_generator.web.routes.api_reprise import create_reprise_blueprint
from tests.reprise.test_approvals import SURE_CREDITS, SURE_INTRO, analyse, owner_spans
from tests.reprise.test_autosend import (
    CHANGED,
    COPIES,
    DURATION,
    T0,
    Flaky,
    Lab,
    _marker_times,
    _seed_marker,
    confirmed,
    detector_keep,
    sure_intro,
)

CREDITS_SPAN = {
    "range_id": None,
    "kind": "credits",
    "start_ms": 80_000,
    "end_ms": DURATION,
    "review_status": "approved",
    "acknowledge_owner_span": True,
}
FAILED_TITLE = "An automatic send didn't work"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    app = Lab(tmp_path, monkeypatch)
    app.service.job_manager = SimpleNamespace(config_dir=str(tmp_path))
    monkeypatch.setattr(plexbackup, "ensure_daily_backup", app.backups)
    app.kinds = ["credits"]
    app.local = LocalModelSender(
        app.service,
        app.concerns,
        app.state,
        config_dir=str(tmp_path),
        kinds=lambda: tuple(app.kinds),
        clock=app.clock,
        backup=app.backups,
    )
    yield app
    if not app.marker._closed:
        app.marker.close()


def local_attempts(lab, ep):
    return lab.query(
        "SELECT revision, outcome, detail, tries FROM reprise_autopilot_local_attempts WHERE version_id=? "
        "ORDER BY revision",
        ep.vid,
    )


def last_detail(lab, ep):
    return local_attempts(lab, ep)[-1]["detail"]


def credits_episode(lab, number=1, *others, confidence=localvision.HIGH):
    ep = lab.episode(number)
    analyse(lab, ep, ("credits", 80_000, DURATION, confidence), others=[o(ep) for o in others])
    return ep


def assert_untouched(lab, ep, before):
    """Nothing was sent, no skip of the owner's was made and the suggestion still waits."""
    assert lab.rows() == before
    assert lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []
    assert [r.review_status for r in lab.store.get_result(ep.vid).ranges if r.kind == "credits"] == ["proposed"]


# ── what it sends ─────────────────────────────────────────────────────────────────────────────────────────────────


def test_a_high_confidence_ending_is_sent_as_the_owners_exact_skip_by_reprise(lab):
    ep = credits_episode(lab)

    assert lab.local.sweep(T0) == 1

    assert _marker_times(lab.plex, "credits") == [(78_000, DURATION)]
    [change] = lab.publisher.list_changes(ep.vid)
    assert (change["state"], change["actor"]) == ("applied", AUTO_ACTOR)
    [span] = owner_spans(lab, ep)
    assert (span.kind, span.start_ms, span.end_ms) == ("credits", 80_000, DURATION)
    assert [a["outcome"] for a in local_attempts(lab, ep)] == ["sent", "sent"]  # the revision it saw and the one after
    assert lab.post.calls == []


def test_nothing_is_sent_while_the_switch_is_off(lab):
    ep = credits_episode(lab)
    before = lab.rows()
    lab.kinds.clear()

    assert lab.local.sweep(T0) == 0

    assert_untouched(lab, ep, before)
    assert local_attempts(lab, ep) == []
    assert lab.backups.calls == []


def test_sending_to_plex_being_off_stops_it_too(lab):
    ep = credits_episode(lab)
    before = lab.rows()
    lab.publisher.writes_enabled = False

    assert lab.local.sweep(T0) == 0

    assert_untouched(lab, ep, before)
    assert lab.local.blocked(T0).startswith("Sending to Plex is switched off")


def test_only_high_is_sent_and_a_medium_suggestion_is_left_alone(lab):
    ep = credits_episode(lab, confidence=localvision.MEDIUM)
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert_untouched(lab, ep, before)
    assert last_detail(lab, ep) == "The AI model isn't sure about any skip for it."


def test_a_high_confidence_ending_under_ten_seconds_or_before_the_middle_is_left_alone(lab):
    ep = lab.episode(1)
    analyse(lab, ep, ("credits", 10_000, 15_000, localvision.HIGH))
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert_untouched(lab, ep, before)
    assert last_detail(lab, ep) == "These credits (0:10 to 0:15) are shorter than 10 seconds, so they are left for you."
    early = lab.episode(2)
    analyse(lab, early, ("credits", 10_000, 40_000, localvision.HIGH))
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert_untouched(lab, early, before)
    assert "first half" in last_detail(lab, early)


def test_a_film_is_never_sent(lab):
    ep = lab.episode(1, kind="movie")
    analyse(lab, ep, SURE_CREDITS)
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert_untouched(lab, ep, before)
    assert last_detail(lab, ep) == "Films are never sent to Plex automatically."


def test_an_episode_the_owner_already_set_a_skip_for_is_left_alone(lab):
    ep = credits_episode(lab)
    lab.owner_review(ep, [CREDITS_SPAN])
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert [(s.start_ms, s.end_ms) for s in owner_spans(lab, ep)] == [(80_000, DURATION)]  # theirs, untouched
    assert local_attempts(lab, ep)[-1]["outcome"] == "declined"


def test_a_skip_the_owner_took_back_is_never_set_again(lab):
    ep = credits_episode(lab)
    result = lab.owner_review(ep, [CREDITS_SPAN])
    [span] = [r for r in result.ranges if r.origin == "owner"]
    lab.owner_review(ep, [{"range_id": span.id, "review_status": "rejected"}])
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []
    assert local_attempts(lab, ep)[-1]["outcome"] == "declined"


def test_a_suggestion_the_owner_turned_down_is_never_sent(lab):
    ep = credits_episode(lab)
    [suggested] = [r for r in lab.store.get_result(ep.vid).ranges if r.kind == "credits"]
    lab.owner_review(ep, [{"range_id": suggested.id, "review_status": "rejected"}])
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert local_attempts(lab, ep)[-1]["outcome"] == "declined"


def test_a_scene_to_keep_inside_the_ending_stops_it(lab):
    ep = credits_episode(lab, 1, lambda e: detector_keep(e, "credits", 90_000, 95_000))
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []
    assert "kept, locked or decided" in last_detail(lab, ep)


def test_a_locked_range_inside_the_ending_stops_it(lab):
    ep = credits_episode(lab, 1, lambda e: confirmed(e, "credits", 85_000, 90_000))
    lab.owner_review(ep, [{"range_id": "credits-85000", "locked": True}])
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []
    assert "kept, locked or decided" in last_detail(lab, ep)


def test_an_approved_skip_of_the_owner_elsewhere_in_the_episode_stops_it(lab):
    ep = lab.episode(1)
    analyse(lab, ep, SURE_CREDITS, SURE_INTRO)
    [intro] = [r for r in lab.store.get_result(ep.vid).ranges if r.kind == "intro"]
    lab.owner_review(
        ep, [{"range_id": intro.id, "review_status": "approved", "acknowledge_suggestion": True}]
    )  # a send would carry it along
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert last_detail(lab, ep) == "You already approved something in it, so sending it is up to you."


def test_one_pass_sends_at_most_three_episodes_and_the_next_pass_the_rest(lab):
    episodes = [credits_episode(lab, n) for n in range(1, 5)]

    assert lab.local.sweep(T0) == autosend.SENDS_PER_PASS == 3
    assert lab.local.sweep(T0 + 1) == 1

    assert all(_marker_times(lab.plex, "credits", item=ep.number) == [(78_000, DURATION)] for ep in episodes)


def test_an_ending_the_sure_sender_already_sent_is_not_sent_a_second_time(lab):
    ep = sure_intro(lab)
    analyse(lab, ep, SURE_CREDITS, others=[confirmed(ep, "intro", 10_000, 20_000)])
    assert lab.sweep(T0) == 1  # the sender of sure matches sends the intro first
    before = lab.rows()

    assert lab.local.sweep(T0 + 1) == 0

    assert lab.rows() == before
    assert len(lab.publisher.list_changes(ep.vid)) == 1
    assert local_attempts(lab, ep)[-1]["outcome"] == "declined"


# ── intros ────────────────────────────────────────────────────────────────────────────────────────────────────────


def test_an_intro_is_not_sent_while_its_switch_is_off(lab):
    lab.kinds[:] = ["credits"]
    ep = lab.episode(1)
    analyse(lab, ep, SURE_INTRO)
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []


def test_an_intro_is_never_sent_while_the_safety_flag_holds_intros_back(lab, monkeypatch):
    monkeypatch.setattr(autosend, "INTRO_AUTOSEND_SAFE", False)
    lab.kinds[:] = ["credits", "intro"]
    ep = lab.episode(1)
    analyse(lab, ep, SURE_INTRO)
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []


def test_an_intro_is_sent_when_its_switch_is_on(lab):
    assert autosend.INTRO_AUTOSEND_SAFE is True
    lab.kinds[:] = ["intro"]
    ep = lab.episode(1)
    analyse(lab, ep, SURE_INTRO)

    assert lab.local.sweep(T0) == 1

    assert _marker_times(lab.plex, "intro") == [(5_000, 20_000)]
    assert [(s.kind, s.start_ms, s.end_ms) for s in owner_spans(lab, ep)] == [("intro", 5_000, 20_000)]


# ── when Plex does not take it ────────────────────────────────────────────────────────────────────────────────────


def test_a_refused_write_puts_everything_back_and_tells_the_owner_once(lab, monkeypatch):
    ep = credits_episode(lab)
    before = lab.rows()
    spy = Flaky(lab.publisher.apply, *(ValueError("Plex said no") for _ in range(10)))
    monkeypatch.setattr(lab.publisher, "apply", spy)

    assert lab.local.sweep(T0) == 0

    assert spy.calls == 1
    assert lab.rows() == before
    assert [c["state"] for c in lab.publisher.list_changes(ep.vid)] == ["not_applied"]
    assert owner_spans(lab, ep) == []
    assert [r.review_status for r in lab.store.get_result(ep.vid).ranges if r.kind == "credits"] == ["proposed"]
    assert all(r.origin != "owner" for r in lab.store.get_result(ep.vid).ranges)
    assert lab.post.titles() == ["Plex refused an automatic change"]  # Plex's refusal is told once, in its own words


def test_a_cut_off_send_is_taken_back_after_a_restart_and_the_owner_is_told(lab):
    ep = credits_episode(lab)
    before = lab.rows()
    revision = lab.revision(ep)
    bindings = lab.service._bindings(ep.vid)
    pieces = lab.local._runs(ep.vid, lab.store.get_result(ep.vid), bindings, bindings[0][2])[0]["credits"]
    # What the sender had done when the process died after preparing: the skip set, a change prepared, "working".
    lab.local._record(ep.vid, revision, "working", now=T0, range_ids=["x"])
    _, new_revision = lab.local._approve(ep.vid, revision, pieces, T0)
    lab.publisher.prepare(ep.vid, new_revision, lab.service._bindings(ep.vid)[0][0], AUTO_ACTOR)
    assert [s.kind for s in owner_spans(lab, ep)] == ["credits"]

    restarted = LocalModelSender(
        lab.service,
        lab.concerns,
        lab.state,
        config_dir=str(lab.dir),
        kinds=lambda: ("credits",),
        clock=lab.clock,
        backup=lab.backups,
    )
    restarted.sweep(T0 + 10)

    assert lab.rows() == before
    assert owner_spans(lab, ep) == []
    assert [c["state"] for c in lab.publisher.list_changes(ep.vid)] == ["not_applied"]
    assert lab.post.titles() == [FAILED_TITLE]
    assert "put everything back" in lab.post.messages()[0]


def test_a_failure_after_the_skip_was_made_leaves_no_skip_behind_and_names_the_episode(lab, monkeypatch):
    ep = credits_episode(lab)
    before = lab.rows()
    monkeypatch.setattr(lab.publisher, "prepare", Flaky(lab.publisher.prepare, PublicationRefused("Plex moved on")))

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before
    assert owner_spans(lab, ep) == []
    assert [r.review_status for r in lab.store.get_result(ep.vid).ranges if r.kind == "credits"] == ["proposed"]
    assert lab.post.titles() == [FAILED_TITLE]
    assert "Community S01E01" in lab.post.messages()[0]


def test_a_pick_plex_already_has_exactly_is_done_without_a_false_alert(lab):
    ep = credits_episode(lab)
    _seed_marker(lab.plex, "credits", 80_000, DURATION, 0)  # what Plex holds now is exactly what the model picked
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    assert lab.rows() == before and lab.publisher.list_changes(ep.vid) == []
    assert owner_spans(lab, ep) == []  # the skip it made for the send is gone again
    assert [r.review_status for r in lab.store.get_result(ep.vid).ranges if r.kind == "credits"] == ["proposed"]
    assert lab.post.calls == [] and not lab.concerns.open_keys()
    assert {a["outcome"] for a in local_attempts(lab, ep)} == {"already"}  # every revision it went through
    assert lab.state.get("send_pause") is None and lab.local.blocked(T0) is None
    seen = local_attempts(lab, ep)
    assert lab.local.sweep(T0 + 7 * 3600) == 0  # done: never looked at again
    assert local_attempts(lab, ep) == seen and lab.post.calls == []


def test_an_alert_about_a_failed_send_is_closed_once_plex_turns_out_to_have_the_skip(lab, monkeypatch):
    ep = credits_episode(lab)
    monkeypatch.setattr(lab.publisher, "prepare", Flaky(lab.publisher.prepare, PublicationRefused("Plex moved on")))
    assert lab.local.sweep(T0) == 0 and lab.post.titles() == [FAILED_TITLE]
    _seed_marker(lab.plex, "credits", 80_000, DURATION, 0)  # meanwhile the skip reached Plex some other way

    assert lab.local.sweep(T0 + autosend.FAILED_RETRY_S + 1) == 0

    assert not lab.concerns.open_keys()
    assert lab.post.titles() == [FAILED_TITLE, f"Resolved: {FAILED_TITLE}"]
    assert local_attempts(lab, ep)[-1]["outcome"] == "already"  # the earlier failures stay on their old revisions


def test_an_episode_plex_holds_two_copies_of_is_sent_on_both_together_when_the_model_is_sure_of_the_same_end(lab):
    first = credits_episode(lab)
    second = lab.copy_of(first)
    analyse(lab, second, ("credits", 80_000, DURATION, localvision.HIGH))

    assert lab.local.sweep(T0) == 1

    for copy in (first, second):
        assert local_attempts(lab, copy)[-1]["outcome"] == "sent"
    assert lab.applied()["n"] == 1


def test_an_episode_plex_holds_two_copies_of_is_left_to_the_owner_without_an_alert(lab):
    first = credits_episode(lab)
    second = lab.copy_of(first)
    analyse(lab, second, ("credits", 70_000, DURATION, localvision.HIGH))
    before = lab.rows()

    assert lab.local.sweep(T0) == 0

    for copy in (first, second):
        assert_untouched(lab, copy, before)
        assert [(a["outcome"], a["detail"]) for a in local_attempts(lab, copy)] == [("declined", COPIES)]
    assert lab.post.calls == [] and lab.backups.calls == []


def test_an_old_failed_send_alert_for_a_two_copy_episode_is_closed_quietly(lab):
    first = credits_episode(lab)
    second = lab.copy_of(first)
    analyse(lab, second, ("credits", 70_000, DURATION, localvision.HIGH))
    # What the version before this one left behind: a failed attempt due again, and the alert told about it.
    lab.local._record(
        first.vid, lab.revision(first), "failed", "Some approved skips.", now=T0, wait=autosend.FAILED_RETRY_S, tries=1
    )
    lab.concerns.raise_problem(f"{autosend.LOCAL_FAILED_KEY}:{first.vid}", FAILED_TITLE, "It will try again later.")
    assert lab.post.titles() == [FAILED_TITLE]

    assert lab.local.sweep(T0 + autosend.FAILED_RETRY_S) == 0

    assert not lab.concerns.open_keys()
    assert lab.post.titles() == [FAILED_TITLE]  # closed with no follow-up: nothing was fixed or sent
    assert [(a["outcome"], a["detail"]) for a in local_attempts(lab, first)] == [("declined", COPIES)]


def test_a_refusal_that_says_the_episode_changed_leaves_no_skip_and_is_given_up_after_three_tries_without_an_alert(
    lab, monkeypatch
):
    ep = credits_episode(lab)
    before = lab.rows()
    stale = PublicationRefused("The reviewed revision changed")
    spy = Flaky(lab.publisher.prepare, *(stale for _ in range(10)))
    monkeypatch.setattr(lab.publisher, "prepare", spy)

    for number in range(autosend.FAILED_TRIES + 1):
        assert lab.local.sweep(T0 + number * autosend.FAILED_RETRY_S) == 0
        assert_untouched(lab, ep, before)
        assert lab.post.calls == [] and not lab.concerns.open_keys()

    assert spy.calls == autosend.FAILED_TRIES  # declined for good: never tried again
    last = local_attempts(lab, ep)[-1]
    assert (last["outcome"], last["detail"], last["tries"]) == ("declined", CHANGED, autosend.FAILED_TRIES)
    assert lab.local.blocked(T0 + 1) is None


def test_taking_the_skips_back_leaves_the_owners_own_alone(lab):
    ep = credits_episode(lab)
    lab.owner_review(ep, [CREDITS_SPAN])  # the owner's, made by "owner"
    revision = lab.revision(ep)

    assert lab.store.discard_owner_spans(ep.vid, revision, AUTO_ACTOR) is None
    assert [(s.kind, s.start_ms) for s in owner_spans(lab, ep)] == [("credits", 80_000)]
    with pytest.raises(RevisionConflict):
        lab.store.discard_owner_spans(ep.vid, revision - 1, "owner")


# ── what Reprise sent by itself ───────────────────────────────────────────────────────────────────────────────────


def test_the_history_lists_what_reprise_sent_newest_first_with_what_its_undo_needs(lab):
    first, second = credits_episode(lab, 1), credits_episode(lab, 2)
    lab.local.sweep(T0)
    first_change = lab.publisher.list_changes(first.vid)[0]["id"]

    found = approvals.recent_automatic(lab.service)

    assert {e["media_version_id"] for e in found} == {first.vid, second.vid}
    [entry] = [e for e in found if e["media_version_id"] == first.vid]
    assert entry == {
        "change_id": first_change,
        "media_version_id": first.vid,
        "show": "Community",
        "season": 1,
        "episode": 1,
        "label": "S01E01",
        "kinds": ["credits"],
        "sent_at": entry["sent_at"],
        "span_ids": [s.id for s in owner_spans(lab, first)],
        "origin": "local_model",
    }
    assert isinstance(entry["sent_at"], int | float) and len(entry["span_ids"]) == 1


def test_the_history_reads_what_a_send_wrote_only_once(lab, monkeypatch):
    credits_episode(lab, 1)
    lab.local.sweep(T0)
    first = approvals.recent_automatic(lab.service)
    monkeypatch.setattr(approvals, "_what_was_sent", None)

    assert approvals.recent_automatic(lab.service) == first != []


def test_the_history_is_newest_first_and_honours_since_and_limit(lab):
    one, two = credits_episode(lab, 1), credits_episode(lab, 2)
    lab.local.sweep(T0)
    with lab.store.transaction() as conn:
        conn.execute(
            "UPDATE reprise_publication_changes SET updated_at=? WHERE media_version_id=?", (T0 - 10_000, one.vid)
        )
        conn.execute("UPDATE reprise_publication_changes SET updated_at=? WHERE media_version_id=?", (T0, two.vid))

    assert [e["media_version_id"] for e in approvals.recent_automatic(lab.service)] == [two.vid, one.vid]
    assert [e["media_version_id"] for e in approvals.recent_automatic(lab.service, since=T0 - 1)] == [two.vid]
    assert [e["media_version_id"] for e in approvals.recent_automatic(lab.service, limit=1)] == [two.vid]


def test_the_history_holds_only_what_reprise_sent_and_a_sure_match_has_no_skips_to_withdraw(lab):
    mine = credits_episode(lab, 1)
    lab.local.sweep(T0)
    theirs = lab.episode(2)
    analyse(lab, theirs, SURE_CREDITS)
    lab.owner_review(theirs, [CREDITS_SPAN])
    lab.publisher.prepare(theirs.vid, lab.revision(theirs), theirs.identity, "owner")
    sure = sure_intro(lab, 3)
    lab.sweep(T0 + 1)  # the sender of sure matches

    found = {e["media_version_id"]: e for e in approvals.recent_automatic(lab.service)}

    assert set(found) == {mine.vid, sure.vid}
    assert (found[sure.vid]["origin"], found[sure.vid]["span_ids"], found[sure.vid]["kinds"]) == ("sure", [], ["intro"])
    assert found[mine.vid]["origin"] == "local_model"


def test_an_undone_change_leaves_the_history_and_undo_puts_everything_back(lab):
    ep = credits_episode(lab)
    before = lab.rows()
    lab.local.sweep(T0)
    [entry] = approvals.recent_automatic(lab.service)

    back = approvals.undo(lab.service, [{k: entry[k] for k in ("media_version_id", "change_id", "span_ids", "label")}])

    assert back["failed"] == [] and [r["label"] for r in back["restored"]] == ["S01E01"]
    assert lab.rows() == before
    assert owner_spans(lab, ep) == []
    assert approvals.recent_automatic(lab.service) == []
    lab.local.sweep(T0 + 3600)  # what was undone is never sent again
    assert lab.rows() == before and approvals.recent_automatic(lab.service) == []


def test_the_history_is_empty_without_a_publisher(lab):
    lab.service.publisher = None
    assert approvals.recent_automatic(lab.service) == []


@pytest.fixture
def client(lab, monkeypatch):
    monkeypatch.setattr("media_preview_generator.web.auth.is_auth_external", lambda: True)
    app = Flask(__name__)
    app.secret_key = "throwaway"
    app.register_blueprint(create_reprise_blueprint(lab.service))
    return app.test_client()


def test_the_history_route_returns_the_entries_the_undo_route_takes_back(client, lab):
    ep = credits_episode(lab)
    lab.local.sweep(T0)

    answer = client.get("/api/reprise/approvals/automatic")

    [entry] = answer.get_json()["sent"]
    assert answer.status_code == 200 and entry["media_version_id"] == ep.vid and entry["origin"] == "local_model"
    undone = client.post(
        "/api/reprise/approvals/undo",
        json={"changes": [{k: entry[k] for k in ("media_version_id", "change_id", "span_ids", "label")}]},
    )
    assert undone.status_code == 200 and len(undone.get_json()["restored"]) == 1
    assert client.get("/api/reprise/approvals/automatic").get_json() == {"sent": [], "removed": []}


def test_the_history_route_only_looks_back_as_far_as_asked(client, lab):
    credits_episode(lab)
    lab.local.sweep(T0)
    with lab.store.transaction() as conn:  # sent three days ago
        conn.execute("UPDATE reprise_publication_changes SET updated_at=?", (time.time() - 3 * 86400,))

    assert len(client.get("/api/reprise/approvals/automatic?days=7").get_json()["sent"]) == 1
    assert client.get("/api/reprise/approvals/automatic?days=2").get_json() == {"sent": [], "removed": []}


@pytest.mark.parametrize("days", ["0", "31", "x", "1.5"])
def test_a_bad_number_of_days_is_a_400(client, lab, days):
    assert client.get(f"/api/reprise/approvals/automatic?days={days}").status_code == 400


# ── the in-app list: read, cleared, expiring ───────────────────────────────────────────────────────────────────


def test_notices_can_be_marked_read_or_cleared_and_read_ones_expire_after_a_week(lab):
    one, two = credits_episode(lab, 1), credits_episode(lab, 2)
    lab.local.sweep(T0)
    now = T0 + 60
    ids = {e["media_version_id"]: e["change_id"] for e in approvals.recent_automatic(lab.service)}
    reads = lambda at: {e["media_version_id"]: e["read"] for e in approvals.automatic_notices(lab.service, now=at)}  # noqa: E731

    assert reads(now) == {one.vid: False, two.vid: False}
    assert approvals.mark_automatic(lab.service, "read", [ids[one.vid], "not-a-change"], now=now) == 1
    assert approvals.mark_automatic(lab.service, "read", [ids[one.vid]], now=now) == 0  # already read
    assert reads(now) == {one.vid: True, two.vid: False}
    assert reads(now + 7 * 86400 + 1) == {two.vid: False}  # a read one goes a week after it was read

    assert approvals.mark_automatic(lab.service, "dismissed", now=now) == 2  # clear all
    assert reads(now) == {}
    assert approvals.mark_automatic(lab.service, "read", [ids[two.vid]], now=now) == 0  # read never un-clears
    assert reads(now) == {}
    assert len(approvals.recent_automatic(lab.service)) == 2  # the history itself is untouched


def test_mark_all_as_read_marks_only_what_is_unread_and_clearing_one_leaves_the_rest(lab):
    one, two = credits_episode(lab, 1), credits_episode(lab, 2)
    lab.local.sweep(T0)
    now = T0 + 60
    ids = {e["media_version_id"]: e["change_id"] for e in approvals.recent_automatic(lab.service)}

    assert approvals.mark_automatic(lab.service, "read", None, now=now) == 2
    assert approvals.mark_automatic(lab.service, "read", None, now=now) == 0
    assert approvals.mark_automatic(lab.service, "dismissed", [ids[one.vid]], now=now) == 1
    assert [e["media_version_id"] for e in approvals.automatic_notices(lab.service, now=now)] == [two.vid]


def test_a_mark_is_forgotten_with_its_change_after_thirty_days(lab):
    credits_episode(lab, 1)
    lab.local.sweep(T0)
    approvals.mark_automatic(lab.service, "dismissed", None, now=T0 + 60)
    approvals.automatic_notices(lab.service, now=T0 + 60 + 31 * 86400)
    with lab.store.transaction() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reprise_auto_notice").fetchone()[0] == 0


def test_the_notices_route_marks_read_clears_and_leaves_plex_alone(client, lab):
    credits_episode(lab, 1)
    credits_episode(lab, 2)
    lab.local.sweep(T0)
    with lab.store.transaction() as conn:
        conn.execute("UPDATE reprise_publication_changes SET updated_at=?", (time.time() - 60,))
    before = lab.rows()
    notices = "/api/reprise/approvals/automatic/notices"
    listing = lambda: client.get("/api/reprise/approvals/automatic").get_json()["sent"]  # noqa: E731

    assert [e["read"] for e in listing()] == [False, False]
    assert client.post(notices, json={"action": "read", "all": True}).get_json() == {"marked": 2}
    assert [e["read"] for e in listing()] == [True, True]
    first = listing()[0]["change_id"]
    assert client.post(notices, json={"action": "dismiss", "change_ids": [first]}).get_json() == {"marked": 1}
    assert [e["change_id"] for e in listing()] != [first] and len(listing()) == 1
    assert client.post(notices, json={"action": "dismiss", "all": True}).get_json() == {"marked": 1}
    assert listing() == []
    assert lab.rows() == before


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"action": "read"},
        {"action": "wipe", "all": True},
        {"action": "read", "all": False},
        {"action": "read", "all": True, "change_ids": ["a"]},
        {"action": "read", "change_ids": []},
        {"action": "read", "change_ids": [1]},
        {"action": "read", "change_ids": ["a"] * 501},
        {"action": "read", "all": True, "extra": 1},
    ],
)
def test_the_notices_route_refuses_a_bad_body(client, lab, body):
    assert client.post("/api/reprise/approvals/automatic/notices", json=body).status_code == 400
