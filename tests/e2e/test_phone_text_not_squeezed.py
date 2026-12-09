"""Phone-width guard: no text squeezed to a sliver (one letter per line) and nothing wider than the screen."""

from __future__ import annotations

import os

import pytest
from playwright.sync_api import Page, expect

from . import _approvals_api
from .conftest import E2E_USERNAME
from .test_reprise_approve import (
    _complete_setup,
    _score,
    _serve_score,
    correction_spans,
    open_page,
    open_season,
    start_review,
    three_automatic,
)
from .test_reprise_library import RepriseApi
from .test_setup_guide_real import Copies, _create_account

pytestmark = pytest.mark.e2e
__all__ = ["_complete_setup"]

SQUEEZED_OR_WIDE = """() => {
  const bad = [];
  const vw = document.documentElement.clientWidth;
  const clipped = e => { for (let p = e; p; p = p.parentElement) if (getComputedStyle(p).clipPath !== 'none') return true; return false; };
  for (const el of document.body.querySelectorAll('*')) {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || el.closest('[hidden], .visually-hidden')) continue;
    const r = el.getBoundingClientRect();
    if ((!r.width && !r.height) || (r.width <= 1 && r.height <= 1) || clipped(el)) continue;
    const own = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    const ch = parseFloat(s.fontSize) || 16;
    if (own.length > 3 && r.width < ch * 2 && s.display !== 'inline') bad.push('squeezed: ' + el.tagName + '.' + el.className + ' "' + own.slice(0, 30) + '"');
    const scroller = el.closest('pre, table, .table-responsive, [style*="overflow"]');
    if (r.right > vw + 1 && !scroller && s.position !== 'fixed' && !el.closest('.visually-hidden, .sr-only')) bad.push('wide: ' + el.tagName + '.' + el.className + ' "' + (el.textContent || '').trim().slice(0, 30) + '"');
  }
  if (document.documentElement.scrollWidth > vw + 1) bad.push('page scrolls sideways');
  return bad.slice(0, 10);
}"""


# A floating tray (Recent changes, a toast) must not sit on top of what the page shows when it opens: look at the middle
# of every heading, link, button, field and summary on screen and see who answers there.
HIDDEN_BY_A_TRAY = """() => {
  const out = [];
  const vh = window.innerHeight, vw = window.innerWidth;
  for (const el of document.body.querySelectorAll('a[href], button, input, select, summary, h1, h2, h3')) {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || el.closest('[hidden], .visually-hidden, .lu-tray, .lu-toasts')) continue;
    const r = el.getBoundingClientRect();
    if (!r.width || !r.height || r.bottom <= 0 || r.top >= vh) continue;
    const hit = document.elementFromPoint(Math.min(Math.max(r.left + r.width / 2, 0), vw - 1), Math.min(Math.max(r.top + r.height / 2, 0), vh - 1));
    if (hit && !el.contains(hit) && !hit.contains(el) && hit.closest('.lu-tray, .lu-toasts, .rp-toast'))
      out.push(el.tagName + '#' + el.id + ' "' + (el.textContent || '').trim().slice(0, 30) + '" under ' + hit.closest('.lu-tray, .lu-toasts, .rp-toast').className);
  }
  return out.slice(0, 10);
}"""

SIZES = [(390, 844), (375, 667)]
THEMES = ["dark", "light"]
LONG_TITLE = "Epidemiology of Extraordinarily Long Realistic Episode Titles and the Consequences Thereof"
LONG_SHOW = "The Absolutely Remarkable Adventures of a Very Long Show Name"


def _phone(page: Page, size, theme) -> None:
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")


DESKTOP = (1440, 900)
ALL_SIZES = [*SIZES, DESKTOP]


def _check(page: Page, what: str) -> None:
    assert {what: page.evaluate(SQUEEZED_OR_WIDE)} == {what: []}


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
def test_review_page_text_is_not_squeezed_and_the_tray_does_not_cover_it(
    authed_page: Page, app_url: str, size, theme
) -> None:
    page = authed_page
    _phone(page, size, theme)
    _serve_score(page, _score(episodes=240))
    open_page(page, app_url, automatic=three_automatic())
    page.locator("#apAccuracy").wait_for()
    page.locator(".ap-show").first.wait_for()
    page.locator("#apSent .ap-sent-row").first.wait_for()
    shots = os.environ.get("MPG_UX_SCREENSHOTS_DIR")
    if shots:
        page.locator("#apAccuracy").screenshot(path=f"{shots}/accuracy-{size[0]}-{theme}.png")
        page.screenshot(path=f"{shots}/review-{size[0]}-{theme}.png", full_page=True)
    _check(page, "review")
    if size != DESKTOP:
        # On a phone the Recent changes tray sits after the list, never over it: everything the page opens with is clear.
        assert page.evaluate(HIDDEN_BY_A_TRAY) == []
        tray, last = page.locator("#apSent").bounding_box(), page.locator("#apAccuracy").bounding_box()
        assert tray is not None and last is not None and tray["y"] >= last["y"] + last["height"] - 1


