"""Credits that run on through the next-episode preview (the ``preview_tail`` ability).

The owner runs an ending's skip through the preview to the end of the file. Without chapters Reprise's own answer stops
with the song, and the show's lesson that would take it further (``patterns``) may move an edge by
``consensus.TAUGHT_MS`` only. This goes further, up to ``MAX_GAP_MS``, on two conditions: the show's confirmed episodes
teach exactly that for this gap (``taught``), and the stretch it would add was looked at and is the preview, not story
(``look``).
"""

from __future__ import annotations

from collections.abc import Sequence

from . import chapters, consensus, patterns, postcredits, refine, replay, signals
from .models import Lesson

LOGIC = "preview-tail-1"  # raise it when a rule here changes: every confirmed episode is then looked at again
MAX_GAP_MS = 60_000  # a longer tail is more than a preview
MIN_EPISODES = 5  # confirmed episodes the show's lesson has to have held on
EARLY_MS = -1_500  # the answer can end a second or two late, with the preview's card already up
CARD_MS = (500, 2_000, 3_500)  # where the preview's card is looked for, from where the song ends
LAST_MS = 1_500  # how far before the end of the file its last picture is looked at
CARD = "preview"
BEFORE_CARD = ("credits", "black_logo")  # the song's last pictures, or the fade out of it
HEARD = 0.9  # share of the sound that has to be readable


def taught(case: replay.Case, answer: replay.Answer, lessons: Sequence[Lesson]) -> Lesson | None:
    """The lesson that runs ``answer``'s credits to the end of the file: a ``final`` one of a source that agrees with
    the answer, held often enough, whose gap this episode's source has. None when nothing teaches that, or when the
    answer's start, where the span written down starts too, has only one source behind it."""
    if not consensus.TAUGHT_MS < case.duration_ms - answer.end_ms <= MAX_GAP_MS:
        return None
    views = patterns.views(replay.opinions_of(case, ["credits"])["credits"])
    if len({role for role, start, _ in views if abs(start - answer.start_ms) <= consensus.TOLERANCE_MS}) < 2:
        return None
    agree = [
        (role, case.duration_ms - end)
        for role, start, end in views
        if abs(end - answer.end_ms) <= consensus.TOLERANCE_MS
        and (role == consensus.RUN or abs(start - answer.start_ms) <= consensus.TOLERANCE_MS)
    ]
    for lesson in lessons:
        if (lesson.kind, lesson.what, lesson.edge, lesson.final) != ("credits", "edge", "end", True):
            continue
        if lesson.episodes < MIN_EPISODES or lesson.floor < consensus.SETTLES:
            continue
        if any(role == lesson.role and lesson.gap_lo_ms <= gap <= lesson.gap_hi_ms for role, gap in agree):
            return lesson
    return None


def look(marks: Sequence, start_ms: int, end_ms: int, duration_ms: int, eyes) -> bool | None:
    """Whether what follows the song (``end_ms`` to the end of the file) is the next episode's preview and no story.
    None when that could not be seen: no model, or sound that does not read.

    The story-after-the-credits check alone cannot say it: a preview is footage of the story too. So the stretch must
    open on the preview's card with no story before it, end on something that is not story, hold no story chapter, and
    pass that check.
    """
    if any(end > end_ms + replay.EXACT_MS for _, end in chapters.story_after(marks, duration_ms)):
        return False
    heard_from = max(start_ms, duration_ms - postcredits.TAIL_MS)
    if len(eyes.samples(heard_from, duration_ms)) < HEARD * (duration_ms - heard_from) * signals.SAMPLE_RATE / 1000:
        return None
    try:
        early, *opening, last = eyes.scenes([*(end_ms + d for d in (EARLY_MS, *CARD_MS)), duration_ms - LAST_MS])
    except refine.OutOfBudget:
        return None
    if early is None or last is None or None in opening:
        return None
    # before the end only the card counts: the song's own pictures may look like anything
    first = CARD if early[0] == CARD else next((label for label, _ in opening if label not in BEFORE_CARD), None)
    if first != CARD or last[0] == refine.STORY:
        return False
    story = postcredits.detect(marks, start_ms, duration_ms, eyes)
    if eyes.unanswered:  # the check reads a frame the model did not answer as "no story"
        return None
    return story is None
