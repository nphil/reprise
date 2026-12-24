"""What the pages show of an episode and a show, and the undo they hand back."""

# ruff: noqa: F811 - the fixtures are imported from the other tests

from types import SimpleNamespace

from media_preview_generator.reprise import approvals, screens
from tests.reprise.test_approvals import client, lab  # noqa: F401 - fixtures
from tests.reprise.test_onestep import held, intro  # noqa: F401 - fixtures


def test_a_change_plex_does_not_have_yet_is_shown_as_he_set_it(client, lab, held):
    ep = lab.episode(1)
    intro(client, ep)
    lab.plex_markers["1"] = [{"kind": "intro", "start_ms": 5_000, "end_ms": 20_000}]
    held["why"] = "Waiting: Reprise is paused while Plex is playing."
    intro(client, ep, 5_500, 20_500)  # closer to what Plex still has than the two count as different

    (skip,) = screens.episodes(lab.service, [ep.vid], live=True)[ep.vid]["skips"]

    assert skip == {"kind": "intro", "start_ms": 5_500, "end_ms": 20_500, "state": "waiting"}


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
