"""The built interface in a real browser on a real app: what is changed on a page is kept, and nothing else moves."""

import json
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from scripts.plex_db_node_fixture import build
from tests.e2e.conftest import (
    _build_fake_ffmpeg_path,
    _capture_session_cookie,
    _seed_settings_complete,
    _start_app,
    get_free_port,
)

pytestmark = pytest.mark.e2e

PAGES = [
    "/settings/skips",
    "/settings/plex",
    "/settings/plex?part=sources",
    "/settings/times",
    "/settings/alerts",
    "/settings/expert?part=limits",
    "/settings/expert?part=abilities",
    "/settings/previews",
    "/settings/loudness",
]
READS = ["/api/app/settings", "/api/app/settings/expert", "/api/quiet-hours", "/api/app/extras"]
QUIET = {"enabled": False, "day_basis": "start", "windows": [{"start": "22:00", "end": "07:00", "days": ["mon"]}]}
LIBRARIES = [
    {"id": "1", "name": "Shows", "enabled": True, "kind": "show", "remote_paths": ["/tv"]},
    {"id": "2", "name": "Films", "enabled": True, "kind": "movie", "remote_paths": ["/films"]},
]


def _server(kind, folder):
    plex = {"output": {"plex_config_folder": folder, "preview_thumbnails": True}, "loudness": {"enabled": True}}
    return {
        "id": kind,
        "type": kind,
        "name": kind.title(),
        "enabled": True,
        "url": "http://127.0.0.1:1",
        "server_identity": "fixture-machine" if kind == "plex" else "attic",
        "auth": {"token": "pretend", "access_token": "pretend"},
        "libraries": LIBRARIES,
        **(plex if kind == "plex" else {}),
    }


class App:
    """One running app, signed in, with its settings file."""

    def __init__(self, url, config, page):
        self.url, self.config, self.page = url, config, page

    def open(self, path):
        self.page.goto(self.url + path)
        expect(self.page.locator("[aria-label=Loading]")).to_have_count(0)
        expect(self.page.locator("main, .door").first).to_be_visible()

    def kept(self):
        """Everything the settings pages read, without what changes by itself."""
        answers = {path: self.page.request.get(self.url + path).json() for path in READS}
        answers["/api/app/settings/expert"].pop("jobs")
        for ability in answers["/api/app/settings/expert"]["abilities"]:
            ability.pop("text")
        for scan in answers["/api/app/extras"]["scans"]:
            scan.pop("next")
        return answers

    def file(self):
        return json.loads((self.config / "settings.json").read_text())


@pytest.fixture
def start(tmp_path, page: Page):
    running = []

    def run(settings=None, *, signed_in=True):
        config = tmp_path / "config"
        if settings is not None:
            _seed_settings_complete(str(config), settings)
        config.mkdir(exist_ok=True)
        port = get_free_port()
        path = _build_fake_ffmpeg_path(str(tmp_path)) + os.pathsep + os.environ.get("PATH", "")
        running.append(_start_app(str(config), port, {"PATH": path}))
        url = f"http://localhost:{port}"
        if signed_in:
            page.context.add_cookies([{**_capture_session_cookie(url), "url": url}])
        page.set_viewport_size({"width": 390, "height": 844})
        return App(url, config, page)

    yield run
    for proc in running:
        proc.kill()
        proc.wait(timeout=5)


@pytest.fixture
def app(start, tmp_path):
    folder = tmp_path / "plex"
    build(folder, "fixture-machine")
    return start({"quiet_hours": QUIET, "media_servers": [_server("plex", str(folder)), _server("jellyfin", "")]})


def _settled(app):
    expect(app.page.locator("[aria-busy=true]")).to_have_count(0)
    assert app.page.locator("[role=alert]").all_inner_texts() == []


def _open_all(app, path):
    app.open(path)
    more = app.page.get_by_role("button", name="More", exact=True)
    if more.count():
        more.click()


@pytest.mark.parametrize("path", PAGES)
def test_every_switch_stays_as_it_was_put_and_changes_only_itself(app, path):
    _open_all(app, path)
    names = [s.strip() for s in app.page.locator("[role=switch]").all_inner_texts()]
    before = app.kept()
    for name in names:
        switch = app.page.get_by_role("switch", name=name, exact=True)
        was = switch.get_attribute("aria-checked")
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "false" if was == "true" else "true")
        _settled(app)
        assert app.kept() != before, name
        _open_all(app, path)
        expect(switch).to_have_attribute("aria-checked", "false" if was == "true" else "true")
        switch.click()
        _settled(app)
        assert app.kept() == before, name
    assert names or path == "/settings/expert?part=limits"


@pytest.mark.parametrize("path", ["/settings/times", "/settings/expert?part=log", "/settings/previews"])
def test_every_choice_stays_as_it_was_picked(app, path):
    _open_all(app, path)
    groups = [g.get_attribute("aria-label") for g in app.page.locator(".opts[role=radiogroup]").all()]
    for name in groups:
        group = app.page.get_by_role("radiogroup", name=name)
        for option in group.get_by_role("radio").all_inner_texts():
            group.get_by_role("radio", name=option, exact=True).click()
            _settled(app)
            _open_all(app, path)
            expect(group.get_by_role("radio", name=option, exact=True)).to_have_attribute("aria-checked", "true")
    assert groups


