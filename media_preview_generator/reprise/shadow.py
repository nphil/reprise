"""Watching before acting: how Reprise's newer abilities earn the right to act on their own.

Each new ability (see ``CAPABILITIES``) starts out **watching**: it does its work on every episode it is given and writes
down what it *would* have done next to what Reprise actually did, but nothing it decides reaches Plex or changes an
approval. Once the owner has an answer for an episode (a skip they set or approved), the written-down decision is
compared with it: it *agreed* (within a second), was *close* (within three), *worse* than what Reprise did, *wrong*, or
cut into the story.

An ability turns itself on only when its record is clean (``eligible``): at least ``MIN_CHECKED`` episodes checked against
the owner's answers over at least ``MIN_DAYS`` days, nothing wrong, nothing worse, no cut into the story, and most
answers exact. Then the owner gets **one** phone message with a *Keep it off* button, and the ability turns itself on
``PROMOTE_AFTER_S`` later unless they pressed it. If an ability that acts then produces something the owner corrects or
undoes, it drops back to watching by itself, tells the owner once, and has to earn its way again with a fresh record.

The record lives in two tables: ``reprise_capability`` (the state of each ability) and ``reprise_shadow`` (one row per
ability, episode and kind). Nothing in this module reads a file or asks a model.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from loguru import logger

from . import consensus, subtitlelines, talk
from .replay import EXACT_MS, NEAR_MS, STORY_MS, edge_errors

# ── the abilities ───────────────────────────────────────────────────────────────────────────────────────────────

BOUNDARY = "boundary_refine"
SAME_SEGMENT = "same_segment_refine"
POST_CREDITS = "post_credits_story"
TEXT_VETO = "credits_text_veto"
AUDIT = "nightly_audit"
REPLACE = "replace_partial"
ESCALATE = "escalate"
SHOW_PATTERN = "show_pattern"
CHAPTER_FIT = "chapter_fit"
SEASON_ENDING = "season_ending"
ENDING_PICTURES = "ending_pictures"
ENDING_FILL = "ending_fill"
OPENING_MATCH = "opening_match"
OPENING_FILL = "opening_fill"
STORY_INSIDE = "story_inside"
PREVIEW_TAIL = "preview_tail"
TALK_INSIDE = "talk_inside"


@dataclass(frozen=True)
class Capability:
    name: str
    title: str  # plain words, for the panel and the phone
    does: str  # one plain sentence: what it does once it acts
    model: bool  # whether it ever asks the local vision model
    max_pending: float = 1.0  # the share of its answers that may still wait for the owner's answer and be ready
    acts: bool = True  # False: it only watches for now, because what acting would take is not built (yet)
    holds: bool = (
        False  # while it watches it already keeps some automatic sends back, so it can be kept off and back on
    )


CAPABILITIES: dict[str, Capability] = {
    c.name: c
    for c in (
        Capability(
            BOUNDARY,
            "Edge check",
            "checks each skip's edges against the picture and the sound, and asks the local model only where they disagree",
            True,
        ),
        Capability(
            SAME_SEGMENT,
            "Exact version of Plex's skip",
            "makes the exact skip out of a skip Plex already has on the same stretch when sources that are not the AI "
            "model agree on a more exact one of the usual length, instead of asking you",
            False,
        ),
        Capability(
            POST_CREDITS,
            "Story after the credits",
            "notices when the story carries on after the ending credits, so the skip stops where the story starts",
            True,
        ),
        Capability(
            TEXT_VETO,
            "Credit-text check",
            "has the local model confirm that credit text really is credit text before its start is used",
            True,
        ),
        Capability(
            AUDIT,
            "Nightly check of approvals",
            "checks the skips you approved against the picture and suggests corrections; it never changes an approval",
            True,
            0.15,
        ),
        Capability(
            REPLACE,
            "Finishing its own partial skips",
            "replaces a skip Reprise sent itself, and you never touched, when a sure longer one is found",
            False,
            acts=False,
        ),
        Capability(
            ESCALATE,
            "Hard cases to Review",
            "puts an edge it cannot settle in Review with clips of both edges, instead of guessing",
            False,
        ),
        Capability(
            SHOW_PATTERN,
            "Your show's usual timing",
            "treats the intro and credits timing that several of your confirmed episodes of a show share as a second "
            "opinion for the AI model's reading of another episode of it, so that reading can be sure (it never makes a "
            "skip by itself)",
            False,
        ),
        Capability(
            CHAPTER_FIT,
            "Whole opening or ending, not a piece",
            "completes a found opening or ending that is only part of its chapter to the whole chapter, when the other "
            "sources or the picture and the sound stand on both edges and your confirmed episodes of the season show "
            "that chapter is the opening or ending there",
            True,
        ),
        Capability(
            SEASON_ENDING,
            "Whole ending, from the season",
            "when Plex has no credits marker and only a piece of the ending was found, takes the whole stretch where "
            "your confirmed episodes of the season put the ending, if the other sources and the picture agree",
            True,
        ),
        Capability(
            ENDING_PICTURES,
            "Whole ending, from its first and last picture",
            "finds the season's ending song in an episode by the pictures it starts and stops on, as two of your "
            "confirmed episodes of the season show it",
            False,
        ),
        Capability(
            ENDING_FILL,
            "Missing ending, from its first and last picture",
            "where Plex has no credits skip and Reprise found none, takes the stretch between the pictures the season's "
            "ending song starts and stops on, as two of your confirmed episodes of the season show it",
            False,
        ),
        Capability(
            OPENING_MATCH,
            "Exact opening, from the season",
            "finds the season's opening in an episode by its sound and sets both ends to the picture, as two of your "
            "confirmed episodes of the season show it, so Plex's opening can be made exact",
            False,
        ),
        Capability(
            OPENING_FILL,
            "Missing opening, from the season",
            "where Plex has no opening skip and Reprise found none, takes the stretch that sounds and looks like the "
            "opening of two of your confirmed episodes of the season",
            False,
        ),
        Capability(
            STORY_INSIDE,
            "Story scenes under Plex's credits skip",
            "where Plex's credits skip shows scenes of the episode with names over them, asks you about it under To "
            "approve, at most three at a time; it never sends or changes anything by itself",
            True,
        ),
        Capability(
            PREVIEW_TAIL,
            "Skip the next-episode preview too",
            "runs a new episode's credits through the next-episode preview to the end of the file, as your confirmed "
            "episodes of the show do, after the pictures and the sound show no story in it",
            True,
        ),
        Capability(
            TALK_INSIDE,
            "Somebody talking under a skip",
            "reads the subtitles under a skip and writes down where somebody of the episode talks there; where somebody "
            "is still talking when the skip starts, it holds the automatic send for your approval; it moves nothing",
            True,
            acts=False,
            holds=True,
        ),
    )
}

# ── what a capability is doing ──────────────────────────────────────────────────────────────────────────────────

WATCHING = "watching"  # records what it would do; changes nothing
READY = "ready"  # its record is clean and the owner has been told; it turns itself on at ``promote_at``
ON = "on"  # acts
KEPT_OFF = "kept_off"  # the owner said no; it only watches, and never turns itself on
OFF_FOR_GOOD = "off_for_good"  # it dropped back to watching twice; only the owner turns it on again

MIN_CHECKED = 30  # episodes checked against the owner's answers before an ability may turn on
MIN_DAYS = 7  # ... over at least this many days
MIN_EXACT = 0.8  # ... and this share of what it claimed was within a second of the owner's

# Rules an ability's record was voided for, once each: a change that makes what it recorded so far worthless (it stood
# behind answers the owner kept) starts its record afresh the first time the new rules run. ``{ability: rules}``.
RESETS = {BOUNDARY: "edge-check-2", ENDING_PICTURES: "ending-pictures-3"}
PROMOTE_AFTER_S = 24 * 3600  # between the message and the turning on
MAX_ROLLBACKS = 2  # after this many drops back to watching it stays there until the owner turns it on

AGREED, CLOSE, WRONG, WORSE, STORY_CUT, SILENT, PENDING = (
    "agreed",
    "close",
    "wrong",
    "worse",
    "story_cut",
    "silent",
    "pending",
)
HARMFUL = (WRONG, WORSE, STORY_CUT)

_RECORD_KEEP_S = 180 * 86400


# ── judging one written-down decision against the owner's answer ────────────────────────────────────────────────


def _worst(duration_ms: int, truth: list[int], span: list[int]) -> tuple[int, int, int]:
    start, end = edge_errors(duration_ms, truth, span)
    return max(abs(start), abs(end)), start, end


def _edge_state(duration_ms: int, truth: list[int], would: list[int], actual: list[int] | None) -> str:
    """Agreed, close, wrong, worse or story cut for a span Reprise would use, against the owner's."""
    worst, start, end = _worst(duration_ms, truth, would)
    if start < -STORY_MS or end > STORY_MS:
        return STORY_CUT
    if worst > NEAR_MS:
        return WRONG
    if actual is not None and worst > _worst(duration_ms, truth, actual)[0] + EXACT_MS:
        return WORSE
    return AGREED if worst <= EXACT_MS else CLOSE


