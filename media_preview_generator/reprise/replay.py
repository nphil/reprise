"""Decide again, offline, what Reprise would do for episodes whose right answer the owner has given.

Every time the owner sets or approves an intro or credits skip, that skip is the right answer for that episode. A *case*
keeps everything Reprise knew about the episode when it decided (the file's chapters, Plex's own marker from before
anything was written to it, the online databases' times, what the comparison with other episodes and the local vision
model found, and the hard cuts of the picture near every edge that mattered) next to that right answer. Because the rules
read nothing but those saved inputs (``consensus.picks`` and the senders' own ``local_runs`` / ``sure_runs``), a case
can be decided again at any time, in seconds, with the rules as they are now. The score says how often the answer is the
owner's own, and, before anything is released, whether a rule change would ever have sent a wrong span (it must not).

A case is plain JSON (see :func:`case_from_json`); ``python -m media_preview_generator.reprise.replay`` scores files of
cases. ``truthcases`` builds them from the store.
"""

from __future__ import annotations

import argparse
import gzip
import json
import sys
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import chapters, consensus, credits_rules, patterns, showpattern
from .analysis import with_cross_check
from .autosend import is_sure, local_runs, sure_runs
from .models import (
    AnalysisDraft,
    AnalysisResult,
    CandidateWindow,
    DecisionRange,
    Evidence,
    Lesson,
    MediaVersion,
    OnlineWindow,
)

CASE_VERSION = 1
EXACT_MS = 1000  # an edge this close to the owner's is "the same"
NEAR_MS = 3000  # an edge farther than this from the owner's makes a sent span wrong
STORY_MS = 1500  # a sent span reaching this far outside the owner's skip would play less than they want played
HOLD_MS = consensus.EDGE_MS  # a send an edge of which is farther than this from the owner's counts against its show
KINDS = ("intro", "credits")
_SIGNATURE = json.dumps({"audio_streams": [{"plex_id": 1}]})


# ── a case ──────────────────────────────────────────────────────────────────────────────────────────────────────


@dataclass
class Case:
    """One episode's saved inputs and the owner's answer. ``truth`` maps a kind to the owner's ``[start_ms, end_ms]``."""

    id: str
    show: str
    season: int
    episode: int
    duration_ms: int
    chapters: list[list]
    plex: list[dict]
    online: list[dict]
    ranges: list[dict]
    evidence: list[dict]
    cuts: list[list]
    truth: dict[str, list[int]]
    movie: bool = False
    analysed: bool = True  # False: no analysis had finished, so the rules had nothing of theirs to decide from
    extra: dict[str, Any] = field(default_factory=dict)  # anything else worth keeping, e.g. ``title``: the show's name

    @property
    def title(self) -> str:
        """The show's name as a person reads it (``show`` is only what episodes are grouped by)."""
        return str(self.extra.get("title") or self.show)

    def to_json(self) -> dict:
        return {
            "id": self.id,
            "show": self.show,
            "season": self.season,
            "episode": self.episode,
            "duration_ms": self.duration_ms,
            "movie": self.movie,
            "chapters": self.chapters,
            "plex": self.plex,
            "online": self.online,
            "ranges": self.ranges,
            "evidence": self.evidence,
            "cuts": self.cuts,
            "truth": self.truth,
            **({} if self.analysed else {"analysed": False}),
            **({"extra": self.extra} if self.extra else {}),
        }


def case_from_json(data: dict) -> Case:
    return Case(
        data["id"],
        data["show"],
        data["season"],
        data["episode"],
        data["duration_ms"],
        data.get("chapters", []),
        data.get("plex", []),
        data.get("online", []),
        data.get("ranges", []),
        data.get("evidence", []),
        data.get("cuts", []),
        data.get("truth", {}),
        data.get("movie", False),
        data.get("analysed", True),
        data.get("extra", {}),
    )


