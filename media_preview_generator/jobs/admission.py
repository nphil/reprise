"""Stable entry ordering for runnable jobs, without reserving worker slots.

Every job waits in one line, ordered by priority, then rank, then age. Rank 0 is what someone asked for. Reprise's own
automatic jobs rank behind it, by the next episode they would analyze (``reprise.recovery``):

1. ``UNREAD`` - a new-files job that has not looked at its files yet (the app does not know what is new until it has),
   newest job first;
2. ``NEW`` - a file of an episode Reprise never knew before and has not analyzed, newest file first;
3. ``RECHECK`` - a file that replaced an earlier one of its episode;
4. ``BACKLOG`` - the old backlog: backfill, second looks, files that were tried before.

An unread or new job takes the priority new files are imported at, whatever batch it came in; a re-check is at least
normal and never above that; the backlog never above that. A Reprise analysis asks between two episodes whether another
job now goes ahead of it (``JobGate.outranked``).

Old work cannot wait for ever: the files that go ahead of it arrive a few a day and each leaves its class once analyzed,
and a re-check happens once per replaced file. Within those two classes it is first come, first served.
"""

from __future__ import annotations

from datetime import UTC, datetime

from ..job_kinds import JOB_KIND_PREVIEWS
from ..reprise import recovery


def _future(raw: object) -> bool:
    try:
        due = datetime.fromisoformat(raw) if isinstance(raw, str) else None
    except ValueError:
        return False
    if due is None:
        return False
    if due.tzinfo is None:
        due = due.replace(tzinfo=UTC)
    return due > datetime.now(UTC)


def _policy(manager, job_id: str, preflight_complete: bool) -> tuple | None:
    from ..web.jobs import JobStatus
    from ..web.settings_manager import get_settings_manager

    job = manager.get_job(job_id)
    if job is None or job.status not in (JobStatus.PENDING, JobStatus.RUNNING):
        return None
    priority, *turn = _turn(job)
    cfg = job.config or {}
    if (
        cfg.get("is_retry_chain")
        or job.paused
        or manager.is_pause_requested(job_id)
        or manager.is_cancellation_requested(job_id)
        or get_settings_manager().processing_paused
    ):
        return priority, False, *turn
    if preflight_complete:
        return priority, True, *turn
    if not cfg.get("force_fire_now"):
        deadline = cfg.get("retry_not_before")
        if job.kind == JOB_KIND_PREVIEWS and cfg.get("is_retry"):
            deadline = cfg.get("scheduled_at")
            if not deadline and not cfg.get("parked_checkpoint"):
                return priority, False, *turn
        if _future(deadline) or _future(job.progress.retry_eta) or _future(cfg.get("webhook_fire_at")):
            return priority, False, *turn
    return priority, True, *turn


def _turn(job) -> tuple[int, int, object]:
    """``(priority, rank, sort)``: where the job stands in line now (see the module docstring)."""
    config = job.config or {}
    if job.kind != "reprise":
        return job.priority, 0, job.created_at or ""
    from ..reprise.service import AUTOPILOT_BACKFILL_SOURCE, AUTOPILOT_SOURCES
    from ..web.jobs import PRIORITY_NORMAL, incoming_job_priority

    source = config.get("source")
    if source not in AUTOPILOT_SOURCES:
        return job.priority, 0, job.created_at or ""
    place = (recovery.BACKLOG, 0) if source == AUTOPILOT_BACKFILL_SOURCE else recovery.next_place(config)
    incoming = incoming_job_priority()
    if place is None:
        created = datetime.fromisoformat(job.created_at)
        return min(job.priority, incoming), recovery.UNREAD, -created.timestamp()
    rank, changed_ns = place
    if rank == recovery.NEW:
        return min(job.priority, incoming), rank, -changed_ns
    if rank == recovery.RECHECK:
        return max(incoming, min(job.priority, PRIORITY_NORMAL)), rank, job.created_at or ""
    return max(job.priority, incoming), rank, job.created_at or ""


def prepare_admissions(manager, jobs) -> None:
    """Register the whole recovered batch before any of its threads can race."""
    from ..web.job_gate import get_job_gate
    from ..web.jobs import JobStatus

    gate = get_job_gate()
    for job in jobs:
        if job.status not in (JobStatus.PENDING, JobStatus.RUNNING) or (job.config or {}).get("is_retry_chain"):
            continue

        def policy(completed: bool, job_id: str = job.id) -> tuple | None:
            return _policy(manager, job_id, completed)

        priority, rank, sort = _turn(job)
        gate.register_request(
            job.id,
            created_at=job.created_at or "",
            priority=priority,
            kind=JOB_KIND_PREVIEWS if job.kind == "reprise" else job.kind,
            policy=policy,
            rank=rank,
            sort=sort,
        )


def claim_admission(manager, job_id: str, *, job=None) -> object | None:
    """Called only by an async runner that already owns the in-flight claim."""
    from ..web.job_gate import get_job_gate

    if job is None:
        job = manager.get_job(job_id)
    if job is not None:
        prepare_admissions(manager, [job])
    return get_job_gate().claim_request(job_id)


def finish_admission(job_id: str, owner: object | None) -> None:
    from ..web.job_gate import get_job_gate

    get_job_gate().finish_request(job_id, owner)
