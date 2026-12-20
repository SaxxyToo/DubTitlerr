"""The cue-style guards: the delivered house style, enforced on every proposal.

The library's subtitles run a sentence across cues with no trailing period and a leading
dash, at most two lines, inside the card's character and cps ceiling. A model told to "fix
this line" happily ends the sentence, capitalises the continuation, flattens a tone marker
or splits an ellipsis -- each one individually reasonable and each one wrong for a cue that
is part of a larger sentence. These guards label that class instead of shipping it.

Each refusal returns its own reason string (``style:*``), which the repair summary counts,
so a run can say WHY a style change was refused rather than folding it into one bucket.
"""

import os
import re

from dubtitlerr.core import unresolved
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import reflow
from dubtitlerr.pipeline.guards.tokens import _words, fold_glyphs

LAYOUT_SLACK_CHARS = 2  # what an edit that only adds punctuation may add to a card that already breaks the profile


_CLITIC_SPLIT_AFTER = re.compile(r"(\w)'\s+(t|s|re|ve|ll|d|m)\b", re.IGNORECASE)


# ASR sometimes splits a clitic off its host ("don 't", "you 're"). The polarity check must
# read those as the joined word, or a plain re-spacing would look like a gain or drop of
# negation. Only clitic tails common in contractions are joined -- never general quotes.
_CLITIC_SPLIT_BEFORE = re.compile(r"(\w)\s+'(t|s|re|ve|ll|d|m)\b", re.IGNORECASE)


_CLOSERS = "\"')]}\u201d\u2019"


_ELLIPSIS = re.compile(r"\.{2,}|\u2026")


# ---- negation-polarity guard ---------------------------------------------------------
# A repair that adds or drops negation reverses the line's truth conditions, and no other
# guard can see it: 'It's futile.' -> 'It's not futile.' passed every check, measured over
# the saved 2026-11-27 CSM rounds (4 corruptions of this shape shipped across 14 model
# runs; every candidate refusal was hand-classified). The refusal is symmetric because the
# gate cannot tell an ASR drop being restored from a hallucinated 'not', and a refusal keeps
# the safe line: the original stands until a human or a later run settles it. Contraction
# expansions ("ain't" -> "not", "isn't" -> "is not") keep the polarity and pass, as does
# joining a spaced contraction ("don 't" -> "don't").
_NEGATION_WORDS = frozenset({"not", "no", "never", "nothing", "none", "nobody", "nowhere", "neither", "nor", "cannot"})


_SENTENCE_END = re.compile(r"[.!?]")


# ---- cue-flow style guards -------------------------------------------------------------
# The delivered house style runs a sentence across cues with NO trailing period and a
# lowercase continuation. A proposal can be well-formed and still break that: a period
# appended where the next cue continues the sentence, a capital added to a continuation, or
# the ASR's '?'/'!' flattened into a period. None of that needs semantic judgement -- the
# neighbouring cues are known at proposal time -- and each refusal carries its own label so
# the run report shows the class. Guards never fire on a genuine sentence end: the next cue
# starting a sentence is exactly the negative case.
STYLE_CONTINUATION_BREAK = "style:continuation-break"


STYLE_CONTINUATION_CAP = "style:continuation-cap"


STYLE_TONE_FLATTENED = "style:tone-flattened"


def _card_starts_sentence(prev_text):
    """The card's first word starts a sentence only when the previous card finished one (or there is no previous card, ``""``).
    ``None`` is 'no information': a lower-case start usually CONTINUES the previous card, so there is no card-initial leniency."""
    if prev_text is None:
        return False
    end = prev_text.rstrip(_CLOSERS + " \n")
    if not end:
        return True
    return end[-1] in ".!?" and not end.endswith(("..", "\u2026"))


