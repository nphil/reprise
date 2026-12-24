"""What the pages show, read from what Reprise already knows: the library, an episode with its skips, what the owner
watched last, the open questions, and what Reprise did by itself.

Everything answers from the database at once. Plex is only asked where the owner looks at one or a few episodes and the
answer has to be what Plex really does now, and a Plex that does not answer leaves the last known state on the screen.
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from datetime import datetime
from types import SimpleNamespace

from loguru import logger

from ..quiet_hours import quiet_hours_weekly_mask
from . import approvals, onestep, recovery
from .autosend import LOCAL_FAILED_KEY, UNCERTAIN_KEY
from .identity import one_look
from .models import is_owner_span, scene_follows
from .queuewatch import GROWING_KEY
from .report import TOLERANCE_MS

KINDS = approvals.KINDS
WATCHED = 7  # the one he watched last and what came before it
WATCHED_FRESH_S = 15.0
PLEX_PATIENCE_S = 4.0  # a page never waits longer for Plex ...
PLEX_SLOW_S = 1.0  # ... and after an answer that failed and took this long ...
PLEX_REST_S = 30.0  # ... no page waits for it again for a while: the last known state is shown
OWNER_ACCOUNT = 1  # Plex gives the server's owner account number 1 on every server
ACTIVITY_DAYS = 30
ACTIVITY_LIMIT = 300


def picture(server_id, rating_key, shape):
    return f"/api/app/{shape}/{server_id}/{rating_key}" if server_id and rating_key else ""


def show_id(server_id, metadata):
    """What a show is called in an address: its server and its own number there."""
    return f"{server_id}:{metadata.get('show_key') or metadata.get('show_title')}"


def _head(version_id, server_id, identity, meta, duration_ms):
    rating_key = identity.rating_key
    film = meta.get("kind") == "movie" or not meta.get("show_title")
    return {
        "id": version_id,
        "show": meta.get("title", "") if film else meta["show_title"],
        "show_id": None if film else show_id(server_id, meta),
        "season": None if film else meta.get("season"),
        "episode": None if film else meta.get("episode"),
        "title": "" if film else meta.get("title", ""),
        "duration_ms": duration_ms,
        "still": picture(server_id, rating_key, "still"),
        "poster": picture(server_id, rating_key if film else meta.get("show_key"), "poster"),
    }


def _same(a, b):
    return abs(a["start_ms"] - b["start_ms"]) <= TOLERANCE_MS and abs(a["end_ms"] - b["end_ms"]) <= TOLERANCE_MS


def _longest(spans):
    return max(spans, key=lambda s: s["end_ms"] - s["start_ms"], default=None)


def _skip(kind, plex, written, approved, removed, sending):
    """The one skip of ``kind`` an episode has, or None. ``plex`` is what Plex serves (None: it was not asked or did not
    answer), ``written`` what Reprise last put there, ``approved`` what the owner said and ``removed`` that he said there
    is none."""
    if plex:
        now = next((p for p in plex if written and _same(p, written)), None) or _longest(plex)
        if approved and not _same(now, approved) and not (written and _same(written, approved)):
            return {"kind": kind, **approved, "state": "waiting" if sending else "saved"}
        return {"kind": kind, **now, "state": "in_plex"}
    if approved:
        kept = written and _same(written, approved) and plex is None
        return {"kind": kind, **approved, "state": "in_plex" if kept else "waiting" if sending else "saved"}
    if written and not removed:
        return {"kind": kind, **written, "state": "in_plex" if plex is None else "waiting"}
    return None


def _under_way(store, ids):
    """``{(version_id, kind): what is still to be done in Plex}`` for what he changed and Plex does not have yet."""
    changes = {(c["episode"], c["kind"]): c["pending"] for c in store.owner_changes()}
    if not changes:
        return {}
    return {(i, kind): changes.get((key, kind)) for i, key in store.episode_keys(ids).items() for kind in KINDS}


def _known(store, ids):
    """What Reprise itself knows about the skips of these episodes."""
    with one_look():
        copies = store.copies_of(ids)
        files = [*ids, *{c for others in copies.values() for c in others}.difference(ids)]
        return SimpleNamespace(
            copies=copies,
            results=store.read_results(files),
            removed=store.no_skip(files),
            where=store.places(ids),
            written=store.written_spans_by_episode(ids),
            under_way=_under_way(store, ids),
        )


def _his(known, version_id, kind):
    """``(his exact skip or None, whether he said there is none)``. Plex keeps one skip for every file of an episode, so
    what he said about another file counts here too, unless he said something about this one."""
    for i in (version_id, *known.copies.get(version_id, ())):
        ranges = known.results[i][1].ranges if i in known.results else ()
        own = next((r for r in ranges if is_owner_span(r) and r.kind == kind and r.review_status == "approved"), None)
        gone = kind in known.removed.get(i, {})
        if own or gone:
            return own, gone
    return None, False


def episode(service, version_id):
    """One episode as its page shows it, with the name of the answer it shows (``onestep.seen``). Both are read in one
    turn, so a page never shows less than a change made on it would replace. Plex is asked after that turn: when the
    episode was changed meanwhile, what Plex said may be about another skip, and all of it is read again."""
    for live in (True, True, False):
        with service.store.locked():
            known = _known(service.store, [version_id])
            seen = {kind: onestep.seen(service, version_id, kind) for kind in KINDS}
        found = episodes(service, [version_id], live=live, known=known)[version_id]
        if _revisions(known) == _revisions(_known(service.store, [version_id])):
            break
    return {**found, "seen": seen}


def _revisions(known):
    return {i: result.result_revision for i, (_, result) in known.results.items()}


def episodes(service, version_ids, *, live=False, known=None):
    """``{version_id: episode}`` with the skips each has. ``live`` asks Plex what it serves now; without it (and for a
    Plex that does not answer) the markers of the last library reading count."""
    ids = list(dict.fromkeys(version_ids))
    if not ids:
        return {}
    known = known or _known(service.store, ids)
    where, sending = known.where, approvals.sending(service)["enabled"]
    served, hidden = {}, {}
    if live:
        asked = [(i, where[i][2]) for i in ids if i in where]
        served, hidden, _ = _from_plex(
            service, lambda: approvals._plex_view(service, asked), ({}, {}, set()), failed=lambda found: bool(found[2])
        )
    found = {}
    for i in ids:
        if i not in where:
            continue
        meta, duration = where[i][2:]
        last_read = [c for c in meta.get("candidates") or [] if c.get("source") == "plex"]
        skips = []
        for kind in KINDS:
            wrote = _longest([{"start_ms": s, "end_ms": e} for k, s, e in known.written.get(i, ()) if k == kind])
            own, gone = _his(known, i, kind)
            if i in served and kind not in hidden.get(i, ()):
                plex = [m for m in served[i] if m["kind"] == kind]
            elif wrote or gone:
                plex = None
            else:
                plex = [m for m in last_read if m["kind"] == kind]
            approved = own and {"start_ms": own.start_ms, "end_ms": min(own.end_ms, duration)}
            plex = plex and [{"start_ms": m["start_ms"], "end_ms": min(m["end_ms"], duration)} for m in plex]
            skip = _skip(kind, plex, wrote, approved, gone, sending)
            todo = known.under_way.get((i, kind))
            if todo == onestep.REMOVE:
                continue
            if todo:
                # Plex does not have his change yet: what he set is what he sees, however close Plex's old times are.
                skip = {"kind": kind, **approved} if approved else skip
                if skip:
                    skip["state"] = "waiting" if sending else "saved"
            if skip:
                if own and scene_follows(own) and _same(skip, approved):
                    skip["scene"] = True  # he said so, which the times alone do not show
                skips.append(skip)
        found[i] = {
            **_head(i, *where[i]),
            "checked": i in known.results and known.results[i][1].analysis_status == "complete",
            "skips": skips,
        }
    return found


# ── questions ────────────────────────────────────────────────────────────────────────────────────────────────────


def _asked(card):
    if card.get("type") == "correction":
        return "change"  # he set this skip; Reprise found a better place for it
    if card.get("redetected"):
        return "again"  # he took this skip out of Plex, and Plex has one again
    return "story" if card.get("story") else "new"


def _still_asked(store, card):
    """Whether a question still stands. The list is worked out in the background, so for a moment it can hold one he has
    just answered."""
    stored = store.get_result(card["media_version_id"])
    if stored is None:
        return False
    if card.get("type") == "correction":
        was = card["approved"]
        return _offered(store, stored, card["kind"], card["start_ms"], card["end_ms"]) == (
            was["start_ms"],
            was["end_ms"],
        )
    return stored.result_revision == card["revision"]


def _offered(store, stored, kind, start_ms, end_ms):
    """``(start_ms, end_ms)`` of the skip of his that exactly this better place is offered for now, or None: a newer
    offer takes an older one's place, and one made for a skip he has changed since is none."""
    row, his = store.correction(stored.media_version_id, kind), approvals._approved_span(stored, kind)
    if row is None or his is None or (row["start_ms"], row["end_ms"]) != (start_ms, end_ms):
        return None
    now = (his.start_ms, his.end_ms)
    return now if now == (row["approved_start"], row["approved_end"]) else None


