"""How many skips wait for the owner in Review, remembered over time.

Reprise sends what it is sure of by itself, so the Review page should hold only what is genuinely uncertain, and that
pile should not keep growing. Every few hours the size of the queue (``items``: skips that need a decision, an episode
with several copies counted once) is written down. The Review page shows it against about a week ago, the accuracy
figures carry the history, and a pile that grew clearly in a week raises one problem so it is noticed instead of piling
up unseen.
"""

from __future__ import annotations

import time

from loguru import logger

STATE_KEY = "review_queue"
EVERY_S = 6 * 3600  # how often the size is written down
FRESH_S = 15 * 60  # the list recorded may be this old
KEEP_S = 120 * 86400
DAY_S = 86400
GROWING_KEY = "review_queue_growing"
GROWTH_RATIO = 1.25  # grown by a quarter in a week...
GROWTH_MIN = 20  # ...and by at least this many skips
SERIES_POINTS = 60  # how many points the accuracy figures carry


def history(state):
    """``[[at, items, sure, needs, ready]]``, oldest first."""
    found = state.get(STATE_KEY, [])
    return found if isinstance(found, list) else []


def baseline(series, now):
    """The entry nearest to a week old, at least a day old: what the queue is compared with. None when there is none."""
    old = [entry for entry in series if now - entry[0] >= DAY_S]
    if not old:
        return None
    return min(old, key=lambda entry: abs(now - entry[0] - 7 * DAY_S))


def trend(series, items, now):
    """``{"items": now, "was": earlier or None, "days": how long ago or None}`` for the Review page."""
    before = baseline(series, now)
    return {
        "items": items,
        "was": None if before is None else before[1],
        "days": None if before is None else max(1, round((now - before[0]) / DAY_S)),
    }


def summary(state, now=None):
    """What the accuracy figures carry: the latest size, how it compares with a week ago, and the recent points."""
    now = time.time() if now is None else now
    series = history(state)
    if not series:
        return {"items": None, "was": None, "days": None, "points": []}
    latest = series[-1]
    return {**trend(series, latest[1], now), "points": [[e[0], e[1]] for e in series[-SERIES_POINTS:]]}


class QueueWatch:
    """The autopilot step that writes the queue size down and raises the problem when the pile grows."""

    def __init__(self, service, concerns, state, *, clock=time.time, hold=lambda: None):
        self.service, self.concerns, self.state, self._clock, self._hold = service, concerns, state, clock, hold

    def run(self, now=None):
        """Record the size when it is due. Returns the size recorded, or None when nothing was due."""
        now = self._clock() if now is None else now
        series = history(self.state)
        if (series and now - series[-1][0] < EVERY_S) or self._hold():
            return None
        from .approvals import queue_view

        view = queue_view(self.service, wait_s=0)
        totals = view["totals"]
        if time.time() - view["as_of"] > FRESH_S or "items" not in totals:
            return None  # the saved list is old (a new one is being worked out): the next pass records it
        series = [e for e in series if now - e[0] <= KEEP_S]
        series.append([now, totals["items"], totals["sure"], totals["needs"], totals["ready"]])
        self.state.put(STATE_KEY, series)
        self._check(series, now)
        return totals["items"]

    def _check(self, series, now):
        items = series[-1][1]
        before = baseline(series[:-1], now)
        if before is not None and items >= before[1] * GROWTH_RATIO and items - before[1] >= GROWTH_MIN:
            logger.info("The Review queue grew from {} to {} skips in about a week", before[1], items)
            self.concerns.raise_problem(
                GROWING_KEY,
                "Review is filling up",
                f"{items} skips need a decision in Review, up from {before[1]} about a week ago. Reprise should be "
                "settling most of them by itself, so something may be holding it back. The most-watched shows are at "
                "the top of the list.",
            )
        else:
            self.concerns.resolve(GROWING_KEY, "Review is no longer growing quickly.", quiet=True)
