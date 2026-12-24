"""Reprise's own automatic work: it notices new and changed files, works through the rest of the library in the
background, sends sure matches to Plex and raises phone alerts.

One scheduled job inside the app calls :meth:`Autopilot.tick` every minute (``web/scheduler.py``). There is no extra
thread, cron entry or outside script, and nothing here needs an AI session. Each pass does, in this order:

* **Look for new files** (every 30 minutes, or soon after a Sonarr/Radarr webhook): Plex's own listing is compared with
  what Reprise has read, and only files that are new or changed are queued, at the priority of any new import. A file
  already queued, or already analysed and unchanged, is left alone. Plex is only read.
* **Backfill** (low priority, when nothing of its own is running): the rest of the library is analysed a few episodes
  at a time, most-watched shows first, specials and films last.
* **Send sure matches to Plex** (``autosend``): see that module for the exact rules.
* **Watch for problems**: Plex unreachable, a full disk, episodes set aside, a job paused, a failed Plex backup. Each
  is one alert, never one per file, with a plain "fixed" follow-up. An analysis whose progress has not moved for
  ``STALL_S`` (time spent paused or waiting for a worker does not count) is stopped and says why in its log, so its
  place goes to the next job. (Among jobs of the same priority, one someone asked for runs before Reprise's own
  automatic ones: ``jobs.admission``.)
* **Check Plex's credits skips for story** (one at a time, only while nobody is watching and processing is not
  paused): a credits skip that covers a scene of the story is listed in To approve (``storyunder``). Plex is only read.
"""

from __future__ import annotations

import os
import shutil
import threading
import time

from loguru import logger

from ..shutdown import is_shutting_down
from . import autosend, consensus, creditveto, recovery
from .alerts import Alerts
from .autosend import AutoSender, LocalModelSender, QueuedSender, RefineSender, TalkSender, label_of
from .autostate import AutopilotState, Concerns
from .examine import SelfReliance
from .learning import Learner
from .nudges import ACTION_KEEP_OFF, Notifier
from .playback import (
    MAX_RESUME_MINUTES,
    POLL_MODES,
    PlaybackPause,
)
from .playback import (
    SETTING_ENABLED as SETTING_PAUSE_WATCHING,
)
from .playback import (
    SETTING_MODE as SETTING_PAUSE_MODE,
)
from .playback import (
    SETTING_RESUME_MINUTES as SETTING_PAUSE_MINUTES,
)
from .queuewatch import QueueWatch
from .service import AUTOPILOT_BACKFILL_SOURCE, AUTOPILOT_SOURCES
from .shadow import PROMOTE_AFTER_S, SAME_SEGMENT, SHOW_PATTERN, Shadow
from .storyunder import StoryUnder

SETTING_AUTO_SEND = "reprise_auto_send"
SETTING_BACKFILL = "reprise_backfill"
SETTING_ALERTS = "reprise_alerts_enabled"
SETTING_ANALYSE_FIRST = "reprise_analyse_first"
STATE_ANIME = "anime_shows"  # the show keys Plex itself labels with the genre Anime
ANALYSE_FIRST_LIMIT = 500
SHOW_KEY_LIMIT = 64
SETTING_AUTO_SEND_ENDINGS = "reprise_auto_send_endings"
SETTING_AUTO_SEND_INTROS = "reprise_auto_send_intros"
SETTINGS = {
    "auto_send": SETTING_AUTO_SEND,
    "backfill": SETTING_BACKFILL,
    "alerts": SETTING_ALERTS,
    "pause_while_watching": SETTING_PAUSE_WATCHING,
}
# The two choices that go with the pause-while-watching switch: which playback counts, and the wait before resuming.
CHOICES = {
    "pause_mode": SETTING_PAUSE_MODE,
    "pause_resume_minutes": SETTING_PAUSE_MINUTES,
    "analyse_first_shows": SETTING_ANALYSE_FIRST,
}
# The switches that are off until the owner turns them on. The intro one is offered only while
# ``autosend.INTRO_AUTOSEND_SAFE`` is true (see ``offered``).
OFF_BY_DEFAULT = {"auto_send_endings": SETTING_AUTO_SEND_ENDINGS, "auto_send_intros": SETTING_AUTO_SEND_INTROS}


def choice_ok(name, value):
    """Whether ``value`` is allowed for the choice ``name`` (one of ``CHOICES``)."""
    if name == "pause_mode":
        return isinstance(value, str) and value in POLL_MODES
    if name == "analyse_first_shows":
        return (
            isinstance(value, list)
            and len(value) <= ANALYSE_FIRST_LIMIT
            and all(isinstance(key, str) and key.isdecimal() and len(key) <= SHOW_KEY_LIMIT for key in value)
        )
    return type(value) is int and 0 <= value <= MAX_RESUME_MINUTES


def offered():
    """``{name: setting key}`` of every switch the owner can see and change right now."""
    found = {**SETTINGS, "auto_send_endings": SETTING_AUTO_SEND_ENDINGS}
    if autosend.INTRO_AUTOSEND_SAFE:
        found["auto_send_intros"] = SETTING_AUTO_SEND_INTROS
    return found


