"""Unit tests for silence.py (silence-anchored decomposition) and its generate.py hook.

Pure logic (parse, (B) decompose, (D) onset snap) is tested with synthetic dicts and
strings; the ``silence`` artifact cache (A) is tested against a real tmp store with
measure_regions stubbed; the end-to-end shape runs normalize() + reflow() exactly as
generate.text_stages() does. No ASR, no media decode -- ffmpeg is never invoked.

The production example this feature exists for: whisper-large-v3-turbo-subs' One Pace
S19E16 139s mega-segment ("It's an earth dragon!"-style line spoken after an intro
with measured silence before it) -- see the earth-dragon test below.
"""

import os
import sys
import types

from dubtitlerr.core import artifact_store
from dubtitlerr.pipeline import reflow, silence


def _stub_faster_whisper():
    """generate.py imports faster_whisper at module scope; stub it exactly as
    test_generate.py does so the module imports without the CUDA stack."""
    if "faster_whisper" in sys.modules:
        return
    fake = types.ModuleType("faster_whisper")

    class _UnusedWhisperModel:
        def __init__(self, *a, **kw):
            raise AssertionError("WhisperModel must never be instantiated by these tests")

    fake.WhisperModel = _UnusedWhisperModel
    sys.modules["faster_whisper"] = fake


_stub_faster_whisper()
from dubtitlerr.pipeline import generate  # noqa: E402  (must follow the faster_whisper stub above)


def mkword(text, start, end, prob=0.9, seg=0):
    return {"text": text, "start": start, "end": end, "prob": prob, "seg": seg}


# --- parsing (style of tools/vad.py) ------------------------------------------


def test_parse_silencedetect_regions_pairs_starts_and_ends():
    stderr = (
        "[silencedetect @ 0x1] silence_start: 2\n"
        "[silencedetect @ 0x1] silence_end: 4.000063 | silence_duration: 2.000062\n"
        "[silencedetect @ 0x1] silence_start: 8.25\n"
        "[silencedetect @ 0x1] silence_end: 9 | silence_duration: 0.75\n"
    )
    assert silence.parse_silencedetect_regions(stderr) == [(2.0, 4.000063), (8.25, 9.0)]


def test_parse_silencedetect_regions_drops_an_interval_cut_off_at_the_end():
    # a silence still open when the decode ends has no silence_end line
    stderr = (
        "[silencedetect @ 0x1] silence_start: 2\n"
        "[silencedetect @ 0x1] silence_end: 4 | silence_duration: 2\n"
        "[silencedetect @ 0x1] silence_start: 99\n"
    )
    assert silence.parse_silencedetect_regions(stderr) == [(2.0, 4.0)]


def test_parse_silencedetect_regions_no_matches_is_empty_not_error():
    assert silence.parse_silencedetect_regions("") == []
    assert silence.parse_silencedetect_regions("frame= 100 fps=25") == []


# --- (B) decompose_segments ---------------------------------------------------


def test_mega_segment_decomposes_at_measured_silence():
    """Spec (a): a 0-14s segment with words spanning a measured silence 5.0-8.0s
    decomposes into two sub-segments; words keep their times and are re-assigned by
    them."""
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.1}]
    words = [
        mkword("Intro", 1.0, 1.6, seg=0),
        mkword("It's", 10.0, 10.3, seg=0),
        mkword("fine.", 10.5, 11.0, seg=0),
    ]
    ws, segs = silence.decompose_segments(words, segments, [{"start": 5.0, "end": 8.0}])
    assert len(segs) == 2
    assert (segs[0]["start"], segs[0]["end"]) == (0.0, 5.0)  # bounded by silence boundaries
    assert (segs[1]["start"], segs[1]["end"]) == (8.0, 14.0)
    assert segs[0]["no_speech_prob"] == segs[1]["no_speech_prob"] == 0.1
    assert [w["seg"] for w in ws] == [0, 1, 1]
    assert [(w["start"], w["end"]) for w in ws] == [(1.0, 1.6), (10.0, 10.3), (10.5, 11.0)]  # words keep their own times
    # inputs are never mutated
    assert words[0]["seg"] == 0 and segments[0]["end"] == 14.0


