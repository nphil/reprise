"""Season matching waits for explicit runs."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest

from media_preview_generator.markers import job_runner, triggers
from media_preview_generator.markers.audio import season
from media_preview_generator.markers.store import MarkerStore
from media_preview_generator.servers.base import ServerType
from media_preview_generator.web.jobs import JobManager, JobStatus
from tests.markers import test_job_runner, test_job_runner_real, test_triggers
from tests.markers.audio import test_season
from tests.markers.audio.test_season import (
    SEASON_RAW,
    Audio,
    _Chapters,
    _evidence,
    _intro_decision,
    _season_ctx,
    _write,
)
from tests.markers.fakes import ready_publisher
from tests.markers.pipeline_helpers import _run

# Fixtures shared with the runner, trigger and detector tests.
env, _item = test_job_runner.env, test_job_runner._item
engine = test_job_runner_real.engine
settings, _server = test_triggers.settings, test_triggers._server
show = test_season.show

SHOW = "/media/tv/Show (2020) {tvdb-1}"
S1, S2 = f"{SHOW}/Season 01", f"{SHOW}/Season 02"


def ep(season_folder: str, e: int) -> str:
    n = int(season_folder[-2:])
    return f"{season_folder}/Show (2020) - S{n:02d}E{e:02d}.mkv"


class TestRetryAndVerifyForWebhookJobs:
    def test_a_webhook_job_retries_a_file_missing_from_disk(self, env, monkeypatch):
        path = ep(S1, 1)
        env.job.config = {"file_paths": [path], "source": "sonarr"}
        captured = {}
        monkeypatch.setattr(job_runner, "set_file_result_callback", lambda fn, job_id: captured.setdefault("fn", fn))

        def submit(**kwargs):
            captured["fn"](path, "skipped_file_not_found", "File not found on disk", "worker")
            return env.tracker

        env.dispatcher.submit_items.side_effect = submit
        with (
            patch.object(job_runner, "build_items", return_value=([_item(path)], [], {path: path})),
            patch.object(job_runner, "_queue_retry") as retry,
        ):
            job_runner.run_intro_credits_job("j1")
        assert retry.called is True

    def test_a_webhook_job_queues_a_verify_for_a_replaced_file(self, env, monkeypatch):
        path = ep(S1, 1)
        env.job.config = {"file_paths": [path], "source": "sonarr"}
        captured = {}
        monkeypatch.setattr(job_runner, "set_file_result_callback", lambda fn, job_id: captured.setdefault("fn", fn))

        def submit(**kwargs):
            row = {"server_id": "jf-1", "status": "markers_written", "verify_later": True}
            captured["fn"](path, "markers_published", "", "worker", servers=[row])
            return env.tracker

        env.dispatcher.submit_items.side_effect = submit
        with (
            patch.object(job_runner, "build_items", return_value=([_item(path)], [], {path: path})),
            patch.object(job_runner, "_queue_verify") as verify,
        ):
            job_runner.run_intro_credits_job("j1")
        assert verify.called is True


class TestExplicitSeasonRefresh:
    def test_next_selected_run_refreshes_an_episode_after_its_sibling_changed(self, store, show):
        e1, e2 = show(1, 2)
        with Audio():
            for path in (e1, e2):
                _run(_season_ctx(store, path), path, {"plex-1": ready_publisher()}, stage="process")
        assert _evidence(store, e1, season.Source.SEASON_AUDIO)[0].origin == "1/1"
        _write(e2, 999)
        ctx = _season_ctx(store, e1)
        with Audio():
            for path in (e1, e2):
                _run(ctx, path, {"plex-1": ready_publisher()}, stage="process")
        assert _evidence(store, e1, season.Source.SEASON_AUDIO) == []
        assert _evidence(store, e2, season.Source.SEASON_AUDIO)[0].origin == "1/1"
        with Audio():
            _run(_season_ctx(store, e1), e1, {"plex-1": ready_publisher()}, stage="process")
        assert _evidence(store, e1, season.Source.SEASON_AUDIO)[0].origin == "1/1"


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """A real JobManager behind both job_runner and triggers; created jobs don't start."""
    manager = JobManager(config_dir=str(tmp_path / "jobs"))
    monkeypatch.setattr(job_runner, "get_job_manager", lambda: manager)
    monkeypatch.setattr(triggers, "get_job_manager", lambda: manager)
    monkeypatch.setattr(triggers, "start_intro_credits_job_async", lambda job_id: None)
    return manager


