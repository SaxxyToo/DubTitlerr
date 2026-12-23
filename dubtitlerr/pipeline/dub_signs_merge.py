#!/usr/bin/env python3
"""ASSEMBLE stage of the gold dubtitle builder.

Take the Whisper dub-dialogue sidecar (``<stem>.eng.dubtitles.srt.work``, produced by
generate.py) and merge it with the **signs, songs and credits** from the video's
own embedded English subtitle tracks into ONE ``.ass`` — so a single subtitle
track shows English-dub dialogue at the bottom *and* the positioned signs / song
karaoke / staff credits, all at once.

The classification is per-EVENT (by ASS style + positioning), not per-stream title:
many releases (e.g. One Pace) ship one *full* track mixing dialogue+signs+songs
plus a credits track, with no stream literally titled "Signs and Songs".

  KEEP  : events with \\k (song karaoke) or \\pos/\\move (positioned sign), and
          styles matching sign/song/caption/title/credit/translation/lyric/romaji
          (including a song's Kanji/Japanese/English siblings under an
          "Opening-"/"ED<N>-" style prefix, whatever language each one is in)
  DROP  : dialogue styles (main/flashback/thought/secondary/monologue/narration),
          player-support "warning" notices, and — inside a detected song span only
          — the whisper-transcribed dub cards, in favour of the fansub's own
          lyrics/translation kept above (see _song_spans; a dub re-sung in English
          would previously have replaced them, but nothing does on a Japanese OP)

For every ``…eng.dubtitles.srt.work`` it:
  1. finds the matching video,
  2. extracts each English ASS subtitle stream, keeps only sign/song/credit events,
  3. appends the dub dialogue under a clean bottom "Dubtitles" style,
  4. writes ``…eng.dubtitles.ass.work`` and removes the redundant working ``.srt`` (publish swaps it into place, #429).

Idempotent. Env: MERGE_ROOTS (colon list), MEDIA_UID/GID, SUB_LANGS
(comma list of accepted subtitle languages, default eng,und).
Requires ffmpeg/ffprobe + pysubs2.  Built with help of Claude (Anthropic).
"""

import bisect
import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import Counter

import pysubs2

from dubtitlerr.core import names, picture_subs
from dubtitlerr.core import song_spans as song_spans_core
from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.core.common import (
    KARAOKE,
    MEDIA_GID,
    MEDIA_UID,
    POSITIONED,
    SONG_FAMILY_STYLE,
    _load_stream_events,
    dialogue_intervals,
    find_video,
    log,
    out_for,
    signs_plan_without,
    signs_sub_streams,
    signs_track_dedicated,
    signs_track_is_text,
    write_stage,
)
from dubtitlerr.core.common import extract_sub as extract
from dubtitlerr.pipeline import ass_resample, dialogue_style

SAFE_FONTS = {
    "Arial",
    "Arial Black",
    "Verdana",
    "Tahoma",
    "Trebuchet MS",
    "Georgia",
    "Times New Roman",
    "Calibri",
    "Segoe UI",
    "Open Sans",
    "Roboto",
}
SAFE_FONTS_LOWER = {f.lower() for f in SAFE_FONTS}


def safe_style_font(style_name, styles):
    """True when a sign's style names a font the client has without the release's own fonts (#422).

    The sidecar .ass carries no fonts. A sign typeset in the release's own face renders in a
    fallback face, and a per-syllable OP/ED karaoke (one positioned event per syllable -- 11,900 events in
    one file) comes out overlapping. Only safe-font styles are kept (or, with embed_style_font,
    a style whose font the video carries as an attachment); a style with no definition or no
    font name falls back to the player's default and is kept.
    """
    sty = styles.get(style_name) if styles else None
    if sty is None:
        return True
    font = (getattr(sty, "fontname", "") or "").strip().lstrip("@")
    return not font or font.lower() in SAFE_FONTS_LOWER


_UU_ALPHABET = "".join(chr(33 + i) for i in range(64))


def uuencode_font(data, width=80):
    """One ``[Fonts]`` payload: three bytes per four characters, each ``chr(33 + value)`` --
    the encoding libass decodes (``(c - 33) & 63``), wrapped at ``width`` (#422)."""
    out = []
    for i in range(0, len(data), 3):
        chunk = data[i : i + 3]
        value = int.from_bytes(chunk + b"\0" * (3 - len(chunk)), "big")
        chars = (
            _UU_ALPHABET[(value >> 18) & 63],
            _UU_ALPHABET[(value >> 12) & 63],
            _UU_ALPHABET[(value >> 6) & 63],
            _UU_ALPHABET[value & 63],
        )
        out.append("".join(chars[: len(chunk) + 1]))
    text = "".join(out)
    return [text[i : i + width] for i in range(0, len(text), width)]


def attachment_filenames(video):
    """The video's attachment file names in stream order (ffmpeg's ``-dump_attachment:t:N``
    index) -- the order ``resolve_dialogue_font`` does not need but the dump does."""
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "t",
                "-show_entries",
                "stream=index:stream_tags=filename",
                "-of",
                "json",
                video,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        if r.returncode == 0:
            return [((s.get("tags") or {}).get("filename") or "") for s in json.loads(r.stdout).get("streams", [])]
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return []


def extract_attachment(video, ordinal):
    """The bytes of the ordinal-th attachment of the video, or None (#422)."""
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "attachment.bin")
        try:
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    f"-dump_attachment:t:{ordinal}",
                    out,
                    "-i",
                    video,
                    "-t",
                    "0",
                    "-f",
                    "null",
                    "-",
                ],
                capture_output=True,
                stdin=subprocess.DEVNULL,
                timeout=60,
            )
            with open(out, "rb") as f:
                return f.read() or None
        except (OSError, subprocess.SubprocessError):
            return None


def embed_style_font(style_name, styles, video, attachments, cache):
    """True when a non-safe sign font can be carried in the sidecar's ``[Fonts]`` section (#422).

    The release's own font is looked up among the video's attachments (normalised name, as the
    dialogue font is), its bytes are uuencoded into ``cache``; False when the video does not
    carry it (the event is then dropped, as in #430).
    """
    sty = styles.get(style_name) if styles else None
    font = ((getattr(sty, "fontname", "") or "").strip().lstrip("@")) if sty is not None else ""
    key = font.lower()
    if key in cache:
        return cache[key] is not None
    norm = _normalize_font_token(font)
    data = None
    name = None
    if norm:
        for i, att in enumerate(attachments):
            if norm in _normalize_font_token(att):
                data = extract_attachment(video, i)
                name = att
                if data:
                    break
    cache[key] = (name, uuencode_font(data)) if data else None
    return cache[key] is not None


# Arial is the client-safe default: fontconfig aliases it to the metric-compatible
# Liberation Sans on Linux, and Windows/macOS/Android all carry a compatible grotesque.
# Trebuchet MS has no metric-compatible substitute outside Windows, so a client without
# it reflows the line at a different width.
DEFAULT_DUB_FONT = dialogue_style.DEFAULT_FONT

_STYLE_WORDS = {
    "regular",
    "bold",
    "italic",
    "oblique",
    "medium",
    "light",
    "semibold",
    "demibold",
    "black",
    "heavy",
    "thin",
}


def _normalize_font_token(s):
    if not s:
        return ""
    s = s.lstrip("@")
    s = re.sub(r"\.(?:ttf|otf|ttc|woff2?|eot)$", "", s, flags=re.I)
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", s)
    s = s.lower()
    s = re.sub(r"[^\w]+|_", " ", s)
    words = [w for w in s.split() if w not in _STYLE_WORDS]
    return "".join(words)


