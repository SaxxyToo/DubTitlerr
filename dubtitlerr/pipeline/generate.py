#!/usr/bin/env python3
"""Gold dubtitle GENERATION — transcribe an anime's English-dub audio into a
time-coded subtitle, biased toward correct franchise spellings and with per-segment
confidence captured for a downstream repair pass.

Transcribes through one of two backends, selected by ASR_BACKEND: in-process
faster-whisper (an optional dependency, installed from a source checkout with
`pip install -e ".[local]"`) or an OpenAI-compatible /audio/transcriptions endpoint
(the only backend the published image carries).

Per video:
  1. pick the English audio stream (by language tag) and extract 16k mono wav,
  2. faster-whisper (large-v3-turbo, or large-v3 on 6GB+ cards -- see WHISPER_MODEL below),
     task=transcribe (English dub -> English text),
     word_timestamps + vad_filter + initial_prompt glossary,
  3. conservative name-correction sweep against the franchise glossary,
  4. write <stem>.eng.dubtitles.srt.work (the working copy, #429) and the conf card list (store kind ``conf``; segment
     confidences: start,end,avg_logprob,no_speech_prob) for the repair stage.

Usage:
  python3 generate.py /media/.../Episode.mkv [more.mkv ...]   # explicit files
  python3 generate.py --root "/data/media/anime-tv/One Pace/Season 15"  # walk dir

Env:
  WHISPER_MODEL   default large-v3-turbo  (local backend only; no image bakes a model, so
                  this is what a source checkout loads. See the MODEL comment.)
  COMPUTE_TYPE    default int8  (Pascal-friendly, fits 6GB; try float16 for max quality)
  MODEL_DIR       default /subgen/models  (reuse subgen's downloaded model)
  FFMPEG_TIMEOUT  default 1800  (seconds; the wav decode in extract_wav. Raised from
                  600 -- a 556 MB episode failed at 600s on the measured NAS read
                  rate. Raise it further on a slower mount; a timeout here fails
                  the episode)
  FFPROBE_TIMEOUT default 60   (seconds; both ffprobe calls -- audio-stream pick and
                  duration. The stream pick reads the same remote file as the decode)
  MEDIA_UID/GID   default 99/100
  GLOSSARY_DIR    default /config/glossaries  (V2 C1: where <show>.lastrun.json is written,
                  same dir mine_glossary.py/repair.py use for the show's glossary itself)
Built with help of Claude (Anthropic).
"""

import bisect
import hashlib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import wave

try:  # local ASR only: the lite (endpoint-backed) image ships no torch/ctranslate2
    from faster_whisper import WhisperModel
except ImportError:  # pragma: no cover - endpoint-only deployments
    WhisperModel = None


from dubtitlerr.core import artifact_store, builtin_asr, common, media_select, names, reftracks
from dubtitlerr.core.common import (
    EXTRA_DIRS,
    STAMP_SUFFIX,
    VIDEO_EXTS,
    atomic_write,
    claim_episode,
    out_for,
    read_stamp,
    read_words,
    stale_tiers,
    stale_version_stamp,
    stamp_valid,
    ts_srt,
)
from dubtitlerr.glossary import anilist_titles, approval, glossary
from dubtitlerr.pipeline import (
    boilerplate,
    budget,
    hallucination,
    names_prompt,
    ordering,
    punctuation,
    qc,
    reflow,
    silence,
    word_span,
)
from dubtitlerr.pipeline import generate_config as gc
from dubtitlerr.pipeline.generate_artifacts import (
    _clear_failure_markers,
    _glossary_version,
    _model_version,
    _note_words_stats,
    _write_qc,
    decoder_identity,
    drop_parked_sidecars,
    force_park_sidecars,
    park_stale_sidecars,
    parked_sidecars,
    write_words,
)
from dubtitlerr.pipeline.generate_common import log
from dubtitlerr.pipeline.generate_scope import (
    _force_redo,
    _forced_partition,
    _log_scope,
    _rebuilt_since,
    _request_since,
    _write_run_report,
    partition_todo,
    scope_report,
)

_CONFIG_NAMES = frozenset(
    {
        "ASR_BACKEND",
        "ASR_DEVICE",
        "ASR_KEY_ENV",
        "ASR_MODEL",
        "ASR_REFERER",
        "ASR_TIMEOUT",
        "ASR_URL",
        "AUDIO_START_THRESHOLD",
        "CHUNK_MIN",
        "CHUNK_SLACK",
        "CHUNK_TARGET",
        "COMPUTE",
        "CONF_SUFFIX",
        "CRASH_KIND",
        "CUTS_VERSION",
        "ENDPOINT_MAX_ATTEMPTS",
        "ENDPOINT_RETRIES",
        "FAIL_KIND",
        "FFMPEG_TIMEOUT",
        "FFPROBE_TIMEOUT",
        "FILE_SIDECAR_SUFFIXES",
        "GID",
        "GLOSS",
        "GLOSS_DIR",
        "INITIAL_PROMPT",
        "MAX_CASCADE_EVENTS",
        "MODEL",
        "MODEL_DIR",
        "NO_SPEECH_KIND",
        "QC_SUFFIX",
        "SCENE_THRESHOLD",
        "SKIP_FILE_RE",
        "STALE_SUFFIX",
        "STORE_SIDECAR_KINDS",
        "SUFFIX",
        "UID",
        "_SPECIAL_TOKEN",
    }
)


def __getattr__(name):
    """Settings live in generate_config; this keeps `generate.<setting>` readable.

    A module-level `__getattr__` (PEP 562) rather than 37 re-exports on purpose: a re-export
    is a COPY captured at import, so `monkeypatch.setattr(generate_config, "ASR_URL", ...)`
    would change the transport while `generate.ASR_URL` kept the old value -- two answers to
    one setting, which is the defect this split exists to remove.
    """
    if name in _CONFIG_NAMES:
        return getattr(gc, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class EndpointConfigError(Exception):
    """The endpoint backend is configured so that it must not be called (a key bound for a
    clear-text URL). Neither a GPU failure nor an endpoint failure: it must not poison an
    episode or count toward retiring one as no-speech."""


class LocalBackendError(Exception):
    """ASR_BACKEND cannot run in this process (unknown value, or the local backend was
    selected where faster-whisper is not installed). A configuration error, deliberately
    not a RuntimeError: main() treats RuntimeError as a CUDA-context failure (exit 3, keep
    the poison marker), and a missing optional dependency must never poison an episode or
    masquerade as a broken GPU."""


class BudgetHoldError(budget.BudgetHoldError):
    """A paid ASR dispatch was refused by the local budget ledger (hard caps).

    Same type as the shared budget.BudgetHoldError; this alias keeps the stage-local name
    the generate loop and its tests use. Not a RuntimeError and not an EndpointAsrError: a
    hold is neither a GPU failure nor an episode fault, and must never poison an episode
    or count toward retiring it as no-speech."""


class EndpointNoSpeech(Exception):
    """A well-formed transcription with nothing in it: the piece of audio held no speech.

    Raised only for a response that IS a transcription document (it carries "text" or
    "segments") and is empty -- never for an error body, which stays an EndpointAsrError.
    A chunked file skips such a piece; a whole file still fails (see endpoint_transcribe)."""


class EndpointAsrError(Exception):
    """An endpoint transcription failed in a way that must not poison the episode.

    Deliberately NOT a RuntimeError: the caller treats RuntimeError as a CUDA-context
    failure -- it keeps the fail poison row (skip-prior-crash on every later
    sweep) and exits the process. An endpoint answering 200 with an error body, a
    truncated upload or a stretch with no speech is a per-episode retry, not a broken
    GPU context. Raising this takes the non-poison path: marker cleared, crash record
    written, episode retried on the next sweep.
    """


WMODEL = None  # the WhisperModel, lazily loaded in main() once there's work to do


# --- Per-show glossary (optional) ---------------------------------------------------
# Name correction is OPT-IN per show (GLOSSARY_FILE), so One Piece's spellings can never
# leak onto another show. The tiered correction itself lives in glossary.py (C1). With no
# file, GLOSS is empty (correct() is a no-op) and the prompt is a neutral one from SHOW_NAME.
def load_glossary():
    # Both names live in generate_config so every module reads ONE glossary: the loaded dict
    # and the prompt derived from it are per-run state, but a second copy is how a run
    # transcribes with one glossary and stamps its sidecars with another.
    show = os.environ.get("SHOW_NAME", "")
    gloss_file = os.environ.get("GLOSSARY_FILE", "")
    gc.GLOSS = glossary.load(gloss_file)
    show = show or gc.GLOSS.get("show", "")
    if not show and gloss_file:
        # Glossaries are named <Show>.json, so the file name is the show's own name. A run
        # that reaches here without SHOW_NAME (a hand-invoked generate.py, a request that
        # lost the variable) used to transcribe with no glossary at all and report
        # names=0 — the one failure mode that quietly ships wrong names, which is the
        # defect the glossary exists to prevent.
        show = os.path.splitext(os.path.basename(gloss_file))[0]
    # ONE derivation, in glossary.prompt_for: the text tier compares a stored prompt
    # against it to decide whether a glossary edit needs the GPU. A second copy here
    # would drift, and the drift would read as "the prompt changed" on every episode.
    gc.INITIAL_PROMPT = glossary.prompt_for(gc.GLOSS, show)
    print(
        f"glossary: show={show!r} names={len(gc.GLOSS['names'])} "
        f"fixes={len(gc.GLOSS['token_fixes']) + len(gc.GLOSS['phrase_fixes'])} "
        f"prompt={'custom' if gc.GLOSS['initial_prompt'] else 'neutral'}",
        flush=True,
    )


# V2 C1: per-show run summary. process() updates this in place on its "ok" (success)
# path only; main() reads it right after each call to accumulate per-show totals for
# glossaries/<show>.lastrun.json. A module-level accumulator (rather than widening
# process()'s return type) keeps every existing "process() returns a status string"
# call site/test unchanged -- see WMODEL above for the same lazy-module-global pattern.
_LAST_STATS: dict = {}


# Sibling accumulator for the three words_* qc.Recorder counters (words_missing,
# words_version_mismatch, words_reused). Populated on EVERY episode process()/
# process_text() touches, not only the "ok" ones _LAST_STATS covers, because a
# words.json write failure or a config mismatch matters to the operator even when
# the episode itself completes.
def _no_glossary_warning(show, episode) -> int:
    """One line per episode generated with no glossary; 1 when it fired, else 0.

    A show can reach generate with no glossary at all: DAN DA DAN did on 2026-11-19
    (`glossary_version: none` in lastrun.json) and the run looked entirely normal. Nothing
    downstream says so either -- the decoder prompt carries no cast list, glossary.correct()
    is a no-op and repair has no name anchors -- so the failure mode is "shipped with wrong
    names and no one knew". The line names the show and the episode; main() counts it into
    lastrun.json as `no_glossary` and prints the total at the end of the run.

    TODO(notify): route this through dubtitlerr.core.notify once the loops emit a stage/event
    for it (the notify core itself is merged; generate.py has no event path of its own yet).
    Log-only for now, deliberately: a run must never fail or slow down over a notification.
    """
    if _glossary_version() != "none":
        return 0
    log(f"WARNING: generated without glossary (no name protection): {show} / {episode}")
    return 1


# One audio-track decision, shared with the review server's audio preview: see
# dubtitlerr/core/media_select.py. Both call sites used to carry their own rules, and the
# preview -- English tags only -- disagreed with the pipeline on `und` tracks titled
# "English Dub", 422ing an episode the pipeline had just produced.
def _audio_streams(video):
    """The episode's audio tracks, or None when ffprobe cannot read them.

    Deliberately uncached: ffprobe is ~50 ms and a per-process cache keyed by path returns a
    stale answer for a file that was re-encoded mid-run (which the pipeline does).
    """
    try:
        return media_select.probe_audio_streams(video, timeout=gc.FFPROBE_TIMEOUT)
    except media_select.MediaProbeError as e:
        log("ffprobe failed", video, e)
        return None


def original_state(video):
    """(state, reason) — the English-original gate for one video, FAIL CLOSED (#307).

    ``state`` is one of ``media_select.ORIGINAL_*`` (see ``media_select.classify_original``,
    the one rule shared with mux's publish gate). ``ORIGINAL_ENGLISH`` is processed like a
    dub since #415 (the owner publishes English originals too; #307 had refused them).
    ``ORIGINAL_PROBE_FAILED`` (ffprobe error/unknown) is a SKIP this
    pass, retried later -- the old fail-open answer (a probe failure read as "not English
    original", so process the show) let one ffprobe error carry an English original through
    to transcribe, repair and publish.
    """
    return media_select.classify_original(video, timeout=gc.FFPROBE_TIMEOUT)


def eng_audio_index(video):
    streams = _audio_streams(video)
    if streams is None:
        return None
    pick = media_select.select_english_audio(streams)
    if pick.reason == media_select.REASON_TITLE:
        skipped = f"; not preferred: {', '.join(pick.skipped)}" if pick.skipped else ""
        log(
            f"no English audio tag; using the title-identified English track "
            f"(index {pick.index}, title {pick.title!r}; {pick.detail}{skipped})"
        )
    elif pick.reason == media_select.REASON_UND_AS_DUB:
        log(f"no English audio tag; using the only untagged audio track (index {pick.index}) — UND_AUDIO_AS_DUB is on")
    return pick.index


def media_duration(path):
    """Duration of ``path`` in seconds via ffprobe, or None when it cannot be measured.
    None means "unbounded" to reflow.time_cards(): a probe failure must never fail an
    episode, and unbounded is exactly the pre-existing behavior. Called on the EXTRACTED
    WAV, not the container -- whisper's timestamps come out on the wav's timeline, and that
    is the timeline time_cards()'s end-of-audio guard has to compare against.

    When the audio stream is delayed, _apply_audio_start_offset moves the words AND this
    duration onto the video timeline together, so the two stay comparable."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
            capture_output=True,
            text=True,
            timeout=gc.FFPROBE_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        dur = float(json.loads(r.stdout)["format"]["duration"])
    except Exception as e:  # noqa: BLE001
        log("ffprobe duration failed", path, e)
        return None
    return dur if dur > 0 else None


def audio_start_time(video, idx):
    """Start time of the selected audio stream in the container timeline, or None.

    ``idx`` is the global stream index returned by ``eng_audio_index``. Filtering the
    probe result by that index is important when a file contains multiple audio tracks:
    the stream that is probed must be the stream that ``extract_wav`` maps.
    """
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=index,start_time",
                "-of",
                "json",
                video,
            ],
            capture_output=True,
            text=True,
            timeout=gc.FFPROBE_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        streams = json.loads(r.stdout).get("streams", [])
        stream = next((s for s in streams if s.get("index") == idx), None)
        if stream is None:
            return None
        return float(stream["start_time"])
    except Exception as e:  # noqa: BLE001
        log("ffprobe audio start failed", video, e)
        return None


def _applied_audio_offset(offset):
    """The timeline shift _apply_audio_start_offset gives whisper's wav-relative
    timestamps: positive offsets only, and only above AUDIO_START_THRESHOLD (a
    negative container start is refused there, as is codec pre-skip noise).

    The measured silence regions land on the wav timeline too (silencedetect reports
    stream-relative, zero-based times), so they must move by EXACTLY this to sit on
    the words' timeline. The two policies are pinned together by
    test_applied_audio_offset_matches_the_words_shift."""
    if offset is None or offset < 0 or abs(offset) <= gc.AUDIO_START_THRESHOLD:
        return 0.0
    return float(offset)


def _apply_audio_start_offset(words, segments, audio_duration, offset):
    """Move Whisper's audio-relative timestamps onto the video timeline.

    Only a POSITIVE offset is applied. A negative container start means the audio begins
    before video zero, so correcting would shift cues below zero -- and ts_srt has no guard
    for that: ts_srt(-0.5) renders "-1:59:59,500", which corrupts the file silently rather
    than failing. Correcting buys nothing there either, since a cue before the video starts
    cannot be rendered however it is written. The measured population already contains
    negative starts (SAO S01E02-E24 at -7ms); those sit below the threshold and never reach
    this branch, but nothing guarantees the next release will."""
    if offset is None or abs(offset) <= gc.AUDIO_START_THRESHOLD:
        return audio_duration
    if offset < 0:
        log(f"audio start offset: branch=refused-negative offset={offset:+.3f}s (would shift cues before video zero)")
        return audio_duration
    for item in words:
        item["start"] += offset
        item["end"] += offset
    for segment in segments:
        segment["start"] += offset
        segment["end"] += offset
    if audio_duration is not None:
        audio_duration += offset
    log(f"audio start offset: branch=corrected offset={offset:+.3f}s")
    return audio_duration


def stream_channels(video, idx):
    """Channel count of audio stream ``idx``, or 0 when ffprobe cannot tell (then the plain downmix is used)."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", str(idx), "-show_entries", "stream=channels", "-of", "json", video],
            capture_output=True,
            text=True,
            timeout=gc.FFPROBE_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        return int((json.loads(r.stdout).get("streams") or [{}])[0].get("channels") or 0)
    except Exception:  # noqa: BLE001 -- a probe failure only means "no centre-channel extraction"
        return 0