def _final(duration_ms: int, end_ms: int) -> bool:
    return end_ms >= duration_ms - consensus.END_SNAP_MS


def judge_row(name: str, would: Mapping, actual: Mapping | None, truth: list[int], duration_ms: int) -> str:
    """How one written-down decision of ability ``name`` compares with the owner's answer ``truth`` (``[start, end]`` of
    the same kind). ``would`` and ``actual`` are what ``record`` was given."""
    shown = (actual or {}).get("span")
    edge_names = (BOUNDARY, REPLACE, SAME_SEGMENT, SHOW_PATTERN, CHAPTER_FIT, SEASON_ENDING, ENDING_PICTURES)
    if name in (*edge_names, ENDING_FILL, OPENING_MATCH, OPENING_FILL, PREVIEW_TAIL):
        return _edge_state(duration_ms, truth, would["span"], shown)
    if name == STORY_INSIDE:
        # ``would["span"]`` is Plex's skip: right when the owner's credits start well after it does
        return AGREED if truth[0] - would["span"][0] > NEAR_MS else WRONG
    if name == TALK_INSIDE:
        # ``would["line"]`` is the talk found: right unless the owner's skip has it under it too
        return WRONG if talk.counts(subtitlelines.Line(*would["line"]), truth[0], truth[1]) else AGREED
    if name == POST_CREDITS:
        if would["final"]:
            return AGREED if _final(duration_ms, truth[1]) else SILENT
        if _final(duration_ms, truth[1]):
            return WRONG
        return AGREED if abs(truth[1] - would["end_ms"]) <= NEAR_MS else WRONG
    if name == TEXT_VETO:
        right = abs(would["start_ms"] - truth[0]) <= NEAR_MS
        if would["veto"]:
            return WRONG if right else AGREED
        return AGREED if right else SILENT
    if name == ESCALATE:
        if shown is None or _worst(duration_ms, truth, shown)[0] > NEAR_MS:
            return AGREED  # the answer Reprise would have given was wrong: a person was needed
        return CLOSE  # it could have decided: the owner is bothered for nothing
    if name == AUDIT:
        if shown is None or _worst(duration_ms, shown, would["span"])[0] <= EXACT_MS:
            return AGREED  # it found the approved skip right: it agrees with the owner
        if _worst(duration_ms, truth, shown)[0] <= EXACT_MS:
            return PENDING  # the owner has not changed the approval: they have not said whether it was right
        return _edge_state(duration_ms, truth, would["span"], shown)
    raise ValueError(name)