def leave(service, version_id, kind, start_ms, end_ms, seen):
    """He keeps the skip he set himself (``seen``, see ``onestep.seen``), and is not offered this other place for it
    again. Returns what undoes that, or None when either is not what stands any more."""
    store = service.store
    with store.locked():
        stored = store.get_result(version_id)
        if (
            stored is None
            or onestep.seen(service, version_id, kind) != seen
            or _offered(store, stored, kind, start_ms, end_ms) is None
        ):
            return None
        return approvals.decide(service, version_id, stored.result_revision, kind, "keep_approval")["undo"]


def questions(service, view=None, *, about=None):
    """Every open question, the most watched shows first: ``[{"episode", "kind", "start_ms", "end_ms", "asks", "was"}]``.
    ``was`` is the skip he set before, for the question whether to change it. ``about`` answers for one episode only."""
    cards = (view or approvals.queue_view(service, wait_s=0)).get("cards", [])
    cards = [c for c in cards if c["bucket"] == approvals.NEEDS and (about is None or c["media_version_id"] == about)]
    if about is not None:
        cards = [c for c in cards if _still_asked(service.store, c)]
    where = service.store.places({c["media_version_id"] for c in cards})
    return [
        {
            "episode": {**_head(c["media_version_id"], *where[c["media_version_id"]]), "checked": True, "skips": []},
            "kind": c["kind"],
            "start_ms": c["start_ms"],
            "end_ms": c["end_ms"],
            "asks": _asked(c),
            "was": c.get("approved"),
        }
        for c in cards
        if c["media_version_id"] in where
    ]


