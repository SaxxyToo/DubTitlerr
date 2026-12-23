#!/usr/bin/env python3
"""One deterministic repair attempt for an episode the publish gate refused.

`publish_gate.evaluate` is the last word on what ships, but until now a refusal was a
dead end: `merge_pass.sh` printed `gate: FAIL`, printed `skip mux`, and the episode sat
unmuxed with no stamp and nothing consuming the failure. Most refusals are *layout*
faults the pipeline itself introduced while assembling the file -- a card left far longer
than the screen allows, or a line that was never wrapped -- and both are repairable from
the file's own text and word timings, with no model and no re-transcription.

What this module will and will not do:

  * **It never invents a word.** Cards are re-wrapped (`reflow.wrap_balance`) or split at
    an existing word/sentence/clause boundary (`card_split.find_legal_split`). The word
    sequence of a split card is byte-identical across its halves. The ONE exception is the
    CORRECTION LANE below, which rewrites a token only where the show's own glossary
    already says the correct spelling (`glossary.correct`'s curated hard_fixes / names --
    the same rules the pipeline applies to fresh text, never a model's guess).
  * **A correctable refusal heals in-app (P24).** A non-layout give-up (``known
    mishear(s): ...``) used to park straight away, even though the glossary that flagged
    the term already carried the fix for it -- the product was assembled before that fix
    landed. Before giving up, each cue's parsed TEXT is run through
    ``glossary.correct()`` (per cue, per physical line, so layout and timing never move):
    if anything changed, the file is re-gated in memory and written only if it now passes.
    An uncorrectable finding still parks, and a partial correction is never written.
  * **It only moves timing to split.** A split takes the parent card's span, removes one
    `reflow.MIN_GAP` from it, and divides the remainder between the halves -- by the
    card's own ASR word timings when they line up 1:1, otherwise by character share.
    Nothing else in the file is re-timed.
  * **It does not ship a partial fix.** The rewritten file is parsed and re-gated in
    memory before it is written; if any gate finding survives, nothing is written and the
    episode stays refused. The merge pass re-runs `publish_gate` on the file it finds.
  * **It only touches layout faults.** Coverage, punctuation, cold-open, cards-per-minute
    and known-mishear findings are a different failure class -- fixing those needs the
    transcript or a model, so they are reported as unsupported rather than attempted.
  * **A card with no word in it is not dialogue.** An over-duration card whose text is
    symbol-only (`♪`, `♪♪♪`, ...) is a music marker the dub ASR emitted with no words
    attached: trim-to-speech has no word data and split/wrap has no boundary, so the card
    used to be reported unfixable forever. Such a card is dropped instead -- it removes no
    spoken word, and the fansub/song path owns that span -- and the drop is counted in the
    audit document (`music_cues_dropped`).
  * **A song span is not dialogue either.** The dub re-uses the Japanese OP/ED, and the
    English ASR renders the singing as pseudo-romaji. Those cards are recognised as a song
    span (`core/song_spans`) and left exactly as they are: `publish_gate` does not score
    them, and this module does not re-wrap, split or drop them. The release's own lyric
    and sign events stay where the merge put them.
  * **An already-passing file is a no-op.** No audit entry, no stage record, no byte
    written -- so a healthy episode costs the merge pass nothing.
  * **A give-up is PARKED, not retried every pass.** When the attempt ends `unfixable`,
    `unsupported` or `still-failing`, a ``parked`` store row records the refusal and
    the ATTEMPT STAMP that produced it (transcribe_version + text_version +
    ``GATE_FIX_EPOCH``). Ordinary merge passes skip a parked episode; it is retried only
    when the stamp no longer matches the running code (a deployed fix heals it exactly
    once) or when a run request for the show was created after the park. Bump
    ``GATE_FIX_EPOCH`` for every change to this module's behaviour: the tier versions
    cannot see a gate_fix improvement (the P16 no-text-bump precedent), so without the
    epoch a parked episode would never be retried by a new fix.

Fault classes it can repair, all under the gate's own budget
(``publish_gate.MAX_DUR`` / ``MAX_CHARS`` / ``MAX_LINE``):

  * ``line of N chars`` and ``N card(s) over 88 chars`` -- re-wrap within the card, or
    split into two cards when no single word boundary fits the line budget. A line the
    ASR emitted as ONE run of one letter, with at most two stray characters (the shipped
    57-character ``'A' + 'H'*56`` scream, a long laugh) has no boundary at all: it gets an
    even line break instead, which changes no character -- and still refuses if the card's
    TOTAL is over ``MAX_CHARS``. A token that carries a word in front of a long run
    (``'DOWN' + 'N'*48``, Demon Slayer S01E19 #34) breaks inside the run, so the word stays
    whole on the first line. An alternating run (``Kekekekeke...``) is not a run and
    stays refused.
  * ``N card(s) over 7.5s`` -- split the card, recursively, until each piece is inside
    the duration budget (a 16.9 s card needs three pieces, not two). A card whose own
    words end sooner than the display does (a repetition/stretch artifact) is not
    split: it is ENDED at its own speech instead. When that speech is a short utterance
    repeated -- ``hallucination.collapse_runs`` folds a run of identical one-word cards
    into one card spanning the whole run -- the first repetition can be too short to
    read (86 S01E22's "Princess!" starts as a zero-length word; Berserk S01E06's
    "Griffith!" is 0.52 s). The card then ends at the end of its repeated run, capped at
    the budget: the text is never duplicated, and repetitions beyond the run stay
    unsubbed, the same trade-off the one-utterance trim already makes.

Audit trail: every attempt is appended to the ``gate-fix`` store row with the
cards it touched, their before/after duration and length, and the attempt outcome, plus a
one-line ``summary``. The stage record ``gate_fix`` in the episode's ``stages`` artifact carries
the outcome the merge pass' census reads (``ok`` or ``refused``).

CLI:
  python3 -m dubtitlerr.pipeline.gate_fix STEM [--dry-run] [--json] [--duration S]
  python3 -m dubtitlerr.pipeline.gate_fix STEM --parked [--show NAME]   # exit 0 = skip, 1 = not parked, 3 = unusable
  python3 -m dubtitlerr.pipeline.gate_fix STEM --unpark                  # retry this pass

Exit codes (the merge pass branches on these):
  0  the episode's subtitle now passes the gate (fixed, or it already did)
  1  still refused; this exact refusal was already escalated, so do not re-notify
  3  still refused (or not a layout fault at all); this is new -> escalate now
  2  the CLI could not evaluate the episode (bad arguments, unreadable artifact)

``--parked`` answers a different question, so its codes are separate: 0 = the park stands
(skip the stem), 1 = no park, or one that no longer stands (merge_pass retries it), 3 = the
park record itself is unusable. 3 exists because 1 used to mean both "not parked" and "the
check crashed", and the merge pass read any non-zero as a stale verdict: it unparked the
episode and deleted a record it could not read.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
from collections import Counter

from dubtitlerr.core import detail, names, song_spans
from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write
from dubtitlerr.glossary import glossary as glossary_text
from dubtitlerr.pipeline import card_split, episode_quality, publish_gate, reflow

AUDIT_KIND = "gate-fix"
PARK_KIND = "parked"
BACKUP_SUFFIX = ".pre-gate-fix.bak"
MAX_AUDIT_ATTEMPTS = 20

# GATE_FIX_EPOCH: the "which behaviour gave up here" stamp on a parked episode.
#
# Bump this whenever anything in this module changes what it will fix, drop, or report.
# Neither TRANSCRIBE_VERSION nor TEXT_VERSION can see such a change: a gate_fix fix does
# not alter how the text was derived from the words (the P16 no-text-bump precedent), so a
# parked episode would keep its old verdict and a newly deployed repair would never reach
# it. The attempt stamp is compared against today's values on every pass, so a bump heals
# every parked episode exactly once and then parks whatever still cannot be fixed.
#
# History (append one entry per bump, oldest first):
#   1 (2026-11-20): introduced with parking. Same release adds the music-symbol drop
#     (over-duration cards whose text has no word character at all), so the four episodes
#     the 2026-11-20 campaign left churning heal on their first pass under this epoch.
#   2 (2026-11-21): the correction lane. A non-layout give-up now re-applies the show's own
#     curated corrections to the stored text before parking, so the nine Frieren episodes
#     parked with `known mishear(s)` heal on their first pass under this epoch. The attempt
#     stamp also carries a glossary fingerprint now, so a glossary change retries that
#     show's parked episodes once (exactly what heals them) without an operator unpark.
#   3 (2026-11-21): park-class resolutions. A card claims an ASR word that starts up to
#     WORDS_LEAD before it, so the repetition trim fires on the real card it was written
#     for (Cyberpunk S02E01 #101); song-span cards are recognised and left untouched
#     (Frieren S02E01's ending lyrics). Every episode parked at an earlier epoch is
#     re-examined once under this behaviour.
#   4 (2026-11-21): the repeated-utterance trim. A collapse artifact -- one short
#     utterance the ASR emitted many times, folded by hallucination.collapse_runs into
#     one card spanning the whole run -- whose FIRST repetition is shorter than MIN_DUR
#     used to dead-end (the trim-to-first-utterance landed at 0.0 s / 0.82 s). The card
#     now ends at the end of the repeated run, within the duration budget. Heals 86
#     S01E22 #15 ("Princess!") and Berserk S01E06 #241 ("Griffith!") on their first pass.
#   5 (2026-11-21): the scream wrap recognizes punctuation. The run test counted every
#     character of the token, so a scream that kept its exclamation mark -- Berserk
#     S01E16 #12, 'A' + 'H'*57 + '!', 59 chars over a 7.0 s card -- had three distinct
#     characters and was handed back as "a single unbroken token ... no word boundary".
#     Strays are now counted on letters/digits only and the dominant letter must cover all
#     but RUN_STRAYS of them, so that card wraps evenly at 30/29 and E16 delivers.
#   6 (2026-11-21): the one-token remainder. A card whose whole text is ONE token has no
#     boundary to wrap or split at, and when its duration is the only fault that used to
#     dead-end. Two shapes are now handled without touching a character: an utterance the
#     word stream repeats (Toradora S01E18 #338 'Ryuuji?' over 13.4 s, where the words say
#     'Ryuji?' because the glossary renamed the character after the ASR wrote them) ends at
#     its first utterance, and a card with nothing to trim to (Bebop S01E20 #187 'Hello?'
#     over 19.1 s, Toradora S01E24 #0 'Ryu!' over the 27.5 s OP) is clamped to the gate's
#     own 7.5 s display budget. Every episode parked at an earlier epoch is re-examined
#     once under this behaviour.
#   7 (2026-11-22): the prefix+run scream. The run test counted a token's characters, so a
#     token that carries a WORD in front of a long run -- Demon Slayer S01E19 #34 ships
#     'DOWN' + 'N'*48, 52 chars, four distinct letters -- was never read as a run and was
#     handed back as "single unbroken token ... no word boundary", parking the episode.
#     Any token holding a run of RUN_MIN_LEN identical characters now wraps, and a
#     prefix+run token breaks inside its run (that card's 49-N run splits 27 / 25 chars),
#     changing no character. DS S01E19 heals on its first pass under this epoch.
#   8 (2026-12-04): the centisecond-safe display cap (issue #164). A clamp to
#     GATE_MAX_DUR - reflow.EPS (1 us) is written to centiseconds as exactly GATE_MAX_DUR,
#     and `end - start` in float can land epsilon over it for some start values
#     (13.88 - 6.38 == 7.500000000000001): the re-gate refused the fixed file and the
#     episode parked forever with "1 card(s) over 7.5s (max 7.5s)". Toradora S01E24 #0
#     and Apothecary S03E05 heal on their first pass under this epoch. Every cap now
#     holds one centisecond under the budget (GATE_CAP).
GATE_FIX_EPOCH = 8

# Outcomes that are PARKED: a deterministic give-up on this exact artifact. `cannot-evaluate`
# is deliberately absent -- an unreadable artifact can be transient, so it keeps retrying.
PARKED_OUTCOMES = ("unfixable", "unsupported", "still-failing")

# The gate's budget is the target; a fix that only satisfies a laxer one would be refused
# again by the very check that sent us here.
GATE_MAX_CHARS = publish_gate.MAX_CHARS
GATE_MAX_LINE = publish_gate.MAX_LINE
GATE_MAX_DUR = publish_gate.MAX_DUR
# Every display cap written into a rendered product must survive the product's time
# format: the sidecar times are quantized to centiseconds, so a cap of
# GATE_MAX_DUR - reflow.EPS (1 microsecond) writes back as GATE_MAX_DUR and the float
# subtraction `end - start` can land EPSILON OVER it depending on the start value
# (13.88 - 6.38 == 7.500000000000001 > 7.5). That epsilon parked Toradora S01E24 #0
# ('Ryu!') and Apothecary S03E05 ('Oh,') forever with "1 card(s) over 7.5s (max 7.5s)".
# One full centisecond of margin below the budget survives both the format and the
# arithmetic.
GATE_CAP = GATE_MAX_DUR - 0.01

# A run is one repeated character; this many stray LETTERS are still a run. FMA:B
# S01E41's scream ships as 'A' + 'H'*56 -- the normal English spelling of a scream, one
# leading 'A' then the held letter -- and Berserk S01E16's ships as 'A' + 'H'*57 + '!',
# the same scream with its exclamation mark still attached. A break inserted anywhere in
# either removes no character. Punctuation does not count towards the strays: it rides on
# the run (see `_run_letters`), so one repeated letter with a few stray letters and any
# amount of punctuation around it is still a run.
RUN_STRAYS = 2

# The shortest internal run of one repeated character that makes a token wrap-able, even
# when the token also carries a word in front of it. Demon Slayer S01E19 #34 ships
# ``'DOWN' + 'N' * 48``: 52 chars, four distinct letters, and the derived dominance test
# above sees a word rather than a shout, so the card was handed back as "single unbroken
# token ... no word boundary" and the episode parked forever. A run this long is a scream
# whatever rides on it; a line break through it changes no character, so it is pure layout.
RUN_MIN_LEN = 20

# How far before its own start a card may claim an ASR word. The assembler puts the card
# boundary at the segment boundary and a word at its own onset, so the two disagree by a
# few frames: Cyberpunk S02E01's card #101 ("I need you." over 22.1 s) starts at 395.70 s
# while its first word "I" starts at 395.12 s. Without that word the card's text matches no
# word run at all, the repetition trim cannot fire, and the card was reported unfixable
# forever. A word starting more than a second before its card is a different card's word.
WORDS_LEAD = 1.0

# `publish_gate.evaluate` reports faults as prose. These are the ones a layout repair can
# address; anything else is a different failure class and must not be attempted.
_LAYOUT_FAIL = re.compile(
    r"^(?:line of \d+ chars"
    r"|\d+ card\(s\) over \d+ chars"
    r"|\d+ card\(s\) over [\d.]+s)"
)

OUTCOME_FIXED = "fixed"
OUTCOME_CORRECTED = "corrected"
OUTCOME_NOOP = "no-op"
OUTCOME_UNSUPPORTED = "unsupported"
OUTCOME_UNFIXABLE = "unfixable"
OUTCOME_STILL_FAILING = "still-failing"
OUTCOME_CANNOT_EVALUATE = "cannot-evaluate"

PASSED = (OUTCOME_FIXED, OUTCOME_CORRECTED, OUTCOME_NOOP)


# --- fault classification -----------------------------------------------------------


def split_fails(fails):
    """(layout, other) halves of a gate finding list."""
    layout, other = [], []
    for f in fails:
        (layout if _LAYOUT_FAIL.match(f) else other).append(f)
    return layout, other


def _flat(text):
    """A card's words, with both the raw ``\\N`` and a real newline read as whitespace."""
    return re.sub(r"\s+", " ", text.replace("\\N", " ")).strip()


