"""Set or remove one skip of one episode in a single step, and take it back (``docs/reprise-api.md``).

The owner's answer is saved with the same calls "To approve" uses (``approvals.decide``, ``service.review``,
``store.save_no_skip``) and reaches Plex through the same publish path (``approvals._send_one``: backup first, journal,
read back). A change that cannot be sent at once stays ``pending`` in ``reprise_owner_changes``, and the next automatic
pass sends it by itself before anything Reprise sends on its own (``autosend.QueuedSender``), whether or not automatic
sending is on.

One record per change: the files it covers, what each held before and after it, and where the publication journal
stood, so an undo can put Plex back to what it held then. A newer change of the same kind of the same episode replaces
the older record.

Several pages can be open on one episode. Each request therefore looks at the answer that stands and writes the new one,
on every copy, in one turn (``store.locked``); sending comes after it, and takes back only what is still its own.
"""

from __future__ import annotations

import json
import threading
import time
import uuid

from loguru import logger

from . import chapters, credits_rules
from .approvals import (
    KINDS,
    OWNER,
    _backup,
    _exact,
    _hold_edits,
    _kept,
    _plex_view,
    _send_one,
    decide,
)
from .models import AUTO_ACTOR, ReviewRefused, chapter_says_story, is_owner_span, scene_follows
from .policy import final_credits_end, span_limit
from .report import TOLERANCE_MS
from .store import SUGGESTION_ACKNOWLEDGMENT, RevisionConflict

SEND, REMOVE, RESTORE = "send", "remove", "restore"  # what a pending change still has to do in Plex
_ONE_FOR_ALL = (
    "Plex has another version of this episode that can't take this (it may be shorter), and keeps one skip for both."
)
_sending = threading.Lock()  # one change is written to Plex at a time


class Refused(Exception):
    """A request this module will not carry out: the HTTP ``status``, a short ``code``, one plain sentence, and any
    further fields of the answer."""

    def __init__(self, status, code, message, **extra):
        super().__init__(message)
        self.status, self.code, self.extra = status, code, extra


def _changed(message="This episode's skips changed since you looked. Look again."):
    return Refused(409, "changed", message)


# ── what an episode holds ────────────────────────────────────────────────────────────────────────────────────────


def _version(service, version_id):
    version = service.store.get_media(version_id) if isinstance(version_id, str) else None
    if version is None or not service._bindings(version_id):
        raise Refused(404, "not_found", "Reprise does not know this episode.")
    return version


def _revision(service, version_id):
    stored = service.store.get_result(version_id)
    return stored.result_revision if stored else 0


def _check(service, version_id, kind):
    version = _version(service, version_id)
    if kind not in KINDS:
        raise Refused(400, "invalid", "Say whether this is the intro or the credits.")
    return version


def _said_span(r):
    """``[start, end, a scene follows]`` of an owner span, and a fourth ``True`` when it was set over what the chapters
    call story (absent otherwise, as in the changes kept before that word existed)."""
    return [r.start_ms, r.end_ms, scene_follows(r), *([True] if chapter_says_story(r) else [])]


def _answer(service, version_id, kind):
    """What the owner's answer for ``kind`` of this file is now: their exact skips, the other skips approved, and
    their "no skip here"."""
    stored = service.store.get_result(version_id)
    ranges = [r for r in (stored.ranges if stored else ()) if r.kind == kind and r.review_status == "approved"]
    return {
        "spans": sorted(_said_span(r) for r in ranges if is_owner_span(r)),
        "approved": [r.id for r in ranges if r.action == "skip" and not is_owner_span(r)],
        "no_skip": service.store.no_skip([version_id]).get(version_id, {}).get(kind),
    }


def seen(service, version_id, kind):
    """A name for the owner's answer for ``kind`` of this episode as it stands, on every copy of it (one can refuse what
    the others took): their skips, and whether they said there is none. The same answer always has the same name. A page
    sends back the one it was given with a change, so a change is never made on top of an answer it did not show."""
    store = service.store
    copies = sorted((version_id, *store.other_copies(version_id)))
    none, answers = store.no_skip(copies), []
    for copy_id in copies:
        stored = store.get_result(copy_id)
        skips = [
            [*_said_span(r), is_owner_span(r)]
            for r in (stored.ranges if stored else ())
            if r.kind == kind and r.action == "skip" and r.review_status == "approved"
        ]
        answers.append([sorted(skips), kind in none.get(copy_id, {})])
    return json.dumps(answers)


