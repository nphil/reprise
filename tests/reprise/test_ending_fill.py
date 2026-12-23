"""Filling a missing credits skip from the season's ending song (``shadow.ENDING_FILL``): only where the cross-check has
nothing and Plex has no marker, only once the ability is on, and never over anything the owner decided. Real store,
cross-check, publisher and Plex database file (the ``Lab`` of the automatic sender); the chapters, the cuts and the
online databases are stand-ins."""

from types import SimpleNamespace

import pytest

from media_preview_generator.reprise import approvals, endingpictures, examine, replay, shadow
from media_preview_generator.reprise.shadow import ENDING_FILL, ENDING_PICTURES
from tests.reprise.test_approvals import analyse
from tests.reprise.test_autosend import T0, _marker_times, detector_keep
from tests.reprise.test_cross_check import lab, looked_at  # noqa: F401  (fixtures)

SPAN = [75_000, 90_000]  # the ending song starts and stops here; a preview follows


class State(dict):
    put = dict.__setitem__


@pytest.fixture
def fill(lab, looked_at):  # noqa: F811
    """An analysed episode with no credits skip anywhere, and what the pictures found written down while watching."""
    looked_at.marks["chapters"] = []
    record = shadow.Shadow(lab.service)
    lab.service.selfreliance = examine.SelfReliance(lab.service, State(), record)
    ep = lab.episode(1)
    analyse(lab, ep)
    record.record(ENDING_FILL, ep.vid, "credits", endingpictures.LOGIC, {"span": SPAN}, None, claim=True)

    def look():
        assert looked_at(ep)
        return [
            (r.start_ms, r.end_ms)
            for r in lab.store.get_result(ep.vid).ranges
            if r.kind == "credits" and r.action == "skip" and r.review_status == "proposed"
        ]

    return SimpleNamespace(ep=ep, record=record, look=look, marks=looked_at.marks)


def sent(lab):  # noqa: F811
    lab.local.sweep(T0)
    return _marker_times(lab.plex, "credits")


def test_a_missing_ending_is_offered_and_sent_only_once_the_ability_is_on(lab, fill):  # noqa: F811
    assert fill.look() == [] and sent(lab) == []  # watching: nothing changes

    fill.record.turn_on(ENDING_FILL)

    assert fill.look() == [tuple(SPAN)]
    # Plex serves a marker two seconds inside what it stores at each end
    assert sent(lab) == [(SPAN[0] - 2000, SPAN[1] + 2000)] and lab.backups.calls
    [row] = fill.record.rows_of(fill.ep.vid)
    assert row["acted"] == 1 and fill.record.waiting_to_act(ENDING_FILL) == []


def test_turning_on_the_correcting_ability_fills_nothing(lab, fill):  # noqa: F811
    fill.record.turn_on(ENDING_PICTURES)

    assert fill.look() == [] and sent(lab) == []


def plex_has_a_marker(lab, fill):  # noqa: F811
    lab.refresh(fill.ep, candidates=[{"kind": "credits", "start_ms": 80_000, "end_ms": 90_000, "source": "plex"}])
    analyse(lab, fill.ep)


def chapters_put_the_ending_elsewhere(lab, fill):  # noqa: F811
    fill.marks["chapters"] = [("Part A", 0, 60_000), ("Ending", 60_000, 76_000), ("Part B", 76_000, 100_000)]


def the_owner_set_a_skip(lab, fill):  # noqa: F811
    revision = lab.revision(fill.ep)
    approvals.decide(lab.service, fill.ep.vid, revision, "credits", "skip", start_ms=60_000, end_ms=85_000)


def the_owner_took_plexs_skip_out(lab, fill):  # noqa: F811
    lab.store.save_no_skip([fill.ep.vid], "credits", "change", [(60_000, 85_000)], T0)


@pytest.mark.parametrize(
    "first",
    [plex_has_a_marker, chapters_put_the_ending_elsewhere, the_owner_set_a_skip, the_owner_took_plexs_skip_out],
)
def test_nothing_is_filled_where_there_is_no_gap_or_the_owner_has_spoken(lab, fill, first):  # noqa: F811
    first(lab, fill)
    fill.record.turn_on(ENDING_FILL)

    assert tuple(SPAN) not in fill.look()
    assert tuple(SPAN) not in sent(lab)


def test_an_answer_the_owner_turned_down_is_not_offered_again(lab, fill):  # noqa: F811
    fill.record.turn_on(ENDING_FILL)
    fill.look()
    approvals.decide(lab.service, fill.ep.vid, lab.revision(fill.ep), "credits", "keep")

    assert fill.look() == [] and sent(lab) == []


def the_owner_keeps_a_scene(lab, fill):  # noqa: F811
    analyse(lab, fill.ep, others=[detector_keep(fill.ep, "credits", 85_000, 88_000)])
    [keep] = [r for r in lab.store.get_result(fill.ep.vid).ranges if r.action == "keep"]
    lab.owner_review(fill.ep, [{"range_id": keep.id, "locked": True}])


def the_show_is_on_hold(lab, fill):  # noqa: F811
    lab.service.learner = SimpleNamespace(
        lessons=lambda show: (), paused=lambda show: {"credits"}, compared_off=lambda show: frozenset()
    )


def sending_is_off(lab, fill):  # noqa: F811
    lab.kinds = []


@pytest.mark.parametrize("first", [the_owner_keeps_a_scene, the_show_is_on_hold, sending_is_off])
def test_a_filled_skip_still_goes_through_every_gate_of_the_sender(lab, fill, first):  # noqa: F811
    first(lab, fill)
    fill.record.turn_on(ENDING_FILL)
    fill.look()

    assert sent(lab) == []


