"""Create Intro & Credits jobs from the API, webhook batches and schedules."""

from __future__ import annotations

import os
import threading
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from loguru import logger

from ..job_kinds import JOB_KIND_INTRO_CREDITS, JOB_KIND_LOUDNESS
from ..scan_filters import pick_filter_config
from ..servers.base import ServerConfig, ServerType
from ..servers.ownership import webhook_path_candidates
from ..servers.registry import UnsupportedServerTypeError, server_config_from_dict
from ..web.jobs import (
    PRIORITY_HIGH,
    PRIORITY_NORMAL,
    Job,
    JobManager,
    get_job_manager,
    incoming_job_priority,
    is_live_retry_chain,
)
from ..web.settings_manager import get_settings_manager
from .audio.season import season_group, season_videos
from .external_ids import ids_from_path, is_season_folder
from .job_runner import (
    FILES_SEALED,
    MAX_RETRY_FILES,
    WEBHOOK_FILES,
    server_pin,
    start_intro_credits_job_async,
)
from .models import utcnow as _utcnow
from .settings import load_server

# Serialises Inspector re-detect's "is this file already queued?" with the job creation, so a double-click queues one
# job.
_redetect_lock = threading.Lock()
_REDETECT_SOURCE = "inspector"
_SEASON_PUBLISH_SOURCE = "inspector_season"


def markers_enabled_anywhere() -> bool:
    """Whether any enabled server has Intro & Credits turned on (Plex also needs the DB-write confirmation).

    Returns:
        True when at least one enabled server has Intro & Credits on.
    """
    for entry in get_settings_manager().get("media_servers") or []:
        if isinstance(entry, dict) and entry.get("enabled", True):
            if load_server(entry.get("markers"), str(entry.get("type") or "").lower()).enabled:
                return True
    return False


def _server_configs() -> list[ServerConfig]:
    configs = []
    for entry in get_settings_manager().get("media_servers") or []:
        if not isinstance(entry, dict):
            continue
        try:
            configs.append(server_config_from_dict(entry))
        except UnsupportedServerTypeError:
            continue
    return configs


def _local_candidates(path: str, configs: list[ServerConfig]) -> set[str]:
    # The candidates orchestrator._resolve_webhook_path_to_canonical tries, without its on-disk check.
    return set(webhook_path_candidates(path, configs))


def create_intro_credits_job(
    *,
    library_name: str,
    priority: int,
    source: str,
    libraries: list[dict] | None = None,
    file_paths: list[str] | None = None,
    follows_job_id: str | None = None,
    parent_schedule_id: str = "",
    force: bool = False,
    item_id_hints: dict[str, dict[str, str]] | None = None,
    retry_attempt: int = 0,
    retry_delay_s: int = 0,
    verify: bool = False,
    verify_chain: bool = False,
    chain_attempt: int = 0,
    reconcile: bool = False,
    parent_job_id: str | None = None,
    max_retries: int = 0,
    server_id: str | None = None,
    scan_filters: dict | None = None,
) -> Job:
    """Create and start an Intro & Credits job.

    Args:
        library_name: Job title shown in the queue.
        priority: 1 high, 2 normal, 3 low.
        source: What created it (``manual``, ``schedule``, a webhook source).
        libraries: ``[{"server_id", "library_id"}]`` to enumerate; empty with no ``file_paths`` = every library
            that Intro & Credits goes to.
        file_paths: Explicit files or folders instead of libraries.
        follows_job_id: The Recently Added preview job whose files these are, shown as its companion; never waited for.
        parent_schedule_id: Schedule that created it.
        force: Re-detect files already done.
        item_id_hints: ``{path: {server_id: item_id}}`` from vendor webhooks.
        retry_attempt: For a retry of files a server hadn't indexed yet or that weren't on disk yet: which retry this
            is (1-based).
        retry_delay_s: Seconds to wait before it takes a slot: a retry's or a verify job's delay, or a webhook's.
        verify: A later check of files published after they were replaced (``job_runner._queue_verify``).
        verify_chain: For a retry that follows a verify job (directly or through other retries): it queues no verify.
        chain_attempt: For a verify job: the retries its chain already used, so a retry it queues goes on counting.
        reconcile: Check servers: list the files of drifted published items instead of libraries or paths
            (``reconcile.find_drift``).
        parent_job_id: For a retry: the job whose retry chain it belongs to. The retry is hidden from the queue like
            a preview retry (``is_retry``); that job's row shows it.
        max_retries: For a retry: the retry count in force (the row's "Retry N/M").
        server_id: Publish to this server only (``job_runner.server_pin``): the webhook's or scan's pin, as
            ``jobs.worker.resolve_per_item_pin`` resolved it, or of the job whose retry or check it is. None = every
            server with Intro & Credits on.
        scan_filters: Scan-filter keys (``scan_filters.FILTER_CONFIG_KEYS``) limiting which library files are listed;
            other keys are ignored. Not used with ``file_paths``.

    Returns:
        The created job.
    """
    config: dict[str, Any] = {
        **pick_filter_config(scan_filters),
        "kind": JOB_KIND_INTRO_CREDITS,
        "source": source,
        "libraries": list(libraries or []),
        "file_paths": list(file_paths or []),
        "follows_job_id": follows_job_id,
        "force": bool(force),
        "webhook_item_id_hints": dict(item_id_hints or {}),
    }
    if verify:
        config["verify"] = True
    if reconcile:
        config["reconcile"] = True
    if server_id:
        config["server_id"] = server_id
    if chain_attempt:
        config["chain_attempt"] = int(chain_attempt)
    if verify_chain:
        config["verify_chain"] = True
    if retry_attempt:
        config["retry_attempt"] = int(retry_attempt)
    if retry_attempt or verify or retry_delay_s:
        # The due time (not just the delay) is stored so a job revived after a restart doesn't wait again in full.
        config["retry_delay"] = int(retry_delay_s)
        config["retry_not_before"] = (_utcnow() + timedelta(seconds=int(retry_delay_s))).isoformat()
    if parent_job_id:
        config.update(is_retry=True, parent_job_id=parent_job_id, max_retries=int(max_retries))
    jm = get_job_manager()
    job = jm.create_job(
        library_name=library_name,
        config=config,
        priority=priority,
        kind=JOB_KIND_INTRO_CREDITS,
        parent_schedule_id=parent_schedule_id,
    )
    start_intro_credits_job_async(job.id)
    logger.info("Created Intro & Credits job {} ({}, source={})", job.id[:8], library_name, source)
    return job


