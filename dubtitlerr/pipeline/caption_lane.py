"""Caption lane (#360): when the release carries the dub's own English captions, use their words.

About one episode in five ships an embedded English track that captions the dub itself
(streaming CC / "Dubtitle" / "Dub (SDH)"). Measured on the gold set (2026-12-20, 243
episodes, 11 dubbed shows): our raw transcript differs from those captions by 5-16% of
words, repair closes under a point of that, and the captions themselves deviate from the
audio on at most about 1-2 words in 100 in most shows (4 in 100 at the worst); the owner's
blind listening put the captions right on 28 of 37 decisive contested lines, ours on 4.

The lane keeps everything that makes our cards good and swaps only the words:

* the caption track is chosen by :mod:`dubtitlerr.core.reftracks` and must be confirmed by
  measurement -- its word-bigram overlap with this episode's own transcript at or above
  ``reftracks.OVERLAP_MIN`` (a title alone is not enough);
* sound tags and song cues are removed (signs and songs stay in the release's own tracks,
  #299); speaker labels (``NAME:``) are kept where the captions put them (#411): a label is
  never spoken, so it is not aligned to the transcript and takes its unit's first spoken
  word's start, at zero width, so it never moves a card;
* every caption word takes its time from the transcript word it lines up with; a caption word
  the transcript missed is spread over its own cue's window between its timed neighbours;
* each caption cue -- split again at a speaker-turn dash or speaker label -- becomes one
  "segment", so the normal reflow, onset trim and turn detection see the captions' own
  sentence and speaker structure.

The result is a word list in the transcript's own shape, so the text tier
(``generate.text_stages``) and the presentation re-pass treat it exactly like ASR output.
On the gold set the lane's text matched the captions to within 0.5% (normalisation only),
97.9% of its cards passed every presentation rule, and card starts were identical to
current main on the same 54,497 caption cues.

Anything uncertain falls back to the transcript: no confirmed track, too few caption words,
too few of them lining up with the transcript, or a reflow that cannot time the cards.
Pure functions apart from :func:`prepare`, which reads the video's subtitle tracks.
"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from dubtitlerr.core import reftracks
from dubtitlerr.core.common import log

SOURCE_CAPTIONS = "dub-captions"
SOURCE_ASR = "asr"
# The store row naming where an episode's card text came from, and the lane's timed word list
# (the presentation re-pass re-times cards from it instead of from the transcript).
TEXT_SOURCE_KIND = "text-source"
WORDS_KIND = "caption-words"
# The cards the transcript alone would have shipped, built alongside a caption-lane episode and
# never delivered: the scorer and the gold harness measure transcript + repair on them (#382).
ASR_CONF_KIND = "asr-conf"

MIN_CAPTION_WORDS = 100  # fewer is a stub track (forced-only, a single scene)
# Share of caption words that must line up with a transcript word. Gold set: 95-99% per show;
# far below means the track and the audio are not the same cut, so its timing cannot be trusted.
MIN_TIMED_SHARE = 0.85
INTERP_FALLBACK_STEP = 0.4  # seconds per untimed word past the last timed one

_SONG = re.compile(r"[♪♫]")
_TAGS = re.compile(r"\{[^}]*\}")
_SOUND = re.compile(r"\[[^\]]*\]|\((?:[^a-z()]*[A-Z][^a-z()]*)\)")  # [door opens], (GROANS)
_LABEL = re.compile(r"^\s*(?:-\s*)?[A-Z][A-Z0-9 .'&-]{0,24}:\s+")  # "NAME: " / "- NAME: "
_DASH = re.compile(r"^\s*-+\s*")
_WORDY = re.compile(r"\w")


@dataclass(frozen=True)
class Unit:
    """One stretch of caption speech by one speaker: a cue, or a cue's part after a turn dash."""

    start: float
    end: float
    text: str
    # Opened by a speaker-turn dash or label inside its cue, after another speaker's line. A
    # dash on a cue's FIRST line only says the cue holds two speakers, not that the speaker
    # changed from the previous cue, so it is not a turn.
    turn: bool
    # The captions' speaker label for this unit ("NAME:"), kept as shown (#411); "" when none.
    label: str = ""


@dataclass
class Lane:
    words: list[dict]
    segments: list[dict]
    info: dict = field(default_factory=dict)


