"""The "To approve" queue: what waits for the owner, the one-click approve-and-send of the sure ones, deciding one at a
time, and an undo for each of them. Real store, publisher and Plex database file (the ``Lab`` of the automatic sender)."""

from dataclasses import replace
from types import SimpleNamespace

import pytest
from flask import Flask

from media_preview_generator.markers.models import Marker, MarkerType
from media_preview_generator.markers.publishers import plex_db
from media_preview_generator.markers.publishers.base import Capability, CapabilityReport
from media_preview_generator.reprise import approvals, localvision, plexbackup, reviewrules, truthcases
from media_preview_generator.reprise.analysis import with_local_model
from media_preview_generator.reprise.autosend import QueuedSender
from media_preview_generator.reprise.models import AUTO_ACTOR, AnalysisDraft, ReviewRefused
from media_preview_generator.reprise.publishing import ReprisePublisher
from media_preview_generator.reprise.store import RevisionConflict
from media_preview_generator.web.routes.api_reprise import create_reprise_blueprint
from tests.reprise.test_autosend import (
    DURATION,
    T0,
    Flaky,
    Lab,
    _marker_rows,
    _marker_times,
    _payload,
    _plex,
    _seed_marker,
    confirmed,
    detector_keep,
    suggestion,
)

# What Plex answers for an episode a test did not set: skips that break what Reprise would never send (an intro ending
# in the second half, credits of 5 seconds in the first), so a suggestion is a question unless the test says otherwise.
ODD_PLEX = [
    {"kind": "intro", "start_ms": 5_000, "end_ms": 60_000},
    {"kind": "credits", "start_ms": 10_000, "end_ms": 15_000},
]
SURE_CREDITS = ("credits", 80_000, DURATION, localvision.HIGH)
SURE_INTRO = ("intro", 5_000, 20_000, localvision.HIGH)


@pytest.fixture
def lab(tmp_path, monkeypatch):
    app = Lab(tmp_path, monkeypatch)
    app.service.job_manager = SimpleNamespace(config_dir=str(tmp_path))
    monkeypatch.setattr(plexbackup, "ensure_daily_backup", app.backups)
    monkeypatch.setattr(
        approvals,
        "read_plex_markers",
        lambda server, keys: ({k: app.plex_markers.get(k, ODD_PLEX) for k in keys}, None),
    )
    monkeypatch.setattr(approvals, "_hidden_kinds", lambda server, library: set())
    app.plex_markers = {}
    yield app
    if not app.marker._closed:
        app.marker.close()


@pytest.fixture(autouse=True)
def every_suggestion_is_a_card(request, monkeypatch):
    """The tests here are about what a card does (decide, undo, send, count, cache), so every sure suggestion and every one
    where Plex has a skip is a card. Which suggestions are kept quiet is ``reviewrules`` and is tested in
    ``test_review_rules``; a test of that names itself in ``REAL_RULES``."""
    if request.node.originalname in REAL_RULES:
        return
    monkeypatch.setattr(
        approvals.reviewrules,
        "screen",
        lambda p: reviewrules.Verdict(p.sure or p.marker is not None, reviewrules.DIFFERENT),
    )


REAL_RULES = {
    "test_a_suggestion_plex_already_has_is_nothing_to_look_at_and_neither_is_one_it_has_a_different_skip_for",
    "test_a_scene_only_the_analysis_could_not_confirm_is_not_a_reason_to_question_plex",
    "test_an_unsure_suggestion_far_from_what_was_sent_is_still_not_a_question_while_plex_serves_what_was_sent",
}


def verdict(kind, start, end, confidence):
    return localvision.Verdict(
        kind,
        start,
        end,
        ((start, "credits", True),),
        "qwen3-vl-4b",
        confidence,
        ("Two other episodes show the same pictures.",),
        "pictures",
    )


def analyse(lab, ep, *local, others=(), alone=False):
    """Store an analysis of ``ep`` holding the local model's ``(kind, start, end, confidence)`` suggestions and the
    other ``(evidence, range)`` parts. A Medium or Low guess is stored together with an online database's suggestion of
    the same span (a guess nothing else backs is not shown to the owner at all) unless it is ``alone``."""
    if not alone:
        others = [
            *others,
            *(
                suggestion(ep, kind, start, end, origin="online")
                for kind, start, end, confidence in local
                if confidence != localvision.HIGH
            ),
        ]
    draft = AnalysisDraft(tuple(e for found, _ in others for e in found), tuple(r for _, r in others), "complete", ())
    verdicts = {kind: verdict(kind, start, end, confidence) for kind, start, end, confidence in local}
    draft = with_local_model(draft, lab.store.get_media(ep.vid), verdicts)
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.finish_analysis(run, list(draft.evidence), list(draft.ranges), ep.vid, list(draft.reasons))
    return ep


def ranges_of(lab, ep, kind):
    return [r for r in lab.store.get_result(ep.vid).ranges if r.kind == kind]


def owner_spans(lab, ep):
    return [r for r in lab.store.get_result(ep.vid).ranges if r.origin == "owner" and r.review_status == "approved"]


def counts(queue, show="Community", season=1):
    [found] = [
        s for entry in queue["shows"] if entry["show"] == show for s in entry["seasons"] if s["season"] == season
    ]
    return {key: found[key] for key in ("sure", "needs", "ready")}


# ── what is waiting ───────────────────────────────────────────────────────────────────────────────────────────────


def test_only_high_confidence_local_suggestions_are_sure_and_plexs_own_marker_is_not_waiting_at_all(lab):
    analyse(lab, lab.episode(1), SURE_INTRO, ("credits", 80_000, DURATION, localvision.MEDIUM))
    analyse(lab, lab.episode(2), ("intro", 6_000, 21_000, localvision.MEDIUM))
    third = lab.episode(3)
    analyse(lab, third, others=[suggestion(third, "intro", 10_000, 20_000, origin="plex")])
    analyse(lab, lab.episode(4), ("credits", 80_000, DURATION, localvision.LOW))
    analyse(lab, lab.episode(5, season=2), SURE_CREDITS)

    queue = approvals.queue(lab.service)

    assert counts(queue) == {"sure": 1, "needs": 3, "ready": 0}
    assert counts(queue, season=2) == {"sure": 1, "needs": 0, "ready": 0}
    assert queue["totals"] == {"sure": 2, "needs": 3, "ready": 0, "items": 5, "seasons": 2}
    assert [(s["label"], s["needs"]) for s in queue["shows"][0]["seasons"]] == [("Season 1", 3), ("Season 2", 0)]
    assert queue["sending"] == {"available": True, "enabled": True, "message": None}


def test_a_season_with_most_to_decide_comes_first_and_one_with_nothing_left_is_not_listed(lab):
    analyse(lab, lab.episode(1, season=1), SURE_CREDITS)
    analyse(lab, lab.episode(2, season=2), ("intro", 6_000, 21_000, localvision.MEDIUM))
    analyse(lab, lab.episode(3, season=3), SURE_INTRO)
    lab.episode(4, season=4)  # nothing found there

    seasons = [s["label"] for s in approvals.queue(lab.service)["shows"][0]["seasons"]]

    assert seasons == ["Season 2", "Season 1", "Season 3"]  # the decision first, then the sure ones in library order


def test_a_guess_of_the_local_model_that_nothing_backs_is_not_shown_but_an_online_one_beside_it_is(lab):
    ep = lab.episode(1)
    analyse(
        lab,
        ep,
        ("credits", 80_000, DURATION, localvision.MEDIUM),
        others=[suggestion(ep, "credits", 70_000, DURATION, origin="online")],
        alone=True,
    )

    [item] = approvals.season_plan(lab.service, "Community", 1)["needs"]

    assert (item["kind"], item["start_ms"], item["source"]) == ("credits", 70_000, "IntroDB")
    assert len(item["range_ids"]) == 1  # the model's guess is not part of the question


@pytest.mark.parametrize("confidence", [localvision.MEDIUM, localvision.LOW])
def test_a_medium_or_low_guess_of_the_local_model_alone_is_not_a_question_for_the_owner(lab, confidence):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, confidence), alone=True)

    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE
    assert approvals.season_plan(lab.service, "Community", 1)["needs"] == []
    assert any(r.kind == "intro" and r.review_status == "proposed" for r in lab.store.get_result(ep.vid).ranges)


def test_a_high_guess_of_the_local_model_alone_is_still_listed_as_sure(lab):
    analyse(lab, lab.episode(1), SURE_INTRO, alone=True)

    assert counts(approvals.queue(lab.service)) == {"sure": 1, "needs": 0, "ready": 0}


def test_an_episode_the_owner_approved_is_waiting_to_be_sent_until_it_is_sent(lab):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM))
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=6_000, end_ms=21_000)

    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 0, "ready": 1}

    approvals.send(lab.service, "Community", 1, "approved")

    assert approvals.queue(lab.service)["totals"] == {"sure": 0, "needs": 0, "ready": 0, "items": 0, "seasons": 0}


def published_then_reanalysed(lab, number=1):
    """An episode whose credits skip the owner approved and Reprise sent, after which the analysis ran again: the result
    moved on to a new revision, so nothing in the journal matches it any more, yet Plex serves exactly what was sent
    (``lab.plex_markers`` is Plex's answer to the queue, the real Plex file is what a send reads)."""
    ep = analyse(lab, lab.episode(number), SURE_CREDITS)
    approvals.send(lab.service, "Community", 1, "sure")
    lab.plex_markers[str(number)] = [{"kind": "credits", "start_ms": 80_000, "end_ms": DURATION}]
    analyse(lab, ep, ("credits", 82_000, DURATION, localvision.HIGH))  # a different answer: a new revision
    return ep


