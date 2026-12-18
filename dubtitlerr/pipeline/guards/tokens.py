"""The token layer every repair guard compares through.

Pure functions, no I/O, no state: fold typographic glyphs, split a line into words, count and
match content words, and the name-token helpers the name guards build on. The guards in
``content``, ``names`` and ``style`` all read through these, which is why they live in one leaf
module rather than beside any one guard family.

``_GLYPH_FOLD`` matters more than it looks: a proposal that only swaps a curly apostrophe for an
ASCII one renders identically, so it must not count as a repair. Every no-op and word-level
comparison here folds through it first.
"""

import re

from dubtitlerr.glossary import glossary

# Typographic glyphs a model swaps for their ASCII twins without changing a word. A proposal
# that differs from the source ONLY here is churn, not a repair: the rendered subtitle is the
# same text, so it must not count as one. On the 2026-11-23 CSM bake-off's saved per-line results
# 6 of 1041 shipped repairs were exactly this (all ministral-3-8b); the report's larger
# "apostrophe churn" shares are surface-only edits as a group (punctuation and case included),
# which this check deliberately does NOT refuse -- adding a period or a capital is a real repair.
_GLYPH_FOLD = str.maketrans(
    {
        "\u2018": "'",  # left single quotation mark
        "\u2019": "'",  # right single quotation mark (the usual curly apostrophe)
        "\u201b": "'",  # single high-reversed-9 quotation mark
        "\u02bc": "'",  # modifier letter apostrophe
        "\uff07": "'",  # fullwidth apostrophe
        "`": "'",  # backtick used as an apostrophe
        "\u201c": '"',  # left double quotation mark
        "\u201d": '"',  # right double quotation mark
        "\u201e": '"',  # double low-9 quotation mark
        "\u201f": '"',  # double high-reversed-9 quotation mark
    }
)

_WORD = re.compile(r"[a-z']+")

MIN_CONTENT_DROP = 3  # letters; below this a token must be a dictionary word to count at all

# Interjections are what ASR sprinkles ONTO a line; deleting one is a cleanup, not a meaning
# change, whatever the word list says about it.
_FILLERS = frozenset({"oh", "ah", "uh", "um", "hm", "mm", "eh", "huh", "hey", "wow"})

# The words whose deletion leaves a line's proposition intact: the grammatical joints a rewrite
# may shed. Deliberately NARROWER than reftracks.STOPWORDS, which is tuned for audio overlap and
# counts intensifiers, adverbs, negation and quantifiers as stopwords -- dropping those IS the
# meaning change this guard exists to catch ('Her face is so priceless.' -> 'Her face is
# priceless.', 'I'll keep that one in mind for you, too.' -> '...in mind.').
_DROP_SAFE = frozenset(
    """a an the and or but if of to in on at for with from by as is are was were be been being
    it its this these those i you he she they we me him her them us my your his their our
    that what who how why when where than can could will would should may might
    must do does did have has had""".split()
)


def fold_glyphs(text):
    """``text`` with typographic apostrophes and quotes folded to their ASCII twins ("You\u2019re" -> "You're").

    The one normalisation the no-op check and the word-level guards below compare through:
    these swaps render identically, so a proposal that only performs them is not an edit."""
    return (text or "").translate(_GLYPH_FOLD)


def _words(s):
    return _WORD.findall(fold_glyphs(s).lower())


def _letters(word):
    """The letters of a word, apostrophes/hyphens dropped, so 'that's' and 'thats' compare equal."""
    return re.sub(r"[^a-z]", "", (word or "").lower())


def _absorbed(word, new_words, orig_words=()):
    """True when ``word`` vanished into words that remain: a respelling or apostrophe restore ("thats" -> "that's"), a
    fragment of a joined word ("shoun" + "en" -> "shounen", "Infrast ructure" -> "Infrastructures"), or a word
    re-spaced into several ("Grandline" -> "Grand Line"). Those are the split/join repairs this stage exists to make,
    so they are not the drop the guard refuses.

    A substring is only absorption when the word containing it is NEW (``orig_words`` did not have it): a deleted
    "son" is not excused by a "person" that was already on the line, which is the coincidence that used to hide a
    one-for-one content deletion."""
    core = _letters(word)
    if not core:
        return True
    orig_letters = {_letters(w) for w in orig_words}
    for w in new_words:
        letters = _letters(w)
        if letters == core or (core in letters and letters not in orig_letters):  # restore, or joined into a new word
            return True
    for i in range(len(new_words)):
        joined = ""
        for w in new_words[i : i + 3]:
            joined += _letters(w)
            if joined == core:
                return True
            if len(joined) > len(core):
                break
    return False


def _word_tokens(tokens):
    """The tokens that are words rather than fragments: 2+ letters, and below ``MIN_CONTENT_DROP`` the word list must know
    it ('th' in 'th warted' and the 's' in 'wrong s' are fragments, 'so' and 'go' are words)."""
    out = []
    for word in tokens:
        letters = _letters(word)
        if len(letters) < 2 or (len(letters) < MIN_CONTENT_DROP and not glossary.is_ordinary_word(word)):
            continue
        out.append(word)
    return out


def _content_tokens(tokens, ref_letters=()):
    """The tokens that carry content: a word (``_word_tokens``) that is not a function word or interjection, and (when
    ``ref_letters`` is given) not attested by the reference."""
    return [
        w
        for w in _word_tokens(tokens)
        if _letters(w) not in _DROP_SAFE and _letters(w) not in _FILLERS and _letters(w) not in ref_letters
    ]


def _proper_cores(text):
    """Capitalised, non-English, glossary-shaped bare cores -- the tokens both name guards
    reason about. Shared so the two cannot drift apart on what counts as a proper noun."""
    out = []
    for tok in (text or "").split():
        m = glossary._TOKEN_RE.match(tok)
        if not m:
            continue
        core = m.group(2)
        if core[:1].isupper() and len(core) >= glossary.MIN_FUZZY_LEN and not glossary.is_english(core):
            out.append(core)
    return out


def _core_tokens(text):
    """The lower-cased bare cores (glossary._TOKEN_RE strips surrounding punctuation) of ``text``'s whitespace tokens."""
    return [m.group(2).lower() for m in (glossary._TOKEN_RE.match(t) for t in (text or "").split()) if m]


def _phrase_tokens_in(text, phrases):
    """The component tokens of every listed multi-word phrase that appears WHOLE (contiguous, case-insensitive) in ``text``.
    A listed phrase vouches for its own words only where it is present as a phrase: 'Decken' alone, or 'Van Decken', is not
    vouched by 'Van der Decken'. This is how a long form that verify wrote into `phrases` (not `names`) is recognised."""
    toks, out = _core_tokens(text), set()
    for phrase in phrases:
        p = _core_tokens(phrase)
        if len(p) > 1 and any(toks[i : i + len(p)] == p for i in range(len(toks) - len(p) + 1)):
            out.update(p)
    return out


def _name_tokens(text):
    """Lower-cased bare cores of the tokens of ``text`` (punctuation stripped, as the name guards compare them)."""
    cores = [m.group(2).lower() for m in (glossary._TOKEN_RE.match(t) for t in (text or "").split()) if m]
    # a possessive is the same name: "Momonosuke's" -> "momonosuke"
    return [re.sub(r"(?:['\u2019]s|['\u2019])$", "", c) or c for c in cores]
