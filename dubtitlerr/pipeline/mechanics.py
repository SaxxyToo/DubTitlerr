#!/usr/bin/env python3
"""Mechanical text rules, and an audit that says which of them would fire on real cards.

Why this module exists
----------------------
Every mechanical typography fix in this pipeline is done by the repair model today: a doubled
comma, a missing space after a question mark, a lowercase ``i`` standing alone. That works, but
it costs tokens, varies between runs, and -- the part that matters -- leaves us unable to say
*which kind* of mechanical error is actually present in delivered cards. Subtitle Edit ships 40
deterministic fixes (``src/libse/Forms/FixCommonErrors/``, MIT) and shows a report-mode count
for each before a user enables it; this module is the audit half of that, ported small.

Two rules govern what is in here:

* **Mechanical only.** A rule may change punctuation, spacing or case; it may never decide that
  a sentence ended, insert a comma, or reword. Those are the repair model's job, and a rule that
  guesses them is how a verbatim dubtitle stops matching what the dub says.
* **Official captions are the control.** :func:`audit` is run over the sourced-caption lane as
  well as our own output (see ``tools/mechanics_audit.py``). A rule that fires on the official
  captions disagrees with the target and is dropped, not ported.

Each rule works on a *plain run*: the text between override blocks, with ``\\N`` breaks already
split out, so an ASS tag can never be rewritten by a spacing rule. :func:`audit` handles the
event text as a whole and reports the rules that would change it.

``presentation.apply_mechanics`` runs the rules marked as fixes on every card (#467); the audit tool
reports all of them.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

# Any override block. Its contents are never text, so no rule may see them.
_TAG = re.compile(r"\{[^}]*\}")
# ASS hard break (\N) and soft break (\n), plus the newline a stripped override block leaves
# behind -- each side is its own line, and a run must never straddle two of them.
_BREAK = re.compile(r"\\[Nn]|\n")

# Words whose trailing period does not end a sentence, so the next letter stays lowercase.
# The same list Subtitle Edit keeps in Dictionaries/en_NoBreakAfterList.xml, extended with the
# latin abbreviations English dialogue actually carries.
_NO_SENTENCE_END = frozenset("mr mrs ms dr prof st jr sr vs etc e.g i.e a.m p.m no vol fig".split())

_QUOTE_OR_BRACKET = "\"'”’)]"


@dataclass(frozen=True)
class Rule:
    """One mechanical fix: a name, the reason it exists, and the function that applies it.

    ``applies`` False marks a rule that is a *flag*, not a fix: it fires on a real defect the
    rule cannot repair, and "fixing" it would hide the defect or make the text worse. The
    library run is what separated the two -- see each rule's note.
    """

    name: str
    why: str
    fix: Callable[[str], str]
    applies: bool = True


def _sentence_case(text: str) -> str:
    """Capitalise the first letter after a sentence-ending mark inside one line."""

    def upper(match: re.Match[str]) -> str:
        head = text[: match.start(2)].rstrip()
        word = re.search(r"([A-Za-z.]+)\.$", head)
        if word and word.group(1).lower().strip(".") in _NO_SENTENCE_END:
            return match.group(0)
        return match.group(1) + match.group(2).upper()

    return re.sub(r"([.!?][\"'”’)\]]?\s+)([a-z])", upper, text)


def _missing_space_after_punct(text: str) -> str:
    """Put a space after ``, ? ! :`` when a letter runs straight into it. A colon before a capital is
    left alone: it is as likely a title ("Re:Zero").

    Digits are excluded on both sides: ``12:30`` and ``3.5`` are not words running together,
    and ``1,000`` must not become ``1, 000``.
    """
    text = re.sub(r"(?<=[^\s\d])([,?!]|:(?![A-Z]))(?=[A-Za-z])", r"\1 ", text)
    return text


def _comma_run(text: str) -> str:
    """Collapse a run of commas (``,,`` or ``, ,``) to one."""
    return re.sub(r"\s*,\s*(?:,\s*)+", ", ", text)


def _space_before_punct(text: str) -> str:
    """Remove the space before ``, . ; : ! ?`` that a typist's finger leaves behind, but not before a
    decimal (``a .45``)."""
    return re.sub(r"[ \t]+([,;:!?]|\.(?!\d))", r"\1", text)


def _double_space(text: str) -> str:
    """Collapse runs of spaces inside a line."""
    return re.sub(r"[ \t]{2,}", " ", text)


def _lone_lower_i(text: str) -> str:
    """Capitalise a standalone lowercase ``i`` and the contractions it starts."""
    text = re.sub(r"(?<![A-Za-z'’])i(?=[’'](?:m|ll|ve|d)\b)", "I", text)
    return re.sub(r"(?<![A-Za-z'])i(?![A-Za-z'’]|\.e\b)", "I", text)  # "i.e." is not the pronoun


def _uppercase_i_inside_word(text: str) -> str:
    """Lowercase an ``I`` wedged between lowercase letters (``whIch`` -> ``which``)."""
    return re.sub(r"(?<=[a-z])I(?=[a-z])", "i", text)


def _double_apostrophe(text: str) -> str:
    """Two apostrophes in a row are one quote mark, not two apostrophes."""
    return text.replace("''", "'")


def _ellipsis_run(text: str) -> str:
    """A run of three or more periods is Netflix's single ellipsis character (U+2026)."""
    return re.sub(r"\.{3,}", "\u2026", text)


