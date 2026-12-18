"""Candidate spellings for the words of an ASR line that are in doubt (REPAIR_CONTRACT=edits).

Step 3 of the repair contract: the model no longer rewrites a line. Code decides which words are
in doubt and offers a few candidate spellings for each; the model only picks between them (or
fixes a single-word respelling, see ``repair_edits``). This module is the marking half.

A word is marked doubtful when any of these holds, at most ``MAX_MARKED`` per line:

  * its word probability is under ``LOW_WORD_PROB`` (0.25) -- the signal that already makes a
    card a target (``repair_targets.has_low_prob_word``). ``word_probs`` is only used when it
    lines up 1:1 with the tokens; the stored list is a time-window join and can be shorter or
    longer than the text (``generate._card_word_probs``);
  * it is not an English word and not a glossary spelling;
  * it is capitalised mid-sentence and matches nothing.

Each doubtful word gets up to ``MAX_CANDIDATES`` candidates, ranked by
``glossary_acquire.similarity`` (Jaro-Winkler with the sound-alike bonus), from two pools in
this order:

  1. the glossary's names and phrases, in the order ``repair_prompt._glossary_terms`` puts
     them (episode tag, then arc tag, then the rest);
  2. capitalised words of the fansub reference window for the card.

Nothing else: a spelling in neither pool is not offered, so the model cannot introduce one --
``repair_edits.check_edits`` refuses any id that was not offered here.

The similarity rank only decides what is offered and in what order; deciding which candidate
is right is the model's job, and checking that it was offered is the validator's.
"""

import re

from dubtitlerr.glossary import glossary
from dubtitlerr.glossary import glossary_acquire as acquire
from dubtitlerr.pipeline.repair_targets import LOW_WORD_PROB

MAX_MARKED = 3  # doubtful words offered per line
MAX_CANDIDATES = 5  # candidates offered per doubtful word

_WS = re.compile(r"\S+")
_CAPITALISED = re.compile(r"^[A-Z][\w'-]*$")


def _tokens(text):
    """[(core, start, end)] for each whitespace token's bare core, punctuation out of the span.

    Same shape the glossary's matchers use (``glossary._TOKEN_RE``): ``"Zorro,"`` yields the core
    ``Zorro`` whose span excludes the comma, so an edit replaces only the word's characters.
    """
    out = []
    for m in _WS.finditer(text or ""):
        tm = glossary._TOKEN_RE.match(m.group(0))
        if not tm:
            continue
        pre, core, _post = tm.groups()
        if not core:
            continue
        start = m.start() + len(pre)
        out.append((core, start, start + len(core)))
    return out


def glossary_forms(gloss):
    """{lowercased spelling: canonical} for every spelling the glossary knows."""
    forms = {}
    if not gloss:
        return forms
    for t in list(gloss.get("names") or []) + list(gloss.get("phrases") or []):
        forms.setdefault(t.lower(), t)
    for t in list((gloss.get("token_fixes") or {}).values()) + list((gloss.get("phrase_fixes") or {}).values()):
        forms.setdefault(t.lower(), t)
    return forms


def ordered_terms(gloss, arc=None, episode=None):
    """The glossary's terms in the prompt's order: episode tag first, then arc, then the rest.

    Same ordering ``repair_prompt._glossary_terms`` applies before its 1000-character cap (the
    cap is the prompt's business; a candidate list is not capped). Untagged names default IN for
    the arc tier exactly as there: only a name KNOWN to belong to another arc is demoted.
    """
    if not gloss:
        return []
    terms = list(gloss.get("names") or []) + list(gloss.get("phrases") or [])
    terms += list((gloss.get("token_fixes") or {}).values()) + list((gloss.get("phrase_fixes") or {}).values())
    seen, out = set(), []
    for t in terms:  # de-dup, preserve order
        if t not in seen:
            seen.add(t)
            out.append(t)
    episode_tags = gloss.get("episode_tags") or {}
    episode_first = []
    if episode and episode_tags:
        episode_first = [t for t in out if episode in (episode_tags.get(t.lower()) or ())]
    episode_first_set = set(episode_first)
    remaining = [t for t in out if t not in episode_first_set]
    tags = gloss.get("arc_tags") or {}
    if arc and tags:
        arc_first = [t for t in remaining if arc in (tags.get(t.lower()) or (arc,))]
    else:
        arc_first = []
    arc_first_set = set(arc_first)
    return episode_first + arc_first + [t for t in remaining if t not in arc_first_set]


def reference_capitals(ref):
    """Capitalised words of the fansub reference window, in order, de-duplicated."""
    out, seen = [], set()
    for tok in (ref or "").split():
        tm = glossary._TOKEN_RE.match(tok)
        if not tm:
            continue
        core = tm.group(2)
        if len(core) > 1 and _CAPITALISED.match(core) and core.lower() not in seen:
            seen.add(core.lower())
            out.append(core)
    return out


def candidates_for(word, gloss, ref="", arc=None, episode=None, limit=MAX_CANDIDATES):
    """Up to ``limit`` candidate spellings for ``word``, best similarity first.

    Pool order is the tie-break (sorted() is stable): glossary terms in prompt order, then the
    reference's capitalised words. The word itself is never its own candidate.
    """
    low = (word or "").lower()
    pools = ordered_terms(gloss, arc, episode) + reference_capitals(ref)
    seen, pool = set(), []
    for c in pools:
        cl = c.lower()
        if cl == low or cl in seen or not c:
            continue
        seen.add(cl)
        pool.append(c)
    ranked = sorted(pool, key=lambda c: acquire.similarity(low, c.lower()), reverse=True)
    return ranked[:limit]


def _doubtful(word, prob, forms, first):
    low = word.lower()
    if prob is not None and prob < LOW_WORD_PROB:
        return True
    if not glossary.is_english(low) and low not in forms:
        return True
    return bool(word[:1].isupper() and not first and low not in forms)


def marked_words(text, gloss, ref="", word_probs=None, arc=None, episode=None, max_words=MAX_MARKED):
    """The doubtful words of ``text`` with numbered ids and ranked candidate lists.

    Each entry: ``{"id": "w1", "text": "Zorro", "start": 14, "end": 19,
    "candidates": [{"id": "c1", "text": "Zoro"}, ...]}``. At most ``max_words`` words, in line
    order. ``word_probs`` is used only when its length equals the token count (see module doc).
    """
    toks = _tokens(text)
    probs = list(word_probs or [])
    aligned = probs if len(probs) == len(toks) else None
    forms = glossary_forms(gloss)
    out = []
    for i, (core, start, end) in enumerate(toks):
        if len(out) >= max_words:
            break
        prob = aligned[i] if aligned is not None else None
        if not _doubtful(core, prob, forms, first=(i == 0)):
            continue
        cands = candidates_for(core, gloss, ref, arc, episode)
        out.append(
            {
                "id": f"w{len(out) + 1}",
                "text": core,
                "start": start,
                "end": end,
                "candidates": [{"id": f"c{j + 1}", "text": c} for j, c in enumerate(cands)],
            }
        )
    return out