def load_cases(*paths: str | Path) -> list[Case]:
    """The cases in JSON files (a list of cases each; ``.gz`` files are compressed), in file order."""
    cases: list[Case] = []
    for path in paths:
        raw = Path(path).read_bytes()
        text = gzip.decompress(raw) if str(path).endswith(".gz") else raw
        cases.extend(case_from_json(item) for item in json.loads(text))
    return cases


def save_cases(path: str | Path, cases: Iterable[Case]) -> None:
    text = (json.dumps([c.to_json() for c in cases], separators=(",", ":"), sort_keys=True) + "\n").encode()
    Path(path).write_bytes(gzip.compress(text, mtime=0) if str(path).endswith(".gz") else text)


# ── the saved hard cuts of the picture ──────────────────────────────────────────────────────────────────────────


class SavedCuts:
    """``cuts(start_ms, end_ms)`` read from the stretches a case saved: ``[[start, end, [cut times]], ...]``. A stretch
    nobody saved counts as having no cut, and is remembered in ``missing`` so a score can say how much it guessed."""

    def __init__(self, saved: Sequence[Sequence]):
        self.saved = [(int(a), int(b), [int(t) for t in times]) for a, b, times in saved]
        self.missing = 0

    def __call__(self, start_ms: int, end_ms: int) -> list[int]:
        covered = sorted((a, b) for a, b, _ in self.saved if a < end_ms and b > start_ms)
        reach = start_ms
        for a, b in covered:
            if a > reach:
                break
            reach = max(reach, b)
        if reach < end_ms:
            self.missing += 1
        return sorted(
            {t for a, b, times in self.saved if a < end_ms and b > start_ms for t in times if start_ms <= t <= end_ms}
        )


# ── deciding again ──────────────────────────────────────────────────────────────────────────────────────────────


def _range(r: dict) -> DecisionRange:
    return DecisionRange(
        r["id"],
        r["kind"],
        r["action"],
        r["start_ms"],
        r["end_ms"],
        r.get("review_status", "proposed"),
        False,
        r["origin"],
        r.get("reason_code", ""),
        "",
        tuple(r.get("evidence_ids", ())),
        (),
        False,
        tuple(r.get("suggested_by", ())),
    )


def _evidence(e: dict) -> Evidence:
    return Evidence(e["id"], 0, 1, "replay", "unknown", "", "", None, None, None, e.get("metrics", {}))


@dataclass
class Answer:
    """What Reprise would do about one kind of one episode."""

    start_ms: int
    end_ms: int
    how: str  # "sent" (it would send it by itself) or "suggested" (the owner sees it as a suggestion)
    sure: bool = False
    basis: str = ""  # who stands behind it: "chapter+online+plex+compared", "vision", "matches" ...

    def span(self) -> list[int]:
        return [self.start_ms, self.end_ms]

    @property
    def patterned(self) -> bool:
        """The show's pattern of confirmed episodes is one of the signals behind it (see ``showpattern``)."""
        return consensus.PATTERN in self.basis.split(", ")[0].split("+")


def _inputs(case: Case) -> tuple:
    """What the rules read, rebuilt from a case: ``(kinds, layout, plex, online, ranges, evidence)``."""
    kinds = ("credits",) if case.movie else KINDS
    ranges = tuple(_range(r) for r in case.ranges)
    evidence = tuple(_evidence(e) for e in case.evidence)
    layout = chapters.layout(tuple((str(t), int(a), int(b)) for t, a, b in case.chapters), case.duration_ms)
    plex = [CandidateWindow(**w) for w in case.plex]
    online = [
        OnlineWindow(
            w["kind"], w["start_ms"], w["end_ms"], tuple(w.get("sources", ())), tuple(w.get("dissent", ())), ""
        )
        for w in case.online
    ]
    return kinds, layout, plex, online, ranges, evidence


