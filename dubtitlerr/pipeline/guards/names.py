"""The name guards: did a proposal invent, substitute or mangle a proper name?

Names are the one class of word the pipeline refuses to guess at. A glossary entry is an owner
decision, so a proposal that swaps a vouched name for an unvouched one, drops a name part, or
invents a name the source never carried is a guess -- and the guards here are what stop it
reaching a library. ``salvage_name_fixes`` is the narrow exception: a reply refused for its LINE
can still carry a correct glossary spelling fix down with it.

Role matters. A ``dub`` reference is the English dub's own caption track, so its vocabulary is
evidence; a ``translation`` reference is a different script and cannot vouch for a name.
"""

import os
import re

from dubtitlerr.core import reftracks
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline.guards.tokens import (
    _letters,
    _name_tokens,
    _phrase_tokens_in,
    _proper_cores,
    _words,
)

# --- R3: role-aware gates ------------------------------------------------------
#
# Every guard below was written when the reference was always a DIFFERENT translation of
# the scene. Under that assumption a word the repair ADDS that also appears in the
# reference is a leak: the model lifted the fansub's phrasing instead of repairing the
# dub. A native dub-caption track inverts that assumption -- it is a transcript of the
# audio this subtitle accompanies, so the same word is attestation, not borrowing. Three
# measured DAN DA DAN refusals were all confirmed by the native dub track:
#
#   'for your'                     -> 'For your information,'   (length_ratio)
#   'What are you looking at...'   -> "What're you lookin' at..." (invents_name)
#   'Miss Momoa, that's it.'       -> 'Miss Momo Ayase, that's it.' (invents_name)
#
# For role=dub only, a proposal whose every ADDED word appears in that card's dub-caption
# window ("all-vouched") replaces ref_borrow with the positive signal and swaps the upper
# length band for DUB_VOUCHED_MAX_RATIO. role=translation and an unclassified reference
# (the legacy merged pool) keep the classic semantics untouched, so the measured behaviour
# on every other show is unchanged.
#
# REPAIR_GATE_DUB_VOUCHED=0 restores classic semantics everywhere (rollback).
DUB_VOUCHED_DEFAULT = "1"
# A name the translation track also writes is attested by a human subtitler, not guessed (#339).
# Measured on the 52-episode gold run: of 183 invents_name refusals, the 120 whose gained words all
# appear in the stored reference window would have cut 132 word errors and added 73 correct caption
# names (102 cards better, 6 worse). REPAIR_NAME_FROM_TRANSLATION=0 restores the old guard.
NAME_FROM_TRANSLATION_DEFAULT = "1"


PHONETIC_MIN = float(os.environ.get("REPAIR_PHONETIC_MIN", "0.75"))


# The name-part check and its prompt rule always run (the maintainer's decision, 2026-10-09).
# There is still no live measurement of it: the replay over the 728 Wano cues had no long forms in its cue context, so it
# measured nothing either way, and the live glossary has no multi-word NAMES at all (verify writes long forms into phrases),
# so the check also judges mined phrases like 'Grand Line' and 'Devil Fruit'. To measure: repair the Wano episodes with the
# rebuilt glossary once on, once off, and judge the rejected_name_part cues.


# A reply refused for its LINE can carry a correct glossary-name spelling fix down with it: the
# guard is right about the line (a dropped word, the fansub's own sentence) and the corrected
# name goes with it, so the card keeps the old spelling until another run proposes the name
# alone. The fix is to CUT THE REPLY DOWN, never to loosen a guard: across the store, 276
# one-token glossary-name refusals replayed through this gate refused 0 for content_drop, and
# the dominant class (202) is fits_card -- the longer spelling genuinely does not fit the card.
# See docs/wiki/Reference.md, "Salvaging a name fix out of a refused reply".
SALVAGE_PAIR_SIMILARITY = 0.5  # a destination token must still look like the word it replaces


def _gate_dub_vouched() -> bool:
    """REPAIR_GATE_DUB_VOUCHED=0 restores the classic gates. Read per call."""
    return os.environ.get("REPAIR_GATE_DUB_VOUCHED", DUB_VOUCHED_DEFAULT) != "0"


