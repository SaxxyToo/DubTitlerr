"""What repair should ask about a line: words that sound like one in the translation, and names only it has.

Whisper writes a word that sounds right; the translation often has the word that was said. Measured on 52
episodes, the translation's word is the right one in 14-29% of these pairs, so a pair is a question for the
model and never a correction by itself. Repair also sends a line it would not have picked when the line has
one (#574): half of the wrong words left after repair were on lines it never sent. A line is also sent when
the translation has a name of the show's that the line and its neighbours lack. In most of those the dub does
not say it, so the prompt says never to add one.
"""

import re

import jellyfish

from dubtitlerr.core.reftracks import STOPWORDS
from dubtitlerr.glossary import glossary

ALIKE = 0.85
SAME_SOUND = 0.12  # added when both words have the same phonetic code
MOST = 3  # pairs a line may carry: more is a different translation, not a mishearing

_WORD = re.compile(r"[^\W\d_][\w'’-]*")


def _key(word):
    return re.sub(r"['’]s$", "", word.casefold()).replace("’", "'")


def pairs(text, ref):
    """``[(word on the card, word in the translation)]``, the closest pairs first."""
    card = {_key(w): w for w in _WORD.findall(text or "")}
    other = {_key(w): w for w in _WORD.findall(ref or "")}
    new = [k for k in other if k not in card and len(k) > 2 and k not in STOPWORDS]
    found = []
    for heard in card:
        if heard in other or len(heard) < 3 or heard in STOPWORDS:
            continue
        best = max(((_alike(heard, k), k) for k in new if not _same_stem(heard, k)), default=None)
        if best and best[0] >= ALIKE:
            found.append((best[0], card[heard], other[best[1]]))
    found.sort(key=lambda f: (-f[0], f[1]))
    return [(h, o) for _score, h, o in found] if len(found) <= MOST else []


def _alike(a, b):
    code = jellyfish.metaphone(a)
    same = code == jellyfish.metaphone(b) != ""
    if same and len(code) > 2:
        return 1.0  # "Conan" and "Kounen": spelled apart, said alike
    return jellyfish.jaro_winkler_similarity(a, b) + (SAME_SOUND if same else 0)


def _same_stem(a, b):
    """'walk' and 'walked': a different form of one word is another wording, not a mishearing."""
    short, long = sorted((a, b), key=len)
    return long.startswith(short[: max(4, len(short) - 1)]) and len(long) - len(short) <= 3 and len(short) >= 4


def absent_names(text, ref, known):
    """The names in ``known`` (see ``name_words``) that the translation writes with a capital and ``text`` lacks."""
    have = {_key(w) for w in _WORD.findall(text or "")}
    found = [w for w in _WORD.findall(ref or "") if w[:1].isupper() and _key(w) in known - have]
    return list(dict.fromkeys(re.sub(r"['\u2019]s$", "", w) for w in found))[:MOST]


def name_words(gloss):
    """Every capitalised word of the glossary's names and phrases that is not an ordinary English word."""
    terms = [*(gloss.get("names") or []), *(gloss.get("phrases") or [])]
    words = {_key(w) for t in terms for w in _WORD.findall(t) if w[:1].isupper()}
    return {w for w in words if not glossary.is_ordinary_word(w)}


def questions(conf, tracks, gloss, select, skip):
    """``({card index: pairs}, {card index: names})`` for the cards that have any.

    A name counts only when the cards on either side lack it too: the translation often puts it one line away.
    ``select`` is ``repair_reference.select_reference``; ``skip(card)`` is true for a card that is no speech or
    whose time cannot be trusted."""
    known = name_words(gloss)
    asked, absent = {}, {}
    for i, card in enumerate(conf):
        if skip(card):
            continue
        choice = select(tracks, card.get("source_start", card["start"]), card.get("source_end", card["end"]))
        if not choice:
            continue
        if found := pairs(card["text"], choice[1]):
            asked[i] = found
        around = " ".join(c["text"] for c in conf[max(0, i - 1) : i + 2])
        if names := absent_names(around, choice[1], known):
            absent[i] = names
    return asked, absent