def _base(service, version_id, kind, expected_revision, on_top_of):
    """The revision a change is made on, asked in the same turn as it is made: refused when the episode is not at
    ``expected_revision`` any more, or the owner's answer is not the one named ``on_top_of``."""
    revision = _revision(service, version_id)
    if expected_revision not in (None, revision) or on_top_of not in (None, seen(service, version_id, kind)):
        raise _changed()
    return revision


def _same(answer, other):
    return answer["spans"] == other["spans"] and (answer["no_skip"] is None) == (other["no_skip"] is None)


def _restore(service, kind, before):
    """Put each file's answer for ``kind`` back to ``before`` (``{version_id: _answer}``)."""
    store = service.store
    for version_id, answer in before.items():
        stored = store.get_result(version_id)
        if stored is None:
            continue
        sound = service.analysis_sound(stored)
        wanted = {tuple(span) for span in answer["spans"]}
        edits, have, changed = _hold_edits(stored.ranges), set(), False
        for r in stored.ranges:
            if r.kind != kind or r.action != "skip":
                continue
            span = tuple(_said_span(r))
            if is_owner_span(r):
                if r.review_status == "approved":
                    if span in wanted:
                        have.add(span)
                    else:
                        edits[r.id]["review_status"], changed = "rejected", True
            elif sound and r.id in answer["approved"] and r.review_status != "approved":
                edits[r.id].update({"review_status": "approved", SUGGESTION_ACKNOWLEDGMENT: True})
                changed = True
        extra = [_exact(kind, *span) for span in sorted(wanted - have)]
        if changed or extra:
            service.review(version_id, stored.result_revision, [*edits.values(), *extra], OWNER, own_times=True)
        else:
            store.bump_revision(version_id)
        record = answer["no_skip"]
        if record is None:
            store.forget_no_skip_of(version_id, kind)
        else:
            store.save_no_skip([version_id], kind, record["change_id"], record["spans"], record["removed_at"])
            store.accept_no_skip_again([version_id], kind, record["accepted"])


# ── keeping and sending ──────────────────────────────────────────────────────────────────────────────────────────


def _record(service, change_id, version_id, kind, before, mark, pending, restore_from=None):
    """Keep this change and let it replace the older one of this kind of this episode."""
    store = service.store
    episode = store.episode_keys([version_id])[version_id]
    older = store.owner_changes(episode, kind)
    for old in older:
        store.update_owner_change(old["id"], superseded=1, pending=None)
    change = {
        "id": change_id,
        "episode": episode,
        "kind": kind,
        "version_id": version_id,
        "at": time.time(),
        "pending": pending,
        "tries": 0,
        "data": {
            "copies": list(before),
            "before": before,
            "after": {v: _answer(service, v, kind) for v in before},
            "mark": mark,
            "restore_from": restore_from,
            # what the change this one replaces had not sent yet, which an undo of this one takes up again
            "replaced": [
                {"id": o["id"], "pending": o["pending"], "restore_from": o["data"]["restore_from"]} for o in older
            ],
        },
    }
    store.save_owner_change(change)
    return change


def _forget(service, change):
    """Take back a change that still stands and that Plex will never take: the answers as they were, the replaced record
    in force again."""
    store = service.store
    _restore(service, change["kind"], change["data"]["before"])
    store.delete_owner_change(change["id"])
    for old in change["data"]["replaced"]:
        store.update_owner_change(old["id"], superseded=0, pending=old["pending"])


def _held(service):
    """Why nothing may be written to Plex right now, or None."""
    playback = getattr(service.autopilot, "playback", None)
    if playback is not None and (held := playback.send_hold()):
        return held.removeprefix("Waiting: ")
    if service.publisher.unfinished_writes():
        return "A change to Plex was cut off and has to be checked first."
    return None


