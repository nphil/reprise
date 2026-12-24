"""A webhook creates the jobs its file needs when it arrives: previews and loudness, each only where that feature is on
for the file's library, and neither waits for the other. No Intro & Credits job: Reprise finds intros and credits itself.

A Plex webhook for a library that's off in the app (#422) used to make a preview job that retried "file not found".

Real app, real JobManager (jobs.db), real webhook handlers and restart revival, real loudness job creation. Only the
preview work (``run_processing``) and the loudness runs are stubbed.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from media_preview_generator.job_kinds import JOB_KIND_INTRO_CREDITS, JOB_KIND_LOUDNESS, JOB_KIND_PREVIEWS
from media_preview_generator.web.settings_manager import reset_settings_manager

pytestmark = pytest.mark.journey

EPISODE = "/data/tv/Show (2020)/Season 01/Show (2020) - S01E01.mkv"
EPISODE_2 = "/data/tv/Show (2020)/Season 01/Show (2020) - S01E02.mkv"
MOVIE_4K = "/data/4k/Casino Royale (2006)/Casino Royale (2006).mkv"
UNKNOWN = "/elsewhere/tv/Show (2020)/Season 01/Show (2020) - S01E01.mkv"
TOKEN = "test-token-12345678"


def _server(sid, stype, *, previews=True, markers=True, loudness=False):
    entry = {
        "id": sid,
        "type": stype,
        "name": sid.upper(),
        "enabled": True,
        "url": f"http://{sid}:8096",
        "auth": {"method": "api_key", "api_key": "k"} if stype != "plex" else {"token": "tok"},
        "libraries": [
            {"id": "1", "name": "TV", "remote_paths": ["/data/tv"], "enabled": previews, "kind": "show"},
            {"id": "2", "name": "4K", "remote_paths": ["/data/4k"], "enabled": False, "kind": "movie"},
        ],
        "markers": {"enabled": markers, "library_ids": ["1"] if markers else None},
        "loudness": {"enabled": loudness, "library_ids": None},
    }
    if stype == "plex":
        entry["markers"]["plex"] = {"db_write_confirmed_at": "2026-10-01T00:00:00+00:00"}
    return entry


@pytest.fixture(autouse=True)
def _reset_singletons():
    import media_preview_generator.web.jobs as jobs_mod
    import media_preview_generator.web.webhooks as wh_mod

    def reset():
        reset_settings_manager()
        with jobs_mod._job_lock:
            jobs_mod._job_manager = None
        wh_mod._recent_dispatches.clear()
        wh_mod._pending_batches.clear()
        wh_mod._pending_timers.clear()

    reset()
    yield
    reset()


@pytest.fixture()
def make_app(tmp_path, monkeypatch):
    def build(servers):
        from media_preview_generator.web.app import create_app

        config_dir = tmp_path / "config"
        config_dir.mkdir()
        (config_dir / "settings.json").write_text(
            json.dumps({"setup_complete": True, "webhook_enabled": True, "webhook_delay": 60, "media_servers": servers})
        )
        (config_dir / "auth.json").write_text(json.dumps({"token": TOKEN}))
        monkeypatch.setenv("WEB_AUTH_TOKEN", TOKEN)
        monkeypatch.setenv("CONFIG_DIR", str(config_dir))
        reset_settings_manager()
        flask_app = create_app(config_dir=str(config_dir))
        flask_app.config_dir = str(config_dir)
        return flask_app

    return build


@pytest.fixture()
def previews():
    """Stub the preview work; record what each run was asked to do."""
    runs: list[dict] = []

    def fake_run_processing(config, selected_gpus, **kwargs):
        runs.append({"job_id": kwargs.get("job_id"), "webhook_paths": list(config.webhook_paths or [])})
        return {"outcome": {"generated": len(config.webhook_paths or [])}}

    with patch("media_preview_generator.jobs.orchestrator.run_processing", side_effect=fake_run_processing):
        yield runs


@pytest.fixture(autouse=True)
def feature_runs():
    """Loudness jobs are created and started for real; their runs are out of scope here."""
    with patch("media_preview_generator.loudness.job.run_loudness_job") as loudness:
        yield loudness


def _jobs(kind):
    from media_preview_generator.web.jobs import get_job_manager

    return [j for j in get_job_manager().get_all_jobs() if j.kind == kind]


def _sonarr(path, server_id=None):
    from media_preview_generator.web import webhooks as wh

    with patch.object(wh.threading, "Timer", MagicMock()):
        return wh._schedule_webhook_job("sonarr", "Show S01E01", path, server_id=server_id, early_scan=False)


def _starts_in(job) -> float:
    due = datetime.fromisoformat(job.config["retry_not_before"])
    return (due - datetime.now(UTC)).total_seconds()


class TestPreviewsOffIntroCreditsOn:
    """Plex with Previews off on every library and Intro & Credits on for TV: Reprise does that work, no job here."""

    @pytest.fixture()
    def app(self, make_app):
        return make_app([_server("plex-1", "plex", previews=False)])

    @pytest.mark.parametrize("source", ["sonarr", "radarr", "plex", "recently_added", "custom"])
    def test_a_webhook_tells_reprise_and_makes_no_job(self, app, source, monkeypatch):
        from media_preview_generator.web import webhooks as wh

        nudges = []
        autopilot = SimpleNamespace(nudge=lambda path, delay=0: nudges.append((path, delay)))
        monkeypatch.setattr(
            "media_preview_generator.reprise.service.get_service", lambda: SimpleNamespace(autopilot=autopilot)
        )

        with app.app_context(), patch.object(wh.threading, "Timer", MagicMock()):
            assert wh._schedule_webhook_job(source, "Show S01E01", EPISODE, early_scan=False) is False

        assert nudges == [(EPISODE, 60)]
        assert _jobs(JOB_KIND_PREVIEWS) == []
        assert _jobs(JOB_KIND_INTRO_CREDITS) == []
        assert wh._pending_batches == {}


class TestLibraryOffInTheApp:
    """#422: a Plex webhook for a library that's off in the app (Previews, Intro & Credits and loudness all off)."""

    @pytest.fixture()
    def app(self, make_app):
        return make_app([_server("plex-1", "plex", markers=False)])

    def test_a_plex_webhook_makes_no_job_at_all(self, app):
        from media_preview_generator.web import webhooks as wh

        with app.app_context():
            assert wh._schedule_webhook_job("plex", "Casino Royale", MOVIE_4K, server_id="plex-1") is False
        assert _jobs(JOB_KIND_PREVIEWS) == []
        assert _jobs(JOB_KIND_INTRO_CREDITS) == []
        assert _jobs(JOB_KIND_LOUDNESS) == []
        assert wh._pending_batches == {}

    def test_a_vendor_plex_webhook_with_an_item_id_makes_no_job_at_all(self, app):
        from media_preview_generator.web import webhooks as wh

        with app.app_context():
            job_id = wh.create_vendor_webhook_job(
                source="plex", canonical_path=MOVIE_4K, item_id_by_server={"plex-1": "77"}, server_id="plex-1"
            )
        assert job_id == ""
        assert _jobs(JOB_KIND_PREVIEWS) == []
        assert _jobs(JOB_KIND_INTRO_CREDITS) == []
        assert _jobs(JOB_KIND_LOUDNESS) == []
        assert wh._pending_batches == {}

    def test_the_incoming_route_says_the_file_was_ignored(self, app):
        from media_preview_generator.web.webhook_router import _create_webhook_job

        with app.app_context():
            result = _create_webhook_job(MOVIE_4K, {"plex-1": "77"}, kind="plex")
        assert result["status"] == "ignored"
        assert _jobs(JOB_KIND_PREVIEWS) == []


