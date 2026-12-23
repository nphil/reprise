"""Rehearse a release on a copy of the live data: what would Reprise do next with the real library?

    python scripts/rehearse.py <copy of markers.db> --plex <plex.json> [--report <out.json>] [--limit 10]

The replay gate scores the saved cases, so it cannot see what new code does to everything else over time. On 2026-12-22 a
release that passed it would have put 231 false "correction" cards in Review the next morning. This runs the real
code (senders, holds, the self-check, the look after a new analysis, the Review list) on the copied database, which it
changes, and prints:

* what waits for the owner now, after the nightly self-check, and once every episode with a skip they set is analysed
  again;
* what Reprise would send by itself if it looked at every analysed episode again;
* the same for the episodes it sent by itself before, taken as if they had just arrived: how many it would still settle
  alone, and how many would ask the owner.

Nothing leaves the copy: sends are recorded instead of made, media files are never opened (each is taken to be as it was
read) and Plex is only read (``--plex`` is ``{"url": ..., "token": ...}``). To compare two versions, run each one's code
on its own fresh copy. Exit status 1 when more than ``--limit`` new items would wait for the owner.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

SETTINGS = {  # what the owner's install has switched on
    "reprise_auto_send": True,
    "reprise_auto_send_endings": True,
    "reprise_auto_send_intros": True,
    "reprise_plex_writes_enabled": True,
}
KINDS = ("intro", "credits")


class PlexReader:
    """The one server of the copy: reads Plex, and has no way to write to it."""

    def __init__(self, address):
        self._address = address

    def _plex_http(self, method, path, params=None):
        if method != "get":
            raise RuntimeError("the rehearsal only reads Plex")
        query = urllib.parse.urlencode({**(params or {}), "X-Plex-Token": self._address["token"]})
        request = urllib.request.Request(
            f"{self._address['url'].rstrip('/')}{path}?{query}", headers={"Accept": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=60) as answer:
            body = json.loads(answer.read())
        return SimpleNamespace(json=lambda: body)

    def hidden_marker_types(self, library_id):
        return frozenset()


class Registry:
    def __init__(self, server_ids, address):
        self.settings = SETTINGS
        self._configs = {
            i: SimpleNamespace(id=i, name=i, enabled=True, type=SimpleNamespace(value="plex"), libraries=[], url="")
            for i in server_ids
        }
        self._server = PlexReader(address)

    def configs(self):
        return list(self._configs.values())

    def get_config(self, server_id):
        return self._configs.get(server_id)

    def get(self, server_id):
        return self._server if server_id in self._configs else None

    def servers(self):
        return [self._server]


class Silent:
    """Alerts: counted, never sent."""

    def __init__(self):
        self.calls = Counter()

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls[name] += 1

        return call


def build(database, address):
    """The real service and its automatic work on ``database``, with every way out of it closed."""
    from media_preview_generator.markers.publishers import plex_db
    from media_preview_generator.markers.store import MarkerStore
    from media_preview_generator.reprise import autopilot, autosend, identity
    from media_preview_generator.reprise.publishing import ReprisePublisher
    from media_preview_generator.reprise.service import RepriseService
    from media_preview_generator.reprise.store import RepriseStore

    identity._currency = lambda version: None  # every file is as it was read
    identity._same_file = lambda left, right: left.canonical_path == right.canonical_path
    RepriseService._binding_problem = lambda self, version, playback, server_id, metadata: None
    plex_db.PlexMarkerPublisher.db_path_for = staticmethod(lambda cfg: "rehearsal")
    store = RepriseStore(MarkerStore(str(database)))
    with store.marker_store._reading() as conn:
        servers = [r[0] for r in conn.execute("SELECT DISTINCT server_id FROM reprise_bindings WHERE active=1")]
    registry = Registry(servers, address)
    service = RepriseService(store, registry, SimpleNamespace(config_dir=str(Path(database).parent)))
    service.publisher = ReprisePublisher(store, registry, service, writes_enabled=True)
    service.publisher.apply = service.publisher.prepare = None  # a write that is not stood in for below must fail
    sent = []

    def record(self, version_id, revision, playback, label, kinds, pieces, now, copies=()):
        for kind in kinds:
            mine = [p for p in pieces if p.kind == kind]
            start, end = min(p.start_ms for p in mine), max(p.end_ms for p in mine)
            sent.append({"label": label, "version_id": version_id, "kind": kind, "start_ms": start, "end_ms": end})
        return self._decline(version_id, revision, "rehearsal", now)

    autosend.AutoSender._send = record
    autosend.AutoSender._backed_up = lambda self, database, now: True
    alerts = Silent()
    service.autopilot = autopilot.Autopilot(service, alerts, config_dir=str(Path(database).parent))
    service.autopilot.playback.send_hold = lambda: None
    service.autopilot._processing_paused = lambda: False
    return service, sent, alerts


def review(service):
    """Everything that waits for the owner, as ``[(episode, show, kind, what)]``."""
    from media_preview_generator.reprise import approvals

    found = []
    for (show, _), group in approvals._scan(service).items():
        for bucket in (approvals.SURE, approvals.NEEDS):
            for item in group[bucket]:
                what = item.get("type") or item.get("rule") or bucket
                found.append((item["media_version_id"], show, item["kind"], what))
        for item in group["ready"]:
            found += [(item["media_version_id"], show, skip["kind"], "ready to send") for skip in item["skips"]]
    return found


def tell(title, items):
    print(f"{title}: {len(items)}", dict(Counter(f"{show}: {what}" for _, show, _, what in items).most_common()))


def automatic_sends(service, sent):
    """What the senders would send by themselves if they looked at every analysed episode again."""
    pilot = service.autopilot
    senders = (pilot.sender, pilot.local_sender, pilot.refine_sender)
    with service.store.transaction() as conn:
        for sender in senders:
            conn.execute(f"DELETE FROM {sender.TABLE}")
    sent.clear()
    now = time.time()
    for sender in senders:
        while not sender.blocked(now) and (before := sender._pending(now, 1)):  # one that is switched off is blocked
            sender.sweep(now)
            if sender._pending(now, 1) == before:
                raise RuntimeError(f"{type(sender).__name__} does not get past {before}")
    return {(s["version_id"], s["kind"]): s for s in sent}


def analysed_again(service):
    """The corrections suggested when every episode with a skip the owner set is analysed again: what its stored
    comparison found stands in for what a new one would find."""
    from media_preview_generator.reprise import approvals

    made = Counter()
    for version_id in sorted(service.store.versions_with_skips("approved")):
        result = service.store.get_result(version_id)
        draft = SimpleNamespace(status="complete", ranges=proposed(service, version_id), evidence=result.evidence)
        for kind in approvals.suggest_corrections(service, version_id, draft):
            made[kind] += 1
    return made


def proposed(service, version_id):
    """The ranges the stored analysis proposed, before anyone decided anything."""
    from media_preview_generator.reprise.models import DecisionRange

    with service.store.marker_store._reading() as conn:
        rows = conn.execute("SELECT data FROM reprise_analysis_proposals WHERE version_id=?", (version_id,)).fetchall()
    return [
        DecisionRange(**{key: tuple(value) if isinstance(value, list) else value for key, value in data.items()})
        for data in (json.loads(row["data"]) for row in rows)
    ]


def as_if_new(service):
    """Take back, in the copy, everything Reprise sent by itself: ``{episode: {kind: [start, end]}}`` of what it had
    sent. Each one then looks as it did after its analysis: nothing sent, nothing approved, Plex's own markers."""
    from media_preview_generator.reprise import approvals, truthcases

    store, before, had = service.store, {}, {}
    everything = {row["version_id"] for row in store.catalogue()}
    for version_id in sorted(service.publisher.automatically_published(everything)):
        bindings = service._bindings(version_id)
        with store.transaction() as conn:
            if conn.execute(
                "SELECT 1 FROM reprise_manual_overrides WHERE version_id=? AND quarantined=0 AND actor<>'reprise-auto'",
                (version_id,),
            ).fetchone():
                continue  # the owner has a say in this one
            rows = conn.execute(
                "SELECT payload FROM reprise_publication_changes WHERE media_version_id=? AND state='applied' "
                "ORDER BY created_at DESC",
                (version_id,),
            ).fetchall()
            had[version_id] = {
                kind: [start, end] for kind, start, end in json.loads(rows[0]["payload"]).get("projection") or ()
            }
            markers = truthcases.plex_before_any_write(conn, version_id, bindings[0][2])
            before[bindings[0][0].rating_key] = [
                {"kind": m["kind"], "start_ms": m["start_ms"], "end_ms": m["end_ms"]} for m in markers
            ]
            conn.execute("DELETE FROM reprise_publication_changes WHERE media_version_id=?", (version_id,))
            conn.execute("DELETE FROM reprise_manual_overrides WHERE version_id=?", (version_id,))
            conn.execute(
                "DELETE FROM reprise_ranges WHERE version_id=? AND json_extract(data,'$.origin')='owner'", (version_id,)
            )
            conn.execute(
                "UPDATE reprise_ranges SET data=json_set(data,'$.review_status','proposed') WHERE version_id=? "
                "AND json_extract(data,'$.action')='skip'",
                (version_id,),
            )
    read = approvals.read_plex_markers

    def markers_then(server, keys):
        found, error = read(server, [key for key in keys if key not in before])
        return {**found, **{key: before[key] for key in keys if key in before}}, error

    approvals.read_plex_markers = markers_then
    return had


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("database", type=Path)
    parser.add_argument("--plex", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--limit", type=int, default=10)
    args = parser.parse_args(argv)
    service, sent, alerts = build(args.database, json.loads(args.plex.read_text()))

    now = review(service)
    tell("waiting for you now", now)
    sends = automatic_sends(service, sent)
    print(f"would be sent by itself now: {len(sends)}", dict(Counter(kind for _, kind in sends)))
    service.autopilot.state.put("corrections_checked", None)
    service.learner.suggest()
    night = review(service)
    tell("waiting for you after the nightly self-check", night)
    made = analysed_again(service)
    after = review(service)
    tell("waiting for you once everything you set is analysed again", after)
    new = sorted(set(after) - set(now))
    print(f"  suggested {dict(made)}, new in the list: {len(new)}")

    had = as_if_new(service)
    again = {key: s for key, s in automatic_sends(service, sent).items() if key[0] in had}
    asked = [i for i in review(service) if i[0] in had and (i[0], i[2]) not in again]
    kinds = sum(len(kinds) for kinds in had.values())
    print(
        f"sent by itself before: {len(had)} episodes, {kinds} skips; as if they were new, {len(again)} still would be"
    )
    tell("  ... and would ask you about", asked)
    if args.report:
        args.report.write_text(
            json.dumps(
                {
                    "now": now,
                    "night": night,
                    "after": after,
                    "had": had,
                    "again": [[*key, s["start_ms"], s["end_ms"], s["label"]] for key, s in sorted(again.items())],
                    "asked": asked,
                    "alerts": dict(alerts.calls),
                },
                indent=1,
            )
        )
    if len(new) > args.limit:
        print(f"FAILED: {len(new)} new items would wait for the owner (at most {args.limit}).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