EMPTY_QUEUE = {"sure": 0, "needs": 0, "ready": 0, "items": 0, "seasons": 0}


def test_a_skip_plex_already_serves_is_not_waiting_to_be_sent_even_after_the_analysis_ran_again(lab):
    ep = published_then_reanalysed(lab)
    assert [r.review_status for r in owner_spans(lab, ep)] == ["approved"]  # still the owner's skip, never undone

    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE


def test_an_approved_skip_that_differs_from_plex_even_slightly_still_waits_to_be_sent(lab):
    published_then_reanalysed(lab)
    lab.plex_markers["1"] = [{"kind": "credits", "start_ms": 80_400, "end_ms": DURATION}]  # a few tenths of a second

    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 0, "ready": 1}


def test_when_plex_cannot_be_read_nothing_is_taken_out_of_the_queue(lab, monkeypatch):
    published_then_reanalysed(lab)
    analyse(lab, lab.episode(2), ("intro", 5_000, 20_000, localvision.MEDIUM))
    monkeypatch.setattr(approvals, "read_plex_markers", lambda server, keys: ({}, "Plex did not answer"))

    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 1}


def test_an_asked_for_skip_is_ready_only_for_what_plex_does_not_have(lab):
    ep = published_then_reanalysed(lab)
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=6_000, end_ms=21_000)

    [item] = approvals.season_plan(lab.service, "Community", 1)["ready"]

    assert [(s["kind"], s["change"]) for s in item["skips"]] == [("intro", "new")]  # the credits skip is in Plex


def test_a_suggestion_plex_already_has_is_nothing_to_look_at_and_neither_is_one_it_has_a_different_skip_for(lab):
    for number in (1, 2, 3, 4):
        analyse(lab, lab.episode(number), ("intro", 5_000, 20_000, localvision.MEDIUM))
    lab.plex_markers = {
        "1": [{"kind": "intro", "start_ms": 5_042, "end_ms": 19_960}],  # Plex found the same one
        "2": [{"kind": "intro", "start_ms": 9_000, "end_ms": 24_000}],  # Plex has its own, 4 s later: nothing strong
        "3": [],  # Plex has none: the episode has none until a suggestion is sure
    }  # episode 4 is a Plex skip that ends in the second half: strong evidence against it

    plan = approvals.season_plan(lab.service, "Community", 1)

    assert plan["needs"] == []  # one source and a skip of Plex's on the same stretch: Plex's own skip stays
    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE
    assert approvals._scan(lab.service, plex=False)  # kept: nothing was taken out of the analysis
    assert all("_support" not in i for g in approvals._scan(lab.service).values() for i in g["needs"])


def test_where_plex_has_no_skip_an_unsure_suggestion_waits_unseen_until_it_is_sure(lab):
    ep = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, localvision.MEDIUM))
    other = analyse(lab, lab.episode(2), ("intro", 5_000, 20_000, localvision.MEDIUM))
    lab.plex_markers = {"1": [], "2": []}

    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE
    assert any(r.kind == "intro" and r.review_status == "proposed" for r in lab.store.get_result(ep.vid).ranges)

    lab.plex_markers = {"1": [], "2": [{"kind": "intro", "start_ms": 5_000, "end_ms": 60_000}]}  # Plex has one now
    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 0}

    analyse(lab, other, SURE_INTRO)  # a sure match is still listed whatever Plex has
    lab.plex_markers = {"1": [], "2": []}
    assert counts(approvals.queue(lab.service)) == {"sure": 1, "needs": 0, "ready": 0}


def test_an_unreadable_plex_never_hides_a_suggestion(lab, monkeypatch):
    analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, localvision.MEDIUM))
    monkeypatch.setattr(approvals, "read_plex_markers", lambda server, keys: ({}, "Plex did not answer"))

    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 0}


def test_plexs_own_skip_is_questioned_when_it_breaks_what_reprise_would_never_send(lab):
    for number in (1, 2, 3):
        analyse(
            lab,
            lab.episode(number),
            ("intro", 5_000, 20_000, localvision.MEDIUM),
            ("credits", 70_000, 95_000, "medium"),
        )
    lab.plex_markers = {
        "1": [{"kind": "intro", "start_ms": 5_000, "end_ms": 60_000}],  # an intro that ends in the second half
        "2": [{"kind": "credits", "start_ms": 30_000, "end_ms": 99_000}],  # credits that begin in the first half
        "3": [{"kind": "credits", "start_ms": 90_000, "end_ms": 95_000}],  # credits of 5 seconds
    }

    plan = approvals.season_plan(lab.service, "Community", 1)

    assert {(i["episode"], i["kind"]) for i in plan["needs"] if i["change"] == "moved"} == {
        (1, "intro"),
        (2, "credits"),
        (3, "credits"),
    }


def test_a_scene_only_the_analysis_could_not_confirm_is_not_a_reason_to_question_plex(lab):
    ep = lab.episode(1)
    analyse(lab, ep, ("intro", 5_000, 20_000, localvision.MEDIUM), others=[detector_keep(ep, "intro", 12_000, 19_000)])
    lab.plex_markers = {"1": [{"kind": "intro", "start_ms": 9_000, "end_ms": 24_000}]}

    assert approvals.season_plan(lab.service, "Community", 1)["needs"] == []


def test_a_suggestion_within_two_seconds_of_what_plex_serves_is_no_decision(lab):
    for number in (1, 2):
        analyse(lab, lab.episode(number), ("intro", 5_000, 20_000, localvision.MEDIUM))
    lab.plex_markers = {
        "1": [{"kind": "intro", "start_ms": 6_800, "end_ms": 21_900}],  # 1.8 s and 1.9 s off: nobody would notice
    }

    plan = approvals.season_plan(lab.service, "Community", 1)

    assert [i["episode"] for i in plan["needs"]] == [2]  # episode 2 has no skip in Plex at all
    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 0}


def sent_then_a_new_guess(lab, start, end):
    """Episode 1's intro was sure and Reprise sent it (Plex serves it, 10 s to 20 s); a later analysis only suggests
    ``start`` to ``end``, and nobody is sure of that."""
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "intro", 10_000, 20_000))
    assert lab.sweep(T0) == 1
    lab.plex_markers["1"] = [{"kind": "intro", "start_ms": 10_000, "end_ms": 20_000}]
    analyse(lab, ep, ("intro", start, end, localvision.MEDIUM))
    return ep


def test_an_unsure_suggestion_that_only_restates_a_skip_already_sent_is_not_a_decision(lab):
    sent_then_a_new_guess(lab, 13_000, 23_000)  # 3 s from what was sent and is served
    assert [i["kind"] for g in approvals._scan(lab.service, plex=False).values() for i in g["needs"]] == ["intro"]
    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE


def test_an_unsure_suggestion_far_from_what_was_sent_is_still_not_a_question_while_plex_serves_what_was_sent(lab):
    sent_then_a_new_guess(lab, 30_000, 45_000)

    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE


def test_a_suggestion_is_not_dropped_for_a_sent_skip_plex_no_longer_serves(lab):
    sent_then_a_new_guess(lab, 13_000, 23_000)
    lab.plex_markers["1"] = [
        {"kind": "intro", "start_ms": 5_000, "end_ms": 60_000}
    ]  # someone replaced it in Plex since

    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 0}


def test_the_two_copies_of_an_episode_are_one_item_to_decide(lab):
    first = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, localvision.MEDIUM))
    second = lab.copy_of(first)
    analyse(lab, second, ("intro", 5_000, 20_000, localvision.MEDIUM))
    analyse(lab, lab.episode(2), ("intro", 5_000, 20_000, localvision.MEDIUM))

    totals = approvals.queue(lab.service)["totals"]

    assert (totals["needs"], totals["items"]) == (2, 2)  # one card for the episode, whichever copy it is on


def test_deciding_the_one_card_of_an_episode_decides_every_copy_and_its_undo_takes_them_all_back(lab):
    first = lab.episode(1)
    second = lab.copy_of(first)
    analyse(lab, first, SURE_INTRO)
    analyse(lab, second, SURE_INTRO)
    [card] = approvals.season_plan(lab.service, "Community", 1)["sure"]

    done = approvals.decide(
        lab.service, card["media_version_id"], card["revision"], "intro", "skip", start_ms=5_000, end_ms=20_000
    )

    assert len(owner_spans(lab, first)) == 1 and len(owner_spans(lab, second)) == 1
    approvals.decide(lab.service, card["media_version_id"], done["revision"], **done["undo"])
    assert owner_spans(lab, first) == [] and owner_spans(lab, second) == []


def test_the_most_watched_show_comes_first_whatever_else_waits(lab):
    first, second, third = (
        analyse(lab, lab.episode(number), ("intro", 5_000, 20_000, localvision.MEDIUM)) for number in (1, 2, 3)
    )
    with lab.store.transaction() as conn:  # episodes 2 and 3 belong to other shows
        for ep, title in ((second, "Other"), (third, "Third")):
            conn.execute(
                "UPDATE reprise_bindings SET metadata=json_set(metadata,'$.show_title',?,'$.show_key',?) "
                "WHERE version_id=?",
                (title, title.lower(), ep.vid),
            )
    watched = {("local", "1", "third"): (9, 100), ("local", "1", "other"): (2, 500)}
    lab.service.autopilot = SimpleNamespace(state=SimpleNamespace(plays=lambda: watched))

    assert [s["show"] for s in approvals.queue(lab.service)["shows"]] == ["Third", "Other", "Community"]


