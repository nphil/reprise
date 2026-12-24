"""The interface's one page, the addresses from before it, and what ``/api/app`` lets the page change."""

import json
from types import SimpleNamespace

import pytest

from tests.auth_helpers import OWNER_PASSWORD, OWNER_USERNAME, ensure_owner_account, sign_in

PLEX = {
    "id": "plex-home",
    "type": "plex",
    "name": "Home",
    "enabled": True,
    "url": "http://127.0.0.1:9",
    "auth": {"token": "plex-secret-token"},
    "server_identity": "machine-1",
    "libraries": [
        {"id": "2", "name": "TV Shows", "enabled": True, "kind": "show", "remote_paths": ["/tv"]},
        {"id": "1", "name": "Movies", "enabled": False, "kind": "movie", "remote_paths": ["/movies"]},
    ],
    "path_mappings": [{"plex_prefix": "/tv", "local_prefix": "/media/tv", "webhook_prefixes": ["/downloads"]}],
    "output": {"adapter": "plex_bundle", "plex_config_folder": "/plex", "frame_interval": 10},
}


@pytest.fixture
def make_app(tmp_path, monkeypatch):
    from media_preview_generator.web import auth, settings_manager
    from media_preview_generator.web.app import create_app
    from media_preview_generator.web.routes import clear_gpu_cache, limiter

    monkeypatch.setattr(auth, "AUTH_FILE", str(tmp_path / "auth.json"))
    monkeypatch.setattr("media_preview_generator.web.app._prewarm_caches", lambda: None)
    monkeypatch.setattr(limiter, "enabled", False)

    def build(**settings):
        settings_manager.reset_settings_manager()
        clear_gpu_cache()
        (tmp_path / "settings.json").write_text(json.dumps(settings))
        app = create_app(config_dir=str(tmp_path))
        app.config.update(TESTING=True, WTF_CSRF_ENABLED=False)
        return app

    yield build
    settings_manager.reset_settings_manager()


@pytest.fixture
def app(make_app):
    return make_app(setup_complete=True, webhook_secret="hook-secret-123456", media_servers=[PLEX])


@pytest.fixture
def owner(app):
    return sign_in(app.test_client())


@pytest.fixture
def saved():
    """What is in the settings file's manager now: the place the work reads it from."""
    from media_preview_generator.web.settings_manager import get_settings_manager

    return get_settings_manager


def plex_of(saved):
    return saved().get("media_servers")[0]


class TestAddresses:
    @pytest.mark.parametrize("address", ["/", "/library/show/plex-home:9", "/skip/abc", "/activity", "/settings/plex"])
    def test_every_address_opens_the_page_with_a_fresh_token(self, app, address):
        answer = app.test_client().get(address)

        assert answer.status_code == 200
        assert '<meta name="csrf-token"' in answer.text and "__CSRF_TOKEN__" not in answer.text
        assert answer.headers["Cache-Control"] == "no-store"
        assert "script-src 'self'" in answer.headers["Content-Security-Policy"]

    @pytest.mark.parametrize(
        ("old", "new"),
        [
            ("/reprise", "/library"),
            ("/dashboard", "/activity"),
            ("/servers?add=plex", "/settings/plex"),
            ("/logs", "/settings/expert?part=log"),
            ("/webhook-activity", "/settings/expert?part=messages"),
            ("/automation", "/settings/plex?part=sources"),
            ("/schedules", "/settings/scans"),
            ("/nodes", "/settings/helpers"),
            ("/login", "/"),
            ("/welcome", "/"),
        ],
    )
    def test_a_bookmark_from_before_leads_to_where_that_is_now(self, app, old, new):
        answer = app.test_client().get(old)

        assert answer.status_code == 302
        assert answer.headers["Location"] == new

    def test_an_alert_already_on_his_phone_opens_that_question(self, app):
        answer = app.test_client().get("/reprise/approve?show=Dexter&season=1&episode_id=abc123")

        assert answer.status_code == 302
        assert answer.headers["Location"] == "/skip/abc123"

    def test_an_alert_about_a_season_opens_home_where_its_questions_are(self, app):
        assert app.test_client().get("/reprise/approve?show=Dexter&season=1").headers["Location"] == "/"