def opinions_of(case: Case, wanted: Iterable[str]) -> dict[str, consensus.Opinions]:
    """``{kind: what every source said}`` for those of the ``wanted`` kinds this case has."""
    kinds, layout, plex, online, ranges, evidence = _inputs(case)
    return {
        kind: consensus.opinions(kind, case.duration_ms, layout, plex, online, ranges, evidence)
        for kind in wanted
        if kind in kinds
    }


def samples_of(case: Case) -> list[patterns.Sample]:
    """What every source said about each kind the owner answered for this case, with that answer."""
    found = opinions_of(case, [kind for kind, truth in case.truth.items() if truth])
    return [patterns.sample(kind, case.duration_ms, case.truth[kind], opinions) for kind, opinions in found.items()]


def _picks(case: Case, lessons: Sequence[Lesson] = (), shown: Mapping[str, showpattern.Pattern] | None = None):
    """``consensus.picks`` for a saved case: ``({kind: Pick}, {kind: where story follows})``."""
    kinds, layout, plex, online, ranges, evidence = _inputs(case)
    marks = tuple((str(t), int(a), int(b)) for t, a, b in case.chapters)
    habits = showpattern.habits(shown, case.duration_ms, case.id) if shown else None
    return consensus.picks(
        kinds,
        case.duration_ms,
        layout,
        plex,
        online,
        ranges,
        evidence,
        SavedCuts(case.cuts),
        lessons,
        marks,
        habits,
    )


def fillable(kind: str, span: Sequence[int], duration_ms: int, layout, plex, online, ranges, evidence) -> bool:
    """Whether ``span`` may be offered for a kind that has no pick at all (the arguments are ``consensus.opinions``'s).
    Plex has no marker for it (with one, this is not a missing skip), and no other source, nor the comparison with other
    episodes, puts a stretch as long as an end card outside it: that would say this episode's ending is not where the
    season's is. A card of a few seconds elsewhere (after a preview) says nothing."""
    if any(window.kind == kind for window in plex):
        return False
    seen = consensus.opinions(kind, duration_ms, layout, plex, online, ranges, evidence)
    readings = [(s.start_ms, s.end_ms) for s in seen.sources] + consensus.merged(seen.confirmed)
    first, last = span[0] - consensus.TOLERANCE_MS, span[1] + consensus.TOLERANCE_MS
    return not any(
        end - start >= credits_rules.END_CARD_MS and (start < first or end > last) for start, end in readings
    )


def standing(case: Case, kind: str, span: Sequence[int], lessons: Sequence[Lesson] = ()) -> str | None:
    """How a skip found some other way stands to the cross-check's: ``"corrects"`` when the cross-check has a skip of
    ``kind`` for this case, ``"fills"`` when it has none and ``span`` may be offered as one (``fillable``), None
    otherwise (Plex has a marker of its own, or something else speaks against it)."""
    if kind in _picks(case, lessons)[0]:
        return "corrects"
    _, layout, plex, online, ranges, evidence = _inputs(case)
    if fillable(kind, span, case.duration_ms, layout, plex, online, ranges, evidence):
        return "fills"
    return None


