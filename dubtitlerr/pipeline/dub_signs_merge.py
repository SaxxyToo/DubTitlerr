#!/usr/bin/env python3
"""ASSEMBLE stage: add the release's lyrics and on-screen text to the dub dialogue, as plain text.

Takes the working dialogue ``<stem>.eng.dubtitles.srt.work`` (from generate.py, repaired since) and reads
the video's own English subtitle tracks. The release's English song lyrics and translated signs, titles and
info cards go at the top of the screen; whisper's own lines inside a song are dropped. No fonts, positions or
effects are taken over. The full typeset merge that did that was off by default from #425 and removed in #614.

Which event of a track is a sign or a lyric is decided per event (its style and its tags), because many
releases ship one track that mixes dialogue, signs and songs: see keep_event() and _dialogue_track_sign().

An episode with anything at the top becomes ``<stem>.eng.dubtitles.ass.work`` and its working ``.srt`` goes;
any other keeps its ``.srt``. Publish swaps the result into place (#429).

Idempotent. Env: MERGE_ROOTS (colon list), MEDIA_UID/GID, SUB_LANGS (accepted subtitle languages).
Requires ffmpeg/ffprobe + pysubs2. Built with help of Claude (Anthropic).
"""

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
    signs_sub_streams,
    signs_track_dedicated,
    write_stage,
)
from dubtitlerr.core.common import extract_sub as extract
from dubtitlerr.pipeline import dialogue_style

# Arial is the client-safe default: fontconfig aliases it to the metric-compatible
# Liberation Sans on Linux, and Windows/macOS/Android all carry a compatible grotesque.
# Trebuchet MS has no metric-compatible substitute outside Windows, so a client without
# it reflows the line at a different width.
DEFAULT_DUB_FONT = dialogue_style.DEFAULT_FONT


ROOTS = os.environ.get("MERGE_ROOTS", "/data/media/anime-tv").split(":")
# The working srt generate writes (#429). DUB_SUFFIX is retired: a stored old value would
# point the merge at the delivered file, which only publish may replace.
SUFFIX = names.WORK_SRT
SUB_LANGS = set(os.environ.get("SUB_LANGS", "eng,en,und,").split(","))

DRAWING_TAG = re.compile(r"\\p[1-9]")
CLIP_TAG = re.compile(r"\\i?clip\(")
ANIMATED = re.compile(r"\\t\(|\\fade?\(|\\move\(")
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


# Who made the translation, listed over the ending. Two different roles in one block are a credit list, not a sign.
# Netflix writes one line: "Subtitle translation by: ...".
CREDIT_ROLES = re.compile(
    r"\b(translat(?:ion|or)|timing|typeset(?:ting|ter)?|edit(?:ing|or)|quality check|encod(?:ing|er)|subtitles)\b", re.I
)
CREDIT_LINE = re.compile(r"\b(?:subtitle[sd]?|translation|translated) by\b", re.I)
DOUBLED_SHARE = 0.7
DOUBLED_MIN_WORDS = 3


def _worth_showing(sign, cards):
    """False for the translators' credits, and for a line the dialogue at the bottom already shows: a sung line the
    dub's own words cover, or a title read out loud."""
    start, end, text = sign
    if CREDIT_LINE.search(text) or len({role.lower()[:5] for role in CREDIT_ROLES.findall(text)}) >= 2:
        return False
    words = _plain_words(text)
    near = Counter(
        w for c in cards if c.end > start - SPOKEN_NEAR_MS and c.start < end + SPOKEN_NEAR_MS for w in _plain_words(c.text)
    )
    return len(words) < DOUBLED_MIN_WORDS or (Counter(words) & near).total() < DOUBLED_SHARE * len(words)


def _fullest(options):
    """The option with the most text. A video can hold six releases' versions of the same signs
    (Attack on Titan): one is shown, never all of them on top of each other."""
    return max(options, key=lambda lines: sum(len(t) for _a, _b, t in lines), default=[])


def apply_songs_and_signs(video, srt, out_ass):
    """Songs and on-screen text (#479). ``(dropped cards, lyrics, signs)``.

    Whisper's lines inside a song go. The release's plain English lyrics and its translated
    on-screen text show at the top, without the typesetting, which was more trouble than help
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
    kept_cards = [ev for ev, k in zip(cards, keep) if k]
    signs = [sign for sign in signs if _worth_showing(sign, kept_cards)]
    if lyrics or signs:
        _write_top_ass(video, kept_cards, lyrics, signs, out_ass)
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


def process_one(srt):
    stem = srt[: -len(SUFFIX)]
    out_ass = out_for(stem + names.WORK_ASS)
    video = find_video(stem)
    if not video:
        write_stage(stem, "signs", "no-video")
        return "no-video"
    # The freshly repaired .srt is this episode's product. An .ass from an earlier run would be
    # preferred by mux and ship the older text, so it goes.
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
    write_stage(stem, "signs", "ok")
    return "ok"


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
