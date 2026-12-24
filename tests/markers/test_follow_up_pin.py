"""Pinned follow-up jobs retain their server scope while generating proposals."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from media_preview_generator.markers import job_runner, triggers
from media_preview_generator.markers.outcomes import FileOutcome, ServerStatus
from media_preview_generator.servers.base import ServerType
from tests.markers import pipeline_helpers, test_job_runner, test_triggers
from tests.markers.fakes import ready_publisher
from tests.markers.pipeline_helpers import CHAPTERS_BOTH, _ctx, _probe, _registry, _run
from tests.markers.test_job_runner import _item as _job_item

# Fixtures shared with the job runner, pipeline and trigger tests.
env = test_job_runner.env
media = pipeline_helpers.media
settings = test_triggers.settings


class TestPipelineScopesProposalsToTheJobPin:
    """The matrix: each vendor pinned, no pin, and a pin to a server with Intro & Credits off."""

    SERVERS = (ServerType.PLEX, ServerType.JELLYFIN, ServerType.EMBY)

    def _publishers(self):
        return {
            "plex-1": ready_publisher(),
            "jellyfin-1": ready_publisher("jellyfin_bridge"),
            "emby-1": ready_publisher("emby_bridge"),
        }

    @pytest.mark.parametrize("stage", ["check", "worker"])
    @pytest.mark.parametrize(
        ("pin", "owners"),
        [
            ("plex-1", ["plex-1"]),
            ("emby-1", ["emby-1"]),
            ("jellyfin-1", ["jellyfin-1"]),
            (None, ["plex-1", "jellyfin-1", "emby-1"]),
        ],
        ids=["plex-pin", "emby-pin", "jellyfin-pin", "no-pin"],
    )
    def test_pin_limits_proposal_owners_without_publishing(self, store, media, pin, owners, stage):
        from media_preview_generator.markers.models import Source

        ctx = _ctx(store, _registry(media, *self.SERVERS))
        ctx.config = SimpleNamespace(server_id_filter=pin)
        publishers = self._publishers()
        out, _ = _run(ctx, media, publishers, probe=_probe(CHAPTERS_BOTH), stage=stage)

        assert [r["server_id"] for r in out.publisher_rows] == owners
        assert {r["status"] for r in out.publisher_rows} == {ServerStatus.SKIPPED.value}
        for pub in publishers.values():
            pub.write.assert_not_called()
        rec = store.get_file(media)
        assert {c.source for c in store.get_evidence(rec.id)} >= {Source.CHAPTERS}
        assert all(store.get_publish_state(rec.id, sid) is None for sid in publishers)

    def test_a_pin_to_a_server_with_markers_off_has_no_owners(self, store, media):
        reg = _registry(media, *self.SERVERS)
        reg.configs_by_id["emby-1"].markers["enabled"] = False
        ctx = _ctx(store, reg)
        ctx.config = SimpleNamespace(server_id_filter="emby-1")
        publishers = self._publishers()

        out, probe = _run(ctx, media, publishers, probe=_probe(CHAPTERS_BOTH))

        assert out.outcome_key == FileOutcome.NO_OWNERS.value
        assert "EMBY-1" in out.message
        assert out.publisher_rows == []
        assert not any(pub.write.called for pub in publishers.values())
        probe.assert_not_called()

    @pytest.mark.parametrize("config", [None, MagicMock(), SimpleNamespace(server_id_filter="")])
    def test_no_usable_pin_includes_every_owner(self, store, media, config):
        # Missing, mock, and empty configurations do not pin the job.
        ctx = _ctx(store, _registry(media, *self.SERVERS))
        ctx.config = config
        out, _ = _run(ctx, media, self._publishers(), probe=_probe(CHAPTERS_BOTH))
        assert [r["server_id"] for r in out.publisher_rows] == ["plex-1", "jellyfin-1", "emby-1"]


class TestCreateJobStoresThePin:
    @pytest.mark.parametrize(("server_id", "stored"), [("emby-1", {"server_id": "emby-1"}), (None, {}), ("", {})])
    def test_server_id_is_stored_only_when_pinned(self, monkeypatch, server_id, stored):
        jm = MagicMock()
        monkeypatch.setattr(triggers, "get_job_manager", lambda: jm)
        with patch.object(triggers, "start_intro_credits_job_async"):
            triggers.create_intro_credits_job(
                library_name="x", priority=2, source="emby", file_paths=["/media/tv/a.mkv"], server_id=server_id
            )
        config = jm.create_job.call_args.kwargs["config"]
        assert {k: v for k, v in config.items() if k == "server_id"} == stored


class TestJobRunnerKeepsThePin:
    def test_the_jobs_pin_is_the_pipelines_publish_scope(self, env):
        env.job.config = {"libraries": [], "file_paths": ["/data/tv/a.mkv"], "source": "emby", "server_id": "emby-1"}
        with patch.object(job_runner, "build_items", return_value=([_job_item()], [], {})):
            job_runner.run_intro_credits_job("j1")
        assert env.build_context.call_args.kwargs["config"] is env.config
        assert env.config.server_id_filter == "emby-1"

    def test_an_unpinned_job_has_no_scope(self, env):
        env.config.server_id_filter = "left-over"
        env.job.config = {"libraries": [], "file_paths": ["/data/tv/a.mkv"], "source": "sonarr"}
        with patch.object(job_runner, "build_items", return_value=([_job_item()], [], {})):
            job_runner.run_intro_credits_job("j1")
        assert env.config.server_id_filter is None