def decide_case(
    case: Case, lessons: Sequence[Lesson] = (), shown: Mapping[str, showpattern.Pattern] | None = None
) -> dict[str, Answer]:
    """``{kind: Answer}`` for the kinds the rules answer, from nothing but what the case saved (and what the show's
    ``lessons`` teach, and, when given, the ``shown`` patterns of its confirmed episodes, see ``showpattern``)."""
    duration = case.duration_ms
    kinds, _, _, _, ranges, evidence = _inputs(case)
    marks = tuple((str(t), int(a), int(b)) for t, a, b in case.chapters)
    picks, stories = _picks(case, lessons, shown)
    media = MediaVersion(case.id, "", 0, 0, 0, duration, _SIGNATURE)
    draft = with_cross_check(AnalysisDraft(evidence, ranges, "complete", ()), media, picks, kinds, (), stories)
    result = AnalysisResult(case.id, "replay", 1, "complete", "current", "", "", draft.ranges, draft.evidence, ())
    from .service import confident_picks

    deferred = frozenset(
        r.kind for r in confident_picks(result.ranges, result.evidence) if r.suggested_by == (consensus.SOURCE_NAME,)
    ) & frozenset(KINDS)
    runs, _ = sure_runs(result, set(), [], deferred, duration_ms=duration, marks=marks)
    local, _ = local_runs(result, KINDS, set(), duration, marks)
    answers: dict[str, Answer] = {}
    for kind in kinds:
        if kind in local:
            pick = local[kind][0]
            answers[kind] = Answer(pick.start_ms, pick.end_ms, "sent", True, _basis(pick, result))
        elif kind in runs:
            answers[kind] = Answer(runs[kind][0].start_ms, runs[kind][-1].end_ms, "sent", True, "matches")
        else:
            suggested = next(
                (
                    r
                    for r in result.ranges
                    if r.kind == kind and r.action == "skip" and r.suggested_by == (consensus.SOURCE_NAME,)
                ),
                None,
            )
            if suggested is not None:
                answers[kind] = Answer(
                    suggested.start_ms, suggested.end_ms, "suggested", False, _basis(suggested, result)
                )
            elif kind in picks:
                # the same span was already on the table (the comparison's own skip, an online suggestion): the owner sees that
                same = next(
                    (
                        r
                        for r in result.ranges
                        if r.kind == kind
                        and r.action == "skip"
                        and r.review_status != "rejected"
                        and consensus.same_span(r.start_ms, r.end_ms, picks[kind].start_ms, picks[kind].end_ms)
                    ),
                    None,
                )
                if same is not None:
                    answers[kind] = Answer(same.start_ms, same.end_ms, "suggested", False, "already suggested")
            if kind not in answers and (vision := _vision_pick(result, kind)) is not None:
                # the model's High pick the other sources dispute (or a send's limit refuses) is still what the owner sees
                answers[kind] = Answer(vision.start_ms, vision.end_ms, "suggested", False, "vision")
    return answers


def _vision_pick(result: AnalysisResult, kind: str) -> DecisionRange | None:
    """The skip only the local model suggested for ``kind`` and rated High, as the owner finds it in Review."""
    from .localvision import HIGH
    from .localvision import SOURCE_NAME as VISION

    rated = {e.id: (e.metrics.get("local_model") or {}).get("confidence") for e in result.evidence}
    return next(
        (
            r
            for r in result.ranges
            if r.kind == kind
            and r.action == "skip"
            and r.review_status == "proposed"
            and tuple(r.suggested_by) == (VISION,)
            and any(rated.get(i) == HIGH for i in r.evidence_ids)
        ),
        None,
    )


def _basis(r: DecisionRange, result: AnalysisResult) -> str:
    """Who stands behind a suggested range: the roles of the cross-check's agreeing sources (and the comparison), or the
    model alone."""
    if r.suggested_by != (consensus.SOURCE_NAME,):
        return "vision"
    for e in result.evidence:
        found = e.metrics.get("consensus")
        if e.id in r.evidence_ids and found:
            roles = [s["role"] for s in found.get("signals", ())]
            return "+".join(
                [*roles, *(["compared"] if found.get("compared") else []), *([] if found.get("sure") else ["unsure"])]
            )
    return "cross-check"


# ── scoring ─────────────────────────────────────────────────────────────────────────────────────────────────────


def edge_errors(duration_ms: int, truth: Sequence[int], got: Sequence[int]) -> tuple[int, int]:
    """``(start error, end error)`` in ms, answer minus the owner's. An ending that reaches the end of the file is the same
    as the owner's wherever either one stops short of it by less than the cross-check's own slack."""
    end = 0 if min(truth[1], got[1]) >= duration_ms - consensus.END_SNAP_MS else got[1] - truth[1]
    return got[0] - truth[0], end


