"""The interface's one page, the addresses from before it, and what ``/api/app`` lets the page change."""

import json
import threading
import time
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
        {"id": "2", "name": "TV Shows", "enabled": True, "kind": "episode", "remote_paths": ["/tv"]},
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

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("get", "/api/settings"),
            ("post", "/api/settings"),
            ("post", "/api/setup/skip"),
            ("post", "/api/plex/auth/pin"),
            ("get", "/api/plex/servers"),
            ("get", "/api/servers"),
            ("post", "/api/servers"),
        ],
    )
    def test_an_account_closes_what_the_first_run_opens_even_before_it_is_finished(self, make_app, method, path):
        app = make_app()
        ensure_owner_account()

        assert getattr(app.test_client(), method)(path, json={}).status_code == 401

    @pytest.mark.parametrize(("days", "status"), [(89, 200), (91, 401)])
    def test_a_browser_stays_signed_in_until_it_is_unused_for_90_days(self, app, monkeypatch, days, status):
        from itsdangerous import TimestampSigner

        client = sign_in(app.test_client())
        monkeypatch.setattr(TimestampSigner, "get_timestamp", lambda self: int(time.time()) + days * 86400)

        assert client.get("/api/app/settings").status_code == status


def his_plex(monkeypatch, *, answers_as="machine-1"):
    """Whatever answers at an address says it is ``answers_as``; plex.tv says his one server is ``machine-1``.
    Returns what was asked of the address."""
    from media_preview_generator.web.routes import api_app

    asked = []
    identity = SimpleNamespace(json=lambda: {"MediaContainer": {"machineIdentifier": answers_as}})
    monkeypatch.setattr(
        api_app,
        "requests",
        SimpleNamespace(
            get=lambda url, **kw: asked.append((url, kw)) or identity,
            RequestException=api_app.requests.RequestException,
        ),
    )
    monkeypatch.setattr(api_app, "account_servers", lambda *_: [{"machine_id": "machine-1", "owned": True}])
    return asked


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
            Library(id="2", name="TV Shows", kind="episode", enabled=True, remote_paths=("/tv",)),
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

    def test_tv_libraries_are_found_as_plex_reports_them(self, make_app, saved, monkeypatch):
        from plexapi.library import MovieSection, ShowSection

        from media_preview_generator.servers.plex import PlexServer

        sections = [
            SimpleNamespace(key=1, title="Movies", locations=["/movies"], METADATA_TYPE=MovieSection.METADATA_TYPE),
            SimpleNamespace(key=2, title="TV Shows", locations=["/tv"], METADATA_TYPE=ShowSection.METADATA_TYPE),
        ]
        library = SimpleNamespace(sections=lambda: sections)
        monkeypatch.setattr(PlexServer, "_connect", lambda self: SimpleNamespace(library=library))
        his_plex(monkeypatch)
        client = sign_in(make_app().test_client())
        saved().set("plex_token", "signed-in-at-plex")
        reads(client, monkeypatch)

        answer = client.post("/api/app/plex/connect", json={"url": "http://127.0.0.1:9", "libraries": ["2"]})

        assert answer.status_code == 200, answer.text
        assert {i["name"]: (i["kind"], i["enabled"]) for i in plex_of(saved)["libraries"]} == {
            "Movies": ("movie", False),
            "TV Shows": ("episode", True),
        }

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


