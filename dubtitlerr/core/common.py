#!/usr/bin/env python3
"""Shared stdlib-only helpers for the DubTitlerr pipeline stages (generate.py, mux.py,
repair.py, dub_signs_merge.py, mine_glossary.py, recreate_srt.py).

Single source of truth for the helpers that used to be duplicated per-module.
Stdlib + pysubs2, plus atomic_file (the
dependency-free atomic-write leaf, re-exported below): no imports back from the rest of
the pipeline, so any stage can import this without dragging the pipeline in and without
risking a circular import.
"""

import fcntl
import json
import os
import re
import subprocess
import tempfile
import threading
import time
import urllib.parse
import uuid

import pysubs2

# The per-episode internal artifacts (words, conf, qc, cuts, stamps, stages ...) live in ONE
# SQLite store in the config volume, not beside the media (P39). stdlib-only, and it imports
# nothing from here, so this is a leaf import like atomic_file.
from dubtitlerr.core import artifact_store, builtin_asr, data_lists, llm_reply, llm_transport, names

# The heartbeat document (readers here, writers in the shell loops) is stdlib-only for the same
# reason atomic_file is: the loops' CLI must import it from an app dir with no pysubs2.
from dubtitlerr.core import artifact_store as _store
from dubtitlerr.core import heartbeat as _heartbeat

# The atomic-write primitive and the file-mode constants live in atomic_file.py, which has no
# third-party imports. The shell loops drive a few CLIs (review_requests.py, watch_queue.py,
# the settings store) from a minimal app directory that has no pysubs2, so what they need at
# import time cannot come from this module. Re-exported here because common is the shared
# helper surface the rest of the pipeline imports.
from dubtitlerr.core.atomic_file import MODE_KEEP, SIDECAR_MODE, atomic_write, atomic_write_bytes  # noqa: F401
from dubtitlerr.core.media_types import VIDEO_EXTS  # re-exported as common.VIDEO_EXTS

MEDIA_UID = int(os.environ.get("MEDIA_UID", "99"))
MEDIA_GID = int(os.environ.get("MEDIA_GID", "100"))

# Sidecars must be GROUP-WRITABLE. 2026-08-21: every sidecar shipped 0644, so only the
# creating uid could ever overwrite one. That is invisible while the container runs as root
# (root bypasses the check) and breaks the moment any other member of the media group writes
# -- a second node reaching the library over CIFS as a different uid in the media group hit
# "Permission denied" re-writing an existing .dubtitles.done, and re-muxed the same episode
# on every sweep because the stamp could never land. 8,701 sidecars library-wide were 0644.
#
# umask 002 covers the plain open(path, "w") sites (write_stamp, the .fail marker,
# crash/lastrun json, repair's srt + summary, mux.log). It is set at import because every
# pipeline module imports common, so there is exactly one place to get this right. Sites that
# chmod EXPLICITLY must use SIDECAR_MODE instead (see atomic_file.py, which owns that constant
# and the atomic write primitive; qc.py is deliberately standalone and hardcodes the same
# value, with test_qc_mode_matches_common pinning the two together).
os.umask(0o002)

HEARTBEAT_PATH = os.environ.get("HEARTBEAT_PATH", _heartbeat.DEFAULT_PATH)
# How stale a completed sweep may be before /healthz and loop.state call the builder unhealthy /
# stalled. Defined in heartbeat.py next to the writers, re-exported here so both readers use one
# number (see that module's docstring for the who-writes-when contract).
STALE_SWEEP_MULTIPLIER = _heartbeat.STALE_SWEEP_MULTIPLIER


def heartbeat(**fields):
    """Merge ``fields`` into the heartbeat document at HEARTBEAT_PATH, atomically.

    Thin wrapper over dubtitlerr.core.heartbeat (stdlib-only, so the shell loops' CLI can import
    it from an app dir with no pysubs2); the path is resolved through this module's global at
    call time, which is what keeps HEARTBEAT_PATH patchable for tests and per-loop overrides.
    """
    return _heartbeat.write(HEARTBEAT_PATH, **fields)


def report_progress():
    """Tell the health check the generate loop is moving. Called for each episode."""
    _heartbeat.progress()


def heartbeat_fault(doc, now=None):
    """Why the generate loop counts as stuck, or "". One rule for /healthz and loop.state."""
    return _heartbeat.fault(doc, now)


def read_heartbeat():
    """Read the heartbeat JSON document, returning a dict or None if missing/invalid."""
    return _heartbeat.read(HEARTBEAT_PATH)


# OUTPUT_ROOT: write sidecars/output files to this branch path instead of next to the
# source media, so writes land on a disk with space (mergerfs unifies branches, so the
# file still shows next to the source in the pool view). READS still use MEDIA_ROOT.
# Empty OUTPUT_ROOT = write in place.
def default_media_root() -> str:
    """The media mount when MEDIA_ROOT is unset: /data/media, the TRaSH Guides layout.

    An install from before that default (#549) has its library under /media, and MEDIA_ROOT is not a stored
    setting that could be kept for it, so its library path answers instead. A wrong answer here would make
    OUTPUT_ROOT write beside the video."""
    anime = os.environ.get("ANIME_ROOT") or ""
    return "/media" if anime == "/media" or anime.startswith("/media/") else "/data/media"


MEDIA_ROOT = os.environ.get("MEDIA_ROOT") or default_media_root()
OUTPUT_ROOT = os.environ.get("OUTPUT_ROOT", "")

# VIDEO_EXTS is re-exported above from media_types.py (a stdlib-only leaf) so the
# shell-loop CLIs can read it without importing pysubs2.

# SUB_LANGS: accepted embedded-sub languages for dialogue_intervals()'s default (all-stream)
# path -- same env var/default repair.py has always read (T1 hoist: single source of truth).
SUB_LANGS = set(os.environ.get("SUB_LANGS", "eng,en,und,").split(","))

# Dialogue-vs-sign/karaoke predicate (hoisted verbatim from repair.py's pre-refactor
# dialogue_intervals -- do not tweak without checking dub_signs_merge.py's classifier too,
# which uses a related but NOT identical KEEP_STYLE/DROP_STYLE pair for its own purpose).
KARAOKE = re.compile(r"\\[kK][fo]?\d")
POSITIONED = re.compile(r"\\(?:pos|move)\(|\\an[13456789]")
DROP_STYLE = re.compile(r"warning", re.I)  # junk, never a dialogue reference
DIALOGUE_EXCLUDE_STYLE = re.compile(r"karaoke|translat|sign|song|caption|title|credit|note|lyric|romaji|kashi|insert", re.I)
# An opening or ending, recognised by an OP/ED TOKEN in the style name -- the one definition the
# signs merge (song spans, dedup) and is_dialogue_event share. Releases name these every way:
# "OP", "ED", "OP1", "OP-E", "ED_ENG", "OP_ROM3", "EDTL", "Op TL", "op trans", "OP - English",
# "Death Note OP", "Opening-Romaji-L1", "ED1-Japanese". The old prefix pattern ("Opening-",
# "ED<N>-") recognised one release of 27 measured (2026-11-18). A token is OP/ED/Opening/Ending,
# optionally numbered and optionally fused with a language/role suffix (EDTL, OP_ENG1); not "Open",
# "Editor", "Overlap", and not an "Ending Card" (the end-card illustration, which a next-episode
# preview is often spoken over).
SONG_FAMILY_STYLE = re.compile(
    r"(?:^|[^a-z0-9])(opening|ending|op|ed)(?:\d+|tlt|tl|trans|romaji|rom|eng|jp|kanji|kan)?\d*(?=$|[^a-z0-9])(?![^a-z0-9]+cards?\b)",
    re.I,
)


# Plex "local extras" subfolders + creditless/scene clips — never real episodes, often mismatched junk
# from the scraper. Pruned from library walks. data/extras.txt; the shell reads the same file (shell/lib.sh).
EXTRA_DIRS = {d.lower() for d in data_lists.read_list("extras.txt")}

STAMP_SUFFIX = ".dubtitles.done"

# TRACK_NAME: the mkv subtitle-track name mux.py stamps on our own generated dubtitle.
# It is self-authored and used nowhere else, so it doubles as the marker that keeps the
# pipeline from reading its OWN previous output as if it were the human fansub -- every
# context reader (eng_sub_streams below, mine_glossary.py's selector) excludes it, and
# mux.keep_sub() drops it so a re-mux replaces rather than duplicates it.
TRACK_NAME = "Dubtitles"
# Deliberately NOT "Dub": native releases ship tracks literally titled "Dub", and the
# track name is also the provenance marker that excludes our own output from context.
# A generic label would make a native dub track read as ours and be dropped at mux.
LEGACY_TRACK_NAMES = ()
# The ASS *style* name inside the merged track (not the mkv track name). Dialogue
# events are styled "Dubtitles"; tools that recover dialogue select on this.
STYLE_NAME = "Dubtitles"

