"""Where the speaker changes, from the episode's own subtitles and, where they don't tell, from the voices (#630).

Any English subtitle track in the file may say who speaks, dub captions included:

* the ``Name`` field of an ASS line,
* a label in the text (``MIRA:`` or ``[Mira]``),
* a dash in front of each speaker's line.

The names are only compared, never shown. The result is a ``turn`` mark on the first word of a new speaker; reflow then
keeps the two apart, or puts them in one card with a dash each (``reflow.turn_merge_ok``, ``presentation.detect_turn``).

Dub captions say the dub's own words, so their changes are found word by word. A translation is worded differently, so
there each of our sentences takes the speaker of the lines shown while it is spoken, and two neighbouring sentences with
different speakers are a change. Measured against captions that mark changes, on 23 episodes of three shows whose
translation names its speakers: 87% of such marks were right and 84% of the changes were found.

Many files say nothing about speakers. There our speech server's voices decide (``generate.heard_voices``): two
neighbouring sentences are two people when each is mostly one voice and the voices differ. The limit was chosen on 34
episodes and checked on 40 others of 10 shows: 91% of the marks were right, 56% of the changes were found.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter
from dataclasses import dataclass

from dubtitlerr.core import artifact_store
from dubtitlerr.pipeline import repair_reference

NAMED_MIN_SPEAKERS = 3  # fewer different names than this say nothing about who speaks
NAMED_MIN_SHARE = 0.6  # of the track's lines
MAX_GAP = 3.0  # seconds between two sentences; further apart they never share a card
EDGE_WORDS = 3  # how far from the change a word may be that both sides have in common
SLACK = 1.0  # seconds a word may have moved between two stages

VOICE_SHARE = 0.7  # of a sentence's time; less, and more than one person may be talking

KIND = "speaker-turns"
VOICES = "voices"

_DASH = re.compile(r"^\s*[-‐-―]\s*(?=\S)")
_LABEL = re.compile(r"^\s*(?:[-‐-―]\s*)?(?:\[([^\]]{2,30})\]|([A-Z][A-Z0-9 .'&-]{1,28}):)(?=\s|$)")
# What a name field or a label can hold besides a person.
_NOT_A_SPEAKER = re.compile(
    r"^(?:signs?|text|titles?|caption|narrat\w*|notes?|songs?|op|ed|lyrics?|default|main|italics?|top|alt|on.?screen|credits?"
    r"|eyecatch|next|preview|actor|name|dialogue)(?:\b|_|\d)|^[\W\d_]+$",
    re.I,
)
# "[sighs]", "[door slams]", "[both]": what is heard, not who speaks.
_SOUND = re.compile(r"(?:s|ing|ed)$|\b(?:music|both|all|crowd|door|bell|phone|laughter)\b", re.I)
_WORD = re.compile(r"[a-z0-9']+")
_SENTENCE_END = re.compile(r"[.?!…][\"'”’)\]]*$")


@dataclass(frozen=True)
class Part:
    """What one person says in one subtitle line. ``speaker`` is a lower-case name, a number for a dashed line, or None."""

    start: float
    end: float
    text: str
    speaker: object


def _person(name: str) -> str | None:
    name = re.sub(r"\s+", " ", name).strip().lower()
    return None if not name or _NOT_A_SPEAKER.match(name) else name


def parts(events) -> list[Part]:
    """The track's lines, cut where a dash or a label starts somebody new. ``speaker`` is None where nothing tells."""
    named = [_person(getattr(e, "speaker", "") or "") for e in events]
    known = [n for n in named if n]
    use_names = len(set(known)) >= NAMED_MIN_SPEAKERS and len(known) >= NAMED_MIN_SHARE * len(named)
    out, dashed = [], 0
    for e, name in zip(events, named, strict=True):
        pieces: list[list] = []  # [text, speaker, starts with a dash]
        for line in e.text.split("\n"):
            m, dash = _LABEL.match(line), bool(_DASH.match(line))
            label = _person(m.group(1) or m.group(2)) if m else None
            if m and m.group(1) and label and _SOUND.search(label):
                label = None
            text = _DASH.sub("", line[m.end() :] if m else line).strip()
            if pieces and not dash and not label:
                pieces[-1][0] += " " + text
            else:
                pieces.append([text, label, dash])
        if len(pieces) > 1 and any(p[2] for p in pieces[1:]):
            for p in pieces:
                dashed += 1
                p[1] = p[1] or dashed
        elif len(pieces) == 1 and use_names:
            pieces[0][1] = pieces[0][1] or name
        size = sum(len(p[0]) for p in pieces) or 1
        at = e.start
        for text, speaker, _dash in pieces:
            end = at + (e.end - e.start) * len(text) / size
            if _WORD.search(text.lower()):
                out.append(Part(at, end, text, speaker))
            at = end
    return sorted(out, key=lambda p: p.start)


def _differ(a, b) -> bool:
    return a is not None and b is not None and a != b


def _norm(text: str) -> list[str]:
    return _WORD.findall(text.lower().replace("’", "'"))


def _align(words: list[dict], lines: list[Part]) -> tuple[dict[int, int], list[int]]:
    """Which of our words each of the track's words is, and where each line starts among the track's words."""
    ours = [(t, i) for i, w in enumerate(words) for t in _norm(str(w.get("text") or ""))]
    theirs, first = [], []
    for p in lines:
        first.append(len(theirs))
        theirs += _norm(p.text)
    first.append(len(theirs))
    at: dict[int, int] = {}
    for blk in difflib.SequenceMatcher(None, [t for t, _ in ours], theirs, autojunk=False).get_matching_blocks():
        for k in range(blk.size):
            at.setdefault(blk.b + k, ours[blk.a + k][1])
    return at, first


