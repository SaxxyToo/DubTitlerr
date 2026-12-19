"""Which cards are worth repairing.

A card is a target when the ASR was unsure of it and it is plausibly speech: low ``avg_logprob``,
a single wildly-misheard word, a name the glossary flags, above the noise floor on
``no_speech_prob``. The music guard is the subtle half -- ``no_speech_prob`` collapses toward zero
on some backends, so the guard cannot exclude anything and the caller is told so rather than
silently treating music as dialogue.
"""

import math
import os
import re

from dubtitlerr.core import unanchored
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline.repair_common import log

LOGPROB_MIN = float(os.environ.get("LOGPROB_MIN", "-0.4"))  # mid-confidence-and-lower (C1)


NSP_MAX = float(os.environ.get("NSP_MAX", "0.5"))


# Below this, no_speech_prob carries no signal at all. turbo collapses it toward zero on
# BOTH backends; see nsp_is_alive for the measurements.
NSP_ALIVE_FLOOR = 1e-6


LOW_WORD_PROB = 0.25  # V2 A7: a single word this unconfident marks the whole card a target


REPAIR_UNANCHORED = os.environ.get("REPAIR_UNANCHORED", "") not in ("", "0")


def has_low_prob_word(c):
    """True if any per-word linear probability in ``word_probs`` (V2 A6, generate.py) is
    below LOW_WORD_PROB -- catches a single wildly-mis-heard word hiding inside a card
    whose avg_logprob still looks fine overall. Missing/empty ``word_probs`` (older
    conf.json files predating A6, or a card generate.py couldn't join any words to) ->
    False, backward-compatible."""
    return any(p < LOW_WORD_PROB for p in c.get("word_probs", []))


def nsp_is_alive(conf) -> bool:
    """Whether these cards carry a usable ``no_speech_prob`` at all.

    Measured 2026-11-18 from the repo's own stored bakeoff artifacts, on two physical cards:
    ``large-v3-turbo`` int8 reports nsp 0.0 for EVERY segment (nsp_alive_frac 0.0), while
    ``large-v3`` int8 reports a 0.54 median (frac 1.0). whisper.cpp's turbo collapses the
    same way (2.2e-10 .. 1.5e-08). So this is a **turbo** property, not a backend one, and it
    applies to the local path too -- turbo has been the default model since the 1050ti swap.

    Why it needs saying out loud: ``is_target``'s music guard is a ``no_speech_prob > NSP_MAX``
    test. On a collapsed series that passes EVERY card -- so the guard is inert rather than
    protective, and a music card that should be excluded is sent to the repair LLM. An inert
    guard nobody notices is how a misheard lyric gets "repaired" into invented dialogue.

    This deliberately does NOT change targeting. Which way to fail (skip every repair on a
    collapsed signal, or keep repairing and accept that music is not screened out) is an
    admission-policy decision, and it is coupled to the model question: large-v3 restores the
    signal AND measured better WER than turbo in the wiki's table. Detection first, decision
    after evidence."""
    return any(float(c.get("no_speech_prob") or 0.0) > NSP_ALIVE_FLOOR for c in conf)


DISAGREE_LOW_WORD_PROB = 0.4  # second-opinion rule's word floor (see is_target)


def _disagree_targeting() -> bool:
    """REPAIR_TARGET_DISAGREE=0 keeps the confidence rule even on cards that carry a second opinion."""
    return os.environ.get("REPAIR_TARGET_DISAGREE", "1") != "0"


def is_target(c, gloss):
    """A conf row to send to the LLM: it must be speech (low no_speech_prob) AND either
    mid-confidence-or-lower, name-suspect, OR containing a very-low-confidence word.

    A card that carries ``asr_disagree`` (generate ran ASR_SECOND_MODELS) uses the
    second-opinion rule instead: another decoder heard different words, OR a word is below
    DISAGREE_LOW_WORD_PROB, OR avg_logprob is below LOGPROB_MIN. ``name_suspect`` is left out
    there on purpose: measured against dub captions, the cards it adds are wrong 13% of the
    time, below the 23% base rate (see asr_agreement for the whole measurement).
    """
    if c.get("no_speech_prob", 1.0) > NSP_MAX:
        return False
    if "asr_disagree" in c and _disagree_targeting():
        return (
            bool(c["asr_disagree"])
            or any(p < DISAGREE_LOW_WORD_PROB for p in c.get("word_probs", []))
            or c.get("avg_logprob", 0.0) < LOGPROB_MIN
        )
    return c.get("avg_logprob", 0.0) < LOGPROB_MIN or has_low_prob_word(c) or glossary.name_suspect(c.get("text", ""), gloss)