@dataclass
class Score:
    """The tally for a group of (episode, kind) pairs the owner has an answer for."""

    n: int = 0
    exact: int = 0  # the answer (sent or suggested) is the owner's within a second at both ends
    near: int = 0  # within three seconds, not exact
    off: int = 0  # an answer, but farther than that
    none: int = 0  # no answer at all
    sent: int = 0  # answers Reprise would send by itself ...
    sent_exact: int = 0  # ... of which exact
    wrong_sends: int = 0  # ... of which an edge is more than NEAR_MS from the owner's
    story_cuts: int = 0  # ... of which the span reaches more than STORY_MS outside the owner's skip
    held: int = 0  # sends kept back as suggestions because the show's recent sends were wrong (see ``patterns.paused``)
    misses: list[dict] = field(default_factory=list)

    def add(self, other: Score) -> None:
        for name in ("n", "exact", "near", "off", "none", "sent", "sent_exact", "wrong_sends", "story_cuts", "held"):
            setattr(self, name, getattr(self, name) + getattr(other, name))
        self.misses.extend(other.misses)

    @property
    def rate(self) -> float:
        return self.exact / self.n if self.n else 0.0


def judge(case: Case, kind: str, answer: Answer | None) -> Score:
    """The tally of one (episode, kind): see :class:`Score`."""
    score = Score(n=1)
    truth = case.truth[kind]
    miss = {
        "id": case.id,
        "show": case.show,
        "title": case.title,
        "season": case.season,
        "episode": case.episode,
        "kind": kind,
        "truth": truth,
    }
    if answer is None:
        score.none = 1
        score.misses.append({**miss, "answer": None, "problem": "no answer"})
        return score
    start, end = edge_errors(case.duration_ms, truth, answer.span())
    worst = max(abs(start), abs(end))
    if worst <= EXACT_MS:
        score.exact = 1
    elif worst <= NEAR_MS:
        score.near = 1
    else:
        score.off = 1
    if answer.how == "sent":
        score.sent = 1
        score.sent_exact = int(worst <= EXACT_MS)
        score.wrong_sends = int(worst > NEAR_MS)
        score.story_cuts = int(start < -STORY_MS or end > STORY_MS)
    if worst > EXACT_MS or score.story_cuts:
        score.misses.append(
            {
                **miss,
                "answer": answer.span(),
                "how": answer.how,
                "basis": answer.basis,
                "start_error_ms": start,
                "end_error_ms": end,
                "problem": "story cut" if score.story_cuts else "wrong send" if score.wrong_sends else "off",
            }
        )
    return score


@dataclass
class Report:
    by_show: dict[str, Score]
    by_kind: dict[str, Score]
    total: Score
    sends: dict[tuple[str, str], list[bool]]  # (show, kind) -> for each send the rules would make, whether it was wrong
    patterned: list[dict] = field(default_factory=list)  # the sends the show's pattern made possible (it was on)
    answers: dict[str, dict[str, Answer]] = field(default_factory=dict)  # case id -> kind -> what the rules answered


def _was_wrong(case: Case, kind: str, answer: Answer) -> bool:
    """Whether a send the rules would have made counts against its show (``patterns.paused``): an edge more than
    ``HOLD_MS`` from the owner's, which is also where it runs on into the story. That is stricter than a send being
    *wrong* in the score (``NEAR_MS``): a show whose last span missed by two seconds is not one to send for unseen."""
    start, end = edge_errors(case.duration_ms, case.truth[kind], answer.span())
    return max(abs(start), abs(end)) > HOLD_MS


def compared(case: Case) -> dict[str, bool]:
    """``{kind: was it off}`` for each kind the owner answered and the comparison of episodes confirmed a span for,
    whether or not that span is what would be sent (see ``patterns.comparison_off``)."""
    found = {}
    ranges = [_range(r) for r in case.ranges]
    for kind, truth in case.truth.items():
        pieces = [r for r in ranges if r.kind == kind and is_sure(r, set())]
        if truth and pieces:
            span = min(r.start_ms for r in pieces), max(r.end_ms for r in pieces)
            found[kind] = max(map(abs, edge_errors(case.duration_ms, truth, span))) > HOLD_MS
    return found


