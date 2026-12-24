"""Looking at an episode's frames and sound with the newer abilities, in the background and at low priority.

For one episode this works out what each ability would do (``findings``) and writes it down in the ``shadow`` record next
to what Reprise did. An ability that is **on** then also acts on it: the next time the cross-check runs for the episode
(``apply``) its picks carry the result, so nothing here ever reaches Plex except through the same senders, checks and
undo as every other suggestion.

The pass runs one episode at a time, after the other automatic work, only when no one is watching Plex and processing
is not paused (quiet hours included), reading a few seconds around each edge and asking the local model for no more than
``Eyes.budget`` frames. Episodes the owner has an answer for come first, because their record settles at once.
"""

from __future__ import annotations

import hashlib
import json
import statistics
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType

from loguru import logger

from . import (
    approvals,
    chapterfit,
    chapters,
    consensus,
    credits_rules,
    creditveto,
    endingpictures,
    localvision,
    openingmatch,
    patterns,
    postcredits,
    previewtail,
    publishing,
    refine,
    replay,
    reviewrules,
    seasonending,
    shadow,
    showpattern,
    storyunder,
    talkunder,
    truthcases,
)
from . import visionmatch as vm
from .eyes import Eyes
from .models import ORIGIN_PLEX
from .shadow import (
    AUDIT,
    BOUNDARY,
    CHAPTER_FIT,
    ENDING_FILL,
    ENDING_PICTURES,
    ESCALATE,
    OPENING_FILL,
    OPENING_MATCH,
    POST_CREDITS,
    PREVIEW_TAIL,
    REPLACE,
    SAME_SEGMENT,
    SEASON_ENDING,
    SHOW_PATTERN,
    STORY_INSIDE,
    TEXT_VETO,
)

LOGIC = "self-reliance-2"
PATTERN_LOGIC = "show-pattern-1"  # the show pattern ability's own rules: its record is made again when they change
PASS_GAP_S = 60  # an episode is looked at at most this often
RESOLVE_EVERY_S = 600  # the record is compared with the owner's answers at most this often
START_FLOOR_MS = 1500  # a skip that starts this close to the file's start has no start to check
AUDIT_MIN_MS = replay.NEAR_MS  # the picture must put an approved edge further than this away to suggest a change
RETRY_S = 12 * 3600  # an episode that needed the model while it was not loaded is looked at again after this
NOTE_BOUNDARY = "Checked against the picture and the sound."
NOTE_STORY = "The story carries on after the credits, so the skip stops where it starts."
NOTE_CHAPTER = "The opening or ending is the whole chapter: the other sources and your confirmed episodes agree."
NOTE_ENDING = "The whole ending, from where your confirmed episodes of the season put it: the other sources agree."
NOTE_PICTURES = "The whole ending, found by the pictures the season's ending song starts and stops on."
NOTE_OPENING = "Set to the exact opening, as in two of your confirmed episodes of the season"
NOTE_PREVIEW = "The next-episode preview after the song is skipped too, as in your confirmed episodes."
NOTE_DISPUTED = "Needs your look: the picture and the sound disagree about this edge."
NOTE_LONG = "Needs your look: this ending is much longer than the ones you approved for this season."

# What the edge check holds back (it stands behind nothing, and says why) instead of confirming from a cut alone.
MIN_OWNED = 2  # answers the owner approved for other episodes of the season that the length rule needs
LONG_CREDITS = 2.0  # credits longer than this many times the owner's usual for the season are held back ...
EARLY_CREDITS_MS = (
    15_000  # ... and so are credits that start this much earlier before the file's end than the earliest approved
)
LONG, FIRST_FRAME, NO_WITNESS = "long", "first_frame", "no_witness"
# What an ability that is on does to a pick, in this order: an edge is moved, the whole opening or ending takes its place
# (and then runs on through the preview), and what keeps story in or sends the pick to Review has the last word,
# whichever was written down first.
APPLY_ORDER = (
    BOUNDARY,
    CHAPTER_FIT,
    SEASON_ENDING,
    ENDING_PICTURES,
    ENDING_FILL,
    OPENING_MATCH,
    OPENING_FILL,
    PREVIEW_TAIL,
    POST_CREDITS,
    ESCALATE,
)
OPENINGS = (OPENING_MATCH, OPENING_FILL)
# Abilities whose findings written down while they only watched are acted on once they are on, one episode a pass:
# (ability, kind, where what was already asked for is remembered).
ACT_LATER = (
    (ENDING_FILL, "credits", "ending_fill_asked"),
    (OPENING_FILL, "intro", "opening_fill_asked"),
    (OPENING_MATCH, "intro", "opening_match_asked"),
)
SONG_REFS = 6  # confirmed episodes of the season (nearest first) looked at for its ending song
SONGS_KEPT = 12  # of their songs kept in memory (under 5 MB each)
OPENING_REFS = 6  # confirmed episodes of the season (nearest first) its opening is compared with
OPENINGS_KEPT = 24  # of their openings kept in memory (under 1 MB each)
TAILS_KEPT = 6  # other episodes' endings kept in memory for the story-under-names look (under 2 MB each)
STORY_CARDS_OPEN = 3  # story-under-names questions that may wait for the owner at once, in the whole library
STORY_GAP_S = (
    30 * 60
)  # a story-under-names look reads minutes of video: this rare while episodes wait for their own look
WITNESSES = ("compared", "matches")  # an answer's basis that says the picture recurs in other episodes


@dataclass(frozen=True)
class Finding:
    name: str
    kind: str
    would: dict
    actual: dict | None
    claim: bool


def _final(duration_ms: int, end_ms: int) -> bool:
    return end_ms >= duration_ms - consensus.END_SNAP_MS


def _story_follows(kind: str, end_ms: int, marks: Sequence[Sequence], duration_ms: int) -> bool:
    """Whether the file's chapters put story right after this end of the credits. Where the credits stop is then the
    owner's call (the ending may be skipped over the story, or not), not something the picture can say is right."""
    if kind != "credits" or not marks:
        return False
    return any(
        a >= end_ms - credits_rules.TOUCH_MS
        for a, _ in chapters.story_after([(str(t), int(a), int(b)) for t, a, b in marks], duration_ms)
    )


def held_reason(
    kind: str, span: Sequence[int], duration_ms: int, owned: Mapping[str, Sequence[Sequence[int]]], plex: Sequence[dict]
) -> str | None:
    """Why the edge check must not stand behind ``span`` however well a cut and a change of sound sit on its edges, or
    None. ``owned`` is what the owner approved for the other episodes of the season (``{kind: [[start, end, length of
    file]]}``), ``plex`` Plex's own markers of this episode from before anything was written.

    Credits much longer than the season's approved ones (more than ``LONG_CREDITS`` times their median length, or
    starting ``EARLY_CREDITS_MS`` earlier before the end of the file than the earliest of them) are the closing scene
    taken for credits: a scene cut proves nothing there. An intro that starts at the very first frame is accepted only
    where the owner's intros of the season start there too (or, with none approved yet, Plex's own marker does): a file
    often opens with seconds of something else, and a start at 0:00 is a cut by definition."""
    start, end = span[0], span[1]
    mine = owned.get(kind, ())
    if kind == "credits" and len(mine) >= MIN_OWNED:
        usual = statistics.median(e - s for s, e, _ in mine)
        earliest_left = max(d - s for s, _, d in mine)
        if end - start > LONG_CREDITS * usual or duration_ms - start > earliest_left + EARLY_CREDITS_MS:
            return LONG
    if kind == "intro" and start <= START_FLOOR_MS:
        starts = [s for s, _, _ in mine]
        if starts:
            agree = statistics.median(starts) <= START_FLOOR_MS
        else:
            agree = any(
                w.get("kind") == "intro" and w.get("start_ms", START_FLOOR_MS + 1) <= START_FLOOR_MS for w in plex
            )
        if not agree:
            return FIRST_FRAME
    return None


