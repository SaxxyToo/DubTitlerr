"""Join words a transcription server cut in two ("me m|isa", "dev|oured").

A whisper.cpp server sends words in pieces and marks the start of a word with a leading space. A piece
without one is not proof of a cut: "the|moon" are two words. So two pieces are joined only where a cut is
known to be missed, and only when what is left apart is not a word:

* at the end of a segment. The server cuts segments between pieces, not between words.
* after a word that starts with the same letters ("me m|isa"). Transcripts stored before #450 were joined
  by a rule that stopped there.

Measured against the dub's captions on 66 stored transcripts (#450): 227 joins, wrong words 11,960 to
11,579, names right 2,303 to 2,379 of 3,743. One join was clearly wrong ("break|through").
"""

MAX_PAUSE = 1.0  # seconds between the two pieces; a word is not spoken across a longer pause


def _core(text):
    return "".join(ch for ch in text.lower().replace("’", "'") if ch.isalnum() or ch == "'").strip("'")


def _heard_whole(words):
    """The words this transcript has in one piece elsewhere: names no English word list knows."""
    after = [*words[1:], None]
    return {_core(w["text"]) for w, n in zip(words, after) if w["text"][:1].isspace() and (n is None or n["text"][:1].isspace())}


def _cut(words, i, is_word, whole):
    """Whether ``words[i]`` is the rest of the word before it."""
    prev, piece = words[i - 1], words[i]
    head, tail = prev["text"], piece["text"]
    if not (head[-1:].isalpha() and head.isascii() and tail[:1].islower() and tail.isascii()):
        return False
    first, second = _core(head), _core(tail)
    # A word list holds every single letter, but only two of them are words. It holds no contractions.
    known = first in ("a", "i") or (len(first) > 1 and ("'" in first or is_word(first) or first in whole))
    if prev.get("seg") != piece.get("seg"):
        if piece["start"] - prev["end"] > MAX_PAUSE:
            return False
        return is_word(first + second) or first + second in whole or not (known or is_word(second))
    before = words[i - 2] if i > 1 else None
    if not before or before.get("seg") != prev.get("seg") or not _core(before["text"]).startswith(first):
        return False
    return not known or not is_word(second)


def join(words, is_word):
    """``words`` with the cut ones joined. The input is not changed; ``is_word(lowercase)`` knows ordinary words."""
    if not any(w["text"][:1].isspace() for w in words):
        return words  # this server never sends the space, so a missing one means nothing
    whole = _heard_whole(words)
    out = []
    for w in words:
        out.append(w)
        if len(out) > 1 and _cut(out, len(out) - 1, is_word, whole):
            tail, head = out.pop(), out.pop()
            out.append(
                {
                    **head,
                    "text": head["text"] + tail["text"],
                    "end": max(head["end"], tail["end"]),
                    "prob": min(head.get("prob", 1.0), tail.get("prob", 1.0)),
                }
            )
    return out
