# Reprise improvement backlog

Ordered by how much owner checking each item removes. Every item follows `AGENTS.md`: one step at a time,
watch-only first, the replay gate must stay at 0 wrong and 0 story cuts, and no show may get worse.
When an item ships, move it to `CHANGELOG.md` and delete it here.

## In progress

Nothing.

## Next

1. **Plex's openings start and stop a few seconds off, in nearly every season.** Measured on 2026-12-23 on 2,093 openings in
   197 seasons: Plex starts a median 1.8 s early (562 of them 3 s or more, which cuts the last line before the titles) and
   stops a median 2.5 s early. All of these are set right by hand now and count as the owner's answers; a new episode still
   gets Plex's guess. Build it watching-only, for the next episode of a season that has two confirmed openings. What worked:
   - *Where:* the loudness of the sound in 14 pitch bands (60 to 2,000 Hz) every 25 ms, compared over 0.8 s after taking each
     band's own average off. Above 0.33 is the same sound. It is right to 0.1 to 0.3 s and does not mind another mix.
   - *Exact pictures:* from inside the opening outwards, the last picture both episodes share before 10 differing ones. Compare
     shapes (correlation of a small grey picture, 0.88), never brightness: dark openings fool a plain difference.
   - *Where the last pictures differ per episode* (a title card with the episode's name, as in Demon Slayer): the first hard
     cut after the shared sound. *Where the titles start on black* (The Mandalorian): the start of the black.
   - *Traps:* two openings in one season (group the episodes by which of them match); a logo or rating card every episode
     starts with (South Park, HBO shows) belongs to the skip when nothing of the story comes before it; a quote on black
     after the titles (The Wire) does not.
2. **The preview, what is left.** `preview_tail` runs credits through the next-episode preview, watch-only until its
   record earns it (`DESIGN.md`). Left: it says nothing for a preview that has no title card at its start, or ends on
   footage; a preview over 60 s; a show without 5 confirmed episodes of the same gap; and an unanswered episode that was
   looked at before this shipped is not looked at again for it until `examine.LOGIC` changes. Measured on frames
   (2026-12-23): 18 of 20 My Hero Academia previews right, 2 silent (S3E19, S5E20: the story-after-the-credits check reads
   those previews as story), none wrong, and all nine endings with story after the song left alone. It also needs two
   sources that agree on where the credits start, which silences 16 of 54 more.
3. **Whole ending from its pictures: more episodes answered.** The check shipped watching-only (`ending_pictures`,
   see `DESIGN.md`) and learns the song from what two references share, so skips that run through the preview work. On My Hero Academia
   it answered 19 of 33 episodes, none wrong; 9 unanswered previews fail on the song's first picture (63% of it matches
   in S3E5, 80% is asked: try finer time steps, not a lower bar). It can only speak where a season has two confirmed
   endings: on 2026-12-22 that was 7 of the 577 files without a credits skip. Before it may act: a story scene about as
   long as the preview would be skipped to the end of the file, so that stretch needs `preview_tail`'s story look first;
   and two references that differ from some point up to where the shorter one ends can still give an early end. What
   gets no answer: a season whose ending changes its first picture mid-season (My Hero Academia: spring blossoms become
   summer trees), near-white first or last pictures with names that differ per episode, and shows whose saved endings run
   over a next-episode card that is not a stretch of its own (Food Wars!, Made in Abyss, The Apothecary Diaries). Once it
   has watched real episodes, try it on openings too (they behave the same way).
4. **Story under Plex's credits skip: judge what it writes down.** The check shipped watching-only (`story_inside`, see
   `DESIGN.md`). It flagged 2 of 11 season finales sampled, both right; the library has 313. Before turning it on, look at
   its written-down skips on frames (at least 1 in 10 wrong keeps it watching), and at how fast it gets through them.
5. **Two credits skips in one episode.** Where a story scene stands between the ending song and the preview (most Food
   Wars! episodes, some Demon Slayer), the owner's rule stops the skip with the song, and the preview after the scene
   plays. What We Do in the Shadows plays a scene of 5 to 100 s between the first names and the rest: there the skip
   starts after the scene, so the first names play. Plex can hold two credits skips; an owner's answer here is one span
   per kind. Let an answer hold both, with the scene between them never skipped.
6. **Fuller end-credits reading.** Hey Arnold season 3: in 15 of 17 episodes the local model saw only the last 6 to 24 s
   of the ~46 s credits. Detect the credit cards themselves (text cards on a plain background, the same cards across a
   season), or scan only keyframes of the last ~2 minutes, so credits come out whole. Cases are listed in
   `/data/home/tmp/reprise/review-sheets/arnold/s3-credits-left.json` (owner workspace).
7. **Episodes with no proposal at all.** About 20 Hey Arnold intros got no local-model span even though the theme is
   identical in every episode. When the season's theme audio repeats, take the span from the audio match and use the
   model only to confirm it.
8. **Restarts lose running analyses.** Every deploy interrupts the episodes being analysed (split-credits fixes slipped
   several days because of this). Analyses should resume from a checkpoint, or Reprise should wait for the running ones
   to finish before restarting.
9. **Measure throughput.** Results carry no completion times, so episodes per hour and finish estimates are guesses.
   Store started and finished times per analysis and show the rate in the UI.
10. **A new show's first miss.** The per-show hold only acts after a miss, so a brand-new show's first wrong send cannot be
   held back. Consider a stricter bar for a show's first sends.