def edge_findings(
    kind: str,
    span: list[int],
    how: str,
    duration_ms: int,
    eyes: Eyes,
    marks: Sequence[Sequence] = (),
    owned: Mapping[str, Sequence[Sequence[int]]] | None = None,
    plex: Sequence[dict] = (),
    basis: str = "",
) -> list[Finding]:
    """The edge check of one answer (``span`` is what Reprise would send or suggest) and, where it cannot settle an
    edge, the escalation that sends it to Review. ``basis`` says who stands behind the answer (see ``replay.Answer``).
    What ``held_reason`` rules out is written down without a claim, and credits much longer than the season's go to
    Review; a credits start also needs a witness that is not a cut (the model's look at the frames, or the picture
    recurring in other episodes), because the cut and the change of sound at the start of the closing scene look the
    same as the ones at the start of the credits."""
    start, end = span
    actual = {"span": list(span), "how": how}
    held = held_reason(kind, span, duration_ms, owned or {}, plex)
    if held == LONG:
        would = {"span": list(span), "moved": False, "basis": [], "asked": 0, "held": held}
        clip = {"escalate": LONG, "span": list(span), "clips": []}
        return [Finding(BOUNDARY, kind, would, actual, False), Finding(ESCALATE, kind, clip, actual, True)]
    ref_s = refine.refine_edge(eyes, "start", start, duration_ms) if start > START_FLOOR_MS else None
    leave_end = _final(duration_ms, end) or _story_follows(kind, end, marks, duration_ms)
    ref_e = refine.refine_edge(eyes, "end", end, duration_ms) if not leave_end else None
    checked = [r for r in (ref_s, ref_e) if r is not None]
    if not checked:
        return []
    if held is None and kind == "credits" and ref_s is not None:
        if "model" not in ref_s.basis and not any(w in basis for w in WITNESSES):
            held = NO_WITNESS
    found = []
    claim = all(r.claims for r in checked) and held is None
    new = [ref_s.at_ms if ref_s else start, ref_e.at_ms if ref_e else end]
    would = {
        "span": new,
        "moved": new != list(span),
        "basis": sorted({b for r in checked for b in r.basis}),
        "asked": sum(r.asked for r in checked),
        **({"held": held} if held else {}),
    }
    if claim or held or any(r.status == refine.DISPUTED for r in checked):
        found.append(Finding(BOUNDARY, kind, would, actual, claim))
    disputed = [r for r in checked if r.status == refine.DISPUTED]
    if disputed:
        clips = sorted({t for r in disputed for t in r.candidates})
        found.append(
            Finding(ESCALATE, kind, {"escalate": "edges", "span": list(span), "clips": clips[:6]}, actual, True)
        )
    return found


def story_finding(
    kind: str, span: list[int], how: str, marks: list[list], duration_ms: int, eyes: Eyes
) -> Finding | None:
    """Whether story follows the credits of an answer that runs to the very end of the file."""
    if kind != "credits" or not _final(duration_ms, span[1]):
        return None
    story = postcredits.detect([(str(t), int(a), int(b)) for t, a, b in marks], span[0], duration_ms, eyes)
    actual = {"span": list(span), "how": how}
    if story is None:
        return Finding(POST_CREDITS, kind, {"final": True}, actual, True)
    end = story.from_ms
    moved = refine.refine_edge(eyes, "end", end, duration_ms)
    if moved.claims and abs(moved.at_ms - end) <= refine.MOVE_MS:
        end = moved.at_ms
    return Finding(
        POST_CREDITS,
        kind,
        {"final": False, "end_ms": end, "basis": list(story.basis), "asked": story.asked},
        actual,
        True,
    )


def audit_findings(case: replay.Case, eyes: Eyes) -> list[Finding]:
    """For each skip the owner approved: whether the picture and the sound agree with it, or put an edge further away
    than ``AUDIT_MIN_MS`` (then a correction is suggested; the approval itself is never touched)."""
    found = []
    for kind, span in case.truth.items():
        if not span:
            continue
        start, end = span
        ref_s = refine.refine_edge(eyes, "start", start, case.duration_ms) if start > START_FLOOR_MS else None
        ref_e = refine.refine_edge(eyes, "end", end, case.duration_ms) if not _final(case.duration_ms, end) else None
        checked = [r for r in (ref_s, ref_e) if r is not None]
        if not checked or not all(r.claims for r in checked):
            continue
        new = [ref_s.at_ms if ref_s else start, ref_e.at_ms if ref_e else end]
        differs = any(abs(a - b) > AUDIT_MIN_MS for a, b in zip(new, span, strict=True))
        would = {
            "span": new if differs else list(span),
            "differs": differs,
            "basis": sorted({b for r in checked for b in r.basis}),
        }
        found.append(Finding(AUDIT, kind, would, {"span": list(span), "how": "approved"}, True))
    return found


def replace_finding(kind: str, own: tuple[int, int], checked: list[Finding]) -> Finding | None:
    """Whether Reprise's own earlier send for ``kind`` (``own``) should be replaced by the answer now: only when that
    answer is strictly longer (more than ``replay.NEAR_MS``), takes in the whole of the earlier one (within a second)
    and the edge check stands behind it (no dispute, every edge settled)."""
    decided = next((f for f in checked if f.name == BOUNDARY and f.claim), None)
    if decided is None or any(f.name == ESCALATE for f in checked):
        return None
    start, end = decided.would["span"]
    if (
        (end - start) - (own[1] - own[0]) <= replay.NEAR_MS
        or start > own[0] + replay.EXACT_MS
        or end < own[1] - replay.EXACT_MS
    ):
        return None
    would = {"span": [start, end], "replaces": list(own), "basis": decided.would["basis"]}
    return Finding(REPLACE, kind, would, {"span": list(own), "how": "sent"}, True)


def refine_finding(
    case: replay.Case, kind: str, answer: replay.Answer, owned: Mapping[str, Sequence[Sequence[int]]] | None
) -> Finding | None:
    """What the ability that makes Plex's own skip exact would do for ``kind``: the answer, when it only refines the
    skip Plex has on the same stretch (``reviewrules.is_refinement``). The sources are the online databases and the
    file's chapters; the AI model is not one of them, and its single label never decides it. Nothing for an episode
    where Plex has no skip of the kind or the owner's scenes are involved."""
    marker = next((w for w in case.plex if w["kind"] == kind), None)
    if marker is None or not case.chapters and not case.online:
        return None
    sources = [(w["start_ms"], w["end_ms"]) for w in case.online if w["kind"] == kind]
    mark = chapters.layout(_marks(case), case.duration_ms).get(kind)
    if mark is not None:
        sources.append((mark.start_ms, mark.end_ms))
    span = (marker["start_ms"], min(marker["end_ms"], case.duration_ms))
    keeps = [
        (r["start_ms"], r["end_ms"])
        for r in case.ranges
        if r.get("action") == "keep"
        and (r.get("origin") == "manual" or r.get("review_status", "proposed") != "proposed")
    ]
    proposal = reviewrules.Proposal(
        kind,
        answer.start_ms,
        answer.end_ms,
        case.duration_ms,
        sure=answer.sure,
        ai_only=answer.basis == "vision",
        sources=tuple(sources),
        story=sum(max(0, min(span[1], b) - max(span[0], a)) for a, b in keeps) > replay.NEAR_MS,
        marker=span,
        season_ms=tuple(e - s for s, e, _ in (owned or {}).get(kind, ())),
    )
    if not reviewrules.is_refinement(proposal):
        return None
    return Finding(SAME_SEGMENT, kind, {"span": answer.span()}, {"span": list(span), "how": "plex"}, True)


def _readings(case: replay.Case, kind: str, answer: replay.Answer) -> list[tuple[int, int]]:
    """Every opinion about ``kind`` of one episode that is not its chapters' own, the answer included."""
    _, layout, plex, online, ranges, evidence = replay._inputs(case)
    seen = consensus.opinions(kind, case.duration_ms, layout, plex, online, ranges, evidence)
    readings = [(s.start_ms, s.end_ms) for s in seen.sources if s.role != consensus.CHAPTER]
    readings += consensus.merged(seen.confirmed)
    readings.append((answer.start_ms, answer.end_ms))
    return readings


def _confirmer(eyes: Eyes | None, duration_ms: int) -> Callable[[str, int], bool]:
    """Whether the picture and the sound confirm an edge (``refine``); nobody looks without ``eyes``."""

    def confirm(edge: str, ms: int) -> bool:
        if eyes is None:
            return False
        found = refine.refine_edge(eyes, edge, ms, duration_ms)
        return found.claims and abs(found.at_ms - ms) <= refine.SAME_MS

    return confirm


def ending_finding(
    case: replay.Case,
    answers: Mapping[str, replay.Answer],
    shown: Mapping[str, showpattern.Pattern],
    eyes: Eyes | None = None,
) -> Finding | None:
    """What the whole-ending ability (``seasonending``) would do: when Plex has no credits marker and the answer is only a
    piece of the ending, the whole stretch the season's pattern (``shown``) puts it at."""
    answer = answers.get("credits")
    if answer is None or any(w.get("kind") == "credits" for w in case.plex):
        return None
    habit = showpattern.habits(shown, case.duration_ms, case.id).get("credits")
    if habit is None:
        return None
    readings = _readings(case, "credits", answer)
    found = seasonending.propose((answer.start_ms, answer.end_ms), readings, habit, _confirmer(eyes, case.duration_ms))
    if found is None:
        return None
    would = {
        "span": [found.start_ms, found.end_ms],
        "anchored": list(found.anchored),
        "confirmed": list(found.confirmed),
        "basis": answer.basis,
    }
    return Finding(SEASON_ENDING, "credits", would, {"span": answer.span(), "how": answer.how}, True)


