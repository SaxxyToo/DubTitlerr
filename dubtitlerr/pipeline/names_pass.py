"""Second transcription pass for name spellings (#466).

The main transcript comes from a decoder that sees no prompt: on the gold set that gives the
fewest word errors, but whisper spells unfamiliar names by ear. A decoder handed the show's
names spells them better, yet the prompt also makes it loop and drop words, so its transcript
as a whole is worse. This module takes the best of both: the second pass runs with a names
prompt, and only its NAME spellings are carried into the main transcript, where the two line
up word for word. Every other word, every time and every segment of the main pass stay as they
were.

Measured on the gold set (#466): names 62.4% -> 66.9% on trained shows and 62.3% -> 67.5% on
unseen ones, word errors slightly lower, after the glossary correction both sides get.

The second pass needs a decoder that keeps the prompt: for whisper.cpp, ``--max-context 64
--carry-initial-prompt``. The prompt is built longer than that context on purpose -- whisper.cpp
keeps the LAST tokens of an over-long prompt -- so the names most likely to be spoken go last
and earlier text never fills the context.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter

# Neutral spoken-English lead-in: makes the prompt longer than the decoder's context so only
# its tail (the names) is kept, whatever the names' token count.
FILLER = (
    "Well, I suppose we should get going before it gets dark. Are you sure about this? "
    "Of course I am. We've been over it a hundred times, haven't we? Fine, fine. Let's just "
    "keep our eyes open and stay together, all right? Right. Then let's go."
)
MARKS = ("?", "!", ".", "...")
PROMPT_NAMES_MAX = 40  # more than ever fit in 63 tokens; the decoder trims the rest
_CORE = re.compile(r"^(\W*)(.*?)(\W*)$", re.S)
_WORD = re.compile(r"[A-Za-z0-9']+")


# Hesitations the two passes often disagree on; dropping them before aligning keeps the real
# words paired up (the gold scorer drops the same ones).
FILLERS = frozenset({"uh", "um", "uhm", "umm", "er", "erm", "ah", "eh", "hmm", "hm", "mm", "mhm", "huh"})


def _norm(text: str) -> list[str]:
    out = []
    for w in _WORD.findall((text or "").replace("\u2019", "'")):
        w = w.lower().strip("'")
        if w and w not in FILLERS:
            out.append(w)
    return out


def rank_names(names: list[str], texts: list[str]) -> list[str]:
    """``names`` ordered by how often the episode's translation subtitles say them, most first;
    names never said keep their glossary order after them."""
    blob = " ".join(texts)
    counts = Counter({n: len(re.findall(r"\b" + re.escape(n) + r"\b", blob)) for n in names}) if blob else Counter()
    said = [n for n, c in counts.most_common() if c]
    seen = set(said)
    return said + [n for n in names if n not in seen]


def build_prompt(show: str, ranked: list[str]) -> str:
    """Filler, the show, then names as short spoken lines with the most likely LAST."""
    picked = list(ranked[:PROMPT_NAMES_MAX])
    lines = [f"{n}{MARKS[i % len(MARKS)]}" for i, n in enumerate(reversed(picked))]
    head = f"{FILLER} {show}." if show else FILLER
    return " ".join([head, *lines]) if lines else head


ANCHOR_MIN = 3  # words in a row both passes agree on before the stretch counts as a fixed point
ALIGN_CELLS_MAX = 250_000  # a changed stretch larger than this is left alone (no quadratic blow-up)


def _substitutions(a: list[str], b: list[str]) -> tuple[list[tuple[int, int]], set[int]]:
    """A minimum-edit alignment of ``a`` onto ``b``: the substituted word pairs (equal words
    excluded) and the ``a`` positions it deletes."""
    n, m = len(a), len(b)
    if not n or not m or n * m > ALIGN_CELLS_MAX:
        return [], set()
    d = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = i
    for j in range(m + 1):
        d[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
    out, dropped, i, j = [], set(), n, m
    while i and j:
        if d[i][j] == d[i - 1][j - 1] + (a[i - 1] != b[j - 1]):
            if a[i - 1] != b[j - 1]:
                out.append((i - 1, j - 1))
            i, j = i - 1, j - 1
        elif d[i][j] == d[i - 1][j] + 1:
            dropped.add(i - 1)
            i -= 1
        else:
            j -= 1
    dropped.update(range(i))
    return out[::-1], dropped


def _pairs(a: list[str], b: list[str]) -> list[tuple[list[int], int]]:
    """(``a`` positions, ``b`` position) to compare: each substitution, widened to two ``a`` words
    when its neighbour was dropped and the two joined read closer to the ``b`` word (a name heard
    as two words)."""
    subs, dropped = _substitutions(a, b)
    out = []
    for i, j in subs:
        best, score = [i], difflib.SequenceMatcher(None, a[i], b[j]).ratio()
        for k in (i - 1, i + 1):
            if k in dropped:
                lo, hi = min(i, k), max(i, k)
                r = difflib.SequenceMatcher(None, a[lo] + a[hi], b[j]).ratio()
                if r > score:
                    best, score = [lo, hi], r
        out.append((best, j))
    return out


def _gaps(a: list[str], b: list[str]):
    """The stretches between runs of ANCHOR_MIN+ identical words: (a0, a1, b0, b1) half-open.

    Short agreements (one common word, a lone name) are not trusted as fixed points: difflib can
    pair them across different lines, which skews everything around them. They are re-aligned
    word by word inside the stretch instead.
    """
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    ia = ib = 0
    for blk in sm.get_matching_blocks():
        if blk.size >= ANCHOR_MIN or blk.size == 0:  # size 0 is the end sentinel
            if blk.a > ia or blk.b > ib:
                yield ia, blk.a, ib, blk.b
            ia, ib = blk.a + blk.size, blk.b + blk.size


def _bare(token: str) -> tuple[str, str]:
    """A normalized token split into its base and a trailing ``'s`` (possessive or contraction)."""
    return (token[:-2], "'s") if token.endswith("'s") and len(token) > 2 else (token, "")


