"""Sending the sure matches to Plex without being asked.

Reprise sends an episode's intro or credits to Plex by itself only when everything below holds. Anything else waits
for your approval, exactly as before.

* The analysis is complete and current, and the episode is a TV episode (not a special, never a film).
* The range is a skip the detector confirmed by picture *and* sound. A Plex or online suggestion never qualifies, and
  neither does a gap that was only filled in between two confirmed pieces.
* It is one unbroken run: the confirmed pieces of a kind must touch exactly. Nothing you approved, changed, locked or
  keep touches it.
* It passes every check a manual send passes: it is approved, prepared and applied through the same publisher, and a
  dry run of Plex's own exact-projection rule must give back exactly what was found.
* Nothing was ever sent, undone or left unfinished for that episode before: one automatic send per episode.
* Plex lists the episode once. Plex keeps a single set of skips for an episode, however many copies of it there are,
  and a send has to approve it on every copy together. An episode with more than one copy is sent only when every
  copy is sure of exactly the same skip, and then all copies are approved and sent in one change; when any copy
  disagrees or is not ready, the whole episode is left to you.

Somebody talking under a skip is heard about first (``talkunder``): while its ability only watches, a skip somebody
certainly talks over the start of is not sent; once it is on, a skip is moved off the talk (never made wider) and sent
as an exact skip of Reprise's own, and so is a skip of Plex's own with talk under it (``TalkSender``).

Only the confirmed kind is replaced: sure credits leave Plex's intro exactly as it is, and the reverse. One episode is
sent at a time. Every automatic change is journalled and can be undone from the report. Before the first automatic
write of each day Plex's database is backed up; no backup, no write.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from loguru import logger

from ..markers.publishers import plex_db
from ..shutdown import is_shutting_down
from . import consensus, credits_rules, patterns, plexbackup
from .models import (
    AUTO_ACTOR,
    ORIGIN_OWNER,
    ORIGIN_PLEX,
    REASON_OWNER_SPAN,
    REASON_SCENE_FOLLOWS,
    DecisionRange,
    NothingToPublish,
    ReviewRefused,
    is_owner_span,
    scene_follows,
)
from .policy import OWNER_TAIL_MS, eligible_ranges, end_in_file, protects
from .publishing import needs_fresh_analysis, owner_sentence, plex_moved_on
from .review import plex_projection
from .store import RevisionConflict
from .verification_profile import ACCEPTED_POLICY_VERSIONS

KINDS = ("intro", "credits")
LOOKS_PER_PASS = 40  # most episodes looked at in one pass
SENDS_PER_PASS = 3  # most episodes sent in one pass
CUT_OFF_S = 120  # how long a write may sit unfinished before it counts as cut off
RECHECK_S = 30 * 60  # how long before an analysis that was not ready is looked at again
FAILED_RETRY_S = 6 * 3600  # how long before a send that failed is tried again
FAILED_TRIES = 3  # after this many failures an episode is left for the owner
REFUSED_PAUSE_S = 30 * 60  # no automatic sending for this long after Plex refused a change
REPEATED_REFUSALS = 3  # this many refusals in a row mean something is wrong
REPEATED_REFUSAL_PAUSE_S = 6 * 3600
UNCERTAIN_PAUSE_S = 6 * 3600
PLEX_RETRY_S = 5 * 60  # how long to wait when Plex could not be reached
BACKUP_RETRY_S = 30 * 60  # how long before a failed backup is tried again

REFUSED_KEY = "plex_refused"
BACKUP_KEY = "backup_failed"
UNCERTAIN_KEY = "plex_uncertain"  # followed by the episode: each such change is reported once and never "fixed"

COPIES_NOTE = (
    "Plex has more than one copy of this episode and keeps a single set of skips for all of them. "
    "Reprise isn't sure of exactly the same skip on every copy, so sending it is up to you."
)
# Declined for a rule that has since been lifted (a second copy used to be left to the owner whatever it held): such a
# decline is forgotten once so the episode is looked at again (see ``AutoSender._forget_lifted_declines``).
LIFTED_DECLINES = (
    "Plex has more than one copy of this episode and keeps a single set of skips for all of them, "
    "so sending it is up to you.",
)
LIFTED_KEY = "lifted_declines_forgotten"
GROUP = "group:"  # the start of the detail of a copy's record while it is being sent together with the others
CHANGED_NOTE = "It changed while Reprise was about to send it, so it needs a new analysis first."


@dataclass
class _Copy:
    """One more file of an episode that is sent together with the one being considered: its pieces, and what became of
    its approval (``new_revision`` once approved, ``back`` once taken back)."""

    version_id: str
    revision: int
    bindings: list
    pieces: list
    ids: list | None = None
    new_revision: int | None = None
    back: int | None = None


def _attempts_ddl(table):
    return (
        f"CREATE TABLE IF NOT EXISTS {table} ("
        "version_id TEXT NOT NULL, revision INTEGER NOT NULL, outcome TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', "
        "range_ids TEXT NOT NULL DEFAULT '[]', change_id TEXT, at REAL NOT NULL, retry_after REAL, "
        "tries INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (version_id, revision))"
    )


_ATTEMPTS_TABLE = "reprise_autopilot_attempts"
_LOCAL_ATTEMPTS_TABLE = "reprise_autopilot_local_attempts"
_REFINE_ATTEMPTS_TABLE = "reprise_autopilot_refine_attempts"
_TALK_ATTEMPTS_TABLE = "reprise_autopilot_talk_attempts"


NO_SKIP_NOTE = "You removed Plex's {kind} skip from this episode, so Reprise sends none."


def is_sure(item, decided):
    """A skip the detector confirmed by picture and sound that nobody has touched. A hole filled between two
    confirmed pieces ("bridged") was not itself compared, so it is not sure."""
    return (
        item.origin == "detector"
        and item.action == "skip"
        and item.review_status == "proposed"
        and not item.locked
        and item.id not in decided
        and not item.reason_code.endswith("bridged")
    )


def _paused(service, bindings, meta):
    """The kinds whose automatic sending is held back for this episode's show (none while nothing was learned)."""
    learner = service.learner
    return learner.paused(patterns.show_of(bindings[0][1], meta)) if learner else frozenset()


def _compared_off(service, bindings, meta):
    """The kinds whose spans found only by comparing episodes wait for this episode's show (see
    ``patterns.comparison_off``)."""
    learner = service.learner
    return learner.compared_off(patterns.show_of(bindings[0][1], meta)) if learner else frozenset()


def _meets(start, end, first, last):
    return start < last and first < end


def sure_runs(
    result, decided, keeps, deferred=frozenset(), paused=frozenset(), duration_ms=0, removed=frozenset(), marks=None
):
    """What Reprise may send by itself from one result, as ``({kind: pieces}, notes)``.

    ``decided`` is the set of range ids that are the owner's and ``keeps`` the ``(start, end)`` of every scene the
    owner keeps. A kind is in ``pieces`` (ordered) only when its confirmed pieces make one unbroken run that none of
    the owner's choices touches; ``notes`` say, in plain words, why a kind or the whole result is not. A kind in
    ``deferred`` has a cross-checked span (several sources agreeing, see ``consensus``) that is sent instead of the
    confirmed pieces, which only part of it was found by comparing episodes. Confirmed pieces shorter than the
    comparison needs to back a span at all (``consensus.MIN_CONFIRMED_MS``: a few seconds are easy to misplace) are
    never sent. A kind in ``paused`` is one whose
    automatic sends for this show were wrong lately (see ``patterns.paused``): it waits for the owner. ``duration_ms`` is
    the file's length and ``marks`` its chapters (None while not known): a run that breaks the limit every automatic
    send keeps (``credits_rules.automatic_problem``: credits of ten seconds or more that start in the second half and
    leave the player nothing to get wrong, an intro that ends in the first) is left for the owner,
    whoever found it (nothing is checked while the length is 0, unknown). A kind in ``removed`` is one whose Plex skip
    the owner took out of the episode (``approvals.remove_plex_skip``): nothing of that kind is ever sent there."""
    if any(is_owner_span(r) for r in result.ranges):
        # An exact skip the owner set is theirs alone: it is never sent, replaced or worked around automatically.
        return {}, ["You set a skip yourself, so sending it is up to you."]
    if any(r.action == "skip" and r.review_status == "approved" for r in result.ranges):
        return {}, ["You already approved part of it, so sending it is up to you."]
    runs, notes = {}, []
    for kind in KINDS:
        if kind in removed:
            notes.append(NO_SKIP_NOTE.format(kind=kind))
            continue
        if kind in paused:
            notes.append(consensus.PAUSED_NOTE)
            continue
        if kind in deferred:
            notes.append(f"The {kind} was cross-checked against other sources, so that is what gets sent.")
            continue
        sure = sorted(
            (r for r in result.ranges if r.kind == kind and is_sure(r, decided)), key=lambda r: (r.start_ms, r.id)
        )
        if not sure:
            continue
        if any(a.end_ms != b.start_ms for a, b in zip(sure, sure[1:], strict=False)):
            notes.append(f"The confirmed {kind} has gaps in it, so it needs your approval.")
            continue
        first, last = sure[0].start_ms, sure[-1].end_ms
        other = _agreed_span(result, kind)
        if other is not None and (
            abs(other[0] - first) > consensus.EDGE_MS or abs(other[1] - last) > consensus.EDGE_MS
        ):
            notes.append(
                f"Other sources agree on a different {kind} than the confirmed one, so it needs your approval."
            )
            continue
        if any(
            (r.locked or r.id in decided) and _meets(r.start_ms, r.end_ms, first, last) for r in result.ranges
        ) or any(_meets(start, end, first, last) for start, end in keeps):
            notes.append(f"You changed, locked or keep something in the {kind}, so it needs your approval.")
            continue
        why = credits_rules.automatic_problem(kind, first, last, duration_ms, marks)
        if why:
            notes.append(why)
            continue
        if last - first < consensus.MIN_CONFIRMED_MS:
            notes.append(
                f"Only {(last - first) / 1000:.0f} seconds of the {kind} were confirmed by comparing episodes, "
                "which is too little to send by itself, so it needs your approval."
            )
            continue
        runs[kind] = sure
    return runs, notes


