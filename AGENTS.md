# Reprise: rules for anyone changing it (people and AI agents)

Reprise finds intro and end-credits skips for the owner's Plex library and writes them to Plex.
User docs: `README.md`. Design and the safety gate: `DESIGN.md`. API: `docs/reprise-api.md`.
Open improvements, in priority order: `BACKLOG.md`. Release history: `CHANGELOG.md`.

## Prime directive

**The owner should have to check as little as possible.** Reprise works out skips by itself from what it can measure
(chapters, repeated theme audio, matched pictures, scene cuts, online lists, the owner's past decisions). It asks the
local vision model only for what it cannot settle that way. It puts something in front of the owner only when it is a
true edge case, meaning a question about story that the evidence cannot answer.

The other half of the directive matters just as much: **never send a wrong skip or cut story automatically.** When
Reprise is unsure, it says nothing and leaves Plex unchanged. Asking the owner about a guess is not a safe default.

## How improvements are made: one step at a time, never a regression

1. **One ability per change.** Each ability can be measured and switched off on its own.
2. **New abilities ship watch-only.** They record what they would have done next to what really happened, and send
   nothing. They promote themselves only after proving it: at least 30 real episodes and 7 days with 0 wrong and 0 story
   cuts, then one phone alert with "Keep it off", then on after 24 h. A later owner correction or undo demotes them
   again. Use this existing framework and do not build a second one.
3. **Replay gate before every release.** It replays every owner-confirmed skip through the new code and the current code.
   The new code must give 0 wrong would-sends and 0 story cuts, and no show may get worse. Record the numbers and the
   case count in the gate notes, because the case set grows and only like-for-like counts can be compared.
4. **Fix the rule, not the episode.** Every manual fix must end as a general rule with tests built from the real
   numbers, so the same kind of mistake cannot come back and never needs a person again.
5. **Hard gates are never loosened to get more sends.** These are the minimum lengths, the first-half and second-half
   rules, the chapters check, the piece-of-a-chapter check (an opening or ending that starts with a 60 to 110 s chapter and
   stops 8 s or more before its end is never sent by itself, see `reprise/chapterfit.py`; credits under 15 s at the very end of the file are never sent, `credits_rules.END_CARD_MS`;
   the whole ending from the season's pattern is `reprise/seasonending.py`, watch only), the story-after-credits check
   and the per-show hold after a miss. If something is stuck,
   add evidence. Do not lower the bar.
6. **The owner's decisions are protected.** Reprise never rewrites an owner-approved skip. It may only suggest a
   correction in Review.
7. **Docs change in the same commit as the behaviour:** this file, `BACKLOG.md`, `README.md`, `DESIGN.md` and
   `CHANGELOG.md`.

## Operating rules

- Deploy only during the overnight pause (weekdays 18:00 to 07:00, weekends 17:00 to 07:00 America/New_York). Do not
  deploy while an episode is mid-analysis or while sends are being applied. Every restart throws away the analysis that
  is running at that moment.
- Changes to Plex go only through Reprise's own publish paths, which make a backup first and can be undone. Never write
  to Plex's database directly.
- Release only after both GitHub checks (CI and Container image) are green and the replay gate has passed.