# The output versions recorded in each .dubtitles.done stamp. A file whose stamp is
# behind in either tier reads as STALE and is regenerated in place. Bumping either is a
# deliberate operator action -- the only thing that triggers a global regeneration.
# History below is the bump manual: every entry says what changed in the OUTPUT and why
# only a regeneration puts it into the files. Entries v2-v4 predate the tier split and
# were single-version bumps; read them as transcribe-tier bumps.
# v2 (2026-07-27): every v1 dubtitle has broken signs. The merge deduplicated events on
# their PLAINTEXT, which collapsed each stacked typeset composition to its black backing
# layer and threw away the white top layer, so credits/captions/titles rendered solid
# black; and it lifted signs from every English track at once, rendering them two or
# three times over. Both are fixed, and only a regeneration puts the corrected signs into
# the files.
# v3 (2026-08-20): three changes that alter the OUTPUT, so only a regeneration puts them
# into the files. (a) Cards below MIN_DUR are fixed -- 1,542 of them in one 22-episode
# season -- by merging a runt back into the sentence it was split from, or stealing time
# forward; 9 overlapping card pairs are repaired at the same time. (b) repair.py rewrites
# the srt from conf.json, which stores text FLATTENED, and never re-wrapped it: ZERO
# multi-line cues existed anywhere in the library and 25-32% of cues ran past 42
# characters. (c) Sentence punctuation is restored before cards are split -- Whisper
# decodes each segment cold (condition_on_previous_text=False, forced by both segment
# collapse and VRAM), so 27% of cards arrived with no terminal punctuation and
# _split_sentences had nothing to split on.
# v4 (2026-08-21): two output-changing fixes that must be applied universally, plus the
# observability work that makes a stale rule visible. (a) reflow._text() joined whisper's
# word tokens with spaces, so every hyphenated word shipped with a space in it -- "Gas -Gas"
# for Caesar's Devil Fruit, "Gum -gum" for Luffy's attack. Not merely cosmetic: glossary
# phrase fixes match on \b<escaped>\b, so the mangled form silently failed to correct, and
# the two bugs compounded into one wrong line. (b) The One Pace glossary gained 9 hard_fixes
# (Gum-Gum and its mishearings, Gas-Gas, Tashigi, guinea pigs) chosen from a 22-episode scan.
# The 183 episodes stamped v3 were produced BEFORE both and carry the artefacts, so v3 is not
# a state worth keeping -- hence a bump rather than a targeted stamp deletion.
# v5 (2026-08-24): the single version becomes TWO, because one number made a glossary
# fix cost the same as a decoder change -- a full re-transcribe of the library. See
# docs/wiki/Design-decisions.md for the decision record.
# v6 (2026-08-26): repair.py gained the phonetic name guard -- it rejects an LLM repair
# that substitutes a proper noun found in neither the glossary nor the original
# (Syrahose -> Shyarros, Hirohoshi -> Hihohi). Text produced before it can carry names
# the guard would now refuse, so the whole text tier is stale.
#
# TRANSCRIBE_VERSION covers audio -> words. Bump it for ANY decoder-affecting change:
#   the whisper model, WHISPER_BEAM_SIZE, the compute type, whisper's own thresholds,
#   vad settings, or the initial_prompt (which the glossary feeds -- generate.py:112).
#   NOTHING DETECTS THESE MECHANICALLY. A change to any of them that does not carry a
#   bump leaves the library silently stale, and this comment is the only guard.
# TEXT_VERSION covers everything downstream of the word list: punctuation, reflow,
#   glossary correction, repair, the merge, the mux.
#
# v7 (2026-08-26): the phonetic name guard widens from substitutions to any GAINED name.
# A fabrication conjured from nothing was invisible to it -- measured on the hotwords spike,
# where `jester` became `Dester` and neither direction fired.
#
# v8 (2026-08-29): two reflow character-welding fixes. `_text` joined every token starting
# ",N"/".N" onto the previous one with a space that was never in the audio, breaking every
# thousands separator it saw (4 for 4, measured on SAO E02-E04, fixed in c2be862); and that
# fix then welded a decimal onto an ordinary WORD -- "It weighs .5 kilos" -> "It weighs.5
# kilos" -- because it checked the joining token and not the one joined onto (R5,
# REVIEW-2026-08-29). Text tier only: re-derives from words.json, no GPU.
#
# v9 (2026-09-02): the hallucination gate drops a card carrying Japanese script. The dub
# track is English by construction, so kana/kanji is whisper falling back to the Japanese it
# heard under a song it could not transcribe -- not a low-confidence English line. Measured
# across the production library: 1,240 of 395,671 cards (0.31%) in 24 shows, every sampled
# one an OP/ED lyric, many with GOOD avg_logprob (-0.02 to -0.11) so no confidence threshold
# would have found them. This is the ONLY tier that reaches releases which caption no song
# lyrics at all -- the signs-track song-span drop cannot help those, having nothing to
# derive a span from. Text tier only: re-derives from words.json, no GPU.
#
# v10 (2026-09-06): unanchored repair enabled library-wide (REPAIR_UNANCHORED=1 in this
# host's compose), so repair now rewrites cards carrying no fansub anchor -- every one of
# which was previously refused and shipped as raw ASR. The gate is CONFIGURATION, not code,
# and nothing downstream detects a configuration change, so this bump is the only thing that
# makes the 860 already-stamped episodes re-derive against it. NOT text-tier-only in
# practice, unlike v8 and v9: only 366 of those stamps carry a words.json to replay from, so
# the other 494 fall through generate.py's tier split to the transcribe queue and cost GPU
# (~4 nightly windows). That cost was measured and stated before the bump, and accepted.
#
# v11 (2026-09-06): the merged .ass now DECLARES its coordinate space. A signs track with no
# PlayRes produced a script with none, so renderers fell back to 384x288 while the dialogue
# style had been sized for an invented 720 -- a PlayResY/288 = 3.75x blow-up. Measured on
# I Parry Everything S01E01 (two-line card over a third of the frame, fontsize 42 rendering
# at ~157px); One Pace was never affected because its signs track declares 1440x1080, which
# is why this survived to here. Shows that already declare a canvas render byte-identically
# (pinned by test_dubtitle_renders_the_same_size_whatever_canvas_is_declared). Text tier
# only: re-derives from words.json where one exists, no GPU.
#
# Adoption is 4/11, NOT 11/11. The 576 stamps live at v4 were produced by the current
# decoder, so they are transcribe-fresh and only text-stale: they migrate at
# watch-gated pace instead of burning ~2 GPU-days to record a bookkeeping change.
#
# NO TEXT BUMP FOR ARM #5 (P16, 2026-11-20), deliberately. The boilerplate/credit filter
# changes text output, but the delivered population it would repair is handled two other
# ways: the running campaign regenerates most of the 135 known sidecars, and
# tools/artifact_sweep.py is the deterministic pass for the rest (it reproduces the hand
# fix on Afro Samurai S01E01 byte-for-byte). A v12 would re-derive the text tier for the
# whole library to reach the same files the sweep reaches in minutes. Revisit only if a
# future arm #5 template change finds artefacts the sweep did not.
#
# NO TEXT BUMP FOR THE ZXX SIGNS FALLBACK (2026-11-20), same rule: the affected population
# is the releases whose dedicated signs/songs track is tagged zxx and which have no in-scope
# track naming itself as signs (Dororo and JJK in this library). Re-run those shows from a
# request; a v12 would re-derive the whole text tier to reach the same episodes.
#
# THE MODEL IS NOT A VERSION (P12, 2026-11-20). The tiers record what the CODE did to the
# output; neither can see which weights decoded the audio, and the weights change without a
# code change: the library was moved onto whisper-large-v3-subs and every earlier episode
# kept reading transcribe-fresh (measured on FMA:B's 34 episodes, stamped 4/11 by a
# turbo-class decoder). So each stamp now records the decoder identity it was produced with
# (decoder_stamp_identity: backend + model) and stale_tiers compares it against TODAY's, in
# exactly the shape of a transcribe_version bump -- transcribe AND text, because new words
# invalidate everything derived from them.
#
# STILL NO BUMP, and for the same reason as the 4/11 note above: a model change is not a
# code release, and bumping TRANSCRIBE_VERSION for one would mark every episode stale at
# once. Instead a model-aware stamp ages on its own, and the only consumer that acts on it
# is gen_loop.sh, which walks the WATCH QUEUE. A library-wide model change therefore
# migrates a watched show at a time, never as a burst. A stamp with NO model field (every
# stamp written before this) is STALE, not "unknown so assume fine": that population IS the
# gap being fixed. Budget it as a one-off redo of episodes transcribed by a previous model,
# in watch-gated order.
# v16 (2026-11-28): the word-span sanity guard (word_span.sanitise, text tier). Whisper
# emits occasional words with impossible spans (" it's" 1.62->12.0 s at p 0.068; 32,386
# words over 2.5 s across 965 episodes, many pinned at the 30 s decode window), and
# reflow pins a card's start to its first word's onset -- so the ghost's start became the
# card's start and captions displayed many seconds before the audio said them. The guard
# clamps/drops those spans on the STORED word list at card-build time. Text tier only:
# re-derives from words.json where one exists, no GPU, no ASR.
# v17 (2026-12-06): the measured-pause split gate + leading-silence start trim (text
# tier). Two live complaints shared one root: a word's whisper span stretches into the
# silence BEFORE it is spoken, so (a) the splitter's largest-gap tier fired on a
# timestamp artifact and shipped the leading word alone on its own card ("Himmel" at
# 209.34 while the dub sounds it at 210.5), and (b) the card's start itself sat through
# a second of silence the audio does not fill. Splits now require a VAD-confirmed pause
# (when measurement data exists) and card starts are trimmed to measured speech onsets
# (<=2s, >=MIN_DUR, <=half the display). Also: first-person pronoun capitalization
# ("i'm" -> "I'm") where the ASR dropped the case (0.6-3.0% of cards library-wide).
# Text tier only: re-derives from the stored words, no ASR re-run where words exist.
# v18 (2026-12-06): the subtitle-quality batch (text tier). Three output-changing
# presentation rules land together: line breaks are chosen by syntax instead of character
# balance (an article, auxiliary, subject pronoun, preposition, conjunction or honorific
# no longer ends a line when a legal alternative exists), a short gap between cards is
# chained closed to two frames instead of blinking, and a final word whose end overran
# into measured silence is trimmed before the deliberate linger. The presentation epoch
# below re-wraps already-delivered cards for the line-break half; this bump re-derives
# the text tier (no ASR) so the timing halves reach the delivered files too.
# v19 (2026-12-07): measured-only split tier + source-line merging. The splitter no longer
# falls back to the raw largest word-gap when an episode's silence measurement is empty
# (that fallback re-produced the one-word "first word too early" cards when a sweep ran
# without measurements), and sourced tracks merge their own line breaks into balanced
# cards instead of shipping each source line as a fragment. Both change the cards, so the
# whole library re-derives (text tier only; no ASR).
# v20 (2026-12-08): sourced tracks merge their own cues across 0.9 s, not 0.5 s. Source
# tracks routinely leave 0.6-0.9 s between lines of one sentence ("I" / "did." at 0.6 s,
# "take" / "the" / "gun"), which the 0.5 s ceiling kept as separate one-word cards. MERGE_GAP_S
# moved; the sentence-end, turn-marker and 84-char guards still bound the merge.
# v21 (2026-12-14): the dangling-tail guard. A proposal may no longer keep only a PREFIX of
# an unsentenced line's words: the dropped words are spoken on the next card, and on the
# role=dub path nothing else refuses them because content_drop is off there by design.
# Measured on shipped subtitles (CSM S01, 610 admits): 3 were exactly this shape
# ("have no clue what the fuck's going on," -> "have no clue what the fuck's"). It cites
# existing library cases it intends to re-decide, so the text tier re-derives (no ASR).
# v22 (2026-12-20): the caption lane (#360). When the video carries a measured dub-caption
# track, the cards are built from the captions' words, timed from the stored transcript, and
# repair is skipped; speaker changes the captions mark start a new card or get dashes. Every
# other episode builds exactly as before (no transcript word carries the new turn flag).
# Text tier only: re-derives from the stored words, no ASR.
# v23 (2026-12-21): every source track is resampled into the video's PROBED resolution before
# anything is classified or compared (dub_signs_merge.video_size + pipeline.ass_resample, a port
# of Subtitle Edit's ASS resampler). Before this, a signs track declaring 1920x1080 merged into a
# 720p base kept its own coordinates: \pos(960,930) is off the bottom of a 720-high canvas, and
# the merge only logged "resolution mismatch" and carried on. The merged header now declares the
# space the coordinates are actually in, so the dialogue style is sized for the video too. Text
# tier only (re-derives from the stored words, no ASR); delivered files re-merge because the
# delivery stamp carries this version. Only episodes whose tracks disagreed with the video change
# bytes -- the rest resample onto themselves.
TRANSCRIBE_VERSION = 4
TEXT_VERSION = 23
# GRANDFATHER_VERSION: fixed constant, never changes. The version assumed for a stamp
# written before versioning existed (no "version" key). At introduction it equalled
# the pipeline version, so that rollout regenerated nothing.
GRANDFATHER_VERSION = 1