def _push(service, change, now=None):
    """Write one pending change to Plex. ``(state, why)``: ``in_plex``, ``saved`` (sending is switched off),
    ``waiting``, ``unreachable`` (waiting, and Plex can't be reached at all), ``failed`` (Plex will not take it, or a
    newer answer took its place) or ``uncertain``. Only ``in_plex`` and ``uncertain`` settle the record here."""
    publisher, version_id, kind = service.publisher, change["version_id"], change["kind"]
    if publisher is None or not publisher.writes_enabled:
        return "saved", None
    if held := _held(service):
        return "waiting", held
    if not _sending.acquire(blocking=False):
        return "waiting", "Another change is being sent to Plex."
    try:
        _backup(service, [version_id], now)
        remove, restore = (), None
        if change["pending"] == REMOVE:
            remove = (kind,)
        elif change["pending"] == RESTORE:
            to, written = change["data"]["restore_from"]
            restore = (to, kind, written)
        for _ in range(3):
            started, revision = time.time(), _revision(service, version_id)
            status, detail = _send_one(
                service, version_id, remove=remove, restore=restore, still=lambda: _stands(service, change)
            )
            # Refused only because the episode changed on the way (its other skip was set, an analysis ended)? Again.
            if status != "failed" or revision == _revision(service, version_id) or not _stands(service, change):
                break
    except ReviewRefused as refused:
        return "waiting", str(refused)
    except Exception:
        logger.opt(exception=True).warning("Reprise could not send a change you made. It will try again")
        return "waiting", "Something unexpected stopped it."
    finally:
        _sending.release()
    if status in ("sent", "already"):
        _sent(service, change, started)
        return "in_plex", None
    if status == "uncertain":
        service.store.update_owner_change(change["id"], pending=None)
        return "uncertain", detail
    return {"later": "waiting", "unreachable": "unreachable", "failed": "failed"}[status], detail


def _sent(service, change, started):
    """Settle a change that reached Plex, and every other approval of the episode that went with it: a send writes
    all of them at once. One given after the send ``started`` is still to be sent."""
    store = service.store
    store.update_owner_change(change["id"], pending=None)
    if change["pending"] != SEND:
        return
    for other in store.owner_changes():
        if (
            other["episode"] == change["episode"]
            and other["pending"] == SEND
            and other["at"] <= started
            and _wanted(service, other)
        ):
            store.update_owner_change(other["id"], pending=None)


def _wanted(service, change):
    """Whether the answer this change gave still stands (it may have been taken back elsewhere)."""
    version_id = change["version_id"]
    return _same(_answer(service, version_id, change["kind"]), change["data"]["after"][version_id])


def _stands(service, change):
    """Whether this change is still the owner's last word on this kind of the episode."""
    kept = service.store.owner_change(change["id"])
    return kept is not None and not kept["superseded"] and _wanted(service, change)


def send_pending(service, change, now):
    """One pending change in the automatic pass: ``(state, why)`` as ``_push``, or ``("gone", None)`` when there is
    nothing left to send. A change that did not go is put off, longer each time it fails."""
    version_id = change["version_id"]
    if not service._bindings(version_id) or not _wanted(service, change):
        service.store.update_owner_change(change["id"], pending=None)
        return "gone", None
    state, why = _push(service, change, now)
    if state in ("waiting", "unreachable", "failed"):
        tries = change["tries"] + 1
        if state == "failed":
            wait = min(60 * 2 ** min(tries, 10), 6 * 3600)
        else:
            wait = 0 if tries == 1 else min(60 * 2 ** min(tries - 2, 10), 600)
        service.store.update_owner_change(change["id"], tries=tries, retry_after=now + wait, reason=why)
    return state, why


def pending(service):
    """The changes the owner made that have not reached Plex yet, oldest first."""
    return service.store.owner_changes()


def _response(service, change, state, why):
    """The answer for a change that was kept. One Plex will not take is undone and refused instead; one that a newer
    answer replaced while it was being sent is refused as changed, and the newer one stays."""
    store, version_id, kind = service.store, change["version_id"], change["kind"]
    with store.locked():
        if not _stands(service, change):
            raise _changed()
        if state == "failed":
            _forget(service, change)
            raise Refused(422, "refused", why)
        if state == "unreachable":
            state = "waiting"
        if state in ("waiting", "saved") and why:
            store.update_owner_change(change["id"], reason=why)
        stored = store.get_result(version_id)
        name = seen(service, version_id, kind)
    ranges = stored.ranges if stored else ()
    his = [r for r in ranges if r.kind == kind and is_owner_span(r) and r.review_status == "approved"]
    spans = sorted((r.start_ms, r.end_ms) for r in his)
    if state == "in_plex":
        message = f"Saved. Plex has no {kind} skip here now." if change["pending"] == REMOVE else "Saved and in Plex."
        if change["pending"] == RESTORE:
            message = "Undone. Plex is back to how it was."
    elif state == "saved":
        message = "Saved. Sending to Plex is switched off in Settings, so it is not in Plex yet."
    elif state == "waiting":
        message = _kept(why)
    else:
        state, message = "waiting", why
    return {
        "state": state,
        "message": message,
        "skip": {"kind": kind, "start_ms": spans[0][0], "end_ms": spans[0][1]} if spans else None,
        "revision": stored.result_revision if stored else 0,
        "seen": name,
        "undo": change["id"],
    }


# ── the three requests ───────────────────────────────────────────────────────────────────────────────────────────


