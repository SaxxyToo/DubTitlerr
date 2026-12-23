#!/usr/bin/env python3
"""Hallucination confidence-gate for dubtitle cards (B1).

Whisper occasionally invents text over music/silence, loops an n-gram within a line, or
repeats a whole line across many cards. This module classifies reflow cards (post A1 + C1)
into DROP (near-certain garbage) vs FLAG (kept, but suspect) and collapses runaway repeat
runs. Conservative by design: a single weak signal only flags — it never deletes a line.

Pure stdlib, deterministic, runs in the subgen image. Card dicts are
{start, end, text, avg_logprob, no_speech_prob}.  Built with help of Claude (Anthropic).
"""

from __future__ import annotations

import re
from collections import Counter

from dubtitlerr.core import data_lists
from dubtitlerr.pipeline import reflow

# The two no_speech_prob-gated rules that used to live here -- `music`
# (nsp > 0.95 AND avg_logprob < -2.0 -> drop) and `maybe_silence` (nsp > 0.5 -> flag) --
# were DELETED on 2026-08-24, not tuned. `music` caught 0 of 353,879 cards, and stays at 0
# even on large-v3, whose nsp is live: none of its segments clearing 0.95 also has a
# logprob below -2.0. The conjunction does not occur in this material, so no model change
# revives it, and every reachable relaxation destroys more real dialogue than it saves.
# The full measurement -- including the precision table that forced the 2026-08-21 revert
# -- is preserved in docs/wiki/Design-decisions.md.
# Do not re-add either rule from intuition: the ~20% precision ceiling is the thing to
# beat, not the threshold.
# FLAG thresholds (a single weaker signal -> keep but mark suspect)
LP_FLAG = -0.6
# repetition
REPEAT_MIN_TOKENS = 6  # below this a card is too short to call a loop (protects emphasis)
REPEAT_COVERAGE = 0.6  # a repeated word/1-3-gram covering >= this fraction of the card
RUN_COLLAPSE = 4  # collapse a run of >= this many near-identical consecutive cards
# a run of >= LOOP_MIN_CARDS consecutive cards that are each only one token, >= LOOP_MIN_TOKENS tokens in all
LOOP_MIN_CARDS = 5
LOOP_MIN_TOKENS = 6
# A phrase of 2 to 6 words said >= PHRASE_LOOP_REPEATS times in a row, on the raw word list
# (#628). On 60 pilot episodes real speech repeats such a phrase at most 7 times (a shouted name);
# loops over speech ran 13 to 32 times.
PHRASE_LOOP_MAX_WORDS = 6
PHRASE_LOOP_REPEATS = 10
# Arm #4: ONE token that repeats a short pattern inside itself, so no card/count-based rule
# can see it. Measured on Chainsaw Man S01E07: a 1.32 s cackle Whisper wrote as a single
# 446-character token, which the publish gate refuses on line length and no other arm can
# repair. reflow._collapse_repeats catches the clean word-level shape; this catches the
# card-level survivor (a token carrying punctuation, or a segment-level fallback "word").
TOKEN_RUN_MAX_PERIOD = 4  # the repeated unit is at most this many characters
TOKEN_RUN_MIN_REPEATS = 15  # ...and repeats at least this many times
TOKEN_RUN_KEEP_REPEATS = 6  # reduce to this many repeats + an ellipsis
SCREAM_MAX_LETTERS = 4  # different letters in a held scream
SCREAM_KEEP = 12  # letters kept of one
TOKEN_RUN_MIN_LEN = 30  # below this length a repeated unit is a scream or a stutter, not a loop
# A piece of nothing but show names, each heard with less than this certainty, is not speech (#634)
UNSURE_NAME_PROB = 0.15

# Known whisper hallucination phrases (music, credits, video-site boilerplate): data/hallucination_blocklist.txt.
BLOCKLIST = re.compile("|".join(data_lists.read_list("hallucination_blocklist.txt")), re.I)


def is_repetition(text: str) -> bool:
    """True if the card is dominated by a repeated word or short n-gram (a within-line loop)."""
    toks = re.findall(r"[a-z0-9']+", text.lower())
    n = len(toks)
    if n < REPEAT_MIN_TOKENS:
        return False
    if Counter(toks).most_common(1)[0][1] / n >= REPEAT_COVERAGE:  # one word dominates
        return True
    for k in (3, 2):  # a 2-3-gram loops
        grams = [tuple(toks[i : i + k]) for i in range(n - k + 1)]
        top = Counter(grams).most_common(1)[0][1]
        if top >= 3 and top * k / n >= REPEAT_COVERAGE:
            return True
    return False