def test_a_season_whose_skips_plex_all_has_is_not_listed_at_all(lab):
    for number in (1, 2):
        ep = lab.episode(number)
        analyse(lab, ep, ("intro", 5_000, 20_000, localvision.MEDIUM), SURE_CREDITS)
        lab.plex_markers[str(number)] = [
            {"kind": "intro", "start_ms": 5_000, "end_ms": 20_000},
            {"kind": "credits", "start_ms": 80_000, "end_ms": DURATION},
        ]

    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE


def test_pieces_that_touch_are_one_skip_and_pieces_with_a_gap_or_of_another_kind_are_not():
    piece = lambda kind, start, end: SimpleNamespace(kind=kind, start_ms=start, end_ms=end)  # noqa: E731

    skips = approvals._joined(
        [piece("intro", 0, 5), piece("intro", 5, 9), piece("credits", 9, 12), piece("intro", 10, 14), piece("x", 1, 2)]
    )

    assert [(s["kind"], s["start_ms"], s["end_ms"]) for s in skips] == [
        ("intro", 0, 9),
        ("credits", 9, 12),
        ("intro", 10, 14),
    ]


# ── one decision at a time ────────────────────────────────────────────────────────────────────────────────────────


def test_skip_sets_the_owners_own_exact_skip_and_its_undo_puts_the_suggestion_back(lab):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM))

    done = approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=7_500, end_ms=22_000)

    [span] = owner_spans(lab, ep)
    assert (span.kind, span.start_ms, span.end_ms, span.locked) == ("intro", 7_500, 22_000, True)
    assert done["revision"] == lab.revision(ep) and done["span_id"] == span.id
    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 0, "ready": 1}

    approvals.decide(lab.service, ep.vid, done["revision"], **done["undo"])

    assert owner_spans(lab, ep) == []
    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 0}


@pytest.mark.parametrize("analysed", [True, False])
def test_undoing_a_new_time_gives_back_the_skip_it_replaced_on_every_copy(lab, analysed):
    first = lab.episode(1)
    second = lab.copy_of(first)
    if analysed:
        analyse(lab, first, SURE_INTRO)
        analyse(lab, second, SURE_INTRO)
    times = lambda: [[(r.start_ms, r.end_ms) for r in owner_spans(lab, ep)] for ep in (first, second)]  # noqa: E731
    revision = lab.revision(first) if analysed else 0
    set_first = approvals.decide(lab.service, first.vid, revision, "intro", "skip", start_ms=5_000, end_ms=20_000)

    moved = approvals.decide(
        lab.service, first.vid, set_first["revision"], "intro", "skip", start_ms=7_000, end_ms=22_000
    )
    assert times() == [[(7_000, 22_000)]] * 2

    back = approvals.decide(lab.service, first.vid, moved["revision"], **moved["undo"])

    assert times() == [[(5_000, 20_000)]] * 2
    approvals.decide(lab.service, first.vid, back["revision"], "intro", "skip", start_ms=5_000, end_ms=20_000)
    assert times() == [[(5_000, 20_000)]] * 2


def test_an_older_credits_approval_just_short_of_the_end_does_not_block_another_answer(lab):
    # Community S3E7: credits approved to 4.6 s before the end of the file, before such an end ran to the end of it
    ep = lab.episode(1)
    done = approvals.decide(lab.service, ep.vid, 0, "credits", "skip", start_ms=80_000, end_ms=DURATION)
    with lab.store.transaction() as conn:
        for table in ("reprise_ranges", "reprise_manual_overrides"):
            conn.execute(f"UPDATE {table} SET data=json_set(data,'$.end_ms',?)", (DURATION - 4_600,))

    done = approvals.decide(lab.service, ep.vid, done["revision"], "intro", "skip", start_ms=5_000, end_ms=20_000)

    spans = {r.kind: (r.start_ms, r.end_ms) for r in owner_spans(lab, ep)}
    assert spans == {"credits": (80_000, DURATION - 4_600), "intro": (5_000, 20_000)}
    approvals.decide(lab.service, ep.vid, done["revision"], "credits", "skip", start_ms=80_000, end_ms=DURATION - 4_000)
    assert ("credits", 80_000, DURATION) in [(r.kind, r.start_ms, r.end_ms) for r in owner_spans(lab, ep)]


def test_a_skip_reprise_set_by_itself_is_no_answer_of_the_owners(lab):
    ep = analyse(lab, lab.episode(1), SURE_INTRO)
    held = list(approvals._hold_edits(lab.store.get_result(ep.vid).ranges).values())
    lab.service.review(ep.vid, lab.revision(ep), [*held, approvals._exact("intro", 5_000, 20_000)], AUTO_ACTOR)
    answers = lambda: truthcases.truth_of(conn, ep.vid)  # noqa: E731

    with lab.store.marker_store._reading() as conn:
        assert owner_spans(lab, ep) and answers() == {} and truthcases.versions_with_truth(conn) == []

    done = approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=6_000, end_ms=20_000)
    with lab.store.marker_store._reading() as conn:
        assert answers() == {"intro": [6_000, 20_000]} and truthcases.versions_with_truth(conn) == [ep.vid]

    approvals.decide(lab.service, ep.vid, done["revision"], **done["undo"])
    with lab.store.marker_store._reading() as conn:
        assert answers() == {}  # and undoing theirs does not make Reprise's their answer


def test_keep_turns_the_suggestion_down_and_its_undo_asks_for_it_again(lab):
    ep = analyse(lab, lab.episode(1), ("credits", 80_000, DURATION, localvision.LOW))

    done = approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "keep")

    assert [r.review_status for r in ranges_of(lab, ep, "credits")] == ["rejected"]
    assert approvals.queue(lab.service)["totals"]["needs"] == 0

    approvals.decide(lab.service, ep.vid, done["revision"], **done["undo"])

    assert [r.review_status for r in ranges_of(lab, ep, "credits")] == ["proposed"]
    assert approvals.queue(lab.service)["totals"]["needs"] == 1


def test_a_decision_leaves_everything_the_owner_approved_before_approved(lab):
    ep = analyse(
        lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM), ("credits", 80_000, DURATION, "low")
    )
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=6_000, end_ms=21_000)

    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "skip", start_ms=80_000, end_ms=DURATION)

    assert sorted(r.kind for r in owner_spans(lab, ep)) == ["credits", "intro"]


def test_a_decision_made_on_an_older_screen_is_refused_not_applied(lab):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM))
    stale = lab.revision(ep)
    approvals.decide(lab.service, ep.vid, stale, "intro", "keep")

    with pytest.raises(RevisionConflict):
        approvals.decide(lab.service, ep.vid, stale, "intro", "skip", start_ms=6_000, end_ms=21_000)

    assert owner_spans(lab, ep) == []


@pytest.mark.parametrize(
    ("args", "sentence"),
    [
        ({"kind": "intro", "decision": "skip"}, "Say where the skip starts and ends."),
        ({"kind": "intro", "decision": "skip", "start_ms": 9, "end_ms": 9}, "Say where the skip starts and ends."),
        ({"kind": "recap", "decision": "keep"}, "Only an intro or a credits skip can be decided here."),
        ({"kind": "credits", "decision": "keep"}, "There is nothing left to decide for this one."),
        ({"kind": "intro", "decision": "maybe"}, "A decision is skip, keep or restore."),
    ],
)
def test_a_decision_that_makes_no_sense_says_what_is_missing(lab, args, sentence):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM))

    with pytest.raises(ReviewRefused, match=sentence):
        approvals.decide(lab.service, ep.vid, lab.revision(ep), **args)


# ── what would change in Plex ─────────────────────────────────────────────────────────────────────────────────────


def test_a_season_says_in_plain_words_what_sending_would_change(lab):
    for number in (1, 2, 3):
        analyse(lab, lab.episode(number), SURE_CREDITS)
    lab.plex_markers = {
        "1": [{"kind": "credits", "start_ms": 68_000, "end_ms": DURATION}],  # ours starts 12 s later
        "2": [{"kind": "credits", "start_ms": 80_400, "end_ms": DURATION}],  # within a second: Plex has it already
        "3": [],  # Plex has none
    }

    plan = approvals.season_plan(lab.service, "community", 1)

    assert [(i["episode"], i["change"]) for i in plan["sure"]] == [(1, "moved"), (3, "new")]  # nothing to decide on 2
    assert plan["changes"]["sure"]["lines"] == [
        "Credits skip is added on 1 episode where Plex has none.",
        "Credits skip starts about 12 s later on 1 episode.",
    ]
    assert plan["changes"]["sure"]["counts"] == {"new": 1, "same": 0, "moved": 1, "unknown": 0}
    assert plan["plex"]["status"] == "read"


def test_a_move_of_more_than_half_a_minute_is_called_out_and_an_unreadable_plex_is_said_to_be_unknown(lab, monkeypatch):
    analyse(lab, lab.episode(1), SURE_CREDITS)
    lab.plex_markers = {"1": [{"kind": "credits", "start_ms": 40_000, "end_ms": DURATION}]}

    lines = approvals.season_plan(lab.service, "Community", 1)["changes"]["sure"]["lines"]

    assert "1 episode move by more than 30 s: check one before you send." in lines

    monkeypatch.setattr(approvals, "read_plex_markers", lambda server, keys: ({}, "Plex did not answer"))
    plan = approvals.season_plan(lab.service, "Community", 1)

    assert plan["plex"] == {"status": "unavailable", "message": "Plex did not answer"}
    assert plan["sure"][0]["change"] == "unknown"
    assert plan["changes"]["sure"]["lines"] == [
        "Plex could not be read for 1 episode, so what changes there is unknown."
    ]


