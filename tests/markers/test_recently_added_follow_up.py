"""The Intro & Credits job that follows a scheduled Recently Added scan treats its files as a server listing.

A file a server listed as recently added that isn't on disk here won't appear by waiting (a path mapping problem, as
for a library listing), and the server has already rescanned it, so it gets no missing-file retry and no later verify:
the preview job doesn't retry such files either. A file a server hasn't indexed everywhere yet still gets its retry.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from media_preview_generator.markers import job_runner, triggers
from tests.markers import test_job_runner
from tests.markers.test_job_runner import NOT_IN_LIBRARY_ROW, _row
from tests.markers.test_job_runner import _item as _job_item

env = test_job_runner.env


@pytest.fixture
def run(env, monkeypatch):
    saved = {"log_level": "INFO", "webhook_retry_count": 3, "webhook_retry_delay": 30}
    env.sm.get.side_effect = lambda key, default=None: saved.get(key, default)
    env.job.library_name = "Intro & Credits · 2 files"
    create = MagicMock(side_effect=lambda **kw: MagicMock(id="later-1", config={}))
    monkeypatch.setattr(triggers, "create_intro_credits_job", create)
    set_cb = MagicMock()
    monkeypatch.setattr(job_runner, "set_file_result_callback", set_cb)
    results: list[tuple] = []

    def during_wait(timeout=None):
        for outcome, rows in results:
            set_cb.call_args_list[0].args[0]("/m/a.mkv", outcome, "", "Lookup", servers=rows)
        return True

    env.tracker.wait.side_effect = during_wait

    def go(source, outcome, rows):
        env.job.config = {"libraries": [], "file_paths": ["/data/tv/a.mkv"], "source": source}
        results.append((outcome, rows))
        with patch.object(job_runner, "build_items", return_value=([_job_item("/m/a.mkv")], [], {})):
            job_runner.run_intro_credits_job("j1")
        return create

    return SimpleNamespace(go=go)


@pytest.mark.parametrize(("source", "later"), [("recently_added", False), ("sonarr", True)])
@pytest.mark.parametrize(
    ("outcome", "rows"),
    [
        ("skipped_file_not_found", []),
        ("markers_published", [_row("markers_written", "2 marker(s)", verify_later=True)]),
    ],
    ids=["missing-from-disk", "replaced"],
)
def test_a_listed_file_gets_no_retry_for_missing_and_no_verify(run, source, later, outcome, rows):
    create = run.go(source, outcome, rows)
    assert create.called is later


def test_a_file_a_server_hasnt_indexed_yet_still_gets_its_retry(run):
    create = run.go("recently_added", "markers_waiting", [NOT_IN_LIBRARY_ROW])
    (call,) = create.call_args_list
    assert call.kwargs["library_name"].startswith("Retry: ")
    assert call.kwargs["source"] == "recently_added"