# A repeated line is a person shouting ("No! No! No!") or a decoder loop. The decoder is sure of the first and not of
# the second, or it writes the second faster than anyone speaks. Measured on 65 episodes: of 38 repeated lines the dub
# captions confirm, every one is at or above CLEAR_PROB; of 98 looped cards with nothing captioned, 71 are below.
CLEAR_PROB = 0.5
FASTEST_SPEECH = 7.0  # words a second


def heard_clearly(card: dict, probs) -> bool:
    """True when a repeated line is speech: the decoder was sure of its words, and a person could say them that fast.

    ``probs`` are the word probabilities of the card's own audio; none means no evidence, so False."""
    if not probs or sum(probs) / len(probs) < CLEAR_PROB:
        return False
    span = card.get("source_end", card.get("end", 0.0)) - card.get("source_start", card.get("start", 0.0))
    return len(re.findall(r"[a-z0-9']+", card.get("text", "").lower())) <= FASTEST_SPEECH * max(span, 0.1)


def _tick(rec, rule: str, activated: bool) -> None:
    """Record that ``rule`` was EVALUATED, and separately whether it FIRED.

    `evaluated > 0` with `activated == 0` across a season is the dead-rule signal this
    codebase did not have: `music` sat inert through 353,879 cards and every episode still
    reported success, because zero activation is not an error. `rec` is optional so tools/
    and tests can call these bare.

    Short-circuiting is deliberate and meaningful: a rule that returns early leaves the
    later rules UN-evaluated, and the counters should say so rather than implying they ran
    and declined."""
    if rec is None:
        return
    rec.count(f"rule_{rule}_evaluated")
    # ALWAYS create the activated counter, incrementing by 0 when it did not fire. A missing
    # key is indistinguishable from "never reached", which is the exact ambiguity this
    # function exists to remove -- an absent counter would rebuild the invisibility one
    # level down.
    rec.count(f"rule_{rule}_activated", 1 if activated else 0)


# A card of at most this many words whose SOURCE window is longer than reflow.MAX_DUR
# carries a word timestamp whisper got wrong. Scoped deliberately: a long span across
# several words is ordinary dialogue.
BAD_WINDOW_MAX_WORDS = 2


def bad_source_window(card: dict, rec=None) -> bool:
    """True when this card's ``source_*`` window is a whisper timestamp already proven
    implausible -- a one- or two-word card whose source span exceeds reflow.MAX_DUR.

    Measured in the VAD hang-trim investigation: single function words pinned at the 7s
    ceiling ('disobeys', 'it'), and 20 of 401 gated cards carrying MORE word
    probabilities than they have words, because a 7-second window swallows the
    neighbours'. The window is not merely a display problem: two stages select evidence
    with it, and both were trusting a value known to be wrong.

    Returns False when either ``source_*`` key is ABSENT rather than defaulting to the
    display window. The VAD design records two of its own measurements invalidated by
    exactly that -- a ``.get(..., card["start"])`` fallback guaranteeing the answer it
    was asked to test. No window means no evidence that the window is bad.

    This is observability, not recovery: the counters are the point. A caller that finds
    a bad window should use NOTHING, not a substitute."""
    ss, se = card.get("source_start"), card.get("source_end")
    hit = (
        ss is not None
        and se is not None
        and len(card.get("text", "").split()) <= BAD_WINDOW_MAX_WORDS
        and (se - ss) > reflow.MAX_DUR
    )
    _tick(rec, "source_window", hit)
    return hit


# Hiragana, katakana, CJK ideographs (plus ext-A) and halfwidth katakana. NOT a confidence
# threshold: the dub track is English BY CONSTRUCTION -- whisper is transcribing an English
# dub -- so a card carrying Japanese script is not a low-confidence English line, it is
# whisper falling back to the Japanese it heard under a song it could not transcribe.
# A dub says a Japanese NAME in romaji, never in kana, so this does not collide with real
# dialogue.
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uff66-\uff9d]")


def has_cjk(text: str) -> bool:
    """Japanese script in a line that is supposed to be English."""
    return bool(CJK.search(text or ""))


