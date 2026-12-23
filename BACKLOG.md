# Reprise improvement backlog

Ordered by how much owner checking each item removes. Every item follows `AGENTS.md`: one step at a time,
watch-only first, the replay gate must stay at 0 wrong and 0 story cuts, and no show may get worse.
When an item ships, move it to `CHANGELOG.md` and delete it here.

## In progress

Nothing.

## Next

1. **Fill in an ending Reprise has no skip for.** `ending_pictures` (and the other whole-span checks) can only change a skip
   the cross-check already picked, so an episode with no proposal, or never analyzed, stays without one even when its
   ending is found exactly. Most of the 80 missing My Hero Academia credits (2026-12-20) were like that. Let a proven
   whole-ending answer stand as a pick of its own, through every hard gate, watch-only first with its own record.
2. **The preview, what is left.** `preview_tail` runs credits through the next-episode preview, watch-only until its
   record earns it (`DESIGN.md`). Left: it says nothing for a preview that has no title card at its start, or ends on
   footage; a preview over 60 s; a show without 5 confirmed episodes of the same gap; and an unanswered episode that was
   looked at before this shipped is not looked at again for it until `examine.LOGIC` changes.
3. **Whole ending from its pictures: more episodes answered.** The check shipped watching-only (`ending_pictures`,
   see `DESIGN.md`). On 159 confirmed episodes it answered 59 and was never wrong on frames. What gets no answer: a
   season whose ending changes its first picture mid-season (My Hero Academia: spring blossoms become summer trees),
   near-white first or last pictures with names that differ per episode, and shows whose saved endings run through the
   preview or the next-episode card (now also My Hero Academia; Food Wars!, Made in Abyss, The Apothecary Diaries). Take
   the song from what two references share, up to where they stop showing the same pictures, not from the saved end. Once
   it has watched real episodes, try it on openings too (they behave the same way).
4. **Plex's credits skip over a season finale's story.** Names that roll over the closing scenes make Plex mark the whole
   stretch as credits, and the story check raised none of these My Hero Academia cases (frames checked 2026-12-22): S2E25
   (21:17 to 22:33, dialogue and the closing ceremony), S8E9 (21:54 to 22:36, an epilogue scene before the ending song) and
   S8E11 (20:54 to 23:20, the "8 years later" cards). S2E25 had a complete analysis, the other two had none, so the check
   must also run on episodes that were never analyzed. Counter-example that must stay quiet: S6E25 (a plain roll).
5. **Fuller end-credits reading.** Hey Arnold season 3: in 15 of 17 episodes the local model saw only the last 6 to 24 s
   of the ~46 s credits. Detect the credit cards themselves (text cards on a plain background, the same cards across a
   season), or scan only keyframes of the last ~2 minutes, so credits come out whole. Cases are listed in
   `/data/home/tmp/reprise/review-sheets/arnold/s3-credits-left.json` (owner workspace).
6. **Episodes with no proposal at all.** About 20 Hey Arnold intros got no local-model span even though the theme is
   identical in every episode. When the season's theme audio repeats, take the span from the audio match and use the
   model only to confirm it.
7. **Restarts lose running analyses.** Every deploy interrupts the episodes being analysed (split-credits fixes slipped
   several days because of this). Analyses should resume from a checkpoint, or Reprise should wait for the running ones
   to finish before restarting.
8. **Measure throughput.** Results carry no completion times, so episodes per hour and finish estimates are guesses.
   Store started and finished times per analysis and show the rate in the UI.
9. **A new show's first miss.** The per-show hold only acts after a miss, so a brand-new show's first wrong send cannot be
   held back. Consider a stricter bar for a show's first sends.
10. **Credit text in other languages.** The text spotter reads only Latin letters, so Japanese credit cards count as
   "some text". The vision-model study (2026-12-08) is the evidence. Use the model only as a tiebreaker if the study
   supports it.
11. **Edge check ability** restarted its 30-episode trial on 2026-12-11 after 4 wrong out of 12 while watch-only. Review
   its score before it promotes.
12. **Hey Arnold intros that only the pattern backs.** With the show pattern the model's 0 to 48 s reading matches the
   owner's confirmed episodes, but most intros (23 of 24 in the 2026-12-18 replay) still wait because the comparison confirms only pieces of the intro
   and two existing rules ("much of the intro was not found in other episodes", "sources more than 1.5 s apart on
   the start") hold it. Add evidence that settles those (the intro theme audio matched across the season) before
   touching either rule.
13. **Manual real-vendor test run fails to start.** The opt-in `e2e-real-vendors` CI job (manual dispatch only) stops
   while making its test movies: the CI FFmpeg build has no `libx265` encoder, so the HEVC sample cannot be made.
   Push runs do not include this job.
14. **Chapter-fit needs a look at its first real episodes.** "Whole opening or ending, not a piece" ships watching only
   (2026-12-20). It reads only the owner's confirmed episodes of a season as peers, so a season with fewer than 3 never
   completes. A chapter that starts at 0:00 and holds a cold open (One Piece style) is deliberately not completed from
   its start side. Credits whose start is late inside their chapter (Plex's 12 s marker of a 90 s ending, My Hero
   Academia S2E22) are not found by it either: only the end of an opening/ending that starts a chapter is guarded.
15. **Whole ending from the season needs its first real episodes.** Watching only (2026-12-22); the saved cases hold no
    episode it could act on, so check its first findings on frames. It needs 5 confirmed episodes of a season with the
    same ending offsets, so a season's first episodes are never helped.
16. The episode list still says "Not analyzed" for an episode that has a skip you set yourself and no analysis.
    An episode Plex holds as two files is also listed twice under "ready to send" (sending it once is enough), and
    Reprise's own senders (`AutoSender._copies`) still leave it to the owner when both files' credits run to the end and
    the files are a few milliseconds apart in length.
17. The comparison hold (`patterns.comparison_off`) has a thin margin on show 21556: its intro comparison is off on exactly
  5 of its latest 10 confirmed episodes, so one more miss holds its comparison-only intros (2 right sends on the 12-22
  cases).
18. **Before a whole-ending check may act** (`chapter_fit`, `season_ending`, `ending_pictures`): when it makes an end final
    that was not, the story-after-the-credits check has not looked at that longer end yet. It must, first.
19. **Trials count an end at the song as wrong** where the owner runs the credits through the preview
    (`shadow._edge_state`). Stopping early there cuts no story, so it should count as close, or those checks can never
    prove themselves on such shows. Not a looser limit: `judge_row` sees only the two spans, and nothing in them says
    where the song ends, so any allowance for "short of the end" would also pass a skip that stops early inside the song.
    It needs the song's end as evidence, e.g. the preview card `preview_tail` saw, available before the other trial is
    judged.

## Owner decisions pending

- The show-level hold (`patterns.paused`) forgets a miss when that episode's file is replaced or removed, because the
  case is dropped with it (`learning._build` keeps only files still in the library). Keeping such cases needs one case per
  episode, so a replaced file's answer is not counted twice.

- Replace the web login key (`webhook_secret`): a helper printed it in a log on the server.
- Attack on Titan S3E17 has a harmless 0.7 s credits marker from November. Fix it only if the owner asks.

## Outside this repo

- Marquee "Wrong skip? / Fix skip" from the player, which would send corrections straight to Reprise. It needs the
  owner's OK to change Marquee.