def list_attachment_filenames(video):
    """List attachment filenames carried by the video file via mkvmerge or ffprobe."""
    try:
        r = subprocess.run(
            ["mkvmerge", "-J", video],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        if r.returncode == 0:
            data = json.loads(r.stdout)
            atts = [att.get("file_name", "") for att in data.get("attachments", []) if att.get("file_name")]
            if atts:
                return atts
    except Exception:  # noqa: BLE001, S110
        # No usable attachment list from mkvmerge: fall through to the ffprobe probe below.
        pass
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=index:stream_tags=filename",
                "-select_streams",
                "t",
                "-of",
                "json",
                video,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
        if r.returncode == 0:
            streams = json.loads(r.stdout).get("streams", [])
            return [(st.get("tags") or {}).get("filename", "") for st in streams if (st.get("tags") or {}).get("filename")]
    except Exception:  # noqa: BLE001, S110
        # Probe failed or carried no filenames: the caller treats that as 'no attachments'.
        pass
    return []


def _track_dialogue_font(track):
    dialogue_events = [
        ev
        for ev in track["src_events"]
        if not keep_event(ev) and not ev.is_comment and ev.plaintext.strip() and not STRONG_DROP_STYLE.search(ev.style or "")
    ]
    if not dialogue_events:
        return None
    counts = Counter(ev.style for ev in dialogue_events if ev.style and ev.style in track["subs"].styles)
    if not counts:
        return None
    top_style = counts.most_common(1)[0][0]
    raw_font = track["subs"].styles[top_style].fontname or ""
    clean_font = raw_font.lstrip("@").strip()
    return clean_font if clean_font else None


def resolve_dialogue_font(video, loaded_tracks, primary_track):
    candidate_font = None
    if primary_track:
        candidate_font = _track_dialogue_font(primary_track)
    if not candidate_font:
        for t in loaded_tracks:
            if t is not primary_track:
                candidate_font = _track_dialogue_font(t)
                if candidate_font:
                    break

    if not candidate_font:
        return DEFAULT_DUB_FONT

    attachments = list_attachment_filenames(video)
    norm_font = _normalize_font_token(candidate_font)
    font_attached = False
    if norm_font:
        for att in attachments:
            norm_att = _normalize_font_token(att)
            if norm_att and (norm_font in norm_att):
                font_attached = True
                break

    if font_attached:
        return candidate_font

    if candidate_font.lower() in SAFE_FONTS_LOWER:
        return candidate_font

    log(f"  font '{candidate_font}' not attached and not in safe set — falling back to {DEFAULT_DUB_FONT}")
    return DEFAULT_DUB_FONT


ROOTS = os.environ.get("MERGE_ROOTS", "/data/media/anime-tv").split(":")
# The working srt generate writes (#429). DUB_SUFFIX is retired: a stored old value would
# point the merge at the delivered file, which only publish may replace.
SUFFIX = names.WORK_SRT
SUB_LANGS = set(os.environ.get("SUB_LANGS", "eng,en,und,").split(","))

DRAWING_TAG = re.compile(r"\\p[1-9]")
CLIP_TAG = re.compile(r"\\i?clip\(")
ANIMATED = re.compile(r"\\t\(|\\fade?\(|\\move\(")
# Any explicit placement in a line from a plain-text signs track (#414); a line without one is lifted to the top.
PLACED = re.compile(r"\\(?:pos|move)\(|\\an?\d")
# KARAOKE and POSITIONED are common's: is_dialogue_event() applies the same two tests when it
# picks repair references, and two copies of one regex had already drifted into carrying the
# same typo.
#
# HARD_SIGN_TAG: a tag that places, draws, clips or transforms -- something a line of dialogue
# has no use for. What is left of POSITIONED/ANIMATED once these are taken out is a bare
# alignment (\an8) or a bare fade, and fansub DIALOGUE carries both: \an8 moves a line clear
# of a sign, \fad softens a scene change. See keep_event()'s mixed_track rule.
HARD_SIGN_TAG = re.compile(r"\\(?:pos|move|t)\(")
# KEEP the Japanese romaji karaoke (top) + signs/credits + the fansub's own English song
# TRANSLATION. Reversed 2026-09-02: the translation used to be dropped on the assumption that
# whisper's transcribed English-dub lyrics would replace it, which only holds if the dub
# re-sings the song in English. Measured on SAO S01E02 (opening sung in Japanese): whisper
# mangles the Japanese into pseudo-romaji and then invents English outright (avg_logprob
# -1.7 to -4.1 against -0.3/-0.7 for ordinary dialogue) -- nothing replaces the translation
# that was thrown away, and hallucination lands in its place. See _song_spans() below,
# which now drops those whisper cards from the dub track instead.
KEEP_STYLE = re.compile(r"karaoke|sign|song|caption|title|credit|note|lyric|romaji|kashi|insert", re.I)
# A song's per-language sibling styles don't all carry a common keyword -- SAO's own wiki
# names them "Opening-Romaji-L1", "Opening-Kanji-L1", "ED1-Romaji", "ED1-Japanese",
# "ED1-English": the Romaji one matches KEEP_STYLE's "romaji" already, but Kanji/Japanese/
# English siblings match nothing there and fell through to "assume dialogue, drop" -- half
# of each song's on-screen text was silently missing. The "Opening-"/"ED<N>-" prefix
# convention covers the whole family regardless of which language suffix a given release
# uses, without needing to enumerate every language name.
# SONG_FAMILY_STYLE now lives in common (one definition with is_dialogue_event): an OP/ED token
# anywhere in the style name, not only the "Opening-"/"ED<N>-" prefix described above.
# STRONG_DROP_STYLE: an unambiguous role, independent of the release's own style-naming
# quirks -- a "Warning" style is a player-support notice, never actual signs content, and
# wins even over a keep-signal tag.
STRONG_DROP_STYLE = re.compile(r"warning", re.I)
# WEAK_DROP_STYLE: a GUESS that a style name means plain dialogue. Real releases reuse
# "Default" for both a dialogue track AND a signs/songs track depending on the group's
# own convention (MARRIAGETOXIN S01E01: the signs/songs track's own style is "Default"),
# so this guess must yield to an unambiguous tag signal (\pos/\move/\k/\p) rather than
# overriding it -- see keep_event().
WEAK_DROP_STYLE = re.compile(r"main|dialog|default|flashback|thought|secondary|monolog|narrat|italics|^alt", re.I)


def keep_event(ev, mixed_track=False, named_signs_track=False):
    """True if this is a sign / song-romaji / caption / credit (not dialogue, and not the
    fansub English song translation — that's replaced by the transcribed Dubtitles).

    ``mixed_track`` says the event comes from a track that did NOT name itself as the signs
    track, i.e. the release's dialogue track read for whatever signs it also carries. There,
    on a dialogue-named style, a bare alignment or fade is not sign evidence: measured over
    the first episode of 27 shows, every such event was a line of dialogue (Berserk (1997)
    and JUJUTSU KAISEN, ten lines) and shipped as a "sign" over the dub. Only a tag that
    places, draws, clips or transforms overrides the style guess there.

    The rule stops at dialogue-named styles on purpose. The same bare \\fad is the ONLY thing
    keeping 239 English song-translation lines in that sample ("OP English", "ED_Eng", "op",
    "OP1"), so treating it as non-evidence everywhere would delete them. And it stops at mixed
    tracks: a curated signs track reuses "Default" for signs (MARRIAGETOXIN S01E01), and no
    measurement says a bare \\an8 there is dialogue."""
    if ev.is_comment:
        return False
    if not ev.plaintext.strip():
        return False
    style = ev.style or ""
    if STRONG_DROP_STYLE.search(style):
        return False
    if named_signs_track:
        # The release curated this track as its signs and songs, so there is no dialogue to
        # pick around and nothing below is worth guessing. Measured on 19 such tracks: the
        # guesses dropped 57 live events from three of them and every one was a real sign
        # or song line (Chainsaw Man's opening translation on a style named just "OP",
        # Steins;Gate's phone-screen signs, Devilman Crybaby's typeset name cards).
        return True
    if SONG_FAMILY_STYLE.search(style):  # Opening-/ED<N>- sibling, any language -> keep
        return True
    t = ev.text
    hard = bool(KARAOKE.search(t) or DRAWING_TAG.search(t) or CLIP_TAG.search(t) or HARD_SIGN_TAG.search(t))
    tagged = hard if mixed_track else bool(hard or POSITIONED.search(t) or ANIMATED.search(t))
    if WEAK_DROP_STYLE.search(style) and not tagged:  # a style-name GUESS, only when nothing else says otherwise
        return False
    if KARAOKE.search(t):  # Japanese romaji karaoke (top) -> keep
        return True
    if DRAWING_TAG.search(t) or CLIP_TAG.search(t):  # vector-drawn sign or clipped sign -> keep
        return True
    if POSITIONED.search(t) or ANIMATED.search(t):  # positioned/animated sign -> keep
        return True  # (ANIMATED's \move overlaps POSITIONED; merged into one check)
    if KEEP_STYLE.search(style):
        return True
    return False  # unknown plain event, no tag, no keep-style -> assume dialogue, Whisper has it


# Song events inside one OP/ED are timed syllable-by-syllable (SAO E02: 2,142 separate
# events for one opening) but still fall inside the one span that matters. Adjacent events
# this close together merge into the same span; the OP and ED themselves are minutes apart
# and stay separate spans, so ordinary dialogue between them is untouched.
SONG_SPAN_MERGE_GAP_MS = 2000


def _song_spans(kept_events):
    """Merged (start, end) ms intervals covered by song-family-styled kept events -- the
    OP/ED's own timespan(s), independent of how many per-syllable events make one up.

    Empty on a track whose signs stream carries no song-family styles, which is what makes
    the drop below a no-op there without a separate guard.

    MEASURED 2026-09-02, correcting this docstring's original claim that One Pace had "no
    chapters, no OP/ED at all": most One Pace seasons do produce no spans, but S17 and S27
    do. S27's signs track yields three spans covering 18.6-145.2s and drops 25-26 dub cards
    per episode; S17 yields two spans and drops 2-4. The dropped cards were inspected and
    are whisper's song output -- raw Japanese lyrics, bilingual mush ("So決めたこと悔いはない
    Oh I know what I'm supposed to do"), and invented English ("Let's start with the new
    world") -- so the drop is doing its job there. But "no-op on One Pace" was never true,
    and the library's largest show was carrying this behaviour unmeasured."""
    spans = sorted((ev.start, ev.end) for ev in kept_events if SONG_FAMILY_STYLE.search(ev.style or ""))
    merged: list = []
    for start, end in spans:
        if merged and start <= merged[-1][1] + SONG_SPAN_MERGE_GAP_MS:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def _overlaps_any(start, end, spans):
    return any(start < s_end and end > s_start for s_start, s_end in spans)


# A dub card inside a song is kept only when reference dialogue lies under at least this much of
# it: a brush at the card's edge is timing slop, not someone talking.
SONG_DIALOGUE_MIN_OVERLAP_MS = 300
# ...and a dropped card this close before a kept one, with no sentence-final punctuation, is the
# start of that same sentence.
SONG_SENTENCE_GAP_MS = 300
SONG_SENTENCE_START_WORDS = 3
SONG_SENTENCE_START_CARDS = 2


def _overlap_ms(start, end, spans):
    return max((min(end, b) - max(start, a) for a, b in spans), default=0)


def _reference_dialogue_ms(video, cards):
    """(start_ms, end_ms) of every reference dialogue line: the release's English subtitles for the
    Japanese audio, signs/songs/lyrics excluded. Dub captions are skipped, by title or by comparing words
    with the dub's ``cards`` (#479). [] when there is none or it cannot be read -- the caller then drops the
    whole song span."""
    from dubtitlerr.core import reftracks

    try:
        sample = " ".join(c.plaintext for c in cards)
        indices = [t.index for t in reftracks.references(video, sample_text=sample)]
        return [(int(a * 1000), int(b * 1000)) for a, b, _t in dialogue_intervals(video, indices)]
    except Exception as e:  # noqa: BLE001 - a reference that cannot be read must not fail the merge
        log(f"  reference dialogue unreadable ({e}); song spans drop every dub card")
        return []


def signs_merge_enabled():
    """SIGNS_MERGE (default off, #425): merge the release's signs and songs into the dub .ass.

    Off, every episode ships as the dialogue-only .srt, the path a signs-free episode already
    takes. The 0.7.2 pilot measured more harm than help: karaoke tracks of 8-14k events
    (6-14 MB sidecars) and plain-style lines stacked under the dub line."""
    val = os.environ.get("SIGNS_MERGE", "0").strip().lower()
    return val not in {"0", "no", "false", "off", ""}


def _song_family(style):
    """ "op" or "ed" for a song-family style (SONG_FAMILY_STYLE), else None. Used by the
    cross-track dedup so an opening's line never deduplicates against an ending's."""
    m = SONG_FAMILY_STYLE.search(style or "")
    if not m:
        return None
    return "op" if m.group(1).lower() in ("op", "opening") else "ed"


def _is_cjk_or_hangul(text):
    for ch in text:
        cp = ord(ch)
        if (
            0x3040 <= cp <= 0x309F
            or 0x30A0 <= cp <= 0x30FF
            or 0x4E00 <= cp <= 0x9FFF
            or 0x3400 <= cp <= 0x4DBF
            or 0xAC00 <= cp <= 0xD7AF
            or 0x1100 <= cp <= 0x11FF
        ):
            return True
    return False


def _is_latin(text):
    for ch in text:
        if "a" <= ch.lower() <= "z":
            return True
    return False


def _song_lang_hint(style):
    if not style:
        return None
    s = style.lower()
    if re.search(r"romaji|romanized|roma(?!n)", s):
        return "romaji"
    if re.search(r"english|translation|trans|eng", s):
        return "english"
    if re.search(r"kanji|japanese|jap|nihongo", s):
        return "kanji"
    return None


def _normalize_sign_plaintext(text):
    t = re.sub(r"\{[^}]*\}", "", text or "")
    t = re.sub(r"\\[Nnh]", "", t)
    return "".join(ch for ch in t.lower() if ch.isalnum())


def _plain_words(text):
    t = re.sub(r"\{[^}]*\}", "", text or "")
    return re.findall(r"[^\W_]+", re.sub(r"\\[Nnh]", " ", t).lower())


def _drawing_path(text):
    """The m/l/b path of a \\p drawing, whitespace-normalised, for comparing drawings that carry no \\pos."""
    return " ".join(re.sub(r"\{[^}]*\}", "", text or "").split())


LONG_EVENT_MS = 10_000


def _parse_playres(value, default):
    """An ASS PlayRes header as a positive int; ``default`` for anything else. Real files write "1920.0" or pad it."""
    try:
        n = int(float(str(value).strip()))
    except (TypeError, ValueError, OverflowError):
        return default
    return n if n > 0 else default


def video_size(video):
    """(width, height) of the video stream, or None when ffprobe cannot say.

    This is the space the delivered script should be authored in: every source track is
    resampled into it before anything is classified or compared, so a track that declares
    1920x1080 and a track that declares 1280x720 stop meaning different things. None keeps the
    old behaviour -- work in whatever the base track declares, 384x288 when it declares nothing.
    """
    try:
        r = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height",
                "-of",
                "csv=p=0",
                video,
            ],
            capture_output=True,
            text=True,
            stdin=subprocess.DEVNULL,
            timeout=60,
        )
        w, h = (r.stdout or "").strip().splitlines()[0].split(",")[:2]
        width, height = int(float(w)), int(float(h))
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None
    return (width, height) if width > 0 and height > 0 else None


