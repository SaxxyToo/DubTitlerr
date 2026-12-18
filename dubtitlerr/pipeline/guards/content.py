"""The content guards: does a proposal keep, lose or invent MEANING?

Every function here answers one question about a (source, proposal, reference) triple and returns
a verdict, never raising: a dropped content word, a replacement that loses the line, borrowed
phrasing from the reference, a card that cannot be displayed legally. The chain that orders them
lives in ``chain``.
"""

import re

from dubtitlerr.pipeline import reflow
from dubtitlerr.pipeline.guards.tokens import (
    _absorbed,
    _content_tokens,
    _letters,
    _words,
    fold_glyphs,
)

# A model that answers with unrelated text -- an instruction fragment, boilerplate -- has not
# repaired the line, it has REPLACED it. ``dropped_content_words`` above cannot see this: it
# fires only when the drops OUTNUMBER the gains, and a replacement gains as many words as it
# loses. Measured 2026-11-24 on the round-4 replay (Chainsaw Man S01, 406 anchored lines):
# SmolLM-FT-CoEdIT (135M, the only llama.cpp-viable CoEdIT fine-tune) answered the literal
# prompt fragment "Return ONLY the corrected line - no quotes, no notes, no rule text." on
# nearly every line, discarded all nine of a line's content words, gained nine of its own, and
# the gate admitted every one -- the cleanest-looking profile in the whole round (0 glyph,
# 7 borrows) until the rows were read.
#
# So the question is what SURVIVES. A repair keeps most of its line -- a one-for-one
# substitution, a name fix, a split/join (the substitution and respelling cases pinned in
# tests/test_repair_gate_churn.py) -- and only a replacement loses nearly all of it. This is
# deliberately not a general similarity score: the count is over the ORIGINAL's content words,
# and a line needs REPLACED_MIN_WORDS of them before the guard can fire at all, which is what
# keeps 'What you ain't' -> 'What aren't you?' (one content word, substituted) out of scope.
# REPLACED_MIN_WORDS was 3, and that was one short. The round-5 OpenRouter sweep (2026-11-25)
# caught a model answering the single string 'Thinking Process:' on line after line; every one of
# its 76 admitted rows replaced a SHORT line -- `Where's the exit?` (2 content words), `Here's an
# idea.` (2) -- below the floor, so the guard could not fire and the gate took all 76. At 2 those
# fire and the pinned substitution cases still do not: `What you ain't` -> `What aren't you?` and
# `What's that?` each carry ONE content word. MIN_LOST is what keeps a two-word line safe in the
# other direction -- both of its content words must go before this fires at all.
REPLACED_MIN_WORDS = 2  # a replacement loses REPLACED_MIN_LOST words, so the line must carry at least two

REPLACED_MIN_LOST = 2  # one lost word is a substitution or a rename, not a replacement

REPLACED_FRACTION = 0.8  # ...and what a replacement loses is nearly ALL of the line's content

# A line built from ONE word repeated ('Woah, woah, woah, woah!') has no proposition to lose, and
# the commonest reply to it is the same interjection respelled ('Whoa, whoa, whoa, whoa!' -- seven
# models in the same replay, every one a real if trivial spelling fix). Refusing that would be a
# false positive, so such a line is out of scope for this guard; every other guard still applies.
REPLACED_MIN_DISTINCT = 2


def borrowed_from_ref(orig, new, ref):
    """Words the repair ADDED that are present in the fansub reference.

    These are the signature of the model treating the reference as the answer rather than
    as a disambiguation aid. Words already in the ASR line don't count (keeping them isn't
    borrowing), and invented words absent from the reference don't either — that is
    hallucination, a different failure with its own guards."""
    had, have, in_ref = set(_words(orig)), _words(new), set(_words(ref))
    return [w for w in have if w not in had and w in in_ref]