def _agreed_span(result, kind):
    """``(start, end)`` of the span several sources agree on for ``kind`` (``consensus``), sure or not, or None."""
    agreed = {e.id for e in result.evidence if len((e.metrics.get("consensus") or {}).get("signals", ())) >= 2}
    return next(
        (
            (r.start_ms, r.end_ms)
            for r in result.ranges
            if r.kind == kind
            and r.action == "skip"
            and r.review_status == "proposed"
            and tuple(r.suggested_by) == (consensus.SOURCE_NAME,)
            and any(i in agreed for i in r.evidence_ids)
        ),
        None,
    )


def _exact_span(kind, start_ms, end_ms, tracks, follows=False):
    """The exact skip of Reprise's own these times become when it is approved; ``follows``: a scene comes after these
    credits, so they end where they say."""
    return DecisionRange(
        f"auto-{kind}",
        kind,
        "skip",
        start_ms,
        end_ms,
        "approved",
        True,
        ORIGIN_OWNER,
        REASON_SCENE_FOLLOWS if follows else REASON_OWNER_SPAN,
        "Set by you",
        (),
        tracks,
    )


def _tracks(bindings):
    return tuple(sorted({identity.audio_stream_id for identity, _server, _meta in bindings}))


def label_of(meta):
    """An episode as a person names it ("Show S01E02"), from its stored metadata."""
    show, season, episode = meta.get("show_title"), meta.get("season"), meta.get("episode")
    if show and isinstance(season, int) and isinstance(episode, int):
        return f"{show} S{season:02d}E{episode:02d}"
    return str(meta.get("title") or show or "an episode")


def _transient(exc):
    """True for a failure that says nothing about the episode itself: Plex or its database was busy or unreachable."""
    return isinstance(exc, OSError | sqlite3.OperationalError)