def _get_pos(text):
    m = re.search(r"\\pos\(\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*\)", text or "")
    if m:
        return float(m.group(1)), float(m.group(2))
    return None


# debt: cross-track dedup matches by time overlap and normalized text/type without comparing
# spatial coordinates (\pos(x, y) / clip rects). If two distinct identical signs appear at the
# same time in different positions (e.g. two simultaneous character nametags reading "Staff"),
# or two concurrent independent vector drawings share a time window, the secondary track's
# event will be dropped as a duplicate of the primary's. Distinguishing co-occurring identical
# signs/drawings requires coordinate-space bounding-box comparison (deferred to V3 coordinate
# transform work).
def _events_match(p, s, play_res=None):
    dur_p = max(0, p.end - p.start)
    dur_s = max(0, s.end - s.start)
    min_dur = min(dur_p, dur_s)
    if min_dur <= 0:
        if p.start != s.start:
            return False
    else:
        overlap = max(0, min(p.end, s.end) - max(p.start, s.start))
        if overlap < 0.5 * min_dur:
            return False

    fam_p = _song_family(p.style)
    fam_s = _song_family(s.style)
    is_song_p = bool(KARAOKE.search(p.text)) or (fam_p is not None)
    is_song_s = bool(KARAOKE.search(s.text)) or (fam_s is not None)
    if is_song_p or is_song_s:
        if not (is_song_p and is_song_s):
            return False
        if fam_p and fam_s and fam_p != fam_s:
            return False
        hint_p = _song_lang_hint(p.style)
        hint_s = _song_lang_hint(s.style)
        if hint_p and hint_s and hint_p != hint_s:
            return False
        norm_p = _normalize_sign_plaintext(p.text)
        norm_s = _normalize_sign_plaintext(s.text)
        if not norm_p and not norm_s:
            return True
        if not norm_p or not norm_s:
            return False
        cjk_p = _is_cjk_or_hangul(norm_p)
        cjk_s = _is_cjk_or_hangul(norm_s)
        lat_p = _is_latin(norm_p)
        lat_s = _is_latin(norm_s)
        if (cjk_p and lat_s) or (lat_p and cjk_s):
            return False
        if difflib.SequenceMatcher(None, norm_p, norm_s).ratio() < 0.85:
            return False
        # One whole word swapped in a repeated chorus line scores ~0.93 as a string: same word count, a
        # word that is not merely a misspelling of its counterpart means a different line.
        words_p, words_s = _plain_words(p.text), _plain_words(s.text)
        if len(words_p) == len(words_s) >= 2:
            return all(difflib.SequenceMatcher(None, a, b).ratio() >= 0.5 for a, b in zip(words_p, words_s))
        return True

    draw_p = bool(DRAWING_TAG.search(p.text or ""))
    draw_s = bool(DRAWING_TAG.search(s.text or ""))
    if draw_p or draw_s:
        if not (draw_p and draw_s):
            return False
        pos_p = _get_pos(p.text)
        pos_s = _get_pos(s.text)
        if pos_p and pos_s:
            pw, ph = play_res if play_res else (1280, 720)
            dx = abs(pos_p[0] - pos_s[0])
            dy = abs(pos_p[1] - pos_s[1])
            return (dx <= 0.10 * pw) and (dy <= 0.10 * ph)
        if not pos_p and not pos_s:
            return _drawing_path(p.text) == _drawing_path(s.text)
        return True

    norm_p = _normalize_sign_plaintext(p.text)
    norm_s = _normalize_sign_plaintext(s.text)
    return norm_p == norm_s


