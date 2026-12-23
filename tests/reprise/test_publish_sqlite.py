"""Publication regression tests against isolated, real SQLite databases."""

import json
import sqlite3
from dataclasses import replace

import pytest

from media_preview_generator.markers.publishers.plex_db import LocalPlexDb
from media_preview_generator.markers.store import MarkerStore
from media_preview_generator.reprise.admission import admit_references
from media_preview_generator.reprise.identity import media_version
from media_preview_generator.reprise.models import DecisionRange, Evidence, PlaybackIdentity
from media_preview_generator.reprise.publishing import owner_sentence, plex_moved_on, worth_trying_again
from media_preview_generator.reprise.service import RepriseService, _mapping_fingerprint
from media_preview_generator.reprise.store import RepriseStore
from media_preview_generator.reprise.verification_profile import PROFILE_FINGERPRINT, PROFILE_ID
from media_preview_generator.servers.registry import ServerRegistry
from scripts.plex_db_node_fixture import build


def _rows(path):
    with sqlite3.connect(path) as db:
        rows = {
            table: db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
            for table in ("tags", "taggings", "metadata_items", "media_items", "media_parts", "media_streams")
        }
        rows["sqlite_sequence"] = db.execute("SELECT * FROM sqlite_sequence ORDER BY name").fetchall()
        return rows


def _metadata(registry, path, episode=1):
    cfg = registry.get_config("local")
    return {
        "library_id": "1",
        "show_key": "show",
        "season": 1,
        "episode": episode,
        "remote_part_path": str(path),
        "mapping_fingerprint": _mapping_fingerprint(cfg, cfg.libraries[0]),
    }


@pytest.fixture
def case(tmp_path, monkeypatch):
    from media_preview_generator.reprise.publishing import ReprisePublisher

    media = tmp_path / "library" / "episode.mkv"
    media.parent.mkdir()
    media.write_bytes(b"private-media-fixture")
    reference = media.parent / "reference.mkv"
    reference.write_bytes(b"reference-fixture")
    folder = tmp_path / "plex"
    plex = build(folder, "fixture-machine")
    with sqlite3.connect(plex) as db:
        db.execute("INSERT INTO tags (id, tag, tag_type) VALUES (12, '', 12)")
        db.execute(
            "UPDATE media_parts SET file=?, size=?, duration=?, updated_at=? WHERE id=1",
            (str(media), media.stat().st_size, 100000, 101),
        )
        db.execute("UPDATE media_items SET duration=? WHERE id=1", (100000,))
    registry = ServerRegistry.from_settings(
        [
            {
                "id": "local",
                "type": "plex",
                "name": "fixture",
                "enabled": True,
                "url": "http://127.0.0.1:1",
                "auth": {},
                "server_identity": "fixture-machine",
                "output": {"plex_config_folder": str(folder)},
                "libraries": [{"id": "1", "name": "fixture", "enabled": True, "remote_paths": [str(media.parent)]}],
            }
        ]
    )
    marker_path = tmp_path / "markers.db"
    marker = MarkerStore(str(marker_path))
    store = RepriseStore(marker)
    signature = json.dumps({"audio_streams": [{"plex_id": "1", "index": 1}], "start_time_ms": 0, "streams": []})
    version = media_version(str(media), 100000, signature)
    ref_version = media_version(str(reference), 100000, signature)
    identity = PlaybackIdentity(
        "fixture-machine", "1", "1", "1", "/library/parts/1/file.mkv", media.stat().st_size, 100000, "1"
    )
    ref_identity = replace(
        identity,
        rating_key="20",
        media_id="20",
        part_id="20",
        part_key="/library/parts/20/file.mkv",
        part_size_bytes=reference.stat().st_size,
    )
    store.register_media(version, identity, server_id="local", metadata=_metadata(registry, media))
    store.register_media(ref_version, ref_identity, server_id="local", metadata=_metadata(registry, reference, 2))
    [(_, provenance)] = admit_references(version, [ref_version], store)
    evidence = Evidence(
        "match",
        10000,
        20000,
        "audiovisual",
        "match",
        "same",
        "",
        ref_version.id,
        10000,
        20000,
        {
            "checked_audio_stream_ids": ["1"],
            "admission_provenance": provenance,
            "verification_profile": PROFILE_ID,
            "profile_fingerprint": PROFILE_FINGERPRINT,
        },
    )
    proposal = DecisionRange(
        "intro", "intro", "skip", 10000, 20000, "proposed", False, "detector", "same", "", ("match",), ("1",)
    )
    run = store.begin_analysis(version.id, "fixture-job", "fixture-signature")
    result = store.finish_analysis(run, (evidence,), (proposal,), version.id)
    result = store.save_review(
        version.id,
        result.result_revision,
        [{"range_id": "intro", "review_status": "approved", "locked": True}],
        "owner",
    )
    service = RepriseService(store, registry, None)

    def publisher_for(current_store, current_service):
        publisher = ReprisePublisher(current_store, registry, current_service, writes_enabled=True)
        monkeypatch.setattr(publisher, "_database_for", lambda server_id, identity: LocalPlexDb(lambda: str(plex)))
        return publisher

    publisher = publisher_for(store, service)
    yield {
        "plex": plex,
        "marker": marker,
        "marker_path": marker_path,
        "store": store,
        "service": service,
        "publisher": publisher,
        "publisher_for": publisher_for,
        "identity": identity,
        "version": version,
        "result": result,
    }
    if not marker._closed:
        marker.close()


