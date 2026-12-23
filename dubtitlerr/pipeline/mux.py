#!/usr/bin/env python3
"""MUX stage — embed the merged dubtitle .ass into the mkv as a non-default
"Dubtitles" subtitle track, set the English audio as the default, and (the whole
point of muxing) carry the embedded fonts so signs render in their correct typeface.

Per video that has a sibling dubtitle sidecar (the working ``.eng.dubtitles.ass.work`` for an mkv with
signs/songs, else ``.eng.dubtitles.srt.work`` for a dialogue-only episode; #429):
  * SKIP if already muxed — a valid, current-in-both-tiers ``.dubtitles.done``
    stamp (stat-only). This is the ONLY skip guard: the old "embedded Dubtitles track"
    ffprobe backstop is gone, because a re-mux now REPLACES the old track rather than
    duplicating it, so re-running is idempotent and self-healing,
  * SKIP if the pool lacks room for a full-size temp (free-space pre-check; never ENOSPC),
  * mkvmerge remux (stream copy, no re-encode) to an **mkv**: drop any OLD "Dubtitles"
    track and add the sidecar as track-name "Dubtitles", not default, in the same pass
    (so a regeneration replaces in place — no separate pre-strip); set eng audio default,
    original-language audio not; keep eng/orig/mul/signs-songs subs (drop other-language
    dialogue subs); keep all fonts,
  * VERIFY (a/v + the Dubtitles track + duration within tolerance) before touching the original,
  * finalize the muxed mkv (atomic, with a cross-branch fallback), preserving ownership;
    for an mp4 source, remove the OLD ``.mp4`` library link (the seeding download hardlink
    partner is left alone — the orphan-reaper owns it per seed-until-orphan),
  * write the ``.dubtitles.done`` stamp, then remove the sidecar.

DRY-RUN by default (prints the plan); pass --apply to do it. Run as root.
Env: MUX_ROOTS (colon list), KEEP_LANGS, MIN_FREE_GB (skip threshold, default 5),
DUR_TOL (seconds, default 2), MEDIA_UID/GID.
  OUTPUT_MODE            sidecar (default) publishes the subtitle beside the video
                         (<stem><SIDECAR_SUFFIX>.<ass|srt>) and rewrites nothing; mux embeds it.
  SIDECAR_SUFFIX         sidecar-mode filename suffix, default ".eng.dubtitles".
  MUX_KEEP_ALL_SUBS      "1" keeps every embedded subtitle track instead of applying the
                         KEEP_LANGS whitelist (our own old Dubtitles track is still replaced).
  REVIEW_GATE_SHOWS      colon list of show DIRECTORY names (e.g. "Cowboy Bebop (1998)
                         {tvdb-76885}", not "Cowboy Bebop" -- the same identity the
                         decision store uses). EMPTY by default. [S-6]: an episode of a listed show
                         is held back from the mux while it still has pending
                         `repair_applied` entries -- repairs accept_repair admitted with
                         nothing checking their meaning. Unlisted shows are unaffected.
  REVIEW_GATE_STALE_DAYS default 7. A hold older than this is reported LOUDLY and is still
                         held. It buys a log line, never a release: auto-releasing
                         unreviewed repairs is the failure the review loop exists to
                         prevent.
Requires mkvtoolnix (mkvmerge) + ffprobe.  Built with help of Claude (Anthropic).
"""

import argparse
import base64
import errno
import hashlib
import json
import math
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager, suppress

from dubtitlerr.core import artifact_store, media_select, names, unresolved
from dubtitlerr.core.common import (
    DEFAULT_OUTPUT_MODE,
    MEDIA_GID,
    MEDIA_UID,
    SIDECAR_MODE,
    STAMP_SUFFIX,
    TRACK_NAME,
    adopt_legacy_work,
    atomic_write_bytes,
    claim_episode,
    delivered_file_missing,
    find_video,
    is_our_track,
    legacy_work_source,
    log,
    output_mode,
    read_stages,
    read_stamp,
    stamp_mode,
    stamp_valid,
    write_stage,
    write_stamp,
)

# Imported as a NAME so "which show is this path in" has exactly one definition, shared
# with the decision store. A second answer here would gate one show while storing verdicts
# under another, and the two would only disagree for the shows an operator actually listed.
from dubtitlerr.core.decisions import decisions_for, show_for
from dubtitlerr.pipeline import episode_quality
from dubtitlerr.pipeline import generate_config as gc

ROOTS = os.environ.get("MUX_ROOTS", "/data/media/anime-tv").split(":")
# [S-6] Shows whose episodes wait for a human before they are released. Colon list, the
# MUX_ROOTS idiom. EMPTY BY DEFAULT: every install that has not opted in behaves exactly as
# it did before this existed.
REVIEW_GATE_SHOWS = [s.strip() for s in os.environ.get("REVIEW_GATE_SHOWS", "").split(":") if s.strip()]
# How long a hold may sit before it is reported. This buys a LOG LINE and nothing else --
# see held_for_review for why it must never buy a release.
REVIEW_GATE_STALE_DAYS = float(os.environ.get("REVIEW_GATE_STALE_DAYS", "7"))
# Shows already warned about, so a misconfigured season prints one line per sweep rather
# than one per episode. A warning nobody can read is the same as no warning.
_warned_unresolved: set = set()
# Every show name actually resolved during this run, so main() can report a listed name
# that matched nothing. See the REVIEW_GATE_SHOWS note in the module docstring.
_shows_seen: set = set()
# Base audio/subtitle languages to KEEP. The title's ORIGINAL language is detected
# per-file (the default audio track's language — Japanese for anime, but whatever it
# actually is for other content) and added to this set. Everything else (fre, spa,
# ger, …) is dropped. Video + the new Dubtitles track + all font attachments always kept.
KEEP_LANGS = set(os.environ.get("KEEP_LANGS", "eng,en,dut,nld,nl,und,").split(","))
DUR_TOL = float(os.environ.get("DUR_TOL", "2"))
MIN_FREE_GB = float(os.environ.get("MIN_FREE_GB", "5"))  # skip a remux if the pool is this low
SIZE_FACTOR = 1.1  # temp ~ source size (+headroom)
# The WORKING files the earlier stages build (#429). Their ``.work`` extension is one no
# player reads; in sidecar mode publish swaps the finished file into the delivered name.
ASS_SUFFIX = names.WORK_ASS
SRT_SUFFIX = names.WORK_SRT
# OUTPUT_MODE decides how a finished episode is DELIVERED.
#   sidecar (default): leave the assembled subtitle beside the video and never touch the video.
#   mux: embed the subtitle as the "Dubtitles" track; the video is rewritten.
# An install from before sidecar was the default has "mux" stored by settings_migrate.
# Sidecar is for libraries that deliver subtitles as external files: Jellyfin/Plex pick
# the file up, a bad subtitle can be replaced without a multi-GB remux, and a track the
# mux whitelist would drop cannot be lost because nothing is rewritten.
OUTPUT_MODE = output_mode()
if OUTPUT_MODE not in ("mux", "sidecar"):
    log(f"WARNING: OUTPUT_MODE={OUTPUT_MODE!r} is not mux|sidecar — using {DEFAULT_OUTPUT_MODE!r}")
    OUTPUT_MODE = DEFAULT_OUTPUT_MODE