MERGE_MAX_CHARS = 84  # two 42-character lines: the biggest a merged card may be
MERGE_GAP_S = 0.9  # beyond this the two source lines are separate utterances; source
# tracks routinely leave 0.6-0.9 s between lines of ONE sentence ("I" / "did.",
# "Thank" / "you for" / "saving me!"), so 0.5 s left the sentence fragmented
_SENT_END = (".", "!", "?", "\u2026")


def _merge_short_source_lines(cards):
    """Join a source track's own line breaks back into balanced cards.

    A source subtitle breaks a sentence across lines ('Some' / 'kind of object that
    amplifies alchemical reactions tenfold'). Shipped line-by-line that reads as
    fragmentation -- FMAB 456 one-word cards, Monster 341, Apothecary 463 after the
    v0.5.0 text re-derive. A line merges into the previous one when it continues the
    sentence (the previous does not end a sentence and neither line carries a turn
    marker), the gap between them is a within-sentence gap, and the joined text fits
    two 42-character lines. Where the merged card wraps is the line-break rules' call.
    """
    out = []
    for ev in cards:
        text = (ev.text or "").strip()
        if out and text:
            prev = out[-1]
            ptext = (prev.text or "").rstrip()
            gap = (ev.start - prev.end) / 1000.0
            continues = not ptext.endswith(_SENT_END) and not ptext.endswith(("-", "\u2013", "\u2014"))
            same_speaker = not text.startswith("- ")
            joined = ptext + " " + text
            if continues and same_speaker and 0 <= gap <= MERGE_GAP_S and len(joined.replace("\\N", " ")) <= MERGE_MAX_CHARS:
                prev.text = joined
                prev.end = max(prev.end, ev.end)
                continue
        out.append(ev)
    return out


def _song_card_keep(cards, song_spans, spoken):
    """``(keep, in_song)``, one flag per dub card: which cards survive the release's songs."""
    # Song spans: a dub card inside an opening or ending is whisper hearing the song -- unless the
    # release's own dialogue track has a line under it. Measured 2026-11-18 on 30 regenerated
    # episodes: of 493 cards inside a song, the fansub had dialogue under 5 (four real lines over
    # Frieren S01E28's ending) and lyrics only under 488. With no reference dialogue at all, nothing
    # tells a line from a lyric, and the whole span drops as it always did.
    keep = [True] * len(cards)
    in_song = [_overlaps_any(ev.start, ev.end, song_spans) for ev in cards]
    if any(in_song):
        for i, ev in enumerate(cards):
            if in_song[i]:
                keep[i] = bool(spoken) and _overlap_ms(ev.start, ev.end, spoken) >= SONG_DIALOGUE_MIN_OVERLAP_MS
        # A sentence whose opening words whisper stretched back into the song: "Denken," and "the
        # Imperial" ran straight into a kept "Mage, I know all about you." (Frieren S01E28). A dropped
        # card with no sentence-final punctuation that runs straight into a kept one is its start.
        # Only a SHORT stretched start (<= SONG_SENTENCE_START_WORDS words, at most
        # SONG_SENTENCE_START_CARDS cards back): unpunctuated back-to-back lyric lines would
        # otherwise chain all the way back through the song (Angel Beats! S01E01, legacy subtitle).
        chain = 0
        for i in range(len(cards) - 2, -1, -1):
            if not keep[i + 1] or not in_song[i + 1]:
                chain = 0
            if (
                in_song[i]
                and not keep[i]
                and keep[i + 1]
                and chain < SONG_SENTENCE_START_CARDS
                and cards[i + 1].start - cards[i].end <= SONG_SENTENCE_GAP_MS
                and len(cards[i].plaintext.split()) <= SONG_SENTENCE_START_WORDS
                and not cards[i].plaintext.rstrip().endswith((".", "!", "?", "\u2026", "\u266a"))
            ):
                keep[i] = True
                chain += 1
            elif not keep[i]:
                chain = 0
    return keep, in_song


def _dubtitles_style(play_y, fontname):
    """The bottom dialogue style, sized for a script ``play_y`` units high."""
    met = dialogue_style.metrics(play_y)
    st = pysubs2.SSAStyle()
    st.fontname = fontname
    st.fontsize = int(met["fontsize"])
    st.bold = True
    st.primarycolor = pysubs2.Color(255, 255, 255)
    st.outlinecolor = pysubs2.Color(0, 0, 0)
    st.outline = float(met["outline"])
    st.shadow = float(met["shadow"])
    st.backcolor = pysubs2.Color(0, 0, 0, 128)
    st.alignment = pysubs2.Alignment.BOTTOM_CENTER
    st.marginv = int(met["marginv"])
    return st


