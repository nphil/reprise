"""The two opening abilities once they are on (``shadow.OPENING_MATCH`` and ``OPENING_FILL``): the exact opening takes
the place of Plex's marker or fills a gap, goes out in the same single send as the credits, and nothing happens while
they only watch or once the owner has spoken. Real store, cross-check, publisher and Plex database file (the ``Lab`` of
the automatic sender); the chapters, the cuts, the online databases and the reading of the pictures are stand-ins."""

import json
from types import SimpleNamespace

import pytest

from media_preview_generator.reprise import approvals, examine, localvision, openingmatch, patterns, shadow
from media_preview_generator.reprise.shadow import OPENING_FILL, OPENING_MATCH
from tests.reprise.test_approvals import analyse
from tests.reprise.test_autosend import T0, _marker_times, _seed_marker
from tests.reprise.test_cross_check import lab, looked_at  # noqa: F401  (fixtures)

PLEX = [12_000, 35_000]  # Plex's opening, a few seconds off at both ends
EXACT = [8_000, 40_000]


class State(dict):
    put = dict.__setitem__


@pytest.fixture
def show(lab, looked_at):  # noqa: F811
    """An analysed episode with sure credits and Plex's opening marker."""
    looked_at.marks["chapters"] = []
    record = shadow.Shadow(lab.service)
    reliance = lab.service.selfreliance = examine.SelfReliance(lab.service, State(), record)
    lab.local.before_send = reliance.before_send
    ep = lab.episode(1)
    _seed_marker(lab.plex, "intro", *PLEX, 0)

    def plex_says(span):
        found = [{"kind": "intro", "start_ms": span[0], "end_ms": span[1], "source": "plex"}] if span else []
        lab.refresh(ep, candidates=found)

    plex_says(PLEX)
    analyse(lab, ep, ("credits", 80_000, 100_000, localvision.HIGH))
    served = _marker_times(lab.plex, "intro")

    def written(name=OPENING_MATCH, span=EXACT):
        actual = {"span": PLEX, "how": "plex"} if name == OPENING_MATCH else None
        record.record(name, ep.vid, "intro", openingmatch.LOGIC, {"span": span}, actual, claim=True, acted=False)

    def offered():
        assert looked_at(ep)
        return [
            (r.start_ms, r.end_ms)
            for r in lab.store.get_result(ep.vid).ranges
            if r.kind == "intro" and r.review_status == "proposed" and r.suggested_by == ("Cross-check",)
        ]

    return SimpleNamespace(
        ep=ep, record=record, reliance=reliance, written=written, offered=offered, plex_says=plex_says, served=served
    )


def send(lab, passes=2):  # noqa: F811
    for n in range(passes):
        lab.local.sweep(T0 + n)
    return _marker_times(lab.plex, "intro")


def test_plexs_opening_is_made_exact_only_once_the_ability_is_on_and_in_the_same_send(lab, show):  # noqa: F811
    show.written()
    assert tuple(EXACT) not in show.offered()

    show.record.turn_on(OPENING_MATCH)

    assert show.offered() == [tuple(EXACT)]
    [sent] = send(lab)
    assert sent != show.served[0] and sent[1] > show.served[0][1]  # replaced, not added to
    assert _marker_times(lab.plex, "credits") and lab.applied() == {"n": 1, "episodes": 1}
    [row] = show.record.rows_of(show.ep.vid)
    assert row["acted"] == 1 and show.record.waiting_to_act(OPENING_MATCH) == []


def test_a_plex_marker_that_changed_since_it_was_looked_at_is_left_alone(lab, show):  # noqa: F811
    show.written()
    show.record.turn_on(OPENING_MATCH)
    show.plex_says([20_000, 44_000])

    assert tuple(EXACT) not in show.offered()
    assert send(lab) == show.served


def test_an_opening_offered_before_plexs_marker_changed_is_taken_back_before_the_send(lab, show):  # noqa: F811
    show.written()
    show.record.turn_on(OPENING_MATCH)
    assert show.offered() == [tuple(EXACT)]
    show.plex_says([20_000, 44_000])

    assert send(lab) == show.served  # only the credits went out
    assert _marker_times(lab.plex, "credits")


def the_owner_set_a_skip(lab, show):  # noqa: F811
    revision = lab.revision(show.ep)
    approvals.decide(lab.service, show.ep.vid, revision, "intro", "skip", start_ms=15_000, end_ms=30_000)


def the_owner_took_plexs_skip_out(lab, show):  # noqa: F811
    lab.store.save_no_skip([show.ep.vid], "intro", "change", [tuple(PLEX)], T0)


@pytest.mark.parametrize("first", [the_owner_set_a_skip, the_owner_took_plexs_skip_out])
@pytest.mark.parametrize("name", [OPENING_MATCH, OPENING_FILL])
def test_an_opening_the_owner_has_spoken_about_is_never_touched(lab, show, first, name):  # noqa: F811
    if name == OPENING_FILL:
        show.plex_says(None)
    show.written(name)
    first(lab, show)
    show.record.turn_on(name)

    assert tuple(EXACT) not in show.offered()


def test_a_missing_opening_is_filled_once_the_ability_is_on(lab, show):  # noqa: F811
    show.plex_says(None)
    show.written(OPENING_FILL)
    assert show.offered() == []

    show.record.turn_on(OPENING_FILL)

    assert show.offered() == [tuple(EXACT)]
    assert show.record.rows_of(show.ep.vid)[0]["acted"] == 1


def test_findings_written_while_watching_are_asked_for_once_it_is_on(lab, show, monkeypatch):  # noqa: F811
    looked = []
    monkeypatch.setattr(show.reliance, "_second_look", looked.append)
    show.written()
    show.reliance.fill_next()
    assert looked == []  # only watching

    show.record.turn_on(OPENING_MATCH)
    for _ in range(3):
        show.reliance.fill_next()

    assert looked == [show.ep.vid]


def confirmed_openings(lab):  # noqa: F811
    key = patterns.show_of("local", {"show_key": "show"})
    for n in (5, 6):
        case = {"season": 1, "episode": n, "duration_ms": 100_000}
        lab.store.save_truth_case(f"confirmed-{n}", key, {"intro": EXACT}, float(n), json.dumps(case))


@pytest.mark.parametrize("name", [OPENING_MATCH, None], ids=["on", "watching"])
def test_a_new_episodes_opening_is_looked_for_before_anything_of_it_is_sent(lab, show, monkeypatch, name):  # noqa: F811
    confirmed_openings(lab)
    finding = examine.Finding(
        OPENING_MATCH, "intro", {"span": EXACT}, {"span": PLEX, "how": "plex"}, True
    )  # what the pictures would say
    monkeypatch.setattr(
        show.reliance,
        "_find_opening",
        lambda version_id, refs, rows: finding if version_id == show.ep.vid else None,
    )
    if name:
        show.record.turn_on(name)

    send(lab, passes=1)

    # one automatic send per episode: the credits wait for the opening, so both go in one change
    assert bool(_marker_times(lab.plex, "credits")) is (name is None)

    [sent] = send(lab)
    assert (sent != show.served[0]) is bool(name)
    assert _marker_times(lab.plex, "credits") and lab.applied() == {"n": 1, "episodes": 1}
