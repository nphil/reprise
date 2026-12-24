"""The built interface in a real browser on a real app: what is changed on a page is kept, and nothing else moves."""

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

from media_preview_generator.markers.store import MarkerStore
from media_preview_generator.reprise.identity import media_version
from media_preview_generator.reprise.models import PlaybackIdentity, is_owner_span, scene_follows
from media_preview_generator.reprise.service import _mapping_fingerprint
from media_preview_generator.reprise.store import RepriseStore
from media_preview_generator.servers.registry import ServerRegistry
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


PLEXS_INTRO = {"start_ms": 10_000, "end_ms": 40_000}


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
    more = app.page.locator("button.more")
    if more.count():
        more.click()
        expect(more).to_have_attribute("aria-expanded", "true")


@pytest.mark.parametrize("path", PAGES)
def test_every_switch_stays_as_it_was_put_and_changes_only_itself(app, path):
    _open_all(app, path)
    names = [s.strip() for s in app.page.locator("[role=switch]").all_inner_texts()]
    before = app.kept()
    for name in names:
        _open_all(app, path)  # a switch that hides others leaves them closed when it is on again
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


def test_hours_on_another_clock_than_his_say_so(app):
    said, switch = (
        app.page.get_by_text("Reprise's clock says"),
        app.page.get_by_role("switch", name="Rest at set times"),
    )
    app.open("/settings/times")
    switch.click()
    expect(switch).to_have_attribute("aria-checked", "true")
    _settled(app)
    expect(said).to_have_count(0)
    browser = app.page.context.new_cdp_session(app.page)
    browser.send("Emulation.setTimezoneOverride", {"timezoneId": "Pacific/Kiritimati"})  # no test machine is there
    app.open("/settings/times")
    expect(said).to_be_visible()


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


# ── the skip editor ──────────────────────────────────────────────────────────────────────────────────────────────

DURATION = 1_440_000  # 24 minutes
ADDED_INTRO = (0, 90_000, False)  # what "Add one" puts there
ADDED_CREDITS = (DURATION - 90_000, DURATION, False)


@pytest.fixture
def shows(start, tmp_path):
    """The app with one show Reprise has read: two episodes of season 1, where the second has an intro of Plex's own, and
    one of season 2. Gives the app, the episodes' ids and the store the app keeps its skips in."""
    library, folder, config = tmp_path / "library", tmp_path / "plex", tmp_path / "config"
    library.mkdir()
    config.mkdir()
    build(folder, "fixture-machine")
    server = {**_server("plex", str(folder)), "libraries": [{**LIBRARIES[0], "remote_paths": [str(library)]}]}
    cfg = ServerRegistry.from_settings([server]).get_config("plex")
    store = RepriseStore(MarkerStore(str(config / "markers.db")))
    ids = []
    for key, (season, episode) in enumerate([(1, 1), (1, 2), (2, 1)], 1):
        path = library / f"s{season}e{episode}.mkv"
        path.write_bytes(path.name.encode())
        item = str(key)
        signature = {"audio_streams": [{"plex_id": item, "index": 1}], "start_time_ms": 0, "streams": []}
        version = media_version(str(path), DURATION, json.dumps(signature))
        part = f"/library/parts/{item}/file.mkv"
        identity = PlaybackIdentity("fixture-machine", item, item, item, part, path.stat().st_size, DURATION, item)
        metadata = {
            "library_id": "1",
            "show_key": "show",
            "show_title": "The Show",
            "season": season,
            "episode": episode,
            "title": f"Episode {episode} of season {season}",
            "remote_part_path": str(path),
            "mapping_fingerprint": _mapping_fingerprint(cfg, cfg.libraries[0]),
            "candidates": [{"kind": "intro", "source": "plex", **PLEXS_INTRO}] if key == 2 else [],
        }
        store.register_media(version, identity, server_id="plex", metadata=metadata)
        ids.append(version.id)
    return start({"media_servers": [server]}), ids, store


def _stored(store, version_id):
    """The owner's own skips as the server keeps them: ``{kind: (start, end, a scene follows)}``."""
    result = store.get_result(version_id)
    return {
        r.kind: (r.start_ms, r.end_ms, scene_follows(r))
        for r in (result.ranges if result else ())
        if is_owner_span(r) and r.review_status == "approved"
    }


def _until(page, done):
    """Let the page run until ``done()`` is true: held requests only arrive while Playwright is asked something."""
    for _ in range(250):
        if done():
            return
        page.wait_for_timeout(20)
    raise AssertionError("it never happened")


