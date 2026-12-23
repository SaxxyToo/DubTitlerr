#!/usr/bin/env python3
"""Reflow whisper word-level output into clean, well-timed subtitle cards.

Pure stdlib, deterministic, no CUDA/whisper imports — so the segmentation/timing
rules are fully unit-testable in isolation. ``generate.py`` adapts faster-whisper
objects into the plain dicts below and calls :func:`reflow`.

Data shapes
-----------
word    : {"text": str, "start": float|None, "end": float|None,
           "prob": float, "seg": int}   # seg = index into ``segments``
segment : {"start": float, "end": float, "no_speech_prob": float}
Card    : {"start": float, "end": float,               # DISPLAY timing (after timing)
           "source_start": float, "source_end": float, # SOURCE timing (spoken span)
           "text": str,                                # text may hold one '\\n'
           "avg_logprob": float, "no_speech_prob": float}

The cards satisfy the A1 spec: Netflix readability profile, start pinned to the
spoken onset, never gluing across a >0.5 s pause, end extended into trailing
silence for readability.
Built with help of Claude (Anthropic).
"""

from __future__ import annotations

import bisect
import math
import re

# --- Netflix readability profile (the acceptance criteria, in code) ----------
MAX_LINE = 42  # chars per line
MAX_LINES = 2
MAX_CHARS = MAX_LINE * MAX_LINES  # 84 — a single card's text ceiling
MAX_CPS = 17.0  # reading speed (visible chars / display seconds)
MIN_DUR = 0.83  # seconds
MAX_DUR = 7.0  # seconds
MIN_GAP = 0.083  # ~2 frames @ 24 fps — minimum gap between cards
REPEAT_MIN_CHARS = 24  # a word this long that is ONE unit repeated is an ASR loop, not speech
REPEAT_UNIT = re.compile(r"^(\s*)(.{1,4})\2{5,}(\s*)$", re.S | re.I)
CUT_SNAP = 0.25  # a card boundary this close to a scene cut is moved onto the cut
LEAD_IN = 0.12  # a card may appear this long before its first word is spoken
LINGER = 0.30  # ...and stay this long after its last word, into silence only
MAX_END_TRIM = 0.60  # a word end this far inside a measured silence is an ASR overrun
CHAIN_GAP = 12 * 1001 / 24000  # 12 film frames (0.5005 s): gaps below this are closed to MIN_GAP when nothing blocks it
GAP_MAX = 0.5  # hard span break: never glue words across a pause this long
# Within a whisper segment the words are one continuous utterance, so any gap is an
# alignment artifact, not silence — close it (== GAP_MAX so the only real splits left
# are at segment boundaries, where genuine pauses land). Prevents leading-word orphans.
DEJITTER_GAP = GAP_MAX
# (C) MEASURED silence outranks the segment's claim of continuity. When the caller
# passes silence regions (reflow(..., silences=...), from the episode's dub audio),
# a gap that is at least SPLIT_PAUSE_MIN long and overlaps a MEASURED region of at
# least GAP_SILENCE_MIN is a real pause: it is never closed by _dejitter, split_spans
# cuts there, and merge_runts never merges across it. The SPLIT_PAUSE_MIN floor is
# not decoration: a gap below it is word-timing slack around a nearby silence edge,
# and splitting there makes time_cards' MIN_DUR forward-steal push the later cards
# across the very silence being respected. With no silences (or none qualifying) the
# behavior is exactly the pre-feature one.
GAP_SILENCE_MIN = 0.30  # a measured region must be this long to make a gap a pause
SENT_END = ".!?…"
CLAUSE = ",;:"
# --- Syntax-aware line breaking (Netflix, BBC and DCMP line-treatment rules) --
# A balanced break is not automatically a good break: it can separate an article
# from its noun or an auxiliary from its verb. These classes let wrap_balance()
# prefer a legal, syntactic split over a merely even one.
DETERMINERS = frozenset("a an the this that these those my your his her its our their some any no every each both all".split())
AUXILIARIES = frozenset(
    "am is are was were be been being have has had do does did will would shall should can could may might must".split()
)
SUBJECT_PRONOUNS = frozenset("i you he she it we they who".split())
PREPOSITIONS = frozenset(
    "about above across after against along among around at before behind below "
    "beneath beside between beyond by during for from in inside into near of off "
    "on onto out outside over past since through throughout to toward towards "
    "under underneath until up upon with within without".split()
)
CONJUNCTIONS = frozenset("and but or nor so because if when while although though since unless until whereas whether".split())
HONORIFICS = frozenset("mr mrs ms dr prof sir lady lord miss".split())
NEGATIONS = frozenset("not never".split())
# Adjective+noun is not detectable without a POS tagger; this closed list covers the
# high-frequency cases that actually occur at a 42-character boundary. A false positive
# only declines a split (the next-best candidate wins), so conservatism is safe.
ADJECTIVES = frozenset(
    "black white red blue green yellow old young new big small little long short tall "
    "good bad best worst first last same other own whole real true false happy sad "
    "angry pretty ugly beautiful dark light hot cold warm cool fast slow hard soft "
    "easy difficult elderly".split()
)
REFLEXIVES = frozenset("myself yourself himself herself itself ourselves yourselves themselves".split())
# Capitalized words that commonly START a sentence or line; they must not read as a
# first-name/last-name split when the next word is also capitalized.
SENTENCE_STARTERS = frozenset(
    "i well oh hey yes no okay ok please thanks thank hello hi sorry right sure maybe "
    "god come look wait stop what why how who where when".split()
)
SPLIT_PAUSE_MIN = 0.2  # seconds: the absolute floor for "that was a pause, not
# alignment noise". In continuous speech EVERY inter-word gap is
# a few hundredths of a second, and ~0.2 s is about where a
# listener stops hearing a word boundary and starts hearing a
# break. Kept below GAP_MAX (0.5), above which the span is cut
# outright and this tier never sees the gap at all.
SPLIT_PAUSE_K = 3.0  # ...AND the gap must stand out from THIS piece's own gap
# distribution: >= 3x its median gap. A fixed floor alone
# misjudges both ends -- fast dialogue never reaches it, slow
# dialogue clears it at every single word, which is the same
# arbitrary cut in different clothes. Median, not mean, so one
# long gap cannot inflate the threshold it has to clear.
PROB_FLOOR = 1e-4  # clamp before ln() so prob==0 doesn't give -inf