def chapter_finding(
    case: replay.Case,
    kind: str,
    answer: replay.Answer,
    peers: Sequence[chapterfit.Peer],
    eyes: Eyes | None = None,
) -> Finding | None:
    """What the whole-chapter ability (``chapterfit``) would do for ``kind``: when the answer is only a piece of the one
    typical-length chapter the readings are the opening or ending of, the whole chapter, with the answer next to it.
    ``eyes`` (None: nobody looks at the picture, only the readings count) confirms a chapter edge no reading reaches."""
    readings = _readings(case, kind, answer)
    confirm = _confirmer(eyes, case.duration_ms)

    found = chapterfit.complete(kind, readings, _marks(case), case.duration_ms, peers, confirm)
    if found is None or not chapterfit.extends(found, answer.span()):
        return None
    would = {
        "span": [found.start_ms, found.end_ms],
        "anchored": list(found.anchored),
        "confirmed": list(found.confirmed),
        "peers": list(found.peers),
        "basis": answer.basis,
    }
    return Finding(CHAPTER_FIT, kind, would, {"span": answer.span(), "how": answer.how}, True)


def peers_of(rows: Sequence[tuple]) -> list[chapterfit.Peer]:
    """The owner's other confirmed episodes of a season as ``chapterfit`` reads them (``store.peer_cases``)."""
    return [
        chapterfit.Peer(truth, tuple((str(t), int(a), int(b)) for t, a, b in marks), int(duration))
        for truth, marks, duration in rows
    ]


def _marks(case: replay.Case):
    return tuple((str(t), int(a), int(b)) for t, a, b in case.chapters)


def findings(
    case: replay.Case,
    answers: dict[str, replay.Answer],
    eyes: Eyes,
    own: dict[str, tuple[int, int]] | None = None,
    owned: Mapping[str, Sequence[Sequence[int]]] | None = None,
    peers: Sequence[chapterfit.Peer] = (),
) -> list[Finding]:
    """Everything the abilities would say about one episode: its answers (``decide_case``) are checked, the owner's
    approved skips, if it has any, are audited, and where Reprise's own earlier send (``own``) is shorter than the
    answer now, it says so. ``owned`` is what the owner approved for the other episodes of this season (see
    ``held_reason``)."""
    found: list[Finding] = []
    for kind, answer in answers.items():
        edges = edge_findings(
            kind,
            answer.span(),
            answer.how,
            case.duration_ms,
            eyes,
            case.chapters,
            owned,
            case.plex,
            answer.basis,
        )
        found += edges
        if own and kind in own and answer.sure:
            replacement = replace_finding(kind, own[kind], edges)
            if replacement is not None:
                found.append(replacement)
        refine = refine_finding(case, kind, answer, owned)
        if refine is not None:
            found.append(refine)
        story = story_finding(kind, answer.span(), answer.how, case.chapters, case.duration_ms, eyes)
        if story is not None:
            found.append(story)
        whole = chapter_finding(case, kind, answer, peers, eyes) if peers else None
        if whole is not None:
            found.append(whole)
    found += audit_findings(case, eyes) if case.truth else []
    return found


# ── acting on what was found ────────────────────────────────────────────────────────────────────────────────────


def _nothing_fills(kind: str, span: Sequence[int]) -> bool:
    return False


def _from_pictures(kind: str, span: Sequence[int], duration_ms: int, label: str, note: str) -> consensus.Pick:
    """A sure skip that rests on what an ability read from the episode itself."""
    start, end = span
    source = consensus.Source(consensus.PICTURES, label, start, end)
    return consensus.Pick(kind, start, end, _final(duration_ms, end), True, (source,), False, (), (note,))


def apply(
    picks: dict,
    rows: list[dict],
    acting: Callable[[str], bool],
    duration_ms: int,
    fillable: Callable[[str, Sequence[int]], bool] = _nothing_fills,
    plex: Mapping[str, Sequence[Sequence[int]]] = MappingProxyType({}),
    spoken: Collection[str] = (),
) -> tuple[dict, list[dict]]:
    """The cross-check's ``picks`` changed by the abilities that are on, from the rows written down for this episode.
    A row only counts while the pick is still the span it was written for (within a second): when the rules or the
    sources moved it since, the row is stale and ignored. Two kinds of row make a pick where Reprise has none: a missing
    ending or opening, only while ``fillable(kind, span)`` says nothing speaks against it, and an exact opening next to
    Plex's, only while Plex's marker of that kind (``plex``: kind to its spans) is still the one that was looked at. No
    opening is touched for a kind in ``spoken``: the owner has answered it or said it gets no skip. Every change is a
    plain note on the pick. Returns the new picks and the rows that changed something."""
    out, used = dict(picks), []
    for row in sorted((r for r in rows if r["name"] in APPLY_ORDER), key=lambda r: APPLY_ORDER.index(r["name"])):
        name, kind = row["name"], row["kind"]
        if name in OPENINGS and kind in spoken:
            continue
        if name in (ENDING_FILL, OPENING_FILL):
            span = row["would"]["span"]
            if row["claim"] and acting(name) and kind not in picks and fillable(kind, span):
                label, note = ("Ending song", NOTE_PICTURES) if name == ENDING_FILL else ("Opening", NOTE_OPENING)
                out[kind] = _from_pictures(kind, span, duration_ms, label, note)
                used.append(row)
            continue
        if name == OPENING_MATCH and (row["actual"] or {}).get("how") == "plex":
            unchanged = list(plex.get(kind, ())) == [row["actual"]["span"]]
            if row["claim"] and acting(name) and unchanged and not (kind in picks and picks[kind].sure):
                out[kind] = _from_pictures(kind, row["would"]["span"], duration_ms, "Opening", NOTE_OPENING)
                used.append(row)
            continue
        base = picks.get(row["kind"])
        if base is None or not row["claim"] and row["name"] != ESCALATE or not acting(row["name"]):
            continue
        was = (row["actual"] or {}).get("span")
        if was is None or abs(was[0] - base.start_ms) > replay.EXACT_MS or abs(was[1] - base.end_ms) > replay.EXACT_MS:
            continue
        pick, would = out[row["kind"]], row["would"]
        if row["name"] == BOUNDARY and would.get("moved"):
            out[row["kind"]] = replace(
                pick, start_ms=would["span"][0], end_ms=would["span"][1], notes=(*pick.notes, NOTE_BOUNDARY)
            )
        elif row["name"] == POST_CREDITS and would.get("final") is False and pick.final:
            out[row["kind"]] = replace(
                pick, end_ms=would["end_ms"], final=False, sure=False, notes=(*pick.notes, NOTE_STORY)
            )
        elif row["name"] in (CHAPTER_FIT, SEASON_ENDING, ENDING_PICTURES, OPENING_MATCH):
            out[row["kind"]] = replace(
                pick,
                start_ms=would["span"][0],
                end_ms=would["span"][1],
                sure=True,
                final=_final(duration_ms, would["span"][1]),
                notes=(
                    *pick.notes,
                    {
                        CHAPTER_FIT: NOTE_CHAPTER,
                        SEASON_ENDING: NOTE_ENDING,
                        ENDING_PICTURES: NOTE_PICTURES,
                        OPENING_MATCH: NOTE_OPENING,
                    }[row["name"]],
                ),
            )
        elif row["name"] == PREVIEW_TAIL:  # the end only: it never makes a pick sure
            out[row["kind"]] = replace(pick, end_ms=would["span"][1], final=True, notes=(*pick.notes, NOTE_PREVIEW))
        elif row["name"] == ESCALATE:
            note = NOTE_LONG if would.get("escalate") == LONG else NOTE_DISPUTED
            out[row["kind"]] = replace(pick, sure=False, notes=(*pick.notes, note))
        else:
            continue
        used.append(row)
    return out, used


# ── the background pass ─────────────────────────────────────────────────────────────────────────────────────────


def pattern_findings(plain: Mapping[str, replay.Answer], shown: Mapping[str, replay.Answer]) -> list[Finding]:
    """What the show pattern (``showpattern``) adds for one episode: the sends it makes possible. ``plain`` is what the
    rules answer without it, ``shown`` with it; a kind it changed from "not sent" to "sent" is a claim, with what Reprise
    did without it next to it."""
    found = []
    for kind, answer in shown.items():
        before = plain.get(kind)
        if answer.how == "sent" and answer.patterned and not (before is not None and before.how == "sent"):
            actual = {"span": before.span(), "how": before.how} if before is not None else None
            found.append(Finding(SHOW_PATTERN, kind, {"span": answer.span(), "basis": answer.basis}, actual, True))
    return found


def _ffmpeg() -> str:
    from ..gpu.ffmpeg_capabilities import ffmpeg_binary

    return ffmpeg_binary()


