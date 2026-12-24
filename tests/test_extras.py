"""The five things beside skips: what each choice on its page changes where the work reads it."""

import threading
import time

import pytest

from tests.auth_helpers import sign_in
from tests.test_pages import PLEX, app, make_app, owner, plex_of, saved  # noqa: F401

ALL_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
JELLYFIN = {
    "id": "jf",
    "type": "jellyfin",
    "name": "Attic",
    "enabled": True,
    "url": "http://127.0.0.1:9",
    "auth": {"method": "password", "access_token": "attic-secret", "user_id": "u1"},
    "libraries": [{"id": "9", "name": "Films", "enabled": True, "kind": "movie", "remote_paths": ["/films"]}],
}


@pytest.fixture
def plex(tmp_path):
    return {**PLEX, "output": {**PLEX["output"], "plex_config_folder": str(tmp_path), "preview_thumbnails": False}}


@pytest.fixture
def client(make_app, plex, monkeypatch):  # noqa: F811
    monkeypatch.setattr("media_preview_generator.web.scheduler._schedule_manager", None)
    return sign_in(
        make_app(setup_complete=True, webhook_secret="hook-secret-123456", media_servers=[plex, JELLYFIN]).test_client()
    )


def took(answer):
    assert answer.status_code == 200, answer.text
    return answer.get_json()


class TestPreviewPictures:
    def test_the_switch_is_what_the_scanner_asks_and_leaves_the_folder_alone(self, client, saved, tmp_path):  # noqa: F811
        state = took(client.patch("/api/app/extras", json={"previews": {"servers": {"plex-home": True}}}))

        assert plex_of(saved)["output"]["preview_thumbnails"] is True
        assert plex_of(saved)["output"]["plex_config_folder"] == str(tmp_path)
        assert {s["id"]: s["on"] for s in state["previews"]["servers"]} == {"plex-home": True, "jf": True}

    def test_the_time_between_pictures_reaches_every_server(self, client, saved):  # noqa: F811
        took(client.patch("/api/app/extras", json={"previews": {"every": 5}}))

        assert saved().get("thumbnail_interval") == 5
        assert [s["output"]["frame_interval"] for s in saved().get("media_servers")] == [5, 5]

    def test_size_colours_and_chapters_are_saved_where_they_are_read(self, client, saved):  # noqa: F811
        state = took(
            client.patch("/api/app/extras", json={"previews": {"quality": 2, "hdr": "mobius", "chapters": True}})
        )

        assert (saved().get("thumbnail_quality"), saved().get("tonemap_algorithm")) == (2, "mobius")
        assert plex_of(saved)["output"]["chapter_thumbnails"] is True
        assert (state["previews"]["quality"], state["previews"]["hdr"], state["previews"]["chapters"]) == (
            2,
            "mobius",
            True,
        )

    @pytest.mark.parametrize("change", [{"every": 0}, {"quality": 11}, {"every": True}, {"hdr": "vivid"}])
    def test_a_senseless_value_is_refused(self, client, saved, change):  # noqa: F811
        before = client.get("/api/app/extras").get_json()

        assert client.patch("/api/app/extras", json={"previews": change}).status_code == 400
        assert client.get("/api/app/extras").get_json() == before

    def test_making_them_now_covers_the_libraries_that_are_on_and_only_once(self, client, monkeypatch):
        from media_preview_generator.web.jobs import get_job_manager
        from media_preview_generator.web.routes import api_jobs

        monkeypatch.setattr(api_jobs, "_start_job_async", lambda *_: None)
        took(client.patch("/api/app/extras", json={"previews": {"servers": {"plex-home": True}}}))

        took(client.post("/api/app/extras/make", json={"what": "previews"}))
        again = client.post("/api/app/extras/make", json={"what": "previews"})

        (job,) = [j for j in get_job_manager().get_all_jobs() if j.kind == "previews"]
        assert job.config["libraries"] == [
            {"server_id": "plex-home", "library_id": "2"},
            {"server_id": "jf", "library_id": "9"},
        ]
        assert again.status_code == 400
        assert client.get("/api/app/activity").get_json()["now"]["besides"][0]["name"] == "Preview pictures"


class TestLoudness:
    def test_it_is_off_until_switched_on_and_then_covers_the_libraries_picked(self, client, saved):  # noqa: F811
        from media_preview_generator.loudness.settings import library_chosen, load_server_loudness
        from media_preview_generator.servers.registry import server_config_from_dict

        assert client.get("/api/app/extras").get_json()["loudness"]["on"] is False
        assert client.post("/api/app/extras/make", json={"what": "loudness"}).status_code == 400
        took(client.patch("/api/app/extras", json={"loudness": {"on": True}}))
        took(client.patch("/api/app/extras", json={"loudness": {"libraries": {"1": False}}}))

        kept = load_server_loudness(server_config_from_dict(plex_of(saved)))
        assert kept.enabled is True
        assert library_chosen(kept, library_id="2", kind="show") and not library_chosen(
            kept, library_id="1", kind="movie"
        )