# Single-pass targeting score (REPAIR_TARGET_SCORE, default on). A logistic model over what one
# ASR pass provides (31 features) PLUS 10 reference-agreement features (the repair stage's own
# reference track slice: a release-native dub-caption track when the file has one, else a
# translation; see reference_features). Fitted on 101,824 cards from 257 episodes scored
# against their dub captions: label = the card holds a wrong or extra word (what repair can
# fix). Validated holding out one show at a time: at the same 23.7% of cards selected, 56.6%
# of picked cards are wrong (31-confidence-family features alone: 41.1%; confidence rule:
# 30.4%) and 82.7% of fixable-wrong cards are caught (60.0% / 41%); every one of 13 shows
# improved. Feature order matches _TARGET_WEIGHTS (target_features() then reference_features());
# the scaler is folded into the weights.
_TARGET_WEIGHTS = (
    -5.28629,
    -0.211287,
    2.99189,
    0.0794442,
    0.00565023,
    -0.0112104,
    -0.692768,
    -0.051602,
    -1.06245,
    0.441347,
    0.38625,
    4.77085,
    -0.112307,
    -0.628372,
    -0.0413017,
    0.22549,
    -0.515142,
    -0.0136295,
    0.0132809,
    -0.0107745,
    0.770612,
    4.05534,
    1.92623,
    0.388065,
    -0.683196,
    -0.333747,
    -0.0434665,
    0.212095,
    0.0179907,
    -0.181506,
    -1.31605,
    -11.0927,
    1.58186,
    9.41475,
    -8.65313,
    -0.18934,
    2.00118,
    1.77235,
    -1.03715,
    -2.1166,
    -4.17126,
)
_TARGET_BIAS = -0.627888
TARGET_SCORE_MIN = float(os.environ.get("REPAIR_TARGET_SCORE_MIN", "-1.25135"))

_REF_TOKEN_RE = re.compile(r"[a-z0-9']+")