LYRICS_STYLE = "Lyrics"
SIGNS_STYLE = "Signs"
TOP_MIN_MS = 500  # shorter events are animation frames, not a line anyone reads
TOP_REPEAT_GAP_MS = 500  # the same text again this soon is another layer or frame of one line
SIGN_TOGETHER_MS = 300  # pieces that appear this close together are one sign, typeset in parts
SIGN_MAX_AT_ONCE = 2  # blocks at the top at one time; more would cover the picture
SIGN_MAX_CHARS = 600  # Attack on Titan's info cards run to 460; a longer block is a page of props
SIGN_LONG_CHARS = 120  # from here the block is set smaller, so an info card stays a few lines
# A signs track has a line under few dub cards; one under this share of them is full dialogue
# with a misleading title (Demon Slayer: one "signs" track holds 537 lines).
SIGN_DIALOGUE_SHARE = 0.4
_ENGLISH_LYRIC = re.compile(r"(?:^|[^a-z])(?:tl|tlt)(?=$|[^a-z])|(?:op|ed)\d*tlt?(?=$|[^a-z])", re.I)  # "Op TL", "EDTL"
_PLACE_Y = re.compile(r"\\(?:pos|move)\(\s*[-\d.]+\s*,\s*([-\d.]+)")


def _merge_repeats(rows):
    """``[start, end, text, y]`` rows with one entry per showing: layers and frames of a text join."""
    out, last = [], {}
    for start, end, text, y in sorted(rows, key=lambda r: r[:3]):
        seen = last.get(text)
        if seen and start <= seen[1] + TOP_REPEAT_GAP_MS:
            seen[1] = max(seen[1], end)
        else:
            last[text] = [start, end, text, y]
            out.append(last[text])
    return [r for r in out if r[1] - r[0] >= TOP_MIN_MS]


def _visible(ev):
    """The event's readable text on one line, or "" for a drawing, a comment or no Latin text."""
    text = " ".join(ev.plaintext.split())
    return text if not ev.is_drawing and not ev.is_comment and _is_latin(text) else ""


def _sign_lines(ev):
    """The event's readable lines. A line of one or two repeated letters is a texture drawn with a
    symbol font ("bbbbbbbb" under Attack on Titan's info cards), not text."""
    lines = [" ".join(ln.split()) for ln in ev.plaintext.split("\n")]
    return [ln for ln in lines if ln and not (len(ln) >= 5 and len({c for c in ln.lower() if c.isalnum()}) <= 2)]


def _flow(lines):
    """Join a sign's typeset lines into sentences, so a paragraph wraps to the screen. A line with
    no closing mark before a capital or a digit is a heading, and keeps its own line."""
    out = []
    for ln in lines:
        if out and (out[-1][-1] in ".,;:!?-\u2026\u2014" or ln[0].islower()):
            out[-1] += " " + ln
        else:
            out.append(ln)
    return out


def _english_lyric_style(style):
    return _song_lang_hint(style) == "english" or bool(_ENGLISH_LYRIC.search(style or ""))


# Words that make a lyric English. Measured over every OP/ED style in the gold set: at least 60% of
# an English song's lines hold one, against at most 45% of a romaji song's.
_ENGLISH_WORDS = frozenset(
    "the a an of to in is are was i i'm you your my me we it and that this for on with not don't be will all have can no "
    "what so but as if at from when just like never now our its i'll there up let".split()
)
LYRIC_ENGLISH_LINES = 0.55
LYRIC_ENGLISH_WORDS = 0.2
LYRIC_MIN_LINES = 3  # fewer distinct lines are too little to tell a language from


def _reads_as_english(lines):
    """True when a song whose style names no language ("Death Note OP") has English lyrics."""
    lines = {ln for ln in lines if " " in ln}
    words = [re.findall(r"[a-z']+", ln.lower().replace("\u2019", "'")) for ln in lines]
    total = sum(map(len, words))
    if len(lines) < LYRIC_MIN_LINES or not total:
        return False
    return (
        sum(any(w in _ENGLISH_WORDS for w in ws) for ws in words) >= LYRIC_ENGLISH_LINES * len(lines)
        and sum(w in _ENGLISH_WORDS for ws in words for w in ws) >= LYRIC_ENGLISH_WORDS * total
    )


def plain_lyrics(events):
    """``[(start, end, text)]``: one track's English lyric lines, each once, in time order.

    A style counts when the release labels it English ("ED01 Eng", "OP - English", "Op TL"), or
    names no language and its lines read as English ("Death Note OP"). Romaji never does. A
    lyric is drawn as many events -- outline layers, clipped colour bands, frames -- so repeats of
    one text merge into one line, and drawings go. A style that is mostly single words is a song
    animated word by word: only its whole lines are kept. A piece of a longer line on screen at the
    same time is dropped."""
    by_style = {}
    for ev in events:
        text = _visible(ev)
        if text and SONG_FAMILY_STYLE.search(ev.style or "") and _song_lang_hint(ev.style) in (None, "english"):
            by_style.setdefault(ev.style, []).append((int(ev.start), int(ev.end), text, 0))
    lines = []
    for style, rows in by_style.items():
        texts = {r[2] for r in rows}
        if not _english_lyric_style(style) and not _reads_as_english(texts):
            continue
        word_by_word = sum(" " not in t for t in texts) * 2 > len(texts)
        lines += _merge_repeats([r for r in rows if " " in r[2] or not word_by_word])
    out = set()
    for a in lines:
        if not any(a[2] in b[2] and len(a[2]) < len(b[2]) and a[0] < b[1] and b[0] < a[1] for b in lines):
            out.add((a[0], a[1], a[2]))
    return sorted(out)


def plain_signs(events, cards):
    """``[(start, end, text)]``: one track's translated on-screen text, as plain blocks.

    Signs, letters, titles, info cards. Pieces that appear together are one sign typeset in parts,
    so they join, top to bottom. ``cards`` are the dub's: a track with a line under too many of
    them is dialogue whatever its title says, and gives nothing."""
    rows = []
    for ev in events:
        text = "\n".join(_sign_lines(ev)) if _visible(ev) else ""
        if len(text) < 2 or SONG_FAMILY_STYLE.search(ev.style or "") or _song_lang_hint(ev.style) in ("romaji", "kanji"):
            continue
        if (
            KARAOKE.search(ev.text)
            or song_spans_core.is_lyric_shaped(text)
            and re.search(r"song|lyric|karaoke", ev.style or "", re.I)
        ):
            continue  # sung romaji in a style just called "Song"
        y = _PLACE_Y.search(ev.text)
        rows.append((int(ev.start), int(ev.end), text, float(y[1]) if y else 0.0))
    pieces = _merge_repeats(rows)
    spans = [(r[0], r[1]) for r in pieces]
    if cards and sum(_overlaps_any(c.start, c.end, spans) for c in cards) > SIGN_DIALOGUE_SHARE * len(cards):
        return []
    blocks = []
    for piece in pieces:
        if blocks and piece[0] - blocks[-1][0][0] <= SIGN_TOGETHER_MS:
            blocks[-1].append(piece)
        else:
            blocks.append([piece])
    out = []
    for block in blocks:
        parts = [r[2] for r in sorted(block, key=lambda r: r[3])]
        parts = [t for t in parts if not any(t != u and t in u for u in parts)]
        text = "\\N".join(_flow([ln for t in dict.fromkeys(parts) for ln in t.split("\n")]))
        start, end = block[0][0], max(r[1] for r in block)
        if len(text) <= SIGN_MAX_CHARS and sum(b > start for _a, b, _t in out) < SIGN_MAX_AT_ONCE:
            out.append((start, end, text))
    return out


TOP_PLACED = re.compile(r"\\an?[789](?!\d)")
SPOKEN_NEAR_MS = 1500  # a dub line this close to a caption can be the dub saying it
SPOKEN_SHARE = 0.5