def log(*a):
    print(*a, flush=True)


def out_for(p):
    """Redirect a write path onto OUTPUT_ROOT (if configured) so writes land on a disk
    with space; creates intermediate directories (safe superset of the non-creating
    variant — callers that write to an already-existing dir are unaffected)."""
    if OUTPUT_ROOT and p.startswith(MEDIA_ROOT):
        q = OUTPUT_ROOT + p[len(MEDIA_ROOT) :]
        os.makedirs(os.path.dirname(q), exist_ok=True)
        return q
    return p


def ts_srt(t):
    """Format a float number-of-seconds as an SRT timestamp (HH:MM:SS,mmm).

    Rounded to whole milliseconds FIRST and then split, so a time just under a minute
    carries into it: formatting the seconds remainder on its own rendered 59.9996 s as
    ``00:00:60,000``, which is not a valid SRT time.
    """
    ms = int(round(max(0.0, float(t)) * 1000))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


WORDS_SUFFIX = ".dubtitles.words.json"
WORDS_SCHEMA_VERSION = 3  # schema 3: the decoder fields are decoder_identity()'s, so an
# endpoint sidecar records backend/model instead of the local model/compute/beam set.
# read_words does not gate on this number; it exists so a sidecar says what shape it has.


# Fields a words doc RECORDS for provenance but that do not invalidate it (#402, owner decision
# 2026-12-20). The initial prompt carries the glossary's names, so every acquire that learned a
# name changed it and sent the whole show back to the GPU (Death Note S01: 37 episodes). Name
# spellings are the glossary's and repair's job; re-transcribing a show is an explicit decision.
RECORDED_NOT_COMPARED = frozenset({"initial_prompt"})


def read_words(stem, rec=None, expect: dict | None = None):
    """The persisted word list, or None when it cannot be used -- never an exception.

    The doc is a store row (kind ``words``), not a file: P39 moved every per-episode internal
    artifact into the config-volume SQLite store. ``artifact_store.get_json`` returns None for
    both "absent" and "unparseable", which is exactly the fail-open behaviour a sidecar
    reader needs and what the old ``open()/json.load`` pair produced.

    Every unusable state is COUNTED rather than swallowed, because the failure mode this
    guards is silent: a sidecar that is never found looks exactly like an episode that
    simply needs transcribing, and would re-transcribe forever while reporting healthy.

    "expect"", when given, is generate.decoder_identity() -- what today's process would
    use to transcribe, and exactly what generate.write_words records (see
    generate._words_decoder_identity: the two sides must come from one definition, or a
    sidecar can fail the check of the process that wrote it). A stored field that IS RECORDED and DIFFERS invalidates the whole
    doc (words_config_mismatch): replaying it would serve a transcript decoded under
    different settings. A field the sidecar does not carry at all -- every schema-1
    file, or "model" written from an unset WHISPER_MODEL env as "" -- is UNKNOWN, not a
    mismatch (words_config_unknown), and the doc is still returned: the 366 live
    sidecars predate this check and must keep being served."""
    doc = artifact_store.get_json(stem, "words")
    if not isinstance(doc, dict):
        if rec:
            rec.count("words_missing")
        return None
    try:
        version = int(doc.get("transcribe_version"))
    except (TypeError, ValueError):
        version = None
    if version is None or version != TRANSCRIBE_VERSION:
        # A crash between transcription and stamping leaves a sidecar from the previous
        # transcribe tier. Serving it would replay an older decoder's transcript.
        if rec:
            rec.count("words_version_mismatch")
        return None
    if not doc.get("words"):
        if rec:
            rec.count("words_missing")
        return None
    if expect:
        mismatched = False
        unknown = False
        for field, want in expect.items():
            if field in RECORDED_NOT_COMPARED:
                continue
            got = doc.get(field)
            if got is None or got == "":
                unknown = True
            elif got != want:
                mismatched = True
        if unknown and rec:
            rec.count("words_config_unknown")
        if mismatched:
            if rec:
                rec.count("words_config_mismatch")
            return None
    if rec:
        rec.count("words_reused")
    return {**doc, "words": join_broken_words(doc["words"])}


def join_broken_words(words):
    """``words`` with the ones the transcription server cut in two joined again (see core.broken_words)."""
    from dubtitlerr.core import broken_words
    from dubtitlerr.glossary import glossary  # here, not at the top: core does not depend on glossary to load

    return broken_words.join(words, glossary.is_ordinary_word)


def read_conf(stem):
    """The episode's conf card list (store kind ``conf``), or None when unusable.

    fail-open contract: absent, unreadable and non-list all return None. Callers that must
    distinguish "no conf" from "bad conf" (timing_compare reports them apart) check for
    themselves with ``artifact_store.exists``.

    The document is the same JSON ARRAY generate.py has always written -- moving it into the
    store changed the location and the transport, never the shape.
    """
    doc = artifact_store.get_json(stem, "conf")
    return doc if isinstance(doc, list) else None


def write_conf(stem, rows):
    """Store the conf card list. Raises on a store failure, like the atomic file write did.

    Also writes the ``text-build`` marker: the TEXT_VERSION in force at the moment these
    cards were built. ``write_stamp`` records THAT version on delivery instead of the
    current constant, so a delivery that publishes an older build keeps reading text-stale
    and the bump's re-derive cannot be silently swallowed (issue #160: 206 episodes were
    delivered from pre-bump builds while their done-stamps claimed the new version).
    """
    artifact_store.put_json(stem, "conf", rows)
    artifact_store.put_json(stem, "text-build", {"text_version": TEXT_VERSION, "at": round(time.time(), 3)})


def mark_unpresented(stem):
    """Forget that this episode's layout and text tidy-ups ran: its working srt was just rewritten.

    The stored cards are the rough ones, so writing the srt from them undoes both passes. The
    sweeps at the start of a merge pass run before repair and stamp the episode, and neither
    stage can see from its own stamp that the file changed afterwards: presentation compares only
    the cards' build time, and restoration's fingerprint names a working srt that the signs merge
    then removes. Without this the rough cards were delivered (#450).
    """
    for kind in ("presentation", "restoration"):
        artifact_store.delete(stem, kind)


_PROCESS_BOOT_ID = uuid.uuid4().hex


def boot_id():
    """Changes on every container start. container_run.sh exports DT_CONTAINER_BOOT_ID once at start, so a review server that
    crashed and was restarted by the supervisor keeps the id; a server started by hand falls back to an id of its own process."""
    return os.environ.get("DT_CONTAINER_BOOT_ID") or _PROCESS_BOOT_ID


def stop_requested():
    """True once the soft-stop flag file exists (container_run.sh touches $STOP_FLAG on
    SIGTERM). Callers check it BEFORE starting a unit of work, never inside one. With
    STOP_FLAG unset (manual runs, tests) nothing ever stops."""
    flag = os.environ.get("STOP_FLAG")
    return bool(flag) and os.path.exists(flag)


_PAUSED_LOGGED: set = set()


def wait_while_paused():
    """The pause boundary for Python stages (glossary verify's per-term loop).

    Returns True when the stage may start its next unit, False when the soft stop arrived
    while holding. A MISSING state file means no app boot created one (a stage run directly,
    or a test), so processing continues exactly as today; container_run.sh materialises
    ``paused`` before starting any loop, which is where the application's default lives.
    A corrupt file reads as paused and holds.

    Called BETWEEN units, never inside one: the term in flight completes, then the worker
    holds here. Each state logs once per process so a paused verification does not print a
    line per term.
    """
    from dubtitlerr.core import processing_state

    poll = float(os.environ.get("PROCESSING_POLL_INTERVAL", "15") or 15)
    while not stop_requested():
        info = processing_state.read()
        if info.get("missing"):
            # No file: a direct stage invocation keeps today's behaviour, but the container
            # exports PROCESSING_BOOT_DEFAULT=paused, so a file deleted underneath a running
            # app still holds instead of silently starting work.
            return (os.environ.get("PROCESSING_BOOT_DEFAULT") or "running") != "paused"
        if info.get("state") == "running":
            return True
        state = str(info.get("state") or "paused")
        if state not in _PAUSED_LOGGED:
            _PAUSED_LOGGED.add(state)
            log(f"processing {state} — holding")
        time.sleep(max(0.01, poll))
    return False