def _token_lev(a, b):
    """Token-level Levenshtein distance (cards and reference excerpts are short)."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def reference_features(text, ref_text, is_dub):
    """The reference-agreement features of a card (10 floats).

    The repair stage already has the episode's subtitle reference tracks (the same track
    the LLM prompt and the gate see: a release-native dub-caption track when present, else
    a translation). A card whose text disagrees with its own reference is far likelier to
    be an ASR error; a card that already matches it is near-certainly right. Features:
    ``[has_ref, is_dub, similarity, token_overlap_fraction, sim<0.3, sim<0.5, sim<0.7,
    sim<0.9, sim>=0.9, sim>=0.95]``. No reference -> ``[0, 0, -1, 0, 0, 0, 0, 0, 0, 0]``.
    """
    ct = _REF_TOKEN_RE.findall((text or "").lower())
    rft = _REF_TOKEN_RE.findall((ref_text or "").lower())
    if not rft:
        return [0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
    sim = 1.0 - _token_lev(ct, rft) / max(len(ct), len(rft), 1) if ct else 0.0
    common = 0
    if ct:
        pool = {}
        for t in rft:
            pool[t] = pool.get(t, 0) + 1
        for t in ct:
            n = pool.get(t, 0)
            if n:
                common += 1
                pool[t] = n - 1
    frac = common / max(len(ct), 1)
    return [
        1.0,
        1.0 if is_dub else 0.0,
        sim,
        frac,
        1.0 if sim < 0.3 else 0.0,
        1.0 if sim < 0.5 else 0.0,
        1.0 if sim < 0.7 else 0.0,
        1.0 if sim < 0.9 else 0.0,
        1.0 if sim >= 0.9 else 0.0,
        1.0 if sim >= 0.95 else 0.0,
    ]


def _target_score_on() -> bool:
    return os.environ.get("REPAIR_TARGET_SCORE", "1") != "0"


def target_score_enabled() -> bool:
    """True when the scored single-pass targeting is active (default). The repair caller
    uses this to decide whether to load reference tracks before picking targets."""
    return _target_score_on()


def _probs(c):
    return [float(p) for p in (c.get("word_probs") or []) if p is not None] or [1.0]


def _logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def _unknown_cap(text, names_lower):
    for k, tok in enumerate(text.split()):
        m = glossary._TOKEN_RE.match(tok)
        if not m or k == 0:
            continue
        core = m.group(2)
        if core[:1].isupper() and len(core) >= 4 and not glossary.is_english(core.lower()) and core.lower() not in names_lower:
            return 1.0
    return 0.0


def target_features(conf, i, gloss, names_lower=None, ref=None):
    """The scoring features of card ``i`` (needs its neighbours, so the whole list).

    ``ref`` is ``(is_dub, reference_text)`` for this card's reference slice, or None when
    the episode has no reference for it; its 10 agreement features are always appended so
    the weight vector has one fixed length.
    """
    c = conf[i]
    if names_lower is None:
        names_lower = {n.lower() for n in gloss["names"]}
    wp = _probs(c)
    text = c.get("text", "")
    dur = max(float(c["end"]) - float(c["start"]), 0.1)
    n = len(text.split())
    mn, mean = min(wp), sum(wp) / len(wp)
    prev_mn = min(_probs(conf[i - 1])) if i else 1.0
    next_mn = min(_probs(conf[i + 1])) if i + 1 < len(conf) else 1.0
    gap = min(abs(float(c["start"]) - float(conf[i - 1]["end"])), 9.0) if i else 9.0
    lp = float(c.get("avg_logprob", 0.0))
    cps = len(text) / dur
    base = [
        lp,
        mn,
        mean,
        sum(p < 0.5 for p in wp),
        sum(p < 0.25 for p in wp),
        n,
        dur,
        cps,
        1.0 if c.get("flag") else 0.0,
        1.0 if glossary.name_suspect(text, gloss) else 0.0,
        _unknown_cap(text, names_lower),
        1.0 if any(ch.isdigit() for ch in text) else 0.0,
        prev_mn,
        next_mn,
        gap,
    ]
    ref_feats = reference_features(text, ref[1] if ref else "", ref[0] if ref else False)
    return (
        base
        + [
            _logit(mn),
            _logit(mean),
            _logit(prev_mn),
            _logit(next_mn),
            min(n, 20),
            math.log1p(n),
            math.log1p(dur),
            math.log1p(cps),
        ]
        + [1.0 if mn < t else 0.0 for t in (0.05, 0.1, 0.2, 0.3, 0.5, 0.7, 0.9)]
        + [lp * lp]
        + ref_feats
    )


def target_score(conf, i, gloss, names_lower=None, ref=None):
    return _TARGET_BIAS + sum(w * x for w, x in zip(_TARGET_WEIGHTS, target_features(conf, i, gloss, names_lower, ref)))


def target_indices(conf, gloss, refs=None):
    """Indices of the cards to repair. Cards carrying ``asr_disagree`` keep that rule; the
    rest use the single-pass score, or ``is_target`` with REPAIR_TARGET_SCORE=0.

    ``refs`` (optional) is a per-card list of ``(is_dub, reference_text)`` from the
    episode's classified reference tracks, same order as ``conf``; None for cards with no
    reference. When omitted (legacy callers / tests) the score runs without reference
    features (the model treats that as "no reference").
    """
    if not _target_score_on():
        return [i for i, c in enumerate(conf) if is_target(c, gloss)]
    names_lower = {n.lower() for n in gloss["names"]}
    out = []
    for i, c in enumerate(conf):
        if (("asr_disagree" in c and _disagree_targeting()) or c.get("no_speech_prob", 1.0) > NSP_MAX) and is_target(c, gloss):
            out.append(i)
        elif target_score(conf, i, gloss, names_lower, (refs[i] if refs is not None else None)) >= TARGET_SCORE_MIN:
            out.append(i)
    return out


def skips_unanchored(ref, gloss=None):
    """Whether a card with reference ``ref`` is refused before the LLM is ever called.

    S-12. Historically this was unconditional: no fansub anchor meant no repair, because
    "the bake-off showed glossary-only repair hallucinates names (Oimo->Zoro) even on
    qwen3:8b" and the deterministic layer was the safe ceiling. That ceiling leaves real
    damage on screen -- measured on One Pace S31E01, 161 targets were refused here and 0
    repaired, and the season carries 6,492 such cards. Among them was `Dothamingo`, which
    `glossary.correct()` cannot reach (difflib 0.800 against a 0.84 cutoff; metaphone T0MNK
    vs TFLMNK) and which therefore nothing in the pipeline could fix.

    Re-running those 161 with the gate open produced 21 repairs, 18 acceptable, including
    `Dothamingo` -> `Doflamingo`. But that is ONE episode of ONE show on ONE model against a
    decision taken on a measured sweep, so the gate stays CONDITIONAL and defaults CLOSED.
    Turning it on is a deliberate act, and `substitutes_a_vouched_name` guards the path it
    opens.

    A2. The gate is now declared PER SHOW, in the glossary, rather than by a global that no
    committed artifact records. The live One Pace library was produced with the env flag
    hand-set; nothing in the repo said so, so a merge pass run from the committed scripts
    skipped every card and rebuilt the srt as raw ASR OVER the shipped repairs (reproduced
    on S31E24: targets=144 repaired=0 skipped_no_ref=144). A show declares
    `unanchored_repair` when the user's copies carry no English subtitles for the Japanese
    audio -- a mainstream configuration for dub-only libraries, not a One Pace quirk.

    The global default stays CLOSED and everything above stays the authority on why: a
    show that declares nothing behaves exactly as it did before."""
    return not ref and not (REPAIR_UNANCHORED or (gloss or {}).get("unanchored_repair"))


def record_unanchored(gloss, stem, targets):
    """Append this episode to the show's no-reference record for the review UI.

    Best-effort by design: the episode already completed, and a read-only or full config
    volume must not turn an observability write into a stage failure.
    """
    show = (gloss or {}).get("glossary_id") or (gloss or {}).get("show") or os.environ.get("SHOW_NAME", "")
    try:
        unanchored.record(show, os.path.basename(stem), targets)
    except Exception as e:  # noqa: BLE001 - observability must never fail the episode
        log("  WARNING could not record unanchored repair state:", e)