def _spoken_words(cards):
    return [(c.start, c.end, set(_plain_words(c.text))) for c in cards]


def _dub_says(ev, spoken):
    """True when at least half the event's words are in the dub's lines around then.
    ``spoken`` is ``[(start_ms, end_ms, words)]``."""
    words = _plain_words(ev.text)
    near = set().union(*(w for a, b, w in spoken if b > ev.start - SPOKEN_NEAR_MS and a < ev.end + SPOKEN_NEAR_MS))
    return bool(words) and sum(w in near for w in words) >= SPOKEN_SHARE * len(words)


def _dialogue_track_sign(ev, spoken):
    """True for a sign or song line in a track that also carries dialogue. A line on a
    dialogue-named style that the dub says, or that is only animated while the dub is speaking, is
    speech with an effect on it, not a sign: \\t or
    \\move on "Default" put 19 spoken lines at the top of Hell's Paradise and The Apothecary Diaries."""
    if keep_event(ev, True):
        if not WEAK_DROP_STYLE.search(ev.style or ""):
            return True
        placed = _get_pos(ev.text) or not _overlaps_any(ev.start, ev.end, [(a, b) for a, b, _w in spoken])
        return bool(placed) and not _dub_says(ev, spoken)
    return not ev.is_comment and _unmarked_sign(ev, spoken)


def _unmarked_sign(ev, spoken):
    """True for on-screen text a dialogue track carries with no sign markup.

    Translators write it in capitals or lift it to the top. Neither is proof alone: over the gold
    set the dub speaks half the lifted lines, which are dialogue moved clear of something. So a
    line counts only when the dub does not say it: capitals when their words are not in the dub's
    lines around then (and it is no shout), a lifted line only when the dub is silent under it."""
    text = _visible(ev)
    letters = [ch for ch in text if ch.isalpha()]
    capitals = len(letters) >= 3 and all(ch.isupper() for ch in letters) and not text.endswith("!")
    if not capitals and not TOP_PLACED.search(ev.text):
        return False
    if not _plain_words(ev.text) or _dub_says(ev, spoken):
        return False
    return capitals or not _overlaps_any(ev.start, ev.end, [(a, b) for a, b, _w in spoken])


def _dialogue_track_events(video, cards):
    """Each translation track's sign, song and unmarked on-screen-text events.

    A release's signs track is often not the whole story, and many releases have none: their
    dialogue track carries the rest. Dub captions are never read (#479)."""
    from dubtitlerr.core import reftracks

    try:
        refs = reftracks.references(video, sample_text=" ".join(c.plaintext for c in cards))
    except Exception as e:  # noqa: BLE001 - extra signs must not fail the episode
        log(f"  WARNING: translation tracks not read for signs ({type(e).__name__})")
        return []
    spoken = _spoken_words(cards)
    return [[ev for ev in _load_stream_events(video, r.index) if _dialogue_track_sign(ev, spoken)] for r in refs]


def _add_signs(shown, extra):
    """``shown`` plus the ``extra`` blocks that neither share the screen with one nor repeat it."""
    out = list(shown)
    for a, b, text in extra:
        same = _normalize_sign_plaintext(text)
        clash = any(
            a < y + TOP_REPEAT_GAP_MS
            and x < b + TOP_REPEAT_GAP_MS
            or abs(a - x) < 10 * TOP_REPEAT_GAP_MS
            and same in _normalize_sign_plaintext(t)
            for x, y, t in shown
        )
        if not clash:
            out.append((a, b, text))
    return sorted(out)


def _signs_source(video, skip=frozenset()):
    """``(stream indices, dedicated, text)``: the tracks to read signs from, leaving out those in ``skip``."""
    if skip:
        return signs_plan_without(video, SUB_LANGS, skip)
    dedicated = signs_track_dedicated(video, SUB_LANGS)
    return signs_sub_streams(video, SUB_LANGS), dedicated, dedicated and signs_track_is_text(video, SUB_LANGS)


def _is_captions(events, cards):
    """True when a track that calls itself signs holds what the dub says (#611).

    One Demon Slayer release ships the full dub captions as "English Signs/Songs". Measured on 57 such
    tracks of the 65 pilot episodes: that one shares 75% of its word pairs with the dub over 559 lines;
    no other with 100 or more word pairs passes 7%. Same cut-off as every other dub-caption check."""
    from dubtitlerr.core import reftracks

    lines = [ev for ev in events if not ev.is_comment and ev.plaintext.strip()]
    if len(lines) < reftracks.MIN_DIALOGUE_LINES:
        return False
    heard = " ".join(c.plaintext for c in cards)
    share = reftracks.overlap_score([reftracks.Event(ev.start / 1000, ev.end / 1000, ev.plaintext) for ev in lines], heard)
    return share is not None and share >= reftracks.OVERLAP_MIN


def _release_tracks(video, cards):
    """The kept events of each track the signs merge would read (dub-titled ones are skipped)."""
    tracks, spoken = [], _spoken_words(cards)
    dedicated = signs_track_dedicated(video, SUB_LANGS)
    for idx in signs_sub_streams(video, SUB_LANGS):
        with tempfile.TemporaryDirectory() as td:
            ex = os.path.join(td, "s.ass")
            try:
                if extract(video, idx, ex):
                    events = pysubs2.load(ex).events
                    if dedicated and picture_subs.is_picture(video, idx):
                        # A forced picture track can hold dialogue (half of one Vinland Saga
                        # episode's), and a picture has no style to tell it from a sign.
                        events = [ev for ev in events if not _dub_says(ev, spoken)]
                    tracks.append(
                        [ev for ev in events if (keep_event(ev, False, True) if dedicated else _dialogue_track_sign(ev, spoken))]
                    )
            except Exception as e:  # noqa: BLE001 - one bad track must not hide the others' signs
                log(f"  WARNING: subtitle track {idx} not read ({type(e).__name__})")
    return tracks


def _fullest(options):
    """The option with the most text. A video can hold six releases' versions of the same signs
    (Attack on Titan): one is shown, never all of them on top of each other."""
    return max(options, key=lambda lines: sum(len(t) for _a, _b, t in lines), default=[])


def apply_songs_and_signs(video, srt, out_ass):
    """Songs and on-screen text with SIGNS_MERGE off (#479). ``(dropped cards, lyrics, signs)``.

    Whisper's lines inside a song go. The release's plain English lyrics and its translated
    on-screen text show at the top, without the typesetting that made the full merge a problem
    (#425: 8,000-14,000 events an episode). Cards are only dropped when the release has reference
    dialogue: without it, nothing tells a spoken line from a lyric.

    An episode with anything at the top becomes a small .ass (``Dubtitles``, ``Lyrics``,
    ``Signs``), because every later stage reads each line of an .srt as dialogue. Any other keeps
    its .srt, whose remaining blocks are only renumbered. No kept card's text or timing changes."""
    cards = [ev for ev in pysubs2.load(srt) if not ev.is_comment]
    tracks = _release_tracks(video, cards)
    dialogue = _dialogue_track_events(video, cards)
    signs = _add_signs(_fullest([plain_signs(t, cards) for t in tracks]), _fullest([plain_signs(t, cards) for t in dialogue]))
    tracks += dialogue
    spans = _song_spans([ev for t in tracks for ev in t])
    keep, lyrics = [True] * len(cards), []
    spoken = _reference_dialogue_ms(video, cards) if spans else []
    if spoken:
        keep, _in_song = _song_card_keep(cards, spans, spoken)
        if not any(keep):
            keep = [True] * len(cards)
        else:
            lyrics = _fullest([plain_lyrics(t) for t in tracks])
    elif spans:
        log("  song cards left alone: no reference dialogue to tell a line from a lyric")
    dropped = keep.count(False)
    if lyrics or signs:
        _write_top_ass(video, [ev for ev, k in zip(cards, keep) if k], lyrics, signs, out_ass)
        os.remove(srt)
        return dropped, len(lyrics), len(signs)
    if not dropped:
        return 0, 0, 0
    with open(srt, encoding="utf-8") as f:
        blocks = re.split(r"\n\s*\n", f.read().strip())
    if len(blocks) != len(cards):
        log("  song cards left in place: the .srt does not split into one block per card")
        return 0, 0, 0
    kept = [b.split("\n", 1)[1] for b, k in zip(blocks, keep) if k]
    atomic_write_bytes(srt, "".join(f"{n}\n{b}\n\n" for n, b in enumerate(kept, 1)))
    _own(srt)
    return dropped, 0, 0