class TestScans:
    def test_a_new_one_runs_every_night_until_it_is_changed_and_removed(self, client):
        from media_preview_generator.web.scheduler import get_schedule_manager

        (scan,) = took(client.post("/api/app/extras/scans", json={"previews": True}))["scans"]
        assert (scan["time"], scan["days"], scan["on"], scan["own"]) == ("02:00", ALL_DAYS, True, None)
        at = f"/api/app/extras/scans/{scan['id']}"

        took(client.patch(at, json={"time": "03:30", "days": ["sun", "sat"]}))
        took(client.patch(at, json={"new_only": True, "loudness": True}))
        took(client.patch(at, json={"stop": "06:00"}))
        took(client.patch(at, json={"on": False}))

        (kept,) = get_schedule_manager().get_all_schedules()
        assert kept["trigger_value"] == "30 3 * * sat,sun"
        assert (kept["config"]["job_kinds"], kept["config"]["job_type"]) == (["previews", "loudness"], "recently_added")
        assert (kept["stop_time"], kept["enabled"]) == ("06:00", False)
        assert client.patch(at, json={"previews": False, "loudness": False}).status_code == 400
        assert took(client.delete(at))["scans"] == []
        assert client.patch(at, json={"on": True}).status_code == 404

    def test_two_changes_to_one_scan_at_the_same_moment_both_stick(self, client, monkeypatch):
        from media_preview_generator.web.routes import api_extras
        from media_preview_generator.web.scheduler import get_schedule_manager

        (scan,) = took(client.post("/api/app/extras/scans", json={"previews": True}))["scans"]
        manager = get_schedule_manager()
        read = manager.get_schedule

        def slow(schedule_id):
            found = read(schedule_id)
            time.sleep(0.2)  # long enough for the other change to read the same state, were it let in
            return found

        monkeypatch.setattr(manager, "get_schedule", slow)
        changes = [
            threading.Thread(target=api_extras._save_scan, args=(change, scan["id"]))
            for change in ({"on": False}, {"stop": "06:00"})
        ]
        for change in changes:
            change.start()
        for change in changes:
            change.join()

        kept = read(scan["id"])
        assert (kept["enabled"], kept["stop_time"]) == (False, "06:00")

    def test_a_scripts_own_timetable_stays_until_a_time_is_picked(self, client):
        from media_preview_generator.web.scheduler import get_schedule_manager

        get_schedule_manager().create_schedule(
            name="Script", interval_minutes=90, library_ids=["2"], server_id="plex-home"
        )
        (scan,) = client.get("/api/app/extras").get_json()["scans"]
        assert (scan["own"], scan["time"]) == ("every 90 minutes", None)

        took(client.patch(f"/api/app/extras/scans/{scan['id']}", json={"new_only": True}))

        (kept,) = get_schedule_manager().get_all_schedules()
        assert (kept["trigger_value"], kept["library_ids"], kept["name"]) == ("90", ["2"], "Script")

    def test_only_new_ones_looks_back_over_the_longest_wait_between_two_runs(self, client):
        from media_preview_generator.web.scheduler import get_schedule_manager

        def looks_back():
            (kept,) = get_schedule_manager().get_all_schedules()
            return kept["config"].get("lookback_hours")

        (scan,) = took(client.post("/api/app/extras/scans", json={"previews": True, "new_only": True}))["scans"]
        assert looks_back() == 25  # every night, and an hour for a late start

        took(client.patch(f"/api/app/extras/scans/{scan['id']}", json={"days": ["sun"]}))

        assert looks_back() == 169

    def test_a_look_back_a_script_chose_stays(self, client):
        from media_preview_generator.web.scheduler import get_schedule_manager

        get_schedule_manager().create_schedule(
            name="Script",
            cron_expression="0 2 * * *",
            config={"job_type": "recently_added", "job_kinds": ["previews"], "lookback_hours": 6},
        )
        (scan,) = client.get("/api/app/extras").get_json()["scans"]

        took(client.patch(f"/api/app/extras/scans/{scan['id']}", json={"days": ["sun"]}))

        (kept,) = get_schedule_manager().get_all_schedules()
        assert kept["config"]["lookback_hours"] == 6


