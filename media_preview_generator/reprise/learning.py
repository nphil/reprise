"""Reprise learns from what its owner confirms.

Every episode the owner has an answer for (an exact skip they set, a skip they approved) is kept as a *case*: what
Reprise knew about the episode next to what the owner decided (see ``replay``, ``truthcases``). Two things come out of the
cases:

* **Lessons** (``patterns``): per show, how the owner's times relate to what each source says. They help the cross-check
  (``consensus``) place an edge and, once a habit has held on enough episodes, count as one more signal. A lesson alone
  never makes a span sure.
* **A score**: the cross-check's rules are run again on every case (each one without its own answer) and compared with
  the owner's: how often Reprise was right, where it was far off, and whether a show's automatic sends were ever wrong.
  A show whose recent would-be sends were wrong has its automatic sending of that kind held back for the owner's
  approval (``patterns.paused``) until the latest sends are right again.

The work is cheap and in the background: a few cases are built per pass (reading chapters and a few seconds of the
picture's cuts at low priority) and the score is made at most once a day, never while someone is watching Plex.
"""

from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from datetime import UTC, datetime
from types import SimpleNamespace

from loguru import logger

from . import chapters, consensus, corrections, online, patterns, replay, showpattern, truthcases
from .models import Lesson

EVERY_S = 24 * 3600  # the score is made again at most this often (sooner when the rules changed)
PASS_GAP_S = 300  # cases are built at most this often
CASES_PER_PASS = 6  # ... this many each time
WORST = 10  # misses shown with the score
_EPOCH = datetime(2000, 1, 1, tzinfo=UTC)


class _StoredAnswers:
    """The online databases' answers already stored, read as if they never go stale and never asked again: a look back
    at an episode must neither call a database nor leave a failed lookup behind."""

    def __init__(self, store):
        self.marker_store = self
        self._store = store

    def online_answer(self, source, key):
        found = self._store.online_answer(source, key)
        return None if found is None else {**found, "fetched_at": _EPOCH}

    def save_online_answer(self, *args, **kwargs):
        return None

    def series_lookups_paused_until(self, *args, **kwargs):
        return None

    def record_series_lookup(self, *args, **kwargs):
        return None


class _Offline:
    def lookup(self, *args, **kwargs):
        raise online.NotAsked("no calls are made when looking back")


def build_case(service, version_id, *, need_truth=True):
    """The case of one episode: what Reprise knows of it before anything is written (chapters, Plex's own markers, the
    online databases' stored answers, the draft, the picture's cuts at every time an edge may fall) and, when the owner
    has an answer, that answer. None when the file cannot be read now, has no episode, or (with ``need_truth``) has no
    answer from the owner."""
    from ..gpu.ffmpeg_capabilities import ffmpeg_binary
    from .media import paired_ffprobe

    store = service.store
    version, bindings = store.get_media(version_id), service._bindings(version_id)
    if not version or not bindings:
        return None
    identity, server_id, meta = bindings[0]
    marks = chapters.read(paired_ffprobe(ffmpeg_binary()), version.canonical_path)
    with store.marker_store._reading() as conn:
        plex = truthcases.plex_before_any_write(conn, version_id, meta)
    windows = service._database_windows(
        offline_lookups(store),
        version,
        [(identity, server_id, {**meta, "candidates": plex})],
        [],
        SimpleNamespace(id="", priority=0),
    ).get(version_id, ())
    with store.marker_store._reading() as conn:
        case = truthcases.make_case(
            conn,
            version_id,
            chapter_marks=marks,
            online=truthcases.online_dicts(windows),
            show=patterns.show_of(server_id, meta),
            need_truth=need_truth,
        )
    if case is None:
        return None
    case.extra["title"] = str(meta.get("show_title") or "")
    reader = service._cut_reader(version)
    if reader is not None:
        case.cuts = truthcases.cuts_from(reader, case)
    return case


def offline_lookups(store):
    """Online lookups that only read the answers already stored: a look back at an episode must neither call a
    database nor leave a failed lookup behind."""
    return online.OnlineLookups(
        _StoredAnswers(store), clients={source: _Offline() for source in online.SOURCE_ORDER}, clock=lambda: _EPOCH
    )


