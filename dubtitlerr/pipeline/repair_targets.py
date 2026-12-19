"""Which cards are worth repairing.

A card is a target when the ASR was unsure of it and it is plausibly speech: low ``avg_logprob``,
a single wildly-misheard word, a name the glossary flags, above the noise floor on
``no_speech_prob``. The music guard is the subtle half -- ``no_speech_prob`` collapses toward zero
on some backends, so the guard cannot exclude anything and the caller is told so rather than
silently treating music as dialogue.
"""

import math
import os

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
# ASR pass provides, fitted on 101,824 cards from 257 episodes scored against their dub captions:
# label = the card holds a wrong or extra word (what repair can fix). Validated holding out one
# show at a time: at the same 21% of cards the confidence rule selects, 41.5% of picked cards
# are wrong (rule: 30.4%) and 55% of fixable-wrong cards are caught (rule: 41%); better on all
# 13 shows. Feature order matches _TARGET_WEIGHTS; the scaler is folded into the weights.
_TARGET_WEIGHTS = (
    -6.05029,
    -1.97718,
    4.69975,
    0.253311,
    0.0264082,
    0.00758288,
    -0.175364,
    -0.000533387,
    -0.807316,
    0.447203,
    0.610771,
    0.974735,
    -0.276131,
    -0.509922,
    -0.0511796,
    0.596882,
    -0.78868,
    -0.00897868,
    0.0131837,
    0.00801201,
    1.18643,
    0.716502,
    0.18488,
    0.51363,
    -0.310054,
    -0.344984,
    -0.0062269,
    0.0352196,
    -0.0122149,
    -0.00880956,
    -1.59475,
)
_TARGET_BIAS = -6.26771
TARGET_SCORE_MIN = float(os.environ.get("REPAIR_TARGET_SCORE_MIN", "-1.177"))


def _target_score_on() -> bool:
    return os.environ.get("REPAIR_TARGET_SCORE", "1") != "0"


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


def target_features(conf, i, gloss, names_lower=None):
    """The scoring features of card ``i`` (needs its neighbours, so the whole list)."""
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
    )


def target_score(conf, i, gloss, names_lower=None):
    return _TARGET_BIAS + sum(w * x for w, x in zip(_TARGET_WEIGHTS, target_features(conf, i, gloss, names_lower)))


def target_indices(conf, gloss):
    """Indices of the cards to repair. Cards carrying ``asr_disagree`` keep that rule; the
    rest use the single-pass score, or ``is_target`` with REPAIR_TARGET_SCORE=0."""
    if not _target_score_on():
        return [i for i, c in enumerate(conf) if is_target(c, gloss)]
    names_lower = {n.lower() for n in gloss["names"]}
    out = []
    for i, c in enumerate(conf):
        if ("asr_disagree" in c and _disagree_targeting()) or c.get("no_speech_prob", 1.0) > NSP_MAX:
            if is_target(c, gloss):
                out.append(i)
        elif target_score(conf, i, gloss, names_lower) >= TARGET_SCORE_MIN:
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