def drop_reason(card: dict, rec=None, clear: bool = False) -> str | None:
    """'blocklist' | 'cjk_in_english_dub' | 'repetition' | None — near-certain garbage only.
    The nsp-gated 'music' rule was deleted 2026-08-24 -- see ADR 0002.

    ADR 0002's warning is about re-adding a TUNED THRESHOLD from intuition, and it stands.
    `cjk_in_english_dub` is not one: it has no threshold to tune and no precision/recall
    trade-off to get wrong. Either the line contains Japanese script or it does not, and in
    an English dub it should not. Measured 2026-09-02 on MARRIAGETOXIN S01E02, whose release
    captions no song lyrics at all and so cannot be helped by the signs-track song-span
    drop: it removes 10 of the 15 hallucinated OP cards and touches no dialogue."""
    text = card.get("text", "")
    hit = bool(BLOCKLIST.search(" ".join(text.split())))  # a phrase may be wrapped over two lines
    _tick(rec, "blocklist", hit)
    if hit:
        return "blocklist"
    hit = has_cjk(text)
    _tick(rec, "cjk_in_english_dub", hit)
    if hit:
        return "cjk_in_english_dub"
    hit = is_repetition(text) and not clear  # `clear`: heard_clearly, a real shout
    _tick(rec, "repetition", hit)
    if hit:
        return "repetition"
    return None


def flag_reason(card: dict, rec=None) -> str | None:
    """A weaker single-signal suspicion for a KEPT card ('low_conf' | None). The
    nsp-gated 'maybe_silence' was deleted 2026-08-24 -- see ADR 0002."""
    hit = card.get("avg_logprob", 0.0) < LP_FLAG
    _tick(rec, "low_conf", hit)
    if hit:
        return "low_conf"
    return None


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def collapse_runs(cards: list[dict]) -> list[dict]:
    """Collapse runs of >= RUN_COLLAPSE near-identical consecutive cards into one (first
    start, last end). Shorter repeats are left untouched."""
    out: list[dict] = []
    i = 0
    while i < len(cards):
        j = i + 1
        key = _norm(cards[i]["text"])
        while j < len(cards) and _norm(cards[j]["text"]) == key:
            j += 1
        run = cards[i:j]
        if len(run) >= RUN_COLLAPSE:
            merged = dict(run[0])
            merged["end"] = run[-1]["end"]
            out.append(merged)
        else:
            out.extend(run)
        i = j
    return out


_SENTENCE_END = re.compile(r"[.!?\u2026][\"'\u201d\u2019)]*\s*$")


def collapse_phrase_loops(words: list[dict], rec=None) -> tuple[list[dict], list[dict]]:
    """Keep the first of a phrase the transcriber got stuck on ('open the gate' x32).

    Spread over many cards, such a loop is invisible to every rule that reads one card, and
    repeat_loops only knows loops of a single word. It runs on the WORDS, before the cards are
    built, so the kept phrase gets its own timing and the rest leaves no card behind.

    The first repeat stays because it is often what was really said. A repeated single word is
    left to repeat_loops, which protects the glossary's names. Returns (words, loops); each loop
    is {start, end, phrase, repeats}. The input is not mutated; dropped words are only counted.
    """
    keys = [_norm(w.get("text", "")) for w in words]
    out: list[dict] = []
    loops: list[dict] = []
    i = 0
    while i < len(words):
        for period in range(2, PHRASE_LOOP_MAX_WORDS + 1):
            j = i + period
            while j < len(words) and keys[j] == keys[j - period]:
                j += 1
            phrase = keys[i : i + period]
            if j - i >= period * PHRASE_LOOP_REPEATS and all(phrase) and len(set(phrase)) > 1:
                loops.append(
                    {
                        "start": words[i].get("start"),
                        "end": words[j - 1].get("end"),
                        "phrase": " ".join(phrase),
                        "repeats": (j - i) // period,
                    }
                )
                # the run can start mid-phrase ("Help me. Save me. Save me." starts at the first
                # "me"): keep on to the end of a sentence, at most one more phrase
                ends = (n for n in range(period, 2 * period) if _SENTENCE_END.search(words[i + n - 1]["text"]))
                out.extend(words[i : i + next(ends, period)])
                i = j
                break
        else:
            out.append(words[i])
            i += 1
    if rec is not None:
        rec.count("phrase_loops_collapsed", len(loops))
        rec.count("phrase_loop_words_dropped", len(words) - len(out))
    return out, loops


