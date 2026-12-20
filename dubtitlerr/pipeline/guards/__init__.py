"""The repair guard chain, split by the question each guard answers.

``tokens``   the comparison primitives (glyphs, words, content tokens, name tokens)
``content``  did the proposal keep, lose or invent meaning?
``names``    did it invent, substitute or mangle a proper name?
``style``    did it break the house cue style (dashes, caps, terminal punctuation)?
``chain``    ``rejecting_guard`` / ``accept_repair`` — the order the guards run in

Public names are re-exported here. Private helpers are imported from their own module
(``guards.tokens``) by the code that needs them, so this file stays an API surface.
``repair`` imports from here; nothing here imports ``repair``.
"""

from dubtitlerr.pipeline.guards.chain import accept_repair, rejecting_guard
from dubtitlerr.pipeline.guards.content import (
    REPLACED_FRACTION,
    REPLACED_MIN_DISTINCT,
    REPLACED_MIN_LOST,
    REPLACED_MIN_WORDS,
    borrowed_from_ref,
    borrowed_phrase_from_ref,
    dropped_content_words,
    fits_card,
    kept_content_words,
    replaced_line,
)
from dubtitlerr.pipeline.guards.names import (
    DUB_VOUCHED_DEFAULT,
    KEEP_NAME_PARTS_DEFAULT,
    PHONETIC_MIN,
    SALVAGE_PAIR_SIMILARITY,
    changes_name_parts,
    dub_name_exemption,
    dub_vouches,
    invents_name,
    name_exemption,
    salvage_name_fixes,
    substitutes_a_vouched_name,
)
from dubtitlerr.pipeline.guards.style import (
    STYLE_CONTINUATION_BREAK,
    STYLE_CONTINUATION_CAP,
    STYLE_TONE_FLATTENED,
    flips_negation,
    is_punct_case_only,
    terminal_punct_changed,
)
from dubtitlerr.pipeline.guards.tokens import MIN_CONTENT_DROP, fold_glyphs

__all__ = [
    "DUB_VOUCHED_DEFAULT",
    "KEEP_NAME_PARTS_DEFAULT",
    "MIN_CONTENT_DROP",
    "PHONETIC_MIN",
    "REPLACED_FRACTION",
    "REPLACED_MIN_DISTINCT",
    "REPLACED_MIN_LOST",
    "REPLACED_MIN_WORDS",
    "SALVAGE_PAIR_SIMILARITY",
    "STYLE_CONTINUATION_BREAK",
    "STYLE_CONTINUATION_CAP",
    "STYLE_TONE_FLATTENED",
    "accept_repair",
    "borrowed_from_ref",
    "borrowed_phrase_from_ref",
    "changes_name_parts",
    "dub_name_exemption",
    "dub_vouches",
    "name_exemption",
    "dropped_content_words",
    "fits_card",
    "flips_negation",
    "fold_glyphs",
    "invents_name",
    "is_punct_case_only",
    "kept_content_words",
    "rejecting_guard",
    "replaced_line",
    "salvage_name_fixes",
    "substitutes_a_vouched_name",
    "terminal_punct_changed",
]
