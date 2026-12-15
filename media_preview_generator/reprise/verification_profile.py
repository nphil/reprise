"""Canonical qualified native-signal contract; safe for read-only API imports.

This profile is not a semantic, rendered-equivalence or audibility guarantee.
A changed formula, interpretation or support rule requires a new fingerprint.
"""

import hashlib
import json
from collections.abc import Mapping
from typing import Any

PROFILE_ID = "native-signal-review-first-v10"
PROFILE_SPEC: dict[str, Any] = {
    "id": PROFILE_ID,
    "admission_revision": "episode-provenance-1",
    "decoder_semantic_revision": "native-ordered-complete-context-final-declarations-4",
    "scope": "Format-independent repetition proposals requiring owner review: every file is compared as its canonical picture and canonical sound, whatever its codec, bit depth, chroma layout, resolution, frame rate or audio format; not semantic, rendered or audibility equivalence. Tiny visual edits may be missed.",
    "canonical": {
        "picture": {
            "columns": 480,
            "rows": 270,
            "margin": 2,
            "margin_from": 32,
            "hd_width": 1280,
            "hd_height": 720,
            "whole_cell_tolerance": "1/8",
            "crop_pixels": 64,
            "shape_tolerance": "1/100",
            "grid": "the displayed shape (width x sample aspect ratio by height) fitted inside columns x rows, never finer than the native pixels; a square-pixel frame whose cells are within whole_cell_tolerance of a whole number of pixels uses cells of exactly that many, the part of the frame they fill centred on even offsets",
            "cells": "a luma cell is the exact mean of the native luma samples its rectangle covers (a sample cut by a cell edge counts by the part covered); a colour cell covers two by two luma cells; grids of at least margin_from cells leave out their outer margin cells; float64 sums, float32 result",
            "scale": "code values x 2**(8-bit depth); a full-range frame maps onto the limited scale (luma 16+v*219/255, colour 128+(v-128)*224/255); no colour conversion: pictures compare only within one colour class (transfer SDR, PQ or HLG, and matrix, an undeclared matrix read as bt709 from hd_width or hd_height up and bt601 below); chroma siting is not compensated (an eighth of a cell)",
            "framing": "same size and sample aspect ratio: each frame's own region; sizes within crop_pixels each way at one sample aspect ratio: a rectangle of the smaller size in each, on that size's grid; the same displayed shape within shape_tolerance at another resolution: both whole frames on the grid of the one with fewer pixels; anything else (bars burned into one, another aspect ratio) is not compared",
            "registration": "where one frame is a crop of the other, per pair of frames and per axis: among the whole-pixel shifts that keep the rectangle inside both frames, the one with the smallest mean absolute difference between the two frames' luma edge profiles (differences of the mean over the other axis, 8-bit scale), the shift nearest the centred one on a tie; the rectangle sits at the even position nearest centred. Measured on real encodes: one season trims 2 columns left and right of one episode and 2 on the right only of another; the true shift gives a median of 0.12 of the limits, one pixel off 0.64, two pixels 1.2",
        },
        "sound": {
            "rate": 16000,
            "kernel_zeros": 12,
            "kaiser_beta": 9.0,
            "mix_power": {
                "FL": "1",
                "FR": "1",
                "FC": "2",
                "BL": "1/2",
                "BR": "1/2",
                "SL": "1/2",
                "SR": "1/2",
                "BC": "1/2",
                "LFE": "0",
            },
            "mix": "one signal per track: its channels weighted by sqrt(mix_power) and divided by the weights' sum (the ITU-R BS.775 stereo fold-down summed to mono; the low-frequency effects channel left out: optional in reproduction, and two encodes of one mix disagree in it alone); a layout with a channel not named here is not compared. Mono, not stereo: two episodes of one series carry the same theme in different stereo images (measured: comparing each side of the fold-down confirmed 0 of 22.6 s of a real repeated title sequence, the mono mix 22.5 s), and lossy codecs keep the sum of coupled channels, not each channel",
            "clock": "Kaiser-windowed sinc (kernel_zeros zero crossings each side at the lower of the two rates, kaiser_beta, 64 phases, every phase normalised to unit sum) read at speed x n/rate seconds plus the offset for output n: a target track at speed 1 and offset 0, its reference track at its sound clock's speed and offset, so both hold one moment of the footage at one output index; an output exists only where the whole kernel is inside the decoded samples; a stream fed in pieces gives exactly the samples it gives whole",
        },
    },
    "candidate": {
        "max_ms": 180000,
        "max_references": 3,
        "extra_references": 6,
        "plex_confirmed_share": "1/2",
        "reference_order": "nearest episode number to the target first, the lower number on a tie; one file per episode; same show and season only. The first max_references that can be compared are searched; when a window that Plex's marker or an online time suggests is then still less than plex_confirmed_share confirmed, the next ones follow, max_references at a time, up to extra_references more (an intro that only some episodes carry, such as a special's own title sequence or a variant two episodes share, is often not among the nearest few). Windows nothing suggests (the opening and ending fallbacks) are searched against the first max_references only",
        "reference_radius_ms": 30000,
        "context_ms": 2000,
        "maximum_scan_frames": 40000,
        "sample_count": 96,
        "neighbors": 3,
        "descriptor_mse": 25,
        "minimum_votes": 3,
        "minimum_vote_span_ms": 500,
        "maximum_offsets": 3,
        "bucket_per_ms": 2,
        "plane_std": 8,
        "descriptor": "4x4 tile means of each plane of the frame's canonical picture; float32 vector of 48",
        "std": "largest within-plane population standard deviation of the canonical picture, float64",
        "sampling": "target[::max(1,len(target)//96)]; up to three argpartition nearest reference descriptors",
        "offset": "per candidate speed, the votes whose reference time minus speed x target time round into one bucket: bucket_per_ms buckets per ms frame for frame at the same speed, speed_vote_spread_ms wide at another speed, one hold wide when the cadences differ; the bucket's median offset; rank negative vote count then abs first observed offset",
        "proof": "Descriptors and votes are proposals only; no exact-hash/audio-hint fallback",
    },
    "video": {
        "peak": 96,
        "local4": 24,
        "local8": 16,
        "concentration8": 0.7,
        "concentration_level": 12,
        "signed8": 10,
        "signed16": 7,
        "signed32": 3.5,
        "near_ratio": 2,
        "near_share": "1/4",
        "near_window_ms": 1000,
        "max_frame_gap_ms": 250,
        "pair_tolerance_ms": "1/2",
        "residual": "left-right of two canonical pictures on one grid (float32, 8-bit limited scale); every cell of every plane",
        "absolute_tiles": "mean absolute residual and fraction above12; four phases0,size/2; include0 and far edge; partial tiles use actual area",
        "signed_tiles": "absolute signed mean; full8/16/32 tiles at half-tile stride plus far-edge full window; smaller plane whole mean; float64 integral sums",
        "aggregation": "excess = maximum over planes and metrics of value/limit, cheapest metric first, stopped once above near_ratio; at most 1 agrees (every limit inclusive)",
        "near": "a frame above a limit by at most near_ratio agrees only while at most near_share of the frames within near_window_ms/2 of it, itself included, are above a limit or unpaired; a frame above near_ratio or without a partner never agrees",
        "calibration": "canonical pictures of real library files. Same footage (about 10300 frame pairs of 20 episode pairs: same encode, 8-bit against 10-bit, Blu-ray against web, 1080p against 720p, 24 against 25 fps, cropped against uncropped): excess at most 0.90 in 99.25% of frames, the rest isolated frames at fades and flashes up to 2.84; largest clean values peak 68.25, local4 15.71, local8 10.23, concentration8 0.44, and signed8/16/32 6.78/4.49/3.09 at the 99th percentile. Different footage: another scene at least 22, another title card at least 6.45, and the nearest sustained case (one episode's end logos against another's) 2.6 to 3.0 in every frame, which the share rule refuses",
        "pairing": "reference time = speed x target time + offset; a target frame is compared with every reference frame within hold + max(pair_tolerance_ms, one container tick of either stream) of its reference time and takes its best; a reference frame between the target's first and last frames takes its best target frame the same way; positive target gap<=250ms; both endpoints must agree",
        "support": "target frame span of each continuous pair of agreeing frames, clipped to the window, never expanded; last observed frame START is boundary; a target frame that does not agree vetoes its whole interval plus250ms, a reference frame that does not agree its target time plus hold plus250ms",
    },
    "timing": {
        "speed_tolerance": "1/20",
        "speed_vote_spread_ms": 2,
        "hint_tick_ms": 1,
        "speeds": "reference time = speed x target time + offset; speeds tried: 1, and the ratio of the two declared frame rates when it is not 1 but within speed_tolerance of it (film rate against 25 fps, 23.976 against 24); a larger ratio (23.976 against 29.97) is the same speed with repeated frames",
        "hold": "0 when speed x the target's frame interval equals the reference's (frame for frame); otherwise the longer of the two: a frame's partner is any frame the other file shows meanwhile",
        "hints": "a target hint agrees with a reference hint within hold + hint_tick_ms of its reference time",
        "search": "a reference is searched over the window's own position at every speed tried, widened by reference_radius_ms",
    },
    "audio": {
        "window_ms": 20,
        "hop_ms": 10,
        "chunk_seconds": 10,
        "timestamp_slack_ms": 10,
        "rmse": 0.06,
        "nrmse": 0.6,
        "correlation": 0.85,
        "peak": 0.2,
        "silence": 1e-7,
        "denominator_floor": 1e-30,
        "novelty_ratio": 4,
        "novelty_floor": 5e-5,
        "novelty_level": 0.03,
        "novelty_windows": 5,
        "moving_floor": 8e-4,
        "moving_level": 0.08,
        "moving_windows": 2,
        "phase_shared_ratio": 1,
        "phase_floor": 1e-3,
        "phase_level": 0.1,
        "phase_windows": 5,
        "short_phase_guard_ms": 40,
        "context_trim_ms": 40,
        "timestamps": "a frame's container timestamp may sit timestamp_slack_ms from where the count of decoded samples puts it (the demuxer estimates the timestamps of frames laced into one Matroska block: up to 5.7 ms over 127 library files, never accumulating); a larger step is a gap and fails the read; a track that starts or ends inside the window is read from its first or to its last sample",
        "identity": "Canonical sounds x,y; R=max(RMSx,RMSy),E=RMS(x-y),C=sum(x*y)/max(sqrt(sumx²*sumy²),1e-30),P=maxabs(x-y); E<=.06,E/max(R,1e-7)<=.6,P<=.20; C>=.85 if R>1e-7",
        "spectra": "float64; N=rate//50,H=rate//100; numpy.hanning(N); complex rfft(x*w)*sqrt(2)/N; all bins including DC/Nyquist; no fitting",
        "magnitude": "M=max(absX-4absY,absY-4absX,0)",
        "level": "each spectral limit is its floor or its level share of the smallest R among the windows the difference is held across, whichever is larger: two encodes or mixes of one recording differ in proportion to the sound, a sound only one of them has does not shrink with it",
        "weak": "per-bin min M across5 consecutive windows; sqrt(sum_bins held²)>max(5e-5,.03 level) veto60ms plus250ms",
        "moving": "L[t]=sqrt(sum_bins M²); min(L[i],L[i+1])>max(8e-4,.08 level) veto30ms plus40ms; bins may move",
        "phase": "Q=max(abs(X-Y)-min(absX,absY),0); per-bin min across5; sqrt(sum_bins held²)>max(1e-3,.1 level) veto60ms plus40ms",
        "calibration": "canonical sounds of real library files. The same recording in two releases (Blu-ray DTS against web E-AC-3, web against web, stereo against 5.1, one encode family): spectral differences at most 0.063 (moving), 0.027 (weak) and 0.087 (phase) of the level, their 99th percentiles 0.033, 0.002 and 0.064; the floors alone refused 13% of the windows of a Blu-ray against web pair. Speech mixed into one of two releases at the music's level is refused in 89 to 98% of the windows it sounds in, 6 dB below it in 53 to 77%, 10 dB below in 12 to 59%",
        "clock": "canonical rate; both sounds on the target's canonical sample grid, the reference read on its sound clock (speed, and sound offset to 1/64 sample) and multiplied by the level found with it; compared from the first sample both hold to the last; fixed sample-index grid, never reset at chunks",
        "streaming": "One sequential prefix decode/audit per stream and comparison, bounded chunks and rolling5 spectra; carry every veto; all contexts exhausted and exited successfully before support",
        "tracks": "Every target track against its reference track: the track at the same place among the reference's tracks of its language, else the track at its own position; a reference without a partner for a track is left out; each track as its canonical sound, so codec, channel layout and sample rate may differ; the channels mixed are recorded per track; no phase or warp fit",
        "extent": "ceil first window start to floor(last window start+20ms); trim40ms both ends; no padding; retain audio pieces>=500ms",
    },
    "sound_offset": {
        "search_ms": 1000,
        "probe_ms": 12000,
        "block_ms": 1000,
        "correlation": 0.5,
        "tie": 1e-6,
        "gain_limit": 4,
        "track": "every mapped track has its own sound clock: the first track's is looked for around the picture's offset, the others' around the first's; a track with none drops the proposal",
        "probe": "up to probe_ms of the target inside the proposal's support, shrunk by search_ms at each end when that leaves 500ms, centred on the median target frame whose descriptor agrees with the reference on the picture's clock (the support's centre when none agrees)",
        "search": "both canonical sounds, the reference read at the proposal's speed; the probe in blocks of block_ms (a shorter last block dropped unless it is the only one); per block, normalised cross-correlation (float64 FFT) over every whole-sample lag within search_ms that the reference contains; the block with the highest peak decides, among its scores within tie of the peak the lag nearest the expected one wins, and a parabola through it and its two neighbours places it between samples (kept to 1/64 sample)",
        "level": "the least-squares factor that brings the reference's sound to the target's at the chosen lag (two releases are rarely mastered at one loudness); outside 1/gain_limit..gain_limit drops the proposal",
        "gate": "a deciding peak below correlation drops the proposal; lag and level are a proposal only: strict sound identity on the sound's clock and picture identity on the picture's must both hold over the same target time",
        "calibration": "the sound's offset between two files against the picture's offset between them, measured on the 104 pairs whose sounds correlate at 0.95 or better among 18 episodes of one season (17 Blu-ray encodes and one web release): from -413 to +372 ms, 21 pairs by more than 250 ms and 46 by more than 150 ms (one sync error per file, the earliest and the latest 415 ms apart, explains every pair to 24 ms rms; the picture offset itself is only known to a frame, about 42 ms). search_ms leaves room for more than twice that spread; a wider search only finds a lag, it never confirms anything",
    },
    "support": {
        "guard_ms": 250,
        "minimum_run_ms": 500,
        "guards": "Conservative content/word preservation, NOT timestamp uncertainty or a frame-gap derivation",
        "rounding": "Failed audio supports round outward before guards; intersect rational video/audio; anchor then ceil start/floor end; never bridge holes except as the bridge section allows",
        "pieces": "Sort target start then descending length; target nonoverlap and monotonic nonreused reference time; picture and sound offsets change only across separately anchored holes",
    },
    "bridge": {
        "max_gap_ms": 3000,
        "suggested_window": True,
        "rule": "Inside one suggested window for the exact file (a Plex marker, or the times an online database gives), a hole between two neighbouring confirmed runs (each confirmed by sound and picture against a reference) is filled when it is at most max_gap_ms long, lies entirely inside the window, and no range the owner keeps overlaps it; the filled hole is its own match evidence marked bridged with its start, end and length, carries the reference and channel details of the run before it and no offset, and counts as confirmed time for plex_confirmed_share; holes longer than max_gap_ms, holes touching the window's ends or outside it, and files with no suggested window are never filled and stay protected keeps; the result is still a proposal the owner approves",
    },
    "online": {
        "sources": ["skipdb", "introdb", "theintrodb"],
        "agree_ms": 5000,
        "kinds": ["intro", "credits"],
        "times": "Each episode is asked once per source and remembered; IntroDB and TheIntroDB carry no duration, SkipDB is matched to the file's duration; a time is read on the file's own clock by the Intro & Credits rules (25 fps against film rate) and dropped when it is not plausible for the file",
        "hints": "A hint only adds a search place and never decides: when comparing the target's window against the default reference neighbourhood confirmed less than plex_confirmed_share of it, the reference is also searched where the target's online position, shifted by the reference's own online position, puts it (or around the reference's online position when the target has none); sound and picture confirmation decide exactly as before",
        "windows": "An online time is a suggested window like Plex's: it is compared the same way and confirmed by at least plex_confirmed_share, otherwise stored as a proposed skip with origin online naming its sources; where it agrees with a Plex marker of the same kind within agree_ms at both ends it names both on the Plex suggestion; where it overlaps a Plex marker of the same kind and differs it is not added; the opening and ending fallback windows give way to it",
    },
    "anchors": {
        "edge_ms": 500,
        "span_ms": 200,
        "temporal_rms": 0.5,
        "minimum_total_frames": 6,
        "minimum_group_frames": 3,
        "eligible": "lo<=nativePTS<hi; a reference hint within hold + hint_tick_ms of speed x targetPTS + offset; both per-plane STD>=8 and descriptor MSE<=25",
        "start": "Try eligible p increasing; group through p+min(500ms,(lastEligiblePTS-p)/2); >=3 frames,span>=200ms,RMS descriptor first-to-last>=.5",
        "end": "Try q decreasing; last500ms ending q, only PTS strictly after start group's LAST; same group requirements; genuinely disjoint native records",
        "projection": "First start-anchor to last end-anchor; >=500ms before inward integer projection; do not infer final frame duration",
    },
    "metadata": {
        "color_fields": ["color_range", "color_space", "color_primaries", "color_transfer"],
        "unspecified_tokens": [None, "", "unknown", "unspecified"],
        "reserved": "Reject reserved and malformed values, do not canonicalize to unspecified",
        "range": ["tv", "pc", "limited", "full"],
        "full_range_tokens": ["pc", "full"],
        "transfer_classes": {"smpte2084": "pq", "arib-std-b67": "hlg"},
        "matrix_classes": {"bt470bg": "bt601", "smpte170m": "bt601", "bt2020nc": "bt2020", "bt2020c": "bt2020"},
        "space": [
            "gbr",
            "bt709",
            "fcc",
            "bt470bg",
            "smpte170m",
            "smpte240m",
            "ycgco",
            "bt2020nc",
            "bt2020c",
            "smpte2085",
            "chroma-derived-nc",
            "chroma-derived-c",
            "ictcp",
        ],
        "primaries": [
            "bt709",
            "bt470m",
            "bt470bg",
            "smpte170m",
            "smpte240m",
            "film",
            "bt2020",
            "smpte428",
            "smpte431",
            "smpte432",
            "jedec-p22",
            "ebu3213",
        ],
        "transfer": [
            "bt709",
            "gamma22",
            "gamma28",
            "smpte170m",
            "smpte240m",
            "linear",
            "log",
            "log_sqrt",
            "iec61966-2-4",
            "bt1361e",
            "iec61966-2-1",
            "bt2020-10",
            "bt2020-12",
            "smpte2084",
            "arib-std-b67",
        ],
        "stream": "progressive video without declared crop, rotation or side data that changes what the samples mean (HDR mastering, light level and Dolby Vision records only describe); positive size, sample aspect ratio and cadence; named colour declarations; codec, profile, pixel format, bit depth, resolution and frame rate may differ between the files compared",
        "frames": "Every native frame complete, unique rational PTS, declarations stable within a window; all planes; reject interlace, crop, rotation and unsupported interpretation; two files' frames must be of one colour class and one framing (canonical.picture)",
        "chroma": "Known named supported value only; same-decode when available or exact unique PTS coverage of fully successful bounded constant audit; preserve audited-window-constant provenance; not global uniformity",
        "unknown": "An undeclared transfer is read as standard dynamic range and an undeclared matrix by the picture's size, as players read them; the fields a file leaves undeclared are recorded with the evidence; code-signal only, never rendering equivalence; missing records/malformed declarations fail closed",
    },
    "fitted_picture": {
        "scale_span": "1/20",
        "shift_span": "1/20",
        "profile_margin": "2/25",
        "inset": "1/25",
        "bar_level": 24,
        "bar_spread": 4,
        "dark_level": 30,
        "min_structure": 0.05,
        "min_pairs": 3,
        "min_plane_spread": 2.5,
        "luma_gain": ["3/4", "4/3"],
        "luma_offset": 40,
        "chroma_gain": ["2/5", "5/2"],
        "chroma_offset": 100,
        "accept_share": "1/2",
        "samples": 4,
        "sample_ms": 250,
        "jitter_ms": 90,
        "rule": "Only where the sound confirms a stretch the strict picture comparison did not: the same footage framed or graded differently in the two files. One fit per pair of files, measured from samples instants of the stretch (sample_ms of frames each, paired by the clock): per axis the scale (within scale_span of 1) and shift (within shift_span of the frame) at which the two luma edge profiles agree best (each scaled to the same total, inside each frame's content: bars that are nearly black and flat at its edge, and profile_margin of its border, are left out), then per plane the least-squares line reference = gain x target + offset through the cells of the fitted pictures (refitted once without cells beyond 2.5 standard deviations of the line; identity for a plane whose cells vary less than min_plane_spread; refused when a gain or offset leaves its bounds). The fit stands only when at least accept_share of the sample pairs are within near_ratio of agreeing under it. It is then applied to every frame of the stretch (the target's rectangle inside the inset and both contents, its image in the reference, the reference's picture with the line taken out) and each pair is judged by the unchanged video limits, near-miss share and veto rules, with each frame paired with every frame the other file shows within jitter_ms of where the clock puts it (two releases of one episode often differ by a frame or two in where each picture falls, and the best partner is judged); a stretch counts where the strict comparison or the fitted one agrees, so nothing the strict comparison confirms changes",
    },
    "generation": "Stat identity not live digest; recheck every target/reference after all contexts and immediately before persistence; cancellation/errors invalidate whole dependent proof",
    "runtime": {
        "structural_formats": [
            "yuv420p",
            "yuv422p",
            "yuv444p",
            "yuvj420p",
            "yuvj422p",
            "yuvj444p",
            "yuv420p10le",
            "yuv422p10le",
            "yuv444p10le",
        ],
        "native_frame_limit_bytes": 67108864,
        "metadata_queue_records": 2,
        "precision": "Canonical pictures float32 on the 8-bit limited scale from exact float64 sums; integrals/std/audio float64; rational native clocks; frame rates enter only the candidate speeds and holds",
        "comparison": "Canonical pictures, sounds and every limit are computed on the CPU by numpy alone from the decoded samples, whichever decoder (software or GPU) produced them: no FFmpeg scaling, colour conversion or resampling",
        "audio_clock_resolution": "Fraction support is the canonical sample grid; source-frame audit respects declared PTS tick quantization within timestamp_slack_ms, not sub-tick source-clock proof",
        "executable_pair": "Configured FFmpeg selected once per analysis and passed through every native context; require its actual sibling ffprobe, no unrelated PATH fallback or automatic alternate decoder",
        "validation": "FFmpeg5.1.9 local DEV is not FFmpeg8.1.2 acceptance; actual supported deployment runtime and whole-workload resource proof required separately",
        "resources": "one analysis CPU/FFmpeg threads1; bounded retained frames/chunks, not a universal2GiB whole-app guarantee; late audio prefix is linear work, not fast seeking",
    },
    "limitations": "Magnitude4x masks same-bin additions; equal-amplitude phase dead zone through60degrees; floors/persistence miss sufficiently brief,weak,drifting changes; a sound added well below the level of the sound both files share is not told from two releases' own differences (see audio calibration); a sound added to two channels in exact opposite phase cancels in the mono mix; not compared, so never confirmed: bars or letterboxing burned into one file only, a crop combined with another resolution, HDR against SDR, bt601 against bt709, a speed change with pitch correction (sound time-stretched instead of resampled), irregular telecine cadences, releases graded in a way one gain and offset per plane cannot undo (fitted_picture), a shift or scale beyond its span, interlaced or rotated video, VC-1, a target with a sound track its references lack; HDR pictures are compared in their own code values with limits measured on SDR pairs; no semantic guarantee; new protected failure remains failure",
    "suggestions": "Plex's own intro and credits markers for the exact file, and the times online databases give for it, are the comparison's to propose only when verified runs plus filled bridge holes cover at least plex_confirmed_share of the window; otherwise the window is stored as a proposed skip with origin plex or online naming who suggested it, the smaller confirmed fragments inside it are dropped and noted, and it is never eligible until the owner approves that exact range with an explicit acknowledgment; keep vetoes, freshness and review rules unchanged",
}
ADMISSION_REVISION = PROFILE_SPEC["admission_revision"]
PROFILE_FINGERPRINT = hashlib.sha256(
    json.dumps(PROFILE_SPEC, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
).hexdigest()
POLICY_VERSION = "2:" + PROFILE_FINGERPRINT

# Earlier profiles whose stored results stay valid, as ``(id, fingerprint)``. A new profile normally makes every stored
# result stale at once (nothing older is current), which also stops Plex-bound work on the whole library until it is
# analysed again. List an earlier profile here only when the new one confirms everything it confirmed (a rule that
# adds a way to confirm more and leaves every earlier one unchanged): its results are then still true, so they stay
# current and are served as before, and each is replaced by an analysis under the new profile in its own time (the
# backfill takes the older ones, see ``store.unanalyzed``). A profile that could contradict an earlier one must not
# be listed.
COMPATIBLE_PROFILES = (
    ("native-signal-review-first-v9", "98dc15efd5496fcd33ec6057989706d75c94745fb50cb260379ac560d7047046"),
)
ACCEPTED_PROFILES = ((PROFILE_ID, PROFILE_FINGERPRINT), *COMPATIBLE_PROFILES)
ACCEPTED_POLICY_VERSIONS = tuple("2:" + fingerprint for _, fingerprint in ACCEPTED_PROFILES)


def is_current_profile(metrics):
    """Whether a stored piece of evidence was made under this profile or a compatible earlier one."""
    return (
        isinstance(metrics, Mapping)
        and (
            metrics.get("verification_profile"),
            metrics.get("profile_fingerprint"),
        )
        in ACCEPTED_PROFILES
    )


def is_accepted_policy(policy_version):
    """Whether a stored result's policy version is this profile's or a compatible earlier one's."""
    return policy_version in ACCEPTED_POLICY_VERSIONS
