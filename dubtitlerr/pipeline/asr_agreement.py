"""Second-opinion ASR: which cards a second transcription of the same audio disagrees with.

Why this exists. Repair can only fix the cards it is pointed at, and the confidence signals it
used to choose them are weak: measured 2026-12-18 against the dub's own caption tracks (257
episodes, 101,825 cards), 30% of word errors sit in cards where every word had probability
>= 0.9, and the old target rule selected 33% of cards of which only 31-32% were wrong.

A second decode of the same audio is an independent witness. On 26 episodes (13 shows),
flagging a card when large-v3 or a rerun of the production turbo model produced different words
for it -- or a word was below 0.4 probability, or avg_logprob below LOGPROB_MIN -- selected 28%
of cards, 53% of them wrong, and caught 65% of all wrong cards (the old rule: 47%). The other
model's WORDS are not used: swapped in blindly they were better on 709 cards and worse on 828.
Disagreement only decides which cards repair looks at.

Pure functions only: no store, no network. The caller supplies texts.
"""

import difflib
import re

_BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
_DASHES = re.compile(r"[\-‐-―/…]|\.\.\.")
_TOKEN = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")
_FILLERS = frozenset("uh um hmm mm mmm mhm er erm".split())
_CANON = {
    "ok": "okay",
    "alright": "all right",
    "mr": "mister",
    "mrs": "missus",
    "ms": "miss",
    "dr": "doctor",
    "gonna": "going to",
    "wanna": "want to",
    "gotta": "got to",
}


def tokens(text):
    """Comparable words: lowercased, punctuation and fillers dropped, a few spellings folded.

    Two decoders that heard the same thing should produce the same tokens even when they
    punctuate, hyphenate or spell 'okay' differently; only a different WORD counts.
    """
    out = []
    t = _DASHES.sub(" ", _BRACKETS.sub(" ", str(text or "").replace("\\N", " ").replace("’", "'"))).casefold()
    for tok in _TOKEN.findall(t):
        for w in _CANON.get(tok, tok).split():
            if w not in _FILLERS:
                out.append(w)
    return out


_DP_MAX_CELLS = 250_000  # an unmatched region larger than this is mapped proportionally


