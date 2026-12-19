"""Which cards are worth repairing.

A card is a target when the ASR was unsure of it and it is plausibly speech: low ``avg_logprob``,
a single wildly-misheard word, a name the glossary flags, above the noise floor on
``no_speech_prob``. The music guard is the subtle half -- ``no_speech_prob`` collapses toward zero
on some backends, so the guard cannot exclude anything and the caller is told so rather than
silently treating music as dialogue.
"""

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
