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
from dubtitlerr.pipeline.guards.tokens import MIN_CONTENT_DROP, fold_glyphs

__all__ = [
    "MIN_CONTENT_DROP",
    "REPLACED_FRACTION",
    "REPLACED_MIN_DISTINCT",
    "REPLACED_MIN_LOST",
    "REPLACED_MIN_WORDS",
    "borrowed_from_ref",
    "borrowed_phrase_from_ref",
    "dropped_content_words",
    "fits_card",
    "fold_glyphs",
    "kept_content_words",
    "replaced_line",
]
