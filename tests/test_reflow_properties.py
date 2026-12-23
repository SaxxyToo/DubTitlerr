"""Property-based whole-list invariants for reflow.py (A5).

merge_runts() and card_spans() are table-tested in isolation; the defects this project
has found were in their COMPOSITION. These tests generate adversarial episodes with a seeded
``random.Random`` (stdlib only -- no hypothesis) and assert five invariants over the
WHOLE output list, not over one step:

1. temporal validity   2. readability validity   3. conservation
4. causality           5. idempotence + purity

Built with help of Claude (Anthropic).
"""

import copy
import random

import pytest

from dubtitlerr.pipeline import reflow

SEEDS = range(60)


# --- adversarial generation --------------------------------------------------

# short, long, and outright unwrappable tokens (>MAX_LINE, >MAX_CHARS with no
# interior boundary) so wrap_balance's fallback path is exercised.
_TOKENS = [
    "a",
    "I",
    "no",
    "yes",
    "wait",
    "hello",
    "there",
    "kind",
    "of",
    "really",
    "the",
    "unbelievable",
    "extraordinarily",
    "x",
    "supercalifragilisticexpialidocious",
    "pneumonoultramicroscopicsilicovolcanoconiosisandthensome",
]
_DURS = [0.0, 0.0, 0.02, 0.08, 0.2, 0.35, 0.6, 1.4, 3.2, 6.9, 9.5]  # 9.5 > MAX_DUR
# 0.0 == back-to-back; 0.05/0.08 == successors closer than MIN_GAP (9 such pairs
# ship today); -0.04 == whisper handing us an overlapping pair; >0.5 == span break.
_GAPS = [0.0, 0.0, 0.001, 0.05, 0.08, 0.2, 0.49, 0.51, 1.3, 4.0, -0.04]


def _token(rng, punct_p):
    r = rng.random()
    if r < 0.03:
        return ""  # blank word: must vanish, not crash
    if r < 0.05:
        return "   "
    t = rng.choice(_TOKENS)
    p = rng.random()
    if p < punct_p:
        return t + rng.choice(".?!")
    if p < punct_p + 0.12:
        return t + rng.choice(",;:")
    return t


def _random_words(rng, n, punct_p=0.12, seg_p=0.2):
    """Adversarial word timing: zero-length words, back-to-back words, successors
    closer than MIN_GAP, overlaps, missing timestamps and mid-utterance seg changes."""
    out, t, seg = [], round(rng.uniform(0.0, 3.0), 3), 0
    for _ in range(n):
        dur = rng.choice(_DURS)
        start, end = t, t + dur
        w = {
            "text": _token(rng, punct_p),
            "start": round(start, 3),
            "end": round(end, 3),
            "prob": rng.choice([0.0, 0.1, 0.5, 0.9, 1.0]),
            "seg": seg,
        }
        if rng.random() < 0.03:
            w["start"] = None  # whisper drops these in the wild
        if rng.random() < 0.03:
            w["end"] = None
        out.append(w)
        t = max(end + rng.choice(_GAPS), 0.0)
        if rng.random() < seg_p:
            seg += 1
    return out


def _segments_for(rng, words):
    """Segment bounds that sometimes lie: too tight (forces _clamp_to_segments to
    pull words), too loose, unbounded, or missing entirely (seg index out of range)."""
    segs: dict[int, list[float]] = {}
    for w in words:
        s = w["seg"]
        lo = w["start"] if w["start"] is not None else 0.0
        hi = w["end"] if w["end"] is not None else lo
        cur = segs.setdefault(s, [lo, hi])
        cur[0], cur[1] = min(cur[0], lo), max(cur[1], hi)
    out = []
    for s in range(max(segs, default=-1) + 1):
        lo, hi = segs.get(s, [0.0, 0.0])
        mode = rng.random()
        if mode < 0.15:
            out.append({"no_speech_prob": rng.random()})  # unbounded
            continue
        if mode < 0.35:  # too tight
            span = hi - lo
            lo, hi = lo + span * 0.25, hi - span * 0.25
            if hi < lo:
                lo = hi
        elif mode < 0.5:
            lo, hi = lo - 0.4, hi + 0.4  # too loose
        out.append({"start": round(lo, 3), "end": round(hi, 3), "no_speech_prob": rng.random()})
    if out and rng.random() < 0.1:
        out.pop()  # words referencing a missing segment
    return out


def _random_episode(rng):
    mode = rng.choice(
        ["mixed", "staccato", "dense", "sparse", "single", "empty", "mixed", "dense", "staccato", "mixed", "sparse", "staccato"]
    )
    if mode == "empty":
        return [], []
    if mode == "single":
        words = _random_words(rng, 1)
    elif mode == "staccato":  # runs of consecutive short groups ("Yes." "No.")
        words = _random_words(rng, rng.randint(8, 40), punct_p=0.55, seg_p=0.4)
    elif mode == "dense":  # long unbroken utterances -> overflow splitting
        words = _random_words(rng, rng.randint(30, 90), punct_p=0.02, seg_p=0.05)
    elif mode == "sparse":
        words = _random_words(rng, rng.randint(4, 20), punct_p=0.2, seg_p=0.6)
    else:
        words = _random_words(rng, rng.randint(10, 60))
    return words, _segments_for(rng, words)


# --- reference helpers (mirror reflow()'s own pre-timing pipeline) ------------


