"""E2E: the Review season queue, Fix editor, Plex send gates and Undo."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, Route, expect

from ._approvals_api import ApprovalsApi, automatic_entry, span


@pytest.fixture(scope="session", autouse=True)
def _complete_setup(complete_setup) -> None:
    return complete_setup


@pytest.fixture
def errors(authed_page: Page) -> list[str]:
    """Anything the page throws; the tests that matter end by asserting this is empty."""
    seen: list[str] = []
    authed_page.on("pageerror", lambda error: seen.append(str(error)))
    return seen


def open_page(page: Page, app_url: str, **options) -> ApprovalsApi:
    api = ApprovalsApi(page, **options)
    page.goto(f"{app_url}/reprise/approve")
    return api


def community(page: Page):
    return page.locator(".ap-show", has_text="Community")


def open_season(page: Page) -> None:
    community(page).get_by_role("link", name="Review season: Community, Season 2").click()
    expect(page.locator(".ap-season-work")).to_be_visible()


def choose(page: Page, name: str):
    """One of the three buttons of the one-by-one view (each carries its key as a small label)."""
    return page.locator(".ap-choose").get_by_role("button", name=re.compile(rf"^{name}\b"))


def start_review(page: Page) -> None:
    open_season(page)
    page.get_by_role("link", name="Review 2 skips", exact=True).click()
    expect(page.locator(".ap-card")).to_be_visible()


# ── the list ────────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.e2e
def test_the_list_is_there_at_once_and_refreshes_in_place_while_the_server_is_slow(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_page(page, app_url)
    expect(page.get_by_text("Parks and Recreation", exact=True)).to_be_visible()  # the first visit: it has to wait

    api.hold.add("/approvals")  # the server is busy with an analysis: it answers late
    page.goto(f"{app_url}/reprise/approve")
    expect(page.get_by_text("Parks and Recreation", exact=True)).to_be_visible()  # the last list, no waiting message
    expect(page.locator("#apSub")).to_contain_text("updating")
    expect(page.get_by_text("Loading seasons")).to_have_count(0)

    api.spans = [s for s in api.spans if s["mid"].startswith("v20")]  # meanwhile Parks and Recreation is done
    api.release()
    expect(page.get_by_text("Parks and Recreation", exact=True)).to_have_count(0)
    expect(page.locator("#apSub")).not_to_contain_text("updating")
    assert errors == []


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("trend", "headline"),
    [
        ({"items": 7, "was": 30, "days": 7}, "7 items need you (down from 30 last week)"),
        ({"items": 7, "was": 4, "days": 3}, "7 items need you (up from 4 3 days ago)"),
        ({"items": 7, "was": 7, "days": 1}, "7 items need you (same as yesterday)"),
        ({"items": 7, "was": None, "days": None}, "7 items need you"),
    ],
)
def test_the_page_opens_with_one_figure_against_a_week_ago(
    authed_page: Page, app_url: str, errors: list[str], trend: dict, headline: str
) -> None:
    page = authed_page
    api = ApprovalsApi(page)
    api.trend = trend
    page.goto(f"{app_url}/reprise/approve")

    expect(page.locator("#apSub")).to_have_text(f"{headline} · 1 episode ready to send")
    assert errors == []


@pytest.mark.e2e
def test_the_queue_shows_each_season_and_what_you_can_do(authed_page: Page, app_url: str, errors: list[str]) -> None:
    page = authed_page
    open_page(page, app_url)

    expect(page.get_by_role("heading", name="Review", level=1)).to_be_visible()
    expect(page.locator("#apSub")).to_have_text("7 items need you · 1 episode ready to send")
    shows = page.locator(".ap-show")
    expect(shows).to_have_count(2)
    expect(shows.nth(0)).to_contain_text("Community")  # the show that needs you most comes first
    expect(shows.nth(1)).to_contain_text("Parks and Recreation")

    season = community(page).locator(".ap-season")
    expect(season).to_contain_text("Season 2")
    expect(season).to_contain_text("3 high-confidence skips · 2 skips to check · 1 episode ready to send")
    expect(season.get_by_role("button")).to_have_count(0)
    expect(season.get_by_role("link")).to_have_count(1)
    open_season(page)
    workspace = page.locator(".ap-season-work")
    expect(workspace.locator(".lu-primary")).to_have_count(1)
    expect(workspace.get_by_role("button", name="Approve & send 3 high-confidence skips")).to_be_enabled()
    expect(workspace.get_by_role("button", name="Send skips for 1 episode to Plex")).to_be_enabled()
    workspace.get_by_text("What changes in Plex", exact=True).first.click()
    expect(workspace).to_contain_text("Intro skip is added on 2 episodes where Plex has none.")
    expect(page.locator('[data-tour="nav-approve"]')).to_have_attribute("aria-current", "page")
    assert errors == []


@pytest.mark.e2e
def test_nothing_waiting_says_so_and_a_failed_load_can_be_retried(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = ApprovalsApi(page, spans=[])
    page.goto(f"{app_url}/reprise/approve")
    expect(page.get_by_role("heading", name="Nothing to review")).to_be_visible()
    expect(page.get_by_role("link", name="Open Library")).to_have_attribute("href", re.compile(r"/reprise$"))

    api.fail[("GET", "/approvals")] = (500, {"error": "Operation failed"})
    page.reload()
    expect(page.get_by_role("button", name="Try again")).to_be_visible()
    api.spans.extend([span("v301", "intro", "sure", 0, 25_000)])
    page.get_by_role("button", name="Try again").click()
    expect(page.locator(".ap-show")).to_contain_text("Parks and Recreation")


# ── one click ───────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.e2e
def test_one_click_sends_the_sure_ones_and_undo_puts_them_back(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_page(page, app_url)

    open_season(page)
    page.get_by_role("button", name="Approve & send 3 high-confidence skips").click()
    sent = page.locator("#apSent")
    expect(sent).to_contain_text("Sent skips for 2 episodes to Plex")
    expect(sent).to_contain_text("Plex was backed up first")
    assert api.posts("/approvals/send") == [{"show": "Community", "season": 2, "scope": "sure", "to_plex": True}]
    # This season no longer has high-confidence suggestions waiting.
    expect(page.get_by_role("button", name=re.compile(r"^Approve & send"))).to_have_count(0)

    sent.get_by_role("button", name="Undo").click()
    expect(sent).to_contain_text("Undone")
    assert api.posts("/approvals/undo") == [
        {
            "changes": [
                {
                    "media_version_id": "v201",
                    "change_id": "c1",
                    "span_ids": ["owner-v201-intro", "owner-v201-credits"],
                    "label": "S02E01",
                },
                {"media_version_id": "v202", "change_id": "c2", "span_ids": ["owner-v202-intro"], "label": "S02E02"},
            ]
        }
    ]
    expect(page.get_by_role("button", name="Approve & send 3 high-confidence skips")).to_be_visible()
    expect(sent.get_by_role("button", name="Undo")).to_have_count(0)  # an undone change cannot be undone twice
    assert errors == []


def three_automatic() -> list[dict]:
    """What Reprise sent by itself, newest first: two Community episodes and one Parks and Recreation episode."""
    return [
        automatic_entry("v201", 1, sent_at=1_700_000_100),
        automatic_entry("v301", 3, kinds=("intro",), sent_at=1_700_000_050),
        automatic_entry("v202", 2, kinds=("intro", "credits"), sent_at=1_700_000_000),
    ]


@pytest.mark.e2e
def test_what_reprise_sent_by_itself_is_one_notice_per_season_and_can_be_undone_or_cleared(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_page(page, app_url, automatic=three_automatic())
    sent = page.locator("#apSent")
    rows = sent.locator(".ap-sent-row")

    expect(rows).to_have_count(2)  # three episodes, two seasons: two notices
    expect(rows.first).to_contain_text("Sent 1 intro and 2 endings to Plex automatically")
    expect(rows.first).to_contain_text("Community · Season 2 · 2 episodes")
    expect(rows.nth(1)).to_contain_text("Sent 1 intro to Plex automatically")
    expect(rows.nth(1)).to_contain_text("Parks and Recreation · Season 1")
    expect(sent).to_contain_text("2 notices · 2 new")
    assert [q for m, p, q, _ in api.calls if p == "/approvals/automatic"][0] == {}

    rows.first.get_by_role("button", name="Undo").click()  # one Undo for the whole season
    expect(rows.first).to_contain_text("Undone")
    assert api.posts("/approvals/undo") == [
        {
            "changes": [
                {
                    "media_version_id": "v201",
                    "change_id": "auto-1",
                    "span_ids": ["owner-v201-credits"],
                    "label": "S02E01",
                },
                {
                    "media_version_id": "v202",
                    "change_id": "auto-2",
                    "span_ids": ["owner-v202-intro", "owner-v202-credits"],
                    "label": "S02E02",
                },
            ]
        }
    ]
    expect(rows).to_have_count(2)  # the undone one stays, as "Undone", until cleared

    rows.nth(1).get_by_role("button", name="Clear this notice").click()
    expect(rows).to_have_count(1)
    assert api.posts("/approvals/automatic/notices") == [{"action": "dismiss", "change_ids": ["auto-3"]}]
    page.reload()  # a cleared notice stays gone, and the undone one is no longer sent
    expect(page.locator("#apQueue")).to_be_visible()
    expect(sent).to_be_hidden()
    assert errors == []


@pytest.mark.e2e
def test_mark_all_as_read_and_clear_all_work_on_a_phone(authed_page: Page, app_url: str, errors: list[str]) -> None:
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 800})
    api = open_page(page, app_url, automatic=three_automatic())
    sent = page.locator("#apSent")
    rows = sent.locator(".ap-sent-row")
    expect(sent.locator(".ap-new")).to_have_count(2)

    sent.get_by_role("button", name="Mark all as read").click()
    expect(sent.locator(".ap-new")).to_have_count(0)
    expect(sent.get_by_role("button", name="Mark all as read")).to_have_count(0)
    assert api.posts("/approvals/automatic/notices") == [{"action": "read", "all": True}]
    box = sent.get_by_role("button", name="Clear all").bounding_box()
    assert box is not None and box["x"] >= 0 and box["x"] + box["width"] <= 390
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.reload()  # read stays read
    expect(rows).to_have_count(2)
    expect(sent.locator(".ap-new")).to_have_count(0)

    sent.get_by_role("button", name="Clear all").click()
    expect(sent).to_be_hidden()
    expect(page.locator("#apToasts")).to_contain_text("Cleared 2 notices. Nothing was changed in Plex.")
    assert api.posts("/approvals/automatic/notices")[-1] == {"action": "dismiss", "all": True}
    page.reload()
    expect(page.locator("#apQueue")).to_be_visible()
    expect(sent).to_be_hidden()
    assert errors == []


@pytest.mark.e2e
def test_a_send_made_by_reprise_while_the_page_is_open_shows_up_when_you_come_back(
    authed_page: Page, app_url: str
) -> None:
    page = authed_page
    api = open_page(page, app_url)
    expect(page.locator("#apSent")).to_be_hidden()

    api.automatic.append(automatic_entry("v203", 3))
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    expect(page.locator("#apSent")).to_contain_text("Sent 1 ending to Plex automatically")


@pytest.mark.e2e
def test_a_failed_episode_is_listed_and_stays_unsent(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = open_page(page, app_url)
    api.send_fails["v202"] = "Plex's data did not allow it: the episode moved."

    open_season(page)
    page.get_by_role("button", name="Approve & send 3 high-confidence skips").click()
    sent = page.locator("#apSent")
    expect(sent).to_contain_text("Sent skips for 1 episode to Plex")
    expect(sent).to_contain_text("S02E02: Plex's data did not allow it: the episode moved.")
    # the one that did not go is approved and waits (with the one that already waited)
    expect(page.get_by_role("button", name="Send skips for 2 episodes to Plex")).to_be_enabled()


@pytest.mark.e2e
@pytest.mark.parametrize("sending", ["off", "missing"])
def test_with_sending_disabled_it_only_approves(authed_page: Page, app_url: str, sending: str) -> None:
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})
    api = open_page(page, app_url, sending=sending)
    notice = page.locator("#apNotice")
    sharing = notice.get_by_role("link", name="Sharing")
    if sending == "off":
        expect(notice).to_contain_text("Review only · Approvals stay in Reprise.")
        expect(sharing).to_be_visible()
    else:
        expect(notice).to_have_text("Review only · Sending to Plex is unavailable on this install.")
        expect(sharing).to_have_count(0)
    expect(notice.locator(".lu-warn")).to_have_count(0)
    open_season(page)
    expect(page.get_by_role("button", name="Send skips for 1 episode to Plex")).to_be_disabled()
    expect(page.get_by_role("button", name=re.compile(r"Approve & send"))).to_have_count(0)

    page.get_by_role("button", name="Approve 3 high-confidence skips").click()
    expect(page.locator("#apSent")).to_contain_text("Approved 3 skips")
    expect(page.locator("#apSent")).to_contain_text("Not sent · Review only")
    assert api.posts("/approvals/send") == [{"show": "Community", "season": 2, "scope": "sure", "to_plex": False}]
    expect(page.get_by_role("button", name="Send skips for 3 episodes to Plex")).to_be_disabled()


@pytest.mark.e2e
def test_sending_a_season_you_approved_earlier(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = open_page(page, app_url)

    open_season(page)
    page.get_by_role("button", name="Send skips for 1 episode to Plex").click()
    expect(page.locator("#apSent")).to_contain_text("Sent skips for 1 episode to Plex")
    assert api.posts("/approvals/send") == [{"show": "Community", "season": 2, "scope": "approved", "to_plex": True}]
    page.locator("#apSent").get_by_role("button", name="Undo").click()
    expect(page.locator("#apSent")).to_contain_text("Undone")
    assert api.posts("/approvals/undo")[0]["changes"] == [
        {"media_version_id": "v204", "change_id": "c1", "span_ids": [], "label": "S02E04"}
    ]
    expect(page.get_by_role("button", name="Send skips for 1 episode to Plex")).to_be_visible()


# ── one by one ──────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.e2e
def test_review_one_by_one_with_the_keyboard(authed_page: Page, app_url: str, errors: list[str]) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)

    # credits come first within an episode; the card says what it is, how sure Reprise is, and what Plex has
    card = page.locator(".ap-card")
    expect(card.get_by_role("heading", name="S02E03 · Basic Genealogy")).to_be_visible()
    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 2")
    expect(card).to_contain_text("Low confidence")
    expect(card).to_contain_text("Plex now skips 20:50 to 22:00. Keeping Plex unchanged won’t remove that skip.")
    expect(page.locator("#apTimes")).to_have_text("20:40 → 22:00 · 1 min 20 s")
    expect(page.locator(".ap-choose")).to_contain_text("Credits skip")

    # Nudge twice without opening the full timeline.
    expect(page.get_by_role("button", name="Skip starts: 0.5 seconds later")).to_be_visible()
    expect(choose(page, "Adjust timings")).to_have_attribute("aria-pressed", "false")
    page.get_by_role("button", name="Skip starts: 0.5 seconds later").click()
    page.keyboard.press("ArrowRight")
    expect(page.locator("#apTimes")).to_have_text("20:41 → 22:00 · 1 min 19 s")
    expect(card.locator(".ap-edge-editor:visible")).to_contain_text("20:41 · was 20:40")

    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    assert api.posts("/approvals/decide") == [
        {
            "media_version_id": "v203",
            "expected_revision": 1,
            "kind": "credits",
            "decision": "skip",
            "start_ms": 1_241_000,
            "end_ms": 1_320_000,
        }
    ]
    expect(page.locator(".ap-choose")).to_contain_text("Intro skip")
    expect(card).to_contain_text("Plex has no intro skip.")

    page.keyboard.press("k")
    expect(page.get_by_role("heading", name="Timing review complete")).to_be_visible()
    expect(page.locator(".ap-done")).to_contain_text("1 skip approved · 1 suggestion dismissed")
    assert api.posts("/approvals/decide")[1] == {
        "media_version_id": "v203",
        "expected_revision": 2,
        "kind": "intro",
        "decision": "keep",
    }

    # Approval didn't send. Go back to the same season, then choose to publish explicitly.
    assert api.posts("/approvals/send") == []
    page.get_by_role("link", name="Back to season").click()
    expect(page.locator(".ap-season-work")).to_be_visible()
    page.get_by_role("button", name="Send skips for 2 episodes to Plex").click()
    expect(page.locator("#apSent")).to_contain_text("Sent skips for 2 episodes to Plex")
    assert api.posts("/approvals/send") == [{"show": "Community", "season": 2, "scope": "approved", "to_plex": True}]
    assert errors == []


@pytest.mark.e2e
def test_review_buttons_decide_and_the_back_button_leaves(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)

    choose(page, "Keep Plex unchanged").click()
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    assert [(p["kind"], p["decision"]) for p in api.posts("/approvals/decide")] == [("credits", "keep")]
    # Opening the review from the season it was read for asks the server nothing more.
    assert len([1 for _m, path, _q, _b in api.calls if path == "/approvals/season"]) == 1

    credits = next(s for s in api.spans if s["mid"] == "v203" and s["kind"] == "credits")
    assert credits["plex"] == (1_250_000, 1_320_000)
    assert api.posts("/approvals/send") == []
    page.go_back()
    expect(page.locator(".ap-season-work")).to_be_visible()
    expect(page.locator(".ap-card")).to_have_count(0)
    expect(page.get_by_role("link", name="Review 1 skip", exact=True)).to_be_visible()
    page.go_back()
    expect(page.locator("#apQueue")).to_be_visible()
    expect(community(page)).to_contain_text("1 skip to check")


@pytest.mark.e2e
def test_removing_plexs_skip_says_what_it_does_asks_first_and_can_be_undone(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)
    card = page.locator(".ap-card")

    # Only a skip Plex has can be removed, and the card says in one line what that does.
    remove = choose(page, "Remove Plex’s skip")
    expect(remove).to_be_visible()
    expect(card.locator(".ap-remove-note")).to_have_text(
        "Removes Plex’s credits skip 20:50 to 22:00. This episode will have no credits skip."
    )

    # Asking is not doing: nothing is sent until it is confirmed, and Esc takes the question back.
    remove.click()
    expect(page.locator(".ap-choose")).to_contain_text("Remove Plex’s credits skip?")
    expect(page.locator(".ap-choose")).to_contain_text("This episode will have no credits skip.")
    page.keyboard.press("s")  # nothing else answers while it asks
    page.keyboard.press("Escape")
    expect(choose(page, "Approve skip")).to_be_visible()
    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 2")
    assert api.posts("/approvals/decide") == []

    page.keyboard.press("r")  # the key asks, and the same key confirms
    expect(page.locator(".ap-choose")).to_contain_text("Remove Plex’s credits skip?")
    page.get_by_role("button", name=re.compile(r"^Remove from Plex")).click()
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    assert api.posts("/approvals/decide") == [
        {"media_version_id": "v203", "expected_revision": 1, "kind": "credits", "decision": "remove"}
    ]
    # The intro has no Plex skip: nothing to remove there.
    expect(page.get_by_role("button", name=re.compile(r"^Remove Plex’s skip"))).to_have_count(0)

    # It is in Recent changes, and the notice that appears with it has an Undo that gives Plex its skip back.
    expect(page.locator("#apSent")).to_contain_text("Removed Plex’s credits skip")
    page.locator("#apToasts").get_by_role("button", name="Undo").click()
    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 2")
    expect(choose(page, "Remove Plex’s skip")).to_be_visible()
    assert api.posts("/approvals/decide")[1] == {
        "media_version_id": "v203",
        "expected_revision": 2,
        "kind": "credits",
        "decision": "restore_plex_skip",
        "change_id": "remove-v203-credits",
    }
    assert errors == []


@pytest.mark.e2e
def test_a_removed_plex_skip_is_still_in_recent_changes_after_a_reload_with_its_undo(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)
    choose(page, "Remove Plex’s skip").click()
    page.get_by_role("button", name=re.compile(r"^Remove from Plex")).click()
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")

    page.goto(f"{app_url}/reprise/approve")  # nothing of the open page is kept
    row = page.locator("#apSent .ap-sent-row")
    expect(row).to_have_count(1)
    expect(row).to_contain_text("Removed Plex’s credits skip")
    expect(row).to_contain_text("Community · Season 2")
    row.get_by_role("button", name="Undo").click()
    expect(row).to_contain_text("Undone")
    assert [c["change_id"] for c in api.posts("/approvals/undo")[0]["changes"]] == ["remove-v203-credits"]
    assert errors == []


@pytest.mark.e2e
def test_undo_brings_back_the_choice_you_made(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)

    page.get_by_role("button", name="Skip starts: 0.5 seconds later").click()
    page.keyboard.press("ArrowRight")
    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    page.keyboard.press("u")

    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 2")
    assert api.posts("/approvals/decide")[1] == {
        "media_version_id": "v203",
        "expected_revision": 2,
        "decision": "restore",
        "kind": "credits",
        "span_id": "owner-v203-credits",
        "range_ids": [],
    }
    # the time you moved is still there to change again
    expect(choose(page, "Adjust timings")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#apTimes")).to_have_text("20:41 → 22:00 · 1 min 19 s")


@pytest.mark.e2e
def test_a_held_key_decides_only_once(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)

    page.keyboard.down("s")
    page.keyboard.down("s")  # the key repeating while held
    page.keyboard.down("s")
    page.keyboard.up("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    assert len(api.posts("/approvals/decide")) == 1


@pytest.mark.e2e
def test_snapping_to_a_cut_moves_the_picked_time(authed_page: Page, app_url: str) -> None:
    page = authed_page
    open_page(page, app_url, cuts=[33_000, 35_000, 36_000])
    start_review(page)
    choose(page, "Keep Plex unchanged").click()
    expect(page.locator("#apTimes")).to_have_text("0:02 → 0:34 · 32 s")

    page.keyboard.press("a")
    page.keyboard.press("2")  # the end
    page.keyboard.press("c")
    expect(page.locator("#apTimes")).to_have_text("0:02 → 0:35 · 33 s")
    expect(page.locator(".ap-edge-editor:visible .lu-strip[data-state='ready']")).to_be_visible()


@pytest.mark.e2e
def test_a_changed_episode_reloads_what_is_left(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = open_page(page, app_url)
    start_review(page)

    api.revisions["v203"] += 1  # someone else decided it while this page was open
    page.keyboard.press("s")
    expect(page.locator("#apToasts")).to_contain_text(
        "This changed while you were looking at it. Reloading this review."
    )
    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 2")
    expect(page.locator(".ap-card")).to_be_visible()
    # what is asked now carries the new revision
    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    assert api.posts("/approvals/decide")[-1]["expected_revision"] == 2


@pytest.mark.e2e
@pytest.mark.parametrize(
    ("show", "season", "kind", "action"),
    [
        ("Parks%20and%20Recreation", 1, "sure", "Approve & send 1 high-confidence skip"),
        ("Community", 2, "ready", "Send skips for 1 episode to Plex"),
    ],
)
def test_direct_season_link_works_without_manual_review(
    authed_page: Page, app_url: str, show: str, season: int, kind: str, action: str
) -> None:
    page = authed_page
    mid = "v301" if kind == "sure" else "v204"
    api = ApprovalsApi(page, spans=[span(mid, "intro", kind, 0, 25_000)])
    page.goto(f"{app_url}/reprise/approve?show={show}&season={season}")
    expect(page.get_by_role("button", name=action)).to_be_enabled()
    expect(page.locator(".ap-card")).to_have_count(0)
    assert api.posts("/approvals/send") == []
    page.get_by_role("link", name="All seasons").click()
    expect(page.locator("#apQueue .ap-season")).to_be_visible()


@pytest.mark.e2e
def test_direct_fix_opens_the_exact_episode_and_kind_in_edit_mode(authed_page: Page, app_url: str) -> None:
    page = authed_page
    api = ApprovalsApi(page)
    target = f"{app_url}/reprise/approve?show=Community&season=2&episode_id=v201&kind=intro#fix"
    page.goto(target)
    expect(page.get_by_role("heading", name="S02E01 · Anthropology 101")).to_be_visible()
    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 1")
    expect(choose(page, "Adjust timings")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("button", name="Move end", exact=True).click()
    page.get_by_role("button", name="Skip ends: 2 seconds earlier").click()
    choose(page, "Approve skip").click()
    expect(page.get_by_role("heading", name="Episode review complete")).to_be_visible()
    assert api.posts("/approvals/decide") == [
        {
            "media_version_id": "v201",
            "kind": "intro",
            "decision": "skip",
            "expected_revision": 1,
            "start_ms": 0,
            "end_ms": 30_000,
        }
    ]
    assert api.posts("/approvals/send") == []
    page.get_by_role("button", name="Undo the last choice").click()
    expect(page.locator("#apTimes")).to_have_text("0:00 → 0:30 · 30 s")
    expect(choose(page, "Adjust timings")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("link", name="Back to season").click()
    expect(page).to_have_url(re.compile(r"\?show=Community&season=2$"))
    expect(page.get_by_role("link", name="Review 2 skips")).to_be_visible()


@pytest.mark.e2e
def test_direct_fix_without_a_pending_skip_links_to_the_exact_library_episode(authed_page: Page, app_url: str) -> None:
    page = authed_page
    ApprovalsApi(page)
    page.goto(f"{app_url}/reprise/approve?show=Community&season=2&episode_id=v204#fix")
    expect(page.locator(".ap-season-work")).to_contain_text("No pending skip matches this episode.")
    expect(page.get_by_role("link", name="Fix in Library")).to_have_attribute(
        "href", "/reprise?show=Community&season=2&open=v204#fix"
    )
    expect(page.locator(".ap-card")).to_have_count(0)


@pytest.mark.e2e
def test_boundary_playback_and_local_nudging_without_opening_adjust(authed_page: Page, app_url: str) -> None:
    page = authed_page
    ApprovalsApi(page)
    clip = Path(__file__).resolve().parents[2] / "media_preview_generator/gpu/assets/test_video.mp4"
    requests: list[str] = []

    def preview(route: Route) -> None:
        requests.append(route.request.url)
        route.fulfill(path=clip, content_type="video/mp4")

    page.route(re.compile(r"/boundary\?"), preview)
    page.goto(f"{app_url}/reprise/approve?show=Community&season=2&episode_id=v203&kind=intro")
    expect(page.get_by_text("Playback resumes here")).to_be_visible()
    video = page.locator('[data-side="start"] video')
    expect(video).to_be_visible()  # both edges load their short video without being asked
    page.get_by_role("button", name="Play around skip starts").click()
    expect(video).to_be_visible()
    expect(video).to_have_js_property("muted", False)
    page.get_by_role("button", name="Skip starts: 0.5 seconds earlier").click()
    expect(page.locator("#apTimes")).to_contain_text("0:01.5 → 0:34")
    expect(video).to_have_js_property("paused", True)
    expect(video).to_be_visible()
    assert set(url.split("?")[1] for url in requests) == {"start_ms=0&length_ms=12000", "start_ms=28000"}
    expect(choose(page, "Adjust timings")).to_have_attribute("aria-pressed", "false")


@pytest.mark.e2e
def test_boundary_preview_failure_leaves_the_other_edge_and_actions_available(authed_page: Page, app_url: str) -> None:
    page = authed_page
    ApprovalsApi(page)
    page.route(
        re.compile(r"/boundary\?"), lambda route: route.fulfill(status=503, body="Video temporarily unavailable")
    )
    page.goto(f"{app_url}/reprise/approve?show=Community&season=2&episode_id=v203&kind=intro")
    page.get_by_role("button", name="Play around skip ends").click()
    end = page.locator('[data-side="end"]')
    expect(end.get_by_text("Video unavailable. Check the picture or tap Play to retry.")).to_be_visible()
    expect(page.locator('[data-side="end"] video')).to_be_hidden()
    expect(page.get_by_role("button", name="Play around skip starts")).to_be_visible()
    expect(choose(page, "Approve skip")).to_be_enabled()


@pytest.mark.e2e
def test_recent_changes_link_focuses_activity_and_keeps_undo_reachable(authed_page: Page, app_url: str) -> None:
    page = authed_page
    ApprovalsApi(page, automatic=three_automatic())
    page.goto(f"{app_url}/reprise/approve#automatic-sends")
    expect(page.locator("#automatic-sends")).to_be_focused()
    expect(page.locator("#apSent")).to_be_visible()
    expect(page.locator("#apSent").get_by_role("button", name="Undo")).to_have_count(2)
    page.locator("#apSent").get_by_text("Fix an episode", exact=True).first.click()
    expect(page.locator("#apSent").get_by_role("link", name="S02E01")).to_have_attribute(
        "href", "/reprise?show=Community&season=2&open=v201&kind=credits#fix"
    )


# ── phone layout ────────────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.e2e
def test_matching_skips_are_offered_together_after_two_approvals_and_undone_together(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    why = "The chapter list marks this as the intro."
    spans = [
        span(f"v20{n}", "intro", "needs", 1_000 * n, 1_000 * n + 32_000, "medium", "chapters", why) for n in range(1, 5)
    ]
    api = open_page(page, app_url, spans=spans)
    open_season(page)
    page.get_by_role("link", name="Review 4 skips", exact=True).click()
    expect(page.locator(".ap-card")).to_be_visible()

    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 4")
    expect(page.locator(".ap-batch")).to_have_count(0)  # one approval is not a pattern yet
    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 3 of 4")
    batch = page.locator(".ap-batch")
    expect(batch).to_contain_text("2 more intro skips match the 2 you approved")
    expect(batch.locator("img")).to_have_count(4)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth - window.innerWidth") <= 0

    batch.get_by_role("button", name="Approve all 2 matching intros").click()
    toasts = page.locator("#apToasts")
    expect(toasts).to_contain_text("2 skips approved. Nothing sent to Plex.")
    decided = api.posts("/approvals/decide")
    assert [(p["media_version_id"], p["decision"], p["end_ms"] - p["start_ms"]) for p in decided] == [
        (f"v20{n}", "skip", 32_000) for n in range(1, 5)
    ]
    assert api.posts("/approvals/send") == []

    toasts.get_by_role("button", name="Undo").click()
    expect(page.locator(".ap-top")).to_contain_text("Skip 3 of 4")
    assert [p["decision"] for p in api.posts("/approvals/decide")[4:]] == ["restore", "restore"]
    assert errors == []


@pytest.mark.e2e
def test_a_moved_skip_ends_the_offer_to_approve_the_rest_together(authed_page: Page, app_url: str) -> None:
    page = authed_page
    spans = [
        span(f"v20{n}", "intro", "needs", 1_000 * n, 1_000 * n + 32_000, "medium", "chapters") for n in range(1, 5)
    ]
    open_page(page, app_url, spans=spans)
    open_season(page)
    page.get_by_role("link", name="Review 4 skips", exact=True).click()
    page.get_by_role("button", name="Skip starts: 0.5 seconds later").click()
    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 4")
    page.keyboard.press("s")
    expect(page.locator(".ap-top")).to_contain_text("Skip 3 of 4")
    expect(page.locator(".ap-batch")).to_have_count(0)


@pytest.mark.e2e
def test_the_phone_layout_does_not_scroll_sideways(authed_page: Page, app_url: str) -> None:
    page = authed_page
    page.set_viewport_size({"width": 390, "height": 844})
    open_page(page, app_url)
    expect(community(page)).to_contain_text("Season 2")

    def overflow() -> int:
        return page.evaluate("document.documentElement.scrollWidth - window.innerWidth")

    assert overflow() <= 0
    start_review(page)
    page.keyboard.press("a")
    expect(page.get_by_role("button", name="Skip starts: 0.5 seconds later")).to_be_visible()
    assert overflow() <= 0
    # The choices stay reachable at phone width.
    for name in ("Approve skip", "Keep Plex unchanged", "Adjust timings", "Remove Plex’s skip"):
        expect(choose(page, name)).to_be_in_viewport()


@pytest.mark.e2e
def test_the_start_clip_begins_at_the_start_and_follows_a_nudged_start_while_the_resume_clip_is_as_before(
    authed_page: Page, app_url: str
) -> None:
    page = authed_page
    asked: list[tuple[int, int | None]] = []

    def note(request) -> None:
        match = re.search(r"/boundary\?start_ms=(\d+)(?:&length_ms=(\d+))?$", request.url)
        if match:
            asked.append((int(match.group(1)), int(match.group(2)) if match.group(2) else None))

    page.on("request", note)
    open_page(page, app_url)
    start_review(page)
    page.keyboard.press("a")  # the first card: credits that start at 20:40 (1,240,000 ms), on a grid step
    page.get_by_role("button", name="Play around skip starts").click()
    page.wait_for_timeout(600)
    assert {a for a in asked if a[1]} == {(1_240_000, 12_000)}  # begins at the start, lasts 12 s: 8+ s after it

    start = page.get_by_role("button", name="Skip starts: 2 seconds later")
    for _ in range(3):
        start.click()  # 20:46 now: 8 s after it no longer fits the first clip, so the clip follows the start
    page.get_by_role("button", name="Play around skip starts").click()
    page.wait_for_timeout(600)
    assert {a for a in asked if a[1]} == {(1_240_000, 12_000), (1_244_000, 12_000)}

    page.get_by_role("button", name="Play around skip ends").click()
    page.wait_for_timeout(600)
    assert {a for a in asked if not a[1]} == {(1_316_000, None)}  # the resume clip keeps its own, shorter window


_COVERED = """(el) => {
  const tray = document.querySelector('.ap-choose').getBoundingClientRect(), box = el.getBoundingClientRect();
  return box.bottom > tray.top && box.top < tray.bottom && box.right > tray.left && box.left < tray.right;
}"""


@pytest.mark.e2e
@pytest.mark.parametrize("size", [(390, 844), (1440, 900)], ids=["phone", "desktop"])
def test_the_choice_bar_never_hides_a_control_or_the_reason(authed_page: Page, app_url: str, size) -> None:
    page = authed_page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    open_page(page, app_url)
    start_review(page)
    page.keyboard.press("a")  # the timing editor is open: the most controls on screen
    expect(page.get_by_role("button", name="Skip starts: 0.5 seconds later")).to_be_visible()

    controls = page.locator(".ap-card").locator("button, input, summary")
    covered = []
    for index in range(controls.count()):
        control = controls.nth(index)
        if not control.is_visible():
            continue
        page.evaluate("window.scrollTo(0, 0)")
        control.focus()  # what Tab, a screen reader or a click's scroll-into-view does
        page.wait_for_timeout(150)
        if control.evaluate(_COVERED):
            covered.append(
                control.evaluate("el => el.getAttribute('aria-label') || el.textContent.trim().slice(0, 30)")
            )
    assert covered == []

    # Scrolled to the end, the reason and the Plex note sit clear of the bar too.
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    for text in (page.locator(".ap-reason"), page.locator(".ap-plex").first, page.locator(".ap-remove-note")):
        assert not text.evaluate(_COVERED)
    for name in ("Approve skip", "Keep Plex unchanged", "Adjust timings", "Remove Plex’s skip"):
        expect(choose(page, name)).to_be_in_viewport()


def correction_spans() -> list[dict]:
    why = "Two sources agree on 20:40 to the end. Plex has no skip here."
    return [
        span(
            "v203",
            "credits",
            "needs",
            1_240_000,
            1_320_000,
            "correction",
            "Reprise",
            why,
            approved=(1_250_000, 1_320_000),
        ),
        span(
            "v204", "intro", "needs", 1_000, 33_000, "medium", "chapters", "The chapter list marks this as the intro."
        ),
    ]


def open_corrections(page: Page, app_url: str) -> ApprovalsApi:
    api = open_page(page, app_url, spans=correction_spans())
    open_season(page)
    page.get_by_role("link", name="Review 2 skips", exact=True).click()
    expect(page.locator(".ap-card")).to_be_visible()
    return api


@pytest.mark.e2e
def test_a_correction_shows_approved_and_proposed_and_changes_nothing_until_approved(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_corrections(page, app_url)
    card = page.locator(".ap-card")
    expect(card).to_contain_text("Reprise thinks this approved skip is off")
    expect(card).to_contain_text("You approved 20:50 to 22:00")
    expect(card).to_contain_text("Suggested correction")
    expect(card.locator(".ap-edge-title")).to_have_text(["Proposed start", "Proposed end: the episode ends"])
    expect(card.locator(".ap-was")).to_have_count(2)
    expect(card.locator(".ap-was").first).to_contain_text("Approved now · 20:50")
    expect(card.locator(".ap-was").last).to_contain_text("about the same")
    expect(card.locator(".ap-was img")).to_have_count(2)
    expect(page.locator(".ap-times")).to_contain_text("20:40")
    assert api.posts("/approvals/decide") == []  # looking changes nothing

    choose(page, "Approve correction").click()
    expect(page.locator("#apToasts")).to_contain_text("Correction approved. It replaces your earlier approval.")
    [sent] = api.posts("/approvals/decide")
    assert (sent["decision"], sent["kind"], sent["start_ms"], sent["end_ms"]) == (
        "correct",
        "credits",
        1_240_000,
        1_320_000,
    )
    assert api.posts("/approvals/send") == []  # a correction is never sent by itself
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")

    page.locator("#apToasts").get_by_role("button", name="Undo").click()
    expect(page.locator(".ap-top")).to_contain_text("Skip 1 of 2")
    undone = api.posts("/approvals/decide")[-1]
    assert (undone["decision"], undone["start_ms"], undone["end_ms"]) == ("revert_correction", 1_250_000, 1_320_000)
    assert errors == []


@pytest.mark.e2e
def test_keeping_my_approval_leaves_it_alone_and_a_moved_correction_sends_the_moved_times(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    api = open_corrections(page, app_url)
    choose(page, "Keep my approval").click()
    expect(page.locator("#apToasts")).to_contain_text("Kept your approval. Nothing changed.")
    [kept] = api.posts("/approvals/decide")
    assert (kept["decision"], kept["kind"]) == ("keep_approval", "credits") and "start_ms" not in kept
    expect(page.locator(".ap-card")).not_to_contain_text(
        "Reprise thinks this approved skip is off"
    )  # the next, ordinary skip
    page.keyboard.press("u")
    expect(page.locator(".ap-card")).to_contain_text("Reprise thinks this approved skip is off")
    assert api.posts("/approvals/decide")[-1]["decision"] == "reopen_correction"

    page.get_by_role("button", name="Skip starts: 0.5 seconds later").click()
    choose(page, "Approve correction").click()
    moved = api.posts("/approvals/decide")[-1]
    assert (moved["decision"], moved["start_ms"]) == ("correct", 1_240_500)
    expect(page.locator(".ap-top")).to_contain_text("Skip 2 of 2")
    page.keyboard.press("k")
    expect(page.locator(".ap-done")).to_contain_text("1 skip approved")
    expect(page.locator(".ap-done")).to_contain_text("1 suggestion dismissed")
    assert errors == []


# ── how often Reprise was right ─────────────────────────────────────────────────────────────────────────────────


def _score(**changes) -> dict:
    found = {
        "at": 1_700_000_000,
        "logic": "cross-check-3",
        "episodes": 12,
        "overall": {
            "answers": 20,
            "right": 15,
            "near": 2,
            "sent": 8,
            "sent_right": 8,
            "wrong_sends": 0,
            "story_cuts": 0,
        },
        "without_hold": {
            "answers": 20,
            "right": 15,
            "near": 2,
            "sent": 11,
            "sent_right": 8,
            "wrong_sends": 3,
            "story_cuts": 1,
        },
        "shows": [
            {
                "show": "s:1",
                "title": "Community",
                "paused": ["intro"],
                "answers": 10,
                "right": 4,
                "near": 1,
                "sent": 0,
                "sent_right": 0,
                "wrong_sends": 0,
                "story_cuts": 0,
            },
        ],
        "misses": [
            {
                "title": "Community",
                "season": 2,
                "episode": 4,
                "kind": "credits",
                "problem": "wrong send",
                "truth": [1_000_000, 1_100_000],
                "answer": [996_900, 1_100_000],
                "start_error_ms": -3100,
                "end_error_ms": 0,
            },
            {
                "title": "Community",
                "season": 2,
                "episode": 5,
                "kind": "intro",
                "problem": "off",
                "truth": [10_000, 60_000],
                "answer": [10_000, 63_000],
                "start_error_ms": 0,
                "end_error_ms": 3000,
            },
        ],
        "paused": {"s:1": ["intro"]},
    }
    return {**found, **changes}


def _serve_score(page: Page, score: dict | None) -> None:
    page.route("**/api/reprise/accuracy", lambda route: route.fulfill(json={"score": score}))


@pytest.mark.e2e
def test_the_page_says_in_plain_words_how_often_reprise_was_right_and_where_it_waits_for_you(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    _serve_score(page, _score())
    open_page(page, app_url)

    block = page.locator("#apAccuracy")
    expect(block).to_be_visible()
    expect(block.get_by_role("heading", name="How often Reprise was right")).to_be_visible()
    expect(block.locator(".ap-accuracy-line")).to_contain_text("75% of the skips you confirmed were found by Reprise")
    expect(block).to_contain_text("Of the 8 it would have sent by itself, none would have been wrong.")
    expect(block).to_contain_text("Community: intro wait for you")
    block.get_by_text("Biggest misses", exact=True).click()
    expect(block).to_contain_text(
        "Community S02E04 · Credits · starts 3.1 s early, would have been wrong if sent by itself"
    )
    expect(block).to_contain_text("Community S02E05 · Intro · ends 3.0 s late")
    assert errors == []


@pytest.mark.e2e
def test_the_figure_is_not_shown_before_the_first_check_or_when_it_cannot_be_read(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    _serve_score(page, None)
    open_page(page, app_url)
    expect(page.locator("#apQueue")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#apAccuracy")).to_be_hidden()
    page.unroute("**/api/reprise/accuracy")
    page.route("**/api/reprise/accuracy", lambda route: route.fulfill(status=500, json={"error": "no"}))
    page.reload()
    expect(page.locator("#apQueue")).not_to_have_attribute("aria-busy", "true")
    expect(page.locator("#apAccuracy")).to_be_hidden()
    assert errors == []


def _ability(name: str, title: str, status: str, text: str, **more) -> dict:
    return {
        "name": name,
        "title": title,
        "does": "checks the edges against the picture and the sound",
        "uses_model": True,
        "acts": True,
        "status": status,
        "text": text,
        "needed": 30,
        "checked": 12,
        "agreed": 12,
        "close": 0,
        "wrong": 0,
        "waiting": 0,
        "promote_at": None,
        **more,
    }


@pytest.mark.e2e
def test_each_new_ability_says_where_it_stands_and_can_be_kept_off_or_turned_on(
    authed_page: Page, app_url: str, errors: list[str]
) -> None:
    page = authed_page
    listed = [
        _ability("boundary_refine", "Edge check", "watching", "Watching only: 12 checked, 12 agreed, 0 wrong."),
        _ability(
            "post_credits_story", "Story after the credits", "ready", "Ready: turns on by itself tomorrow.", checked=31
        ),
        _ability("text_veto", "Credit-text check", "on", "On: 40 checked."),
        _ability("escalate", "Ask me instead", "turned_off", "Turned itself off after a wrong answer."),
        _ability(
            "replace_own",
            "Replace my own earlier send",
            "watching",
            "Watching only, and it cannot act yet.",
            acts=False,
        ),
    ]
    posted: list[dict] = []

    def answer(route) -> None:
        if route.request.method == "POST":
            posted.append(route.request.post_data_json)
            listed[0] = {**listed[0], "status": "kept_off", "text": "Kept off. It only watches."}
            route.fulfill(json={"ok": True, "abilities": listed})
        else:
            route.fulfill(json={"score": None, "abilities": listed})

    page.route("**/api/reprise/accuracy", answer)
    page.route("**/api/reprise/abilities", answer)
    open_page(page, app_url)

    block = page.locator("#apAccuracy")
    expect(block).to_be_visible()
    rows = block.locator(".ap-ability")
    expect(rows).to_have_count(5)
    expect(rows.nth(0)).to_contain_text("Edge check · Watching 12/30")
    expect(rows.nth(1)).to_contain_text("Story after the credits · Ready")
    expect(rows.nth(2)).to_contain_text("Credit-text check · On")
    expect(rows.nth(3)).to_contain_text("Turned itself off")
    expect(rows.nth(1).get_by_role("button", name="Keep it off")).to_be_visible()
    expect(rows.nth(0).get_by_role("button", name="Turn it on")).to_be_visible()
    expect(rows.nth(4).get_by_role("button")).to_have_count(0)  # a watch-only ability has no switch

    rows.nth(0).get_by_role("button", name="Turn it on").click()
    expect(rows.nth(0)).to_contain_text("Kept off")
    assert posted == [{"name": "boundary_refine", "on": True}]
    assert errors == []