def decoder_stamp_identity() -> dict:
    """The decoder identity a stamp records: ``{"asr_backend", "asr_model"}``.

    Two fields, not one. The endpoint backend decodes with ``ASR_MODEL`` and the local one
    with ``WHISPER_MODEL`` -- different variables, whose defaults are not even in the same
    namespace (``openai/whisper-1`` is a name the hosted API routes, ``large-v3-turbo`` is a
    file in the image) -- so the backend decides which variable to read. Recording the
    backend as well also keeps a local <-> endpoint switch visible when the model name is
    spelled identically on both sides, which is a real configuration (a llama-swap server
    fronting the same weights).

    The defaults duplicate generate.py's, because common is the stdlib-only shared surface
    and cannot import the pipeline. test_common_and_generate_agree_on_the_decoder_identity
    pins the two together on an empty environment.

    Read at CALL time, not import time, so a sweep with a per-show or per-request override
    stamps what that run actually decoded with."""
    backend = (os.environ.get("ASR_BACKEND") or "local").strip().lower()
    if backend == "endpoint":
        model = (os.environ.get("ASR_MODEL") or builtin_asr.MODEL).strip()
    else:
        model = (os.environ.get("WHISPER_MODEL") or "large-v3-turbo").strip()
    return {"asr_backend": backend, "asr_model": model}


# The repair stage's default model, HERE because that stage's identity has to be readable from
# two processes: repair.py writes it into its summary, generate.py compares it when a request
# asks "did the stage I just switched to actually run?". repair.py sources its own default from
# this constant rather than repeating the literal, so the two cannot drift.
REPAIR_DEFAULT_MODEL = "qwen3-4b-instruct"


def repair_stamp_identity() -> dict:
    """The repair identity an episode's ``repair-summary`` records: ``{"model", "model_secondary"}``.

    Same shape and same keys the summary has carried since it existed, so a comparison is a
    dict comparison and nothing downstream (review_status, the review UI) had to move.

    WHY IT EXISTS. The repair stage is the only TEXT-tier stage that calls a model, and no
    tier version can see a model change: TEXT_VERSION describes what the CODE did to the
    output. So switching a stage's Connection to another model leaves every delivered episode
    reading current in every gate -- the stamp, the merge pass's ``delivered()``, the version
    census -- and a request that expects to exercise the new model reports a full text rebuild
    with the stage in question never re-run. Measured 2026-11-24 on Chainsaw Man S01: five
    forced requests finished green, ``rebuilt=12`` each, while all twelve repair summaries
    still named the previous model.

    Read at CALL time, not import time, so the value compared is the one the settings exporter
    put into THIS process's environment (the catalog scopes REPAIR_MODEL to gen+merge, so both
    the reporter and the stage see the same stored Connection)."""
    model = (os.environ.get("REPAIR_MODEL") or REPAIR_DEFAULT_MODEL).strip()
    return {
        "model": model,
        # Empty means unset: the settings exporter writes REPAIR_MODEL_SECONDARY= when no
        # Connection names a second model, and repair reads empty as "same as model".
        "model_secondary": (os.environ.get("REPAIR_MODEL_SECONDARY") or "").strip() or model,
    }


def _stamp_stem(path: str) -> str:
    """The store key for a stamp path: the caller's path minus ``STAMP_SUFFIX``.

    Every caller passes ``<stem><STAMP_SUFFIX>`` and keeps doing so, so this function is
    the single place that knows the stamp is no longer a file beside the media. A bare
    stem is accepted unchanged, which keeps ``read_stamp`` usable from tools that already
    hold one.
    """
    return path[: -len(STAMP_SUFFIX)] if path.endswith(STAMP_SUFFIX) else path


def write_stamp(path: str, video: str, stages: dict | None = None, mode: str | None = None, output: dict | None = None) -> None:
    """Write the ``done`` artifact recording the delivered file's size+mtime
    and the tier versions that produced it (stamp_valid rejects a stamp behind either
    tier, so a version bump marks every prior-version file stale).

    It also records the DECODER IDENTITY (``asr_backend`` + ``asr_model``, see
    decoder_stamp_identity), because the tier versions cannot see a model change: the
    library moved onto whisper-large-v3-subs with no code change and left every earlier
    episode reading transcribe-fresh. Unlike ``stages``, this key is LOAD-BEARING --
    stale_tiers compares it -- and a stamp WITHOUT it reads stale, which is the intended
    one-off migration for the pre-model population.

    ``mode`` records HOW the subtitle was delivered: "mux" (embedded track) or "sidecar"
    (external file beside the video, video untouched). Omitted entirely when the caller
    does not name one, and a missing key reads as "mux" -- every stamp written before
    OUTPUT_MODE existed meant an embedded track, so old stamps keep their meaning.
    Mux mode ignores a sidecar stamp (and sidecar mode a mux stamp), which is what lets an
    operator switch OUTPUT_MODE without either delivery reading as done forever.

    ``stages`` optionally records WHICH stages actually ran, e.g.
    ``{"repair": False, "signs_merge": True, "punctuation": True}``. The stamp used to say
    an episode was done without saying what "done" meant: merge_pass.sh has no ``set -e``
    and checks no exit status, so a stage that died still reached mux and still stamped, and
    "repair never ran" was indistinguishable from "repair ran and found nothing".

    ADDITIVE AND OPTIONAL, and stamp_valid ignores it. That is the whole constraint: if an
    older stamp stopped validating, every episode in the library would read as unprocessed
    and be fully re-transcribed -- roughly 12 GPU-hours to add a bookkeeping field. Omitted
    entirely when the caller does not know, rather than guessed.

    Issue #160: ``text_version`` records the version of the BUILD this delivery publishes,
    never the code's current constant. The text stage writes a ``text-build`` marker with
    the version in force when the cards were built (write_conf); reading it back here means
    a delivery that republishes older cards keeps reading text-stale, so the version bump's
    re-derive cannot be silently swallowed (206 episodes once read "current" this way while
    their cards predated the fix). A missing marker -- every build before this marker
    existed -- keeps the old behaviour."""
    build_text_version = TEXT_VERSION
    try:
        _tb = _store.get_json(_stamp_stem(path), "text-build")
        if isinstance(_tb, dict) and isinstance(_tb.get("text_version"), int):
            build_text_version = _tb["text_version"]
    except Exception:  # noqa: BLE001, S110 - a missing/unreadable marker must never block a delivery
        pass
    st = os.stat(video)
    doc = {
        "size": st.st_size,
        "mtime": st.st_mtime,
        "muxed": True,
        # "version" is written for backward compatibility ONLY: an older build of this
        # pipeline, and scripts/migrate_write_v1_stamps.py, read it. A stamp without it
        # reads to them as pre-versioning (GRANDFATHER_VERSION) and therefore stale,
        # which would re-transcribe the library. TEXT_VERSION is the right value: it is
        # the version of the OUTPUT, which is what those readers are asking about.
        "version": build_text_version,
        "transcribe_version": TRANSCRIBE_VERSION,
        "text_version": build_text_version,
        # Which decoder produced this output. Compared by stale_tiers, and additive for
        # every reader that predates it -- neither a version nor a stages-style hint.
        **decoder_stamp_identity(),
    }
    if mode:
        doc["mode"] = mode
    if stages:
        doc["stages"] = stages
    if output:
        # Sidecar deliveries record which file they published and its size+sha256, so a
        # later suffix change cannot let this stamp authorize overwriting a different path.
        doc["output"] = output
    # The idempotency stamp is an internal artifact, not a delivery file: the media tree
    # carries the video and its subtitles only. `stamp_valid` still answers "does this
    # describe THIS file?" from the recorded size+mtime.
    _store.put_json(_stamp_stem(path), "done", doc)


def read_stamp(path: str) -> dict | None:
    """The stored ``done`` artifact for a stamp path, or None when absent/corrupt."""
    try:
        return _store.get_json(_stamp_stem(path), "done")
    except Exception:  # noqa: BLE001
        # Same fail-open contract as the old file reader: an unreadable stamp is a
        # missing stamp, so callers treat the episode as not-done rather than crashing.
        return None


def _tier_version(stamp: dict, key: str) -> int | None:
    """One tier's version out of a stamp, falling back to the legacy single "version"
    key for the 813 stamps written before tiers existed. ``None`` for a value that
    cannot be read as an integer -- callers treat that as stale, never as an exception,
    because this runs outside mux's try/except and one bad sidecar must not abort a
    whole sweep."""
    raw = stamp.get(key, stamp.get("version", GRANDFATHER_VERSION))
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def stale_tiers(stamp: dict | None, video: str) -> set[str]:
    """Which of {"transcribe", "text"} this stamp is behind on, empty when it is current.

    A missing stamp, an unmuxed one, or one describing a DIFFERENT file (size+mtime)
    is stale in both tiers: there is nothing to reuse. Otherwise each tier is compared
    independently, so a TEXT_VERSION bump costs CPU minutes instead of GPU hours, and the
    recorded DECODER IDENTITY is compared against today's (see the P12 note above
    TRANSCRIBE_VERSION) -- a different model, or none recorded, is stale in both tiers.

    Assumes size+mtime is a reliable proxy for content: a same-size, same-mtime
    replacement of the source video is treated as the unchanged file it appears to be.
    This is an accepted default, not upgraded to a content hash (owner decision,
    confirmed at sprint 010 open)."""
    if not stamp or not stamp.get("muxed") or not _stamp_matches_file(stamp, video):
        return {"transcribe", "text"}
    stale = set()
    tv = _tier_version(stamp, "transcribe_version")
    if tv is None or tv < TRANSCRIBE_VERSION:
        stale.add("transcribe")
        stale.add("text")  # new words invalidate everything derived from them
    # The decoder itself, which no tier version can express (see the P12 note above
    # TRANSCRIBE_VERSION). A recorded identity that DIFFERS from today's -- or one this
    # stamp does not carry at all -- is a transcribe-tier change: the words came from other
    # weights, so the text on top of them is stale too.
    #
    # Missing means STALE, deliberately. Every stamp written before P12 lacks both keys,
    # and treating that as "unknown, assume fine" would leave exactly the gap this exists to
    # close (200 episodes decoded by a previous model, reading fresh). The cost is a one-off
    # redo of that population, and it is bounded by gen_loop.sh walking the watch queue --
    # not by a library walk -- so it arrives a watched show at a time.
    cur = decoder_stamp_identity()
    if (stamp.get("asr_backend"), stamp.get("asr_model")) != (cur["asr_backend"], cur["asr_model"]):
        stale.add("transcribe")
        stale.add("text")
    xv = _tier_version(stamp, "text_version")
    if xv is None or xv < TEXT_VERSION:
        stale.add("text")
    return stale


