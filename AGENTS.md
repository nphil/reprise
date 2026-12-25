# Reprise: rules for anyone changing it (people and AI agents)

Reprise finds intro and end-credits skips for the owner's Plex library and writes them to Plex.
User docs: `README.md`. Interface, engine design and the safety gate: `DESIGN.md`. API: `docs/reprise-api.md`.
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
   **Then rehearse it on a copy of the live database** (`scripts/rehearse.py`, copy made with SQLite's own backup, deleted
   afterwards): the replay sees only saved cases, the rehearsal sees what the new code does to the whole library next. On
   2026-12-22 a release that passed the replay would have put 231 false cards in Review the next morning.
4. **Fix the rule, not the episode.** Every manual fix must end as a general rule with tests built from the real
   numbers, so the same kind of mistake cannot come back and never needs a person again.
5. **Hard gates are never loosened to get more sends.** These are the minimum lengths, the first-half and second-half
   rules, the chapters check, the piece-of-a-chapter check (an opening or ending that starts with a 60 to 110 s chapter and
   stops 8 s or more before its end is never sent by itself, see `reprise/chapterfit.py`; credits under 15 s at the very end of the file are never sent, `credits_rules.END_CARD_MS`;
   the whole ending from the season's pattern is `reprise/seasonending.py`, watch only), the story-after-credits check
   and the per-show hold after a miss. If something is stuck,
   add evidence. Do not lower the bar.
6. **The owner's decisions are protected.** Reprise never rewrites an owner-approved skip. It may only suggest a
   correction in Review. What Reprise sent by itself is never an answer of the owner's (`truthcases.truth_of`).
   His rule for endings: the credits skip runs through the next-episode preview to the end of the file, and never over a
   scene of the story; when story follows the song, the skip stops with the song.
7. **Docs change in the same commit as the behaviour:** this file, `BACKLOG.md`, `README.md`, `DESIGN.md` and
   `CHANGELOG.md`.

## Operating rules

- Deploy only during the evening pause (18:00 to 23:00 America/New_York). Reprise analyses the rest of the day and the
  night, at a processor priority far below the owner's other work. Do not deploy while an episode is mid-analysis or
  while sends are being applied. Every restart throws away the analysis that is running at that moment.
- Changes to Plex go only through Reprise's own publish paths, which make a backup first and can be undone. Never write
  to Plex's database directly.
- Release only after both GitHub checks (CI and Container image) are green and the replay gate has passed.

## The interface (`web/`)

- What a screen may look like and say: the rules at the top of `DESIGN.md`. Four places, one bright button, no help texts.
- Work on it without a server: `cd web && npm ci && npm run build && npm run mock`, then open the address it prints. `?as=trouble`,
  `asks`, `empty`, `first`, `more` and others in `web/mock/server.mjs` show the other situations.
- Before a push: `npm run check` (types), `npm run build`, `npm run layout` (every screen, size, theme and 200 % text; `node check/layout.mjs settings`
  for a part), and `pytest -m e2e tests/e2e/test_interface.py`: a real browser on a real app, every option changed, reloaded and compared
  with what the app reads. A new option on a listed page is covered by itself; a new page goes into `PAGES` there and into `web/check/screens.mjs`.
- Pictures: `node check/pictures.mjs <folder> [part of a name] [theme]`. Made-up library only; no real titles, names or addresses in the repo.
- Python side: `web/routes/pages.py` (addresses and redirects), `api_app.py`, `api_extras.py`, `reprise/screens.py`.