CENTER_PAN = "pan=mono|c0=FC"


def extract_wav(video, idx, wav):
    """Decode stream ``idx`` to 16 kHz mono wav. Surround tracks give the front-centre
    (dialogue) channel; a layout with no centre channel falls back to the plain downmix."""
    if stream_channels(video, idx) >= 3:
        if _extract_wav(video, idx, wav, CENTER_PAN):
            return True
        log("no front-centre channel in this layout; using the plain mono downmix")
    return _extract_wav(video, idx, wav, "")


def _extract_wav(video, idx, wav, pan):
    cmd = [
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        video,
        "-map",
        f"0:{idx}",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
    ]
    if pan:
        cmd += ["-af", pan]
    cmd.append(wav)
    r = subprocess.run(cmd, capture_output=True, timeout=gc.FFMPEG_TIMEOUT, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        # A failing ffmpeg can leave a wav well past the size check below, cut off partway:
        # transcribing it would ship a subtitle for only part of the audio.
        try:
            os.remove(wav)
        except OSError:
            # Best effort: the wav may be gone already, and a failed cleanup must not mask the ffmpeg failure reported next.
            pass
        return False
    return os.path.exists(wav) and os.path.getsize(wav) > 1000


def _card_word_probs(card, words, rec=None):
    """Per-word linear probabilities for one card (V2 A6), joined by time overlap
    against the full per-episode word list built in process()'s transcribe loop.
    reflow.Card doesn't retain which whisper words it was built from, so this
    re-derives the association here rather than threading it through reflow.py.

    Joined on the SOURCE window (C6), never the display one. A forward steal moves
    display timing -- starts later, ends past the old cap -- so a displaced card's
    display window can be entirely disjoint from its own audio while covering its
    neighbour's. Joining on display timing therefore hands repair.has_low_prob_word()
    the wrong card's confidences: a false negative on the card holding the mis-heard
    word and a false positive on the runt that stole the time. Same repoint, and the
    same pre-C6 fallback, as repair.overlap_ref(). The audio a card describes never moves.

    Must be called with the card's PRE-collapse boundaries (i.e. inside the per-card
    loop below, before hallucination.collapse_runs()): a later run-collapse keeps
    run[0]'s text verbatim, so computing word_probs against that same card's own
    source window -- rather than re-querying after the merge widens the window to
    cover the whole repeated run -- keeps the list aligned with the text it
    actually describes."""
    # S-6: a 1-2 word card whose source span exceeds MAX_DUR carries a whisper
    # timestamp already proven wrong, and a window that wide inherits the NEIGHBOURS'
    # probabilities -- measured at 20 of 401 gated cards, one of which would have been
    # flagged for repair purely on borrowed evidence. Return nothing rather than
    # substituting the display window: on 99% of gated cards display == source exactly,
    # so a fallback reproduces the window just declared implausible.
    if hallucination.bad_source_window(card, rec=rec):
        return []
    a = card.get("source_start", card["start"])
    b = card.get("source_end", card["end"])
    return [round(w["prob"], 3) for w in words if w["end"] > a and w["start"] < b]


def _card_faults(text, dur):
    """Every profile breach of one finished card, or [] when it is clean. B2 + C4a:
    THE single predicate behind both the sidecar's `violations` counter and the console
    line's `violations=` -- those were two independent implementations, and the console
    one (hardcoded 7.001/2/42, no floor, no EPS on cps) is the check that was supposed
    to catch 730 short cards and structurally could not.

    Layout comes from reflow.layout_faults, the single definition of the display
    profile. The duration floor and ceiling are TIMING, not layout, so they are added
    here rather than pushed into a profile that repair.py also consumes: repair may not
    change a card's duration, so a duration fault is not something it can be judged on."""
    faults = reflow.layout_faults(text, dur)
    if reflow.is_short(dur):
        faults.append("under_min_dur")
    if dur > reflow.MAX_DUR + reflow.EPS:
        faults.append("over_max_dur")
    return faults


def _record_before(rec, cards, merges):
    """The "before" half of the sidecar's before/after pairs, measured on reflow's
    output plus its merge log -- i.e. on the state the timing passes were handed.

    ``cards_before`` is the GROUP count the timing layer saw: every merge record absorbs
    exactly one group, so len(cards) + len(merges) reconstructs it. ``cards_after``
    counts what shipped, so the pair spans every pass that can change the card count --
    and a retired episode's sidecar is no longer indistinguishable from a flawless one.

    ``ordinary_under_min_dur_before`` counts the runts the timing layer had to fix, in
    three disjoint parts: every ABSORBED group (short by definition -- _merge_fits gates
    on is_short and an orphan never merges backward); every merge TARGET that was itself
    short before it grew (`target_was_short`, captured at merge time because a merged
    span covers both groups and nothing downstream can recover it); and every surviving
    card whose SOURCE span -- the spoken duration, which no display pass moves -- is
    still short. Omitting the middle term undercounted by ~10% and always downward,
    which flatters exactly the before/after comparison this metric exists to support."""
    rec.count("cards_before", len(cards) + len(merges))
    # merge_runts() counts the original short non-orphan groups at entry and stamps the
    # total on every record; with no merges nothing moved, so the survivors' SOURCE spans
    # (which no display pass touches) are the same population.
    rec.count(
        "ordinary_under_min_dur_before",
        merges[0]["short_groups_before"]
        if merges
        else sum(1 for c in cards if not c.get("orphan") and reflow.is_short(c["source_end"] - c["source_start"])),
    )


def _record_qc(rec, cards):
    """Fold the finished cards into the QC recorder. Validates every FLOOR as well as
    every ceiling -- the omission that hid 730 short cards.

    Takes the CARDS, not (start, end, text) rows: the rows discard the orphan flag, and
    a quarantined orphan that stays short must land in its own counter rather than
    breaking the ordinary_under_min_dur_after == 0 acceptance assertion it is exempt
    from. Muxing a short orphan is an explicit decision; muxing a short ordinary card
    is the defect."""
    rec.record_duration_flags(cards)
    for c in cards:
        a, b, t = c["start"], c["end"], c["text"]
        dur = b - a
        rec.observe("cps", reflow.card_cps(t, dur))
        # required_extension = how much longer this card would have to be displayed to
        # read at MAX_CPS. Signed and observed for EVERY card, so the quantiles describe
        # the whole population (negative == reading slack): this is the quantity the
        # deferred cps-stealing decision consumes, and a bare over_cps count cannot
        # supply it. Zero would be indistinguishable from "no card needed extension".
        rec.observe("required_extension", len(t.replace("\n", " ")) / reflow.MAX_CPS - dur)
        faults = _card_faults(t, dur)
        if "under_min_dur" in faults:
            rec.count("orphan_under_min_dur_after" if c.get("orphan") else "ordinary_under_min_dur_after")
        if "over_cps" in faults:
            rec.count("over_cps")
        if "over_line_len" in faults:
            rec.count("over_line_len")
        # over_chars: two LEGAL 42-char lines can still exceed MAX_CHARS, so this fault
        # passes every per-line check and had no counter behind its event at all.
        if "over_chars" in faults:
            rec.count("over_chars")

        if faults:
            rec.count("violations")


def _layout_faults(text, dur):
    """Which profile constraints ``text`` violates at ``dur`` seconds; an empty list means valid.
    Line lengths are integer character counts, so only the cps comparison needs EPS."""
    return reflow.layout_faults(text, dur)


def _revalidate_after_correction(rec, cards):
    """C7: re-wrap each card's corrected text through reflow.wrap_balance -- the SAME
    function reflow() already used, so generation has exactly one wrapping algorithm --
    then validate the whole profile (line count, line length, and cps at the card's
    actual duration) on the RESULT. Mutates cards in place.

    Order matters: this runs after collapse_runs (which moves a collapsed card's end,
    hence its cps) and before srt/conf are written, so the text validated is the text
    written. Correcting per line preserved the pre-correction break; nothing re-checked
    the profile afterwards.

    The trigger is MEASURED invalidity, never a growth proxy. Wrapping feasibility
    depends on where word boundaries fall, not on total length: a length-neutral
    substitution can redistribute characters until no split satisfies both lines (an
    84-char card whose boundaries land at 20/40/60 has none), and +2 characters on a
    0.83s card adds ~2.4 cps, enough to cross 17 cps by itself.

    An invalid card KEEPS its correction -- the right name beats the layout profile --
    and records a layout_exception event. No splitter is built: splitting needs
    re-timing, which would put layout downstream of timing and give two layout
    algorithms that can disagree.

    Roughly 1% of cards are unwrappable with no correction involved (82-84 chars with no
    word boundary near the midpoint, so wrap_balance falls through to its over-long
    fallback). Those are reported as events with caused_by_correction=False, and are
    already counted by _record_qc's over_line_len/over_cps; the layout_exceptions COUNTER
    is C7's revisit trigger (post_glossary_layout_invalid) and counts only what the
    correction broke."""
    for c in cards:
        dur = c["end"] - c["start"]
        c["text"] = text = reflow.wrap_balance(c["text"].replace("\n", " "))
        reasons = _layout_faults(text, dur)
        if not reasons:
            continue
        before = c.get("pre_correction_text", text)
        pre = _layout_faults(reflow.wrap_balance(before.replace("\n", " ")), dur)
        caused = bool(set(reasons) - set(pre))
        if caused:
            rec.count("layout_exceptions")
        lines = text.split("\n")
        flat = text.replace("\n", " ")
        # priority: a correction-introduced fault exists in no counter and cannot be
        # reconstructed, so it must survive the event cap. Pre-existing faults are
        # already counted losslessly by _record_qc and described by the cps quantiles.
        rec.event(
            priority=caused,
            reason="layout_exception",
            start=round(c["start"], 3),
            end=round(c["end"], 3),
            text=flat,
            layout_exception_reason=reasons,
            pre_existing_reason=pre,
            caused_by_correction=caused,
            line_count=len(lines),
            line_lengths=[len(ln) for ln in lines],
            max_line_length=max(len(ln) for ln in lines),
            visible_chars=len(flat),
            cps=round(reflow.card_cps(text, dur), 2),
        )


# The implementation lives in common.atomic_write (stamp and repair writes use it too); this
# name stays so existing callers and tests keep working.
_atomic_write = atomic_write


def _record_cascades(rec, cards, cascades):
    """Fold time_cards()'s per-cascade records into the recorder. The records are
    positional over the PRE-filter card list -- reflow() emits exactly one card per group
    -- so a displaced/shortened index there addresses cards[i] here. Counters count CARDS
    (B1), so overlapping cascades (one can reach into the next one's span) are unioned
    rather than summed; cascade_depth is per CASCADE, one observation each.

    B1 promises three answers: "counters answer how many; quantiles answer how bad;
    events answer which ones". The third one needs an event per affected card, because
    neither a count of 431 nor a p99 displacement can name a card anyone can go and look
    at. ONE event per card carrying an effect LIST, never one per effect: the counters
    keep displaced and shortened_by_neighbour deliberately separate, and the same cascade
    routinely does both to the same card."""
    displaced, shortened = set(), set()
    hops, dur_before = {}, {}
    for r in cascades:
        if r["unfixable"]:  # the tail clamp: nothing left to steal from
            rec.count("unfixable_runts")
            continue
        rec.count("stolen")  # the runt at r["index"] took the time
        rec.observe("cascade_depth", r["hops"])
        displaced.update(r["displaced"])
        shortened.update(r["shortened"])
        for i in r["displaced"]:  # first cascade to touch a card saw its true
            dur_before.setdefault(i, r["dur_before"].get(i))  # "before"; cascades run in order
            hops[i] = max(hops.get(i, 0), r["hops"])
    rec.count("displaced", len(displaced))
    rec.count("shortened_by_neighbour", len(shortened))
    moved = {i for i in displaced | shortened if i < len(cards)}
    disp = {i: cards[i]["start"] - cards[i]["source_start"] for i in moved}
    for i in sorted(displaced & moved):
        rec.observe("displacement", disp[i])
    # WORST N ONLY. qc.MAX_EVENTS is 500 and Recorder.event() keeps the FIRST ones, so an
    # event per moved card (431 on a measured episode) would evict the rare classes that
    # exist in no counter at all. The quantiles above already carry the whole
    # distribution; the events only have to name the offenders. Not priority=True either:
    # that tier is reserved for correction-introduced layout exceptions.
    for i in sorted(moved, key=lambda i: (-disp[i], i))[: gc.MAX_CASCADE_EVENTS]:
        c, d0 = cards[i], dur_before.get(i)
        rec.event(
            reason="cascade_shift",
            card_index=i,
            effects=(["displaced"] if i in displaced else []) + (["shortened"] if i in shortened else []),
            start=round(c["start"], 3),
            end=round(c["end"], 3),
            # the audio window is the durable identity: card_index is positional
            # over the pre-filter list, and hallucination dropping renumbers it.
            source_start=round(c["source_start"], 3),
            source_end=round(c["source_end"], 3),
            displacement=round(disp[i], 3),
            hops=hops.get(i, 0),
            dur_before=None if d0 is None else round(d0, 3),
            dur_after=round(c["end"] - c["start"], 3),
        )


def _cascade_infeasible(stem, exc):
    """A2b (strict): the card list cannot satisfy the A5 temporal invariants, so the
    episode is structurally unfixable. No srt/conf/ass is written and nothing is muxed.
    The poison marker goes back down -- process() already cleared the in-flight one after
    transcription -- so the skip-prior-crash path retires this episode instead of letting
    every sweep re-fail it; main() must never see the exception, because its
    non-RuntimeError branch REMOVES the marker and schedules exactly that retry loop.
    The QC sidecar is still written: a failed episode is when the evidence matters most."""
    try:
        artifact_store.put(stem, gc.FAIL_KIND, "")
    except Exception as exc:  # noqa: BLE001 - best effort: an unwritable marker only means the episode re-runs
        # If the marker cannot be written the episode simply re-runs; the caller's exception must still propagate.
        log(f"  WARNING: could not write the failure marker ({type(exc).__name__}); the episode will re-run")
    rec = qc.Recorder()
    rec.count("cascade_infeasible")
    # What survived: on a version bump this episode's previous srt/conf are parked
    # rather than deleted, so "poisoned" is recoverable rather than terminal. Recorded
    # here because the sidecar is the only durable account a retired episode gets.
    parked = parked_sidecars(stem)
    rec.event(
        reason="cascade_infeasible",
        card_index=exc.index,
        requested_shift=exc.requested,
        applied_shift=exc.applied,
        residual_shift=exc.residual,
        audio_duration=exc.audio_duration,
        retained_prior_output=parked,
    )
    _write_qc(rec, stem)
    log(
        f"  cascade infeasible at card {exc.index}: {exc.residual:.3f}s of a {exc.requested:.3f}s "
        f"steal will not fit before {exc.audio_duration}s -- no subtitle written, episode poisoned"
    )
    if parked:
        log(f"  previous output kept as {', '.join(parked)} -- drop the .stale suffix to recover it")
    return "cascade-infeasible"


# Rows the removed caption lane (#360) wrote. Dub captions are scoring-only now (#479): every
# text build deletes them, so an episode once built from captions keeps nothing of them.
RETIRED_TEXT_KINDS = ("caption-words", "text-source", "asr-conf")


def text_stages(stem, words, segments, audio_duration, rec):
    """Everything downstream of the word list (see :func:`_text_stages`)."""
    return _text_stages(stem, words, segments, audio_duration, rec)


def _name_words(gloss):
    """The lower-case words of the show's names and terms, without ordinary words ("Light" stays speech)."""
    toks = {t for n in [*gloss["names"], *gloss.get("phrases", [])] for t in re.findall(r"[^\W_]+", str(n).lower())}
    return {t for t in toks if len(t) > 2 and not glossary.is_ordinary_word(t)}


def _text_stages(stem, words, segments, audio_duration, rec):
    """Everything downstream of the word list: reflow, glossary correction, the
    hallucination gate, layout re-validation, and the srt/conf write.

    Extracted so a CACHED re-run and a fresh transcription execute the SAME code. Two
    copies would drift, and the drift would be a replay that quietly produces different
    cards than the run it claims to reproduce -- undetectable without comparing two full
    runs of the same episode. Everything above this line is the transcribe tier; this is
    the text tier, and it costs CPU minutes."""
    # A1: reflow whisper's words into clean, well-timed cards. C1: name-correct each card.
    # B1: drop near-certain hallucinations, flag the suspect, collapse runaway repeat runs.
    merge_log, cascade_log = [], []
    try:
        # LAYER 1 (word_span): clamp/drop the ghost word spans BEFORE anything derives
        # timing or segmentation from the words -- a card's start is its first word's
        # onset, so an unchecked >2.5s span shows the card seconds before the audio says
        # it. Runs here, on the STORED list, so a text-tier replay re-derives sidecars
        # from cached transcripts with no ASR. Later layers consume THIS cleaned list.
        words = word_span.sanitise(words, rec=rec)
        words, unsure = hallucination.drop_unsure_names(words, _name_words(gc.GLOSS))
        if unsure:
            log(f"  {unsure} piece(s) of only very unsure names left out")
        # a phrase the transcriber got stuck on (#628): keep it once, before it becomes cards
        words, stuck = hallucination.collapse_phrase_loops(words, rec=rec)
        for r in stuck:
            log(f"  phrase loop cut at {float(r['start'] or 0.0):.3f}s: {r['repeats']}x {r['phrase']!r} -> kept once")
        cut_list = scene_cuts(_video_for(stem))
        # Silence-anchored decomposition (spec A-D): measured dub-audio silence is the
        # authority on where pauses are. One hook, two inputs: the regions go to
        # reflow's gap policy (C) and through the pre-reflow normalization ((B)
        # over-long-segment decomposition + (D) onset snap). Both run on the words as
        # stored -- after the word-span sanitize step when that lands first in this
        # call path -- and never touch the words.json artifact itself, so a text-tier
        # replay re-derives exactly these cards without the GPU.
        regions = silence_regions(stem)
        words, segments = silence.normalize(words, segments, regions)
        cards = reflow.reflow(
            words,
            segments,
            merge_log=merge_log,
            audio_duration=audio_duration,
            cascade_log=cascade_log,
            cuts=cut_list,
            silences=regions,
        )
    except reflow.CascadeInfeasible as e:
        return _cascade_infeasible(stem, e)
    kept, fixes, dropped = [], 0, 0
    known = [*gc.GLOSS["names"], *gc.GLOSS.get("phrases", [])]
    # a word looped across many short cards is invisible to the per-card rules; glossary names and phrases are exempt
    clear = [hallucination.heard_clearly(c, _card_word_probs(c, words)) for c in cards]
    loops, trims = hallucination.repeat_loops(cards, known=known, clear=clear)
    # a real sentence that ends in the loop word keeps its real words
    if trims:
        cards = [{**c, "text": trims[idx]} if idx in trims else c for idx, c in enumerate(cards)]
    # arm #4: ONE token looping inside itself (the 446-char CSM cackle) -- reduce it to a
    # readable ~6 repeats before anything else reads the text: the gate refuses the raw
    # token on line length, and wrapping has no boundary to break it on. Text only; the
    # card keeps its timing.
    cards, token_runs = hallucination.reduce_token_runs(cards, known=known)
    for r in token_runs:
        log(
            f"  token-run reduced at {float(r['start'] or 0.0):.3f}s: "
            f"{r['repeats']}x{r['period']}-char run -> {r['after']!r} ({len(r['before'])} chars)"
        )
    rec.count("token_runs_reduced", len(token_runs))
    # Arm #5: unique non-dialogue boilerplate/credit text, which no repetition arm can see.
    # Position, not text, is the safety property: only a LEADING or TRAILING run is
    # removed; a mid-file match is counted and audited and stays. Runs are computed on the
    # pre-drop list, so their indices line up with `loops` above.
    boiler_drops, boiler_audits = boilerplate.drop_indices(cards, rec=rec)
    for a in boiler_audits:
        if a["dropped"]:
            log(f"  boilerplate {a['run']} cue dropped at {float(a['start'] or 0.0):.3f}s: {a['text']!r}")
        else:
            log(f"  boilerplate mid-file cue KEPT at {float(a['start'] or 0.0):.3f}s: {a['text']!r}")
    for idx, c in enumerate(cards):
        # repeat-loop / boilerplate / blocklist / repetition -> drop
        if idx in boiler_drops or idx in loops or hallucination.drop_reason(c, rec=rec, clear=clear[idx]):
            dropped += 1
            continue
        kc = dict(c)
        kc["pre_correction_text"] = c["text"]  # C7 tells a broken layout from an inherited one
        lines, n = [], 0
        for ln in c["text"].split("\n"):  # correct per line so the wrap is preserved
            fixed, k = glossary.correct(ln, gc.GLOSS)
            lines.append(fixed)
            n += k
        fixes += n
        kc["text"] = "\n".join(lines)
        kc["flag"] = hallucination.flag_reason(c, rec=rec)  # weaker single signal -> kept but marked
        kc["word_probs"] = _card_word_probs(c, words, rec=rec)  # V2 A6: per-word confidence for repair
        kept.append(kc)
    collapsed = hallucination.collapse_runs(kept)
    # C7: layout was decided before the glossary rewrote the text -- re-wrap and
    # re-validate the corrected cards before anything is written. (`rec` was opened before
    # the restoration pass so its counters land in this same sidecar.)
    _revalidate_after_correction(rec, collapsed)
    rows = [(c["start"], c["end"], c["text"]) for c in collapsed]
    conf = []
    for c in collapsed:
        row = {
            "start": round(c["start"], 3),
            "end": round(c["end"], 3),
            # C6: the audio evidence window, kept separate from the display timing a
            # forward steal may have moved. repair.py selects its fansub reference on
            # THIS pair; sidecars written before C6 simply lack it and fall back.
            "source_start": round(c["source_start"], 3),
            "source_end": round(c["source_end"], 3),
            "avg_logprob": round(c["avg_logprob"], 3),
            "no_speech_prob": round(c["no_speech_prob"], 3),
            "text": c["text"].replace("\n", " "),
        }
        if c.get("flag"):
            row["flag"] = c["flag"]
        if c.get("word_probs"):
            row["word_probs"] = c["word_probs"]  # optional/backward-compat (V2 A6/A7)
        conf.append(row)
    srt = out_for(stem + gc.SUFFIX)

    def _render_srt(f):
        for i, (a, b, t) in enumerate(rows, 1):
            f.write(f"{i}\n{ts_srt(a)} --> {ts_srt(b)}\n{t}\n\n")

    _atomic_write(srt, _render_srt)  # both atomic: the in-flight marker is
    # P39: the conf card list is a store row, not a file. Store writes are transactional, so
    # the crash-atomicity the old temp-file write provided comes from sqlite itself.
    # write_conf, not a bare put_json: it is also the only writer of the ``text-build``
    # marker, the TEXT_VERSION these cards were built under. Writing the row directly here
    # left write_stamp() and presentation.is_stale() with no marker to read, so a delivery
    # republishing older cards stamped them as current -- issue #160's failure mode.
    common.write_conf(stem, conf)
    for kind in RETIRED_TEXT_KINDS:
        artifact_store.delete(stem, kind)
    try:
        os.chown(srt, gc.UID, gc.GID)
    except OSError as e:
        log(f"chown failed for {srt}: {e}")
    # QC sidecar: observability only -- a write failure is logged, never fatal, since the
    # episode already generated correctly (see qc.write's docstring).
    _record_qc(rec, collapsed)
    rec.count("cards_after", len(rows))
    _record_before(rec, cards, merge_log)
    # Deferred from Task 5: orphan candidates are quarantined, not fixed -- count them
    # separately from merges, and never bump orphan_candidates_fixed (nothing here fixes
    # one). merged_backward comes from merge_runts()'s own records, not re-derived.
    rec.count("orphan_candidates", sum(1 for c in cards if c.get("orphan")))
    rec.count("merged_backward", len(merge_log))
    _record_cascades(rec, cards, cascade_log)
    low = sum(1 for c in conf if c["avg_logprob"] < -0.8 or c["no_speech_prob"] > 0.6)
    flagged = sum(1 for c in conf if c.get("flag"))
    rec.count("low_conf", low)
    rec.count("flagged", flagged)  # both were logged and
    _write_qc(rec, stem)  # then thrown away
    # Only now is the replacement COMPLETE -- srt, conf AND sidecar. Dropping the parked
    # copies before the sidecar exists would leave a window where neither generation's
    # qc.json is on disk.
    drop_parked_sidecars(stem)
    max_dur = max((b - a for a, b, _ in rows), default=0.0)
    faults = [_card_faults(t, b - a) for a, b, t in rows]  # B2: the SAME predicate the
    over_cps = sum(1 for f in faults if "over_cps" in f)  # sidecar counts, so the number
    bad = sum(1 for f in faults if f)  # an operator reads cannot differ
    collapsed_n = len(kept) - len(collapsed)
    log(
        f"  cards={len(rows)} name-fixes={fixes} dropped-hallucination={dropped} "
        f"dropped-boilerplate={len(boiler_drops)} "
        f"dropped-ghost-spans={rec.counters['dropped_ghost_span']} "
        f"clamped-ghost-spans={rec.counters['clamped_ghost_span']} "
        f"collapsed={collapsed_n} token-runs={len(token_runs)} flagged={flagged} low-conf={low} "
        f"max_dur={max_dur:.1f}s over_cps={over_cps} violations={bad} "
        f"meanlp={sum(c['avg_logprob'] for c in conf) / max(1, len(conf)):.2f}"
    )
    _LAST_STATS.clear()  # V2 C1: this episode's contribution to the show's lastrun.json
    _LAST_STATS.update(
        {
            "cards_written": len(rows),
            "dropped_hallucination": dropped,
            "dropped_boilerplate": len(boiler_drops),
            "collapsed_runs": collapsed_n,
            "token_runs_reduced": len(token_runs),
            "flagged": flagged,
        }
    )
    return "ok"


def process_text(video):
    """Re-run the TEXT tier from the persisted word list -- no GPU, no punctuation LLM.

    Runs the identical text_stages() a fresh transcription runs, so a replay cannot
    quietly diverge from the run it claims to reproduce. Writes a new srt and conf;
    merge_pass then re-muxes the episode, because its stamp is text-stale."""
    stem = os.path.splitext(video)[0]
    rec = qc.Recorder()
    doc = read_words(stem, rec=rec, expect=decoder_identity())
    if doc is None:
        _note_words_stats(rec)
        return "no-words"
    _note_words_stats(rec)
    return text_stages(
        stem,
        doc["words"],
        doc.get("segments") or [],
        doc.get("audio_duration"),
        rec,
    )


def _asr_key():
    """Key for the endpoint backend: the variable NAMED by ASR_KEY_ENV, and nothing else.

    No fallback names. A fallback made ASR_KEY_ENV="" ("this endpoint is keyless") pick up
    whatever OPENROUTER_API_KEY / OPENAI_API_KEY the environment happened to hold and send it
    to ASR_URL -- possibly a plain-http box on the LAN."""
    return os.environ.get(gc.ASR_KEY_ENV, "").strip() if gc.ASR_KEY_ENV else ""


def endpoint_key_problem():
    """Why the endpoint key may not be sent to ASR_URL, or "" when it may (or no key is set).

    The same rule the glossary and restore stages apply (common.openai_endpoint_problem): https,
    or plain http to loopback only, and no credentials in the URL."""
    if not _asr_key():
        return ""
    problem = common.openai_endpoint_problem(gc.ASR_URL)
    return f"{problem} (ASR_URL={gc.ASR_URL!r}; set ASR_KEY_ENV= for a keyless endpoint)" if problem else ""


LOCAL_BACKEND_HINT = (
    "The published image ships the endpoint backend only: set ASR_BACKEND=endpoint "
    "(with ASR_URL, ASR_MODEL and ASR_KEY_ENV), or run from a source checkout with "
    '`pip install -e ".[local]"`.'
)


def _is_local_backend() -> bool:
    return str(gc.ASR_BACKEND or "").strip().lower() in ("", "local")


def backend_value_problem():
    """Why ASR_BACKEND is not a backend name it knows, or "" when it is one of endpoint/local."""
    if str(gc.ASR_BACKEND or "").strip().lower() in ("", "endpoint", "local"):
        return ""
    return f"ASR_BACKEND={gc.ASR_BACKEND!r} is not a known backend (use 'endpoint' or 'local'). {LOCAL_BACKEND_HINT}"


def backend_config_problem():
    """Why the configured ASR backend cannot run here, or "" when it can.

    Preflighted in main() before any episode is touched, the same way endpoint_key_problem()
    already was. Without it, an endpoint-only image configured with ASR_BACKEND=local hit
    `WhisperModel(...)` while WhisperModel was None -> a bare TypeError traceback every sweep;
    and a direct process() call wrote the in-flight fail marker first, then raised
    RuntimeError, which main() took for a CUDA crash (exit 3, poisoned episode)."""
    problem = backend_value_problem()
    if problem:
        return problem
    if _is_local_backend() and WhisperModel is None:
        return f"ASR_BACKEND=local but faster_whisper is not installed. {LOCAL_BACKEND_HINT}"
    return ""


def _flac_for_upload(wav, path):
    """Lossless, and always under OpenRouter's 25 MB cap: a piece is at most CHUNK_TARGET + CHUNK_SLACK
    seconds, which is 22 MB even as plain 16 kHz mono wav. A 32 kbps mp3 was sent before; WhisperX lost
    whole lines to it (#527)."""
    r = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-i",
            wav,
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "flac",
            path,
        ],
        capture_output=True,
        timeout=gc.FFMPEG_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    if r.returncode != 0:
        return False
    return os.path.exists(path) and os.path.getsize(path) > 1024


