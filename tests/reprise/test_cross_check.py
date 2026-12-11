"""Cross-checking the sources in a real analysis: the suggestion it makes, what the automatic senders do with it and the
second look at episodes analysed before. Real store, publisher and Plex database file (the ``Lab`` of the automatic
sender); the chapters, the cuts and the online databases are stand-ins."""

from types import SimpleNamespace

import pytest

from media_preview_generator.reprise import approvals, chapters, consensus, localvision, media, plexbackup
from media_preview_generator.reprise.analysis import with_cross_check, with_local_model
from media_preview_generator.reprise.autosend import LocalModelSender, local_runs
from media_preview_generator.reprise.consensus import CHAPTER, ONLINE, Source
from media_preview_generator.reprise.models import AnalysisDraft
from media_preview_generator.reprise.service import confident_picks
from tests.reprise.test_approvals import counts, owner_spans, verdict
from tests.reprise.test_autosend import DURATION, T0, Lab, _marker_times, confirmed, detector_keep

# What season 3 of the show looks like in miniature: the ending song is found in two pieces, with a stretch between them
# that comparing episodes could not confirm, and the wordless closing shot and preview follow.
ENDING = 80_000


@pytest.fixture
def lab(tmp_path, monkeypatch):
    app = Lab(tmp_path, monkeypatch)
    app.service.job_manager = SimpleNamespace(config_dir=str(tmp_path))
    monkeypatch.setattr(plexbackup, "ensure_daily_backup", app.backups)
    app.kinds = ["credits", "intro"]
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


def fragments(ep):
    """The ending confirmed in two pieces with an unconfirmed stretch kept between them. The first starts within a second
    of where the sources put the ending and the last stops well short of its end (a confirmed stretch that stops 1.5 to
    8 s from an edge the sources agree on would make them unsure). Together they are the 8 s the comparison needs."""
    return [
        confirmed(ep, "credits", 80_400, 86_600),
        detector_keep(ep, "credits", 86_600, 90_000),
        confirmed(ep, "credits", 90_000, 91_900),
    ]


def sources(*, online=False):
    found = [Source(CHAPTER, chapters.SOURCE_NAME, ENDING, DURATION)]
    if online:
        found.append(Source(ONLINE, "IntroDB", ENDING + 100, DURATION))
    return found


def analyse_cross(lab, ep, *, confidence=localvision.HIGH, online=False, others=()):
    """Store the analysis ``ep`` would get: the comparison's pieces, the model's suggestion, then the cross-check."""
    parts = [*fragments(ep), *others]
    draft = AnalysisDraft(tuple(e for found, _ in parts for e in found), tuple(r for _, r in parts), "complete", ())
    media_version = lab.store.get_media(ep.vid)
    verdicts = {"credits": verdict("credits", ENDING + 20, DURATION, confidence)} if confidence else {}
    draft = with_local_model(draft, media_version, verdicts)
    vision, confirmed_pieces, unconfirmed = consensus.drafted("credits", draft.ranges, draft.evidence)
    pick = consensus.decide(
        "credits",
        DURATION,
        [*sources(online=online), *vision],
        confirmed=confirmed_pieces,
        unconfirmed=unconfirmed,
    )
    draft = with_cross_check(draft, media_version, {"credits": pick} if pick else {}, ("credits",))
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.finish_analysis(run, list(draft.evidence), list(draft.ranges), ep.vid, list(draft.reasons))
    return pick


def credits_skips(lab, ep):
    return [r for r in lab.store.get_result(ep.vid).ranges if r.kind == "credits" and r.action == "skip"]


# ── the suggestion ────────────────────────────────────────────────────────────────────────────────────────────────


def test_the_chapters_and_the_model_and_the_comparison_make_one_sure_suggestion_of_the_whole_ending(lab):
    ep = lab.episode(1)

    pick = analyse_cross(lab, ep)

    assert (pick.start_ms, pick.end_ms, pick.final, pick.sure) == (ENDING, DURATION, True, True)
    result = lab.store.get_result(ep.vid)
    [mine] = [r for r in result.ranges if r.suggested_by == (consensus.SOURCE_NAME,)]
    assert (mine.start_ms, mine.end_ms, mine.review_status, mine.origin) == (ENDING, DURATION, "proposed", "online")
    # the model's own suggestion was folded into it and the confirmed pieces are untouched
    assert [r.suggested_by for r in credits_skips(lab, ep) if r.origin == "online"] == [(consensus.SOURCE_NAME,)]
    assert len([r for r in credits_skips(lab, ep) if r.origin == "detector"]) == 2
    assert confident_picks(result.ranges, result.evidence) == [mine]