def clean_line(line: str) -> tuple[str, bool]:
    """``(spoken text, starts a new speaker)`` for one caption line; SDH and markup removed."""
    line = _TAGS.sub("", line)
    turn = bool(_DASH.match(line) or _LABEL.match(line))
    line = _LABEL.sub("", line)
    line = _SOUND.sub(" ", line)
    line = _DASH.sub("", line)
    line = re.sub(r"\s+", " ", line).strip()
    return (line if _WORDY.search(line) else ""), turn


def label_of(line: str) -> str:
    """The speaker label a caption line opens with (``"NAME:"``), as the captions write it; "" when none."""
    m = _LABEL.match(_TAGS.sub("", line))
    return _DASH.sub("", m.group(0)).strip() if m else ""


def units(events, offset: float = 0.0) -> list[Unit]:
    """Caption events -> speaker units, in order. Song cues and sound-only lines drop out."""
    out: list[Unit] = []
    for ev in events:
        text = str(ev.text or "")
        if _SONG.search(text):
            continue
        cur: list[str] = []
        cur_turn, cur_label = False, ""
        for raw in text.replace("\\N", "\n").split("\n"):
            line, turn = clean_line(raw)
            if not line:
                continue
            label = label_of(raw)
            if turn and cur:
                out.append(Unit(ev.start + offset, ev.end + offset, " ".join(cur), cur_turn, cur_label))
                cur, cur_turn, cur_label = [], True, ""  # a dash or label after speech in the SAME cue: a new speaker
            if label and not cur:
                cur_label = label
            cur.append(line)
        if cur:
            out.append(Unit(ev.start + offset, ev.end + offset, " ".join(cur), cur_turn, cur_label))
    return out


def _norm(token: str) -> str:
    return re.sub(r"[^0-9a-z']", "", token.casefold().replace("’", "'"))


def timed_words(us: list[Unit], asr: list[dict]) -> tuple[list[dict], int]:
    """Caption tokens as word records timed from ``asr``; returns (words, number ASR-timed).

    A caption token takes the time of the transcript word it aligns with (an equal match, or a
    same-length substitution, over the whole episode). Runs that do not align are spread
    evenly across their own unit's window, clipped to the gap between the timed neighbours.
    ``seg`` is the unit index, so segment boundaries are the captions' own. A unit's speaker
    label is then put in front of its first word, at that word's start with zero width, marked
    ``label`` and counted in neither return value's spoken words (#411).
    """
    toks: list[tuple[str, int]] = [(t, ui) for ui, u in enumerate(us) for t in u.text.split()]
    cap_idx = [i for i, (t, _) in enumerate(toks) if _norm(t)]
    asr_idx = [i for i, w in enumerate(asr) if _norm(str(w.get("text") or "")) and w.get("start") is not None]
    match: list[int | None] = [None] * len(toks)
    sm = difflib.SequenceMatcher(
        None, [_norm(str(asr[i]["text"])) for i in asr_idx], [_norm(toks[i][0]) for i in cap_idx], autojunk=False
    )
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal" or (tag == "replace" and i2 - i1 == j2 - j1):
            for k in range(j2 - j1):
                match[cap_idx[j1 + k]] = asr_idx[i1 + k]
    words: list[dict] = []
    timed = 0
    prev_ui = None
    for k, (tok, ui) in enumerate(toks):
        a = match[k]
        if a is not None:
            w = asr[a]
            start = float(w["start"])
            end = float(w["end"]) if w.get("end") is not None else start
            words.append(
                {"text": " " + tok, "start": start, "end": max(end, start), "prob": float(w.get("prob", 1.0)), "seg": ui}
            )
            timed += 1
        else:
            words.append({"text": " " + tok, "start": None, "end": None, "prob": 0.5, "seg": ui})
        if ui != prev_ui and us[ui].turn:
            words[-1]["turn"] = True
        prev_ui = ui
    _interpolate(words, us)
    t = 0.0
    for w in words:  # the timeline is the text order: never let it run backwards
        if w["start"] < t:
            w["start"] = t
        if w["end"] < w["start"]:
            w["end"] = w["start"]
        t = w["start"]
    return _with_labels(words, us), timed


def _with_labels(words: list[dict], us: list[Unit]) -> list[dict]:
    """``words`` with each unit's speaker label inserted before the unit's first word (#411)."""
    if not any(u.label for u in us):
        return words
    out: list[dict] = []
    seen: set[int] = set()
    for w in words:
        ui = w["seg"]
        if ui not in seen:
            seen.add(ui)
            label = us[ui].label
            if label:
                lw = {"text": " " + label, "start": w["start"], "end": w["start"], "prob": 1.0, "seg": ui, "label": True}
                if w.pop("turn", False):
                    lw["turn"] = True
                out.append(lw)
        out.append(w)
    return out