def _post_multipart(url, fields, filename, payload, content_type, headers, timeout):
    import urllib.request

    from dubtitlerr.core import safe_http

    boundary = "----dubtitlerr" + os.urandom(8).hex()
    chunks = []
    for name, value in fields:
        chunks.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode())
    chunks.append(
        (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{filename}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
    )
    chunks.append(payload)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    body = b"".join(chunks)
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("Content-Length", str(len(body)))
    for k, v in headers.items():
        req.add_header(k, v)
    with safe_http.open_same_host(req, timeout) as resp:
        return resp.status, safe_http.read_limited(resp).decode("utf-8", "replace")


def _video_for(stem):
    for ext in ("mkv", "mp4", "m4v"):
        if os.path.exists(f"{stem}.{ext}"):
            return f"{stem}.{ext}"
    return None


def scene_cuts(video):
    """Shot-change timestamps for a video, cached in the store.

    Decoding 1080p for scene detection costs ~80 s an episode whatever the scale
    (measured: 80.0 s full, 83.7 s at 320px -- the decode dominates), so the answer is
    cached as the ``cuts`` artifact kind and reused by every later text-tier run.
    """
    if not video:
        return []
    stem = os.path.splitext(video)[0]
    doc = artifact_store.get_json(stem, "cuts")
    if isinstance(doc, dict) and doc.get("version") == gc.CUTS_VERSION and float(doc.get("threshold", -1)) == gc.SCENE_THRESHOLD:
        return [float(x) for x in doc.get("cuts") or []]
    try:
        r = subprocess.run(
            [
                "ffmpeg",
                "-nostdin",
                "-v",
                "info",
                "-i",
                video,
                "-filter:v",
                f"select='gt(scene,{gc.SCENE_THRESHOLD})',showinfo",
                "-f",
                "null",
                "-",
            ],
            # Bounded like any other full decode: ~80 s for an episode, ~10 min for a three-hour film.
            # On a timeout the episode is simply not snapped, and nothing is cached.
            capture_output=True,
            text=True,
            timeout=gc.FFMPEG_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        cuts = sorted({round(float(m), 3) for m in re.findall(r"pts_time:([0-9.]+)", getattr(r, "stderr", "") or "")})
    except (subprocess.SubprocessError, OSError) as exc:
        log(f"warning: scene detection failed for {os.path.basename(video)}: {exc}")
        return []
    try:
        artifact_store.put_json(stem, "cuts", {"version": gc.CUTS_VERSION, "threshold": gc.SCENE_THRESHOLD, "cuts": cuts})
    except Exception:  # noqa: BLE001, S110 - the cache is an optimisation only: the cuts are already in hand, so a failed write does not change this run
        pass
    return cuts


def silence_regions(stem):
    """Measured silence regions for this episode's dub stream, on the words' timeline
    (silence-anchored decomposition). Mirrors scene_cuts(): measured once per source
    file and cached in the store (``silence`` artifact, fingerprint-keyed); any probe,
    decode or missing-file failure degrades to [] -- no measured silence is exactly
    the pre-feature gap behavior, never a failed episode.

    The stream is chosen by the SAME eng_audio_index() pick the transcription wav was
    extracted with (never a hardcoded index), and the regions move onto the words'
    timeline by the same audio start offset _apply_audio_start_offset applied to
    them. Lazily computed only here: the words and the episode file are both in hand
    by text_stages time, on the fresh path and on the text-tier replay alike."""
    video = _video_for(stem)
    if not video:
        return []
    idx = eng_audio_index(video)
    if idx is None:
        return []
    shift = _applied_audio_offset(audio_start_time(video, idx))
    return silence.load_regions(stem, video, idx, timeout=gc.FFMPEG_TIMEOUT, shift=shift)


def _wav_duration(path):
    """Seconds of audio in a file, or 0.0 when ffprobe cannot say."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        return float(r.stdout.strip())
    except (ValueError, subprocess.SubprocessError, OSError):
        return 0.0


def _detect_silences(path):
    """(start, end) of every silent stretch in a file, from ffmpeg's own detector."""
    try:
        r = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "info", "-i", path, "-af", "silencedetect=noise=-35dB:d=0.35", "-f", "null", "-"],
            capture_output=True,
            text=True,
            timeout=gc.FFMPEG_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
        out = r.stderr
    except (subprocess.SubprocessError, OSError):
        return []
    starts = [float(m) for m in re.findall(r"silence_start:\s*(-?[0-9.]+)", out)]
    ends = [float(m) for m in re.findall(r"silence_end:\s*([0-9.]+)", out)]
    return [(s, e) for s, e in zip(starts, ends) if e > s]


def plan_chunks(duration, silences, target=gc.CHUNK_TARGET, slack=gc.CHUNK_SLACK, minimum=gc.CHUNK_MIN):
    """Where to cut a long file into request-sized pieces. Pure, so the policy is testable.

    Cuts land in real silence whenever one sits within ``slack`` of the target: cutting
    mid-word makes the model invent an ending for the left piece and a beginning for the
    right one, and both survive into the subtitle. A film of any length is covered — the
    targets keep stepping by ``target`` until the end, so three hours is the same problem
    as two.
    """
    if duration <= 0:
        return []
    if duration <= target + slack:
        return [(0.0, duration)]
    cuts = []
    t = target
    while t < duration - minimum:
        chosen = None
        for start, end in silences:
            mid = (start + end) / 2.0
            if abs(mid - t) <= slack and (chosen is None or abs(mid - t) < abs(chosen - t)):
                chosen = mid
        cut = t if chosen is None else chosen
        if not cuts or cut - cuts[-1] >= minimum:
            cuts.append(cut)
        t += target
    bounds = [0.0, *cuts, duration]
    return [(a, b) for a, b in zip(bounds, bounds[1:]) if b - a > 0]


def _cut_chunk(wav, start, end, out_path):
    """Write [start, end) of ``wav`` to ``out_path`` without re-encoding."""
    # Re-encode to PCM rather than stream-copy. Measured on a real episode: `-c copy`
    # on a 16 kHz wav exits 0 and writes a 138-byte header with no audio at all, so the
    # chunk is silently empty and the endpoint gets nothing to transcribe.
    r = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{end - start:.3f}",
            "-i",
            wav,
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            out_path,
        ],
        capture_output=True,
        text=True,
        timeout=gc.FFMPEG_TIMEOUT,
        stdin=subprocess.DEVNULL,
    )
    if r.returncode != 0:
        log(f"warning: cutting {start:.0f}-{end:.0f}s failed: {(r.stderr or '').strip()[:200]}")
        return False
    return os.path.exists(out_path) and os.path.getsize(out_path) > 1024