def _tab(page, kind):
    return page.get_by_role("radio", name=re.compile(f"^{kind}"))


def _key(page, name):
    """A button under the editor."""
    return page.locator("footer.do").get_by_role("button", name=name, exact=True)


def _add(page):
    page.get_by_role("button", name="Add one").click()


def _saved(page):
    expect(page.locator("footer.do .ok")).to_contain_text("Saved")


def _start(page):
    """Where the skip starts, as the long bar says it."""
    return page.locator(".whole").get_by_role("slider", name="Skip starts")


def _elsewhere(app, version_id, **skip):
    """The same episode, changed on another page."""
    token = app.page.locator("meta[name=csrf-token]").get_attribute("content")
    body = {"media_version_id": version_id, **skip}
    answer = app.page.request.post(app.url + "/api/reprise/skips", data=body, headers={"x-csrftoken": token})
    assert answer.ok, answer.text()


def _skip_posts(page):
    """The kinds of the skips the page asks the server to save, in the order asked."""
    posted = []

    def note(request):
        if request.method == "POST" and request.url.endswith("/api/reprise/skips"):
            posted.append(request.post_data_json["kind"])

    page.on("request", note)
    return posted


def test_looking_at_empty_credits_then_saving_the_intro_stores_no_credits(shows):
    app, (first, *_), store = shows
    page = app.page
    posted = _skip_posts(page)
    app.open(f"/skip/{first}?kind=intro")
    _add(page)
    page.locator(".whole").get_by_role("slider", name="Skip starts").press("ArrowRight")
    _tab(page, "Credits").click()
    expect(page.get_by_role("button", name="Add one")).to_be_visible()
    _tab(page, "Intro").click()
    page.locator("footer.do .btn.primary").click()  # whatever the saving button is called
    _until(page, lambda: posted)
    page.wait_for_timeout(700)  # long enough for a second one, were there one

    assert posted == ["intro"]
    _saved(page)
    assert _stored(store, first) == {"intro": (5000, 90_000, False)}


@pytest.mark.parametrize("scene", [False, True], ids=["to-the-end", "a-scene-follows"])
def test_credits_that_stop_seconds_before_the_end_are_saved_as_shown(shows, scene):
    app, (first, *_), store = shows
    page = app.page
    app.open(f"/skip/{first}?kind=credits")
    _add(page)
    end = page.locator(".whole").get_by_role("slider", name="Story goes on")
    if scene:
        page.get_by_role("button", name="A scene follows").click()
        for _ in range(5):
            end.press("ArrowRight")
    else:
        end.press("ArrowLeft")
    expect(end).to_have_attribute("aria-valuenow", str(DURATION - 5000))
    # pull the film under its line, to three seconds before the end of the file
    film = page.locator(".film[aria-label='Story goes on']")
    film.scroll_into_view_if_needed()
    box = film.bounding_box()
    x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    page.mouse.move(x, y)
    page.mouse.down()
    page.mouse.move(x - 2000 * box["height"] / 1080, y)
    page.mouse.up()
    shown = int(end.get_attribute("aria-valuenow"))
    if scene:
        assert DURATION - 5000 < shown < DURATION - 1500
    else:
        expect(page.get_by_text("Skips to the end")).to_be_visible()
        assert shown == DURATION
    _key(page, "Save").click()
    _saved(page)

    assert _stored(store, first) == {"credits": (DURATION - 90_000, shown, scene)}


def test_each_skip_is_saved_on_its_own_while_the_other_is_under_way(shows):
    app, (first, *_), store = shows
    page = app.page
    app.open(f"/skip/{first}?kind=intro")
    for kind in ("Intro", "Credits"):
        _tab(page, kind).click()
        _add(page)
        _key(page, "Save").click()
        _saved(page)
    app.open(f"/skip/{first}?kind=intro")
    held = []
    page.route("**/api/reprise/skips**", lambda route: route.continue_() if held else held.append(route))

    # the intro is taken out, and he has gone to the credits by the time the answer comes
    _key(page, "No intro").click()
    _tab(page, "Credits").click()
    _until(page, lambda: held)
    held[0].continue_()
    _tab(page, "Intro").click()
    expect(page.get_by_role("heading", name="No intro skip here")).to_be_visible()
    _tab(page, "Credits").click()
    expect(page.get_by_text("Skips to the end")).to_be_visible()
    assert _stored(store, first) == {"credits": ADDED_CREDITS}

    # its Undo is slow too: the credits can be changed and saved meanwhile, and are sent once it has answered
    held.clear()
    posted = _skip_posts(page)
    _tab(page, "Intro").click()
    _key(page, "Undo").click()
    _until(page, lambda: held)
    _tab(page, "Credits").click()
    page.get_by_role("button", name="A scene follows").click()
    expect(_key(page, "Save")).to_be_enabled()
    _key(page, "Save").click()
    page.wait_for_timeout(500)
    assert posted == []
    held[0].continue_()
    _saved(page)
    assert _stored(store, first) == {"intro": ADDED_INTRO, "credits": (DURATION - 90_000, DURATION - 30_000, True)}


