"""What the pages show of an episode and a show, and the undo they hand back."""

# ruff: noqa: F811 - the fixtures are imported from the other tests

import time
from contextlib import contextmanager
from types import SimpleNamespace

from media_preview_generator.reprise import approvals, onestep, screens
from tests.reprise.test_approvals import client, lab  # noqa: F401 - fixtures
from tests.reprise.test_autosend import DURATION
from tests.reprise.test_onestep import held, intro, post  # noqa: F401 - fixtures


def test_a_change_plex_does_not_have_yet_is_shown_as_he_set_it(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep)
    lab.plex_markers["1"] = [{"kind": "intro", "start_ms": 5_000, "end_ms": 20_000}]
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    intro(client, ep, 5_500, 20_500)  # closer to what Plex still has than the two count as different

    (skip,) = screens.episodes(lab.service, [ep.vid], live=True)[ep.vid]["skips"]

    assert skip == {"kind": "intro", "start_ms": 5_500, "end_ms": 20_500, "state": "waiting"}


def test_a_skip_made_shorter_since_is_in_plex_also_where_plex_is_not_asked(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep, 5_000, 25_000)
    assert intro(client, ep, 5_000, 20_000).get_json()["state"] == "in_plex"

    (skip,) = [s for s in screens.episodes(lab.service, [ep.vid])[ep.vid]["skips"] if s["kind"] == "intro"]

    assert skip == {"kind": "intro", "start_ms": 5_000, "end_ms": 20_000, "state": "in_plex"}


def test_credits_with_a_scene_after_them_say_that_he_said_so(client, lab, held):
    ep = lab.episode(1)
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    assert post(client, ep, "credits", start_ms=70_000, end_ms=DURATION - 1_000, scene_follows=True).status_code == 200

    (skip,) = screens.episodes(lab.service, [ep.vid])[ep.vid]["skips"]

    assert (skip["end_ms"], skip["scene"]) == (DURATION - 1_000, True)