_retry_sleep = time.sleep  # the retry loop's own wait, so a test can observe it alone


def _retry_wait(retry_after, attempt):
    """Seconds before retry ``attempt`` (0-based): a finite Retry-After of 0 or more, capped at
    30 s; anything else backs off 2 s then 4 s. The same rule as repair._retry_wait."""
    try:
        wait = float(retry_after)
        if math.isfinite(wait) and wait >= 0:
            return min(wait, 30.0)
    except (TypeError, ValueError):
        # An absent or non-numeric Retry-After falls through to the 2 s/4 s backoff: the header is untrusted input.
        pass
    return 2.0 * 2**attempt


def _attach_billable(exc, billable):
    """Carry the count of earlier attempts that may have been billed on the raised error."""
    try:
        exc.billable_attempts = int(billable)
    except Exception:  # noqa: BLE001, S110 - a slotted/odd exception must not mask the real failure
        pass


def _post_with_retries(fields, filename, payload, headers):
    """POST one piece of audio, retrying what is transient: HTTP 429, any 5xx, and a connection
    that dropped or timed out. A 4xx other than 429 is the request's own fault and is raised at
    once. When the retries run out the ORIGINAL error is raised -- not EndpointAsrError, so a
    backend outage never counts toward retiring an episode as no-speech."""
    import urllib.error

    billable = 0  # earlier attempts that may have been billed by the provider
    for attempt in range(gc.ENDPOINT_RETRIES + 1):
        try:
            status, raw = _post_multipart(gc.ASR_URL, fields, filename, payload, "audio/flac", headers, gc.ASR_TIMEOUT)
            return status, raw, billable + 1  # the successful request itself counts once
        except urllib.error.HTTPError as e:
            if e.code >= 500:
                billable += 1  # a 5xx after sending may still have been processed/billed
            if not (e.code == 429 or e.code >= 500) or attempt == gc.ENDPOINT_RETRIES or common.stop_requested():
                _attach_billable(e, billable)
                raise
            wait = _retry_wait((e.headers or {}).get("Retry-After"), attempt)
            log(f"  asr retry {attempt + 1}/{gc.ENDPOINT_RETRIES} after HTTP {e.code} (waiting {wait:.0f}s)")
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            billable += 1  # sent (or possibly sent) and unanswered: may be billed
            if attempt == gc.ENDPOINT_RETRIES or common.stop_requested():
                _attach_billable(e, billable)
                raise
            wait = _retry_wait(None, attempt)
            log(f"  asr retry {attempt + 1}/{gc.ENDPOINT_RETRIES} after {type(e).__name__} (waiting {wait:.0f}s)")
        _retry_sleep(wait)
    raise AssertionError("unreachable")  # the loop returns or raises