def test_pictures_that_do_not_come_are_asked_for_again_then_said_to_be_missing(shows):
    app, (_, second, _), store = shows
    page, asked = app.page, []
    page.on("request", lambda r: asked.append(r.url) if "/api/app/edge/" in r.url else None)
    app.open(f"/skip/{second}?kind=intro")  # the file here is no video, so ffmpeg reads nothing from it
    expect(page.get_by_text("No picture")).to_have_count(4, timeout=15_000)
    assert len(asked) == 6
    _start(page).press("ArrowRight")
    _key(page, "Save").click()
    _saved(page)


def test_undo_shows_the_skip_plex_has_of_its_own_again(shows):
    app, (_, second, _), store = shows
    page = app.page
    app.open(f"/skip/{second}?kind=intro")
    expect(_start(page)).to_have_attribute("aria-valuenow", "10000")
    _start(page).press("ArrowRight")
    _key(page, "Save").click()
    _saved(page)
    _key(page, "Undo").click()
    expect(page.locator("footer.do .ok")).to_contain_text("Undone")
    expect(_start(page)).to_have_attribute("aria-valuenow", "10000")
    assert _stored(store, second) == {}


def test_a_skip_changed_on_another_page_is_not_overwritten_unseen(shows):
    app, (first, *_), store = shows
    page = app.page
    app.open(f"/skip/{first}?kind=intro")
    for kind in ("Intro", "Credits"):
        _tab(page, kind).click()
        _add(page)
        _key(page, "Save").click()
        _saved(page)
    app.open(f"/skip/{first}?kind=credits")
    _start(page).press("ArrowLeft")
    theirs = (DURATION - 60_000, DURATION, False)
    _elsewhere(app, first, kind="credits", start_ms=theirs[0], end_ms=theirs[1])

    # the intro was not touched there, so it is saved; the credits were, and he is told before he can replace them
    _tab(page, "Intro").click()
    _start(page).press("ArrowRight")
    _key(page, "Save").click()
    _saved(page)
    _tab(page, "Credits").click()
    _key(page, "Save").click()
    expect(page.locator("footer.do .bad")).to_contain_text("changed somewhere else")
    expect(_start(page)).to_have_attribute("aria-valuenow", str(DURATION - 95_000))
    assert _stored(store, first) == {"intro": (5000, 90_000, False), "credits": theirs}
    _key(page, "Save").click()
    _saved(page)
    assert _stored(store, first)["credits"] == (DURATION - 95_000, DURATION, False)


def test_a_save_that_waits_for_its_turn_keeps_to_what_he_saw(shows):
    app, (first, *_), store = shows
    page = app.page
    app.open(f"/skip/{first}?kind=intro")
    _add(page)
    held = []
    page.route("**/api/reprise/skips", lambda route: route.continue_() if held else held.append(route))
    _key(page, "Save").click()
    _until(page, lambda: held)
    _tab(page, "Credits").click()
    _add(page)
    _key(page, "Save").click()  # waits until the intro is answered
    theirs = (DURATION - 60_000, DURATION - 40_500, True)
    _elsewhere(app, first, kind="credits", start_ms=theirs[0], end_ms=theirs[1], scene_follows=True)
    held[0].continue_()

    expect(page.locator("footer.do .bad")).to_contain_text("changed somewhere else")
    assert _stored(store, first) == {"intro": ADDED_INTRO, "credits": theirs}


def test_credits_that_stop_a_second_before_the_end_for_a_scene_stay_that_way(shows):
    app, (first, *_), store = shows
    page = app.page
    app.open(f"/skip/{first}?kind=credits")
    _elsewhere(app, first, kind="credits", start_ms=DURATION - 90_000, end_ms=DURATION - 1000, scene_follows=True)
    app.open(f"/skip/{first}?kind=credits")
    _start(page).press("ArrowLeft")
    _key(page, "Save").click()
    _saved(page)
    assert _stored(store, first) == {"credits": (DURATION - 95_000, DURATION - 1000, True)}