def set_skip(
    service,
    version_id,
    kind,
    start_ms,
    end_ms,
    *,
    scene_follows=False,
    chapter_says_story=False,
    expected_revision=None,
    on_top_of=None,
):
    """Set the owner's own skip for this episode, on every copy of it, and send it."""
    version = _check(service, version_id, kind)
    if type(start_ms) is not int or type(end_ms) is not int or not 0 <= start_ms < end_ms <= version.duration_ms:
        raise Refused(400, "invalid", "Say where the skip starts and ends, inside the episode.")
    said = bool(scene_follows) and kind == "credits"
    over = bool(chapter_says_story) and kind == "credits"
    if limit := span_limit(kind, start_ms, end_ms, version.duration_ms, owner=True):
        raise Refused(422, "refused", limit[0].upper() + limit[1:] + ".")
    if kind == "credits":
        _ask(version, start_ms, end_ms, said, over)
    with service.store.locked():
        revision = _base(service, version_id, kind, expected_revision, on_top_of)
        before = {v: _answer(service, v, kind) for v in (version_id, *service.store.other_copies(version_id))}
        mark = service.publisher.journal_mark() if service.publisher else 0
        try:
            made = decide(
                service,
                version_id,
                revision,
                kind,
                "skip",
                start_ms=start_ms,
                end_ms=end_ms,
                scene_follows=said,
                chapter_says_story=over,
            )
        except RevisionConflict as exc:
            raise _changed() from exc
        except (ReviewRefused, ValueError) as exc:
            raise Refused(422, "refused", str(exc)) from exc
        if len(made["undo"]["copies"]) < len(before) - 1:
            _restore(service, kind, before)
            raise Refused(422, "refused", _ONE_FOR_ALL)
        change = _record(service, uuid.uuid4().hex, version_id, kind, before, mark, SEND)
    return _response(service, change, *_push(service, change))


def _ask(version, start_ms, end_ms, said_scene_follows, said_over_chapter):
    """Ask for the owner's word where only that can tell these credits are right: a scene that follows credits stopping
    just short of the end, and story the file's chapters put inside them. One question per answer, so a skip that needs
    both words is asked twice."""
    from ..gpu.ffmpeg_capabilities import ffmpeg_binary
    from .media import paired_ffprobe

    marks = chapters.read(paired_ffprobe(ffmpeg_binary()), version.canonical_path)
    end = final_credits_end("credits", end_ms, version.duration_ms, not said_scene_follows, marks)
    if (
        not said_scene_follows
        and end < version.duration_ms
        and credits_rules.stops_short(end, version.duration_ms, marks)
    ):
        raise Refused(
            422,
            "near_end",
            "These credits stop just before the end. Does a scene follow them?",
            ask="scene_follows",
        )
    if not said_over_chapter and credits_rules.skips_story(start_ms, end, version.duration_ms, marks):
        raise Refused(
            422,
            "chapter_story",
            "The file's chapters call part of this story: skip it anyway?",
            ask="chapter_says_story",
        )


def remove_skip(service, version_id, kind, *, expected_revision=None, on_top_of=None):
    """ "This episode has no intro (or credits)": no skip of this kind on any copy, and Plex's own one goes too."""
    _check(service, version_id, kind)
    store = service.store
    change_id, now = uuid.uuid4().hex, time.time()
    with store.locked():
        _base(service, version_id, kind, expected_revision, on_top_of)
        before = {v: _answer(service, v, kind) for v in (version_id, *store.other_copies(version_id))}
        mark = service.publisher.journal_mark() if service.publisher else 0
        for copy_id in before:
            stored = store.get_result(copy_id)
            sound = bool(stored) and service.analysis_sound(stored)
            rejected = [
                r.id
                for r in (stored.ranges if stored else ())
                if r.action == "skip"
                and r.kind == kind
                and r.review_status == "approved"
                and (is_owner_span(r) or sound)
            ]
            try:
                if rejected:
                    edits = _hold_edits(stored.ranges)
                    for range_id in rejected:
                        edits[range_id]["review_status"] = "rejected"
                    service.review(copy_id, stored.result_revision, list(edits.values()), OWNER, own_times=True)
                else:
                    store.bump_revision(copy_id)
            except (RevisionConflict, ReviewRefused, ValueError) as exc:
                if copy_id == version_id:  # the first of them: nothing was written yet
                    raise Refused(422, "refused", str(exc)) from exc
                _restore(service, kind, before)
                raise Refused(422, "refused", _ONE_FOR_ALL) from exc
            store.save_no_skip([copy_id], kind, f"owner:{change_id}", [], now)
        change = _record(service, change_id, version_id, kind, before, mark, REMOVE)
    return _response(service, change, *_push(service, change))