EPS = 1e-6  # float slack for every threshold comparison. conf.json stores
# 3-decimal values, so a duration re-derived from them lands a
# hair either side of the constant it was set to.


MAX_START_TRIM = 2.0  # seconds: the longest leading pause a card start may be trimmed
# A start trim may skip at most this much SOUND before the pause it jumps to. A short stretch is
# whisper pulling the first word's onset back into the pause (the 'Himmel' class); a longer one is
# the first word really spoken before the pause, its end stretched across it. Measured against
# the dub captions' cue starts on 257 gold episodes (#424): past 0.5 s the untrimmed start sits
# closer to the caption 740 times vs 254; below 0.3 s the trim wins 483 vs 177.
MAX_TRIM_SKIPPED_SOUND = 0.5


def gap_is_measured_pause(a: float, b: float, silences) -> bool:
    """True when the open gap ``(a, b)`` between two words is a REAL pause: at least
    SPLIT_PAUSE_MIN long, and overlapping -- by more than a point -- a MEASURED
    silence region of at least GAP_SILENCE_MIN (see the (C) note at the constants).
    ``silences`` is the region list reflow() received (``{"start", "end"}`` dicts);
    None or [] answers False, which is the pre-feature behavior. Pure and
    deterministic; the caller's gap words are never inspected further."""
    if not silences or b - a < SPLIT_PAUSE_MIN - EPS:
        return False
    for s in silences:
        rs, rend = float(s["start"]), float(s["end"])
        if rend - rs >= GAP_SILENCE_MIN - EPS and min(b, rend) - max(a, rs) > 0:
            return True
    return False


def is_short(dur: float) -> bool:
    """True when a card is genuinely below MIN_DUR (not merely a rounding artifact)."""
    return dur < MIN_DUR - EPS


def layout_faults(text: str, dur: float) -> list[str]:
    """Which display-profile constraints ``text`` violates at ``dur`` seconds; an empty
    list means valid. THE single definition of the profile -- generate.py and repair.py
    both call it, so a repair cannot be accepted against one set of rules and then
    rejected by another. Line lengths are integer character counts, so only cps needs EPS."""
    lines = text.split("\n")
    out = []
    if len(lines) > MAX_LINES:
        out.append("over_lines")
    if any(len(ln) > MAX_LINE for ln in lines):
        out.append("over_line_len")
    if len(text.replace("\n", " ")) > MAX_CHARS:
        out.append("over_chars")
    if card_cps(text, dur) > MAX_CPS + EPS:
        out.append("over_cps")
    return out


def display_faults(text: str, dur: float) -> list[str]:
    """:func:`layout_faults` without reading speed: what makes a card undisplayable rather than
    merely fast. Repair judges a candidate by this (#408). Dubtitles are verbatim, so a correct
    word is never refused for being long; fast cards are counted by QC and the scoreboard."""
    return [f for f in layout_faults(text, dur) if f != "over_cps"]


def layout_metrics(text: str, dur: float) -> tuple:
    """(line count, longest line, visible chars, cps) -- comparable dimension by
    dimension, so "did this edit make the card worse?" is answerable."""
    lines = text.split("\n")
    flat = text.replace("\n", " ")
    return (len(lines), max((len(ln) for ln in lines), default=0), len(flat), card_cps(text, dur))


def card_cps(text: str, dur: float) -> float:
    """Visible characters per second. A line break displays as a break, not a char,
    but counts as the space it replaces."""
    return len(text.replace("\n", " ")) / max(dur, EPS)


def split_spans(words: list[dict], silences=None) -> list[list[dict]]:
    """Split the ordered word list into spans, breaking wherever the gap between
    one word's end and the next word's start exceeds :data:`GAP_MAX` -- or is a
    measured pause (:func:`gap_is_measured_pause`): measured silence inside a
    whisper segment outranks the segment's claim of continuity (spec C). A word flagged
    ``turn`` (a speaker change the caption lane read from the captions, #360) also opens a
    span: two speakers do not share a card by default. Transcript words never carry it."""
    spans: list[list[dict]] = []
    cur: list[dict] = []
    for w in words:
        gap = w["start"] - cur[-1]["end"] if cur else 0.0
        if cur and (gap > GAP_MAX or gap_is_measured_pause(cur[-1]["end"], w["start"], silences) or w.get("turn")):
            spans.append(cur)
            cur = []
        cur.append(w)
    if cur:
        spans.append(cur)
    return spans


def _text(words: list[dict]) -> str:
    """Join word records back into a line.

    A plain " ".join is wrong here. whisper's word_timestamps splits a hyphenated word
    into two word records -- "Gum-gum" arrives as (" Gum", "-gum") -- so joining on spaces
    welds them back as "Gum -gum", a space that was never in the audio. Measured on One
    Pace S30E09: 5 occurrences per episode ("Gas -Gas", "Gum -gum", "Com -com",
    "grown -ups", "no -no") against 0 for the same model/audio decoded with
    word_timestamps=False, so the artefact is ours, not whisper's.

    It is not cosmetic. glossary.correct() matches phrase fixes with
    re.compile(r"\\b" + re.escape(key) + r"\\b"), so a "gas gas" -> "Gas-Gas" fix cannot
    match "Gas -Gas" and the canon correction silently no-ops on exactly the terms most
    likely to need it (Gas-Gas Fruit, Gum-Gum).

    A token that is ONLY dashes ("-", "--", em-dash) is a real separator -- punctuation.py
    emits those deliberately -- and keeps its spaces.
    """
    out: list[str] = []
    for w in words:
        t = w["text"].strip()
        if not t:
            continue
        # "-gum" continues the previous token; "-" on its own separates two of them.
        if out and t.startswith("-") and t.strip("-—–"):
            out[-1] += t
        elif out and out[-1].endswith("-") and out[-1].strip("-—–"):
            out[-1] += t  # the split landed the other way ("Gum-", "gum")
        # The same split, across a number's own punctuation: 2,000 arrives as (" 2", ",000")
        # and 2.5 as (" 2", ".5"). The second token carries NO leading space -- whisper
        # saying not to put one there -- but the strip above has already discarded that
        # signal, so the shape is what is left to go on. Measured on Sword Art Online
        # E02-E04: 6,346 word tokens, 26 starting with punctuation and no leading space --
        # 19 the hyphen case, 4 ",N", 1 ".N". Every thousands separator in the output was
        # broken, 4 for 4, so this was total failure on the pattern rather than a glitch.
        # NARROW on purpose: the em dash and the opening quote in that same sample are real
        # separators and keep their spaces.
        # R5: BOTH sides must be a number. Checking only the joining token welded a decimal
        # onto an ordinary word -- "It weighs .5 kilos" -> "It weighs.5 kilos" -- which is
        # the same character-welding class this branch was added to eliminate.
        elif out and t[:1] in ",." and t[1:2].isdigit() and out[-1][-1:].isdigit():
            out[-1] += t
        else:
            out.append(t)
    return " ".join(out)