def _prepare(c):
    return c["publisher"].prepare(c["version"].id, c["result"].result_revision, c["identity"], "owner")["id"]


def test_prepare_apply_reopen_undo_restores_every_row(case):
    c = case
    before = _rows(c["plex"])
    change = _prepare(c)
    assert _rows(c["plex"]) == before
    c["publisher"].apply(change, "owner")
    after = _rows(c["plex"])
    assert after["taggings"] != before["taggings"]
    assert after["media_parts"] != before["media_parts"]
    c["marker"].close()
    reopened = MarkerStore(str(c["marker_path"]))
    try:
        store = RepriseStore(reopened)
        service = RepriseService(store, c["service"].registry, None)
        publisher = c["publisher_for"](store, service)
        publisher.undo(change, "owner")
        assert _rows(c["plex"]) == before
    finally:
        reopened.close()


def test_external_edit_after_prepare_refuses_apply(case):
    c = case
    change = _prepare(c)
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE media_parts SET extra_data='external-edit' WHERE id=1")
    edited = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        c["publisher"].apply(change, "owner")
    assert _rows(c["plex"]) == edited


def _plex_tags_another_episode(c):
    """What Plex does all night: a tag on some other item, which takes the next number in its tag table."""
    with sqlite3.connect(c["plex"]) as db:
        db.execute("INSERT INTO taggings (metadata_item_id, tag_id, text) VALUES (999, 12, 'elsewhere')")


def test_a_send_plex_overtook_is_known_not_to_have_happened_and_works_when_sent_again(case):
    c = case
    change = _prepare(c)
    _plex_tags_another_episode(c)

    with pytest.raises((ValueError, RuntimeError)) as refused:
        c["publisher"].apply(change, "owner")

    _plex_tags_another_episode(c)  # it goes on: Plex's rows now match neither the plan nor what was there before it
    assert plex_moved_on(refused.value) and worth_trying_again(refused.value)
    assert c["publisher"].recover(change)["status"] == "prepared"
    c["publisher"].abandon(change, "owner")
    again = _prepare(c)
    assert c["publisher"].apply(again, "owner")["status"] == "applied"
    assert [row[1] for row in _rows(c["plex"])["taggings"]] == [999, 999, 1]


def test_external_edit_after_apply_refuses_undo(case):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE taggings SET time_offset=time_offset+1 WHERE metadata_item_id=1")
    edited = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        c["publisher"].undo(change, "owner")
    assert _rows(c["plex"]) == edited


def test_recovery_classifies_committed_write_without_replaying(case, monkeypatch):
    c = case
    change = _prepare(c)
    original = c["publisher"]._set_state

    def lose_ack(change_id, state, actor):
        if state == "applied":
            raise RuntimeError("fixture crash after Plex commit")
        return original(change_id, state, actor)

    monkeypatch.setattr(c["publisher"], "_set_state", lose_ack)
    with pytest.raises(RuntimeError, match="fixture crash"):
        c["publisher"].apply(change, "owner")
    committed = _rows(c["plex"])
    c["marker"].close()
    reopened = MarkerStore(str(c["marker_path"]))
    try:
        store = RepriseStore(reopened)
        service = RepriseService(store, c["service"].registry, None)
        publisher = c["publisher_for"](store, service)
        assert publisher.recover(change)["status"] == "applied"
        assert _rows(c["plex"]) == committed
    finally:
        reopened.close()


def test_recovery_marks_unknown_external_change_uncertain(case, monkeypatch):
    c = case
    change = _prepare(c)
    original = c["publisher"]._set_state

    def lose_ack(change_id, state, actor):
        if state == "applied":
            raise RuntimeError("fixture crash after Plex commit")
        return original(change_id, state, actor)

    monkeypatch.setattr(c["publisher"], "_set_state", lose_ack)
    with pytest.raises(RuntimeError, match="fixture crash"):
        c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE taggings SET time_offset=time_offset+1 WHERE metadata_item_id=1")
    edited = _rows(c["plex"])
    monkeypatch.setattr(c["publisher"], "_set_state", original)
    assert c["publisher"].recover(change)["status"] == "uncertain"
    assert _rows(c["plex"]) == edited