# ── approve and send ──────────────────────────────────────────────────────────────────────────────────────────────


def sure_season(lab, episodes=(1, 2)):
    """Episodes with a sure credits skip each, and one with only a medium intro that must never be swept along."""
    sure = [analyse(lab, lab.episode(number), SURE_CREDITS) for number in episodes]
    unsure = analyse(lab, lab.episode(9), ("intro", 6_000, 21_000, localvision.MEDIUM))
    return sure, unsure


def test_sending_what_plex_already_has_says_so_plainly_writes_nothing_and_the_season_leaves_the_queue(lab):
    published_then_reanalysed(lab)
    before, backups = lab.rows(), len(lab.backups.calls)

    done = approvals.send(lab.service, "Community", 1, "approved")

    assert done["message"] == "Plex already has these skips. Nothing to send."
    assert done["sent"] == [] and done["failed"] == [] and done["approved"] == [] and done["stopped"] is None
    assert [(a["label"], a["kinds"]) for a in done["already"]] == [("S01E01", ["credits"])]
    assert lab.rows() == before and len(lab.backups.calls) == backups  # not even a backup was needed
    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE


def test_a_send_that_finds_plex_already_has_the_skip_is_not_a_failure_even_if_plex_could_not_be_read_first(
    lab, monkeypatch
):
    published_then_reanalysed(lab)
    monkeypatch.setattr(approvals, "read_plex_markers", lambda server, keys: ({}, "Plex did not answer"))
    before = lab.rows()

    done = approvals.send(lab.service, "Community", 1, "approved")  # the publisher itself finds nothing to publish

    assert done["message"] == "Plex already has these skips. Nothing to send."
    assert done["failed"] == [] and done["sent"] == [] and [a["label"] for a in done["already"]] == ["S01E01"]
    assert lab.rows() == before


def test_with_one_episode_sent_and_one_already_there_the_answer_counts_both_and_has_no_message(lab):
    published_then_reanalysed(lab)  # episode 1: already in Plex
    ep = analyse(lab, lab.episode(2), SURE_CREDITS)
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "skip", start_ms=80_000, end_ms=DURATION)

    done = approvals.send(lab.service, "Community", 1, "approved")

    assert [s["label"] for s in done["sent"]] == ["S01E02"]
    assert [a["label"] for a in done["already"]] == ["S01E01"] and done["message"] is None
    assert done["failed"] == []


def test_one_click_backs_plex_up_then_approves_and_sends_only_the_sure_ones(lab):
    sure, unsure = sure_season(lab)
    before = lab.rows()

    done = approvals.send(lab.service, "Community", 1, "sure")

    assert [a["label"] for a in done["approved"]] == ["S01E01", "S01E02"]
    assert [(s["label"], s["kinds"]) for s in done["sent"]] == [("S01E01", ["credits"]), ("S01E02", ["credits"])]
    assert done["failed"] == [] and done["stopped"] is None and done["backup"]["created"] is True
    assert lab.backups.calls[0]["rows"] == before  # the backup was taken before anything was written
    assert all(len(_marker_times(lab.plex, "credits", item=ep.number)) == 1 for ep in sure)
    assert owner_spans(lab, unsure) == [] and [r.review_status for r in ranges_of(lab, unsure, "intro")] == ["proposed"]
    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 0}


def test_an_episode_with_two_copies_in_plex_is_approved_and_sent_on_both_together(lab):
    first = lab.episode(1)
    second = lab.copy_of(first)
    analyse(lab, first, SURE_INTRO)
    analyse(lab, second, SURE_INTRO)

    done = approvals.send(lab.service, "Community", 1, "sure")

    assert [a["label"] for a in done["approved"]] == ["S01E01", "S01E01"]
    assert len(done["sent"]) == 1 and done["already"] == [] and done["failed"] == []  # Plex has one set for both
    assert _marker_times(lab.plex, "intro") == [(5_000, 20_000)]
    assert len(owner_spans(lab, first)) == 1 and len(owner_spans(lab, second)) == 1


def test_undo_gives_plex_its_old_markers_back_and_the_sure_ones_wait_again(lab):
    sure, _ = sure_season(lab)
    done = approvals.send(lab.service, "Community", 1, "sure")

    back = approvals.undo(
        lab.service, [{k: s[k] for k in ("media_version_id", "change_id", "span_ids", "label")} for s in done["sent"]]
    )

    assert [r["label"] for r in back["restored"]] == ["S01E01", "S01E02"] and back["failed"] == []
    assert all(_marker_times(lab.plex, "credits", item=ep.number) == [] for ep in sure)
    assert all(owner_spans(lab, ep) == [] for ep in sure)
    assert counts(approvals.queue(lab.service)) == {"sure": 2, "needs": 1, "ready": 0}


def test_sending_is_refused_while_plex_writes_are_off_and_nothing_is_approved(lab):
    sure, _ = sure_season(lab)
    lab.publisher.writes_enabled = False

    assert approvals.queue(lab.service)["sending"]["enabled"] is False
    with pytest.raises(ReviewRefused, match="Sending to Plex is turned off"):
        approvals.send(lab.service, "Community", 1, "sure")

    assert owner_spans(lab, sure[0]) == [] and lab.backups.calls == []


def test_with_sending_off_the_sure_ones_can_still_be_approved_and_the_approval_taken_back(lab):
    sure, _ = sure_season(lab)
    lab.publisher.writes_enabled = False

    done = approvals.send(lab.service, "Community", 1, "sure", to_plex=False)

    assert len(done["approved"]) == 2 and done["sent"] == [] and done["backup"] is None
    assert counts(approvals.queue(lab.service)) == {"sure": 0, "needs": 1, "ready": 2}
    approvals.undo(lab.service, done["approved"])
    assert counts(approvals.queue(lab.service)) == {"sure": 2, "needs": 1, "ready": 0}


def test_without_a_backup_nothing_is_approved_and_nothing_is_written(lab):
    sure, _ = sure_season(lab)
    before = lab.rows()
    lab.backups.error = plexbackup.BackupFailed("The backup folder could not be written.")

    with pytest.raises(ReviewRefused) as refused:
        approvals.send(lab.service, "Community", 1, "sure")

    assert str(refused.value) == (
        "Nothing was sent. Reprise could not back up Plex's database first. The backup folder could not be written."
    )
    assert lab.rows() == before and all(owner_spans(lab, ep) == [] for ep in sure)


def test_one_episode_plex_refuses_is_reported_and_the_rest_are_still_sent(lab, monkeypatch):
    sure, _ = sure_season(lab)
    monkeypatch.setattr(lab.publisher, "prepare", Flaky(lab.publisher.prepare, ValueError("Plex rows changed")))

    done = approvals.send(lab.service, "Community", 1, "sure")

    assert [s["label"] for s in done["sent"]] == ["S01E02"]
    assert [(f["label"], f["reason"]) for f in done["failed"]] == [("S01E01", "Plex rows changed.")]
    assert counts(approvals.queue(lab.service))["ready"] == 1  # the refused one stays approved, waiting to be sent


def test_a_plex_that_cannot_be_reached_stops_the_batch_and_says_what_was_not_tried(lab, monkeypatch):
    sure_season(lab, (1, 2, 3))
    monkeypatch.setattr(lab.publisher, "prepare", Flaky(lab.publisher.prepare, OSError("connection refused")))

    done = approvals.send(lab.service, "Community", 1, "sure")

    assert done["sent"] == [] and done["stopped"] == "Plex could not be reached."
    saved = "Saved, not sent yet. Plex could not be reached. Reprise will send it to Plex by itself as soon as it can."
    assert [f["reason"] for f in done["failed"]] == [saved, saved, saved]  # none was tried, all stay approved
    assert len(lab.publisher.queued_sends()) == 3


def test_sending_asks_for_something_that_exists(lab):
    sure_season(lab)

    for show, season, scope, sentence in (
        ("Community", 1, "everything", "Say whether to approve the sure ones or to send the ones you approved."),
        ("Community", 7, "sure", "There is nothing sure left to approve in this season."),
        ("Community", 1, "approved", "Nothing in this season is waiting to be sent."),
    ):
        with pytest.raises(ReviewRefused, match=sentence):
            approvals.send(lab.service, show, season, scope)


# ── Plex's version never decides; its database layout does ───────────────────────────────────────────────────────


class PlexHttp:
    """What Plex's web address answers about the Lab's episodes, for the version it reports."""

    def __init__(self, lab, version):
        self.lab, self.version = lab, version

    def __call__(self, method, path, **kwargs):
        if path == "/identity":
            body = {"machineIdentifier": "fixture-machine", "version": self.version}
        else:
            number = path.rsplit("/", 1)[1]
            part = {
                "id": number,
                "key": f"/library/parts/{number}/file.mkv",
                "size": (self.lab.library / f"episode-{number}.mkv").stat().st_size,
                "Stream": [{"streamType": 2, "id": number}],
            }
            body = {
                "Metadata": [{"ratingKey": number, "Media": [{"id": number, "duration": DURATION, "Part": [part]}]}]
            }
        return SimpleNamespace(json=lambda: {"MediaContainer": body})