def _dur(words: list[dict]) -> float:
    return words[-1]["end"] - words[0]["start"]


def _fits(words: list[dict]) -> bool:
    return len(_text(words)) <= MAX_CHARS and _dur(words) <= MAX_DUR


def _split_sentences(span: list[dict]) -> list[list[dict]]:
    """Close a piece after any word whose text ends in sentence-final punctuation."""
    pieces: list[list[dict]] = []
    cur: list[dict] = []
    for w in span:
        cur.append(w)
        if w["text"].rstrip().endswith(tuple(SENT_END)):
            pieces.append(cur)
            cur = []
    if cur:
        pieces.append(cur)
    return pieces


def _median(vals: list[float]) -> float:
    s = sorted(vals)
    n = len(s)
    if not n:
        return 0.0
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _best_split_index(piece: list[dict], silences=None) -> int:
    """Interior index (1..n-1) at which to cut an overflowing piece, honoring
    the tier order: largest pause -> clause delimiter -> char midpoint.

    Tier 1 wins only on a gap that is genuinely a PAUSE. A `gap > 0` gate fires on
    essentially every piece -- word timestamps always leave a few hundredths between
    words -- so it cut at the largest of a set of indistinguishable noise values, i.e.
    arbitrarily, mid-phrase and across speaker changes. It also made tier 2 unreachable:
    the clause tier needed EVERY gap to be exactly 0.0, which real timestamps never are,
    while 22% of cards with no sentence punctuation carry a comma it could have used."""
    n = len(piece)
    mid = n / 2
    # tier 1: largest inter-word pause (tie -> nearest the midpoint)
    gaps = [piece[i]["start"] - piece[i - 1]["end"] for i in range(1, n)]
    pause = max(SPLIT_PAUSE_MIN, SPLIT_PAUSE_K * _median(gaps))
    gap, _, idx = max((g, -abs(i - mid), i) for i, g in enumerate(gaps, 1))
    if gap >= pause - EPS and gap_is_measured_pause(piece[idx - 1]["end"], piece[idx]["start"], silences):
        # A gap made only of word-timestamp slack is not a pause the audio has. A
        # leading word's whisper span stretches into the silence before it is spoken,
        # leaving a gap behind it that reads as the piece's largest pause -- the
        # splitter then cuts after THAT word and ships it alone: Frieren S01E01 put
        # 'Himmel' on its own card at 209.34 while the dub sounds it at 210.5, the
        # rest of the sentence arriving only when the speaking actually starts.
        # A pause must be CONFIRMED by the audio, so this tier is unreachable with no
        # measurement data -- the pre-feature raw-gap fallback was exactly the hole
        # that let those splits back in (v0.5.0 rebuilds hit a sweep where the
        # silence measurement was empty and re-split 'Long-range / magic is a fickle
        # thing' and friends). Without measurement the clause and balance tiers keep
        # the text whole instead.
        return idx
    # tier 2: clause delimiter, nearest the midpoint
    clause = [i for i in range(1, n) if piece[i - 1]["text"].rstrip().endswith(tuple(CLAUSE))]
    if clause:
        return min(clause, key=lambda i: (abs(i - mid), i))
    # tier 3: word boundary nearest the character midpoint
    half = len(_text(piece)) / 2
    run = 0
    best_i, best_d = 1, None
    for i in range(1, n):
        run += len(piece[i - 1]["text"].strip()) + 1
        d = abs(run - half)
        if best_d is None or d < best_d:
            best_d, best_i = d, i
    return best_i


def _split_overflow(piece: list[dict], silences=None) -> list[list[dict]]:
    if len(piece) == 1 or _fits(piece):
        return [piece]
    i = _best_split_index(piece, silences)
    return _split_overflow(piece[:i], silences) + _split_overflow(piece[i:], silences)


def segment_span(span: list[dict], silences=None) -> list[list[dict]]:
    """Segment one span's words into card-sized word groups: sentence-final
    punctuation first; an overflowing piece (>MAX_CHARS or >MAX_DUR) is cut by
    largest internal pause -> clause delimiter near the midpoint -> word-wrap."""
    groups: list[list[dict]] = []
    for piece in _split_sentences(span):
        for g in _split_overflow(piece, silences):
            groups.extend(_split_unwrappable_one(g, []))
    return groups


def _wrappable(text: str) -> bool:
    """True when wrap_balance() can lay ``text`` out within MAX_LINES x MAX_LINE.

    A card whose TOTAL fits MAX_CHARS can still be displayable only as an over-long
    line, because whether a legal split exists depends on where the word boundaries
    fall: 82 visible chars needs a 39-42 char prefix to wrap into two 42-char lines,
    and a 13-char word straddling that window leaves none. Such a card is split into
    two cards instead of shipping a line the publish gate rejects.
    """
    return all(len(ln) <= MAX_LINE for ln in wrap_balance(text).split("\n"))


