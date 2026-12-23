#!/usr/bin/env python3
"""Presentation restoration: punctuation, capitalisation, spacing, house style.

WHAT THIS OWNS
--------------
``presentation`` (P29/P30) decides which words share a card and when that card is
on screen. It deliberately does not touch punctuation or case: those belong here.
The measured result of that split was a library whose *structure* was fixed and
whose *text* was not -- 86 S01E01 sat at 65.2% terminal punctuation and 66.3%
capitalised cards after the structural re-pass, with defects like
``'... your whole crew tomorrow ,'`` (space before the comma), ``'*Screaming*'``
(the source's asterisk sound description) and lowercase sentence starts.

THE OWNER'S RULE, ENFORCED MECHANICALLY
---------------------------------------
Punctuation, capitalisation and spacing may be **added or fixed**.
**Word sequences never change, are never added to, and never lose a word.**

:func:`word_tokens` reduces a line to its ordered alphanumeric tokens -- ASS override blocks, line
escapes, P30's ``- `` turn marker, every punctuation character, case and whitespace
run removed -- and :func:`invariant_ok` compares the two sequences exactly. A change
that would alter one token is not made. :func:`restore_cards` then re-checks the whole
card list and refuses the entire pass if even one card drifted; :func:`apply_file`
re-checks the file's dialogue before replacing bytes. Any word-level diff is a hard
failure, never a warning.

HOUSE STYLE
-----------
Proposed here, and fixture-tested against the live artifact:

  * ellipsis      one character ``…``, no spaces: ``Wait...`` -> ``Wait…``
  * quotes        curly ``“ ”`` (apostrophes inside words stay apostrophes)
  * sound         parenthesised, not asterisks: ``*Screaming*`` -> ``(Screaming)``
  * spacing       no space before ``, . ; : ! ? …``, one space after sentence
                  punctuation, single spaces between words
  * dashes        a spaced ``--`` becomes an em dash ``—``

Parentheses were chosen over italics because the assembled .ass carries signs
through unchanged and an italic override tag inside a dialogue card would have to
survive wrapping, the publish gate's character counts and the review UI. A
parenthesised description is plain text everywhere, which is also how the sampled
86 E01 line already reads once the asterisks are gone.

WHAT IS CHANGED, AND WHAT IS NOT
--------------------------------
Fixed rules only; no model is asked (#650). ``punctuation`` already punctuates the word
list before the cards exist. A second model pass here, over finished cards, was measured
against the official dub captions on 60 episodes: where it left a different mark, it
matched the captions 30 times and the text without it 92 times.

  * spacing and house style, above
  * a SENTENCE-FINAL card (no next card, or the next starts a new sentence) with no mark
    at all gets a period, before any closing quote. A card ending in ``,`` is a deliberate
    continuation and is not touched.
  * a SENTENCE-INITIAL card's first letter is uppercased, and so is the pronoun "I".

A card carrying ASS override tags is a sign/overlay and is left verbatim: its bytes are
presentation, not prose. Cards without an alphanumeric character (music notes) are skipped
for the same reason. ``apply_file`` writes through ``presentation._render`` (only the
Dubtitles events change), and ``apply_episode`` then re-runs the publish gate on the bytes
it wrote and restores the previous file on a refusal.

IN-APP RE-PASS
--------------
``RESTORATION_EPOCH`` is the behaviour stamp, the same discipline as
``presentation.PRESENTATION_EPOCH`` and ``gate_fix.GATE_FIX_EPOCH``: bump it for
every change to what this module does. A delivered episode carries a
``restoration`` store row recording the epoch, the outcome, the counters
and the file's fingerprint; ``--sweep`` (run by ``merge_pass.sh`` after the
presentation sweep) restores any delivered episode whose stamp is missing, older,
or predates the file on disk.

CLI
---
  python3 -m dubtitlerr.pipeline.restoration STEM [--dry-run] [--json] [--force]
  python3 -m dubtitlerr.pipeline.restoration --stale STEM     # 0 = stale, 1 = current, 3 = unusable
  python3 -m dubtitlerr.pipeline.restoration --sweep ROOT...  # every delivered file under the roots
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time

from dubtitlerr.core import names
from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write
from dubtitlerr.pipeline import presentation, reflow

RESTORATION_EPOCH = 3  # not raised when the model pass went (#650): finished episodes keep their text
STAMP_KIND = "restoration"
ELLIPSIS = "\u2026"

_TERM = ".!?\u2026"
_CLAUSE = ",;:—–"
_TRAILING = "\"'”’)]}*"
_ASS_TAG = re.compile(r"\{[^}]*\}")
_LINE_BREAK = re.compile(r"(?:\\N|\\n|\n)")
_TURN = re.compile(r"^\s*-\s+")
_ANY_DASH = re.compile(r"^[-\u2010-\u2015\s]+(?=\S)")
_ALNUM = re.compile(r"[^0-9A-Za-z\u00C0-\u024F]+")


# --- the invariant ------------------------------------------------------------------


_NUMBER_WORDS = {
    "zero": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
    "ten": "10",
}


def word_tokens(text: str) -> tuple[str, ...]:
    """The line's token sequence: case, punctuation, spacing, ASS tags and dashes gone.

    This is the mechanical form of the owner's rule. Alphanumeric runs only, in order,
    casefolded -- so ``"tempo—you"`` is two tokens (the model may punctuate a pause),
    ``"dont"`` and ``"don't"`` are one token (an apostrophe is punctuation), and an ASS
    override block contributes nothing.

    Number words zero through ten compare equal to their digit form. That is the one
    surface change the house style asks for ("three" <-> "3") and it preserves the
    value; ``"two"`` and ``"three"`` still differ, so a wrong number is refused.
    """
    s = _ASS_TAG.sub(" ", str(text or ""))
    s = _LINE_BREAK.sub(" ", s)
    # An apostrophe is punctuation INSIDE a word: removing it must not split the token,
    # or "dont" and "don't" would compare as different words.
    s = re.sub(r"['\u2018\u2019\u02BC]", "", s)
    return tuple(_NUMBER_WORDS.get(t.casefold(), t.casefold()) for t in _ALNUM.sub(" ", s).split())


# Words that are ALSO a different word once an apostrophe goes in or out. The invariant
# treats an apostrophe as punctuation so "dont" -> "don't" passes, but the same rule let
# "well" become "we'll" and "were" become "we're": the letters match, the words do not.
APOSTROPHE_AMBIGUOUS = frozenset({"were", "well", "its", "ill", "shell", "shed", "wed", "hell", "id", "lets", "cant", "wont"})
_WORD_WITH_APOSTROPHES = re.compile(r"[0-9A-Za-z\u00C0-\u024F'\u2018\u2019\u02BC]+")
_APOSTROPHE = re.compile(r"['\u2018\u2019\u02BC]")
_INNER_APOSTROPHE = re.compile(r"[0-9A-Za-z\u00C0-\u024F]['\u2018\u2019\u02BC][0-9A-Za-z\u00C0-\u024F]")


def _apostrophe_marks(text: str) -> list[tuple[str, bool]]:
    """(bare casefolded token, has an apostrophe inside it) per token, aligned with word_tokens."""
    s = _LINE_BREAK.sub(" ", _ASS_TAG.sub(" ", str(text or "")))
    out = []
    for m in _WORD_WITH_APOSTROPHES.finditer(s):
        bare = _APOSTROPHE.sub("", m.group(0))
        if bare:
            out.append((bare.casefold(), bool(_INNER_APOSTROPHE.search(m.group(0)))))
    return out


def toggles_ambiguous_apostrophe(before: str, after: str) -> bool:
    """True when an apostrophe went into or out of a word that is a different word either way."""
    a, b = _apostrophe_marks(before), _apostrophe_marks(after)
    if len(a) != len(b):
        return False  # a different word sequence: word_tokens refuses it already
    return any(x[0] == y[0] and x[0] in APOSTROPHE_AMBIGUOUS and x[1] != y[1] for x, y in zip(a, b))


def invariant_ok(before: str, after: str) -> bool:
    """True only when ``after`` says exactly the same words, in the same order.

    An apostrophe is punctuation (``dont`` -> ``don't`` passes) except where adding or
    removing it makes another word (``well`` <-> ``we'll``, see APOSTROPHE_AMBIGUOUS).
    """
    return word_tokens(before) == word_tokens(after) and not toggles_ambiguous_apostrophe(before, after)


# --- text helpers -------------------------------------------------------------------


def split_lines(text: str) -> list[str]:
    """Display lines. Cards in memory use ``\\n``; raw .ass text uses ``\\N``."""
    return _LINE_BREAK.split(str(text or ""))


def line_marked(line: str) -> bool:
    return bool(_TURN.match(line))


def markerless(line: str) -> str:
    return _TURN.sub("", line, count=1)


def flatten(text: str) -> str:
    return re.sub(r"\s+", " ", " ".join(split_lines(text))).strip()


def first_alpha(text: str) -> str:
    for ch in flatten(_ASS_TAG.sub(" ", str(text or ""))):
        if ch.isalpha():
            return ch
    return ""


def _body(text: str) -> str:
    t = flatten(text).rstrip()
    while t and t[-1] in _TRAILING:
        t = t[:-1].rstrip()
    return t


def ends_terminal(text: str) -> bool:
    return bool(_body(text)) and _body(text)[-1] in _TERM


def _ends_clause(text: str) -> bool:
    return bool(_body(text)) and _body(text)[-1] in _CLAUSE


def is_styled(text: str) -> bool:
    """True when the card carries ASS override tags: a sign/overlay, never rewritten."""
    return bool(_ASS_TAG.search(str(text or "")))


def is_sentence_final(cards: list[dict], i: int) -> bool:
    """A sentence ends at this card: the next card starts a new one (or there is none)."""
    return i + 1 >= len(cards) or first_alpha(cards[i + 1]["text"]).isupper()


def is_sentence_start(cards: list[dict], i: int) -> bool:
    """A new sentence begins here: first card, after a terminal card, or after a turn."""
    if i == 0 or line_marked(split_lines(cards[i]["text"])[0]):
        return True
    return ends_terminal(cards[i - 1]["text"])


# --- house style --------------------------------------------------------------------


def _curly_quotes(t: str) -> str:
    out = []
    prev = ""
    for ch in t:
        if ch == '"':
            out.append("“" if (not prev or prev.isspace() or prev in "([{—") else "”")
        elif ch == "'":
            nxt = t[len(out) + 1] if len(out) + 1 < len(t) else ""
            if prev.isalnum() and (nxt.isalnum() or nxt == ""):
                out.append("'")  # a contraction apostrophe, not a quote
            else:
                out.append("‘" if (not prev or prev.isspace() or prev in "([{—") else "’")
        else:
            out.append(ch)
        prev = out[-1]
    return "".join(out)


def house_style(text: str) -> str:
    """Apply the house style to one card, preserving its word sequence and line layout."""
    raw = str(text or "")
    # Sound descriptions can span a display line break ("*crickets\nchirping*"). Convert
    # them on the whole card, then drop any stray asterisk: a dialogue card never ships
    # one. The words are untouched, so the invariant still holds.
    raw = re.sub(r"\*([^*]+)\*", lambda m: "(" + re.sub(r"(?:\\N|\\n|\n)", " ", m.group(1)) + ")", raw, flags=re.S)
    raw = raw.replace("*", "")
    lines = []
    for line in split_lines(raw):
        marked = line_marked(line)
        body = markerless(line)
        body = _curly_quotes(body)
        body = re.sub(r"\*([^*\n]+)\*", r"(\1)", body)
        body = re.sub(r"\s*\.{3,}\s*", ELLIPSIS, body)
        body = re.sub(r"\s+--\s+", " — ", body)
        body = re.sub(r"[ \t]+", " ", body).strip()
        body = re.sub(r"\(\s*\)", "", body).strip()
        body = re.sub(r"([,;!?\u2026]|:(?![A-Z]))(?=[^\s\d])", r"\1 ", body)  # "Re:Zero" is a title
        body = re.sub(r"(?<!\b[A-Z])\.(?=[A-Z])", ". ", body)  # not inside initials: "U.S.", "J.R."
        body = re.sub(r"\s+([,;:!?\u2026”’]|\.(?!\d))", r"\1", body)  # ".45" keeps its space
        body = re.sub(r"([“‘])\s+", r"\1", body)
        lines.append(("- " if marked else "") + body)
    return "\n".join(lines)


# --- deficiency ---------------------------------------------------------------------


def _words(text: str) -> list[str]:
    return flatten(text).split()


def _spacing_bad(text: str) -> bool:
    flat = flatten(text)
    if re.search(r"\s+(?:[,;:!?\u2026]|\.(?!\d))", flat) or "  " in flat:
        return True
    if re.search(r"(?:^|[\s(\[—])[“\"‘]\s+", flat):
        return True
    return False


def _style_bad(flat: str) -> bool:
    return "*" in flat or "..." in flat


def _runon(flat: str) -> bool:
    return len(_words(flat)) >= 7 and not re.search(r"[,.;:!?\u2026—–]", flat)


def deficiency(cards: list[dict], i: int) -> list[str]:
    """Reasons this card needs restoration; empty means it is well formed."""
    text = cards[i]["text"]
    if is_styled(text):
        return []
    flat = flatten(text)
    if not any(ch.isalnum() for ch in flat):
        return []  # music notes, pure glyphs
    reasons = []
    if _spacing_bad(text):
        reasons.append("spacing")
    if _style_bad(flat):
        reasons.append("style")
    if is_sentence_start(cards, i) and first_alpha(text).islower():
        reasons.append("caps")
    if is_sentence_final(cards, i) and not ends_terminal(text) and not _ends_clause(text):
        reasons.append("terminal")
    if _runon(flat):
        reasons.append("runon")
    return reasons


def findings(cards: list[dict]) -> dict[int, list[str]]:
    out = {}
    for i in range(len(cards)):
        reasons = deficiency(cards, i)
        if reasons:
            out[i] = reasons
    return out


# --- layout -------------------------------------------------------------------------


def _line_groups(text: str) -> list[tuple[bool, int]]:
    """(turn-marked, WORD count) per display line, with the marker excluded.

    Counted with :func:`word_tokens`, not whitespace: a card that arrived with a
    stray space before its punctuation (``'Stop !'``) has two whitespace tokens but
    one word, and the restored line legitimately has one of each.
    """
    return [(line_marked(line), len(word_tokens(markerless(line)))) for line in split_lines(text)]


def relayout(original: str, restored: str) -> str | None:
    """Lay ``restored`` back onto ``original``'s line breaks and turn markers.

    ``None`` means the layout cannot be reconstructed without violating the card's
    shape (a word count moved) or the publish ceilings -- caller refuses the restore.
    """
    groups = _line_groups(original)
    toks = " ".join(markerless(line) for line in split_lines(restored)).split()  # the markers go back on below
    if sum(len(word_tokens(t)) for t in toks) != sum(n for _marked, n in groups):
        return None
    out, at = [], 0
    for marked, n in groups:
        line: list[str] = []
        got = 0
        while at < len(toks) and (got < n or not line):
            tok = toks[at]
            line.append(tok)
            got += len(word_tokens(tok))
            at += 1
            if got >= n:
                break
        said = " ".join(line)
        # the model may write the speaker's dash its own way: one dash a speaker, and it is ours
        out.append("- " + _ANY_DASH.sub("", said) if marked else said)
    if at != len(toks):
        return None
    if max((len(ln) for ln in out), default=0) > presentation.MAX_LINE and not any(marked for marked, _n in groups):
        # An added mark can push a full line over the limit. The break is only layout here (no
        # speaker turn), so move it when that makes every line fit.
        moved = split_lines(reflow.wrap_balance(" ".join(toks)))
        if len(moved) <= reflow.MAX_LINES and max(len(ln) for ln in moved) <= presentation.MAX_LINE:
            out = moved
    text = "\n".join(out)
    if max((len(ln) for ln in out), default=0) > presentation.HARD_LINE:
        return None
    if len(flatten(text)) > presentation.HARD_CHARS:
        return None
    return text


def _fits(text: str) -> bool:
    lines = split_lines(text)
    return max((len(ln) for ln in lines), default=0) <= presentation.HARD_LINE and len(flatten(text)) <= presentation.HARD_CHARS


def capitalize_first(text: str) -> str:
    """Uppercase the first letter of the card (of every turn line), layout untouched."""
    out = []
    for k, line in enumerate(split_lines(text)):
        marked = line_marked(line)
        body = markerless(line)
        if marked or k == 0:
            for j, ch in enumerate(body):
                if ch.isalpha():
                    body = body[:j] + ch.upper() + body[j + 1 :]
                    break
        out.append(("- " if marked else "") + body)
    return "\n".join(out)


_LOW_I = re.compile(r"(?<![A-Za-z])i(?![A-Za-z'\u2019]|\.[A-Za-z])")
_LOW_I_CONTRACTION = re.compile(r"(?<![A-Za-z])i'(?=(?:m|ll|ve|d)(?![A-Za-z]))")


def capitalize_pronouns(text: str) -> str:
    """Uppercase the first-person pronoun and its contractions ("i", "i'm", "i'll",
    "i've", "i'd"). The ASR drops the capital often enough to read as sloppy --
    measured at 0.6-3.0% of cards library-wide, ~11 per Frieren episode. Case is not
    part of the word sequence (word_tokens casefolds), so this is word-preserving and
    the caller re-checks it like every other mechanical edit."""
    out = []
    for line in split_lines(text):
        marked = line_marked(line)
        body = markerless(line)
        body = _LOW_I_CONTRACTION.sub("I'", body)
        body = _LOW_I.sub("I", body)
        out.append(("- " if marked else "") + body)
    return "\n".join(out)


def finish_sentence(text: str) -> str:
    """Put a full stop on a sentence-final card that has no mark at all.

    The conservative default when the transcript supplied no mark:
    a declarative period, placed before any closing quote/bracket. Punctuation only;
    the word sequence is unchanged, which the caller re-checks.
    """
    lines = split_lines(text)
    last = lines[-1]
    body = markerless(last).rstrip()
    at = len(body)
    while at > 0 and body[at - 1] in _TRAILING:
        at -= 1
    lines[-1] = ("- " if line_marked(last) else "") + body[:at] + "." + body[at:]
    return "\n".join(lines)


def _count_punct(text: str) -> int:
    return sum(1 for ch in text if not ch.isalnum() and not ch.isspace())


def _tally(report: dict, before: str, after: str) -> None:
    if first_alpha(before).islower() and first_alpha(after).isupper():
        report["caps_fixed"] += 1
    if flatten(before) != flatten(after) and re.sub(r"\s+", "", before) == re.sub(r"\s+", "", after):
        report["spacing_fixed"] += 1
    report["punct_added"] += max(0, _count_punct(after) - _count_punct(before))
    if _style_bad(flatten(before)) and not _style_bad(flatten(after)):
        report["style_fixed"] += 1


# --- restoration --------------------------------------------------------------------


def restore_cards(cards: list[dict]) -> tuple[list[dict], dict]:
    """Tidy the cards (copy) and return the report. Timings and the card count never change."""
    new = [dict(c) for c in cards]
    report = {
        "cards_checked": len(cards),
        "cards_styled_skipped": sum(1 for c in cards if is_styled(c["text"])),
        "cards_deficient": 0,
        "cards_restored": 0,
        "cards_restored_style": 0,
        "cards_finished_caps": 0,
        "cards_finished_terminal": 0,
        "cards_finished_pronouns": 0,
        "punct_added": 0,
        "caps_fixed": 0,
        "spacing_fixed": 0,
        "style_fixed": 0,
        "invariant_violations": 0,
        "words_preserved": True,
    }
    for i, card in enumerate(cards):
        if not deficiency(cards, i):
            continue
        report["cards_deficient"] += 1
        styled = house_style(card["text"])
        if styled != card["text"] and invariant_ok(card["text"], styled):
            laid = relayout(card["text"], styled)
            if laid is not None:
                new[i]["text"] = laid
                report["cards_restored"] += 1
                report["cards_restored_style"] += 1
                _tally(report, card["text"], laid)

    # Punctuation is added only where the sentence
    # ends and the card has no mark at all; the first letter of a sentence start is
    # uppercased. Both are word-preserving by construction and re-checked below.
    for i in range(len(new)):
        if is_sentence_start(new, i):
            capped = capitalize_first(new[i]["text"])
            if capped != new[i]["text"] and invariant_ok(new[i]["text"], capped) and _fits(capped):
                _tally(report, new[i]["text"], capped)
                new[i]["text"] = capped
                report["cards_restored"] += 1
                report["cards_finished_caps"] += 1
        if is_sentence_final(new, i) and not ends_terminal(new[i]["text"]) and not _ends_clause(new[i]["text"]):
            finished = finish_sentence(new[i]["text"])
            if invariant_ok(new[i]["text"], finished) and _fits(finished):
                _tally(report, new[i]["text"], finished)
                new[i]["text"] = finished
                report["cards_restored"] += 1
                report["cards_finished_terminal"] += 1
        pron = capitalize_pronouns(new[i]["text"])
        if pron != new[i]["text"] and invariant_ok(new[i]["text"], pron) and _fits(pron):
            _tally(report, new[i]["text"], pron)
            new[i]["text"] = pron
            report["cards_restored"] += 1
            report["cards_finished_pronouns"] += 1

    # Belt to the per-card guard's braces: if ANY card's word sequence moved, the whole
    # pass is refused and the caller gets the original list. This must be impossible; a
    # failure here is a bug, not a quality trade.
    for i in range(len(cards)):
        if not invariant_ok(cards[i]["text"], new[i]["text"]):
            report["invariant_violations"] += 1
    if report["invariant_violations"]:
        report["words_preserved"] = False
        return [dict(c) for c in cards], report
    joined_before = " ".join(" ".join(word_tokens(c["text"])) for c in cards)
    joined_after = " ".join(" ".join(word_tokens(c["text"])) for c in new)
    if joined_before != joined_after:  # reordering across cards
        report["invariant_violations"] += 1
        report["words_preserved"] = False
        return [dict(c) for c in cards], report
    report["deficient_remaining"] = len(findings(new))
    return new, report


# --- file apply ---------------------------------------------------------------------


def _fingerprint(path: str) -> dict:
    try:
        st = os.stat(path)
    except OSError:
        return {}
    try:
        with open(path, "rb") as f:
            digest = hashlib.sha256(f.read()).hexdigest()
    except OSError:
        digest = ""
    return {"size": st.st_size, "mtime": round(st.st_mtime, 3), "sha256": digest}


def restorable_path(stem: str) -> str | None:
    return presentation.episode_path(stem)


def apply_file(path: str, dry_run: bool = False) -> tuple[dict, bool]:
    """Restore one subtitle file; writes only when the result differs and is safe."""
    lines, events, fields = presentation.read_ass(path) if names.is_ass(path) else presentation.read_srt(path)
    if not events:
        return {"skipped": "no dialogue events"}, False
    cards = [{"start": e["start"], "end": e["end"], "text": e["text"]} for e in events]
    new_cards, report = restore_cards(cards)
    report["cards_before"] = len(cards)
    report["cards_after"] = len(new_cards)
    if not report.get("words_preserved", True):
        report["outcome"] = "invariant-violated"
        report["skipped"] = "word sequence would change"
        return report, False
    changed = sum(1 for a, b in zip(new_cards, cards) if a["text"] != b["text"])
    report["changed_cards"] = changed
    if not changed:
        report["outcome"] = "clean"
        return report, False
    if dry_run:
        report["outcome"] = "would-restore"
        return report, False
    text = presentation._render(path, lines, events, fields, new_cards)
    atomic_write(path, lambda f: f.write(text), mode=MODE_KEEP)
    report["outcome"] = "restored"
    return report, True


def read_stamp(stem: str) -> dict:
    from dubtitlerr.core import artifact_store

    doc = artifact_store.get_json(stem, STAMP_KIND)
    return doc if isinstance(doc, dict) else {}


def is_stale(stem: str) -> bool:
    """True when this delivered episode has not been restored under this epoch/file."""
    stamp = read_stamp(stem)
    try:
        epoch = int(stamp.get("epoch"))
    except (TypeError, ValueError):
        return True
    # A HIGHER epoch is a newer behaviour (the zero-ten rule stamped 4 under v0.5.1);
    # treat it as current on a downgrade instead of re-restoring the one episode that
    # already has it. Only an older/unknown epoch is stale.
    if epoch < RESTORATION_EPOCH:
        return True
    path = stamp.get("path")
    if not path:
        return True
    current = _fingerprint(path)
    return bool(current) and current.get("sha256") != stamp.get("sha256")


def _write_stamp(stem: str, path: str, report: dict, outcome: str) -> None:
    from dubtitlerr.core import artifact_store

    doc = {
        "epoch": RESTORATION_EPOCH,
        "at": time.time(),
        "outcome": outcome,
        "path": path,
        "counters": {k: v for k, v in report.items() if isinstance(v, int)},
        **_fingerprint(path),
    }
    artifact_store.put_text(stem, STAMP_KIND, json.dumps(doc, indent=1))


def apply_episode(stem: str, dry_run: bool = False, force: bool = False) -> dict:
    """One in-app re-pass for a delivered episode: structure, restore, re-gate, stamp."""
    if not dry_run and presentation.is_stale(stem):
        # The sentence units are this stage's input: make sure the file has its P29
        # pass before restoring text on top of it (also covers a new delivery that the
        # delivered-file sweep never saw).
        presentation.apply_episode(stem)
    path = restorable_path(stem)
    if not path:
        return {"outcome": "no-artifact"}
    if not force and not dry_run and not is_stale(stem):
        return {"outcome": "no-op", "stamp_current": True, "path": os.path.basename(path)}
    backup = None
    if not dry_run:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                backup = f.read()
        except OSError:
            backup = None
    from dubtitlerr.pipeline import publish_gate

    try:
        duration = publish_gate.video_duration(stem)
    except Exception:  # noqa: BLE001 - a missing duration only drops the tail clamp
        duration = None
    # The verdict this episode arrived with. Restoring the previous bytes is only correct
    # when this pass makes the gate WORSE; a refusal the input already carried belongs to
    # the stage downstream that repairs it, not to a rollback that discards the text work.
    fails_before = publish_gate.evaluate(publish_gate.load_cues(stem)[1], duration) if backup is not None else []
    report, changed = apply_file(path, dry_run=dry_run)
    report["path"] = os.path.basename(path)
    if not changed:
        report.setdefault("outcome", "clean")
        if not dry_run:
            _write_stamp(stem, path, report, report["outcome"])
        return report

    fails = publish_gate.evaluate(publish_gate.load_cues(stem)[1], duration)
    worse = publish_gate.regressions(fails_before, fails)
    if worse:
        if backup is not None:
            atomic_write(path, lambda f: f.write(backup), mode=MODE_KEEP)
        report["outcome"] = "regressed"
        report["fails"] = worse
        report["pre_existing_fails"] = fails_before
        if not dry_run:
            _write_stamp(stem, path, report, "regressed")
        return report
    if fails:
        report["pre_existing_fails"] = fails
    report["outcome"] = "restored"
    if not dry_run:
        _write_stamp(stem, path, report, "restored")
    return report


def sweep(roots: list[str], dry_run: bool = False, limit: int | None = None) -> dict:
    """Restore every delivered episode under ``roots`` whose stamp is stale."""
    from dubtitlerr.core import artifact_store, common, merge_scope

    scope = merge_scope.load()  # a request's season/episodes with LIBRARY_SWEEP off (#401)
    stems = set()
    for root in roots:
        # The `done` artifact is keyed by the logical media stem (the video path without
        # its extension), so the store answers this directly. No out_for(): the stamp is
        # not a write that moves to OUTPUT_ROOT, and mapping the stem here would look up a
        # key nothing writes.
        found = set(artifact_store.stems(root=root, kind="done"))
        mapped = common.out_for(root)
        if mapped != root:
            found.update(artifact_store.stems(root=mapped, kind="done"))
        stems.update(merge_scope.filter_show(found, root, scope))
    ordered = sorted(stems)
    if limit:
        ordered = ordered[:limit]
    out = {"scanned": len(ordered), "stale": 0, "restored": 0, "noop": 0, "skipped": 0, "failed": 0, "results": []}
    stale = (stem for stem in ordered if is_stale(stem))
    for stem in common.claimed_sweep(stale, out, dry_run):
        if not is_stale(stem):
            continue
        out["stale"] += 1
        try:
            rep = apply_episode(stem, dry_run=dry_run)
        except Exception as e:  # noqa: BLE001 - one bad episode must not stop the sweep
            out["failed"] += 1
            out["results"].append({"stem": os.path.basename(stem), "outcome": f"error: {e}"})
            continue
        oc = rep.get("outcome")
        if oc == "restored":
            out["restored"] += 1
        elif oc in ("clean", "no-op", "would-restore"):
            out["noop"] += 1
        else:
            out["skipped"] += 1
        out["results"].append({"stem": os.path.basename(stem), "outcome": oc, "counters": rep})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Restore punctuation, capitalisation, spacing and house style.")
    ap.add_argument("stem", nargs="?", help="episode stem (no extension)")
    ap.add_argument("--stale", action="store_true", help="0 = stale, 1 = current, 3 = unusable")
    ap.add_argument("--sweep", nargs="*", metavar="ROOT", help="restore every stale delivered episode under these roots")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="re-run even when the epoch stamp is current")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--limit", type=int)
    args = ap.parse_args(argv)

    if args.sweep is not None:
        roots = args.sweep or ([args.stem] if args.stem else [])
        if not roots:
            print("restoration: --sweep needs at least one root", file=sys.stderr)
            return 2
        result = sweep(roots, dry_run=args.dry_run, limit=args.limit)
        if args.json:
            print(json.dumps(result, indent=1))
        else:
            print(
                f"restoration: scanned={result['scanned']} stale={result['stale']} "
                f"restored={result['restored']} noop={result['noop']} skipped={result['skipped']} "
                f"failed={result['failed']}"
            )
        return 0
    if not args.stem:
        ap.print_help()
        return 2
    if args.stale:
        if not restorable_path(args.stem):
            return 3
        print("stale" if is_stale(args.stem) else "current")
        return 0 if is_stale(args.stem) else 1
    report = apply_episode(args.stem, dry_run=args.dry_run, force=args.force)
    if args.json:
        print(json.dumps(report, indent=1))
    else:
        print(
            f"restoration: {report.get('outcome')} cards={report.get('cards_before')} "
            f"deficient={report.get('cards_deficient')} restored={report.get('cards_restored')} "
            f"caps={report.get('caps_fixed')} punct={report.get('punct_added')} "
            f"spacing={report.get('spacing_fixed')} style={report.get('style_fixed')}"
        )
    return 0 if report.get("outcome") not in ("invariant-violated", "regressed") else 1


if __name__ == "__main__":
    raise SystemExit(main())