def submit_webhook_jobs(*, paths: list[str], source: str, pin: str | None, delay_s: int = 0) -> list[str]:
    """Queue a webhook's Plex loudness job, where that feature is on for the files.

    The webhook calls this when it arrives, beside its preview job (queued only when Previews is on for the files):
    neither waits for the other. It starts ``delay_s`` later, so the servers can add the files first. No Intro & Credits
    job is queued: Reprise finds intros and credits itself. Never raises.

    Args:
        paths: The webhook's file paths.
        source: Webhook source (``sonarr``, ``plex``…).
        pin: The server the webhook is pinned to; None when it isn't.
        delay_s: The webhook delay in seconds.

    Returns:
        The ids of the jobs queued or joined.
    """
    return _submit_loudness_follow_up(None, paths, source, pin, delay_s=delay_s)


def _submit_loudness_follow_up(
    preview_job_id: str | None,
    paths: list[str],
    source: str,
    pin: str | None,
    *,
    delay_s: int = 0,
) -> list[str]:
    """Queue Plex loudness for a webhook's files, or for eligible files enumerated by a preview run. Never raises.

    Returns:
        The id of the loudness job queued, as a list; empty when nothing was queued.

    The job starts as soon as a loudness worker is free; it doesn't wait for the preview job. A file
    Plex hasn't added yet comes back "Not in Plex yet" and is retried.
    """
    try:
        from ..loudness.job import WEBHOOK_JOIN_LOCK, create_loudness_job
        from ..loudness.settings import loudness_enabled_anywhere, loudness_matches

        configs = _server_configs()
        if not paths or not loudness_enabled_anywhere(configs):
            return []
        # A known non-Plex originator can ask enabled Plex owners. A Plex pin never grants another server access.
        if pin is not None:
            pinned = next((cfg for cfg in configs if cfg.id == pin), None)
            if pinned is None:
                return []
            if pinned.type is ServerType.PLEX:
                if not loudness_enabled_anywhere([pinned]):
                    return []
            else:
                pin = None
        jm = get_job_manager()
        eligible = [cfg for cfg in configs if pin in (None, cfg.id)]
        paths = list(
            dict.fromkeys(
                path
                for path in paths
                if any(loudness_matches(candidate, eligible) for candidate in _local_candidates(path, configs))
            )
        )
        if not paths:
            return []
        with WEBHOOK_JOIN_LOCK:
            return _queue_loudness_paths(
                jm, configs, preview_job_id, paths, source, pin, create_loudness_job, delay_s=delay_s
            )
    except Exception as exc:
        origin = f"preview job {preview_job_id[:8]}" if preview_job_id else f"a {source} webhook"
        logger.warning("Couldn't queue the Plex loudness job for {}: {}", origin, exc)
        return []


