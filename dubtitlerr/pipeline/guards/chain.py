"""The guard chain: ``rejecting_guard`` asks every question in order, ``accept_repair`` ships.

This is the one module that knows about all four guard families, which is why it sits above
them rather than inside any of them. The ORDER is the policy: a cheap, certain refusal runs
before an expensive judgement, and a length-band check runs before a semantic one so a
truncated reply never reaches a guard that would explain it as a meaning change.

Adding a guard means adding it here, with its reason string, or it never runs.
"""

import os
import re

from dubtitlerr.core import reftracks
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline.guards.content import (
    borrowed_from_ref,
    borrowed_phrase_from_ref,
    dropped_content_words,
    fits_card,
    replaced_line,
)
from dubtitlerr.pipeline.guards.names import (
    _keep_name_parts,
    changes_name_parts,
    dub_name_exemption,
    dub_vouches,
    invents_name,
    substitutes_a_vouched_name,
)
from dubtitlerr.pipeline.guards.style import (
    STYLE_CONTINUATION_BREAK,
    STYLE_CONTINUATION_CAP,
    STYLE_TONE_FLATTENED,
    _accept_punct_case_only,
    _continuation_break,
    _continuation_cap,
    _guard_cue_style,
    _guard_negation,
    _guard_terminal_punct,
    _no_new_layout_fault,
    _tone_flattened,
    flips_negation,
    is_punct_case_only,
    terminal_punct_changed,
)
from dubtitlerr.pipeline.guards.tokens import fold_glyphs

LEN_RATIO_MIN = float(os.environ.get("LEN_RATIO_MIN", "0.6"))


LEN_RATIO_MAX = float(os.environ.get("LEN_RATIO_MAX", "1.5"))


DUB_VOUCHED_MAX_RATIO = float(os.environ.get("REPAIR_GATE_DUB_VOUCHED_MAX_RATIO", "3.0"))


MAX_REF_BORROW = int(os.environ.get("MAX_REF_BORROW", "3"))

_TAIL_WORD = re.compile(r"[A-Za-z0-9']+")
_TAIL_END = ".!?\u2026\"'\u201d\u2019"


def truncates_tail(orig, new):
    """True when ``new`` keeps only a PREFIX of ``orig``'s words on a line that does not end a sentence.

    A card that stops mid-sentence is continued by the next card, so the words the proposal drops
    are spoken dialogue, not clutter: 'He died. I' -> 'He died.' loses a line the viewer hears.
    A REPLACED final word ('get in lines' -> 'Get in line.') is a repair and does not match, and a
    line that already ends a sentence has no dangling tail to protect.

    Measured on shipped subtitles (CSM S01, 610 admits): 3 were exactly this shape, and the
    role=dub path let them through because content_drop is switched off there by design. An
    earlier draft of this note cited the Blue Eye Samurai sample instead; that run was
    withdrawn (the show is English-original and should carry no dubtitles at all), so the
    lines it counted were not dialogue.
    """
    o, n = str(orig or "").rstrip(), str(new or "").rstrip()
    if not o or not n or o[-1] in _TAIL_END:
        return False
    ow = [w.lower() for w in _TAIL_WORD.findall(o.replace("\u2019", "'"))]
    nw = [w.lower() for w in _TAIL_WORD.findall(n.replace("\u2019", "'"))]
    return bool(nw) and 0 < len(nw) < len(ow) and ow[: len(nw)] == nw


_EDIT_WORD = re.compile(r"[a-z0-9']+")
_CONTRACTIONS = (
    (re.compile(r"n't\b"), " not"),
    (re.compile(r"'re\b"), " are"),
    (re.compile(r"'ve\b"), " have"),
    (re.compile(r"'ll\b"), " will"),
    (re.compile(r"'m\b"), " am"),
    (re.compile(r"'d\b"), " would"),
    (re.compile(r"'s\b"), " is"),
)