# ── the record ──────────────────────────────────────────────────────────────────────────────────────────────────


class Tally(dict):
    """Counts of resolved decisions by state for one ability's current record, with plain helpers."""

    @property
    def checked(self) -> int:
        return sum(self.get(s, 0) for s in (AGREED, CLOSE, *HARMFUL))

    @property
    def harmful(self) -> int:
        return sum(self.get(s, 0) for s in HARMFUL)

    @property
    def exact_share(self) -> float:
        return self.get(AGREED, 0) / self.checked if self.checked else 0.0


def eligible(spec: Capability, tally: Tally, since: float, now: float) -> bool:
    """Whether an ability's record is clean enough for it to turn itself on."""
    waiting = tally.get(PENDING, 0)
    seen = tally.checked + waiting
    return (
        tally.checked >= MIN_CHECKED
        and now - since >= MIN_DAYS * 86400
        and tally.harmful == 0
        and tally.exact_share >= MIN_EXACT
        and (not seen or waiting / seen <= spec.max_pending)
    )


class Shadow:
    """The state of each ability and its record of what it would have done."""

    def __init__(self, service, *, clock: Callable[[], float] = time.time) -> None:
        self.service, self._clock = service, clock
        self._lock = threading.Lock()
        with service.store.transaction() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS reprise_capability (
                name TEXT PRIMARY KEY, state TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 1,
                since REAL NOT NULL, promote_at REAL, told_at REAL, changed_at REAL NOT NULL,
                rollbacks INTEGER NOT NULL DEFAULT 0, note TEXT NOT NULL DEFAULT '')""")
            conn.execute("""CREATE TABLE IF NOT EXISTS reprise_shadow (
                name TEXT NOT NULL, version_id TEXT NOT NULL, kind TEXT NOT NULL, generation INTEGER NOT NULL,
                logic TEXT NOT NULL, at REAL NOT NULL, would TEXT NOT NULL, actual TEXT, claim INTEGER NOT NULL,
                state TEXT NOT NULL, resolved_at REAL, truth TEXT, acted INTEGER NOT NULL DEFAULT 0,
                change_id TEXT, PRIMARY KEY (name, version_id, kind))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS reprise_examined (
                version_id TEXT PRIMARY KEY, logic TEXT NOT NULL, at REAL NOT NULL, again_at REAL, tries INTEGER NOT NULL DEFAULT 1)""")
            conn.execute("CREATE INDEX IF NOT EXISTS reprise_shadow_state ON reprise_shadow(name, generation, state)")
            conn.execute("""CREATE TABLE IF NOT EXISTS reprise_pattern_void (
                show_key TEXT NOT NULL, kind TEXT NOT NULL, why TEXT NOT NULL, at REAL NOT NULL,
                PRIMARY KEY (show_key, kind))""")
            now = self._clock()
            for name in CAPABILITIES:
                conn.execute(
                    "INSERT OR IGNORE INTO reprise_capability(name,state,since,changed_at) VALUES (?,?,?,?)",
                    (name, WATCHING, now, now),
                )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS reprise_capability_reset ("
                "name TEXT NOT NULL, rules TEXT NOT NULL, at REAL NOT NULL, PRIMARY KEY (name, rules))"
            )
            for name, rules in RESETS.items():
                if conn.execute(
                    "SELECT 1 FROM reprise_capability_reset WHERE name=? AND rules=?", (name, rules)
                ).fetchone():
                    continue
                conn.execute("INSERT INTO reprise_capability_reset VALUES (?,?,?)", (name, rules, now))
                if conn.execute("SELECT 1 FROM reprise_shadow WHERE name=?", (name,)).fetchone():
                    # A fresh record, and an ability that was on or about to be on has to earn it again.
                    conn.execute(
                        "UPDATE reprise_capability SET generation=generation+1, since=?, changed_at=?, note=?, "
                        "promote_at=NULL, told_at=NULL, "
                        "state=CASE WHEN state IN (?,?) THEN ? ELSE state END WHERE name=?",
                        (now, now, "its rules changed, so its record starts again", READY, ON, WATCHING, name),
                    )

    # ── reading ──────────────────────────────────────────────────────────────────────────────────────────────

    def _query(self, sql: str, *params) -> list[dict]:
        with self.service.store.marker_store._reading() as conn:
            return [dict(row) for row in conn.execute(sql, params).fetchall()]

    def state(self, name: str) -> dict:
        return self._query("SELECT * FROM reprise_capability WHERE name=?", name)[0]

    def acting(self, name: str) -> bool:
        """Whether ability ``name`` may change what Reprise does (it is on)."""
        return self.state(name)["state"] == ON

    def tally(self, name: str, generation: int | None = None) -> Tally:
        generation = self.state(name)["generation"] if generation is None else generation
        rows = self._query(
            "SELECT state,COUNT(*) AS n FROM reprise_shadow WHERE name=? AND generation=? AND claim=1 GROUP BY state",
            name,
            generation,
        )
        return Tally({r["state"]: r["n"] for r in rows})

    def examined(self, name: str) -> int:
        """How many episodes ability ``name`` has looked at in its current record (claims or not)."""
        generation = self.state(name)["generation"]
        return self._query("SELECT COUNT(*) AS n FROM reprise_shadow WHERE name=? AND generation=?", name, generation)[
            0
        ]["n"]

    def row(self, name: str, version_id: str, kind: str) -> dict | None:
        found = self._query(
            "SELECT * FROM reprise_shadow WHERE name=? AND version_id=? AND kind=?", name, version_id, kind
        )
        if not found:
            return None
        return {
            **found[0],
            "would": json.loads(found[0]["would"]),
            "actual": json.loads(found[0]["actual"]) if found[0]["actual"] else None,
        }

    def examined_versions(self, name: str, logic: str) -> set[str]:
        """The episodes ability ``name`` has looked at under the rules ``logic``."""
        return {
            r["version_id"]
            for r in self._query("SELECT DISTINCT version_id FROM reprise_shadow WHERE name=? AND logic=?", name, logic)
        }

    def rows_of(self, version_id: str, names: tuple[str, ...] | None = None) -> list[dict]:
        """Every decision written down for one episode, with its JSON read."""
        found = self._query("SELECT * FROM reprise_shadow WHERE version_id=?", version_id)
        return [
            {**r, "would": json.loads(r["would"]), "actual": json.loads(r["actual"]) if r["actual"] else None}
            for r in found
            if names is None or r["name"] in names
        ]

    def voided(self, show: str) -> frozenset[str]:
        """The kinds whose show pattern (``showpattern``) was taken back for ``show`` because a skip it helped send was
        corrected or undone: it is not used for that show again."""
        return frozenset(r["kind"] for r in self._query("SELECT kind FROM reprise_pattern_void WHERE show_key=?", show))

    def void_pattern(self, show: str, kind: str, why: str, now: float) -> bool:
        """Take back ``show``'s pattern for ``kind``. False when it already was."""
        with self._lock, self.service.store.transaction() as conn:
            made = conn.execute(
                "INSERT OR IGNORE INTO reprise_pattern_void(show_key,kind,why,at) VALUES (?,?,?,?)",
                (show, kind, why, now),
            )
        return made.rowcount > 0

    def failed_pattern_rows(self, name: str) -> list[dict]:
        """The decisions of ability ``name`` it acted on in its current record that the owner has since corrected or
        undone (``{"version_id", "kind", "why"}``)."""
        rows = self._query(
            "SELECT version_id,kind,state,at FROM reprise_shadow WHERE name=? AND generation=? AND acted=1",
            name,
            self.state(name)["generation"],
        )
        return [
            {
                "version_id": r["version_id"],
                "kind": r["kind"],
                "why": "you corrected it" if r["state"] in HARMFUL else "you undid it",
            }
            for r in rows
            if r["state"] in HARMFUL or self._undone_after(r["version_id"], r["at"])
        ]

    def drop_unacted(self, name: str, version_ids: set[str], keep: set[tuple[str, str]]) -> None:
        """Forget what ability ``name`` wrote down for these episodes unless it is in ``keep`` (``(version_id, kind)``),
        and unless it acted on it: a decision the rules no longer make."""
        with self._lock, self.service.store.transaction() as conn:
            for version_id, kind in conn.execute(
                "SELECT version_id,kind FROM reprise_shadow WHERE name=? AND acted=0", (name,)
            ).fetchall():
                if version_id in version_ids and (version_id, kind) not in keep:
                    conn.execute(
                        "DELETE FROM reprise_shadow WHERE name=? AND version_id=? AND kind=?", (name, version_id, kind)
                    )

    # ── writing the record ───────────────────────────────────────────────────────────────────────────────────

    def record(
        self,
        name: str,
        version_id: str,
        kind: str,
        logic: str,
        would: Mapping,
        actual: Mapping | None,
        *,
        claim: bool,
        acted: bool | None = None,
        change_id: str | None = None,
    ) -> None:
        """Write down what ability ``name`` would do for ``kind`` of this episode (``would``), next to what Reprise did
        (``actual``). Writing again replaces the row unless it says the same thing, so a decision already compared with
        the owner's answer keeps its verdict. ``acted`` says whether the ability was on and changed something."""
        now = self._clock()
        generation = self.state(name)["generation"]
        was_on = self.acting(name) if acted is None else acted
        packed = json.dumps(would, sort_keys=True, separators=(",", ":"))
        shown = json.dumps(actual, sort_keys=True, separators=(",", ":")) if actual is not None else None
        with self._lock, self.service.store.transaction() as conn:
            old = conn.execute(
                "SELECT would,actual,generation,logic,acted FROM reprise_shadow WHERE name=? AND version_id=? AND kind=?",
                (name, version_id, kind),
            ).fetchone()
            if (
                old is not None
                and old["would"] == packed
                and old["actual"] == shown
                and old["generation"] == generation
                and old["logic"] == logic
            ):
                if was_on and not old["acted"]:
                    conn.execute(
                        "UPDATE reprise_shadow SET acted=1, change_id=COALESCE(?,change_id) WHERE name=? AND version_id=? AND kind=?",
                        (change_id, name, version_id, kind),
                    )
                return
            conn.execute(
                "INSERT INTO reprise_shadow(name,version_id,kind,generation,logic,at,would,actual,claim,state,acted,change_id) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name,version_id,kind) DO UPDATE SET "
                "generation=excluded.generation, logic=excluded.logic, at=excluded.at, would=excluded.would, "
                "actual=excluded.actual, claim=excluded.claim, state=excluded.state, resolved_at=NULL, truth=NULL, "
                "acted=excluded.acted, change_id=excluded.change_id",
                (
                    name,
                    version_id,
                    kind,
                    generation,
                    logic,
                    now,
                    packed,
                    shown,
                    int(claim),
                    PENDING if claim else SILENT,
                    int(was_on),
                    change_id,
                ),
            )

    def resolve(self, truths: Mapping[str, Mapping[str, list[int]]], durations: Mapping[str, int]) -> int:
        """Compare every decision still waiting with the owner's answers (``truths[version_id][kind]``). Returns how
        many were settled."""
        waiting = self._query("SELECT * FROM reprise_shadow WHERE state=? AND claim=1", PENDING)
        settled = 0
        now = self._clock()
        for row in waiting:
            truth = (truths.get(row["version_id"]) or {}).get(row["kind"])
            duration = durations.get(row["version_id"])
            if not truth or not duration:
                continue
            try:
                verdict = judge_row(
                    row["name"],
                    json.loads(row["would"]),
                    json.loads(row["actual"]) if row["actual"] else None,
                    truth,
                    duration,
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("A written-down decision of {} could not be compared", row["name"])
                continue
            if verdict == PENDING:
                continue
            with self.service.store.transaction() as conn:
                conn.execute(
                    "UPDATE reprise_shadow SET state=?, resolved_at=?, truth=? WHERE name=? AND version_id=? AND kind=? AND state=?",
                    (
                        verdict,
                        now,
                        json.dumps(truth),
                        row["name"],
                        row["version_id"],
                        row["kind"],
                        PENDING,
                    ),
                )
            settled += 1
        return settled

    def mark_examined(self, version_id: str, logic: str, now: float, again_at: float | None = None) -> None:
        """Note that the abilities looked at this episode under the rules ``logic`` (``again_at``: look again then,
        because something they needed, the model for one, was missing)."""
        with self.service.store.transaction() as conn:
            conn.execute(
                "INSERT INTO reprise_examined(version_id,logic,at,again_at,tries) VALUES (?,?,?,?,1) "
                "ON CONFLICT(version_id) DO UPDATE SET logic=excluded.logic, at=excluded.at, again_at=excluded.again_at, "
                "tries=CASE WHEN reprise_examined.logic=excluded.logic THEN reprise_examined.tries+1 ELSE 1 END",
                (version_id, logic, now, again_at),
            )

    def done(self, logic: str, now: float, tries: int = 3) -> set[str]:
        """The episodes not to look at now: looked at under ``logic`` and not due again (or looked at ``tries`` times)."""
        return {
            r["version_id"]
            for r in self._query(
                "SELECT version_id FROM reprise_examined WHERE logic=? AND (again_at IS NULL OR again_at>? OR tries>=?)",
                logic,
                now,
                tries,
            )
        }

    def forget_old(self) -> None:
        with self.service.store.transaction() as conn:
            conn.execute(
                "DELETE FROM reprise_shadow WHERE at<? AND state IN (?,?)",
                (self._clock() - _RECORD_KEEP_S, SILENT, PENDING),
            )

    # ── moving between states ────────────────────────────────────────────────────────────────────────────────

    def _set(self, name: str, state: str, now: float, **fields) -> None:
        columns = {"state": state, "changed_at": now, **fields}
        with self.service.store.transaction() as conn:
            conn.execute(
                f"UPDATE reprise_capability SET {','.join(f'{c}=?' for c in columns)} WHERE name=?",
                (*columns.values(), name),
            )

    def keep_off(self, name: str, now: float | None = None) -> bool:
        """The owner said no: the ability only watches from now on. False when ``name`` is not an ability."""
        if name not in CAPABILITIES:
            return False
        self._set(name, KEPT_OFF, self._clock() if now is None else now, promote_at=None, note="you kept it off")
        return True

    def waiting_to_act(self, name: str) -> list[tuple[str, dict]]:
        """``[(version_id, would)]``: what ``name`` wrote down that has changed nothing yet, what it wrote while it only
        watched included."""
        rows = self._query("SELECT version_id,would FROM reprise_shadow WHERE name=? AND claim=1 AND acted=0", name)
        return sorted((r["version_id"], json.loads(r["would"])) for r in rows)

    def mark_acted(self, name: str, version_id: str, kind: str) -> None:
        """Note that ability ``name`` changed what Reprise did for ``kind`` of this episode, so a later answer from the
        owner that disagrees takes it back."""
        with self._lock, self.service.store.transaction() as conn:
            conn.execute(
                "UPDATE reprise_shadow SET acted=1 WHERE name=? AND version_id=? AND kind=? AND acted=0",
                (name, version_id, kind),
            )

    def turn_on(self, name: str, now: float | None = None) -> bool:
        """The owner turned an ability on themselves, whatever its record. Its record starts afresh. An ability that
        cannot act yet (``Capability.acts``) stays a watcher: turning on one that ``holds`` and was kept off only has it
        watch and hold again."""
        spec = CAPABILITIES.get(name)
        if spec is None:
            return False
        now = self._clock() if now is None else now
        if not spec.acts:
            if not (spec.holds and self.state(name)["state"] == KEPT_OFF):
                return False
            self._set(name, WATCHING, now, note="")
            return True
        self._set(
            name,
            ON,
            now,
            promote_at=None,
            note="you turned it on",
            generation=self.state(name)["generation"] + 1,
            since=now,
        )
        return True

    def rollback(self, name: str, why: str, now: float, warn: Callable[[Capability, str], None]) -> None:
        """An ability that was acting produced something the owner corrected or undid: it only watches again, with a
        fresh record, and the owner is told once."""
        st = self.state(name)
        spec = CAPABILITIES[name]
        count = st["rollbacks"] + 1
        self._set(
            name,
            OFF_FOR_GOOD if count >= MAX_ROLLBACKS else WATCHING,
            now,
            generation=st["generation"] + 1,
            since=now,
            promote_at=None,
            rollbacks=count,
            note=why,
        )
        logger.warning("{} went back to watching only: {}", spec.title, why)
        try:
            warn(spec, why)
        except Exception:
            logger.warning("The warning about {} could not be sent", spec.title, exc_info=True)

    def _failed_while_on(self, name: str, generation: int) -> str | None:
        """Why ability ``name``, which is on, must stop: a decision it acted on was settled against the owner, or the
        owner undid something Reprise sent for an episode it acted on."""
        rows = self._query(
            "SELECT version_id,state,at FROM reprise_shadow WHERE name=? AND generation=? AND acted=1", name, generation
        )
        for r in rows:
            if r["state"] in HARMFUL:
                return f"a skip it helped with was corrected by you ({r['state'].replace('_', ' ')})"
        for r in rows:
            if self._undone_after(r["version_id"], r["at"]):
                return "you undid something Reprise sent after it acted"
        return None

    def _undone_after(self, version_id: str, at: float) -> bool:
        try:
            found = self._query(
                "SELECT 1 FROM reprise_publication_changes WHERE media_version_id=? AND state='undone' AND updated_at>=? LIMIT 1",
                version_id,
                at,
            )
        except Exception:  # nothing was ever sent: the journal does not exist yet
            return False
        return bool(found)

    def maintain(
        self,
        now: float,
        tell: Callable[[Capability, dict], bool],
        warn: Callable[[Capability, str], None],
    ) -> None:
        """One look at every ability: turn one on that has earned it (after telling the owner), take back one that went
        wrong. ``tell(spec, figures)`` sends the one message and returns True once the owner has been told."""
        for name, spec in CAPABILITIES.items():
            try:
                st, tally = self.state(name), self.tally(name)
                if st["state"] == ON:
                    why = self._failed_while_on(name, st["generation"])
                    if why:
                        self.rollback(name, why, now, warn)
                elif st["state"] == WATCHING:
                    if spec.acts and eligible(spec, tally, st["since"], now) and tell(spec, self._figures(tally)):
                        self._set(name, READY, now, told_at=now, promote_at=now + PROMOTE_AFTER_S, note="")
                elif st["state"] == READY:
                    if not eligible(spec, tally, st["since"], now):
                        self._set(
                            name,
                            WATCHING,
                            now,
                            promote_at=None,
                            told_at=None,
                            note="its record changed before it turned on",
                        )
                    elif now >= (st["promote_at"] or 0):
                        self._set(name, ON, now, note="")
                        logger.info("{} turned itself on after {} episodes", spec.title, tally.checked)
            except Exception:
                logger.warning("Could not look at ability {}", name, exc_info=True)

    @staticmethod
    def _figures(tally: Tally) -> dict:
        return {
            "checked": tally.checked,
            "agreed": tally.get(AGREED, 0),
            "close": tally.get(CLOSE, 0),
            "wrong": tally.harmful,
            "waiting": tally.get(PENDING, 0),
        }

    # ── what the panel shows ─────────────────────────────────────────────────────────────────────────────────

    def panel(self, now: float | None = None) -> list[dict]:
        """One entry per ability: ``{"name", "title", "does", "uses_model", "status", "text", "checked", "agreed",
        "wrong", "waiting", "needed", "promote_at"}``. ``status`` is watching, ready, on, kept_off or turned_off."""
        now = self._clock() if now is None else now
        found = []
        for name, spec in CAPABILITIES.items():
            st, tally = self.state(name), self.tally(name)
            figures = self._figures(tally)
            turned_off = st["state"] == OFF_FOR_GOOD or (st["state"] == WATCHING and st["rollbacks"] > 0)
            status = "turned_off" if turned_off else st["state"]
            counts = (
                f"{figures['checked']} checked, {figures['agreed'] + figures['close']} agreed, {figures['wrong']} wrong"
            )
            if status == "ready":
                text = (
                    "Ready: "
                    + counts
                    + ". It turns itself on "
                    + time.strftime("%d %b %H:%M", time.localtime(st["promote_at"] or now))
                    + " unless you keep it off."
                )
            elif status == "on":
                text = "On: " + counts + " since it turned on."
            elif status == "kept_off":
                text = "Kept off by you: " + counts + "."
            elif status == "turned_off":
                text = (
                    "Turned itself off ("
                    + (st["note"] or "a skip it helped with was corrected")
                    + "). Watching only again: "
                    + counts
                    + "."
                )
            elif not spec.acts:
                what = (
                    "Holding sends back, moving nothing: " if spec.holds else "Watching only, and it cannot act yet: "
                )
                text = what + counts + "."
            else:
                text = "Watching only: " + counts + f" ({min(figures['checked'], MIN_CHECKED)}/{MIN_CHECKED} needed)."
            found.append(
                {
                    "name": name,
                    "title": spec.title,
                    "does": spec.does,
                    "uses_model": spec.model,
                    "acts": spec.acts,
                    "can_keep_off": spec.acts or spec.holds,
                    "status": status,
                    "text": text,
                    "needed": MIN_CHECKED,
                    **figures,
                    "promote_at": st["promote_at"],
                }
            )
        return found