class AutoSender:
    """Looks at the episodes whose analysis changed and sends the sure ones, one at a time."""

    TABLE = _ATTEMPTS_TABLE  # where this sender writes down what it decided (a fixed name, never request data)
    # ``(version id, now)``: True while the episode has to wait for its next picks (``SelfReliance.before_send``).
    before_send: Callable[[str, float], bool] | None = None
    # What somebody talking under a skip does to it (``talkunder.TalkUnder``), and the kinds Reprise may set exact
    # skips for, which a skip of Plex's own with talk under it needs.
    talk = None
    plex_kinds: Callable[[], tuple] = tuple

    def __init__(
        self,
        service,
        concerns,
        state,
        *,
        config_dir,
        enabled=lambda: True,
        clock=time.time,
        backup=None,
        hold=None,
        defer=lambda: (),
    ):
        self.service, self.concerns, self.state = service, concerns, state
        self.config_dir = config_dir
        self._enabled = enabled
        self._defer = defer  # the kinds whose sure cross-checked span another sender sends (see ``sure_runs``)
        self._hold = hold or (lambda: None)  # a sentence while something (Plex playing) asks sending to wait
        self._clock = clock
        self._backup = backup or plexbackup.ensure_daily_backup
        self._backup_retry_at, self._backup_error = 0.0, ""
        with service.store.transaction() as conn:
            conn.execute(_attempts_ddl(self.TABLE))

    # ── whether it may send at all ────────────────────────────────────────────────────────────────────────────────

    def blocked(self, now=None):
        """A plain sentence that says why nothing is being sent automatically right now, or None while it can."""
        now = self._clock() if now is None else now
        publisher = self.service.publisher
        if not self._enabled():
            return "Automatic sending is switched off."
        if publisher is None or not publisher.writes_enabled:
            return "Sending to Plex is switched off, so nothing is sent."
        if publisher.unfinished_writes():
            return "A change to Plex was cut off and has to be checked first."
        if held := self._hold():
            return held
        if now < self._backup_retry_at:
            return "Waiting: Reprise could not back up Plex's database."
        pause = self.state.get("send_pause")
        if pause and now < pause["until"]:
            return pause["why"]
        return None

    def _pause(self, now, seconds, why):
        self.state.put("send_pause", {"until": now + seconds, "why": why})

    # ── the pass ──────────────────────────────────────────────────────────────────────────────────────────────────

    def sweep(self, now=None):
        """Look at the episodes whose analysis changed and send the sure ones. Returns how many were sent."""
        now = self._clock() if now is None else now
        self._forget_lifted_declines()
        self._finish_interrupted(now)
        if self.blocked(now):
            return 0
        sent = 0
        for version_id, revision in self._pending(now, LOOKS_PER_PASS):
            if is_shutting_down() or self.blocked(now):
                break
            try:
                outcome = self._consider(version_id, revision, now)
            except Exception:
                logger.opt(exception=True).warning(
                    "Reprise could not decide whether to send an episode to Plex by itself. It will look again later"
                )
                self._retry(version_id, revision, "Something unexpected stopped the check.", now)
                continue
            if outcome == "sent":
                sent += 1
                if sent >= SENDS_PER_PASS:
                    break
        return sent

    def _pending(self, now, limit):
        """``[(episode, revision)]`` of the complete results nobody has looked at yet, or whose look is due again."""
        with self.service.store.marker_store._reading() as conn:
            rows = conn.execute(
                "SELECT r.version_id AS version_id, r.revision AS revision FROM reprise_decision_results r "
                f"LEFT JOIN {self.TABLE} a ON a.version_id=r.version_id AND a.revision=r.revision "
                f"WHERE r.status='complete' AND r.policy_version IN ({','.join('?' for _ in ACCEPTED_POLICY_VERSIONS)}) "
                "AND (a.version_id IS NULL OR (a.outcome IN ('retry','failed') AND a.retry_after<=?)) "
                "AND EXISTS (SELECT 1 FROM reprise_bindings b WHERE b.version_id=r.version_id AND b.active=1) "
                "ORDER BY r.rowid LIMIT ?",
                (*ACCEPTED_POLICY_VERSIONS, now, limit),
            ).fetchall()
        return [(row["version_id"], row["revision"]) for row in rows]

    # ── one episode ───────────────────────────────────────────────────────────────────────────────────────────────

    def _consider(self, version_id, revision, now):
        """Decide about one episode and send it when it is sure. Returns ``sent``, ``already`` (Plex holds exactly
        what was found), ``declined``, ``retry``, ``failed`` or ``waiting`` (nothing could be decided now; nothing was
        recorded)."""
        vetted = self._vet(version_id, revision, now)
        if isinstance(vetted, str):
            return vetted
        result, bindings, meta = vetted
        return self._decide(version_id, revision, result, bindings, meta, now)

    def _vet(self, version_id, revision, now):
        """``(result, bindings, meta)`` of an episode that may be looked at, or the outcome (already recorded) of why
        it may not: a film, a special, an analysis that is not current, an episode already sent, undone or unfinished."""
        service, store, publisher = self.service, self.service.store, self.service.publisher
        result = store.get_result(version_id)
        if result is None or result.result_revision != revision:
            return self._retry(version_id, revision, "It changed while Reprise was looking at it.", now, wait=60)
        version, bindings = store.get_media(version_id), service._bindings(version_id)
        if not version or not bindings:
            return self._retry(version_id, revision, "It is not in the library right now.", now)
        meta = bindings[0][2]
        if meta.get("kind") == "movie":
            return self._decline(version_id, revision, "Films are never sent to Plex automatically.", now)
        if meta.get("season") == 0:
            return self._decline(version_id, revision, "Specials are never sent to Plex automatically.", now)
        copies = store.other_copies(version_id)
        if (
            result.analysis_status != "complete"
            or result.freshness != "current"
            or not service._references_current(result)
            or not all(service._valid_binding(version, *b) for b in bindings)
        ):
            return self._retry(version_id, revision, "Its analysis is not current yet.", now)
        for held in (publisher.automatic_hold(v) for v in (version_id, *copies)):
            if held:  # one change was sent for all the copies together: any copy's history holds them all
                return self._decline(version_id, revision, held, now)
        # One change is sent for all the copies together, so all of them are brought up to date first.
        if self.before_send and any([self.before_send(v, now) for v in (version_id, *copies)]):
            return "waiting"
        return result, bindings, meta

    def _deferred(self, result):
        """The kinds whose sure cross-checked span the local sender sends instead of the confirmed pieces."""
        from .consensus import SOURCE_NAME
        from .service import confident_picks

        offered = set(self._defer())
        return (
            frozenset(
                r.kind for r in confident_picks(result.ranges, result.evidence) if r.suggested_by == (SOURCE_NAME,)
            )
            & offered
        )

    def _duration(self, version_id):
        """The length of the episode's file in milliseconds (0 when it is not known)."""
        media = self.service.store.get_media(version_id)
        return media.duration_ms if media else 0

    def _marks(self, version_id):
        """The file's chapters as the cross-check read them (empty for a file without), or None while they were not
        read: the publisher then checks them itself before anything reaches Plex."""
        return self.service.store.chapters_of([version_id]).get(version_id)

    def _removed(self, version_id):
        """The kinds whose Plex skip the owner removed from this episode: never sent again (see ``sure_runs``)."""
        return frozenset(self.service.store.no_skip([version_id]).get(version_id, ()))

    def _runs(self, version_id, result, bindings, meta):
        """``({kind: pieces}, notes)``: what may be sent from one copy of an episode (see ``sure_runs``)."""
        store = self.service.store
        runs, notes = sure_runs(
            result,
            store.owner_decided_ids(version_id),
            store.owner_keep_ranges(version_id),
            self._deferred(result),
            _paused(self.service, bindings, meta) | _compared_off(self.service, bindings, meta),
            self._duration(version_id),
            self._removed(version_id),
            self._marks(version_id),
        )
        return runs, notes or ["Reprise isn't sure about any of it."]

    def _decide(self, version_id, revision, result, bindings, meta, now):
        """The sure matches of one vetted episode, sent when Plex can take them exactly as they were found."""
        runs, notes = self._runs(version_id, result, bindings, meta)
        if not runs:
            return self._decline(version_id, revision, " ".join(notes), now)
        return self._dispatch(version_id, revision, result, bindings, meta, runs, now)

    def _dispatch(self, version_id, revision, result, bindings, meta, runs, now):
        """Send ``runs`` (``{kind: pieces}``) when Plex can take them exactly and today's backup exists."""
        versions = (version_id, *self.service.store.other_copies(version_id))
        heard = self._off_talk(versions, result, bindings, runs, now)
        if heard is None:
            return self._retry(version_id, revision, "It can't yet be told where somebody talks under it.", now)
        runs, moves, plex, notes = heard
        if not runs:
            return self._decline(version_id, revision, " ".join(notes) or "There is nothing to send.", now)
        sending = self._as_sent(version_id, bindings, runs, moves)
        kinds, why = self._projectable(result, bindings, sending)
        if not kinds:
            return self._decline(version_id, revision, why, now)
        copies = self._copies(version_id, revision, runs, moves, plex, kinds, now)
        if isinstance(copies, str):
            return copies
        cfg = self.service.registry.get_config(bindings[0][1])
        database = plex_db.PlexMarkerPublisher.db_path_for(cfg) if cfg else None
        if not database:
            return self._decline(version_id, revision, "Reprise can't see Plex's database folder.", now)
        if not self._backed_up(database, now):
            return "waiting"
        pieces = [piece for kind in kinds for piece in sending[kind]]
        outcome = self._send(version_id, revision, bindings[0][0], label_of(meta), kinds, pieces, now, copies)
        if outcome == "sent" and (moved := [kind for kind in kinds if kind in moves]):
            self.talk.sent(version_id, moved)
            logger.info(
                "Reprise moved the {} skip of {} off the talk under it: {}",
                " and ".join(moved),
                label_of(meta),
                ", ".join(f"{sending[k][0].start_ms}-{sending[k][-1].end_ms} ms" for k in moved),
            )
        return outcome

    def _off_talk(self, versions, result, bindings, runs, now):
        """``(runs, moves, plex, notes)`` once the talk under them is heard about (``talkunder``): without the kinds that
        may not be sent, with the skips of Plex's own that have to be moved off talk (their kinds are in ``plex``), and
        in ``moves`` the kinds that do not run where their pieces do. None when it cannot be told now."""
        kept, moves, plex, notes = dict(runs), {}, set(), []
        if not self.talk:
            return kept, moves, plex, notes
        for kind, pieces in runs.items():
            verdict = self.talk.apply(versions, kind, pieces[0].start_ms, pieces[-1].end_ms)
            if verdict.action == "wait":
                return None
            why = verdict.note
            span = pieces[0].start_ms, pieces[-1].end_ms
            if verdict.action == "move" and not (why := self._moved_problem(versions, kind, verdict, span)):
                moves[kind] = verdict
            elif verdict.action != "keep":
                notes.append(why)
                del kept[kind]
        # A sender whose own kinds were all dropped sends nothing: a send of Plex's skips alone would be the episode's
        # one automatic send, so it is left to ``TalkSender``, after the others have had their turn.
        if not self.talk.moving() or (runs and not kept):
            return kept, moves, plex, notes
        store = self.service.store
        for kind, marker in self._plex_skips(versions[0], result, bindings).items():
            if kind in kept:
                continue
            start, end = marker["start_ms"], marker["end_ms"]
            if store.is_standing_skip(versions, kind, start, end):
                continue
            end = min(end_in_file(kind, end, self._duration(versions[0])), self._duration(versions[0]) or end)
            verdict = self.talk.apply(versions, kind, start, end)
            if verdict.action == "wait":
                return None
            if verdict.action == "nothing":
                line = verdict.line
                store.ask_about_talk(versions[0], kind, start, end, line.start_ms, line.text[:60], now)
                notes.append(verdict.note)
            elif verdict.action == "move":
                if why := self._moved_problem(versions, kind, verdict, (start, end)):
                    notes.append(why)
                    continue
                kept[kind] = [_exact_span(kind, start, end, _tracks(bindings))]
                moves[kind] = verdict
                plex.add(kind)
        return kept, moves, plex, notes

    def _plex_skips(self, version_id, result, bindings):
        """``{kind: marker}``: the skips of Plex's own of this episode that Reprise may set itself and nobody has
        decided about. A kind the owner is being asked about for another reason (Reprise found another skip than
        Plex's, or story under Plex's) is left to that question."""
        from .localvision import SOURCE_NAME as LOCAL_MODEL
        from .service import confident_picks

        store = self.service.store
        if any(is_owner_span(r) for r in result.ranges):
            return {}
        meta = bindings[0][2]
        closed = set(self._removed(version_id)) | _paused(self.service, bindings, meta)
        closed |= {row["kind"] for row in store.story_under_open([version_id]).get(version_id, ())}
        closed |= store.talk_asked_kinds(version_id)
        if store.story_under_kept([version_id]):
            closed.add("credits")
        decided = store.owner_decided_ids(version_id)
        sure = {r.id for r in confident_picks(result.ranges, result.evidence)}
        keeps = [*store.owner_keep_ranges(version_id), *((r.start_ms, r.end_ms) for r in result.ranges if protects(r))]
        found = {}
        for kind in self.plex_kinds():
            markers = [w for w in meta.get("candidates", ()) if w.get("kind") == kind]
            if kind in closed or len(markers) != 1:
                continue
            start, end = markers[0]["start_ms"], markers[0]["end_ms"]
            ranges = [r for r in result.ranges if r.kind == kind and r.action == "skip"]
            asked = any(
                r.origin != ORIGIN_PLEX
                and r.review_status == "proposed"
                and not (r.suggested_by == (LOCAL_MODEL,) and r.id not in sure)  # a lone guess is no question
                and (abs(r.start_ms - start) > consensus.EDGE_MS or abs(r.end_ms - end) > consensus.EDGE_MS)
                for r in ranges
            )
            if asked or any(r.review_status != "proposed" or r.locked or r.id in decided for r in ranges):
                continue
            if not any(_meets(a, b, start, end) for a, b in keeps):
                found[kind] = markers[0]
        return found

    def _moved_problem(self, versions, kind, move, found):
        """Why the skip ``found`` may not be sent moved on one of the episode's files, or None."""
        end = found[1] if move.end_ms is None else move.end_ms
        for version_id in versions:
            if why := credits_rules.automatic_problem(
                kind,
                move.start_ms,
                end,
                self._duration(version_id),
                self._marks(version_id),
                scene_follows=move.end_ms is not None,
                unmoved=found,
            ):
                return why
        return None

    def _as_sent(self, version_id, bindings, runs, moves):
        """What one file is sent: ``runs`` as they are, or, when a kind was moved, every kind as an exact skip (one
        approval then covers them all)."""
        if not moves:
            return runs
        duration, tracks = self._duration(version_id), _tracks(bindings)
        sending = {}
        for kind, pieces in runs.items():
            move = moves.get(kind)
            if not move and is_owner_span(pieces[0]):
                sending[kind] = pieces
                continue
            start = move.start_ms if move else pieces[0].start_ms
            ended_early = bool(move) and move.end_ms is not None
            end = move.end_ms if ended_early else pieces[-1].end_ms
            # Plex must hold these credits where they end and not run them on to the end of the file
            follows = (
                kind == "credits"
                and end < duration - plex_db.FINAL_TOLERANCE_MS
                and (ended_early or duration - end < OWNER_TAIL_MS)
            )
            sending[kind] = [_exact_span(kind, start, end, tracks, follows)]
        return sending

    def _copies(self, version_id, revision, runs, moves, plex, kinds, now):
        """The other copies of the episode, each ready to be sent together with this one (``[_Copy]``, empty when this
        is its only file), or the outcome (already recorded) when they cannot be: Plex keeps one set of skips for the
        episode, so every copy must be current and sure of exactly the same skips, or nothing is sent."""
        service, store = self.service, self.service.store
        found = []
        for other in store.other_copies(version_id):
            result, version, bindings = store.get_result(other), store.get_media(other), service._bindings(other)
            if (
                result is None
                or not version
                or not bindings
                or result.analysis_status != "complete"
                or result.freshness != "current"
                or not service._references_current(result)
                or not all(service._valid_binding(version, *b) for b in bindings)
            ):
                return self._decline(version_id, revision, COPIES_NOTE, now)
            theirs, _ = self._runs(other, result, bindings, bindings[0][2])
            if plex:  # a skip of Plex's own is the episode's: every file must be as free to move it
                theirs.update({kind: runs[kind] for kind in self._plex_skips(other, result, bindings) if kind in plex})
            same = all(
                kind in theirs
                and (theirs[kind][0].start_ms, theirs[kind][-1].end_ms)
                == (runs[kind][0].start_ms, runs[kind][-1].end_ms)
                for kind in kinds
            )
            if same:
                theirs = self._as_sent(other, bindings, {kind: theirs[kind] for kind in kinds}, moves)
            if not same or self._projectable(result, bindings, theirs)[0] != kinds:
                return self._decline(version_id, revision, COPIES_NOTE, now)
            found.append(_Copy(other, result.result_revision, bindings, [p for k in kinds for p in theirs[k]]))
        return found

    def _projectable(self, result, bindings, runs):
        """``(kinds, why)``: the kinds Plex could take exactly as they were found, and the reason when none can."""
        good, why = [], []
        for kind in KINDS:
            if kind not in runs:
                continue
            try:
                self._shape(result, bindings, runs, [kind])
                good.append(kind)
            except ValueError as exc:
                why.append(f"The {kind} can't be sent. {owner_sentence(exc)}")
        if len(good) > 1:
            try:
                self._shape(result, bindings, runs, good)
            except ValueError:
                good = good[:1]
        return good, " ".join(why) or "Plex can't take it exactly."

    @staticmethod
    def _shape(result, bindings, runs, kinds):
        """A dry run of the publisher's own rule: with only these runs approved (and the exact skips they become added),
        every audio track must project to exactly what is to be sent. Raises ``ValueError`` when it does not. Nothing is
        stored."""
        spans = tuple(p for kind in kinds for p in runs[kind] if is_owner_span(p))
        result = replace(result, ranges=(*result.ranges, *spans))
        approved = {piece.id for kind in kinds for piece in runs[kind]}
        trial = replace(
            result,
            ranges=tuple(replace(r, review_status="approved") if r.id in approved else r for r in result.ranges),
        )
        shapes = set()
        for identity, _server, _meta in bindings:
            projected = plex_projection(trial, identity, eligible_ranges(trial, identity.audio_stream_id))
            shapes.add(tuple((p.kind, p.start_ms, p.end_ms) for p in projected))
        if len(shapes) != 1:
            raise ValueError("The audio tracks disagree about where it is")
        found = {kind: (runs[kind][0].start_ms, runs[kind][-1].end_ms) for kind in kinds}
        if {kind: (start, end) for kind, start, end in next(iter(shapes))} != found:
            raise ValueError("Plex would store it a little differently from what Reprise found")

    # ── the backup ────────────────────────────────────────────────────────────────────────────────────────────────

    def _backed_up(self, database, now):
        """True when today's backup of Plex's database exists (made now if need be); when it cannot be made, nothing
        is written, the owner is told once, and the next try is later."""
        if now < self._backup_retry_at:
            return False
        try:
            self._backup(database, plexbackup.backup_dir(self.config_dir), now=now)
        except Exception as exc:
            reason = str(exc) if isinstance(exc, plexbackup.BackupFailed) else "Plex's database could not be backed up."
            if not isinstance(exc, plexbackup.BackupFailed):
                logger.opt(exception=True).warning("The backup of Plex's database failed unexpectedly")
            self._backup_error = reason
            self._backup_retry_at = now + BACKUP_RETRY_S
            self.concerns.raise_problem(
                BACKUP_KEY,
                "Plex backup failed",
                f"Reprise could not back up Plex's database, so it sent nothing to Plex. {reason} It will try again soon.",
            )
            return False
        self._backup_retry_at = 0.0
        self.concerns.resolve(BACKUP_KEY, "Plex's database was backed up again. Automatic sending works again.")
        return True

    # ── the write ─────────────────────────────────────────────────────────────────────────────────────────────────

    def _send(self, version_id, revision, identity, label, kinds, pieces, now, copies=()):
        # Written first, so a restart in the middle of the steps below can find what was approved and take it back.
        earlier = self._attempt(version_id, revision)
        tries = earlier["tries"] if earlier else 0
        self._record(version_id, revision, "working", now=now, tries=tries, range_ids=[p.id for p in pieces])
        try:
            ids, new_revision = self._approve(version_id, revision, pieces, now)
        except ReviewRefused as exc:
            return self._decline(version_id, revision, f"It can't be sent. {owner_sentence(exc)}", now)
        except (RevisionConflict, ValueError):
            return self._retry(version_id, revision, "It changed while Reprise was about to send it.", now, wait=60)
        for copy in copies:
            # Every copy is approved the same way and recorded as part of this send, so a restart can finish it.
            note = f"{GROUP}{version_id}:{revision}"
            self._record(
                copy.version_id, copy.revision, "working", note, now=now, range_ids=[p.id for p in copy.pieces]
            )
            try:
                copy.ids, copy.new_revision = self._approve(copy.version_id, copy.revision, copy.pieces, now)
                self._record(copy.version_id, copy.revision, "working", note, now=now, range_ids=copy.ids)
            except (ReviewRefused, RevisionConflict, ValueError) as exc:
                self._take_back_all(version_id, new_revision, ids, copies)
                if isinstance(exc, ReviewRefused):
                    outcome = self._decline(version_id, revision, f"It can't be sent. {owner_sentence(exc)}", now)
                else:
                    outcome = self._retry(
                        version_id, revision, "It changed while Reprise was about to send it.", now, wait=60
                    )
                self._settle_copies(version_id, revision, copies, now)
                return outcome
        return self._publish(version_id, revision, new_revision, identity, label, kinds, ids, now, copies)

    def _approve(self, version_id, revision, pieces, now):
        """Approve what is to be sent, as Reprise: the confirmed pieces as they are, anything else as the exact skip it
        is, through the review the owner's "approve the confident ones" uses. ``(ids, the episode's revision then)``."""
        from .approvals import _hold_edits

        store = self.service.store
        if not is_owner_span(pieces[0]):
            ids = [piece.id for piece in pieces]
            return ids, store.auto_approve(version_id, revision, ids).result_revision
        result = store.get_result(version_id)
        if result is None or result.result_revision != revision:
            raise RevisionConflict("result changed")
        edits = list(_hold_edits(result.ranges).values())
        edits += [
            {
                "range_id": None,
                "kind": piece.kind,
                "start_ms": piece.start_ms,
                "end_ms": piece.end_ms,
                "review_status": "approved",
                "acknowledge_owner_span": True,
                **({"scene_follows": True} if scene_follows(piece) else {}),
            }
            for piece in pieces
        ]
        saved = self.service.review(version_id, revision, edits, AUTO_ACTOR)
        kinds = {piece.kind for piece in pieces}
        ids = [r.id for r in saved.ranges if is_owner_span(r) and r.review_status == "approved" and r.kind in kinds]
        earlier = self._attempt(version_id, revision)
        self._record(version_id, revision, "working", now=now, tries=earlier["tries"] if earlier else 0, range_ids=ids)
        return ids, saved.result_revision

    def _publish(self, version_id, revision, new_revision, identity, label, kinds, ids, now, copies=()):
        """Prepare and apply what was approved (on every copy together), the journal naming Reprise as the actor; put it
        all back when it does not reach Plex. The copies' records end the way the episode's own does."""
        outcome = self._publish_one(version_id, revision, new_revision, identity, label, kinds, ids, now, copies)
        self._settle_copies(version_id, revision, copies, now)
        return outcome

    def _publish_one(self, version_id, revision, new_revision, identity, label, kinds, ids, now, copies):
        publisher = self.service.publisher
        try:
            change = publisher.prepare(version_id, new_revision, identity, AUTO_ACTOR)
        except NothingToPublish:
            # Plex holds exactly what was approved: there is nothing to send and nothing went wrong.
            back = self._take_back_all(version_id, new_revision, ids, copies)
            return self._already(version_id, (revision, back), now)
        except Exception as exc:
            # Nothing was written to Plex: take the approval back and leave the episode as it was.
            back = self._take_back_all(version_id, new_revision, ids, copies)
            if _transient(exc):
                return self._wait_for_plex(version_id, revision, now)
            if needs_fresh_analysis(exc):
                return self._stale(version_id, (revision, back), now)
            return self._fail(version_id, (revision, back), owner_sentence(exc), now)
        try:
            publisher.apply(change["id"], AUTO_ACTOR)
        except Exception as exc:
            return self._after_failed_apply(
                version_id, revision, new_revision, ids, change["id"], label, exc, now, copies
            )
        self._sent(version_id, revision, new_revision, change["id"], ids, now)
        logger.info("Reprise sent the {} of {} to Plex automatically", " and ".join(kinds), label)
        return "sent"

    def _after_failed_apply(self, version_id, revision, new_revision, ids, change_id, label, exc, now, copies=()):
        """The write raised. Plex is only ever read from here: ask the journal where the change stands."""
        publisher = self.service.publisher
        try:
            settled = publisher.recover(change_id, AUTO_ACTOR)["state"]
        except Exception:
            logger.opt(exception=True).warning("Reprise could not tell whether an automatic change reached Plex")
            settled = "uncertain"
        if settled == "applied":
            self._sent(version_id, revision, new_revision, change_id, ids, now)
            return "sent"
        if settled in ("prepared", "not_applied"):
            if settled == "prepared":
                try:
                    publisher.abandon(change_id, AUTO_ACTOR)
                except Exception:
                    logger.opt(exception=True).warning("Reprise could not close an automatic change that never started")
            back = self._take_back_all(version_id, new_revision, ids, copies)
            if _transient(exc) or plex_moved_on(exc):
                return self._wait_for_plex(version_id, revision, now)
            if needs_fresh_analysis(exc):
                return self._stale(version_id, (revision, back), now)
            self._refused(label, now)
            return self._fail(version_id, (revision, back), owner_sentence(exc), now)
        # Plex may or may not hold the change. Nothing is repeated or undone from here; the owner decides.
        self._uncertain(version_id, revision, change_id, ids, now)
        return "uncertain"

    def _refused(self, label, now):
        """Plex turned a change down: pause for a while (longer when it keeps happening) and tell the owner once."""
        refusals = self.state.get("send_refusals", 0) + 1
        self.state.put("send_refusals", refusals)
        repeated = refusals >= REPEATED_REFUSALS
        wait = REPEATED_REFUSAL_PAUSE_S if repeated else REFUSED_PAUSE_S
        self._pause(now, wait, "Paused for a while because Plex refused an automatic change.")
        self.concerns.raise_problem(
            REFUSED_KEY,
            "Plex refused an automatic change",
            f"Plex refused a change Reprise tried to send automatically for {label}. Nothing in Plex was changed. "
            f"Reprise paused automatic sending for {'6 hours' if repeated else '30 minutes'}.",
        )

    def _uncertain(self, version_id, revision, change_id, ids, now):
        """Nobody can tell whether Plex took a change: it is not repeated or undone, sending pauses for a while and the
        owner is told once (a later change that Plex accepts does not make this one certain, so it never clears)."""
        self._record(
            version_id,
            revision,
            "uncertain",
            "Reprise can't tell whether Plex took it.",
            now=now,
            range_ids=ids,
            change_id=change_id,
        )
        self._pause(now, UNCERTAIN_PAUSE_S, "Paused for a while because Reprise can't tell whether Plex took a change.")
        bindings = self.service._bindings(version_id)
        label = label_of(bindings[0][2]) if bindings else "an episode"
        self.concerns.raise_problem(
            f"{UNCERTAIN_KEY}:{version_id}",
            "Check an automatic change in Plex",
            f"Reprise can't tell whether Plex took the automatic change for {label}. It paused automatic sending for "
            "6 hours and won't send it again. Check the episode in Reprise.",
        )

    def _wait_for_plex(self, version_id, revision, now):
        """Plex or its database could not be reached: nothing is recorded, so the episode comes up again soon."""
        self._pause(now, PLEX_RETRY_S, "Waiting a few minutes because Plex couldn't be reached.")
        with self.service.store.transaction() as conn:
            conn.execute(
                f"DELETE FROM {self.TABLE} WHERE version_id=? AND revision=? AND outcome='working'",
                (version_id, revision),
            )
        return "waiting"

    def _take_back(self, version_id, revision, ids):
        """Undo the automatic approval of what was not sent after all (never an owner's own decision): the exact skips
        Reprise made go, as if never set, else the confirmed pieces go back to proposed. Returns the revision the
        episode is at afterwards (taking an approval back moves it on)."""
        try:
            if self.service.store.discard_owner_spans(version_id, revision, AUTO_ACTOR) is None:
                self.service.store.auto_unapprove(version_id, revision, ids)
        except RevisionConflict:
            logger.info("Reprise left an automatic approval alone: the episode was changed by hand since")
        except Exception:
            logger.opt(exception=True).warning("Reprise could not take back an automatic approval")
        result = self.service.store.get_result(version_id)
        return result.result_revision if result else revision

    def _already(self, version_id, revisions, now):
        """Plex holds exactly what was found, so there is nothing to send and nothing went wrong: done for these
        revisions, with no alert and no retry."""
        for revision in dict.fromkeys(revisions):
            self._record(version_id, revision, "already", "Plex already has exactly this skip.", now=now)
        return "already"

    def _sent(self, version_id, revision, new_revision, change_id, ids, now):
        for number in (revision, new_revision):
            self._record(version_id, number, "sent", now=now, range_ids=ids, change_id=change_id)
        self.state.put("send_refusals", 0)
        self.concerns.resolve(REFUSED_KEY, "Plex accepted an automatic change again. Nothing more to do.")

    # ── after a restart ───────────────────────────────────────────────────────────────────────────────────────────

    def _finish_interrupted(self, now):
        with self.service.store.marker_store._reading() as conn:
            rows = conn.execute(
                f"SELECT version_id,revision,detail,range_ids FROM {self.TABLE} WHERE outcome='working'"
            ).fetchall()
        # The sends' own records first: a copy's record ends the way the send it was part of ended.
        for row in sorted(rows, key=lambda r: r["detail"].startswith(GROUP)):
            try:
                ids = json.loads(row["range_ids"])
                if row["detail"].startswith(GROUP):
                    self._finish_copy(row["version_id"], row["revision"], ids, row["detail"], now)
                else:
                    self._finish_one(row["version_id"], row["revision"], ids, now)
            except Exception:
                logger.opt(exception=True).warning("Reprise could not finish an automatic send that was cut off")

    def _finish_copy(self, version_id, revision, ids, detail, now):
        """A copy that was approved as part of a send a restart cut off: it ends the way that send ended (sent, not
        known, or put back and left as it was)."""
        lead, _, lead_revision = detail.removeprefix(GROUP).rpartition(":")
        row = self._attempt(lead, int(lead_revision))
        outcome = row["outcome"] if row else None
        if outcome == "working":
            return
        if outcome in ("sent", "uncertain"):
            for number in (revision, revision + 1):
                self._record(
                    version_id, number, outcome, row["detail"], now=now, range_ids=ids, change_id=row["change_id"]
                )
            return
        back = self._take_back(version_id, revision + 1, ids)
        for number in dict.fromkeys((revision, back)):
            self._record(
                version_id,
                number,
                "failed",
                "It was cut off before it reached Plex.",
                now=now,
                wait=FAILED_RETRY_S,
                tries=1,
            )

    def _finish_one(self, version_id, revision, ids, now):
        """An automatic send was cut off by a restart. Plex is only read: a change that never started is closed, one
        that was being written is classified, and an approval that went nowhere is taken back."""
        publisher = self.service.publisher
        mine = [
            c for c in publisher.list_changes(version_id) if c["actor"] == AUTO_ACTOR and c["revision"] == revision + 1
        ]
        change = mine[-1] if mine else None
        state = change["state"] if change else None
        if state == "applying":
            state = publisher.recover(change["id"], AUTO_ACTOR)["state"]
        if state == "prepared":
            publisher.abandon(change["id"], AUTO_ACTOR)
            state = "not_applied"
        if state == "applied":
            self._sent(version_id, revision, revision + 1, change["id"], ids, now)
        elif state in (None, "not_applied"):
            back = self._take_back(version_id, revision + 1, ids)
            self._fail(version_id, (revision, back), "It was cut off before it reached Plex.", now)
        else:
            self._uncertain(version_id, revision, change["id"], ids, now)

    # ── what was decided ──────────────────────────────────────────────────────────────────────────────────────────

    def _attempt(self, version_id, revision):
        with self.service.store.marker_store._reading() as conn:
            return conn.execute(
                f"SELECT outcome,detail,tries,retry_after,change_id,at FROM {self.TABLE} WHERE version_id=? AND revision=?",
                (version_id, revision),
            ).fetchone()

    def _take_back_all(self, version_id, revision, ids, copies):
        """Take the approval back on the episode and on each copy that was approved with it. Returns the episode's
        revision afterwards; each copy keeps its own in ``back``."""
        back = self._take_back(version_id, revision, ids)
        for copy in copies:
            if copy.new_revision is not None:
                copy.back = self._take_back(copy.version_id, copy.new_revision, copy.ids)
        return back

    def _settle_copies(self, version_id, revision, copies, now):
        """Write each copy's record the way the episode's own ended: what was decided for one file was decided for the
        episode, so no copy is looked at again by itself for the same revision."""
        row = self._attempt(version_id, revision) if copies else None
        for copy in copies:
            if row is None or copy.new_revision is None:
                with self.service.store.transaction() as conn:
                    conn.execute(
                        f"DELETE FROM {self.TABLE} WHERE version_id=? AND revision=? AND outcome='working'",
                        (copy.version_id, copy.revision),
                    )
                continue
            kept = row["outcome"] in ("sent", "uncertain")
            later = copy.new_revision if kept else copy.back
            wait = None if row["retry_after"] is None else row["retry_after"] - row["at"]
            for number in dict.fromkeys(n for n in (copy.revision, later) if n is not None):
                self._record(
                    copy.version_id,
                    number,
                    row["outcome"],
                    row["detail"],
                    now=row["at"],
                    wait=wait,
                    tries=row["tries"],
                    range_ids=copy.ids if kept else (),
                    change_id=row["change_id"],
                )

    def _forget_lifted_declines(self):
        """Once, forget the declines made by a rule that has been lifted (``LIFTED_DECLINES``), so those episodes are
        looked at again under today's rules."""
        if self.state.get(f"{LIFTED_KEY}:{self.TABLE}"):
            return
        with self.service.store.transaction() as conn:
            for note in LIFTED_DECLINES:
                conn.execute(f"DELETE FROM {self.TABLE} WHERE outcome='declined' AND detail=?", (note,))
        self.state.put(f"{LIFTED_KEY}:{self.TABLE}", True)

    def _record(
        self, version_id, revision, outcome, detail="", *, now, wait=None, tries=0, range_ids=(), change_id=None
    ):
        with self.service.store.transaction() as conn:
            conn.execute(
                f"INSERT OR REPLACE INTO {self.TABLE} VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    version_id,
                    revision,
                    outcome,
                    detail,
                    json.dumps(list(range_ids)),
                    change_id,
                    now,
                    None if wait is None else now + wait,
                    tries,
                ),
            )

    def _decline(self, version_id, revision, detail, now):
        """Final for this revision: it is left for the owner to approve."""
        self._record(version_id, revision, "declined", detail, now=now)
        return "declined"

    def _retry(self, version_id, revision, detail, now, wait=RECHECK_S):
        self._record(version_id, revision, "retry", detail, now=now, wait=wait)
        return "retry"

    def _fail(self, version_id, revisions, detail, now):
        """A send that did not work: tried again later, and left for the owner after a few failures. ``revisions`` are
        the numbers the episode went through (taking an approval back moves its revision on): all carry the record."""
        row = self._attempt(version_id, revisions[0])
        tries = (row["tries"] if row else 0) + 1
        final = tries >= FAILED_TRIES
        for revision in dict.fromkeys(revisions):
            if final:
                self._record(version_id, revision, "declined", detail, now=now, tries=tries)
            else:
                self._record(version_id, revision, "failed", detail, now=now, wait=FAILED_RETRY_S, tries=tries)
        return "declined" if final else "failed"

    def _stale(self, version_id, revisions, now):
        """The publisher refused a send because the episode changed since it was analysed (a copy, its file or the
        analysis itself moved on). Nothing reached Plex and the approval is back as it was. It is tried again later,
        by the same rule as any other failure (an episode whose analysis is not current is never tried, see ``_vet``),
        but it is not Plex's refusal and the owner can do nothing about it, so nobody is told."""
        return self._fail(version_id, revisions, CHANGED_NOTE, now)