# ── what he watched ──────────────────────────────────────────────────────────────────────────────────────────────


def _within(seconds, look, otherwise):
    """What ``look`` answers, or ``otherwise`` when a server that hangs keeps it longer than the owner should wait."""
    box = [otherwise]

    def run():
        try:
            box[0] = look()
        except Exception as exc:
            logger.debug("Reprise got no answer for a page: {}", type(exc).__name__)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(seconds)
    return box[0]


def _from_plex(service, look, otherwise, failed=lambda found: False):
    """What ``look`` reads from Plex, or ``otherwise`` where Plex does not answer in time or did not a moment ago, so a
    Plex that is away costs one wait and not one on every tap."""
    started = time.monotonic()
    if started < getattr(service, "_plex_rests_until", 0.0):
        return otherwise
    found = _within(PLEX_PATIENCE_S, look, None)
    if (found is None or failed(found)) and time.monotonic() - started >= PLEX_SLOW_S:
        service._plex_rests_until = time.monotonic() + PLEX_REST_S
    return otherwise if found is None else found


class Watched:
    """The last things the owner watched, from Plex's own history, with what is playing now in front."""

    def __init__(self, service, clock=time.time):
        self.service, self._clock = service, clock
        self._lock = threading.Lock()
        self._at, self._items = 0.0, []

    def __call__(self):
        """``[(version_id, seconds since 1970, playing now)]``, newest first."""
        with self._lock:
            now = self._clock()
            if now - self._at >= WATCHED_FRESH_S:
                self._items = _from_plex(self.service, lambda: self._read(now), self._items)
                self._at = now
            return self._items

    def _read(self, now):
        found = []
        for cfg, server in self.service.autopilot._plex_servers():
            sessions = server._plex_http("get", "/status/sessions").json()["MediaContainer"].get("Metadata") or []
            history = server._plex_http(
                "get",
                "/status/sessions/history/all",
                params={
                    "sort": "viewedAt:desc",
                    "accountID": str(OWNER_ACCOUNT),
                    "X-Plex-Container-Start": "0",
                    "X-Plex-Container-Size": "40",
                },
            ).json()["MediaContainer"]
            rows = [
                (str(s.get("ratingKey")), now, True)
                for s in sessions
                if s.get("type") in ("episode", "movie") and str((s.get("User") or {}).get("id")) == str(OWNER_ACCOUNT)
            ]
            rows += [
                (str(h.get("ratingKey")), h.get("viewedAt") or 0, False)
                for h in history.get("Metadata") or []
                if h.get("type") in ("episode", "movie")
            ]
            known = self.service.store.files_of(cfg.id, {key for key, _, _ in rows})
            found += [(known[key], at, playing) for key, at, playing in rows if key in known]
        found.sort(key=lambda row: (not row[2], -row[1]))
        once = {}
        for version_id, at, playing in found:
            once.setdefault(version_id, (version_id, at, playing))
        return list(once.values())[:WATCHED]


