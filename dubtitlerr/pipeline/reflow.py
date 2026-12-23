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
Card    : {"start": float, "end": float,               # working span; presentation sets what is shown
           "source_start": float, "source_end": float, # SOURCE timing (spoken span)
           "text": str,                                # text may hold one '\\n'
           "avg_logprob": float, "no_speech_prob": float}

This step decides which words share a card: never gluing across a >0.5 s pause, and
never more text than the readability profile allows. ``presentation`` sets the times and
line breaks the viewer sees (#650).
Built with help of Claude (Anthropic).
"""

from __future__ import annotations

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
# and splitting there leaves a card too short to read. With no silences (or none qualifying) the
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


def card_spans(groups: list[list[dict]], audio_duration: float | None = None, silences=None) -> list[tuple[float, float]]:
    """(start, end) of each group: when it is spoken, held for MIN_DUR where nothing follows.

    Only a working span. What the viewer sees is set once, later, by ``presentation``
    (#650). An end stops MIN_GAP before the next start, at MAX_DUR and at the end of the
    media. Starts are the spoken onsets, except where the transcriber's times collide or
    run backwards: then the later card starts just after the one before, so the list is
    always in order and never overlaps."""
    starts: list[float] = []
    for g in groups:
        starts.append(max(g[0]["start"], starts[-1] + 2 * MIN_GAP) if starts else g[0]["start"])
    spans = []
    for j, (start, g) in enumerate(zip(starts, groups)):
        end = min(max(_speech_end(g, silences), start + MIN_DUR), start + MAX_DUR)
        if j + 1 < len(groups):
            end = min(end, starts[j + 1] - MIN_GAP)
        if audio_duration is not None:
            end = min(end, audio_duration)
        spans.append((start, max(end, start + MIN_GAP)))
    return spans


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
    the whole profile. Runs at GROUP level, before card_spans(), so timings are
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
    silences: list[dict] | None = None,
) -> list[dict]:
    """Turn whisper word/segment data into finished Cards (see module docstring).
    ``merge_log``, if given, is extended with merge_runts()'s per-merge records (so a
    caller like generate.py can count them for the QC sidecar without reflow() itself
    growing a wider return type). ``audio_duration`` (None == unbounded) caps the last
    card in :func:`card_spans`.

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
    times = card_spans(groups, audio_duration, silences)
    for (start, end), g, nxt, prv in zip(times, groups, nxts, prevs):
        avg, nsp = card_confidence(g, segments)
        cards.append(
            {
                # SOURCE timing is the group's natural spoken span; start/end hold a short
                # card for MIN_DUR. Downstream evidence lookups (repair's overlap_ref) anchor
                # on the source window. A merged card carries the union: merge_runts() concatenates word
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