# ── the local vision model's high-confidence skips ───────────────────────────────────────────────────────────────

# Whether the intro switch ("Send high-confidence intros to Plex automatically") is offered at all. It was held back until
# the local model's intros had been graded and none was unsafe (DESIGN.md, "Intro accuracy of the local check"). The
# switch itself stays off until the owner turns it on; with this False no intro is ever sent from the model.
INTRO_AUTOSEND_SAFE = True

LOCAL_FAILED_KEY = "local_send_failed"  # followed by the episode


def _automatic(item, decided):
    """An approved skip Reprise itself made and sent (the confirmed pieces of an earlier automatic send)."""
    return item.origin == "detector" and not item.locked and item.id not in decided


def local_runs(result, kinds, decided, duration_ms=0, marks=None):
    """What Reprise may send by itself from the AI model's High-confidence and the cross-checked sure suggestions in
    one result, as ``({kind: [pick]}, notes)``; ``decided`` is the set of range ids that are the owner's.

    Only the proposed skips the model alone suggested and rated High, or several sources agreed on (see
    ``service.confident_picks``), of the offered ``kinds``, one per kind. Nothing at all when the owner approved
    anything (a send would carry it along); the confirmed pieces Reprise approved itself in another kind do not count,
    and a kind with such pieces is left for the owner. A kind is left alone when the owner set, took back or turned
    down a skip for it, or when anything the owner keeps or locked, or (for the AI model alone) the analysis keeps,
    overlaps the pick; a cross-check has already weighed what the comparison could not confirm. A pick that breaks the
    limit every automatic send keeps (see ``sure_runs``, which says what ``marks`` are) is left for the owner. ``notes``
    say why, in plain words."""
    from .consensus import SOURCE_NAME as CROSS_CHECK
    from .policy import protects
    from .service import confident_picks

    approved = [r for r in result.ranges if r.action == "skip" and r.review_status == "approved"]
    if any(not _automatic(r, decided) for r in approved):
        return {}, ["You already approved something in it, so sending it is up to you."]
    confident = confident_picks(result.ranges, result.evidence)
    picks, notes = {}, []
    for kind in kinds:
        found = [r for r in confident if r.kind == kind]
        if not found:
            continue
        if any(is_owner_span(r) and r.kind == kind for r in result.ranges):
            notes.append(f"You set or took back the {kind} skip yourself, so it is up to you.")
        elif any(r.action == "skip" and r.kind == kind and r.review_status == "rejected" for r in result.ranges):
            notes.append(f"You turned down the {kind}, so it is left alone.")
        elif any(r.kind == kind for r in approved):
            notes.append(f"Part of the {kind} is already approved, so the rest needs your approval.")
        elif len(found) != 1:
            notes.append(f"Reprise found more than one sure {kind}, so it needs your approval.")
        elif any(
            (
                protects(r) or r.locked or r.id in decided
                if found[0].suggested_by == (CROSS_CHECK,)
                else r.action == "keep" or r.locked or r.id in decided
            )
            and _meets(r.start_ms, r.end_ms, *_span(found[0]))
            for r in result.ranges
        ):
            notes.append(f"Something is kept, locked or decided inside the {kind}, so it needs your approval.")
        elif why := credits_rules.automatic_problem(kind, *_span(found[0]), duration_ms, marks):
            notes.append(why)
        else:
            picks[kind] = found
    return picks, notes


