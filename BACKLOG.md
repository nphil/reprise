# Reprise improvement backlog

Ordered by how much owner checking each item removes. Every item follows `AGENTS.md`: one step at a time,
watch-only first, the replay gate must stay at 0 wrong and 0 story cuts, and no show may get worse.
When an item ships, move it to `CHANGELOG.md` and delete it here.

## In progress

Nothing.

## Next

1. **Find the ending from its own first and last picture.** In every My Hero Academia season the ending song starts and
   stops on the same two pictures and lasts the same 89.97 s (checked on frames on 62 episodes, 2026-12-22). Once two or
   three episodes of a season agree, matching those two pictures finds the whole ending in the rest, without Plex
   markers, chapters or five confirmed episodes. Openings behave the same way. Watch-only first. Test set: these 62
   episodes (`/data/home/tmp/reprise/ra2/dry-credits.txt`, owner workspace); in 7 of them a story scene follows the song
   at once (S4E23, S4E25, S5E13, S5E16, S5E18, S5E25, S7E17), so the end picture must be matched, never assumed.
2. **Plex's credits skip over a season finale's story.** Names that roll over the closing scenes make Plex mark the whole
   stretch as credits, and the story check raised none of these My Hero Academia cases (frames checked 2026-12-22): S2E25
   (21:17 to 22:33, dialogue and the closing ceremony), S8E9 (21:54 to 22:36, an epilogue scene before the ending song) and
   S8E11 (20:54 to 23:20, the "8 years later" cards). S2E25 had a complete analysis, the other two had none, so the check
   must also run on episodes that were never analyzed. Counter-example that must stay quiet: S6E25 (a plain roll).
3. **Fuller end-credits reading.** Hey Arnold season 3: in 15 of 17 episodes the local model saw only the last 6 to 24 s
   of the ~46 s credits. Detect the credit cards themselves (text cards on a plain background, the same cards across a
   season), or scan only keyframes of the last ~2 minutes, so credits come out whole. Cases are listed in
   `/data/home/tmp/reprise/review-sheets/arnold/s3-credits-left.json` (owner workspace).
4. **Episodes with no proposal at all.** About 20 Hey Arnold intros got no local-model span even though the theme is
   identical in every episode. When the season's theme audio repeats, take the span from the audio match and use the
   model only to confirm it.
5. **Restarts lose running analyses.** Every deploy interrupts the episodes being analysed (split-credits fixes slipped
   several days because of this). Analyses should resume from a checkpoint, or Reprise should wait for the running ones
   to finish before restarting.
6. **Measure throughput.** Results carry no completion times, so episodes per hour and finish estimates are guesses.
   Store started and finished times per analysis and show the rate in the UI.
7. **A new show's first miss.** The per-show hold only acts after a miss, so a brand-new show's first wrong send cannot be
   held back. Consider a stricter bar for a show's first sends.
8. **Re-detected markers after a removal.** Undoing "skip" on a card raised because Plex re-detected a marker does not
   bring the removal back. This is documented. Make it symmetric.
9. **Credit text in other languages.** The text spotter reads only Latin letters, so Japanese credit cards count as
   "some text". The vision-model study (2026-12-08) is the evidence. Use the model only as a tiebreaker if the study
   supports it.
10. **Edge check ability** restarted its 30-episode trial on 2026-12-11 after 4 wrong out of 12 while watch-only. Review
   its score before it promotes.
11. **Hey Arnold intros that only the pattern backs.** With the show pattern the model's 0 to 48 s reading matches the
   owner's confirmed episodes, but most intros (23 of 24 in the 2026-12-18 replay) still wait because the comparison confirms only pieces of the intro
   and two existing rules ("much of the intro was not found in other episodes", "sources more than 1.5 s apart on
   the start") hold it. Add evidence that settles those (the intro theme audio matched across the season) before
   touching either rule.
12. **Manual real-vendor test run fails to start.** The opt-in `e2e-real-vendors` CI job (manual dispatch only) stops
   while making its test movies: the CI FFmpeg build has no `libx265` encoder, so the HEVC sample cannot be made.
   Push runs do not include this job.
13. **Chapter-fit needs a look at its first real episodes.** "Whole opening or ending, not a piece" ships watching only
   (2026-12-20). It reads only the owner's confirmed episodes of a season as peers, so a season with fewer than 3 never
   completes. A chapter that starts at 0:00 and holds a cold open (One Piece style) is deliberately not completed from
   its start side. Credits whose start is late inside their chapter (Plex's 12 s marker of a 90 s ending, My Hero
   Academia S2E22) are not found by it either: only the end of an opening/ending that starts a chapter is guarded.
14. **Whole ending from the season needs its first real episodes.** Watching only (2026-12-22); the saved cases hold no
    episode it could act on, so check its first findings on frames. It needs 5 confirmed episodes of a season with the
    same ending offsets, so a season's first episodes are never helped.
15. The episode list still says "Not analyzed" for an episode that has a skip you set yourself and no analysis.
16. The comparison hold (`patterns.comparison_off`) has a thin margin on show 21556: its intro comparison is off on exactly
  5 of its latest 10 confirmed episodes, so one more miss holds its comparison-only intros (2 right sends on the 12-22
  cases).

## Owner decisions pending

- The show-level hold (`patterns.paused`) forgets a miss when that episode's file is replaced or removed, because the
  case is dropped with it (`learning._build` keeps only files still in the library). Keeping such cases needs one case per
  episode, so a replaced file's answer is not counted twice.

- Replace the web login key (`webhook_secret`): a helper printed it in a log on the server.
- Attack on Titan S3E17 has a harmless 0.7 s credits marker from November. Fix it only if the owner asks.

## Outside this repo

- Marquee "Wrong skip? / Fix skip" from the player, which would send corrections straight to Reprise. It needs the
  owner's OK to change Marquee.