def _groups(words, segments):
    """The groups reflow() hands to merge_runts(): same five lines, so a card's
    original onset and last-word end can be named without new production fields."""
    prepped = reflow._dejitter(reflow._clamp_to_segments(reflow._normalize(words), segments))
    out = []
    for span in reflow.split_spans(prepped):
        for g in reflow.segment_span(span):
            if reflow._text(g).strip():
                out.append(g)
    return out


def _timed_groups(words, segments):
    g, _ = reflow.merge_runts(_groups(words, segments))
    return g


def _tokens(texts):
    return " ".join(texts).split()


def _splittable(text):
    """True when SOME split into <=MAX_LINES lines keeps every line within MAX_LINE.
    ~1% of production cards are 82-84 chars with no boundary near the midpoint;
    wrap_balance falls through to an over-long fallback for exactly those."""
    ws = text.split()
    if len(ws) < 2:
        return len(text) <= reflow.MAX_LINE
    return any(len(" ".join(ws[:i])) <= reflow.MAX_LINE and len(" ".join(ws[i:])) <= reflow.MAX_LINE for i in range(1, len(ws)))


# --- 1-4: whole-list invariants over reflow() --------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_whole_list_invariants(seed):
    rng = random.Random(seed)
    words, segments = _random_episode(rng)
    pristine = copy.deepcopy(words)
    groups = _timed_groups(words, segments)
    cards = reflow.reflow(words, segments)
    assert words == pristine, "reflow() mutated its input words"
    assert len(cards) == len(groups)

    # --- 1. temporal validity ---
    for i, (c, g) in enumerate(zip(cards, groups)):
        onset, last_end = g[0]["start"], g[-1]["end"]
        assert c["start"] < c["end"]
        # C6: the source window is the spoken span, whatever timing did to the display.
        assert (c["source_start"], c["source_end"]) == (onset, last_end)
        # A card may end before its own last word ONLY where the profile caps it: at
        # MAX_DUR past its onset, or MIN_GAP before the successor's spoken onset (which
        # is where card_spans() caps it).
        capped_by_next = i + 1 < len(groups) and c["end"] >= groups[i + 1][0]["start"] - reflow.MIN_GAP - reflow.EPS
        assert c["end"] >= min(last_end, onset + reflow.MAX_DUR) - reflow.EPS or capped_by_next
    for a, b in zip(cards, cards[1:]):
        assert b["start"] > a["start"], "starts must be strictly ordered"
        assert b["start"] - a["end"] >= reflow.MIN_GAP - reflow.EPS

    # --- 2. readability validity ---
    for c in cards:
        dur = c["end"] - c["start"]
        assert dur <= reflow.MAX_DUR + reflow.EPS
        lines = c["text"].split("\n")
        assert len(lines) <= reflow.MAX_LINES
        for ln in lines:
            assert len(ln) <= reflow.MAX_LINE or not _splittable(c["text"].replace("\n", " "))

    # --- 3. conservation ---
    assert _tokens(c["text"].replace("\n", " ") for c in cards) == _tokens(w["text"] for w in words)

    # --- 4. causality: never reveal a line before it is spoken ---
    for c, g in zip(cards, groups):
        assert c["start"] >= g[0]["start"]


@pytest.mark.parametrize("seed", SEEDS)
def test_preprocessing_never_moves_a_word_earlier_than_spoken(seed):
    """Causality at the source: _normalize/_clamp_to_segments/_dejitter may only move
    a word LATER, the one exception being a word clamped back inside its segment."""
    rng = random.Random(seed)
    words, segments = _random_episode(rng)
    prepped = reflow._dejitter(reflow._clamp_to_segments(reflow._normalize(words), segments))
    for raw, out in zip(words, prepped):
        if raw["start"] is None:
            continue
        seg = segments[raw["seg"]] if raw["seg"] < len(segments) else {}
        hi = seg.get("end")
        clamped = hi is not None and seg.get("start") is not None and raw["start"] > hi
        assert out["start"] >= raw["start"] - reflow.EPS or clamped


# --- 5. idempotence and purity ----------------------------------------------


@pytest.mark.parametrize("seed", SEEDS)
def test_merge_runts_is_a_fixed_point_and_pure(seed):
    rng = random.Random(seed)
    words, segments = _random_episode(rng)
    groups = _groups(words, segments)
    pristine = copy.deepcopy(groups)
    g1, m1 = reflow.merge_runts(groups)
    assert groups == pristine, "merge_runts() mutated its input groups"
    g2, m2 = reflow.merge_runts(g1)
    assert m2 == [], f"second pass merged again: {m2}"
    assert g2 == g1
    assert _tokens(reflow._text(g) for g in g1) == _tokens(reflow._text(g) for g in groups)
    assert len(m1) == len(groups) - len(g1)


# --- degenerate inputs -------------------------------------------------------


def test_empty_input_yields_no_cards():
    assert reflow.reflow([], []) == []
    assert reflow.card_spans([]) == []
    assert reflow.merge_runts([]) == ([], [])


def test_single_zero_length_word_still_yields_a_readable_card():
    words = [{"text": "Hi.", "start": 4.0, "end": 4.0, "prob": 0.9, "seg": 0}]
    cards = reflow.reflow(words, [{"start": 4.0, "end": 4.0, "no_speech_prob": 0.0}])
    assert len(cards) == 1
    assert cards[0]["start"] == 4.0
    assert cards[0]["end"] - cards[0]["start"] >= reflow.MIN_DUR - reflow.EPS
