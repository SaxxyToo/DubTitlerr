#!/usr/bin/env python3
"""Measured-silence support for the card pipeline: the ``silence`` artifact and the onset snap.

Whisper's segment boundaries are not pause boundaries, and a word it times into a pause shows text over
silence. This module measures the dub audio's real silences once per episode (ffmpeg ``silencedetect``,
cached in the ``silence`` store artifact keyed by the source file's fingerprint). They are used twice:

  * :func:`snap_onsets` -- a word whose onset sits INSIDE a measured region while its end is outside it
    is a mispin into silence; its start snaps forward to the region's end (never earlier, never past
    the word's own end). This complements the word-span sanitize step for sub-2.5 s mispins.
  * the gap policy in reflow.py, which receives the regions as DATA (``reflow(..., silences=...)``) and
    keeps its old behavior when they are absent.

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
    """Onset safety net. A word whose start falls INSIDE a measured silence region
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
    cache write is logged and dropped:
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