def _wav_seconds(path):
    """Audio duration of a wav from its header (no subprocess), or None when unreadable.

    A playable header is the common case for our own extracted/chunked wavs; anything
    else is None so the budget layer treats the upper bound as unknown (strict mode holds)
    instead of costing an unreadable file as zero."""
    try:
        with wave.open(path, "rb") as w:
            rate = w.getframerate()
            frames = w.getnframes()
        return (frames / float(rate)) if rate else None
    except Exception:  # noqa: BLE001 - not a PCM wav we can measure
        return None


def _asr_budget_begin(wav, payload, episode_id):
    """Reserve the conservative upper bound for one paid ASR POST when caps are enabled.

    Returns ``(reservation_id, success_micro, ledger_path)`` to settle/uncertain later, or
    None when no caps are configured (default behaviour: no ledger, no change) or the
    bound is unknown under non-strict mode (dispatch allowed, nothing recorded). Raises
    BudgetHoldError when the ledger refuses. The reservation id is content-addressed
    (model + upload bytes): a re-run of the same audio chunk after an unresolved attempt
    hits the existing entry and is refused instead of billed twice.
    """
    caps = budget.caps_from_env()
    if not budget.caps_enabled(caps):
        return None
    price = budget.audio_price_from_env()
    seconds = _wav_seconds(wav)
    upper = success = None
    if seconds is not None:
        attempts = 1 + int(gc.ENDPOINT_RETRIES)  # conservative: every retry could be billed
        est_upper = budget.estimate_audio(seconds, price, request_durations_s=[seconds] * attempts)
        est_one = budget.estimate_audio(seconds, price)
        upper = est_upper["amount_micro"] if est_upper.get("known") else None
        success = est_one["amount_micro"] if est_one.get("known") else None
    # The episode id is part of the idempotency key: two episodes that happen to carry the
    # same audio bytes are separate work, while a repeat of the same audio on the same
    # episode still hits the existing (possibly unresolved) reservation.
    id_seed = (str(episode_id) if episode_id is not None else "").encode("utf-8") + b"\x00" + payload
    rid = f"asr:{gc.ASR_MODEL}:{hashlib.sha256(id_seed).hexdigest()[:20]}"
    currency = (price or {}).get("currency") or caps.get("currency") or budget.DEFAULT_CURRENCY
    path = budget.ledger_path()
    res = budget.reserve(rid, upper, currency=currency, episode_id=episode_id, caps=caps, path=path)
    if not res.get("ok"):
        if upper is None and price is None:
            log("  transcription is held: BUDGET_STRICT needs a price. Set ASR_PRICE_PER_MINUTE (0 for your own server)")
        raise BudgetHoldError(res)
    if not res.get("enforced"):
        if _asr_key():  # no key: a server of one's own, with nothing to limit
            log(budget.not_counted("transcription", "ASR_PRICE_PER_MINUTE"))
        return None
    return (rid, success if success is not None else upper, path)


def _asr_budget_settle(entry, billable_attempts=1):
    """The POST succeeded: settle against every attempt that may have been billed.

    A retry after a timeout/connection drop/5xx can bill the provider twice; settling at one
    transcription would quietly refund headroom for an attempt that may still be charged.
    """
    if not entry:
        return
    rid, used, path = entry
    try:
        budget.settle(rid, used * max(1, int(billable_attempts)), path=path)
    except Exception as e:  # noqa: BLE001 - an accounting failure must not lose the transcript
        log(f"warning: budget settle failed for {rid}: {type(e).__name__}")


def _asr_budget_failed(entry, exc):
    """A POST failed. A definitive 4xx refusal was not billed (release); anything after the
    request may have been sent (timeout, dropped connection, 5xx, crash) stays charged as
    uncertain until reconciled -- never assume it was free."""
    if not entry:
        return
    rid, _used, path = entry
    try:
        import urllib.error

        billable = int(getattr(exc, "billable_attempts", 0) or 0)
        if billable > 0:
            # An earlier attempt may have been billed; a later definitive 4xx (or any
            # final status) must not release that charge. Keep the full reservation uncertain.
            budget.mark_uncertain(rid, reason=type(exc).__name__, path=path)
        elif isinstance(exc, urllib.error.HTTPError) and exc.code != 429 and exc.code < 500:
            budget.release(rid, reason=f"http_{exc.code}", path=path)
        else:
            budget.mark_uncertain(rid, reason=type(exc).__name__, path=path)
    except Exception as e:  # noqa: BLE001 - bookkeeping failure must not mask the ASR error
        log(f"warning: budget update failed for {rid}: {type(e).__name__}")


def _endpoint_request(wav, fields, headers, episode_id=None):
    """One POST: the mapped (segments, words) for a single piece of audio."""
    flac = wav + ".flac"
    if not _flac_for_upload(wav, flac):
        raise EndpointAsrError("could not build the upload flac from the extracted wav")
    try:
        with open(flac, "rb") as fh:
            payload = fh.read()
        budget_entry = _asr_budget_begin(wav, payload, episode_id)
        try:
            _status, raw, billable_attempts = _post_with_retries(fields, os.path.basename(flac), payload, headers)
        except BaseException as exc:
            _asr_budget_failed(budget_entry, exc)
            raise
        _asr_budget_settle(budget_entry, billable_attempts)  # accepted: settle before parsing
        doc = json.loads(raw)
    finally:
        try:
            os.remove(flac)
        except OSError:
            # Best effort: a temp clip that cannot be deleted is picked up by the stale-file sweep.
            pass
    segs = doc.get("segments") or []
    if not segs and doc.get("text"):
        segs = [{"start": 0.0, "end": float(doc.get("duration") or 0.0), "text": doc["text"]}]
    if not segs:
        if isinstance(doc, dict) and "error" not in doc and ("segments" in doc or "text" in doc):
            raise EndpointNoSpeech(f"no speech in {os.path.basename(wav)}")
        raise EndpointAsrError(f"endpoint returned no segments: {raw[:300]}")
    return _map_endpoint_doc(segs, doc.get("words") or [])


def keyless_warning() -> str:
    """The line the endpoint path logs when no ASR key is being sent.

    Two situations, and the operator's next move differs: ``ASR_KEY_ENV`` empty is the keyless
    spelling (a llama-swap whisper on the LAN wants no key), while a NAME that holds nothing is a
    misconfiguration to fix. The old line printed ``no key in $`` -- ``$`` followed by nothing --
    which named neither.
    """
    if gc.ASR_KEY_ENV:
        return f"warning: ASR_BACKEND=endpoint: ASR_KEY_ENV names {gc.ASR_KEY_ENV}, which is empty — sending no key"
    return "warning: ASR_BACKEND=endpoint: keyless endpoint (ASR_KEY_ENV is empty) — sending no key"