def borrowed_phrase_from_ref(orig, new, ref):
    """The first run of added words the reference carries as the same consecutive run, or [].

    ``borrowed_from_ref`` counts added words wherever they sit, and three of them trips
    ``MAX_REF_BORROW``. A shorter borrow slips under that: ``It's not like I was asking to``
    completed to ``It's not like I was asking to be rich`` imports a two-word TAIL from the
    fansub, and the reference is still being used as the answer. So a two-word run counts when it
    completes the line at either end (the model wrote the rest of the fansub's sentence), and a
    run of three or more counts wherever it sits (a lifted clause). A two-word lift in the middle
    of a line is deliberately not refused: ``gonna`` -> ``going to``, ``ain't`` -> ``I'm not`` and
    other ordinary rewordings also match common bigrams in the reference, and refusing those
    would refuse real repairs. Only words ABSENT from ``orig`` can form a run."""
    if not ref:
        return []
    ref_words = _words(ref)
    had = set(_words(orig))
    new_words = _words(new)
    new_set = set(new_words)
    gone = [w for w in _words(orig) if w not in new_set]
    for length in (3, 2):
        if len(ref_words) < length:
            continue
        phrases = {tuple(ref_words[i : i + length]) for i in range(len(ref_words) - length + 1)}
        for i in range(len(new_words) - length + 1):
            run = new_words[i : i + length]
            if any(w in had for w in run) or tuple(run) not in phrases:
                continue
            if length >= 3 or i == 0 or i + length == len(new_words):
                # A contraction expanded at the edge ("We've" -> "We have") reproduces the
                # reference's own phrasing without copying anything new.
                if length == 2 and any(_letters(g).startswith(_letters(run[0])) for g in gone if _letters(g)):
                    continue
                return list(run)
    return []


def dropped_content_words(orig, new, ref):
    """The CONTENT words ``new`` loses from ``orig`` when the proposal sheds more content than it gains.

    A repair that deletes a clause changes what the line says, and neither the length band nor the card fit can see it:
    ``Let's take turns guarding Arai and Kobeni.`` -> ``Let's guard Arai and Kobeni.`` is a 0.67 ratio and shipped
    before this guard. The comparison is a multiset difference in both directions, filtered by ``_content_tokens``:
    function words and interjections do not count, a short ASR fragment the word list does not know does not count, and
    a word the reference carries is left alone (it attests the word, so the model is judging the audio). A drop
    compensated by a word GAINED elsewhere is a substitution and is not refused -- that is what keeps
    ``What you ain't`` -> ``What aren't you?`` and a contraction expansion (``It'd`` -> ``It would``) shipping,
    alongside the split/join fixes ``_absorbed`` covers. A gain that is merely the HEAD of a dropped word
    (``drunker`` -> ``drunk``) is a truncation, not a compensation, and does not excuse the drop."""
    import collections

    src, dst = _words(orig), _words(new)
    remaining = collections.Counter(dst)
    gone = []
    for word in src:
        if remaining[word]:
            remaining[word] -= 1
        else:
            gone.append(word)
    remaining = collections.Counter(src)
    gained = []
    for word in dst:
        if remaining[word]:
            remaining[word] -= 1
        else:
            gained.append(word)
    ref_letters = {_letters(w) for w in _words(ref)}
    dropped = [w for w in _content_tokens(gone, ref_letters) if not _absorbed(w, dst, src)]
    gained = [w for w in gained if len(_letters(w)) >= 2]  # any word-shaped gain compensates, function word or not
    # ...but a TRUNCATION is not a compensation. ``drunker`` -> ``drunk`` sheds the ending and hands
    # a head of the same word back: what returns is not a substitute for what left, so the drop
    # stands. Three shapes stay out of scope: a one-letter colloquial clipping (``coming`` ->
    # ``comin'``), a contraction's stem riding its own expansion (``we've`` -> ``we`` in
    # ``We've`` -> ``We have``, a pinned wanted fix), and a capitalised source word (``Poway`` ->
    # ``Pow`` is the name-correction shape the 2026-11-24 replay promised content_drop would not
    # over-match -- see Reference.md). Only two or more letters vanishing from a plain, lowercase
    # word fire. Measured on the 2026-11-26 hand-judge of the r6 replay (CSM S01, 406 anchored
    # lines): `But I'll do it when I'm drunker.` -> `... drunk` was the one live truncation that
    # sailed through here; the same judge's mid-word cut (`...nerves, Tayo!` -> `...nerves, T`) was
    # already refused by the fragment filter above.
    capitalised = {t.lower() for t in re.findall(r"[A-Za-z']+", fold_glyphs(orig)) if t[:1].isupper()}
    gone_bases = {(_letters(w), "'" in w, w in capitalised) for w in gone if len(_letters(w)) >= 3}

    def _reaped_as_head(word):
        letters = _letters(word)
        return any(
            base.startswith(letters) and len(base) - len(letters) >= 2 and not had_apostrophe and not was_capitalised
            for base, had_apostrophe, was_capitalised in gone_bases
        )

    gained = [w for w in gained if not _reaped_as_head(w)]
    if len(dropped) > len(gained):
        return dropped
    return []