def _ends_sentence(text):
    """Whether ``text`` (the end of a card, or the gap between two words) finishes a sentence: it holds a '.', '!' or '?' that is
    not part of an ellipsis ('...', '\u2026'). Closing quotes and brackets after the mark do not matter."""
    return bool(_SENTENCE_END.search(_ELLIPSIS.sub("", (text or "").rstrip(_CLOSERS + " \n"))))


def _lenient_case_change(old, new, sentence_start, single_names, entry_covered):
    """Whether turning the word ``old`` into ``new`` (equal ignoring case) is a case edit that cannot change meaning: the first
    letter of a sentence, the pronoun i -> I, ok -> OK, a single-word glossary entry that is not an ordinary word (luffy -> Luffy,
    not law -> Law), or a word that completes a whole multi-word glossary entry in sequence (devil fruit -> Devil Fruit, not a
    lone line -> Line). Anything else (us -> US, march -> March, turkey -> Turkey) can turn a common word into a name or a
    country, so it counts as a word change."""
    if old == new:
        return True
    if sentence_start and old[:1].islower() and new == old[:1].upper() + old[1:]:
        return True
    if old == "i" and new == "I":
        return True
    if old.lower() == "ok" and new == "OK":
        return True
    if entry_covered:
        return True
    # Fails closed without a word list: the bundled fallback is 228 words, so 'rain' would look like a name.
    return new in single_names and glossary.wordlist_status() != "missing" and not glossary.is_ordinary_word(new)


def _punct_only_added(old_gap, new_gap):
    """``new_gap`` (the non-word, non-space characters between two words) is ``old_gap`` plus added '.' and ',' only: the old
    characters survive in order, every extra is '.' or ',', and no ellipsis appears or grows."""
    if old_gap == new_gap:
        return True
    i = 0
    for ch in new_gap:
        if i < len(old_gap) and ch == old_gap[i]:
            i += 1
        elif ch not in ".,":
            return False
    return i == len(old_gap) and _gap_signature(old_gap) == _gap_signature(new_gap)


def _gap_signature(gap):
    return (sorted(len(m) for m in re.findall(r"\.{2,}", gap)), gap.count("\u2026"))


def _terminal_run(text):
    """The run of '.', '!', '?' and the ellipsis character that ends ``text`` (closing quotes, brackets and spaces ignored)."""
    t = (text or "").rstrip(_CLOSERS + " \n\t")
    end = len(t)
    while end and t[end - 1] in ".!?\u2026":
        end -= 1
    return t[end:]


def _first_letter(text):
    """The first LETTER of ``text``, skipping quotes, brackets, dashes and digits; ``""`` when it holds none."""
    for ch in text or "":
        if ch.isalpha():
            return ch
    return ""


def _continues_sentence(next_text):
    """The NEXT cue begins mid-sentence: its first letter is lowercase. An empty or missing next cue says nothing
    (``False``), so no refusal rests on a neighbour nobody supplied; a cue opening on a sentence mark is its own
    sentence whatever follows."""
    lead = (next_text or "").lstrip()
    if not lead or lead[:1] in ".!?":
        return False
    return _first_letter(lead).islower()


def _plain_period_added(orig, new):
    """``new`` finishes the card on a plain period where ``orig`` did not finish a sentence. An added '?', '!',
    ellipsis or comma is a different question (and never this guard's)."""
    return not _ends_sentence(orig) and _ends_sentence(new) and _terminal_run(new) == "."