class TestWhoMayAsk:
    @pytest.mark.parametrize("path", ["home", "library", "show?id=x", "activity", "settings", "settings/expert"])
    def test_a_stranger_and_a_script_get_nothing(self, app, path):
        ensure_owner_account()

        assert app.test_client().get(f"/api/app/{path}").status_code in (401, 403)
        assert app.test_client().get(f"/api/app/{path}", headers={"Authorization": "Bearer x"}).status_code in (
            401,
            403,
        )

    def test_a_stranger_cannot_change_a_setting(self, app, saved):
        ensure_owner_account()

        assert app.test_client().patch("/api/app/settings", json={"alerts": False}).status_code in (401, 403)

    def test_no_answer_holds_a_secret(self, owner):
        for path in ("me", "settings", "settings/expert", "home", "activity"):
            text = owner.get(f"/api/app/{path}").text
            assert "plex-secret-token" not in text and "hook-secret-123456" not in text


def reads(client, monkeypatch):
    """The libraries Reprise is told to read, without reading them."""
    asked = []
    service = client.application.extensions["reprise"]
    monkeypatch.setattr(service, "enqueue_refresh", lambda server, library, *a, **k: asked.append((server, library)))
    return asked


class TestFirstRun:
    @pytest.mark.parametrize("restarted", [False, True])
    def test_connecting_saves_the_server_with_the_libraries_picked_and_ends_the_first_run(
        self, make_app, saved, monkeypatch, restarted
    ):
        from media_preview_generator.servers.base import Library

        # A restart between signing in at Plex and picking the libraries leaves an entry with no address behind.
        client = make_app(**({"plex_token": "signed-in-at-plex"} if restarted else {})).test_client()
        saved().set("plex_token", "signed-in-at-plex")
        assert (
            client.post("/api/app/account", json={"username": OWNER_USERNAME, "password": OWNER_PASSWORD}).status_code
            == 200
        )
        assert client.get("/api/app/me").get_json()["ready"] is False
        listing = [
            Library(id="1", name="Movies", kind="movie", enabled=True, remote_paths=("/movies",)),
            Library(id="2", name="TV Shows", kind="show", enabled=True, remote_paths=("/tv",)),
        ]
        monkeypatch.setattr("media_preview_generator.web.routes.api_app._plex_listing", lambda url: listing)
        read = reads(client, monkeypatch)

        answer = client.post(
            "/api/app/plex/connect", json={"url": "http://127.0.0.1:9", "name": "Home", "libraries": ["2"]}
        )

        assert answer.status_code == 200, answer.text
        entry = plex_of(saved)
        assert read == [(entry["id"], "2")]
        assert entry["url"] == "http://127.0.0.1:9"
        assert entry["auth"]["token"] == "signed-in-at-plex"
        assert {item["id"]: item["enabled"] for item in entry["libraries"]} == {"1": False, "2": True}
        assert client.get("/api/app/me").get_json()["ready"] is True
        # Reprise can't see /tv here, and says so instead of finding nothing later.
        assert any("/tv" in sentence for sentence in answer.get_json()["missing"])

    @pytest.mark.parametrize("restarted", [False, True])
    @pytest.mark.parametrize("shared", [False, True])
    def test_plexs_own_folder_is_used_when_it_is_shared_and_not_needed(
        self, make_app, saved, monkeypatch, tmp_path, shared, restarted
    ):
        from media_preview_generator.reprise import folders
        from media_preview_generator.servers.base import Library

        folder = tmp_path if shared else tmp_path / "gone"
        monkeypatch.setattr(folders, "SUGGESTED_PLEX_FOLDER", str(folder))
        listing = [Library(id="1", name="Movies", kind="movie", enabled=True, remote_paths=("/movies",))]
        monkeypatch.setattr("media_preview_generator.web.routes.api_app._plex_listing", lambda url: listing)
        client = sign_in(make_app(**({"plex_token": "signed-in-at-plex"} if restarted else {})).test_client())
        saved().set("plex_token", "signed-in-at-plex")
        reads(client, monkeypatch)

        answer = client.post("/api/app/plex/connect", json={"url": "http://127.0.0.1:9", "libraries": ["1"]})

        assert answer.status_code == 200, answer.text
        assert plex_of(saved)["output"].get("plex_config_folder", "") == (str(folder) if shared else "")

    def test_no_library_picked_is_refused_and_saves_nothing(self, make_app, saved, monkeypatch):
        client = sign_in(make_app().test_client())
        monkeypatch.setattr("media_preview_generator.web.routes.api_app._plex_listing", lambda url: [])

        answer = client.post("/api/app/plex/connect", json={"url": "http://127.0.0.1:9", "libraries": []})

        assert answer.status_code == 400
        assert answer.get_json()["message"] == "Pick at least one library."
        assert not saved().get("media_servers")

    def test_the_account_can_be_made_once(self, app):
        ensure_owner_account()

        answer = app.test_client().post(
            "/api/app/account", json={"username": "somebody", "password": "a long password"}
        )

        assert answer.status_code == 403


