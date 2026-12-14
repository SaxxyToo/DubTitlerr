#!/usr/bin/env python3
"""Measured-silence support for the card pipeline: the ``silence`` artifact and the
pre-reflow normalization it powers (silence-anchored decomposition).

Whisper's segment boundaries are not pause boundaries. The endpoint model
(whisper-large-v3-turbo-subs) emits MEGA-SEGMENTS -- 13-14 s routinely and one
documented 139 s "segment" over the 18-20 min mark of One Pace S19E16 -- and reflow's
DEJITTER_GAP policy closes every intra-segment gap on the premise that "words are one
continuous utterance, so any gap is an alignment artifact". Inside a mega-segment that
premise is false: the run glues cards across real silence (intro gaps, pauses) and word
onsets pinned into that silence display text over it.

This module measures the dub audio's real silences once per episode (ffmpeg
``silencedetect``, cached in the ``silence`` store artifact keyed by the source file's
fingerprint) and applies the two pre-reflow corrections the spec calls
silence-anchored decomposition:

  * (B) :func:`decompose_segments` -- a segment longer than ``SEGMENT_MAX_SPAN_S`` is
    cut at every measured region (>= ``SEGMENT_SILENCE_MIN_S``) strictly inside it.
    The region becomes the BOUNDARY between sub-segments: each sub-segment is bounded
    by silence boundaries (the previous region's end / the next region's start), and
    words are re-assigned to sub-segments by their start time (their ``seg`` index is
    updated; their own times are kept). reflow then never sees a segment claiming
    continuity across a real pause.
  * (D) :func:`snap_onsets` -- a word whose onset sits INSIDE a measured region while
    its end is outside it is a mispin into silence; its start snaps forward to the
    region's end (never earlier, never past the word's own end). This complements the
    word-span sanitize step for sub-2.5 s mispins.

The gap policy itself (C) lives in reflow.py, which receives the regions as DATA
(``reflow(..., silences=...)``) and keeps its old behavior when they are absent.

Timeline: silencedetect reports on the extracted-wav timeline (measured against a
delayed-start stream: the filter reports stream-relative, zero-based times -- silence
in the wav at 2-4 s reads as 2-4 s even when the stream's start_time is 1.5 s), which
is the timeline whisper's words arrive on. :func:`load_regions` applies the same audio
start offset ``generate._apply_audio_start_offset`` moves the words by, so regions and
words always share one timeline.

Stdlib only, and it must stay that way: this module sits next to artifact_store on
paths a minimal app dir can import (no ``common``/pysubs2). The parse functions are
pure and I/O-free in the same style tools/vad.py uses (module-level regex over ffmpeg
stderr). tools/vad.py's ``parse_silencedetect_output`` sums ``silence_duration``
values and cannot represent regions, so region parsing lives here; importing tools.vad
would also drag common (pysubs2) and a ``sys.path`` side effect into the pipeline for
no functional gain.
"""

from __future__ import annotations

import os
import re
import subprocess

from dubtitlerr.core import artifact_store

# --- Tunables (spec: noise=-30dB, d=0.25 for the measurement) ----------------
SILENCE_SCHEMA_VERSION = 1
SILENCE_NOISE_DB = -30  # ffmpeg silencedetect noise floor
SILENCE_MIN_DUR_S = 0.25  # shortest gap silencedetect will report
SEGMENT_MAX_SPAN_S = 6.0  # (B) a segment longer than this decomposes at measured pauses
SEGMENT_SILENCE_MIN_S = 0.35  # (B) a measured region must be this long to cut a segment


# ============================================================================
# Pure decision core -- no I/O, no subprocess. Unit-testable with synthetic
# strings and dicts, exactly like tools/vad.py's pure section.
# ============================================================================

_SILENCE_START_RE = re.compile(r"silence_start:\s*(-?[0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)")


def parse_silencedetect_regions(stderr_text: str) -> list[tuple[float, float]]:
    """Pure text parser: ``(start, end)`` of every silence interval ffmpeg's
    ``silencedetect`` filter prints to stderr, paired in emission order (one
    ``silence_start`` then its ``silence_end``; an interval cut off at the end of the
    analysis has no end and is dropped). Same parsing style as tools/vad.py's
    ``parse_silencedetect_output`` and generate.py's ``_detect_silences`` -- a
    module-level regex over the stderr text, no I/O. Text with no matches parses to
    []: "no reported silence" is a real result, not an error."""
    starts = [float(m) for m in _SILENCE_START_RE.findall(stderr_text)]
    ends = [float(m) for m in _SILENCE_END_RE.findall(stderr_text)]
    return [(s, e) for s, e in zip(starts, ends) if e > s]