def _split_unwrappable_one(group: list[dict], log: list[dict]) -> list[list[dict]]:
    if _wrappable(_text(group)) or len(group) < 2:
        return [group]
    i = _best_split_index(group)
    if i <= 0 or i >= len(group):
        i = max(1, len(group) // 2)
    log.append({"reason": "unwrappable_split", "text": _text(group)})
    return _split_unwrappable_one(group[:i], log) + _split_unwrappable_one(group[i:], log)


_EDGE_PUNCT = ".,!?…;:\"'“”‘’()[]{}"
_CLOSING = ",.;:!?)]}»”’"


def _edge_word(text: str, last: bool) -> str:
    """The first/last whitespace token of ``text``, stripped of edge punctuation."""
    words = text.split()
    if not words:
        return ""
    return (words[-1] if last else words[0]).strip(_EDGE_PUNCT)


def _forbidden_break(left: str, right: str) -> bool:
    """True when this split separates a pair every major guide says to keep together."""
    lw = _edge_word(left, True).lower()
    rw = right.split(maxsplit=1)[0] if right.split() else ""
    if rw[:1] and rw[0] in _CLOSING:
        return True  # never start a line with closing punctuation
    return (
        lw in DETERMINERS
        or lw in AUXILIARIES
        or lw in SUBJECT_PRONOUNS
        or lw in PREPOSITIONS
        or lw in CONJUNCTIONS
        or lw in HONORIFICS
    )


COMPLEMENT_OF = frozenset({"of"})


def _break_score(left: str, right: str) -> float:
    """Rank a two-line split. Higher is better.

    Tier order follows Netflix's line-treatment rules: after punctuation, before a
    conjunction, before a preposition, then balance. A forbidden pair costs more than
    any punctuation win, so a legal split always beats a prettier illegal one; a very
    short first line is penalised so the rule does not produce orphan clumps.
    """
    score = 0.0
    stripped = left.rstrip()
    if stripped.endswith(tuple(SENT_END)):
        score += 120.0
    elif stripped.endswith(tuple(CLAUSE)):
        score += 90.0
    rw = _edge_word(right, False).lower()
    lw = _edge_word(left, True).lower()
    if rw in CONJUNCTIONS:
        score += 30.0
    if rw in PREPOSITIONS and rw not in ("to", "of"):
        score += 20.0  # break before an adjunct PP, not inside it
    if rw in COMPLEMENT_OF:
        score -= 80.0  # "the destruction / of the city" splits a noun from its complement
    if _forbidden_break(left, right):
        score -= 400.0
    if lw in ADJECTIVES and rw not in PREPOSITIONS:
        score -= 300.0  # adjective + noun ("black / truck", "old / man")
    if rw in REFLEXIVES:
        score -= 300.0  # verb + reflexive ("washed / himself")
    if lw in NEGATIONS or rw in NEGATIONS:
        score -= 200.0  # verb + negation ("did / not", "not / now")
    if len(left.split()) <= 1:
        score -= 120.0
    lw_raw = _edge_word(left, True)
    rww = _edge_word(right, False)
    if (
        lw_raw[:1].isupper()
        and rww[:1].isupper()
        and lw.lower() not in SENTENCE_STARTERS
        and not stripped.endswith(tuple(SENT_END))
    ):
        score -= 300.0  # probable first-name / last-name split
    score -= abs(len(left) - len(right)) * 0.25
    if len(left) > len(right):
        score -= 10.0  # prefer the bottom-heavy pyramid
    return score


WORTH_BREAKING = -100.0  # below this every break splits words that belong together, or leaves one word on the first line


def wrap_balance(text: str, over: int = MAX_LINE) -> str:
    """Wrap ``text`` to <=MAX_LINES lines of <=MAX_LINE chars. Text of ``over`` chars or fewer stays on one line.

    Text that fits on one line is only broken where the break reads well.

    Picks the highest-scoring legal split (see :func:`_break_score`) rather than the
    most balanced one. Falls back to the split that minimises the longest line when no
    two-line split fits at all, and returns the text unwrapped when there is nothing to
    split on.
    """
    text = text.strip()
    if len(text) <= over:
        return text
    words = text.split()
    best = None  # (score, -index, text) for a split where both lines fit
    best_max_len = None  # fallback: minimize the longer line
    fallback_text = None
    for i in range(1, len(words)):
        l1, l2 = " ".join(words[:i]), " ".join(words[i:])
        cur_max_len = max(len(l1), len(l2))
        if best_max_len is None or cur_max_len < best_max_len:
            best_max_len = cur_max_len
            fallback_text = l1 + "\n" + l2
        if len(l1) <= MAX_LINE and len(l2) <= MAX_LINE:
            candidate = (_break_score(l1, l2), -i, l1 + "\n" + l2)
            if best is None or candidate[:2] > best[:2]:
                best = candidate
    if best and len(text) <= MAX_LINE and best[0] < WORTH_BREAKING:
        return text
    if best:
        return best[2]
    return fallback_text if fallback_text is not None else text


class CascadeInfeasible(Exception):
    """A forward steal ran out of audio: absorbing the rest of the shift would put a
    card's start at or past the end of the media. Carries the accounting -- with
    ``requested == applied + residual`` -- so the caller can log exactly how much did
    not fit. Emitting a knowingly invalid card would be worse than skipping the
    episode, so time_cards() raises instead of truncating.

    The accounting is CUMULATIVE over the cascade: ``applied`` is the displacement it
    already realized across every card it hopped, ``residual`` is the push that would
    not fit at card ``index``, and ``requested`` is their sum. It is deliberately not
    ``original_ask - remaining``: a zero-surplus card needs a BIGGER push than it
    received (its end has to move too), so the leftover is not a slice of the original
    ask and that subtraction goes negative once the cascade hops."""

    def __init__(self, index: int, requested: float, applied: float, residual: float, audio_duration: float | None = None):
        super().__init__(
            f"card {index}: {residual:.3f}s of a {requested:.3f}s forward steal does not "
            f"fit before the end of the audio ({audio_duration}s)"
        )
        self.index, self.audio_duration = index, audio_duration
        self.requested, self.applied, self.residual = requested, applied, residual


def _cascade(
    st: list[float], en: list[float], k: int, shift: float, audio_duration: float | None
) -> tuple[list[int], list[int], dict[int, float]]:
    """Push card ``k`` -- and its successors in turn, if it cannot swallow the whole
    shift -- ``shift`` seconds later. Absorption order: the card's own SURPLUS above
    MIN_DUR first (it merely gets shorter, its END DOES NOT MOVE, and the cascade
    terminates), then the gap behind it, then the next card. Mutates ``st``/``en`` in
    place and returns (displaced, shortened, dur_before). It does NOT return the shift:
    every success path applies the whole request, so an "applied" result could only ever
    hand back the caller's own argument. What did not fit is reported by raising.

    ``displaced`` lists every card whose START moved; ``shortened`` the subset that also
    LOST duration. The two are separate QC counters (B1: "a card that lost duration is a
    different event from one that started later"), and neither is recoverable from the
    finished timings -- a hop whose end moved with its start is indistinguishable
    afterwards from one that was merely displaced -- so the cascade records them here.

    ``dur_before`` maps each touched card to its duration as this hop found it, which is
    likewise unrecoverable afterwards: a displaced card whose end had to move ends up at
    exactly MIN_DUR whatever it was before. B1's event schema names it."""
    applied = 0.0
    displaced: list[int] = []
    shortened: list[int] = []
    durs: dict[int, float] = {}
    while shift > EPS:
        if audio_duration is not None and st[k] + shift >= audio_duration - EPS:
            raise CascadeInfeasible(k, applied + shift, applied, shift, audio_duration)
        dur_before = en[k] - st[k]
        st[k] += shift
        applied += shift
        displaced.append(k)
        durs[k] = dur_before
        if en[k] - st[k] >= MIN_DUR - EPS:  # its own surplus covered it; end unmoved
            shortened.append(k)  # ...so the whole shift came out of its duration
            return displaced, shortened, durs
        en[k] = st[k] + MIN_DUR  # no surplus: its end has to move too
        if MIN_DUR < dur_before - EPS:  # a runt is LENGTHENED here, not shortened
            shortened.append(k)
        if k + 1 == len(st):  # last card: nothing left to push
            return displaced, shortened, durs
        shift = max(en[k] + MIN_GAP - st[k + 1], 0.0)  # what the gap behind it cannot absorb
        k += 1
    return displaced, shortened, durs


def _trim_leading_silence(st: list[float], en: list[float], silences) -> None:
    """Move a card start out of a measured silence onto the speech onset ending it.

    Reflow pins a card's start to its first word's onset (v16), but that onset itself
    can begin inside the pause BEFORE the word is spoken -- the leading-word class
    behind "cards appear too soon": Frieren S01E01's 'Himmel' card at 209.34 while
    the dub sounds the word at 210.5, so the card held the screen through a second of
    silence the audio does not fill. With measurement data the start moves FORWARD to
    the silence's end: never past MIN_DUR, never more than MAX_START_TRIM, and never
    consuming more than half the card's display, and never over more than
    MAX_TRIM_SKIPPED_SOUND of sound before the pause. Cards with no leading pause are
    untouched, so the pre-feature behavior is preserved when there is nothing to trim.
    """
    if not silences:
        return
    for j in range(len(st)):
        s = st[j]
        best = None
        for reg in silences:
            a, b = reg.get("start"), reg.get("end")
            if a is None or b is None or b <= s + EPS:
                continue
            if a > s + MAX_TRIM_SKIPPED_SOUND + EPS:
                continue  # the first word is spoken before this pause: don't jump over it
            trim = b - s
            if trim > MAX_START_TRIM:
                continue
            if b > en[j] - MIN_DUR:
                continue
            if trim > (en[j] - s) / 2.0:
                continue
            if best is None or b > best:
                best = b
        if best is not None:
            st[j] = best


def _collapse_repeats(words: list[dict]) -> list[dict]:
    """Collapse a "word" that is one short unit repeated many times.

    Whisper-class models emit laughter and stutters as a single enormous token
    ("Kekekekekekek…", 446 characters on a real Chainsaw Man episode). Left alone it
    becomes a card the publish gate refuses on line length, and re-running the episode
    reproduces it, so the episode can never ship. Three repeats plus an ellipsis keeps
    the laugh, keeps the word's timing, and fits a line.
    """
    out: list[dict] = []
    for w in words:
        text = w.get("text") or ""
        m = REPEAT_UNIT.match(text)
        if m and len(text.strip()) >= REPEAT_MIN_CHARS:
            w = {**w, "text": f"{m.group(1)}{m.group(2) * 3}\u2026"}
        out.append(w)
    return out


def _add_lead_and_linger(st: list[float], en: list[float], audio_duration: float | None) -> None:
    """Give every card a little air, in place, borrowing only from real silence.

    A caption that appears on the first phoneme reads as late — the eye needs a beat to
    find it — and one that vanishes on the last reads as cut off. Both are the most
    visible timing complaints a viewer has, and neither costs anything: the time comes
    from gaps that already exist.

    Ends move first (linger only ever ADDS display time), then starts (lead-in adds it
    too). A card never overlaps its neighbour, never exceeds MAX_DUR, never runs past
    the media, and a lead-in is refused when it would take the card back under MIN_DUR.
    """
    n = len(st)
    for j in range(n):
        if j + 1 < n:
            # leave the successor's lead-in its room: a gap hosts both the linger that
            # ends this card and the lead-in that starts the next one
            room_after = (st[j + 1] - MIN_GAP - LEAD_IN) - en[j]
        elif audio_duration is not None:
            room_after = audio_duration - en[j]
        else:
            room_after = LINGER
        room_after = min(room_after, MAX_DUR - (en[j] - st[j]))
        en[j] += min(LINGER, max(0.0, room_after))
    for j in range(n):
        room_before = st[j] if j == 0 else st[j] - (en[j - 1] + MIN_GAP)
        slack = (en[j] - st[j]) - MIN_DUR
        # never before t=0, and never long enough to push the card past MAX_DUR
        headroom = MAX_DUR - (en[j] - st[j])
        lead = min(LEAD_IN, max(0.0, room_before), max(0.0, slack), st[j], max(0.0, headroom))
        st[j] -= lead


def _snap_to_cuts(st: list[float], en: list[float], cuts: list[float], window: float = CUT_SNAP) -> None:
    """Put a card boundary on the nearest shot change when one is within ``window``.

    Text hanging over a new shot is the most visible amateur tell in a subtitle file:
    measured on two episodes, 22% and 29% of cards straddled a cut. Snapping does not
    split dialogue — it only moves a boundary that was already within a quarter second
    of the cut, which is where a viewer cannot tell the difference anyway.

    Ends are snapped first (a card must not linger into the next shot), then starts.
    Every move re-checks MIN_DUR, MAX_DUR keeps its distance, and neighbours never
    overlap: a cut too close to either end of the card is left alone.
    """
    if not cuts:
        return
    n = len(st)
    for j in range(n):
        i = bisect.bisect_left(cuts, en[j] - window)
        while i < len(cuts) and cuts[i] <= en[j] + window:
            c = cuts[i]
            if c - st[j] >= MIN_DUR and (j + 1 >= n or c <= st[j + 1] - MIN_GAP):
                en[j] = c
                break
            i += 1
    for j in range(n):
        i = bisect.bisect_left(cuts, st[j] - window)
        while i < len(cuts) and cuts[i] <= st[j] + window:
            c = cuts[i]
            if en[j] - c >= MIN_DUR and (j == 0 or c >= en[j - 1] + MIN_GAP):
                st[j] = c
                break
            i += 1


def _speech_end(group: list[dict], silences) -> float:
    """Last word end, clamped out of a measured silence it overran into.

    Whisper predicts end times rather than measuring them; the final word's end
    routinely lands inside the pause after the utterance (median ~0.5 s in a measured
    sample). Displaying to that end and then adding LINGER makes the card hang. When
    the word end is inside a measured region, the region's start is the speech end;
    the trim is capped so a long quiet tail cannot cut real speech.
    """
    end = group[-1]["end"]
    if not silences:
        return end
    trimmed = None
    for reg in silences:
        a, b = reg.get("start"), reg.get("end")
        if a is None or b is None:
            continue
        a, b = float(a), float(b)
        if a + EPS < end < b - EPS and end - a <= MAX_END_TRIM:
            if trimmed is None or a > trimmed:
                trimmed = a
    return trimmed if trimmed is not None else end


def _chain_short_gaps(st: list[float], en: list[float], groups: list[list[dict]], silences) -> None:
    """Close a short inter-card gap by holding the earlier card.

    A subtitle area that blinks off for 0.1-0.4 s reads as amateur; Netflix closes
    every 3-11 frame gap to two frames. Only display time is added, never overlap:
    the end stops two frames before the successor's start and at MAX_DUR. A measured
    pause is closed too (#283): the official dub captions close or span most of them,
    and the presentation re-pass applies the same rule. ``groups``/``silences`` are
    kept for the call site's signature.
    """
    for i in range(len(st) - 1):
        gap = st[i + 1] - en[i]
        if gap <= MIN_GAP + EPS or gap >= CHAIN_GAP - EPS:
            continue
        candidate = min(st[i + 1] - MIN_GAP, st[i] + MAX_DUR)
        if candidate > en[i]:
            en[i] = candidate


def time_cards(
    groups: list[list[dict]],
    audio_duration: float | None = None,
    silences=None,
) -> tuple[list[tuple[float, float]], list[dict]]:
    """Assign (start, end) to each group in global order. start = first word onset
    (pinned); end extended into trailing silence to satisfy MIN_DUR/MAX_CPS, capped at
    MAX_DUR and at MIN_GAP before the next group's start.

    ``silences`` (the same measured regions reflow() receives) does two jobs here:
    a final-word end that overran into a measured pause is trimmed back to the pause,
    and a short gap that is NOT measured silence is closed to MIN_GAP by extending the
    earlier card. Without measurement data both behaviours are off and the pre-feature
    result is unchanged.

    Where that cap leaves a card under MIN_DUR the time is STOLEN FORWARD: the
    successor is pushed later (see :func:`_cascade`) until the card fits. The shift is
    NOT the extension delta -- the pre-cap end can already run past the successor's
    start (9 such pairs ship today), so the required shift is measured from where the
    successor must END UP, ``end + MIN_GAP``, absorbing that pre-existing deficit too.
    Starts only ever move LATER: a caption revealed early spoils its own line.

    Returns the timings plus one record per cascade. Raises :class:`CascadeInfeasible`
    when a shift would push a start to or past ``audio_duration`` (None == unbounded)."""
    n = len(groups)
    st = [g[0]["start"] for g in groups]
    en: list[float] = []
    for j, g in enumerate(groups):
        want = max(_speech_end(g, silences), st[j] + MIN_DUR, st[j] + len(_text(g)) / MAX_CPS)
        end = min(want, st[j] + MAX_DUR)
        if j + 1 < n:  # never overlap the next card; keep a 2-frame gap
            end = min(end, st[j + 1] - MIN_GAP)
        if end < st[j] + MIN_GAP:  # degenerate (next card starts almost immediately)
            end = st[j] + MIN_GAP
        en.append(end)

    records: list[dict] = []
    for j in range(n):
        need = max(en[j], st[j] + MIN_DUR)  # ends only ever move later, too
        if j + 1 < n:
            shift = need + MIN_GAP - st[j + 1]  # covers deficit AND extension in one measure
            if shift > EPS:
                deficit = max(en[j] + MIN_GAP - st[j + 1], 0.0)
                displaced, shortened, durs = _cascade(st, en, j + 1, shift, audio_duration)
                # no applied_shift/residual_shift here: a success applies the whole
                # request, so they were requested and 0.0 on every record ever written --
                # a reporter reading them would conclude "steals always fully fit", which
                # is not something a constant can say. They live on CascadeInfeasible and
                # on the tail clamp below, where the two really do differ.
                records.append(
                    {
                        "reason": "forward_steal",
                        "index": j,
                        "requested_shift": shift,
                        "hops": len(displaced),
                        "displaced": displaced,
                        "shortened": shortened,
                        "dur_before": durs,
                        "preexisting_gap_deficit": deficit,
                        "unfixable": False,
                    }
                )
        en[j] = need
    # the tail has no successor to steal from -- only the media itself bounds it
    if n and audio_duration is not None and en[-1] > audio_duration + EPS and audio_duration > st[-1] + EPS:
        en[-1] = audio_duration
        if is_short(en[-1] - st[-1]):
            short_by = MIN_DUR - (en[-1] - st[-1])
            records.append(
                {
                    "reason": "audio_truncated_tail",
                    "index": n - 1,
                    "requested_shift": short_by,
                    "applied_shift": 0.0,
                    "residual_shift": short_by,
                    "hops": 0,
                    "displaced": [],
                    "shortened": [],
                    "dur_before": {},
                    "preexisting_gap_deficit": 0.0,
                    "unfixable": True,
                }
            )
    _chain_short_gaps(st, en, groups, silences)
    _add_lead_and_linger(st, en, audio_duration)
    return list(zip(st, en)), records


def card_confidence(words: list[dict], segments: list[dict]) -> tuple[float, float]:
    """Per-card confidence: avg_logprob = mean ln(max(prob, PROB_FLOOR)) over the
    card's words; no_speech_prob = max over the segments the words came from."""
    logs = [math.log(max(w.get("prob", PROB_FLOOR), PROB_FLOOR)) for w in words]
    avg = sum(logs) / len(logs) if logs else math.log(PROB_FLOOR)
    segs = {w.get("seg", 0) for w in words}
    nsp = max((segments[s].get("no_speech_prob", 0.0) for s in segs if s < len(segments)), default=0.0)
    return avg, nsp


def _normalize(words: list[dict]) -> list[dict]:
    """Fill missing timestamps by carrying forward, so downstream timing never
    sees None. Mutates copies; preserves text/prob/seg."""
    out: list[dict] = []
    t = 0.0
    for w in words:
        start = w["start"] if w.get("start") is not None else t
        end = w["end"] if w.get("end") is not None else start
        if end < start:
            end = start
        out.append({**w, "start": float(start), "end": float(end)})
        t = end
    return out


def _clamp_to_segments(words: list[dict], segments: list[dict]) -> list[dict]:
    """Pull each word's timestamps inside its source segment's [start, end].
    Whisper's word DTW occasionally times a segment's leading word far before the
    segment itself; left alone, the >0.5s gap split would strand it as an orphan
    card shown long before its line. Segments without bounds are left untouched."""
    out = []
    for w in words:
        seg = segments[w["seg"]] if w.get("seg", 0) < len(segments) else {}
        lo, hi = seg.get("start"), seg.get("end")
        start, end = w["start"], w["end"]
        if lo is not None and hi is not None and hi >= lo:
            start = min(max(start, lo), hi)
            end = max(min(max(end, lo), hi), start)
        out.append({**w, "start": start, "end": end})
    return out


def _dejitter(words: list[dict], silences=None) -> list[dict]:
    """Close implausibly large gaps WITHIN a whisper segment. Whisper sometimes pins a
    segment's leading word(s) to the segment's (too-early) start while the real speech
    is seconds later; the gap between is an alignment artifact, not silence. For each
    such gap (> DEJITTER_GAP) the earlier words are shifted forward to meet the body,
    so they aren't stranded as an early card. Observed leading-orphan pattern only.

    A gap that is a MEASURED pause (gap_is_measured_pause) is never closed: the
    silence is real, the words stay where they were spoken, and split_spans cuts at
    the gap. The cluster a closeable gap shifts therefore starts at the last respected
    pause, not at the segment run's first word -- shifting a pre-pause cluster would
    drag it across the pause this rule exists to preserve. With no qualifying
    silences the cluster start is the run start and the behavior is unchanged."""
    i = 0
    while i < len(words):
        j = i
        while j < len(words) and words[j]["seg"] == words[i]["seg"]:
            j += 1
        cs = i  # start of the contiguous cluster a closeable gap may shift
        for k in range(i, j - 1):
            gap = words[k + 1]["start"] - words[k]["end"]
            if gap_is_measured_pause(words[k]["end"], words[k + 1]["start"], silences):
                cs = k + 1  # respect the split: a new cluster starts after the pause
                continue
            if gap > DEJITTER_GAP:
                for m in range(cs, k + 1):  # shift the early cluster forward to close it
                    words[m]["start"] += gap
                    words[m]["end"] += gap
        i = j
    return words


ORPHAN_MAX_WORDS = 2  # observed morphology is 1-2 words; widening needs measurement first


def is_orphan_group(group: list[dict], nxt: list[dict] | None, prev: list[dict] | None = None) -> bool:
    """A short group stranded ALONE IN ITS OWN SPAN while the utterance it belongs to
    starts in the next segment. _dejitter() cannot reach these because it only closes
    gaps within a segment (`words[j]["seg"] == words[i]["seg"]`).

    The discriminator is whether this group could be a CONTINUATION of its predecessor.
    Timing alone cannot tell: "Wait" may sit 0.1s after "Hello there." and still belong
    to "for me." two seconds later. But "Hello there." is a finished sentence, so
    nothing can continue it -- whereas a fragment trailing an unfinished clause
    plausibly completes that clause and must stay mergeable.

    So: a fragment (few words, no terminal punctuation) separated from the next
    utterance by a real pause AND a segment change, which cannot belong to what
    precedes it. ``prev=None`` means no predecessor to belong to.

    Conservative by design: a false positive merely declines a merge, a false negative
    cements a word into the sentence it does not belong to."""
    if not nxt or len(group) > ORPHAN_MAX_WORDS:
        return False
    if group[-1].get("seg") == nxt[0].get("seg"):
        return False  # same utterance, not stranded
    if _text(group).rstrip().endswith(tuple(SENT_END)):
        return False  # a complete utterance ("Yes.")
    if nxt[0]["start"] - group[-1]["end"] <= GAP_MAX:
        return False  # no real pause before the next line
    if prev is None:
        return True
    return (
        _text(prev).rstrip().endswith(tuple(SENT_END))  # prev is finished...
        or group[0]["start"] - prev[-1]["end"] > GAP_MAX
    )  # ...or a pause splits them


# A two-speaker card is two dash lines, each on ONE display line with its "- " marker
# (presentation.TURN_LINE_MAX; the same 42 - 2, kept here to avoid a circular import).
TURN_SIDE_MAX = 40


def turn_merge_ok(p: list[dict], g: list[dict]) -> bool:
    """False when joining ``g`` onto ``p`` would put a caption speaker change (#360) where it
    cannot be shown: a second change in one card, or a side too long for its own dash line.
    Words without the ``turn`` flag (every transcript word) are never refused here."""
    if not any(w.get("turn") for w in p[1:] + g):
        return True
    if sum(1 for w in p[1:] + g if w.get("turn")) > 1 or not g[0].get("turn"):
        return False
    return len(_text(p)) <= TURN_SIDE_MAX and len(_text(g)) <= TURN_SIDE_MAX


def _merge_fits(p: list[dict], g: list[dict], silences=None) -> bool:
    """True when ``g`` is a runt that ``p`` may absorb: the merged card must satisfy the
    whole profile (gap, chars, duration, reading speed) on its MERGED form -- and the
    two must not be separated by a measured pause (spec C: a split the gap policy
    respected is not re-glued by the runt merger)."""
    if not is_short(_dur(g)):
        return False
    if not turn_merge_ok(p, g):
        return False
    merged_text = _text(p) + " " + _text(g)
    span = g[-1]["end"] - p[0]["start"]
    return (
        not gap_is_measured_pause(p[-1]["end"], g[0]["start"], silences)
        and g[0]["start"] - p[-1]["end"] <= GAP_MAX + EPS
        and len(merged_text) <= MAX_CHARS
        and _wrappable(merged_text)  # a merge must not produce an unshippable card
        and span <= MAX_DUR + EPS
        and card_cps(merged_text, span) <= MAX_CPS + EPS
    )


def merge_runts(groups: list[list[dict]], silences=None) -> tuple[list[list[dict]], list[dict]]:
    """Absorb a too-short group into its predecessor when the merged card would satisfy
    the whole profile. Runs at GROUP level, before time_cards(), so timings are
    re-derived rather than hand-patched. Left-to-right, single pass, fixed point: a
    predecessor that already absorbed a runt is a legal target for the next, with all
    four constraints re-evaluated on the merged form. An orphan (Task 5) never merges
    backward. A merged group still below MIN_DUR is not a failure -- it falls through
    to the forward-steal task. Sentence-final punctuation on the predecessor is NOT a
    gate here -- only a preference downstream can weigh it; this function must still
    merge "Done." + "Next." when the profile fits."""
    # The number of ORIGINAL short, non-orphan groups -- the population the acceptance
    # assertion (ordinary_under_min_dur_after == 0) is measured against. Counted ONCE
    # here because it is unrecoverable afterwards: a merged span covers both its parts,
    # and the settle loop can absorb a group that was itself a merge target, so deriving
    # it from the records double-counts. Carried on every record so no index is special.
    census = sum(
        1
        for i, g in enumerate(groups)
        if is_short(_dur(g))
        and not is_orphan_group(g, groups[i + 1] if i + 1 < len(groups) else None, groups[i - 1] if i else None)
    )
    out: list[list[dict]] = []
    merges: list[dict] = []
    for i, g in enumerate(groups):
        nxt = groups[i + 1] if i + 1 < len(groups) else None
        if out and _merge_fits(out[-1], g, silences) and not is_orphan_group(g, nxt, out[-1]):
            merges.append(
                {
                    "reason": "runt_backward_merge",
                    "into": len(out) - 1,  # index, not id(): CPython
                    "absorbed": _text(g),  # reuses ids after GC
                    "short_groups_before": census,
                }
            )
            out[-1] = out[-1] + g
            # Absorbing a runt can leave the TARGET still short while making it cheap
            # enough (cps falls as the span grows) to join ITS predecessor -- a pairing
            # the left-to-right pass already declined and would never revisit. Settle it
            # here, or a second merge_runts() would merge again and the fixed point the
            # docstring promises would be a lie.
            while len(out) > 1 and _merge_fits(out[-2], out[-1], silences) and not is_orphan_group(out[-1], nxt, out[-2]):
                absorbed = out.pop()
                merges.append(
                    {
                        "reason": "runt_backward_merge",
                        "into": len(out) - 1,
                        "absorbed": _text(absorbed),
                        "short_groups_before": census,
                    }
                )
                out[-1] = out[-1] + absorbed
            continue
        out.append(g)
    return out, merges


def reflow(
    words: list[dict],
    segments: list[dict],
    merge_log: list[dict] | None = None,
    audio_duration: float | None = None,
    cascade_log: list[dict] | None = None,
    cuts: list[float] | None = None,
    silences: list[dict] | None = None,
) -> list[dict]:
    """Turn whisper word/segment data into finished Cards (see module docstring).
    ``merge_log`` and ``cascade_log``, if given, are extended with merge_runts()'s
    per-merge records and time_cards()'s per-cascade records respectively (so a caller
    like generate.py can count them for the QC sidecar without reflow() itself growing a
    wider return type). ``audio_duration`` (None == unbounded) is handed to
    :func:`time_cards`, which raises :class:`CascadeInfeasible` when a forward steal
    would run past the end of the media.

    ``silences`` (spec C) is the episode's measured silence regions
    (``{"start", "end"}`` dicts, as the ``silence`` artifact stores them). When given,
    gaps that are measured pauses are never closed, split or merged across -- see
    :func:`gap_is_measured_pause`. None (the default) is exactly the pre-feature
    behavior, so callers without measurement data are unaffected."""
    groups: list[list[dict]] = []
    words = _collapse_repeats(words)
    for span in split_spans(_dejitter(_clamp_to_segments(_normalize(words), segments), silences), silences):
        for g in segment_span(span, silences):
            if _text(g).strip():  # drop blank cards
                groups.append(g)
    if not groups:
        return []
    groups, merges = merge_runts(groups, silences)
    if merge_log is not None:
        merge_log.extend(merges)
    cards = []
    nxts = groups[1:] + [None]
    prevs = [None] + groups[:-1]
    times, cascades = time_cards(groups, audio_duration, silences)
    if cuts:
        st = [t[0] for t in times]
        en = [t[1] for t in times]
        _snap_to_cuts(st, en, cuts)
        times = list(zip(st, en))
    if silences and times:
        st = [t[0] for t in times]
        en = [t[1] for t in times]
        _trim_leading_silence(st, en, silences)
        times = list(zip(st, en))
    if cascade_log is not None:
        cascade_log.extend(cascades)
    for (start, end), g, nxt, prv in zip(times, groups, nxts, prevs):
        avg, nsp = card_confidence(g, segments)
        cards.append(
            {
                # SOURCE timing is the group's natural spoken span, taken before time_cards()
                # touches anything: DISPLAY start/end may be stolen forward or extended for
                # readability, but the audio a card describes never moves. Downstream evidence
                # lookups (repair's overlap_ref) must anchor on the source window, or a
                # displaced card selects its NEIGHBOUR's subtitle as the justification for a
                # repair. A merged card carries the union: merge_runts() concatenates word
                # lists, so g[0]/g[-1] are the first and last groups' outer words.
                "source_start": g[0]["start"],
                "source_end": g[-1]["end"],
                "start": start,
                "end": end,
                "text": wrap_balance(_text(g)),
                "avg_logprob": avg,
                "no_speech_prob": nsp,
                "orphan": is_orphan_group(g, nxt, prv),
            }
        )
    return cards