def _stamp_matches_file(stamp: dict, video: str) -> bool:
    """True if the stamp describes THIS exact file (size + mtime), ignoring version."""
    try:
        st = os.stat(video)
    except OSError:
        return False
    return stamp.get("size") == st.st_size and abs(stamp.get("mtime", 0) - st.st_mtime) < 1.0


def stamp_valid(stamp: dict | None, video: str) -> bool:
    """True if the stamp matches the current file (size+mtime) AND is current in BOTH
    tiers AND was produced by today's decoder — i.e. still delivered, not replaced, and not
    stale output. Unchanged in meaning and signature, so no caller had to move when the
    single version became two."""
    return not stale_tiers(stamp, video)


def stamp_mode(stamp: dict | None) -> str:
    """How a stamped episode was delivered: "mux" (embedded track) or "sidecar".

    A missing/blank key reads as "mux": every stamp written before OUTPUT_MODE existed
    meant an embedded track. Never raises on a malformed stamp -- the value is compared,
    not trusted."""
    return ((stamp or {}).get("mode") or "mux").strip().lower()


# Stage-status records ------------------------------------------------------------
#
# Every pipeline stage writes its outcome to one ``stages`` artifact per episode in the
# central store (P39; it used to be a ``.dubtitles.stages.json`` sidecar beside the media):
#   {"repair": {"outcome": "ok", "detail": "..."}, "signs": {...}, "mux": {...}}
# Outcomes are restricted to STAGE_OUTCOMES so downstream consumers can branch
# deterministically. A stage writes its record immediately on return (success or
# failure) — no batching, no end-of-run flush. A run that dies mid-stage leaves a
# "crashed" record via merge_pass.sh, so the next sweep sees exactly where it stopped.
#
# The "passed" set for failed_stage() is intentionally narrow: only "ok" and the two
# skip codes ("no-reference" — repair had no fansub anchor; "no-video" — no media file)
# are non-failures. Everything else (llm-empty, backend-unreachable, extract-error,
# build-error, timeout, crashed, unwritable, refused) is a genuine failure that blocks mux.
# "refused" is repair declining to overwrite already-shipped repairs: the srt on disk is raw
# ASR, so it must never be muxed. "stopped" is repair honouring a soft stop mid-episode: the srt
# was left unrewritten, so the episode is held back (no assemble, no mux) and retried next pass.
# Records are never reset on their own; merge_pass.sh calls clear_stage() before it re-runs a stage
# so a stale record cannot stand in for a new one.
STAGES_SUFFIX = ".dubtitles.stages.json"
STAGE_ORDER = ("repair", "signs", "mux")

STAGE_OUTCOMES = (
    "ok",
    "no-reference",
    "llm-empty",
    "backend-unreachable",
    "extract-error",
    "build-error",
    "no-video",
    "timeout",
    "crashed",
    "unwritable",
    "refused",
    "stopped",
    "english-original",
    "probe-failed",
)

# "no-reference" is LEGACY: nothing writes it any more (repair's refusal is "refused"), but
# records from older runs still sit on disk and must keep reading as passed.
# "probe-failed" is the English-original gate's fail-closed answer (#307): ffprobe could not
# establish the original language, so the episode is held back this pass and retried later.
# Deliberately NOT passed -- the record keeps the episode visibly stuck (and mux blocked)
# until a later probe succeeds and rewrites the row, instead of silently processing it.
_PASSED_OUTCOMES = {"ok", "no-reference", "no-video", "english-original"}


def _read_stages_doc(stem: str) -> dict:
    # Fail open exactly like the old file reader: a store that cannot be read (or a
    # payload that is not an object) is "no records", never an exception at a call site
    # that is only asking whether a stage ran.
    try:
        data = _store.get_json(stem, "stages")
    except Exception:  # noqa: BLE001
        return {}
    return data if isinstance(data, dict) else {}


class StageStoreUnreadable(RuntimeError):
    """The episode's ``stages`` artifact exists but cannot be read as a stage document.

    Readers fail open (``read_stages``/``failed_stage``: they only ask whether a stage ran).
    Writers must NOT, and that is the whole reason this class exists. ``write_stage`` is a
    read-modify-write: with a fail-open read it would see ``{}`` and rewrite the row with one
    stage, silently dropping the siblings -- and ``failed_stage`` would then report the
    episode clean, so mux could embed a subtitle that a ``repair: refused`` record exists to
    hold back. Measured before the fix: ``{repair: refused, signs: ok}`` + one ``mux: ok``
    write -> ``{mux: ok}`` -> ``failed_stage()`` is None. Losing a stage writer's own record
    is a fault worth reporting; losing its siblings is a gate bypass.
    """


def write_stage(stem: str, stage: str, outcome: str, detail: str = "") -> None:
    """Write/replace one stage's record in the episode's ``stages`` artifact.

    Existing stages are preserved so the full history of the episode is always available;
    the store's read-modify-write is one transaction, so a reader never sees a partial doc.
    Raises ``StageStoreUnreadable`` rather than replacing a record this cannot read -- a
    writer that fails open drops its siblings and un-blocks a stage that was held back.
    """
    if outcome not in STAGE_OUTCOMES:
        raise ValueError(f"unknown outcome {outcome!r} for stage {stage!r}")

    def _set(data):
        data = {} if data is None else data
        if not isinstance(data, dict):
            raise ValueError(f"the stages artifact for {stem} is a {type(data).__name__}, not an object")
        data[stage] = {"outcome": outcome, "at": time.time()}
        if detail:
            data[stage]["detail"] = detail
        return data

    try:
        _store.update_json(stem, "stages", _set)
    except (ValueError, OSError) as e:
        raise StageStoreUnreadable(f"the stages artifact for {stem} could not be updated ({e})") from e


def read_stages(stem: str) -> dict:
    """Read the stage-status records, returning {} if missing or unreadable."""
    return _read_stages_doc(stem)


def clear_stage(stem: str, *stages: str) -> None:
    """Remove these stages' records from the episode's ``stages`` artifact.

    A no-op when the record or a key is missing; never creates one. The row is deleted
    once its last stage is cleared, so an empty record cannot outlive its content. An
    unreadable row is left untouched (deleting what cannot be read is the same data loss as
    clobbering it), and raises ``StageStoreUnreadable`` so the caller knows it did nothing.
    """

    def _clear(data):
        if data is None:
            return _store.UNCHANGED
        if not isinstance(data, dict):
            raise ValueError(f"the stages artifact for {stem} is a {type(data).__name__}, not an object")
        if not any(st in data for st in stages):
            return _store.UNCHANGED
        for st in stages:
            data.pop(st, None)
        return data or None

    try:
        _store.update_json(stem, "stages", _clear)
    except (ValueError, OSError) as e:
        raise StageStoreUnreadable(f"the stages artifact for {stem} could not be read ({e})") from e


def failed_stage(stem: str, only=None) -> str | None:
    """First stage whose outcome is not in _PASSED_OUTCOMES, or None if all pass.

    Stages are read in pipeline order (STAGE_ORDER: repair -> signs -> mux), then any
    other keys, so the first failure wins deterministically whatever order the sidecar was
    written in. `only` (an iterable of stage names) limits the check to those stages."""
    recs = read_stages(stem)
    order = [st for st in STAGE_ORDER if st in recs] + [st for st in recs if st not in STAGE_ORDER]
    if only is not None:
        only = set(only)
        order = [st for st in order if st in only]
    for stage in order:
        if recs[stage].get("outcome") not in _PASSED_OUTCOMES:
            return stage
    return None


def stale_version_stamp(stamp: dict | None, video: str) -> bool:
    """True if the stamp is OUR stamp for exactly this file (muxed, size+mtime match) but
    records an older version in either tier.

    That state means the video IS our own output from a superseded pipeline — and
    therefore that any ``.eng.dubtitles.*`` sidecar sitting next to it is that same old
    run's leftover (mux removes sidecars on success, so one surviving here means the mux
    was interrupted after stamping). Those sidecars must NOT be treated as new work: the
    sidecar-existence skips in generate.py would otherwise block the re-transcribe while
    mux happily re-embedded the OLD subtitle and stamped it current — a version bump that
    silently no-ops on exactly the files it was meant to fix."""
    if not stamp or not stamp.get("muxed") or not _stamp_matches_file(stamp, video):
        return False
    return bool(stale_tiers(stamp, video))


# What an unset OUTPUT_MODE means. Unrelated to stamp_mode's fallback: a stamp with no mode was
# written before the setting existed, and those deliveries were all embedded tracks.
DEFAULT_OUTPUT_MODE = "sidecar"


def output_mode() -> str:
    """The running OUTPUT_MODE, read the way ``mux.OUTPUT_MODE`` reads it."""
    return (os.environ.get("OUTPUT_MODE") or DEFAULT_OUTPUT_MODE).strip().lower()


def legacy_work_source(stem: str, video: str, mode: str | None = None) -> str | None:
    """The house-named subtitle that :func:`adopt_legacy_work` would copy, or None (#429).

    Before #429 the pipeline built its subtitle at the delivered name, so an episode in
    flight at the upgrade -- awaiting assembly, parked by the gate, held for review, or
    reopened by a tool that dropped its stamp -- has its only working copy at that name.
    It is adopted when there is no working file yet and the episode is not delivered for
    ``mode``. A stale-VERSION stamp is not adopted: that file is last version's output and
    the episode regenerates, exactly as before.
    """
    if names.work_files(stem):
        return None
    stamp = read_stamp(stem + STAMP_SUFFIX)
    if stamp_valid(stamp, video) and stamp_mode(stamp) == (mode or output_mode()):
        return None
    if stale_version_stamp(stamp, video):
        return None
    for house in names.HOUSE_SUFFIXES:
        if os.path.exists(stem + house):
            return stem + house
    return None