def _ellipsis_overlong(text: str) -> str:
    """Four or more periods are always an ellipsis plus strays; report them separately."""
    return re.sub(r"\.{4,}", "\u2026", text)


def _leading_dots(text: str) -> str:
    """A line never opens with dots or an ellipsis (leading spaces are kept: they are not this rule)."""
    return re.sub(r"^(\s*)[.\u2026]+", r"\1", text)


def _double_greater(text: str) -> str:
    """Teletext's ``>>`` continuation marker is not part of the line."""
    return re.sub(r"^\s*>>\s*", "", text)


def _paren_space(text: str) -> str:
    """No space inside brackets: ``( yes )`` -> ``(yes)``.

    Only brackets. A space before a quote is almost always correct (``She said, "…"``), so
    the quote half of Subtitle Edit's rule is deliberately not ported.
    """
    text = re.sub(r"\(\s+", "(", text)
    return re.sub(r"\s+\)", ")", text)


RULES: tuple[Rule, ...] = (
    # Report-only: the library's hits are a stray period the punctuation stage inserted
    # mid-sentence ("a big attack through. the crowd"), and capitalising "the" would hide the
    # defect while leaving the sentence broken. The defect is the period, not the case.
    Rule(
        "caps_after_period",
        "a lowercase letter after a period inside one line (usually a stray period)",
        _sentence_case,
        applies=False,
    ),
    Rule("comma_run", "a doubled or spaced comma", _comma_run),
    Rule("space_before_punct", "a space before , . ; : ! ?", _space_before_punct),
    Rule("missing_space_after_punct", "a letter running into , ? ! :", _missing_space_after_punct),
    Rule("double_space", "two spaces inside a line", _double_space),
    Rule("lone_lower_i", "a standalone lowercase i / i'm", _lone_lower_i),
    # Report-only: fires on names as readily as on typos ("McIntyre" -> "Mcintyre").
    Rule("uppercase_i_inside_word", "an I between lowercase letters (name or typo)", _uppercase_i_inside_word, applies=False),
    Rule("double_apostrophe", "two apostrophes in a row", _double_apostrophe),
    Rule("ellipsis_run", "three or more periods (Netflix: single U+2026)", _ellipsis_run),
    Rule("ellipsis_overlong", "four or more periods", _ellipsis_overlong),
    # Report-only: the library's hits are mostly a card whose whole text is "." -- that card
    # belongs to presentation's junk filter, and emptying it here would leave an empty event.
    Rule("leading_dots", "a line opening with dots (a '.'-only card is presentation's to drop)", _leading_dots, applies=False),
    Rule("double_greater", "a teletext >> continuation marker", _double_greater),
    Rule("paren_space", "a space inside brackets", _paren_space),
)