RECONCILE_EVERY_S = 30 * 60  # the safety net that finds what a webhook missed
GONE_AFTER_S = 6 * 3600  # what Plex has not listed for this long is gone, not away with a drive for a moment
HEALTH_EVERY_S = 5 * 60
NUDGE_WAIT_S = 60  # a webhook is followed by a look at Plex after this long (Plex needs a moment to scan the file)
NUDGE_RETRY_S = 120
NUDGE_TRIES = 6
NUDGE_LIMIT = 500
NUDGE_DELAY_CAP_S = 300
FILES_PER_JOB = 10  # new files are queued in small jobs so one bad file costs little
LARGE_BATCH = 50  # more new files than this at once is a backlog, not an import
BACKLOG_FILES_PER_JOB = 50
BACKLOG_JOBS_PER_PASS = 4
BACKLOG_JOBS_ACTIVE = 8  # no more backlog jobs while this many of Reprise's own are waiting
SUSPECT_JOBS_PER_PASS = 5
PART_BACKOFF_S = (30 * 60, 2 * 3600, 8 * 3600)  # the wait after a file was queued once, twice, three times
PART_TRIES = len(PART_BACKOFF_S) + 1
BACKFILL_JOB_SIZE = 5
BACKFILL_BACKOFF_S = (3600, 6 * 3600)
BACKFILL_TRIES = len(BACKFILL_BACKOFF_S) + 1
# The second look with the cross-check rules at episodes analysed before (only the shows analysed first): it analyses
# nothing again, so a job takes many files, and a file that keeps failing is given up on after a few tries.
CROSS_CHECK_JOB_SIZE = 40
CROSS_CHECK_TRIES = 3
PLEX_DOWN_ALERT_S = 3600
LOW_DISK_BYTES = 2 * 1024**3
DISK_OK_BYTES = 3 * 1024**3
ASIDE_QUIET_S = 120  # a job's set-aside episodes are reported once nothing more was set aside for this long
STALL_S = 3 * 3600  # a running analysis whose progress has not moved for this long is stuck, not slow
KEEP_TRIES_S = 30 * 86400
FINAL_STATES = ("completed", "failed", "cancelled")
LIBRARY_KINDS = ("movie", "episode", "show", None)  # music and photo libraries are never read


def _flag(raw):
    return raw if isinstance(raw, bool) else str(raw).strip().lower() in ("true", "1", "yes")


def _iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


def _count(value):
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _why(exc):
    """What went wrong, for the log: an error's words only when Reprise wrote them (a network error can carry an
    address), otherwise just its kind."""
    return str(exc) if isinstance(exc, ValueError) else type(exc).__name__


def _same_size(path, size):
    try:
        return os.stat(path).st_size == size
    except OSError:
        return False


def _is_first(row, first):
    """Whether this file is an episode (not a special) of a show that is analysed first."""
    meta = row["metadata"]
    return meta.get("kind") != "movie" and meta.get("season") != 0 and str(meta.get("show_key")) in first


def backfill_order(rows, plays, first=frozenset(), benefit=None):
    """The unanalysed files in the order the backfill should take them.

    The episodes of the shows in ``first`` (show keys the owner asked to analyse first, and the ones Plex labels anime)
    come before everything else, specials excepted. Within that group, and within the rest, files with no result at
    all (or a failed one) come before upgrades (files whose older result stands until the new method re-analyses
    them: ``row["upgrade"]``), and upgrades of the shows ``benefit`` scores (``store.upgrade_benefit``, a show key to
    its score) come before the other upgrades, the highest score first. Then: most-watched shows first (then the most
    recently watched, then A to Z), a show's episodes in season and episode order; then films; then specials
    (season 0). ``rows`` are ``store.unanalyzed()`` entries and ``plays`` is
    ``{(server id, library id, show key): (plays, last viewed)}``."""
    benefit = benefit or {}

    def rank(row):
        meta = row["metadata"]
        title = str(meta.get("show_title") or meta.get("title") or "").lower()
        if meta.get("kind") == "movie":
            return (1, 0, 0, 0, 0, title, "", False, 0, False, 0)
        season, episode = meta.get("season"), meta.get("episode")
        season, episode = (season if isinstance(season, int) else None), (episode if isinstance(episode, int) else None)
        show = str(meta.get("show_key"))
        played, viewed = plays.get((row["server_id"], str(meta.get("library_id")), show), (0, 0))
        score = benefit.get(show, 0) if row.get("upgrade") else 0
        return (
            2 if season == 0 else -1 if _is_first(row, first) else 0,
            0 if not row.get("upgrade") else 1 if score else 2,
            -score,
            -played,
            -viewed,
            title,
            show,
            season is None,
            season or 0,
            episode is None,
            episode or 0,
        )

    return sorted(rows, key=rank)


