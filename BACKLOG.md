# Reprise improvement backlog

Ordered by how much owner checking each item removes. Every item follows `AGENTS.md`: one step at a time,
watch-only first, the replay gate must stay at 0 wrong and 0 story cuts, and no show may get worse.
When an item ships, move it to `CHANGELOG.md` and delete it here.

## In progress

- **Owner-confirmed show pattern (seventh ability, watch-only).** Once the owner has confirmed a few episodes of a show
  and they line up, a single-source reading that matches the pattern counts as "sure". It never creates a skip from the
  pattern alone. Real case: Hey Arnold, where the local model was the only source and nothing was ever sent until a
  person approved 134 spans by hand on 2026-12-18.

## Next

1. **Fuller end-credits reading.** Hey Arnold season 3: in 15 of 17 episodes the local model saw only the last 6 to 24 s
   of the ~46 s credits. Detect the credit cards themselves (text cards on a plain background, the same cards across a
   season), or scan only keyframes of the last ~2 minutes, so credits come out whole. Cases are listed in
   `/data/home/tmp/reprise/review-sheets/arnold/s3-credits-left.json` (owner workspace).
2. **Episodes with no proposal at all.** About 20 Hey Arnold intros got no local-model span even though the theme is
   identical in every episode. When the season's theme audio repeats, take the span from the audio match and use the
   model only to confirm it.
3. **Restarts lose running analyses.** Every deploy interrupts the episodes being analysed (split-credits fixes slipped
   several days because of this). Analyses should resume from a checkpoint, or Reprise should wait for the running ones
   to finish before restarting.
4. **Measure throughput.** Results carry no completion times, so episodes per hour and finish estimates are guesses.
   Store started and finished times per analysis and show the rate in the UI.
5. **A new show's first miss.** The per-show hold only acts after a miss, so a brand-new show's first wrong send cannot be
   held back. Consider a stricter bar for a show's first sends.
6. **Re-detected markers after a removal.** Undoing "skip" on a card raised because Plex re-detected a marker does not
   bring the removal back. This is documented. Make it symmetric.
7. **Credit text in other languages.** The text spotter reads only Latin letters, so Japanese credit cards count as
   "some text". The vision-model study (2026-12-08) is the evidence. Use the model only as a tiebreaker if the study
   supports it.
8. **Edge check ability** restarted its 30-episode trial on 2026-12-11 after 4 wrong out of 12 while watch-only. Review
   its score before it promotes.

## Owner decisions pending

- Replace the web login key (`webhook_secret`): a helper printed it in a log on the server.
- Attack on Titan S3E17 has a harmless 0.7 s credits marker from November. Fix it only if the owner asks.

## Outside this repo

- Marquee "Wrong skip? / Fix skip" from the player, which would send corrections straight to Reprise. It needs the
  owner's OK to change Marquee.