def test_leaving_with_an_unsaved_skip_asks_first(shows):
    app, (first, *_), store = shows
    page = app.page
    sheet = page.get_by_role("dialog", name="Save this intro?")
    app.open(f"/skip/{first}")
    _add(page)
    page.get_by_role("button", name="Back", exact=True).click()
    expect(sheet).to_be_visible()
    sheet.get_by_role("button", name="Close").click()
    expect(sheet).to_have_count(0)
    expect(_tab(page, "Intro").get_by_label("not saved")).to_be_visible()
    expect(page).to_have_url(re.compile("/skip/"))

    page.go_back()  # the browser's own Back, or the phone's swipe
    sheet.get_by_role("button", name="Don't save").click()
    expect(page).to_have_url(app.url + "/")
    assert _stored(store, first) == {}

    app.open(f"/skip/{first}")
    _add(page)
    page.go_back()
    sheet.get_by_role("button", name="Save", exact=True).click()
    expect(page).to_have_url(app.url + "/")
    assert _stored(store, first) == {"intro": ADDED_INTRO}


def test_two_unsaved_skips_are_asked_about_one_after_the_other(shows):
    app, (first, *_), store = shows
    page = app.page
    app.open(f"/skip/{first}")
    _add(page)
    _tab(page, "Credits").click()
    _add(page)
    page.get_by_role("button", name="Back", exact=True).click()
    for title in ("Save these credits?", "Save this intro?"):
        sheet = page.get_by_role("dialog", name=title)
        expect(sheet).to_be_visible()
        sheet.get_by_role("button", name="Save", exact=True).click()
    expect(page).to_have_url(app.url + "/")
    assert _stored(store, first) == {"intro": ADDED_INTRO, "credits": ADDED_CREDITS}


# ── slow answers ─────────────────────────────────────────────────────────────────────────────────────────────────


def test_going_back_waits_for_a_save_and_going_back_again_does_not(shows):
    app, (first, *_), _store = shows
    page = app.page
    app.open(f"/skip/{first}")
    _add(page)
    page.route("**/api/reprise/skips", lambda route: None)
    _key(page, "Save").click()
    back = page.get_by_role("button", name="Back", exact=True)
    back.click()
    expect(page.get_by_text("Saving, then back")).to_be_visible()
    expect(page).to_have_url(re.compile("/skip/"))
    back.click()
    expect(page).to_have_url(app.url + "/")


def test_half_an_answer_is_no_answer(app):
    page = app.page
    half = {"status": 200, "content_type": "application/json", "body": '{"shows": ['}
    page.route("**/api/app/library", lambda route: route.fulfill(**half))
    page.goto(app.url + "/library")
    expect(page.get_by_text("Reprise did not answer.")).to_be_visible()


def test_a_page_he_has_left_asks_for_nothing_more(app):
    page, asked = app.page, []
    page.clock.install()

    def refuse(route):
        asked.append(route.request.url)
        route.fulfill(status=500, json={"message": "Not now."})

    page.route("**/api/app/library", refuse)
    page.goto(app.url + "/library")
    expect(page.get_by_text("Not now.")).to_be_visible()
    page.clock.run_for(6000)
    _until(page, lambda: len(asked) == 2)  # it tries again while he looks at it
    page.get_by_role("link", name="Activity").click()
    page.clock.run_for(30_000)
    page.wait_for_timeout(300)
    assert len(asked) == 2


def test_a_page_that_gets_no_answer_says_so(app):
    page = app.page
    page.clock.install()
    page.route("**/api/app/library", lambda route: None)
    page.goto(app.url + "/library")
    page.clock.run_for(121_000)
    expect(page.get_by_text("Reprise did not answer.")).to_be_visible()


def test_the_old_season_cannot_be_opened_while_the_new_one_loads(shows):
    app, (*_, later), _store = shows
    page = app.page
    app.open("/library/plex:show")
    rows = page.locator("ul.eps a")
    expect(rows).to_have_count(2)
    held = []
    page.route(re.compile(r"/api/app/show\?.*season=2"), lambda route: held.append(route))
    _tab(page, "Season 2").click()
    _until(page, lambda: held)
    rows.first.click(force=True)
    held[0].continue_()
    expect(rows).to_have_count(1)
    expect(page).to_have_url(re.compile(r"/library/plex(:|%3A)show\?season=2$"))
    rows.first.click()
    expect(page).to_have_url(f"{app.url}/skip/{later}")


