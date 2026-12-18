"""Parse, validate and apply edit-list replies for REPAIR_CONTRACT=edits.

The model no longer returns a rewritten line; it returns a JSON object with an ``edits`` list
and an empty list means the line is already right. Only two kinds of edit exist:

  * ``{"pick": "w1", "choose": "c1"}`` -- choose one of the candidate spellings code offered
    for that word (the ids come from ``repair_candidates.marked_words``);
  * ``{"fix": "befor", "to": "before"}`` -- a single-word respelling, bounded in edit distance
    and in what it may introduce (an English word, or a word that occurs in the reference).

Every edit is checked on its own; one refused edit never takes the others with it. Code applies
what passes and the guard chain that judges a rewrite still runs on the result, so a bad reply
costs a repair, never a subtitle.

Refusals are reported with a reason code:

    unknown_word       pick names a word id that was not offered
    unknown_candidate  pick names a candidate id that was not offered for that word
    not_in_line        fix names a word that is not in the line exactly once as a whole word
    too_far            fix's new spelling is further from the old than the distance bound
    not_a_word         fix's new spelling is not one word, or is not English and not in the ref
    name_to_word       fix tries to turn a glossary name into something else (pick, not fix)
    overlap            two edits touch the same word; both are refused
    malformed          an edit that is not an object with the right keys
"""

import json
import os
import re

from dubtitlerr.core import llm_reply
from dubtitlerr.glossary import glossary

MAX_FIX_DISTANCE = int(os.environ.get("REPAIR_FIX_MAX_DISTANCE", "2"))

REASONS = (
    "unknown_word",
    "unknown_candidate",
    "not_in_line",
    "too_far",
    "not_a_word",
    "name_to_word",
    "overlap",
    "malformed",
)

_WS = re.compile(r"\S+")


def _tokens(text):
    """[(core, start, end)] -- same shape as the glossary's token matcher: punctuation outside."""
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


def _glossary_forms(gloss):
    """Lowercased spellings the glossary knows (names, phrases and the fix targets)."""
    forms = set()
    if gloss:
        for t in list(gloss.get("names") or []) + list(gloss.get("phrases") or []):
            forms.add(t.lower())
        for t in list((gloss.get("token_fixes") or {}).values()) + list((gloss.get("phrase_fixes") or {}).values()):
            forms.add(t.lower())
    return forms


def _ref_words(ref):
    return {core.lower() for core, _s, _e in _tokens(ref)}


def damerau_levenshtein(a, b):
    """Optimal-string-alignment distance: adjacent transposition costs 1, as does an insertion,
    deletion or substitution. Enough for the small-distance bound this contract uses."""
    la, lb = len(a), len(b)
    if not la:
        return lb
    if not lb:
        return la
    prev2 = list(range(lb + 1))
    prev = list(range(lb + 1))
    for i in range(1, la + 1):
        cur = [i] + [0] * lb
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                cur[j] = min(cur[j], prev2[j - 2] + 1)
        prev2, prev = prev, cur
    return prev[lb]


def _first_json(text, opener):
    """The first JSON value that starts with ``opener`` and decodes, or None."""
    dec = json.JSONDecoder()
    i = text.find(opener)
    while i != -1:
        try:
            value, _end = dec.raw_decode(text, i)
            return value
        except ValueError:
            i = text.find(opener, i + 1)
    return None


def parse_reply(text):
    """The edit list a reply carries, or None when it carries no answer.

    Reasoning and wrappers come off first (``llm_reply.strip_reasoning``), then:

      1. the first ``{...}`` JSON object -- its ``edits`` list is the answer (an object without an
         ``edits`` list is no answer);
      2. a bare ``[...]`` list, read as the edits;
      3. ``NONE``, ``no changes`` or an empty reply, read as an empty list.

    Anything else is a contract failure (None) for that line: the line keeps its ASR text.
    """
    cleaned = llm_reply.strip_reasoning(text)
    if not cleaned.strip():
        return []
    obj = _first_json(cleaned, "{")
    if isinstance(obj, dict) and isinstance(obj.get("edits"), list):
        return obj["edits"]
    arr = _first_json(cleaned, "[")
    if isinstance(arr, list):
        return arr
    if isinstance(obj, dict):
        return None  # an object without an edits list is no answer
    low = cleaned.strip().lower().strip(" .!")
    if low in ("none", "no changes", "no change"):
        return []
    return None


