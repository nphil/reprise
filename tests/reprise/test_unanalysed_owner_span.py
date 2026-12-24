"""The owner's exact times need no analysis: missing, failed or out of date, the skip is saved and sent, and nothing
else loosens."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from media_preview_generator.reprise import analysis, approvals, localvision, replay, truthcases
from media_preview_generator.reprise.admission import admit_references
from media_preview_generator.reprise.models import AUTO_ACTOR, AnalysisDraft, ReviewRefused
from media_preview_generator.reprise.publishing import PublicationConflict
from media_preview_generator.reprise.store import RevisionConflict
from tests.reprise.test_approvals import analyse, lab, owner_spans, ranges_of  # noqa: F401  (lab is a fixture)
from tests.reprise.test_autosend import confirmed
from tests.reprise.test_resume_after_restart import plant  # noqa: F401  (a fixture)

OWNER_TIMES = {"start_ms": 6_000, "end_ms": 21_000}


def give(lab, ep, revision=0, **times):  # noqa: F811
    return approvals.decide(lab.service, ep.vid, revision, "intro", "skip", **(times or OWNER_TIMES))


def failed(lab, ep):  # noqa: F811
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.fail_analysis(run, "failed", "Media analysis failed")


def out_of_date(lab, ep):  # noqa: F811
    """An analysis made by a method that no longer counts, holding a suggestion of its own."""
    analyse(lab, ep, ("credits", 80_000, 100_000, localvision.HIGH))
    with lab.store.transaction() as c:
        c.execute("UPDATE reprise_decision_results SET policy_version='old' WHERE version_id=?", (ep.vid,))


def spans(lab, ep):  # noqa: F811
    return [(r.kind, r.start_ms, r.end_ms) for r in owner_spans(lab, ep)]


@pytest.mark.parametrize("state", [None, failed, out_of_date], ids=["missing", "failed", "stale"])
def test_given_times_are_saved_sent_and_undone_without_a_usable_analysis(lab, state):  # noqa: F811
    ep = lab.episode(1)
    if state:
        state(lab, ep)
    revision = lab.revision(ep) if state else 0
    before = lab.rows()

    give(lab, ep, revision)

    assert spans(lab, ep) == [("intro", 6_000, 21_000)]
    done = approvals.send(lab.service, "Community", 1, "approved")
    assert [s["kinds"] for s in done["sent"]] == [["intro"]] and done["failed"] == []  # the stale credits stay home
    assert lab.rows() != before and lab.backups.calls
    approvals.undo(lab.service, done["sent"])
    assert lab.rows() == before


@pytest.mark.parametrize(("start", "end"), [(21_000, 6_000), (6_000, 6_000), (6_000, 10**9), (-1, 9_000)])
def test_bad_times_are_refused_and_leave_nothing_behind(lab, start, end):  # noqa: F811
    ep = lab.episode(1)

    with pytest.raises(ReviewRefused):
        give(lab, ep, start_ms=start, end_ms=end)

    assert lab.store.get_result(ep.vid) is None


def test_a_concurrent_decision_is_not_overwritten(lab):  # noqa: F811
    ep = lab.episode(1)
    give(lab, ep)

    with pytest.raises(RevisionConflict):
        give(lab, ep, 0, start_ms=7_000, end_ms=30_000)

    assert spans(lab, ep) == [("intro", 6_000, 21_000)]


def test_a_file_that_changed_after_the_decision_is_not_written(lab):  # noqa: F811
    ep = lab.episode(1)
    give(lab, ep)
    prepared = lab.publisher.prepare(ep.vid, lab.revision(ep), ep.identity, "owner")
    before = lab.rows()
    ep.path.write_bytes(b"another file altogether")

    with pytest.raises(PublicationConflict):
        lab.publisher.apply(prepared["id"], "owner")
    with pytest.raises(PublicationConflict):
        lab.publisher.prepare(ep.vid, lab.revision(ep), ep.identity, "owner")
    with pytest.raises(ValueError, match="This file has changed since Reprise last read it"):
        give(lab, ep, lab.revision(ep), start_ms=7_000, end_ms=30_000)
    assert lab.rows() == before


def test_reprise_itself_still_needs_an_analysis(lab):  # noqa: F811
    ep = lab.episode(1)
    give(lab, ep)

    with pytest.raises(RevisionConflict):
        lab.service.review(ep.vid, lab.revision(ep), [edit("credits", 80_000, 95_000)], AUTO_ACTOR, own_times=True)
    with pytest.raises(ValueError, match="isn't finished or is out of date"):
        lab.publisher.prepare(ep.vid, lab.revision(ep), ep.identity, AUTO_ACTOR)


def edit(kind, start, end):
    return {
        "range_id": None,
        "kind": kind,
        "start_ms": start,
        "end_ms": end,
        "review_status": "approved",
        "acknowledge_owner_span": True,
    }


def test_approving_a_suggestion_without_times_still_needs_a_usable_analysis(lab):  # noqa: F811
    ep = lab.episode(1)
    out_of_date(lab, ep)
    [suggestion] = ranges_of(lab, ep, "credits")
    approve = {
        "range_id": suggestion.id,
        "action": suggestion.action,
        "kind": suggestion.kind,
        "start_ms": suggestion.start_ms,
        "end_ms": suggestion.end_ms,
        "review_status": "approved",
        "acknowledge_suggestion": True,
    }

    with pytest.raises(RevisionConflict, match="only a skip you set yourself"):
        lab.service.review(ep.vid, lab.revision(ep), [approve], "owner", own_times=True)
    with pytest.raises(ValueError, match="unavailable or stale"):
        lab.service.review(ep.vid, lab.revision(ep), [approve], "owner")
    with pytest.raises(ValueError, match="unavailable or stale"):
        approvals.decide(lab.service, ep.vid, lab.revision(ep), "credits", "keep")
    assert [r.review_status for r in ranges_of(lab, ep, "credits")] == ["proposed"]
    assert lab.service.approve_confident("Community", 1)["approved"] == []


def test_an_answer_with_no_analysis_behind_it_teaches_but_is_not_scored(lab):  # noqa: F811
    ep = lab.episode(1)
    give(lab, ep)

    with lab.store.marker_store._reading() as conn:
        case = truthcases.make_case(conn, ep.vid, chapter_marks=(), online=())

    assert case.truth == {"intro": [6_000, 21_000]} and not case.analysed
    assert replay.case_from_json(case.to_json()) == case
    assert replay.replay([case]).total.n == 0
    analyse(lab, ep)
    with lab.store.marker_store._reading() as conn:
        assert truthcases.make_case(conn, ep.vid, chapter_marks=(), online=()).analysed


@pytest.mark.parametrize(
    ("start", "end", "asked"),
    [(1_000, 14_500, [(1_000, 14_500)]), (3_000, 5_000, [])],
    ids=["the song goes on after it", "only a piece of the song was matched"],
)
def test_a_later_analysis_keeps_the_given_span_and_asks_only_where_the_song_goes_on(
    plant,  # noqa: F811
    monkeypatch,
    start,
    end,
    asked,
):
    vid, other = plant.add_episodes(2, duration_ms=30_000)
    approvals.decide(plant.service, vid, 0, "intro", "skip", start_ms=1_000, end_ms=9_000)
    [span] = plant.store.get_result(vid).ranges
    reference = plant.versions["ep2"]
    assert reference.id == other
    [(_, provenance)] = admit_references(plant.versions["ep1"], [reference], plant.store)
    episode = SimpleNamespace(audio="123", reference=reference, provenance=provenance)
    found, later = confirmed(episode, "intro", start, end)
    monkeypatch.setattr(
        analysis, "analyze", lambda *args, **kwargs: AnalysisDraft(tuple(found), (later,), "complete", ())
    )

    plant.run(plant.job([vid]).id)

    result = plant.store.get_result(vid)
    assert result.analysis_status == "complete"
    assert [r for r in result.ranges if r.origin == "owner"] == [replace(span)]
    assert [(c["start_ms"], c["end_ms"]) for c in plant.store.open_corrections().get(vid, [])] == asked