# Sidecar mode filename: <stem><SIDECAR_SUFFIX>.<ass|srt>. The default is the house name
# (and upstream's): <stem>.eng.dubtitles.<ext>. Only publish writes it (#429); the stages
# before it work on <stem>.eng.dubtitles.<ext>.work. The .dub.en.<ext> names belong to
# sourced dubtitles and are never a delivery target for our files.
SIDECAR_SUFFIX = os.environ.get("SIDECAR_SUFFIX", ".eng.dubtitles") or ".eng.dubtitles"
# Never let the KEEP_LANGS whitelist delete a subtitle track. Off by default (every
# install that has not opted in keeps the upstream behaviour); turn it on when a
# mislabeled English track -- a "sub:enm" Middle-English mistag, say -- must survive.
KEEP_ALL_SUBS = os.environ.get("MUX_KEEP_ALL_SUBS", "0").strip().lower() in ("1", "true", "yes", "on")
# subtitle track names that mark a signs/songs track worth keeping regardless of language
SIGNS_RE = re.compile(r"sign|song|karaoke|lyric|caption|title|credit|insert", re.I)


def has_room(free_bytes: float, src_size: int) -> bool:
    """True if there's room for a full-size temp plus the MIN_FREE_GB safety margin."""
    return free_bytes >= src_size * SIZE_FACTOR + MIN_FREE_GB * (1 << 30)


def keep_sub(track: dict, keep_langs: set) -> bool:
    """Keep an mkvmerge subtitle track if its language is wanted, it's multi-language ('mul'),
    or its name reads as signs/songs (so weird JoJo signs tracks survive).

    Our OWN previously-muxed dubtitle (track_name == TRACK_NAME) is always dropped, and
    that check comes FIRST: the track is language=eng, so every rule below would keep it
    and the remux would end up carrying two Dubtitles tracks. Dropping it here is what
    makes a re-mux a REPLACE (build_cmd re-adds the new one in the same pass) instead of
    a duplicate — and what retired the separate pre-strip pass.

    MUX_KEEP_ALL_SUBS skips the language whitelist entirely (our own old track is still
    dropped). The whitelist is the only thing in the pipeline that DELETES a track, and a
    release can label an English track with an unexpected code — "enm" is Middle English to
    mkvmerge, not "some English" — so an operator who cannot afford the loss can turn the
    whitelist off without losing the replace-in-place behaviour."""
    props = track.get("properties") or {}
    if is_our_track(props.get("track_name")):
        return False
    if KEEP_ALL_SUBS:
        return True
    lang = (props.get("language") or "").lower()
    if lang in keep_langs or lang == "mul":
        return True
    return bool(SIGNS_RE.search(props.get("track_name") or ""))


_IDENTIFY_CACHE: dict = {}


def identify(path):
    """mkvmerge -J, cached per path — build_cmd() and verify() both identify files;
    caching avoids the duplicate subprocess call."""
    if path not in _IDENTIFY_CACHE:
        r = subprocess.run(["mkvmerge", "-J", path], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120)
        _IDENTIFY_CACHE[path] = json.loads(r.stdout)
    return _IDENTIFY_CACHE[path]


def has_dubtitles_track(info):
    """True if an mkvmerge -J dict carries a subtitle track named TRACK_NAME. Used only
    by verify(), to confirm the NEW track landed before the atomic replace (it is no
    longer a skip guard — see process())."""
    for t in info.get("tracks", []):
        if t.get("type") == "subtitles" and is_our_track((t.get("properties") or {}).get("track_name")):
            return True
    return False


def duration(path):
    """Container duration. NOTE: in Matroska this is the LONGEST track, so it is NOT a
    safe truncation signal for a remux that drops tracks -- use video_duration() for that.
    Kept because it is still the right number for "how long is this file"."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
        return float(r.stdout.strip() or 0)
    except Exception:  # noqa: BLE001
        return 0.0


def _parse_duration(v):
    """Matroska's DURATION tag ("00:23:54.849708333") -> seconds; None if unparseable."""
    if not v or not isinstance(v, str):
        return None
    parts = v.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        h, m, sec = parts
        return int(h) * 3600 + int(m) * 60 + float(sec)
    except ValueError:
        return None


def _ffprobe_video(path):
    """First video stream's duration field + tags (split out so tests can stub the I/O)."""
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=duration:stream_tags=DURATION",
                "-of",
                "json",
                path,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
        streams = json.loads(r.stdout).get("streams", [])
        return streams[0] if streams else {}
    except Exception:  # noqa: BLE001
        return {}


def _ffprobe_video_packets(path, start):
    """(pts_time, duration_time) of the first video stream's packets from `start` seconds on
    (split out so tests can stub the I/O). N/A or empty fields become 0.0; [] on any failure."""
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "packet=pts_time,duration_time",
                "-of",
                "csv=p=0",
                "-read_intervals",
                f"{start}%",
                path,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
    except Exception:  # noqa: BLE001
        return []
    rows = []
    for line in r.stdout.splitlines():
        parts = line.strip().split(",")
        if len(parts) < 2:
            continue
        try:
            pts = float(parts[0])
        except ValueError:
            continue
        try:
            dur = float(parts[1])
        except ValueError:
            dur = 0.0
        rows.append((pts, max(dur, 0.0)))
    return rows


def video_duration(path):
    """Duration of the VIDEO track -- the only thing a truncated remux would shorten.

    Container duration is unusable here: Matroska reports the longest track, and releases
    commonly ship a foreign subtitle running past the end of the video (JUJUTSU KAISEN
    S02E04 has a Polish fansub ending 19s after the picture does). Dropping such a track,
    which is exactly what this stage is for, shortens the container by ~19s and made the
    old container-vs-container check reject a perfectly good remux forever.

    Matroska usually leaves stream=duration as N/A and carries a DURATION tag instead, so
    try the field, then the tag, then fall back to the container figure."""
    st = _ffprobe_video(path)
    try:
        d = float(st.get("duration") or 0)
        if d > 0:
            return d
    except (TypeError, ValueError):
        # A missing or non-numeric ffprobe duration falls through to the tag and then the container figure.
        pass
    tagged = _parse_duration((st.get("tags") or {}).get("DURATION"))
    if tagged is not None:
        return tagged
    # Neither field present (measured on real originals): the container figure is the longest
    # track, so measure where the video packets actually end, over the last minute only.
    container = duration(path)
    rows = _ffprobe_video_packets(path, max(container - 60, 0))
    ends = [pts + dur for pts, dur in rows]
    return max(ends) if ends else container


_partners_cache: dict[tuple[int, int], list[str]] = {}


def original_langs(info):
    """Original-language audio = the default audio track's language (fallback: first
    audio track). Anime -> jpn, but adapts to whatever the content actually is."""
    auds = [t for t in info.get("tracks", []) if t["type"] == "audio"]
    defs = [t for t in auds if (t.get("properties") or {}).get("default_track")]
    src = defs or auds[:1]
    return {((t.get("properties") or {}).get("language") or "").lower() for t in src} - {""}


def _stages_ran(stem: str, src: str) -> dict:
    """Which pipeline stages demonstrably ran, read from the sidecars still on disk.

    mux stamps AFTER repair / signs-merge / generate and BEFORE their sidecars are removed,
    so this is the one moment the pipeline can record what "done" actually meant. Without it
    an episode where repair never ran is indistinguishable from one where it ran and found
    nothing -- merge_pass.sh has no `set -e` and checks no exit status, so a stage that died
    still reached here and still stamped.

    A stage whose evidence is UNKNOWABLE is omitted, never reported False. "Did not run" and
    "cannot tell" are different claims; tools/vad.py makes the same distinction by returning
    None rather than a confident wrong answer."""
    st = {
        # repair writes its summary unconditionally, even when every card was skipped
        "repair": artifact_store.exists(stem, "repair-summary"),
        # an .ass source means the signs/songs track was merged in; a bare .srt means it was not
        "signs_merge": src.endswith(ASS_SUFFIX),
    }
    try:
        doc = artifact_store.get_json(stem, "qc")
        if isinstance(doc, dict):
            counters = doc.get("counters") or {}
            st["punctuation"] = counters.get("restore_runs_sent", 0) > 0
    except Exception:  # noqa: BLE001, S110 - no qc artifact (pre-QC episode) -> cannot tell, so say nothing
        pass
    return st


