"""``_run_recently_added_multi_server``: the files a scheduled Recently Added scan lists get their follow-up jobs.

Plex loudness is queued for the listed files before they are dispatched. No Intro & Credits job is: Reprise finds
intros and credits itself.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest

from media_preview_generator.jobs import orchestrator
from media_preview_generator.processing.types import ProcessableItem
from media_preview_generator.servers.base import ServerType


def _cfg(sid, stype):
    return SimpleNamespace(id=sid, name=sid.upper(), type=stype, enabled=True)


@pytest.fixture
def scan(monkeypatch):
    """A registry of a Plex and an Emby server whose Recently Added listings are canned; the dispatch is recorded."""
    plex, emby = _cfg("plex-1", ServerType.PLEX), _cfg("emby-1", ServerType.EMBY)
    registry = MagicMock()
    registry.configs.return_value = [plex, emby]
    monkeypatch.setattr(orchestrator, "_build_multi_server_registry", lambda: registry)
    listed = {
        "plex-1": [ProcessableItem("/media/tv/S/a.mkv", "plex-1", {"plex-1": "11"})],
        "emby-1": [ProcessableItem("/media/tv/S/b.mkv", "emby-1", {"emby-1": "22"})],
    }
    seen_lookback: list[int] = []

    def processor_for(stype):
        processor = MagicMock()

        def scan_recently_added(server_cfg, *, lookback_hours, library_ids):
            seen_lookback.append(lookback_hours)
            return iter(listed[server_cfg.id])

        processor.scan_recently_added.side_effect = scan_recently_added
        return processor

    monkeypatch.setattr("media_preview_generator.processing.get_processor_for", processor_for)
    order: list[str] = []
    dispatch = MagicMock(side_effect=lambda items, **kw: order.append("dispatch") or {"generated": len(items)})
    monkeypatch.setattr(orchestrator, "_dispatch_processable_items", dispatch)
    return SimpleNamespace(listed=listed, dispatch=dispatch, order=order, lookback=seen_lookback)


def _run(**kwargs):
    params = {"selected_gpus": [], "lookback_hours": 1.0, "job_id": "ra-1"}
    params.update(kwargs)
    return orchestrator._run_recently_added_multi_server(SimpleNamespace(server_id_filter=None), **params)


LOUDNESS_FOLLOW_UP = "media_preview_generator.jobs.orchestrator._queue_loudness_follow_up"


def _all_listed(scan):
    return scan.listed["plex-1"] + scan.listed["emby-1"]


@pytest.mark.parametrize("pin", [None, "emby-1"])
def test_the_listed_files_get_their_loudness_job_before_the_dispatch(scan, pin):
    with patch(LOUDNESS_FOLLOW_UP, side_effect=lambda *a, **kw: scan.order.append("follow_up") or ["ld-1"]) as loudness:
        counts = _run(server_id_filter=pin)

    listed = _all_listed(scan) if pin is None else scan.listed["emby-1"]
    loudness.assert_called_once_with("ra-1", listed, pin, source="recently_added")
    assert scan.order == ["follow_up", "dispatch"]
    assert counts == {"generated": len(listed)}


@pytest.mark.parametrize(
    ("kinds", "loudness_queued"),
    [(["intro_credits"], False), (["loudness"], True), (["intro_credits", "loudness"], True), ([], False)],
)
def test_only_the_requested_follow_up_kinds_are_queued(scan, kinds, loudness_queued):
    with patch(LOUDNESS_FOLLOW_UP, return_value=["ld-1"]) as loudness:
        _run(follow_up_kinds=kinds)
    expected = [call("ra-1", _all_listed(scan), None, source="recently_added")]
    assert loudness.call_args_list == (expected if loudness_queued else [])
    assert scan.dispatch.call_count == 1
    assert [item for _cfg, item in scan.dispatch.call_args.args[0]] == _all_listed(scan)
    assert scan.dispatch.call_args.kwargs["job_id"] == "ra-1"


@pytest.mark.parametrize(("queued", "said"), [(["ld-1"], "Plex loudness (1)"), ([], "nothing")])
def test_the_list_only_log_names_only_what_was_actually_queued(scan, queued, said):
    messages: list[str] = []
    sink = orchestrator.logger.add(messages.append, format="{message}", level="INFO")
    try:
        with patch(LOUDNESS_FOLLOW_UP, return_value=queued):
            counts = _run(follow_up_kinds=["intro_credits", "loudness"], make_previews=False)
    finally:
        orchestrator.logger.remove(sink)

    scan.dispatch.assert_not_called()
    assert all(count == 0 for count in counts.values())
    assert [m.strip() for m in messages if "previews are off" in m] == [
        f"Recently-added scan found 2 new file(s); previews are off, so it only queued {said}."
    ]


def test_without_previews_an_empty_window_queues_nothing(scan):
    scan.listed["plex-1"].clear()
    scan.listed["emby-1"].clear()
    with patch(LOUDNESS_FOLLOW_UP) as loudness:
        counts = _run(follow_up_kinds=["loudness"], make_previews=False)
    loudness.assert_not_called()
    scan.dispatch.assert_not_called()
    assert all(count == 0 for count in counts.values())


def test_a_scan_without_a_job_queues_no_follow_up(scan):
    with patch(LOUDNESS_FOLLOW_UP) as loudness:
        _run(job_id=None)
    loudness.assert_not_called()
    scan.dispatch.assert_called_once()


def test_an_empty_window_queues_no_follow_up(scan):
    scan.listed["plex-1"].clear()
    scan.listed["emby-1"].clear()
    with patch(LOUDNESS_FOLLOW_UP) as loudness:
        _run()
    loudness.assert_not_called()
    scan.dispatch.assert_not_called()


def test_a_follow_up_that_cant_be_queued_never_costs_the_previews(scan):
    from loguru import logger

    messages: list[str] = []
    sink = logger.add(lambda m: messages.append(m.record["message"]), level="ERROR")
    try:
        with patch("media_preview_generator.web.jobs.get_job_manager", side_effect=RuntimeError("boom")):
            counts = _run()
    finally:
        logger.remove(sink)
    scan.dispatch.assert_called_once()
    assert counts == {"generated": 2}
    assert any("Could not queue loudness" in m for m in messages)


@pytest.mark.parametrize(("hours", "listed"), [(0.25, 1.0), (1.0, 1.0), (1.5, 1.5), (4.02, 4.02)])
def test_a_partial_hour_of_the_window_is_listed_not_dropped(scan, hours, listed):
    _run(lookback_hours=hours)
    assert set(scan.lookback) == {listed}


def test_classify_a_recently_added_job():
    config = SimpleNamespace(
        webhook_paths=None,
        webhook_source="scheduled_recently_added",
        recently_added_since=datetime(2026, 9, 25, tzinfo=UTC),
    )
    assert orchestrator._classify_processing_mode(config) == "recently_added"
    # Its retries run their waiting files as paths.
    config.webhook_paths = ["/media/tv/S/a.mkv"]
    assert orchestrator._classify_processing_mode(config) == "webhook_paths"
    # A webhook job that lost its paths is still refused, never scanned.
    assert (
        orchestrator._classify_processing_mode(
            SimpleNamespace(webhook_paths=None, webhook_source="sonarr", recently_added_since=None)
        )
        == "refuse_malformed_webhook"
    )