def compared_off(cases: Sequence[Case]) -> dict[str, frozenset[str]]:
    """``{show: kinds}`` whose spans found only by comparing episodes should wait for the owner now. Give the cases
    oldest confirmation first."""
    runs: dict[tuple[str, str], list[bool]] = defaultdict(list)
    for case in cases:
        for kind, off in compared(case).items():
            runs[case.show, kind].append(off)
    found: dict[str, set[str]] = defaultdict(set)
    for (show, kind), history in runs.items():
        if patterns.comparison_off(history):
            found[show].add(kind)
    return {show: frozenset(kinds) for show, kinds in found.items()}


def replay(cases: Sequence[Case], *, learn: bool = True, brake: bool = True, show_patterns: bool = False) -> Report:
    """Decide every case again and score it. With ``learn`` each case is decided with what the owner's *other* episodes
    of the same show taught (never its own answer: that would be reading the answer off the key). With ``brake`` a send
    is kept back as a suggestion when the show's other episodes show Reprise's own recent sends for that kind were wrong
    (``patterns.paused``), and a send found only by comparing episodes also when the comparison was off on most of the
    show's other episodes (``patterns.comparison_off``). With ``show_patterns`` a show's pattern (``showpattern``: learned from the owner's earliest
    confirmed episodes of it, in the order the cases are given, oldest confirmation first) backs a lone reading of the
    episodes after those; the episodes it was learned from are decided without it."""
    by_show: dict[str, Score] = defaultdict(Score)
    by_kind: dict[str, Score] = defaultdict(Score)
    total = Score()
    backed: list[dict] = []
    samples = {case.id: samples_of(case) for case in cases} if learn else {}
    answers: dict[str, dict[str, Answer]] = {}
    sends: dict[tuple[str, str], list[tuple[str, bool]]] = defaultdict(list)  # (show, kind) -> [(case id, was wrong)]
    confirmed: dict[str, list[showpattern.Confirmed]] = defaultdict(list)
    runs: dict[tuple[str, str], list[tuple[str, bool]]] = defaultdict(list)  # the comparison's: (case id, was off)
    for case in cases:
        for kind, off in compared(case).items():
            runs[case.show, kind].append((case.id, off))
        if show_patterns and (known := showpattern.confirmed(case)) is not None:
            confirmed[case.show].append(known)
    shown: dict[tuple[str, int], dict[str, showpattern.Pattern]] = {}
    for case in cases:
        if not case.truth or not case.analysed:
            continue  # the answer still teaches the show, but there is no decision of Reprise's to score
        lessons = (
            patterns.learn(
                s for other in cases if other.show == case.show and other.id != case.id for s in samples[other.id]
            )
            if learn
            else ()
        )
        patterned = None
        if show_patterns:
            if (case.show, case.season) not in shown:
                shown[case.show, case.season] = showpattern.patterns_for(confirmed[case.show], case.season)
            patterned = shown[case.show, case.season]
        answers[case.id] = decide_case(case, lessons, patterned)
        for kind, answer in answers[case.id].items():
            if answer.how == "sent" and case.truth.get(kind):
                sends[case.show, kind].append((case.id, _was_wrong(case, kind, answer)))
    for case in cases:
        if not case.truth or not case.analysed:
            continue
        for kind, truth in case.truth.items():
            if not truth:
                continue
            found = answers[case.id].get(kind)
            held = False
            if brake and found is not None and found.how == "sent":
                others = [wrong for cid, wrong in sends[case.show, kind] if cid != case.id]
                if patterns.paused(others) or (
                    found.basis == "matches"
                    and patterns.comparison_off([off for cid, off in runs[case.show, kind] if cid != case.id])
                ):
                    found, held = replace(found, how="suggested", sure=False, basis=f"{found.basis}, held"), True
            one = judge(case, kind, found)
            one.held = int(held)
            if found is not None and found.how == "sent" and found.patterned:
                start, end = edge_errors(case.duration_ms, truth, found.span())
                backed.append(
                    {
                        "show": case.show,
                        "title": case.title,
                        "season": case.season,
                        "episode": case.episode,
                        "kind": kind,
                        "error_ms": max(abs(start), abs(end)),
                        "story_cut": bool(one.story_cuts),
                    }
                )
            by_show[case.show].add(one)
            by_kind[kind].add(one)
            total.add(one)
    return Report(
        dict(by_show),
        dict(by_kind),
        total,
        {key: [wrong for _, wrong in history] for key, history in sends.items()},
        backed,
        answers,
    )