def build_cmd(info, orig, ass, out):
    """Returns (mkvmerge cmd, [dropped track descriptions]). Keeps eng/dut + the original
    language audio, and eng/orig/mul/signs-songs subs; makes ONE English audio track the
    default (the first that is not a commentary) and leaves the Dubtitles track off by
    default; keeps video + all attachments. ``info`` is an ``mkvmerge -J`` dict (passed for
    testability)."""
    keep = KEEP_LANGS | original_langs(info)
    audio_keep, sub_keep, dropped = [], [], []
    for t in info.get("tracks", []):
        tid = t["id"]
        lang = ((t.get("properties") or {}).get("language") or "").lower()
        if t["type"] == "audio":
            (audio_keep if lang in keep else dropped).append(str(tid) if lang in keep else f"audio:{lang or 'und'}")
        elif t["type"] == "subtitles":
            if keep_sub(t, keep):
                sub_keep.append(str(tid))
            elif is_our_track((t.get("properties") or {}).get("track_name")):
                dropped.append(f"sub:{TRACK_NAME}(old)")  # labelled so the mux log shows the strip
            else:
                dropped.append(f"sub:{lang or 'und'}")
    cmd = ["mkvmerge", "-o", out]
    if audio_keep:
        cmd += ["-a", ",".join(audio_keep)]  # else: keep all audio (safety)
    # -s is a WHITELIST and mkvmerge's default is copy-every-subtitle-track, so an empty
    # keep list must become an explicit -S ("no source subs") — omitting the flag would
    # copy back the very tracks `dropped` claims were removed. That is the mp4-origin /
    # only-sub-is-our-old-dubtitle case: without -S the file ends up with TWO Dubtitles
    # tracks, and verify() (presence-only) would pass it and stamp it.
    cmd += ["-s", ",".join(sub_keep)] if sub_keep else ["-S"]
    # One default audio track. Flagging every English track "yes" (a 5.1 dub, its 2.0 downmix
    # and a commentary) leaves the choice to each player, and some pick the commentary.
    english = [
        t
        for t in info.get("tracks", [])
        if t["type"] == "audio"
        and str(t["id"]) in audio_keep
        and ((t.get("properties") or {}).get("language") or "").lower() in ("eng", "en")
    ]
    spoken = [t for t in english if not media_select.is_commentary((t.get("properties") or {}).get("track_name") or "")]
    default_audio = str((spoken or english)[0]["id"]) if english else None
    for t in info.get("tracks", []):
        tid = t["id"]
        if t["type"] == "audio" and str(tid) in audio_keep:
            cmd += ["--default-track-flag", f"{tid}:{'yes' if str(tid) == default_audio else 'no'}"]
        elif t["type"] == "subtitles" and str(tid) in sub_keep:
            cmd += ["--default-track-flag", f"{tid}:no"]
    cmd += [
        orig,
        "--track-name",
        f"0:{TRACK_NAME}",
        "--language",
        "0:eng",
        "--default-track-flag",
        "0:no",
        "--sub-charset",
        "0:UTF-8",
        ass,
    ]
    return cmd, dropped


def verify(orig, out):
    """The half-size heuristic (C16) is gone -- it false-positived on compact muxes where
    mkvmerge shrinks the CUES or drops a large embedded .ass. The duration-tolerance check
    below is the real truncation canary: it runs unconditionally on the only path to "ok"."""
    info = identify(out)
    types = {t["type"] for t in info.get("tracks", [])}
    if "video" not in types or "audio" not in types:
        return "missing-av"
    if not has_dubtitles_track(info):
        return "no-dubtitles-track"
    out_s, orig_s = video_duration(out), video_duration(orig)
    # An unmeasurable file reads 0.0 (ffprobe missing, timing out or erroring); two zeros are "equal" and used to let a
    # truncated remux replace a full episode. Both measurements must be finite and positive before they are compared.
    if not all(math.isfinite(s) and s > 0 for s in (out_s, orig_s)):
        return "duration-unmeasurable"
    if abs(out_s - orig_s) > DUR_TOL:
        return "duration-mismatch"
    # D2: font-attachment audit -- mkvmerge -J reports attachments as a top-level
    # "attachments" array (sibling of "tracks"), NOT as track entries; .get(..., [])
    # treats a fontless file (key absent) as 0, so equal-zero still returns "ok".
    src_fonts = identify(orig).get("attachments", [])
    out_fonts = info.get("attachments", [])
    if len(src_fonts) != len(out_fonts):
        return "font-count-mismatch"
    for f in out_fonts:
        if f.get("content_type") == "application/octet-stream":
            log(f"  font attachment '{f.get('file_name')}' has generic MIME type — may not be a valid font")
    return "ok"


def held_for_review(stem):
    """Whether this episode is waiting on a human. False for every unlisted show.

    Only `repair_applied` entries hold. A repair the guard REFUSED left the ASR text in
    place -- the safe outcome, and not something a viewer sees that nobody sanctioned. The
    admitted repair is the unchecked one: `accept_repair`'s own docstring states the bar and
    says nothing below it enforces meaning, and `factory -> needle` passes every gate. That
    is the class of change worth stopping a release for.

    A hold is NEVER released by this function on the strength of time. An episode past
    REVIEW_GATE_STALE_DAYS is reported loudly and stays held: auto-releasing unreviewed
    repairs is the exact failure this spec exists to prevent, and an alert that becomes a
    release is worse than no alert, because it reads as supervision."""
    if not REVIEW_GATE_SHOWS:
        return False
    show = show_for(stem)
    if not show:
        # The operator opted IN and we cannot tell which show this is, so the gate silently
        # does not apply: "" never matches a listed name, the episode muxes, and they
        # believe unreviewed repairs are being held while every one of them ships. Silence
        # is the failure here, not the miss.
        d = os.path.dirname(stem)
        if d not in _warned_unresolved:
            _warned_unresolved.add(d)
            log(f"  WARNING: review gate is on but cannot resolve a show for {d} — check GLOSSARY_DIR; NOT gated")
        return False
    _shows_seen.add(show)
    if show not in REVIEW_GATE_SHOWS:
        return False
    pend = [e for e in unresolved.pending(stem) if e.get("stage") == "repair_applied"]
    if not pend:
        return False
    # A line with a stored VERDICT is settled, whatever its queue flag says. resolve() and
    # decisions.record() are independent write paths: the verdict is what stops repair.py
    # re-queueing the line, the flag is only what the --review CLI sets. Trusting the flag
    # alone would hold an episode forever on a line the pipeline already considers decided
    # -- a verdict written by hand, by a future sync, or by a server whose resolve() write
    # failed. Resolved here rather than at the call site so the queue file is only read for
    # episodes that are actually candidates for a hold.
    store, _ = decisions_for(stem)
    pend = unresolved.undecided(pend, store)
    if not pend:
        return False
    # Entries orphaned by a version bump. The queue is NOT in generate.FILE_SIDECAR_SUFFIXES, so
    # park_stale_sidecars leaves it across a re-transcription and its rows can describe text
    # the episode no longer contains. Nothing will re-queue those lines, so nothing will ever
    # resolve them, and they would hold the episode forever. Owner's decision 2026-08-27:
    # keep the history -- it is what a human already judged, and the input to the later
    # accept_repair tightening -- and ignore the orphans here.
    #
    # FAILS CLOSED. No stored conf means we cannot tell an orphan from a live entry,
    # and the alternative to holding is releasing unreviewed repairs. Normalised with
    # decisions.key so a doubled space cannot orphan a live entry.
    # unresolved.live_only answers the same question for the review page, and it fails OPEN
    # where this must fail CLOSED -- so the SET is shared and the direction is not. A missing
    # or unreadable conf means an orphan cannot be told from a live entry, and here the
    # cost of guessing wrong is releasing an unreviewed repair.
    if artifact_store.exists(stem, "conf"):
        pend = unresolved.live_only(stem, pend)
        if not pend:
            return False
    # Entries carry no timestamp, so the queue's store mtime is the only staleness signal
    # available -- a deliberate approximation, and it moves whenever repair appends, which
    # makes it "time since the queue last changed" rather than "time since the oldest
    # entry". Good enough to surface a backlog; not a clock anything branches on.
    try:
        updated_at = artifact_store.mtime(stem, "unresolved")
    except Exception:  # noqa: BLE001
        updated_at = None
    age_days = (time.time() - updated_at) / 86400.0 if updated_at else 0.0
    if age_days > REVIEW_GATE_STALE_DAYS:
        log(
            f"  STALLED: {os.path.basename(stem)} held for review {age_days:.0f}d "
            f"(> {REVIEW_GATE_STALE_DAYS:g}d), {len(pend)} pending — NOT released; run the review"
        )
    return True