def test_a_sure_suggestion_is_in_the_sure_pile_and_one_the_sources_only_half_agree_on_waits_for_the_owner(lab):
    sure, unsure = lab.episode(1), lab.episode(2)

    assert analyse_cross(lab, sure).sure
    assert not analyse_cross(lab, unsure, confidence=None).sure  # the chapters and the comparison, no model

    result = lab.store.get_result(unsure.vid)
    assert confident_picks(result.ranges, result.evidence) == []
    assert counts(approvals.queue(lab.service)) == {"sure": 1, "needs": 1, "ready": 0}
    sources_shown = {
        item["source"]
        for item in approvals.season_plan(lab.service, "Community", 1)["needs"]
        if item["kind"] == "credits"
    }
    assert sources_shown == {"Cross-checked"}


def test_a_kind_the_owner_set_gets_no_suggestion_and_the_one_made_before_is_dropped(lab):
    ep = lab.episode(1)
    analyse_cross(lab, ep)
    lab.owner_review(
        ep,
        [
            {
                "range_id": None,
                "kind": "credits",
                "start_ms": ENDING,
                "end_ms": DURATION,
                "review_status": "approved",
                "acknowledge_owner_span": True,
            }
        ],
    )
    owned = lab.store.get_result(ep.vid)
    parts = fragments(ep)
    draft = AnalysisDraft(tuple(e for found, _ in parts for e in found), tuple(r for _, r in parts), "complete", ())
    pick = consensus.decide(
        "credits", DURATION, [Source(CHAPTER, chapters.SOURCE_NAME, ENDING, DURATION)], confirmed=[(82_000, 96_000)]
    )

    again = with_cross_check(draft, lab.store.get_media(ep.vid), {"credits": pick}, ("credits",), known=owned.ranges)

    assert [r for r in again.ranges if r.suggested_by == (consensus.SOURCE_NAME,)] == []


def test_the_models_ending_that_runs_on_into_a_story_chapter_is_not_rated_high_any_more(lab):
    ep = lab.episode(1)
    parts = fragments(ep)
    draft = AnalysisDraft(tuple(e for found, _ in parts for e in found), tuple(r for _, r in parts), "complete", ())
    media_version = lab.store.get_media(ep.vid)
    draft = with_local_model(draft, media_version, {"credits": verdict("credits", ENDING + 20, DURATION, "high")})
    assert len(confident_picks(draft.ranges, draft.evidence)) == 1

    marked = with_cross_check(draft, media_version, {}, ("credits",), stories={"credits": 92_000})

    assert confident_picks(marked.ranges, marked.evidence) == []
    assert [r.start_ms for r in marked.ranges if r.suggested_by == (localvision.SOURCE_NAME,)] == [
        ENDING + 20
    ]  # still shown


# ── what the senders do with it ──────────────────────────────────────────────────────────────────────────────────


def test_a_sure_cross_check_is_sent_whole_though_fragments_and_unconfirmed_stretches_lie_inside_it(lab):
    ep = lab.episode(1)
    analyse_cross(lab, ep)

    assert lab.local.sweep(T0) == 1

    [span] = owner_spans(lab, ep)
    assert (span.kind, span.start_ms, span.end_ms) == ("credits", ENDING, DURATION)
    assert _marker_times(lab.plex, "credits") == [(ENDING - 2_000, DURATION)]


def test_the_model_alone_is_still_held_back_by_what_the_comparison_kept(lab):
    ep = lab.episode(1)
    parts = fragments(ep)
    draft = AnalysisDraft(tuple(e for found, _ in parts for e in found), tuple(r for _, r in parts), "complete", ())
    draft = with_local_model(
        draft, lab.store.get_media(ep.vid), {"credits": verdict("credits", ENDING, DURATION, "high")}
    )
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.finish_analysis(run, list(draft.evidence), list(draft.ranges), ep.vid, [])

    picks, notes = local_runs(lab.store.get_result(ep.vid), ("credits",), frozenset())

    assert picks == {} and notes == [
        "Something is kept, locked or decided inside the credits, so it needs your approval."
    ]