def test_unreviewed_alternate_version_is_not_a_winner(case, tmp_path):
    c = case
    other = tmp_path / "library" / "alternate.mkv"
    other.write_bytes(b"alternate-version")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("INSERT INTO media_items (id,metadata_item_id,duration) VALUES (2,1,100000)")
        db.execute(
            "INSERT INTO media_parts (id,media_item_id,file,size,duration,updated_at) VALUES (2,2,?,?,100000,102)",
            (str(other), other.stat().st_size),
        )
        db.execute(
            'INSERT INTO media_streams (id,media_item_id,media_part_id,stream_type_id,"index") VALUES (2,2,2,2,1)'
        )
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        _prepare(c)
    assert _rows(c["plex"]) == before


def test_stacked_parts_are_refused(case, tmp_path):
    c = case
    other = tmp_path / "library" / "second-part.mkv"
    other.write_bytes(b"stacked-part")
    with sqlite3.connect(c["plex"]) as db:
        db.execute(
            "INSERT INTO media_parts (id,media_item_id,file,size,duration,updated_at) VALUES (2,1,?,?,100000,102)",
            (str(other), other.stat().st_size),
        )
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        _prepare(c)
    assert _rows(c["plex"]) == before


def test_revision_change_after_prepare_refuses_apply(case):
    c = case
    change = _prepare(c)
    c["store"].save_review(
        c["version"].id, c["result"].result_revision, [{"range_id": "intro", "review_status": "rejected"}], "owner"
    )
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        c["publisher"].apply(change, "owner")
    assert _rows(c["plex"]) == before


def test_writes_off_does_not_block_review_and_refuses_apply(case):
    from media_preview_generator.reprise.publishing import ReprisePublisher

    c = case
    publisher = ReprisePublisher(c["store"], c["service"].registry, c["service"])
    assert publisher.writes_enabled is False
    change = _prepare(c)
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        publisher.apply(change, "owner")
    assert _rows(c["plex"]) == before
    result = c["store"].save_review(
        c["version"].id, c["result"].result_revision, [{"range_id": "intro", "review_status": "rejected"}], "owner"
    )
    assert result.result_revision > c["result"].result_revision


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE media_parts SET updated_at=updated_at+1 WHERE id=1",
        "UPDATE metadata_items SET title='Externally changed' WHERE id=1",
        "UPDATE media_streams SET codec='changed' WHERE id=1",
    ],
)
def test_prepared_scope_detects_external_metadata_changes(case, sql):
    c = case
    change = _prepare(c)
    with sqlite3.connect(c["plex"]) as db:
        db.execute(sql)
    edited = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        c["publisher"].apply(change, "owner")
    assert _rows(c["plex"]) == edited


def test_unreviewed_shared_file_sibling_is_refused(case):
    c = case
    with sqlite3.connect(c["plex"]) as db:
        file_path, size = db.execute("SELECT file,size FROM media_parts WHERE id=1").fetchone()
        db.execute("INSERT INTO metadata_items (id,library_section_id,metadata_type,title) VALUES (2,1,4,'Sibling')")
        db.execute("INSERT INTO media_items (id,metadata_item_id,duration) VALUES (2,2,100000)")
        db.execute(
            "INSERT INTO media_parts (id,media_item_id,file,size,duration,updated_at) VALUES (2,2,?,?,100000,101)",
            (file_path, size),
        )
        db.execute(
            'INSERT INTO media_streams (id,media_item_id,media_part_id,stream_type_id,"index") VALUES (2,2,2,2,1)'
        )
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        _prepare(c)
    assert _rows(c["plex"]) == before


def test_identically_reviewed_versions_publish_and_undo_together(case, tmp_path):
    c = case
    other = tmp_path / "library" / "alternate.mkv"
    other.write_bytes(b"alternate-version")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("INSERT INTO media_items (id,metadata_item_id,duration) VALUES (2,1,100000)")
        db.execute(
            "INSERT INTO media_parts (id,media_item_id,file,size,duration,updated_at) VALUES (2,2,?,?,100000,102)",
            (str(other), other.stat().st_size),
        )
        db.execute(
            'INSERT INTO media_streams (id,media_item_id,media_part_id,stream_type_id,"index") VALUES (2,2,2,2,1)'
        )
    signature = json.dumps({"audio_streams": [{"plex_id": "2", "index": 1}], "start_time_ms": 0, "streams": []})
    version = media_version(str(other), 100000, signature)
    identity = replace(
        c["identity"],
        media_id="2",
        part_id="2",
        part_key="/library/parts/2/file.mkv",
        part_size_bytes=other.stat().st_size,
        audio_stream_id="2",
    )
    c["store"].register_media(version, identity, server_id="local", metadata=_metadata(c["service"].registry, other))
    source = c["result"].evidence[0]
    reference = c["store"].get_media(source.reference_version_id)
    [(_, provenance)] = admit_references(version, [reference], c["store"])
    evidence = replace(
        source, metrics={**source.metrics, "checked_audio_stream_ids": ["2"], "admission_provenance": provenance}
    )
    proposal = replace(c["result"].ranges[0], review_status="proposed", locked=False, audio_stream_ids=("2",))
    run = c["store"].begin_analysis(version.id, "job-two", "signature-two")
    result = c["store"].finish_analysis(run, (evidence,), (proposal,), version.id)
    c["store"].save_review(
        version.id,
        result.result_revision,
        [{"range_id": proposal.id, "review_status": "approved", "locked": True}],
        "owner",
    )
    before = _rows(c["plex"])
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        parts = db.execute("SELECT id,extra_data FROM media_parts ORDER BY id").fetchall()
    assert len(parts) == 2 and all(value for _, value in parts)
    c["publisher"].undo(change, "owner")
    assert _rows(c["plex"]) == before


