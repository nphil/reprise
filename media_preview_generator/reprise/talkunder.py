"""Does somebody talk under a skip of this episode? The library side of ``talk``: the subtitle lines of the file, what
the season says about them (the owner's confirmed skips, the lines other episodes share, a confirmed opening), and the
local model for what stays open. It writes down what it finds (ability ``talk_inside``, which only watches) and holds
an automatic send whose skip has talk under it, so the owner is asked instead."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Sequence
from typing import NamedTuple

from loguru import logger

from . import localvision, patterns, subtitlelines, talk, truthcases
from .shadow import KEPT_OFF, OPENING_FILL, OPENING_MATCH, TALK_INSIDE

LOGIC = "talk-1"  # change it when the rules change: episodes are then looked at again
KINDS = ("intro", "credits")
CONFIRMED_READ = 10  # this many of the owner's confirmed skips are read, the nearest episodes first
THEME_READ = 6  # and this many other episodes for the lines they share
SAME_MS = 2000  # spans this close are the same opening
READS_KEPT = 300
CATALOGUE_KEPT_S = 600
PER_PASS = 3  # episodes looked at in one pass of the watch
RETRY_S = 3600  # the model did not answer: try the episode again later
SHOWN_CHARS = 60


class _Confirmed(NamedTuple):
    version_id: str
    season: int
    episode: int
    start_ms: int
    end_ms: int
    duration_ms: int


class TalkUnder:
    def __init__(
        self,
        service,
        state,
        record,
        *,
        clock: Callable[[], float],
        ffmpeg: Callable[[], str],
        ask: talk.Ask | None = None,
        read: Callable = subtitlelines.read,
    ):
        self.service, self.state, self.record = service, state, record
        self._clock, self._ffmpeg, self._read_lines = clock, ffmpeg, read
        self._ask = ask or self._ask_model
        self._reads: OrderedDict[tuple[str, int, int], list | None] = OrderedDict()
        self._later: dict[str, float] = {}
        self._answers: tuple[object, dict] | None = None  # the confirmed skips by (show, kind), with their stamp
        self._shows: tuple[float, dict] | None = None  # the library's episodes by show, with when they were listed

    # ── one skip ────────────────────────────────────────────────────────────────────────────────────────────

    def find(self, version_id: str, kind: str, start_ms: int, end_ms: int) -> list[subtitlelines.Line] | None:
        """The lines of talk under the skip of ``kind`` from ``start_ms`` to ``end_ms``; empty when there are none or
        the file has no text subtitles to tell by; None when only the model could tell and it gave no answer."""
        media = self.service.store.get_media(version_id)
        bindings = self.service._bindings(version_id) if media else []
        if not bindings:
            return []
        _, server_id, meta = bindings[0]
        lines = self._lines(version_id, start_ms - talk.NEXT_BEFORE_MS, end_ms)
        if not lines:
            return []
        if kind == "credits" and (opening := self._opening(version_id)):
            inside = self._lines(version_id, *opening)
            if inside and talk.out_of_step(inside, *opening):
                return []  # this track's times belong to something else
        duration = media.duration_ms
        show, season, episode = patterns.show_of(server_id, meta), meta.get("season"), meta.get("episode") or 0
        confirmed = self._confirmed(show, kind, version_id, season, episode)
        edges_only = kind == "intro" and self._opening_confirmed(version_id, start_ms, end_ms, season, confirmed)
        if not talk.candidates(lines, start_ms, end_ms, duration, edges_only=edges_only):
            return []
        answered = [
            talk.Answered(theirs, c.start_ms, c.end_ms, c.duration_ms)
            for c in confirmed
            if (theirs := self._lines(c.version_id, c.start_ms, c.end_ms)) is not None
        ]
        repeated = talk.theme(lines, start_ms, self._theme_others(show, kind, version_id, season, episode, confirmed))
        return talk.story(
            lines,
            start_ms,
            end_ms,
            duration,
            self._ask,
            answered=answered,
            repeated=repeated,
            edges_only=edges_only,
        )

    def look(self, version_id: str, kind: str, start_ms: int, end_ms: int) -> list[subtitlelines.Line] | None:
        """``find``, writing down talk that was found next to the skip that would leave it alone."""
        found = self.find(version_id, kind, start_ms, end_ms)
        if found:
            new = talk.shortened(found, start_ms, end_ms)
            line = found[0]
            would = {
                "span": [start_ms, end_ms],
                "new": list(new) if new else None,
                "line": [line.start_ms, line.end_ms, line.text[:SHOWN_CHARS]],
            }
            self.record.record(TALK_INSIDE, version_id, kind, LOGIC, would, None, claim=True, acted=False)
        return found

    def hold(self, version_id: str, kind: str, start_ms: int, end_ms: int) -> str | None:
        """Why this skip may not be sent without the owner, or None. A skip that cannot be judged is sent as before."""
        if self.record.state(TALK_INSIDE)["state"] == KEPT_OFF:
            return None
        try:
            found = self.look(version_id, kind, start_ms, end_ms)
        except Exception as exc:
            logger.warning("A skip could not be checked for talk: {}", type(exc).__name__)
            return None
        if not found:
            return None
        line = found[0]
        word = "opening" if kind == "intro" else kind
        at = f"{line.start_ms // 60000}:{line.start_ms // 1000 % 60:02d}"
        return (
            f"Somebody talks under the {word} skip (at {at}: “{line.text[:SHOWN_CHARS]}”), so it needs your approval."
        )

    # ── the watch ───────────────────────────────────────────────────────────────────────────────────────────

    def watch(self, now: float) -> None:
        """The next few episodes whose skips have not been judged: the proposed ones first, then Plex's own."""
        store = self.service.store
        done = self.state.get("talk_inside") or {}
        analysed = set(store.analysed_ids())
        looked = 0
        for row in sorted(store.catalogue(), key=lambda row: row["version_id"] not in analysed):
            version_id = row["version_id"]
            if done.get(version_id) == LOGIC or self._later.get(version_id, 0) > now:
                continue
            spans = self._spans(version_id, row["metadata"], version_id in analysed)
            if not spans:
                continue
            found = {kind: self.look(version_id, kind, *span) for kind, span in spans.items()}
            if None in found.values():
                self._later[version_id] = now + RETRY_S
            else:
                done[version_id] = LOGIC
                keep = {(version_id, kind) for kind, lines in found.items() if lines}
                self.record.drop_unacted(TALK_INSIDE, {version_id}, keep)
            looked += 1
            if looked >= PER_PASS:
                break
        if looked:
            self.state.put("talk_inside", done)

    def _spans(self, version_id: str, meta: dict, analysed: bool) -> dict[str, tuple[int, int]]:
        """The skips of an episode the owner has not answered: what Reprise proposes, else Plex's own marker."""
        store = self.service.store
        with store.marker_store._reading() as conn:
            answered = truthcases.truth_of(conn, version_id)
            marks = truthcases.plex_before_any_write(conn, version_id, meta)
        removed = store.no_skip([version_id]).get(version_id, ())
        result = store.get_result(version_id) if analysed else None
        spans = {}
        for kind in KINDS:
            if kind in answered or kind in removed:
                continue
            proposed = [
                r
                for r in (result.ranges if result else ())
                if r.kind == kind and r.action == "skip" and r.review_status == "proposed"
            ]
            if proposed:
                spans[kind] = (min(r.start_ms for r in proposed), max(r.end_ms for r in proposed))
            elif mark := next((m for m in marks if m["kind"] == kind), None):
                spans[kind] = (int(mark["start_ms"]), int(mark["end_ms"]))
        return spans

    # ── what the season says ────────────────────────────────────────────────────────────────────────────────

    def _confirmed(self, show: str, kind: str, version_id: str, season, episode: int) -> list[_Confirmed]:
        """The owner's confirmed skips of ``kind`` of other episodes: the season's when it has enough, else the show's;
        the nearest episodes first."""
        store = self.service.store
        stamp = store.truth_stamp()
        if self._answers is None or self._answers[0] != stamp:
            by_show: dict[tuple[str, str], list[_Confirmed]] = {}
            for other, its_show, truth, _, data in store.truth_cases():
                case = json.loads(data) if truth else {}
                if case.get("movie"):
                    continue
                for its_kind, span in truth.items():
                    by_show.setdefault((its_show, its_kind), []).append(
                        _Confirmed(
                            other,
                            case["season"],
                            case["episode"] or 0,
                            int(span[0]),
                            int(span[1]),
                            int(case["duration_ms"]),
                        )
                    )
            self._answers = (stamp, by_show)
        others = [c for c in self._answers[1].get((show, kind), ()) if c.version_id != version_id]
        same = [c for c in others if c.season == season]
        pool = same if len(same) >= talk.HABIT_MIN else others
        return sorted(pool, key=lambda c: (abs(c.season - season), abs(c.episode - episode), c.version_id))[
            :CONFIRMED_READ
        ]

    def _theme_others(
        self, show: str, kind: str, version_id: str, season, episode: int, confirmed: Sequence[_Confirmed]
    ) -> list[tuple[list, int]]:
        """``(lines, start of the skip)`` of the episodes nearest to this one: at the owner's skip, else at Plex's."""
        now = self._clock()
        if self._shows is None or now - self._shows[0] > CATALOGUE_KEPT_S:
            shows: dict[str, list] = {}
            for row in self.service.store.catalogue():
                meta = row["metadata"]
                if meta.get("kind") != "movie":
                    shows.setdefault(patterns.show_of(row["server_id"], meta), []).append((row["version_id"], meta))
            self._shows = (now, shows)
        answered = {c.version_id: (c.start_ms, c.end_ms) for c in confirmed}
        listed = sorted(
            ((v, meta) for v, meta in self._shows[1].get(show, ()) if v != version_id),
            key=lambda item: (
                abs((item[1].get("season") or 0) - (season or 0)),
                abs((item[1].get("episode") or 0) - episode),
                item[0],
            ),
        )
        others = []
        for other, meta in listed:
            span = answered.get(other) or next(
                ((int(w["start_ms"]), int(w["end_ms"])) for w in meta.get("candidates", ()) if w.get("kind") == kind),
                None,
            )
            if span and (lines := self._lines(other, *span)) is not None:
                others.append((lines, span[0]))
                if len(others) >= THEME_READ:
                    break
        return others

    def _opening(self, version_id: str) -> tuple[int, int] | None:
        """This episode's opening where the owner, or pictures and sound, say where it is."""
        store = self.service.store
        with store.marker_store._reading() as conn:
            answered = truthcases.truth_of(conn, version_id).get("intro")
        if answered:
            return answered[0], answered[1]
        result = store.get_result(version_id)
        found = [
            (r.start_ms, r.end_ms)
            for r in (result.ranges if result else ())
            if r.kind == "intro"
            and r.action == "skip"
            and r.origin == "detector"
            and not r.reason_code.endswith("bridged")
        ]
        return found[0] if found else None

    def _opening_confirmed(
        self, version_id: str, start_ms: int, end_ms: int, season, confirmed: Sequence[_Confirmed]
    ) -> bool:
        """Whether pictures, sound or the season's confirmed openings say this whole span is the opening."""

        def same(a: int, b: int) -> bool:
            return abs(a - start_ms) <= SAME_MS and abs(b - end_ms) <= SAME_MS

        opening = self._opening(version_id)
        if opening and same(*opening):
            return True
        if any(same(*row["would"]["span"]) for row in self.record.rows_of(version_id, (OPENING_MATCH, OPENING_FILL))):
            return True
        length = end_ms - start_ms
        return sum(c.season == season and abs(c.end_ms - c.start_ms - length) <= SAME_MS for c in confirmed) >= 2

    # ── reading and asking ──────────────────────────────────────────────────────────────────────────────────

    def _lines(self, version_id: str, start_ms: int, end_ms: int) -> list | None:
        key = (version_id, max(0, start_ms), end_ms)
        if key in self._reads:
            self._reads.move_to_end(key)
            return self._reads[key]
        media = self.service.store.get_media(version_id)
        found = media and self._read_lines(media.canonical_path, key[1], end_ms, ffmpeg=self._ffmpeg())
        self._reads[key] = found
        while len(self._reads) > READS_KEPT:
            self._reads.popitem(last=False)
        return found

    def _ask_model(self, question: str, schema: dict) -> dict | None:
        cfg = localvision.config()
        if not (cfg.enabled and localvision.model_ready(cfg)):
            return None
        return localvision.ask_text(cfg, question, schema)