class TestPreviewsOn:
    @pytest.fixture()
    def app(self, make_app, tmp_path):
        plex_cfg = tmp_path / "plex_cfg"
        (plex_cfg / "Media" / "localhost").mkdir(parents=True)
        plex = _server("plex-1", "plex", loudness=True)
        plex["output"] = {"adapter": "plex_bundle", "plex_config_folder": str(plex_cfg)}
        return make_app([plex, _server("jf-1", "jellyfin")])

    def test_previews_and_loudness_are_queued_together_and_neither_waits(self, app, previews):
        from media_preview_generator.web import webhooks as wh

        with app.app_context():
            assert _sonarr(EPISODE)
            (preview,) = _jobs(JOB_KIND_PREVIEWS)
            (loudness,) = _jobs(JOB_KIND_LOUDNESS)
            assert loudness.config["follows_job_id"] is None
            assert 50 < _starts_in(loudness) <= 60
            (key,) = wh._pending_batches
            wh._execute_webhook_job(key)
        assert previews == [{"job_id": preview.id, "webhook_paths": [EPISODE]}]
        assert _jobs(JOB_KIND_INTRO_CREDITS) == []
        assert len(_jobs(JOB_KIND_LOUDNESS)) == 1

    def test_a_file_no_library_holds_gets_no_job_and_the_log_says_why(self, app):
        from loguru import logger

        lines: list[str] = []
        sink = logger.add(lambda message: lines.append(str(message)), level="INFO")
        try:
            with app.app_context():
                assert _sonarr(UNKNOWN) is False
        finally:
            logger.remove(sink)
        assert _jobs(JOB_KIND_PREVIEWS) == []
        assert _jobs(JOB_KIND_INTRO_CREDITS) == []
        assert _jobs(JOB_KIND_LOUDNESS) == []
        (line,) = [line for line in lines if "ignored — no library on your servers holds" in line]
        assert UNKNOWN in line


