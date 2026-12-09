"""Phone-width guard: no text squeezed to a sliver (one letter per line) and nothing wider than the screen."""

from __future__ import annotations

import os

import pytest
from playwright.sync_api import Page

from .test_reprise_approve import (
    _complete_setup,
    _score,
    _serve_score,
    open_page,
    open_season,
    start_review,
    three_automatic,
)

pytestmark = pytest.mark.e2e
__all__ = ["_complete_setup"]

SQUEEZED_OR_WIDE = """() => {
  const bad = [];
  const vw = document.documentElement.clientWidth;
  for (const el of document.body.querySelectorAll('*')) {
    const s = getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden' || el.closest('[hidden], .visually-hidden')) continue;
    const r = el.getBoundingClientRect();
    if ((!r.width && !r.height) || (r.width <= 1 && r.height <= 1) || s.clipPath !== 'none') continue;
    const own = Array.from(el.childNodes).filter(n => n.nodeType === 3).map(n => n.textContent).join('').trim();
    const ch = parseFloat(s.fontSize) || 16;
    if (own.length > 3 && r.width < ch * 2 && s.display !== 'inline') bad.push('squeezed: ' + el.tagName + '.' + el.className + ' "' + own.slice(0, 30) + '"');
    const scroller = el.closest('pre, table, .table-responsive, [style*="overflow"]');
    if (r.right > vw + 1 && !scroller && s.position !== 'fixed' && !el.closest('.visually-hidden, .sr-only')) bad.push('wide: ' + el.tagName + '.' + el.className + ' "' + (el.textContent || '').trim().slice(0, 30) + '"');
  }
  if (document.documentElement.scrollWidth > vw + 1) bad.push('page scrolls sideways');
  return bad.slice(0, 10);
}"""


@pytest.mark.parametrize("theme", ["dark", "light"])
@pytest.mark.parametrize("size", [(390, 844), (375, 667)])
def test_review_page_text_is_not_squeezed_on_a_phone(authed_page: Page, app_url: str, size, theme) -> None:
    page = authed_page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
    _serve_score(page, _score(episodes=240))
    open_page(page, app_url, automatic=three_automatic())
    page.locator("#apAccuracy").wait_for()
    page.locator(".ap-show").first.wait_for()
    shots = os.environ.get("MPG_UX_SCREENSHOTS_DIR")
    if shots:
        page.locator("#apAccuracy").screenshot(path=f"{shots}/accuracy-{size[0]}-{theme}.png")
    assert page.evaluate(SQUEEZED_OR_WIDE) == []


@pytest.mark.parametrize("size", [(390, 844), (375, 667)])
def test_season_and_review_card_are_not_squeezed_on_a_phone(authed_page: Page, app_url: str, size) -> None:
    page = authed_page
    page.set_viewport_size({"width": size[0], "height": size[1]})
    open_page(page, app_url, automatic=three_automatic())
    open_season(page)
    assert {"season": page.evaluate(SQUEEZED_OR_WIDE)} == {"season": []}
    page.go_back()
    start_review(page)
    assert {"card": page.evaluate(SQUEEZED_OR_WIDE)} == {"card": []}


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
        "reprise/setup-guide",
    ],
)
def test_other_pages_are_not_squeezed_on_a_phone(authed_page: Page, app_url: str, route) -> None:
    page = authed_page
    page.set_viewport_size({"width": 375, "height": 667})
    page.goto(f"{app_url}/{route}")
    page.wait_for_load_state("load")
    page.wait_for_timeout(1500)
    assert {route: page.evaluate(SQUEEZED_OR_WIDE)} == {route: []}