def test_a_choice_that_is_refused_says_why_and_stays_as_it_was(app):
    app.open("/settings/skips")
    app.page.get_by_role("radio", name="When I say so").click()
    expect(app.page.get_by_role("alert")).to_contain_text("no episodes are in the library yet")
    app.open("/settings/skips")
    expect(app.page.get_by_role("radio", name="Never")).to_have_attribute("aria-checked", "true")


def test_the_numbers_reach_what_reads_them(app):
    _open_all(app, "/settings/previews")
    app.page.get_by_role("button", name=re.compile("More|Higher|Add|Up", re.I)).first.wait_for(timeout=5000)
    step = app.page.locator(".step")
    step.locator("button").last.click()
    expect(step.locator("output")).to_contain_text("6")
    app.page.wait_for_timeout(1200)
    _settled(app)

    assert app.file()["thumbnail_interval"] == 6
    assert [s["output"]["frame_interval"] for s in app.file()["media_servers"]] == [6, 6]


def test_a_scan_is_made_changed_and_removed(app):
    page = app.page
    app.open("/settings/scans")
    page.get_by_role("button", name="Add a scan").click()
    page.get_by_role("button", name="Sunday").click()
    page.get_by_label("Start").fill("03:15")
    page.get_by_label("Start").dispatch_event("change")
    page.get_by_role("radio", name="Only new ones").click()
    _settled(app)
    app.open("/settings/scans")
    (scan,) = app.kept()["/api/app/extras"]["scans"]
    assert (scan["time"], scan["new_only"], len(scan["days"])) == ("03:15", True, 6)

    page.locator(".go").click()
    page.go_back()  # closes the sheet, not the page
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("heading", name="Scheduled scans")).to_be_visible()

    page.locator(".go").click()
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("button", name="Remove this scan").click()
    expect(page.locator(".go")).to_have_count(0)
    assert app.kept()["/api/app/extras"]["scans"] == []


@pytest.mark.parametrize("way", ["escape", "outside", "back", "button"])
def test_a_popup_closes_every_usual_way_and_the_page_stays(app, way):
    page = app.page
    app.open("/settings")
    app.open("/settings/scans")
    page.keyboard.press("Tab")
    page.get_by_role("button", name="Add a scan").press("Enter")
    expect(page.get_by_role("dialog")).to_be_visible()
    assert page.evaluate("document.querySelector('[role=dialog], dialog').contains(document.activeElement)")
    {
        "escape": lambda: page.keyboard.press("Escape"),
        "outside": lambda: page.mouse.click(195, 12),
        "back": page.go_back,
        "button": lambda: page.get_by_role("dialog").get_by_role("button", name="Close").click(),
    }[way]()
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page).to_have_url(re.compile("/settings/scans$"))
    page.go_back()
    expect(page).to_have_url(re.compile("/settings$"))


def test_another_server_is_switched_off_and_removed(app):
    page = app.page
    app.open("/settings/plex?part=others")
    page.locator(".go").click()
    page.get_by_role("switch", name="Films").click()
    _settled(app)
    page.get_by_role("switch", name="On", exact=True).click()
    _settled(app)
    entry = app.file()["media_servers"][1]
    assert (entry["enabled"], [lib["enabled"] for lib in entry["libraries"]]) == (False, [True, False])

    page.get_by_role("switch", name="On", exact=True).click()
    page.get_by_role("button", name="More", exact=True).click()
    page.get_by_role("button", name="Remove this server").click()
    expect(page.locator(".go")).to_have_count(0)
    assert [s["id"] for s in app.file()["media_servers"]] == ["plex"]


def test_a_wrong_sign_in_says_so_and_the_right_one_opens_the_page(start):
    app = start({})
    app.page.context.clear_cookies()
    app.open("/settings/alerts")
    app.page.locator("input").first.fill("e2e-owner")
    app.page.locator("input[type=password]").fill("not-it")
    app.page.keyboard.press("Enter")
    expect(app.page.get_by_role("alert")).to_be_visible()
    app.page.locator("input[type=password]").fill("e2e-owner-password")
    app.page.keyboard.press("Enter")
    expect(app.page.get_by_role("heading", name="Alerts")).to_be_visible()


def test_the_first_run_is_an_account_and_plex_and_can_wait(start):
    app = start(None, signed_in=False)
    page = app.page
    app.open("/")
    page.locator("input:not([type=password])").first.fill("nphil")
    for field in page.locator("input[type=password]").all():
        field.fill("a-long-password")
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", name="Connect Plex")).to_be_visible()
    page.get_by_role("button", name="Later").click()
    expect(page.get_by_role("link", name="Settings")).to_be_visible()
    page.reload()
    expect(page.get_by_role("link", name="Settings")).to_be_visible()
    assert Path(app.config / "settings.json").exists() and app.file()["setup_complete"] is True


def test_the_pages_ask_nothing_of_the_outside_and_log_no_error(app):
    seen, wrong = set(), []
    app.page.on("request", lambda r: seen.add(re.match(r"https?://[^/]+|\w+:", r.url)[0]))
    app.page.on("console", lambda m: m.type == "error" and wrong.append(m.text))
    app.page.on("pageerror", lambda e: wrong.append(str(e)))
    for path in ["/", "/library", "/activity", "/settings", *PAGES, "/settings/scans", "/settings/helpers"]:
        app.open(path)
    assert seen <= {app.url, "data:"} and wrong == []