def test_every_undo_an_answer_carries_is_accepted_back(owner, tmp_path, monkeypatch):
    from media_preview_generator.reprise import approvals
    from media_preview_generator.reprise.identity import media_version
    from media_preview_generator.reprise.models import PlaybackIdentity

    service = owner.application.extensions["reprise"]
    # The episode counts as readable without a Plex item and path mapping behind it: that check is not what is tested.
    monkeypatch.setattr(service, "_binding_problem", lambda *binding: None)
    path = tmp_path / "episode.mkv"
    path.write_bytes(b"not a real film")
    version = media_version(str(path), 100_000, "1" * 64)
    identity = PlaybackIdentity("machine-1", "5", "5", "5", "/library/parts/5/file.mkv", 15, 100_000, "1")
    service.store.register_media(version, identity, server_id="plex-home", metadata={"library_id": "2"})
    first = approvals.decide(
        service, version.id, 0, "credits", "skip", start_ms=70_000, end_ms=88_000, scene_follows=True
    )
    second = approvals.decide(
        service, version.id, first["revision"], "credits", "skip", start_ms=72_000, end_ms=88_000, scene_follows=True
    )

    answer = owner.post("/api/app/leave/undo", json={"id": version.id, "undo": second["undo"]})

    assert answer.status_code == 200, answer.text
    (span,) = [r for r in service.store.get_result(version.id).ranges if r.review_status == "approved"]
    assert (span.start_ms, span.end_ms) == (70_000, 88_000)