def _own(path):
    try:
        os.chown(path, MEDIA_UID, MEDIA_GID)
    except OSError as e:
        log(f"chown failed for {path}: {e}")


def _write_top_ass(video, cards, lyrics, signs, out_ass):
    """The dub cards at the bottom, lyrics and on-screen text at the top, in the video's own space."""
    width, height = video_size(video) or (1920, 1080)
    subs = pysubs2.SSAFile()
    subs.info.update({"PlayResX": str(width), "PlayResY": str(height), "WrapStyle": "0", "ScaledBorderAndShadow": "yes"})
    subs.styles.clear()
    dub = _dubtitles_style(height, DEFAULT_DUB_FONT)
    top = dub.copy()
    top.alignment, top.italic, top.bold = pysubs2.Alignment.TOP_CENTER, True, False
    top.fontsize = int(dub.fontsize * 0.85)
    subs.styles["Dubtitles"], subs.styles[LYRICS_STYLE], subs.styles[SIGNS_STYLE] = dub, top, top.copy()
    for ev in cards:
        ev.style, ev.layer = "Dubtitles", 0
        subs.events.append(ev)
    for start, end, text in lyrics:
        subs.events.append(pysubs2.SSAEvent(start=start, end=end, text=text, style=LYRICS_STYLE, layer=1))
    for start, end, text in signs:
        if len(text) > SIGN_LONG_CHARS:
            text = f"{{\\fs{int(top.fontsize * 0.75)}}}{text}"
        subs.events.append(pysubs2.SSAEvent(start=start, end=end, text=text, style=SIGNS_STYLE, layer=1))
    subs.sort()
    atomic_write_bytes(out_ass, subs.to_string("ass"))
    _own(out_ass)


def build(video, dub_srt, out_ass, skip=frozenset()):
    loaded_tracks = []
    resolutions = []
    failed_streams = 0
    embedded_fonts = {}  # lower font name -> (attachment name, [Fonts] lines) or None
    attachments = None  # the video's attachment names, read once when a font needs embedding
    # Decided once per episode, not per track: when no track names itself as the signs track,
    # every track read here is a dialogue track carrying signs (see keep_event).
    streams, named_signs_track, text_track = _signs_source(video, skip)
    mixed_track = not named_signs_track
    # One space for the whole episode (D5): every track is resampled into the video's own
    # resolution as it is loaded, so signs from tracks that disagree land where their typesetter
    # put them instead of 1.5x off, and the merged header can declare a real space.
    target = video_size(video)
    for idx in streams:
        with tempfile.TemporaryDirectory() as td:
            ex = os.path.join(td, "s.ass")
            if not extract(video, idx, ex):
                failed_streams += 1
                continue
            try:
                subs = pysubs2.load(ex)
            except Exception as e:  # noqa: BLE001
                log("  load fail", idx, e)
                failed_streams += 1
                continue
        if named_signs_track and _is_captions(subs.events, pysubs2.load(dub_srt)):
            log(f"  subtitle track {idx} is called signs but holds the dub's captions: not used (#611)")
            return build(video, dub_srt, out_ass, skip | {idx})
        declared = (subs.info.get("PlayResX"), subs.info.get("PlayResY"))
        resolutions.append(declared)
        if target:
            ass_resample.resample_subs(subs, target)
        src_events = list(subs.events)
        seen_intra = set()
        kept_events = []
        for ev in src_events:
            if not keep_event(ev, mixed_track, named_signs_track):
                continue
            if not safe_style_font(ev.style, subs.styles):
                if attachments is None:
                    attachments = attachment_filenames(video)
                if not embed_style_font(ev.style, subs.styles, video, attachments, embedded_fonts):
                    continue  # #422: not a safe font, not attached -- the client cannot render the sign
            key = (int(ev.start), int(ev.end), ev.style, ev.layer, ev.text)
            if key in seen_intra:
                continue
            seen_intra.add(key)
            if text_track and not PLACED.search(ev.text):
                ev.text = "{\\an8}" + ev.text  # a plain-text sign has no position: keep it off the dialogue (#414)
            kept_events.append(ev)
        loaded_tracks.append(
            {
                "idx": idx,
                "subs": subs,
                "src_events": src_events,
                "kept_events": kept_events,
                "ws": subs.info.get("WrapStyle"),
            }
        )

    if not loaded_tracks:
        return ("extract-failed" if failed_streams else "no-signs"), 0, 0

    if len(set(resolutions)) > 1:
        if target:
            log(f"  tracks declared different resolutions {sorted(set(resolutions))} — each resampled into {target}")
        else:
            log(
                "WARNING: resolution mismatch between subtitle tracks, and the video's own size is "
                "unknown — signs may be mispositioned"
            )

    primary_track = max(loaded_tracks, key=lambda t: len(t["kept_events"]))
    base = primary_track["subs"]
    base.events = []
    base.info["ScaledBorderAndShadow"] = "yes"
    base_ws = primary_track["ws"]
    base.events.extend(primary_track["kept_events"])
    kept = list(primary_track["kept_events"])

    # Events longer than LONG_EVENT_MS are scanned for every secondary event; the rest are bisected
    # with their OWN max duration, so one episode-long logo cannot widen every other event's window.
    sorted_primary = sorted(primary_track["kept_events"], key=lambda e: e.start)
    long_primary = [e for e in sorted_primary if e.end - e.start > LONG_EVENT_MS]
    sorted_rest = [e for e in sorted_primary if e.end - e.start <= LONG_EVENT_MS]
    primary_starts = [e.start for e in sorted_rest]
    max_primary_dur = max((e.end - e.start for e in sorted_rest), default=0)
    max_primary_dur = max(0, max_primary_dur)
    play_w = _parse_playres(base.info.get("PlayResX"), 1280)
    play_h = _parse_playres(base.info.get("PlayResY"), 720)
    play_res = (play_w, play_h)

    for track in loaded_tracks:
        if track is primary_track:
            continue
        if track["ws"] != base_ws:
            log(f"WrapStyle differs: base={base_ws} track={track['ws']} — using base")
        dropped_count = 0
        surviving_events = []
        for ev in track["kept_events"]:
            left_idx = bisect.bisect_left(primary_starts, ev.start - max_primary_dur)
            right_idx = bisect.bisect_right(primary_starts, ev.end)
            candidates = long_primary + sorted_rest[left_idx:right_idx]
            if any(_events_match(p_ev, ev, play_res) for p_ev in candidates):
                dropped_count += 1
            else:
                surviving_events.append(ev)
        log(f"  cross-track dedup: dropped {dropped_count} duplicate event(s) from stream {track['idx']}")
        base.events.extend(surviving_events)
        kept.extend(surviving_events)
        surviving_styles = {ev.style for ev in surviving_events if ev.style}
        for sname in surviving_styles:
            if sname in track["subs"].styles:
                sty = track["subs"].styles[sname]
                if sname in base.styles:
                    existing = base.styles[sname]
                    if existing.fontname != sty.fontname or existing.fontsize != sty.fontsize:
                        log(f"  style conflict: '{sname}' — font/size differ, using first definition")
                else:
                    base.styles[sname] = sty
    if not kept:
        # A track loaded but held no sign: the ordinary signs-free episode, where a mixed JA+EN
        # dialogue track carries only spoken lines and keep_event() rejects every one of them.
        # Carrying on wrote an .ass holding nothing but the Dubtitles -- in sidecar mode an
        # external .ass with nothing positioned in it, which forces a burn-in transcode on
        # clients that would direct-play the .srt for free. Report no-signs so process_one
        # drops the .part and keeps the dialogue-only .srt, as it does when no stream loads.
        log("  no sign events kept — leaving the dialogue-only .srt")
        return "no-signs", 0, 0
    # bottom dub dialogue style
    #
    # PlayResY is NOT a font scalar: it is the coordinate space every value in the script is
    # expressed in, including the \pos() of the signs kept above. The merged script inherits
    # that space from `base` (pysubs2 carries `info` through untouched), so a source signs
    # track that declares no PlayRes produced an output declaring none either, and renderers
    # fall back to VSFilter's historical 384x288.
    #
    # The bug was not the fallback, it was sizing the dialogue against an invented 720 the
    # file never declared: libass scaled the whole script by PlayResY/288 = 3.75x on a 1080p
    # source. Measured on I Parry Everything S01E01, where a two-line card filled a third of
    # the screen -- while One Pace, whose signs track DOES declare 1440x1080, rendered
    # correctly from this same code. Declaring 384x288 explicitly makes the assumption and
    # the output agree; it is the space the inherited events are already in, so no sign moves.
    #
    # D5 landed (2026-12-21, TEXT_VERSION 23): the transform is ass_resample, applied to every
    # track as it loads, so the inherited coordinates are ALREADY in the video's space and the
    # header says so. This fallback now covers only the case where ffprobe could not report a
    # size: then nothing was resampled and the tracks are in whatever space they declared.
    play_y = _parse_playres(base.info.get("PlayResY"), 0)
    if not play_y:
        base.info["PlayResX"], base.info["PlayResY"] = "384", "288"
        play_y = 288
    # The dialogue metrics live in dialogue_style so the merge and the in-place style
    # pass share one definition (51 px at 1080p, MarginV 60 px: a 42-character Arial
    # line fits BBC's 68% width budget). PlayRes units, so they scale with the canvas.
    base.styles["Dubtitles"] = _dubtitles_style(play_y, resolve_dialogue_font(video, loaded_tracks, primary_track))
    dub = pysubs2.load(dub_srt)
    song_spans = _song_spans(kept)
    added = dropped_song = spared_song = 0
    cards = [ev for ev in dub if not ev.is_comment]
    if any(_overlaps_any(ev.start, ev.end, song_spans) for ev in cards):
        keep, in_song = _song_card_keep(cards, song_spans, _reference_dialogue_ms(video, cards))
        spared_song = sum(1 for i, s_ in enumerate(in_song) if s_ and keep[i])
        dropped_song = sum(1 for i, s_ in enumerate(in_song) if s_ and not keep[i])
        cards = [ev for ev, k in zip(cards, keep) if k]
    # Merge the source track's own line breaks AFTER the song filtering: the
    # stretched-song-start rule above reads the original per-line cards (a spare
    # 'Denken,' chained to 'the Imperial' must stay visible to it).
    for ev in _merge_short_source_lines(cards):
        ev.style = "Dubtitles"
        base.events.append(ev)
        added += 1
    if dropped_song:
        log(f"  song-span dropped {dropped_song} whisper dub card(s) (fansub translation kept instead)")
    if spared_song:
        log(f"  song-span kept {spared_song} dub card(s) the reference shows as dialogue over the song")
    # Dubtitles dialogue on the floor (layer 0); every sign/song event bumped one
    # layer up so it renders on top. Shift (not zero) keeps the relative z-order
    # among multi-layer sign compositions.
    for ev in base.events:
        if ev.style == "Dubtitles":
            ev.layer = 0
        else:
            ev.layer = ev.layer + 1
    for value in embedded_fonts.values():
        if value:
            att_name, lines = value
            base.fonts_opaque[att_name] = lines
    base.sort()
    base.save(out_ass, format_="ass")  # out_ass may be a ".part" path: no extension to infer from
    ok = os.path.exists(out_ass) and os.path.getsize(out_ass) > 0
    return ("ok" if ok else "save-fail"), len(kept), added


