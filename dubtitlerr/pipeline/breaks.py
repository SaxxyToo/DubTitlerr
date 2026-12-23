"""Where one subtitle ends and the next begins, learned from official dub captions (#650).

Every place between two words gets a score: above zero, the official captions of similar places mostly
start a new card there; below zero, they mostly go on. :func:`choose` picks the breaks with the best total
score among all layouts that respect the limits of a card. The scores are a weighted sum of the facts
:func:`facts` lists (the pause, the marks, the lengths, the words on both sides). The weights live in
``data/break_weights.json`` and are fitted by ``tools/gold/fit_breaks.py``, which uses this same code.

Pure functions, no I/O apart from reading the weights once.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Sequence

from dubtitlerr.core.data_lists import DATA_DIR
from dubtitlerr.pipeline import reflow

WEIGHTS_FILE = "break_weights.json"
# A place is scored without knowing where the other breaks fall, so slow speech could leave "come" / "on" alone on
# screen. A card of so few words that stops in mid-sentence costs this much: the captions show 1 in 1,000.
STUB_WORDS = 2
STUB_COST = 3.0

_CLOSERS = "\"'”’)]}*"
_EDGE = ".,!?…;:\"'“”‘’()[]{}—–-"
_WH = frozenset("that who which what where how why".split())
_PRONOUNS = frozenset("i you he she it we they".split())
_PREPOSITIONS = frozenset(
    "in on at to for from with of by about into over under after before than as like through without between".split()
)


def ends_sentence(token: str) -> bool:
    """True when this word closes a sentence: a final mark, but not the period of "Mr."."""
    t = token.rstrip(_CLOSERS)
    return bool(t) and t[-1] in reflow.SENT_END and t.strip(_EDGE).lower() not in reflow.HONORIFICS


def _ramp(x: float, lo: float, hi: float) -> float:
    """0 below ``lo``, 1 above ``hi``, straight in between."""
    return min(1.0, max(0.0, (x - lo) / (hi - lo)))


def facts(before: str, after: str, pause: float, left: int, right: int, words_left: int, words_right: int) -> dict[str, float]:
    """What is known about the place between ``before`` and ``after``.

    ``left`` and ``right`` are characters: at the end of a sentence the lengths of the two sentences,
    inside a sentence the lengths of its two parts. The word counts are for the same two stretches.
    """
    end = ends_sentence(before)
    bare = before.rstrip(_CLOSERS)
    mark = bare[-1:] if not bare[-1:].isalnum() else ""
    both, short = left + 1 + right, min(left, right)
    shape = {
        "pause to 0.3": _ramp(pause, 0, 0.3),
        "pause to 0.8": _ramp(pause, 0.3, 0.8),
        "pause to 2": _ramp(pause, 0.8, 2),
        "together to 42": _ramp(both, 0, 42),
        "together to 84": _ramp(both, 42, 84),
        "together over 84": float(both > 84),
        "together to 160": _ramp(both, 84, 160),
        "shorter side to 12": _ramp(short, 0, 12),
        "shorter side to 40": _ramp(short, 12, 40),
    }
    kind = "sentence end" if end else "comma" if mark == "," else "inside"
    out = {kind: 1.0, **{f"{kind}: {k}": v for k, v in shape.items()}}
    if end:
        out[f"sentence end: {mark}"] = 1.0
        out["sentence end: one word before"] = float(words_left == 1)
        out["sentence end: one word after"] = float(words_right == 1)
        return out
    if mark and mark in "—–-:;":
        out["inside: dash or colon"] = 1.0
    a, b = before.strip(_EDGE).lower(), after.strip(_EDGE).lower()
    for name, group in (("joining word", reflow.CONJUNCTIONS), ("preposition", _PREPOSITIONS), ("pronoun", _PRONOUNS)):
        out[f"after a {name}"], out[f"before a {name}"] = float(a in group), float(b in group)
    out["after a determiner"], out["before a question word"] = float(a in reflow.DETERMINERS), float(b in _WH)
    return out


@functools.cache
def weights() -> dict[str, float]:
    path = DATA_DIR / WEIGHTS_FILE
    try:
        return {k: float(v) for k, v in json.loads(path.read_text(encoding="utf-8"))["weights"].items()}
    except (OSError, ValueError, KeyError) as e:
        raise RuntimeError(f"{path} cannot be used ({e}): the repo and the image ship it; restore the file") from e


def places(toks: Sequence[str], times: Sequence[tuple[float, float]]) -> list[dict[str, float]]:
    """The facts for every place in a run of words; entry ``i`` is the place before word ``i + 1``."""
    n = len(toks)
    offset = [0]
    for t in toks:
        offset.append(offset[-1] + len(t) + 1)
    first = [0] * n  # the first word of each word's sentence
    for i in range(1, n):
        first[i] = i if ends_sentence(toks[i - 1]) else first[i - 1]
    last = [n - 1] * n
    for i in range(n - 2, -1, -1):
        last[i] = i if ends_sentence(toks[i]) else last[i + 1]
    out = []
    for i in range(1, n):
        a, z = first[i - 1], last[i]
        pause = max(times[i][0] - times[i - 1][1], 0.0)
        out.append(facts(toks[i - 1], toks[i], pause, offset[i] - offset[a] - 1, offset[z + 1] - offset[i] - 1, i - a, z - i + 1))
    return out


def score(place: dict[str, float], w: dict[str, float] | None = None) -> float:
    w = weights() if w is None else w
    return w["always"] + sum(w.get(k, 0.0) * v for k, v in place.items())


def choose(
    toks: Sequence[str],
    times: Sequence[tuple[float, float]],
    fits: Callable[[int, int], bool],
    held: Sequence[bool] | None = None,
    w: dict[str, float] | None = None,
) -> list[tuple[int, int]]:
    """The cards of a run of words, as ``(first, last + 1)`` word indexes.

    ``fits(i, j)`` says whether words ``i`` to ``j - 1`` may share a card; one word always may. ``held[i]``
    marks a place before word ``i`` that is broken only when nothing else fits.
    """
    n = len(toks)
    scores = [0.0, *(score(p, w) for p in places(toks, times))]
    if held is not None:
        scores = [s - 1000.0 if h else s for s, h in zip(scores, held, strict=True)]
    best, start = [0.0] + [float("-inf")] * n, [0] * (n + 1)
    for j in range(1, n + 1):
        size = -1
        for i in range(j - 1, -1, -1):
            size += len(toks[i]) + 1
            if i < j - 1:
                if size > reflow.MAX_CHARS:
                    break
                if not fits(i, j):
                    continue
            total = best[i] + (scores[i] if i else 0.0)
            if j < n and j - i <= STUB_WORDS and not ends_sentence(toks[j - 1]):
                total -= STUB_COST
            if total > best[j]:
                best[j], start[j] = total, i
    cards, j = [], n
    while j:
        cards.append((start[j], j))
        j = start[j]
    return cards[::-1]