def _queue_loudness_paths(
    jm: JobManager,
    configs: list[ServerConfig],
    preview_job_id: str | None,
    paths: list[str],
    source: str,
    pin: str | None,
    create_job: Callable[..., Job],
    *,
    delay_s: int = 0,
) -> list[str]:
    """Persist one loudness job, deduplicating only a preview's own work under the creation lock.

    A webhook's files (no preview job) join a waiting loudness job from the same sender with the same pin instead,
    as they'd share a webhook batch.

    Returns:
        The new or joined job's id as a list; empty when this preview's earlier follow-ups already list every file.
    """
    from ..loudness.inputs import read_file_paths

    if not preview_job_id:
        joined = _join_waiting_loudness(jm, configs, paths, source, pin)
        if joined:
            return [joined]

    queued: set[str] = set()
    for earlier in jm.get_all_jobs() if preview_job_id else []:
        cfg = earlier.config or {}
        # Jobs queued before loudness stopped waiting list the preview in follows_job_ids instead.
        origins = [cfg.get("follows_job_id"), *(cfg.get("follows_job_ids") or [])]
        if earlier.kind == JOB_KIND_LOUDNESS and preview_job_id in origins and server_pin(cfg) in (None, pin):
            for path in read_file_paths(jm.config_dir, cfg):
                queued |= _local_candidates(path, configs)
    rest = [path for path in paths if not (_local_candidates(path, configs) & queued)]
    if not rest:
        return []
    preview = jm.get_job(preview_job_id) if preview_job_id else None
    if len(rest) == len(paths) and preview is not None and preview.library_name:
        name = f"Plex loudness · {preview.library_name}"
    elif len(rest) == 1:
        name = f"Plex loudness · {os.path.basename(rest[0])}"
    else:
        name = f"Plex loudness · {len(rest)} files"
    job = create_job(
        library_name=name,
        priority=max(PRIORITY_NORMAL, preview.priority if preview is not None else incoming_job_priority()),
        source=source,
        file_paths=rest,
        follows_job_id=preview_job_id,
        server_id=pin,
        retry_delay_s=delay_s,
        **({} if preview_job_id else {"webhook_files": True}),
    )
    return [job.id]


def _join_waiting_loudness(
    jm: JobManager, configs: list[ServerConfig], paths: list[str], source: str, pin: str | None
) -> str | None:
    """Add a webhook's files to a waiting loudness job from the same sender with the same pin.

    Call under ``loudness.job.WEBHOOK_JOIN_LOCK``, which the runner holds to seal its files.

    Returns:
        The id of the job that now lists the files; None when no waiting job could take them.
    """
    for job in jm.get_pending_jobs():
        cfg = job.config or {}
        if job.kind != JOB_KIND_LOUDNESS or job.started_at is not None or not cfg.get(WEBHOOK_FILES):
            continue
        if cfg.get(FILES_SEALED) or cfg.get("retry_attempt") or cfg.get("file_paths_ref") is not None:
            continue
        if cfg.get("source") != source or server_pin(cfg) != pin:
            continue
        listed = list(cfg.get("file_paths") or [])
        covered = {candidate for path in listed for candidate in _local_candidates(path, configs)}
        new = [path for path in paths if not (_local_candidates(path, configs) & covered)]
        if len(listed) + len(new) > MAX_RETRY_FILES:
            continue
        if new:
            if not jm.update_job_config_if_pending(job.id, {**cfg, "file_paths": listed + new}):
                continue
            jm.update_job_library_name(job.id, f"Plex loudness · {len(listed) + len(new)} files")
        return job.id
    return None