class Learner:
    """What Reprise has learned from the owner, read by the rules and kept up to date in the background."""

    def __init__(self, service, state, *, clock=time.time, hold=lambda: None):
        self.service, self.state, self._clock, self._hold = service, state, clock, hold
        self._lock = threading.Lock()
        self._stamp = None
        self._lessons: dict[str, tuple[Lesson, ...]] = {}
        self._confirmed: dict[str, list[showpattern.Confirmed]] = {}
        self._shown: dict[tuple[str, int], dict[str, showpattern.Pattern]] = {}
        self._compared_off: dict[str, frozenset[str]] = {}
        self.voided = lambda show: frozenset()  # the kinds whose pattern was taken back for a show (see ``shadow``)
        self.patterns_on = lambda: False  # whether the show pattern ability acts (the score then counts what it sent)

    # ── what the rules read ───────────────────────────────────────────────────────────────────────────────────

    def _view(self):
        """The lessons of every show, rebuilt only when the cases changed."""
        store = self.service.store
        stamp = store.truth_stamp()
        with self._lock:
            if stamp != self._stamp:
                by_show = defaultdict(list)
                confirmed = defaultdict(list)
                cases = []
                for _, show, _, _, data in store.truth_cases():  # oldest confirmation first
                    case = replay.case_from_json(json.loads(data))
                    cases.append(case)
                    by_show[show].extend(replay.samples_of(case))
                    if (known := showpattern.confirmed(case)) is not None:
                        confirmed[show].append(known)
                self._lessons = {show: patterns.learn(samples) for show, samples in by_show.items()}
                self._confirmed, self._shown = dict(confirmed), {}
                self._compared_off = replay.compared_off(cases)
                self._stamp = stamp
            return self._lessons

    def lessons(self, show) -> tuple[Lesson, ...]:
        """What the owner's confirmed episodes of ``show`` (see :func:`show_of`) taught; nothing before there are any."""
        try:
            return self._view().get(show, ())
        except Exception as exc:
            logger.warning("What was learned from your answers could not be read: {}", type(exc).__name__)
            return ()

    def compared_off(self, show) -> frozenset[str]:
        """The kinds of ``show`` whose spans found only by comparing episodes wait for the owner (see
        ``patterns.comparison_off``)."""
        try:
            self._view()
            return self._compared_off.get(show, frozenset())
        except Exception as exc:
            logger.warning("What was learned from your answers could not be read: {}", type(exc).__name__)
            return frozenset()

    def show_patterns(self, show, season) -> dict[str, showpattern.Pattern]:
        """``{kind: Pattern}``: what the owner's confirmed episodes of ``show`` have in common for an episode of
        ``season`` (see ``showpattern``), without the kinds taken back for the show."""
        try:
            self._view()
            with self._lock:
                key = (show, season)
                if key not in self._shown:
                    self._shown[key] = showpattern.patterns_for(self._confirmed.get(show, ()), season)
                found = self._shown[key]
            gone = self.voided(show)
            return {kind: pattern for kind, pattern in found.items() if kind not in gone}
        except Exception as exc:
            logger.warning("The pattern of your confirmed episodes could not be read: {}", type(exc).__name__)
            return {}

    def paused(self, show) -> frozenset[str]:
        """The kinds whose automatic sending is held back for ``show`` (see ``patterns.paused``)."""
        try:
            latest = self.service.store.latest_replay()
        except Exception as exc:
            logger.warning("The latest score could not be read: {}", type(exc).__name__)
            return frozenset()
        return frozenset(((latest or {}).get("paused") or {}).get(show, ()))

    # ── the background work ───────────────────────────────────────────────────────────────────────────────────

    def run(self, now=None):
        """One pass: build a few cases for the answers not kept yet, then (once everything is kept and the score is old,
        or the rules changed) score the rules against them. Never while Plex is playing."""
        now = self._clock() if now is None else now
        if self._hold() or now - self.state.get("learn_pass", 0) < PASS_GAP_S:
            return
        self.state.put("learn_pass", now)
        if self._build(now):
            return
        self.suggest(now)
        latest = self.service.store.latest_replay()
        if latest is None or latest["logic"] != consensus.LOGIC or now - latest["at"] >= EVERY_S or self._stale(latest):
            self.score(now)

    def suggest(self, now=None):
        """The nightly self-check of what the owner approved: where strong independent evidence disagrees with an approved
        skip (see ``corrections.propose``) a correction is proposed in "To approve". The approval is never changed here;
        a proposal the owner already turned down is not made again, and an open one the evidence no longer supports is
        withdrawn. Done again only when the cases or the rule changed. Returns how many corrections were added."""
        now = self._clock() if now is None else now
        store = self.service.store
        stamp = [corrections.RULE, store.truth_stamp()]
        if self.state.get("corrections_checked") == stamp:
            return 0
        added, supported = 0, set()
        for version_id, _, truth, _, data in store.truth_cases():
            for proposal in corrections.propose(replay.case_from_json(json.loads(data))):
                supported.add((version_id, proposal.kind, proposal.start_ms, proposal.end_ms))
                approved = tuple(truth[proposal.kind])
                reason = corrections.reason(
                    proposal.kind, approved, (proposal.start_ms, proposal.end_ms), proposal.names, proposal.story
                )
                if store.add_correction(
                    version_id,
                    proposal.kind,
                    proposal.start_ms,
                    proposal.end_ms,
                    approved,
                    " and ".join(proposal.names),
                    reason,
                    now,
                ):
                    added += 1
        withdrawn = store.withdraw_corrections(supported, corrections.by_self_check)
        self.state.put("corrections_checked", stamp)
        logger.info("Self-check of approved skips: {} correction(s) suggested, {} withdrawn", added, withdrawn)
        return added

    def _stale(self, latest):
        return latest.get("stamp") != self.service.store.truth_stamp()

    def _build(self, now):
        """Build up to ``CASES_PER_PASS`` cases for the owner's answers that are new or changed. Returns whether any
        answer is still waiting."""
        store = self.service.store
        with store.marker_store._reading() as conn:
            current = {v: truthcases.truth_of(conn, v) for v in truthcases.versions_with_truth(conn)}
            rows = store.truth_cases()
            # a case kept before its episode was analysed is built again once it is
            stale = {v for v, _, _, _, data in rows if '"analysed":false' in data and truthcases.analysed(conn, v)}
        kept = {v: truth for v, _, truth, _, _ in rows}
        store.forget_truth_cases(set(current))
        waiting = [v for v, truth in current.items() if kept.get(v) != truth or v in stale]
        built = 0
        for version_id in waiting:
            if built >= CASES_PER_PASS:
                break
            try:
                built += self._case(version_id, now)
            except Exception as exc:
                logger.warning("An answer of yours could not be kept to learn from: {}", type(exc).__name__)
        return len(waiting) > built

    def _case(self, version_id, now):
        """Keep the case of one episode. Returns 1 when kept, 0 when the file cannot be read now."""
        case = build_case(self.service, version_id)
        if case is None:
            return 0
        self.service.store.save_truth_case(
            version_id, case.show, case.truth, now, json.dumps(case.to_json(), separators=(",", ":"))
        )
        return 1

    def score(self, now=None):
        """Run the rules again on every case (each without its own answer) and keep how they did."""
        now = self._clock() if now is None else now
        store = self.service.store
        stamp = store.truth_stamp()
        cases = [replay.case_from_json(json.loads(data)) for _, _, _, _, data in store.truth_cases()]
        shown = self.patterns_on()
        free = replay.replay(cases, learn=True, brake=False, show_patterns=shown)
        held = replay.replay(cases, learn=True, brake=True, show_patterns=shown)
        store.save_replay(now, consensus.LOGIC, summary(held, free, cases, stamp))
        return held