def adopt_legacy_work(stem: str, video: str, mode: str | None = None) -> str | None:
    """Copy a legacy house-named working subtitle to its ``.work`` name; return the new path.

    A COPY, never a move: the house file may be what viewers are watching (a delivered
    episode whose stamp was dropped), and publish replaces it in one swap. Best effort:
    an unreadable source or a failed write leaves things as they were and returns None.
    """
    src = legacy_work_source(stem, video, mode)
    if src is None:
        return None
    dest = src + names.WORK_EXT
    try:
        with open(src, "rb") as f:
            data = f.read()
        atomic_write_bytes(dest, data, mode=MODE_KEEP)
    except OSError:
        return None
    return dest


def claim_episode(video, inherited=None):
    """Claim the same video inode as merge_pass.sh, even across config directories.

    Return an owned read-only descriptor, or None if the episode must be deferred.
    Closing the descriptor (including on process death) releases the advisory lock.
    """
    fd = None
    try:
        if inherited is not None:
            try:
                if os.path.samestat(os.fstat(inherited), os.stat(video)):
                    fd = os.dup(inherited)
            except OSError:
                pass  # standalone mux, without merge_pass.sh's descriptor
        if fd is None:
            fd = os.open(video, os.O_RDONLY | os.O_NONBLOCK)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if os.path.samestat(os.fstat(fd), os.stat(video)):
            return fd
        log("  video replaced during claim, deferring", os.path.basename(video))
    except BlockingIOError:
        log("  episode busy, deferring", os.path.basename(video))
    except OSError as exc:
        log("  cannot claim episode, deferring", os.path.basename(video), exc)
    if fd is not None:
        os.close(fd)
    return None


def claimed_sweep(stems, report, dry_run):
    """Hold each available video through its maintenance pass, including the style rewrite."""
    for stem in stems:
        if dry_run:
            yield stem
            continue
        video = find_video(stem)
        fd = claim_episode(video) if video else None
        if video and fd is None:
            report["skipped"] += 1
            continue
        try:
            if artifact_store.exists(stem, "sidecar-pending"):
                report["skipped"] += 1
                continue
            yield stem
        finally:
            if fd is not None:
                os.close(fd)


def find_video(stem):
    """The stem's episode video (``VIDEO_EXTS``), the extension matched case-insensitively.

    A library can hold ``ep01.MKV`` (hand-remuxed releases do); the old exact-suffix probe
    never found it, so mux's English-original gate skipped the probe entirely and processed
    the episode (#307). The lowercase spellings are tried first (one stat each, and the
    ``.mkv`` > ``.mp4`` > ``.m4v`` priority preserved); only then is the directory scanned
    once for any-case spellings, keeping the same extension priority.
    """
    for e in VIDEO_EXTS:
        if os.path.exists(stem + e):
            return stem + e
    base = os.path.basename(stem)
    parent = os.path.dirname(stem) or "."
    try:
        names = sorted(os.listdir(parent))
    except OSError:
        return None
    found = {}
    for name in names:
        name_stem, ext = os.path.splitext(name)
        if name_stem == base and ext.lower() in VIDEO_EXTS:
            found.setdefault(ext.lower(), os.path.join(parent, name))
    for e in VIDEO_EXTS:
        if e in found:
            return found[e]
    return None


def stream_title(st: dict) -> str:
    """An ffprobe stream's title tag, normalized (missing/null tags -> "")."""
    return ((st.get("tags") or {}).get("title", "") or "").strip()


def is_our_track(name: str | None) -> bool:
    """True if a track name marks it as OUR generated dubtitle. One predicate for both
    shapes the pipeline sees — ffprobe's ``tags.title`` (via stream_title) and mkvmerge's
    ``properties.track_name`` — so the "is this ours?" test can't drift between the stage
    that EXCLUDES the track from context and the stage that DROPS it at mux. A drift there
    is silent: exclude-but-keep yields a duplicate track, keep-but-drop loses the fansub."""
    return (name or "").strip() in (TRACK_NAME, *LEGACY_TRACK_NAMES)


def eng_sub_streams(video, sub_langs):
    """Indices of ASS/SSA subtitle streams in an accepted language, EXCLUDING our own
    previously-muxed dubtitle (title == TRACK_NAME). ``sub_langs`` is a set of lowercased
    language codes (each consumer keeps its own SUB_LANGS env-derived set — not unified
    here, since the two current callers already read the same env var to the same default
    and there's no behavior change from passing it explicitly).

    The exclusion lives here because this is the single chokepoint for every stage that
    reads an embedded sub as CONTEXT (repair.py's semantic reference, timing_compare's
    timing reference, dub_signs_merge's signs/songs source) — our old dubtitle is
    codec=ass/language=eng and would otherwise be picked up as if it were the fansub,
    so a regeneration would repair/align/mine against last version's own mistakes.
    There is deliberately NO fallback: an episode whose only English sub is our old
    dubtitle yields [] and the pipeline runs reference-free."""
    return [idx for idx, _title in eng_sub_tracks(video, sub_langs)]


# Plain-text subtitle codecs. Only the signs planner reads them, and only a track that names
# itself as the signs/forced track on a release with no ASS at all (#414).
TEXT_SUB_CODECS = ("subrip", "srt", "webvtt", "mov_text", "text")


def _probe_sub_tracks(video, sub_langs, codecs=("ass", "ssa")):
    """``(index, title, language)`` for each usable stream of ``codecs`` (ASS/SSA by default) in ``sub_langs``.

    The shared probe behind eng_sub_tracks() and the signs planner. Only the planner needs
    the language, but all of them must apply the same is_our_track() exclusion, so the
    filtering lives in one place.
    """
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "s",
                "-show_entries",
                "stream=index,codec_name:stream_tags=language,title",
                "-of",
                "json",
                video,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=90,
        )
        streams = json.loads(r.stdout).get("streams", [])
    except Exception as e:  # noqa: BLE001
        log("ffprobe failed:", video, e)
        return []
    out = []
    for st in streams:
        if st.get("codec_name") not in codecs:
            continue
        if is_our_track(stream_title(st)):  # our own old output — never context
            continue
        lang = ((st.get("tags") or {}).get("language", "") or "").lower()
        if lang in sub_langs:
            out.append((st["index"], stream_title(st), lang))
    return out


def eng_sub_tracks(video, sub_langs):
    """``(index, title)`` for each usable text subtitle stream in ``sub_langs`` -- the shared
    probe behind eng_sub_streams() and the signs planner."""
    return [(idx, title) for idx, title, _lang in _probe_sub_tracks(video, sub_langs)]


# A track whose title says it carries the signs/songs. Covers the spellings actually
# present in the library: "Signs & Songs", "S&S", "Signs/Songs", "English[Signs]",
# "Songs + Signs", "Signs and Songs(Hydes)". "Forced" counts too — a forced track is
# signs plus foreign-dialogue captions, and releases that ship ['Forced', ''] mean it
# as the signs track. Deliberately NOT "karaoke": "Karaoke / English / ASS / FLE" is a
# single mixed dialogue+karaoke track, not a signs-only one.
SIGNS_TITLE = re.compile(r"\bs\s*&\s*s\b|sign|\bforced\b|songs?\b", re.I)

# The same problem one level down: a dialogue TRACK still carries signs, previews, in-game
# UI and song lyrics, each under its own ASS style. Measured on Sword Art Online E01's
# Coalgirls script -- 655 events, only 322 of them dialogue:
#
#     SAO1 321 · Prev2 129 · Prev1 31 · msg 81 · Signs 68 · SAO-rom 13 · SAO-eng 11 · SAO2 1
#
# Mined whole, that admitted 607 glossary "names": `Incident` out of a headline ("Online
# Game Incident Claims Numerous Victims"), `Remaining` out of a song lyric. Title-cased
# furniture read as a cast list.
#
# Style names are a fansub CONVENTION, not a standard, so this is a heuristic and is written
# as one. Conservative by design -- an unrecognised style counts as dialogue, because a miss
# costs a real name while a false positive costs only noise the count floor may catch anyway.
# `eng` is deliberately absent: it names the English half of a rom/eng lyric pair here, and
# just as often names the dialogue track itself.
NON_DIALOGUE_STYLE = re.compile(
    r"sign|song|karaoke|lyric|caption|title|credit|insert|typeset|"
    r"prev|next|msg|message|note|news|menu|screen|staff|opening|ending|romaji|\brom\b",
    re.I,
)


def _signs_plan(video, sub_langs, skip=frozenset()):
    """``(stream_indices, dedicated, text)`` for the signs/songs merge. Tracks in ``skip`` do not exist for it.

    Releases routinely ship the SAME signs typeset into several English tracks — a full
    dialogue track, a signs/songs track, sometimes a CC track (39 of this library's 79
    releases have more than one). Merging all of them renders every sign two or three
    times, a few pixels apart. So when any in-scope track names itself as the signs track,
    that one is the release's own curated signs list and the only one we read; if several
    do (rival groups' typesetting of the same signs), the first wins.

    ``zxx`` ("no linguistic content") is the standard tag for a curated signs/songs track
    and is deliberately outside SUB_LANGS — it carries no dialogue, so it must never feed
    dialogue_intervals() or a repair reference. It is, however, exactly what the signs
    merge wants: when no in-scope track names itself as signs, a ``zxx`` track that does is
    the release's curated list (Dororo and JJK ship theirs this way). Never accept another
    real language (spa/ger) in the fallback: those are translations, not this release's
    English typesetting.

    Releases that name nothing usefully fall back to the historic behaviour — every
    in-scope track, classified per event by keep_event() — which is how a single mixed
    dialogue+signs track has always been handled. A track whose title marks it as dub captions
    (Dub, Dubtitle, SDH, CC) is left out of that fallback: dub captions are scoring-only (#479).

    A release with NO ASS track at all (streaming rips ship SubRip/WebVTT) used to yield
    nothing, so its signs never reached the dubtitle track (#414). There, a text track that
    names itself as the signs/forced track is the curated list, read whole (``text`` is True
    so the merge can lift its unplaced lines clear of the dialogue). A text DIALOGUE track is
    never read: plain text carries no style to tell its signs from its dialogue.

    Last, a picture-based (PGS) track that names itself as signs, read by picture_subs (#454).
    """
    langs = set(sub_langs) | {"zxx"}
    tracks = [t for t in _probe_sub_tracks(video, langs) if t[0] not in skip]
    in_scope = [(idx, title) for idx, title, lang in tracks if lang in sub_langs]
    named = [idx for idx, title in in_scope if SIGNS_TITLE.search(title or "")]
    if named:
        return [named[0]], True, False
    zxx_named = [idx for idx, title, lang in tracks if lang == "zxx" and SIGNS_TITLE.search(title or "")]
    if zxx_named:
        return [zxx_named[0]], True, False
    if not tracks:
        text_named = [
            idx
            for idx, title, _lang in _probe_sub_tracks(video, langs, TEXT_SUB_CODECS)
            if idx not in skip and SIGNS_TITLE.search(title or "")
        ]
        if text_named:
            return [text_named[0]], True, True
    from dubtitlerr.core import reftracks  # reftracks imports this module

    mixed = [idx for idx, title in in_scope if not reftracks.dub_like_title(title)]
    if not mixed:
        from dubtitlerr.core import picture_subs  # imports this module

        pictures = picture_subs.signs_track(video)
        if pictures is not None:
            return [pictures], True, True
    return mixed, False, False