def dub_name_exemption(ref, ref_role=None):
    """The lower-cased words of a native dub-caption window, or None when it cannot vouch.

    Passed to ``invents_name`` as its exempt set: a gained proper-noun core that appears in
    the dub captions is attested by the track that transcribes the audio, so it is a real
    name rather than a fabrication. None (translation role, no reference, gate off) keeps the
    guard exactly as measured.
    """
    if not _gate_dub_vouched() or ref_role != reftracks.ROLE_DUB or not ref:
        return None
    return set(_words(ref))


def _name_from_translation() -> bool:
    """REPAIR_NAME_FROM_TRANSLATION=0 turns the translation-track name exemption off. Read per call."""
    return os.environ.get("REPAIR_NAME_FROM_TRANSLATION", NAME_FROM_TRANSLATION_DEFAULT) != "0"


def name_exemption(ref, ref_role=None):
    """The words that may appear as a gained name without counting as invented, or None.

    A native dub-caption window vouches for every word it holds (``dub_name_exemption``). A
    translation window vouches only for the words it writes CAPITALISED: a subtitler spelled
    that name, so a repair adopting it is reading evidence rather than guessing a sound.
    Lowercase translation words vouch for nothing, which keeps a capitalised common word the
    model invents ("Dester") refused even when "dester" happens to occur in the reference.
    """
    dub = dub_name_exemption(ref, ref_role)
    if dub is not None:
        return dub
    if not ref or ref_role != reftracks.ROLE_TRANSLATION or not _name_from_translation():
        return None
    caps = {m.group(2) for m in (glossary._TOKEN_RE.match(t) for t in ref.split()) if m and m.group(2)[:1].isupper()}
    return {w.lower() for w in caps} or None


def dub_vouches(orig, new, ref, ref_role=None) -> bool:
    """True when a native dub-caption reference attests every word ``new`` ADDS to ``orig``.

    The mirror image of ``borrowed_from_ref``: that guard counts added words found in a
    *different translation* as leaked phrasing, this one treats the same words as vouched
    when the reference is a transcript of the dub itself. Whole lower-cased words, the same
    tokenisation both guards and the length check use. False when nothing was added (a pure
    substitution or deletion is not vouched by this rule), when the role is not dub, when
    the gate is switched off, or when the reference window is empty.
    """
    if not _gate_dub_vouched() or ref_role != reftracks.ROLE_DUB or not ref:
        return False
    had = set(_words(orig))
    added = [w for w in _words(new) if w not in had]
    return bool(added) and set(added) <= set(_words(ref))


_HONORIFIC_END = re.compile(r"-(?:san|sama|chan|kun|dono|sensei|senpai)$", re.I)


def _name_itself(core):
    """``core`` without a possessive or an honorific: "Marcoh's" and "Shugen-san" name somebody the glossary knows."""
    return _HONORIFIC_END.sub("", re.sub(r"['\u2019]s?$", "", core))