def _line_len(text):
    return max((len(ln) for ln in text.replace("\\N", "\n").split("\n")), default=0)


def cue_faults(text, dur, max_line=GATE_MAX_LINE):
    """Which layout constraints this ONE card violates (empty list = displayable)."""
    out = []
    flat = _flat(text)
    if len(flat) > GATE_MAX_CHARS:
        out.append(f"{len(flat)} chars")
    if _line_len(text) > max_line:
        out.append(f"{_line_len(text)}-char line")
    if dur > GATE_MAX_DUR + reflow.EPS:
        out.append(f"{dur:.2f}s card")
    return out


def is_music_marker(text):
    """True when a card carries no word character at all -- a music marker, not dialogue.

    The dub ASR emits bare music marks (``♪``, ``♪♪♪``) as their own cards, and Blue Eye
    Samurai S01E02 ships a 29.9 s ``♪`` and a 37.0 s ``♪♪♪``. Neither trim-to-speech (there
    are no words at all) nor split/wrap (there is no boundary) can normalise one, so the
    card was reported unfixable on every pass. A card with no letter and no digit says
    nothing: dropping it removes no word, and the fansub/song path owns the span.

    Deliberately only symbols/whitespace: a number ("42") is content, and so is any word.
    """
    flat = _flat(text)
    return bool(flat) and not any(ch.isalnum() for ch in flat)