def spoken(words: list[dict]) -> int:
    """Words that are speech, not a kept speaker label."""
    return sum(not w.get("label") for w in words)


def _interpolate(words: list[dict], us: list[Unit]) -> None:
    i = 0
    while i < len(words):
        if words[i]["start"] is not None:
            i += 1
            continue
        j = i
        while j < len(words) and words[j]["start"] is None:
            j += 1
        lo = words[i - 1]["end"] if i > 0 else 0.0
        hi = words[j]["start"] if j < len(words) else lo + INTERP_FALLBACK_STEP * (j - i)
        by_unit: dict[int, list[int]] = {}
        for k in range(i, j):
            by_unit.setdefault(words[k]["seg"], []).append(k)
        for ui, ks in by_unit.items():
            u = us[ui]
            a, b = max(lo, u.start), min(hi, u.end)
            if b - a < 0.05 * len(ks):  # no room between the neighbours: the cue's own window
                a, b = u.start, u.end
            step = (b - a) / len(ks)
            for r, k in enumerate(ks):
                words[k]["start"], words[k]["end"] = a + r * step, a + (r + 1) * step
        i = j


def segments_for(words: list[dict], n_units: int) -> list[dict]:
    """One segment record per unit, spanning its words (an empty unit gets a zero span)."""
    segs = [{"start": None, "end": None, "no_speech_prob": 0.0} for _ in range(n_units)]
    for w in words:
        s = segs[w["seg"]]
        s["start"] = w["start"] if s["start"] is None else min(s["start"], w["start"])
        s["end"] = w["end"] if s["end"] is None else max(s["end"], w["end"])
    last = 0.0
    for s in segs:
        if s["start"] is None:
            s["start"] = s["end"] = last
        last = s["end"]
    return segs


def choose(tracks) -> reftracks.Track | None:
    """The best measured dub-caption track, or None. Title alone never qualifies."""
    ok = [
        t
        for t in tracks
        if t.provenance == reftracks.PROVENANCE_NATIVE
        and t.role == reftracks.ROLE_DUB
        and t.role_overlap is not None
        and t.role_overlap >= reftracks.OVERLAP_MIN
    ]
    return max(ok, key=lambda t: t.role_overlap) if ok else None


def _asr_cards(asr: list[dict]) -> list[dict]:
    by: dict[int, list[dict]] = {}
    for w in asr:
        if w.get("start") is not None:
            by.setdefault(int(w.get("seg", 0)), []).append(w)
    return [{"start": ws[0]["start"], "text": "".join(str(w.get("text") or "") for w in ws)} for _, ws in sorted(by.items())]


def build(track: reftracks.Track, asr: list[dict]) -> tuple[Lane | None, str]:
    """The lane for one confirmed track, or ``(None, reason)`` when it must fall back."""
    offset = reftracks.estimate_offset(track.events, _asr_cards(asr)) or 0.0
    us = units(track.events, offset)
    words, timed = timed_words(us, asr)
    info = {
        "track_index": track.index,
        "track_title": track.title,
        "overlap": round(float(track.role_overlap or 0.0), 3),
        "offset_s": round(offset, 3),
        "units": len(us),
        "turn_units": sum(u.turn for u in us),
        "caption_words": spoken(words),
        "timed_words": timed,
        "labels": len(words) - spoken(words),
    }
    if spoken(words) < MIN_CAPTION_WORDS:
        return None, f"too few caption words ({spoken(words)})"
    share = timed / spoken(words)
    info["timed_share"] = round(share, 3)
    if share < MIN_TIMED_SHARE:
        return None, f"only {share:.0%} of caption words line up with the transcript"
    return Lane(words, segments_for(words, len(us)), info), "ok"


def prepare(video: str | None, asr: list[dict]) -> tuple[Lane | None, str]:
    """Classify ``video``'s subtitle tracks against this transcript and build the lane.

    Never raises: any failure is a fallback to the transcript, with the reason returned.
    """
    if not video:
        return None, "no video"
    try:
        sample = " ".join(str(w.get("text") or "") for w in asr)
        track = choose(reftracks.classify(video, sample_text=sample))
        if track is None:
            return None, "no confirmed dub-caption track"
        return build(track, asr)
    except Exception as e:  # noqa: BLE001 - the lane is an upgrade; the transcript always works
        log("  caption lane unavailable, using the transcript:", e)
        return None, f"error: {type(e).__name__}"