def test_recovery_classifies_interrupted_intent_before_plex_write(case):
    c = case
    change = _prepare(c)
    before = _rows(c["plex"])
    c["publisher"]._set_state(change, "applying", "owner")
    assert c["publisher"].recover(change)["status"] == "not_applied"
    assert _rows(c["plex"]) == before


def test_undo_refuses_when_a_marker_of_the_item_was_added_later(case):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("INSERT INTO taggings (metadata_item_id,tag_id,text) VALUES (1,12,'intro')")
    edited = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        c["publisher"].undo(change, "owner")
    assert _rows(c["plex"]) == edited
    assert _state(c, change) == "applied"


def test_undo_ignores_plex_changes_it_does_not_own_and_keeps_the_sequence(case):
    c = case
    before = _rows(c["plex"])
    with sqlite3.connect(c["plex"]) as db:
        item_before = db.execute("SELECT * FROM taggings WHERE metadata_item_id=1 ORDER BY id").fetchall()
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("INSERT INTO taggings (metadata_item_id,tag_id,text) VALUES (999,12,'intro')")  # another item
        db.execute("UPDATE metadata_items SET title='Renamed by a refresh' WHERE id=1")
        sequence = db.execute("SELECT seq FROM sqlite_sequence WHERE name='taggings'").fetchone()[0]
    c["publisher"].undo(change, "owner")
    restored = _rows(c["plex"])
    assert restored["media_parts"] == before["media_parts"]
    with sqlite3.connect(c["plex"]) as db:
        assert db.execute("SELECT seq FROM sqlite_sequence WHERE name='taggings'").fetchone()[0] == sequence
        assert db.execute("SELECT * FROM taggings WHERE metadata_item_id=1 ORDER BY id").fetchall() == item_before
        assert db.execute("SELECT title FROM metadata_items WHERE id=1").fetchone()[0] == "Renamed by a refresh"
        assert db.execute("SELECT COUNT(*) FROM taggings WHERE metadata_item_id=999").fetchone()[0] == 1
    assert _state(c, change) == "undone"


def _approve(c, kinds):
    """Replace the fixture's review with an approved result of exactly these (kind, start, end) ranges."""
    base = c["result"].evidence[0]
    evidence, ranges, ids = [], [], []
    for kind, start, end in kinds:
        eid = "match" if kind == "intro" else kind + "-match"  # the fixture's locked intro keeps its own evidence id
        evidence.append(
            replace(base, id=eid, start_ms=start, end_ms=end, reference_start_ms=start, reference_end_ms=end)
        )
        ranges.append(
            DecisionRange(kind, kind, "skip", start, end, "proposed", False, "detector", "same", "", (eid,), ("1",))
        )
        ids.append({"range_id": kind, "review_status": "approved", "locked": True})
    run = c["store"].begin_analysis(c["version"].id, "kinds-job", "kinds-signature")
    result = c["store"].finish_analysis(run, tuple(evidence), tuple(ranges), c["version"].id)
    return c["store"].save_review(c["version"].id, result.result_revision, ids, "owner")


def _plex_marker_rows(path):
    with sqlite3.connect(path) as db:
        return db.execute(
            "SELECT id,[index],text,time_offset,end_time_offset,extra_data FROM taggings ORDER BY id"
        ).fetchall()


def _part_extra(path):
    from media_preview_generator.markers.publishers.plex_db import decode_extra_data

    with sqlite3.connect(path) as db:
        value = db.execute("SELECT extra_data FROM media_parts WHERE id=1").fetchone()[0]
    return decode_extra_data(value)[0]


def _seed_plex_marker(path, kind, start, end, index):
    """A Plex-native row plus its pv: part payload, written the way the legacy writer does."""
    from media_preview_generator.markers.models import Marker, MarkerType
    from media_preview_generator.markers.publishers import plex_db

    marker = Marker(MarkerType(kind), start, end, ("plex",))
    stored_start, stored_end, extra = plex_db._stored_row(marker, 100000)
    key = "pv:intros" if kind == "intro" else "pv:credits"
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO taggings (metadata_item_id,tag_id,[index],text,time_offset,end_time_offset,extra_data) VALUES (1,12,?,?,?,?,?)",
            (index, kind, stored_start, stored_end, extra),
        )
        current = db.execute("SELECT extra_data FROM media_parts WHERE id=1").fetchone()[0]
        fields, url_form = plex_db.decode_extra_data(current)
        fields[key] = plex_db._part_payload(marker.type, [marker], 100000)
        db.execute(
            "UPDATE media_parts SET extra_data=? WHERE id=1", (plex_db.encode_extra_data(fields, url_form=url_form),)
        )