def sub_source(stem):
    """The subtitle sidecar to embed: the merged .ass (mkv w/ signs) else the terminal
    .srt (mp4, dialogue only). None if neither exists yet."""
    for suff in (ASS_SUFFIX, SRT_SUFFIX):
        if os.path.exists(stem + suff):
            return stem + suff
    return None


def already_delivered(stamp, video, mode=None) -> bool:
    """True if this stamp is current for the file AND records the mode we are running.

    stamp_valid alone is mode-blind. Without the second half, a sidecar stamp would stop a
    later mux pass from embedding the track (the operator switched OUTPUT_MODE and the file
    never gets its track), and a mux stamp would stop sidecar mode from writing the external
    file. Stamps written before OUTPUT_MODE carry no mode and read as "mux" -- which is what
    they all meant."""
    if not stamp_valid(stamp, video) or stamp_mode(stamp) != (mode or OUTPUT_MODE):
        return False
    return not delivered_file_missing(stamp, video)


def delivered(stem: str) -> bool:
    """True when this stem is already delivered for the OUTPUT_MODE we are running.

    merge_pass.sh asks this before its assemble block (`mux.py --delivered <stem>`). The
    default SIDECAR_SUFFIX gives the published file the pipeline artifact's own name, so the
    finder keeps seeing `stem.eng.dubtitles.srt` and, without the question, every pass re-ran
    repair -> signs -> mux over an episode it had already delivered -- LLM calls and a rewrite
    of a published subtitle, every MERGE_INTERVAL. Same predicate process() uses, exposed
    rather than re-derived. A dropped or invalidated stamp (review verdicts,
    tools/reapply_glossary.py, tools/reopen_for_signs.py) makes this False again.
    """
    video = find_video(stem)
    if video is None:
        return False
    if OUTPUT_MODE == "sidecar" and artifact_store.exists(stem, PENDING):
        return False  # --adopt must finish the interrupted transaction
    return already_delivered(read_stamp(stem + STAMP_SUFFIX), video)


def has_work(stem: str) -> bool:
    """True when this stem has a working subtitle for the merge pass (#429).

    A pre-#429 working copy at the delivered name is adopted first (a copy, see
    common.adopt_legacy_work). An episode whose only file is its delivered subtitle has
    nothing to publish -- a stale one waits for generate to rebuild it.
    """
    if OUTPUT_MODE == "sidecar" and artifact_store.exists(stem, PENDING):
        if not _finish_pending(stem) or delivered(stem):
            return False
    video = find_video(stem)
    if video is not None:
        adopted = adopt_legacy_work(stem, video, OUTPUT_MODE)
        if adopted:
            log(f"  adopted the working copy {os.path.basename(adopted)}")
    return bool(names.work_files(stem))


def original_state(stem: str, *, video: str | None = None) -> tuple[str, str]:
    """(state, reason) — the English-original gate for one stem, FAIL CLOSED (#307).

    ``state`` is one of ``media_select.ORIGINAL_*``: ``ORIGINAL_ENGLISH`` (every audio
    track is English; processed and published like a dub since #415),
    ``ORIGINAL_DUBBED`` (process it), or ``ORIGINAL_PROBE_FAILED`` (ffprobe error/unknown:
    SKIP the episode this pass and retry later — one probe failure must never carry an
    English original through to repair and publish). The rule lives in
    ``media_select.classify_original`` and generate asks it too, so the two gates cannot
    diverge.

    Publication supplies the exact video being processed, since a sibling with the same
    stem can have different audio. Stem-only callers use ``common.find_video`` with case-insensitive extensions
    (``.MKV`` is probed exactly like ``.mkv``), closing the hole where an any-case extension
    was never probed and the episode was simply processed. No video at all is
    ``ORIGINAL_DUBBED`` — there is nothing to probe and nothing this gate can decide; the
    stage that went looking is the one that records "no-video". Sidecars written before the
    check existed kept flowing through repair, signs and mux on every pass (on the library
    2026-12-17, Blue Eye Samurai (8) and Afro Samurai (5) were repaired and muxed again);
    asking at the publishing step covers every way a sidecar can reach it.
    """
    if video is None:
        video = find_video(stem)
    if video is None:
        return media_select.ORIGINAL_DUBBED, ""
    return media_select.classify_original(video, timeout=int(os.environ.get("FFPROBE_TIMEOUT", "60")))


def record_original_state(stem: str, state: str, reason: str) -> None:
    """Write the gate's verdict to the episode's ``mux`` stage record.

    Both the publish gate and the pre-repair CLI record skipped episodes so the
    census can report them. Only a failed probe skips now: an English original is
    processed like a dub (#415), so it records nothing here. A store failure must
    preserve the probe verdict.
    """
    try:
        if state == media_select.ORIGINAL_PROBE_FAILED:
            write_stage(stem, "mux", "probe-failed", reason)
    except Exception as exc:  # noqa: BLE001 - recording is best effort; the verdict above is not
        log(f"  WARNING: could not record the probe-failed stage ({type(exc).__name__})")


def sidecar_target(stem: str, src: str) -> str:
    """Where sidecar mode leaves the assembled subtitle: <stem><SIDECAR_SUFFIX>.<ext>.

    The extension follows what the pipeline produced -- .ass when signs/songs were merged
    (their positioning and override tags are the point of that merge), .srt for a
    dialogue-only episode. Converting .ass to .srt would throw the positioning away."""
    return stem + SIDECAR_SUFFIX + (".ass" if src.endswith(ASS_SUFFIX) else ".srt")


def _record_quality(stem, src):
    """Write the episode's quality report (observability only -- never fatal)."""
    try:
        episode_quality.record_episode_quality(stem, artifact_path=src)
    except Exception as e:  # noqa: BLE001 - a reporting failure must never fail a publication
        log(f"  WARNING: quality report failed ({e})")


PENDING = "sidecar-pending"


