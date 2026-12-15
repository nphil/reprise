"""The size of the Review queue over time: written down every few hours, compared with a week ago, and a problem when
the pile grows quickly."""

import time

import pytest

from media_preview_generator.reprise import approvals, queuewatch
from media_preview_generator.reprise.queuewatch import DAY_S, EVERY_S, QueueWatch

NOW = 1_800_000_000.0


class State:
    def __init__(self):
        self.facts = {}

    def get(self, key, default=None):
        return self.facts.get(key, default)

    def put(self, key, value):
        self.facts[key] = value


class Concerns:
    def __init__(self):
        self.open = {}

    def raise_problem(self, key, title, message):
        self.open[key] = (title, message)

    def resolve(self, key, message=None, *, quiet=False):
        self.open.pop(key, None)


@pytest.fixture
def watch(monkeypatch):
    size = {"items": 40}

    def view(service, wait_s=0):
        return {
            "totals": {"items": size["items"], "sure": 1, "needs": size["items"] - 1, "ready": 2},
            "as_of": time.time(),
        }

    monkeypatch.setattr(approvals, "queue_view", view)
    state, concerns = State(), Concerns()
    found = QueueWatch(object(), concerns, state)
    found.size, found.state, found.concerns = size, state, concerns
    return found


def days_ago(days, items):
    return [NOW - days * DAY_S, items, 0, items, 0]


def test_the_size_is_written_down_when_it_is_due_and_not_before(watch):
    assert watch.run(NOW) == 40
    assert watch.run(NOW + EVERY_S - 1) is None
    watch.size["items"] = 35
    assert watch.run(NOW + EVERY_S) == 35

    assert [entry[1] for entry in queuewatch.history(watch.state)] == [40, 35]


def test_a_saved_list_from_before_a_restart_is_not_written_down_as_the_size_now(watch, monkeypatch):
    monkeypatch.setattr(
        approvals,
        "queue_view",
        lambda service, wait_s=0: {
            "totals": {"items": 9, "sure": 0, "needs": 9, "ready": 0},
            "as_of": time.time() - 7200,
        },
    )

    assert watch.run(NOW) is None
    assert queuewatch.history(watch.state) == []


def test_nothing_is_written_down_while_someone_is_watching_plex(watch):
    watch._hold = lambda: "paused"

    assert watch.run(NOW) is None


def test_the_week_ago_figure_is_the_entry_nearest_a_week_that_is_at_least_a_day_old():
    series = [days_ago(30, 90), days_ago(8, 70), days_ago(6, 50), days_ago(0.5, 45)]

    assert queuewatch.trend(series, 40, NOW) == {"items": 40, "was": 70, "days": 8}
    assert queuewatch.trend(series[-1:], 40, NOW) == {"items": 40, "was": None, "days": None}
    assert queuewatch.trend([days_ago(1, 55)], 40, NOW)["days"] == 1


def test_history_older_than_four_months_is_dropped(watch):
    watch.state.put(queuewatch.STATE_KEY, [days_ago(130, 10), days_ago(3, 20)])

    watch.run(NOW)

    assert [entry[1] for entry in queuewatch.history(watch.state)] == [20, 40]


@pytest.mark.parametrize(
    ("was", "grows"),
    [(15, True), (60, False), (25, False), (100, False)],  # +15 is too few; a smaller pile; a much smaller one
)
def test_a_pile_that_grew_by_a_quarter_and_twenty_in_a_week_raises_one_problem_that_closes_when_it_stops(
    watch, was, grows
):
    watch.state.put(queuewatch.STATE_KEY, [days_ago(7, was)])

    watch.run(NOW)

    assert (queuewatch.GROWING_KEY in watch.concerns.open) is grows
    if grows:
        watch.size["items"] = 20  # settled by itself since
        watch.run(NOW + EVERY_S)
        assert watch.concerns.open == {}


def test_the_accuracy_figures_carry_the_latest_size_and_the_recent_points(watch):
    watch.state.put(queuewatch.STATE_KEY, [days_ago(7, 60), days_ago(1, 50)])
    watch.run(NOW)

    found = queuewatch.summary(watch.state, NOW)

    assert (found["items"], found["was"], found["days"]) == (40, 60, 7)
    assert [point[1] for point in found["points"]] == [60, 50, 40]
    assert queuewatch.summary(State(), NOW) == {"items": None, "was": None, "days": None, "points": []}