def test_credits_only_approval_replaces_credits_and_keeps_plex_intro(case):
    c = case
    _seed_plex_marker(c["plex"], "intro", 10000, 20000, 0)
    _seed_plex_marker(c["plex"], "credits", 40000, 50000, 1)
    result = _approve(c, [("credits", 60000, 80000)])
    before = _rows(c["plex"])
    intro_row = [r for r in _plex_marker_rows(c["plex"]) if r[2] == "intro"][0]
    intro_payload = _part_extra(c["plex"])["pv:intros"]
    prepared = c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")
    kept = {"type": "intro", "start_ms": 10000, "end_ms": 20000, "rating_key": "1", "unchanged": True}
    assert kept in prepared["before_markers"] and kept in prepared["after_markers"]
    assert {"type": "credits", "start_ms": 60000, "end_ms": 80000, "rating_key": "1", "unchanged": False} in prepared[
        "after_markers"
    ]
    assert not any(m["type"] == "credits" and m["unchanged"] for m in prepared["after_markers"])
    c["publisher"].apply(prepared["id"], "owner")
    rows = _plex_marker_rows(c["plex"])
    assert [r for r in rows if r[2] == "intro"] == [(*intro_row[:1], 1, *intro_row[2:])]  # same id, times, data
    credits = [r for r in rows if r[2] == "credits"]
    assert len(credits) == 1 and credits[0][0] != 2 and credits[0][1] == 0
    assert _part_extra(c["plex"])["pv:intros"] == intro_payload
    assert "58000" in _part_extra(c["plex"])["pv:credits"]
    c["publisher"].undo(prepared["id"], "owner")
    assert _rows(c["plex"]) == before


def test_intro_only_approval_replaces_intro_and_keeps_plex_credits(case):
    c = case
    _seed_plex_marker(c["plex"], "credits", 60000, 80000, 0)
    _seed_plex_marker(c["plex"], "intro", 1000, 2000, 1)
    before = _rows(c["plex"])
    credits_row = [r for r in _plex_marker_rows(c["plex"]) if r[2] == "credits"][0]
    credits_payload = _part_extra(c["plex"])["pv:credits"]
    prepared = c["publisher"].prepare(c["version"].id, c["result"].result_revision, c["identity"], "owner")
    c["publisher"].apply(prepared["id"], "owner")
    rows = _plex_marker_rows(c["plex"])
    assert [r for r in rows if r[2] == "credits"] == [credits_row]  # untouched, index included
    intro = [r for r in rows if r[2] == "intro"]
    assert len(intro) == 1 and intro[0][3] == 10000 and intro[0][1] == 1
    assert _part_extra(c["plex"])["pv:credits"] == credits_payload
    c["publisher"].undo(prepared["id"], "owner")
    assert _rows(c["plex"]) == before


def test_approving_both_kinds_replaces_both(case):
    c = case
    _seed_plex_marker(c["plex"], "credits", 40000, 50000, 0)
    _seed_plex_marker(c["plex"], "intro", 1000, 2000, 1)
    result = _approve(c, [("intro", 10000, 20000), ("credits", 60000, 80000)])
    before = _rows(c["plex"])
    old_ids = {r[0] for r in _plex_marker_rows(c["plex"])}
    prepared = c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")
    assert not any(m["unchanged"] for m in prepared["after_markers"])
    c["publisher"].apply(prepared["id"], "owner")
    rows = _plex_marker_rows(c["plex"])
    assert {r[2]: r[3] for r in rows if r[2] == "intro"} == {"intro": 10000}
    assert len(rows) == 2 and not old_ids & {r[0] for r in rows}
    c["publisher"].undo(prepared["id"], "owner")
    assert _rows(c["plex"]) == before


def _seed_row(path, kind, start, end, index, extra):
    """A marker row exactly as stored, whatever its times are (``_seed_plex_marker`` only writes sensible ones)."""
    with sqlite3.connect(path) as db:
        db.execute(
            "INSERT INTO taggings (metadata_item_id,tag_id,[index],text,time_offset,end_time_offset,extra_data) VALUES (1,12,?,?,?,?,?)",
            (index, kind, start, end, extra),
        )