@pytest.mark.parametrize("size", SIZES)
def test_a_send_result_and_its_undo_scroll_into_view_on_a_phone(authed_page: Page, app_url: str, size) -> None:
    page = authed_page
    _phone(page, size, "light")
    open_page(page, app_url)
    open_season(page)
    page.get_by_role("button", name="Approve & send 3 high-confidence skips").click()
    undo = page.locator("#apSent").get_by_role("button", name="Undo")
    undo.wait_for()
    page.wait_for_timeout(400)
    box, nav = undo.bounding_box(), page.locator(".rp-main-nav").bounding_box()
    assert box is not None and nav is not None
    assert 0 <= box["y"] and box["y"] + box["height"] <= nav["y"] + 1  # on screen, above the bottom bar


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
def test_season_review_card_and_adjust_timings_with_long_titles(
    authed_page: Page, app_url: str, size, theme, monkeypatch
) -> None:
    page = authed_page
    monkeypatch.setitem(_approvals_api.EPISODES, "v203", ("Community", 2, 3, LONG_TITLE))
    monkeypatch.setitem(_approvals_api.EPISODES, "v204", ("Community", 2, 4, LONG_TITLE + " Part Two"))
    _phone(page, size, theme)
    open_page(page, app_url, automatic=three_automatic())
    page.locator(".ap-show").first.wait_for()
    open_season(page)
    _check(page, "season")
    if size != DESKTOP:
        assert page.evaluate(HIDDEN_BY_A_TRAY) == []
    page.go_back()
    start_review(page)
    _check(page, "card")  # the review card shows both edge clips
    expect(page.locator(".ap-card .lu-clip-play").first).to_be_visible()
    page.keyboard.press("a")
    expect(page.get_by_role("button", name="Skip starts: 0.5 seconds later")).to_be_visible()
    _check(page, "adjust timings")
    handle = page.get_by_role("button", name="Skip starts: 0.5 seconds later")
    handle.scroll_into_view_if_needed()
    box, bar = handle.bounding_box(), page.locator(".ap-choose").bounding_box()
    assert box is not None and bar is not None
    assert box["y"] + box["height"] <= bar["y"] + 1 or box["y"] >= bar["y"] + bar["height"] - 1  # not under the bar


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
def test_correction_card_is_not_squeezed(authed_page: Page, app_url: str, size, theme, monkeypatch) -> None:
    page = authed_page
    monkeypatch.setitem(_approvals_api.EPISODES, "v203", ("Community", 2, 3, LONG_TITLE))
    _phone(page, size, theme)
    open_page(page, app_url, spans=correction_spans())
    open_season(page)
    page.get_by_role("link", name="Review 2 skips", exact=True).click()
    expect(page.locator(".ap-card")).to_contain_text("Reprise thinks this approved skip is off")
    _check(page, "correction")
    page.keyboard.press("a")
    expect(page.get_by_role("button", name="Skip starts: 0.5 seconds later")).to_be_visible()
    _check(page, "correction adjust timings")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
def test_library_with_long_titles_is_not_squeezed(authed_page: Page, app_url: str, size, theme) -> None:
    page = authed_page
    _phone(page, size, theme)
    api = RepriseApi(page)
    for item in api.items:
        item["title"], item["show_title"] = LONG_TITLE, LONG_SHOW
    page.goto(f"{app_url}/reprise")
    expect(page.locator(".rp-episode-open").first).to_be_visible()
    _check(page, "library list")
    if size != DESKTOP:
        assert page.evaluate(HIDDEN_BY_A_TRAY) == []
    for row, what in ((0, "episode result"), (3, "episode not analyzed yet")):
        page.locator(".rp-episode-open").nth(row).click()
        expect(page.locator("#rpReview")).to_be_visible()
        page.wait_for_timeout(300)
        _check(page, what)
        if row == 0:
            page.locator("#rpEditRanges > summary").click()
            page.locator("#rpSetSkip").click()
            expect(page.locator("#rpSpanForm")).to_be_visible()
            _check(page, "set a skip exactly")
        page.locator("#rpEpisodeBack").click()


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
@pytest.mark.parametrize(
    "route",
    [
        "",
        "logs",
        "webhook-activity",
        "automation",
        "settings",
        "servers",
        "reprise",
        "reprise/report",
        "reprise/sharing",
    ],
)
def test_other_pages_are_not_squeezed_on_a_phone(authed_page: Page, app_url: str, route, size, theme) -> None:
    page = authed_page
    _phone(page, size, theme)
    page.goto(f"{app_url}/{route}")
    page.wait_for_load_state("load")
    page.wait_for_timeout(1000)
    _check(page, route)
    if size != DESKTOP and route != "logs":
        assert page.evaluate(HIDDEN_BY_A_TRAY) == []


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
def test_sign_in_pages_are_not_squeezed(page: Page, app_url: str, session_cookie: dict, size, theme) -> None:
    _phone(page, size, theme)
    page.goto(f"{app_url}/login")
    _check(page, "login")
    page.locator("#username").fill(E2E_USERNAME)
    page.locator("#password").fill("not-the-password")
    page.locator('button[type="submit"]').click()
    expect(page.locator(".rp-message.error")).to_be_visible()
    page.get_by_text("Forgot your password?").click()
    page.wait_for_timeout(300)
    _check(page, "login error and forgot-password help")


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("size", ALL_SIZES)
def test_a_new_install_welcome_setup_guide_and_wizard_are_not_squeezed(page: Page, tmp_path, size, theme) -> None:
    copies = Copies()
    try:
        url = copies.start(tmp_path)
        _phone(page, size, theme)
        page.goto(f"{url}/welcome")
        _check(page, "welcome")
        _create_account(page, url)
        page.wait_for_url("**/setup-guide")
        expect(page.get_by_role("heading", name="Setup guide")).to_be_visible()
        _check(page, "setup guide")
        page.goto(f"{url}/setup")
        expect(page.get_by_text("Choose your media server")).to_be_visible()
        _check(page, "setup wizard")
    finally:
        copies.stop_all()
