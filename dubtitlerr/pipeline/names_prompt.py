"""The names prompt sent with every piece of audio (#527).

A transcription server that keeps its prompt spells the show's names from it. WhisperX puts it in front
of every chunk, so it holds the title and the names, nothing else. Measured on 24 gold episodes with
large-v3-turbo: names right 67.6% without a prompt, 81.7% with it; word error 7.16% and 6.61%. A library
folder tag in the title ("[tvdbid-123]") took word error to 7.69%, so the caller passes the clean title.

A whisper.cpp server started with ``--max-context 0`` drops the prompt, so sending it there changes nothing.
"""

from __future__ import annotations

import re
from collections import Counter

MARKS = ("?", "!", ".", "...")
NAMES_MAX = 40  # about 200 tokens with a title; the decoder keeps 223


def rank_names(names: list[str], texts: list[str]) -> list[str]:
    """``names`` ordered by how often the episode's translation subtitles say them, most first;
    names never said keep their glossary order after them."""
    blob = " ".join(texts)
    counts = Counter({n: len(re.findall(r"\b" + re.escape(n) + r"\b", blob)) for n in names}) if blob else Counter()
    said = [n for n, c in counts.most_common() if c]
    seen = set(said)
    return said + [n for n in names if n not in seen]


def build_prompt(show: str, ranked: list[str]) -> str:
    """The title, then the names as short spoken lines with the most likely LAST, nearest the audio."""
    names = list(ranked[:NAMES_MAX])
    lines = [f"{n}{MARKS[i % len(MARKS)]}" for i, n in enumerate(reversed(names))]
    return " ".join([f"{show}.", *lines] if show else lines)