def endpoint_transcribe(wav, *, episode_id=None, prompt=None):
    """Transcribe via an OpenAI-compatible endpoint; return the local decoder's shapes.

    ``prompt(words)`` gives the prompt for each piece from the words heard before it (see
    _names_prompt); without it every piece gets the glossary's own prompt.

    (segments: [{start,end,no_speech_prob}], words: [{text,start,end,prob,seg}])

    A long file is cut into request-sized pieces at silence (see plan_chunks) and the
    times are offset back onto the whole file. Two reasons, both hard limits rather than
    preferences: the upload cap (a two-hour film is far past
    OpenRouter's 25 MB) and the endpoint's own request timeout on hours of audio.
    """
    problem = endpoint_key_problem()
    if problem:
        raise EndpointConfigError(f"refusing to send the endpoint key: {problem}")
    key = _asr_key()
    if not key:
        # Keyless endpoints exist (a llama-swap whisper on the LAN). Don't refuse here:
        # an endpoint that wants a key answers 401 and the error carries that.
        log(keyless_warning())
    fields = [
        ("model", gc.ASR_MODEL),
        ("language", "en"),
        ("response_format", "verbose_json"),
        # BOTH granularities, deliberately. no_speech_prob lives only on segments, and
        # OpenRouter omits `segments` ENTIRELY when word granularity is the only one asked
        # for -- measured 2026-11-18 against openai/whisper-1: verbose_json alone returns
        # segments (no_speech_prob 0.279), verbose_json + word returns none at all. The old
        # single-granularity request therefore cost the repair stage its music guard on
        # every OpenRouter run, and left the endpoint path rebuilding one synthetic
        # whole-file segment whose nsp is 0.0. whisper.cpp ignores the field and returns
        # the same segments and words either way, so this is safe on both flavours.
        ("timestamp_granularities[]", "word"),
        ("timestamp_granularities[]", "segment"),
    ]

    def request(piece, heard):
        text = gc.INITIAL_PROMPT if prompt is None else prompt(heard)
        return _endpoint_request(piece, [*fields, ("prompt", text)] if text else fields, headers, episode_id=episode_id)

    headers = {"Authorization": "Bearer " + key} if key else {}
    if key and "openrouter.ai" in gc.ASR_URL:
        headers["HTTP-Referer"] = gc.ASR_REFERER
        headers["X-Title"] = "DubTitlerr"

    duration = _wav_duration(wav)
    silences = _detect_silences(wav) if duration > gc.CHUNK_TARGET + gc.CHUNK_SLACK else []
    pieces = plan_chunks(duration, silences)
    if not pieces:
        pieces = [(0.0, duration)]
    if len(pieces) == 1:
        try:
            return request(wav, [])
        except EndpointNoSpeech as e:
            raise EndpointAsrError(f"endpoint returned no segments: {e}") from e

    log(f"asr: {duration / 60.0:.1f} min file -> {len(pieces)} pieces")
    segments, words = [], []
    for i, (start, end) in enumerate(pieces):
        chunk = f"{wav}.part{i:02d}.wav"
        if not _cut_chunk(wav, start, end, chunk):
            raise EndpointAsrError(f"could not cut piece {i} ({start:.0f}-{end:.0f}s) for the endpoint")
        try:
            segs, ws = request(chunk, words)
        except EndpointNoSpeech:
            # A ~10-minute piece with nothing said in it (silence, an instrumental stretch) is
            # an empty piece, not a failed episode. Failing here retried the whole episode and
            # retired it as no-speech after three attempts.
            log(f"asr: piece {i} ({start:.0f}-{end:.0f}s) holds no speech")
            continue
        finally:
            try:
                os.remove(chunk)
            except OSError:
                # Best effort: the chunk dir is swept on the next run, and a failed delete must not mask the ASR error.
                pass
        base = len(segments)
        for s in segs:
            s["start"] += start
            s["end"] += start
        for w in ws:
            w["start"] += start
            w["end"] += start
            w["seg"] += base
        segments.extend(segs)
        words.extend(ws)
    if not segments:
        raise EndpointAsrError(f"endpoint returned no speech in any of {len(pieces)} pieces")
    return segments, words


def _seg_conf(seg):
    """A segment's own confidence as a word probability: exp(avg_logprob), the local path's
    fallback for a segment without word timestamps. None when the endpoint sends no avg_logprob."""
    lp = seg.get("avg_logprob")
    try:
        return min(1.0, math.exp(float(lp))) if lp is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _word_key(s):
    """Comparison key for a token piece or a segment word.

    Case and punctuation are dropped so ``" them,"`` and ``"them"`` compare equal; the
    apostrophe is kept (both shapes normalised to one) so ``"I'll"`` cannot collapse onto
    ``"Ill"``. Digits stay, because a thousands separator is the other thing a token
    boundary lands inside.
    """
    return re.sub(r"[^\w']", "", (s or "").replace("\u2019", "'")).lower()


def _continuations(seg_text, pieces):
    """Indexes of the ``pieces`` that continue a word rather than start one, or None without evidence.

    A whisper.cpp token stream marks a word start with a leading space, so a piece
    without one reads as a continuation. That signal is not reliable: the tokenizer
    also drops the space when the boundary falls between two words the decoder heard
    separately, and merging those ships "themstraight" -- measured live on Chainsaw
    Man S01E03, where only the repair model split it back, and a model miss leaves the
    fused word in the delivered subtitle.

    The segment's OWN text settles it, when the endpoint sends one. The pieces spell that
    text, so a piece starts a word exactly where the letters before it end one: "Tree"+"cut"
    +"ting" over "Treecutting" is one word, "them"+"straight" over "them straight" is two.
    Counting letters needs no search. The search this replaces lost its place after a word
    with the same first letters and left "me m isa" broken (#450): 1,340 of 132,999
    segments in stored replies, where the pieces spelled the text in every one.

    None when there is no segment text or the pieces do not spell it. Then there is no
    evidence either way, and the caller merges on the missing space alone."""
    words = [k for k in map(_word_key, str(seg_text or "").split()) if k]
    keys = [_word_key(p) for p in pieces]
    if not words or "".join(words) != "".join(keys):
        return None
    starts, n = set(), 0
    for w in words:
        starts.add(n)
        n += len(w)
    inside, n = set(), 0
    for i, k in enumerate(keys):
        if not k or n not in starts:  # punctuation alone belongs to the word before it
            inside.add(i)
        n += len(k)
    return inside


def _map_endpoint_doc(segs, top_words):
    """Map a verbose_json document onto the local decoder's shapes.

    Three shapes are in the wild:
      * words nested in each segment, already whole (faster-whisper-compatible servers);
      * words nested in each segment as TOKENS (whisper.cpp's server: " Tree","cut","ting"),
        where a leading space marks a word start -- merged back into words here, because
        reflow strips and space-joins each word and would ship "Tree cut ting";
      * whole words at the TOP level of the document (OpenAI's documented shape), assigned to
        the segment whose span holds their start.
    The token merge consults the segment's own ``text`` (see _continuations): a missing
    leading space is not by itself proof of a word-internal boundary, and guessing wrong in
    that direction fuses two words into one the pipeline can only lose.
    A word with no probability takes its segment's exp(avg_logprob), as the local path does,
    never a flat 1.0: card confidence is what selects repair targets and drives the
    hallucination gate."""
    nested = [s.get("words") or [] for s in segs]
    if not any(nested) and top_words:
        nested = [[] for _ in segs]
        starts = [float(s.get("start") or 0.0) for s in segs]
        for w in top_words:
            t = float(w.get("start") or 0.0)
            i = max(0, bisect.bisect_right(starts, t) - 1)
            nested[i].append(w)
    every = [str(w.get("word") or w.get("text") or "") for ws in nested for w in ws]
    token_mode = any(t[:1].isspace() for t in every) and any(t and not t[:1].isspace() for t in every[1:])
    segments, words = [], []
    for si, s in enumerate(segs):
        start, end = float(s.get("start") or 0.0), float(s.get("end") or 0.0)
        segments.append({"start": start, "end": end, "no_speech_prob": float(s.get("no_speech_prob") or 0.0)})
        conf = _seg_conf(s)
        fallback = conf if conf is not None else 1.0
        pieces = [(str(w.get("word") or w.get("text") or ""), w) for w in nested[si]]
        pieces = [(t, w) for t, w in pieces if t and not gc._SPECIAL_TOKEN.match(t)]
        inside = _continuations(s.get("text"), [t for t, _w in pieces]) if token_mode else None
        mine = []
        for i, (text, w) in enumerate(pieces):
            p = w.get("probability")
            prob = float(p) if isinstance(p, (int, float)) and p > 0 else fallback
            ws, we = float(w.get("start", start)), float(w.get("end", end))
            if token_mode and mine and not text[:1].isspace() and (inside is None or i in inside):
                prev = mine[-1]
                prev["text"] += text
                prev["end"] = max(prev["end"], we)
                prev["prob"] = min(prev["prob"], prob)
                continue
            mine.append({"text": text, "start": ws, "end": we, "prob": prob, "seg": si})
        if not mine:
            mine = [{"text": s.get("text") or "", "start": start, "end": end, "prob": fallback, "seg": si}]
        words.extend(mine)
    return segments, common.join_broken_words(words)


def _names_prompt(video, stem):
    """What to tell the transcription server: the show's title, then the names, places and terms of this episode,
    the most said last (#527, #636).

    Returns ``prompt(words)``, called before each piece with the words heard so far. The episode's translation
    subtitles say which ones those are, and telling them from the dub's own captions (never used) takes a transcript:
    the stored one, else the words of the pieces before this one. Until there is one, glossary order stands.
    An episode without such subtitles gets all the names, ranked by the show's wiki.
    """
    names = [n for n in (gc.GLOSS.get("names") or []) if n]
    if not names:
        return lambda words: ""
    # The title only: a "[tvdbid-123]" tag in front of every piece raised word error from 6.75% to 7.69% (#527).
    show = anilist_titles.search_name(os.environ.get("SHOW_NAME", "") or gc.GLOSS.get("show", ""))
    stored = (artifact_store.get_json(stem, "words") or {}).get("words") or []
    ranked = []

    def prompt(words):
        heard = stored or words
        if heard and not ranked:
            texts = _translation_texts(video, heard)
            ranked.extend(names_prompt.episode_terms(names, gc.GLOSS.get("phrases") or [], texts) if texts else [])
            ranked.extend([] if ranked else _wiki_order(names, video))
        return names_prompt.build_prompt(show, ranked or names)

    return prompt


def _wiki_order(names, video):
    from dubtitlerr.glossary import wiki_rank  # the wiki code is only needed here

    show = gc.GLOSS.get("show") or os.environ.get("SHOW_NAME", "")
    return wiki_rank.rank(names, show, gc.GLOSS.get("wiki"), video)


def _translation_texts(video, words):
    try:
        tracks = reftracks.references(video, sample_text=" ".join(w.get("text", "") for w in words))
        return [ev.text for t in tracks if t.role == reftracks.ROLE_TRANSLATION for ev in t.events]
    except Exception as e:  # noqa: BLE001 -- ranking is a refinement; glossary order stands in
        log("names prompt: translation subtitles unreadable, using glossary order:", e)
        return []