def _sorted_regions(regions) -> list[dict]:
    """Regions as ``{"start", "end"}`` dicts sorted by start (defensive copy). The
    measurement emits them in order; sorting keeps every consumer deterministic
    whatever order a cache read hands back."""
    out = [{"start": float(r["start"]), "end": float(r["end"])} for r in regions or []]
    out.sort(key=lambda r: (r["start"], r["end"]))
    return out


def snap_onsets(words: list[dict], regions) -> list[dict]:
    """(D) Onset safety net. A word whose start falls INSIDE a measured silence region
    while its end is outside it is timed to begin during silence the audio says is
    there; snap its start forward to the region's end -- never earlier, never past the
    word's own end (``min(region_end, word_end)``). A word fully inside a region, or
    starting outside it, is left alone: that population is the word-span sanitize
    layer's job. Pure and copy-on-write: the input list is never mutated."""
    regs = _sorted_regions(regions)
    out = []
    for w in words:
        s0, e0 = w.get("start"), w.get("end")
        if s0 is None or e0 is None or not regs:
            out.append(w)
            continue
        # max end over containing regions: deterministic even for overlapping regions
        candidates = [r["end"] for r in regs if r["start"] <= s0 < r["end"] and e0 > r["end"]]
        if not candidates:
            out.append(w)
            continue
        snapped = min(max(candidates), e0)  # never after the word's own end
        out.append({**w, "start": snapped} if snapped != s0 else w)
    return out


def decompose_segments(
    words: list[dict],
    segments: list[dict],
    regions,
    max_span: float = SEGMENT_MAX_SPAN_S,
    min_silence: float = SEGMENT_SILENCE_MIN_S,
) -> tuple[list[dict], list[dict]]:
    """(B) Split over-long ASR segments at measured silence.

    A segment whose span exceeds ``max_span`` and strictly contains measured regions
    of >= ``min_silence`` is cut AT each such region: the region becomes the boundary
    between sub-segments, so a sub-segment is bounded by silence boundaries --
    piece 0 = [seg.start, first region's start], piece k = [region k-1's end, region
    k's start], piece N = [last region's end, seg.end]. The region interiors belong
    to no sub-segment: that is the pause.

    Words are re-assigned to sub-segments by their start time -- a word starting at or
    after a region's start joins the following sub-segment -- and their ``seg`` index
    is updated to the new sub-segment's index. Words keep their own times (reflow's
    existing clamp bounds strays against their sub-segment, exactly as it did against
    the whole segment). A word starting inside a region therefore lands at the pause's
    far edge under that clamp, in the same direction (D) snaps onsets.

    Sub-segments copy the parent's ``no_speech_prob`` (card_confidence reads it per
    segment). Segments without an inner region -- and the whole run when ``segments``
    or ``regions`` is empty -- pass through with re-indexed (or untouched) word
    ``seg`` fields. Pure and deterministic; inputs are never mutated."""
    if not segments or not regions:
        return list(words), list(segments)
    # ``min_silence`` is the CUT threshold, not the measurement floor: silencedetect reports
    # every gap from SILENCE_MIN_DUR_S (0.25 s) up, and a 250-300 ms gap is a breath inside a
    # phrase, not a boundary that can hold a card on either side. Without this filter the
    # parameter was dead and every measured region cut, which split single spoken lines on
    # pauses the spec says are too short to cut at.
    regs = [r for r in _sorted_regions(regions) if r["end"] - r["start"] >= min_silence]
    if not regs:
        return list(words), list(segments)
    new_segments: list[dict] = []
    # per old segment index: None when kept whole, else the list of (lo, hi) pieces
    pieces_of: list[list[tuple[float, float]] | None] = []
    # per old segment index: the inner regions of the split ones (for word assignment)
    inner_of: list[list[dict]] = []
    # per old segment index: the new indices its words may take
    idx_of: list[list[int]] = []
    for seg in segments:
        s0 = float(seg.get("start") or 0.0)
        e0 = float(seg.get("end") or 0.0)
        inner = [r for r in regs if s0 < r["start"] and r["end"] < e0]
        if e0 - s0 <= max_span or not inner:
            pieces_of.append(None)
            inner_of.append([])
            idx_of.append([len(new_segments)])
            new_segments.append(dict(seg))
            continue
        bounds = [s0] + [x for r in inner for x in (r["start"], r["end"])] + [e0]
        pieces = [(bounds[k], bounds[k + 1]) for k in range(0, len(bounds) - 1, 2)]
        pieces_of.append(pieces)
        inner_of.append(inner)
        idx_of.append([])
        for lo, hi in pieces:
            idx_of[-1].append(len(new_segments))
            new_segments.append({"start": lo, "end": hi, "no_speech_prob": seg.get("no_speech_prob", 0.0)})
    out_words = []
    for w in words:
        i = w.get("seg", 0)
        if not isinstance(i, int) or i < 0 or i >= len(pieces_of):
            out_words.append(w)  # no known segment: leave the word exactly as stored
            continue
        pieces = pieces_of[i]
        if pieces is None:
            out_words.append({**w, "seg": idx_of[i][0]} if w.get("seg", 0) != idx_of[i][0] else w)
            continue
        s0 = w.get("start")
        # a None onset cannot be placed by time; the carry-forward in reflow._normalize
        # will place it, so keep it at the head piece rather than guessing
        k = 0 if s0 is None else sum(1 for r in inner_of[i] if r["start"] <= float(s0))
        k = min(k, len(pieces) - 1)
        out_words.append({**w, "seg": idx_of[i][k]})
    return out_words, new_segments