# Italics are structural, so this is audited on the event rather than per plain run. Only the
# HTML form counts: an ASS ``\i1`` is scoped to its own event and cannot leak into the next
# card, so "unbalanced" ``\i1`` is normal in a sign or song line (measured: all 62 hits on the
# library's signs were this shape, and none of them render wrong). An ``<i>`` in an SRT or a
# WebVTT line has no such scope and does.
_ITALIC_ON = re.compile(r"<i>", re.IGNORECASE)
_ITALIC_OFF = re.compile(r"</i>", re.IGNORECASE)

ITALIC_RULE = "unclosed_italic"


def is_typeset(text: str) -> bool:
    """True for per-character typesetting or karaoke, which no text rule may touch.

    A fansub sign is written one character per event-with-override-block::

        {\\fad(150,150)\\pos(960,1020)\\blur0.6}A {*\\c&HE0E8EA&}c{*\\c&HDAE5E8&}r{*\\c&HD3E2E6&}a{*...}

    Stripping the blocks leaves runs of single letters, and "i" among them is a glyph, not the
    English pronoun -- which is exactly how a case rule would damage a sign. Measured on the
    library: the events that carry a lowercase ``i`` are mostly this shape (see the audit's
    ``typeset`` counter), so the rules skip them instead of rewriting them.
    """
    if len(_TAG.findall(text)) < 4:
        return False
    runs = [run.strip() for run in _BREAK.split(_TAG.sub("\n", text)) if run.strip()]
    if not runs:
        return False
    return sum(1 for run in runs if len(run) == 1) * 2 >= len(runs)


def plain_runs(text: str) -> list[str]:
    """The visible runs of one event's text: tags and ``\\N`` breaks removed, order kept."""
    runs = _BREAK.split(_TAG.sub("\n", text))
    return [run for run in runs if run]


def apply(text: str, only: tuple[str, ...] | None = None) -> tuple[str, dict[str, int]]:
    """Run the rules over one event and give the text back with its tags and breaks intact.

    ``only`` limits the pass to named rules (a caller may want just ``lone_lower_i``); the
    default is every text rule. Returns the new text and a per-rule count of the runs each
    changed, so a caller's report says what the pass did rather than that it ran.

    Idempotent: every rule's output is a fixed point of itself, which the tests pin. Italics
    are not applied -- that rule is structural and only reports.
    """
    wanted = [rule for rule in RULES if rule.applies and (only is None or rule.name in only)]
    if not wanted or is_typeset(text):
        return text, {}
    pieces = re.split(r"(\{[^}]*\}|\\[Nn])", text)
    counts: dict[str, int] = {}
    for index, piece in enumerate(pieces):
        if not piece or piece.startswith("{") or piece in ("\\N", "\\n"):
            continue
        for rule in wanted:
            fixed = rule.fix(piece)
            if fixed != piece:
                counts[rule.name] = counts.get(rule.name, 0) + 1
                piece = fixed
        pieces[index] = piece
    return "".join(pieces), counts


def is_unclosed_italic(text: str) -> bool:
    """True when an event turns italics on more often than it turns them off."""
    return len(_ITALIC_ON.findall(text)) > len(_ITALIC_OFF.findall(text))


def audit(text: str) -> dict[str, tuple[str, str]]:
    """Which rules would change this event, and the first run each of them changes.

    Returns ``{rule name: (before, after)}`` with the *first* firing run, which is enough to
    count a paragraph per rule (Subtitle Edit's unit) and to show a reviewer one example.
    """
    hits: dict[str, tuple[str, str]] = {}
    if is_typeset(text):
        return hits
    for run in plain_runs(text):
        for rule in RULES:
            if rule.name in hits:
                continue
            fixed = rule.fix(run)
            if fixed != run:
                hits[rule.name] = (run, fixed)
    if is_unclosed_italic(text):
        mark = _ITALIC_ON.search(text).group(0)
        hits[ITALIC_RULE] = (f"{mark} opens {len(_ITALIC_ON.findall(text))}", f"closes {len(_ITALIC_OFF.findall(text))}")
    return hits


def applies(name: str) -> bool:
    """True when a rule is a fix rather than a flag. Unknown names count as fixes."""
    for rule in RULES:
        if rule.name == name:
            return rule.applies
    return True


def rule_names() -> tuple[str, ...]:
    """Every audited rule, in report order."""
    return tuple(rule.name for rule in RULES) + (ITALIC_RULE,)
