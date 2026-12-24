"""Does somebody talk under a skip of this episode, and where may it run instead? The library side of ``talk``: the
subtitle lines of the file, what the season says about them (the owner's confirmed skips, the lines other episodes
share, a confirmed opening), and the local model for what stays open.

Ability ``talk_inside`` (see ``shadow``). While it watches, it writes down what it finds and holds an automatic send
whose skip somebody certainly talks under (``talk.CERTAIN``), so the owner is asked instead. While it is on, an
automatic skip that comes up is moved instead: it runs over the longest stretch with none of the talk in it, never wider
than it was, so it can cut nothing it would not have cut before. The skips that stood when it was turned on are left as
they stand (and held as while watching)."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable, Sequence
from itertools import islice
from typing import NamedTuple

from loguru import logger

from ..markers.publishers import plex_db
from . import localvision, patterns, subtitlelines, talk, truthcases
from .shadow import KEPT_OFF, ON, OPENING_FILL, OPENING_MATCH, TALK_INSIDE

LOGIC = "talk-1"  # change it when the rules change: episodes are then looked at again
KINDS = ("intro", "credits")
CONFIRMED_READ = 10  # this many of the owner's confirmed skips are read, the nearest episodes first
THEME_READ = 6  # and this many other episodes for the lines they share
SAME_MS = 2000  # spans this close are the same opening
READS_KEPT = 300
CATALOGUE_KEPT_S = 600
PER_PASS = 6  # skips looked at in one pass of the watch
RETRY_S = 3600  # the model did not answer: try the episode again later
SHOWN_CHARS = 60
SNAP_MS = 1000  # a moved edge goes on to a cut of the picture this close to it
MOVES_KEY = "talk_moves_since"  # which time of being turned on the standing skips were taken for


class _Confirmed(NamedTuple):
    version_id: str
    season: int
    episode: int
    start_ms: int
    end_ms: int
    duration_ms: int


class Verdict(NamedTuple):
    """What the talk under it does to one automatic skip: ``keep`` (sent as it is), ``hold`` (not sent; ``note`` says
    why), ``move`` (sent from ``start_ms`` to ``end_ms``, to its own end when that is None), ``nothing`` (talk all
    through it, so none is sent; ``line`` is what is said) or ``wait`` (it cannot be judged now)."""

    action: str
    note: str = ""
    start_ms: int = 0
    end_ms: int | None = None
    line: talk.Line | None = None


KEEP = Verdict("keep")
WAIT = Verdict("wait")


def _said(line: talk.Line) -> str:
    return f"at {line.start_ms // 60000}:{line.start_ms // 1000 % 60:02d}: “{line.text[:SHOWN_CHARS]}”"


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
        cuts: Callable[[str], Callable | None] | None = None,
        model_on: Callable[[], bool] | None = None,
    ):
        self.service, self.state, self.record = service, state, record
        self._clock, self._ffmpeg, self._read_lines = clock, ffmpeg, read
        self._ask = ask or self._ask_model
        self._cuts = cuts or (lambda version_id: service._cut_reader(service.store.get_media(version_id)))
        self._model_on = model_on or (lambda: localvision.config().enabled)
        self._reads: OrderedDict[tuple[str, int, int], list | None] = OrderedDict()
        self._later: dict[tuple[str, str], float] = {}  # skips to try again, and when
        self._answers: tuple[object, dict] | None = None  # the confirmed skips by (show, kind), with their stamp
        self._shows: tuple[float, dict] | None = None  # the library's episodes by show, with when they were listed
        # the skips still to be judged, with the library's generation they were listed at
        self._todo: tuple[int, dict[tuple[str, str], tuple[int, int]]] | None = None

    # ── one skip ────────────────────────────────────────────────────────────────────────────────────────────

    def find(self, version_id: str, kind: str, start_ms: int, end_ms: int) -> tuple[list[talk.Talk], bool]:
        """``talk.story`` of the skip of ``kind`` from ``start_ms`` to ``end_ms``: the lines of talk under it (none
        when there are none or the file has no text subtitles to tell by), and False when the model had to be asked
        about some and gave no answer."""
        media = self.service.store.get_media(version_id)
        bindings = self.service._bindings(version_id) if media else []
        if not bindings:
            return [], True
        _, server_id, meta = bindings[0]
        lines = self._lines(version_id, start_ms - talk.NEXT_BEFORE_MS, end_ms)
        if not lines:
            return [], True
        if kind == "credits" and (opening := self._opening(version_id)):
            inside = self._lines(version_id, *opening)
            if inside and talk.out_of_step(inside, *opening):
                return [], True  # this track's times belong to something else
        duration = media.duration_ms
        show, season, episode = patterns.show_of(server_id, meta), meta.get("season"), meta.get("episode") or 0
        confirmed = self._confirmed(show, kind, version_id, season, episode)
        edges_only = kind == "intro" and self._opening_confirmed(version_id, start_ms, end_ms, season, confirmed)
        if not talk.candidates(lines, start_ms, end_ms, duration, edges_only=edges_only):
            return [], True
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

    def look(self, version_id: str, kind: str, start_ms: int, end_ms: int) -> tuple[list[talk.Talk], bool]:
        """``find``, writing down talk that was found."""
        found, complete = self.find(version_id, kind, start_ms, end_ms)
        if found:
            self._note(version_id, kind, start_ms, end_ms, found)
        return found, complete

    def _note(self, version_id: str, kind: str, start_ms: int, end_ms: int, found: Sequence[talk.Talk]) -> None:
        """Write down the talk under a skip: the certain line when there is one, why it counts, and the stretch that
        would leave all of it alone. A skip that was already moved keeps what was written about it."""
        row = self.record.row(TALK_INSIDE, version_id, kind)
        if row and row["acted"]:
            return
        certain = [t for t in found if t.certain]
        first = (certain or found)[0]
        new = talk.free_stretch([t.line for t in found], start_ms, end_ms)
        would: dict[str, object] = {
            "span": [start_ms, end_ms],
            "new": list(new) if new else None,
            "line": [first.line.start_ms, first.line.end_ms, first.line.text[:SHOWN_CHARS]],
            "why": first.why,
            "certain": bool(certain),
        }
        if first.why == talk.SILENT:
            would["reached"] = first.reached
        self.record.record(TALK_INSIDE, version_id, kind, LOGIC, would, None, claim=True, acted=False)

    # ── what an automatic send does about it ────────────────────────────────────────────────────────────

    def moving(self) -> bool:
        """Whether the ability is on. The first time this is asked after it was turned on, the skips standing then are
        taken: those are never moved."""
        state = self.record.state(TALK_INSIDE)
        if state["state"] != ON:
            return False
        if self.state.get(MOVES_KEY) != state["changed_at"]:
            self.service.store.take_standing_skips()
            self.state.put(MOVES_KEY, state["changed_at"])
        return True

    def apply(self, version_ids: Sequence[str], kind: str, start_ms: int, end_ms: int) -> Verdict:
        """What the talk under it does to this automatic skip of one episode (``version_ids``: its files, the one
        being sent first). Kept off, nothing."""
        if self.record.state(TALK_INSIDE)["state"] == KEPT_OFF:
            return KEEP
        try:
            if self.moving() and not self.service.store.is_standing_skip(version_ids, kind, start_ms, end_ms):
                return self._move(version_ids, kind, start_ms, end_ms)
        except Exception as exc:
            logger.warning("A skip could not be moved off the talk under it: {}", type(exc).__name__)
            return WAIT
        for version_id in version_ids:
            if note := self._hold(version_id, kind, start_ms, end_ms):
                return Verdict("hold", note)
        return KEEP

    def sent(self, version_id: str, kinds: Sequence[str]) -> None:
        """The skips of these kinds were sent moved: an answer of the owner's with the talk under it counts against
        the ability from now on."""
        for kind in kinds:
            self.record.mark_acted(TALK_INSIDE, version_id, kind)

    def _hold(self, version_id: str, kind: str, start_ms: int, end_ms: int) -> str | None:
        """Why this skip may not be sent without the owner, or None. Only certain talk holds it; a skip that cannot be
        judged is sent as before."""
        try:
            found, _ = self.look(version_id, kind, start_ms, end_ms)
        except Exception as exc:
            logger.warning("A skip could not be checked for talk: {}", type(exc).__name__)
            return None
        line = next((t.line for t in found if t.certain), None)
        if line is None:
            return None
        word = "opening" if kind == "intro" else kind
        return f"Somebody is still talking when the {word} skip starts ({_said(line)}), so it needs your approval."

    def _move(self, version_ids: Sequence[str], kind: str, start_ms: int, end_ms: int) -> Verdict:
        """Every file of the episode gets the same skip, so talk found in any of them counts for all."""
        found: list[talk.Talk] = []
        for n, version_id in enumerate(version_ids):
            its, complete = self.look(version_id, kind, start_ms, end_ms)
            if not complete and self._model_on():
                return WAIT
            if n == 0:
                primary = its
            found += its
        if not found:
            return KEEP
        if not primary:  # the talk is in another file's subtitles: written down for the one being sent
            self._note(version_ids[0], kind, start_ms, end_ms, found)
        said = min(found, key=lambda t: (not t.certain, t.line)).line
        word = "opening" if kind == "intro" else kind
        nothing = Verdict(
            "nothing",
            f"Somebody talks under nearly all of the {word} skip ({_said(said)}), so none is sent.",
            line=said,
        )
        span = talk.free_stretch([t.line for t in found], start_ms, end_ms)
        if span is None:
            return nothing
        start, end = self._to_cuts(version_ids[0], span, (start_ms, end_ms))
        if kind == "credits" and end < end_ms:
            # talk follows, so story follows: Plex must not hold these as credits that run to the end of the file
            lengths = [self.service.store.get_media(v).duration_ms for v in version_ids]
            end = min(end, min(lengths) - plex_db.FINAL_TOLERANCE_MS - 1)
        if end - start < talk.MIN_SKIP_MS:
            return nothing
        return Verdict("move", "", start, end if end < end_ms else None, said)

    def _to_cuts(self, version_id: str, span: tuple[int, int], was: tuple[int, int]) -> tuple[int, int]:
        """The moved edges taken on, away from the talk, to a cut of the picture when one is within ``SNAP_MS``."""
        start, end = span
        cuts = self._cuts(version_id)
        if cuts is None:
            return span
        if start > was[0]:
            start = next((c for c in cuts(start, start + SNAP_MS) if start <= c <= start + SNAP_MS), start)
        if end < was[1]:
            end = max((c for c in cuts(max(0, end - SNAP_MS), end) if end - SNAP_MS <= c <= end), default=end)
        return (start, end) if end - start >= talk.MIN_SKIP_MS else span

    # ── the watch ───────────────────────────────────────────────────────────────────────────────────────────

    def watch(self, now: float) -> None:
        """Judge the next few skips the owner has not answered. A skip is judged once; it is looked at again when its
        span or the rules change, or when an answer about it was given and taken back. While nothing in the library
        changes and nothing is left to do, a pass reads nothing."""
        self.moving()  # so the standing skips are taken as soon as the ability is turned on
        generation = self.service.store.skips_generation()
        if self._todo is None or self._todo[0] != generation:
            self._todo = (generation, self._unjudged())
        todo = self._todo[1]
        due = list(islice((key for key in todo if self._later.get(key, 0) <= now), PER_PASS))
        if not due:
            return
        done = self.state.get("talk_inside") or {}
        for key in due:
            version_id, kind = key
            self._later[key] = now + RETRY_S  # stands when this skip gets no answer or cannot be read
            found, complete = self.look(version_id, kind, *todo[key])
            if not found and not complete:
                continue
            del self._later[key]
            done[f"{version_id}:{kind}"] = [LOGIC, *todo.pop(key)]
            if not found:
                self.record.drop_unacted(TALK_INSIDE, {version_id}, {(version_id, k) for k in KINDS if k != kind})
            self.state.put("talk_inside", done)

    def _unjudged(self) -> dict[tuple[str, str], tuple[int, int]]:
        """The unanswered skips not judged at their present span, in the order to judge them. What was judged and is no
        longer unanswered is forgotten, so an answer taken back has it judged again."""
        spans = self.service.store.unanswered_skips()
        was = self.state.get("talk_inside") or {}
        open_keys = {f"{version_id}:{kind}" for version_id, kind in spans}
        done = {key: said for key, said in was.items() if key in open_keys}
        if done != was:
            self.state.put("talk_inside", done)
        return {
            (version_id, kind): span
            for (version_id, kind), span in spans.items()
            if done.get(f"{version_id}:{kind}") != [LOGIC, *span]
        }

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