class TestPlexSettings:
    def test_a_library_switched_on_leaves_the_rest_of_the_server_as_it_was(self, owner, saved):
        before = plex_of(saved)

        answer = owner.patch("/api/app/settings", json={"plex": {"libraries": {"1": True}}})

        assert answer.status_code == 200, answer.text
        after = plex_of(saved)
        assert {i["id"]: i["enabled"] for i in after["libraries"]} == {"1": True, "2": True}
        assert after["auth"] == before["auth"] and after["output"] == before["output"]
        assert after["path_mappings"] == before["path_mappings"]

    @pytest.mark.parametrize("at_plex", ["/tv", "/television"])
    def test_a_folder_changed_here_keeps_what_was_saved_beside_it(self, owner, saved, tmp_path, at_plex):
        (row,) = owner.get("/api/app/settings").get_json()["plex"]["folders"]

        changed = {**row, "plex": at_plex, "here": str(tmp_path)}
        answer = owner.patch("/api/app/settings", json={"plex": {"folders": [changed]}})

        assert answer.status_code == 200, answer.text
        (pair,) = plex_of(saved)["path_mappings"]
        assert (pair["plex_prefix"], pair["local_prefix"]) == (at_plex, str(tmp_path))
        assert pair["webhook_prefixes"] == ["/downloads"]

    def test_folders_changed_on_another_page_are_not_put_back(self, owner, saved, tmp_path):
        were = owner.get("/api/app/settings").get_json()["plex"]["folders"]

        def save(**row):
            change = {"folders": [{**were[0], "here": str(tmp_path), **row}], "were": were}
            return owner.patch("/api/app/settings", json={"plex": change})

        assert save(plex="/television").status_code == 200
        late = save()

        assert late.status_code == 400
        assert late.get_json()["message"] == "The folders were changed somewhere else. Open this page again."
        (pair,) = plex_of(saved)["path_mappings"]
        assert (pair["plex_prefix"], pair["webhook_prefixes"]) == ("/television", ["/downloads"])

    def test_two_rows_for_one_plex_folder_are_each_kept(self, make_app, saved, tmp_path):
        pairs = []
        for name in ("a", "b"):
            (tmp_path / name).mkdir()
            here = str(tmp_path / name)
            pairs.append({"plex_prefix": "/tv", "local_prefix": here, "webhook_prefixes": [f"/from-{name}"]})
        client = sign_in(make_app(setup_complete=True, media_servers=[{**PLEX, "path_mappings": pairs}]).test_client())
        rows = client.get("/api/app/settings").get_json()["plex"]["folders"]
        before = plex_of(saved)["path_mappings"]

        assert client.patch("/api/app/settings", json={"plex": {"folders": rows}}).status_code == 200

        assert plex_of(saved)["path_mappings"] == before
        assert [p["webhook_prefixes"] for p in before] == [["/from-a"], ["/from-b"]]

    def test_a_library_saved_without_its_switch_is_on_and_is_left_as_it_is(self, make_app, saved):
        unsaid = {k: v for k, v in PLEX["libraries"][0].items() if k != "enabled"}
        plex = {**PLEX, "libraries": [unsaid, PLEX["libraries"][1]]}
        client = sign_in(make_app(setup_complete=True, media_servers=[plex]).test_client())
        before = plex_of(saved)["libraries"][0]

        shown = client.get("/api/app/settings").get_json()["plex"]["libraries"]
        assert client.patch("/api/app/settings", json={"plex": {"libraries": {"1": True}}}).status_code == 200

        assert [item["on"] for item in shown] == [True, False]
        assert plex_of(saved)["libraries"][0] == before

    def test_two_libraries_switched_at_once_both_stick(self, app, saved, monkeypatch):
        from media_preview_generator.web.routes import api_servers

        together, mine = threading.Barrier(2, timeout=30), threading.local()
        validate = api_servers._validate_server_payload

        def meet(*args, **kwargs):
            if not getattr(mine, "met", False):
                mine.met = True
                together.wait()  # both have read the settings before either saves
            return validate(*args, **kwargs)

        monkeypatch.setattr(api_servers, "_validate_server_payload", meet)
        ensure_owner_account()
        answers = []

        def switch(library, on):
            client = sign_in(app.test_client())
            change = {"plex": {"libraries": {library: on}}}
            answers.append(client.patch("/api/app/settings", json=change).status_code)

        threads = [threading.Thread(target=switch, args=args) for args in (("1", True), ("2", False))]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(60)

        assert answers == [200, 200]
        assert {i["id"]: i["enabled"] for i in plex_of(saved)["libraries"]} == {"1": True, "2": False}

    def test_signing_in_at_plex_again_replaces_the_saved_sign_in(self, owner, saved):
        saved().set("plex_token", "signed-in-again")  # what the sign-in at plex.tv saves

        answer = owner.post("/api/app/plex/renew")

        assert answer.status_code == 200, answer.text
        assert plex_of(saved)["auth"]["token"] == "signed-in-again"
        assert "signed-in-again" not in answer.text + owner.get("/api/app/settings").text

    @pytest.mark.parametrize(
        ("method", "path", "body"),
        [
            ("post", "/api/app/plex/connect", {"url": "http://elsewhere:32400", "libraries": ["2"]}),
            ("patch", "/api/app/settings", {"plex": {"url": "http://elsewhere:32400"}}),
        ],
    )
    def test_the_sign_in_goes_to_no_server_but_his_own(self, owner, saved, monkeypatch, method, path, body):
        asked = his_plex(monkeypatch, answers_as="somebody-elses")
        before = plex_of(saved)

        answer = getattr(owner, method)(path, json=body)

        assert answer.status_code == 400
        assert answer.get_json()["message"] == "That is not one of your Plex servers."
        ((url, sent),) = asked
        assert url == "http://elsewhere:32400/identity" and "plex-secret-token" not in str(sent)
        assert plex_of(saved) == before

    def test_the_connected_plex_can_move_while_plex_tv_is_away(self, owner, saved, monkeypatch):
        from media_preview_generator.web.routes import api_app

        his_plex(monkeypatch)

        def away(*_):
            raise api_app.requests.RequestException

        monkeypatch.setattr(api_app, "account_servers", away)

        answer = owner.patch("/api/app/settings", json={"plex": {"url": "http://new-home:32400"}})

        assert answer.status_code == 200, answer.text
        assert plex_of(saved)["url"] == "http://new-home:32400"

    def test_a_check_that_holds_sends_back_while_it_watches_can_be_switched_off_and_on(self, owner):
        def shown():
            return {a["name"]: a["on"] for a in owner.get("/api/app/settings/expert").get_json()["abilities"]}

        assert shown()["talk_inside"] is True
        for on in (False, True):
            assert owner.post("/api/reprise/abilities", json={"name": "talk_inside", "on": on}).status_code == 200
            assert shown()["talk_inside"] is on

    def test_the_route_for_emby_and_jellyfin_cannot_move_plex(self, owner, saved):
        answer = owner.patch("/api/app/extras/servers/plex-home", json={"url": "http://elsewhere:32400"})

        assert answer.status_code == 404
        assert plex_of(saved)["url"] == PLEX["url"]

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
