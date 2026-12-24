# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

nphil manages a self-hosted media library and reviews which repeated material can be skipped without losing unique content. Marquee is a separate playback client that can read approved results.

## Product Purpose

Reprise finds repeated opening and closing material across episodes while protecting special intros, visual or spoken gags, and scenes within or after credits. Success means reviewing trustworthy, precise decisions for the actual media version without skipping story content.

## Operating Context

The home screen says whether anything needs the owner, shows the open question if there is one, and what Reprise did by itself. Fixing a wrong skip takes at most four taps on a phone, and one action both keeps the time and puts it in Plex, with Undo. Routine successes never ask to be dismissed. Reprise runs on a managed, internal-only Unraid installation. Publishing the source does not make that installation public.

## Capabilities and Constraints

- Combine and preserve provenance for Media Preview Generator and Recurring Content Detector using the existing application stack where sound.
- Read media without changing library files. Review analysis before applying changes; Plex writes start disabled.
- Unknown, conflicting, stale or ambiguous evidence must not produce automatic skips. Protected content can occur inside credits or after them.
- Provide an authenticated, documented API for Marquee that returns saved, version-specific skip and protected keep ranges independently of Plex publication. Named client credentials default to read-only.
- Keep useful upstream capabilities, including job handling, server connections, scheduling and diagnostics.
- No cloud video upload or LLM in the initial detection path; CPU operation is required and GPU acceleration is optional.
- Modifying Marquee or its playback behavior is outside this application's implementation without separate authorization.

## Brand Commitments

The name is Reprise; the working line is “Skip the repeat. Keep the story.” Use the Lucent web design language with Rosé Pine as the default and respect the owner’s selected theme throughout. Stashify is the visual reference for navigation, spacing, controls and the prominence of media, not a template for the workflow. In Reprise the meaningful comparison is the moment before playback skips and the moment it resumes. The original mark suggests repeated frames with a deliberately preserved break. No trademark clearance is claimed.

## Evidence on Hand

Evidence remains exploratory and protocol-specific; it does not establish accuracy or preservation safety for a library. Pinned RCD on 18 unlabeled real windows proposed 18 openings in 25 ranges and 15 tails for 15/18 windows (799.17 s and 418.04 s); grouping took 783.58 s across 6 groups on 2 CPUs/2 GiB at nice 19 (peak 222,568,448 bytes). Separate MPG runs found season-audio openings in 5/18 and tails in 0/18, while credits-text returned real-tail candidates for 18/18 in 3,222.407 s at 1 CPU/2 GiB, nice 19. These unlabeled counts are not correctness measures.

An older Reprise exact-match run over four independently encoded labeled synthetic cases found 0/72.8 seconds of repeats, returned unknown for 145/145 checks, and failed its vacuous protected-overlap check. Two separate labeled MPG-credits synthetic cases totaling 32/47 seconds returned no candidate. These protocols must not be combined or described as accuracy; scores are ranking hints, not calibrated probabilities.

Codec-tolerant native-signal verification is under implementation; final empirical gates remain pending. The intended profile compares decoded video and every selected audio channel with piecewise alignment, explicit gaps and inward bounds. It leaves unknown evidence inert and does not approve or publish results. Unmarked color fields are accepted as-is only under matching native declarations: it does not invent BT.709, convert color, or claim rendered/semantic equivalence. A qualified signal match remains a proposal, not proof every brief or quiet story change is absent. Subtitles and player overlays are outside coverage; unsupported formats and stream mappings remain inert.

## Product Principles

- Keep the story when evidence is uncertain.
- Ask the owner as little as possible, and make the one open question easy to find.
- One action does the whole job, and can be undone.
- Say it in a label and a value; a screen that needs explaining is not finished.
- Identify the actual file version before using its timings.
- Show real state and make changes reversible.

## Accessibility & Inclusion

Support phone through wide desktop layouts, keyboard navigation, readable contrast and reduced motion; verify large-text reflow and both light and dark themes.