@pytest.fixture
def real_gate(lab, monkeypatch):
    """The Lab with the publisher's own database check back in place (the Lab replaces it with a fixed database), on a
    Plex that reports ``lab.version``. Plex's own lock on its file is the one thing faked."""
    lab.version = "1.43.6.11212-4b5f6a9c1"
    publisher = ReprisePublisher(lab.store, lab.registry, lab.service, writes_enabled=True)
    lab.service.publisher = lab.publisher = publisher
    server = SimpleNamespace(_plex_http=lambda *a, **k: PlexHttp(lab, lab.version)(*a, **k))
    monkeypatch.setattr(lab.registry, "get", lambda server_id: server)
    monkeypatch.setattr(
        plex_db.LocalPlexDb, "file_checks", lambda self, deadline: CapabilityReport(Capability.READY, "Ready")
    )
    return lab


def plex_skips(lab):
    with _plex(lab.plex) as db:
        return db.execute("SELECT COUNT(*) FROM taggings WHERE tag_id=12").fetchone()[0]


def test_a_plex_version_nobody_tested_still_receives_the_skips_when_its_database_has_the_expected_layout(real_gate):
    lab = real_gate
    sure, _ = sure_season(lab)

    done = approvals.send(lab.service, "Community", 1, "sure")

    assert [s["label"] for s in done["sent"]] == ["S01E01", "S01E02"] and done["failed"] == []
    assert plex_skips(lab) == 2 and lab.publisher.queued_sends() == []


def test_a_plex_whose_database_changed_is_refused_with_nothing_written_and_the_approval_is_kept_and_queued(real_gate):
    lab = real_gate
    sure, _ = sure_season(lab, (1,))
    with _plex(lab.plex) as db:
        db.execute("ALTER TABLE taggings DROP COLUMN thumb_url")
    before = lab.rows()

    done = approvals.send(lab.service, "Community", 1, "sure")

    assert done["sent"] == [] and lab.rows() == before
    [failed] = done["failed"]
    assert failed["queued"] and failed["reason"].startswith(
        "Saved, not sent yet. Plex's database is laid out differently"
    )
    assert "Nothing was sent" not in failed["reason"]
    assert [r.review_status for r in owner_spans(lab, sure[0])] == ["approved"]  # still approved
    assert [q["media_version_id"] for q in lab.publisher.queued_sends()] == [sure[0].vid]
    assert counts(approvals.queue(lab.service))["ready"] == 1


def test_an_approval_that_could_not_be_sent_is_sent_by_itself_once_plex_can_take_it(real_gate):
    lab = real_gate
    sure, _ = sure_season(lab, (1, 2))
    with _plex(lab.plex) as db:
        db.execute("ALTER TABLE taggings RENAME COLUMN thumb_url TO thumb_address")
    approvals.send(lab.service, "Community", 1, "sure")
    assert len(lab.publisher.queued_sends()) == 2 and plex_skips(lab) == 0
    sender = QueuedSender(
        lab.service, lab.concerns, lab.state, config_dir=str(lab.dir), clock=lab.clock, backup=lab.backups
    )
    later = max(q["retry_after"] for q in lab.publisher.queued_sends()) + 1

    # Still the same Plex: it tries, is refused again, writes nothing and waits longer.
    lab.clock.now = later
    assert sender.sweep(later) == 0 and plex_skips(lab) == 0
    assert [q["tries"] for q in lab.publisher.queued_sends()] == [2, 2]
    assert sender.sweep(later) == 0 and [q["tries"] for q in lab.publisher.queued_sends()] == [2, 2]  # not due yet

    with _plex(lab.plex) as db:  # Plex's layout is the one Reprise knows again
        db.execute("ALTER TABLE taggings RENAME COLUMN thumb_address TO thumb_url")
    later += 6 * 3600
    lab.clock.now = later
    backups = len(lab.backups.calls)

    assert sender.sweep(later) == 2
    assert plex_skips(lab) == 2 and lab.publisher.queued_sends() == []
    assert len(lab.backups.calls) > backups  # backed up first, as for any send
    assert counts(approvals.queue(lab.service))["ready"] == 0


def test_a_queued_approval_the_owner_took_back_is_dropped_and_never_sent(real_gate):
    lab = real_gate
    sure, _ = sure_season(lab, (1,))
    with _plex(lab.plex) as db:
        db.execute("ALTER TABLE taggings RENAME COLUMN thumb_url TO thumb_address")
    approvals.send(lab.service, "Community", 1, "sure")
    lab.store.discard_owner_spans(sure[0].vid, lab.revision(sure[0]), "owner")
    with _plex(lab.plex) as db:
        db.execute("ALTER TABLE taggings RENAME COLUMN thumb_address TO thumb_url")
    sender = QueuedSender(
        lab.service, lab.concerns, lab.state, config_dir=str(lab.dir), clock=lab.clock, backup=lab.backups
    )
    later = lab.publisher.queued_sends()[0]["retry_after"] + 1
    lab.clock.now = later

    assert sender.sweep(later) == 0
    assert plex_skips(lab) == 0 and lab.publisher.queued_sends() == []


def test_a_failed_backup_keeps_the_approval_queued_instead_of_losing_it(lab):
    sure, _ = sure_season(lab)
    approvals.send(lab.service, "Community", 1, "sure", to_plex=False)
    lab.backups.error = plexbackup.BackupFailed("The backup folder could not be written.")

    with pytest.raises(ReviewRefused) as refused:
        approvals.send(lab.service, "Community", 1, "approved")

    assert str(refused.value).startswith("Saved, not sent yet. Reprise could not back up Plex's database first.")
    assert len(lab.publisher.queued_sends()) == 2 and all(owner_spans(lab, ep) for ep in sure)


# ── over HTTP ─────────────────────────────────────────────────────────────────────────────────────────────────────


class Pictures:
    """Stands in for ffmpeg: the same three questions, answered from memory."""

    def __init__(self):
        self.asked = []

    def still(self, version, at_ms, width):
        self.asked.append(("still", at_ms, width))
        return b"\xff\xd8still"

    def strip(self, version, start_ms, step_ms, count, width):
        self.asked.append(("strip", start_ms, step_ms, count, width))
        return b"\xff\xd8strip"

    def cuts(self, version, start_ms, end_ms):
        self.asked.append(("cuts", start_ms, end_ms))
        if end_ms == 12_345:
            raise OSError("Reprise could not read the pictures around this time.")
        return [start_ms + 500]


@pytest.fixture
def client(lab, monkeypatch):
    monkeypatch.setattr("media_preview_generator.web.auth.is_auth_external", lambda: True)
    app = Flask(__name__)
    app.secret_key = "throwaway"
    app.register_blueprint(create_reprise_blueprint(lab.service))
    lab.service._frames = Pictures()
    return app.test_client()


def test_the_queue_a_season_and_a_one_click_send_work_over_http(client, lab):
    sure, _ = sure_season(lab)

    queue = client.get("/api/reprise/approvals").get_json()
    plan = client.get("/api/reprise/approvals/season?show=Community&season=1").get_json()
    done = client.post("/api/reprise/approvals/send", json={"show": "Community", "season": 1, "scope": "sure"})

    assert queue["totals"]["sure"] == 2 and [i["label"] for i in plan["sure"]] == ["S01E01", "S01E02"]
    assert done.status_code == 200 and len(done.get_json()["sent"]) == 2
    changes = [
        {k: s[k] for k in ("media_version_id", "change_id", "span_ids", "label")} for s in done.get_json()["sent"]
    ]
    undone = client.post("/api/reprise/approvals/undo", json={"changes": changes})
    assert undone.status_code == 200 and len(undone.get_json()["restored"]) == 2


def test_a_decision_over_http_carries_its_own_undo(client, lab):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM))
    body = {"media_version_id": ep.vid, "expected_revision": lab.revision(ep), "kind": "intro", "decision": "skip"}

    refused = client.post("/api/reprise/approvals/decide", json=body)
    done = client.post("/api/reprise/approvals/decide", json={**body, "start_ms": 6_000, "end_ms": 21_000})
    stale = client.post("/api/reprise/approvals/decide", json={**body, "start_ms": 6_000, "end_ms": 21_000})

    assert (refused.status_code, refused.get_json()) == (400, {"error": "Say where the skip starts and ends."})
    assert done.status_code == 200 and done.get_json()["undo"]["decision"] == "restore"
    assert stale.status_code == 409

    # a second answer replaces the first; the page sends its undo back as it came, and the first stands again
    lab.copy_of(ep)
    first = done.get_json()
    second = client.post(
        "/api/reprise/approvals/decide",
        json={**body, "expected_revision": first["revision"], "start_ms": 7_000, "end_ms": 22_000},
    ).get_json()
    back = client.post(
        "/api/reprise/approvals/decide",
        json={"media_version_id": ep.vid, "expected_revision": second["revision"], **second["undo"]},
    )
    assert back.status_code == 200
    assert [(r.start_ms, r.end_ms) for r in owner_spans(lab, ep)] == [(6_000, 21_000)]


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/reprise/approvals/send", {"show": "Community", "season": "1", "scope": "sure"}),
        ("/api/reprise/approvals/send", {"show": "Community", "season": 1, "scope": "sure", "to_plex": "yes"}),
        ("/api/reprise/approvals/send", {"show": "", "season": 1, "scope": "sure"}),
        ("/api/reprise/approvals/send", {"show": "Nope", "season": 1, "scope": "sure"}),
        ("/api/reprise/approvals/undo", {"changes": []}),
        ("/api/reprise/approvals/undo", {"changes": [{"media_version_id": 1}]}),
        ("/api/reprise/approvals/decide", {"media_version_id": "v", "kind": "intro"}),
        (
            "/api/reprise/approvals/decide",
            {"media_version_id": "v", "expected_revision": "1", "kind": "intro", "decision": "keep"},
        ),
    ],
)
def test_a_malformed_approval_request_is_a_400(client, lab, path, body):
    sure_season(lab)

    assert client.post(path, json=body).status_code == 400


