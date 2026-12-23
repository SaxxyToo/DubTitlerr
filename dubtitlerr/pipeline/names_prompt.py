"""The names prompt sent with every piece of audio (#527).

A transcription server that keeps its prompt spells the show's names from it. WhisperX puts it in front
of every chunk, so it holds the title and the names, nothing else. Measured on 24 gold episodes with
large-v3-turbo: names right 67.6% without a prompt, 81.7% with it; word error 7.16% and 6.61%. A library
folder tag in the title ("[tvdbid-123]") took word error to 7.69%, so the caller passes the clean title.

A whisper.cpp server started with ``--max-context 0`` drops the prompt, so sending it there changes nothing.
"""

from __future__ import annotations

import re

from dubtitlerr.glossary import glossary

MARKS = ("?", "!", ".", "...")
NAMES_MAX = 40  # about 200 tokens with a title; the decoder keeps 223


def episode_terms(names: list[str], phrases: list[str], texts: list[str]) -> list[str]:
    """The names, places and terms the episode's translation subtitles say, most said first; nothing they do not (#636).

    ``phrases`` are the glossary's multi-word names and its terms ("transfloration"). One is left out when it is an
    ordinary word ("Light" alone), or when each of its words is said and listed anyway. A lower-case term counts
    however it is written."""
    blob = " ".join(texts)
    terms = [*names, *(p for p in phrases if not glossary.is_ordinary_word(p))]
    counts = {}
    for t in dict.fromkeys(terms):
        counts[t] = len(re.findall(r"(?<!\w)" + re.escape(t) + r"(?!\w)", blob, re.I if t.islower() else 0))
    said = sorted((t for t in counts if counts[t]), key=lambda t: -counts[t])
    single = {t for t in said if " " not in t}
    return [t for t in said if " " not in t or not set(t.split()) <= single]


def build_prompt(show: str, ranked: list[str]) -> str:
    """The title, then the names as short spoken lines with the most likely LAST, nearest the audio."""
    names = list(ranked[:NAMES_MAX])
    lines = [f"{n}{MARKS[i % len(MARKS)]}" for i, n in enumerate(reversed(names))]
    return " ".join([f"{show}.", *lines] if show else lines)