# ── the library ──────────────────────────────────────────────────────────────────────────────────────────────────


def _first_shows(service):
    autopilot = getattr(service, "autopilot", None)
    return set(autopilot.analyse_first()) if autopilot is not None else set()


def _question_counts(service):
    counts = Counter()
    for card in approvals.queue_view(service, wait_s=0).get("cards", []):
        if card["bucket"] == approvals.NEEDS:
            counts[card["media_version_id"]] += 1
    return counts


def _shelves(service):
    """The shows and films as the pages list them, kept until the catalogue changes: reading every file again for each
    page took a tenth of a second at 6,000 files."""
    stamp = service.store.catalogue_stamp()  # read first: a change made while the list is built shows up next time
    kept = getattr(service, "_shelved", None)
    if kept is None or kept[0] != stamp:
        kept = service._shelved = (stamp, _shelve(service.store))
    return kept[1]


def _shelve(store):
    """``{"shows": {show id: show}, "films": [film], "where": {version_id: show id or film id}}``, A to Z."""
    shows, films, where = {}, {}, {}
    for row in store.catalogue():
        meta, server_id, version_id = row["metadata"], row["server_id"], row["version_id"]
        if meta.get("kind") == "movie" or not meta.get("show_title"):
            # Copies of a film share its name and show once.
            film = films.setdefault(
                (server_id, meta.get("title", "")), {"id": version_id, "name": meta.get("title", "")}
            )
            where[version_id] = film["id"]
            continue
        key = show_id(server_id, meta)
        show = shows.setdefault(
            key,
            {
                "id": key,
                "name": meta["show_title"],
                "show_key": meta.get("show_key"),
                "poster": picture(server_id, meta.get("show_key"), "poster"),
                "seasons": {},
            },
        )
        where[version_id] = key
        # Copies of an episode are one episode: the first one stands for them.
        show["seasons"].setdefault(meta.get("season") or 0, {}).setdefault(meta.get("episode"), version_id)
    for show in shows.values():
        show["seasons"] = {
            number: [found[n] for n in sorted(found, key=lambda n: n or 0)] for number, found in show["seasons"].items()
        }
    places = store.places([f["id"] for f in films.values()])

    def by_name(item):
        name = item["name"].lower()
        return name.removeprefix("the ").removeprefix("a ")

    return {
        "shows": {s["id"]: s for s in sorted(shows.values(), key=by_name)},
        "films": [
            {**f, "poster": picture(places[f["id"]][0], places[f["id"]][1].rating_key, "poster")}
            for f in sorted(films.values(), key=by_name)
            if f["id"] in places
        ],
        "where": where,
    }


def library(service):
    """Every show and film, A to Z, with how many episodes it has and how many questions wait there."""
    shelves = _shelves(service)
    asked = Counter()
    for version_id, count in _question_counts(service).items():
        asked[shelves["where"].get(version_id)] += count
    return {
        "shows": [
            {
                "id": s["id"],
                "name": s["name"],
                "poster": s["poster"],
                "episodes": sum(map(len, s["seasons"].values())),
                "questions": asked[s["id"]],
            }
            for s in shelves["shows"].values()
        ],
        "films": [{**f, "questions": asked[f["id"]]} for f in shelves["films"]],
    }