# --- one card ------------------------------------------------------------------------


def _wrap(text):
    """Lay a card's text out inside the line budget. Not one character changes.

    A line the ASR emitted as ONE token that is a run of one letter -- the shipped
    57-character ``'A' + 'H'*56`` scream, a long laugh, with at most two stray letters
    anywhere in it -- has no word boundary to wrap at, so :func:`reflow.wrap_balance` hands
    it straight back and the card is unshippable. A break inserted into such a run is pure
    layout: strip the breaks and the string is byte-identical to what came in, which is the
    same invariant every other re-wrap here honours. See :func:`_wrap_run` for the conditions.
    """
    flat = _flat(text)
    run = _wrap_run(flat)
    return run if run is not None else reflow.wrap_balance(flat)


def _run_counts(text):
    """Counter of the token's case-folded characters."""
    return Counter(c.casefold() for c in text)


def _run_letters(text):
    """Counter of the token's case-folded letters and digits: the characters a run repeats.

    Punctuation is deliberately excluded. A scream is emitted with its exclamation mark
    welded to the run -- Berserk S01E16 ships ``'A' + 'H'*57 + '!'`` -- and counting the
    '!' as a competing character made that token unreadable as a run at all, so the P13
    wrap handed it back and the episode parked forever. A break through punctuation still
    changes no character, so punctuation must not decide whether a run is wrap-able.
    """
    return Counter(c.casefold() for c in text if c.isalnum())


def _run_span(text):
    """(start, stop) of the longest adjacent run of one case-folded character, or None.

    Adjacency is what separates a shout from a word. ``'DOWN' + 'N' * 48`` is one token of
    four distinct letters -- the counter in :func:`_is_run` sees no dominant letter -- but
    the 48 N's in a row are unmistakably a held scream. Returns the span only when it is at
    least ``RUN_MIN_LEN`` long, so an ordinary word never qualifies.
    """
    best = (0, 0)
    i = 0
    while i < len(text):
        j = i + 1
        while j < len(text) and text[j].casefold() == text[i].casefold():
            j += 1
        if j - i > best[1] - best[0]:
            best = (i, j)
        i = j
    return best if best[1] - best[0] >= RUN_MIN_LEN else None


def _is_run(text):
    """One repeated character, with at most ``RUN_STRAYS`` stray letters elsewhere.

    ``'A' + 'H' * 56`` (the shipped FMA:B S01E41 scream) is a run: one 'A', 56 H's.
    ``'A' + 'H' * 57 + '!'`` (Berserk S01E16) is the same run with punctuation attached.
    ``'Kekekekeke...'`` is not -- it alternates, so its minority is half the token and
    belongs to the word-repair path, not a layout break.

    A token that carries a word in front of a long run counts too: ``'DOWN' + 'N' * 48``
    (Demon Slayer S01E19 #34) has four distinct letters and no dominant one, but its run is
    48 characters long (:func:`_run_span`), and a break inside a run changes no character.
    """
    if _run_span(text) is not None:
        return True
    letters = _run_letters(text)
    if not letters:
        # No letter or digit at all: a pure punctuation run is a run when it is one symbol.
        return len(set(text)) == 1
    strays = sum(letters.values()) - max(letters.values())
    return strays <= RUN_STRAYS