def test_decompose_cuts_at_every_inner_region_and_assigns_inside_words_forward():
    segments = [{"start": 0.0, "end": 30.0, "no_speech_prob": 0.0}]
    regions = [{"start": 5.0, "end": 8.0}, {"start": 12.0, "end": 12.5}]
    words = [
        mkword("a", 1.0, 1.5, seg=0),  # before region 1 -> piece 0
        mkword("b", 6.0, 6.5, seg=0),  # INSIDE region 1 -> piece 1 (the pause's far side)
        mkword("c", 9.0, 9.5, seg=0),  # between regions -> piece 1
        mkword("d", 13.0, 13.5, seg=0),  # after region 2 -> piece 2
    ]
    ws, segs = silence.decompose_segments(words, segments, regions)
    assert [(s["start"], s["end"]) for s in segs] == [(0.0, 5.0), (8.0, 12.0), (12.5, 30.0)]
    assert [w["seg"] for w in ws] == [0, 1, 1, 2]


def test_decompose_leaves_a_short_segment_alone():
    segments = [{"start": 0.0, "end": 4.0, "no_speech_prob": 0.2}]
    words = [mkword("a", 1.0, 1.5, seg=0), mkword("b", 3.0, 3.5, seg=0)]
    ws, segs = silence.decompose_segments(words, segments, [{"start": 2.0, "end": 2.5}])
    assert segs == segments
    assert [w["seg"] for w in ws] == [0, 0]


def test_decompose_does_not_cut_at_a_breath_shorter_than_the_threshold():
    """SEGMENT_SILENCE_MIN_S is the CUT threshold, not the measurement floor.

    silencedetect reports from SILENCE_MIN_DUR_S (0.25 s) up, and a 0.30 s gap between two
    words is a breath inside a phrase, not a boundary between cards: cutting there splits one
    spoken line into two cards on a pause too short to hold a card on either side.
    """
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}]
    words = [mkword("a", 1.0, 1.5, seg=0), mkword("b", 10.0, 10.5, seg=0)]
    ws, segs = silence.decompose_segments(words, segments, [{"start": 5.0, "end": 5.30}])
    assert segs == segments
    assert [w["seg"] for w in ws] == [0, 0]


def test_decompose_cut_threshold_is_the_stated_constant():
    """0.35 s is the boundary the docstring names: 0.34 s does not cut, 0.36 s does.

    Deliberately not the exact 0.35: binary floats make 5.35 - 5.0 = 0.3499999999999996, so
    an exact-boundary assertion would test float representation, not the rule.
    """
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}]
    _, below = silence.decompose_segments([], segments, [{"start": 5.0, "end": 5.34}])
    assert below == segments
    _, at = silence.decompose_segments([], segments, [{"start": 5.0, "end": 5.36}])
    assert len(at) == 2


def test_decompose_honours_an_explicit_min_silence():
    """The parameter is not decoration: a caller may demand a longer pause than the default."""
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}]
    _, segs = silence.decompose_segments([], segments, [{"start": 5.0, "end": 5.5}], min_silence=1.0)
    assert segs == segments
    _, split = silence.decompose_segments([], segments, [{"start": 5.0, "end": 5.5}], min_silence=0.5)
    assert len(split) == 2


def test_decompose_leaves_a_segment_without_an_inner_region_alone():
    # the region hangs over the segment's end: it is not "inside" it
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}]
    words = [mkword("a", 1.0, 1.5, seg=0)]
    ws, segs = silence.decompose_segments(words, segments, [{"start": 13.0, "end": 20.0}])
    assert segs == segments
    assert ws[0]["seg"] == 0


def test_decompose_reindexes_words_of_unsplit_segments_too():
    segments = [
        {"start": 0.0, "end": 14.0, "no_speech_prob": 0.0},  # splits into 2
        {"start": 15.0, "end": 16.0, "no_speech_prob": 0.5},  # kept whole
    ]
    words = [mkword("x", 15.5, 15.8, seg=1)]
    ws, segs = silence.decompose_segments(words, segments, [{"start": 5.0, "end": 8.0}])
    assert len(segs) == 3
    assert ws[0]["seg"] == 2  # the unsplit segment moved from index 1 to 2
    assert segs[2]["no_speech_prob"] == 0.5


def test_decompose_without_segments_or_regions_is_identity():
    words = [mkword("a", 1.0, 1.5, seg=0)]
    assert silence.decompose_segments(words, [], [{"start": 0.5, "end": 9.0}]) == (words, [])
    ws, segs = silence.decompose_segments(words, [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}], [])
    assert segs == [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}] and ws[0]["seg"] == 0


# --- (D) snap_onsets ----------------------------------------------------------


def test_onset_1s_inside_a_region_snaps_to_the_region_end():
    """Spec (c): word starting 1.0s inside a silence region snaps to region end."""
    words = [mkword("late", 6.0, 8.5)]  # region 5.0-8.0
    out = silence.snap_onsets(words, [{"start": 5.0, "end": 8.0}])
    assert out[0]["start"] == 8.0
    assert out[0]["end"] == 8.5  # never after the word's own end; end itself is kept
    assert words[0]["start"] == 6.0  # input never mutated