def invents_name(orig, new, gloss, exempt=None):
    """True if ``new`` substitutes an INVENTED proper noun for one that was in ``orig``.

    ``exempt`` (R3, role=dub only) is the set of lower-cased words the card's native
    dub-caption window contains: a gained core on that list is attested by the track that
    transcribes the audio, so it is a real name rather than a fabrication. None (the
    default, and every translation-role call) leaves the guard exactly as measured.

    By the time this runs, ``glossary.correct(new, gloss)`` has already executed (see the
    call site in process(), repair.py:513): any token the deterministic tiers can match to
    a glossary name -- exact, hard-fix, or guarded-fuzzy/metaphone -- is already snapped to
    its canonical spelling. So ``Syrahose -> Shirahoshi`` is handled upstream and never
    reaches here. What this function judges is the residue prompt tuning could not close
    (measured on One Pace S29E08, 40 targets, temperature 0):

        Syrahose  -> Shyarros    (the SAME token got the right answer elsewhere in the
                                   same episode -- the model is guessing phonetically
                                   per-call, not recalling a name it recognises)
        Deccan    -> Decman
        Hirohoshi -> Hihohi      (a name already close to correct, destroyed into a
                                   non-word)
        Garnus    -> Garnel

    None of these are reachable from the glossary by any tier the deterministic corrector
    runs, so they ship as fabricated proper nouns. There is deliberately no edit-distance
    or phonetic comparison here -- that is what the fuzzy and metaphone tiers upstream
    already tried, and it is exactly what let a wrong guess through as "close enough" in
    the failures above. The only signal left that is both cheap and precise: did a
    capitalised, non-English, glossary-shaped token DISAPPEAR, and did a token no tier
    recognises take its place. Comparison is on the bare core (glossary._TOKEN_RE, which
    strips leading/trailing punctuation) and case-insensitive -- that is the whole
    casing/punctuation escape hatch, on purpose: ``Garnus,`` -> ``Garnus`` or ``Garnus`` ->
    ``garnus`` reads as the same token, not a substitution.

    Judged on what is GAINED, whether or not anything was lost. A card that conjures a
    capitalised non-English token the glossary does not know is refused even if it replaced
    nothing: `jester` -> `Dester` is a fabrication exactly as much as `Deccan` -> `Decman`,
    and the lowercase original meant the substitution rule could not see it. The cost of
    this width is a repair that legitimately ADDS an unknown name is refused too; that is
    accepted deliberately, because an added name has no original to fall back on and a
    wrong one is indistinguishable from a right one once written.
    """

    # Scope widened 2026-08-26: a gained name is judged on its own, whether or not one was
    # LOST. The original rule required a SUBSTITUTION, which made a name conjured from
    # nothing invisible -- measured on the hotwords spike, where `jester` became `Dester`
    # and neither direction fired, because a lowercase word is not a proper noun to lose.
    #
    # GAINED is measured against every core in ORIG, not only its capitalised ones. A word
    # merely RE-CAPITALISED was not conjured, and punctuation restoration re-capitalises
    # constantly: `that's` -> `That's` after a new sentence boundary, `human` -> `Human`
    # rebuilding a garbled line. Comparing against the capitalised cores alone reported both
    # as fabricated names -- two real repairs refused, caught by the existing suite.
    # (`that's` is doubly exposed: _read_entries drops every word-list entry containing an
    # apostrophe, so is_english() can never be True for a contraction.)
    proper_cores = _proper_cores
    # Compared on letters, so an apostrophe restoration (Shes -> She's, thats -> That's) reads
    # as the same word: _read_entries drops every word-list entry with an apostrophe, so
    # is_english() can never vouch for a contraction and a literal comparison treats the
    # gained "She's" as a fabricated name.
    orig_all = {_letters(m.group(2)) for m in (glossary._TOKEN_RE.match(t) for t in (orig or "").split()) if m}
    known = {_letters(n) for n in gloss["names"]} | {_letters(v) for v in gloss["token_fixes"].values()}
    known |= {_letters(w) for w in _phrase_tokens_in(new, gloss.get("phrases") or [])}
    # Words the show's subtitles use as names that nobody has ruled on (#537): not the model's invention.
    known |= {_letters(w) for w in gloss.get("protected") or ()}
    known |= {_letters(w) for w in (exempt or ())}

    parts = [_letters(t) for t in (orig or "").split()]
    joined = {"".join(parts[i : i + n]) for i in range(len(parts)) for n in (2, 3)}

    def invented(core):
        if _letters(core) in orig_all or _letters(core) in known:
            return False
        if re.search(r"['\u2019]", core) and _letters(core) in joined:
            return False  # "it 's" -> "It's", "i ll" -> "I'll": the same letters, put together
        return _letters(_name_itself(core)) not in known

    return any(invented(c) for c in proper_cores(new))