def turns_by_words(words: list[dict], lines: list[Part]) -> tuple[set[int], set[int]]:
    """``(turns, same)`` from a track that says the same words as the dub.

    ``turns``: indexes of the words that start a new speaker. ``same``: indexes of words that follow another word of the
    same line, so nobody else starts there."""
    at, first = _align(words, lines)
    out, same = set(), set()
    for n in range(len(lines)):
        got = sorted({at[k] for k in range(first[n], first[n + 1]) if k in at})
        same.update(i for a, b in zip(got, got[1:], strict=False) if b - a <= EDGE_WORDS for i in range(a + 1, b + 1))
        if not n or not _differ(lines[n - 1].speaker, lines[n].speaker):
            continue
        cut = first[n]
        left = next((at[k] for k in range(cut - 1, max(first[n - 1], cut - EDGE_WORDS) - 1, -1) if k in at), None)
        right = next(((at[k], k - cut) for k in range(cut, min(first[n + 1], cut + EDGE_WORDS)) if k in at), None)
        if left is not None and right is not None and left < right[0] <= left + 2 * EDGE_WORDS:
            out.add(max(left + 1, right[0] - right[1]))
    return out, same - out


def _sentences(words: list[dict]) -> list[tuple[int, int]]:
    out, a = [], 0
    for i, w in enumerate(words):
        if i + 1 == len(words) or _SENTENCE_END.search(str(w.get("text") or "").strip()):
            out.append((a, i + 1))
            a = i + 1
    return out


def turns_by_time(words: list[dict], lines: list[Part], least: float = 0.0) -> tuple[set[int], set[int]]:
    """``(turns, same)`` where only the times can be compared: a translation, or the voices.

    A sentence belongs to whoever has the most of its time, if that is more than ``least`` of it. ``same``: the first
    words of sentences that go on with the speaker before."""

    def who(a: int, b: int):
        start, end, share = words[a]["start"], words[b - 1]["end"], Counter()
        for p in lines:
            if p.start >= end:
                break
            if p.end > start:
                share[p.speaker] += min(end, p.end) - max(start, p.start)
        if not share:
            return None
        speaker, time = share.most_common(1)[0]
        return speaker if time > least * (end - start) else None

    said = [(a, b, who(a, b)) for a, b in _sentences(words)]
    out, same = set(), set()
    for (_a, b, left), (c, _d, right) in zip(said, said[1:], strict=False):
        if left is None or right is None or words[c]["start"] - words[b - 1]["end"] >= MAX_GAP:
            continue
        (out if left != right else same).add(c)
    return out, same


def find(words: list[dict], tracks, voices=()) -> set[int]:
    """Indexes of the words where somebody else starts to speak.

    The dub captions decide where they tell: at the changes they mark, and inside a line they give to one person. For the
    rest the translation that names the most of its lines decides, and where that is silent too, the voices."""
    if not words or any(w.get("start") is None or w.get("end") is None for w in words):
        return set()
    told = []
    for t in tracks:
        lines = parts(t.events)
        known = sum(p.speaker is not None for p in lines)
        if known:
            told.append((known, bool(t.dub_like), lines))
    told.sort(key=lambda x: x[0], reverse=True)
    turns, same = next((turns_by_words(words, lines) for _n, dub, lines in told if dub), (set(), set()))
    named, goes_on = next((turns_by_time(words, lines) for _n, dub, lines in told if not dub), (set(), set()))
    heard, _ = turns_by_time(words, [Part(v["start"], v["end"], "", v["voice"]) for v in voices], VOICE_SHARE)
    return turns | (named - same) | (heard - same - goes_on)


def cues(words: list[dict], indexes) -> list[dict]:
    """What is stored: when each new speaker starts, and the word said."""
    return [{"start": words[i]["start"], "text": str(words[i].get("text") or "")} for i in sorted(indexes)]


def mark(words: list[dict], found) -> list[dict]:
    """``words`` with ``turn`` on the ones ``found`` (:func:`cues`) points at; marked words are copies.

    A later stage may have moved a word's start a little, so the nearest same word within ``SLACK`` seconds is meant."""
    out = list(words)
    for cue in found or ():
        want = _norm(str(cue.get("text") or ""))
        near = [
            (abs(w["start"] - cue["start"]), i)
            for i, w in enumerate(words)
            if w.get("start") is not None and abs(w["start"] - cue["start"]) <= SLACK and _norm(str(w.get("text") or "")) == want
        ]
        if near:
            i = min(near)[1]
            out[i] = {**out[i], "turn": True}
    return out


def for_episode(video: str | None, words: list[dict], voices=()) -> list[dict]:
    """The speaker changes the video's own subtitles and the voices show, as :func:`cues`. Empty when none
    tells, or on any failure: a missing dash is a small loss, a failed episode is not."""
    if not video or not words:
        return []
    said = [
        {"start": words[a].get("start"), "text": " ".join(str(w.get("text") or "") for w in words[a:b])}
        for a, b in _sentences(words)
        if words[a].get("start") is not None
    ]
    # reference_tracks also moves a track that runs early or late onto the audio's time
    tracks = repair_reference.reference_tracks(video, said, include_captions=True)
    return cues(words, find(words, tracks, voices))


def stored(stem: str, kind: str = KIND) -> list[dict]:
    """The changes (or the ``VOICES``) generate stored for this episode; none when there are none or they can't be read."""
    try:
        found = artifact_store.get_json(stem, kind)
    except Exception:  # noqa: BLE001 - without marks the cards only miss their dashes
        return []
    return found if isinstance(found, list) else []