class Autopilot:
    """The automatic work of one Reprise service. Built once by the app (``build``) and ticked by the scheduler."""

    def __init__(self, service, alerts, *, config_dir, clock=time.time, backup=None):
        self.service, self.alerts, self.config_dir = service, alerts, config_dir
        self._clock = clock
        self.state = AutopilotState(service.store)
        self.concerns = Concerns(alerts, self.state)
        self.sender = AutoSender(
            service,
            self.concerns,
            self.state,
            config_dir=config_dir,
            enabled=lambda: self._on(SETTING_AUTO_SEND),
            clock=clock,
            backup=backup,
            hold=lambda: self.playback.send_hold(),
            defer=lambda: self.local_sender.offered(),
        )
        self.local_sender = LocalModelSender(
            service,
            self.concerns,
            self.state,
            config_dir=config_dir,
            kinds=self._local_kinds,
            clock=clock,
            backup=backup,
            hold=lambda: self.playback.send_hold(),
        )
        self.refine_sender = RefineSender(
            service,
            self.concerns,
            self.state,
            config_dir=config_dir,
            kinds=self._local_kinds,
            acting=lambda: self.shadow.acting(SAME_SEGMENT),
            record=lambda: self.shadow,
            clock=clock,
            backup=backup,
            hold=lambda: self.playback.send_hold(),
        )
        self.queued_sender = QueuedSender(
            service,
            self.concerns,
            self.state,
            config_dir=config_dir,
            clock=clock,
            backup=backup,
            hold=lambda: self.playback.send_hold(),
        )
        self.notifier = Notifier(service, alerts, clock=clock)
        self.playback = PlaybackPause(service, clock=clock)
        self.learner = service.learner = Learner(
            service, self.state, clock=clock, hold=lambda: self.playback.send_hold()
        )
        self.queue_watch = QueueWatch(
            service, self.concerns, self.state, clock=clock, hold=lambda: self.playback.send_hold()
        )
        self.shadow = Shadow(service, clock=clock)
        self.selfreliance = service.selfreliance = SelfReliance(
            service,
            self.state,
            self.shadow,
            clock=clock,
            hold=lambda: self.playback.send_hold(),
            paused=self._processing_paused,
            tell=self._tell_ready,
            warn=self._warn_off,
            warn_pattern=self._warn_pattern,
        )
        self.talk_sender = TalkSender(
            service,
            self.concerns,
            self.state,
            config_dir=config_dir,
            kinds=self._local_kinds,
            others=(self.sender, self.local_sender, self.refine_sender),
            clock=clock,
            backup=backup,
            hold=lambda: self.playback.send_hold(),
        )
        for sender in (self.sender, self.local_sender, self.refine_sender, self.talk_sender):
            sender.before_send = self.selfreliance.before_send
            sender.talk = self.selfreliance.talk
            sender.plex_kinds = self.local_sender.offered
        self.learner.voided = self.shadow.voided
        self.learner.patterns_on = lambda: self.shadow.acting(SHOW_PATTERN)
        self.story_under = StoryUnder(
            service, clock=clock, hold=lambda: self.playback.send_hold(), paused=self._processing_paused
        )
        self.notifier.on(ACTION_KEEP_OFF, self._keep_off)
        creditveto.install(self.selfreliance.text_start)
        self._nudges = {}
        self._moving = {}  # running job id -> (what its progress showed last, when that last changed)
        self._nudge_lock = threading.Lock()
        self._note_lock = threading.Lock()
        self._tick_lock = threading.Lock()  # one pass at a time
        self._first_pass = True

    # ── what the owner sees and changes ───────────────────────────────────────────────────────────────────────────

    def _on(self, setting, default=True):
        return _flag(self.service._setting(setting, default))

    def _local_kinds(self):
        """What the owner lets Reprise send from the local vision model by itself: ``("credits",)``, plus ``"intro"``
        when that switch is offered and on."""
        kinds = ["credits"] if self._on(SETTING_AUTO_SEND_ENDINGS, False) else []
        if autosend.INTRO_AUTOSEND_SAFE and self._on(SETTING_AUTO_SEND_INTROS, False):
            kinds.append("intro")
        return tuple(kinds)

    def settings(self):
        """The switches the owner can change: ``{"auto_send", "backfill", "alerts", "pause_while_watching"}`` (on until
        turned off) and ``"auto_send_endings"`` (off until turned on). ``"auto_send_intros"`` is there too, but only
        while ``autosend.INTRO_AUTOSEND_SAFE`` is true. ``"pause_mode"`` (``any`` or ``transcodes``) and
        ``"pause_resume_minutes"`` say what counts as watching and how long after it stops Reprise carries on."""
        found = {name: self._on(setting, name not in OFF_BY_DEFAULT) for name, setting in offered().items()}
        found["pause_mode"] = self.playback.mode()
        found["pause_resume_minutes"] = self.playback.resume_minutes()
        found["analyse_first_shows"] = self.analyse_first()
        return found

    # ── the newer abilities (``shadow``): each watches until its record says it may act ─────────────────────────

    def abilities(self):
        """The state of each newer ability for the owner: see ``Shadow.panel``."""
        return self.shadow.panel(self._clock())

    def set_ability(self, name, on):
        """The owner turns an ability on (it acts from now on) or off (it only watches). False for an unknown name."""
        return self.shadow.turn_on(name, self._clock()) if on else self.shadow.keep_off(name, self._clock())

    def _processing_paused(self):
        settings = getattr(self.service.registry, "settings", None)
        return bool(getattr(settings, "processing_paused", False))

    def _tell_ready(self, spec, figures):
        """The one message that says an ability has earned the right to act and will turn itself on in a day."""
        hours = PROMOTE_AFTER_S // 3600
        return self.notifier.heads_up(
            f"{spec.title} is ready",
            f"{spec.title} is ready: checked {figures['checked']} episodes, all matched you. "
            f"Turning it on in {hours} hours unless you say no. It {spec.does}.",
            button=(ACTION_KEEP_OFF, {"name": spec.name}, "Keep it off"),
            now=self._clock(),
        )

    def _warn_off(self, spec, why):
        """The one alert that an ability dropped back to watching by itself."""
        self.concerns.raise_problem(
            f"ability-{spec.name}",
            f"{spec.title} turned itself off",
            f"{spec.title} turned itself off because {why}. It only watches again, and will tell you before it turns on again.",
        )

    def _warn_pattern(self, title, kind, why):
        """The one alert that a show's usual timing stopped being used for that show."""
        self.concerns.raise_problem(
            f"show-pattern-{title}-{kind}",
            f"{title}: its usual {kind} timing is not used any more",
            f"Reprise stopped using the usual {kind} timing of {title}, because {why}. "
            "Its skips need your approval again unless the other sources agree.",
        )

    def _keep_off(self, params):
        """The *Keep it off* button on the phone message."""
        name = params.get("name") if isinstance(params, dict) else None
        if not self.shadow.keep_off(name, self._clock()):
            return 400, {"ok": False, "message": "That is not something Reprise can keep off."}
        return 200, {
            "ok": True,
            "message": "Kept off. It only watches, and you can turn it on in Settings, Expert, Abilities.",
        }

    def analyse_first(self):
        """The show keys the owner chose to analyse first."""
        value = self.service._setting(SETTING_ANALYSE_FIRST, [])
        return [key for key in value if isinstance(key, str)] if isinstance(value, list) else []

    def priority_shows(self):
        """Every show key the backfill takes first: the owner's choices and the shows Plex labels anime."""
        detected = self.state.get(STATE_ANIME, [])
        return frozenset(self.analyse_first()) | frozenset(detected if isinstance(detected, list) else [])

    def analyse_first_options(self):
        """Each show that still has files to analyse, as ``{"show_key", "title", "remaining", "chosen", "anime"}``
        (``chosen``: the owner's choice; ``anime``: Plex labels it so; either puts it first), in A to Z order."""
        shows = {}
        for row in self.service.store.unanalyzed():
            meta = row["metadata"]
            key = meta.get("show_key")
            if meta.get("kind") == "movie" or not key:
                continue
            shows.setdefault(str(key), [str(meta.get("show_title") or key), 0])[1] += 1
        chosen = set(self.analyse_first())
        anime = self.state.get(STATE_ANIME, [])
        return [
            {"show_key": key, "title": title, "remaining": left, "chosen": key in chosen, "anime": key in anime}
            for key, (title, left) in sorted(shows.items(), key=lambda item: (item[1][0].lower(), item[0]))
        ]

    def update_settings(self, values):
        """Change some of the settings; ``values`` maps a switch name to True or False, ``pause_mode`` to ``any`` or
        ``transcodes``, ``pause_resume_minutes`` to a whole number of minutes and ``analyse_first_shows`` to a list of
        Plex show keys (digits only). Anything else is refused."""
        names = offered()
        if (
            not isinstance(values, dict)
            or not values
            or set(values) - set(names) - set(CHOICES)
            or any(type(value) is not bool for name, value in values.items() if name in names)
            or any(not choice_ok(name, value) for name, value in values.items() if name in CHOICES)
        ):
            raise ValueError(
                "Choose on or off for each of: automatic sending, backfill, alerts, endings, pausing; shows to analyse first are a list of show keys."
            )
        store = getattr(self.service.registry, "settings", None)
        if store is None:
            raise ValueError("Reprise can't save settings right now.")
        for name, value in values.items():
            store.set(names.get(name) or CHOICES[name], value)
        if values.get("pause_while_watching") is False:
            self.playback.check(self._clock(), [])  # switched off: the hold is lifted now, not at the next pass
        return self.settings()

    def status(self):
        """The small status line of the Settings page: files waiting, the last look at Plex, the last alert."""
        last = self.state.get("last_reconcile")
        alert = self.alerts.last()
        blocked = self.sender.blocked(self._clock()) if self._on(SETTING_AUTO_SEND) else None
        return {
            "queue_length": self._queue_length(),
            "last_reconcile": _iso(last) if last else None,
            "last_alert": {key: alert[key] for key in ("kind", "title", "at")} if alert else None,
            "auto_send_blocked": blocked,
            "notifications": self.notifier.status(),
            "playback": self.playback.status(self._clock()),
        }

    def send_test_alert(self):
        """Send one test alert to the phone (also when alerts are switched off) and say whether it arrived."""
        return self.alerts.test()

    def _active_jobs(self, *, own_only=True):
        """The reprise jobs that are waiting or running (only Reprise's own automatic ones by default)."""
        found = []
        for job in self.service.job_manager.get_all_jobs():
            if job.kind != "reprise" or job.status.value not in ("pending", "running"):
                continue
            if not own_only or (job.config or {}).get("source") in AUTOPILOT_SOURCES:
                found.append(job)
        return found

    def _queue_length(self):
        """How many files wait in Reprise's own automatic jobs, counting those a job has not even listed yet."""
        total = 0
        for job in self._active_jobs():
            config = job.config or {}
            if recovery.analyzing(config):
                total += len(recovery.todo(config))
            else:
                total += len((config.get("library_analysis_request") or {}).get("candidate_paths") or [])
        return total

    # ── the pass ──────────────────────────────────────────────────────────────────────────────────────────────────

    def tick(self, now=None):
        """One pass, called by the scheduler every minute. A step that fails is logged and does not stop the others."""
        if is_shutting_down() or not self._tick_lock.acquire(blocking=False):
            return
        try:
            now = self._clock() if now is None else now
            self._step("checking whether anyone is watching Plex", self._check_playback, now)
            self._step("looking for new files", self._reconcile_if_due, now)
            self._step("planning the backfill", self._backfill_if_due, now)
            # what the owner changed or approved goes first, before anything Reprise sends by itself
            self._step("sending your changes that could not be sent before", self.queued_sender.sweep, now)
            self._step("sending sure matches to Plex", self.sender.sweep, now)
            self._step("sending the local model's high-confidence skips to Plex", self.local_sender.sweep, now)
            self._step("making Plex's own skips exact where sources agree", self.refine_sender.sweep, now)
            self._step("moving Plex's own skips off somebody talking", self.talk_sender.sweep, now)
            self._step("sending phone notifications", self.notifier.run, now)
            self._step("checking for problems", self._watch, now)
            self._step("writing down how many skips wait in Review", self.queue_watch.run, now)
            self._step("learning from what you confirmed", self.learner.run, now)
            self._step("checking skips against the picture and the sound", self.selfreliance.run, now)
            self._step("checking Plex's credits skips for story", self.story_under.run, now)
        finally:
            self._tick_lock.release()

    def _check_playback(self, now):
        self.playback.check(now, self._plex_servers())

    @staticmethod
    def _step(what, action, now):
        try:
            action(now)
        except Exception:
            logger.exception("Reprise's automatic work failed while {}. It will try again on the next pass.", what)

    # ── new files ─────────────────────────────────────────────────────────────────────────────────────────────────

    def nudge(self, path, delay=0):
        """A webhook says ``path`` just arrived. Plex is looked at soon, and again every couple of minutes until it
        lists the file; the 30-minute look at everything covers what this misses."""
        if not isinstance(path, str) or not path:
            return
        try:
            wait = min(max(0.0, float(delay or 0)), NUDGE_DELAY_CAP_S)
        except (TypeError, ValueError):
            wait = 0.0
        with self._nudge_lock:
            if path in self._nudges or len(self._nudges) < NUDGE_LIMIT:
                self._nudges[path] = {"due": self._clock() + wait + NUDGE_WAIT_S, "tries": 0}

    def _nudge_due(self, now):
        with self._nudge_lock:
            return any(nudge["due"] <= now for nudge in self._nudges.values())

    def _settle_nudges(self, names, now):
        """After a look at Plex: a nudge whose file Plex lists is done; the others try again a little later."""
        with self._nudge_lock:
            for path, nudge in list(self._nudges.items()):
                if nudge["due"] > now:
                    continue
                if os.path.basename(path) in names or nudge["tries"] + 1 >= NUDGE_TRIES:
                    del self._nudges[path]
                else:
                    nudge["tries"] += 1
                    nudge["due"] = now + NUDGE_RETRY_S

    def _reconcile_if_due(self, now):
        started = self.state.get("reconcile_started", 0)
        if self._first_pass or now - started >= RECONCILE_EVERY_S or self._nudge_due(now):
            self._first_pass = False
            self.reconcile(now)

    def _plex_servers(self):
        found = []
        for cfg in self.service.registry.configs():
            if cfg.enabled and getattr(cfg.type, "value", cfg.type) == "plex":
                server = self.service.registry.get(cfg.id)
                if server is not None:
                    found.append((cfg, server))
        return found

    def reconcile(self, now=None):
        """Compare Plex's listing of every enabled library with what Reprise has read: queue what is new or changed and
        let go of what Plex no longer has. Returns how many files were queued. Plex is only read."""
        now = self._clock() if now is None else now
        self.state.put("reconcile_started", now)
        names, queued, looked = set(), 0, 0
        tries = self.state.all_tries("part")
        for cfg, server in self._plex_servers():
            try:
                queued += self._reconcile_server(cfg, server, now, names, tries)
                looked += 1
                self._source_ok(cfg)
            except Exception as exc:
                self._source_failed(cfg, exc, now)
        if looked:
            self.state.put("last_reconcile", now)
        self._settle_nudges(names, now)
        if queued:
            logger.info("Reprise found {} new or changed file(s) in Plex and queued them", queued)
        return queued

    def _reconcile_server(self, cfg, server, now, names, tries):
        libraries = [lib for lib in server.list_libraries() if lib.enabled and lib.kind in LIBRARY_KINDS]
        if not libraries and any(lib.enabled for lib in cfg.libraries):
            # Plex answers a failed request with an empty list: that is no news about the library.
            raise ValueError("Plex did not list its libraries")
        return sum(self._reconcile_library(cfg, library, now, names, tries) for library in libraries)

    def _reconcile_library(self, cfg, library, now, names, tries):
        service = self.service
        _, _, _, rows = service.list_library(cfg.id, library.id)
        self._remember_plays(cfg.id, library, rows)
        self._remember_anime(cfg, library)
        known = service.store.bound_parts(cfg.id, str(library.id))
        self._let_go(
            cfg.id, library, {key for key, _, _ in known} - {str(row.get("ratingKey", "")) for row in rows}, now
        )
        waiting = service.queued_candidate_paths()
        wanted = []
        for row in rows:
            rating_key = str(row.get("ratingKey", ""))
            for media in row.get("Media") or []:
                parts = media.get("Part") or []
                names.update(os.path.basename(str(part.get("file") or "")) for part in parts)
                if len(parts) != 1:
                    continue  # a file in several parts is never read
                part = parts[0]
                remote = part.get("file")
                size, duration = _count(part.get("size")), _count(media.get("duration") or row.get("duration"))
                if known.get((rating_key, str(media.get("id")), str(part.get("id")))) == (size, duration):
                    continue
                path = service.local_file(cfg, library, remote) if isinstance(remote, str) and remote else None
                if path is None or path in waiting or not _same_size(path, size):
                    continue  # not here yet, queued already, or still being copied
                key = f"{cfg.id}:{rating_key}:{media.get('id')}:{part.get('id')}:{size}"
                count, at = tries.get(key, (0, 0))
                if count >= PART_TRIES or (count and now < at + PART_BACKOFF_S[min(count, len(PART_BACKOFF_S)) - 1]):
                    continue
                wanted.append((path, key, count > 0))
        return self._queue_files(cfg, library, wanted, now)

    def _let_go(self, server_id, library, absent, now):
        """Take the episodes and films Plex no longer lists (``absent``, their rating keys) out of Reprise's own list.
        What the owner decided about the files stays, for when Plex has them again."""
        name = f"absent:{server_id}:{library.id}"
        seen = self.state.get(name, {})
        since = {key: seen.get(key, now) for key in absent}
        gone = [key for key, at in since.items() if now - at >= GONE_AFTER_S]
        if gone:
            removed = self.service.store.drop_unlisted_media(server_id, str(library.id), dict.fromkeys(gone, ()))
            logger.info("Reprise let go of {} file(s) that are no longer in Plex ({})", removed, library.name)
            since = {key: at for key, at in since.items() if key not in gone}
        if since != seen:
            self.state.put(name, since)

    def _remember_plays(self, server_id, library, rows):
        """Keep how much each show was watched (Plex's own counts), which orders the backfill."""
        shows = {}
        for row in rows:
            key = str(row.get("grandparentRatingKey") or "")
            if not key:
                continue
            title, plays, viewed = shows.get(key, (str(row.get("grandparentTitle") or ""), 0, 0))
            shows[key] = (title, plays + _count(row.get("viewCount")), max(viewed, _count(row.get("lastViewedAt"))))
        if shows:
            self.state.set_plays(server_id, str(library.id), shows)

    def _remember_anime(self, cfg, library):
        """Keep which shows Plex labels with the genre Anime (the genre "Animation" says nothing): one listing of the
        library's shows. A listing that fails keeps what was known."""
        if getattr(library, "kind", None) == "movie" or not str(library.id).isdecimal():
            return
        try:
            _, server, _ = self.service._server(cfg.id, library.id)
            shows, offset = [], 0
            while True:
                container = server._plex_http(
                    "get",
                    f"/library/sections/{library.id}/all",
                    params={"type": "2", "X-Plex-Container-Start": str(offset), "X-Plex-Container-Size": "200"},
                ).json()["MediaContainer"]
                batch = container.get("Metadata") or []
                shows.extend(batch)
                offset += len(batch)
                if not batch or offset >= int(container.get("totalSize", offset)):
                    break
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Reprise could not read the show genres from Plex: {}", _why(exc))
            return
        found = {
            str(show.get("ratingKey"))
            for show in shows
            if any(str(genre.get("tag", "")).lower() == "anime" for genre in show.get("Genre") or [])
        }
        known = self.state.get(STATE_ANIME, [])
        known = known if isinstance(known, list) else []
        ours = {str(show.get("ratingKey")) for show in shows}
        merged = sorted((set(known) - ours) | found)
        if merged != known:
            self.state.put(STATE_ANIME, merged)

    def _queue_files(self, cfg, library, wanted, now):
        """Queue the new or changed files ``(path, key, tried before)``: a few new ones per job, at the priority of any
        new import; a big backlog at low priority, a few jobs per pass; a file that failed before, alone and low."""
        if not wanted:
            return 0
        from ..web.jobs import PRIORITY_HIGH, PRIORITY_LOW, parse_priority

        incoming = parse_priority(self.service._setting("incoming_job_priority", PRIORITY_HIGH))
        fresh = [item for item in wanted if not item[2]]
        suspects = [item for item in wanted if item[2]]
        backlog = len(wanted) > LARGE_BATCH
        size = BACKLOG_FILES_PER_JOB if backlog else FILES_PER_JOB
        jobs = [
            (fresh[start : start + size], PRIORITY_LOW if backlog else incoming) for start in range(0, len(fresh), size)
        ]
        if backlog:
            room = max(0, BACKLOG_JOBS_ACTIVE - len(self._active_jobs()))
            jobs = jobs[: min(BACKLOG_JOBS_PER_PASS, room)]
        jobs += [([item], PRIORITY_LOW) for item in suspects[:SUSPECT_JOBS_PER_PASS]]
        queued = 0
        for items, priority in jobs:
            try:
                self.service.enqueue_library_analysis(
                    cfg.id,
                    library.id,
                    candidate_paths=[path for path, _, _ in items],
                    trigger="autopilot",
                    priority=priority,
                )
            except Exception as exc:
                logger.warning("Reprise could not queue {} new file(s) from Plex: {}", len(items), _why(exc))
                continue
            for _, key, _ in items:
                self.state.bump("part", key, now)
            queued += len(items)
        return queued

    def _source_ok(self, cfg):
        self.state.drop(f"reconcile_failed:{cfg.id}")
        self.concerns.resolve(
            f"reconcile_failing:{cfg.id}", "Reprise can read Plex's library again. Nothing more to do."
        )

    def _source_failed(self, cfg, exc, now):
        if self.state.get(f"reconcile_failed:{cfg.id}") is None:
            self.state.put(f"reconcile_failed:{cfg.id}", now)
        logger.warning("Reprise could not look at Plex ({}) for new files: {}", cfg.name, _why(exc))

    # ── the backfill ──────────────────────────────────────────────────────────────────────────────────────────────

    def _backfill_if_due(self, now):
        if self._on(SETTING_BACKFILL) and not self.service._processing_paused():
            self.plan_backfill(now)
            self.plan_cross_checks(now)

    def _queued_versions(self):
        """The files that already wait in any reprise job, whoever queued it."""
        waiting = set()
        for job in self._active_jobs(own_only=False):
            waiting.update(recovery.todo(job.config))
        return waiting

    def plan_backfill(self, now=None):
        """Queue the next few unanalysed files, but only while none of Reprise's own jobs is waiting or running, so the
        backfill never queues ahead of itself. The one exception is the shows to analyse first: while only other
        automatic work (new-file backlogs) waits, a batch of those shows is still queued, one step above that work.
        Returns the ids of the files queued."""
        now = self._clock() if now is None else now
        active = self._active_jobs()
        first = self.priority_shows()
        if any((job.config or {}).get("source") == AUTOPILOT_BACKFILL_SOURCE for job in active) or (
            active and not first
        ):
            return []
        tries = self.state.all_tries("version")
        waiting = self._queued_versions()
        ready = []
        for row in self.service.store.unanalyzed():
            count, at = tries.get(row["version_id"], (0, 0))
            if row["version_id"] in waiting or count >= BACKFILL_TRIES:
                continue
            if count and now < at + BACKFILL_BACKOFF_S[min(count, len(BACKFILL_BACKOFF_S)) - 1]:
                continue
            if active and not _is_first(row, first):
                continue
            ready.append(row)
        # Re-reading a file only to try the newer picture comparison is worth its minutes only for a show the
        # comparison may help (``store.upgrade_benefit``); a show whose results already stand is left as it is. A show
        # the owner chose to analyse first is the exception: its re-checks are the owner's own request, so they are
        # never dropped for a low score.
        benefit = self.service.store.upgrade_benefit() if any(row.get("upgrade") for row in ready) else {}
        ready = [
            row
            for row in ready
            if not row.get("upgrade") or _is_first(row, first) or benefit.get(str(row["metadata"].get("show_key")), 0)
        ]
        if not ready:
            return []
        batch = backfill_order(ready, self.state.plays(), first, benefit)[:BACKFILL_JOB_SIZE]
        ids = [row["version_id"] for row in batch]
        lead = batch[0]["metadata"]
        shows = {row["metadata"].get("show_title") or row["metadata"].get("title") for row in batch}
        label = str(lead.get("show_title") or lead.get("title") or "library") + (" and more" if len(shows) > 1 else "")
        # A show analysed first is queued above the new-file backlogs whether its next file is new or a re-check: before,
        # its re-checks ran at the lowest priority and waited behind every other automatic job.
        self.service.enqueue_backfill(ids, label, urgent=_is_first(batch[0], first))
        for version_id in ids:
            self.state.bump("version", version_id, now)  # also those that could not be queued: not chosen again at once
        return ids

    def plan_cross_checks(self, now=None):
        """Queue a second look, with the current cross-check rules, at the next episodes of the shows analysed first
        whose analysis is complete and current but was made, or last looked at, under older rules. It analyses nothing
        again and sends nothing: it only swaps the cross-checked suggestions, which the senders then treat like any
        other. One such job at a time. Returns the ids of the files queued."""
        now = self._clock() if now is None else now
        first = self.priority_shows()
        if not first or any((job.config or {}).get("cross_check") for job in self._active_jobs()):
            return []
        tries = self.state.all_tries("check")
        waiting = self._queued_versions()
        ready = [
            row
            for row in self.service.store.unchecked(consensus.LOGIC)
            if _is_first(row, first)
            and row["version_id"] not in waiting
            and tries.get(f"{consensus.LOGIC}:{row['version_id']}", (0, 0))[0] < CROSS_CHECK_TRIES
        ]
        if not ready:
            return []
        batch = backfill_order(ready, self.state.plays(), first)[:CROSS_CHECK_JOB_SIZE]
        ids = [row["version_id"] for row in batch]
        lead = batch[0]["metadata"]
        shows = {row["metadata"].get("show_title") or row["metadata"].get("title") for row in batch}
        label = str(lead.get("show_title") or lead.get("title") or "library") + (" and more" if len(shows) > 1 else "")
        self.service.enqueue_backfill(ids, label, urgent=True, cross_check=True)
        for version_id in ids:
            self.state.bump("check", f"{consensus.LOGIC}:{version_id}", now)
        return ids

    # ── problems ──────────────────────────────────────────────────────────────────────────────────────────────────

    def note_set_aside(self, job_id, media_id):
        """A job set one episode aside after repeated failures. They are reported together, once the job is over or
        nothing more was set aside for a couple of minutes."""
        with self._note_lock:
            key = f"aside:{job_id}"
            entry = self.state.get(key) or {"ids": [], "raised": False}
            if media_id not in entry["ids"]:
                entry["ids"].append(media_id)
            entry["last"] = self._clock()
            self.state.put(key, entry)

    def note_paused(self, job_id):
        """Reprise paused a job because it kept stopping the app: the owner is told right away."""
        job = self.service.job_manager.get_job(job_id)
        name = str(getattr(job, "library_name", "") or "an analysis")
        self.concerns.raise_problem(
            f"paused:{job_id}",
            "Reprise paused an analysis",
            f'Reprise paused "{name}": it kept stopping before it could finish an episode. '
            "Open Reprise, and press Carry on when you are ready.",
        )

    def _name(self, media_id):
        bindings = self.service._bindings(media_id)
        return label_of(bindings[0][2]) if bindings else "an episode"

    def _analysed(self, media_id):
        """Whether an episode that was set aside no longer needs attention: analysed since, or gone from the library."""
        if not self.service._bindings(media_id):
            return True
        result = self.service.store.get_result(media_id)
        return bool(result and result.analysis_status == "complete")

    def _aside_text(self, ids):
        names = ", ".join(self._name(media_id) for media_id in ids[:3])
        more = f" and {len(ids) - 3} more" if len(ids) > 3 else ""
        count = "1 episode was" if len(ids) == 1 else f"{len(ids)} episodes were"
        return (
            f"{count} set aside after repeated failures: {names}{more}. "
            "Reprise will try again later. Open Reprise to see why."
        )

    def _check_jobs(self, now):
        manager = self.service.job_manager
        for key in self.concerns.open_keys("paused:"):
            job = manager.get_job(key.split(":", 1)[1])
            if (
                job is None
                or job.status.value in FINAL_STATES
                or recovery.queue_of(job.config).get("recovery") != "paused"
            ):
                self.concerns.resolve(key, "That analysis is running again or has finished. Nothing more to do.")
        for key, entry in self.state.items("aside:"):
            job_id = key.split(":", 1)[1]
            concern = f"set_aside:{job_id}"
            job = manager.get_job(job_id)
            over = job is None or job.status.value in FINAL_STATES
            if not entry.get("raised"):
                if over or now - entry["last"] >= ASIDE_QUIET_S:
                    self.concerns.raise_problem(concern, "Episodes set aside", self._aside_text(entry["ids"]))
                    self.state.put(key, {**entry, "raised": True})
            elif all(self._analysed(media_id) for media_id in entry["ids"]):
                self.concerns.resolve(concern, "The episodes that were set aside are analysed now. Nothing more to do.")
                self.state.drop(key)
            else:
                self.concerns.raise_problem(concern, "Episodes set aside", self._aside_text(entry["ids"]))

    def _check_plex(self, now):
        for cfg, server in self._plex_servers():
            down, key = f"plex_down:{cfg.id}", f"plex_unreachable:{cfg.id}"
            try:
                server._plex_http("get", "/")
            except Exception:
                since = self.state.get(down)
                if since is None:
                    self.state.put(down, now)
                    since = now
                if now - since >= PLEX_DOWN_ALERT_S:
                    self.concerns.raise_problem(
                        key,
                        "Plex can't be reached",
                        f"Reprise has not been able to reach Plex ({cfg.name}) for over an hour, so it can't look "
                        "for new files or send anything. It keeps trying.",
                    )
                continue
            if self.state.get(down) is not None:
                # It was down. A library look that failed meanwhile says nothing about the library list itself: the
                # next look decides.
                self.state.drop(down)
                self.state.drop(f"reconcile_failed:{cfg.id}")
            self.concerns.resolve(key, f"Plex ({cfg.name}) can be reached again. Nothing more to do.")
            failing = self.state.get(f"reconcile_failed:{cfg.id}")
            if failing is not None and now - failing >= PLEX_DOWN_ALERT_S:
                self.concerns.raise_problem(
                    f"reconcile_failing:{cfg.id}",
                    "Reprise can't read Plex's library",
                    f"Plex ({cfg.name}) answers, but Reprise has not been able to read its library list for over an "
                    "hour, so new files are not being found. Check the Plex settings in Reprise.",
                )

    def _check_disk(self, now):
        free = shutil.disk_usage(self.config_dir).free
        if free < LOW_DISK_BYTES:
            self.concerns.raise_problem(
                "low_disk",
                "Reprise is running low on disk space",
                f"Only {free / 1024**3:.1f} GB is free where Reprise keeps its data. "
                "Free some space soon, or Reprise will stop working.",
            )
        elif free >= DISK_OK_BYTES:
            self.concerns.resolve("low_disk", "There is enough free disk space again. Nothing more to do.")

    def _check_stalled(self, now):
        """Stop a running analysis whose progress has not moved for ``STALL_S``: it holds one of the few start-up slots
        for as long as it runs, so a stuck one would keep every other job waiting for ever. It is stopped the way the
        Cancel button stops it, and an automatic job's files are queued again by the next look at Plex. Time while
        processing is paused (someone is watching Plex, the schedule, the owner) does not count."""
        manager = self.service.job_manager
        held = self._processing_paused()
        running = {
            job.id: job
            for job in manager.get_all_jobs()
            if job.kind == "reprise" and job.status.value == "running" and not job.paused
        }
        for gone in set(self._moving) - set(running):
            del self._moving[gone]
        for job_id, job in running.items():
            progress = job.progress
            shown = (
                progress.percent,
                progress.processed_items,
                progress.total_items,
                progress.current_item,
                recovery.position(recovery.queue_of(job.config)),
            )
            last = self._moving.get(job_id)
            waiting = progress.current_item.startswith(("Waiting", "Queued"))  # for a worker, the schedule, a slot
            if last is None or last[0] != shown or held or waiting or manager.is_pause_requested(job_id):
                self._moving[job_id] = (shown, now)
            elif now - last[1] >= STALL_S and not manager.is_cancellation_requested(job_id):
                hours = (now - last[1]) / 3600
                logger.warning(
                    "Reprise stopped analysis job {}: its progress has not moved for {:.1f} hours", job_id[:8], hours
                )
                manager.add_log(
                    job_id,
                    f"WARNING - Stopped by Reprise: no progress for {hours:.0f} hours. "
                    "Its place is free for the next job; the files are tried again.",
                )
                manager.cancel_job(job_id)

    def _watch(self, now):
        self.concerns.refresh()
        self._step("checking jobs", self._check_jobs, now)
        self._step("stopping stuck analyses", self._check_stalled, now)
        if now - self.state.get("health_checked", 0) >= HEALTH_EVERY_S:
            self.state.put("health_checked", now)
            self._step("checking Plex", self._check_plex, now)
            self._step("checking the disk", self._check_disk, now)
            self.state.prune_tries(now - KEEP_TRIES_S)


def build(service, config_dir):
    """Reprise's automatic work for ``service``, with its phone alerts (the alerts switch is read at every send)."""
    alerts = Alerts(service.store, config_dir=config_dir, enabled=lambda: _flag(service._setting(SETTING_ALERTS, True)))
    return Autopilot(service, alerts, config_dir=config_dir)
