"""Clean a model's reply before anything judges it, the same way on every backend.

Models wrap the same answer differently: a thinking block, the prompt's own "Corrected line:"
label, a chat preamble, markdown emphasis, quotes, a code fence. Judged raw, a correct answer
in a wrapper reads as no answer, and a wrapper the gate cannot see (``**bold**``) ships inside
the subtitle. Only wrappers come off; text inside the line is never touched.
"""

import re

_REASONING = re.compile(r"<(think|thinking|reasoning)>.*?</\1>", re.S | re.I)
_OPEN_REASONING = re.compile(r"<(?:think|thinking|reasoning)>", re.I)
_CLOSE_REASONING = re.compile(r"</(?:think|thinking|reasoning)>", re.I)
_FENCE_LINE = re.compile(r"^\s*```[\w-]*\s*$")
# The labels our own prompts end with, echoed back. Kept to those: "Answer: ..." can be dialogue.
_LABEL = re.compile(r"^\s*(?:corrected line|corrected|output)\s*:\s*", re.I)
_PREAMBLE = re.compile(r"^\s*(?:sure|okay|ok|certainly|of course|here|here's|here is|the corrected)\b.*:\s*$", re.I)
_WRAPS = (("**", "**"), ("__", "__"), ("`", "`"), ("*", "*"), ("_", "_"), ('"', '"'), ("\u201c", "\u201d"))


def strip_reasoning(text):
    """The reply without its reasoning: closed blocks removed, everything before a lone closing tag
    dropped (templates that open the block in the prompt), and "" when an opened block never closed
    (the model was cut off mid-thought). Multi-line answers otherwise stay whole. Anything that is
    not text (a provider's list-of-parts content, None) is no answer."""
    if not isinstance(text, str) or not text:
        return ""
    out = _REASONING.sub("", text)
    closes = list(_CLOSE_REASONING.finditer(out))
    if closes:
        out = out[closes[-1].end() :]
    m = _OPEN_REASONING.search(out)
    if m:
        out = out[: m.start()]
    return out.strip()


def clean_line(line):
    """One line without the wrappers models put around a whole answer: a prompt label, matching
    quotes, emphasis or inline-code markers. A wrapper must enclose the whole line to come off."""
    s = _LABEL.sub("", (line or "").strip(), count=1).strip()
    changed = True
    while changed and s:
        changed = False
        for left, right in _WRAPS:
            n = len(left)
            if len(s) > 2 * n and s.startswith(left) and s.endswith(right) and s[n] not in " " and s[-n - 1] not in " ":
                s = s[n:-n].strip()
                changed = True
                break
    return s.strip('"').strip() if s.startswith('"') or s.endswith('"') else s


def subtitle_line(text):
    """The single-line contract: the one corrected line in a reply, or "" for no answer.

    Reasoning and code fences are removed, a colon-terminated chat preamble before the answer is
    skipped, and the first remaining line is cleaned. Anything after it (a note, an explanation)
    is not part of the subtitle."""
    lines = [ln for ln in strip_reasoning(text).splitlines() if ln.strip() and not _FENCE_LINE.match(ln)]
    if len(lines) > 1 and _PREAMBLE.match(lines[0]):
        lines = lines[1:]
    return clean_line(lines[0]) if lines else ""