def _span(item):
    return item.start_ms, item.end_ms


class LocalModelSender(AutoSender):
    """Sends the local vision model's High-confidence endings (and, once offered, intros) to Plex by itself.

    Each pick is first made the owner's own exact skip, through the same review the owner's "approve the confident
    ones" uses but with Reprise (``AUTO_ACTOR``) as the actor, and then published like any other automatic change, so
    the journal, the hold on a second automatic send and the report's Undo all recognise it. A pass that goes wrong
    after that takes the skip away again and tells the owner. It shares the pause, backup and refusal rules of the
    sender of sure matches, and keeps its own record of what it decided (it looks at results that sender already
    declined)."""

    TABLE = _LOCAL_ATTEMPTS_TABLE

    def __init__(self, service, concerns, state, *, config_dir, kinds, clock=time.time, backup=None, hold=None):
        self._kinds = kinds
        self._alerted = False
        super().__init__(
            service,
            concerns,
            state,
            config_dir=config_dir,
            enabled=lambda: bool(self.offered()),
            clock=clock,
            backup=backup,
            hold=hold,
        )

    def offered(self):
        """The kinds that may be sent now: what the owner switched on, and never an intro while those are not safe."""
        return tuple(kind for kind in self._kinds() if kind == "credits" or INTRO_AUTOSEND_SAFE)

    def _picks(self, version_id, result, bindings, kinds):
        """``({kind: [pick]}, notes)``: what this sender may send of this result."""
        return local_runs(
            result,
            kinds,
            self.service.store.owner_decided_ids(version_id),
            self._duration(version_id),
            self._marks(version_id),
        )

    def _runs(self, version_id, result, bindings, meta):
        paused = _paused(self.service, bindings, meta)
        removed = self._removed(version_id)
        picks, notes = self._picks(
            version_id, result, bindings, tuple(kind for kind in self.offered() if kind not in paused | removed)
        )
        notes += [NO_SKIP_NOTE.format(kind=kind) for kind in self.offered() if kind in removed]
        if paused and not picks:
            notes.append(consensus.PAUSED_NOTE)
        tracks = _tracks(bindings)
        runs = {kind: [_exact_span(kind, pick[0].start_ms, pick[0].end_ms, tracks)] for kind, pick in picks.items()}
        return runs, notes or ["The AI model isn't sure about any skip for it."]

    def _decline(self, version_id, revision, detail, now):
        outcome = super()._decline(version_id, revision, detail, now)
        # A failure told about this episode earlier is over: nothing will be tried again, it is left for the owner.
        self.concerns.resolve(f"{LOCAL_FAILED_KEY}:{version_id}", quiet=True)
        return outcome

    def _refused(self, label, now):
        self._alerted = True  # Plex's refusal is already told to the owner in its own words
        super()._refused(label, now)

    def _stale(self, version_id, revisions, now):
        self._alerted = True  # the episode changed under the send: nothing for the owner to do, so nothing to tell
        return super()._stale(version_id, revisions, now)

    def _fail(self, version_id, revisions, detail, now):
        outcome = super()._fail(version_id, revisions, detail, now)
        told, self._alerted = self._alerted, False
        if not told:
            bindings = self.service._bindings(version_id)
            label = label_of(bindings[0][2]) if bindings else "an episode"
            later = (
                "It won't try again. The skip waits for you in To approve."
                if outcome == "declined"
                else "It will try again later."
            )
            self.concerns.raise_problem(
                f"{LOCAL_FAILED_KEY}:{version_id}",
                "An automatic send didn't work",
                f"Reprise tried to send a skip for {label} on its own, but it didn't work. {detail} "
                f"It put everything back the way it was, so nothing changed in Plex. {later}",
            )
        return outcome

    def _sent(self, version_id, revision, new_revision, change_id, ids, now):
        super()._sent(version_id, revision, new_revision, change_id, ids, now)
        bindings = self.service._bindings(version_id)
        label = label_of(bindings[0][2]) if bindings else "an episode"
        self.concerns.resolve(f"{LOCAL_FAILED_KEY}:{version_id}", f"The skip for {label} was sent to Plex after all.")

    def _already(self, version_id, revisions, now):
        outcome = super()._already(version_id, revisions, now)
        bindings = self.service._bindings(version_id)
        label = label_of(bindings[0][2]) if bindings else "an episode"
        # A failure told about this episode earlier is over: Plex has the skip.
        self.concerns.resolve(f"{LOCAL_FAILED_KEY}:{version_id}", f"Plex already has the skip for {label}.")
        return outcome


