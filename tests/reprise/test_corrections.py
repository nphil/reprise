"""Corrections: Reprise's proposal to change a skip the owner already approved. It never changes the approval by itself,
shows both versions, replaces the approval only when the owner approves it, and stops once the owner keeps theirs."""

import json
from types import SimpleNamespace

import pytest

from media_preview_generator.reprise import approvals, corrections, examine, replay, shadow
from media_preview_generator.reprise.examine import Finding
from media_preview_generator.reprise.learning import Learner
from media_preview_generator.reprise.models import ReviewRefused
from tests.reprise.test_approvals import analyse, client, lab, owner_spans  # noqa: F401
from tests.reprise.test_autosend import DURATION
from tests.reprise.test_learning import _keep_cases, store  # noqa: F401

FILE_MS = 1_440_000


def case(*, chapters=(), online=(), plex=(), truth, duration=FILE_MS):
    return replay.Case(
        "c",
        "show",
        1,
        1,
        duration,
        [list(c) for c in chapters],
        [{"kind": k, "start_ms": a, "end_ms": b, "source": "plex"} for k, a, b in plex],
        [{"kind": k, "start_ms": a, "end_ms": b, "sources": ["IntroDB"]} for k, a, b in online],
        [],
        [],
        [],
        truth,
    )


OPENING = ("Opening", 60_000, 150_000)
AGREED_INTRO = {"chapters": [OPENING], "online": [("intro", 60_400, 150_300)]}


# ── when Reprise proposes one ─────────────────────────────────────────────────────────────────────────────────────


def test_two_independent_sources_that_agree_and_differ_from_the_approval_by_over_three_seconds_propose_a_correction():
    [found] = corrections.propose(case(**AGREED_INTRO, truth={"intro": [70_000, 150_000]}))

    assert (found.kind, found.start_ms, found.end_ms) == ("intro", 60_000, 150_000)
    assert found.names == ("Chapter marks", "IntroDB")


@pytest.mark.parametrize(
    "setup",
    [
        pytest.param({"chapters": [OPENING]}, id="one source alone"),
        pytest.param(
            {**AGREED_INTRO, "truth": {"intro": [62_500, 150_000]}}, id="the approval is within three seconds"
        ),
        pytest.param({**AGREED_INTRO, "plex": [("intro", 70_000, 150_000)]}, id="a source supports the approval"),
        pytest.param(
            {"chapters": [OPENING], "online": [("intro", 63_000, 150_300)]},
            id="the sources do not agree within a second",
        ),
    ],
)
def test_nothing_is_proposed_without_strong_agreement_or_with_something_against_it(setup):
    setup = {"truth": {"intro": [70_000, 150_000]}, **setup}

    assert corrections.propose(case(**setup)) == []


def test_a_correction_never_reaches_into_the_story_the_chapters_show_after_the_credits():
    chapters = [("Ending", 1_300_000, 1_380_000), ("Epilogue", 1_380_000, 1_430_000)]
    truth = {"credits": [1_335_000, 1_380_000]}
    over_story = case(chapters=chapters, online=[("credits", 1_300_300, 1_435_000)], truth=truth)
    inside = case(chapters=chapters, online=[("credits", 1_300_300, 1_380_200)], truth=truth)

    assert corrections.propose(over_story) == []
    [found] = corrections.propose(inside)
    assert (found.start_ms, found.end_ms) == (1_300_000, 1_380_000)


SONG = (1_310_000, 1_400_000)  # the ending song; the preview of the next episode runs from there to the end of the file


@pytest.mark.parametrize(
    ("approved_start", "after_the_song", "proposed"),
    [
        # My Hero Academia S2E24, S5E3, S5E5, S5E8 to E11: the owner skips the preview too, a database lists the song
        (1_310_000, [], None),
        (1_311_000, [("Preview", 1_400_000, FILE_MS)], None),
        # ... the end stands, the start can still be wrong
        (1_330_000, [], (1_310_000, FILE_MS)),
        # ... and story after the song is never skipped unasked
        (1_310_000, [("Epilogue", 1_400_000, FILE_MS)], SONG),
    ],
)
def test_credits_the_owner_runs_through_the_preview_are_not_cut_back_to_the_song(
    approved_start, after_the_song, proposed
):
    chapters = [("Ending", *SONG), *after_the_song] if after_the_song else []
    found = corrections.propose(
        case(
            chapters=chapters,
            online=[("credits", *SONG)],
            plex=[("credits", *SONG)],
            truth={"credits": [approved_start, FILE_MS]},
        )
    )

    assert [(p.start_ms, p.end_ms) for p in found] == ([proposed] if proposed else [])


