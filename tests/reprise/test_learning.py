"""What Reprise learns from the owner's confirmed episodes, and the rules that keep a learned or guessed span from being
sent when it should not be."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask

from media_preview_generator.markers.store import MarkerStore
from media_preview_generator.reprise import chapters, consensus, replay
from media_preview_generator.reprise.autosend import sure_runs
from media_preview_generator.reprise.consensus import CHAPTER, ONLINE, Source, decide
from media_preview_generator.reprise.learning import Learner
from media_preview_generator.reprise.models import (
    AnalysisResult,
    DecisionRange,
    Evidence,
    Lesson,
    OnlineWindow,
)
from media_preview_generator.reprise.patterns import Sample, learn, paused
from media_preview_generator.reprise.policy import eligible_ranges
from media_preview_generator.reprise.service import RepriseService
from media_preview_generator.reprise.store import RepriseStore
from media_preview_generator.reprise.verification_profile import POLICY_VERSION, PROFILE_FINGERPRINT, PROFILE_ID
from media_preview_generator.servers.registry import ServerRegistry
from media_preview_generator.web.routes.api_reprise import create_reprise_blueprint

FIXTURE = Path(__file__).parent / "data" / "replay-cases.json.gz"
DURATION = 1_440_100


def chapter(a, b):
    return Source(CHAPTER, "Chapter marks", a, b)


def online(a, b):
    return Source(ONLINE, "IntroDB", a, b)


# ── how far a habit can be counted on ─────────────────────────────────────────────────────────────────────────────


def test_a_habit_seen_on_more_episodes_is_counted_on_more():
    def floor(held, of):
        return Lesson("intro", "edge", "end", "chapter", 0, episodes=held, of=of).floor

    assert floor(3, 3) < consensus.SETTLES <= floor(4, 4)
    assert floor(12, 12) > 0.85
    assert floor(6, 7) < consensus.SETTLES
    assert floor(0, 0) == 0.0


def test_a_habit_needs_three_episodes_and_most_of_those_it_was_looked_for_in():
    def episode(end):
        return Sample("intro", DURATION, (0, 90_000), (("chapter", 0, end),))

    def edge(lessons):
        return [item for item in lessons if item.what == "edge" and item.edge == "end" and item.role == "chapter"]

    assert not edge(learn([episode(93_600)] * 2))
    [habit] = edge(learn([episode(93_600)] * 4 + [episode(97_000)]))
    assert (habit.delta_ms, habit.episodes, habit.of) == (-3600, 4, 5)
    assert not edge(learn([episode(93_600)] * 4 + [episode(97_000)] * 2))  # held on 4 of 6: not enough


def test_a_show_whose_latest_sends_included_a_wrong_one_is_paused_until_ten_right_ones_follow():
    assert not paused([])
    assert not paused([False] * 12)
    assert paused([False] * 3 + [True] + [False] * 5)
    assert not paused([True] + [False] * 10)


# ── what a lesson may and may not do to a pick ────────────────────────────────────────────────────────────────────


INTRO_LATE = [chapter(0, 93_600), online(0, 93_600)]
CHAPTER_ENDS_3_6_LATE = Lesson("intro", "edge", "end", "chapter", -3600, episodes=4, of=4)


def test_two_sources_that_agree_on_a_late_end_are_not_sure_without_a_lesson():
    pick = decide("intro", DURATION, INTRO_LATE, confirmed=[(0, 90_000)])
    assert pick.end_ms == 93_600 and not pick.sure
    assert any("apart" in note for note in pick.notes)


def test_a_strong_lesson_moves_the_edge_and_settles_it_so_the_pick_is_sure():
    pick = decide("intro", DURATION, INTRO_LATE, confirmed=[(0, 90_000)], lessons=(CHAPTER_ENDS_3_6_LATE,))
    assert (pick.start_ms, pick.end_ms, pick.sure, pick.learned) == (0, 90_000, True, True)
    assert any("episodes you confirmed" in note for note in pick.notes)


def test_a_lesson_seen_on_three_episodes_moves_the_edge_but_does_not_settle_it():
    weak = Lesson("intro", "edge", "end", "chapter", -3600, episodes=3, of=3)
    pick = decide("intro", DURATION, INTRO_LATE, confirmed=[(0, 90_000)], lessons=(weak,))
    assert pick.end_ms == 90_000 and not pick.sure


def test_a_lesson_never_makes_a_span_by_itself():
    assert decide("intro", DURATION, [chapter(0, 93_600)], lessons=(CHAPTER_ENDS_3_6_LATE,)) is None
    only_one = decide(
        "intro", DURATION, [chapter(0, 90_000)], confirmed=[(0, 90_000)], lessons=(CHAPTER_ENDS_3_6_LATE,)
    )
    assert only_one is None or not only_one.sure  # one source and the comparison are never enough, taught or not


def test_a_span_of_a_few_seconds_is_never_sure():
    # Six seconds of credits: the sources, the chapter and the comparison all agree, and the owner's start was 3 s later.
    pick = decide(
        "credits",
        1_354_101,
        [chapter(1_348_000, 1_354_101), online(1_348_000, 1_353_000)],
        confirmed=[(1_348_000, 1_354_000)],
    )
    assert pick is not None and not pick.sure
    assert any("too short" in note for note in pick.notes)
    assert consensus.MIN_SURE_MS["credits"] <= 10_000


# ── the end of the file and a preview after the credits ───────────────────────────────────────────────────────────


def test_credits_a_database_ends_where_a_preview_begins_agree_with_the_chapters_that_run_to_the_end_of_the_file():
    marks = [("Opening", 0, 90_000), ("Ending", 1_335_000, 1_425_100), ("Preview", 1_425_100, DURATION)]
    layout = chapters.layout(marks, DURATION)
    window = OnlineWindow("credits", 1_335_000, 1_425_100, ("IntroDB",))
    picks, _ = consensus.picks(("credits",), DURATION, layout, [], [window], [], [])
    pick = picks["credits"]
    assert (pick.start_ms, pick.end_ms, pick.final) == (1_335_000, DURATION, True)
    assert {s.role for s in pick.agree} == {CHAPTER, ONLINE}


def test_credits_that_stop_well_short_of_a_preview_are_not_taken_for_the_chapters_credits():
    marks = [("Opening", 0, 90_000), ("Ending", 1_335_000, 1_425_100), ("Preview", 1_425_100, DURATION)]
    layout = chapters.layout(marks, DURATION)
    window = OnlineWindow("credits", 1_335_000, 1_400_000, ("IntroDB",))
    picks, _ = consensus.picks(("credits",), DURATION, layout, [], [window], [], [])
    assert not picks or {s.role for s in picks["credits"].agree} != {CHAPTER, ONLINE}


# ── a send is stopped when the other sources disagree with the confirmed run ─────────────────────────────────────


def _result(*ranges, evidence=()):
    return AnalysisResult("v", "a", 1, "complete", "current", "s", POLICY_VERSION, tuple(ranges), tuple(evidence), ())


def _range(rid, kind, start, end, **fields):
    found = {
        "id": rid,
        "kind": kind,
        "action": "skip",
        "start_ms": start,
        "end_ms": end,
        "review_status": "proposed",
        "locked": False,
        "origin": "detector",
        "reason_code": "same",
        "reason": "",
        "evidence_ids": (f"e-{rid}",),
        "audio_stream_ids": ("1",),
    }
    return DecisionRange(**{**found, **fields})


def _agreed(rid, start, end, signals=("chapter", "online")):
    window = Evidence(
        f"e-{rid}", start, end, "audiovisual", "unknown", "x", "", None, None, None, {"consensus": {"signals": signals}}
    )
    return window, _range(rid, "credits", start, end, origin="online", suggested_by=(consensus.SOURCE_NAME,))


def test_a_confirmed_run_is_not_sent_when_two_other_sources_agree_on_a_different_span():
    run = _range("run", "credits", 1_335_000, 1_440_000)
    window, other = _agreed("x", 1_348_000, 1_440_000)
    runs, notes = sure_runs(_result(run, other, evidence=[window]), set(), [])
    assert "credits" not in runs
    assert any("agree on a different credits" in note for note in notes)


def test_a_confirmed_run_is_sent_when_the_other_sources_agree_with_it_within_a_second_or_so():
    run = _range("run", "credits", 1_335_000, 1_440_000)
    window, other = _agreed("x", 1_335_900, 1_440_000)
    runs, _ = sure_runs(_result(run, other, evidence=[window]), set(), [])
    assert [(r.start_ms, r.end_ms) for r in runs["credits"]] == [(1_335_000, 1_440_000)]


def test_one_source_alone_does_not_stop_a_confirmed_run():
    run = _range("run", "credits", 1_335_000, 1_440_000)
    window, other = _agreed("x", 1_348_000, 1_440_000, signals=("plex",))
    runs, _ = sure_runs(_result(run, other, evidence=[window]), set(), [])
    assert "credits" in runs


def test_a_kind_paused_for_the_show_waits_for_the_owner():
    run = _range("run", "credits", 1_335_000, 1_440_000)
    runs, notes = sure_runs(_result(run), set(), [], paused=frozenset({"credits"}))
    assert not runs and consensus.PAUSED_NOTE in notes


# ── an approved detector span is not cut back by what a suggestion claims ────────────────────────────────────────


def _metrics(checked):
    return {
        "checked_audio_stream_ids": list(checked),
        "verification_profile": PROFILE_ID,
        "profile_fingerprint": PROFILE_FINGERPRINT,
    }


def _eligible(*, own_unconfirmed):
    """An approved intro the detector confirmed over 20.3 to 107.0 s, an unconfirmed online suggestion for 21.8 s to
    the end of it, and (when asked) a window the detector itself could not confirm in the middle."""
    match = Evidence("m", 20_300, 107_000, "audiovisual", "match", "same", "", "ref", 20_300, 107_000, _metrics("1"))
    claim = Evidence(
        "o", 21_800, 107_000, "audiovisual", "unknown", "online_times_unconfirmed", "", None, None, None, _metrics("")
    )
    evidence = [match, claim]
    ranges = [
        _range("run", "intro", 20_300, 107_000, review_status="approved", evidence_ids=("m",)),
        _range(
            "online",
            "intro",
            21_800,
            107_000,
            origin="online",
            reason_code="online_suggestion",
            suggested_by=("IntroDB",),
            evidence_ids=("o",),
        ),
    ]
    if own_unconfirmed:
        evidence.append(
            Evidence("u", 60_000, 62_000, "audiovisual", "unknown", "x", "", None, None, None, _metrics("1"))
        )
        ranges[0] = _range("run", "intro", 20_300, 107_000, review_status="approved", evidence_ids=("m", "u"))
    return eligible_ranges(_result(*ranges, evidence=evidence), "1")


def test_an_unconfirmed_online_suggestion_does_not_cut_back_a_detector_span_the_owner_approved():
    assert [(r.start_ms, r.end_ms) for r in _eligible(own_unconfirmed=False)] == [(20_300, 107_000)]


def test_unconfirmed_evidence_that_is_not_a_suggestions_still_cuts_an_approved_detector_span():
    pieces = [(r.start_ms, r.end_ms) for r in _eligible(own_unconfirmed=True)]
    assert pieces == [(20_300, 60_000), (62_000, 107_000)]


# ── the store, the learner and the page's figure ──────────────────────────────────────────────────────────────────


@pytest.fixture
def store(tmp_path):
    markers = MarkerStore(str(tmp_path / "markers.db"))
    yield RepriseStore(markers)
    markers.close()


def _keep_cases(store):
    for number, case in enumerate(replay.load_cases(FIXTURE)):
        store.save_truth_case(
            case.id, case.show, case.truth, float(number), json.dumps(case.to_json(), separators=(",", ":"))
        )


def test_the_learner_scores_what_the_owner_confirmed_and_holds_the_show_whose_sends_were_wrong(store):
    _keep_cases(store)
    learner = Learner(SimpleNamespace(store=store), None, clock=lambda: 5000.0)
    assert learner.paused("Show G") == frozenset()  # nothing scored yet
    learner.score()
    saved = store.latest_replay()
    assert saved["at"] == 5000.0 and saved["logic"] == consensus.LOGIC and saved["stamp"] == store.truth_stamp()
    assert saved["overall"]["wrong_sends"] == 0 and saved["overall"]["story_cuts"] == 0
    assert saved["without_hold"]["wrong_sends"] > 0  # what the hold on the shows below is for
    assert saved["overall"]["answers"] == 364
    by_title = {item["title"]: item for item in saved["shows"]}
    assert set(by_title) == {f"Show {x}" for x in "ABCDEFG"}
    assert saved["misses"] and all({"title", "kind", "problem"} <= set(item) for item in saved["misses"])
    assert learner.paused("Show G") == frozenset({"intro"})
    assert learner.paused("Show F") == frozenset()
    assert any(item.what == "length" and item.length_ms == 90_000 for item in learner.lessons("Show F"))
    assert learner.lessons("a show nobody confirmed") == ()


def test_a_case_built_again_for_the_same_answer_keeps_the_day_it_was_confirmed(store):
    # an old answer whose episode is analysed today is not one of the show's latest answers
    store.save_truth_case("old", "Show", {"intro": [0, 90_000]}, 1.0, "before")
    store.save_truth_case("new", "Show", {"intro": [0, 90_000]}, 2.0, "x")
    stamp = store.truth_stamp()

    store.save_truth_case("old", "Show", {"intro": [0, 90_000]}, 9.0, "after")

    assert [(v, at, data) for v, _, _, at, data in store.truth_cases()] == [("old", 1.0, "after"), ("new", 2.0, "x")]
    again = store.truth_stamp()
    assert again != stamp  # what was learned from it is worked out again all the same
    store.save_truth_case("old", "Show", {"intro": [0, 90_000]}, 9.0, "once more")
    assert store.truth_stamp() != again
    store.save_truth_case("old", "Show", {"intro": [500, 90_000]}, 9.0, "moved")
    assert [(v, at) for v, _, _, at, _ in store.truth_cases()] == [("new", 2.0), ("old", 9.0)]


def test_a_case_the_owner_took_back_is_forgotten_and_changes_what_is_learned(store):
    _keep_cases(store)
    learner = Learner(SimpleNamespace(store=store), None)
    before = len(learner.lessons("Show F"))
    assert before
    store.forget_truth_cases({case.id for case in replay.load_cases(FIXTURE) if case.show != "Show F"})
    assert learner.lessons("Show F") == ()


def test_spans_sent_to_plex_that_are_still_in_force_are_what_plex_echoes(store):
    assert store.written_spans("v") == []  # no journal yet
    with store.transaction() as conn:
        conn.execute(
            "CREATE TABLE reprise_publication_changes (id TEXT PRIMARY KEY, media_version_id TEXT NOT NULL, "
            "state TEXT NOT NULL, actor TEXT NOT NULL, updated_actor TEXT NOT NULL, created_at INTEGER NOT NULL, "
            "updated_at INTEGER NOT NULL, payload TEXT NOT NULL)"
        )
        for number, (state, projection) in enumerate(
            [("applied", [["intro", 1000, 90_000]]), ("undone", [["credits", 5, 6]]), ("applied", [["credits", 7, 8]])]
        ):
            conn.execute(
                "INSERT INTO reprise_publication_changes VALUES (?,?,?,?,?,?,?,?)",
                (f"c{number}", "v", state, "a", "a", number, number, json.dumps({"projection": projection})),
            )
    assert sorted(store.written_spans("v")) == [("credits", 7, 8), ("intro", 1000, 90_000)]
    assert store.written_spans("other") == []


@pytest.fixture
def api(store, monkeypatch):
    monkeypatch.setattr("media_preview_generator.web.auth.is_auth_external", lambda: True)
    service = RepriseService(store, ServerRegistry(), None)
    app = Flask(__name__)
    app.secret_key = "throwaway"
    app.register_blueprint(create_reprise_blueprint(service))
    return app.test_client()


def test_the_page_has_no_figure_before_the_first_check_and_then_the_latest_one(api, store):
    assert api.get("/api/reprise/accuracy").json == {"score": None, "abilities": [], "queue": None}
    store.save_replay(7.0, "cross-check-x", {"overall": {"answers": 10, "right": 5}, "shows": [], "misses": []})
    answer = api.get("/api/reprise/accuracy").json["score"]
    assert answer["at"] == 7.0 and answer["overall"] == {"answers": 10, "right": 5}


def test_the_owner_can_turn_an_ability_on_or_off_from_the_page(store, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr("media_preview_generator.web.auth.is_auth_external", lambda: True)
    service = RepriseService(store, ServerRegistry(), None)
    calls = []
    service.autopilot = SimpleNamespace(
        state=SimpleNamespace(get=lambda key, default=None: default),
        abilities=lambda: [{"name": "a", "status": "on"}],
        set_ability=lambda name, on: calls.append((name, on)) or name == "a",
    )
    app = Flask(__name__)
    app.secret_key = "throwaway"
    app.register_blueprint(create_reprise_blueprint(service))
    client = app.test_client()
    assert client.get("/api/reprise/accuracy").json["abilities"] == [{"name": "a", "status": "on"}]
    assert client.post("/api/reprise/abilities", json={"name": "a", "on": False}).status_code == 200
    assert client.post("/api/reprise/abilities", json={"name": "nope", "on": True}).status_code == 400
    assert client.post("/api/reprise/abilities", json={"name": "a", "on": "yes"}).status_code == 400
    assert calls == [("a", False), ("nope", True)]


def test_only_the_latest_scores_are_kept(store):
    for number in range(35):
        store.save_replay(float(number), "x", {"n": number})
    assert store.latest_replay()["n"] == 34
    with store.marker_store._reading() as conn:
        assert conn.execute("SELECT COUNT(*) FROM reprise_replay_scores").fetchone()[0] == 30


def test_a_look_back_reads_the_stored_answers_of_every_online_database_and_never_calls_one():
    from datetime import UTC, datetime

    from media_preview_generator.markers.models import MarkerType, MediaIds
    from media_preview_generator.markers.models import Source as MarkerSource
    from media_preview_generator.reprise import online
    from media_preview_generator.reprise.learning import offline_lookups

    class Stored:
        """Holds an answer for whichever source is asked, as the real store does for the sources it was asked of."""

        def __init__(self):
            self.marker_store = self

        def online_answer(self, source, key):
            versions = {s.value: v for s, v in online.PARSER_VERSIONS.items()}
            guess = online.Candidate(MarkerType.INTRO, 30_000, 90_000, MarkerSource(source))
            return {
                "status": "ok",
                "candidates": online._encode([guess]),
                "parser_version": versions.get(source, -1),
                "fetched_at": datetime(2000, 1, 1, tzinfo=UTC),
            }

        def series_lookups_paused_until(self, *args, **kwargs):
            return None

    lookups = offline_lookups(Stored())
    assert lookups.sources == online.SOURCE_ORDER
    ids = MediaIds("episode", None, "tt0903747", None, 1, 1)
    windows = lookups.windows(ids, duration_ms=40 * 60 * 1000, frame_rate=None, priority=0)
    assert [w.kind for w in windows] == [MarkerType.INTRO]
    assert lookups.asked.network == 0


def test_a_look_back_without_a_stored_answer_says_nothing_while_a_failing_database_still_warns():
    from loguru import logger

    from media_preview_generator.markers.models import MediaIds
    from media_preview_generator.reprise import online
    from media_preview_generator.reprise.learning import offline_lookups

    class Nothing:
        def __init__(self):
            self.marker_store = self

        def online_answer(self, source, key):
            return None

        def series_lookups_paused_until(self, *args, **kwargs):
            return None

    class Broken:
        def lookup(self, *args, **kwargs):
            raise RuntimeError("unreachable")

    def said(lookups):
        lines = []
        sink = logger.add(lambda m: lines.append(m.record["level"].name), level="DEBUG")
        try:
            ids = MediaIds("episode", None, "tt0903747", None, 1, 1)
            assert lookups.windows(ids, duration_ms=40 * 60 * 1000, frame_rate=None, priority=0) == ()
        finally:
            logger.remove(sink)
        return lines

    assert said(offline_lookups(Nothing())) == []
    source = online.SOURCE_ORDER[0]
    assert said(online.OnlineLookups(Nothing(), {source: Broken()})) == ["WARNING"]


def test_an_episode_that_went_stale_is_skipped_by_the_preview_warmer_without_a_trace(monkeypatch):
    from collections import deque
    from threading import Lock

    from loguru import logger

    from media_preview_generator.reprise import service as service_module

    class Warmer:
        _warm_lock = Lock()
        _warming = True

        def __init__(self):
            self._warm_queue = deque(["gone", "also-gone"])
            self.asked = []

        def picture_source(self, media_id):
            self.asked.append(media_id)
            raise FileNotFoundError("Media is unavailable or no longer current")

    monkeypatch.setattr(service_module, "is_shutting_down", lambda: False)
    lines = []
    sink = logger.add(lambda m: lines.append(m.record), level="DEBUG")
    try:
        warmer = Warmer()
        service_module.RepriseService._warm_reviews(warmer)
    finally:
        logger.remove(sink)
    assert warmer.asked == ["gone", "also-gone"]  # each tried once, none put back
    assert not warmer._warm_queue
    assert [r["level"].name for r in lines] == ["DEBUG", "DEBUG"]
    assert all(r["exception"] is None for r in lines)


def test_the_learner_holds_a_shows_comparison_as_soon_as_the_answers_are_kept_without_waiting_for_a_score(store):
    run = {"id": "run", "kind": "intro", "action": "skip", "start_ms": 1_126, "end_ms": 86_712}
    run |= {"origin": "detector", "reason_code": "native_signal_match"}
    case = replay.Case("e1", "Show", 3, 1, 1_440_000, [], [], [], [run], [], [], {"intro": [0, 90_000]})
    store.save_truth_case("e1", "Show", case.truth, 1.0, json.dumps(case.to_json()))
    learner = Learner(SimpleNamespace(store=store), None)
    assert learner.compared_off("Show") == frozenset({"intro"}) and learner.compared_off("another") == frozenset()