def substitutes_a_vouched_name(orig, new, gloss):
    """True if ``new`` overrules a name the glossary already vouched for, or reaches for a
    known name that sounds nothing like what it replaced.

    Applied ONLY where there is no fansub reference. `repair.py`'s no-reference skip records
    why: "the bake-off showed glossary-only repair hallucinates names (Oimo->Zoro) even on
    qwen3:8b". Both failures in that shape need the model to be guessing from the glossary
    rather than reading evidence, so with a reference in hand these must NOT fire -- a
    reference-backed `Oimo` -> `Zoro` is exactly the correction repair exists to make, and
    refusing it everywhere would lose real anchored repairs across the library.

    Two rules, both measured 2026-08-26:

    * KNOWN -> KNOWN is refused outright. The glossary vouched for the original; a model
      with no reference has no standing to overrule it.
    * UNKNOWN -> KNOWN must be phonetically close. jaro_winkler admits the genuine fixes --
      dothamingo->doflamingo 0.893, zolo->zoro 0.867, syrahose->shirahoshi 0.755 -- and
      blocks oimo->zoro at 0.667. The threshold is 0.75 and it is KNOWINGLY imperfect:
      vivra->vivi scores 0.848 and gets through. No threshold separates that case, because
      the genuine syrahose->shirahoshi fix scores LOWER than it. That one is a glossary
      COVERAGE gap ("Vivre Card" is a real term absent from the names), not a distance
      problem, and metaphone cannot help either -- it is False for every pair here."""
    known = {n.lower() for n in gloss["names"]} | {v.lower() for v in gloss["token_fixes"].values()}
    orig_cores = _proper_cores(orig)
    new_cores = _proper_cores(new)
    orig_all = {c.lower() for c in orig_cores}
    new_all = {c.lower() for c in new_cores}
    lost = [c for c in orig_cores if c.lower() not in new_all]
    gained = [c for c in new_cores if c.lower() not in orig_all]
    if not (lost and gained):
        return False
    if any(c.lower() in known for c in lost):
        return True  # the glossary already vouched for what was replaced
    # Only the PHONETIC half needs jellyfish; the vouched-name rule above does not, and
    # must keep working when the optional dependency is absent. Degrading both would let
    # the exact bake-off failure through on a box without it.
    gained_known = [c for c in gained if c.lower() in known]
    if gained_known and glossary.jellyfish is not None:
        best = max(glossary.jellyfish.jaro_winkler_similarity(a.lower(), b.lower()) for a in lost for b in gained_known)
        if best < PHONETIC_MIN:
            return True
    return False


def changes_name_parts(orig, new, gloss):
    """True if ``new`` ADDS or REMOVES a part of a multi-word glossary name next to a name token ``orig`` already had.

    A dub often says one name alone ('Momonosuke'), and the glossary now also lists the long form ('Kouzuki Momonosuke') as a
    spelling reference. The line is the evidence of what was said: a given name or surname said alone stays alone, a full name
    stays full. So an INSERT that completes a glossary full name around a token the line already had ('Momonosuke' ->
    'Kouzuki Momonosuke'), or a DELETE that breaks one ('Kouzuki Momonosuke' -> 'Momonosuke'), is refused.

    A same-length REPLACE is never judged, which is what keeps a misheard token fixable: 'Kojuki Momonosuke' -> 'Kouzuki
    Momonosuke', 'Odin' -> 'Oden'. A replace that GROWS ('Zorro' -> 'Roronoa Zoro') is judged like an insert of its extra
    tokens, unless the new tokens only re-space the old ('Grandline' -> 'Grand Line'). A name invented from nothing, with no
    kept part ('I'm here.' -> 'Nico Robin, I'm here.'), is invents_name's business. Possessives count as the name.
    Tokens are aligned with difflib on the lower-cased bare cores. A fansub reference does not rescue a refusal: the dub line is
    the evidence of what was said, and this runs before any reference logic. Glossary PHRASES count as names here (verify writes
    long forms there), so a mined phrase like 'Grand Line' is judged too -- one reason the check is opt-in."""
    import difflib

    full = set()
    terms = (
        list(gloss["names"]) + list(gloss["phrases"]) + list(gloss["token_fixes"].values()) + list(gloss["phrase_fixes"].values())
    )
    for t in terms:
        toks = tuple(_name_tokens(t))
        if len(toks) >= 2:
            full.add(toks)
    if not full:
        return False
    o, n = _name_tokens(orig), _name_tokens(new)
    inserted, deleted, kept_new, kept_old = set(), set(), set(), set()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, o, n, autojunk=False).get_opcodes():
        if tag == "replace" and (j2 - j1) > (i2 - i1) and "".join(n[j1:j2]) != "".join(o[i1:i2]):
            # A fixed token that also GREW ('Zorro' -> 'Roronoa Zoro', 'Kojuki' -> 'Kouzuki Momonosuke'): the extra tokens are
            # an insert, the aligned ones count as kept. A pure re-spacing ('Grandline' -> 'Grand Line') adds no name part.
            kept_new.update(range(j1, j2))
            inserted.update(range(j1 + (i2 - i1), j2))
        elif tag == "insert":
            inserted.update(range(j1, j2))
        elif tag == "delete":
            deleted.update(range(i1, i2))
        elif tag == "equal":
            kept_old.update(range(i1, i2))
            kept_new.update(range(j1, j2))

    def broken(tokens, changed, kept):
        for f in full:
            for p in range(len(tokens) - len(f) + 1):
                if tuple(tokens[p : p + len(f)]) == f:
                    idx = set(range(p, p + len(f)))
                    if idx & changed and idx & kept:
                        return True
        return False

    return broken(n, inserted, kept_new) or broken(o, deleted, kept_old)