11. **Credit text in other languages.** The text spotter reads only Latin letters, so Japanese credit cards count as
   "some text". The vision-model study (2026-12-08) is the evidence. Use the model only as a tiebreaker if the study
   supports it.
12. **Edge check ability** restarted its 30-episode trial on 2026-12-11 after 4 wrong out of 12 while watch-only. Review
   its score before it promotes.
13. **Hey Arnold intros that only the pattern backs.** With the show pattern the model's 0 to 48 s reading matches the
   owner's confirmed episodes, but most intros (23 of 24 in the 2026-12-18 replay) still wait because the comparison confirms only pieces of the intro
   and two existing rules ("much of the intro was not found in other episodes", "sources more than 1.5 s apart on
   the start") hold it. Add evidence that settles those (the intro theme audio matched across the season) before
   touching either rule.
14. **Manual real-vendor test run fails to start.** The opt-in `e2e-real-vendors` CI job (manual dispatch only) stops
   while making its test movies: the CI FFmpeg build has no `libx265` encoder, so the HEVC sample cannot be made.
   Push runs do not include this job.
15. **Chapter-fit needs a look at its first real episodes.** "Whole opening or ending, not a piece" ships watching only
   (2026-12-20). It reads only the owner's confirmed episodes of a season as peers, so a season with fewer than 3 never
   completes. A chapter that starts at 0:00 and holds a cold open (One Piece style) is deliberately not completed from
   its start side. Credits whose start is late inside their chapter (Plex's 12 s marker of a 90 s ending, My Hero
   Academia S2E22) are not found by it either: only the end of an opening/ending that starts a chapter is guarded.
16. **Whole ending from the season needs its first real episodes.** Watching only (2026-12-22); the saved cases hold no
    episode it could act on, so check its first findings on frames. It needs 5 confirmed episodes of a season with the
    same ending offsets, so a season's first episodes are never helped.
17. The episode list still says "Not analyzed" for an episode that has a skip you set yourself and no analysis.
    An episode Plex holds as two files is also listed twice under "ready to send" (sending it once is enough), and
    Reprise's own senders (`AutoSender._copies`) still leave it to the owner when both files' credits run to the end and
    the files are a few milliseconds apart in length.
18. The comparison hold (`patterns.comparison_off`) has a thin margin on show 21556: its intro comparison is off on exactly
  5 of its latest 10 confirmed episodes, so one more miss holds its comparison-only intros (2 right sends on the 12-22
  cases).
19. **Before a whole-ending check may act** (`chapter_fit`, `season_ending`, `ending_pictures`): when it makes an end final
    that was not, the story-after-the-credits check has not looked at that longer end yet. It must, first.
20. **Trials count an end at the song as wrong** where the owner runs the credits through the preview
    (`shadow._edge_state`). Stopping early there cuts no story, so it should count as close, or those checks can never
    prove themselves on such shows. Not a looser limit: `judge_row` sees only the two spans, and nothing in them says
    where the song ends, so any allowance for "short of the end" would also pass a skip that stops early inside the song.
    It needs the song's end as evidence, e.g. the preview card `preview_tail` saw, available before the other trial is
    judged.
21. **Credits skips that start in the last scene.** On 2026-12-23 every credits skip in the library was checked on
    frames and 957 were set right by hand; about 300 of those had started over the story, from a few seconds to
    6 minutes (Ancient Aliens S11E1). A new episode still gets Plex's guess. Reading only the key pictures finds them in
    about 3 s per episode on a busy server
    (`-skip_frame nokey`), against a minute or more for every picture. Make it a check: with a named Credits chapter
    later than the start, and story pictures between them, the credits start at the last cut before the names.
    `story_inside` is for files without such a chapter.
22. **A short scene after the ending cannot be kept whole.** `credits_rules` refuses credits that stop less than 30 s
    before the end of the file unless a chapter names story there, also for the owner. Seven PERSONA5 episodes and Rick
    and Morty S7E6 have a 10 to 29 s scene there; their skips stop 30 s before the end, so the last seconds of the song
    play. Let an owner's answer say that a scene follows.
23. **Removing a skip needs an analysed episode.** `POST /approvals/decide` with `remove` answers 404 while Reprise has no
    result for the episode, though setting a skip there works. Let the owner take a skip away in both cases.
24. **Setting skips is slow while episodes are analysed.** Setting and sending took about 10 s per episode with three
    analyses running, against under 1 s with them paused (2026-12-23). A season sent from Review waits minutes.
25. **False alarms in the log.** Looking back at an episode makes no online call on purpose (`learning._Offline` raises), but
    `online._answer` logs each one as "lookup failed: RuntimeError", about 150 lines an hour. Say nothing for that case, so a
    database that really fails stands out.

## Owner decisions pending

- The show-level hold (`patterns.paused`) forgets a miss when that episode's file is replaced or removed, because the
  case is dropped with it (`learning._build` keeps only files still in the library). Keeping such cases needs one case per
  episode, so a replaced file's answer is not counted twice.

- Replace the web login key (`webhook_secret`): a helper printed it in a log on the server.
- Attack on Titan S3E17 has a harmless 0.7 s credits marker from November. Fix it only if the owner asks.

## Outside this repo

- Marquee "Wrong skip? / Fix skip" from the player, which would send corrections straight to Reprise. It needs the
  owner's OK to change Marquee.