def test_a_question_he_has_just_answered_is_not_asked_from_an_older_list(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    intro(client, ep)
    card = {"media_version_id": ep.vid, "kind": "intro", "bucket": approvals.NEEDS, "start_ms": 1_000, "end_ms": 9_000}
    card["revision"] = lab.store.get_result(ep.vid).result_revision
    monkeypatch.setattr(approvals, "queue_view", lambda *_, **__: {"cards": [card]})
    assert len(screens.questions(lab.service, about=ep.vid)) == 1

    intro(client, ep, 6_000, 21_000)

    assert screens.questions(lab.service, about=ep.vid) == []


def test_only_the_better_place_he_was_shown_is_turned_down(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep)
    his = (5_000, 20_000)
    lab.store.add_correction(ep.vid, "intro", 9_000, 24_000, his, "x", "y", 1.0)
    lab.store.add_correction(ep.vid, "intro", 12_000, 27_000, his, "x", "y", 2.0)  # it takes the first one's place

    seen = onestep.seen(lab.service, ep.vid, "intro")

    assert screens.leave(lab.service, ep.vid, "intro", 9_000, 24_000, seen) is None
    assert screens.leave(lab.service, ep.vid, "intro", 12_000, 27_000, "another answer") is None
    assert lab.store.correction(ep.vid, "intro")["start_ms"] == 12_000

    left = screens.leave(lab.service, ep.vid, "intro", 12_000, 27_000, seen)
    assert lab.store.correction(ep.vid, "intro") is None

    # another one turned down since stays so when the first is taken back
    lab.store.add_correction(ep.vid, "intro", 9_000, 24_000, his, "x", "y", 3.0)
    assert screens.leave(lab.service, ep.vid, "intro", 9_000, 24_000, seen) is not None
    approvals.decide(lab.service, ep.vid, lab.store.get_result(ep.vid).result_revision, **left)
    assert lab.store.correction(ep.vid, "intro")["start_ms"] == 12_000
    assert lab.store.correction(ep.vid, "intro", "kept")["start_ms"] == 9_000


def test_a_better_place_for_a_skip_he_changed_since_is_not_asked_about(client, lab, held, monkeypatch):
    ep = lab.episode(1)
    intro(client, ep)
    lab.store.add_correction(ep.vid, "intro", 12_000, 27_000, (5_000, 20_000), "x", "y", 1.0)
    card = {"media_version_id": ep.vid, "kind": "intro", "bucket": approvals.NEEDS, "type": "correction"}
    card.update(start_ms=12_000, end_ms=27_000, approved={"start_ms": 5_000, "end_ms": 20_000}, revision=0)
    monkeypatch.setattr(approvals, "queue_view", lambda *_, **__: {"cards": [card]})
    (question,) = screens.questions(lab.service, about=ep.vid)
    assert question["was"] == {"start_ms": 5_000, "end_ms": 20_000}

    intro(client, ep, 5_000, 20_500)

    assert screens.questions(lab.service, about=ep.vid) == []
    seen = onestep.seen(lab.service, ep.vid, "intro")
    assert screens.leave(lab.service, ep.vid, "intro", 12_000, 27_000, seen) is None


def test_a_plex_that_does_not_answer_is_waited_for_once_and_not_on_every_page(lab, monkeypatch):
    ep = lab.episode(1)
    monkeypatch.setattr(screens, "PLEX_SLOW_S", 0.1)
    asked = []

    def hang(*_):
        asked.append(1)
        time.sleep(0.2)
        return {}, {}, {"Plex did not answer"}

    monkeypatch.setattr(approvals, "_plex_view", hang)
    for _ in range(3):
        assert ep.vid in screens.episodes(lab.service, [ep.vid], live=True)
    assert len(asked) == 1


def test_a_show_is_opened_without_reading_every_file_again_and_still_shows_new_ones(lab, monkeypatch):
    lab.service.autopilot = SimpleNamespace(analyse_first=lambda: [])
    monkeypatch.setattr(approvals, "queue_view", lambda *_, **__: {"cards": []})  # it reads the catalogue itself
    lab.episode(1)
    read, catalogue = [], lab.store.catalogue
    monkeypatch.setattr(lab.store, "catalogue", lambda *a: read.append(a) or catalogue(*a))

    (found,) = screens.library(lab.service)["shows"]
    screens.show(lab.service, found["id"])
    screens.show(lab.service, found["id"])

    assert len(read) == 1
    lab.episode(2)  # found since
    listed = screens.show(lab.service, found["id"])["episodes"]
    assert [e["episode"] for e in listed] == [1, 2, 99]  # 99 is the file the others are compared with
    assert screens.library(lab.service)["shows"][0]["episodes"] == 3


def test_the_pages_never_read_through_everything_that_was_ever_sent_to_plex(lab, monkeypatch):
    season = [lab.episode(1).vid, *(f"another{n}" for n in range(30))]
    reading, work = lab.store.marker_store._reading, []

    @contextmanager
    def counted(**how):
        with reading(**how) as conn:
            conn.set_progress_handler(lambda: work.append(1), 10)  # called for every ten steps the database takes
            try:
                yield conn
            finally:
                conn.set_progress_handler(None, 0)

    monkeypatch.setattr(lab.store.marker_store, "_reading", counted)

    def cost():
        work.clear()
        screens.episodes(lab.service, season)
        screens.automatic(lab.service)
        lab.service.publisher.unfinished_writes()
        return len(work)

    before = cost()
    with lab.store.transaction() as conn:
        conn.executemany(
            "INSERT INTO reprise_publication_changes VALUES (?,?,'applied','owner','owner',?,?,'{}')",
            [(f"change{n}", f"file{n}", n, n) for n in range(3000)],
        )
    assert 0 < cost() < 2 * before