def test_the_self_check_withdraws_only_its_own_suggestions_the_evidence_no_longer_supports(store):  # noqa: F811
    state = {}
    learner = Learner(
        SimpleNamespace(store=store),
        SimpleNamespace(get=lambda key, default=None: state.get(key, default), put=state.__setitem__),
        clock=lambda: 5000.0,
    )
    asked = {"intro": [70_000, 150_000]}
    before = case(**AGREED_INTRO, truth=asked)
    store.save_truth_case("v", "show", asked, 1.0, json.dumps(before.to_json()))
    by_hand = corrections.manual_reason("intro", (70_000, 150_000), (60_000, 150_000), None)
    store.add_correction("asked", "intro", 60_000, 150_000, (70_000, 150_000), "Added by request", by_hand, 1.0)
    looked = Finding(
        shadow.AUDIT, "intro", {"span": [60_000, 150_000]}, None, True
    )  # the picture and sound check's own
    examine.SelfReliance(SimpleNamespace(store=store), None, None)._suggest("looked", before, looked, 1.0)
    assert learner.suggest() == 1 and set(store.open_corrections()) == {"v", "asked", "looked"}

    now = case(**AGREED_INTRO, plex=[("intro", 70_000, 150_000)], truth=asked)  # Plex's own skip backs the approval
    store.save_truth_case("v", "show", asked, 2.0, json.dumps(now.to_json()))

    assert learner.suggest() == 0 and set(store.open_corrections()) == {"asked", "looked"}


def test_the_self_check_proposes_from_the_owners_cases_once_and_never_again_what_they_kept_their_approval_against(
    store,  # noqa: F811
):
    _keep_cases(store)
    state = {}
    learner = Learner(
        SimpleNamespace(store=store),
        SimpleNamespace(get=lambda key, default=None: state.get(key, default), put=state.__setitem__),
        clock=lambda: 5000.0,
    )

    added = learner.suggest()
    waiting = store.open_corrections()

    assert added == sum(len(rows) for rows in waiting.values()) > 1
    assert learner.suggest() == 0  # nothing changed since: not looked at again
    version_id, [row, *_] = next(iter(waiting.items()))
    store.settle_correction(version_id, row["kind"], row["start_ms"], row["end_ms"], "kept", 6000.0)
    state.clear()  # as if the cases changed

    assert learner.suggest() == added - 1
    assert all(
        (v, r["kind"], r["start_ms"]) != (version_id, row["kind"], row["start_ms"])
        for v, rs in store.open_corrections().items()
        for r in rs
    )


# ── what the owner sees and decides ───────────────────────────────────────────────────────────────────────────────


def approved_intro(lab, note=None):  # noqa: F811
    """An episode whose intro the owner approved at 5 s to 20 s, with a correction to 1 s to 20 s waiting."""
    ep = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, "medium"))
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=5_000, end_ms=20_000)
    approvals.add_correction(lab.service, ep.vid, "intro", 1_000, 20_000, note=note)
    return ep


def spans(lab, ep):  # noqa: F811
    return [(r.start_ms, r.end_ms) for r in owner_spans(lab, ep)]


def undo(lab, ep, done):  # noqa: F811
    asked = dict(done["undo"])
    return approvals.decide(lab.service, ep.vid, lab.revision(ep), asked.pop("kind"), asked.pop("decision"), **asked)


def test_a_correction_waits_in_to_approve_beside_the_approval_it_would_replace(lab):  # noqa: F811
    ep = approved_intro(lab, note="The picture starts sooner.")

    [item] = approvals.season_plan(lab.service, "Community", 1)["needs"]

    assert (item["type"], item["kind"], item["start_ms"], item["end_ms"]) == ("correction", "intro", 1_000, 20_000)
    assert item["approved"] == {"start_ms": 5_000, "end_ms": 20_000}
    assert item["media_version_id"] == ep.vid and item["revision"] == lab.revision(ep)
    assert "You approved 0:05 to 0:20" in item["reason"] and item["reason"].endswith("The picture starts sooner.")
    assert approvals.queue(lab.service)["totals"]["needs"] == 1
    assert spans(lab, ep) == [(5_000, 20_000)]  # the approval is untouched