def model_only(lab, ep, pieces, span):
    """Store an analysis of ``ep``: the comparison's confirmed ``pieces`` and the model's High credits at ``span``."""
    parts = [confirmed(ep, "credits", start, end) for start, end in pieces]
    draft = AnalysisDraft(tuple(e for found, _ in parts for e in found), tuple(r for _, r in parts), "complete", ())
    draft = with_local_model(draft, lab.store.get_media(ep.vid), {"credits": verdict("credits", *span, "high")})
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.finish_analysis(run, list(draft.evidence), list(draft.ranges), ep.vid, [])
    return lab.store.get_result(ep.vid)


def test_a_model_ending_far_from_what_the_comparison_confirmed_is_never_sent_by_itself(lab):
    ep = lab.episode(1)
    # the comparison confirmed the ending from 40 s to 70 s; the model alone says it is the last 10 seconds of the file
    result = model_only(lab, ep, [(40_000, 50_000), (56_000, 70_000)], (DURATION - 10_000, DURATION))

    assert confident_picks(result.ranges, result.evidence) == []
    assert lab.local.sweep(T0) == 0
    assert owner_spans(lab, ep) == [] and _marker_times(lab.plex, "credits") == []
    assert lab.publisher.list_changes(ep.vid) == []


def test_a_model_ending_that_covers_what_the_comparison_confirmed_is_still_sent_by_itself(lab):
    ep = lab.episode(1)
    result = model_only(lab, ep, [(60_000, 70_000), (76_000, 90_000)], (58_000, 92_000))

    assert len(confident_picks(result.ranges, result.evidence)) == 1
    assert lab.local.sweep(T0) == 1
    assert [(s.kind, s.start_ms, s.end_ms) for s in owner_spans(lab, ep)] == [("credits", 58_000, 92_000)]


def test_a_model_ending_the_sources_disagree_with_waits_for_the_owner_while_theirs_is_offered(lab):
    ep = lab.episode(1)
    draft = AnalysisDraft((), (), "complete", ())
    media_version = lab.store.get_media(ep.vid)
    draft = with_local_model(draft, media_version, {"credits": verdict("credits", 20_000, 30_000, "high")})
    # the chapters and an online database agree on the whole ending from 80 s: two signals, a suggestion, not a sure one
    vision, confirmed_pieces, unconfirmed = consensus.drafted("credits", draft.ranges, draft.evidence)
    pick = consensus.decide(
        "credits", DURATION, [*sources(online=True), *vision], confirmed=confirmed_pieces, unconfirmed=unconfirmed
    )
    assert (pick.start_ms, pick.end_ms, pick.sure) == (ENDING, DURATION, False)
    draft = with_cross_check(draft, media_version, {"credits": pick}, ("credits",))
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.finish_analysis(run, list(draft.evidence), list(draft.ranges), ep.vid, [])
    result = lab.store.get_result(ep.vid)

    assert confident_picks(result.ranges, result.evidence) == []
    assert lab.local.sweep(T0) == 0
    assert owner_spans(lab, ep) == []
    offered = [r for r in credits_skips(lab, ep) if r.suggested_by == (consensus.SOURCE_NAME,)]
    assert [(r.start_ms, r.end_ms) for r in offered] == [(ENDING, DURATION)]


def test_the_detector_sender_leaves_a_kind_with_a_sure_cross_check_to_the_local_sender(lab):
    ep = lab.episode(1)
    analyse_cross(lab, ep)

    # the pieces the comparison confirmed stop short of the closing shot, so sending them as they are would cut it short
    assert lab.sweep(T0, sender=lab.new_sender(defer=lambda: ("credits",))) == 0
    assert _marker_times(lab.plex, "credits") == []
    assert lab.local.sweep(T0 + 1) == 1
    assert [(s.start_ms, s.end_ms) for s in owner_spans(lab, ep)] == [(ENDING, DURATION)]


def test_one_automatic_send_per_episode_still_holds_so_a_cross_check_after_the_intro_went_waits_for_the_owner(lab):
    ep = lab.episode(1)
    analyse_cross(lab, ep, others=[confirmed(ep, "intro", 10_000, 20_000)])
    assert lab.sweep(T0, sender=lab.new_sender(defer=lambda: ("credits",))) == 1  # the intro only

    assert lab.local.sweep(T0 + 1) == 0

    assert [(s.kind, s.start_ms, s.end_ms) for s in owner_spans(lab, ep)] == []
    assert _marker_times(lab.plex, "credits") == []
    plan = approvals.season_plan(lab.service, "Community", 1)
    waiting_credits = [i for bucket in ("sure", "needs") for i in plan[bucket] if i["kind"] == "credits"]
    assert [(i["start_ms"], i["end_ms"], i["source"]) for i in waiting_credits] == [(ENDING, DURATION, "Cross-checked")]


