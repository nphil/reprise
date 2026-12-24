"""Value types shared by detection, review and clients."""

from dataclasses import dataclass
from math import sqrt


@dataclass(frozen=True)
class PlaybackIdentity:
    plex_machine_identifier: str
    rating_key: str
    media_id: str
    part_id: str
    part_key: str
    part_size_bytes: int
    duration_ms: int
    audio_stream_id: str


@dataclass(frozen=True)
class MediaVersion:
    id: str
    canonical_path: str
    size_bytes: int
    mtime_ns: int
    ctime_ns: int
    duration_ms: int
    stream_signature: str
    device: int | None = None
    inode: int | None = None
    digest_assurance: str = "stat-only"
    digest: str | None = None


@dataclass(frozen=True)
class Evidence:
    id: str
    start_ms: int
    end_ms: int
    modality: str
    verdict: str
    reason_code: str
    reason: str
    reference_version_id: str | None
    reference_start_ms: int | None
    reference_end_ms: int | None
    metrics: dict


# A range's origin when it is a suggestion no comparison of episodes confirmed: Plex's own intro/credits marker
# (``plex``), or the times an online database (IntroDB, SkipDB, TheIntroDB) gives for the episode (``online``). A
# suggestion is never eligible to skip until the owner approves that exact range. When Plex and a database agree it is
# one suggestion, origin ``plex`` (Plex already has the marker), naming both in ``suggested_by``.
# Who the journal and the review records name for what Reprise did by itself; a person's carry their own name.
AUTO_ACTOR = "reprise-auto"

ORIGIN_PLEX = "plex"
ORIGIN_ONLINE = "online"
SUGGESTION_ORIGINS = (ORIGIN_PLEX, ORIGIN_ONLINE)
REASON_PLEX_SUGGESTION = "plex_suggestion"
REASON_ONLINE_SUGGESTION = "online_suggestion"

# The owner's own exact skip for one kind (intro or credits): origin ``owner``, a skip, approved and locked. It is not
# a finding of the analysis, so nothing has to confirm it: the owner's word stands in for the evidence, and it
# replaces every other skip of its kind. (Origin ``manual`` stays what it was: a scene the owner protects.)
ORIGIN_OWNER = "owner"
REASON_OWNER_SPAN = "owner_span"
# An owner span the owner gave with "a scene follows": its credits end where they said, although that is in the last
# seconds of the file, so no rule runs them on to the end or refuses them for stopping short of it.
REASON_SCENE_FOLLOWS = "owner_span_scene_follows"
# An owner span the owner gave knowing that the file's chapters call part of it story: they saw the pictures, so no
# check refuses it for the chapter titles, and nothing widens it. One skip can carry both words.
REASON_OVER_CHAPTER = "owner_span_chapter_says_story"
REASON_SCENE_FOLLOWS_OVER_CHAPTER = "owner_span_scene_follows_chapter_says_story"
# An owner span the owner gave knowing that the file's chapters call part of it story: they saw the pictures, so no
# check refuses it for the chapter titles, and nothing widens it. One skip can carry both words.
REASON_OVER_CHAPTER = "owner_span_chapter_says_story"
REASON_SCENE_FOLLOWS_OVER_CHAPTER = "owner_span_scene_follows_chapter_says_story"


@dataclass(frozen=True)
class DecisionRange:
    id: str
    kind: str
    action: str
    start_ms: int
    end_ms: int
    review_status: str
    locked: bool
    origin: str
    reason_code: str
    reason: str
    evidence_ids: tuple[str, ...]
    audio_stream_ids: tuple[str, ...]
    terminal: bool = False
    # Who suggested a suggestion range, in display order ("Plex", "IntroDB", ...); empty on every other range, and on
    # Plex suggestions stored before online databases were used (those are Plex's).
    suggested_by: tuple[str, ...] = ()


def is_owner_span(r: DecisionRange) -> bool:
    """Whether a range is the exact skip the owner set for its kind (see ``ORIGIN_OWNER``)."""
    return r.action == "skip" and r.origin == ORIGIN_OWNER


def scene_follows(r: DecisionRange) -> bool:
    """Whether the owner said a scene follows this exact skip (see ``REASON_SCENE_FOLLOWS``)."""
    return is_owner_span(r) and r.reason_code in (REASON_SCENE_FOLLOWS, REASON_SCENE_FOLLOWS_OVER_CHAPTER)