def _edit_words(text, expand=False):
    t = fold_glyphs(str(text or "")).lower()
    if expand:
        for pat, rep in _CONTRACTIONS:
            t = pat.sub(rep, t)
    return _EDIT_WORD.findall(t)


def _deleted_words(short, long):
    """The words of ``long`` that ``short`` drops, as indexes into ``long``, when ``short`` is
    ``long`` with words removed (a pure deletion); None otherwise. Greedy left-to-right match."""
    gone, j = [], 0
    for i, w in enumerate(long):
        if j < len(short) and short[j] == w:
            j += 1
        else:
            gone.append(i)
    return gone if j == len(short) else None


# Real words that are often a prefix of the next word ("we were", "I imagine", "an answer"):
# deleting one is a rewrite, not debris removal. Short words only; 3+ letters use the wordlist.
_SHORT_WORDS = frozenset("a i an as at be by do go he if in is it me my no of on or so to up us we".split())
# Vowelless abbreviations that are words in a subtitle (the scorer counts them).
_ABBREVIATIONS = frozenset(("mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs", "tv", "pc"))


def _asr_debris(words, i):
    """``words[i]`` is a repeat of a neighbour ('you've you've') or a broken-off start of the next
    word ('th warted', 'gi give'): ASR debris whose removal is the repetition filter's job, not a rewrite.

    Not debris: a digit or a vowelless abbreviation ('3', 'Mr'), and a real word that merely
    starts the next one ('we were', 'he heard', 'I imagine')."""
    w = words[i]
    prev = words[i - 1] if i > 0 else None
    nxt = words[i + 1] if i + 1 < len(words) else None
    if w in (prev, nxt):
        return True  # a repeat
    if not re.search(r"[aeiouy]", w):
        return w.isalpha() and w not in _ABBREVIATIONS  # a vowelless fragment ('th', 'hm')
    if w in _SHORT_WORDS or (len(w) >= 3 and glossary.is_english(w)):
        return False
    return nxt is not None and len(w) < len(nxt) and nxt.startswith(w)


def _glossary_words(gloss):
    if not gloss:
        return set()
    out = set()
    for entry in (gloss.get("names") or []) + (gloss.get("phrases") or []) + list((gloss.get("token_fixes") or {}).values()):
        out.update(_edit_words(entry))
    return out


def unsupported_edit(orig, new, ref, gloss=None):
    """True when ``new`` is the model's own deletion or addition, with nothing behind it.

    The repair classes (tools/repair_standings.py): a proposal that changes only glyphs or
    contractions, or adds a word the reference carries ('borrow'), is attested by something. The
    rest ('edit') is the model's own rewrite. On the 212 tuning episodes (#293) the edit class was
    net harmful, and two shapes inside it carried most of the harm: a pure deletion (``new`` is
    ``orig`` with words removed) and a line that gains words. Reverting just those two removed
    65 net word errors; same-length substitutions were left alone, because reverting them would
    lose about as many fixes as they avoid.

    Three things still count as support, so this guard does not undo decisions made elsewhere:
    an added word from the show's glossary (a name the glossary vouches for), a re-spacing
    (same letters, different word breaks: 'Vanderdecken' -> 'Van der Decken'), and a deletion
    of ASR debris only -- a repeated word or a broken-off start of the next one.
    """
    o, n = _edit_words(orig), _edit_words(new)
    if not o or not n or o == n:
        return False
    if _edit_words(orig, expand=True) == _edit_words(new, expand=True):
        return False  # a contraction written out or folded up: "contra", not an edit
    if "".join(o) == "".join(n):
        return False  # re-spaced, not rewritten
    had = set(o)
    attested = set(_edit_words(ref)) | _glossary_words(gloss)
    if any(w in attested for w in n if w not in had):
        return False  # "borrow": an added word is attested by the reference or the glossary
    if len(n) < len(o):
        gone = _deleted_words(n, o)
        return gone is not None and not all(_asr_debris(o, i) for i in gone)
    return len(n) > len(o)  # grew with nothing behind the added words