def test_pictures_come_back_as_cacheable_jpegs_and_a_bad_ask_is_refused(client, lab):
    ep = analyse(lab, lab.episode(1), ("intro", 6_000, 21_000, localvision.MEDIUM))
    base = f"/api/reprise/media/{ep.vid}"

    still = client.get(f"{base}/frame?t_ms=6000&w=480")
    strip = client.get(f"{base}/strip?start_ms=4000&step_ms=1000&count=8&w=160")
    cuts = client.get(f"{base}/cuts?start_ms=5000&end_ms=9000")

    assert (still.status_code, still.mimetype, still.data) == (200, "image/jpeg", b"\xff\xd8still")
    assert still.headers["Cache-Control"] == "private, max-age=300"
    assert (strip.status_code, strip.mimetype) == (200, "image/jpeg")
    assert cuts.get_json() == {"cuts": [5500]}
    assert cuts.headers["Cache-Control"] == "no-store"
    assert lab.service._frames.asked == [
        ("still", 6000, 480),
        ("strip", 4000, 1000, 8, 160),
        ("cuts", 5000, 9000),
    ]
    for bad in ("frame?t_ms=-1", "frame?t_ms=abc", "frame", "strip?start_ms=1&step_ms=0&count=1", "cuts?start_ms=9"):
        assert client.get(f"{base}/{bad}").status_code == 400
    assert client.get("/api/reprise/media/nope/frame?t_ms=1").status_code == 404
    assert client.get(f"{base}/cuts?start_ms=5000&end_ms=12345").status_code == 502


# ── the list is shown at once and refreshed in place ──────────────────────────────────────────────────────────────


def test_the_list_is_answered_from_the_saved_one_and_only_worked_out_again_when_it_is_old_or_the_owner_changed_it(
    lab, monkeypatch
):
    analyse(lab, lab.episode(1), SURE_CREDITS)
    worked = []
    real = approvals.queue
    monkeypatch.setattr(approvals, "queue", lambda service: worked.append(1) or real(service))

    first = approvals.queue_view(lab.service)  # the very first list is worked out while the page waits
    assert (first["totals"]["sure"], first["refreshing"], len(worked)) == (1, False, 1)

    again = approvals.queue_view(lab.service)
    assert (again["as_of"], again["refreshing"], len(worked)) == (first["as_of"], False, 1)  # nothing re-read

    analyse(lab, lab.episode(2), SURE_INTRO)  # an analysis finishing is not the owner's change: the list ages instead
    assert approvals.queue_view(lab.service)["totals"]["sure"] == 1
    approvals.invalidate(lab.service)  # the owner changed something: the new list is waited for a moment
    changed = approvals.queue_view(lab.service)
    assert (changed["totals"]["sure"], changed["refreshing"], len(worked)) == (2, False, 2)


def test_a_slow_refresh_never_holds_the_page_and_a_saved_list_serves_the_first_look_after_a_restart(lab, monkeypatch):
    import threading

    analyse(lab, lab.episode(1), SURE_CREDITS)
    approvals.queue_view(lab.service)
    gate, started = threading.Event(), threading.Event()
    real = approvals.queue

    def slow(service):
        started.set()
        gate.wait(5)
        return real(service)

    monkeypatch.setattr(approvals, "queue", slow)
    analyse(lab, lab.episode(2), SURE_INTRO)
    approvals.invalidate(lab.service)
    shown = approvals.queue_view(lab.service, wait_s=0.05)
    assert (shown["totals"]["sure"], shown["refreshing"]) == (1, True)  # the old list, at once, with a newer one coming
    assert started.wait(2)
    gate.set()
    lab.service._queue_view.thread.join(5)
    assert approvals.queue_view(lab.service)["totals"]["sure"] == 2

    # A restart: nothing in memory, the saved list answers before anything is worked out.
    del lab.service._queue_view
    monkeypatch.setattr(approvals, "queue", lambda service: (_ for _ in ()).throw(RuntimeError("slow")))
    saved = approvals.queue_view(lab.service, wait_s=0)
    assert (saved["totals"]["sure"], saved["refreshing"]) == (2, True)


# ── Plex's credits skip that covers story ────────────────────────────────────────────────────────────────────────


def totals(lab):
    found = approvals.queue(lab.service)["totals"]
    return {key: found[key] for key in ("sure", "needs", "ready")}


def plex_credits(ep, start, end):
    """One of Plex's own credits markers as the analysis stores it (an episode can have two, so the ids differ)."""
    [evidence], found = suggestion(ep, "credits", start, end)
    rid = f"plex-credits-{start}"
    evidence = replace(evidence, id=f"e-{rid}")
    return [evidence], replace(found, id=rid, evidence_ids=(evidence.id,))


def story_episode(lab):
    """An episode whose Plex serves a credits skip over a story scene (30-40 s) and the real credits (80 s to the end)."""
    ep = lab.episode(1)
    analyse(lab, ep, others=[plex_credits(ep, 30_000, 40_000), plex_credits(ep, 80_000, DURATION)])
    lab.plex_markers["1"] = [
        {"kind": "credits", "start_ms": 30_000, "end_ms": 40_000},
        {"kind": "credits", "start_ms": 80_000, "end_ms": DURATION},
    ]
    return ep


def flag_story(lab, ep):
    lab.store.save_story_under(
        ep.vid, 30_000, 40_000, DURATION, story=True, basis="picture", from_ms=None, seen=3, now=T0
    )


def test_plexs_credits_skips_are_not_questioned_until_the_story_check_finds_one_over_story(lab):
    ep = story_episode(lab)
    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 0}

    flag_story(lab, ep)

    assert totals(lab) == {"sure": 0, "needs": 1, "ready": 0}
    [item] = approvals.season_plan(lab.service, "Community", 1)["needs"]
    assert (item["kind"], item["start_ms"], item["end_ms"]) == ("credits", 80_000, DURATION)
    assert item["story"] == {"start_ms": 30_000, "end_ms": 40_000} and item["how_sure"] is None
    assert item["reason"].startswith("Plex's credits skip covers a story scene (0:30 to 0:40).")


def test_keeping_plexs_skip_is_remembered_and_its_undo_asks_again_and_nothing_is_edited(lab):
    ep = story_episode(lab)
    flag_story(lab, ep)
    before = lab.revision(ep)

    done = approvals.decide(lab.service, ep.vid, before, "credits", "keep")

    assert done["revision"] == before and {r.review_status for r in ranges_of(lab, ep, "credits")} == {"proposed"}
    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 0}
    approvals.decide(lab.service, ep.vid, done["revision"], **done["undo"])
    assert totals(lab) == {"sure": 0, "needs": 1, "ready": 0}


def test_approving_the_replacement_waits_for_plex_to_drop_the_story_skip_and_then_the_question_is_gone(lab):
    ep = story_episode(lab)
    flag_story(lab, ep)

    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "skip", start_ms=80_000, end_ms=DURATION)

    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 1}  # Plex still serves both
    lab.plex_markers["1"] = [{"kind": "credits", "start_ms": 80_000, "end_ms": DURATION}]
    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 0}


def test_a_story_skip_plex_no_longer_serves_is_not_asked_about(lab):
    ep = story_episode(lab)
    flag_story(lab, ep)
    lab.plex_markers["1"] = [{"kind": "credits", "start_ms": 80_000, "end_ms": DURATION}]

    assert totals(lab) == {"sure": 0, "needs": 0, "ready": 0}


def test_the_story_check_looks_at_skips_inside_the_episode_first_and_not_at_one_twice(lab):
    first, second = lab.episode(1), lab.episode(2)
    analyse(lab, first, others=[plex_credits(first, 80_000, DURATION)])
    analyse(lab, second, others=[plex_credits(second, 30_000, 40_000)])

    todo = lab.store.story_under_todo(2_500)

    assert [(v, s, e) for v, s, e, _ in todo] == [(second.vid, 30_000, 40_000), (first.vid, 80_000, DURATION)]
    lab.store.save_story_under(
        second.vid, 30_000, 40_000, DURATION, story=False, basis="picture", from_ms=None, seen=0, now=T0
    )
    assert [v for v, *_ in lab.store.story_under_todo(2_500)] == [first.vid]


def plex_holds_credits(lab, *spans):
    """Plex's real database file holds exactly these credits skips for episode 1, the way Plex itself stores them (one
    row each and one entry each in the part's payload)."""
    markers = [Marker(MarkerType.CREDITS, start, end, ("plex",)) for start, end in spans]
    with _plex(lab.plex) as db:
        db.execute("DELETE FROM taggings WHERE metadata_item_id=1 AND text='credits'")
        for index, marker in enumerate(markers):
            start, end, extra = plex_db._stored_row(marker, DURATION)
            db.execute(
                "INSERT INTO taggings (metadata_item_id,tag_id,[index],text,time_offset,end_time_offset,extra_data) "
                "VALUES (1,12,?,?,?,?,?)",
                (index, "credits", start, end, extra),
            )
        current = db.execute("SELECT extra_data FROM media_parts WHERE id=1").fetchone()[0]
        fields, url_form = plex_db.decode_extra_data(current)
        fields["pv:credits"] = plex_db._part_payload(MarkerType.CREDITS, markers, DURATION)
        db.execute(
            "UPDATE media_parts SET extra_data=? WHERE id=1", (plex_db.encode_extra_data(fields, url_form=url_form),)
        )