def paused_kinds(report: Report) -> dict[str, list[str]]:
    """``{show: [kinds]}`` whose automatic sends should wait for the owner now (see ``patterns.paused``). The report's
    cases were decided in the order they were given, so give them oldest confirmation first."""
    found: dict[str, list[str]] = defaultdict(list)
    for (show, kind), history in sorted(report.sends.items()):
        if patterns.paused(history):
            found[show].append(kind)
    return dict(found)


def worst_misses(report: Report, limit: int = 10) -> list[dict]:
    """The answers farthest from the owner's, wrong sends and story cuts first."""
    order = {"story cut": 0, "wrong send": 1, "off": 2, "no answer": 3}
    return sorted(
        report.total.misses,
        key=lambda m: (
            order.get(m["problem"], 4),
            -max(abs(m.get("start_error_ms", 0)), abs(m.get("end_error_ms", 0))),
        ),
    )[:limit]


def _row(name: str, s: Score) -> str:
    return (
        f"{name[:26]:<26} {s.n:>4} {s.exact:>5} {100 * s.rate:>5.1f}% {s.near:>4} {s.off:>4} {s.none:>4} "
        f"{s.sent:>5} {s.sent_exact:>6} {s.wrong_sends:>6} {s.story_cuts:>6} {s.held:>5}"
    )


def format_report(report: Report) -> str:
    head = (
        f"{'show':<26} {'n':>4} {'exact':>5} {'rate':>6} {'near':>4} {'off':>4} {'none':>4} "
        f"{'sends':>5} {'ok':>6} {'wrong':>6} {'story':>6} {'held':>5}"
    )
    lines = [head, "-" * len(head)]
    lines += [_row(show, s) for show, s in sorted(report.by_show.items())]
    lines.append("-" * len(head))
    lines += [_row(kind, s) for kind, s in sorted(report.by_kind.items())]
    lines.append(_row("ALL", report.total))
    if report.patterned:
        right = sum(item["error_ms"] <= EXACT_MS for item in report.patterned)
        lines.append(f"sends the show's pattern made possible: {len(report.patterned)}, exact {right}")
        lines += [
            f"  {item['title']} S{item['season']:02d}E{item['episode']:02d} {item['kind']}: off by {item['error_ms']} ms"
            for item in report.patterned
        ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Decide saved cases again and score them against the owner's answers.")
    parser.add_argument("cases", nargs="+", help="JSON files of cases")
    parser.add_argument("--misses", type=int, default=0, help="also list this many of the worst misses")
    parser.add_argument("--no-brake", action="store_true", help="send even where the show's recent sends were wrong")
    parser.add_argument(
        "--no-lessons", action="store_true", help="decide without what the owner's other episodes taught"
    )
    parser.add_argument(
        "--patterns", action="store_true", help="let a show's pattern of confirmed episodes back a lone reading"
    )
    args = parser.parse_args(argv)
    cases = load_cases(*args.cases)
    report = replay(cases, learn=not args.no_lessons, brake=not args.no_brake, show_patterns=args.patterns)
    print(format_report(report))
    for miss in worst_misses(report, args.misses):
        print(json.dumps(miss, sort_keys=True))
    return 1 if report.total.wrong_sends or report.total.story_cuts else 0


if __name__ == "__main__":
    sys.exit(main())