def is_punct_case_only(orig, new, gloss=None, prev_text=None) -> bool:
    """``new`` differs from ``orig`` (exactly) but changes no word and only ADDS punctuation: the words are the same SEQUENCE
    (a reorder is a change), the punctuation between them differs only by added '.' and ',' (nothing removed, replaced or
    reordered: hyphens, apostrophes outside a word, brackets, quotes, '?', '!', musical notes and ellipses all count; an added
    ellipsis is not allowed), and each case change is on the lenient list (see _lenient_case_change; ``gloss`` supplies the
    glossary entries, ``prev_text`` the previous card for the card-initial capital). Anything else is not punctuation-only and
    meets the ordinary guards. unresolved.word_changes stays a multiset count for the dismissal rule."""
    if not new or new == (orig or ""):
        return False
    fold = lambda t: (t or "").replace("\u2019", "'")  # noqa: E731
    old_text, new_text = fold(orig), fold(new)
    old_words = list(unresolved._WORD.finditer(old_text))
    new_words = list(unresolved._WORD.finditer(new_text))
    if len(old_words) != len(new_words) or [m.group().lower() for m in old_words] != [m.group().lower() for m in new_words]:
        return False

    def gaps(text, words):
        edges = [0, *[x for m in words for x in (m.start(), m.end())], len(text)]
        return ["".join(text[edges[k] : edges[k + 1]].split()) for k in range(0, len(edges), 2)]

    if not all(_punct_only_added(o, n) for o, n in zip(gaps(old_text, old_words), gaps(new_text, new_words))):
        return False
    entries = [str(e) for e in list((gloss or {}).get("names") or []) + list((gloss or {}).get("phrases") or [])]
    single_names = {t[0] for e in entries if len(t := unresolved._WORD.findall(fold(e))) == 1}
    tokens = [m.group() for m in new_words]
    covered = set()
    for e in entries:
        parts = unresolved._WORD.findall(fold(e))
        for at in range(len(tokens) - len(parts) + 1):
            if len(parts) > 1 and tokens[at : at + len(parts)] == parts:
                covered.update(range(at, at + len(parts)))
    prev_end = None
    for k, (old, m) in enumerate(zip(old_words, new_words)):
        start = _card_starts_sentence(prev_text) if prev_end is None else _ends_sentence(new_text[prev_end : m.start()])
        if not _lenient_case_change(old.group(), m.group(), start, single_names, k in covered):
            return False
        prev_end = m.end()
    return True


def _accept_punct_case_only() -> bool:
    """REPAIR_ACCEPT_PUNCT_CASE_ONLY=1 (default off): see rejecting_guard. Read per call."""
    return os.environ.get("REPAIR_ACCEPT_PUNCT_CASE_ONLY") == "1"


def flips_negation(orig, new) -> bool:
    """True when ``new`` carries negation where ``orig`` does not, or vice versa (see rejecting_guard).

    A word carries negation by its "n't" tail (isn't, can't, ain't, won't...), by being one of
    ``_NEGATION_WORDS``, or by an ASR-split clitic that joins onto its host ("don 't" -> don't).
    """

    def has_negation(text):
        t = _CLITIC_SPLIT_BEFORE.sub(r"\1'\2", fold_glyphs(text or ""))
        t = _CLITIC_SPLIT_AFTER.sub(r"\1'\2", t)
        return any(w in _NEGATION_WORDS or w.endswith("n't") for w in _words(t))

    return has_negation(orig) != has_negation(new)


def terminal_punct_changed(orig, new) -> bool:
    """True when ``new`` changes the KIND of a line's terminal punctuation in a way that changes tone or meaning: it
    adds or removes a terminal '?' (question <-> statement, '!' <-> '?' included), or turns a trailing ellipsis ('...',
    '\u2026') into '.' or '!' or the reverse ('Damn...' -> 'Damn!'). Comma <-> period, '.' <-> '!' and '?!' -> '?' are
    style and pass. Only the END of the line counts. Measured on real accepted repairs this class is about 5 of the 7
    harmful punctuation changes in a hand-judged 40."""
    a, b = _terminal_run(orig), _terminal_run(new)
    if ("?" in a) != ("?" in b):
        return True
    ell = lambda r: ".." in r or "\u2026" in r  # noqa: E731
    return ell(a) != ell(b) and bool(a) and bool(b)


def _guard_terminal_punct() -> bool:
    """REPAIR_GUARD_TERMINAL_PUNCT=1 (default off): see terminal_punct_changed. Read per call."""
    return os.environ.get("REPAIR_GUARD_TERMINAL_PUNCT") == "1"