@pytest.fixture
def sends(owner, monkeypatch):
    """The app's service with a Plex it can send to."""
    service = owner.application.extensions["reprise"]
    service.publisher = SimpleNamespace(writes_enabled=True)
    monkeypatch.setattr(service, "set_writes_enabled", lambda on: setattr(service.publisher, "writes_enabled", on))
    return service


class TestSending:
    @pytest.mark.parametrize(
        ("choice", "enabled", "alone"), [("never", False, None), ("ask", True, False), ("auto", True, True)]
    )
    def test_the_one_choice_sets_the_switch_and_all_three_kinds(self, owner, sends, choice, enabled, alone):
        assert owner.patch("/api/app/settings", json={"send": choice}).get_json()["send"] == choice

        settings = sends.autopilot.settings()
        assert sends.publisher.writes_enabled is enabled
        if alone is not None:
            assert [settings[n] for n in ("auto_send", "auto_send_endings", "auto_send_intros")] == [alone] * 3

    def test_a_mix_from_before_there_was_one_choice_is_shown_as_it_is_and_kept(self, owner, sends):
        sends.autopilot.update_settings({"auto_send": True, "auto_send_endings": False, "auto_send_intros": True})

        assert owner.get("/api/app/settings").get_json()["send"] == "some"
        owner.patch("/api/app/settings", json={"alerts": False})

        assert sends.autopilot.settings()["auto_send_endings"] is False


class TestPlexSettings:
    def test_a_library_switched_on_leaves_the_rest_of_the_server_as_it_was(self, owner, saved):
        before = plex_of(saved)

        answer = owner.patch("/api/app/settings", json={"plex": {"libraries": {"1": True}}})

        assert answer.status_code == 200, answer.text
        after = plex_of(saved)
        assert {i["id"]: i["enabled"] for i in after["libraries"]} == {"1": True, "2": True}
        assert after["auth"] == before["auth"] and after["output"] == before["output"]
        assert after["path_mappings"] == before["path_mappings"]

    def test_a_folder_changed_here_keeps_what_was_saved_beside_it(self, owner, saved, tmp_path):
        answer = owner.patch("/api/app/settings", json={"plex": {"folders": [{"plex": "/tv", "here": str(tmp_path)}]}})

        assert answer.status_code == 200, answer.text
        (row,) = plex_of(saved)["path_mappings"]
        assert row["local_prefix"] == str(tmp_path)
        assert row["webhook_prefixes"] == ["/downloads"]

    def test_a_folder_reprise_cannot_see_is_refused_with_its_name(self, owner, saved):
        answer = owner.patch("/api/app/settings", json={"plex": {"folders": [{"plex": "/tv", "here": "/nowhere"}]}})

        assert answer.status_code == 400
        assert answer.get_json()["message"] == "Reprise can't see /nowhere."
        assert plex_of(saved)["path_mappings"][0]["local_prefix"] == "/media/tv"


class TestRefusals:
    @pytest.mark.parametrize(
        "change",
        [
            {},
            {"send": "sometimes"},
            {"watching": "now and then"},
            {"alerts": "yes"},
            {"whole": 1},
            {"workers": 0},
            {"workers": True},
            {"gpu_memory": 5},
            {"introdb_key": 4},
            {"vision": {"password": "x"}},
            {"plex": {"auth": {"token": "stolen"}}},
            {"webhook_secret": "mine now"},
        ],
    )
    def test_a_value_that_makes_no_sense_is_refused_and_changes_nothing(self, owner, saved, change):
        before = owner.get("/api/app/settings").get_json()

        answer = owner.patch("/api/app/settings", json=change)

        assert answer.status_code == 400
        assert answer.get_json()["message"]
        assert owner.get("/api/app/settings").get_json() == before
        assert saved().get("webhook_secret") == "hook-secret-123456"
