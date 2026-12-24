"""Review is independent of publication; legacy marker writes are not authorization."""

from dataclasses import replace

from .models import ORIGIN_PLEX, READS_AGAIN, NothingToPublish, PublicationRefused, is_owner_span, scene_follows
from .policy import blocked_sentence, clock, end_in_file, final_credits_end, owner_blockers, span_limit

NO_CURRENT_ANALYSIS = f"This episode's analysis isn't finished or is out of date. {READS_AGAIN}"


def reject_legacy_publication() -> None:
    """Stop all old marker publishers, including requests arriving at a Plex node."""
    from ..markers.publishers.base import PublishError

    raise PublishError("Legacy marker publication is disabled; use a reviewed Reprise publication")


def save_review(store, media_version_id, expected_revision, edits, actor):
    """Save owner decisions without publishing them to any media server."""
    return store.save_review(media_version_id, expected_revision, edits, actor)


def _not_sendable(approved, eligible):
    """Why the approved skips are not exactly what Reprise may send for this copy of the file, and what to do."""
    base = "Some approved skips can't be sent for this copy of the file."
    if not approved:
        return f"{base} Nothing is approved for this copy. Open the episode, check this copy and approve its skip."
    item = next(r for r in approved if r not in eligible)
    span = f"{clock(item.start_ms)} to {clock(item.end_ms)}"
    confirmed = [r for r in eligible if r.kind == item.kind and r.start_ms < item.end_ms and r.end_ms > item.start_ms]
    if confirmed:
        parts = " and ".join(f"{clock(r.start_ms)} to {clock(r.end_ms)}" for r in confirmed[:3])
        found = f"Reprise has only confirmed the {item.kind} from {parts}, not the approved {span}."
    else:
        found = f"Reprise hasn't confirmed any of the approved {item.kind} ({span}) in this copy."
    return f"{base} {found} Open the episode and adjust the skip to what is confirmed, or use Set a skip exactly, then send again."


def plex_projection(result, identity, eligible, plex_now=None, marks=(), *, spans_only=False):
    """Return exact approved skips Plex can represent, otherwise refuse.

    ``eligible`` must come from the central policy for this exact identity.
    A trimmed or split decision is not the approved representation. A range Plex itself suggested is already in
    Plex, so it is neither published nor counted: only what Reprise confirmed is a projection. The owner's own exact
    skip for a kind (an owner span) replaces every other skip of that kind, Plex's included: it is sent when its
    times differ from Plex's marker, and when they are the same there is nothing to send. ``marks`` are the file's chapters, which say where story starts in the last seconds. ``plex_now`` is the
    ``(kind, start_ms, end_ms)`` of each marker Plex holds right now (none when Plex holds none), for a caller that
    has read them. It is the truth about what Plex has, which the saved ranges are not: a re-analysis cuts Plex's
    suggestion away from under a span, and a span already sent is no suggestion at all. Without it Plex is taken to
    hold the ranges it suggested. With ``spans_only`` the analysis does not count (missing, failed or out of date):
    only ``eligible``, the skips a person set, can be written; the saved ranges still say what is protected.
    """
    if not spans_only and (result.analysis_status != "complete" or result.freshness != "current"):
        raise ValueError(NO_CURRENT_ANALYSIS)
    ranges = tuple(eligible) if spans_only else result.ranges
    spans = [r for r in ranges if is_owner_span(r) and r.review_status == "approved"]
    for span in spans:
        blockers = owner_blockers(result.ranges, span)
        if blockers:
            raise PublicationRefused(blocked_sentence(span, blockers))
    owned = {r.kind for r in spans}
    if plex_now is None:
        plex_now = {
            (r.kind, r.start_ms, r.end_ms) for r in result.ranges if r.action == "skip" and r.origin == ORIGIN_PLEX
        }
    plex_now = {*plex_now, *((k, start, end_in_file(k, end, identity.duration_ms)) for k, start, end in plex_now)}

    def sent(r):
        """Whether Reprise would write this range to Plex: an owner span unless Plex has exactly it already, and any
        other skip unless it is Plex's own or the owner's span replaced its kind."""
        if is_owner_span(r):
            end = final_credits_end(r.kind, r.end_ms, identity.duration_ms, not scene_follows(r), marks)
            return (r.kind, r.start_ms, end) not in plex_now
        # a range Plex serves exactly already needs no sending, so two copies of an episode agree whether or not each
        # one's own bookkeeping approved it (one copy approved and sent it earlier, the other never did)
        return r.origin != ORIGIN_PLEX and r.kind not in owned and (r.kind, r.start_ms, r.end_ms) not in plex_now

    approved = sorted(
        (r for r in ranges if r.action == "skip" and r.review_status == "approved" and sent(r)),
        key=lambda r: (r.start_ms, r.end_ms, r.id),
    )
    eligible = sorted((r for r in eligible if sent(r)), key=lambda r: (r.start_ms, r.end_ms, r.id))
    if spans and not approved:
        raise NothingToPublish("Plex already has exactly the skip you set, so there's nothing to send")
    if not approved and any(
        r.review_status == "approved" and (r.origin == ORIGIN_PLEX or (r.kind, r.start_ms, r.end_ms) in plex_now)
        for r in ranges
    ):
        raise NothingToPublish("Those suggestions are already in Plex, so there's nothing to send")
    if not approved or approved != eligible:
        raise ValueError(_not_sendable(approved, eligible))
    seen = set()
    previous = None
    merged = []
    for item in approved:
        # Pieces of one kind that touch exactly (one confirmed run split by evidence) are one Plex marker; any gap
        # between them is a protected moment Plex can't represent, so it still refuses.
        joins = previous is not None and previous.kind == item.kind and item.start_ms == previous.end_ms
        if item.kind not in ("intro", "credits") or (item.kind in seen and not joins):
            raise ValueError("Plex can't hold these skips exactly as they are")
        if (
            type(item.start_ms) is not int
            or type(item.end_ms) is not int
            or not 0 <= item.start_ms < item.end_ms <= identity.duration_ms
            or (previous is not None and item.start_ms < previous.end_ms)
        ):
            raise ValueError("The skips overlap, or have times that don't fit this episode")
        limit = span_limit(
            item.kind, item.start_ms, item.end_ms, identity.duration_ms, item.terminal, owner=is_owner_span(item)
        )
        if limit:
            raise ValueError(limit)
        if identity.audio_stream_id not in item.audio_stream_ids:
            raise ValueError("You haven't reviewed this audio track yet")
        runs_on = is_owner_span(item) and not scene_follows(item)
        item = replace(item, end_ms=final_credits_end(item.kind, item.end_ms, identity.duration_ms, runs_on, marks))
        if joins:
            merged[-1] = replace(merged[-1], end_ms=item.end_ms)
        else:
            merged.append(item)
        seen.add(item.kind)
        previous = item
    return tuple(merged)