def _guard_negation() -> bool:
    """REPAIR_GUARD_NEGATION (default on): the negation-polarity guard. ``0`` turns it off. Read per call."""
    return os.environ.get("REPAIR_GUARD_NEGATION", "1") != "0"


def _guard_cue_style() -> bool:
    """REPAIR_GUARD_CUE_STYLE (default on): the three cue-flow style guards. ``0`` turns all of them off. Read per call."""
    return os.environ.get("REPAIR_GUARD_CUE_STYLE", "1") != "0"


def _tone_flattened(orig, new):
    """The ASR's own tone mark -- '!' or '?' -- replaced by a plain period. That mark is evidence about how the
    line was said, so a proposal that turns it into a statement drops something the audio carried."""
    return ("!" in _terminal_run(orig) or "?" in _terminal_run(orig)) and _terminal_run(new) == "."


def _continuation_break(orig, new, next_text):
    """A sentence-ending period added where the next cue continues the same sentence (lowercase first letter)."""
    return _plain_period_added(orig, new) and _continues_sentence(next_text)


def _continuation_cap(orig, new, prev_text, gloss):
    """A Title-case capital added to the card's FIRST word where the previous cue does not finish a sentence -- the
    'hawks' -> 'Hawks' continuation cap. Only the card-initial word: mid-card capitals are ordinary English
    capitalisation ('American', 'I', 'OK') and cannot be told from a style cap without judgement.

    A listed glossary name is the fix, not a cap (``glossary.correct`` would snap it anyway), and an all-caps
    token ('OK', 'TV') is not this case. The word-list test fails OPEN: if the list cannot be read the guard does
    not fire, because without it no word can be told from a name."""
    if prev_text is None or _card_starts_sentence(prev_text):
        return False  # unknown, or a genuine sentence start: a capital there is correct
    old_words, new_words = (orig or "").split(), (new or "").split()
    if not old_words or not new_words:
        return False
    m_old, m_new = unresolved._WORD.search(old_words[0]), unresolved._WORD.search(new_words[0])
    if not m_old or not m_new:
        return False
    word_old, word_new = m_old.group(), m_new.group()
    title_case = word_new[:1].isupper() and word_new[1:].islower() and word_new.lower() == word_old.lower()
    if not (word_old[:1].islower() and title_case):
        return False  # the first word was rewritten, or the capital is not a re-casing of it
    core = word_new.lower()
    known = {str(n).lower() for n in (gloss.get("names") or [])}
    known |= {str(v).lower() for v in (gloss.get("token_fixes") or {}).values()}
    if core in known:
        return False
    return glossary.wordlist_status() != "missing" and glossary.is_ordinary_word(word_new)


def _no_new_layout_fault(new, dur, orig):
    """``new`` can be shown wherever it breaks no profile rule, or, on a card ``orig`` already broke, breaks no kind of rule that
    ``orig`` did not and grows no dimension (lines, longest line, characters) by more than LAYOUT_SLACK_CHARS characters.
    Reading speed is not judged (#408). fits_card's per-dimension comparison with a small allowance for added punctuation,
    so an already-bad card cannot get much worse."""
    wrapped = reflow.wrap_balance((new or "").replace("\n", " "))
    after_faults = set(reflow.display_faults(wrapped, dur))
    if not after_faults:
        return True
    original = reflow.wrap_balance((orig or "").replace("\n", " "))
    if not after_faults <= set(reflow.display_faults(original, dur)):
        return False
    before, after = reflow.layout_metrics(original, dur)[:3], reflow.layout_metrics(wrapped, dur)[:3]
    slack = (0, LAYOUT_SLACK_CHARS, LAYOUT_SLACK_CHARS)  # reading speed is not judged (#408)
    return all(a <= b + s + reflow.EPS for a, b, s in zip(after, before, slack))