def refine_picks(service, version_id, result, bindings, kinds, duration_ms, decided):
    """``({kind: [pick]}, notes)`` of the skips of Plex's that sources which are not the AI model agree on a more exact
    version of (see ``reviewrules.is_refinement``), for the ability that sends them by itself. Nothing for a kind the
    owner decided anything about, for Plex's marker when Reprise itself sent it earlier, or where a scene the owner
    protects or a story flag is involved."""
    from . import approvals, reviewrules
    from .consensus import SOURCE_NAME as CROSS_CHECK
    from .models import ORIGIN_PLEX
    from .policy import owner_blockers, protects

    store = service.store
    picks, notes = {}, []
    approved = [r for r in result.ranges if r.action == "skip" and r.review_status == "approved"]
    if any(not _automatic(r, decided) for r in approved):
        return {}, ["You already approved something in it, so sending it is up to you."]
    flagged = {f["kind"] for f in store.story_under_open([version_id]).get(version_id, ())}
    written = store.written_spans_by_episode([version_id]).get(version_id, ())
    checks = {e.id: e.metrics["consensus"] for e in result.evidence if e.metrics.get("consensus")}
    keeps = [
        (r.start_ms, r.end_ms)
        for r in result.ranges
        if r.action == "keep" and r.review_status != "rejected" and approvals._protected(r)
    ]
    identity, server, meta = bindings[0]
    owned = store.owned_answers(patterns.show_of(server, meta), meta.get("season"), version_id)
    for kind in kinds:
        marker = next(
            (r for r in result.ranges if r.origin == ORIGIN_PLEX and r.action == "skip" and r.kind == kind), None
        )
        best = next(
            (
                r
                for r in result.ranges
                if r.kind == kind
                and r.action == "skip"
                and r.review_status == "proposed"
                and r.suggested_by == (CROSS_CHECK,)
            ),
            None,
        )
        if marker is None or best is None or kind in flagged:
            continue
        if any(r.kind == kind and (r.review_status == "rejected" or is_owner_span(r)) for r in result.ranges):
            notes.append(f"You set or turned down the {kind} yourself, so it is up to you.")
            continue
        check = next((checks[e] for e in best.evidence_ids if e in checks), {})
        mark = (marker.start_ms, min(marker.end_ms, duration_ms) if duration_ms else marker.end_ms)
        own = any(k == kind and abs(a - mark[0]) <= 3000 and abs(b - mark[1]) <= 3000 for k, a, b in written)
        proposal = reviewrules.Proposal(
            kind,
            best.start_ms,
            best.end_ms,
            duration_ms,
            sure=False,
            ai_only=False,
            compared_only=False,
            sources=tuple(approvals._independent(best, check)),
            story=approvals._overlapping(*mark, keeps) > 3000,
            blocked=bool(owner_blockers(result.ranges, best)),
            marker=mark,
            own_marker=own,
            season_ms=tuple(e - s for s, e, _ in owned.get(kind, ())),
        )
        if not reviewrules.is_refinement(proposal):
            continue
        if why := credits_rules.automatic_problem(kind, *_span(best), duration_ms):
            notes.append(why)
        elif any(
            protects(r) and _meets(r.start_ms, r.end_ms, *_span(best)) for r in result.ranges if r.action == "keep"
        ):
            notes.append(f"Something is kept inside the {kind}, so it needs your approval.")
        else:
            picks[kind] = [best]
    return picks, notes