def served_credits(lab):
    """The credits skips Plex's database serves for episode 1 now, as ``(start_ms, end_ms)``."""
    rows = _marker_times(lab.plex, "credits")
    served = [
        plex_db._served_times(MarkerType.CREDITS, start, end, end >= DURATION - plex_db.CREDITS_SERVE_SHIFT_MS)
        for start, end in rows
    ]
    return sorted(served)


def test_approving_a_story_item_sends_plex_the_one_credits_skip_and_the_one_over_the_story_is_gone(lab):
    ep = story_episode(lab)
    plex_holds_credits(lab, (30_000, 40_000), (80_000, DURATION))
    flag_story(lab, ep)
    assert len(served_credits(lab)) == 2

    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "skip", start_ms=80_000, end_ms=DURATION)
    done = approvals.send(lab.service, "Community", 1, "approved")

    assert [s["label"] for s in done["sent"]] == ["S01E01"] and done["failed"] == []
    assert served_credits(lab) == [(80_000, DURATION)]


def test_credits_the_owner_ends_within_two_seconds_of_the_file_end_go_out_as_the_final_credits(lab):
    ep = story_episode(lab)
    plex_holds_credits(lab, (30_000, 40_000), (80_000, DURATION))
    flag_story(lab, ep)

    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "skip", start_ms=80_000, end_ms=DURATION - 1_200)
    done = approvals.send(lab.service, "Community", 1, "approved")

    assert [s["label"] for s in done["sent"]] == ["S01E01"] and done["failed"] == []
    assert served_credits(lab) == [(80_000, DURATION)]  # Plex holds them to the end, replacing both of its own
    assert [(r.start_ms, r.end_ms) for r in owner_spans(lab, ep)] == [(80_000, DURATION)]


def test_keeping_plexs_skip_leaves_both_credits_skips_in_plex_and_nothing_is_sent(lab):
    ep = story_episode(lab)
    plex_holds_credits(lab, (30_000, 40_000), (80_000, DURATION))
    flag_story(lab, ep)
    before = lab.rows()

    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "keep")

    assert [s["label"] for s in approvals.season_plan(lab.service, "Community", 1)["ready"]] == []
    with pytest.raises(ReviewRefused):
        approvals.send(lab.service, "Community", 1, "approved")
    assert served_credits(lab) == [(30_000, 40_000), (80_000, DURATION)] and lab.rows() == before


def test_the_story_skip_is_replaced_after_a_backup_and_undo_puts_it_back(lab):
    ep = story_episode(lab)
    plex_holds_credits(lab, (30_000, 40_000), (80_000, DURATION))
    flag_story(lab, ep)
    before = lab.rows()
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "skip", start_ms=80_000, end_ms=DURATION)
    assert served_credits(lab) == [(30_000, 40_000), (80_000, DURATION)]  # approving alone writes nothing

    done = approvals.send(lab.service, "Community", 1, "approved")

    assert done["backup"] is not None and len(lab.backups.calls) == 1
    assert served_credits(lab) == [(80_000, DURATION)]
    assert [p for p in [_payload(lab.plex, "pv:credits")] if p.count("startTimeOffset") == 1]

    approvals.undo(lab.service, done["sent"])

    assert served_credits(lab) == [(30_000, 40_000), (80_000, DURATION)] and lab.rows() == before


# ── F2: the credits chapter, whole, wherever Plex's markers sit ─────────────────────────────────────────────────────


def test_the_card_over_a_story_scene_offers_the_credits_chapter_even_when_plex_has_two_markers_elsewhere(lab):
    # Rick and Morty S1E2's shape: Plex's flagged marker sits in the story, another runs to the end; the chapters read
    # Part 2, Credits, Epilogue. The card is the chapter's own start and end, never Plex's start.
    ep = story_episode(lab)
    flag_story(lab, ep)
    lab.store.put_chapters(
        ep.vid,
        DURATION,
        [
            ("Part 1", 0, 25_000),
            ("Part 2", 25_000, 50_000),
            ("Credits", 50_000, 85_000),
            ("Epilogue", 85_000, DURATION),
        ],
    )

    [item] = approvals.season_plan(lab.service, "Community", 1)["needs"]

    assert (item["kind"], item["start_ms"], item["end_ms"]) == ("credits", 50_000, 85_000)
    assert item["story"] == {"start_ms": 30_000, "end_ms": 40_000}
    assert "credits chapter" in item["reason"]


def test_an_approval_given_to_only_one_copy_before_decisions_were_shared_is_sent_for_both(lab):
    # My Hero Academia S4E5: the approved span sat on one of two copies and Plex refused ("don't agree")
    first = lab.episode(1)
    second = lab.copy_of(first)
    analyse(lab, first, SURE_INTRO)
    analyse(lab, second, SURE_INTRO)
    stored = lab.store.get_result(first.vid)
    approvals.decide(
        lab.service, first.vid, stored.result_revision, "intro", "skip", start_ms=5_000, end_ms=20_000, copies=()
    )
    assert owner_spans(lab, second) == []

    done = approvals.send(lab.service, "Community", 1, "approved")

    assert len(done["sent"]) == 1 and done["failed"] == []
    assert _marker_times(lab.plex, "intro") == [(5_000, 20_000)]
    assert len(owner_spans(lab, second)) == 1


@pytest.mark.parametrize(("clicked", "difference"), [("first", -1), ("second", -1), ("first", 40), ("second", 40)])
def test_an_ending_to_the_end_of_the_file_is_one_skip_for_two_files_a_few_milliseconds_apart(lab, clicked, difference):
    # My Hero Academia S4E2, E8, E9, E10, E12, E13: the two files are 1 ms apart, so one refused the other's end and
    # Plex was never sent anything ("don't agree")
    first = lab.episode(1)
    second = lab.copy_of(first, duration=DURATION + difference)
    ends = {first.vid: DURATION, second.vid: DURATION + difference}
    chosen = {"first": first, "second": second}[clicked]

    approvals.decide(lab.service, chosen.vid, 0, "credits", "skip", start_ms=80_000, end_ms=ends[chosen.vid])

    assert [[(r.start_ms, r.end_ms) for r in owner_spans(lab, ep)] for ep in (first, second)] == [
        [(80_000, ends[first.vid])],
        [(80_000, ends[second.vid])],
    ]
    done = approvals.send(lab.service, "Community", 1, "approved")
    assert done["failed"] == [] and len(done["sent"]) == 1
    assert [end for _, end in _marker_times(lab.plex, "credits")] == [min(ends.values())]  # inside both files
    assert "final" in str(_marker_rows(lab.plex, "credits")[0])  # ... and Plex goes on to the next episode there
    lab.plex_markers["1"] = [{"kind": "credits", "start_ms": 80_000, "end_ms": min(ends.values())}]
    assert approvals.season_plan(lab.service, "Community", 1)["ready"] == []  # neither file waits to be sent again
    again = approvals.send(lab.service, "Community", 1, "approved")
    assert (again["sent"], again["failed"]) == ([], [])


def test_two_files_of_clearly_different_length_do_not_share_an_ending(lab):
    first = lab.episode(1)
    lab.copy_of(first, duration=DURATION - 3_000)  # three seconds shorter: another cut, not another encode
    before = lab.rows()

    approvals.decide(lab.service, first.vid, 0, "credits", "skip", start_ms=80_000, end_ms=DURATION)
    done = approvals.send(lab.service, "Community", 1, "approved")

    assert done["sent"] == [] and len(done["failed"]) == 1
    assert lab.rows() == before


def test_two_copies_agree_when_one_of_them_also_holds_an_approval_plex_already_serves(lab):
    # My Hero Academia S4E5: one copy had once approved (and sent) an intro Plex serves; the other never did
    first = lab.episode(1)
    second = lab.copy_of(first)
    analyse(lab, first, SURE_INTRO)
    analyse(lab, second, SURE_INTRO)
    approvals.send(lab.service, "Community", 1, "sure")  # Plex now serves the intro; both copies approved it
    stored = lab.store.get_result(first.vid)
    mine = next(r for r in owner_spans(lab, first) if r.kind == "intro")
    approvals.decide(
        lab.service, first.vid, stored.result_revision, "intro", "restore", span_id=mine.id, copies=()
    )  # the first copy no longer holds it; the second still does
    assert owner_spans(lab, first) == [] and len(owner_spans(lab, second)) == 1

    approvals.decide(
        lab.service,
        first.vid,
        lab.store.get_result(first.vid).result_revision,
        "credits",
        "skip",
        start_ms=80_000,
        end_ms=DURATION,
        copies=(),
    )
    done = approvals.send(lab.service, "Community", 1, "approved")

    assert done["failed"] == [] and len(done["sent"]) == 1
    assert [end for _, end in _marker_times(lab.plex, "credits")] == [DURATION]


# ── "Remove Plex's skip": the owner takes Plex's own skip of one kind out of an episode ──────────────────────────


PLEX_CREDITS = {"kind": "credits", "start_ms": 80_000, "end_ms": 95_000}


def plex_has_credits(lab, number=1, *, intro=False):
    """Episode ``number`` has a credits skip (and, with ``intro``, an intro skip) in the real Plex file and in what the
    review reads from it."""
    _seed_marker(lab.plex, "credits", 80_000, 95_000, 0)
    served = [PLEX_CREDITS]
    if intro:
        _seed_marker(lab.plex, "intro", 10_000, 20_000, 1)
        served.append({"kind": "intro", "start_ms": 10_000, "end_ms": 20_000})
    lab.plex_markers[str(number)] = served