class SelfReliance:
    """Runs the abilities over the library one episode at a time and keeps their record (see ``shadow``)."""

    def __init__(
        self,
        service,
        state,
        record: shadow.Shadow,
        *,
        clock=time.time,
        hold=lambda: None,
        paused=lambda: False,
        tell=lambda spec, figures: True,
        warn=lambda spec, why: None,
        warn_pattern=lambda title, kind, why: None,
        make_eyes: Callable[[str, localvision.Config], Eyes] | None = None,
    ) -> None:
        self.service, self.state, self.record, self._clock = service, state, record, clock
        self._hold, self._paused, self._tell, self._warn = hold, paused, tell, warn
        self._warn_pattern = warn_pattern
        self._make_eyes = make_eyes or self._eyes
        self._lock = threading.Lock()
        self.last: dict = {}
        self._songs: OrderedDict[tuple[str, int, int], endingpictures.Song | None] = OrderedDict()
        self._pictures_later: dict[str, float] = {}
        self._openings: OrderedDict[tuple[str, int, int], openingmatch.Opening | None] = OrderedDict()
        self._openings_later: dict[str, float] = {}
        self._cases: dict[str, tuple[int, tuple[int, int, int] | None]] = {}  # saved cases already parsed
        self._tails: OrderedDict[str, vm.Frames] = OrderedDict()
        self._previews_later: dict[str, float] = {}
        self._story_looked = 0.0
        self.talk = talkunder.TalkUnder(service, state, record, clock=clock, ffmpeg=_ffmpeg)

    # what the cross-check reads

    def apply(
        self,
        version_id: str,
        picks: dict,
        duration_ms: int,
        fillable: Callable[[str, Sequence[int]], bool] = _nothing_fills,
        plex: Mapping[str, Sequence[Sequence[int]]] = MappingProxyType({}),
    ) -> dict:
        """``picks`` changed by the abilities that are on (see ``apply``); unchanged while none is."""
        if not any(self.record.acting(name) for name in shadow.CAPABILITIES):
            return picks
        rows = self.record.rows_of(version_id)
        spoken = self._spoken(version_id) if any(row["name"] in OPENINGS for row in rows) else ()
        out, used = apply(picks, rows, self.record.acting, duration_ms, fillable, plex, spoken)
        for row in used:
            self.record.mark_acted(row["name"], version_id, row["kind"])
        return out

    def _spoken(self, version_id: str) -> set[str]:
        """The kinds of this episode the owner has answered or said get no skip."""
        store = self.service.store
        with store.marker_store._reading() as conn:
            answered = set(truthcases.truth_of(conn, version_id))
        return answered | set(store.no_skip([version_id]).get(version_id, ()))

    def habits(self, version_id: str, show: str, season: int, duration_ms: int) -> dict:
        """``{kind: consensus.Habit}``: where the show's pattern puts each kind for this file, while the show pattern
        ability is on (empty otherwise: it only watches then, see ``showpattern``)."""
        learner = getattr(self.service, "learner", None)
        if learner is None or not self.record.acting(SHOW_PATTERN):
            return {}
        return showpattern.habits(learner.show_patterns(show, season), duration_ms, truthcases.case_id(version_id))

    def used_patterns(self, version_id: str, picks: dict) -> None:
        """Write down that the show pattern acted on these picks (``consensus.Pick.patterned``), so an answer from the
        owner that disagrees takes the ability back."""
        for kind, pick in picks.items():
            if pick.patterned and pick.sure:
                would = {"span": [pick.start_ms, pick.end_ms], "basis": "pattern"}
                self.record.record(SHOW_PATTERN, version_id, kind, PATTERN_LOGIC, would, None, claim=True, acted=True)

    # the pass

    def _eyes(self, path: str, cfg: localvision.Config) -> Eyes:
        return Eyes(path, localvision.FfmpegSource(_ffmpeg()), cfg)

    def run(self, now: float | None = None) -> None:
        """One pass, called every minute by the scheduler: settle the record, then look at one more episode."""
        now = self._clock() if now is None else now
        if not self._lock.acquire(blocking=False):
            return
        try:
            if now - self.state.get("self_reliance_resolve", 0) >= RESOLVE_EVERY_S:
                self.state.put("self_reliance_resolve", now)
                self.settle(now)
            if self._hold() or self._paused() or now - self.state.get("self_reliance_pass", 0) < PASS_GAP_S:
                return
            self.state.put("self_reliance_pass", now)
            version_id = self._next(now)
            if version_id is not None:
                self.look(version_id, now)
            if not (self._hold() or self._paused()):  # looking took a while: Plex may be playing by now
                self.watch_pictures(now)
                self.fill_next()
            if not (self._hold() or self._paused()):
                self.watch_openings(now)
            extras = [self.watch_previews, self.raise_stories, self.talk.watch]
            if version_id is None or now - self._story_looked >= STORY_GAP_S:
                extras.append(self.watch_stories)
            for extra in extras:
                if not (self._hold() or self._paused()):  # and so did what ran before
                    extra(now)
        finally:
            self._lock.release()

    def settle(self, now: float) -> None:
        """Compare the record with what the owner has since decided, then let the abilities turn on or off."""
        store = self.service.store
        if not self._hold() and not self._paused():
            self.watch_chapters(now)
            self.watch_endings(now)
            self.watch_patterns(now)  # a replay of the owner's answers: not while Plex plays or processing is paused
        waiting = {
            r["version_id"]
            for r in self.record._query(
                "SELECT DISTINCT version_id FROM reprise_shadow WHERE state=? AND claim=1", shadow.PENDING
            )
        }
        if waiting:
            with store.marker_store._reading() as conn:
                truths = {v: truthcases.truth_of(conn, v) for v in waiting}
            durations = {v: m.duration_ms for v in waiting if (m := store.get_media(v)) is not None}
            self.record.resolve(truths, durations)
        self.record.forget_old()
        self._void_failed_patterns(now)
        self.record.maintain(now, self._tell, self._warn)

    def watch_patterns(self, now: float) -> None:
        """The show pattern's record for the episodes the owner has answered: decide every one again with and without
        the pattern (``replay``, which never lets an episode use the pattern it was learned from) and write down each send
        the pattern alone made possible. Done again only when the owner's answers or the rules changed. Also tells the
        owner, once, when a pattern the ability was using no longer holds."""
        store = self.service.store
        stamp = [PATTERN_LOGIC, consensus.LOGIC, store.truth_stamp()]
        if self.state.get("pattern_watch") == stamp:
            return
        rows = store.truth_cases()
        cases = [replay.case_from_json(json.loads(data)) for _, _, _, _, data in rows]
        owner = {case.id: row[0] for case, row in zip(cases, rows, strict=True)}  # a case's id is not its version's
        plain = replay.replay(cases, learn=True, brake=False)
        shown = replay.replay(cases, learn=True, brake=False, show_patterns=True)
        keep = set()
        for case in cases:
            for f in pattern_findings(plain.answers.get(case.id, {}), shown.answers.get(case.id, {})):
                self.record.record(f.name, owner[case.id], f.kind, PATTERN_LOGIC, f.would, f.actual, claim=f.claim)
                keep.add((owner[case.id], f.kind))
        self.record.drop_unacted(SHOW_PATTERN, set(owner.values()), keep)
        self._pattern_notices(cases)
        self.state.put("pattern_watch", stamp)

    def watch_chapters(self, now: float) -> None:
        """The whole-chapter ability's record for the episodes the owner has answered: decide every one again and write
        down each one whose answer is only a piece of its chapter, with the other episodes of the season (never its own
        answer) as the evidence the chapter is the opening or ending there. No frame is looked at: only the readings
        stand on the edges. Done again only when the owner's answers or the rules changed."""
        store = self.service.store
        stamp = [chapterfit.LOGIC, consensus.LOGIC, store.truth_stamp()]
        if self.state.get("chapter_watch") == stamp:
            return
        rows = store.truth_cases()
        cases = [replay.case_from_json(json.loads(data)) for _, _, _, _, data in rows]
        owner = {case.id: row[0] for case, row in zip(cases, rows, strict=True)}
        seasons: dict[tuple[str, int], list[replay.Case]] = {}
        for case in cases:
            seasons.setdefault((case.show, case.season), []).append(case)
        answers = replay.replay(cases, learn=True, brake=False).answers
        keep = set()
        for case in cases:
            peers = [
                chapterfit.Peer(other.truth, _marks(other), other.duration_ms)
                for other in seasons[case.show, case.season]
                if other.id != case.id
            ]
            for kind, answer in answers.get(case.id, {}).items():
                f = chapter_finding(case, kind, answer, peers)
                if f is not None:
                    self.record.record(
                        f.name, owner[case.id], f.kind, chapterfit.LOGIC, f.would, f.actual, claim=f.claim
                    )
                    keep.add((owner[case.id], f.kind))
        self.record.drop_unacted(CHAPTER_FIT, set(owner.values()), keep)
        self.state.put("chapter_watch", stamp)

    def watch_endings(self, now: float) -> None:
        """The whole-ending ability's record for the episodes the owner has answered: decide every one again and write down
        each one whose answer is only a piece of the season's ending (an episode never uses a pattern learned from it, see
        ``showpattern.habits``). No frame is looked at. Done again only when the owner's answers or the rules changed."""
        store = self.service.store
        learner = getattr(self.service, "learner", None)
        stamp = [seasonending.LOGIC, consensus.LOGIC, store.truth_stamp()]
        if learner is None or self.state.get("ending_watch") == stamp:
            return
        rows = store.truth_cases()
        cases = [replay.case_from_json(json.loads(data)) for _, _, _, _, data in rows]
        owner = {case.id: row[0] for case, row in zip(cases, rows, strict=True)}
        answers = replay.replay(cases, learn=True, brake=False).answers
        keep = set()
        for case in cases:
            f = ending_finding(case, answers.get(case.id, {}), learner.show_patterns(case.show, case.season))
            if f is not None:
                self.record.record(f.name, owner[case.id], f.kind, seasonending.LOGIC, f.would, f.actual, claim=f.claim)
                keep.add((owner[case.id], f.kind))
        self.record.drop_unacted(SEASON_ENDING, set(owner.values()), keep)
        self.state.put("ending_watch", stamp)

    def watch_pictures(self, now: float) -> bool:
        """One more episode for the two ending-pictures abilities (``endingpictures``): of a season with two or more
        owner-confirmed endings, analysed or not, the owner-answered ones first (their record settles at once). What is
        found is written down under the one it belongs to: correcting a skip Reprise has, or filling a missing one (see
        ``_standing``). It has its own list of what it has looked at, because a season's answers arrive long after its
        episodes were looked at: an episode is looked at again when the confirmed episodes nearest to it change, or when
        it has been analysed since. Returns whether one was."""
        due = self._pictures_due(now)
        if due is None:
            return False
        version_id, refs, stamp = due
        try:
            found = self._find_ending(version_id, refs)
        except Exception as exc:
            logger.warning("An ending could not be looked for: {}", type(exc).__name__)
            self._pictures_later[version_id] = now + RETRY_S
            return False
        if found is not None:
            self.record.record(
                found.name,
                version_id,
                found.kind,
                endingpictures.LOGIC,
                found.would,
                found.actual,
                claim=found.claim,
                acted=False,
            )
            if found.name == ENDING_PICTURES and self.record.acting(ENDING_PICTURES):
                self._second_look(version_id)
        for name in (ENDING_PICTURES, ENDING_FILL):
            keep = {(version_id, "credits")} if found is not None and found.name == name else set()
            self.record.drop_unacted(name, {version_id}, keep)
        done = self.state.get("ending_pictures") or {}
        done[version_id] = stamp
        self.state.put("ending_pictures", done)
        return True

    def _confirmed(self, kind: str, make: Callable) -> dict[tuple[str, int], list]:
        """The owner's answers of ``kind`` as ``make(version_id, start, end, duration, episode)``, by show and season,
        for the seasons that hold two or more. Both picture-reading abilities ask every pass, so each saved case is
        parsed once and kept until it changes (3,900 cases take about 0.2 s to parse)."""
        found: dict[tuple[str, int], list] = {}
        for version_id, show, truth, _, data in self.service.store.truth_cases():
            span = truth.get(kind)
            if not span:
                continue
            mark = hash(data)
            kept = self._cases.get(version_id)
            if kept is None or kept[0] != mark:
                case = json.loads(data)
                episode = None
                if not case.get("movie"):
                    episode = (case["season"], int(case["duration_ms"]), case["episode"] or 0)
                kept = self._cases[version_id] = (mark, episode)
            if kept[1] is None:
                continue
            season, duration_ms, number = kept[1]
            found.setdefault((show, season), []).append(
                make(version_id, int(span[0]), int(span[1]), duration_ms, number)
            )
        return {key: rows for key, rows in found.items() if len(rows) >= 2}

    def _pictures_due(self, now: float) -> tuple[str, list[tuple], str] | None:
        """``(episode, its season's nearest confirmed endings as (version_id, start, end, duration), stamp)``."""
        store = self.service.store
        confirmed = self._confirmed("credits", endingpictures.Confirmed)
        if not confirmed:
            return None
        done = self.state.get("ending_pictures") or {}
        answered = {row[0] for rows in confirmed.values() for row in rows}
        analysed = store.analysed_ids()
        listed = sorted(store.catalogue(), key=lambda row: row["version_id"] not in answered)
        for row in listed:
            meta, version_id = row["metadata"], row["version_id"]
            rows = confirmed.get((patterns.show_of(row["server_id"], meta), meta.get("season")))
            if not rows or self._pictures_later.get(version_id, 0) > now:
                continue
            refs = [r[:4] for r in endingpictures.references(rows, meta.get("episode") or 0, SONG_REFS)]
            if len(refs) < 2:
                continue
            said = [endingpictures.LOGIC, refs, version_id in analysed]
            stamp = hashlib.sha1(json.dumps(said).encode()).hexdigest()[:12]
            if done.get(version_id) != stamp:
                return version_id, refs, stamp
        return None

    def _find_ending(self, version_id: str, refs: Sequence[tuple]) -> Finding | None:
        version = self.service.store.get_media(version_id)
        if version is None:
            return None
        cfg = replace(localvision.config(), enabled=False)  # pictures only: the model is never asked
        duration = version.duration_ms
        eyes = self._make_eyes(version.canonical_path, cfg)
        keys = eyes.sparse(max(duration // 2, duration - endingpictures.SCAN_MS), duration)
        songs = (s for ref in refs if (s := self._song(ref, cfg)) is not None)
        span = endingpictures.propose(songs, keys, eyes.pictures, duration)
        if span is None:
            return None
        standing = self._standing(version_id, span)
        if standing is None:
            return None
        name, actual = standing
        return Finding(name, "credits", {"span": [span.start_ms, span.end_ms]}, actual, True)

    def _song(self, ref: tuple, cfg: localvision.Config) -> endingpictures.Song | None:
        """The song of one confirmed ending ``(version_id, start, end, duration)``, read once while it is kept."""
        key = ref[:3]
        if key in self._songs:
            self._songs.move_to_end(key)
            return self._songs[key]
        media = self.service.store.get_media(ref[0])
        if media is None:
            return None
        eyes = self._make_eyes(media.canonical_path, cfg)
        song = endingpictures.read_song(eyes.pictures, ref[1], ref[2], ref[3])
        self._songs[key] = song
        while len(self._songs) > SONGS_KEPT:
            self._songs.popitem(last=False)
        return song

    def watch_openings(self, now: float) -> bool:
        """One more episode for the two opening abilities (``openingmatch``), the way ``watch_pictures`` does it for
        endings: of a season with two or more owner-confirmed openings, the owner-answered episodes first. An episode is
        looked at again when the confirmed episodes nearest to it or the rules change. Returns whether one was looked
        at."""
        due = self._openings_due(now)
        return due is not None and self._look_opening(due, now) is not None

    def _look_opening(self, due: tuple, now: float) -> bool | None:
        """Look for one episode's opening and write down what was found; where the ability that found it is on, do the
        episode's cross-check again so its picks carry it, and return True. ``None``: it could not be looked for (tried
        again later)."""
        version_id, refs, confirmed, stamp = due
        try:
            found = self._find_opening(version_id, refs, confirmed)
        except Exception as exc:
            logger.warning("An opening could not be looked for: {}", type(exc).__name__)
            self._openings_later[version_id] = now + RETRY_S
            return None
        if found is not None:
            self.record.record(
                found.name,
                version_id,
                found.kind,
                openingmatch.LOGIC,
                found.would,
                found.actual,
                claim=found.claim,
                acted=False,
            )
        for name in OPENINGS:
            keep = {(version_id, "intro")} if found is not None and found.name == name else set()
            self.record.drop_unacted(name, {version_id}, keep)
        done = self.state.get("opening_match") or {}
        done[version_id] = stamp
        self.state.put("opening_match", done)
        if found is None or not self.record.acting(found.name):
            return False
        self._second_look(version_id)
        return True

    def before_send(self, version_id: str, now: float) -> bool:
        """Whether an automatic sender has to wait for this episode's next picks. Reprise sends an episode by itself
        only once, so while an opening ability is on its opening is looked for before anything of it is sent; and an
        opening that was to take the place of a Plex marker is taken back when that marker has changed since."""
        if not any(self.record.acting(name) for name in OPENINGS):
            return False
        due = self._openings_due(now, version_id)
        if due is not None:
            if self._hold() or self._paused():
                return True
            return bool(self._look_opening(due, now))
        if not self._plex_moved(version_id):
            return False
        self._second_look(version_id)
        return True

    def _plex_moved(self, version_id: str) -> bool:
        """Whether the episode's result still offers an opening in place of a Plex marker that has changed since."""
        rows = [
            row
            for row in self.record.rows_of(version_id, (OPENING_MATCH,))
            if (row["actual"] or {}).get("how") == "plex"
        ]
        result = self.service.store.get_result(version_id) if rows else None
        offered = result is not None and any(
            r.kind == "intro"
            and r.review_status == "proposed"
            and r.suggested_by == (consensus.SOURCE_NAME,)
            and [r.start_ms, r.end_ms] == rows[0]["would"]["span"]
            for r in result.ranges
        )
        if not offered:
            return False
        meta = self.service._bindings(version_id)[0][2]
        there = [[c["start_ms"], c["end_ms"]] for c in meta.get("candidates") or () if c.get("kind") == "intro"]
        return there != [rows[0]["actual"]["span"]]

    def _openings_due(
        self, now: float, only: str | None = None
    ) -> tuple[str, list[openingmatch.Confirmed], list[openingmatch.Confirmed], str] | None:
        """``(episode, the confirmed openings nearest to it, all of its season's, stamp)``, of the whole library or of
        the episode ``only``."""
        store = self.service.store
        confirmed = self._confirmed("intro", openingmatch.Confirmed)
        if not confirmed:
            return None
        done = self.state.get("opening_match") or {}
        answered = {row.version_id for rows in confirmed.values() for row in rows}
        if only is None:
            listed = sorted(store.catalogue(), key=lambda row: row["version_id"] not in answered)
        else:
            listed = [
                {"version_id": only, "server_id": server_id, "metadata": meta}
                for _, server_id, meta in self.service._bindings(only)[:1]
            ]
        for row in listed:
            meta, version_id = row["metadata"], row["version_id"]
            rows = confirmed.get((patterns.show_of(row["server_id"], meta), meta.get("season")))
            if not rows or self._openings_later.get(version_id, 0) > now:
                continue
            refs = openingmatch.references(rows, meta.get("episode") or 0, OPENING_REFS)
            if len(refs) < 2:
                continue
            said = [openingmatch.LOGIC, [r[:4] for r in refs]]
            stamp = hashlib.sha1(json.dumps(said).encode()).hexdigest()[:12]
            if done.get(version_id) != stamp:
                return version_id, refs, rows, stamp
        return None

    def _find_opening(
        self,
        version_id: str,
        refs: Sequence[openingmatch.Confirmed],
        confirmed: Sequence[openingmatch.Confirmed],
    ) -> Finding | None:
        store = self.service.store
        version = store.get_media(version_id)
        bindings = self.service._bindings(version_id) if version else []
        if not bindings:
            return None
        with store.marker_store._reading() as conn:
            marks = truthcases.plex_before_any_write(conn, version_id, bindings[0][2])
        plex = next(([m["start_ms"], m["end_ms"]] for m in marks if m["kind"] == "intro"), None)
        others = [r for r in confirmed if r.version_id != version_id]
        look = openingmatch.window(plex, others, version.duration_ms)
        if look is None:
            return None
        cfg = replace(localvision.config(), enabled=False)  # sound and pictures only: the model is never asked
        eyes = self._make_eyes(version.canonical_path, cfg)
        openings = (o for ref in refs if (o := self._opening(ref, cfg)) is not None)
        span = openingmatch.find(openings, eyes.samples, eyes.pictures, look, version.duration_ms)
        if span is None:
            return None
        standing = self._opening_standing(version_id, span, plex)
        if standing is None:
            return None
        name, actual = standing
        return Finding(name, "intro", {"span": [span.start_ms, span.end_ms]}, actual, True)

    def _opening(self, ref: openingmatch.Confirmed, cfg: localvision.Config) -> openingmatch.Opening | None:
        """One confirmed opening's sound and pictures, read once while it is kept."""
        key = ref[:3]
        if key in self._openings:
            self._openings.move_to_end(key)
            return self._openings[key]
        media = self.service.store.get_media(ref.version_id)
        if media is None:
            return None
        eyes = self._make_eyes(media.canonical_path, cfg)
        opening = openingmatch.read_opening(eyes.samples, eyes.pictures, ref)
        self._openings[key] = opening
        while len(self._openings) > OPENINGS_KEPT:
            self._openings.popitem(last=False)
        return opening

    def _opening_standing(
        self, version_id: str, span: Sequence[int], plex: list[int] | None
    ) -> tuple[str, dict | None] | None:
        """Which opening ability a span found at ``span`` belongs to, and what Reprise says without it: the cross-check's
        answer or else Plex's marker (``OPENING_MATCH``), nothing at all (``OPENING_FILL``, only where ``replay.standing``
        would take it), None when something else speaks against it."""
        from .learning import build_case

        case = build_case(self.service, version_id, need_truth=False)
        if case is None:
            return None
        learner = getattr(self.service, "learner", None)
        lessons = learner.lessons(case.show) if learner else ()
        standing = replay.standing(case, "intro", span, lessons)
        if standing == "fills":
            return OPENING_FILL, None
        answer = replay.decide_case(case, lessons).get("intro") if standing == "corrects" else None
        if answer is not None:
            return OPENING_MATCH, {"span": answer.span(), "how": answer.how}
        return (OPENING_MATCH, {"span": plex, "how": "plex"}) if plex else None

    def watch_previews(self, now: float) -> bool:
        """The preview ability's record for the episodes the owner has answered, whose answers are its test: each one
        the show's *other* episodes teach to run to the end of the file (``previewtail.taught``) is looked at, one a
        pass. Which those are is worked out again only when the owner's answers or the rules changed, and one is looked
        at again only when what would be claimed did. Returns whether one was looked at."""
        stamp = [previewtail.LOGIC, consensus.LOGIC, self.service.store.truth_stamp()]
        watch = self.state.get("preview_watch") or {}
        if watch.get("stamp") != stamp:
            watch = {"stamp": stamp, "claims": self._preview_claims(), "seen": watch.get("seen", {})}
            self.state.put("preview_watch", watch)
        due = next(
            (
                (version_id, claim)
                for version_id, claim in watch["claims"].items()
                if watch["seen"].get(version_id) != claim and self._previews_later.get(version_id, 0) <= now
            ),
            None,
        )
        if due is None:
            return False
        version_id, claim = due
        cfg = localvision.config()
        if not (cfg.enabled and localvision.model_ready(cfg)):
            return False
        _logic, start_ms, end_ms, how, marks = claim
        version = self.service.store.get_media(version_id)
        try:
            found = [] if version is None else self._preview_finding(version, marks, start_ms, end_ms, how, cfg)
        except Exception as exc:
            logger.warning("A preview could not be looked at: {}", type(exc).__name__)
            found = None
        if found is None:
            self._previews_later[version_id] = now + RETRY_S
            return True
        for f in found:
            self.record.record(f.name, version_id, f.kind, previewtail.LOGIC, f.would, f.actual, claim=f.claim)
        self.record.drop_unacted(PREVIEW_TAIL, {version_id}, {(version_id, f.kind) for f in found})
        watch["seen"][version_id] = claim
        self.state.put("preview_watch", watch)
        if found and self.record.acting(PREVIEW_TAIL):
            self._second_look(version_id)
        return True

    def _preview_claims(self) -> dict[str, list]:
        """``{version_id: [rules, start, end, how, chapter marks]}``: the owner-answered episodes the preview ability
        would claim without their own answer; what it wrote down for any other answered episode is forgotten."""
        rows = self.service.store.truth_cases()
        cases = [replay.case_from_json(json.loads(data)) for _, _, _, _, data in rows]
        owner = {case.id: row[0] for case, row in zip(cases, rows, strict=True)}
        samples = {case.id: replay.samples_of(case) for case in cases}
        answers = replay.replay(cases, learn=True, brake=False).answers
        claims = {}
        for case in cases:
            answer = answers.get(case.id, {}).get("credits")
            if answer is None:
                continue
            lessons = patterns.learn(
                s for other in cases if other.show == case.show and other.id != case.id for s in samples[other.id]
            )
            if previewtail.taught(case, answer, lessons):
                claim = [previewtail.LOGIC, answer.start_ms, answer.end_ms, answer.how, case.chapters]
                claims[owner[case.id]] = claim
        self.record.drop_unacted(PREVIEW_TAIL, set(owner.values()), {(v, "credits") for v in claims})
        return claims

    def _preview_finding(
        self, version, marks: Sequence, start_ms: int, end_ms: int, how: str, cfg: localvision.Config
    ) -> list[Finding] | None:
        """``[the finding]`` when what follows the answer is the preview (``previewtail.look``), ``[]`` when it is not,
        None when that could not be seen."""
        eyes = self._make_eyes(version.canonical_path, cfg)  # its own, so the other checks cannot use up its frames
        seen = previewtail.look(marks, start_ms, end_ms, version.duration_ms, eyes)
        if seen is None:
            return None
        if not seen:
            return []
        would = {"span": [start_ms, version.duration_ms]}
        return [Finding(PREVIEW_TAIL, "credits", would, {"span": [start_ms, end_ms], "how": how}, True)]

    def _standing(self, version_id: str, span: Sequence[int]) -> tuple[str, dict | None] | None:
        """Which of the two ending-pictures abilities an ending found at ``span`` belongs to, and what Reprise says
        without it: ``(ENDING_PICTURES, its answer)`` where the cross-check has a skip to correct, ``(ENDING_FILL, None)``
        where it has none and may take this one, None otherwise (``replay.standing``: Plex has a marker of its own, or
        another source speaks against it)."""
        from .learning import build_case

        case = build_case(self.service, version_id, need_truth=False)
        if case is None:
            return None
        learner = getattr(self.service, "learner", None)
        lessons = learner.lessons(case.show) if learner else ()
        standing = replay.standing(case, "credits", span, lessons)
        if standing == "fills":
            return ENDING_FILL, None
        if standing is None:
            return None
        answer = replay.decide_case(case, lessons).get("credits")
        return ENDING_PICTURES, {"span": answer.span(), "how": answer.how} if answer is not None else None

    def fill_next(self) -> None:
        """One more episode each for the abilities in ``ACT_LATER`` that are on: the second look that puts what was
        written down in front of the senders, or, for an episode with no usable analysis, that analysis (nothing is sent
        by itself without one; the cross-check at its end takes the skip in). Those written down while the ability only
        watched come too. Each is asked for once."""
        for name, kind, key in ACT_LATER:
            if self.record.acting(name):
                self._act_on_next(name, kind, key)

    def _act_on_next(self, name: str, kind: str, key: str) -> None:
        asked = self.state.get(key) or {}
        for version_id, would in self.record.waiting_to_act(name):
            span = would["span"]
            if asked.get(version_id) == span:
                continue
            asked[version_id] = span
            self.state.put(key, asked)
            if kind in self._spoken(version_id):
                continue
            result = self.service.store.get_result(version_id)
            if result is not None and result.analysis_status == "complete" and result.freshness == "current":
                self._second_look(version_id)
                return
            try:
                self.service.queue_episode_analysis(version_id)
            except Exception as exc:
                logger.warning("An episode could not be queued for its analysis: {}", type(exc).__name__)
            return

    def watch_stories(self, now: float) -> bool:
        """One more of Plex's credits skips on an episode, looked at for the episode's own scenes with names over them
        (``storyunder.names_over_story``), analysed or not, season finales first. What is found is written down, and
        shown to the owner only once the ability is on (``raise_stories``). Returns whether one was looked at."""
        cfg = localvision.config()
        if not (cfg.enabled and localvision.model_ready(cfg)):
            return False
        due = self._story_due(now)
        if due is None:
            return False
        self._story_looked = now
        version_id, marker, finale, others, key = due
        version = self.service.store.get_media(version_id)
        try:
            found = version and storyunder.names_over_story(
                marker, self._make_eyes(version.canonical_path, cfg), lambda: self._endings(others, cfg)
            )
        except Exception as exc:
            logger.warning("A credits skip could not be looked at for story: {}", type(exc).__name__)
            found = None
        if found is None:
            self._pictures_later[key] = now + RETRY_S
            return False
        if found.story:
            would = {"span": list(marker), "seen": found.seen, "finale": finale}
            self.record.record(STORY_INSIDE, version_id, "credits", storyunder.NAMED_BASIS, would, None, claim=True)
        elif dict(self.record.waiting_to_act(STORY_INSIDE)).get(version_id, {}).get("span") == list(marker):
            self.record.drop_unacted(STORY_INSIDE, {version_id}, set())  # this same skip no longer reads as story
        done = self.state.get("story_inside") or {}
        done[key] = True
        self.state.put("story_inside", done)
        return True

    def _story_due(self, now: float) -> tuple[str, tuple[int, int], bool, list[str], str] | None:
        """``(episode, Plex's credits skip, whether it is its season's last, the nearest other episodes of the season,
        the key it is remembered by)``."""
        done = self.state.get("story_inside") or {}
        seasons: dict[tuple, dict[str, tuple[int, list]]] = {}
        for row in self.service.store.catalogue():
            meta = row["metadata"]
            if meta.get("kind") != "movie" and isinstance(meta.get("episode"), int):
                season = (patterns.show_of(row["server_id"], meta), meta.get("season"))
                seasons.setdefault(season, {})[row["version_id"]] = (meta["episode"], meta.get("candidates", []))
        # the last episode of each season first: the finale is where names roll over the closing scenes
        listed = []
        for episodes in seasons.values():
            skipped = [number for number, c in episodes.values() if any(f.get("kind") == "credits" for f in c)]
            last = max(skipped, default=None)
            listed += [(number != last, episodes, v, number, c) for v, (number, c) in episodes.items()]
        for earlier, episodes, version_id, number, candidates in sorted(listed, key=lambda item: (item[0], item[2])):
            for found in candidates:
                if found.get("kind") != "credits":
                    continue
                marker = (int(found["start_ms"]), int(found["end_ms"]))
                key = f"{version_id}:{marker[0]}:{marker[1]}"
                if key in done or self._pictures_later.get(key, 0) > now or len(episodes) < 2:
                    continue
                others = sorted(
                    (o for o in episodes if o != version_id), key=lambda o: (abs(episodes[o][0] - number), o)
                )
                return version_id, marker, not earlier, others[: storyunder.REPEAT_OTHERS], key
        return None

    def _endings(self, version_ids: Sequence[str], cfg: localvision.Config) -> list[vm.Frames]:
        """The pictures at the end of each of these episodes, read once while they are kept."""
        out = []
        for version_id in version_ids:
            if version_id not in self._tails:
                media = self.service.store.get_media(version_id)
                if media is None:
                    continue
                eyes = self._make_eyes(media.canonical_path, cfg)
                start = max(0, media.duration_ms - storyunder.TAIL_MS)
                tail = storyunder.dense(eyes, start, media.duration_ms)
                if not len(tail):  # a file that cannot be read is not one the pictures were not found in
                    raise OSError("no pictures could be read")
                self._tails[version_id] = tail
                while len(self._tails) > TAILS_KEPT:
                    self._tails.popitem(last=False)
            self._tails.move_to_end(version_id)
            out.append(self._tails[version_id])
        return out

    def raise_stories(self, now: float) -> None:
        """While that ability is on: put its clearest findings in front of the owner as the story check's own card, never
        more than ``STORY_CARDS_OPEN`` waiting at once in the whole library. Clearest is the most story frames, then a
        season's last episode, then the shows watched most. The card needs Plex's skip in the episode's current analysis,
        so an episode without it is analysed first and holds its place meanwhile. Never sends or changes anything."""
        if not self.record.acting(STORY_INSIDE):
            return
        findings = dict(self.record.waiting_to_act(STORY_INSIDE))
        if not findings:
            return
        store = self.service.store
        rows = {row["version_id"]: row for row in store.catalogue()}
        flags = store.story_under_open(rows)
        # the ability's cards that still wait: not answered, and Plex still serves the skip they ask about
        mine = {
            v: (rows[v]["metadata"], f["start_ms"], f["end_ms"], f["duration_ms"])
            for v, found in flags.items()
            for f in found
            if f["basis"] == storyunder.NAMED_BASIS and not self._story_answered(v)
        }
        gone = approvals.story_skips_gone(self.service, mine)
        keys = store.episode_keys([*mine, *findings])
        taken = {keys.get(v, v) for v in mine if v not in gone}
        autopilot = getattr(self.service, "autopilot", None)
        plays = autopilot.state.plays() if autopilot is not None else {}

        def clearest(version_id: str) -> tuple:
            would, watched = findings[version_id], approvals.show_watched(plays, rows[version_id])
            return -would["seen"], not would["finale"], -watched[0], -watched[1], version_id

        asked = self.state.get("story_inside_asked") or {}
        for version_id in sorted((v for v in findings if v in rows), key=clearest):
            if len(taken) >= STORY_CARDS_OPEN:
                break
            span = findings[version_id]["span"]
            episode = keys.get(version_id, version_id)
            if episode in taken or self._story_answered(version_id):
                continue
            if version_id in flags:  # the story check already asks about this episode
                self.record.mark_acted(STORY_INSIDE, version_id, "credits")
                continue
            version = store.get_media(version_id)
            skip = (rows[version_id]["metadata"], *span, version.duration_ms)
            if approvals.story_skips_gone(self.service, {version_id: skip}):
                continue
            result = store.get_result(version_id)
            if (
                result is not None
                and result.analysis_status == "complete"
                and result.freshness == "current"
                and any(
                    r.origin == ORIGIN_PLEX and r.kind == "credits" and [r.start_ms, r.end_ms] == span
                    for r in result.ranges
                )
            ):
                store.save_story_under(
                    version_id,
                    *span,
                    version.duration_ms,
                    story=True,
                    basis=storyunder.NAMED_BASIS,
                    from_ms=None,
                    seen=findings[version_id]["seen"],
                    now=now,
                )
                self.record.mark_acted(STORY_INSIDE, version_id, "credits")
            else:
                asked_span, at = asked.get(version_id, (None, 0))
                if asked_span != span:
                    asked[version_id] = (span, now)
                    self.state.put("story_inside_asked", asked)
                    try:
                        self.service.queue_episode_analysis(version_id)
                    except Exception as exc:
                        logger.warning("An episode could not be queued for its analysis: {}", type(exc).__name__)
                elif now - at >= RETRY_S:
                    continue  # its analysis never brought Plex's skip: the place goes to the next one
            taken.add(episode)

    def _story_answered(self, version_id: str) -> bool:
        """Whether the owner has spoken about this episode's credits: set or removed a skip, or kept Plex's after a
        story question, on any file of the episode."""
        store = self.service.store
        files = [version_id, *store.other_copies(version_id)]
        with store.marker_store._reading() as conn:
            if any("credits" in truthcases.truth_of(conn, v) for v in files):
                return True
        return any("credits" in kinds for kinds in store.no_skip(files).values()) or bool(store.story_under_kept(files))

    def _pattern_notices(self, cases: Sequence[replay.Case]) -> None:
        """One notice when a show's pattern the ability was using stops holding (the confirmed episodes stopped agreeing).
        While the ability only watches, nothing is said."""
        before = self.state.get("show_patterns_seen") or {}
        confirmed: dict[str, list] = {}
        titles = {}
        for case in cases:
            titles[case.show] = case.title
            if (known := showpattern.confirmed(case)) is not None:
                confirmed.setdefault(case.show, []).append(known)
        learner = getattr(self.service, "learner", None)
        now_seen = {}
        for show, episodes in confirmed.items():
            gone = learner.voided(show) if learner else frozenset()
            for season in sorted({e.season for e in episodes}):
                for kind, pattern in showpattern.patterns_for(episodes, season).items():
                    if kind not in gone:
                        now_seen[f"{show}|{kind}|{pattern.scope}|{pattern.season}"] = [titles[show], kind]
        if self.record.acting(SHOW_PATTERN):
            for key, (title, kind) in before.items():
                if key not in now_seen and not any(k.startswith(key.rsplit("|", 2)[0] + "|") for k in now_seen):
                    self._warn_pattern(title, kind, "your confirmed episodes of it no longer agree on where it is")
        self.state.put("show_patterns_seen", now_seen)

    def _void_failed_patterns(self, now: float) -> None:
        """A skip the show pattern helped send that the owner corrected or undid takes the pattern back for that show
        and kind (``shadow.Shadow.void_pattern``). The ability itself goes back to watching in the same pass (its one
        alert), so nothing more is said here."""
        for row in self.record.failed_pattern_rows(SHOW_PATTERN):
            bindings = self.service._bindings(row["version_id"])
            if bindings:
                show = patterns.show_of(bindings[0][1], bindings[0][2])
                self.record.void_pattern(show, row["kind"], row["why"], now)

    def _next(self, now: float) -> str | None:
        """The next episode to look at: those with an answer from the owner first, then the rest in the order they
        were analysed."""
        done = self.record.done(LOGIC, now)
        store = self.service.store
        with store.marker_store._reading() as conn:
            owned = truthcases.versions_with_truth(conn)
        ordered = [v for v in owned if v not in done]
        if ordered:
            return ordered[0]
        return next((v for v in store.analysed_ids() if v not in done), None)

    def look(self, version_id: str, now: float) -> bool:
        """Work out what each ability would do for one episode and write it down; the ones that are on then also act
        (the episode's cross-check is done again). Returns whether it was looked at."""
        from .learning import build_case

        service, store = self.service, self.service.store
        version = store.get_media(version_id)
        began = time.monotonic()
        try:
            case = build_case(service, version_id, need_truth=False)
            if case is None or version is None:
                self.record.mark_examined(version_id, LOGIC, now)
                return False
            cfg = localvision.config()
            loaded = cfg.enabled and localvision.model_ready(cfg)
            eyes = self._make_eyes(version.canonical_path, cfg if loaded else replace(cfg, enabled=False))
            learner = getattr(service, "learner", None)
            lessons = learner.lessons(case.show) if learner else ()
            answers = replay.decide_case(case, lessons)
            owned = store.owned_answers(case.show, case.season, version_id)
            # an episode the owner has answered is the replay's (``watch_chapters``), which keeps its own record of it
            peers = [] if case.truth else peers_of(store.peer_cases(case.show, case.season, version_id))
            found = findings(case, answers, eyes, store.own_sends(version_id, publishing.AUTO_ACTOR), owned, peers)
            if learner and (shown := learner.show_patterns(case.show, case.season)):
                found += pattern_findings(answers, replay.decide_case(case, lessons, shown))
                ending = None if case.truth else ending_finding(case, answers, shown, eyes)
                if ending is not None:
                    found.append(ending)
            tail: list[Finding] | None = []  # an episode the owner has answered is ``watch_previews``'s
            credits = answers.get("credits")
            if not case.truth and credits and previewtail.taught(case, credits, lessons):
                tail = (
                    self._preview_finding(version, case.chapters, credits.start_ms, credits.end_ms, credits.how, cfg)
                    if loaded
                    else None
                )
        except Exception as exc:
            logger.warning("An episode could not be looked at: {}", type(exc).__name__)
            self.record.mark_examined(version_id, LOGIC, now, now + RETRY_S)
            return False
        asked = eyes.frames
        if tail is not None and not case.truth:
            self.record.drop_unacted(PREVIEW_TAIL, {version_id}, {(version_id, f.kind) for f in tail})
            found += tail
        for f in found:
            self.record.record(f.name, version_id, f.kind, LOGIC, f.would, f.actual, claim=f.claim)
        for f in (x for x in found if x.name == AUDIT and x.would.get("differs") and self.record.acting(AUDIT)):
            self._suggest(version_id, case, f, now)
        self.record.mark_examined(version_id, LOGIC, now, None if loaded and tail is not None else now + RETRY_S)
        self.last = {"version_id": version_id, "frames": asked, "seconds": round(time.monotonic() - began, 1)}
        if any(self.record.acting(f.name) and f.name != AUDIT for f in found):
            self._second_look(version_id)
        return True

    def _suggest(self, version_id: str, case: replay.Case, f: Finding, now: float) -> None:
        approved = case.truth[f.kind]
        new = f.would["span"]
        gaps = [abs(new[0] - approved[0]), abs(new[1] - approved[1])]
        edge = "start" if gaps[0] >= gaps[1] else "end"
        reason = (
            f"The picture and the sound put the {edge} of this {f.kind} about {max(gaps) / 1000:.0f} s "
            "from where you approved it."
        )
        self.service.store.add_correction(
            version_id, f.kind, new[0], new[1], tuple(approved), "Picture and sound check", reason, now
        )

    def _second_look(self, version_id: str) -> None:
        """Do the episode's cross-check again so the picks carry what the abilities that are on found. Nothing is sent
        from here."""
        redo = getattr(self.service, "recheck_episode", None)
        if redo is not None:
            try:
                redo(version_id)
            except Exception as exc:
                logger.warning("The second look after a check failed: {}", type(exc).__name__)

    def text_start(self, path: str, start_ms: int, duration_ms: int) -> bool:
        """The credit text detector found a start at ``start_ms`` of the file at ``path``: ask the model whether the
        frames after it show credit text, write the decision down and say whether to drop the start (only when the
        ability is on, the model is loaded, and no frame showed credit text)."""
        cfg = localvision.config()
        if not (cfg.enabled and localvision.model_ready(cfg)):
            return False
        store = self.service.store
        found = store.version_id_at(path)
        if found is None:
            return False
        look = creditveto.check(self._make_eyes(path, cfg), start_ms, duration_ms)
        if look is None:
            return False
        self.record.record(
            TEXT_VETO,
            found,
            "credits",
            creditveto.__name__,
            {"veto": look.veto, "start_ms": start_ms, "seen": look.seen, "frames": look.frames},
            {"span": [start_ms, duration_ms], "how": "text"},
            claim=True,
        )
        return look.veto and self.record.acting(TEXT_VETO)

    def figures(self) -> dict:
        return json.loads(json.dumps(self.last))