class TestHelpers:
    KEY = "helper-key-0123456789abcdef"

    @pytest.fixture
    def helper(self, client, monkeypatch):
        from media_preview_generator.web.routes import api_nodes

        info = {"node": {"id": "n1", "name": "Basement", "version": "6", "roles": ["worker"]}, "worker": {"gpus": []}}
        monkeypatch.setattr(api_nodes, "_probe", lambda url, key: {"ok": True, "info": info})
        monkeypatch.setattr(api_nodes, "_probed_uid", lambda *_: "uid-1")
        answer = took(client.post("/api/app/extras/helpers", json={"url": "http://127.0.0.1:9", "key": self.KEY}))
        assert self.KEY not in str(answer)
        return answer["helpers"][0]

    def test_adding_one_gives_it_work_and_this_machine_keeps_its_own_number(self, client, helper, saved):  # noqa: F811
        assert (helper["name"], helper["files"], helper["on"]) == ("Basement", 1, True)
        took(client.patch(f"/api/app/extras/helpers/{helper['id']}", json={"files": 3}))

        (member,) = [m for g in saved().worker_groups for m in g["members"] if m.get("node") == helper["id"]]
        assert (member["count"], member["resource"]) == (3, "cpu")
        assert client.get("/api/app/settings/expert").status_code == 200

    def test_removing_it_takes_its_work_away_too(self, client, helper, saved):  # noqa: F811
        assert took(client.delete(f"/api/app/extras/helpers/{helper['id']}"))["helpers"] == []
        assert saved().nodes == [] and "node" not in str(saved().worker_groups)

    def test_one_a_plex_writes_through_is_not_removed_and_keeps_its_work(self, client, helper, saved):  # noqa: F811
        writes = {"plex": {"agent": {"enabled": True, "node_id": helper["id"]}}}
        spare = {**PLEX, "id": "spare", "name": "Spare", "enabled": False, "markers": writes}
        saved().set("media_servers", [*saved().get("media_servers"), spare])
        before = saved().worker_groups

        answer = client.delete(f"/api/app/extras/helpers/{helper['id']}")

        assert answer.status_code == 400
        assert saved().worker_groups == before and [n["id"] for n in saved().nodes] == [helper["id"]]

    def test_a_machine_that_does_not_answer_is_not_added(self, client, monkeypatch):
        from media_preview_generator.web.routes import api_nodes

        monkeypatch.setattr(
            api_nodes, "_probe", lambda *_: {"ok": False, "error": {"message": "Nothing answers there."}}
        )
        answer = client.post("/api/app/extras/helpers", json={"url": "http://127.0.0.1:9", "key": self.KEY})

        assert (answer.status_code, answer.get_json()["message"]) == (400, "Nothing answers there.")
        assert client.get("/api/app/extras").get_json()["helpers"] == []


class TestEmbyAndJellyfin:
    def test_signing_in_adds_the_server_and_never_shows_its_key(self, owner, saved, monkeypatch):  # noqa: F811
        from types import SimpleNamespace

        from media_preview_generator.servers import emby_auth

        found = SimpleNamespace(
            ok=True, access_token="emby-secret", user_id="u", server_id="e1", server_name="Den", message=""
        )
        asked = {}
        monkeypatch.setattr(emby_auth, "authenticate_emby_with_password", lambda **kw: asked.update(kw) or found)
        body = {"type": "emby", "url": "http://127.0.0.1:9/", "username": "nphil", "password": "pw"}

        answer = took(owner.post("/api/app/extras/servers", json=body))

        assert asked["base_url"] == "http://127.0.0.1:9" and asked["password"] == "pw"
        entry = saved().get("media_servers")[1]
        assert (entry["name"], entry["auth"]["access_token"]) == ("Den", "emby-secret")
        assert "emby-secret" not in str(answer) and answer["others"][0]["name"] == "Den"
        assert owner.post("/api/app/extras/servers", json=body).get_json()["message"] == "That server is already here."

    def test_every_choice_on_its_page_is_kept(self, client, saved, tmp_path):  # noqa: F811
        at = "/api/app/extras/servers/jf"
        took(client.patch(at, json={"libraries": {"9": False}}))
        took(client.patch(at, json={"folders": [{"plex": "/films", "here": str(tmp_path)}]}))
        took(client.patch(at, json={"url": "http://127.0.0.1:10"}))
        took(client.patch(at, json={"on": False}))

        kept = saved().get("media_servers")[1]
        assert (kept["libraries"][0]["enabled"], kept["enabled"], kept["url"]) == (False, False, "http://127.0.0.1:10")
        assert kept["path_mappings"][0]["local_prefix"] == str(tmp_path)
        assert kept["auth"]["access_token"] == "attic-secret"


class TestProblems:
    def test_a_failed_run_is_named_and_only_its_notice_goes_once_seen(self, client):
        from media_preview_generator.web.jobs import get_job_manager

        jobs = get_job_manager()
        job = jobs.create_job(library_name="Preview pictures", config={})
        jobs.start_job(job.id)
        jobs.complete_job(job.id, error="Plex did not answer")

        (problem,) = client.get("/api/app/activity").get_json()["problems"]
        assert (problem["title"], problem["text"]) == ("Preview pictures stopped", "Plex did not answer")
        assert client.post("/api/app/settle", json={"id": problem["id"]}).status_code == 200
        assert client.get("/api/app/activity").get_json()["problems"] == []
        assert jobs.get_job(job.id).error == "Plex did not answer"


def test_a_stranger_reads_and_changes_nothing(app):  # noqa: F811
    stranger = app.test_client()
    assert stranger.get("/api/app/extras").status_code == 401
    assert stranger.post("/api/app/extras/make", json={"what": "previews"}).status_code == 401