def rejecting_guard(orig, new, ref, dur, gloss, punct_case_ok=None, prev_text=None, ref_role=None, next_text=None):
    """The name of the FIRST guard that refuses ``new`` for ``orig``, or None when accept_repair admits it. accept_repair is
    exactly ``rejecting_guard(...) is None``; the name is what the review queue records (key 'guard') so a human, and later
    measurements, can tell why a proposal was refused:

        empty, unchanged, style:continuation-cap, terminal_punct, style:continuation-break,
        style:tone-flattened, negation_flip, invents_name, name_part, vouched_name, length_ratio,
        fits_card, tail_truncated, content_drop, replaced, ref_borrow, unsupported_edit

    ``unchanged`` ignores typographic glyph swaps: a proposal equal to the source after
    folding curly/straight quotes and apostrophes is not an edit (see ``fold_glyphs``).

    The three ``style:`` labels are the cue-flow style guards (``REPAIR_GUARD_CUE_STYLE``,
    default on; ``0`` turns them off). They refuse a proposal that looks well-formed but breaks
    the delivered house style, which runs a sentence across cues with no trailing period and a
    lowercase continuation:

    - ``style:continuation-cap``: a Title-case capital added to the card's first word while
      ``prev_text`` does not finish a sentence ('hawks' -> 'Hawks' at a continuation). A listed
      glossary name and an all-caps token are not caps; without a readable word list it does
      not fire.
    - ``style:continuation-break``: a plain period added at the card's end while the NEXT cue
      (``next_text``) continues the same sentence, i.e. starts lowercase.
    - ``style:tone-flattened``: the ASR's terminal '!' or '?' replaced by a plain period.

    A genuine sentence end is the negative case and passes: ``prev_text`` ending a sentence
    makes the capital correct, and ``next_text`` starting a sentence (upper case) makes the
    period correct. An empty/absent neighbour is no information and never causes a refusal.

    ``negation_flip`` refuses a proposal that gains or loses negation -- the line's truth
    conditions reversed, which no other mechanical check can see ('It's futile.' -> 'It's not
    futile.'). Symmetric on purpose: the gate cannot tell an ASR drop being restored from a
    hallucinated 'not', and a refusal keeps the safe line. It fires whatever ``ref_role`` says,
    like ``terminal_punct``: a polarity change is not something a reference attests.
    Contraction expansions and spaced contractions keep the polarity and pass (see
    ``flips_negation``); ``REPAIR_GUARD_NEGATION`` (default on; ``0`` turns it off).

    ``content_drop`` refuses a proposal that deletes a content word the reference does not
    carry (see ``dropped_content_words``); it is not applied when ``ref_role='dub'``, where
    the reference is the audio's own transcript and a word absent from it is likelier ASR
    noise. ``replaced`` refuses a proposal that discards nearly all of the line's content
    words whether or not it gains as many of its own -- the prompt-fragment/boilerplate case
    that ``content_drop``'s drop-versus-gain count lets through (see ``replaced_line``).
    ``ref_borrow`` also fires on a short contiguous phrase lifted from the reference
    (see ``borrowed_phrase_from_ref``), which used to slip under MAX_REF_BORROW.

    ``unsupported_edit`` refuses a rewrite that takes no word from the reference and either
    only deletes words or makes the line longer (see ``unsupported_edit``, #293). Same-length
    substitutions, contraction changes, re-spacings, ASR-debris deletions and anything that adds
    a reference or glossary word pass. It runs after ``negation_flip``, so every more specific
    refusal keeps its label.

    ``punct_case_ok`` (default: REPAIR_ACCEPT_PUNCT_CASE_ONLY=1) gives a proposal that changes only case and punctuation two
    allowances: it is not "unchanged" when the case differs (only for case changes that cannot change meaning: a sentence start,
    i -> I, ok -> OK, a glossary spelling), and fits_card is replaced by "no NEW kind of layout fault and at most +2 characters".
    The relaxed path is for punctuation ADDITIONS only ('.' and ',' added, see is_punct_case_only). NOTE the ordinary gate never
    judges punctuation for MEANING: 'Let's eat, Grandma' -> 'Let's eat Grandma', a moved comma or '?' -> '.'
    all pass, with the flag off as well as on; that is why the flag stays off unless a human audits a sample. Measured
    on a real queue, 7 of 100 rejected proposals changed no word, and fits_card refuses an edit that makes an already over-cps
    card worse in ANY dimension, so one added period on a dense card was refused. Every other guard still applies.

    ``ref_role='dub'`` (R3) switches the reference from "a different translation" to "a transcript of this audio". A proposal
    whose every ADDED word appears in that card's dub-caption window is all-vouched: ref_borrow stops counting against it (the
    same words are now attestation) and the upper length band is replaced by DUB_VOUCHED_MAX_RATIO. Every other guard --
    including fits_card, terminal_punct, name_part and vouched_name -- still applies, and a gained proper-noun core present in
    the dub window is exempt from invents_name. Any added word the window does NOT carry falls back to the classic gates
    unchanged. ``translation`` and None keep the classic gates exactly; REPAIR_GATE_DUB_VOUCHED=0 restores them everywhere.
    """
    if not new:
        return "empty"
    if fold_glyphs(new) == fold_glyphs(orig):
        return "unchanged"  # a curly<->straight quote swap is not an edit: the rendered text is identical
    if punct_case_ok is None:
        punct_case_ok = _accept_punct_case_only()
    special = punct_case_ok and is_punct_case_only(orig, new, gloss, prev_text)
    if _guard_cue_style() and _continuation_cap(orig, new, prev_text, gloss):
        return STYLE_CONTINUATION_CAP  # a capital at a continuation: a case-only edit, so this runs before "unchanged"
    if new.lower() == (orig or "").lower() and not special:
        return "unchanged"  # nothing changed
    if _guard_terminal_punct() and terminal_punct_changed(orig, new):
        return "terminal_punct"  # a question became a statement (or the reverse), or an ellipsis became '.'/'!'
    if _guard_cue_style():
        if _continuation_break(orig, new, next_text):
            return STYLE_CONTINUATION_BREAK  # a period added before a lowercase continuation
        if _tone_flattened(orig, new):
            return STYLE_TONE_FLATTENED  # the ASR's '!'/'?' replaced by a period
    vouched = dub_vouches(orig, new, ref, ref_role)
    if invents_name(orig, new, gloss, dub_name_exemption(ref, ref_role)):
        return "invents_name"  # phonetic-name-guard: fabricated proper noun, not a real correction
    if _keep_name_parts() and changes_name_parts(orig, new, gloss):
        return "name_part"  # a name said alone stays alone, a full name stays full
    if not ref and substitutes_a_vouched_name(orig, new, gloss):
        return "vouched_name"  # S-14: no reference, so no standing to overrule a vouched name
    ratio = len(new) / max(1, len(orig))
    # All-vouched keeps the lower bound (a vouched repair still cannot collapse the line) and
    # swaps only the upper band for the generous dub cap -- 3x by default, admitting the
    # 8 -> 21 char 'For your information,' case. fits_card below still decides displayability.
    if not (LEN_RATIO_MIN <= ratio <= (DUB_VOUCHED_MAX_RATIO if vouched else LEN_RATIO_MAX)):
        return "length_ratio"  # added or dropped a clause
    if not (_no_new_layout_fault(new, dur, orig) if special else fits_card(new, dur, orig)):
        return "fits_card"  # unreadable/undisplayable on THIS card
    # A deleted clause changes the meaning of the line and neither the length band nor the card
    # fit can see it. Under role=dub the reference IS the audio's transcript, so a word it lacks
    # is likelier ASR noise than a deletion, and the drop is left to the other guards.
    if truncates_tail(orig, new):
        return "tail_truncated"  # dropped the words that continue onto the next card
    if ref_role != reftracks.ROLE_DUB and dropped_content_words(orig, new, ref):
        return "content_drop"
    if not vouched and replaced_line(orig, new):
        return "replaced"  # the line was discarded, not repaired: an instruction fragment or boilerplate
    if not vouched and (len(borrowed_from_ref(orig, new, ref)) >= MAX_REF_BORROW or borrowed_phrase_from_ref(orig, new, ref)):
        return "ref_borrow"
    # The safety net runs LAST: every refusal above is a more concrete diagnosis, and a
    # proposal they already refuse keeps its recorded label (the 'replaced' churn cases
    # included) -- this guard only speaks when nothing else did.
    if _guard_negation() and flips_negation(orig, new):
        return "negation_flip"  # the line's truth conditions were reversed
    if unsupported_edit(orig, new, ref, gloss):
        return "unsupported_edit"  # the model's own deletion or addition, with nothing behind it (#293)
    return None