def _region_positions(a, b, j0):
    """Minimal-edit alignment of one unmatched region: b-position (offset ``j0``) for each a token.

    difflib's matching blocks are good anchors but its alignment inside a non-matching region is
    not an edit alignment; measured on 8 episodes it flagged 8% fewer differing cards than a
    Levenshtein alignment. Regions between anchors are short, so exact DP there is cheap.
    """
    n, m = len(a), len(b)
    if n == 0:
        return []
    if m == 0 or n * m > _DP_MAX_CELLS:
        return [j0 + (k * m) // n for k in range(n)]
    prev = list(range(m + 1))
    back = [[0] * (m + 1) for _ in range(n + 1)]  # 0 diag, 1 up (a-token extra), 2 left (b-token extra)
    for j in range(1, m + 1):
        back[0][j] = 2
    for i in range(1, n + 1):
        cur = [i] + [0] * m
        back[i][0] = 1
        ai = a[i - 1]
        for j in range(1, m + 1):
            d = prev[j - 1] + (ai != b[j - 1])
            u = prev[j] + 1
            left = cur[j - 1] + 1
            if d <= u and d <= left:
                cur[j], back[i][j] = d, 0
            elif u <= left:
                cur[j], back[i][j] = u, 1
            else:
                cur[j], back[i][j] = left, 2
        prev = cur
    pos = [0] * n
    i, j = n, m
    while i > 0:
        step = back[i][j]
        if step == 0:
            i, j = i - 1, j - 1
            pos[i] = j0 + j
        elif step == 1:
            i -= 1
            pos[i] = j0 + j
        else:
            j -= 1
    return pos


def _cursor(a, b):
    """pos[k] = number of ``b`` tokens consumed before ``a`` token k (len(a)+1 entries, monotone)."""
    pos = [0] * (len(a) + 1)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            for k in range(i2 - i1):
                pos[i1 + k] = j1 + k
        else:
            pos[i1:i2] = _region_positions(a[i1:i2], b[j1:j2], j1)
    pos[len(a)] = len(b)
    for k in range(1, len(pos)):
        pos[k] = max(pos[k], pos[k - 1])
    return pos


def card_disagreements(card_texts, other_word_texts):
    """For each card, True when the other transcription's aligned words differ from the card's.

    ``card_texts``: the episode's cards in order. ``other_word_texts``: the other decoder's
    words for the whole episode, in order. The two sequences are aligned end to end, so a card
    the hallucination gate dropped, or a word the other decoder added, does not shift the rest.
    A card with no comparable words (pure punctuation) never disagrees.
    """
    per_card = [tokens(t) for t in card_texts]
    flat = [w for ws in per_card for w in ws]
    other = [w for t in other_word_texts for w in tokens(t)]
    pos = _cursor(flat, other)
    out, k0 = [], 0
    for ws in per_card:
        span = other[pos[k0] : pos[k0 + len(ws)]]
        out.append(bool(ws) and span != ws)
        k0 += len(ws)
    return out


def card_alternatives(card_texts, other_word_texts):
    """For each card, the other transcription's words aligned to it, as that decoder wrote them.

    Same alignment as ``card_disagreements``. A card whose aligned span is empty, or equal to
    the card after ``tokens`` folding, gets "" (nothing new to show). The text is the other
    decoder's original words (casing, punctuation) between the first and last aligned token.
    """
    per_card = [tokens(t) for t in card_texts]
    flat = [w for ws in per_card for w in ws]
    other, src = [], []
    for wi, t in enumerate(other_word_texts):
        for w in tokens(t):
            other.append(w)
            src.append(wi)
    pos = _cursor(flat, other)
    out, k0 = [], 0
    for ws in per_card:
        a, b = pos[k0], pos[k0 + len(ws)]
        k0 += len(ws)
        if not ws or a >= b or other[a:b] == ws:
            out.append("")
            continue
        out.append(" ".join(str(other_word_texts[i]).strip() for i in range(src[a], src[b - 1] + 1)).strip())
    return out


def card_alternative_sets(card_texts, others):
    """Per card, the distinct non-empty alternatives across several transcriptions (in model order)."""
    sets = [[] for _ in card_texts]
    for words in others:
        for i, alt in enumerate(card_alternatives(card_texts, words)):
            if alt and tokens(alt) not in [tokens(x) for x in sets[i]]:
                sets[i].append(alt)
    return sets


def any_disagreement(card_texts, others):
    """``card_disagreements`` OR-ed across several other transcriptions (a list of word-text lists)."""
    flags = [False] * len(card_texts)
    for words in others:
        for i, d in enumerate(card_disagreements(card_texts, words)):
            flags[i] = flags[i] or d
    return flags


def _aligned_spans(card_texts, other_word_texts):
    """Per card: (tokens, original text) of the other transcription aligned to it, or None when empty."""
    per_card = [tokens(t) for t in card_texts]
    flat = [w for ws in per_card for w in ws]
    other, src = [], []
    for wi, t in enumerate(other_word_texts):
        for w in tokens(t):
            other.append(w)
            src.append(wi)
    pos = _cursor(flat, other)
    out, k0 = [], 0
    for ws in per_card:
        a, b = pos[k0], pos[k0 + len(ws)]
        k0 += len(ws)
        if not ws or a >= b:
            out.append(None)
            continue
        text = " ".join(str(other_word_texts[i]).strip() for i in range(src[a], src[b - 1] + 1)).strip()
        out.append((other[a:b], text))
    return out


def card_votes(card_texts, others):
    """For each card, the text every other transcription agrees on, when it differs from the card; else "".

    Needs at least two other transcriptions: a card is outvoted only when all of them heard the
    same words (after ``tokens`` folding) and those words differ from the card's. The returned
    text is the first other decoder's original words for the span. Measured on 26 episodes
    against dub captions: 8.28% -> 7.89% word error with the glossary applied afterwards.
    """
    if len(others) < 2:
        return [""] * len(card_texts)
    spans = [_aligned_spans(card_texts, o) for o in others]
    out = []
    for ci, t in enumerate(card_texts):
        got = [s[ci] for s in spans]
        if any(g is None for g in got) or any(g[0] != got[0][0] for g in got[1:]) or got[0][0] == tokens(t):
            out.append("")
        else:
            out.append(got[0][1])
    return out