def show(service, wanted, season=None):
    """One show with its seasons, and the episodes of one of them (the first when ``season`` is None or not there)."""
    found = _shelves(service)["shows"].get(wanted)
    if found is None:
        raise KeyError(wanted)
    seasons = found["seasons"]
    asked = _question_counts(service)
    numbers = sorted(seasons, key=lambda n: (n == 0, n))
    if season not in seasons:
        season = numbers[0]
    listed = seasons[season]
    skips = episodes(service, listed)
    return {
        "id": wanted,
        "name": found["name"],
        "poster": found["poster"],
        "first": str(found["show_key"]) in _first_shows(service),
        "seasons": [{"number": n, "questions": sum(asked[v] for v in seasons[n])} for n in numbers],
        "season": season,
        "episodes": [{**skips[i], "questions": asked[i]} for i in listed if i in skips],
    }


def put_first(service, wanted, on):
    """Look at this show before the others (or not): the choice the automatic work's own order reads."""
    key = wanted.partition(":")[2]
    with service.registry.settings.locked():  # two shows chosen at once are both kept
        chosen = [k for k in service.autopilot.analyse_first() if k != key]
        service.autopilot.update_settings({"analyse_first_shows": [*chosen, key] if on else chosen})


# ── what it did by itself, and what it is doing ──────────────────────────────────────────────────────────────────


def automatic(service, now=None):
    """What Reprise put into Plex by itself in the last weeks, newest first, one entry per episode and send."""
    if service.publisher is None:
        return []
    since = (time.time() if now is None else now) - ACTIVITY_DAYS * 86400
    rows = approvals.recent_automatic(service, since=since, limit=ACTIVITY_LIMIT)
    where = service.store.places({r["media_version_id"] for r in rows})
    return [
        {
            "id": r["change_id"],
            "at": r["sent_at"],
            "episode": _head(r["media_version_id"], *where[r["media_version_id"]]),
            "kinds": r["kinds"],
        }
        for r in rows
        if r["media_version_id"] in where
    ]


def take_back(service, change_id):
    """Undo one thing Reprise did by itself. ``None`` when it worked, else the sentence that says why not."""
    changes = [r for r in approvals.recent_automatic(service, limit=ACTIVITY_LIMIT) if r["change_id"] == change_id]
    if not changes:
        raise KeyError(change_id)
    failed = approvals.undo(service, changes)["failed"]
    return failed[0]["reason"] if failed else None


def problems(service):
    """What needs a person: ``[{"id", "title", "text", "do"}]``. ``do`` is what its button does: ``carry_on`` puts the
    work Reprise stopped back to work, ``look`` opens the episode it is about, None when nothing helps but the cause."""
    autopilot = getattr(service, "autopilot", None)
    if autopilot is None:
        return []
    held = _held_jobs(service)
    seen = set(autopilot.state.get(SEEN_JOBS, []))
    found = [
        {
            "id": f"job:{job.id}",
            "title": f"{BESIDES[job.kind]} stopped",
            "text": job.error or "It broke off before it was finished.",
            "do": None,
            "episode": None,
        }
        for job in service.job_manager.get_all_jobs()
        if job.kind in BESIDES
        and job.status.value == "failed"
        and not (job.config or {}).get("parent_job_id")
        and job.id not in seen
    ][-SHOWN_FAILURES:]
    if held:
        found.append(
            {
                "id": "paused",
                "title": "Some work stopped",
                "text": "Reprise stopped it because it kept breaking off before an episode was finished.",
                "do": "carry_on",
                "episode": None,
            }
        )
    for key in autopilot.concerns.open_keys():
        kind, _, about = key.partition(":")
        if kind == "paused" or kind.startswith(("show-pattern", "ability", GROWING_KEY)):
            continue  # the first is above; the others are news about how it works, with nothing for him to do
        title, text = autopilot.state.get(autopilot.concerns._PREFIX + key)
        episode = about if kind in (UNCERTAIN_KEY, LOCAL_FAILED_KEY) else None
        found.append({"id": key, "title": title, "text": text, "do": "look" if episode else None, "episode": episode})
    return found


