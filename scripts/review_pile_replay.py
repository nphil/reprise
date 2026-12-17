"""Replay a saved "To approve" list through the Review-stays-short rules and say how many cards are left.

``python scripts/review_pile_replay.py review-triage.json`` reads the list saved by the triage (one entry per card, each
with the sources that backed it, Plex's marker, the chapters and the owner's season pattern) and prints, per rule, how
many cards it took out, and what is left. The triage has no per-source spans, so every source is taken to agree with the
card's own stretch (the cross-check only raises a card when they do), and the season's usual length comes from the
triage's own ``pattern``; ``refine`` (R3) is therefore as good as that approximation.
"""

from __future__ import annotations

import json
import sys
from collections import Counter

from media_preview_generator.reprise import chapters, reviewrules

CREDIT = {"chapters", "online", "cross"}
RULE_OF = {  # which of the rules gets the credit for a card that is held
    "short": "R2 short",
    "weak": "R2 same stretch, AI or one source",
    "refine": "R3 same-segment refinement",
    "same": "R7 same stretch as Plex's, nothing new",
    "partial": "R6 partial piece",
    "single": "R7 one source, not on Plex's stretch",
    "waits": "R7 sure, Reprise's own to send",
    "none": "R7 not sure, Plex has none",
    "offset": "F6 release timing at another offset, Plex's already the season's length",
}


def proposal_of(item: dict) -> reviewrules.Proposal:
    """The saved card as a ``reviewrules.Proposal``."""
    start, end, duration = item["start"], item["end"], item["dur"]
    srcs = [s for s in item.get("srcs", ()) if s in CREDIT]
    marker = item.get("plex")
    reason = item.get("reason", "")
    own = "earlier Reprise send" in reason
    attempts = " ".join(str(a) for a in item.get("attempts", ()))
    pattern = item.get("pattern") or {}
    return reviewrules.Proposal(
        item["kind"],
        start,
        end,
        duration,
        sure=item["bucket"] == "sure",
        ai_only=bool(item.get("ai")) and not srcs,
        compared="cross" in srcs,
        compared_only=srcs == ["cross"],
        sources=tuple((start, end) for _ in srcs),
        story=bool(item.get("story")),
        blocked="kept, locked" in attempts or bool(item.get("show_hold")),
        marker=None if not marker else (marker["start_ms"], min(marker["end_ms"], duration)),
        own_marker=own,
        season_ms=(pattern["len"],) * pattern["n"] if pattern.get("n", 0) >= reviewrules.SEASON_MIN_EPISODES else (),
    )


def replay(items: list[dict]) -> dict:
    """``{"before", "after", "removed": {rule: n}, "left": {rule: n}, "snapped": n, "gaps": n}`` for the saved cards."""
    removed: Counter = Counter()
    left: Counter = Counter()
    seen: set = set()
    snapped = gaps = 0
    for item in items:
        key = (tuple(item.get("rk", ())) or item["vid"], item["kind"])
        if key in seen:
            removed["R1 second copy of the same episode"] += 1
            continue
        seen.add(key)
        marks = [(n, int(a * 1000), int(b * 1000)) for n, a, b in item.get("chapters_near", ())]
        flags = [(n, a, b) for n, a, b in item.get("chapter_flags", ())]
        if marks:
            start, end, notes = reviewrules.snap_to_chapters(item["start"], item["end"], marks, duration_ms=item["dur"])
            snapped += bool(notes) and (start, end) != (item["start"], item["end"])
        if item.get("story") and item["kind"] == "credits" and chapters.credits_gap(flags, item["dur"]):
            gaps += 1
        answer = reviewrules.screen(proposal_of(item))
        if answer.raised:
            left[answer.rule] += 1
        else:
            removed[RULE_OF[answer.rule]] += 1
    return {
        "before": len(items),
        "after": sum(left.values()),
        "removed": dict(removed),
        "left": dict(left),
        "snapped": snapped,
        "story_cards_with_a_credits_gap": gaps,
    }


if __name__ == "__main__":
    with open(sys.argv[1]) as f:
        print(json.dumps(replay(json.load(f)["items"]), indent=2))