def test_approving_a_correction_replaces_the_approval_and_its_undo_puts_the_old_one_back_and_asks_again(lab):  # noqa: F811
    ep = approved_intro(lab)

    done = approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "correct")

    assert done["decision"] == "correct" and (done["start_ms"], done["end_ms"]) == (1_000, 20_000)
    assert spans(lab, ep) == [(1_000, 20_000)]
    assert approvals.season_plan(lab.service, "Community", 1)["needs"] == []  # asked once, answered
    assert approvals.queue(lab.service)["totals"]["ready"] == 1  # approved, and waiting for the owner to send it

    undo(lab, ep, done)

    assert spans(lab, ep) == [(5_000, 20_000)]
    [again] = approvals.season_plan(lab.service, "Community", 1)["needs"]
    assert again["type"] == "correction" and again["start_ms"] == 1_000


def test_the_owner_can_move_the_edges_before_approving_a_correction(lab):  # noqa: F811
    ep = approved_intro(lab)

    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "correct", start_ms=2_000, end_ms=20_000)

    assert spans(lab, ep) == [(2_000, 20_000)]


def test_keeping_the_approval_changes_nothing_and_the_same_proposal_is_never_made_again(lab):  # noqa: F811
    ep = approved_intro(lab)
    before = lab.revision(ep)

    kept = approvals.decide(lab.service, ep.vid, before, "intro", "keep_approval")

    assert lab.revision(ep) == before and spans(lab, ep) == [(5_000, 20_000)]
    assert approvals.season_plan(lab.service, "Community", 1)["needs"] == []
    with pytest.raises(ReviewRefused, match="kept your approval"):
        approvals.add_correction(lab.service, ep.vid, "intro", 1_400, 20_000)  # within a second: the same proposal

    undo(lab, ep, kept)

    [again] = approvals.season_plan(lab.service, "Community", 1)["needs"]
    assert again["type"] == "correction" and spans(lab, ep) == [(5_000, 20_000)]


def test_a_correction_needs_an_approved_skip_and_a_real_difference(lab):  # noqa: F811
    ep = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, "medium"))
    with pytest.raises(ReviewRefused, match="nothing to correct"):
        approvals.add_correction(lab.service, ep.vid, "intro", 1_000, 20_000)
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=5_000, end_ms=20_000)

    with pytest.raises(ReviewRefused, match="already"):
        approvals.add_correction(lab.service, ep.vid, "intro", 5_400, 20_300)
    with pytest.raises(ReviewRefused, match="ends after"):
        approvals.add_correction(lab.service, ep.vid, "intro", 1_000, DURATION + 1)
    with pytest.raises(ReviewRefused, match="starts and ends"):
        approvals.add_correction(lab.service, ep.vid, "intro", "1", 20_000)


def test_a_correction_that_no_longer_fits_the_approval_is_not_shown_or_decidable(lab):  # noqa: F811
    ep = approved_intro(lab)
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=6_000, end_ms=20_000)  # by hand

    assert approvals.season_plan(lab.service, "Community", 1)["needs"] == []
    with pytest.raises(ReviewRefused, match="nothing left"):
        approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "correct")


def test_a_correction_is_added_over_http_and_decided_like_any_other(client, lab):  # noqa: F811
    ep = analyse(lab, lab.episode(1), ("intro", 5_000, 20_000, "medium"))
    approvals.decide(lab.service, ep.vid, lab.revision(ep), "intro", "skip", start_ms=5_000, end_ms=20_000)
    body = {"media_version_id": ep.vid, "kind": "intro", "start_ms": 1_000, "end_ms": 20_000}

    added = client.post("/api/reprise/approvals/corrections", json=body)
    refused = client.post("/api/reprise/approvals/corrections", json={**body, "start_ms": 5_100})
    decided = client.post(
        "/api/reprise/approvals/decide",
        json={
            "media_version_id": ep.vid,
            "expected_revision": lab.revision(ep),
            "kind": "intro",
            "decision": "correct",
        },
    )

    assert added.status_code == 201 and added.get_json()["approved"] == {"start_ms": 5_000, "end_ms": 20_000}
    assert refused.status_code == 400
    assert decided.status_code == 200 and decided.get_json()["undo"]["decision"] == "revert_correction"