def test_an_episode_without_an_analysis_is_analysed_first_and_nothing_is_sent_without_one(lab, fill, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(lab.service, "queue_episode_analysis", asked.append)
    ep = lab.episode(2)
    fill.record.record(ENDING_FILL, ep.vid, "credits", endingpictures.LOGIC, {"span": SPAN}, None, claim=True)
    reliance = lab.service.selfreliance
    monkeypatch.setattr(reliance, "_second_look", lambda version_id: None)

    reliance.fill_next()
    assert asked == []  # only watching

    fill.record.turn_on(ENDING_FILL)
    for _ in range(3):
        reliance.fill_next()

    assert asked == [ep.vid]  # asked once, and the analysed episode got its second look instead
    assert sent(lab) == []


def test_an_ending_found_while_the_ability_is_on_still_gets_its_episode_analysed(lab, fill, monkeypatch):  # noqa: F811
    asked = []
    monkeypatch.setattr(lab.service, "queue_episode_analysis", asked.append)
    ep = lab.episode(2)
    reliance = lab.service.selfreliance
    found = examine.Finding(ENDING_FILL, "credits", {"span": SPAN}, None, True)  # what the pictures would say
    monkeypatch.setattr(reliance, "_pictures_due", lambda now: (ep.vid, [], "stamp"))
    monkeypatch.setattr(reliance, "_find_ending", lambda version_id, refs: found)
    monkeypatch.setattr(reliance, "_second_look", lambda version_id: None)
    fill.record.turn_on(ENDING_FILL)

    assert reliance.watch_pictures(T0)
    for _ in range(3):
        reliance.fill_next()

    assert asked == [ep.vid]


def test_the_queued_analysis_is_the_ordinary_one_of_that_file_at_low_priority(lab, monkeypatch):  # noqa: F811
    ep = lab.episode(1)
    jobs = []
    monkeypatch.setattr(lab.service, "queued_candidate_paths", lambda: set())
    monkeypatch.setattr(lab.service, "enqueue_library_analysis", lambda *a, **kw: jobs.append((a, kw)))

    lab.service.queue_episode_analysis(ep.vid)

    assert jobs == [(("local", "1"), {"candidate_paths": [ep.version.canonical_path], "trigger": "autopilot"})]


# -- what else speaks of an ending ----------------------------------------------------------------------------------

DURATION_MS = 1_431_600  # My Hero Academia S08E09
SONG = (1_290_000, 1_380_000)


def case(**parts):
    data = {"id": "c", "show": "plex:1", "season": 8, "episode": 9, "duration_ms": DURATION_MS, "analysed": False}
    return replay.case_from_json({**data, **parts})


def online(start_ms, end_ms):
    return {"kind": "credits", "start_ms": start_ms, "end_ms": end_ms, "sources": ["IntroDB"]}


@pytest.mark.parametrize(
    ("found", "stands"),
    [
        (case(), "fills"),
        # the ten second card after the preview says nothing about where the song is
        (case(chapters=[["Part A", 0, 1_421_600], ["Card", 1_421_600, DURATION_MS]]), "fills"),
        (case(plex=[{"kind": "credits", "start_ms": 1_314_400, "end_ms": 1_398_400, "source": "plex"}]), None),
        (case(online=[online(1_100_000, 1_190_000)]), None),
        (
            case(
                online=[online(1_290_000, 1_380_000)],
                chapters=[
                    ["Part A", 0, 1_290_000],
                    ["Ending", 1_290_000, 1_380_000],
                    ["Preview", 1_380_000, DURATION_MS],
                ],
            ),
            "corrects",
        ),
    ],
    ids=["nothing else", "end card", "plex marker", "another source disagrees", "reprise has a skip"],
)
def test_how_a_found_ending_stands_to_what_reprise_has(found, stands):
    assert replay.standing(found, "credits", SONG) == stands


@pytest.mark.parametrize(
    ("confirmed", "fills"),
    [((1_295_000, 1_340_000), True), ((1_200_000, 1_245_000), False), ((1_424_000, 1_431_600), True)],
    ids=["a piece of the song", "a long stretch elsewhere", "a few seconds elsewhere"],
)
def test_a_stretch_the_comparison_confirmed_elsewhere_speaks_against_it(confirmed, fills):
    piece = SimpleNamespace(
        kind="credits", review_status="proposed", suggested_by=(), origin="detector", action="skip",
        start_ms=confirmed[0], end_ms=confirmed[1], evidence_ids=(),
    )  # fmt: skip

    assert replay.fillable("credits", SONG, DURATION_MS, {}, [], [], [piece], []) is fills


def test_a_pick_is_made_only_where_there_is_none():
    row = {"name": ENDING_FILL, "kind": "credits", "would": {"span": list(SONG)}, "actual": None, "claim": 1}

    picks, used = examine.apply({}, [row], lambda name: True, DURATION_MS, lambda kind, span: True)
    pick = picks["credits"]
    assert (pick.start_ms, pick.end_ms, pick.final, pick.sure) == (*SONG, False, True) and used == [row]

    assert examine.apply({"credits": pick}, [row], lambda name: True, DURATION_MS, lambda kind, span: True)[1] == []
    assert examine.apply({}, [row], lambda name: name != ENDING_FILL, DURATION_MS, lambda kind, span: True) == ({}, [])
    assert examine.apply({}, [row], lambda name: True, DURATION_MS) == ({}, [])