class RefineSender(LocalModelSender):
    """Once the ability ``same_segment_refine`` (see ``shadow``) is on, makes the exact skip the cross-check found out of
    Plex's own skip on the same stretch, the way ``LocalModelSender`` does for the local model's. It only looks while the
    ability acts; nothing is ever sent while it only watches."""

    TABLE = _REFINE_ATTEMPTS_TABLE

    def __init__(
        self, service, concerns, state, *, config_dir, kinds, acting, record, clock=time.time, backup=None, hold=None
    ):
        self._acting, self._record_of = acting, record
        super().__init__(
            service, concerns, state, config_dir=config_dir, kinds=kinds, clock=clock, backup=backup, hold=hold
        )

    def offered(self):
        return super().offered() if self._acting() else ()

    def _picks(self, version_id, result, bindings, kinds):
        return refine_picks(
            self.service,
            version_id,
            result,
            bindings,
            kinds,
            self._duration(version_id),
            self.service.store.owner_decided_ids(version_id),
        )

    def _sent(self, version_id, revision, new_revision, change_id, ids, now):
        from .shadow import SAME_SEGMENT

        super()._sent(version_id, revision, new_revision, change_id, ids, now)
        result = self.service.store.get_result(version_id)
        for kind in {r.kind for r in (result.ranges if result else ()) if r.id in ids}:
            self._record_of().mark_acted(SAME_SEGMENT, version_id, kind)