@pytest.mark.parametrize("stored", [(1242638, 1244638), (50000, 50000), (90000, 10000)])
def test_a_marker_of_the_replaced_kind_with_an_empty_or_backwards_span_is_replaced_and_undo_puts_it_back(case, stored):
    # (1242638, 1244638) is the row Plex holds for Community S02E11: it serves as ending before it starts.
    c = case
    _seed_plex_marker(c["plex"], "intro", 10000, 20000, 0)
    _seed_row(c["plex"], "credits", *stored, 1, "pv%3Aversion=4")
    result = _approve(c, [("credits", 60000, 80000)])
    before = _rows(c["plex"])
    junk = [r for r in _plex_marker_rows(c["plex"]) if r[2] == "credits"]
    intro = [r for r in _plex_marker_rows(c["plex"]) if r[2] == "intro"][0]

    prepared = c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")

    [recorded] = [m for m in prepared["before_markers"] if m["type"] == "credits"]
    # The broken row is recorded as Plex had it, so undo can put it back.
    assert recorded["unchanged"] is False and recorded["start_ms"] >= recorded["end_ms"]
    assert {"type": "credits", "start_ms": 60000, "end_ms": 80000, "rating_key": "1", "unchanged": False} in prepared[
        "after_markers"
    ]
    c["publisher"].apply(prepared["id"], "owner")
    rows = _plex_marker_rows(c["plex"])
    credits = [r for r in rows if r[2] == "credits"]
    assert len(credits) == 1 and credits[0][3:5] == (58000, 82000) and credits[0][0] != junk[0][0]
    assert [(r[0], *r[2:]) for r in rows if r[2] == "intro"] == [(intro[0], *intro[2:])]  # the intro is left alone
    c["publisher"].undo(prepared["id"], "owner")
    assert _rows(c["plex"]) == before and [r for r in _plex_marker_rows(c["plex"]) if r[2] == "credits"] == junk


@pytest.mark.parametrize(
    ("broken_kind", "stored", "extra"),
    [("intro", (20000, 10000), "pv%3Aversion=5"), ("credits", (1242638, 1244638), "pv%3Aversion=4")],
)
def test_a_marker_with_a_broken_span_of_a_kind_that_is_not_sent_still_refuses(case, broken_kind, stored, extra):
    c = case
    _seed_row(c["plex"], broken_kind, *stored, 0, extra)
    result = _approve(c, [("credits", 60000, 80000) if broken_kind == "intro" else ("intro", 10000, 20000)])
    before = _rows(c["plex"])

    with pytest.raises(ValueError, match="Existing Plex marker bounds are unsupported"):
        c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")

    assert _rows(c["plex"]) == before


@pytest.mark.parametrize("kept_kind", ["intro", "credits"])
def test_unsupported_encoding_of_the_kept_kind_still_refuses(case, kept_kind):
    c = case
    _seed_plex_marker(c["plex"], "intro" if kept_kind == "credits" else "credits", 1000, 2000, 0)
    with sqlite3.connect(c["plex"]) as db:
        db.execute(
            "INSERT INTO taggings (metadata_item_id,tag_id,[index],text,time_offset,end_time_offset,extra_data) VALUES (1,12,1,?,60000,80000,'pv%3Aversion=999')",
            (kept_kind,),
        )
    result = _approve(c, [("intro" if kept_kind == "credits" else "credits", 30000, 40000)])
    before = _rows(c["plex"])
    with pytest.raises(ValueError):
        c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")
    assert _rows(c["plex"]) == before


def test_unsupported_part_payload_of_the_kept_kind_still_refuses(case):
    from media_preview_generator.markers.publishers import plex_db

    c = case
    with sqlite3.connect(c["plex"]) as db:
        current = db.execute("SELECT extra_data FROM media_parts WHERE id=1").fetchone()[0]
        fields, url_form = plex_db.decode_extra_data(current)
        fields["pv:intros"] = '{"MediaPartMarkersArray":{"attributeName":"intros","version":999,"MediaPartMarker":[]}}'
        db.execute(
            "UPDATE media_parts SET extra_data=? WHERE id=1", (plex_db.encode_extra_data(fields, url_form=url_form),)
        )
    result = _approve(c, [("credits", 60000, 80000)])
    before = _rows(c["plex"])
    with pytest.raises(ValueError):
        c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")
    assert _rows(c["plex"]) == before


def test_part_path_must_match_the_reviewed_file(case, tmp_path):
    c = case
    other = tmp_path / "library" / "same-size-other.mkv"
    other.write_bytes(b"x" * c["identity"].part_size_bytes)
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE media_parts SET file=? WHERE id=1", (str(other),))
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        _prepare(c)
    assert _rows(c["plex"]) == before


