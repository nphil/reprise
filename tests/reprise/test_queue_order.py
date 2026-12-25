"""Reprise's analyses share the start-up places best work first, and give one back between two episodes when something
better waits."""

import threading
import time

import pytest

from media_preview_generator.reprise import recovery
from media_preview_generator.reprise.service import RepriseService
from media_preview_generator.web import job_gate
from media_preview_generator.web.routes import job_runner
from tests.reprise.test_resume_after_restart import REAL_START, SETTLED, Plant

pytestmark = pytest.mark.real_job_async


@pytest.fixture
def plant(tmp_path, monkeypatch):
    """The restart tests' app, with one start-up place and the real job runner."""
    monkeypatch.setattr(job_gate, "STARTUP_SLOTS", 1)
    job_gate.reset_job_gate()
    plant = Plant(tmp_path, monkeypatch)
    monkeypatch.setattr(job_runner, "_start_job_async", REAL_START)
    monkeypatch.setattr(RepriseService, "_run_refresh", lambda service, job_id, request, pause, **kw: _listed(request))
    plant.hooks = {}
    plant.behaviour = lambda version: plant.hooks.pop(version.id, lambda: "ok")()
    yield plant
    until(lambda: not job_runner._inflight_jobs)
    plant.close()
    job_gate.reset_job_gate()


def _listed(request):
    from media_preview_generator.reprise.service import get_service

    versions = get_service().versions_by_name
    return [versions[name].id for name in request["candidate_paths"]]


def until(condition):
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, "the jobs did not get there"
        time.sleep(0.01)


def new_files(plant, names, *, priority=1, source="autopilot"):
    """A "Reprise: new files" job as any version queues it: it names its files, and lists them when it runs."""
    plant.service.versions_by_name = plant.versions
    request = {"server_id": "server", "library_id": "library", "candidate_paths": list(names)}
    return plant.manager.create_job(
        library_name="Reprise: new files",
        kind="reprise",
        priority=priority,
        config={"library_analysis_request": request, "reprise_owner": "owner", "source": source},
    )


def backfill(plant, names):
    return plant.manager.create_job(
        library_name="Reprise backfill",
        kind="reprise",
        priority=3,
        config={
            "media_version_ids": [plant.versions[name].id for name in names],
            "reprise_owner": "owner",
            "source": "autopilot_backfill",
        },
    )


def owner_job(plant, names):
    job = plant.job([plant.versions[name].id for name in names])
    return plant.manager.update_job_priority(job.id, 1)


def status(plant, job):
    return plant.manager.get_job(job.id).status.value


def start(*jobs):
    for job in jobs:
        job_runner._start_job_async(job.id, dict(job.config))


def waiting():
    return job_gate.get_job_gate().snapshot()[1]


def during(plant, name, action):
    """Run ``action`` while this episode is being analyzed."""

    def hook():
        action()
        return "ok"

    plant.hooks[plant.versions[name].id] = hook


def add(plant, *names):
    for number, name in enumerate(names, start=1):
        plant.add_episode(name, number, changed=1_000 - number)  # the first named is the newest


def test_a_job_gives_its_place_back_between_episodes_and_carries_on_with_the_rest(plant):
    add(plant, "a1", "a2", "a3")
    plant.add_episode("mine", 9)
    first = new_files(plant, ["a1", "a2", "a3"])
    later = []

    def ask():
        later.append(owner_job(plant, ["mine"]))
        start(later[0])
        until(lambda: waiting() == 1)

    during(plant, "a1", ask)
    start(first)
    until(lambda: later and status(plant, first) == status(plant, later[0]) == "completed")

    assert plant.names() == ["a1", "mine", "a2", "a3"]  # the owner's file went first, after the episode in hand
    assert recovery.counts_of(plant.queue(first.id))[recovery.RESULT] == 3


def test_a_job_keeps_its_place_when_nothing_better_waits(plant):
    add(plant, "a1", "a2")
    plant.add_episode("old", 9)
    first = new_files(plant, ["a1", "a2"])
    later = []

    def queue_backlog():
        later.append(backfill(plant, ["old"]))
        start(later[0])
        until(lambda: waiting() == 1)

    during(plant, "a1", queue_backlog)
    plant.manager.requeue_job = lambda *args: pytest.fail("the place was given back")
    start(first)
    until(lambda: later and status(plant, later[0]) == "completed")

    assert plant.names() == ["a1", "a2", "old"]


