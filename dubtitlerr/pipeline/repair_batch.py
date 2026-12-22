"""Whole-group proposals for the repair stage — ``REPAIR_BATCH_SIZE``.

Measured on the CSM S01 bench (370 anchored lines, production prompt and gate): five lines
per request returns 2.3–2.8× the repairs per request at 37–49% of the single-line per-line
rate (see docs/free-lane/BATCH-DESIGN.md). On the current model, ten lines per request loses
no accuracy against one and is about three times as fast (#498), so it is the default for an
OpenAI-compatible backend. ``REPAIR_BATCH_SIZE`` set to 0 or 1 turns it off.

Fail-safe by construction: a transport failure, a reply that is not the expected JSON, a
group that comes back short, or a duplicate line index returns NOTHING for that group, and
the caller repairs those lines one at a time exactly as it does with batching off.
"""

import json
import os
import re

from dubtitlerr.core import llm_reply
from dubtitlerr.pipeline import repair_http as rh

RULES = """You repair numbered speech-recognition (ASR) lines from one episode of an English dub.

Rules for every line:
- Fix run-together sentences, missing punctuation, missing capitalisation at a sentence
  start, and obviously garbled ordinary words.
- Change a proper noun only when it is a clear misspelling of a REF spelling listed with
  that line.
- Never insert a name that is not already in the line. Keep wording and length almost
  identical.
- A line that needs no fix comes back EXACTLY as given.
- A REF line is a DIFFERENT translation of the same moment. Use it only to confirm a name
  or a garbled word. Never copy its wording and never include it in your output.

Output one JSON array, one object per input line, in input order, nothing else:
[{"i": 1, "line": "<corrected line>"}, {"i": 2, "line": "<corrected line>"}]
"""

# Shown only when a line in the group has such a word (sound_alikes.py).
PAIRS_RULE = """
A ? line lists words on that line that may be misheard: "heard" / "sounds like" (from the REF). Decide by sense:
write the second word when the line only makes sense with it, and keep the first when the line is fine as it is.
Most of these are fine as they are.
"""
NAMES_RULE = """
A N line gives names the REF has and the line does not. The dub often leaves a name out, so most lines are fine.
Write the name only in place of a word on the line that is that name misheard. Never add it.
"""

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_ARRAY = re.compile(r"\[.*\]", re.S)


DEFAULT_SIZE = 10  # the plan's decided size (#284); 0 or 1 in REPAIR_BATCH_SIZE turns batching off


def size():
    """Lines per request; 0 or 1 means the feature is off."""
    raw = os.environ.get("REPAIR_BATCH_SIZE", "").strip()
    if not raw:
        return DEFAULT_SIZE
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_SIZE
    return max(0, min(n, 20))


def enabled():
    return size() >= 2 and getattr(rh, "REPAIR_BACKEND", "") == "openai"


def prompt(items, names):
    """The request body text for one group. ``items`` are {text, ref, prev, next, pairs, absent}."""
    rules = RULES + (PAIRS_RULE if any(it.get("pairs") for it in items) else "")
    rules += NAMES_RULE if any(it.get("absent") for it in items) else ""
    head = rules + f"\nCorrect spellings (verification only, not a list to insert): {names}.\n\n"
    body = ["LINES (format: <n> | line, <n>R| reference):"]
    for n, it in enumerate(items, 1):
        body.append(f"{n} | {it['text']}")
        if it.get("ref"):
            body.append(f"{n}R| {it['ref']}")
        if it.get("absent"):
            body.append(f"{n}N| " + ", ".join(it["absent"]))
        if it.get("pairs"):
            body.append(f"{n}?| " + "; ".join(f'"{heard}" / "{other}"' for heard, other in it["pairs"]))
    return head + "\n".join(body) + "\n"


def parse(text, n):
    """{1-based index: cleaned line} or None when the reply is not complete and valid."""
    if not text or text == rh.LLM_UNREACHABLE:
        return None
    text = llm_reply.strip_reasoning(text)
    m = _FENCE.search(text)
    if m:
        raw = m.group(1)
    else:
        a = _ARRAY.search(text)
        raw = a.group(0) if a else ""
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, list):
        return None
    out = {}
    for row in data:
        if not isinstance(row, dict):
            return None
        try:
            i = int(row["i"])
        except (KeyError, TypeError, ValueError):
            return None
        line = row.get("line")
        if not isinstance(line, str) or not 1 <= i <= n or i in out:
            return None
        out[i] = llm_reply.clean_line(re.sub(r"^\s*\d+\s*R?\s*\|\s*", "", row.get("line", "").strip()))
    return out if len(out) == n else None


def propose(items, names):
    """One request for the whole group. {0-based index: line} or {} on any failure."""
    if not items or not enabled():
        return {}
    try:
        reply = rh.llm_openai(prompt(items, names), None, raw=True)
    except Exception:  # noqa: BLE001 - a batch must never fail an episode
        return {}
    got = parse(reply, len(items))
    if got is None:
        return {}
    return {n - 1: line for n, line in got.items()}