def kept_content_words(orig, new):
    """The original's content words that survive in ``new``, as a multiset -- so a duplicate collapse
    (``You've You've``) counts as one lost word rather than two kept ones.

    A word survives on its own spelling, or absorbed into the word it was joined into
    (``th warted`` -> ``warted``, ``shoun en`` -> ``shounen``, ``thats`` -> ``that's``) -- the
    split/join repairs this stage exists to make. ``_absorbed`` is the same test
    ``dropped_content_words`` uses, so the two guards cannot drift apart on what "kept" means.
    """
    import collections

    orig_words = _words(orig)
    content = collections.Counter(_content_tokens(orig_words))
    new_words = _words(new)
    have = collections.Counter(new_words)
    kept = collections.Counter()
    for word, count in content.items():
        kept[word] = min(count, have[word])
        # The absorbed fallback is for a word that did NOT survive as a whole word at all -- the
        # fragments of 'th warted' -> 'thwarted'. It must not top up a word that survived SOME of
        # its occurrences: 'You've You've' -> 'You've' has one of the pair gone, not both kept.
        if not have[word] and _absorbed(word, new_words, orig_words):
            kept[word] = count
    return kept


def replaced_line(orig, new):
    """True when ``new`` discards the line instead of repairing it: it loses at least
    ``REPLACED_MIN_LOST`` of the original's content words having kept less than
    ``1 - REPLACED_FRACTION`` of them.

    A line carrying fewer than ``REPLACED_MIN_WORDS`` content words -- or fewer than
    ``REPLACED_MIN_DISTINCT`` distinct ones -- cannot be judged this way and is never refused here,
    and neither is a fully dub-vouched proposal (its added words are attested by the audio's own
    transcript -- the same exemption ``ref_borrow`` takes)."""
    content = _content_tokens(_words(orig))
    if len(content) < REPLACED_MIN_WORDS or len(set(content)) < REPLACED_MIN_DISTINCT:
        return False
    lost = len(content) - sum(kept_content_words(orig, new).values())
    return lost >= REPLACED_MIN_LOST and lost / len(content) >= REPLACED_FRACTION


def fits_card(text, dur, orig=None):
    """Whether ``text`` can be DISPLAYED legally on a card lasting ``dur`` seconds (C4).

    Validates the candidate as it will actually be written: through the same
    ``reflow.wrap_balance`` + flatten normalisation generate.py uses, so the thing checked
    is the thing shipped. Per line, not total only -- a total-char check passes text that
    is visually invalid (an 85-char card wraps to two legal 42-char lines but is one
    character over the card ceiling; a 49-char card whose word boundaries fall badly wraps
    to a 44-char line), and that blind spot is exactly how the library-wide wrapping defect
    survived. Line lengths are integer character counts, so only cps needs EPS."""
    wrapped = reflow.wrap_balance((text or "").replace("\n", " "))
    if not reflow.layout_faults(wrapped, dur):
        return True
    if orig is None:
        return False
    # The card ALREADY breaks the profile -- ~28% of cards are over cps, and A2
    # deliberately does not retime for cps. Refusing every repair on those would refuse
    # to fix `Zorro`->`Zoro` on a dense line, which is the exact case repair exists to
    # serve. Accept a repair that worsens NO dimension; reject one that worsens any.
    before = reflow.layout_metrics(reflow.wrap_balance((orig or "").replace("\n", " ")), dur)
    after = reflow.layout_metrics(wrapped, dur)
    return all(a <= b + reflow.EPS for a, b in zip(after, before))