def _match_case(new, old):
    """A fix keeps the original word's capitalisation."""
    if old.isupper() and len(old) > 1:
        return new.upper()
    if old[:1].isupper():
        return new[:1].upper() + new[1:]
    return new[:1].lower() + new[1:] if new else new


def _resolve(edit, text, tokens, by_id):
    """(reason, target) for one edit before cross-edit checks.

    target is ``{"kind": ..., "start": ..., "end": ..., "old": ..., "new": ...}`` on success,
    ``(start, end)`` when only the touched word is known (so an overlap can still be detected),
    or None when the edit names no word at all.
    """
    if not isinstance(edit, dict):
        return "malformed", None, None
    if "pick" in edit:
        wid, cid = edit.get("pick"), edit.get("choose")
        if not isinstance(wid, str) or not isinstance(cid, str):
            return "malformed", None, None
        word = by_id.get(wid)
        if word is None:
            return "unknown_word", None, None
        span = (word["start"], word["end"])
        cand = next((c for c in word.get("candidates") or [] if c.get("id") == cid), None)
        if cand is None:
            return "unknown_candidate", span, None
        target = {"kind": "pick", "start": word["start"], "end": word["end"], "old": word["text"], "new": cand["text"]}
        return None, span, target
    if "fix" in edit:
        old, new = edit.get("fix"), edit.get("to")
        if not isinstance(old, str) or not isinstance(new, str):
            return "malformed", None, None
        if not new.strip() or any(ch.isspace() for ch in new.strip()):
            return "not_a_word", None, None
        hits = [(c, s, e) for c, s, e in tokens if c.lower() == old.strip().lower()]
        if len(hits) != 1:
            return "not_in_line", None, None
        core, start, end = hits[0]
        return (
            None,
            (start, end),
            {"kind": "fix", "start": start, "end": end, "old": core, "raw_old": old, "raw_new": new.strip(), "new": new.strip()},
        )
    return "malformed", None, None


def check_edits(edits, text, marked, gloss, ref=""):
    """Validate one reply's edits against the line and what was offered.

    Returns ``(accepted, refused)``: accepted is a list of edit targets ready for
    ``apply_edits``; refused is a list of ``(reason, edit)``.
    """
    by_id = {w.get("id"): w for w in (marked or []) if isinstance(w, dict)}
    tokens = _tokens(text)
    forms = _glossary_forms(gloss)
    refw = _ref_words(ref)

    prepared = []  # (index, edit, reason, span, target)
    for i, edit in enumerate(edits if isinstance(edits, list) else []):
        reason, span, target = _resolve(edit, text, tokens, by_id)
        prepared.append([i, edit, reason, span, target])

    # overlap: two edits that touch the same word are both refused
    by_span = {}
    for item in prepared:
        if item[3] is not None:
            by_span.setdefault(item[3], []).append(item)
    for group in by_span.values():
        if len(group) > 1:
            for item in group:
                item[2] = "overlap"

    accepted, refused = [], []
    for _i, edit, reason, _span, target in prepared:
        if reason is not None:
            refused.append((reason, edit))
            continue
        if target["kind"] == "fix":
            old, new = target["old"], target["new"]
            if old.lower() in forms:
                refused.append(("name_to_word", edit))
                continue
            if damerau_levenshtein(old.lower(), new.lower()) > MAX_FIX_DISTANCE:
                refused.append(("too_far", edit))
                continue
            if not (glossary.is_english(new.lower()) or new.lower() in refw):
                refused.append(("not_a_word", edit))
                continue
            target = dict(target, new=_match_case(new, old))
        accepted.append(target)
    return accepted, refused


def apply_edits(text, accepted):
    """Replace each accepted edit's word characters only; punctuation around them stays."""
    out = text or ""
    for target in sorted(accepted, key=lambda t: t["start"], reverse=True):
        out = out[: target["start"]] + target["new"] + out[target["end"] :]
    return out