def submit_redetect(path: str) -> str:
    """Queue an Inspector re-detect for one file: a forced single-file job at HIGH that asks every source again.

    While this file's previous re-detect is still queued or running, that job is returned instead: a second forced
    job would spend the online sources' budget twice and hold a HIGH slot that incoming webhook previews need.

    Args:
        path: The file's local path, already validated by the caller.

    Returns:
        The id of the new or the reused job.
    """
    jm = get_job_manager()
    with _redetect_lock:
        for job in [*jm.get_pending_jobs(), *jm.get_running_jobs()]:
            cfg = job.config or {}
            if (
                job.kind == JOB_KIND_INTRO_CREDITS
                and cfg.get("source") == _REDETECT_SOURCE
                and cfg.get("force")
                and list(cfg.get("file_paths") or []) == [path]
                # A job only counting down to its retry has done its forced run; its retry forces nothing.
                and not is_live_retry_chain(cfg)
            ):
                logger.info("Re-detect for {} is already queued as job {}", os.path.basename(path), job.id[:8])
                return job.id
        job = create_intro_credits_job(
            library_name=f"Intro & Credits: {os.path.basename(path)}",
            priority=PRIORITY_HIGH,
            source=_REDETECT_SOURCE,
            file_paths=[path],
            force=True,
        )
    return job.id


def submit_publish_retry(path: str) -> str:
    """Queue the job that delivers an Inspector save to the servers its publish didn't write.

    The save's own publish is bounded to answer the page quickly: a server whose row came back waiting or failed (the
    file busy in a running job, the deadline, a busy Plex database, a server down or not indexed yet) gets it from
    this job instead. It is a single-file HIGH job, not forced: it publishes the saved markers and asks no source
    again; its retry chain takes a server that hasn't indexed the file yet, as any job's does. A job for the file
    that hasn't started yet (an earlier one of these, or a queued re-detect) reads the saved markers when it runs, so
    that job is returned instead. A running one isn't: it decided from the markers as they were before the save.

    Args:
        path: The file's local path, already validated by the caller.

    Returns:
        The id of the new or the reused job.
    """
    jm = get_job_manager()
    with _redetect_lock:
        for job in jm.get_pending_jobs():
            cfg = job.config or {}
            if (
                job.kind == JOB_KIND_INTRO_CREDITS
                and job.started_at is None
                and cfg.get("source") == _REDETECT_SOURCE
                and list(cfg.get("file_paths") or []) == [path]
                # A retry counting down to its due time could be an hour away.
                and not cfg.get("retry_not_before")
                and not is_live_retry_chain(cfg)
            ):
                logger.info("Intro & Credits for {} is already queued as job {}", os.path.basename(path), job.id[:8])
                return job.id
        job = create_intro_credits_job(
            library_name=f"Intro & Credits: {os.path.basename(path)}",
            priority=PRIORITY_HIGH,
            source=_REDETECT_SOURCE,
            file_paths=[path],
        )
    return job.id


def _season_job_name(episode: str, folder: str) -> str:
    """The job title: the show and the parsed season, so two seasons of one flat show folder read apart."""
    show_folder = os.path.dirname(folder) if is_season_folder(os.path.basename(folder)) else folder
    show = os.path.basename(show_folder)
    season = ids_from_path(episode).season
    if season is None:
        return f"Intro & Credits: {show}"
    return f"Intro & Credits: {show} · {'Specials' if season == 0 else f'Season {season}'}"


def submit_season_publish(episode: str) -> str:
    """Queue the Season view's "Publish": a NORMAL-priority, not forced job over the episodes of an episode's season group.

    The group is the one the Season view lists (``season_group``: the same show's season folders on every disk of the
    library, the same season number, at most the 40 nearest), so a flat folder holding several seasons sends only this
    season. Jobs publish every decided marker, so decided episodes go to every server that doesn't show them yet and
    undecided ones are checked again. While a Publish of exactly these episodes is still queued or running, that job is returned instead.

    Args:
        episode: The local path of any episode of the season, already validated by the caller.

    Returns:
        The id of the new or the reused job.
    """
    group = season_group(episode, season_videos(episode, _server_configs()))
    episodes = list(group.episodes)
    jm = get_job_manager()
    # Shared with re-detect: a double-click on either Inspector button queues one job.
    with _redetect_lock:
        for job in [*jm.get_pending_jobs(), *jm.get_running_jobs()]:
            cfg = job.config or {}
            if (
                job.kind == JOB_KIND_INTRO_CREDITS
                and cfg.get("source") == _SEASON_PUBLISH_SOURCE
                and sorted(cfg.get("file_paths") or []) == episodes
                # A job only counting down to its retry has published; its retry lists only the files still waiting.
                and not is_live_retry_chain(cfg)
            ):
                logger.info("Publish for {} is already queued as job {}", os.path.basename(group.folder), job.id[:8])
                return job.id
        job = create_intro_credits_job(
            library_name=_season_job_name(episode, group.folder),
            priority=PRIORITY_NORMAL,
            source=_SEASON_PUBLISH_SOURCE,
            file_paths=episodes,
        )
    return job.id