def test_reviewed_shared_file_sibling_changes_and_restores_together(case):
    c = case
    with sqlite3.connect(c["plex"]) as db:
        file_path, size = db.execute("SELECT file,size FROM media_parts WHERE id=1").fetchone()
        db.execute("INSERT INTO metadata_items (id,library_section_id,metadata_type,title) VALUES (2,1,4,'Sibling')")
        db.execute("INSERT INTO media_items (id,metadata_item_id,duration) VALUES (2,2,100000)")
        db.execute(
            "INSERT INTO media_parts (id,media_item_id,file,size,duration,updated_at) VALUES (2,2,?,?,100000,101)",
            (file_path, size),
        )
        db.execute(
            "INSERT INTO media_streams (id,media_item_id,media_part_id,stream_type_id,[index]) VALUES (2,2,2,2,1)"
        )
    signature = json.dumps({"audio_streams": [{"plex_id": "2", "index": 1}], "start_time_ms": 0, "streams": []})
    version = media_version(file_path, 100000, signature)
    identity = replace(
        c["identity"],
        rating_key="2",
        media_id="2",
        part_id="2",
        part_key="/library/parts/2/file.mkv",
        audio_stream_id="2",
    )
    c["store"].register_media(
        version, identity, server_id="local", metadata=_metadata(c["service"].registry, version.canonical_path)
    )
    source = c["result"].evidence[0]
    reference = c["store"].get_media(source.reference_version_id)
    [(_, provenance)] = admit_references(version, [reference], c["store"])
    evidence = replace(
        source, metrics={**source.metrics, "checked_audio_stream_ids": ["2"], "admission_provenance": provenance}
    )
    proposal = replace(c["result"].ranges[0], review_status="proposed", locked=False, audio_stream_ids=("2",))
    run = c["store"].begin_analysis(version.id, "sibling-job", "sibling-signature")
    result = c["store"].finish_analysis(run, (evidence,), (proposal,), version.id)
    c["store"].save_review(
        version.id,
        result.result_revision,
        [{"range_id": proposal.id, "review_status": "approved", "locked": True}],
        "owner",
    )
    before = _rows(c["plex"])
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        assert {r[0] for r in db.execute("SELECT metadata_item_id FROM taggings WHERE tag_id=12")} == {1, 2}
        assert all(r[0] for r in db.execute("SELECT extra_data FROM media_parts"))
    c["publisher"].undo(change, "owner")
    assert _rows(c["plex"]) == before


def test_recovery_classifies_committed_undo_without_replaying(case, monkeypatch):
    c = case
    before = _rows(c["plex"])
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    original = c["publisher"]._set_state

    def lose_ack(change_id, state, actor):
        if state == "undone":
            raise RuntimeError("fixture crash after undo commit")
        return original(change_id, state, actor)

    monkeypatch.setattr(c["publisher"], "_set_state", lose_ack)
    with pytest.raises(RuntimeError, match="fixture crash"):
        c["publisher"].undo(change, "owner")
    assert _rows(c["plex"]) == before
    c["marker"].close()
    reopened = MarkerStore(str(c["marker_path"]))
    try:
        store = RepriseStore(reopened)
        service = RepriseService(store, c["service"].registry, None)
        publisher = c["publisher_for"](store, service)
        assert publisher.recover(change)["status"] == "undone"
        assert _rows(c["plex"]) == before
    finally:
        reopened.close()


def test_writes_disabled_refuses_undo_without_touching_database(case):
    from media_preview_generator.reprise.publishing import ReprisePublisher

    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    committed = _rows(c["plex"])
    disabled = ReprisePublisher(c["store"], c["service"].registry, c["service"])
    with pytest.raises((ValueError, RuntimeError)):
        disabled.undo(change, "owner")
    assert _rows(c["plex"]) == committed
    assert c["publisher"]._load(change)["state"] == "applied"


@pytest.mark.parametrize("change_library", ["disabled", "different_root"])
def test_undo_refuses_when_library_scope_changes(case, tmp_path, change_library):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    committed = _rows(c["plex"])
    cfg = c["service"].registry.get_config("local")
    library = cfg.libraries[0]
    if change_library == "disabled":
        cfg.libraries[0] = replace(library, enabled=False)
    else:
        cfg.libraries[0] = replace(library, remote_paths=(str(tmp_path / "other"),))
    with pytest.raises((ValueError, RuntimeError)):
        c["publisher"].undo(change, "owner")
    assert _rows(c["plex"]) == committed


def test_nonfinal_credits_projection_and_existing_row_restore(case):
    from media_preview_generator.markers.publishers.plex_db import decode_extra_data

    c = case
    original_evidence = c["result"].evidence[0]
    credits_evidence = replace(
        original_evidence,
        id="credits-match",
        start_ms=60000,
        end_ms=80000,
        reference_start_ms=60000,
        reference_end_ms=80000,
    )
    credits = DecisionRange(
        "credits",
        "credits",
        "skip",
        60000,
        80000,
        "proposed",
        False,
        "detector",
        "same",
        "",
        ("credits-match",),
        ("1",),
    )
    run = c["store"].begin_analysis(c["version"].id, "credits-job", "credits-signature")
    result = c["store"].finish_analysis(run, (original_evidence, credits_evidence), (credits,), c["version"].id)
    result = c["store"].save_review(
        c["version"].id,
        result.result_revision,
        [{"range_id": "credits", "review_status": "approved", "locked": True}],
        "owner",
    )
    with sqlite3.connect(c["plex"]) as db:
        db.execute(
            "INSERT INTO taggings (metadata_item_id,tag_id,[index],text,time_offset,end_time_offset,extra_data) VALUES (1,12,0,'credits',48000,72000,'pv%3Aversion=4')"
        )
    before = _rows(c["plex"])
    prepared = c["publisher"].prepare(c["version"].id, result.result_revision, c["identity"], "owner")
    assert {"type": "credits", "start_ms": 60000, "end_ms": 80000, "rating_key": "1", "unchanged": False} in prepared[
        "after_markers"
    ]
    c["publisher"].apply(prepared["id"], "owner")
    with sqlite3.connect(c["plex"]) as db:
        row = db.execute(
            "SELECT time_offset,end_time_offset,extra_data FROM taggings WHERE metadata_item_id=1 AND text='credits'"
        ).fetchone()
    assert row[:2] == (58000, 82000)
    assert "pv:final" not in decode_extra_data(row[2])[0]
    c["publisher"].undo(prepared["id"], "owner")
    assert _rows(c["plex"]) == before