def undo(service, token):
    """Put the answer and Plex back to how they were before the change ``token`` names."""
    store = service.store
    with _sending, store.locked():  # a send on its way ends first: whether it arrived decides what is left to undo
        old = store.owner_change(token) if isinstance(token, str) else None
        if old is None:
            raise Refused(404, "not_found", "Reprise does not know that change.")
        kind, version_id, data = old["kind"], old["version_id"], old["data"]
        _version(service, version_id)
        current = {v: _answer(service, v, kind) for v in data["copies"]}
        if old["superseded"] or not all(_same(current[v], data["after"][v]) for v in current):
            raise _changed("Something newer was set for this episode since, so this is not undone.")
        mark = service.publisher.journal_mark() if service.publisher else 0
        source = service.publisher.first_change_since(data["mark"], data["copies"], kind) if service.publisher else None
        _restore(service, kind, data["before"])
        waiting = next((o for o in data["replaced"] if o["pending"]), None)
        restore_from = None
        if waiting and not (source and waiting["pending"] == RESTORE):
            # the change before this one never reached Plex: that is what is still to be done
            todo, restore_from = waiting["pending"], waiting["restore_from"]
        elif source:  # Plex goes back to before this change, or before the one an earlier, unsent undo was taking back
            todo, restore_from = RESTORE, [waiting["restore_from"][0] if waiting else source, source]
        else:
            todo = None
        change = _record(service, uuid.uuid4().hex, version_id, kind, current, mark, todo, restore_from)
    if todo is None:
        answer = _response(service, change, "in_plex", None)
        return {**answer, "message": "Undone."}
    return _response(service, change, *_push(service, change))


def episode_view(service, version_id):
    """The episode and every skip it has or is about to have, with who set it and whether it is in Plex."""
    version = _version(service, version_id)
    store, publisher = service.store, service.publisher
    meta = service._bindings(version_id)[0][2]
    markers = _plex_view(service, [(version_id, meta)])[0].get(version_id)
    stored = store.get_result(version_id)
    episode = store.episode_keys([version_id])[version_id]
    changes = {c["kind"]: c for c in store.owner_changes(episode) if c["pending"]}
    sent = publisher.sent_spans([version_id, *store.other_copies(version_id)]) if publisher else []
    mine = store.person_range_ids(version_id)
    writes = bool(publisher and publisher.writes_enabled)

    def near(kind, start, end, spans):
        return next(
            (
                s
                for s in spans
                if s[0] == kind and abs(s[1] - start) <= TOLERANCE_MS and abs(s[2] - end) <= TOLERANCE_MS
            ),
            None,
        )

    in_plex = None if markers is None else [(m["kind"], m["start_ms"], m["end_ms"]) for m in markers]
    skips = []
    for kind in KINDS:
        change = changes.get(kind)
        if change and change["pending"] == REMOVE:
            continue
        approved = [
            r
            for r in (stored.ranges if stored else ())
            if r.kind == kind and r.action == "skip" and r.review_status == "approved"
        ]
        owned = [r for r in approved if is_owner_span(r)]
        held = [s for s in (in_plex or ()) if s[0] == kind]
        waiting = "waiting" if writes else "saved"
        if owned or (not held and approved):
            for r in owned or approved:
                there = near(kind, r.start_ms, r.end_ms, sent if in_plex is None else in_plex)
                skips.append(
                    {
                        "kind": kind,
                        "start_ms": r.start_ms,
                        "end_ms": r.end_ms,
                        "set_by": "you" if r.id in mine else "reprise",
                        "state": "in_plex" if there else waiting if change else "saved",
                    }
                )
            continue
        for _, start, end in held if in_plex is not None else [s[:3] for s in sent if s[0] == kind]:
            ours = near(kind, start, end, sent)
            skips.append(
                {
                    "kind": kind,
                    "start_ms": start,
                    "end_ms": end,
                    "set_by": "plex" if ours is None else "reprise" if ours[3] == AUTO_ACTOR else "you",
                    "state": waiting if change else "in_plex",
                }
            )
    skips.sort(key=lambda s: s["start_ms"])
    return {
        "episode": {
            "title": meta.get("title"),
            "show": meta.get("show_title"),
            "season": meta.get("season"),
            "episode": meta.get("episode"),
            "duration_ms": version.duration_ms,
        },
        "revision": stored.result_revision if stored else 0,
        "skips": skips,
    }