def test_onset_snap_never_fires_when_the_word_end_is_inside_the_region():
    words = [mkword("mumble", 6.0, 7.5)]  # fully inside the region: not this layer's job
    assert silence.snap_onsets(words, [{"start": 5.0, "end": 8.0}])[0]["start"] == 6.0


def test_onset_snap_never_fires_when_the_start_is_outside_the_region():
    words = [mkword("early", 4.0, 4.5)]
    assert silence.snap_onsets(words, [{"start": 5.0, "end": 8.0}])[0]["start"] == 4.0


def test_normalize_snaps_first_then_assigns_the_word_to_the_following_subsegment():
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}]
    words = [mkword("late", 6.0, 8.5, seg=0), mkword("body", 10.0, 10.4, seg=0)]
    ws, segs = silence.normalize(words, segments, [{"start": 5.0, "end": 8.0}])
    assert ws[0]["start"] == 8.0  # (D) first
    assert ws[0]["seg"] == ws[1]["seg"] == 1  # ...then (B) places it with the body
    assert (segs[1]["start"], segs[1]["end"]) == (8.0, 14.0)


# --- (A) the silence artifact: cache hit/miss on fingerprint -------------------


def _fake_measure(calls, regions):
    def measure(video, idx, timeout):
        calls.append((video, idx, timeout))
        return None if regions is None else list(regions)

    return measure


def test_silence_artifact_caches_by_fingerprint(tmp_path, monkeypatch):
    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x" * 1000)
    stem = str(tmp_path / "ep")
    calls = []
    monkeypatch.setattr(silence, "measure_regions", _fake_measure(calls, [(2.0, 4.0)]))
    first = silence.load_regions(stem, str(video), 1, timeout=60, shift=1.5)
    assert first == [{"start": 3.5, "end": 5.5}]  # stored on the words' timeline (shift applied)
    assert len(calls) == 1
    doc = artifact_store.get_json(stem, "silence")
    assert doc is not None
    assert doc["schema_version"] == silence.SILENCE_SCHEMA_VERSION
    assert set(doc["fingerprint"]) == {"path", "size", "mtime"}
    assert doc["fingerprint"]["size"] == 1000
    assert doc["regions"] == [{"start": 3.5, "end": 5.5}]
    # cache HIT: same file -> no measurement
    assert silence.load_regions(stem, str(video), 1, timeout=60) == first
    assert len(calls) == 1
    # cache MISS: the file changed (size) -> re-measured
    video.write_bytes(b"y" * 2000)
    assert silence.load_regions(stem, str(video), 1, timeout=60) == [{"start": 2.0, "end": 4.0}]
    assert len(calls) == 2
    # cache MISS: same bytes but touched (mtime) -> re-measured
    os.utime(video, (1_000_000_000, 1_000_000_000))
    silence.load_regions(stem, str(video), 1, timeout=60)
    assert len(calls) == 3
    # cache MISS: schema bumped -> re-measured even with an unchanged file
    current = artifact_store.get_json(stem, "silence")
    assert current is not None
    artifact_store.put_json(stem, "silence", {**current, "schema_version": 0})
    silence.load_regions(stem, str(video), 1, timeout=60)
    assert len(calls) == 4


def test_measurement_failure_caches_nothing_and_reads_as_no_silence(tmp_path, monkeypatch):
    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x" * 1000)
    stem = str(tmp_path / "ep")
    calls = []
    monkeypatch.setattr(silence, "measure_regions", _fake_measure(calls, None))  # None = failure
    assert silence.load_regions(stem, str(video), 1, timeout=60) == []
    assert not artifact_store.exists(stem, "silence")  # a failure pins nothing
    assert silence.load_regions(stem, str(video), 1, timeout=60) == []
    assert len(calls) == 2  # ...so it is retried, not served from a "no silence" cache


def test_measure_regions_runs_silencedetect_on_the_mapped_dub_stream(monkeypatch):
    """The ffmpeg command maps the SAME global stream index eng_audio_index picks --
    no hardcoded stream indices -- and uses the spec's detector settings."""
    seen = {}

    class R:
        returncode = 0
        stderr = "x silence_start: 1.0\ny silence_end: 2.0 | silence_duration: 1.0\n"

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return R()

    monkeypatch.setattr(silence.subprocess, "run", fake_run)
    assert silence.measure_regions("/media/ep.mkv", 3, timeout=60) == [(1.0, 2.0)]
    cmd = seen["cmd"]
    assert "-map" in cmd and cmd[cmd.index("-map") + 1] == "0:3"
    assert "silencedetect=noise=-30dB:d=0.25" in cmd