def _install_sidecar(path, data, mode, uid, gid):
    atomic_write_bytes(path, data, mode=mode, fsync=True)
    try:
        os.chown(path, uid, gid)
    except OSError as err:
        log(f"  WARNING: could not restore sidecar ownership ({err})")


def _finish_pending(stem):
    try:
        _recover_sidecar(stem)
    except (OSError, ValueError, KeyError, TypeError) as err:
        log(f"  WARNING: sidecar recovery pending ({err})")
        write_stage(stem, "mux", "refused", "sidecar-recovery-pending")
        return False
    return True


def _recover_sidecar(stem):
    """Resolve the interrupted swap only if the delivery still matches our record.

    The work file survives until the stamp commits. The previous delivery and both
    digests are stored together, so a restart can distinguish either side of the swap.
    """
    pending = artifact_store.get_json_strict(stem, PENDING)
    if pending is None:
        return
    suffix = pending["work"]
    if suffix not in names.WORK_SUFFIXES:
        raise OSError("invalid pending sidecar type")
    src = stem + suffix
    dest = sidecar_target(stem, src)
    output = pending["output"]
    if output["file"] != os.path.basename(dest) or dest.endswith(gc.SOURCED_SUFFIXES):
        raise OSError("pending sidecar destination changed")
    current = _file_sha256(dest) if os.path.exists(dest) else None
    stamp = artifact_store.get_json_strict(stem, "done") or {}
    if not isinstance(stamp, dict):
        raise ValueError("malformed delivery stamp")
    if current == output["sha256"] and stamp.get("output") == output and stamp_mode(stamp) == "sidecar":
        _drop_superseded_delivery(stem, dest)
        write_stage(stem, "mux", "ok")
        _record_quality(stem, dest)
        if os.path.exists(src) and _file_sha256(src) == current:
            os.unlink(src)
    elif current == pending["previous_hash"]:
        pass  # publication never reached the swap, or rollback already succeeded
    elif current != output["sha256"]:
        raise OSError("delivery changed during interrupted publication; keeping both copies")
    elif pending["previous_hash"] is None:
        os.unlink(dest)
    else:
        previous = base64.b64decode(pending["previous"], validate=True)
        if hashlib.sha256(previous).hexdigest() != pending["previous_hash"]:
            raise OSError("unreadable previous delivery")
        _install_sidecar(dest, previous, pending["mode"], pending["uid"], pending["gid"])
    artifact_store.delete(stem, PENDING)


def _approved(stem, src, data=None):
    """Only merge_pass supplies a revision. An empty supplied revision fails closed."""
    revision = os.environ.get("DT_GATE_REVISION")
    if revision is None:
        return True
    if not src or sub_source(stem) != src:
        return False
    if data is None:
        try:
            with open(src, "rb") as f:
                data = f.read()
        except OSError:
            return False
    return names.subtitle_revision(src, data) == revision


def _changed_subtitle(stem):
    write_stage(stem, "mux", "refused", "subtitle-changed-after-gate")
    return "refused"


class _SubtitleChanged(Exception):
    pass


@contextmanager
def _mux_input(stem, src):
    """mkvmerge opens its input by name. Give it only the bytes the gate saw."""
    if "DT_GATE_REVISION" not in os.environ:
        yield src
        return
    with open(src, "rb") as f:
        data = f.read()
    if not _approved(stem, src, data):
        raise _SubtitleChanged
    with tempfile.TemporaryDirectory(prefix="dubtitlerr-") as directory:
        snapshot = os.path.join(directory, "dialogue.ass" if names.is_ass(src) else "dialogue.srt")
        with open(snapshot, "wb") as f:
            f.write(data)
        yield snapshot


def _publish_and_stamp(orig, src, dest, stamp, stages):
    """Keep the work file discoverable through a crash, including for custom suffixes."""
    stem = os.path.splitext(orig)[0]
    src, dest = os.fspath(src), os.fspath(dest)
    with open(src, "rb") as f:
        data = f.read()
        st = os.fstat(f.fileno())
    if not _approved(stem, src, data):
        raise _SubtitleChanged
    output = {
        "file": os.path.basename(dest),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "publication": secrets.token_hex(16),
    }
    if src not in (stem + names.WORK_ASS, stem + names.WORK_SRT) or os.path.abspath(src) == os.path.abspath(dest):
        raise OSError("expected separate work and delivery paths")
    pending = {"work": src[len(stem) :], "output": output, "previous_hash": None}
    if os.path.exists(dest):
        with open(dest, "rb") as f:
            previous = f.read()
            old = os.fstat(f.fileno())
        pending.update(
            previous=base64.b64encode(previous).decode("ascii"),
            previous_hash=hashlib.sha256(previous).hexdigest(),
            mode=old.st_mode & 0o777,
            uid=old.st_uid,
            gid=old.st_gid,
        )
    artifact_store.put_json(stem, PENDING, pending)
    try:
        _install_sidecar(dest, data, st.st_mode & 0o777, st.st_uid, st.st_gid)
        write_stamp(stamp, orig, stages=stages, mode="sidecar", output=output)
    except BaseException:
        _recover_sidecar(stem)
        raise


def finalize_sidecar(orig, stem, src, stamp, apply) -> str:
    """OUTPUT_MODE=sidecar: publish the assembled subtitle beside the video, touch no video.

    Idempotent through the same version-aware stamp mux writes, with "mode": "sidecar"
    recorded so a later switch to mux mode re-muxes instead of reading this stamp as done.
    The stamp describes the VIDEO's size+mtime, which is what makes a replaced episode
    regenerate -- exactly as in mux mode. A failed stamp write restores the previous delivery:
    a sidecar the finder can no longer see would otherwise be stranded work."""
    dest = sidecar_target(stem, src)
    if not apply:
        log(f"  PLAN sidecar {os.path.basename(src)} -> {os.path.basename(dest)}")
        return "plan"
    # Same free-space rule as mux mode: never start a publication that cannot finish.
    try:
        needed = os.path.getsize(src) if os.path.exists(src) else 0
    except OSError:
        needed = 0
    if not has_room(_free_bytes(orig), needed):
        log("  skip (low disk):", os.path.basename(orig))
        return "skip-no-room"
    if dest.endswith(gc.SOURCED_SUFFIXES):
        # .dub.en.<ass|srt> is the sourced dubtitle lane's name; our files are always
        # <stem>.eng.dubtitles.<ext>. Never write our subtitle over the sourced slot.
        log(f"  REFUSED: {os.path.basename(dest)} uses the sourced .dub.en suffix; ours is .eng.dubtitles")
        write_stage(stem, "mux", "refused", "sourced-suffix")
        return "refused"
    stages = _stages_ran(stem, src)  # before any rename: it keys off the source suffix
    renamed = os.path.abspath(dest) != os.path.abspath(src)
    try:
        st = os.stat(orig)
        if renamed:
            # A file already at the destination that THIS pipeline did not write is
            # somebody else's subtitle (for example a sourced dubtitle). Never rename,
            # overwrite or hide it: refuse this delivery and leave both files untouched.
            # A previous SIDECAR delivery of ours is recognised by its stamp (a
            # stale-version stamp is still ours) and may be replaced in place.
            prev = read_stamp(stamp)
            ours = False
            if prev and stamp_mode(prev) == "sidecar" and prev.get("size") == st.st_size and prev.get("mtime") == st.st_mtime:
                recorded = prev.get("output")
                if isinstance(recorded, dict) and recorded.get("file") == os.path.basename(dest) and os.path.exists(dest):
                    try:
                        ours = int(recorded.get("size", -1)) == os.path.getsize(dest) and recorded.get("sha256") == _file_sha256(
                            dest
                        )
                    except OSError:
                        ours = False
            # The house name is ours by construction: nothing else writes .eng.dubtitles, and
            # before #429 the pipeline rewrote it in place on every pass. The re-pass stages
            # (presentation, restoration) still edit a delivered file in place, so its digest
            # is not evidence against it.
            ours = ours or os.path.basename(dest).endswith(names.HOUSE_SUFFIXES)
            if os.path.exists(dest) and not ours:
                log(f"  REFUSED: {os.path.basename(dest)} exists and was not written by this pipeline; leaving it untouched")
                write_stage(stem, "mux", "refused", "foreign-file")
                return "refused"
        # Ownership and mode belong to the delivered sidecar in BOTH layouts: with the
        # default suffix src == dest, so a rename-only chown/mode left the artifact's owner
        # and permissions to chance (e.g. a 0600 file from a temp writer). Metadata failures
        # warn rather than lose the delivery; the write/stamp failures below stay fatal.
        try:
            os.chown(src, st.st_uid or MEDIA_UID, st.st_gid or MEDIA_GID)
        except OSError as e:
            log(f"  WARNING: could not set ownership on {os.path.basename(src)} ({e})")
        try:
            os.chmod(src, SIDECAR_MODE)
        except OSError as e:
            log(f"  WARNING: could not set mode on {os.path.basename(src)} ({e})")
        _publish_and_stamp(orig, src, dest, stamp, stages)
        _drop_superseded_delivery(stem, dest)
        write_stage(stem, "mux", "ok")
        # Capture AFTER the stamp exists: on a first delivery the report must see the new
        # mode/size/mtime, and on re-delivery it must not carry the previous stamp's values.
        _record_quality(stem, dest)
        if _approved(stem, src):
            os.unlink(src)
        artifact_store.delete(stem, PENDING)
        log(f"  sidecar kept: {os.path.basename(dest)} (video untouched)")
        return "sidecar"
    except _SubtitleChanged:
        return _changed_subtitle(stem)
    except OSError as e:
        log(f"  ERROR: sidecar finalize failed ({e}); video untouched, sidecar retried next pass")
        try:
            write_stage(stem, "mux", "unwritable", str(e))
        except OSError:
            # Advisory stage note: a failed write must not mask the sidecar-finalize error being reported.
            pass
        return "sidecar-write-failed"