def signs_sub_streams(video, sub_langs):
    """Stream indices to lift signs/songs from. See _signs_plan() for the selection."""
    return _signs_plan(video, sub_langs)[0]


def signs_track_dedicated(video, sub_langs) -> bool:
    """True when signs_sub_streams() would return a track that NAMES itself as the signs
    track, False when it falls back to scanning every track per event.

    The two cases want different handling one level down: a curated signs track holds
    signs and songs only, while the fallback reads the release's dialogue track too, where
    a bare ``\\an8`` is far more often a line of dialogue moved clear of a sign than a sign
    (see dub_signs_merge.keep_event). A failed probe reads as False -- the stricter side.
    """
    return _signs_plan(video, sub_langs)[1]


def signs_plan_without(video, sub_langs, skip):
    """The whole plan with the tracks in ``skip`` left out: a track called "Signs" that turned out to be captions (#611)."""
    return _signs_plan(video, sub_langs, skip)


def signs_track_is_text(video, sub_langs) -> bool:
    """True when the signs source is a plain-text signs/forced track (#414): its lines carry no
    style, so the merge places any line without a position at the top, clear of the dialogue."""
    return _signs_plan(video, sub_langs)[2]


def extract_sub(video, idx, out):
    subprocess.run(
        ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", video, "-map", f"0:{idx}", "-c:s", "copy", out],
        capture_output=True,
        stdin=subprocess.DEVNULL,
        timeout=180,
    )
    if not (os.path.exists(out) and os.path.getsize(out) > 0):
        subprocess.run(
            ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", video, "-map", f"0:{idx}", out],
            capture_output=True,
            stdin=subprocess.DEVNULL,
            timeout=180,
        )
    if os.path.exists(out) and os.path.getsize(out) > 0:
        return True
    from dubtitlerr.core import picture_subs  # imports this module

    return picture_subs.save(video, idx, out)


def is_dialogue_event(ev: "pysubs2.SSAEvent", txt: str | None = None) -> bool:
    """True if a pysubs2 event is a *plain dialogue* line -- not a comment, not a
    positioned/animated sign, not karaoke, and not on an excluded (sign/song/karaoke/etc.)
    style -- and has non-empty rendered text. This is the exact predicate T1 hoisted out of
    repair.py's pre-refactor dialogue_intervals(); reused by dialogue_intervals(),
    and the pure dialogue_density_score() scorer below.

    ``txt``, if given, is the caller's already-computed ``ev.plaintext.strip()`` -- lets a
    caller that also needs the stripped text (dialogue_intervals) avoid recomputing it here.
    Default (None) computes it internally, so every other call site is unaffected."""
    if ev.is_comment:
        return False
    t = ev.text
    if KARAOKE.search(t) or POSITIONED.search(t):  # sign/song, not dialogue
        return False
    style = ev.style or ""
    if DIALOGUE_EXCLUDE_STYLE.search(style) or DROP_STYLE.search(style) or SONG_FAMILY_STYLE.search(style):
        return False
    return bool(txt if txt is not None else ev.plaintext.strip())


def _load_stream_events(video, idx):
    """Extract subtitle stream ``idx`` to a scratch .ass and return its pysubs2 events, or
    ``[]`` on any extraction/parse failure (never raises) -- matches the original
    repair.dialogue_intervals try/except-and-skip behavior exactly."""
    with tempfile.TemporaryDirectory() as td:
        ex = os.path.join(td, "s.ass")
        if not extract_sub(video, idx, ex):
            return []
        try:
            return pysubs2.load(ex).events
        except Exception:  # noqa: BLE001
            return []


def dialogue_intervals(video, stream_indices=None):
    """Embedded DIALOGUE lines (the translation track) as (start_s, end_s, text), sorted.

    ``stream_indices=None`` (default) reproduces the exact pre-hoist repair.py behavior:
    every English subtitle stream (``eng_sub_streams(video, SUB_LANGS)``) is scanned and
    the results merged/sorted together. Pass an explicit iterable of stream indices to
    score/scan just those streams (e.g. one candidate track at a time, for per-track
    density scoring) -- the byte-identical default path is what repair.py's live callers
    (``process``/``overlap_ref``) depend on."""
    indices = eng_sub_streams(video, SUB_LANGS) if stream_indices is None else stream_indices
    ivals = []
    for idx in indices:
        for ev in _load_stream_events(video, idx):
            txt = ev.plaintext.strip()
            if is_dialogue_event(ev, txt):
                ivals.append((ev.start / 1000.0, ev.end / 1000.0, txt))
    ivals.sort()
    return ivals


def dialogue_density_score(events: list) -> tuple:
    """Pure scorer over a pre-loaded list of pysubs2.SSAEvent (no I/O): returns
    ``(dialogue_cue_count, plain_event_share)`` where ``dialogue_cue_count`` is the number
    of plain-dialogue events (is_dialogue_event) and ``plain_event_share`` is that count
    divided by the number of non-comment events on the track -- i.e. how much of the track
    is dialogue versus signs/karaoke/songs. ``(0, 0.0)`` for an empty or all-comment track."""
    non_comment = [ev for ev in events if not ev.is_comment]
    if not non_comment:
        return (0, 0.0)
    dialogue_count = sum(1 for ev in non_comment if is_dialogue_event(ev))
    return (dialogue_count, dialogue_count / len(non_comment))


# --- shared LLM client --------------------------------------------------------
#
# The ollama/llamacpp dispatch used to live only in repair.py, so glossary_verify.py had
# no way to reach anything but Ollama and the pipeline could not be consolidated onto a
# single model. Both stages now call llm_chat().

LLM_TIMEOUT_CONNECT = float(os.environ.get("LLM_TIMEOUT_CONNECT", "10"))
LLM_TIMEOUT_READ = float(os.environ.get("LLM_TIMEOUT_READ", "120"))


LLM_REQUEST_DEADLINE = 300.0  # wall-clock seconds one llm_chat request may take in total


def _llm_request_deadline():
    """LLM_REQUEST_DEADLINE: wall-clock seconds one request may take in total (default 300,
    min 1). Read at call time so a test can shrink it. LLM_TIMEOUT_READ is per socket read:
    a server that trickles a byte every few seconds never trips it."""
    try:
        return max(1.0, float(os.environ.get("LLM_REQUEST_DEADLINE", "") or LLM_REQUEST_DEADLINE))
    except ValueError:
        return LLM_REQUEST_DEADLINE


def _post_json(url, body, timeout=None):
    """llm_transport.post_json with the chat stages' knobs: LLM_TIMEOUT_CONNECT, LLM_TIMEOUT_READ (or ``timeout``) and
    LLM_REQUEST_DEADLINE. No auth header: this is the local-server path; hosted calls go through repair_http._post_json."""
    return llm_transport.post_json(
        url, body, connect=LLM_TIMEOUT_CONNECT, read=timeout or LLM_TIMEOUT_READ, deadline=_llm_request_deadline()
    )


LEGACY_BACKENDS = ("llamacpp", "ollama")  # the local servers a stage may inherit from REPAIR_BACKEND


def inherit_repair_backend(repair_value, stage, fix, default="ollama"):
    """(backend, problem): what a stage that has no backend variable of its own inherits from REPAIR_BACKEND.

    Only the two legacy values are inherited (unset: ``default``). REPAIR_BACKEND=openai describes repair's chat-completions
    client; handing it to a stage that speaks Ollama's or llama.cpp's request shape sent the wrong request, so anything else
    is refused with ``stage`` and ``fix`` in the message. One rule for every stage that follows REPAIR_BACKEND."""
    value = (repair_value or "").strip()
    if not value or value in LEGACY_BACKENDS:
        return value or default, ""
    return "", f"REPAIR_BACKEND={value!r} cannot be inherited by {stage} (it is not llamacpp or ollama): {fix}"


OPENAI_RETRIES = 2  # extra tries after HTTP 429 / 5xx on the glossary stages' openai backend (not configurable: YAGNI)


def openai_endpoint_problem(url):
    """Why ``url`` may not carry an API key, or "" when it may: an http(s) URL without userinfo, and https unless it is
    loopback (a key must never travel in clear text to another machine)."""
    parts = urllib.parse.urlsplit(url or "")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return "the URL must be http(s) with a host"
    if "@" in parts.netloc:
        return "the URL must not carry credentials"
    if parts.scheme != "https" and parts.hostname not in ("127.0.0.1", "localhost", "::1"):
        return "a key may only be sent over https (plain http is for loopback only)"
    return ""