class TalkSender(LocalModelSender):
    """Once ability ``talk_inside`` is on, moves a skip of Plex's own off the talk under it in an episode no other
    sender sends (those move it with what they send). It looks at an episode when talk was found under one of its skips
    and every other sender that is on is done with it, and follows the local sender's switches and rules."""

    TABLE = _TALK_ATTEMPTS_TABLE

    def __init__(self, service, concerns, state, *, config_dir, kinds, others, clock=time.time, backup=None, hold=None):
        self._others = others
        super().__init__(
            service, concerns, state, config_dir=config_dir, kinds=kinds, clock=clock, backup=backup, hold=hold
        )

    def offered(self):
        return super().offered() if self.talk and self.talk.moving() else ()

    def _pending(self, now, limit):
        from .shadow import TALK_INSIDE

        done = "".join(
            f"AND EXISTS (SELECT 1 FROM {other.TABLE} o WHERE o.version_id=r.version_id AND o.revision=r.revision "
            "AND o.outcome IN ('declined','already','sent','uncertain')) "
            for other in self._others
            if other._enabled()
        )
        with self.service.store.marker_store._reading() as conn:
            rows = conn.execute(
                "SELECT r.version_id AS version_id, r.revision AS revision FROM reprise_decision_results r "
                "JOIN (SELECT version_id, MAX(at) AS at FROM reprise_shadow WHERE name=? AND claim=1 AND acted=0 "
                "GROUP BY version_id) f ON f.version_id=r.version_id "
                f"LEFT JOIN {self.TABLE} a ON a.version_id=r.version_id AND a.revision=r.revision "
                f"WHERE r.status='complete' AND r.policy_version IN ({','.join('?' for _ in ACCEPTED_POLICY_VERSIONS)}) "
                "AND (a.version_id IS NULL OR (a.outcome='declined' AND a.at<f.at) "
                "OR (a.outcome IN ('retry','failed') AND a.retry_after<=?)) "
                "AND EXISTS (SELECT 1 FROM reprise_bindings b WHERE b.version_id=r.version_id AND b.active=1) "
                f"{done}ORDER BY r.rowid LIMIT ?",
                (TALK_INSIDE, *ACCEPTED_POLICY_VERSIONS, now, limit),
            ).fetchall()
        return [(row["version_id"], row["revision"]) for row in rows]

    def _runs(self, version_id, result, bindings, meta):
        return {}, []

    def _decide(self, version_id, revision, result, bindings, meta, now):
        return self._dispatch(version_id, revision, result, bindings, meta, {}, now)


# ── approvals the owner made that could not be sent yet ──────────────────────────────────────────────────────────

WAITING_KEY = "approved_waiting"
WAITING_ALERT_AFTER_S = 3600  # the owner is told when an approval has waited this long


class QueuedSender(AutoSender):
    """Sends what the owner changed or approved that could not reach Plex at the time, before anything Reprise sends by
    itself.

    A one-step change (``onestep``) that could not be sent stays ``pending`` in its own record, and a season send that
    Plex's database stopped puts the episode in ``reprise_send_queue``. This sender tries each again when it is due,
    through the very same prepare, backup and apply a manual send goes through, so nothing is checked less. It shares
    the pause, the hold while someone is watching and the backup rules of the sender of sure matches, but not its
    switch: the owner approved these, and only the Settings switch for sending to Plex at all (``writes_enabled``)
    stands in the way."""

    TABLE = _ATTEMPTS_TABLE  # it decides nothing of its own; this is where cut-off automatic sends are finished

    def __init__(self, service, concerns, state, *, config_dir, clock=time.time, backup=None, hold=None):
        super().__init__(
            service,
            concerns,
            state,
            config_dir=config_dir,
            enabled=lambda: True,
            clock=clock,
            backup=backup,
            hold=hold,
        )

    def sweep(self, now=None):
        """Send the owner's changes and queued approvals that are due. Returns how many reached Plex."""
        now = self._clock() if now is None else now
        publisher = self.service.publisher
        if publisher is None:
            return 0
        self._finish_interrupted(now)  # a write that was cut off would hold everything below back
        self._finish_cut_off()
        sent, reachable = self._owner_changes(now)
        queued = publisher.queued_sends()
        if queued and reachable and not self.blocked(now):
            due = [row for row in queued if row["retry_after"] <= now]
            for row in due[:SENDS_PER_PASS]:
                if is_shutting_down() or self.blocked(now):
                    break
                try:
                    outcome = self._one(row["media_version_id"], now)
                except Exception:
                    logger.opt(exception=True).warning(
                        "Reprise could not send an approved skip to Plex. It will try again later"
                    )
                    publisher.queue_send(row["media_version_id"], "Something unexpected stopped it.", now)
                    continue
                if outcome == "sent":
                    sent += 1
                elif outcome == "stop":
                    break
        self._tell(publisher.queued_sends(), now)
        return sent

    def _finish_cut_off(self):
        """The same for a change of the owner's that a restart cut off mid-write: Plex is only read, and what did not
        arrive is sent again by ``_owner_changes``."""
        from . import onestep
        from .approvals import OWNER

        publisher = self.service.publisher
        if not publisher.unfinished_writes():
            return
        for change in onestep.pending(self.service):
            for row in publisher.list_changes(change["version_id"]):
                # a write takes seconds; one this old is not running any more
                if row["actor"] != OWNER or row["state"] != "applying" or time.time() - row["updated_at"] < CUT_OFF_S:
                    continue
                try:
                    publisher.recover(row["id"], OWNER)
                except Exception:
                    logger.opt(exception=True).warning("Reprise could not check a change that was cut off")

    def _owner_changes(self, now):
        """Send every one-step change that is due (the owner asked for each, so there is no limit per pass):
        ``(how many reached Plex, whether Plex could be reached)``."""
        from . import onestep

        sent = 0
        for change in onestep.pending(self.service):
            if change["retry_after"] > now:
                continue
            if is_shutting_down() or self.blocked(now):
                break
            try:
                state, _why = onestep.send_pending(self.service, change, now)
            except Exception:
                logger.opt(exception=True).warning("Reprise could not send a change you made. It will try again")
                continue
            if state == "in_plex":
                sent += 1
                logger.info("Reprise sent a change you made to Plex by itself")
            elif state == "uncertain":
                self._unsure(change["version_id"], now)
                break
            elif state == "unreachable":
                return sent, False
        return sent, True

    def _unsure(self, version_id, now):
        """Stop sending for a while and tell the owner which episode to look at."""
        self._pause(now, UNCERTAIN_PAUSE_S, "Paused for a while because Reprise can't tell whether Plex took a change.")
        bindings = self.service._bindings(version_id)
        label = label_of(bindings[0][2]) if bindings else "an episode"
        self.concerns.raise_problem(
            f"{UNCERTAIN_KEY}:{version_id}",
            "Check a change in Plex",
            f"Reprise can't tell whether Plex took the skips you approved for {label}. It paused "
            "automatic sending for 6 hours and won't send them again. Check the episode in Reprise.",
        )

    def _one(self, version_id, now):
        """Try one queued episode: ``sent``, ``gone`` (nothing left to send), ``later`` or ``stop`` (Plex can't be
        reached: the rest are not tried now)."""
        from .approvals import _send_one

        service, publisher = self.service, self.service.publisher
        result, bindings = service.store.get_result(version_id), service._bindings(version_id)
        if result is None or not bindings or not service.sendable_ranges(result, bindings[0][0]):
            publisher.unqueue_send(version_id)  # taken back, or no longer in the library
            return "gone"
        cfg = service.registry.get_config(bindings[0][1])
        database = plex_db.PlexMarkerPublisher.db_path_for(cfg) if cfg else None
        if not database or not self._backed_up(database, now):
            publisher.queue_send(version_id, "Plex's database could not be backed up first.", now)
            return "stop"
        status, detail = _send_one(service, version_id)
        if status in ("sent", "already"):
            publisher.unqueue_send(version_id)
            label = label_of(bindings[0][2])
            logger.info("Reprise sent the approved skips of {} to Plex by itself", label)
            return "sent" if status == "sent" else "gone"
        if status == "uncertain":
            publisher.unqueue_send(version_id)
            self._unsure(version_id, now)
            return "stop"
        if status == "failed":  # only the owner can fix this one: it waits in To approve with its reason
            publisher.unqueue_send(version_id)
            return "gone"
        publisher.queue_send(version_id, detail, now)
        return "stop" if status == "unreachable" else "later"

    def _tell(self, queued, now):
        """Tell the owner once when approved skips have waited a long time, and again when they are all sent."""
        from . import onestep

        queued = queued + [
            {"queued_at": c["at"], "reason": c["reason"] or "Sending them has not worked yet."}
            for c in onestep.pending(self.service)
        ]
        old = [row for row in queued if now - row["queued_at"] >= WAITING_ALERT_AFTER_S]
        if old:
            self.concerns.raise_problem(
                WAITING_KEY,
                "Approved skips are waiting to be sent",
                f"{len(old)} approved skip{'s' if len(old) != 1 else ''} haven't reached Plex yet. "
                f"{old[0]['reason']} Reprise keeps trying by itself; your approvals are saved.",
            )
        elif not queued:
            self.concerns.resolve(WAITING_KEY, "The skips you approved have reached Plex.")