def test_new_episodes_go_before_replaced_files_and_those_before_the_backlog(plant):
    plant.add_episode("old-file", 1, skips=False, changed=1_000)  # in the backfill: the old backlog
    plant.add_episode("plex-marked", 2, changed=2_500)  # as new as the others, though Plex has skips of its own
    plant.add_episode("gone", 3, skips=False)
    plant.add_episode("upgrade", 3, skips=False, rating_key="rk-3")  # the file that took "gone"'s place
    plant.store.drop_unlisted_media("server", "library", {"rk-3": {("upgrade", "upgrade")}})
    plant.add_episode("new-older", 4, skips=False, changed=2_000)
    plant.add_episode("new-newest", 5, skips=False, changed=3_000)
    plant.add_episode("mine", 6, changed=500)
    jobs = [
        backfill(plant, ["old-file"]),
        new_files(plant, ["plex-marked", "new-older"]),
        new_files(plant, ["upgrade"]),
        new_files(plant, ["new-newest"], priority=3),  # came in a big batch: still new
        owner_job(plant, ["mine"]),
    ]
    gate = job_gate.get_job_gate()
    assert gate.acquire(1, lambda: False)  # hold the one place until every job waits
    start(*jobs)
    until(lambda: waiting() == len(jobs))
    gate.release()
    until(lambda: all(status(plant, job) == "completed" for job in jobs))

    assert plant.names() == ["mine", "new-newest", "plex-marked", "new-older", "upgrade", "old-file"]


def yielded(plant):
    """A two-episode job that waits again after its first one, while an owner's job is analyzing."""
    add(plant, "a1", "a2")
    plant.add_episode("mine", 9)
    first = new_files(plant, ["a1", "a2"])
    go = threading.Event()
    later = []

    def ask():
        later.append(owner_job(plant, ["mine"]))
        start(later[0])
        until(lambda: waiting() == 1)

    during(plant, "a1", ask)
    during(plant, "mine", lambda: go.wait(20))
    start(first)
    until(lambda: len(plant.analyzed) == 2)
    assert status(plant, first) == "pending"
    assert (
        plant.manager.get_job(first.id).progress.current_item == "Queued — waiting for its turn (1 of 2 episodes done)"
    )
    return first, later[0], go


def test_a_job_cancelled_while_it_waits_for_its_turn_is_not_run_again(plant):
    first, mine, go = yielded(plant)
    plant.service.control_job(first.id, "cancel")
    go.set()
    until(lambda: status(plant, mine) == "completed" and not job_runner._inflight_jobs)

    assert status(plant, first) == "cancelled"
    assert plant.names() == ["a1", "mine"]


def test_a_job_paused_while_it_waits_for_its_turn_waits_for_resume(plant):
    first, mine, go = yielded(plant)
    plant.service.control_job(first.id, "pause")
    go.set()
    until(lambda: status(plant, mine) == "completed")
    assert plant.names() == ["a1", "mine"]

    plant.service.control_job(first.id, "resume")
    until(lambda: status(plant, first) == "completed")

    assert plant.names() == ["a1", "mine", "a2"]


def test_a_restart_while_a_job_waits_for_its_turn_loses_nothing(plant):
    ids = plant.add_episodes(3)
    job = plant.job(ids, source="autopilot_backfill")
    asked = iter([False, True])
    plant.manager.start_job(job.id)
    assert plant.service.run_job(job.id, outranked=lambda: next(asked))
    plant.manager.requeue_job(job.id, "Queued")

    assert plant.restart() == [job.id]
    plant.monkeypatch.setattr(job_runner, "_start_job_async", plant.started.append)
    assert plant.service.resume_after_restart(SETTLED) == ([job.id], [])
    plant.run(job.id)

    assert plant.names() == ["ep1", "ep2", "ep3"]
    assert plant.info(job.id)["status"] == "completed"


def test_asking_for_a_file_of_a_waiting_job_takes_only_what_it_has_left(plant):
    ids = plant.add_episodes(3)
    job = plant.job(ids, source="autopilot_backfill")
    asked = iter([False, True])
    plant.manager.start_job(job.id)
    plant.service.run_job(job.id, outranked=lambda: next(asked))
    plant.manager.requeue_job(job.id, "Queued")
    plant.monkeypatch.setattr(job_runner, "_start_job_async", lambda *args: None)

    plant.service.enqueue_analysis([ids[0], ids[1]], principal="owner")

    assert recovery.todo(plant.manager.get_job(job.id).config) == [ids[2]]