def repeat_loops(cards: list[dict], known=(), clear=()) -> tuple[set[int], dict[int, str]]:
    """Find a word whisper looped across many short cards ('Xanamon!' x15 in 18 s). Reflow
    leaves these as one- and two-word cards that neither collapse_runs (needs identical cards)
    nor is_repetition (needs >= REPEAT_MIN_TOKENS per card) can see.

    A loop is a maximal run of consecutive cards that each hold only one token T (repeated any
    number of times, case and punctuation ignored), with >= LOOP_MIN_CARDS cards and
    >= LOOP_MIN_TOKENS tokens. T in ``known`` (the glossary's names and phrases, matched per
    token) is real and never a loop, and so is a run whose cards were mostly heard_clearly (``clear``, one flag per
    card): collapse_runs then joins it into one card. Returns (indices to drop, {index: text}) where the second
    is the card just before a loop whose TRAILING words are T: its real words stay and the loop
    words are cut. Nothing else is touched."""
    names = {t for k in known for t in re.findall(r"[a-z0-9']+", str(k).lower())}
    toks = [re.findall(r"[a-z0-9']+", c.get("text", "").lower()) for c in cards]
    drops: set[int] = set()
    trims: dict[int, str] = {}
    i = 0
    while i < len(cards):
        word = toks[i][0] if toks[i] and len(set(toks[i])) == 1 else None
        j = i + 1
        while word and j < len(cards) and toks[j] and set(toks[j]) == {word}:
            j += 1
        real = 2 * sum(clear[i:j]) > j - i
        if word and word not in names and not real and j - i >= LOOP_MIN_CARDS and sum(map(len, toks[i:j])) >= LOOP_MIN_TOKENS:
            drops.update(range(i, j))
            if i and toks[i - 1] and toks[i - 1][-1] == word:
                text = cards[i - 1]["text"]
                cut = re.sub(rf"(?:[\W_]*\b{re.escape(word)}\b)+[\W_]*$", "", text, flags=re.I)
                if cut != text and re.search(r"[a-z0-9]", cut, re.I):
                    # the sentence's own final mark went with the loop words; keep what preceded them
                    trims[i - 1] = _restore_end(text, cut)
        i = j
    return drops, trims


def drop_unsure_names(words: list[dict], names: set[str]) -> tuple[list[dict], int]:
    """Leave out pieces that hold only show names the model was very unsure of (#634).

    A transcriber that is given the show's names writes them over music, grunts and silence
    ("Yagami." at 4%). ``names`` holds the lower-case words of the show's names, ordinary words
    left out. A piece goes only when every word of it is one and every one is below
    UNSURE_NAME_PROB, so no sentence ever loses a word. Measured on 60 dubbed episodes of 11 shows:
    125 of the words this removes are in no caption within 3 seconds, 2 are.

    Returns (the words to keep, pieces left out)."""
    pieces: dict = {}
    for w in words:
        pieces.setdefault(w.get("seg"), []).append(w)

    def unsure(w):
        toks = re.findall(r"[^\W_]+", re.sub(r"['\u2019]s?\b", "", w.get("text", "").lower()))
        return bool(toks) and w.get("prob", 1.0) < UNSURE_NAME_PROB and all(t in names for t in toks)

    gone = {seg for seg, ws in pieces.items() if seg is not None and all(unsure(w) for w in ws)}
    return ([w for w in words if w.get("seg") not in gone], len(gone)) if gone else (words, 0)


def _restore_end(text: str, cut: str) -> str:
    """Re-attach the terminal punctuation that closed the last real word ('Let's go! Xanamon!' -> 'Let's go!')."""
    tail = text[len(cut) :]
    m = re.match(r"[^\w\s]+", tail)
    return cut + (m.group(0) if m else "")


_NONSPACE = re.compile(r"\S+")
_TOKEN_EDGE = re.compile(r"^([^\w]*)(\w+)([^\w]*)$")