def _figures(score) -> dict:
    return {
        "answers": score.n,
        "right": score.exact,
        "near": score.near,
        "sent": score.sent,
        "sent_right": score.sent_exact,
        "wrong_sends": score.wrong_sends,
        "story_cuts": score.story_cuts,
    }


def summary(report, free, cases, stamp=None) -> dict:
    """The score as the plain figures the page shows: how often Reprise was right overall and per show, the worst misses,
    and which shows' automatic sends are held back. ``report`` is the rules as they act (a show's sends held back where
    its latest ones were wrong), ``free`` the same without any hold: it is what says where a hold is needed."""
    titles = {case.show: case.title for case in cases}
    paused = replay.paused_kinds(free)
    return {
        "stamp": stamp,
        "episodes": len(cases),
        "overall": _figures(report.total),
        "without_hold": _figures(free.total),
        "shows": [
            {"show": show, "title": titles.get(show, show), **_figures(score), "paused": paused.get(show, [])}
            for show, score in sorted(report.by_show.items(), key=lambda item: titles.get(item[0], item[0]))
        ],
        "misses": [
            {
                "title": miss["title"],
                "season": miss["season"],
                "episode": miss["episode"],
                "kind": miss["kind"],
                "problem": miss["problem"],
                "truth": miss["truth"],
                "answer": miss.get("answer"),
                "start_error_ms": miss.get("start_error_ms", 0),
                "end_error_ms": miss.get("end_error_ms", 0),
            }
            for miss in replay.worst_misses(report, WORST)
        ],
        "paused": paused,
    }