def _drop_superseded_delivery(stem, dest):
    """Remove our previous delivery under the OTHER extension, so a player never offers two.

    An episode that shipped as ``.ass`` (signs merged) and re-publishes as ``.srt``, or the
    reverse, would otherwise keep both beside the video (#429). Only a house-named file is
    removed: a custom SIDECAR_SUFFIX may name a file somebody else writes. Best effort.
    """
    for ext in (".ass", ".srt"):
        other = stem + SIDECAR_SUFFIX + ext
        if os.path.abspath(other) == os.path.abspath(dest) or not os.path.basename(other).endswith(names.HOUSE_SUFFIXES):
            continue
        try:
            os.remove(other)
            log(f"  removed the superseded {os.path.basename(other)}")
        except FileNotFoundError:
            pass
        except OSError as e:
            log(f"  WARNING: could not remove the superseded {os.path.basename(other)} ({e})")


def _file_sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _free_bytes(path):
    try:
        s = os.statvfs(os.path.dirname(path) or ".")
        return s.f_bavail * s.f_frsize
    except OSError:
        return float("inf")


class FinalizeCopyError(OSError):
    """The cross-device copy in _finalize STARTED and failed: it overwrites dst in place,
    so dst may be partial and tmp may be the only complete copy. Any other _finalize
    failure happens before dst is touched."""


def _finalize(tmp, dst):
    """Move tmp -> dst atomically; fall back to a cross-branch copy on mergerfs EXDEV."""
    try:
        os.replace(tmp, dst)
    except OSError as e:
        if getattr(e, "errno", None) == errno.EXDEV:
            # A copy writes into the existing file, and with it into every hardlink of the video, such
            # as a torrent's (#619). Removing this name first leaves the other links as they are.
            with suppress(FileNotFoundError):
                os.unlink(dst)
            try:
                shutil.move(tmp, dst)
            except OSError as ce:
                raise FinalizeCopyError(str(ce)) from ce
        else:
            raise


# Written when a failed cross-device copy may have damaged the episode (see process());
# while the row exists mux refuses to touch that episode. A human resolves it and deletes
# the row with the artifact_store CLI; there is no file to look for.
RECOVERY_KIND = "mux-recovery"


def _store_cli(*args: str) -> str:
    """The exact command an operator runs, with the live store path already resolved."""
    from dubtitlerr.core import artifact_store

    return " ".join(["python3 -m dubtitlerr.core.artifact_store", "--store", shlex.quote(artifact_store.store_path()), *args])


def recovery_hint(stem: str) -> str:
    """How to read, then clear, this episode's recovery marker."""
    return (
        f"read it with `{_store_cli('get', '--stem', shlex.quote(stem), '--kind', RECOVERY_KIND)}`, "
        f"then clear it with `{_store_cli('delete', '--stem', shlex.quote(stem), '--kind', RECOVERY_KIND)}`"
    )


def temp_path(stem: str) -> str:
    """Generate a unique per-run temp path in the same directory as stem.

    Includes process id and random token to prevent collision across concurrent writers,
    ending with .muxtmp.mkv to match existing sweeps and recovery logic.
    """
    return f"{stem}.{os.getpid()}.{secrets.token_hex(4)}.muxtmp.mkv"


def _source_unchanged(orig: str, st: os.stat_result) -> bool:
    """True if orig exists with identical size and mtime within 1 second.

    Compares size and mtime only; inode and device are dropped because they are unstable
    on CIFS/NFS/mergerfs mounts. Network mounts also introduce timestamp jitter, so mtime
    is compared within a 1-second tolerance. A same-size same-mtime replacement is an
    accepted blind spot to avoid false refusals on network storage.
    """
    try:
        curr = os.stat(orig)
    except OSError:
        return False
    return curr.st_size == st.st_size and abs(curr.st_mtime - st.st_mtime) <= 1.0


def cleanup_old_temps(stem: str, now: float | None = None) -> None:
    """Delete leftover temp files for this stem older than 6 hours without a recovery marker.

    Matches <stem>.<pid>.<hex>.muxtmp.mkv. No PID liveness check is performed as container
    isolation and NFS make remote/recycled PIDs unreliable.
    """
    if artifact_store.exists(stem, RECOVERY_KIND):
        return
    dirname = os.path.dirname(stem) or "."
    base = os.path.basename(stem)
    pattern = re.compile(r"^" + re.escape(base) + r"\.\d+\.[0-9a-fA-F]+\.muxtmp\.mkv$")
    current_time = time.time() if now is None else now
    try:
        entries = os.listdir(dirname)
    except OSError:
        return
    for name in entries:
        if pattern.match(name):
            full_path = os.path.join(dirname, name)
            try:
                st = os.stat(full_path)
                if (current_time - st.st_mtime) > 6 * 3600:
                    os.remove(full_path)
            except OSError:
                # Pruning is best effort: a file that vanished between the walk and the stat is simply skipped.
                pass