def _token_run(core: str) -> tuple[int, int] | None:
    """(period, repeats) when ``core`` is one short unit repeated many times, else None.

    The SMALLEST period wins: 'AAAAAA' is 'A' x 6, not 'AAA' x 2, and the kept prefix has to
    be whole units of the thing whisper actually looped. The comparison is case-insensitive
    so 'Ke' + 'ke' x N is one run, exactly as whisper emits a cackle's first syllable
    capitalised.
    """
    n = len(core)
    if n < TOKEN_RUN_MIN_LEN:
        return None
    low = core.lower()
    for period in range(1, TOKEN_RUN_MAX_PERIOD + 1):
        if n % period:
            continue
        repeats = n // period
        if repeats >= TOKEN_RUN_MIN_REPEATS and low == low[:period] * repeats:
            return period, repeats
    return None


_LETTER_RUN = re.compile(r"(.)\1{3,}", re.I)  # the same letter four or more times


def _shorter_scream(prefix: str, core: str, suffix: str, names: set[str]) -> tuple[str, int, int] | None:
    """A long token that is nothing but a few letters held ('Aaaa...hhhh', 441 to 849 characters on three
    gold episodes, #527): keep three of each held letter, 12 letters at most, plus an ellipsis. No single
    short unit repeats, so _token_run cannot see it. No English word this long has so few different letters."""
    if len(core) < TOKEN_RUN_MIN_LEN or len(set(core.lower())) > SCREAM_MAX_LETTERS or core.lower() in names:
        return None
    if not _LETTER_RUN.search(core) and len(core) <= reflow.MAX_LINE:
        return None  # it fits a line: leave it
    short = _LETTER_RUN.sub(lambda m: m.group(0)[:3], core)[:SCREAM_KEEP]
    return f"{prefix}{short}\u2026{suffix}", 1, len(core)


def _reduced_token(token: str, names: set[str]) -> tuple[str, int, int] | None:
    """Reduce one whitespace token, or None when it is not a run / must be exempted.

    Only the alphanumeric core is examined; surrounding punctuation and quotes are kept
    verbatim so a reduced '!'-terminated or quoted token still reads as the same card.
    A core (or its repeated unit) matching a glossary name is real however often whisper
    repeats it -- the same exemption repeat_loops applies per card.
    """
    edge = _TOKEN_EDGE.fullmatch(token)
    if edge is None:
        return None
    prefix, core, suffix = edge.groups()
    run = _token_run(core)
    if run is None:
        return _shorter_scream(prefix, core, suffix, names)
    period, repeats = run
    if core.lower() in names or core[:period].lower() in names:
        return None
    return f"{prefix}{core[: period * TOKEN_RUN_KEEP_REPEATS]}\u2026{suffix}", period, repeats


def reduce_token_runs(cards: list[dict], known=()) -> tuple[list[dict], list[dict]]:
    """Arm #4: reduce a token that repeats a short pattern inside itself ('Kekekekeke x223',
    446 chars in 1.32 s) to a readable ~6 repeats plus an ellipsis.

    The three existing arms all need something this shape does not have: collapse_runs needs
    a run of identical CARDS, repeat_loops a run of single-token CARDS, is_repetition many
    TOKENS per card. Here there is one card, one token, and the loop is inside the token --
    so the gate refuses the card on line length and gate_fix correctly finds no boundary.

    Text only: start/end are untouched (the cackle still occupies its 1.3 s). T in ``known``
    (the glossary's names and phrases) is exempt, matched per token like repeat_loops.
    Returns (cards, reductions) where each reduction records the audit trail
    {index, start, end, before, after, period, repeats}. Cards are copied, never mutated.
    """
    names = {t for k in known for t in re.findall(r"[a-z0-9']+", str(k).lower())}
    out: list[dict] = []
    reductions: list[dict] = []
    for index, c in enumerate(cards):
        text = c.get("text", "")
        seen: list[tuple[int, int]] = []

        def repl(m, seen=seen):
            hit = _reduced_token(m.group(0), names)
            if hit is None:
                return m.group(0)
            replacement, period, repeats = hit
            seen.append((period, repeats))
            return replacement

        reduced = _NONSPACE.sub(repl, text)
        if reduced == text:
            out.append(c)
            continue
        out.append({**c, "text": reduced})
        period, repeats = seen[0]
        reductions.append(
            {
                "index": index,
                "start": c.get("start"),
                "end": c.get("end"),
                "before": text,
                "after": reduced,
                "period": period,
                "repeats": repeats,
            }
        )
    return out, reductions