def respell(words: list[dict], other: list[dict], names: list[str]) -> int:
    """Carry name spellings from ``other`` (the names pass) into ``words`` (the main pass), in place.

    Both are lists of ``{"text", "start", "end", ...}``. Where the two transcripts disagree on a
    stretch of equal length (or two main-pass words against one names-pass word), and the names
    pass has a single-word glossary name that the main pass does not, the main-pass word takes the
    name, keeping its own surrounding punctuation and timing; two words merge into one. A name is
    recognised under ``'s`` on either side, and the main pass's own ``'s`` is kept. Returns how
    many words were respelled.
    """
    canon = {n.casefold(): n for n in names if n and " " not in n.strip()}
    if not canon or not words or not other:
        return 0
    ta, ia = [], []
    for i, w in enumerate(words):
        for t in _norm(w.get("text", "")):
            ta.append(t)
            ia.append(i)
    tb = [t for w in other for t in _norm(w.get("text", ""))]
    drop: set[int] = set()
    changed = 0
    for a0, a1, b0, b1 in _gaps(ta, tb):
        if a1 - a0 == 2 and b1 - b0 == 1:
            pairs = [([a0, a0 + 1], b0)]
        else:
            pairs = [([a0 + i for i in src], b0 + j) for src, j in _pairs(ta[a0:a1], tb[b0:b1])]
        for asrc, bj in pairs:
            other_base, other_s = _bare(tb[bj])
            name = canon.get(tb[bj]) or canon.get(other_base)
            if not name or (len(asrc) == 1 and (ta[asrc[0]] in canon or _bare(ta[asrc[0]])[0] in canon)):
                continue  # one main-pass word that is already a name stays: never swap one name for another
            items = sorted({ia[k] for k in asrc})
            if any(len(_norm(words[i].get("text", ""))) != 1 for i in items) or drop.intersection(items):
                continue
            first, last = words[items[0]], words[items[-1]]
            lead = re.match(r"^\s*", first.get("text", "")).group(0)
            pre = _CORE.match(first["text"].strip()).group(1)
            post = _CORE.match(last["text"].strip()).group(3)
            heard = ta[asrc[-1]]
            # "Corins" against "Korrin's" is the same possessive heard without its apostrophe.
            if not name.casefold().endswith("'s") and (_bare(heard)[1] or (other_s and heard.endswith("s"))):
                post = "'s" + post
            first["text"] = lead + pre + name + post
            if len(items) > 1:
                first["end"] = last["end"]
                drop.update(items[1:])
            changed += 1
    if drop:
        words[:] = [w for i, w in enumerate(words) if i not in drop]
    return changed