def _held_jobs(service):
    """The analyses Reprise paused by itself and that still wait for the owner."""
    waiting = {job.id for job in service.job_manager.get_all_jobs() if job.paused}
    return [key for key in service.autopilot.concerns.open_keys("paused:") if key.partition(":")[2] in waiting]


def settle(service, problem_id):
    """The owner dealt with a problem: carry on with the work that was held, or take a seen notice off the list."""
    concerns = service.autopilot.concerns
    if problem_id.startswith("job:"):
        # Only the notice goes: the piece of work keeps its history, its log and any new try it has waiting.
        with _SEEN_LOCK:
            there = {job.id for job in service.job_manager.get_all_jobs()}
            seen = [i for i in service.autopilot.state.get(SEEN_JOBS, []) if i in there]
            service.autopilot.state.put(SEEN_JOBS, [*seen, problem_id.partition(":")[2]])
        return
    if problem_id != "paused":
        concerns.resolve(problem_id, quiet=True)
        return
    for key in _held_jobs(service):
        service.control_job(key.partition(":")[2], "resume")
        concerns.resolve(key, quiet=True)


def work(service, now=None):
    """What Reprise is doing: ``{"held", "until", "episode", "share", "waiting", "besides"}``. ``held`` says who stopped
    it (``you``, ``quiet``: the hours he keeps free, or ``watching``), ``episode`` the one it looks at now, and
    ``besides`` the other work that is under way or waits its turn."""
    settings, autopilot = service.registry.settings, service.autopilot
    reasons = settings.processing_pause_reasons
    held = next((word for reason, word in HELD.items() if reason in reasons), None)
    running = next(
        (j for j in service.job_manager.get_all_jobs() if j.kind == "reprise" and j.status.value == "running"), None
    )
    queue = ((running.config or {}).get(recovery.QUEUE_KEY) or {}) if running else {}
    version_id = queue.get("running")
    where = service.store.places([version_id]) if version_id else {}
    return {
        "held": held,
        "until": _quiet_until(settings.get("quiet_hours"), now) if held == "quiet" else None,
        "episode": _head(version_id, *where[version_id]) if version_id in where else None,
        "share": round(running.progress.percent / 100, 3) if running else None,
        "waiting": autopilot.status()["queue_length"],
        "besides": [
            {
                "id": job.id,
                "name": BESIDES[job.kind],
                "about": job.library_name or "",
                "state": "paused" if job.paused else "working" if job.status.value == "running" else "waiting",
                "share": round(job.progress.percent / 100, 3) if job.status.value == "running" else None,
            }
            for job in service.job_manager.get_all_jobs()
            if job.kind in BESIDES and job.status.value in ("running", "pending")
        ],
    }


BESIDES = {"previews": "Preview pictures", "loudness": "Loudness"}
SHOWN_FAILURES = 5
SEEN_JOBS = "seen_stopped_jobs"  # the stopped work whose notice the owner put away
_SEEN_LOCK = threading.Lock()
HELD = {"manual": "you", "quiet_hours": "quiet", "plex_playing": "watching"}


def _quiet_until(quiet_hours, now=None):
    """``07:00``: when the hours he keeps free end; None when they never do."""
    now = now or datetime.now()
    mask, minute, week = quiet_hours_weekly_mask(quiet_hours), now.weekday() * 1440 + now.hour * 60 + now.minute, 10080
    left = next((i for i in range(1, week) if not mask >> ((minute + i) % week) & 1), None)
    if left is None:
        return None
    return f"{(minute + left) % 1440 // 60:02d}:{(minute + left) % 60:02d}"


def jobs(service, limit=40):
    """The latest pieces of work, newest first, for the technical list."""
    found = sorted(service.job_manager.get_all_jobs(), key=lambda j: j.created_at or "", reverse=True)[:limit]
    return [
        {
            "id": j.id,
            "name": j.library_name or "Work",
            "status": "paused" if j.paused else j.status.value,
            "at": j.created_at,
            "files": len((j.config or {}).get("media_version_ids") or []),
            "error": j.error or None,
        }
        for j in found
    ]