class TestABatchStaysOneLoudnessJob:
    """Files a sender reports one at a time join the waiting loudness job, as they'd share a webhook batch."""

    MOVIE_A = "/data/tv/Film A (2020)/Film A (2020).mkv"
    MOVIE_B = "/data/tv/Film B (2021)/Film B (2021).mkv"

    @pytest.fixture()
    def app(self, make_app):
        return make_app([_server("plex-1", "plex", previews=False, loudness=True)])

    def test_a_season_pack_makes_one_loudness_job(self, app):
        with app.app_context():
            assert _sonarr(EPISODE)
            assert _sonarr(EPISODE_2)
        (loudness,) = _jobs(JOB_KIND_LOUDNESS)
        assert loudness.config["file_paths"] == [EPISODE, EPISODE_2]
        assert loudness.library_name == "Plex loudness · 2 files"

    def test_movies_from_one_sender_share_their_job(self, app):
        from media_preview_generator.web import webhooks as wh

        with app.app_context(), patch.object(wh.threading, "Timer", MagicMock()):
            assert wh._schedule_webhook_job("radarr", "Film A", self.MOVIE_A, early_scan=False)
            assert wh._schedule_webhook_job("radarr", "Film B", self.MOVIE_B, early_scan=False)
        (loudness,) = _jobs(JOB_KIND_LOUDNESS)
        assert loudness.config["file_paths"] == [self.MOVIE_A, self.MOVIE_B]

    def test_another_sender_or_pin_gets_its_own_job(self, app):
        from media_preview_generator.web import webhooks as wh

        with app.app_context(), patch.object(wh.threading, "Timer", MagicMock()):
            assert wh._schedule_webhook_job("radarr", "Film A", self.MOVIE_A, early_scan=False)
            assert wh._schedule_webhook_job("custom", "Film B", self.MOVIE_B, early_scan=False)
            film_c = self.MOVIE_B.replace("Film B (2021)", "Film C (2022)")
            assert wh._schedule_webhook_job("radarr", "Film C", film_c, server_id="plex-1", early_scan=False)
        assert len(_jobs(JOB_KIND_LOUDNESS)) == 3

    def test_a_loudness_job_that_has_sealed_its_files_takes_no_more(self, app):
        from media_preview_generator.loudness.job import _seal_files
        from media_preview_generator.web.jobs import get_job_manager

        with app.app_context():
            assert _sonarr(EPISODE)
            (loudness,) = _jobs(JOB_KIND_LOUDNESS)
            sealed = _seal_files(get_job_manager(), loudness.id, dict(loudness.config))
            assert sealed["file_paths"] == [EPISODE]
            assert _sonarr(EPISODE_2)
        assert sorted(len(j.config["file_paths"]) for j in _jobs(JOB_KIND_LOUDNESS)) == [1, 1]