@pytest.mark.parametrize("stage", ["prepare", "apply"])
def test_publication_refuses_changed_library_mapping(case, tmp_path, stage):
    c = case
    change = _prepare(c) if stage == "apply" else None
    before = _rows(c["plex"])
    cfg = c["service"].registry.get_config("local")
    cfg.libraries[0] = replace(cfg.libraries[0], remote_paths=(str(tmp_path / "other-root"),))
    with pytest.raises((ValueError, RuntimeError)):
        if change is None:
            _prepare(c)
        else:
            c["publisher"].apply(change, "owner")
    assert _rows(c["plex"]) == before


@pytest.mark.parametrize("extra", ["pv%3Aversion=999", "not-valid-plex-marker"])
def test_unsupported_existing_marker_tagging_is_not_replaced(case, extra):
    c = case
    with sqlite3.connect(c["plex"]) as db:
        db.execute(
            "INSERT INTO taggings (metadata_item_id,tag_id,[index],text,time_offset,end_time_offset,extra_data) VALUES (1,12,0,'intro',10000,20000,?)",
            (extra,),
        )
    before = _rows(c["plex"])
    with pytest.raises((ValueError, RuntimeError)):
        _prepare(c)
    assert _rows(c["plex"]) == before


def _state(c, change):
    return c["publisher"]._load(change)["state"]


def test_refused_undo_returns_to_applied_and_can_be_retried(case):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE taggings SET time_offset=time_offset+1 WHERE metadata_item_id=1")
        db.execute("UPDATE media_parts SET extra_data=extra_data||'x' WHERE id=1")
    edited = _rows(c["plex"])
    with pytest.raises(ValueError) as refused:
        c["publisher"].undo(change, "owner")
    assert "changed since Reprise sent them" in owner_sentence(refused.value)
    assert _state(c, change) == "applied"
    assert _rows(c["plex"]) == edited
    # Plex is put back to what Reprise sent; the same change can now be undone.
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE taggings SET time_offset=time_offset-1 WHERE metadata_item_id=1")
        db.execute("UPDATE media_parts SET extra_data=substr(extra_data,1,length(extra_data)-1) WHERE id=1")
    c["publisher"].undo(change, "owner")
    assert _state(c, change) == "undone"


def test_binding_refresh_does_not_block_undo_when_plex_rows_match(case):
    c = case
    before = _rows(c["plex"])
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    # A refresh or re-analysis rewrites the media record, which used to make Undo refuse.
    with c["marker"]._lock:
        c["marker"]._conn.execute("UPDATE reprise_bindings SET metadata=json_set(metadata,'$.show_key','renamed')")
        c["marker"]._conn.commit()
    c["publisher"].undo(change, "owner")
    assert _state(c, change) == "undone"
    assert _rows(c["plex"]) == before


def test_database_file_replaced_does_not_block_undo_when_rows_match(case, monkeypatch):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    monkeypatch.setattr(LocalPlexDb, "trust_key", lambda self: ("local", ("moved",)))
    c["publisher"].undo(change, "owner")
    assert _state(c, change) == "undone"


def _make_uncertain(c, change):
    c["publisher"]._set_state(change, "uncertain", "recovery")


def test_uncertain_change_resolves_to_applied_when_plex_matches_after(case):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    _make_uncertain(c, change)
    rows = _rows(c["plex"])
    assert c["publisher"].resolve(change)["status"] == "applied"
    assert _rows(c["plex"]) == rows
    c["publisher"].undo(change, "owner")


def test_uncertain_change_resolves_to_undone_when_plex_matches_before(case):
    c = case
    change = _prepare(c)
    _make_uncertain(c, change)
    rows = _rows(c["plex"])
    assert c["publisher"].resolve(change)["status"] == "undone"
    assert _rows(c["plex"]) == rows


def test_uncertain_change_stays_uncertain_when_plex_matches_neither(case):
    c = case
    change = _prepare(c)
    c["publisher"].apply(change, "owner")
    with sqlite3.connect(c["plex"]) as db:
        db.execute("UPDATE taggings SET time_offset=time_offset+1 WHERE metadata_item_id=1")
    _make_uncertain(c, change)
    with pytest.raises(ValueError):
        c["publisher"].resolve(change)
    assert _state(c, change) == "uncertain"