def chapter_says_story(r: DecisionRange) -> bool:
    """Whether the owner set this exact skip over what the file's chapters call story (see ``REASON_OVER_CHAPTER``)."""
    return is_owner_span(r) and r.reason_code in (REASON_OVER_CHAPTER, REASON_SCENE_FOLLOWS_OVER_CHAPTER)


def owner_reason(said_scene_follows: bool, said_chapter_says_story: bool) -> str:
    """The reason code of an owner span, carrying what the owner said about it."""
    if said_chapter_says_story:
        return REASON_SCENE_FOLLOWS_OVER_CHAPTER if said_scene_follows else REASON_OVER_CHAPTER
    return REASON_SCENE_FOLLOWS if said_scene_follows else REASON_OWNER_SPAN


@dataclass(frozen=True)
class AnalysisResult:
    media_version_id: str
    analysis_id: str
    result_revision: int
    analysis_status: str
    freshness: str
    evidence_signature: str
    policy_version: str
    ranges: tuple[DecisionRange, ...]
    evidence: tuple[Evidence, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CandidateWindow:
    kind: str
    start_ms: int
    end_ms: int
    source: str


@dataclass(frozen=True)
class OnlineWindow:
    """Where online databases put one episode's intro or credits, read on that file's own clock.

    ``sources`` names every database that gave these times (agreeing within a few seconds), best first; ``dissent``
    names those that gave the same kind other times and were left out."""

    kind: str
    start_ms: int
    end_ms: int
    sources: tuple[str, ...]
    dissent: tuple[str, ...] = ()
    note: str = ""  # a sentence for the owner about this time (the show's other episodes disagree with it), else empty


@dataclass(frozen=True)
class Lesson:
    """One thing a show's owner-confirmed episodes taught about reading its sources (see ``patterns``).

    ``what`` is ``edge`` (the owner's ``edge`` of a ``kind`` is this ``role``'s edge plus ``delta_ms``; for credits ending
    at the end of the file, ``final`` says the owner's credits run to the very end whenever the source's end lies
    ``gap_lo_ms`` to ``gap_hi_ms`` before it) or ``length`` (the owner's span is ``length_ms`` long). It held in
    ``episodes`` of the ``of`` episodes it was looked for in."""

    kind: str
    what: str
    edge: str = ""
    role: str = ""
    delta_ms: int = 0
    final: bool = False
    gap_lo_ms: int = 0
    gap_hi_ms: int = 0
    length_ms: int = 0
    episodes: int = 0
    of: int = 0
    spread_ms: int = 0  # how far apart, at most, the edges it held on were

    @property
    def floor(self) -> float:
        """The share of episodes it can be counted on to hold on: the lower end (90 % confidence) of what it held on, so that
        a habit seen in 3 of 3 episodes counts for less than one seen in 12 of 12, and 6 of 7 for little."""
        if not self.of:
            return 0.0
        z, n, p = 1.2816, self.of, self.episodes / self.of
        return (p + z * z / (2 * n) - z * sqrt(p * (1 - p) / n + z * z / (4 * n * n))) / (1 + z * z / n)


@dataclass(frozen=True)
class AnalysisDraft:
    evidence: tuple[Evidence, ...]
    ranges: tuple[DecisionRange, ...]
    status: str
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class ClientPrincipal:
    id: str
    name: str
    scopes: tuple[str, ...]


class AnalysisRefused(ValueError):
    """A request the owner can put right; the message is a plain sentence that is safe to show as is."""


class ReviewRefused(ValueError):
    """A review the client can put right; the message is a plain sentence that is safe to show as is."""


class ReportRefused(ValueError):
    """A report request the client can put right (no such show, several shows match); the message is a plain
    sentence that is safe to show as is."""


class PublicationRefused(ValueError):
    """A change the owner asked to send that Reprise will not make, or that has nothing to send (an exact skip Plex
    already has); the message is a plain sentence that is safe to show as is."""


class NothingToPublish(PublicationRefused):
    """Plex already holds exactly what was approved, so there is nothing to send. Not a failure: the owner is told so."""