# ── the second look ───────────────────────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def looked_at(lab, monkeypatch):
    """The service's second look at an episode, with the chapters, the cuts and the online times as stand-ins."""
    monkeypatch.setattr(media, "paired_ffprobe", lambda path: "ffprobe")
    marks = {"chapters": [("Part A", 0, ENDING), ("Ending", ENDING, DURATION)]}
    monkeypatch.setattr(chapters, "read", lambda ffprobe, path: marks["chapters"])
    monkeypatch.setattr(lab.service, "_cut_reader", lambda version: None)
    monkeypatch.setattr(lab.service, "_database_windows", lambda *args: {})

    def look(ep):
        return lab.service._cross_check_episode(ep.vid, None, SimpleNamespace(id="job", priority=0), "ffmpeg")

    look.marks = marks
    return look


def old_analysis(lab, ep):
    """An analysis made before the cross-check existed: the pieces and the model's own suggestion."""
    parts = fragments(ep)
    draft = AnalysisDraft(tuple(e for found, _ in parts for e in found), tuple(r for _, r in parts), "complete", ())
    verdicts = {"credits": verdict("credits", ENDING + 20, DURATION, "high")}
    draft = with_local_model(draft, lab.store.get_media(ep.vid), verdicts)
    run = lab.store.begin_analysis(ep.vid, "job", "signature")
    lab.store.finish_analysis(run, list(draft.evidence), list(draft.ranges), ep.vid, [])


def waiting(lab):
    return [row["version_id"] for row in lab.store.unchecked(consensus.LOGIC)]


def test_an_episode_analysed_before_gets_the_cross_checked_ending_without_being_analysed_again(lab, looked_at):
    ep = lab.episode(1)
    old_analysis(lab, ep)
    before = lab.store.get_result(ep.vid)
    assert waiting(lab) == [ep.vid]

    assert looked_at(ep)

    after = lab.store.get_result(ep.vid)
    assert after.result_revision == before.result_revision + 1
    assert after.analysis_id == before.analysis_id  # no new analysis
    [mine] = [r for r in after.ranges if r.suggested_by == (consensus.SOURCE_NAME,)]
    assert (mine.start_ms, mine.end_ms) == (ENDING, DURATION)
    assert confident_picks(after.ranges, after.evidence) == [mine]
    assert [r.id for r in after.ranges if r.origin == "detector"] == [
        r.id for r in before.ranges if r.origin == "detector"
    ]
    assert waiting(lab) == []
    assert lab.publisher.list_changes(ep.vid) == [] and _marker_times(lab.plex, "credits") == []  # nothing was sent


def test_a_second_look_that_changes_nothing_leaves_the_result_as_it_is(lab, looked_at):
    ep = lab.episode(1)
    old_analysis(lab, ep)
    looked_at(ep)
    revision = lab.store.get_result(ep.vid).result_revision

    lab.store.mark_cross_checked(ep.vid, "older-rules")
    assert looked_at(ep)

    assert lab.store.get_result(ep.vid).result_revision == revision


def test_what_was_approved_survives_a_second_look(lab, looked_at):
    ep = lab.episode(1)
    old_analysis(lab, ep)
    result = lab.store.get_result(ep.vid)
    [piece] = [r for r in result.ranges if r.origin == "detector" and r.start_ms == 80_400]
    lab.store.auto_approve(ep.vid, result.result_revision, [piece.id])

    assert looked_at(ep)

    assert {r.id: r.review_status for r in lab.store.get_result(ep.vid).ranges}[piece.id] == "approved"


def test_a_story_chapter_after_the_ending_keeps_the_second_look_from_suggesting_final_credits(lab, looked_at):
    ep = lab.episode(1)
    old_analysis(lab, ep)
    looked_at.marks["chapters"] = [("Part A", 0, ENDING), ("Ending", ENDING, 92_000), ("Part C", 92_000, DURATION)]

    assert looked_at(ep)

    after = lab.store.get_result(ep.vid)
    assert confident_picks(after.ranges, after.evidence) == []  # the model's run into the story is no longer High
    mine = [r for r in after.ranges if r.suggested_by == (consensus.SOURCE_NAME,)]
    assert [(r.start_ms, r.end_ms) for r in mine] == [(ENDING, 92_000)]


def test_an_episode_without_a_current_analysis_is_not_looked_at(lab, looked_at):
    ep = lab.episode(1)

    assert not looked_at(ep)