def process_one(srt):
    stem = srt[: -len(SUFFIX)]
    out_ass = out_for(stem + names.WORK_ASS)
    video = find_video(stem)
    if not video:
        write_stage(stem, "signs", "no-video")
        return "no-video"
    # Build beside the target and install only on success: an .ass left behind by a failed
    # build would be trusted by merge_pass.sh's "an .ass exists" check and preferred by mux,
    # and a failed re-build must not destroy a good .ass from an earlier run either.
    if not signs_merge_enabled():
        # The freshly repaired .srt is this episode's product. An .ass from an earlier run
        # with signs on would be preferred by mux and ship the older text, so it goes.
        if os.path.exists(out_ass) and os.path.exists(srt):
            try:
                os.remove(out_ass)
            except OSError as e:
                log(f"could not remove the earlier {out_ass}: {e}")
                write_stage(stem, "signs", "build-error", "stale-ass")
                return "build-error"
        try:
            dropped, lyrics, signs = apply_songs_and_signs(video, srt, out_ass)
            if dropped or lyrics or signs:
                log(f"  dropped {dropped} whisper card(s) inside songs; at the top: {lyrics} lyric line(s), {signs} sign(s)")
        except Exception as e:  # noqa: BLE001 - an unreadable track must not hold back the dialogue
            log(f"WARNING: songs and signs not checked ({type(e).__name__})")
        write_stage(stem, "signs", "ok", "disabled")
        return "disabled"
    part = out_ass + ".part"

    def _drop_part():
        try:
            os.remove(part)
        except OSError:
            # Best effort: `.part` is rewritten by the next build and swept with the other leftovers.
            pass

    try:
        res, signs, dub = build(video, srt, part)
    except Exception as e:  # noqa: BLE001
        log("build error:", srt, e)
        _drop_part()
        write_stage(stem, "signs", "build-error", str(e))
        return "build-error"
    if res == "no-signs":
        _drop_part()
        # genuinely signs-free episode -- not a failure, mux proceeds on the
        # dialogue-only .srt normally
        write_stage(stem, "signs", "ok", "no-signs")
        return "no-signs"
    if res != "ok" or dub == 0:
        # build() reported a non-"ok"/non-"no-signs" result, or landed zero dub
        # lines -- both are suspicious enough to fail closed rather than silently
        # promote a demoted/empty output to "this episode is done"
        _drop_part()
        detail = res if res != "ok" else "empty-dub-track"
        write_stage(stem, "signs", "build-error", detail)
        return res if res != "ok" else "empty"
    try:
        os.replace(part, out_ass)
    except OSError as e:
        log(f"could not install {out_ass}: {e}")
        _drop_part()
        write_stage(stem, "signs", "build-error", "install-failed")
        return "build-error"
    try:
        os.chown(out_ass, MEDIA_UID, MEDIA_GID)
    except OSError as e:
        log(f"chown failed for {out_ass}: {e}")
    try:
        os.remove(srt)
    except OSError:
        # Best effort: the srt is superseded by the .ass just installed, and a failed delete is swept next pass.
        pass
    log(f"  signs/songs/credits kept={signs}  dub lines={dub}")
    write_stage(stem, "signs", "ok")
    return "merged"


def main():
    args = sys.argv[1:]
    srts = list(args) if args else []  # explicit .srt paths, else walk roots
    if not srts:
        for root in ROOTS:
            if not os.path.isdir(root):
                continue
            for dp, _, files in os.walk(root):
                for f in files:
                    if f.endswith(SUFFIX):
                        srts.append(os.path.join(dp, f))
    counts = {}
    for s in sorted(srts):
        res = process_one(s)
        counts[res] = counts.get(res, 0) + 1
        log(f"{res}: {os.path.basename(s)}")
    log("SUMMARY", counts)


if __name__ == "__main__":
    main()