def _salvage_core(token):
    """The lower-cased name core of one whitespace token (possessive stripped), else its bare text."""
    cores = _name_tokens(token)
    return cores[0] if cores else token.lower()


def _salvage_swap(orig_token, name):
    """``name`` wearing ``orig_token``'s surrounding punctuation -- and its possessive, if it had one.

    The reply's punctuation belongs to the reply's sentence ('...cat, Meowy.' ends there); the
    line being repaired still has its own ('...cat, Meowie, away.'), so only the WORD is taken from
    the reply. ``name`` is the glossary's canonical spelling.
    """
    m = glossary._TOKEN_RE.match(orig_token)
    if not m:
        return name
    core = name
    if re.search(r"['\u2019]s$", m.group(2)) and not re.search(r"['\u2019]s$", core):
        core += m.group(2)[-2:]
    return m.group(1) + core + m.group(3)


def salvage_name_fixes(orig, new, gloss):
    """Cut a refused reply down to the glossary-name spelling fixes it carries.

    Keeps ONLY same-length word replacements -- one token exchanged for one -- whose destination
    is a name the glossary lists and whose source is not itself a name. ``...cat, Meowie, away.``
    -> ``...cat, Meowy.`` therefore yields ``...cat, Meowy, away.``: the name fix with the dropped
    word restored. Every other change reverts to ``orig``, so a dropped clause, an added word or
    the fansub's phrasing cannot ride along. Returns ``""`` when nothing qualifies.

    The result is a CANDIDATE, not an acceptance. The caller offers it to ``accept_repair``,
    which judges it with every guard exactly as it judges a model reply -- a name fix that still
    does not fit the card is refused, as it must be. Within each differing run, tokens are paired
    by character similarity, so a word dropped at either end does not shift which token the name
    replaces. Only the refusal path calls this: an admitted reply has nothing to cut down.

    ``gloss`` is the same mapping ``accept_repair`` takes; ``token_fixes`` destinations count as
    listed names because the other name guards treat them that way.
    """
    import difflib

    known = {n.lower(): n for n in (gloss.get("names") or [])}
    known.update({v.lower(): v for v in (gloss.get("token_fixes") or {}).values()})
    if not known:
        return ""
    o, n = (orig or "").split(), (new or "").split()
    oc, nc = [_salvage_core(t) for t in o], [_salvage_core(t) for t in n]
    out, changed = [], False
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, oc, nc, autojunk=False).get_opcodes():
        if tag != "replace":
            # equal keeps the ORIGINAL token (and spelling); an insert contributes nothing, a
            # delete keeps what the reply dropped.
            out.extend(o[i1:i2])
            continue
        pairs = sorted(
            ((difflib.SequenceMatcher(None, oc[i], nc[j]).ratio(), i, j) for i in range(i1, i2) for j in range(j1, j2)),
            reverse=True,
        )
        kept, used = {}, set()
        for score, i, j in pairs:  # greedy, best pair first; each token pairs at most once
            if score < SALVAGE_PAIR_SIMILARITY or i in kept or j in used:
                continue
            used.add(j)
            if nc[j] in known and oc[i] not in known:
                kept[i] = _salvage_swap(o[i], known[nc[j]])
                changed = True
            else:
                kept[i] = o[i]  # not a glossary name taking a non-name's slot: revert it
        out.extend(kept.get(i, o[i]) for i in range(i1, i2))
    return " ".join(out) if changed else ""
