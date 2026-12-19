"""estimate_offset / shift_track: an offset reference track is moved onto the audio timeline."""

import random

from dubtitlerr.core import reftracks as rt
from dubtitlerr.pipeline import repair_reference

WORDS = [f"zorbal{i}x" for i in range(60)]


def _cards(n=40, gap=3.0):
    return [{"start": i * gap, "end": i * gap + 2.0, "text": f"well {WORDS[i]} then"} for i in range(n)]


def _events(cards, offset, jitter=0.0, seed=1):
    rnd = random.Random(seed)
    return tuple(rt.Event(c["start"] - offset + rnd.uniform(-jitter, jitter), c["end"] - offset, c["text"]) for c in cards)


def test_offset_track_is_measured():
    cards = _cards()
    off = rt.estimate_offset(_events(cards, 6.3, jitter=0.3), cards)
    assert off is not None and abs(off - 6.3) < 0.35


def test_in_sync_track_is_zero():
    cards = _cards()
    assert rt.estimate_offset(_events(cards, 0.2, jitter=0.2), cards) == 0.0


def test_too_few_anchors_is_undecided():
    cards = _cards(n=rt.OFFSET_MIN_ANCHORS - 1)
    assert rt.estimate_offset(_events(cards, 6.0), cards) is None


def test_disagreeing_anchors_are_undecided():
    cards = _cards()
    events = tuple(rt.Event(c["start"] + (0 if i % 2 else 20), c["end"], c["text"]) for i, c in enumerate(cards))
    assert rt.estimate_offset(events, cards) is None


def test_source_start_is_preferred():
    cards = [dict(c, source_start=c["start"] + 1.0) for c in _cards()]
    off = rt.estimate_offset(_events(_cards(), 0.0), cards)
    assert off is not None and abs(off - 1.0) < 0.01


def test_shift_track_moves_every_event():
    cards = _cards(n=3)
    t = rt.Track(3, "ass", "eng", "Dub", rt.PROVENANCE_NATIVE, rt.ROLE_DUB, True, 0.8, _events(cards, 0.0))
    moved = rt.shift_track(t, 2.5)
    assert [e.start for e in moved.events] == [e.start + 2.5 for e in t.events]
    assert rt.shift_track(t, 0.0) is t


def test_synced_moves_an_offset_track_and_leaves_others():
    cards = _cards()
    t = rt.Track(3, "ass", "eng", "Dub", rt.PROVENANCE_NATIVE, rt.ROLE_DUB, True, 0.8, _events(cards, 6.0))
    fixed = repair_reference._synced(t, cards)
    assert abs(fixed.events[0].start - cards[0]["start"]) < 0.01
    choice = repair_reference.select_reference([fixed], cards[5]["start"], cards[5]["end"])
    assert choice and WORDS[5] in choice[1]
    in_sync = rt.Track(3, "ass", "eng", "Dub", rt.PROVENANCE_NATIVE, rt.ROLE_DUB, True, 0.8, _events(cards, 0.1))
    assert repair_reference._synced(in_sync, cards) is in_sync
    assert repair_reference._synced(t, []) is t
