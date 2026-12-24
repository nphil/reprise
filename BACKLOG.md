# Reprise improvement backlog

Ordered by how much owner checking each item removes. Every item follows `AGENTS.md`: one step at a time,
watch-only first, the replay gate must stay at 0 wrong and 0 story cuts, and no show may get worse.
When an item ships, move it to `CHANGELOG.md` and delete it here.

## In progress

Nothing.

## Next

1. **Exact openings, what is left.** No answer today: a version of the song that only one other confirmed episode has
   (Parks and Recreation season 1), a theme whose length changes from episode to episode (Doctor Who), titles that start
   over a rating card or a scene that differs per episode, and an opening whose story starts before the song ends. An
   episode whose credits Reprise had already sent before its opening was found keeps Plex's opening (one automatic send
   per episode).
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
    frames and about 1,000 were set right by hand; about 300 of those had started over the story, from a few seconds to
    6 minutes (Ancient Aliens S11E1). A new episode still gets Plex's guess. Reading only the key pictures finds them in
    about 3 s per episode on a busy server
    (`-skip_frame nokey`), against a minute or more for every picture. Make it a check: with a named Credits chapter
    later than the start, and story pictures between them, the credits start at the last cut before the names.
    `story_inside` is for files without such a chapter.
    The other way round is harmless but not exact: of 176 starts left as Plex set them, none cut story, and most come
    0.5 to 5 s after the first name. A chapter can be late too: Futurama S2E2's starts 5.15 s after the first name, so the
    replay counts that send as wrong (limit 5 s). Moving a start back to the first name needs the last cut before the
    names and must never pass the last spoken line.
22. **Talk under a skip, what is left.** `talk_inside` moves new skips off the talk once it is on (`DESIGN.md`, with
    the figures). Left:
    - **Judged story the rules do not find:** 11 of 46 sent credits skips still have a story line under them, 6 of 89
      are not flagged at all, and 14 reach past your corrected skip.
    - **Long losses on clean skips:** 53 of 182 flagged lose more than 30 s of song or preview, 35 of them by silent
      seasons alone. A tighter rule there needs new judgments to check it on. Measured and not taken: ask the model
      about those silent-season lines too and let "song" overrule the season. It halves the long losses (53 to 27;
      flagged 182 to 129), but 5 judged scenes are skipped again (16 to 24 s each), where a talk line sits in a block
      of lyrics or the characters sing as part of the story.
    - **Make more talk certain** for the hold while it watches: a reason may join `talk.CERTAIN` at 2 % false alarms or
      fewer on clean credits and on openings (today a line across the start only).
23. **Stop before the joke.** Where the talk stands in the last seconds (a line at the end of the drawings in Bob's
    Burgers), the best skip runs from the first name to just before it (`scene_follows`). Learn that from the answers of
    this kind instead of proposing "no skip".

26. **Remove the old Intro & Credits finder.** Nothing starts it by itself any more (`markers/job_runner._end_unasked`),
    but manual runs, its job kind, the schedule choice and the Check servers code are still there. Reprise still calls
    parts of `markers/` directly; those stay.
27. **HDR episodes show dim pictures while you fix a skip.** The pictures and the Play clip take the HDR values as they
    are, so a dark scene of a 4K episode is hard to make out. Bring them to normal brightness once they are small
    (`Frames._read_small`, `jump_preview._render`); the light and dark check (`_DARK`) then reads the same values.
28. **Pages wait while Reprise works on a crowded server.** The analyses run in the same Python process as the pages.
   With three of them and a server at three to five times its capacity, Home and Activity answer in 0.2 to 1.5 s
   instead of 0.05 to 0.1 (measured 2026-12-24). A process of their own for the comparisons would end that; shorter
   turns between the threads (`sys.setswitchinterval`) gained nothing in a model.
29. **A replaced file keeps the old file's skips until it is analysed.** Plex keeps an episode's skips when its file
   changes. On 2026-12-24 twelve files were replaced: three episodes then showed a skip in the wrong place (two offered
   "Skip credits" 21 minutes into the story) and a fourth one that lay past its end. When a new file of another length is
   registered, take out the skips that are older than it (`made for an earlier file` is already known) instead of
   waiting for the answer.
30. **New files wait behind long lists.** An analysis keeps its start-up place (`job_gate.STARTUP_SLOTS`, 3) for its
   whole list. On 2026-12-24 two lists of 39 and 55 episodes and a backfill held all three, and new-file jobs from
   2026-11-23 were still waiting. Give the place back between two episodes when something of a higher priority waits.
31. **"Remove this skip" fails on a file nobody has analysed.** `approvals._decide_removal` needs a saved result and
   answers 404 ("Reprise couldn't find that"); setting a skip there works. A file that was just replaced is that case.
32. **Wrong, doubled and cut-off files.** Nothing looks for them. Four quick checks found about 190 episodes in 15 shows on
   2026-12-24: the size a file states about itself against its real size (5,058 files in 257 s); the same lines spoken in two
   episodes of a show (subtitle files next to the videos, 4,775 episodes in under 2 minutes); the title in the download's
   name against the titles of the other episodes; and the lines against the episode descriptions, for whole runs that are
   shifted. Show them under Check with both pictures side by side. The scripts and the list are in the owner's workspace
   (`/data/home/tmp/reprise/files-check/`).

## Owner decisions pending

- The show-level hold (`patterns.paused`) forgets a miss when that episode's file is replaced or removed, because the
  case is dropped with it (`learning._build` keeps only files still in the library). Keeping such cases needs one case per
  episode, so a replaced file's answer is not counted twice.

- Replace the web login key (`webhook_secret`): a helper printed it in a log on the server.
- Attack on Titan S3E17 has a harmless 0.7 s credits marker from November. Fix it only if the owner asks.

## Outside this repo

- Marquee "Wrong skip? / Fix skip" from the player, which would send corrections straight to Reprise. It needs the
  owner's OK to change Marquee.