def _slow_config_updates(jm, monkeypatch):
    # Every config writer the joins and the seal use: widen the read-then-write window.
    for name in ("update_job_config", "update_job_config_if_pending", "merge_job_config"):
        real = getattr(jm, name)

        def slow(*args, _real=real, **kwargs):
            time.sleep(0.002)
            return _real(*args, **kwargs)

        monkeypatch.setattr(jm, name, slow)


def _run_threads(threads):
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)


class TestExplicitSeasonRefreshThroughTheRealEngine:
    """Real workers leave sibling decisions until a user-selected run includes them."""

    def test_a_new_episode_leaves_its_sibling_until_the_next_scheduled_run(self, engine, tmp_path, monkeypatch):
        from media_preview_generator.markers import pipeline
        from media_preview_generator.markers.decide import LONG_INTRO_CHAPTER_REASON, DecisionStatus
        from media_preview_generator.markers.pipeline import PipelineContext
        from media_preview_generator.markers.settings import load_global, validate_global
        from tests.markers.fakes import FakeRegistry, server_config

        folder = tmp_path / "media" / "tv" / "Show (2020) {tvdb-1}" / "Season 01"
        folder.mkdir(parents=True)
        e1, e2, e3 = (str(folder / f"Show (2020) - S01E{e:02d}.mkv") for e in (1, 2, 3))
        store = MarkerStore(str(tmp_path / "markers.db"))
        offline = [{"id": sid, "enabled": False} for sid in ("theintrodb", "introdb", "skipdb")]
        raw = {**SEASON_RAW, "sources": [{"id": "chapters", "enabled": True}, *offline]}
        marker_settings = load_global(validate_global(raw, None)[0])
        registry = FakeRegistry({"plex-1": server_config("plex-1", ServerType.PLEX, root=str(tmp_path / "media"))})
        publisher = ready_publisher()
        monkeypatch.setattr(job_runner, "_build_multi_server_registry", lambda: registry)

        def build_context(*, registry, config, priority, force=False, **kwargs):
            return PipelineContext(
                registry=registry,
                config=config,
                settings=marker_settings,
                store=store,
                priority=priority,
                ffprobe="ffprobe",
                force=force,
                clients={},
                live_config=registry.get_config,
                **kwargs,
            )

        monkeypatch.setattr(job_runner, "build_context", build_context)
        monkeypatch.setattr(triggers, "start_intro_credits_job_async", lambda job_id: None)
        chapters = _Chapters({1: 10_000, 2: 126_000, 3: 12_000})
        jm = engine.jm

        def run(**kwargs):
            job = triggers.create_intro_credits_job(**kwargs)
            job_runner.run_intro_credits_job(job.id)
            assert jm.get_job(job.id).status is JobStatus.COMPLETED
            return job

        try:
            with (
                chapters,
                patch.object(pipeline, "probe_media", side_effect=chapters.probe),
                patch.object(pipeline, "publisher_for", side_effect=lambda server, cfg, **kw: publisher),
            ):
                for path in (e1, e2):
                    _write(path, 100)
                run(library_name="first two", priority=3, source="schedule", file_paths=[e1, e2])
                assert _intro_decision(store, e2)[0] is DecisionStatus.DECIDED  # one other intro chapter: no check yet
                assert len(jm.get_all_jobs()) == 1
                _write(e3, 103)
                run(library_name="E3", priority=2, source="sonarr", file_paths=[e3])
                assert len(jm.get_all_jobs()) == 2
                assert _intro_decision(store, e2)[0] is DecisionStatus.DECIDED
                run(library_name="My season schedule", priority=3, source="schedule", file_paths=[e1, e2, e3])
            assert _intro_decision(store, e2) == (DecisionStatus.NO_EVIDENCE, LONG_INTRO_CHAPTER_REASON, None)
            assert len(jm.get_all_jobs()) == 3

        finally:
            store.close()
