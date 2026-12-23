"""Spell a near-miss name the way the episode's translation subtitles spell it nearby (#339).

Whisper hears an invented name and writes something close (``Amani`` for ``Amane``). The
release's English translation track, timed to the same scene, usually spells that name a
few seconds away. This pass swaps such a near-miss for the translation's spelling. It is
deterministic: no model call, and only words that are not dictionary words change.

Rules, each measured on the gold set (52-episode wide subset, dub captions hidden):

- A translation "name" is a word capitalised mid-sentence that is not a dictionary word.
- Only names in translation cues within ``WINDOW_S`` of the card count.
- A card word changes when it is not a dictionary word, not already a glossary name, and its
  normalised edit similarity to the nearest such name is at least ``MIN_SIMILARITY``.
- A word that only differs by a long vowel or an apostrophe (``Ryuzaki``/``Ryuuzaki``) keeps
  its spelling: the dub and the fansub romanise differently, and the dub captions follow the dub.
- A lowercase word that is exactly a nearby name (not a dictionary word) gets its capital.
- A possessive ``'s`` is kept.
- A contraction is never a name and never changes. The word list holds none, so "I'm" passed for an unknown name and
  took the spelling of a nearby "I'd".
- A name that is the start of the word, or the other way round, changes nothing: that is a plural, or a name cut off
  in mid-word ("Edwa--" for "Edward").

Measured when it was built, with whisper.cpp transcripts: names right 69.9% -> 74.6% on the main run (121 fixed, 5 broken,
10 inserted) and 72.5% -> 75.7% on a second run (84 fixed, 6 broken, 9 inserted), 44 episodes
each; word error went down slightly on both.

Measured again with WhisperX transcripts, which leave fewer names to fix (64 episodes): 25 fixed and 40 broken, 29 of
them contractions. With the last two rules: 24 fixed, none broken.
"""

from __future__ import annotations

import re

import jellyfish

from dubtitlerr.core import reftracks

WINDOW_S = 8.0
MIN_SIMILARITY = 0.6
MIN_LEN = 3

_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*[A-Za-z]")
_POSSESSIVE = re.compile(r"['’]s$")
_CONTRACTION = re.compile(r"['’](?:m|d|ll|ve|re|t)$", re.I)
_SENTENCE_END = ".?!…"


def _similarity(a: str, b: str) -> float:
    """Normalised edit similarity: 1 - distance / longer length."""
    if not a and not b:
        return 1.0
    return 1.0 - jellyfish.levenshtein_distance(a, b) / max(len(a), len(b))


def _romaji_key(word: str) -> str:
    w = word.lower().replace("'", "").replace("’", "")
    for long, short in (("ou", "o"), ("uu", "u"), ("oo", "o"), ("aa", "a"), ("ii", "i"), ("ee", "e")):
        w = w.replace(long, short)
    return w


def translation_names(tracks, ordinary) -> list[tuple[float, float, str]]:
    """``(start, end, name)`` for each name word in the episode's subtitle tracks, dub captions included."""
    out = []
    for track in tracks or ():
        if getattr(track, "role", None) == reftracks.ROLE_SIGNS:
            continue
        for ev in track.events:
            prev_end = True
            for raw in str(ev.text or "").split():
                m = _TOKEN.search(raw)
                if m:
                    word = m.group(0)
                    base = _POSSESSIVE.sub("", word)
                    if (
                        word[0].isupper()
                        and not prev_end
                        and len(base) >= MIN_LEN
                        and not _CONTRACTION.search(base)
                        and base.lower() not in ordinary
                    ):
                        out.append((ev.start, ev.end, base))
                prev_end = raw[-1:] in _SENTENCE_END
    return out


def snap_text(text: str, near, ordinary, glossary_names) -> tuple[str, int]:
    """``text`` with near-miss names respelled from ``near``; returns (text, words changed).

    ``near`` is ordered: between equally close names the earlier one wins. It must not be a set, whose
    order changes from run to run (#511)."""
    if not near:
        return text, 0
    by_lower: dict[str, str] = {}
    for n in near:
        by_lower.setdefault(n.lower(), n)
    changed = 0

    def fix(m):
        nonlocal changed
        tok = m.group(0)
        poss = _POSSESSIVE.search(tok)
        tail = poss.group(0) if poss else ""
        base = tok[: poss.start()] if poss else tok
        low = base.lower()
        if len(base) < MIN_LEN or low in ordinary or _CONTRACTION.search(base):
            return tok
        if low in by_lower:
            name = by_lower[low]
            if base != name and base[0].islower():
                changed += 1
                return name + tail
            return tok
        if low in glossary_names:
            return tok
        best = max(near, key=lambda n: _similarity(low, n.lower()))
        if _similarity(low, best.lower()) < MIN_SIMILARITY:
            return tok
        if _romaji_key(base) == _romaji_key(best):
            return tok
        if low.startswith(best.lower()) or best.lower().startswith(low):
            return tok
        changed += 1
        return best + tail

    return _TOKEN.sub(fix, text), changed


def apply(cards, tracks, glossary_names, ordinary) -> int:
    """Respell near-miss names in ``cards`` (dicts with start, end, text) in place; returns words changed."""
    names = translation_names(tracks, ordinary)
    if not names:
        return 0
    gnames = {str(n).lower() for n in glossary_names or ()}
    total = 0
    for card in cards:
        s, e = card.get("start"), card.get("end")
        if s is None or e is None:
            continue
        mid = (s + e) / 2
        close = [(abs((ns + ne) / 2 - mid), n) for ns, ne, n in names if ns < e + WINDOW_S and ne > s - WINDOW_S]
        near = list(dict.fromkeys(n for _dist, n in sorted(close)))  # nearest line first: it wins a tie
        text, n = snap_text(str(card.get("text") or ""), near, ordinary, gnames)
        if n:
            card["text"] = text
            total += n
    return total