def test_measure_regions_returns_none_on_a_failed_decode(monkeypatch):
    class R:
        returncode = 1
        stderr = "Invalid data found when processing input"

    monkeypatch.setattr(silence.subprocess, "run", lambda cmd, **kw: R())
    assert silence.measure_regions("/media/ep.mkv", 0, timeout=60) is None


# --- end-to-end through normalize() + reflow(), exactly as text_stages() -------


def test_end_to_end_no_card_source_span_straddles_a_measured_silence():
    """Spec (e): words+segments+silences -> no card's spoken span crosses a >=0.5s
    measured silence -- the split the gap policy demands really happens."""
    region = {"start": 1.5, "end": 2.1}  # 0.6s measured silence
    segments = [{"start": 0.0, "end": 4.0, "no_speech_prob": 0.0}]
    words = [mkword("Wait,", 0.9, 1.1, seg=0), mkword("what?", 2.7, 3.0, seg=0)]
    ws, segs = silence.normalize(words, segments, [region])
    cards = reflow.reflow(ws, segs, silences=[region])
    assert [c["text"] for c in cards] == ["Wait,", "what?"]  # split, not glued
    for c in cards:
        assert not (c["source_start"] < region["start"] and c["source_end"] > region["end"])


def test_earth_dragon_mega_segment_over_an_intro_with_measured_silence():
    """The production shape (One Pace S19E16 class): one 13.18s whisper segment
    containing a cold-open line and "It's an earth dragon!" spoken after an intro
    whose measured silence sits before the line. Before this feature _dejitter glued
    the cold-open words forward across the intro into one wall of cards; now the
    segment decomposes at the measured silence and the line is its own card."""
    segments = [{"start": 0.0, "end": 13.18, "no_speech_prob": 0.3}]
    regions = [{"start": 2.2, "end": 5.9}]  # measured intro silence, before the line
    words = [
        mkword("Hey,", 0.5, 0.8, seg=0),
        mkword("look!", 0.9, 1.5, seg=0),
        mkword("It's", 11.05, 11.18, seg=0),
        mkword("an", 11.22, 11.32, seg=0),
        mkword("earth", 11.4, 11.75, seg=0),
        mkword("dragon!", 11.85, 12.6, seg=0),
    ]
    ws, segs = silence.normalize(words, segments, regions)
    assert len(segs) == 2  # (B): the 13.18s segment split at the measured silence
    assert (segs[0]["start"], segs[0]["end"]) == (0.0, 2.2)
    assert (segs[1]["start"], segs[1]["end"]) == (5.9, 13.18)
    cards = reflow.reflow(ws, segs, silences=regions)
    assert [c["text"] for c in cards] == ["Hey, look!", "It's an earth dragon!"]
    dragon = cards[-1]
    assert dragon["source_start"] >= 11.0  # pinned to the spoken onset, past the intro
    assert dragon["source_start"] > regions[0]["end"]
    for c in cards:  # the invariant from spec (e) on the production shape
        assert not (c["source_start"] < regions[0]["start"] and c["source_end"] > regions[0]["end"])


# --- the timeline policy is one policy ----------------------------------------


def test_applied_audio_offset_matches_the_words_shift():
    """The silence regions must move onto the words' timeline by EXACTLY the shift
    _apply_audio_start_offset gives the words -- same thresholds, same refusals."""
    for offset in (None, -1.5, -0.001, 0.0, 0.01, 0.05, 0.06, 1.5):
        words = [mkword("x", 1.0, 2.0)]
        segs = [{"start": 0.0, "end": 3.0, "no_speech_prob": 0.0}]
        generate._apply_audio_start_offset(words, segs, 10.0, offset)
        shift = generate._applied_audio_offset(offset)
        assert words[0]["start"] == 1.0 + shift
        assert segs[0]["start"] == 0.0 + shift
        assert (shift == 0.0) == (offset is None or offset < 0 or abs(offset) <= generate.AUDIO_START_THRESHOLD)


def test_silence_normalize_is_identity_without_regions():
    words = [mkword("a", 1.0, 1.5, seg=0)]
    segments = [{"start": 0.0, "end": 14.0, "no_speech_prob": 0.0}]
    ws, segs = silence.normalize(words, segments, [])
    assert segs == segments
    assert ws == words