def normalize(words: list[dict], segments: list[dict], regions) -> tuple[list[dict], list[dict]]:
    """The whole pre-reflow normalization, in order:

    (D) the onset snap first -- it moves mispinned onsets out of measured silence so
    (B) assigns them cleanly to the following sub-segment -- then (B) decomposition.
    Pure and deterministic; inputs are never mutated. Called with no regions this is
    an identity on (words, segments)."""
    regs = _sorted_regions(regions)
    return decompose_segments(snap_onsets(words, regs), segments, regs)


# ============================================================================
# I/O -- the ffmpeg measurement and its fingerprint-keyed store cache. Never
# raises: a measurement failure degrades to "no measured silence", i.e. exactly
# the pre-feature gap behavior, never a failed episode.
# ============================================================================


def fingerprint(path: str) -> dict | None:
    """Identity of the source file the measurement came from: path + size + mtime.
    None when the file cannot be stat'ed (then nothing can be measured either)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {"path": os.path.abspath(path), "size": st.st_size, "mtime": round(st.st_mtime, 3)}


def measure_regions(video: str, idx: int, timeout: float) -> list[tuple[float, float]] | None:
    """Run ``silencedetect`` over the DUB audio stream of ``video`` and return the
    regions on the extracted-wav timeline, or None when measurement fails.

    ``idx`` is the global stream index from generate.eng_audio_index() -- the SAME
    pick extract_wav maps (``-map 0:{idx}``); stream indices are never hardcoded.
    The decode is audio-only and bounded by ``timeout`` (generate.FFMPEG_TIMEOUT);
    a full episode measures in seconds."""
    try:
        r = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "info",
                "-i",
                video,
                "-map",
                f"0:{idx}",
                "-af",
                f"silencedetect=noise={SILENCE_NOISE_DB}dB:d={SILENCE_MIN_DUR_S}",
                "-f",
                "null",
                "-",
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except Exception:  # noqa: BLE001 - a probe/decode failure must never fail the episode
        return None
    if r.returncode != 0:
        return None
    return parse_silencedetect_regions(getattr(r, "stderr", "") or "")


def load_regions(stem: str, video: str, idx: int, timeout: float, shift: float = 0.0) -> list[dict]:
    """Measured silence regions for one episode, on the WORDS' timeline, computed at
    most once per source file.

    The ``silence`` store artifact holds ``{schema_version, fingerprint, regions}``;
    the regions are stored post-``shift`` (already on the words' timeline -- the shift
    is a function of the same file the fingerprint covers). A cache hit needs no
    ffmpeg: the fingerprint (path + size + mtime) must match the current file
    exactly, and anything else -- missing row, older schema, replaced file -- is a
    miss and re-measures. A failed measurement returns [] and caches NOTHING (a
    transient decode failure must not pin "no silence" for the episode); a failed
    cache write is logged and dropped for the same reason scene_cuts() drops it --
    the regions are already in hand."""
    fp = fingerprint(video)
    if fp is None:
        return []
    doc = artifact_store.get_json(stem, "silence")
    if isinstance(doc, dict) and doc.get("schema_version") == SILENCE_SCHEMA_VERSION and doc.get("fingerprint") == fp:
        try:
            return [{"start": float(r["start"]), "end": float(r["end"])} for r in doc.get("regions") or []]
        except (KeyError, TypeError, ValueError):
            pass  # corrupt cache -> fall through and re-measure
    measured = measure_regions(video, idx, timeout)
    if measured is None:
        return []
    regions = [{"start": round(s + shift, 3), "end": round(e + shift, 3)} for s, e in measured]
    doc = {"schema_version": SILENCE_SCHEMA_VERSION, "fingerprint": fp, "regions": regions}
    try:
        artifact_store.put_json(stem, "silence", doc)
    except Exception as e:  # noqa: BLE001 - the cache is an optimisation only
        print(f"silence artifact write failed for {os.path.basename(stem)}: {e}", flush=True)
    return regions