def process(video):
    stem = os.path.splitext(video)[0]
    # The version-aware stamp (common.stamp_valid) is the ONLY "already muxed" guard.
    # The old SKIP_IF_MUXED ffprobe backstop is retired: an embedded Dubtitles track no
    # longer means "done", because mux.py now drops-and-replaces that track, so a
    # version bump must be able to regenerate an already-dubbed episode.
    stamp = read_stamp(stem + STAMP_SUFFIX)
    if stamp_valid(stamp, video):  # muxed, current version -> skip
        return "already-muxed"
    # Our own superseded output -> its leftover sidecars are stale too. Skipped for a
    # poison-marked file: that one is never transcribed, so discarding its sidecars would
    # be pure destruction (mux would then have nothing to embed until the marker is
    # cleared by hand).
    if stale_version_stamp(stamp, video) and not artifact_store.exists(stem, gc.FAIL_KIND):
        park_stale_sidecars(stem)
    # An episode in flight at the #429 upgrade has its working copy at the delivered name:
    # adopt it (a copy) so it is assembled, not re-transcribed.
    common.adopt_legacy_work(stem, video)
    if os.path.exists(stem + names.WORK_ASS):  # assembled already -> skip (idempotent)
        return "already-ass"
    if os.environ.get("SKIP_IF_SRT", "1") == "1" and os.path.exists(stem + names.WORK_SRT):
        return "already-srt"  # generated, awaiting (a retry of) assemble
    if artifact_store.exists(stem, gc.FAIL_KIND):  # a previous attempt hard-crashed on this
        return "skip-prior-crash"  # marker -> skip it (clear it in the store to retry)
    if artifact_store.exists(stem, gc.NO_SPEECH_KIND):  # gave up: the endpoint reported no speech
        return "no-speech"  # clear the marker to retry
    state, eo_reason = original_state(video)
    # An English original (every audio track English) is transcribed like a dub (#415): the
    # owner publishes those shows too. Only the probe's fail-closed answer still skips.
    if state == media_select.ORIGINAL_PROBE_FAILED:
        # FAIL CLOSED (#307): ffprobe could not establish the original language (error or
        # unknown). No wav is extracted and nothing is transcribed this pass; the next sweep
        # re-probes. The crash record is generate's own per-episode retry log (V2 C15): the
        # reason is kept for triage, and NO fail marker is set -- a probe that heals must be
        # retried, which is exactly what "skip and retry later" means.
        log("  English-original probe failed; skipping this pass:", os.path.basename(video), eo_reason)
        try:
            artifact_store.put_json(
                stem,
                gc.CRASH_KIND,
                {"path": video, "exc_type": "EnglishOriginalProbe", "msg": eo_reason, "time": time.time(), "attempts": 0},
            )
        except Exception as exc:  # noqa: BLE001 - evidence only; the skip stands when the store cannot take it
            log(f"  WARNING: could not record the probe failure ({type(exc).__name__})")
        return "probe-failed"
    idx = eng_audio_index(video)
    if idx is None:
        return "no-eng-dub"  # sub-only release (or no audio) -> skip
    problem = backend_value_problem()
    if not problem and _is_local_backend() and WMODEL is None:
        # Direct process() callers may hand the model over in WMODEL; a missing optional
        # dependency, or no model loaded at all, is a configuration error either way. Raise
        # it BEFORE any audio work and BEFORE the in-flight fail marker, so it can never be
        # mistaken for a CUDA crash or poison the episode.
        if WhisperModel is None:
            problem = f"ASR_BACKEND=local but faster_whisper is not installed. {LOCAL_BACKEND_HINT}"
        else:
            problem = (
                "ASR_BACKEND=local but no Whisper model was loaded for this process. "
                "Run through `python3 -m dubtitlerr.pipeline.generate`, which loads it once."
            )
    if problem:
        raise LocalBackendError(problem)
    with tempfile.TemporaryDirectory() as td:
        wav = os.path.join(td, "a.wav")
        if not extract_wav(video, idx, wav):
            return "extract-failed"
        audio_duration = media_duration(wav)  # measured while the wav still exists

        try:
            artifact_store.put(stem, gc.FAIL_KIND, "")  # in-flight: a segfault leaves it, so a resume skips this file
        except Exception as exc:  # noqa: BLE001
            log(f"  WARNING: could not write the in-flight marker ({type(exc).__name__}); a crash here will not be remembered")
        if gc.ASR_BACKEND == "endpoint":
            segments, words = endpoint_transcribe(wav, episode_id=stem, prompt=_names_prompt(video, stem))
        else:
            if WMODEL is None:
                raise LocalBackendError(
                    "ASR_BACKEND=local but no Whisper model was loaded for this process. "
                    "Run through `python3 -m dubtitlerr.pipeline.generate`, which loads it once."
                )
            beam_size = int(os.environ.get("WHISPER_BEAM_SIZE", "7"))
            segs, _info = WMODEL.transcribe(
                wav,
                language="en",
                task="transcribe",
                beam_size=beam_size,
                best_of=beam_size,
                word_timestamps=True,
                vad_filter=False,
                condition_on_previous_text=False,
                no_speech_threshold=0.9,
                log_prob_threshold=-2.0,  # max coverage: VAD was removing
                initial_prompt=gc.INITIAL_PROMPT,
            )  # music-masked dialogue (the 18-20min
            # Buster Call scene) before whisper saw it -> big gaps. VAD off + loose thresholds keep it;
            # B1 + the LLM repair clean the resulting silence/music hallucinations (tuning deferred).
            # condition_on_previous_text=False is now also FORCED BY VRAM, not only by the
            # collapse below. Measured 2026-08-20 on this box (1060, 6GB, large-v3, beam 7):
            # True OOMs -- "CUDA failed with error out of memory" -- in a fresh process with the
            # GPU otherwise idle at 121MiB. True grows the decoder prompt with the previous
            # segment's text, and there is no headroom for it here. Fitting it would mean
            # beam_size=1 or large-v3-turbo, both of which cost accuracy elsewhere.
            # Consequence: Whisper decodes each segment cold, so segments that begin mid-sentence
            # come back lowercase and unpunctuated -- 73% punctuated / 14% lowercase-start at the
            # segment level on S30E06. punctuation.restore() puts that back BEFORE reflow splits
            # the words (it sees the whole run in both directions -- more context than this flag
            # would have given whisper); repair.py is too late, the cards are cut by then.
            # condition_on_previous_text=False: with True, hard/music-masked stretches collapse into
            # one mega-segment (e.g. a 139s "segment" over the 18-20min mark of One Pace S19E16) that
            # reflow then renders as a long gap — real dialogue lost. False keeps segments discrete and
            # recovers that dialogue (faster-whisper's recommended anti-collapse setting). The glossary
            # initial_prompt still biases names; C1 correction + the LLM repair restore cross-line context.
            # (hallucination_silence_threshold also removed — it skipped real speech.)
            # Consume the (lazy) generator while the wav still exists, adapting whisper's
            # objects to the plain dicts reflow expects: one word dict per word (with its
            # source segment index), plus a per-segment record for no_speech_prob.
            words, segments = [], []
            for si, s in enumerate(segs):
                segments.append({"start": s.start, "end": s.end, "no_speech_prob": s.no_speech_prob})
                sw = s.words or []
                if sw:
                    for w in sw:
                        words.append(
                            {
                                "text": w.word,
                                "start": w.start,
                                "end": w.end,
                                "prob": getattr(w, "probability", 1.0) or 1.0,
                                "seg": si,
                            }
                        )
                else:  # no word timestamps -> whole segment as one "word"
                    words.append(
                        {"text": s.text, "start": s.start, "end": s.end, "prob": min(1.0, math.exp(s.avg_logprob)), "seg": si}
                    )
        audio_duration = _apply_audio_start_offset(words, segments, audio_duration, audio_start_time(video, idx))
    try:
        artifact_store.delete(stem, gc.FAIL_KIND)  # transcription finished -> clear in-flight mark
    except Exception:  # noqa: BLE001, S110
        # Best effort: a marker that cannot be cleared ages out via the stale-file sweep.
        pass
    # A0: restore sentence punctuation to the WORD LIST before anything splits it. This has
    # to happen here and not in repair.py: repair edits card text, but by then the cards are
    # already split and timed, so the text would read better while the boundaries stayed
    # wrong (reflow has nothing to split on in an unpunctuated run and cuts on character
    # balance instead -- mid-phrase, across speaker changes). Any failure is a no-op; see
    # punctuation.restore's docstring.
    rec = qc.Recorder()
    punctuation.restore(words, segments, rec, stem=stem)
    # S-2: persist the word list HERE -- after restore() has mutated word["text"] in
    # place, before reflow splits anything -- so a text-tier re-run replays these exact
    # inputs with no GPU and no punctuation LLM call. Never fatal: the transcription
    # output is already committed by this point, so a failed sidecar write costs the
    # episode its cheap path, not its run. It is COUNTED, because an uncacheable episode
    # that says nothing looks identical to one that simply needed transcribing.
    try:
        write_words(stem, words, segments, audio_duration, initial_prompt=gc.INITIAL_PROMPT)
    except Exception as e:  # noqa: BLE001
        rec.count("words_missing")
        log("words.json write failed (episode stays GPU-only):", stem, e)
    return text_stages(stem, words, segments, audio_duration, rec)


def build_lastrun(show, elapsed_s, episodes_total, transcribed, totals, census, words_totals=None, no_glossary=0):
    """The per-show run summary written to glossaries/<show>.lastrun.json.

    One builder rather than a dict literal plus a parallel list of field names: the
    per-tier staleness counts only earn their keep if something actually reports them,
    and two declarations of "what lastrun contains" would drift until one of them lied.
    Tests assert against this function, so the file and the assertion cannot disagree.

    `no_glossary` is the count of episodes this run generated with no glossary at all --
    the DAN DA DAN case: `glossary_version: none` alone did not say the episodes had
    shipped without name protection, and nothing counted them."""
    words_totals = words_totals or {}
    return {
        "show": show,
        "elapsed_s": elapsed_s,
        "episodes_total": episodes_total,
        "episodes_transcribed": transcribed,
        "cards_written": totals["cards_written"],
        "dropped_hallucination": totals["dropped_hallucination"],
        "dropped_boilerplate": totals.get("dropped_boilerplate", 0),
        "collapsed_runs": totals["collapsed_runs"],
        "token_runs_reduced": totals["token_runs_reduced"],
        "flagged": totals["flagged"],
        # GPU-hours vs CPU-minutes: reported separately or the split means nothing.
        "transcribe_stale": census["transcribe_stale"],
        "text_stale": census["text_stale"],
        "words_missing": words_totals.get("words_missing", 0),
        "words_version_mismatch": words_totals.get("words_version_mismatch", 0),
        "words_reused": words_totals.get("words_reused", 0),
        "no_glossary": no_glossary,
        "model": decoder_identity()["model"],  # the ACTUAL decoder (ASR_MODEL on endpoint), not the local default
        "model_version": _model_version(),
        "glossary_version": _glossary_version(),
    }


def _staleness_census(files):
    """How many of ``files`` are behind in each tier, counted independently.

    Separate counts because the two costs are not comparable: transcribe-stale is
    GPU-hours, text-stale is CPU-minutes. A single combined "stale" number would hide
    exactly the distinction the tier split exists to expose. A transcribe-stale episode
    is text-stale too (new words invalidate everything derived from them), so text_stale
    is always >= transcribe_stale.

    Never raises: a corrupt or hand-edited stamp counts as fully stale, because this runs
    over a whole library and one bad sidecar must not abort the sweep."""
    census = {"transcribe_stale": 0, "text_stale": 0}
    for v in files:
        stem = os.path.splitext(v)[0]
        stale = stale_tiers(read_stamp(stem + STAMP_SUFFIX), v)
        if "transcribe" in stale:
            census["transcribe_stale"] += 1
        if "text" in stale:
            census["text_stale"] += 1
    return census


def filter_only_re(files, pattern):
    """Filter files whose basename matches regex pattern. Fail closed on invalid regex."""
    if not pattern:
        return files
    try:
        rx = re.compile(pattern)
    except re.error as e:
        log(f"invalid GENERATE_ONLY_RE regex {pattern!r}: {e}")
        sys.exit(2)
    total = len(files)
    kept = [f for f in files if rx.search(os.path.basename(f))]
    log(f"GENERATE_ONLY_RE: kept {len(kept)} of {total} files")
    return kept