def accept_repair(orig, new, ref, dur, gloss, prev_text=None, ref_role=None, next_text=None):
    """Whether to write ``new`` over ``orig`` on a card lasting ``dur`` seconds.

    A dubtitle must carry what the DUB AUDIO says. The reference is a different translation
    of the same scene, so lifting its phrasing produces a subtitle that reads well and is
    wrong against the sound — the worst kind of error here, because it looks correct.

    The standard is REFERENT AND SENSE, not word-for-word fidelity (owner's bar,
    2026-08-26). A deviation carrying the same meaning is acceptable -- `Hawkeye Dracule
    Mihawk` shortened to `Mihawk` was ruled acceptable explicitly, being the same character
    and the same information. A deviation changing the meaning is not: `factory` -> `needle`
    destroys it, `VIVRA card` -> `Vivi card` swaps an item for a character.

    NOTHING BELOW ENFORCES THAT. The checks here are mechanical -- length ratio, card fit,
    reference borrowing, invented names -- and none can tell "same meaning" from "meaning
    destroyed"; both examples above pass this function today, verified 2026-08-26. The bar
    is enforced by human review of the repaired lines, which is why the spec makes that
    review a required step of accepting a measured episode rather than an optional one.

    Measured over every repair the library had accumulated before this guard: qwen3:8b
    imported reference words in 84.1% of its repairs (29.2% imported three or more),
    nanbeige in 52.5% (17.1%). Lines like "That's enough of that, idiots!" became "Hold
    it, you brats!" — the reference, verbatim. The old gate was a 0.4–2.5 length band,
    which a same-length rewrite sails straight through.

    C2: the length ratio cannot see readability. LEN_RATIO_MAX is 1.5, so 40 chars on a
    3.0s card (13 cps) may become 58 (19.3 cps) with nothing re-checking it. The card's
    timing is immutable here (C1) -- a repair that does not fit the card it is repairing
    is rejected, never accommodated by moving the card -- so ``dur`` is required, not
    optional: a caller that does not know the card cannot be allowed to skip the check.

    Kept deliberately permissive for the case the reference exists to serve: a single
    misheard proper noun corrected from it.

    ``gloss`` is required for the same reason ``dur`` is: the phonetic-name-guard
    (``invents_name``, below) needs to know what the show's names ARE to tell a real
    correction from a fabricated one, so a caller that cannot say what those names are
    must not be allowed to silently skip the check by omitting the argument.

    ``ref_role`` (R2's recorded role for the chosen reference track) selects the gate
    semantics: ``dub`` means the reference is a transcript of the audio, so added words it
    attests are evidence (``dub_vouches``). None -- an unclassified or legacy reference --
    and ``translation`` keep the classic gates exactly.
    """
    return rejecting_guard(orig, new, ref, dur, gloss, prev_text=prev_text, ref_role=ref_role, next_text=next_text) is None