def _llm_chat_openai(prompt, *, url, key_env, extra_body, model, max_tokens, first_line, fallback=None):
    """The glossary stages' hosted-text-model branch of llm_chat: any OpenAI-compatible chat API.

    Same contract as the other branches: the reply text, or "" for no answer / any failure (never raises). Only
    choices[0].message.content is read (a reasoning monologue in ``reasoning_content`` is ignored). The key is looked up by
    NAME at call time; only the name, an HTTP status or an exception class is ever logged -- a provider may echo the key in
    an error body and http.client quotes a bad header value. Transport is repair's hardened helper (connect/read timeouts and
    a wall-clock request deadline); 429 and 5xx get OPENAI_RETRIES retries, Retry-After honoured and capped.

    ``fallback`` is a chain in REPAIR_FALLBACK_MODELS' shape (a JSON array of endpoint specs, or a comma list of model ids)
    tried in order when an endpoint returns no usable reply: transport failure, 5xx, 429 after retries, a truncated or
    empty answer, or a client rejection (4xx other than 429; #445). ``None`` reads the shared
    LLM_FALLBACK_MODELS, so every chat stage gets a chain without a per-stage variable; a stage variable
    (VERIFY_FALLBACK_MODELS, RESTORE_FALLBACK_MODELS) is passed in by the caller and wins over the shared one.
    """
    from dubtitlerr.pipeline import quota_ledger, repair_http  # at call time: repair_http imports this module

    raw = os.environ.get("LLM_FALLBACK_MODELS", "") if fallback is None else fallback
    primary = {"url": url, "model": model, "key_env": key_env, "max_tokens": max_tokens, "extra": extra_body}
    specs = repair_http.parse_key_pool(os.environ.get("LLM_KEY_POOL", ""))
    specs += repair_http.parse_fallback_specs(raw, "LLM_FALLBACK_MODELS")
    endpoints = [primary] + [llm_transport.endpoint(spec, **primary) for spec in specs]
    endpoints = llm_transport.skip_exhausted(
        endpoints, lambda ep: quota_ledger.is_exhausted(ep.get("key_env"), model=ep.get("model")), log
    )
    kind, text = llm_transport.run_chain(prompt, endpoints, lambda p, ep: _llm_chat_endpoint(p, ep, first_line), log)
    _set_llm_outcome(kind, text if kind == "fail" else "")
    return text if kind == "ok" else ""


def _llm_chat_endpoint(prompt, ep, first_line):
    """One endpoint of a chat chain: ("ok", text) | ("denied", "") | ("fail", reason). Never raises."""
    from dubtitlerr.pipeline import budget, quota_ledger, repair_http  # at call time: repair_http imports this module

    key_name = ep["key_env"] or "VERIFY_OPENAI_KEY_ENV"
    raw_key = os.environ.get(ep["key_env"], "") if ep["key_env"] else ""
    if not ep["url"] or not ep["model"] or not raw_key.strip():
        log("  llm fail: the openai backend is not configured for this stage (URL, model or key missing)")
        return "fail", "not configured"
    problem = openai_endpoint_problem(ep["url"])
    if problem:
        log(f"  llm fail: the openai endpoint is refused: {problem}")
        return "fail", "refused endpoint"
    key = repair_http.clean_api_key(raw_key)
    if key is None:
        log(f"  llm fail: the key in env var {key_name} contains spaces or control characters (CRLF .env?)")
        return "fail", "bad key"
    raw_extra = ep["extra"]
    if isinstance(raw_extra, dict):
        extra = raw_extra  # a chain spec carries extra_body as an object; the primary as a JSON string
    else:
        try:
            extra = repair_http._parse_extra_body(raw_extra or "")
        except ValueError:
            log("  llm fail: VERIFY_OPENAI_EXTRA_BODY is not a valid JSON object")  # the name only, never the content
            return "fail", "bad extra body"
    body = llm_transport.chat_body(prompt, model=ep["model"], max_tokens=ep["max_tokens"], extra=extra)
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "DubTitlerr/glossary"}
    for attempt in range(OPENAI_RETRIES + 1):
        try:
            entry = repair_http._budget_begin(body, what="other model calls")
            try:
                answer = repair_http._post_json(ep["url"], body, headers=headers)
            except BaseException as exc:
                repair_http._budget_failed(entry, exc)
                raise
            else:
                repair_http._budget_settle(entry, answer)
            finally:
                quota_ledger.record_attempt(ep.get("key_env"), model=ep.get("model"))
            quota_ledger.record_success(ep.get("key_env"), model=ep.get("model"))
            content, finish = llm_transport.chat_choice(answer)
            out = llm_reply.subtitle_line(content) if first_line else llm_reply.strip_reasoning(content)
        except budget.BudgetHoldError as e:
            log(f"  BUDGET HOLD: {e}")
            return "fail", "budget hold"
        except repair_http._HttpError as e:
            if e.status == 429 and not e.retry_after:
                # No Retry-After: the bucket's cap is gone, not "slow down". The hint in the body
                # (when there is one) says when the bucket comes back.
                quota_ledger.mark_exhausted(ep.get("key_env"), model=ep.get("model"), retry_in=getattr(e, "retry_in", None))
            if e.status == 429 or e.status >= 500:
                if attempt < OPENAI_RETRIES and not stop_requested():
                    log(f"  llm retry {attempt + 1}/{OPENAI_RETRIES} after HTTP {e.status}")
                    time.sleep(repair_http._retry_wait(e.retry_after, attempt))
                    continue
                log(f"  llm fail: HTTP {e.status}")
                return "fail", f"HTTP {e.status}"
            log(f"  llm fail: HTTP {e.status}")
            if e.status in llm_transport.REJECTED_STATUSES:
                return "denied", ""  # refused this request: an answer for this prompt, not a fault
            return "fail", f"HTTP {e.status}"  # a dead key (401/403) or the like: the next endpoint may still work
        except Exception as e:  # noqa: BLE001 -- the class only: the text may quote a header
            log(f"  llm fail: {type(e).__name__}")
            return "fail", type(e).__name__
        if not out and finish == "length":
            log("  llm fail: truncated (finish_reason=length)")
            return "fail", "truncated"
        if not out:
            return "empty", ""
        return "ok", out
    return "fail", "retries exhausted"


_LLM_OUTCOME = threading.local()


def llm_last_outcome() -> str:
    """Why this thread's most recent llm_chat() returned what it did: "ok", "denied", "empty"
    (a model answered with nothing usable) or "fail:<reason>" (timeout, HTTP status, truncated,
    not configured...). llm_chat returns "" for every one of the non-ok cases; this tells them apart
    so a stage can record a dead or slow endpoint differently from a model with nothing to say."""
    return getattr(_LLM_OUTCOME, "value", "")


def _set_llm_outcome(kind: str, detail: str = "") -> None:
    _LLM_OUTCOME.value = f"fail:{detail}" if kind == "fail" and detail else kind


def llm_chat(
    prompt,
    *,
    backend="ollama",
    ollama_url=None,
    llamacpp_url=None,
    model=None,
    max_tokens=80,
    first_line=True,
    openai_url=None,
    openai_key_env=None,
    openai_extra_body=None,
    openai_fallback=None,
):
    """One prompt in, the model's text out. ``""`` means "no answer" — never raises, since
    a transport error must not abort a whole show mid-sweep.

    The local request shapes (llama.cpp chat, Ollama generate) are llm_transport's; see
    llamacpp_body for why llama.cpp goes through /v1/chat/completions with thinking off.

    ``first_line`` suits a subtitle (one line, often quoted by the model). Adjudication
    returns a multi-line JSON object and must pass ``first_line=False`` or it is truncated
    to its opening brace — and ``max_tokens`` high enough that the JSON isn't cut short.

    ``openai`` (glossary stages only, opt-in) posts to ``openai_url`` with the key held in the env var NAMED ``openai_key_env``
    and ``openai_extra_body`` (a JSON object string) merged into the request; see _llm_chat_openai."""
    if backend == "openai":
        return _llm_chat_openai(
            prompt, url=openai_url, key_env=openai_key_env, extra_body=openai_extra_body, model=model,
            max_tokens=max_tokens, first_line=first_line, fallback=openai_fallback,
        )  # fmt: skip
    if backend == "llamacpp":
        url, body = llamacpp_url, llm_transport.llamacpp_body(prompt, model=model, max_tokens=max_tokens)
    else:
        url, body = ollama_url, llm_transport.ollama_body(prompt, model=model, max_tokens=max_tokens)
    try:
        data = _post_json(url, body)
        out = (llm_transport.chat_choice(data)[0] if backend == "llamacpp" else data.get("response", "")) or ""
    except Exception as e:  # noqa: BLE001
        log("  llm fail:", e)
        _set_llm_outcome("fail", type(e).__name__)
        return ""
    reply = llm_reply.subtitle_line(out) if first_line else llm_reply.strip_reasoning(out)
    _set_llm_outcome("ok" if reply else "empty")
    return reply


def within_window(spec: str, hour: int, minute: int) -> bool:
    """Whether ``hour:minute`` falls inside ``spec``, a "HH:MM-HH:MM" window.

    Empty spec means no window: always true, so an install that has not opted in behaves
    exactly as it did before this existed.

    THE WINDOW MAY CROSS MIDNIGHT, and that is the case it exists for. The repair endpoint
    runs 23:00-07:30 because the card it lives on is shared during the day; a naive
    ``start <= now <= end`` is false for every minute of that window and would stop the
    merge loop forever while looking like it was configured correctly.

    The end is EXCLUSIVE. 07:30 is the minute the endpoint is stopped, so a sweep admitted
    at exactly 07:30 would start against a backend being taken away underneath it.

    A malformed spec runs rather than blocks. A typo that silently stopped every sweep
    would present as "the pipeline did nothing all week" with no error to find; the loud
    failure -- work continuing against a possibly-absent backend -- is now caught by the
    dead-backend guard in repair.process, which refuses the episode instead of shipping
    raw ASR."""
    spec = (spec or "").strip()
    if not spec:
        return True
    try:
        start_s, end_s = spec.split("-", 1)
        sh, sm = (int(x) for x in start_s.strip().split(":"))
        eh, em = (int(x) for x in end_s.strip().split(":"))
    except (ValueError, TypeError):
        return True
    now, start, end = hour * 60 + minute, sh * 60 + sm, eh * 60 + em
    if start == end:
        return True
    if start < end:
        return start <= now < end
    return now >= start or now < end