def test_a_page_slower_than_its_own_refresh_still_fills(app):
    page = app.page
    held = []
    page.clock.install()
    page.route("**/api/app/extras", lambda route: held.append(route))
    page.goto(app.url + "/settings/helpers")
    _until(page, lambda: held)
    page.clock.run_for(25_000)  # the page asks again every 10 s
    page.wait_for_timeout(300)
    assert len(held) == 1
    held[0].continue_()
    expect(page.get_by_role("button", name="Add a machine")).to_be_visible()


def test_two_switches_flipped_quickly_both_stick(app):
    page = app.page
    app.open("/settings/alerts")
    names = ["When something is wrong", "When there is a question for you"]
    switches = [page.get_by_role("switch", name=name) for name in names]
    wanted = [s.get_attribute("aria-checked") != "true" for s in switches]
    held, passing = [], []

    def hold(route):
        if route.request.method == "PATCH" and not passing:
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/app/settings", hold)
    for switch, on in zip(switches, wanted, strict=True):
        switch.click()
        expect(switch).to_have_attribute("aria-checked", str(on).lower())  # at once
    page.wait_for_timeout(300)
    # the server takes the first now; whatever was sent meanwhile is answered before that answer arrives
    first = held[0].fetch()
    for route in held[1:]:
        route.fulfill(response=route.fetch())
    passing.append(True)
    held[0].fulfill(response=first)
    _settled(app)

    for switch, on in zip(switches, wanted, strict=True):
        expect(switch).to_have_attribute("aria-checked", str(on).lower())
    kept = app.kept()["/api/app/settings"]
    assert [kept["alerts"], kept["phone"]["enabled"]] == wanted


def test_a_number_tapped_just_before_closing_goes_to_the_machine_it_was_tapped_on(app):
    page, sent = app.page, []
    answer = page.request.get(app.url + "/api/app/extras").json()
    machine = {"on": True, "state": "ready", "reason": "", "works": True, "files": 2, "folders": []}
    machine |= {"writes": False, "writing": False}
    answer["helpers"] = [{"id": i, "name": i.title(), "url": f"http://{i}", **machine} for i in ("cellar", "attic")]

    def serve(route):
        if route.request.method != "GET":
            sent.append((route.request.url.rsplit("/", 1)[1], route.request.post_data_json))
        route.fulfill(json=answer)

    page.route("**/api/app/extras**", serve)
    page.clock.install()
    app.open("/settings/helpers")
    page.clock.pause_at(datetime.now() + timedelta(seconds=2))
    page.locator(".go").filter(has_text="Cellar").click()
    page.get_by_role("group", name="Files at once").get_by_role("button", name="More").click()
    page.get_by_role("button", name="Close").click()
    page.locator(".go").filter(has_text="Attic").click()
    expect(page.get_by_role("dialog", name="Attic")).to_be_visible()
    page.clock.run_for(1000)
    _until(page, lambda: sent)
    page.wait_for_timeout(300)

    assert sent == [("cellar", {"files": 3})]


# ── other servers, folders ───────────────────────────────────────────────────────────────────────────────────────


def test_without_plex_the_other_servers_are_still_managed(start):
    app = start({"media_servers": [_server("jellyfin", "")]})
    page = app.page
    app.open("/")
    expect(page.get_by_role("heading", name="Jellyfin is connected")).to_be_visible()
    app.open("/settings/plex")
    _tab(page, "More servers").click()
    page.locator(".go").click()
    page.get_by_role("switch", name="Films").click()
    _settled(app)
    assert [lib["enabled"] for lib in app.file()["media_servers"][0]["libraries"]] == [True, False]


def test_a_folder_pair_goes_back_with_the_row_it_stands_for(app):
    page, sent = app.page, []
    answer = page.request.get(app.url + "/api/app/settings").json()
    answer["plex"]["folders"] = [{"plex": "/tv", "here": "/media/tv", "was": "/old-tv"}]

    def serve(route):
        if route.request.method == "PATCH":
            sent.append(route.request.post_data_json["plex"]["folders"])
        route.fulfill(json=answer)

    page.route("**/api/app/settings", serve)
    app.open("/settings/plex?part=folders")
    page.get_by_label("Here").fill("/mnt/tv")
    page.get_by_label("Here").press("Enter")
    _until(page, lambda: sent)

    assert sent == [[{"plex": "/tv", "here": "/mnt/tv", "was": "/old-tv"}]]