def main():
    args = sys.argv[1:]
    files = []
    if args and args[0] == "--root":
        for dp, dns, fs in os.walk(args[1]):
            dns[:] = [d for d in dns if d.lower() not in EXTRA_DIRS]  # prune extras dirs
            for fn in fs:
                if fn.lower().endswith(VIDEO_EXTS) and not gc.SKIP_FILE_RE.search(fn):
                    files.append(os.path.join(dp, fn))
        only_re = os.environ.get("GENERATE_ONLY_RE", "")
        if only_re:
            files = filter_only_re(files, only_re)
        # Watch-order priority: process seasons >= a per-show start season first (the arc
        # the viewer is about to watch), then earlier ones. Absent config -> plain sort.
        files = ordering.order_files(files, ordering.read_start(os.environ.get("SHOW_NAME", "")))
    else:
        files = args
    load_glossary()
    # One derivation, used by the per-episode glossary warning and by lastrun.json.
    show = os.environ.get("SHOW_NAME", "") or gc.GLOSS.get("show", "") or "unknown_show"

    # Cheap pre-filter (stat only, no ffprobe/model): drop files already done so a perpetual
    # re-scan doesn't pay the ~40s model load when there's nothing new to transcribe.
    since = _request_since()
    forced = _force_redo()

    def needs_work(v):
        stem = os.path.splitext(v)[0]
        # Read here, not closed over: tests extract this function from main() and call it alone.
        if _force_redo():
            # A forced request reaches delivered episodes too -- the stamp check below is
            # exactly what it overrides -- but only once: an episode this request already
            # rebuilt (in an earlier resume pass) is not parked and rebuilt again. A poison
            # marker still wins; it is reported, not silently skipped.
            return not artifact_store.exists(stem, gc.FAIL_KIND) and not _rebuilt_since(stem, _request_since())
        stamp = read_stamp(stem + STAMP_SUFFIX)
        if stamp_valid(stamp, v):
            return False  # muxed at the current version -> done
        if artifact_store.exists(stem, gc.FAIL_KIND):
            return False  # poison marker wins
        # Superseded output: its leftover sidecars are stale, so the checks below must not
        # read them as "done" -- process() discards them and re-transcribes.
        if stale_version_stamp(stamp, v):
            return True
        if os.path.exists(stem + names.WORK_ASS):
            return False
        if os.environ.get("SKIP_IF_SRT", "1") == "1" and os.path.exists(stem + names.WORK_SRT):
            return False
        # A pre-#429 working copy at the delivered name: process() adopts it, the merge
        # pass assembles it -- nothing for the decoder.
        if common.legacy_work_source(stem, v) is not None:
            return False
        return True

    todo = [v for v in files if needs_work(v)]
    # Split what needs doing by TIER. needs_work() stays the gate (it also honours the
    # pending-sidecar and poison-marker skips); this only decides which queue the
    # survivors land in.
    # Forced: a full rebuild of everything in scope. partition_todo would drop a delivered
    # episode (its stamp is current in both tiers until force_park_sidecars moves it aside),
    # so the split comes from what the disk can serve: a usable words.json replays in the
    # text tier, anything else needs the decoder.
    transcribe_todo, text_todo = _forced_partition(todo) if forced else partition_todo(todo)
    statuses = {}
    # Counted over EVERY file, not just todo: the question this answers is "how far
    # behind is the part of the library I am not watching", and that is invisible if it
    # only counts what is already queued.
    census = _staleness_census(files)
    log(
        f"model={gc.MODEL} compute={gc.COMPUTE} require_eng={os.environ.get('REQUIRE_ENG', '1')} "
        f"files={len(files)} todo={len(todo)} "
        f"transcribe={len(transcribe_todo)} text={len(text_todo)} "
        f"transcribe_stale={census['transcribe_stale']} text_stale={census['text_stale']}"
    )
    hold = approval.held(os.environ.get("GLOSSARY_FILE", ""))
    if todo and hold:
        # #450: a show is transcribed only once a person approved its
        # glossary. Nothing is touched; the episodes stay stale and are picked up after approval.
        log(f"held: {len(todo)} episode(s) wait because {hold}")
        todo, transcribe_todo, text_todo = [], [], []
    if not todo:
        log("nothing to transcribe (all done) — skipping model load")
        empty_report = scope_report(files, since, statuses)
        _write_run_report(empty_report)
        _log_scope(empty_report)
        return
    # The model is loaded ONLY when something actually needs the decoder. A text-only
    # sweep otherwise paid a ~40s GPU model load to perform zero transcription, which
    # would have made the cheap tier quietly not cheap.
    if transcribe_todo and common.stop_requested():
        # the loops below break on their first check; do not pay the load for nothing
        log("stop requested: not loading the model")
    elif transcribe_todo and gc.ASR_BACKEND == "endpoint":
        problem = endpoint_key_problem()
        if problem:
            # A configuration error, so refuse the whole run before any episode is touched
            # rather than failing each one in turn.
            log(f"FATAL: refusing to send the endpoint key: {problem}")
            sys.exit(2)
        log(f"ASR backend=endpoint model={gc.ASR_MODEL} url={gc.ASR_URL}")
    elif transcribe_todo:
        problem = backend_config_problem()
        if problem:
            # A configuration error, like the endpoint-key check above: refuse the whole run
            # before any episode is touched instead of crashing at model load (or poisoning
            # episodes one by one with a CUDA-shaped traceback).
            log(f"FATAL: {problem}")
            sys.exit(2)
        globals()["WMODEL"] = WhisperModel(gc.MODEL, device=gc.ASR_DEVICE, compute_type=gc.COMPUTE, download_root=gc.MODEL_DIR)
    else:
        log("text-tier work only — skipping the model load")
    t0 = time.monotonic()  # V2 C1: per-show run summary
    transcribed = 0
    no_glossary = 0  # episodes generated with no glossary at all (see _no_glossary_warning)
    totals = {"cards_written": 0, "dropped_hallucination": 0, "collapsed_runs": 0, "token_runs_reduced": 0, "flagged": 0}
    # Text tier first: it is CPU-minutes per episode, so the cheap wins land before the
    # GPU queue starts consuming the night.
    for v in text_todo:
        if common.stop_requested():
            log("stop requested: not starting", os.path.basename(v))
            break
        common.report_progress()
        log("→", os.path.basename(v), "(text)")
        no_glossary += _no_glossary_warning(show, os.path.basename(v))
        claim = claim_episode(v)
        if claim is None:
            statuses[v] = "claim-deferred"
            continue
        try:
            if artifact_store.exists(os.path.splitext(v)[0], "sidecar-pending"):
                log("  pending sidecar publication, deferring to merge")
                statuses[v] = "recovery-pending"
                continue
            if _force_redo():
                # Park the delivered output and its markers so this replay's srt/conf replace
                # them and the merge pass re-muxes. keep_words: the replay needs words.json.
                force_park_sidecars(os.path.splitext(v)[0], keep_words=True)
            statuses[v] = process_text(v)
            log("  ", statuses[v])
        except Exception as e:  # noqa: BLE001
            statuses[v] = f"error: {type(e).__name__}"
            log("  ERROR", type(e).__name__, e)  # one bad sidecar must not abort the show
        finally:
            os.close(claim)
    for v in transcribe_todo:
        if common.stop_requested():
            log("stop requested: not starting", os.path.basename(v))
            break
        common.report_progress()
        if gc.ASR_BACKEND == "endpoint":
            # Before each episode, so a server that died is started again. No episode is touched yet.
            problem = builtin_asr.ensure(gc.ASR_URL, gc.ASR_MODEL, log, common.report_progress, common.stop_requested)
            if common.stop_requested():
                break
            if problem:
                log(f"FATAL: {problem}")
                sys.exit(2)
        log("→", os.path.basename(v))
        no_glossary += _no_glossary_warning(show, os.path.basename(v))
        claim = claim_episode(v)
        if claim is None:
            statuses[v] = "claim-deferred"
            continue
        try:
            if artifact_store.exists(os.path.splitext(v)[0], "sidecar-pending"):
                log("  pending sidecar publication, deferring to merge")
                statuses[v] = "recovery-pending"
                continue
            if _force_redo():
                force_park_sidecars(os.path.splitext(v)[0])
            status = process(v)  # one bad episode must not abort the show
            statuses[v] = status
            log("  ", status)
            if status == "ok":
                transcribed += 1
                _clear_failure_markers(os.path.splitext(v)[0])
                for k in totals:
                    totals[k] += _LAST_STATS.get(k, 0)
        except Exception as e:  # noqa: BLE001
            statuses[v] = f"error: {type(e).__name__}"
            log("  ERROR", type(e).__name__, e)
            # V2 C15: gate on the exception TYPE, not a substring match on "cuda" in the
            # message/stacktrace. faster-whisper/ctranslate2 raise RuntimeError for real
            # GPU errors (OOM, device ordinal, cuBLAS) -- the old `"cuda" in str(e).lower()`
            # check also fired on a plain ValueError/ZeroDivisionError that merely mentions
            # "cuda" somewhere in its text, which would falsely poison (and exit-3) on a bug
            # that has nothing to do with the GPU context.
            if isinstance(e, LocalBackendError):
                # A backend configuration error (e.g. settings changed mid-run): stop the
                # sweep with the actionable message; it is neither a GPU failure nor a
                # per-episode crash. No marker was written before the check.
                log(f"FATAL: {e}")
                sys.exit(2)
            if isinstance(e, BudgetHoldError):
                res = e.result
                reason = res.get("reason")
                next_at = res.get("next_eligible")
                log(f"  BUDGET HOLD: {reason}" + (f" — next eligible {next_at}" if next_at else ""))
                statuses[v] = f"budget-hold:{reason}"
                try:
                    artifact_store.delete(os.path.splitext(v)[0], gc.FAIL_KIND)
                except Exception:  # noqa: BLE001, S110 - the marker delete is best effort
                    pass
                if reason in ("day_cap", "month_cap"):
                    # The cap is exhausted for every remaining episode this period: stop the
                    # sweep instead of logging one hold per episode. Not a crash; not done.
                    break
                continue
            if isinstance(e, RuntimeError):
                # A CUDA OOM/device error poisons the context — every later file would also
                # fail and get falsely marked. Exit so the loop relauncher restarts with a
                # fresh context; the OOM'd file keeps its .fail (skipped on resume), the rest
                # transcribe cleanly. (Usually means another process grabbed the GPU.)
                log("  CUDA/GPU error (RuntimeError) -> exiting to rebuild a clean GPU context (show resumes on restart)")
                sys.exit(3)
            # Non-RuntimeError: NOT a GPU error -> don't poison the episode. Clear the .fail
            # marker so the next sweep retries it, and persist a small JSON record of what
            # happened (V2 C15's retry log) for later triage.
            stem = os.path.splitext(v)[0]
            attempts = 1
            if isinstance(e, EndpointAsrError):
                doc = artifact_store.get_json(stem, gc.CRASH_KIND)
                if isinstance(doc, dict):
                    try:
                        attempts = int(doc.get("attempts", 0)) + 1
                    except (TypeError, ValueError):
                        attempts = 1
            try:
                artifact_store.delete(stem, gc.FAIL_KIND)
            except Exception:  # noqa: BLE001, S110
                # Best effort: the marker is advisory -- the crash counter below is what gates the next attempt.
                pass
            if isinstance(e, EndpointAsrError) and attempts >= gc.ENDPOINT_MAX_ATTEMPTS:
                # Consecutive endpoint failures: stop retrying and record a terminal state
                # for this episode. No empty sidecar is written -- the census keeps showing
                # it as a gap, which is the truth.
                try:
                    artifact_store.put_text(
                        stem,
                        gc.NO_SPEECH_KIND,
                        json.dumps(
                            {"path": v, "attempts": attempts, "exc_type": type(e).__name__, "msg": str(e), "time": time.time()}
                        ),
                    )
                except Exception as exc:  # noqa: BLE001
                    # Evidence only: the episode still retires through the marker/counter path if the sidecar cannot be written.
                    log(f"  WARNING: could not record the no-speech result ({type(exc).__name__})")
                log(f"  endpoint failed {attempts}x -> marked no-speech, no further retries: {os.path.basename(v)}")
            else:
                try:
                    artifact_store.put_text(
                        stem,
                        gc.CRASH_KIND,
                        json.dumps(
                            {"path": v, "exc_type": type(e).__name__, "msg": str(e), "time": time.time(), "attempts": attempts}
                        ),
                    )
                except Exception as exc:  # noqa: BLE001
                    # A crash record that cannot be written must not turn a handled failure into an unhandled one.
                    log(f"  WARNING: could not record the crash ({type(exc).__name__})")
        finally:
            os.close(claim)
    # V2 C1: per-show run summary (glossaries/<show>.lastrun.json) -- one file per --root
    # invocation, since SHOW_NAME/GLOSSARY_FILE are per-run env (see load_glossary()).
    lastrun = build_lastrun(
        show, round(time.monotonic() - t0, 1), len(todo), transcribed, totals, census, no_glossary=no_glossary
    )
    report = scope_report(files, since, statuses)
    _write_run_report(report)
    _log_scope(report)
    if no_glossary:
        log(
            f"generated without glossary: {no_glossary} episode(s) — no name protection "
            f"(glossary_version: none); see the WARNING lines above"
        )
    if isinstance(lastrun, dict):
        lastrun["scope"] = report  # "done" carries its evidence: what was asked for vs what exists
    try:
        os.makedirs(gc.GLOSS_DIR, exist_ok=True)
        with open(os.path.join(gc.GLOSS_DIR, show + ".lastrun.json"), "w") as f:
            json.dump(lastrun, f, indent=2)
    except OSError as e:
        log("  lastrun.json write failed:", e)


if __name__ == "__main__":
    main()