def removal_card(lab, kind="credits"):
    plan = approvals.season_plan(lab.service, "Community", 1)
    [card] = [i for i in (*plan["needs"], *plan["sure"]) if i["kind"] == kind]
    return card


def remove_credits(lab, card=None):
    card = card or removal_card(lab)
    return approvals.decide(lab.service, card["media_version_id"], card["revision"], card["kind"], "remove")


def test_a_card_offers_to_remove_plexs_skip_only_where_plex_has_one(lab):
    plex_has_credits(lab)
    analyse(lab, lab.episode(1), SURE_CREDITS, SURE_INTRO)

    plan = approvals.season_plan(lab.service, "Community", 1)

    cards = {i["kind"]: i for i in (*plan["needs"], *plan["sure"])}
    assert cards["credits"]["plex_markers"] == [{"start_ms": 80_000, "end_ms": 95_000}]
    assert cards["intro"]["plex_markers"] == []


def test_removing_plexs_skip_backs_plex_up_takes_only_that_kind_out_and_keeps_the_proof_of_it(lab):
    plex_has_credits(lab, intro=True)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    intro_payload = _payload(lab.plex, "pv:intros")
    before = lab.rows()

    done = remove_credits(lab)

    assert lab.backups.calls[0]["rows"] == before  # backed up before anything was written
    assert done["backup"]["created"] is True
    assert done["removed"] == [{"start_ms": 80_000, "end_ms": 95_000}]
    assert _marker_rows(lab.plex, "credits") == [] and _payload(lab.plex, "pv:credits") is None  # read back from Plex
    assert (_marker_times(lab.plex, "intro"), _payload(lab.plex, "pv:intros")) == ([(10_000, 20_000)], intro_payload)
    assert lab.applied()["n"] == 1
    assert lab.store.no_skip([ep.vid])[ep.vid]["credits"]["spans"] == [(80_000, 95_000)]
    assert done["undo"] == {"decision": "restore_plex_skip", "kind": "credits", "change_id": done["change_id"]}


def test_undoing_a_removal_gives_plex_its_skip_back_exactly_and_forgets_the_no_skip(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    before = lab.rows()
    done = remove_credits(lab)

    back = approvals.decide(
        lab.service,
        ep.vid,
        lab.store.get_result(ep.vid).result_revision,
        "credits",
        **{k: v for k, v in done["undo"].items() if k != "kind"},
    )

    assert lab.rows() == before
    assert lab.store.no_skip([ep.vid]) == {}
    assert back["undo"]["decision"] == "remove"


@pytest.mark.parametrize("where", ["Review", "Library"])
def test_a_skip_set_where_plexs_was_removed_ends_the_no_skip_and_undoing_it_brings_that_back(lab, where):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    remove_credits(lab)
    revision = lab.revision(ep)

    if where == "Library":
        lab.service.review(
            ep.vid,
            revision,
            [
                *approvals._hold_edits(lab.store.get_result(ep.vid).ranges).values(),
                approvals._exact("credits", 80_000, 95_000),
            ],
            "owner",
            own_times=True,
        )
        assert lab.store.no_skip([ep.vid]) == {} and len(owner_spans(lab, ep)) == 1
        return
    done = approvals.decide(lab.service, ep.vid, revision, "credits", "skip", start_ms=80_000, end_ms=95_000)
    assert lab.store.no_skip([ep.vid]) == {} and len(owner_spans(lab, ep)) == 1

    approvals.decide(lab.service, ep.vid, done["revision"], **done["undo"])

    assert list(lab.store.no_skip([ep.vid])[ep.vid]) == ["credits"] and owner_spans(lab, ep) == []


def test_a_removal_stays_in_recent_changes_with_its_undo_until_it_is_undone(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    assert approvals.recent_removals(lab.service) == []
    done = remove_credits(lab)

    [entry] = approvals.recent_removals(lab.service)

    assert (entry["change_id"], entry["kinds"], entry["label"], entry["media_version_id"]) == (
        done["change_id"],
        ["credits"],
        "S01E01",
        ep.vid,
    )
    assert approvals.recent_automatic(lab.service) == []  # not something Reprise sent by itself
    approvals.undo(lab.service, [{"media_version_id": ep.vid, "change_id": done["change_id"], "label": "S01E01"}])
    assert approvals.recent_removals(lab.service) == []


def test_the_tray_undo_of_a_removal_puts_plex_back_too(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    before = lab.rows()
    done = remove_credits(lab)

    back = approvals.undo(
        lab.service, [{"media_version_id": ep.vid, "change_id": done["change_id"], "span_ids": [], "label": "S01E01"}]
    )

    assert back["failed"] == [] and lab.rows() == before and lab.store.no_skip([ep.vid]) == {}


def test_a_removal_teaches_nothing_and_a_new_analysis_neither_asks_again_nor_sends_a_skip_there(lab):
    plex_has_credits(lab)
    ep = lab.episode(1)
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))
    revision = lab.store.get_result(ep.vid).result_revision
    approvals.decide(lab.service, ep.vid, revision, "credits", "remove")
    lab.plex_markers["1"] = []  # Plex serves none now

    with lab.store.marker_store._reading() as conn:  # nothing approved by the owner: the season pattern has nothing new
        assert truthcases.versions_with_truth(conn) == []
    assert owner_spans(lab, ep) == []
    lab.analyse(ep, confirmed(ep, "credits", 80_000, 95_000))  # analysed again: a new result
    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE
    assert lab.sweep(T0) == 0 and _marker_rows(lab.plex, "credits") == []  # not sent by itself
    with pytest.raises(ReviewRefused):
        approvals.send(lab.service, "Community", 1, "sure")
    assert _marker_rows(lab.plex, "credits") == []


def test_when_plex_puts_a_removed_skip_back_one_question_is_raised_and_nothing_is_removed(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    remove_credits(lab)
    lab.plex_markers["1"] = []
    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE
    changes = lab.applied()["n"]

    lab.plex_markers["1"] = [{"kind": "credits", "start_ms": 81_000, "end_ms": 96_000}]  # Plex detected one again
    approvals.queue(lab.service)  # looking twice raises nothing more
    plan = approvals.season_plan(lab.service, "Community", 1)

    [card] = plan["needs"]
    assert (card["rule"], card["redetected"], card["kind"], card["source"]) == ("redetected", True, "credits", "Plex")
    assert card["plex_markers"] == [{"start_ms": 81_000, "end_ms": 96_000}]
    assert lab.applied()["n"] == changes and lab.store.no_skip([ep.vid])  # Reprise removed nothing by itself

    approvals.decide(
        lab.service, ep.vid, card["revision"], "credits", "accept_plex_skip", start_ms=81_000, end_ms=96_000
    )
    assert approvals.queue(lab.service)["totals"] == EMPTY_QUEUE  # kept: not asked again for that skip


def test_a_skip_the_owner_approves_after_removing_ends_the_no_skip(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    remove_credits(lab)
    revision = lab.store.get_result(ep.vid).result_revision

    approvals.decide(lab.service, ep.vid, revision, "credits", "skip", start_ms=80_000, end_ms=DURATION)

    assert lab.store.no_skip([ep.vid]) == {}


def test_both_copies_of_an_episode_remember_the_removal(lab):
    first = lab.episode(1)
    second = lab.copy_of(first)
    plex_has_credits(lab)
    analyse(lab, first, SURE_CREDITS)
    analyse(lab, second, SURE_CREDITS)

    remove_credits(lab, removal_card(lab))

    assert set(lab.store.no_skip([first.vid, second.vid])) == {first.vid, second.vid}


def test_a_removal_is_refused_with_nothing_written_when_it_is_not_safe(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    card = removal_card(lab)
    before = lab.rows()

    lab.publisher.writes_enabled = False
    with pytest.raises(ReviewRefused, match="Sending to Plex is turned off"):
        remove_credits(lab, card)
    lab.publisher.writes_enabled = True

    lab.backups.error = plexbackup.BackupFailed("The backup folder could not be written.")
    with pytest.raises(ReviewRefused, match="could not back up"):
        remove_credits(lab, card)
    lab.backups.error = None

    revision = lab.store.get_result(ep.vid).result_revision
    with pytest.raises(RevisionConflict):
        approvals.decide(lab.service, ep.vid, revision + 1, "credits", "remove")

    assert lab.rows() == before and lab.store.no_skip([ep.vid]) == {}


def test_a_removal_is_refused_where_the_owner_approved_a_skip_and_where_plex_has_none(lab):
    plex_has_credits(lab)
    ep = analyse(lab, lab.episode(1), SURE_CREDITS)
    card = removal_card(lab)
    approvals.decide(lab.service, ep.vid, card["revision"], "credits", "skip", start_ms=80_000, end_ms=DURATION)
    with pytest.raises(ReviewRefused, match="Undo that first"):
        approvals.decide(lab.service, ep.vid, lab.store.get_result(ep.vid).result_revision, "credits", "remove")

    other = analyse(lab, lab.episode(2), SURE_CREDITS)  # Plex has no skip at all on this one
    with pytest.raises(ReviewRefused, match="Plex has no credits skip here"):
        approvals.decide(lab.service, other.vid, lab.store.get_result(other.vid).result_revision, "credits", "remove")
    assert lab.store.no_skip([other.vid]) == {}
