#!/usr/bin/env python3
"""Word-span sanity guard: a whisper word with an impossible duration must never hand
its start time to a card or a cut.

The production endpoint (whisper-large-v3-turbo-subs) emits occasional "ghost" words
stretched across seconds of audio -- a real stored example is
{"text": " it's", "start": 1.62, "end": 12.0, "prob": 0.068}: one word claiming
10.4 s. A library scan found 32,386 words with a span over 2.5 s across all 965
episodes, many ending exactly at 30.0 s (whisper's decode-window boundary -- "Oh,"
0->30 at p 0.05, "*Humming*" 30 s at p 0.27; "dragon" 4.7 s at p 0.97 is the benign
shape). reflow pins a card's start to its first word's onset, so the ghost's start
became the card's start and the caption displayed many seconds before the audio said
it ("words showing up way before spoken"). The no_speech_prob music guard cannot see
any of this on the endpoint: nsp is ~0 for everything.

This is LAYER 1 of the fix and it runs in the TEXT tier on the STORED word list
(generate.text_stages calls :func:`sanitise` before reflow or any other
duration/segmentation analysis), never at transcribe time -- so sidecars re-derive
from cached transcripts with no ASR run at all. Later layers consume the cleaned list
this returns.

Contract: words in -> cleaned words out. The input list is never mutated and list
order is preserved (it is the text order). For every word with both timings,
span = end - start:

* span <= MAX_SPAN: untouched.
* span > MAX_SPAN and prob < DROP_PROB and span >= WINDOW_SPAN: DROP the word. A
  near-zero-confidence token stretched across a whole decode window is noise, not
  text, and keeping it would only glue a card to it.
* span > MAX_SPAN otherwise: CLAMP the start onto the last CLAMP_SPAN seconds before
  the word's end, and never before the previous KEPT word ended, never after end.
  The text is plausibly real (" it's" at p 0.068 is real dialogue mistimed, not
  invented), so it survives with trustworthy timing. The point of the layer: no
  downstream card or cue may inherit a start time from an unchecked span.

``previous_kept_word_end`` is the end of the kept word with the greatest end at or
before this word's own end -- the traversal is END order, not list order. A stretched
word OVERLAPS the real words around it (that is the defect), so list order would
anchor it on silence while the speech sits inside its span; end order anchors it on
the real word spoken just before its end, which is what pins the clamped start onto
the spoken line. On non-overlapping words -- everything the guard does not touch --
the two orders agree exactly. Dropped words are not kept and set no anchor.

Pure stdlib, deterministic. ``rec`` is optional and qc.Recorder-shaped; when given,
every drop/clamp is counted (dropped_ghost_span / clamped_ghost_span) for the QC
sidecar. Built with help of Claude (Anthropic).
"""

from __future__ import annotations

MAX_SPAN = 2.5  # seconds: a word claiming more than this carries a suspect span
DROP_PROB = 0.10  # at or below this confidence a WINDOW_SPAN stretch is noise, not text
WINDOW_SPAN = 30.0  # whisper's decode window: a word spanning a whole one is noise
CLAMP_SPAN = 1.5  # a clamped word keeps at most this much of its span before its end


def sanitise(words: list[dict], rec=None) -> list[dict]:
    """Return a cleaned copy of ``words`` per the module contract; ``words`` is never
    mutated and order is preserved. A word without both timings passes through
    untouched (punctuation.restore can insert one; reflow._normalize times it later)."""
    timed = []
    for i, w in enumerate(words):
        start, end = w.get("start"), w.get("end")
        if start is not None and end is not None:
            timed.append((end, i, start))
    clamped_at: dict[int, float] = {}
    dropped: set[int] = set()
    prev_kept_end = None
    for end, i, start in sorted(timed):  # END order, not list order -- see module docstring
        span = end - start
        if span <= MAX_SPAN:
            prev_kept_end = end
            continue
        prob = words[i].get("prob")
        # a missing prob is UNKNOWN, not noise: clamp rather than delete (read_words'
        # rule for unrecorded fields), so the text survives an incomplete artifact
        if prob is not None and prob < DROP_PROB and span >= WINDOW_SPAN:
            dropped.add(i)
            if rec is not None:
                rec.count("dropped_ghost_span")
            continue  # a dropped word is not kept: it sets no anchor
        new_start = end - CLAMP_SPAN
        if prev_kept_end is not None:
            new_start = max(new_start, prev_kept_end)
        new_start = min(new_start, end)  # never after end
        clamped_at[i] = new_start
        prev_kept_end = end
        if rec is not None:
            rec.count("clamped_ghost_span")
    out = []
    for i, w in enumerate(words):
        if i in dropped:
            continue
        out.append({**w, "start": clamped_at[i]} if i in clamped_at else dict(w))
    return out