def _run_cut(text, max_line):
    """Where to break a two-line prefix+run token, or None to keep the even split.

    Only a token with something BESIDES the run -- a word or sign in front of it -- takes
    this path; a pure run (or a run with punctuation trailing it) is already handled evenly
    by :func:`_wrap_run`. The break lands inside the run, nearest the run's own middle, so
    the shout reads as two halves: ``'DOWN' + 'N' * 48`` is 52 characters whose run is 49
    N's (the 'N' of DOWN is the first), so it breaks at 27 -> 27 / 25 characters, the word
    whole on the first line and every character still there. The cut is clamped so both
    lines stay inside the budget; when no such cut exists the caller falls back to the even
    split, which always fits.
    """
    span = _run_span(text)
    if span is None or span[0] == 0:
        return None
    start, stop = span
    lo = max(start + 1, len(text) - max_line)  # both lines inside the budget
    hi = min(stop - 1, max_line)
    if lo > hi:
        return None
    return min(max((start + stop) // 2, lo), hi)


def _wrap_run(text, max_line=GATE_MAX_LINE):
    """Break a single run of one repeated character into equal lines, or None.

    Only for the case no word-boundary wrap can reach: ONE token (no whitespace) that is a
    run (:func:`_is_run`) and longer than the line budget. The split is even (the two lines
    differ by at most one character), so a scream reads as two balanced lines rather than a
    full line and a stub. A prefix+run token breaks inside the run instead, so the word it
    carries stays whole on the first line (:func:`_run_cut`).

    It deliberately does not consider the card's total length: a 446-character run is
    wrap-able by this function and STILL refused by the gate on ``MAX_CHARS``, so making
    it the caller's (``cue_faults``) finding keeps this a pure layout helper.
    """
    text = _flat(text)
    if len(text) <= max_line or " " in text:
        return None
    if not _is_run(text):
        return None
    parts = -(-len(text) // max_line)  # ceil: how many lines the run needs
    cut = _run_cut(text, max_line) if parts == 2 else None
    if cut is not None:
        return text[:cut] + "\n" + text[cut:]
    size = -(-len(text) // parts)  # ceil: even lines, every one inside the budget
    return "\n".join(text[i : i + size] for i in range(0, len(text), size))


def _lone_word_span(words, text):
    """(start, end) of the single word a ONE-token card's window repeats, or None.

    A card whose whole text is one token has nothing to wrap or split at, and the ASR can
    leave it stretched across a run of the same shout. Live: Toradora S01E18 #338 displays
    ``Ryuuji?`` over 13.37 s while the word stream says ``Ryuji?`` five times in a row --
    the pipeline's own glossary renames the character AFTER the words were written, so the
    exact text match in :func:`_own_speech` finds no utterance at all and the episode parked
    forever.

    So this matches the words to EACH OTHER, not to the card: every timed word in the window
    must say the same token, at least twice, and start on the same letter as the card's text
    (a window that repeats some other shout is left to the clamp, which fails closed). Only
    the card's END moves, into the silence after that first utterance; every character and
    every word stays exactly where it was.
    """
    if len(_flat(text).split()) != 1 or not words:
        return None
    said = [str(w.get("text", "")).strip().casefold() for w in words]
    said = [s for s in said if s]
    if len(said) < 2 or len(set(said)) != 1:
        return None
    if said[0][:1] != _flat(text)[:1].casefold():
        return None
    timed = [w for w in words if w.get("start") is not None and w.get("end") is not None]
    if not timed:
        return None
    return timed[0]["start"], timed[0]["end"]


def _own_speech(words, text):
    """(first start, last end) of the earliest run of ASR words that spells this card's text.

    A card can outlive its own words for a reason that is not a layout fault: the word
    stream repeated the sentence (an ASR loop), so a card timed from the first word to the
    last repetition spans seconds of speech its text only says once. Matching the text
    against the window finds the utterance that actually belongs to the card. Returns None
    when no such run exists (the card is not a repetition artifact).
    """
    if not words:
        return None
    tokens = [t.casefold() for t in _flat(text).split()]
    norm = [str(w.get("text", "")).strip().casefold() for w in words]
    n = len(tokens)
    if not n or n > len(norm):
        return None
    for i in range(len(norm) - n + 1):
        if norm[i : i + n] != tokens:
            continue
        run = [w for w in words[i : i + n] if w.get("start") is not None and w.get("end") is not None]
        if not run:
            return None
        return min(w["start"] for w in run), max(w["end"] for w in run)
    return None


def _repetition_end(words, text, start):
    """End of the contiguous repeat of the card's own utterance, or None.

    A card can be a repetition artifact whose FIRST repetition is too short to show: the
    ASR emitted one word many times and ``hallucination.collapse_runs`` folded the run of
    identical cards into one, keeping the first card's start and the last card's end. Live:
    86 Eighty-Six S01E22's "Princess!" is spoken six times inside a card displayed
    90.50-98.85 s, and its first word is a ZERO-length one (start == end == 90.50); Berserk
    S01E06's "Griffith!" is shouted four times inside a card displayed 1270.81-1285.36 s,
    first utterance 0.52 s. :func:`_own_speech` correctly matches the earliest run, but
    ending the card there lands under ``reflow.MIN_DUR`` (0.0 s and 0.82 s), so the
    documented trim-to-first-utterance give-up fires and the episode parks forever.

    The card's own speech is not one repetition, it is the chain of them: return the end of
    the chain that starts at the card's own start. Chain members are the consecutive
    occurrences of the card's exact token run, each starting no more than ``reflow.GAP_MAX``
    after the previous one ends -- the pipeline's own definition of "no real pause here".
    A repetition separated by more silence (Berserk's last shout, 10 s later) is a different
    utterance and stays outside the chain, exactly as the Cyberpunk trim leaves its later
    repetitions unsubbed.
    """
    tokens = [t.casefold() for t in _flat(text).split()]
    n = len(tokens)
    if not words or not n or n > len(words):
        return None
    norm = [str(w.get("text", "")).strip().casefold() for w in words]
    hits = [
        i
        for i in range(len(norm) - n + 1)
        if norm[i : i + n] == tokens
        and all(words[j].get("start") is not None and words[j].get("end") is not None for j in range(i, i + n))
        and words[i]["start"] >= start - reflow.EPS
    ]
    if len(hits) < 2:
        return None
    chain = [hits[0]]
    for i in hits[1:]:
        if words[i]["start"] - words[chain[-1]]["end"] > reflow.GAP_MAX + reflow.EPS:
            break
        chain.append(i)
    if len(chain) < 2:
        return None
    return max(words[j]["end"] for j in chain)


def _trim_to_speech(text, start, end, words, next_start):
    """Where the card should end if its own speech ends sooner than the card does.

    Only the END moves, only into silence, and only when the card's text really is spoken
    inside the budget -- a card whose text genuinely runs nine seconds is split instead.
    The result can never run into the next card.

    A repetition artifact whose first utterance is under ``reflow.MIN_DUR`` cannot be
    trimmed to that utterance (the card would be unreadable), so it is trimmed to the end
    of its whole repeated run instead, capped at the gate's duration budget. The text is
    still spoken exactly once on screen; repetitions past the run stay unsubbed.
    """
    span = _own_speech(words, text)
    if span is None:
        # The card's text can disagree with the words on spelling alone: the glossary renames
        # a character after the ASR wrote the word stream. A ONE-token card whose window
        # repeats that one word still has an utterance to end at (see _lone_word_span).
        span = _lone_word_span(words, text)
    if span is None:
        return None
    spoken_start, spoken_end = span
    if spoken_start - start > reflow.GAP_MAX:
        return None  # the words start long after the card does: not the same fault
    if spoken_end - start > GATE_MAX_DUR - reflow.EPS:
        return None  # the text itself needs more than one card -> split
    target = min(end, spoken_end + reflow.LINGER)
    if next_start is not None:
        target = min(target, next_start - reflow.MIN_GAP)
    if target - start < reflow.MIN_DUR:
        # The first utterance is too short to display on its own. If the card's text is
        # repeated, its speech is the run, not the first repetition.
        repeat_end = _repetition_end(words, text, start)
        if repeat_end is None:
            if " " in _flat(text):
                return None  # clamped behind the next card or below MIN_DUR: not a trim
            # A one-token card cannot be split, so give the word the readable minimum
            # instead of leaving the ASR's stretch on screen (P28).
            target = start + reflow.MIN_DUR
            if next_start is not None:
                target = min(target, next_start - reflow.MIN_GAP)
            if target - start < reflow.MIN_DUR - reflow.EPS:
                return None
        else:
            target = min(end, repeat_end + reflow.LINGER)
            if next_start is not None:
                target = min(target, next_start - reflow.MIN_GAP)
            target = min(target, start + GATE_CAP)
            if target - start < reflow.MIN_DUR:
                return None
    if end - target < 0.1:
        return None
    return target


def _clamp_one_token(text, start, end, next_start):
    """Where a card whose whole text is ONE token should end, or None.

    A card with no whitespace in its text has nothing to wrap and nothing to split at, so a
    duration fault on one is unreachable by the layout path. Everything the viewer has to
    read is already on screen from the card's first frame -- one token reads in an instant
    -- so the documented exception is to shorten the display to the gate's OWN budget rather
    than park the episode forever. Live: Cowboy Bebop S01E20 #187 displays ``Hello?`` for
    19.07 s and the episode ships no word stream to trim against; Toradora S01E24 #0
    displays ``Ryu!`` across the whole 27.5 s OP, whose first "utterance" is 7.55 s of a
    one-syllable word.

    No character and no start time changes, the result never reaches the next card, and the
    caller re-gates the file: a card that still cannot pass is still refused.

    A repeated-character run is deliberately out of scope: it has its own path (a line
    break inside the run, :func:`_wrap_run`) and its own documented refusal when that break
    still leaves the card over the duration budget.
    """
    flat = _flat(text)
    if " " in flat or _wrap_run(flat) is not None:
        return None
    target = start + GATE_CAP
    if next_start is not None:
        target = min(target, next_start - reflow.MIN_GAP)
    if target - start < reflow.MIN_DUR or end - target < 0.1:
        return None
    return target


def _pieces(text, start, end, words, next_start=None, is_last=False, depth=0):
    """Make ``text`` shown over [start, end] a legal card, or several.

    Returns a list of ``{start, end, text}`` or ``None`` when no legal repair exists.
    Ranked candidate boundaries and the timing math come from ``card_split``, which is
    where the pipeline's one definition of "a legal cut" lives; the gate's duration
    budget is enforced here because 7.5 s is not part of that profile.
    """
    wrapped = _wrap(text)
    dur = end - start
    faults = cue_faults(wrapped, dur)
    if not faults:
        piece = {"start": start, "end": end, "text": wrapped}
        if _wrap_run(_flat(text)) is not None:
            # The break inside this card came from the run wrap, not from a word boundary.
            piece["run_wrap"] = True
        return [piece]
    if depth > 8:  # a legal cut that leaves an illegal card, eight times over: stop
        return None

    # 1. An over-duration card that is not too long to read: end it where its own speech
    #    ends. That is the repetition/stretch case, and trimming silence keeps the text
    #    whole instead of chopping one sentence into one-word cards.
    if all("s card" in f for f in faults):
        if words and not is_last:
            target = _trim_to_speech(text, start, end, words, next_start)
            if target is not None:
                return [{"start": start, "end": target, "text": wrapped, "trimmed": True}]
        # 1b. Nothing to trim to and no boundary to split at: the card's whole text is ONE
        #     token, so shortening its display hides nothing a viewer has not already read.
        target = _clamp_one_token(text, start, end, next_start)
        if target is not None:
            return [{"start": start, "end": target, "text": wrapped, "clamped": True}]

    # 2. Otherwise split at the best available boundary, recursively.
    pair = card_split.find_legal_split(_flat(text), start, end, words)
    if pair is None:
        return None
    out = []
    for half in pair:
        sub_words = card_split.card_words({"words": words}, half["start"], half["end"]) if words else None
        pieces = _pieces(
            half["text"],
            half["start"],
            half["end"],
            sub_words,
            next_start if half is pair[-1] else pair[1]["start"],
            is_last and half is pair[-1],
            depth + 1,
        )
        if pieces is None:
            return None
        out.extend(pieces)
    return out


def _why_unsplittable(text):
    flat = _flat(text)
    if " " not in flat:
        run = _wrap_run(flat)
        if run is not None:
            counts = _run_counts(flat)
            shape = (
                f"{len(flat)} identical chars"
                if len(counts) == 1
                else f"{len(flat)} chars, one letter repeated {max(counts.values())} times"
            )
            wrapped = " ".join(run.split("\n"))
            if len(wrapped) > GATE_MAX_CHARS:
                return (
                    f"single run of {shape}: a line break fits the "
                    f"{GATE_MAX_LINE}-char line, but the card's total "
                    f"({len(wrapped)} with the break) is over the gate's "
                    f"{GATE_MAX_CHARS}-char budget, so it cannot be made displayable "
                    f"without changing words"
                )
            return (
                f"single run of {shape}: the line break fits, but "
                f"the card is still over the {GATE_MAX_DUR:.1f}s budget and a repair "
                f"may not change words (splitting a single run across cards is not a "
                f"layout repair)"
            )
        return (
            f"single unbroken token of {len(flat)} chars: there is no word boundary to "
            f"wrap or split at, and a repair may not change words"
        )
    return (
        f"no word/sentence/clause boundary leaves two cards inside the gate's budget "
        f"({GATE_MAX_CHARS} chars, {GATE_MAX_LINE}/line, {GATE_MAX_DUR:.1f}s)"
    )


def fix_cues(cues, words_doc=None, max_line=GATE_MAX_LINE):
    """Apply the layout repair to a cue list.

    ``cues`` is a list of ``(start, end, text)`` with real newlines. Returns
    ``(new_cues, actions, origin)``: the rewritten cue list, one record per card touched
    with its before/after metrics, and -- per output cue -- the index of the card it came
    from. An untouched card keeps its original bytes; a split card contributes several
    output cues with the same origin. ``(None, reason, None)`` when a card cannot be
    normalized.
    """
    new_cues, actions, origin = [], [], []
    # A song span is not dialogue: its cards carry no word worth re-flowing, and the
    # release's own lyric lines must keep their bytes. `publish_gate` already excludes the
    # span from its dialogue checks; leaving the cards alone here keeps the two in step.
    song = song_spans.indexes(cues)
    for index, (start, end, text) in enumerate(cues):
        flat = _flat(text)
        dur = end - start
        if index in song or not cue_faults(text, dur, max_line):
            new_cues.append((start, end, text))
            origin.append(index)
            continue
        # A music marker that outlives the screen budget is not a layout fault and has no
        # words to keep: drop it through the song/music policy. Never wrap or split-bail.
        if is_music_marker(flat) and dur > GATE_MAX_DUR + reflow.EPS:
            actions.append(
                {
                    "index": index,
                    "action": "drop-music",
                    "before": {
                        "start": round(start, 3),
                        "end": round(end, 3),
                        "dur": round(dur, 3),
                        "chars": len(flat),
                        "longest": _line_len(text),
                    },
                    "after": [],
                }
            )
            continue
        words = card_split.card_words(words_doc, start - WORDS_LEAD, end) if words_doc else None
        next_start = cues[index + 1][0] if index + 1 < len(cues) else None
        pieces = _pieces(text, start, end, words, next_start, is_last=index == len(cues) - 1)
        if pieces is None:
            return (
                None,
                {
                    "index": index,
                    "start": round(start, 3),
                    "end": round(end, 3),
                    "dur": round(dur, 3),
                    "chars": len(flat),
                    "longest": _line_len(text),
                    "reason": _why_unsplittable(text),
                },
                None,
            )
        if pieces[0].get("trimmed"):
            action = "trim-end"
        elif len(pieces) > 1:
            action = "split"
        elif pieces[0].get("run_wrap"):
            action = "wrap-run"
        elif pieces[0].get("clamped"):
            action = "clamp-duration"
        else:
            action = "rewrap"
        entry = {
            "index": index,
            "action": action,
            "before": {
                "start": round(start, 3),
                "end": round(end, 3),
                "dur": round(dur, 3),
                "chars": len(flat),
                "longest": _line_len(text),
            },
            "after": [
                {
                    "start": round(p["start"], 3),
                    "end": round(p["end"], 3),
                    "dur": round(p["end"] - p["start"], 3),
                    "chars": len(_flat(p["text"])),
                    "lines": len(p["text"].split("\n")),
                    "longest": _line_len(p["text"]),
                }
                for p in pieces
            ],
        }
        if action == "clamp-duration":
            # A duration clamp is a policy exception, not a layout repair: the audit must say
            # so, and that no character moved.
            entry["reason"] = (
                "the card's whole text is one token, with no word boundary to wrap or split "
                f"at; its display was clamped to the gate's {GATE_MAX_DUR:.1f}s budget and "
                "no character changed"
            )
        actions.append(entry)
        new_cues.extend((p["start"], p["end"], p["text"]) for p in pieces)
        origin.extend([index] * len(pieces))
    return new_cues, actions, origin


# --- the correction lane (P24) -------------------------------------------------------


def correct_cues(cues, gloss):
    """Re-apply the show's own curated corrections to a cue list's TEXT.

    ``gloss`` is a dict from ``glossary.load`` (empty means no-op). Each cue is corrected
    one physical line at a time: a card's break is layout the pipeline chose, and
    ``glossary.correct`` works a line at a time, so the break count never moves. Timing is
    copied through untouched -- this lane changes words, never when they are shown.

    A song-span card is never corrected. A glossary rule is admitted from dialogue, and a
    lyric that happens to match one (Frieren S02E01's glossary carries
    ``Furikaereba -> Frieren``) must keep the release's own words: no correction can make
    a lyric right, and rewriting it ships "Frieren itsumo." where the song sings
    "Furikaereba itsumo." -- which is exactly what this lane did before song spans existed.

    Returns ``(cues, corrections)``; ``corrections`` names every card that changed, with
    the text before/after, so the audit says exactly what was re-applied.
    """
    names = gloss.get("names") or []
    token_fixes = gloss.get("token_fixes") or {}
    phrase_fixes = gloss.get("phrase_fixes") or {}
    if not (names or token_fixes or phrase_fixes):
        return cues, []
    rules = {"names": names, "token_fixes": token_fixes, "phrase_fixes": phrase_fixes, "protected": gloss.get("protected")}
    song = song_spans.indexes(cues)
    out, corrections = [], []
    for index, (start, end, text) in enumerate(cues):
        if index in song:
            out.append((start, end, text))
            continue
        orig = text
        text, changed = _phrase_across_break(text, phrase_fixes)
        lines = []
        for line in text.split("\n"):
            fixed, n = glossary_text.correct(line, rules)
            lines.append(fixed)
            changed += n
        if not changed:
            out.append((start, end, orig))
            continue
        new_text = "\n".join(lines)
        out.append((start, end, new_text))
        corrections.append({"index": index, "changes": changed, "before": orig, "after": new_text})
    return out, corrections


def _phrase_across_break(text, phrase_fixes):
    """Phrase fixes whose words a card's line break splits ("coat\netsu"), as ``(text, changes)`` (#396).

    The gate reads a card's lines joined, so it finds such a mishear; the per-line correction
    below never sees the whole phrase. The fixed words go on the first line and the break
    stays after them, so the card keeps its line count."""
    n = 0
    if "\n" not in text:
        return text, 0
    for key in sorted(phrase_fixes, key=len, reverse=True):
        words = key.split()
        if len(words) < 2:
            continue
        rx = re.compile(r"\b" + r"\s+".join(map(re.escape, words)) + r"\b[ \t]*", re.I)
        hits = []

        def swap(m, v=phrase_fixes[key], hits=hits):
            if "\n" not in m.group(0):
                return m.group(0)  # on one line: the per-line correction handles it
            hits.append(1)
            return v + "\n"

        text = rx.sub(swap, text)
        n += len(hits)
    return text, n


def _corrections_summary(corrections, limit=3):
    """One line naming what the glossary fixed, before -> after (first few cards)."""
    parts = []
    for c in corrections[:limit]:
        parts.append(f"card #{c['index']} {c['before']!r} -> {c['after']!r}")
    more = len(corrections) - len(parts)
    return (
        "re-applied the glossary's corrections to "
        f"{len(corrections)} card(s): " + "; ".join(parts) + (f"; +{more} more" if more > 0 else "")
    )


def _parse_rendered(path, text):
    """Parse a rendered sidecar the same way the gate does."""
    parser = publish_gate.parse_ass if names.is_ass(path) else publish_gate.parse_srt
    return parser(text, strict=path.endswith(names.WORK_SUFFIXES))


def _write_product(path, new_text):
    """Replace the product in place, after keeping one pre-fix copy."""
    _backup(path)
    atomic_write(path, lambda f: f.write(new_text), mode=MODE_KEEP)


# --- reading and writing the artifact ------------------------------------------------


def _fmt_ass(t):
    # Round to centiseconds FIRST: formatting the seconds field alone rounds 59.996 up to
    # "60.00" with no carry into the minute (#424).
    t = round(max(0.0, t), 2)
    h = int(t // 3600)
    m = int((t - h * 3600) // 60)
    s = t - h * 3600 - m * 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _fmt_srt(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int((t - h * 3600) // 60)
    s = t - h * 3600 - m * 60
    ms = int(round((s - int(s)) * 1000))
    if ms == 1000:
        ms, s = 0, s + 1
        if int(s) == 60:
            s, m = 0, m + 1
            if m == 60:
                m, h = 0, h + 1
    return f"{h:02d}:{m:02d}:{int(s):02d},{ms:03d}"


_ASS_TAGS = re.compile(r"^((?:\{[^}]*\})*)")


def _ass_events(lines):
    """Index every scored Dialogue line: its line number, its prefix fields, its text.

    Mirrors ``publish_gate.load_cues``: on a styled sidecar the scored dialogue is the
    ``Dubtitles`` style; signs, lyrics and title cards are left exactly where they are.
    """
    start = None
    for i, line in enumerate(lines):
        if line.strip() == "[Events]":
            start = i
            break
    if start is None:
        return []
    fmt = next((ln for ln in lines[start:] if ln.startswith("Format:")), "")
    fields = [f.strip() for f in fmt[len("Format:") :].split(",")] if fmt else []
    nf = max(1, len(fields))
    has_style = episode_quality.has_dialogue_style("\n".join(lines))
    events = []
    for i in range(start, len(lines)):
        line = lines[i]
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", nf - 1)
        if len(parts) < nf:
            continue
        if episode_quality.ass_role(parts[3], has_style) != "dialogue":
            continue
        events.append({"line": i, "prefix": parts[: nf - 1], "text": parts[-1]})
    return events


def render_ass(text, cues, origin, touched, dropped=frozenset()):
    """Rewrite only the cards the repair touched, in place, preserving every other byte.

    Editing lines rather than re-serialising through a subtitle library is deliberate: a
    re-serialise loses the file's own override tags and can move sign/song events, which
    this pipeline promises not to do.

    ``dropped`` names source cards removed from the output entirely (a music marker); their
    Dialogue lines are deleted and every other line keeps its bytes.
    """
    lines = text.splitlines()
    events = _ass_events(lines)
    if len(events) != len({*origin} | set(dropped)):
        raise ValueError(f"{len(events)} dialogue events but {len({*origin} | set(dropped))} source cards")
    groups = {}
    for k, (start, end, body) in enumerate(cues):
        groups.setdefault(origin[k], []).append((start, end, body))
    replacement = {}
    for i, ev in enumerate(events):
        if i in dropped:
            replacement[ev["line"]] = None  # marker: this Dialogue line is removed
            continue
        if i not in touched:
            continue
        tags = _ASS_TAGS.match(ev["text"]).group(1)
        out = []
        for start, end, body in groups[i]:
            prefix = list(ev["prefix"])
            prefix[1] = _fmt_ass(start)
            prefix[2] = _fmt_ass(end)
            out.append(",".join(prefix) + "," + tags + body.replace("\n", "\\N"))
        replacement[ev["line"]] = "\n".join(out)
    out = []
    for i, line in enumerate(lines):
        if i in replacement:
            if replacement[i] is not None:
                out.append(replacement[i])
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def _srt_blocks(text):
    blocks = []
    for lines in episode_quality.srt_blocks(text):
        if len(lines) < 2 or "-->" not in lines[1]:
            continue
        a, b = lines[1].split("-->")
        blocks.append(
            {"start": publish_gate._srt_time(a.strip()), "end": publish_gate._srt_time(b.strip()), "body": "\n".join(lines[2:])}
        )
    return blocks


def render_srt(text, cues, origin, touched, dropped=frozenset()):
    blocks = _srt_blocks(text)
    if len(blocks) != len({*origin} | set(dropped)):
        raise ValueError(f"{len(blocks)} srt blocks but {len({*origin} | set(dropped))} source cards")
    out = []
    for i, (start, end, body) in enumerate(cues, 1):
        if origin[i - 1] not in touched:
            body = blocks[origin[i - 1]]["body"]
        out.append(f"{i}\n{_fmt_srt(start)} --> {_fmt_srt(end)}\n{body}")
    return "\n\n".join(out) + ("\n" if text.endswith("\n") else "")


def load_artifact(stem):
    """Our own subtitle file: (path, cues, renderer) or (None, [], None).

    ``.dub.en.*`` files beside the video are dub captions, never read or rewritten (#479).
    """
    path, cues = publish_gate.load_cues(stem)
    if not path:
        return None, [], None
    text = open(path, encoding="utf-8-sig", errors="replace").read()  # noqa: SIM115
    if not names.is_ass(path):
        return path, cues, lambda new, org, touched, dropped=frozenset(): render_srt(text, new, org, touched, dropped)
    return path, cues, lambda new, org, touched, dropped=frozenset(): render_ass(text, new, org, touched, dropped)


# --- audit ---------------------------------------------------------------------------


def read_audit(stem):
    from dubtitlerr.core import artifact_store

    doc = artifact_store.get_json(stem, AUDIT_KIND)
    return doc if isinstance(doc, dict) else {}


def _write_audit(stem, doc):
    from dubtitlerr.core import artifact_store

    artifact_store.put_text(stem, AUDIT_KIND, json.dumps(doc, indent=1))


def _signature(fails, artifact):
    """What makes two refusals 'the same' for escalation purposes."""
    blob = (artifact or "") + "\0" + "\0".join(sorted(fails))
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


# --- parked episodes ------------------------------------------------------------------
#
# A give-up is deterministic: the same artifact, words and code produce the same refusal
# forever. Re-running it every merge pass (every MERGE_INTERVAL) burns the episode's slot
# and proves nothing -- the owner, on four episodes churning every ~10 minutes: "no point in
# it constantly trying over and over again." So the verdict is persisted WITH the code that
# produced it, and the pass skips it until one of three things changes:
#
#   * the ATTEMPT STAMP (tier versions + GATE_FIX_EPOCH) stops matching what is running --
#     a deployed fix retries the episode exactly once, and it either heals or re-parks
#     under the new stamp; or
#   * a run request for the show was created AFTER the park -- an explicit "try this again"
#     beats the parked verdict once, and the re-park is newer than the request, so a second
#     retry needs a second request; or
#   * the park says the video's length could not be read, and now it can: a share that was slow
#     for a moment must not hold a good episode, and asking costs one ffprobe, not a repair.
#
# The record is a `parked` row in the artifact store, keyed by the episode stem like the
# `done` stamp and every other internal artifact.


def _glossary_fingerprint(stem):
    """What the correction lane/gate would read from this episode's glossary, hashed.

    Only the fields that decide a correction or a gate finding: names and the hard_fixes
    split (token/phrase). A glossary edit is exactly what heals a parked episode, so it has
    to move the attempt stamp -- otherwise the park would outlive its own fix. Empty string
    when there is no glossary (nothing can change, so nothing should retry).
    """
    try:
        path = publish_gate.glossary_for(stem)
        gloss = glossary_text.load(path, stem) if path else {}
    except Exception:  # noqa: BLE001 - a glossary that cannot load must not break the stamp
        return ""
    if not gloss:
        return ""
    blob = json.dumps(
        {
            "names": sorted(gloss.get("names") or []),
            "token": sorted((gloss.get("token_fixes") or {}).items()),
            "phrase": sorted((gloss.get("phrase_fixes") or {}).items()),
            # only when there are any, so the stamp of every other show stays what it was
            **({"protected": sorted(gloss["protected"])} if gloss.get("protected") else {}),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def attempt_stamp(stem=None):
    """The runtime values that decide whether a parked verdict is still authoritative.

    ``stem`` adds the glossary fingerprint, so a glossary change re-attempts that show's
    parked episodes exactly once (P17's retry discipline, extended to the glossary). The
    no-argument form is the version-only stamp: that is all a park record from before the
    glossary field carries.
    """
    from dubtitlerr.core import common

    stamp = {
        "transcribe_version": common.TRANSCRIBE_VERSION,
        "text_version": common.TEXT_VERSION,
        "gate_fix_epoch": GATE_FIX_EPOCH,
    }
    if stem is not None:
        stamp["glossary"] = _glossary_fingerprint(stem)
    return stamp


def read_park(stem):
    from dubtitlerr.core import artifact_store

    doc = artifact_store.get_json(stem, PARK_KIND)
    return doc if isinstance(doc, dict) else {}


class ParkRecordError(ValueError):
    """A park file claims a give-up but its fields cannot be trusted (a hand edit, a bad clock)."""


def validate_park(doc):
    """Raise ParkRecordError unless a parked document carries the fields that are read from it.

    Read strictly on purpose: the alternative -- letting a bad ``at`` raise ValueError inside a
    caller that reads any exception as "the verdict no longer stands" -- silently unparked the
    episode and deleted the record. A record nobody can vouch for stays parked until a human
    looks at it.

    The required stamp keys are the version/epoch triple, which every park record has always
    carried. The glossary fingerprint is COMPARED, not required: a record written before it
    existed is merely stale (a retry heals or re-parks it), never unusable.
    """
    at = doc.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at) or at < 0:
        raise ParkRecordError(f"park record has no usable 'at' timestamp: {at!r}")
    stamp, now = doc.get("attempt_stamp"), attempt_stamp()
    # Typed against TODAY's stamp, not against int: if a version ever becomes a string the
    # validator follows it, so a legitimate record is never called unusable.
    if not isinstance(stamp, dict) or not all(k in stamp and type(stamp[k]) is type(now[k]) for k in now):
        raise ParkRecordError(f"park record has no usable attempt stamp: {stamp!r}")


def _write_park(stem, result, at):
    from dubtitlerr.core import artifact_store

    doc = {
        "parked": True,
        "at": at,
        "outcome": result["outcome"],
        "summary": result["summary"],
        "fails": result.get("fails_after") or result.get("fails", []),
        "attempt_stamp": attempt_stamp(stem),
    }
    artifact_store.put_text(stem, PARK_KIND, json.dumps(doc, indent=1))


def clear_park(stem):
    """Drop a parked verdict (healed, or about to be re-attempted). Never raises."""
    from dubtitlerr.core import artifact_store

    try:
        artifact_store.delete(stem, PARK_KIND)
    except Exception:  # noqa: BLE001, S110 - 'never raises' is this function's whole contract.
        # Already absent, or a store that cannot be reached: nothing left to clear.
        pass


def _requests_dir():
    return os.environ.get("REQUESTS_DIR") or os.path.join(os.environ.get("CONFIG_DIR", "/config"), "requests")


def request_since(show, when):
    """True if a queued/finished run request for ``show`` was created after ``when``.

    A request file's mtime is its creation time (a pending -> done move is a rename), so
    "newer than the park" is exactly "somebody asked again after this episode gave up".
    Read-only, and a broken/unreadable queue means no request: the parked verdict stands.
    """
    if not show:
        return False
    rdir = _requests_dir()
    for d in (rdir, os.path.join(rdir, "done")):
        try:
            entries = list(os.scandir(d))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file() or entry.name.startswith(".") or not entry.name.endswith((".json", ".running")):
                continue
            try:
                if entry.stat().st_mtime <= when:
                    continue
                with open(entry.path, encoding="utf-8") as f:
                    doc = json.load(f)
            except (OSError, ValueError):
                continue
            if isinstance(doc, dict) and doc.get("show") == show:
                return True
    return False


def parked_state(stem, show=None):
    """``(parked, note)`` -- is this episode's give-up still authoritative?

    ``parked`` True means an ordinary pass must not re-attempt it. False with a non-empty
    note means a parked verdict exists but is stale (a code/version change or a newer run
    request), i.e. retry this pass.
    """
    doc = read_park(stem)
    if not doc.get("parked"):
        return False, ""
    validate_park(doc)
    stamp = doc.get("attempt_stamp")
    if stamp != attempt_stamp(stem):
        return False, "the attempt stamp changed since the park (a fix or version bump)"
    if request_since(show, float(doc.get("at") or 0)):
        return False, "a run request was created after the park"
    if publish_gate.NO_LENGTH in (doc.get("fails") or []) and publish_gate.video_duration(stem):
        return False, "the video's length can be read now"
    return True, (
        f"gate_fix gave up ({doc.get('outcome')}): {doc.get('summary', '')}"
        + " — retries on a version/epoch change or a new run request"
    )


# --- one attempt ---------------------------------------------------------------------


def _fixed_summary(actions):
    """One line naming what was done to which card, before -> after."""
    parts = []
    for a in actions:
        before = a["before"]["dur"]
        if a["action"] == "trim-end":
            parts.append(f"card #{a['index']} ended at its own speech ({before:.2f}s -> {a['after'][0]['dur']:.2f}s)")
        elif a["action"] == "drop-music":
            parts.append(f"card #{a['index']} dropped (music marker over {GATE_MAX_DUR:.1f}s, {before:.1f}s, no words)")
        elif a["action"] == "split":
            parts.append(f"card #{a['index']} split into {len(a['after'])} (longest {max(x['dur'] for x in a['after']):.2f}s)")
        elif a["action"] == "wrap-run":
            parts.append(
                f"card #{a['index']} repeated-character run wrapped onto "
                f"{a['after'][0]['lines']} lines "
                f"(longest {a['after'][0]['longest']} chars)"
            )
        elif a["action"] == "clamp-duration":
            parts.append(
                f"card #{a['index']} is one token over {before:.2f}s: display clamped to "
                f"{a['after'][0]['dur']:.2f}s (the gate's {GATE_MAX_DUR:.1f}s budget, text unchanged)"
            )
        else:
            parts.append(f"card #{a['index']} re-wrapped")
    return "; ".join(parts)


def attempt(stem, duration=None, max_line=GATE_MAX_LINE, dry_run=False):
    """Run the bounded repair once. Returns a result dict; writes only when it fixes.

    The returned ``code`` is the CLI's exit code (see the module docstring).
    """
    path, cues, render = load_artifact(stem)
    result = {
        "artifact": path,
        "code": 1,
        "outcome": OUTCOME_STILL_FAILING,
        "summary": "",
        "fails": [],
        "fails_after": [],
        "fixes": [],
    }
    if not path:
        result.update(
            outcome=OUTCOME_CANNOT_EVALUATE,
            summary=f"no subtitle artifact for {os.path.basename(stem)} (the gate cannot evaluate it)",
        )
        return _finish(stem, result, dry_run, parked=True)

    dur = duration if duration is not None else publish_gate.video_duration(stem)
    gloss_path = publish_gate.glossary_for(stem)
    mishears = publish_gate.glossary_mishears(gloss_path) if gloss_path else []
    gloss = glossary_text.load(gloss_path, stem) if gloss_path else {}
    before = publish_gate.verdict(stem, cues, dur, mishears, max_line=max_line)
    result["fails"] = before
    detail.log(f"gate_fix: detail {os.path.basename(stem)}: before={before}")
    if not before:
        result.update(code=0, outcome=OUTCOME_NOOP, summary=f"{os.path.basename(path)} already passes the gate")
        if not dry_run:
            clear_park(stem)  # a healed episode must not stay parked
        return result  # NO-OP: no audit entry, no stage record, no bytes touched

    # P24: the correction lane. A product assembled before a glossary fix landed still
    # spells the mishear the glossary NOW knows how to fix, and that used to park forever.
    # Re-apply the show's own curated corrections to the stored text first; the in-memory
    # re-gate below decides whether that heals the file, so a partial correction is never
    # written. Timing and line breaks are carried through untouched (see correct_cues).
    cues, corrections = correct_cues(cues, gloss)
    detail.log(f"gate_fix: detail {os.path.basename(stem)}: corrections={[c.get('index') for c in corrections]}")
    corrected = {c["index"] for c in corrections}
    after = before
    if corrections:
        result["corrections"] = corrections
        corrected_text = render(cues, range(len(cues)), corrected)
        after = publish_gate.verdict(stem, _parse_rendered(path, corrected_text), dur, mishears, max_line=max_line)
        result["fails_after"] = after
        if not after:
            result.update(code=0, outcome=OUTCOME_CORRECTED, summary=_corrections_summary(corrections) + " — gate passes")
            if not dry_run:
                _write_product(path, corrected_text)
                _record(stem, result, parked=False, failures_before=before)
            else:
                # A dry run hands the caller the text it would write, so a review surface can
                # show the exact before/after without re-implementing this module's decisions (#520).
                result["product"] = corrected_text
            return result

    _layout, other = split_fails(after)
    detail.log(f"gate_fix: detail {os.path.basename(stem)}: layout={_layout} other={other}")
    music = [
        i for i, (start, end, text) in enumerate(cues) if is_music_marker(_flat(text)) and end - start > GATE_MAX_DUR + reflow.EPS
    ]
    # A non-layout finding that the correction lane could not heal is still not attempted --
    # UNLESS the file also carries music markers to drop. A marker is not dialogue, and
    # removing it is not a transcript repair; it can also lift the punctuation ratio
    # honestly (Blue Eye S01E06: 59.4% before its three over-duration '♪♪' cards, 60.2%
    # after). The in-memory re-gate decides: if any finding survives, nothing is written.
    if other and not music:
        summary = "not a layout fault (needs the transcript or a model): " + "; ".join(other)
        if other == [publish_gate.NO_LENGTH]:
            summary = f"{publish_gate.NO_LENGTH}; checked again every pass, or replace the video"
        if corrections:
            summary = _corrections_summary(corrections) + " — the gate still refuses: " + "; ".join(other)
        result.update(outcome=OUTCOME_UNSUPPORTED, summary=summary)
        return _finish(stem, result, dry_run, parked=True)

    words_doc = None
    try:
        from dubtitlerr.core import common

        # The words doc is a store row now (P39); read_words is the one reader every stage
        # shares, so a fixer and a repair see the same words (or the same absence).
        words_doc = common.read_words(stem)
    except ImportError:
        # This module is also imported where `common`'s pysubs2 is unavailable (the gate
        # alone). No words reader is better than failing the whole dry run.
        words_doc = None

    new_cues, actions, origin = fix_cues(cues, words_doc, max_line=max_line)
    detail.log(f"gate_fix: detail {os.path.basename(stem)}: fix_cues={actions}")
    if new_cues is None:
        result.update(
            outcome=OUTCOME_UNFIXABLE,
            fix=actions,
            summary=(f"card #{actions['index']} cannot be normalized: " + actions["reason"]),
        )
        return _finish(stem, result, dry_run, parked=True)
    result["fixes"] = actions

    # Re-gate IN MEMORY before a byte is written: a partial fix must never ship. A card the
    # correction lane rewrote is repainted too, even when the layout left it alone.
    touched = {a["index"] for a in actions} | corrected
    dropped = {a["index"] for a in actions if a["action"] == "drop-music"}
    new_text = render(new_cues, origin, touched, dropped)
    after_cues = _parse_rendered(path, new_text)
    after = publish_gate.verdict(stem, after_cues, dur, mishears, max_line=max_line)
    result["fails_after"] = after
    if after:
        result.update(outcome=OUTCOME_STILL_FAILING, summary="fixed the layout but the gate still refuses: " + "; ".join(after))
        return _finish(stem, result, dry_run, parked=True)

    summary = _fixed_summary(actions) + " — gate passes"
    if corrections:
        summary = _corrections_summary(corrections) + "; " + summary
    result.update(code=0, outcome=OUTCOME_FIXED, summary=summary)
    if not dry_run:
        _write_product(path, new_text)
        _record(stem, result, parked=False, failures_before=before)
    else:
        result["product"] = new_text  # see the corrected branch above (#520)
    return result


def _finish(stem, result, dry_run, parked):
    """Attach the exit code and (when not a dry run) persist the attempt."""
    if dry_run:
        result["code"] = 1 if parked else 0
        return result
    _record(stem, result, parked=parked)
    return result


def _backup(path):
    """One pre-fix copy, refreshed per attempt: the artifact is a product, not scratch."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as src:
            text = src.read()
        atomic_write(path + BACKUP_SUFFIX, lambda f: f.write(text), mode=MODE_KEEP)
    except OSError:
        pass  # a backup that cannot land must not block the fix itself


def _record(stem, result, parked, failures_before=None):
    """Append the attempt to the audit file, write the stage record, set the exit code.

    "Parked" means a deterministic give-up. It is persisted as a ``parked`` store row
    with the attempt stamp that produced it, so ordinary
    passes skip the episode instead of re-attempting it; see :func:`parked_state`. The
    escalation block still remembers the signature of the last refusal it surfaced, so a
    standing refusal is notified once and then recorded as already-known (exit 1).
    """
    doc = read_audit(stem)
    attempts = doc.get("attempts") if isinstance(doc.get("attempts"), list) else []
    fails_before = failures_before if failures_before is not None else result["fails"]
    entry = {
        "at": time.time(),
        "outcome": result["outcome"],
        "summary": result["summary"],
        "artifact": result.get("artifact"),
        "fails_before": fails_before,
        "fails_after": result.get("fails_after", []),
        "fixes": result.get("fixes", []),
    }
    if result.get("corrections"):
        entry["corrections"] = result["corrections"]
    if result.get("fix"):
        entry["unfixable"] = result["fix"]
    attempts.append(entry)
    doc["attempts"] = attempts[-MAX_AUDIT_ATTEMPTS:]
    doc["artifact"] = result.get("artifact")
    dropped = sum(1 for a in entry["fixes"] if a.get("action") == "drop-music")
    if dropped:
        doc["music_cues_dropped"] = int(doc.get("music_cues_dropped") or 0) + dropped

    sig = _signature(result.get("fails_after") or fails_before, result.get("artifact"))
    previous = (doc.get("escalation") or {}).get("signature")
    if parked:
        if previous == sig:
            result["code"] = 1  # known refusal: keep the log line, skip the notification
        else:
            doc["escalation"] = {"signature": sig, "at": entry["at"], "reason": result["summary"]}
            result["code"] = 3
    else:
        result["code"] = 0 if result["outcome"] in PASSED else 1
    # Persist (or drop) the parked verdict. A give-up is remembered WITH the stamp that
    # produced it; anything else clears it, because this pass just re-examined the file.
    if parked and result["outcome"] in PARKED_OUTCOMES:
        try:
            _write_park(stem, result, entry["at"])
        except OSError:
            pass  # the audit + stage record still record the refusal
    else:
        clear_park(stem)
    _write_audit(stem, doc)
    outcome = "ok" if result["outcome"] in PASSED else "refused"
    try:
        from dubtitlerr.core import common

        common.write_stage(stem, "gate_fix", outcome, f"{result['outcome']}: {result['summary']}"[:300])
    except (ImportError, OSError, ValueError):
        # The stage note is advisory; the verdict is already in the audit doc written above.
        pass


# --- CLI -----------------------------------------------------------------------------


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("stem", help="path stem without .eng.dubtitles.<ext>[.work]")
    ap.add_argument("--duration", type=float, default=None, help="container duration in seconds (default: ffprobe the video)")
    ap.add_argument("--max-line", type=int, default=GATE_MAX_LINE)
    ap.add_argument("--dry-run", action="store_true", help="report what would be fixed; write nothing at all")
    ap.add_argument(
        "--parked",
        action="store_true",
        help="exit 0 if this episode is parked and the verdict still stands; print the reason. Writes nothing.",
    )
    ap.add_argument("--unpark", action="store_true", help="drop the parked verdict so the next attempt runs now")
    ap.add_argument("--show", default=None, help="--parked: show name, to honour a run request created after the park")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if a.parked:
        try:
            parked, note = parked_state(a.stem, show=a.show)
        except ParkRecordError as exc:  # exit 3: "cannot tell" -- never "not parked"
            print(f"gate_fix: {os.path.basename(a.stem)}: {exc}")
            return 3
        if note:
            print(note)
        return 0 if parked else 1
    if a.unpark:
        clear_park(a.stem)
        return 0
    try:
        result = attempt(a.stem, duration=a.duration, max_line=a.max_line, dry_run=a.dry_run)
    except (OSError, ValueError) as exc:
        print(f"gate_fix: cannot evaluate {os.path.basename(a.stem)}: {exc}")
        return 2
    if a.json:
        print(json.dumps({k: v for k, v in result.items() if k != "code"}, indent=1))
    else:
        if result["outcome"] == OUTCOME_FIXED and a.dry_run:
            head = "gate_fix: would fix"
        else:
            head = "gate_fix:"
        print(f"{head} {os.path.basename(a.stem)} — {result['outcome']}: {result['summary']}")
    return result["code"]


if __name__ == "__main__":
    sys.exit(main())