def process(orig, apply):
    stem, ext = os.path.splitext(orig)
    if artifact_store.exists(stem, RECOVERY_KIND):
        # Checked before everything, even a valid stamp: the marker means the episode file
        # may be damaged and `.muxtmp.mkv(.recovered)` may be the only complete copy.
        # Touch nothing; keep the stage crashed so every pass reports INCOMPLETE.
        log(f"  WARNING: {os.path.basename(orig)}: recovery pending — not touching it; {recovery_hint(stem)}")
        if apply:
            try:
                write_stage(stem, "mux", "crashed", "recovery-pending")
            except OSError:
                # Nothing was executed here: a failed stage write only costs this pass its INCOMPLETE note.
                pass
        return "recovery-pending"
    state, reason = original_state(stem, video=orig)
    if state == media_select.ORIGINAL_PROBE_FAILED:
        # FAIL CLOSED (#307): the probe could not establish the original language (ffprobe
        # error/unknown). Touch nothing -- no mux, no sidecar rename, no stamp -- and let the
        # next pass re-probe; one probe failure must never carry an English original through
        # to publish.
        log(f"  skip (English-original probe failed, retry next pass): {os.path.basename(orig)}: {reason}")
        if apply:
            record_original_state(stem, state, reason)
        return "probe-failed"
    # ORIGINAL_ENGLISH publishes like a dub (#415).
    if apply:
        if artifact_store.exists(stem, PENDING) and not _finish_pending(stem):
            return "recovery-pending"
        cleanup_old_temps(stem)
    stamp = stem + STAMP_SUFFIX
    src = sub_source(stem)
    if apply and not _approved(stem, src):
        return _changed_subtitle(stem)
    if src is None:
        # A pre-#429 working copy at the delivered name (merge_pass adopts it through
        # --adopt; a direct mux run must too). A plan only reports what would be published.
        legacy = legacy_work_source(stem, orig, OUTPUT_MODE)
        if legacy is not None and not apply:
            src = legacy + names.WORK_EXT
        elif legacy is not None:
            src = adopt_legacy_work(stem, orig, OUTPUT_MODE)
    if src is None:
        # Publish consumes the working file, so a delivered episode has none left: report
        # it as delivered, not as an episode that never had a subtitle.
        if already_delivered(read_stamp(stamp), orig):
            return "already-sidecar" if OUTPUT_MODE == "sidecar" else "already-muxed"
        return "no-sub"
    if src.endswith(SRT_SUFFIX):
        # sub_source() falls back from .ass to .srt with no way to tell "no
        # signs ever existed" from "the signs build just failed" -- a failed
        # signs stage must never let the demoted dialogue-only .srt get
        # stamped as done, or a transient signs regression looks identical to
        # a genuinely signs-free episode forever after.
        signs_outcome = read_stages(stem).get("signs", {}).get("outcome")
        # "no-video"/"no-reference" are pass-like for merge_pass.sh's global
        # failed_stage() (repair legitimately has nothing to do yet), but the
        # signs stage only ever returns "no-video" when find_video() failed
        # DURING an attempted signs build -- that IS the regression S-8 guards
        # against, so only a bare "ok" (or no record at all, meaning signs
        # never ran) counts as safe to fall back to the dialogue-only .srt.
        if signs_outcome not in (None, "ok"):
            write_stage(stem, "mux", "build-error", "signs-regression-refused")
            return "signs-regression-refused"
    if OUTPUT_MODE == "sidecar":
        if already_delivered(read_stamp(stamp), orig, "sidecar"):
            return "already-sidecar"
        # Same order as mux mode: an episode that already shipped cannot be held back.
        if held_for_review(stem):
            return "held-for-review"
        return finalize_sidecar(orig, stem, src, stamp, apply)
    if already_delivered(read_stamp(stamp), orig, "mux"):
        return "already-muxed"  # stat-only, version-aware stamp is the ONLY guard
    # AFTER the stamp check, not before it (the plan sketched the reverse). An episode that
    # already shipped cannot be held back -- reporting a hold for it would inflate the
    # backlog count with episodes no review can affect, and hide "already-muxed" behind a
    # status the operator is meant to act on.
    if held_for_review(stem):
        return "held-for-review"
    if not has_room(_free_bytes(orig), os.path.getsize(orig)):
        log("  skip (low disk):", os.path.basename(orig))
        return "skip-no-room"
    out = temp_path(stem)
    final = stem + ".mkv"  # every episode ends as an mkv
    info = identify(orig)
    if not apply:
        _, dropped = build_cmd(info, orig, src, out)
        log(f"  PLAN mux {os.path.basename(orig)} ({ext}->mkv)  drop-tracks={dropped}")
        return "plan"
    stamped = False
    try:
        st = os.stat(orig)
        try:
            with _mux_input(stem, src) as approved:
                cmd, dropped = build_cmd(info, orig, approved, out)
                subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=1800, check=False)
        except _SubtitleChanged:
            return _changed_subtitle(stem)
        res = verify(orig, out)
        if not _approved(stem, src):
            if os.path.exists(out):
                os.remove(out)
            return _changed_subtitle(stem)
        if res != "ok":
            if os.path.exists(out):
                os.remove(out)
            write_stage(stem, "mux", "build-error", f"verify:{res}")
            return "verify-" + res
        if not _source_unchanged(orig, st):
            if os.path.exists(out):
                try:
                    os.remove(out)
                except OSError:
                    # Best effort: the re-mux below writes this path anyway.
                    pass
            if already_delivered(read_stamp(stamp), orig, "mux"):
                return "already-muxed"
            log(f"  ERROR: {os.path.basename(orig)} changed during mux — aborting replace")
            write_stage(stem, "mux", "refused", "source-changed")
            return "refused"
        os.chown(out, st.st_uid or MEDIA_UID, st.st_gid or MEDIA_GID)
        try:
            # Stamp BEFORE the rename, from the temp file: write_stamp stats the path it
            # is given, and os.replace / the EXDEV shutil.move fallback preserve size and
            # mtime (all _stamp_matches_file compares), so the stamp matches `final` once
            # `out` lands there. For an .mkv source final == orig, so a stamp failure AFTER
            # the rename would leave no copy to roll back to; failing before it leaves the
            # original untouched. If _finalize fails, the handler below removes this stamp
            # (existence-only readers must not see "done") and keeps `out`.
            write_stamp(stamp, out, stages=_stages_ran(stem, src), mode="mux")
            stamped = True
        except OSError as e:
            # The stamp is the ONLY record that a file is done (the ffprobe backstop is
            # gone), so don't install an unstamped mkv: that would re-mux every sweep.
            # Drop the temp output; orig is untouched and the next sweep retries cleanly.
            try:
                os.remove(out)
            except OSError:
                # Best effort: the temp output is `.muxtmp`-suffixed and swept by the next pass.
                pass
            log(
                f"  ERROR: muxed OK but stamp write FAILED ({e}) — {os.path.basename(orig)} "
                f"left untouched and will be re-muxed next sweep until the stamp can be written"
            )
            write_stage(stem, "mux", "unwritable", str(e))
            return "stamp-write-failed"
        if not _source_unchanged(orig, st):
            if stamped and not stamp_valid(read_stamp(stamp), orig):
                artifact_store.delete(stem, "done")
            if os.path.exists(out):
                try:
                    os.remove(out)
                except OSError:
                    # Best effort: `orig` is untouched and the next sweep retries cleanly.
                    pass
            if already_delivered(read_stamp(stamp), orig, "mux"):
                return "already-muxed"
            log(f"  ERROR: {os.path.basename(orig)} changed during mux — aborting replace")
            write_stage(stem, "mux", "refused", "source-changed")
            return "refused"
        if not _approved(stem, src):
            artifact_store.delete(stem, "done")
            os.remove(out)
            return _changed_subtitle(stem)
        _finalize(out, final)  # write the muxed mkv
        stamped = False  # renamed: the stamp is now valid, keep it whatever follows
        # Capture AFTER the new stamp is valid and the new video is in place, while the
        # assembled sidecar still exists (normal cleanup removes it just below).
        if _approved(stem, src):
            _record_quality(stem, src)
        # The stamp is written: the episode IS done. Cleanup failures from here on must not
        # reach the crashed path below — the next sweep returns already-muxed at the stamp
        # check before any write_stage, so a crashed record would never be cleared.
        try:
            if os.path.abspath(orig) != os.path.abspath(final) and os.path.exists(orig):
                try:
                    os.remove(orig)  # mp4->mkv: drop the OLD library link (partner survives)
                except OSError as e:
                    log(f"  WARNING: muxed and stamped, but removing {os.path.basename(orig)} failed ({e})")
            # ASS_SUFFIX + ".part": left by a SIGKILL during dub_signs_merge's install. The
            # house names are pre-#429 working copies (or a sidecar from before a switch to
            # mux mode): the embedded track replaces them.
            # Remove the intermediate SRT before the approved ASS. Removing ASS first
            # would change sub_source and make the revision check reject our own cleanup.
            for suff in (SRT_SUFFIX, ASS_SUFFIX, ASS_SUFFIX + ".part", *names.HOUSE_SUFFIXES):
                if suff in names.WORK_SUFFIXES and not _approved(stem, src):
                    continue
                try:
                    os.remove(stem + suff)
                except OSError:
                    # Leftovers of an install that already succeeded; a failed delete is swept next pass.
                    pass
            with open(stem + ".dubtitles.mux.log", "w") as f:
                f.write(f"muxed {os.path.basename(orig)} -> mkv; eng audio + Dubtitles default\n")
                f.write("dropped non-keep tracks: " + ", ".join(dropped) + "\n")
        except OSError as e:
            log(f"  WARNING: muxed and stamped, but post-stamp cleanup failed ({e})")
        log(f"  muxed ({ext}->mkv); dropped {len(dropped)} foreign track(s)")
        try:
            write_stage(stem, "mux", "ok")
        except Exception as e:  # noqa: BLE001 -- delivered + stamped: a store error must not mark it crashed
            # The rename is done and the stamp is valid: the next sweep returns already-muxed
            # at the stamp check before any write_stage could clear the record, so letting
            # this reach the crashed handler below would report the episode incomplete forever.
            log(f"  WARNING: muxed and stamped, but the mux 'ok' stage record could not be written ({e})")
        return "muxed"
    except Exception as e:  # noqa: BLE001
        if stamped:
            # written by THIS run for a rename that did not complete: not "done"
            artifact_store.delete(stem, "done")
        if isinstance(e, FinalizeCopyError) and os.path.exists(out):
            # a failed cross-device copy overwrites final (== orig for an .mkv) in place,
            # so `out` may now be the only complete copy: keep it
            # Marker FIRST (it must exist even if we die before the rename), naming both
            # places the copy may end up. While it exists process() refuses this episode.
            kept = out + ".recovered"
            try:
                artifact_store.put_text(
                    stem,
                    RECOVERY_KIND,
                    json.dumps({"kept": kept, "fallback": out, "at": time.time(), "why": "finalize failed"}),
                )
            except Exception as me:  # noqa: BLE001 - the marker is the safety net; report if it fails
                log(
                    f"  ERROR: could not write the recovery marker for {os.path.basename(stem)} ({me}) — "
                    "the next sweep will re-mux from a possibly damaged original and overwrite it; "
                    f"check the store directly: {_store_cli('kinds', '--stem', shlex.quote(stem))}"
                )
            # Move it aside: the next sweep rebuilds `out`, and cleanup_old_temps() deletes
            # orphan *.muxtmp.mkv. ".recovered" is not an .mkv, so neither mux's walk, Plex
            # nor that cleanup will touch it.
            try:
                os.replace(out, kept)
            except OSError:
                kept = out
            damaged = (
                f"the partial new {os.path.basename(final)} may be damaged and the original {os.path.basename(orig)} is intact"
                if os.path.abspath(orig) != os.path.abspath(final)
                else "the original may be damaged"
            )
            log(
                f"  WARNING: finalize failed; {kept} holds the only complete copy of the "
                f"muxed episode and {damaged}. To resolve: confirm {kept} "
                f"plays and move it over {final}; then {recovery_hint(stem)}"
            )
        elif os.path.exists(out):
            os.remove(out)
        log("  mux error:", e)
        write_stage(stem, "mux", "crashed", "mux-exception")
        return "error"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument(
        "--delivered",
        metavar="STEM",
        help="exit 0 when this stem is already delivered for the running OUTPUT_MODE; "
        "merge_pass.sh uses it to skip a delivered episode instead of re-assembling it",
    )
    ap.add_argument(
        "--english-original",
        metavar="STEM",
        help="classify one stem's original audio and record the verdict: exit 0 when it is "
        "all English (processed like a dub since #415), 1 when it is a dub show, 2 when the "
        "probe failed (fail closed: merge_pass.sh skips and retries next pass)",
    )
    ap.add_argument(
        "--adopt",
        metavar="STEM",
        help="exit 0 when this stem has a working subtitle to assemble or publish, adopting a "
        "pre-#429 working copy at the delivered name first (a copy); 1 when there is nothing to do",
    )
    ap.add_argument("paths", nargs="*", help="explicit video paths; else walk MUX_ROOTS")
    a = ap.parse_args(argv)
    if a.delivered:
        return 0 if delivered(a.delivered) else 1
    if a.adopt:
        return 0 if has_work(a.adopt) else 1
    if a.english_original:
        # Record skips here because they never reach publication. The shell requires
        # the printed verdict as well as the exit code before starting repair.
        state, reason = original_state(a.english_original)
        record_original_state(a.english_original, state, reason)
        print(state)
        if state == media_select.ORIGINAL_PROBE_FAILED:
            return 2
        return 0 if state == media_select.ORIGINAL_ENGLISH else 1
    if a.apply and os.geteuid() != 0:
        log("WARNING: not root — atomic replace may fail (mergerfs perms).")
    vids = list(a.paths)
    if not vids:
        for root in ROOTS:
            if not os.path.isdir(root):
                continue
            for dp, _, files in os.walk(root):
                vids += [os.path.join(dp, f) for f in files if f.lower().endswith((".mkv", ".mp4", ".m4v"))]
    counts = {}
    for v in vids:
        claim = claim_episode(v, inherited=8) if a.apply else None
        try:
            res = "claim-deferred" if a.apply and claim is None else process(v, a.apply)
        finally:
            if claim is not None:
                os.close(claim)
        counts[res] = counts.get(res, 0) + 1
        if res not in ("no-sub", "already-muxed", "already-sidecar"):
            log(f"{res}: {os.path.basename(v)}")
    # A listed name that matched nothing is almost always the display name where the
    # DIRECTORY BASENAME was wanted ("Cowboy Bebop" vs "Cowboy Bebop (1998) {tvdb-76885}").
    # show_for returns a non-empty string in that case, so the unresolved-show warning above
    # never fires: the gate is simply off, and silence is indistinguishable from success.
    for name in REVIEW_GATE_SHOWS:
        if name not in _shows_seen:
            log(
                f"  WARNING: REVIEW_GATE_SHOWS entry {name!r} never matched a show this sweep — "
                f"it must be the show's DIRECTORY name. Saw: {sorted(_shows_seen) or 'none'}"
            )
    log("SUMMARY", counts)


if __name__ == "__main__":
    sys.exit(main())
