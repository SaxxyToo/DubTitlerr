"""Unit tests for generate.py's needs_work() pre-filter (T18) and process()'s skip
guards. No CUDA/model needed -- the faster_whisper import is stubbed so generate.py can
be imported without the CUDA stack that only exists in the subgen runtime image it's
meant to run in (see generate.py's module docstring).

DIVERGENCE from the v1-polish spec (phase 4, case 7: "ffprobe says
a Dubtitles track present but no stamp -> False (backstop)"): that backstop no longer
exists. needs_work() is a *stat-only* pre-filter -- its own comment in generate.py says
so explicitly ("Cheap pre-filter (stat only, no ffprobe/model)") -- and never called
ffprobe; the ffprobe "already muxed" check that lived one level down in process() was
REMOVED by the strip-at-mux change, because
mux.py now REPLACES the old Dubtitles track instead of refusing to touch the file.
Cases 1-6 below are tested against the real needs_work(); case 7 is inverted into
test_process_no_longer_skips_on_an_embedded_dubtitles_track.
"""

import json
import math
import os
import pathlib
import sys
import types

import pytest
import store_seed

from dubtitlerr.core import artifact_store, common, media_select
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import qc, reflow

# Old beside-media names for the kinds the store owns now (P39-B2).
_STORE_SIDECAR_NAMES = {
    "ep.dubtitles.conf.json": "conf",
    "ep.dubtitles.qc.json": "qc",
    "ep.dubtitles.words.json": "words",
    "ep.dubtitles.cuts.json": "cuts",
}


def _stub_faster_whisper():
    """generate.py does `from faster_whisper import WhisperModel` at module scope --
    that package (~2GB with torch+ctranslate2) is intentionally not installed in this
    dev venv; it only exists in the CUDA subgen image. Stub it so the module can be
    imported to test its pure/stat-only logic. Raises if anything actually tries to
    instantiate a model, so an accidental hermeticity violation fails loudly."""
    if "faster_whisper" in sys.modules:
        return
    fake = types.ModuleType("faster_whisper")

    class _UnusedWhisperModel:
        def __init__(self, *a, **kw):
            raise AssertionError("WhisperModel must never be instantiated by these tests")

    fake.WhisperModel = _UnusedWhisperModel
    sys.modules["faster_whisper"] = fake


_stub_faster_whisper()
from dubtitlerr.pipeline import (  # noqa: E402
    generate,  # must follow the faster_whisper stub above
    generate_config,
)

# Saved before any fixture can stub it: the gate tests below restore the REAL classifier
# (which calls media_select.classify_original) and fake only ffprobe beneath it.
_REAL_ORIGINAL_STATE = generate.original_state


@pytest.fixture(autouse=True)
def _dubbed_show(monkeypatch):
    """Every episode is a dub show unless a test says otherwise (#307).

    The English-original gate now FAILS CLOSED on a probe failure, and these episodes are
    fake files a real ffprobe cannot read -- without this fixture, process() would (rightly)
    skip every one of them as unclassifiable. Stubbed at generate's own seam so the
    _audio_streams/eng_audio_index tests keep exercising their fake ffprobe subprocess. The
    gate's own answers have their tests in test_mux_english_original.py and
    test_english_original.py.
    """
    monkeypatch.setattr(generate, "original_state", lambda video: (media_select.ORIGINAL_DUBBED, ""))


def _real_needs_work():
    """Pull the real nested needs_work() out of main() by its code object, instead of
    reimplementing its checks in the test (which would only test a copy, never the real
    function). This is safe because needs_work() closes over none of main()'s locals
    (asserted below via co_freevars) -- it only touches module globals -- so binding its
    code object to generate's module dict reproduces it byte-for-byte."""
    for const in generate.main.__code__.co_consts:
        if isinstance(const, type(generate.main.__code__)) and const.co_name == "needs_work":
            assert const.co_freevars == (), "needs_work now closes over main() locals; extraction is stale"
            return types.FunctionType(const, vars(generate))
    raise AssertionError("generate.main() no longer defines a nested needs_work()")


def test_needs_work_matrix(tmp_path, monkeypatch):
    needs_work = _real_needs_work()
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)

    # 1. muxed `done` artifact present and valid (size/mtime match) -> no work needed
    stem = str(tmp_path / "ep")
    common.write_stamp(stem + generate.STAMP_SUFFIX, str(v))
    assert needs_work(str(v)) is False
    artifact_store.delete(stem, "done")

    # 2. .ass sidecar present -> already assembled -> no work needed
    ass = tmp_path / "ep.eng.dubtitles.ass"
    ass.write_text("x")
    assert needs_work(str(v)) is False
    ass.unlink()

    # 3. .srt sidecar + SKIP_IF_SRT=1 (default) -> already generated, awaiting assemble
    monkeypatch.setenv("SKIP_IF_SRT", "1")
    srt = tmp_path / "ep.eng.dubtitles.srt"
    srt.write_text("x")
    assert needs_work(str(v)) is False
    srt.unlink()

    # 4. fail poison marker present -> skip (a prior hard crash; clear it in the store to retry)
    artifact_store.put(stem, "fail", "")
    assert needs_work(str(v)) is False
    artifact_store.delete(stem, "fail")

    # 5. no sidecar/stamp/marker at all -> needs work
    assert needs_work(str(v)) is True

    # 6. stamp present but STALE (video replaced -> size mismatch) -> needs re-work
    common.write_stamp(stem + generate.STAMP_SUFFIX, str(v))
    v.write_bytes(b"y" * 5000)  # "replaced" download, different size
    assert needs_work(str(v)) is True


def _ffprobe_reports_a_dubtitles_track(monkeypatch):
    """Make any ffprobe subprocess call answer "this file has a Dubtitles subtitle track"
    -- i.e. exactly the condition the retired SKIP_IF_MUXED backstop keyed on."""
    import types as _types

    def run(cmd, **kw):
        return _types.SimpleNamespace(
            stdout=json.dumps({"streams": [{"index": 2, "tags": {"title": "Dubtitles"}}]}), returncode=0
        )

    monkeypatch.setattr(generate.subprocess, "run", run)


def test_process_runs_on_an_english_original_show(monkeypatch, tmp_path):
    """#415: an English original (every audio track English) is transcribed like a dub; the
    owner publishes those shows too. It gets past the gate to audio selection."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "original_state", _REAL_ORIGINAL_STATE)  # the real rule, fake ffprobe beneath
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda video, timeout: [{"tags": {"language": "eng"}}])
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"  # past the gate, stopped by the audio check


def test_process_still_runs_on_a_japanese_original_with_an_english_dub(monkeypatch, tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "original_state", _REAL_ORIGINAL_STATE)
    monkeypatch.setattr(
        media_select,
        "probe_audio_streams",
        lambda video, timeout: [{"tags": {"language": "jpn"}}, {"tags": {"language": "eng"}}],
    )
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"  # past the new check, stopped by the old one


def test_english_original_outcome_counts_as_passed():
    """It is a legitimate skip, so a sweep must not read it as a failure and block the mux."""
    assert "english-original" in common.STAGE_OUTCOMES


def test_process_fails_closed_when_the_english_original_probe_fails(monkeypatch, tmp_path):
    """#307: one ffprobe error must never carry an English original through transcription.
    No media is processed (extract_wav never runs) and the reason is recorded in generate's
    crash record; no fail marker is set, so the next sweep retries the episode."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    stem = str(tmp_path / "ep")

    def boom(video, timeout):
        raise media_select.MediaProbeError("ffprobe exited 1: unreadable")

    def no_extract(*a, **kw):
        raise AssertionError("no media may be processed on a failed probe")

    monkeypatch.setattr(generate, "original_state", _REAL_ORIGINAL_STATE)
    monkeypatch.setattr(media_select, "probe_audio_streams", boom)
    monkeypatch.setattr(generate, "extract_wav", no_extract)
    assert generate.process(str(v)) == "probe-failed"
    crash = artifact_store.get_json(stem, "crash")
    assert crash and "unreadable" in crash["msg"], "the reason is recorded"
    assert not artifact_store.exists(stem, "fail"), "a probe failure must not poison the episode"


def test_process_fails_closed_when_the_probe_reports_no_audio(monkeypatch, tmp_path):
    """An empty stream list is no verdict either (a corrupt container can produce one without
    failing): fail closed exactly like the error case."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)

    def no_extract(*a, **kw):
        raise AssertionError("no media may be processed on an unknown probe")

    monkeypatch.setattr(generate, "original_state", _REAL_ORIGINAL_STATE)
    monkeypatch.setattr(media_select, "probe_audio_streams", lambda video, timeout: [])
    monkeypatch.setattr(generate, "extract_wav", no_extract)
    assert generate.process(str(v)) == "probe-failed"


def test_process_no_longer_skips_on_an_embedded_dubtitles_track(monkeypatch, tmp_path):
    """Case 7 from T18/spec.md, RETIRED. The SKIP_IF_MUXED ffprobe backstop is gone: an
    embedded Dubtitles track no longer means "done", because mux now replaces that track
    rather than duplicating it. Without this, a version-bump regeneration would
    silently no-op on every already-dubbed episode. process() must run past the muxed
    check (it stops at the next gate -- no English audio -- proving it got there)."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    _ffprobe_reports_a_dubtitles_track(monkeypatch)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"


def test_process_ffprobe_muxed_helper_is_gone():
    """generate.has_dubtitles_track() had exactly one caller (the retired guard); leaving
    it behind would invite a future re-introduction of the same false-positive skip.
    mux.has_dubtitles_track(info) is the surviving one -- it verifies, it does not skip."""
    assert not hasattr(generate, "has_dubtitles_track")


def test_process_skips_on_a_current_version_stamp(monkeypatch, tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    common.write_stamp(str(tmp_path / ("ep" + generate.STAMP_SUFFIX)), str(v))
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "already-muxed"


def test_process_retranscribes_a_file_whose_stamp_is_from_an_older_pipeline_version(monkeypatch, tmp_path):
    """The version-aware stamp is now the sole skip guard, so it is also the sole
    regeneration trigger: bump a tier version and the v1-stamped file transcribes again."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    common.write_stamp(str(tmp_path / ("ep" + generate.STAMP_SUFFIX)), str(v))
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    _ffprobe_reports_a_dubtitles_track(monkeypatch)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"


# --- V2 A6: word_probs field on dubtitles.conf.json --------------------------


def test_card_word_probs_selects_by_time_overlap():
    """_card_word_probs() joins a card's [start, end] window against the full
    per-episode word list by time overlap (reflow's Card doesn't retain which whisper
    words built it -- see the function's docstring). A word entirely outside the
    window is excluded; a word overlapping it is included, rounded to 3 places."""
    words = [
        {"text": "Hello", "start": 0.0, "end": 0.3, "prob": 0.9512, "seg": 0},
        {"text": "there.", "start": 0.3, "end": 0.8, "prob": 0.10004, "seg": 0},
        {"text": "Later.", "start": 5.0, "end": 5.4, "prob": 0.99, "seg": 1},
    ]
    card = {"start": 0.0, "end": 0.8}
    assert generate._card_word_probs(card, words) == [0.951, 0.1]


def test_card_word_probs_empty_when_no_overlap():
    words = [{"text": "x", "start": 10.0, "end": 10.5, "prob": 0.5, "seg": 0}]
    assert generate._card_word_probs({"start": 0.0, "end": 1.0}, words) == []


def test_card_word_probs_joins_on_source_not_display_timing():
    """C6: the forward steal moves DISPLAY timing; the audio a card describes never
    moves. Joining on the display window hands the LLM the NEIGHBOUR's word confidences
    -- a false positive on the runt that stole the time and a false negative on the card
    that actually holds the mis-heard word. Task 9 repointed overlap_ref(); this is the
    other evidence consumer."""
    words = [
        {"text": " Huh.", "start": 10.0, "end": 10.05, "prob": 0.9, "seg": 0},
        {"text": " friend,", "start": 10.2, "end": 10.5, "prob": 0.05, "seg": 0},
    ]
    runt = {"start": 10.0, "end": 10.83, "source_start": 10.0, "source_end": 10.05}
    displaced = {"start": 10.913, "end": 11.743, "source_start": 10.2, "source_end": 10.5}
    assert generate._card_word_probs(runt, words) == [0.9]
    assert generate._card_word_probs(displaced, words) == [0.05]


def test_card_word_probs_falls_back_to_display_timing():
    """Back-compat, matching overlap_ref(): a card without the C6 source window (a
    pre-C6 sidecar) still joins on its display window rather than raising."""
    words = [{"text": " x", "start": 0.0, "end": 0.5, "prob": 0.4, "seg": 0}]
    assert generate._card_word_probs({"start": 0.0, "end": 1.0}, words) == [0.4]


class _FakeWord:
    def __init__(self, text, start, end, prob):
        self.word, self.start, self.end, self.probability = text, start, end, prob


class _FakeSegment:
    def __init__(self, start, end, nsp, words):
        self.start, self.end, self.no_speech_prob, self.words = start, end, nsp, words
        self.avg_logprob = -0.1  # only used by the no-word-timestamps fallback (unused here)


class _FakeModel:
    def __init__(self, segs):
        self._segs = segs

    def transcribe(self, *a, **kw):
        return self._segs, object()


def test_word_probs_written_to_conf_json(monkeypatch, tmp_path):
    """End-to-end through process(): a low-probability word inside an otherwise
    fine-avg_logprob card still shows up in dubtitles.conf.json's word_probs list
    (the field repair.has_low_prob_word() -- A7 -- reads), matching the card's word
    count in this no-correction, no-collapse case."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95), _FakeWord(" there.", 0.3, 0.9, 0.10)]
    seg = _FakeSegment(0.0, 0.9, 0.05, words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg]))

    assert generate.process(str(v)) == "ok"
    conf = store_seed.load(str(tmp_path / "ep.dubtitles.conf.json"), "conf")
    assert len(conf) == 1
    assert conf[0]["word_probs"] == [0.95, 0.1]
    assert len(conf[0]["word_probs"]) == len(conf[0]["text"].split())


def test_process_records_the_text_build_version_beside_the_cards(monkeypatch, tmp_path):
    """The ``text-build`` marker is what write_stamp reads back on delivery (issue #160).

    Without it, write_stamp falls back to today's TEXT_VERSION, so a delivery republishing
    pre-bump cards stamps them current and the bump's re-derive is silently swallowed --
    the exact failure that left 206 episodes reading as up to date. process() writes the
    cards, so process() must leave the marker that says which build they are.
    """
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95), _FakeWord(" there.", 0.3, 0.9, 0.10)]
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([_FakeSegment(0.0, 0.9, 0.05, words)]))

    assert generate.process(str(v)) == "ok"
    build = store_seed.load(str(tmp_path / "ep.dubtitles.text-build"), "text-build")
    assert build, "process() must write the text-build marker with the cards"
    assert build["text_version"] == common.TEXT_VERSION
    assert isinstance(build["at"], float), "the marker carries the build time presentation.is_stale compares"


def test_a_cackle_token_is_reduced_before_the_srt_is_written(monkeypatch, tmp_path):
    """End-to-end through process(): the 446-character CSM cackle becomes six repeats and
    an ellipsis, the card is still written, and the QC counter records the reduction.

    A trailing '!' is deliberate: reflow._collapse_repeats only matches a word that is
    ENTIRELY one unit repeated, so punctuation on the token is how a real cackle survives
    to the publish gate. This arm runs on the CARD, where that punctuation no longer hides
    the repeat.
    """
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    cackle = "Ke" + "ke" * 222
    words = [_FakeWord(" " + cackle + "!", 1434.0, 1435.32, 0.9)]
    seg = _FakeSegment(1434.0, 1435.32, 0.05, words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg]))

    assert generate.process(str(v)) == "ok"
    srt = (tmp_path / ("ep" + generate.SUFFIX)).read_text()
    assert "Kekekekekeke…" in srt
    assert cackle not in srt
    sidecar = store_seed.load(str(tmp_path / ("ep" + generate.QC_SUFFIX)), "qc")
    assert sidecar["counters"]["token_runs_reduced"] == 1


def test_boilerplate_head_block_is_dropped_before_the_srt_is_written(monkeypatch, tmp_path):
    """End-to-end through process(): arm #5 removes the leading non-dialogue block.

    The lines are the real Afro Samurai S01E01 block, chosen because the blocklist does NOT
    catch them -- "derivative work of the Touhou Project" has no blocklist alternative, and
    the text is unique, so no repetition arm sees it either. Only position + the arm #5
    template can explain the drop.
    """
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    segs = [
        _FakeSegment(0.0, 1.5, 0.05, [_FakeWord(" This video is a derivative work of the Touhou Project.", 0.0, 1.5, 0.9)]),
        _FakeSegment(2.0, 3.5, 0.05, [_FakeWord(" I'm sorry for the poor quality.", 2.0, 3.5, 0.9)]),
        _FakeSegment(20.0, 21.5, 0.05, [_FakeWord(" Wait here,", 20.0, 21.5, 0.9)]),
    ]
    monkeypatch.setattr(generate, "WMODEL", _FakeModel(segs))

    assert generate.process(str(v)) == "ok"
    srt = (tmp_path / ("ep" + generate.SUFFIX)).read_text()
    assert "Touhou" not in srt and "poor quality" not in srt
    assert "Wait here," in srt
    sidecar = store_seed.load(str(tmp_path / ("ep" + generate.QC_SUFFIX)), "qc")
    assert sidecar["counters"]["dropped_boilerplate"] == 2
    events = [e for e in sidecar["events"] if e["reason"] == "boilerplate"]
    assert [e["text"] for e in events] == [
        "This video is a derivative work of the Touhou Project.",
        "I'm sorry for the poor quality.",
    ]
    assert {e["run"] for e in events} == {"leading"}


def test_a_trailing_dialogue_line_beginning_with_thanks_is_not_boilerplate(monkeypatch, tmp_path):
    """The Demon Slayer S04E01 last line, as the pipeline sees it: kept, not flagged."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    segs = [
        _FakeSegment(0.0, 1.5, 0.05, [_FakeWord(" He's sound asleep.", 0.0, 1.5, 0.9)]),
        _FakeSegment(3.0, 4.5, 0.05, [_FakeWord(" Thanks for watching him.", 3.0, 4.5, 0.9)]),
    ]
    monkeypatch.setattr(generate, "WMODEL", _FakeModel(segs))

    assert generate.process(str(v)) == "ok"
    srt = (tmp_path / ("ep" + generate.SUFFIX)).read_text()
    assert "Thanks for watching him." in srt
    sidecar = store_seed.load(str(tmp_path / ("ep" + generate.QC_SUFFIX)), "qc")
    assert sidecar["counters"]["dropped_boilerplate"] == 0


def test_word_probs_stay_with_their_own_card_across_a_forward_steal(monkeypatch, tmp_path):
    """End-to-end: a runt steals time from its successor, so the successor's DISPLAY
    window no longer contains its own audio. Each card's word_probs must still describe
    ITS text -- one probability per word, and the 0.05 on the card that actually
    contains the mis-heard word (repair.has_low_prob_word reads exactly this list)."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: None)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    words = [
        _FakeWord(" Huh.", 10.0, 10.05, 0.9),
        _FakeWord(" Hello", 10.2, 10.25, 0.9),
        _FakeWord(" there", 10.3, 10.35, 0.9),
        _FakeWord(" friend,", 10.36, 10.42, 0.05),
        _FakeWord(" okay?", 10.43, 10.5, 0.9),
    ]
    seg = _FakeSegment(10.0, 10.5, 0.05, words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg]))

    assert generate.process(str(v)) == "ok"
    conf = store_seed.load(str(tmp_path / "ep.dubtitles.conf.json"), "conf")
    assert len(conf) == 2
    assert conf[1]["start"] > conf[1]["source_start"]  # the steal really displaced it
    for row in conf:
        assert len(row.get("word_probs", [])) == len(row["text"].split())
    assert 0.05 not in conf[0]["word_probs"]  # the runt is not credited with it
    assert 0.05 in conf[1]["word_probs"]  # the card that said it is


# --- V2 A8: WHISPER_AUDIO_FILTER in extract_wav() -----------------------------


def test_extract_wav_appends_audio_filter_by_default(monkeypatch, tmp_path):
    """The default WHISPER_AUDIO_FILTER (highpass+compand) is appended as -af to the
    ffmpeg command, right before the output path."""
    calls = []
    monkeypatch.setattr(
        generate.subprocess,
        "run",
        lambda cmd, **kw: calls.append(cmd) or generate.subprocess.CompletedProcess(cmd, 0),
    )
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x" * 2000)  # extract_wav's success check is stat-only; run() is faked
    assert generate.extract_wav("ep.mkv", 1, str(wav)) is True
    cmd = next(c for c in calls if c[0] == "ffmpeg")  # a channel probe may run first
    assert cmd[-1] == str(wav)
    assert cmd[-3:-1] == ["-af", generate.AUDIO_FILTER]
    assert generate.AUDIO_FILTER.startswith("highpass=f=80")  # matches the spec's Data contracts default


def _fake_ffmpeg(monkeypatch, returncode, size):
    """subprocess.run stand-in that writes a `size`-byte wav to the output path (the last
    argv element) and reports `returncode`."""

    def run(cmd, **kw):
        if cmd[0] == "ffprobe":  # extract_wav's channel probe: its last argv is the VIDEO, never write it
            return generate.subprocess.CompletedProcess(cmd, 0, '{"streams": [{"channels": 2}]}', "")
        with open(cmd[-1], "wb") as f:
            f.write(b"x" * size)
        return generate.subprocess.CompletedProcess(cmd, returncode, b"", b"")

    monkeypatch.setattr(generate.subprocess, "run", run)


def test_extract_wav_failing_ffmpeg_returns_false_and_removes_the_partial_wav(monkeypatch, tmp_path):
    """A wav truncated by a failing ffmpeg is bigger than 1000 bytes, so the size check alone
    called it a success and the episode shipped a subtitle for part of the audio."""
    wav = tmp_path / "a.wav"
    _fake_ffmpeg(monkeypatch, returncode=1, size=5000)
    assert generate.extract_wav("ep.mkv", 1, str(wav)) is False
    assert not wav.exists()


def test_extract_wav_clean_exit_with_a_real_wav_is_true(monkeypatch, tmp_path):
    """Guard."""
    wav = tmp_path / "a.wav"
    _fake_ffmpeg(monkeypatch, returncode=0, size=5000)
    assert generate.extract_wav("ep.mkv", 1, str(wav)) is True


def test_extract_wav_clean_exit_with_a_tiny_wav_is_false(monkeypatch, tmp_path):
    """Guard: the size check stays."""
    wav = tmp_path / "a.wav"
    _fake_ffmpeg(monkeypatch, returncode=0, size=10)
    assert generate.extract_wav("ep.mkv", 1, str(wav)) is False


def test_process_logs_chown_failure_instead_of_swallowing(monkeypatch, tmp_path, capsys):
    """V2 C10: a chown failure (e.g. not running as root) is logged, not silently
    swallowed, and must not abort the episode."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95)]
    seg = _FakeSegment(0.0, 0.3, 0.05, words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg]))

    def _boom(*a, **kw):
        raise OSError("Operation not permitted")

    monkeypatch.setattr(generate.os, "chown", _boom)

    assert generate.process(str(v)) == "ok"
    out = capsys.readouterr().out
    # the conf/qc/words rows live in the store now; only the srt file is chowned
    assert out.count("chown failed for") == 1  # srt


def test_extract_wav_no_filter_when_empty(monkeypatch, tmp_path):
    """Empty WHISPER_AUDIO_FILTER ("" -- the pre-A8 opt-out) must NOT add -af at all,
    reproducing the exact pre-A8 ffmpeg command."""
    calls = []
    monkeypatch.setattr(generate_config, "AUDIO_FILTER", "")
    monkeypatch.setattr(
        generate.subprocess,
        "run",
        lambda cmd, **kw: calls.append(cmd) or generate.subprocess.CompletedProcess(cmd, 0),
    )
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x" * 2000)
    generate.extract_wav("ep.mkv", 1, str(wav))
    assert "-af" not in calls[0]


# --- V2 C1: glossaries/<show>.lastrun.json ------------------------------------


def test_lastrun_json_written_after_show(monkeypatch, tmp_path):
    """End-to-end through main(): after processing every episode in a --root-less,
    explicit-file run (one file = "a show" here), main() writes GLOSS_DIR's
    <show>.lastrun.json with the run's totals. GLOSS_DIR is redirected to tmp_path
    (module-level constant, not re-read from env at call time -- monkeypatch the
    attribute, same as AUDIO_FILTER above)."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setenv("SHOW_NAME", "Test Show")
    monkeypatch.setattr(generate_config, "GLOSS_DIR", str(tmp_path))

    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95), _FakeWord(" there.", 0.3, 0.9, 0.10)]
    seg = _FakeSegment(0.0, 0.9, 0.05, words)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: _FakeModel([seg]))
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    generate.main()

    lr = json.loads((tmp_path / "Test Show.lastrun.json").read_text())
    assert lr["show"] == "Test Show"
    assert lr["episodes_total"] == 1 and lr["episodes_transcribed"] == 1
    assert lr["cards_written"] == 1
    assert lr["dropped_hallucination"] == 0
    assert lr["collapsed_runs"] == 0
    assert lr["flagged"] == 1  # the low-prob "there." word drags avg_logprob into flag_reason()
    assert lr["model"] == generate.MODEL
    assert lr["elapsed_s"] >= 0
    assert "model_version" in lr and "glossary_version" in lr


def test_lastrun_json_show_falls_back_when_unset(monkeypatch, tmp_path):
    """No SHOW_NAME env and no glossary 'show' field -> falls back to a safe filename
    instead of writing a leading-dot ".lastrun.json" hidden file."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.delenv("SHOW_NAME", raising=False)
    monkeypatch.setattr(generate_config, "GLOSS_DIR", str(tmp_path))

    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95)]
    seg = _FakeSegment(0.0, 0.3, 0.05, words)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: _FakeModel([seg]))
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    generate.main()

    assert not (tmp_path / ".lastrun.json").exists()
    lr = json.loads((tmp_path / "unknown_show.lastrun.json").read_text())
    assert lr["show"] == "unknown_show"


# --- no-glossary warning: a show generated with no name protection ---------------------
#
# DAN DA DAN ran on 2026-11-19 with `glossary_version: none` and nothing said so: the run
# looked normal in the log and in lastrun.json. A glossary-less episode carries no name
# protection at all -- the decoder prompt has no cast list, glossary.correct is a no-op and
# repair has no anchors -- so it must be visible while it happens and countable afterwards.


def _no_gloss_run(monkeypatch, tmp_path, glossary=None):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setenv("SHOW_NAME", "Test Show")
    monkeypatch.setattr(generate_config, "GLOSS_DIR", str(tmp_path))
    monkeypatch.delenv("GLOSSARY_FILE", raising=False)
    if glossary is not None:
        gpath = tmp_path / "Test Show.json"
        gpath.write_text(json.dumps(glossary))
        monkeypatch.setenv("GLOSSARY_FILE", str(gpath))

    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95)]
    seg = _FakeSegment(0.0, 0.3, 0.05, words)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: _FakeModel([seg]))
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])
    return v


def test_a_glossaryless_run_warns_per_episode_and_counts_it(monkeypatch, tmp_path, capsys):
    _no_gloss_run(monkeypatch, tmp_path)
    generate.main()

    out = capsys.readouterr().out
    assert "WARNING: generated without glossary (no name protection)" in out
    assert "Test Show" in out and "ep.mkv" in out, "the line must name the show and the episode"
    lr = json.loads((tmp_path / "Test Show.lastrun.json").read_text())
    assert lr["no_glossary"] == 1, "the sweep summary must carry the count"
    assert lr["glossary_version"] == "none"


def test_a_run_with_a_glossary_does_not_warn(monkeypatch, tmp_path, capsys):
    _no_gloss_run(monkeypatch, tmp_path, glossary={"show": "Test Show", "names": ["Luffy"], "hard_fixes": {}})
    generate.main()

    out = capsys.readouterr().out
    assert "generated without glossary" not in out
    lr = json.loads((tmp_path / "Test Show.lastrun.json").read_text())
    assert lr["no_glossary"] == 0
    assert lr["glossary_version"] != "none"


# --- V2 C15: CUDA error gating uses exception TYPE, not a "cuda" substring match -------


def _fail_marker(video):
    """The episode stem whose `fail` store row is generate's poison marker (P39)."""
    return os.path.splitext(video)[0]


def test_runtimeerror_poisons_episode_and_exits(monkeypatch, tmp_path):
    """A RuntimeError (what faster-whisper/ctranslate2 actually raise for a real GPU
    error) must exit(3) and leave the .fail marker in place -- the episode stays
    poisoned so the loop relauncher's fresh-GPU-context restart skips it, matching the
    pre-C15 behavior for a genuine CUDA/OOM failure."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())

    def _boom(video):
        artifact_store.put(_fail_marker(video), "fail", "")  # simulate process()'s in-flight marker
        raise RuntimeError("CUDA error: out of memory")

    monkeypatch.setattr(generate, "process", _boom)
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    with pytest.raises(SystemExit) as ei:
        generate.main()
    assert ei.value.code == 3
    assert artifact_store.exists(_fail_marker(str(v)), "fail")  # NOT removed -- stays poisoned


def test_non_runtimeerror_mentioning_cuda_does_not_poison(monkeypatch, tmp_path):
    """The OLD substring-match gate (`"cuda" in str(e).lower()`) would have falsely
    poisoned/exited on this: a ValueError that merely mentions "cuda" in its message,
    with nothing to do with the GPU context. The new isinstance(e, RuntimeError) gate
    must NOT exit, must clear the .fail marker so the episode retries next sweep, and
    must persist a JSON crash record."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    monkeypatch.setattr(generate_config, "GLOSS_DIR", str(tmp_path))  # let main() finish (C1 write)

    def _boom(video):
        artifact_store.put(_fail_marker(video), "fail", "")
        raise ValueError("bad value near a cuda-adjacent buffer index")

    monkeypatch.setattr(generate, "process", _boom)
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    generate.main()  # must NOT sys.exit

    assert not artifact_store.exists(_fail_marker(str(v)), "fail")  # cleared -- retries next sweep
    crash = artifact_store.get_json(str(tmp_path / "ep"), "crash")
    assert crash["exc_type"] == "ValueError"
    assert crash["path"] == str(v)
    assert "cuda" in crash["msg"].lower()


# --- A2: an endpoint failure is a retry, not a GPU crash ------------------------------


def _stub_endpoint(monkeypatch, tmp_path, body):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"\0" * 2048)

    def _mk(w, out):
        open(out, "wb").write(b"fake-mp3")
        return True

    monkeypatch.setattr(generate, "_mp3_for_upload", _mk)
    monkeypatch.setattr(generate, "_asr_key", lambda: "k")
    # A keyed call needs https; the built-in default is a keyless plain-http LAN endpoint.
    monkeypatch.setattr(generate_config, "ASR_URL", "https://asr.example.test/v1/audio/transcriptions")
    monkeypatch.setattr(generate, "_post_multipart", lambda *a, **k: (200, body))
    return str(wav)


def test_endpoint_error_body_raises_endpoint_error(monkeypatch, tmp_path):
    """A 200 response carrying an error object has no segments. That is an endpoint
    failure, not an empty transcript, and must not be mistaken for a CUDA crash."""
    wav = _stub_endpoint(monkeypatch, tmp_path, '{"error": {"message": "no such model"}}')
    with pytest.raises(generate.EndpointAsrError):
        generate.endpoint_transcribe(wav)


def test_endpoint_no_speech_raises_endpoint_error(monkeypatch, tmp_path):
    wav = _stub_endpoint(monkeypatch, tmp_path, '{"text": "", "segments": []}')
    with pytest.raises(generate.EndpointAsrError):
        generate.endpoint_transcribe(wav)


def test_endpoint_error_is_not_a_runtime_error():
    """The poison decision is isinstance(e, RuntimeError), so this must never be one."""
    assert not issubclass(generate.EndpointAsrError, RuntimeError)


def test_endpoint_error_does_not_poison_the_episode(monkeypatch, tmp_path):
    """Marker cleared, crash record written, no exit: the episode retries next sweep."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    monkeypatch.setattr(generate_config, "GLOSS_DIR", str(tmp_path))

    def _boom(video):
        artifact_store.put(_fail_marker(video), "fail", "")
        raise generate.EndpointAsrError("endpoint returned no segments")

    monkeypatch.setattr(generate, "process", _boom)
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    generate.main()  # must NOT sys.exit

    assert not artifact_store.exists(_fail_marker(str(v)), "fail")
    crash = artifact_store.get_json(str(tmp_path / "ep"), "crash")
    assert crash["exc_type"] == "EndpointAsrError"


def test_endpoint_error_gives_up_after_three_attempts(monkeypatch, tmp_path):
    """Three consecutive endpoint failures retire the episode with a marker instead of
    retrying forever. No empty sidecar is written, so it stays visible as a gap."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    monkeypatch.setattr(generate_config, "GLOSS_DIR", str(tmp_path))
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setattr(generate_config, "ENDPOINT_MAX_ATTEMPTS", 3)
    artifact_store.put_json(str(tmp_path / "ep"), "crash", {"attempts": 2})

    def _boom(video):
        artifact_store.put(_fail_marker(video), "fail", "")
        raise generate.EndpointAsrError("endpoint returned no segments")

    real_process = generate.process
    monkeypatch.setattr(generate, "process", _boom)
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    generate.main()

    marker = artifact_store.get_json(str(tmp_path / "ep"), "no-speech")
    assert marker["attempts"] == 3
    assert marker["exc_type"] == "EndpointAsrError"
    assert not artifact_store.exists(_fail_marker(str(v)), "fail")

    # and a marked episode is skipped, not retried
    assert real_process(str(v)) == "no-speech"


# --- a version bump must not be defeated by a leftover sidecar ----------------
#
# mux removes sidecars only AFTER stamping, so a crash/kill in that window (or a
# skip-no-room mux) leaves a stale stamp beside a stale .ass/.srt. The sidecar-existence
# skips below are not version-aware on their own: without the clear-out, generate would
# return "already-ass" forever while mux re-embedded that OLD subtitle and stamped it
# CURRENT -- the episode would read as regenerated while still containing v1 content.


def _stale_stamped(tmp_path, monkeypatch, leftovers=(), fresh=()):
    """A file stamped by a superseded pipeline version, with `leftovers` (sidecars from
    that same old run, so OLDER than the stamp) and/or `fresh` sidecars (this
    regeneration's own work, written after the stamp).

    conf/qc/words/cuts are store rows now: their ``updated_at`` is the age evidence, so a
    leftover seeds a row backdated to before the stamp. The srt/ass deliverables stay files.
    """
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    common.write_stamp(str(tmp_path / ("ep" + generate.STAMP_SUFFIX)), str(v))
    stamp_mtime = artifact_store.mtime(str(tmp_path / "ep"), "done")
    assert stamp_mtime is not None

    def seed(name, at):
        kind = _STORE_SIDECAR_NAMES.get(name)
        if kind:
            store_seed.seed_aged(str(tmp_path / name), kind, [] if kind == "conf" else {}, at)
            return
        p = tmp_path / name
        p.write_text("output from the previous pipeline version")
        os.utime(p, (at, at))

    for name in leftovers:
        seed(name, stamp_mtime - 60)  # written before the stamp
    for name in fresh:
        seed(name, stamp_mtime + 60)  # written after the stamp
    monkeypatch.setattr(common, "TEXT_VERSION", common.TEXT_VERSION + 1)
    return v


def test_stale_version_file_discards_its_leftover_ass_sidecar(monkeypatch, tmp_path):
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.ass.work"])
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"  # NOT "already-ass"
    assert not (tmp_path / "ep.eng.dubtitles.ass.work").exists()


def test_stale_version_file_discards_its_leftover_srt_and_conf(monkeypatch, tmp_path):
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.srt.work", "ep.dubtitles.conf.json"])
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"  # NOT "already-srt"
    assert not (tmp_path / "ep.eng.dubtitles.srt.work").exists()
    assert not store_seed.has(str(tmp_path / "ep.dubtitles.conf.json"), "conf")


def test_current_version_file_keeps_its_sidecars(monkeypatch, tmp_path):
    """Only a STALE-version stamp condemns the sidecars. A file awaiting its first mux
    (current version, sidecar present) must still skip and keep its work."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    (tmp_path / "ep.eng.dubtitles.ass.work").write_text("fresh, awaiting mux")
    assert generate.process(str(v)) == "already-ass"
    assert (tmp_path / "ep.eng.dubtitles.ass.work").exists()


def test_a_sourced_dub_en_sidecar_never_makes_an_episode_count_as_done(monkeypatch, tmp_path):
    """SKIP_IF_SRT only recognizes our own .eng.dubtitles.srt; a sourced .dub.en.srt is
    never a finished episode."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    (tmp_path / "ep.dub.en.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")
    monkeypatch.setenv("SKIP_IF_SRT", "1")
    monkeypatch.setattr(generate, "original_state", lambda video: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"  # NOT already-srt
    assert (tmp_path / "ep.dub.en.srt").exists()


def test_the_sourced_dub_en_suffixes_are_never_ours():
    from dubtitlerr.pipeline import generate_config as gc
    from dubtitlerr.pipeline import mux

    assert gc.SOURCED_SUFFIXES == (".dub.en.ass", ".dub.en.srt")
    assert not set(gc.FILE_SIDECAR_SUFFIXES) & set(gc.SOURCED_SUFFIXES)
    assert mux.SIDECAR_SUFFIX == ".eng.dubtitles"


def test_needs_work_true_for_a_stale_version_file_with_a_sidecar(monkeypatch, tmp_path):
    """The stat-only pre-filter has to agree, or process() is never reached and the
    clear-out above never runs."""
    needs_work = _real_needs_work()
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.ass.work"])
    assert needs_work(str(v)) is True


def test_stale_version_file_keeps_a_sidecar_newer_than_its_stamp(monkeypatch, tmp_path):
    """The stamp only advances when mux succeeds, so between "generate re-transcribed" and
    "mux stamped" a FRESH sidecar sits beside a STALE stamp -- for at least MERGE_INTERVAL,
    and indefinitely if the mux keeps failing (skip-no-room, verify-*). Discarding it there
    would re-run Whisper on every resume pass; worse, gen_loop.sh's stall detector counts
    .srt files, so the deletions read as "no progress" and it abandons the show
    mid-regeneration. A sidecar newer than the stamp is this run's own work: keep it."""
    v = _stale_stamped(tmp_path, monkeypatch, fresh=["ep.eng.dubtitles.srt.work", "ep.dubtitles.conf.json"])
    assert generate.process(str(v)) == "already-srt"
    assert (tmp_path / "ep.eng.dubtitles.srt.work").exists()
    assert store_seed.has(str(tmp_path / "ep.dubtitles.conf.json"), "conf")


def test_stale_version_file_discards_only_the_leftovers_not_the_fresh_work(monkeypatch, tmp_path):
    """Mid-regeneration state: the old .ass is still lying around from the interrupted
    previous mux, while the .srt is what this run just transcribed. The old assembly must
    go (or mux would embed it) and the new transcription must stay -- so the episode ends
    up correctly waiting on assemble, not re-transcribing."""
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.ass.work"], fresh=["ep.eng.dubtitles.srt.work"])
    assert generate.process(str(v)) == "already-srt"
    assert not (tmp_path / "ep.eng.dubtitles.ass.work").exists()  # last version's assembly
    assert (tmp_path / "ep.eng.dubtitles.srt.work").exists()  # this run's transcription


def test_poison_marked_stale_file_keeps_its_sidecars(monkeypatch, tmp_path):
    """A fail-marked file is never transcribed, so discarding its sidecars would be
    pure destruction -- it would leave mux with nothing to embed until an operator
    clears the store marker."""
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.ass.work"])
    artifact_store.put(str(tmp_path / "ep"), "fail", "")
    assert generate.process(str(v)) == "already-ass"  # skipped, and nothing destroyed
    assert (tmp_path / "ep.eng.dubtitles.ass.work").exists()


def test_stale_version_file_parks_its_leftover_qc_sidecar(monkeypatch, tmp_path):
    """A superseded qc.json is last version's MEASUREMENT: left at its own path it
    aggregates as this version's, and it was not in the suffix list at all."""
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.dubtitles.qc.json"])
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"
    assert not store_seed.has(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    assert artifact_store.has_parked(str(tmp_path / "ep"), "qc")


def _infeasible_model(monkeypatch, generate_mod):
    monkeypatch.setattr(generate_mod, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate_mod, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate_mod, "media_duration", lambda path: 0.5)
    monkeypatch.setattr(generate_mod, "WMODEL", _displaced_pair_model())


def test_a_version_bump_that_ends_infeasible_leaves_the_prior_output_recoverable(monkeypatch, tmp_path):
    """F5. The stale-version clear-out runs BEFORE the already-srt guard, so under the
    DEFAULT SKIP_IF_SRT=1 a version bump destroyed the previous srt and conf and only
    THEN hit CascadeInfeasible -- ending with no srt, no conf and a permanent .fail
    marker that retires the episode until an operator deletes it by hand. The prior
    output must survive its own replacement failing."""
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.srt.work", "ep.dubtitles.conf.json"])
    _infeasible_model(monkeypatch, generate)
    assert generate.process(str(v)) == "cascade-infeasible"
    assert artifact_store.exists(str(tmp_path / "ep"), "fail")
    assert not (tmp_path / "ep.eng.dubtitles.srt.work").exists()  # still not muxable...
    assert (tmp_path / "ep.eng.dubtitles.srt.work.stale").exists()  # ...but not destroyed
    assert artifact_store.has_parked(str(tmp_path / "ep"), "conf")


def test_the_infeasible_sidecar_records_what_survived(monkeypatch, tmp_path, capsys):
    """ "Recoverable" is only true if someone can find out. The sidecar names the parked
    files and the log line says how to get them back."""
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.srt.work", "ep.dubtitles.conf.json"])
    _infeasible_model(monkeypatch, generate)
    generate.process(str(v))
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    ev = [e for e in doc["events"] if e.get("reason") == "cascade_infeasible"][0]
    assert ev["retained_prior_output"] == ["conf (store)", "ep.eng.dubtitles.srt.work.stale"]
    assert "recover" in capsys.readouterr().out


def test_a_successful_regeneration_drops_the_parked_sidecars(monkeypatch, tmp_path):
    """The parked copies are insurance against a failed replacement, not litter: once
    this run has written its own srt and conf they go."""
    v = _stale_stamped(
        tmp_path,
        monkeypatch,
        leftovers=["ep.eng.dubtitles.ass.work", "ep.eng.dubtitles.srt.work", "ep.dubtitles.conf.json", "ep.dubtitles.qc.json"],
    )
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: None)
    monkeypatch.setattr(generate, "WMODEL", _short_card_model())
    assert generate.process(str(v)) == "ok"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".stale")] == []
    assert not artifact_store.has_parked(str(tmp_path / "ep"), "conf")
    assert (tmp_path / "ep.eng.dubtitles.srt.work").exists()
    assert store_seed.has(str(tmp_path / "ep.dubtitles.conf.json"), "conf")


def test_needs_work_false_for_a_poison_marked_stale_file(monkeypatch, tmp_path):
    """needs_work must agree with process(): a poisoned file is not work, so it must not
    drag the ~40s model load into a sweep that has nothing else to do."""
    needs_work = _real_needs_work()
    v = _stale_stamped(tmp_path, monkeypatch, leftovers=["ep.eng.dubtitles.ass.work"])
    artifact_store.put(str(tmp_path / "ep"), "fail", "")
    assert needs_work(str(v)) is False


# --- QC: MIN_DUR floor in the violation counter, and the sidecar write -------


def _qc_card(start, end, text, **kw):
    d = {"start": start, "end": end, "text": text}
    d.update(kw)
    return d


def test_violation_counter_now_has_a_min_dur_floor(tmp_path):
    rec = qc.Recorder()
    generate._record_qc(rec, [_qc_card(0.0, 0.02, "Cool!")])  # 0.02s, 294 cps
    c = rec.build(show="S", episode="E", stem="x")["counters"]
    assert c["ordinary_under_min_dur_after"] == 1
    assert c["violations"] == 1  # floor breach IS a violation


def test_exact_min_dur_card_is_not_a_violation():
    rec = qc.Recorder()
    generate._record_qc(rec, [_qc_card(11.51, round(11.51 + reflow.MIN_DUR, 3), "ok")])
    assert rec.build(show="S", episode="E", stem="x")["counters"]["violations"] == 0


def test_a_quarantined_orphan_is_not_counted_as_an_ordinary_short_card():
    """B1/v4: the split exists so a quarantined orphan cannot break the acceptance
    assertion it was exempted from. _record_qc saw (start, end, text) tuples with the
    orphan flag already discarded, so EVERY short card landed in the ordinary counter
    and orphan_under_min_dur_after could never be non-zero."""
    rec = qc.Recorder()
    generate._record_qc(rec, [_qc_card(0.0, 0.40, "Huh.", orphan=True)])
    c = rec.build(show="S", episode="E", stem="x")["counters"]
    assert c["orphan_under_min_dur_after"] == 1
    assert c["ordinary_under_min_dur_after"] == 0  # must stay 0 at acceptance
    assert c["violations"] == 1  # still a violation, just an exempt one
    assert c["orphan_candidates_fixed"] == 0  # quarantine is not a fix


def test_required_extension_is_observed_per_card():
    """B1: `chars / MAX_CPS - duration` -- the quantity the deferred cps-stealing
    decision consumes, and which a bare over_cps COUNT cannot supply. Negative on a
    card with reading slack, so the quantiles describe the whole population."""
    rec = qc.Recorder()
    generate._record_qc(
        rec,
        [_qc_card(0.0, 1.0, "a" * 34), _qc_card(2.0, 4.0, "ok"), _qc_card(5.0, 7.0, "fine"), _qc_card(8.0, 10.0, "also fine")],
    )
    q = rec.build(show="S", episode="E", stem="x")["quantiles"]["required_extension"]
    assert q["max"] == pytest.approx(34 / reflow.MAX_CPS - 1.0)  # 1.0s short
    assert q["p50"] < 0  # the cards with slack


def test_card_faults_is_the_single_profile_definition():
    """B2/C4a: ONE predicate behind both the sidecar's `violations` counter and the
    console line's `violations=`. Layout comes from reflow.layout_faults (the single
    definition); the duration floor and ceiling are timing, not layout, so they are
    added here rather than duplicated into reflow's layout profile."""
    assert generate._card_faults("Fine.", 2.0) == []
    assert generate._card_faults("Cool!", 0.40) == ["under_min_dur"]
    assert generate._card_faults("Fine.", reflow.MAX_DUR + 1.0) == ["over_max_dur"]
    for text, dur in (("a" * 43, 5.0), ("a\nb\nc", 5.0), ("a " * 43, 9.0), ("a" * 40, 1.0)):
        layout = reflow.layout_faults(text, dur)
        assert layout  # fixture really is invalid
        assert generate._card_faults(text, dur)[: len(layout)] == layout


def test_card_at_exactly_max_cps_is_not_a_fault():
    """Every threshold comparison carries EPS -- the log line's hand-rolled cps test
    did not, so a card could be counted by the console and not by the sidecar."""
    assert generate._card_faults("a" * 17, 1.0) == []


def _short_card_model():
    """One card the timing pass cannot lift to MIN_DUR: the audio ends where it does
    (A6's end-of-episode clamp), so it ships short -- the defect this branch exists for."""
    return _FakeModel([_FakeSegment(0.0, 0.40, 0.05, [_FakeWord(" Cool!", 0.0, 0.40, 0.95)])])


def test_log_line_violation_count_agrees_with_the_sidecar(monkeypatch, tmp_path, capsys):
    """B2: the console counter validated every ceiling and no floor, so the operator-facing
    number said 0 on the exact episodes the sidecar scored as violating."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: 0.40)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _short_card_model())

    assert generate.process(str(v)) == "ok"
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    assert doc["counters"]["violations"] == 1  # the sidecar sees the floor breach
    line = [ln for ln in capsys.readouterr().out.splitlines() if " cards=" in ln][0]
    assert f"violations={doc['counters']['violations']}" in line
    assert f"over_cps={doc['counters']['over_cps']}" in line


def test_over_chars_is_counted_not_only_evented():
    """F4: over_chars is a layout_faults dimension no counter tracked. Two LEGAL 42-char
    lines totalling 85 visible chars pass every per-line check, so the card emitted a
    layout_exception event whose reason no counter could answer for -- and, being
    pre-existing rather than correction-introduced, it goes in the evictable ordinary
    event list. It was the one fault class that could be lost entirely."""
    rec = qc.Recorder()
    generate._record_qc(rec, [_qc_card(0.0, 6.0, "a" * 42 + "\n" + "b" * 42)])
    c = rec.build(show="S", episode="E", stem="x")["counters"]
    assert c["over_chars"] == 1
    assert c["violations"] == 1
    assert (c["over_line_len"], c["over_cps"]) == (0, 0)  # legal on every OTHER dimension


def test_qc_sidecar_is_written_next_to_conf(monkeypatch, tmp_path):
    """Drives generate's real write path (process()), mirroring
    test_word_probs_written_to_conf_json's fake-model setup, and asserts the QC
    sidecar lands next to conf.json with cards_after populated."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    words = [_FakeWord(" Hello", 0.0, 0.3, 0.95), _FakeWord(" there.", 0.3, 0.9, 0.10)]
    seg = _FakeSegment(0.0, 0.9, 0.05, words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg]))

    assert generate.process(str(v)) == "ok"
    qc_path = tmp_path / "ep.dubtitles.qc.json"
    assert store_seed.has(str(qc_path), "qc")
    doc = store_seed.load(str(qc_path), "qc")
    assert doc["counters"]["cards_after"] == 1
    assert doc["stem"] == str(tmp_path / "ep")


def test_qc_records_the_before_half_of_the_pair(monkeypatch, tmp_path):
    """cards_before and ordinary_under_min_dur_before were declared and never written,
    so "before vs after" was unanswerable and a retired episode's sidecar was
    indistinguishable from a flawless one on every counter but cascade_infeasible.
    The fixture is one runt ("Monster.") absorbed backward into its predecessor."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    words = [_FakeWord(" Fine.", 0.0, 1.0, 0.95), _FakeWord(" Monster.", 1.08, 1.38, 0.95)]
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([_FakeSegment(0.0, 1.38, 0.05, words)]))

    assert generate.process(str(v)) == "ok"
    c = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")["counters"]
    assert c["cards_before"] == 2  # the timing layer saw two groups
    assert c["cards_after"] == 1
    assert c["ordinary_under_min_dur_before"] == 1  # one runt arrived...
    assert c["ordinary_under_min_dur_after"] == 0  # ...and none shipped


def test_qc_counts_flagged_and_low_conf(monkeypatch, tmp_path, capsys):
    """flagged and low_conf were computed in process() and thrown away -- the log line
    reported them, the persisted sidecar always said 0."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: None)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    words = [
        _FakeWord(" Huh.", 10.0, 10.05, 0.9),
        _FakeWord(" Hello", 10.2, 10.25, 0.9),
        _FakeWord(" there", 10.3, 10.35, 0.9),
        _FakeWord(" friend,", 10.36, 10.42, 0.05),
        _FakeWord(" okay?", 10.43, 10.5, 0.9),
    ]
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([_FakeSegment(10.0, 10.5, 0.05, words)]))

    assert generate.process(str(v)) == "ok"
    c = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")["counters"]
    line = [ln for ln in capsys.readouterr().out.splitlines() if " cards=" in ln][0]
    assert c["low_conf"] > 0
    assert f"low-conf={c['low_conf']} " in line  # sidecar and log agree
    assert f"flagged={c['flagged']} " in line


# --- QC: orphan_candidates / merged_backward (deferred scope from Task 5) ----


def test_qc_counts_orphan_candidates_but_never_marks_them_fixed(monkeypatch, tmp_path):
    """reflow.reflow() flags a stranded fragment as "orphan"; process() must count it
    into orphan_candidates. Quarantining an orphan is not a fix -- orphan_candidates_fixed
    must stay 0 here, since nothing in this pipeline claims to have fixed it."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    # seg0: "Hello there." (finished sentence) then a stray "Wait" -- an orphan:
    # its true utterance "for me." starts in seg1 after a real (>GAP_MAX) pause.
    seg0_words = [_FakeWord(" Hello", 0.0, 0.3, 0.95), _FakeWord(" there.", 0.4, 0.7, 0.95), _FakeWord(" Wait", 0.8, 1.0, 0.95)]
    seg1_words = [_FakeWord(" for", 1.6, 1.9, 0.95), _FakeWord(" me.", 2.0, 2.3, 0.95)]
    seg0 = _FakeSegment(0.0, 1.0, 0.05, seg0_words)
    seg1 = _FakeSegment(1.6, 2.3, 0.05, seg1_words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg0, seg1]))

    assert generate.process(str(v)) == "ok"
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    c = doc["counters"]
    assert c["orphan_candidates"] == 1
    assert c["orphan_candidates_fixed"] == 0
    assert c["merged_backward"] == 0


def test_qc_counts_a_genuine_backward_merge(monkeypatch, tmp_path):
    """A sentence tail split into its own too-short card ("Monster.") merges backward
    into its predecessor -- process() must count that absorption into merged_backward."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    words = [_FakeWord(" Fine.", 0.0, 1.0, 0.95), _FakeWord(" Monster.", 1.08, 1.38, 0.95)]
    seg = _FakeSegment(0.0, 1.38, 0.05, words)
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([seg]))

    assert generate.process(str(v)) == "ok"
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    c = doc["counters"]
    assert c["merged_backward"] == 1
    assert c["cards_after"] == 1


# --- C6 + Task 7 loose end: source timing in conf.json, audio duration to reflow ---


class _FakeRun:
    def __init__(self, stdout):
        self.stdout = stdout


def test_media_duration_parses_ffprobe_format_duration(monkeypatch):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        return _FakeRun(json.dumps({"format": {"duration": "1421.376000"}}))

    monkeypatch.setattr(generate.subprocess, "run", fake_run)
    assert generate.media_duration("ep.wav") == pytest.approx(1421.376)
    assert "format=duration" in calls[0]


def test_media_duration_is_none_when_ffprobe_fails(monkeypatch):
    def boom(cmd, **kw):
        raise OSError("no ffprobe")

    monkeypatch.setattr(generate.subprocess, "run", boom)
    assert generate.media_duration("ep.wav") is None


def test_media_duration_is_none_on_unparseable_output(monkeypatch):
    monkeypatch.setattr(generate.subprocess, "run", lambda cmd, **kw: _FakeRun("N/A"))
    assert generate.media_duration("ep.wav") is None


def _displaced_pair_model():
    """A runt followed by a surplus card: the second card's DISPLAY start is stolen
    forward, its spoken onset is not. The line-word's span stays INSIDE
    word_span.MAX_SPAN on purpose: the guard clamps anything longer before reflow
    sees it, and this fixture is about the steal, not the span."""
    words = [_FakeWord(" Oh.", 0.0, 0.10, 0.9), _FakeWord(" A much longer line here.", 0.15, 2.6, 0.9)]
    return _FakeModel([_FakeSegment(0.0, 3.0, 0.05, words)])


def test_conf_json_carries_source_and_display_timing(monkeypatch, tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: None)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _displaced_pair_model())

    assert generate.process(str(v)) == "ok"
    conf = store_seed.load(str(tmp_path / "ep.dubtitles.conf.json"), "conf")
    assert len(conf) == 2
    assert (conf[0]["source_start"], conf[0]["source_end"]) == (0.0, 0.1)
    assert (conf[1]["source_start"], conf[1]["source_end"]) == (0.15, 2.6)
    assert conf[1]["start"] > conf[1]["source_start"]  # display displaced by the steal
    assert all(round(c[k], 3) == c[k] for c in conf for k in ("source_start", "source_end"))


def test_process_passes_the_media_duration_into_reflow(monkeypatch, tmp_path):
    """reflow.time_cards()'s end-of-audio guard is only live if generate.py measures
    the audio and hands the value over."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: 3.0)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _displaced_pair_model())

    seen = {}
    real = generate.reflow.reflow

    def spy(words, segments, **kw):
        seen.update(kw)
        return real(words, segments, **kw)

    monkeypatch.setattr(generate.reflow, "reflow", spy)

    assert generate.process(str(v)) == "ok"
    assert seen["audio_duration"] == 3.0


def test_media_duration_failure_never_fails_the_episode(monkeypatch, tmp_path):
    """An ffprobe failure means "unbounded", not a dead episode."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate.subprocess, "run", lambda cmd, **kw: (_ for _ in ()).throw(OSError("boom")))
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _displaced_pair_model())

    assert generate.process(str(v)) == "ok"


# --- QC: cascade telemetry, and the A2b infeasible-cascade contract ----------


def test_qc_counts_what_the_timing_cascade_did(monkeypatch, tmp_path):
    """time_cards()'s cascade records were dropped on the floor, so the sidecar could
    never say what the timing pass actually did. A runt stealing from a surplus
    successor is one steal, one displaced card, one shortened card, depth 1."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: None)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _displaced_pair_model())

    assert generate.process(str(v)) == "ok"
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    c = doc["counters"]
    assert c["stolen"] == 1
    assert c["displaced"] == 1
    assert c["shortened_by_neighbour"] == 1
    assert c["unfixable_runts"] == 0
    assert c["cascade_infeasible"] == 0
    assert doc["quantiles"]["cascade_depth"]["max"] == 1.0
    assert doc["quantiles"]["displacement"]["max"] > 0.0


def _infeasible_setup(monkeypatch, tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: 0.5)  # shorter than the steal needs
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _displaced_pair_model())
    return v


def test_cascade_infeasible_writes_no_subtitle_and_poisons_the_episode(monkeypatch, tmp_path):
    """A2b, strict: a card list that cannot satisfy the temporal invariants is
    structurally unfixable. Nothing is written for muxing, and the .dubtitles.fail
    poison marker retires the episode instead of letting every sweep re-fail it."""
    v = _infeasible_setup(monkeypatch, tmp_path)
    assert generate.process(str(v)) == "cascade-infeasible"
    assert artifact_store.exists(str(tmp_path / "ep"), "fail")
    assert not (tmp_path / "ep.eng.dubtitles.srt").exists()
    assert not artifact_store.exists(str(tmp_path / "ep"), "conf")
    assert not (tmp_path / "ep.eng.dubtitles.ass").exists()
    assert generate.process(str(v)) == "skip-prior-crash"  # the next sweep moves on


def test_cascade_infeasible_never_reaches_main_and_never_clears_the_marker(monkeypatch, tmp_path):
    """main() treats a non-RuntimeError as "not the episode's fault" and REMOVES the
    marker, so a leaked CascadeInfeasible would re-fail forever. process() must swallow it."""
    v = _infeasible_setup(monkeypatch, tmp_path)
    seen = []
    monkeypatch.setattr(generate, "log", lambda *a: seen.append(" ".join(str(x) for x in a)))
    generate.process(str(v))
    assert artifact_store.exists(str(tmp_path / "ep"), "fail")
    assert not artifact_store.exists(str(tmp_path / "ep"), "crash")
    assert any("cascade" in m.lower() for m in seen)


def test_cascade_infeasible_still_writes_the_qc_sidecar(monkeypatch, tmp_path):
    """A failed episode is exactly when the evidence matters most: the sidecar records
    the counter plus the shift accounting, with requested == applied + residual."""
    v = _infeasible_setup(monkeypatch, tmp_path)
    generate.process(str(v))
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    assert doc["counters"]["cascade_infeasible"] == 1
    ev = [e for e in doc["events"] if e.get("reason") == "cascade_infeasible"]
    assert len(ev) == 1
    e = ev[0]
    assert e["residual_shift"] > 0
    assert e["requested_shift"] == pytest.approx(e["applied_shift"] + e["residual_shift"], abs=reflow.EPS)


# --- C7 (task 10): post-glossary re-wrap and validate -------------------------
#
# Layout is decided by reflow() BEFORE glossary.correct() rewrites the text, so a
# correction can invalidate a layout nothing re-checks. The pass re-wraps through the
# SAME wrapping function and validates the whole profile on the RESULT -- measured
# invalidity, never a growth proxy, because wrapping feasibility depends on where word
# boundaries fall, not on total length.

# 84 chars, word boundaries at 20/41/62 -> a legal 42/41 split exists.
_WRAPPABLE_84 = " ".join(("a" * 20, "b" * 20, "c" * 20, "d" * 21))
# 84 chars again -- length-NEUTRAL, boundaries moved to 20/45/62 -> no split fits 2x42.
_UNWRAPPABLE_84 = " ".join(("a" * 20, "b" * 24, "c" * 16, "d" * 21))


def _card(text, start=0.0, end=6.0, before=None):
    return {"start": start, "end": end, "text": text, "pre_correction_text": text if before is None else before}


def _layout_events(rec):
    """Read through build() rather than rec.events: correction-introduced exceptions are
    recorded as PRIORITY events so a flood of pre-existing ones cannot evict them, and
    build() is what merges the two lists into the sidecar's single `events` array."""
    doc = rec.build(show="S", episode="E", stem="x")
    return [e for e in doc["events"] if e.get("reason") == "layout_exception"]


def test_length_neutral_correction_that_breaks_wrapping_is_detected():
    """Same total length, different word boundaries -> no legal 2x42 split. The
    correction is KEPT (the right name beats the layout profile) and the card is
    recorded as a layout exception."""
    assert len(_WRAPPABLE_84) == len(_UNWRAPPABLE_84) == reflow.MAX_CHARS
    rec = qc.Recorder()
    cards = [_card(_UNWRAPPABLE_84, before=_WRAPPABLE_84)]
    generate._revalidate_after_correction(rec, cards)
    assert rec.counters["layout_exceptions"] == 1
    assert cards[0]["text"].replace("\n", " ") == _UNWRAPPABLE_84  # kept, not reverted
    e = _layout_events(rec)[0]
    assert e["layout_exception_reason"] == ["over_line_len"]
    assert e["caused_by_correction"] is True
    assert max(e["line_lengths"]) > reflow.MAX_LINE
    assert e["cps"] == pytest.approx(reflow.MAX_CHARS / 6.0, abs=0.01)
    assert e["start"] == 0.0 and e["end"] == 6.0


def test_two_char_growth_on_a_short_card_records_over_cps():
    """+2 characters on a MIN_DUR card adds ~2.4 cps -- enough to cross 17 cps on its
    own, with the line length never in question."""
    before, after = "Meet the shojo", "Meet the Shoujou"
    dur = reflow.MIN_DUR
    assert reflow.card_cps(before, dur) <= reflow.MAX_CPS + reflow.EPS
    assert reflow.card_cps(after, dur) > reflow.MAX_CPS + reflow.EPS
    rec = qc.Recorder()
    cards = [_card(after, start=1.0, end=1.0 + dur, before=before)]
    generate._revalidate_after_correction(rec, cards)
    assert rec.counters["layout_exceptions"] == 1
    assert cards[0]["text"] == after
    e = _layout_events(rec)[0]
    assert e["layout_exception_reason"] == ["over_cps"]
    assert e["caused_by_correction"] is True
    assert e["cps"] > reflow.MAX_CPS


def test_a_card_already_unwrappable_before_correction_is_not_blamed_on_the_glossary():
    """~1% of cards have no word boundary near the midpoint and wrap_balance falls
    through to its over-long fallback with no glossary involved. Those are reported,
    but they must not bump the counter C7's revisit trigger reads."""
    rec = qc.Recorder()
    cards = [_card(_UNWRAPPABLE_84)]  # correction changed nothing
    generate._revalidate_after_correction(rec, cards)
    assert rec.counters["layout_exceptions"] == 0
    e = _layout_events(rec)[0]
    assert e["caused_by_correction"] is False
    assert e["pre_existing_reason"] == ["over_line_len"]


def test_a_valid_corrected_card_is_rewrapped_and_records_nothing():
    rec = qc.Recorder()
    cards = [_card("x" * 41 + " " + "y" * 42)]  # 84 chars, splits 41/42
    generate._revalidate_after_correction(rec, cards)
    assert cards[0]["text"] == "x" * 41 + "\n" + "y" * 42
    assert rec.counters["layout_exceptions"] == 0
    assert _layout_events(rec) == []


def test_rewrap_uses_the_one_wrapping_algorithm_not_the_per_line_correction():
    """Correcting per line preserves the OLD break. Re-wrapping the joined text through
    reflow.wrap_balance is what makes generation have exactly one wrapping algorithm."""
    joined = "Tomorrow morning we will leave before the sun comes up."
    per_line = "Tomorrow morning we will\nleave before the sun comes up."
    rec = qc.Recorder()
    cards = [_card(per_line, end=8.0)]
    generate._revalidate_after_correction(rec, cards)
    assert cards[0]["text"] == reflow.wrap_balance(joined)
    assert cards[0]["text"] != per_line


def _one_card_model(tokens, step=0.35):
    words, t = [], 0.0
    for w in tokens:
        words.append(_FakeWord(" " + w, t, t + step, 0.95))
        t += step
    return _FakeModel([_FakeSegment(0.0, t, 0.05, words)])


def test_the_text_validated_is_the_text_written(monkeypatch, tmp_path):
    """End to end: the srt and conf.json carry the re-wrapped corrected text, and the
    qc sidecar's exception (if any) describes that same text."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate_config, "GLOSS", glossary.load_dict({"hard_fixes": {"quick": "quickquick"}}))
    toks = "the quick brown fox jumps over lazy dogs and zzz runs away fast today".split()
    monkeypatch.setattr(generate, "WMODEL", _one_card_model(toks))

    assert generate.process(str(v)) == "ok"
    srt = (tmp_path / "ep.eng.dubtitles.srt.work").read_text()
    body = srt.split("\n", 2)[2].strip()  # index + timestamps stripped
    assert "quickquick" in body
    assert body == reflow.wrap_balance(body.replace("\n", " "))  # canonical wrap
    conf = store_seed.load(str(tmp_path / "ep.dubtitles.conf.json"), "conf")
    assert conf[0]["text"] == body.replace("\n", " ")
    assert "pre_correction_text" not in conf[0]  # C7 bookkeeping stays out of the sidecar
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    for e in doc["events"]:
        if e.get("reason") == "layout_exception":
            assert e["text"] == body.replace("\n", " ")


def test_generate_and_repair_share_one_profile_definition():
    """Two copies of the layout profile is the 'two algorithms that can disagree' hazard
    C7 warns about -- repair.fits_card and generate._layout_faults must both resolve to
    reflow.layout_faults, so a repair cannot be accepted against one set of rules and
    then judged by another."""
    for text, dur in [("ok", 3.0), ("x" * 90, 1.0), ("a\nb\nc", 2.0), ("y" * 50, 0.9)]:
        assert generate._layout_faults(text, dur) == reflow.layout_faults(text, dur)


# --- H1: the srt and conf writes are atomic -----------------------------------
#
# process() clears the in-flight .dubtitles.fail marker the moment transcription
# finishes -- BEFORE either write. A plain open(path, "w") truncates immediately, so a
# crash in that window leaves a TRUNCATED srt with no marker on disk, and the default
# SKIP_IF_SRT=1 already-srt guard reads that as a finished episode on the next sweep:
# mux then embeds a cut-off subtitle. Same rule the stale-sidecar parking fix follows --
# never drop known-good output before the replacement exists.


def _two_card_model():
    return _FakeModel(
        [
            _FakeSegment(
                0.0,
                5.0,
                0.05,
                [_FakeWord(" Hello there friend.", 0.0, 2.0, 0.9), _FakeWord(" And here is a second line.", 3.0, 5.0, 0.9)],
            )
        ]
    )


def _generation_setup(monkeypatch, tmp_path, model):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: None)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", model)
    return v


def _leftover_temps(tmp_path):
    return sorted(p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp"))


def test_a_crash_midway_through_the_srt_write_leaves_no_truncated_srt(monkeypatch, tmp_path):
    v = _generation_setup(monkeypatch, tmp_path, _two_card_model())
    real, calls = generate.ts_srt, []

    def boom(t):
        calls.append(t)
        if len(calls) > 3:
            raise RuntimeError("disk full")  # card 1 written, card 2 half-written
        return real(t)

    monkeypatch.setattr(generate, "ts_srt", boom)
    with pytest.raises(RuntimeError):
        generate.process(str(v))
    assert len(calls) == 4, "the write did not reach the second card -- test no longer reproduces"
    assert not (tmp_path / "ep.eng.dubtitles.srt").exists()
    assert _leftover_temps(tmp_path) == []


def test_a_crash_midway_through_the_conf_write_leaves_no_truncated_conf(monkeypatch, tmp_path):
    """The conf row is written by the store in one transaction. A failure inside that
    write must leave no conf row at all (never half a document), while the srt that was
    already finished stays."""
    v = _generation_setup(monkeypatch, tmp_path, _two_card_model())
    real_put = generate.artifact_store.put_json

    def half_put(stem, kind, obj, **kw):
        if kind == "conf":
            raise RuntimeError("disk full")
        return real_put(stem, kind, obj, **kw)

    monkeypatch.setattr(generate.artifact_store, "put_json", half_put)
    with pytest.raises(RuntimeError):
        generate.process(str(v))
    assert (tmp_path / "ep.eng.dubtitles.srt.work").exists()  # the srt got all the way through
    assert not store_seed.has(str(tmp_path / "ep.dubtitles.conf.json"), "conf")
    assert _leftover_temps(tmp_path) == []


def test_a_failed_regeneration_does_not_destroy_the_previous_srt(monkeypatch, tmp_path):
    """The atomicity that matters in the sweep: replacing an episode's output must not
    leave it with less than it had. os.replace swaps or does nothing."""
    v = _generation_setup(monkeypatch, tmp_path, _two_card_model())
    prior = tmp_path / "ep.eng.dubtitles.srt"
    prior.write_text("1\n00:00:00,000 --> 00:00:02,000\nprevious good output\n\n")
    monkeypatch.setattr(generate, "ts_srt", lambda t: (_ for _ in ()).throw(RuntimeError("disk full")))
    with pytest.raises(RuntimeError):
        generate.process(str(v))
    assert prior.read_text() == "1\n00:00:00,000 --> 00:00:02,000\nprevious good output\n\n"
    assert _leftover_temps(tmp_path) == []


def test_both_writes_still_chown_and_land_on_the_happy_path(monkeypatch, tmp_path):
    """The srt file keeps its ownership fix-up, addressing the FINAL path, not a temp
    one. conf and qc are store rows now, so there is no file to chown."""
    v = _generation_setup(monkeypatch, tmp_path, _two_card_model())
    chowned = []
    monkeypatch.setattr(generate.os, "chown", lambda p, u, g: chowned.append(p))
    assert generate.process(str(v)) == "ok"
    srt = str(tmp_path / "ep.eng.dubtitles.srt.work")
    assert chowned == [srt]
    assert os.path.exists(srt)
    assert store_seed.load(str(tmp_path / "ep.dubtitles.conf.json"), "conf")
    assert open(srt).read().startswith("1\n")
    assert _leftover_temps(tmp_path) == []


# --- H2: per-card timing events -- the sidecar must answer "which ones" -------
#
# B1: "counters answer how many; quantiles answer how bad; events answer which ones."
# The counters and quantiles shipped; the events did not. _record_cascades held the
# displaced/shortened index lists and folded them into counters and quantiles only, so a
# sidecar recorded that 431 cards moved and how far but never WHICH.


def _cascade_cards(n, disp):
    """n cards, card i displaced by disp(i) seconds from its spoken onset."""
    return [
        {"start": i * 10.0 + disp(i), "end": i * 10.0 + disp(i) + 2.0, "source_start": i * 10.0, "source_end": i * 10.0 + 1.5}
        for i in range(n)
    ]


def test_every_displaced_card_that_matters_gets_an_event(monkeypatch, tmp_path):
    """End-to-end: a runt steals from its successor, and the sidecar names the successor
    rather than only counting it."""
    v = _generation_setup(monkeypatch, tmp_path, _displaced_pair_model())
    assert generate.process(str(v)) == "ok"
    doc = store_seed.load(str(tmp_path / "ep.dubtitles.qc.json"), "qc")
    evs = [e for e in doc["events"] if e.get("reason") == "cascade_shift"]
    assert len(evs) == 1
    e = evs[0]
    assert e["card_index"] == 1
    assert sorted(e["effects"]) == ["displaced", "shortened"]  # ONE event, both effects
    assert e["start"] > e["source_start"]
    assert e["displacement"] == pytest.approx(e["start"] - e["source_start"], abs=1e-3)
    assert e["dur_before"] > e["dur_after"]  # the neighbour really lost time
    assert e["dur_after"] == pytest.approx(e["end"] - e["start"], abs=1e-3)
    assert e["hops"] >= 1
    assert doc["counters"]["displaced"] == 1 and doc["counters"]["shortened_by_neighbour"] == 1


def test_a_card_that_is_both_displaced_and_shortened_gets_one_event_not_two():
    rec = qc.Recorder()
    cards = _cascade_cards(4, lambda i: 0.5 if i else 0.0)
    generate._record_cascades(
        rec,
        cards,
        [
            {
                "unfixable": False,
                "index": 0,
                "hops": 3,
                "displaced": [1, 2, 3],
                "shortened": [2],
                "dur_before": {1: 2.5, 2: 4.0, 3: 2.5},
            }
        ],
    )
    evs = [e for e in rec.build("s", "e", "st")["events"] if e["reason"] == "cascade_shift"]
    assert [e["card_index"] for e in evs] == [1, 2, 3]
    both = next(e for e in evs if e["card_index"] == 2)
    assert sorted(both["effects"]) == ["displaced", "shortened"]
    assert sorted(evs[0]["effects"]) == ["displaced"]
    assert both["dur_before"] == 4.0
    assert rec.counters["displaced"] == 3 and rec.counters["shortened_by_neighbour"] == 1


def test_cascade_events_are_capped_at_the_worst_offenders():
    """qc.MAX_EVENTS is 500 and Recorder.event() keeps the FIRST N, so one event per
    moved card (431 on a real episode) crowds out the rare classes that exist in no
    counter at all. Only the worst N by displacement are emitted; the quantiles still
    carry the whole distribution."""
    n = 120
    rec = qc.Recorder()
    cards = _cascade_cards(n, lambda i: i * 0.01)
    generate._record_cascades(
        rec,
        cards,
        [
            {
                "unfixable": False,
                "index": 0,
                "hops": 2,
                "displaced": list(range(1, n)),
                "shortened": [],
                "dur_before": dict.fromkeys(range(1, n), 2.5),
            }
        ],
    )
    doc = rec.build("s", "e", "st")
    evs = [e for e in doc["events"] if e["reason"] == "cascade_shift"]
    assert len(evs) == generate.MAX_CASCADE_EVENTS < n - 1
    assert [e["card_index"] for e in evs] == list(range(n - 1, n - 1 - len(evs), -1))
    assert rec.priority_events == []  # that tier is reserved for layout exceptions
    assert rec.counters["displaced"] == n - 1  # counters and quantiles stay complete
    assert doc["quantiles"]["displacement"]["max"] == pytest.approx((n - 1) * 0.01, abs=1e-6)


def test_punctuation_is_restored_before_reflow_splits_the_words():
    """The load-bearing ordering of the punctuation pass (spec 2026-08-20). Restoring
    after reflow() -- repair.py's natural home for it -- would leave every boundary
    exactly as wrong as before, so the call site, not just the code, is the feature."""
    gen = open(
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dubtitlerr", "pipeline", "generate.py")
    ).read()
    art = open(
        os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "dubtitlerr",
            "pipeline",
            "generate_artifacts.py",
        )
    ).read()
    assert "punctuation.restore(words, segments" in gen
    # The call site, not just the code, is the feature: restore mutates word["text"] and the
    # writer persists those restored words. Compare the two CALLS -- the old assertion matched
    # a docstring in write_words, which moved to generate_artifacts with the writer.
    assert gen.index("punctuation.restore(words, segments") < gen.index("write_words(stem, words, segments")
    assert "AFTER punctuation.restore()" in art


# --- words.json sidecar (spec v5-two-tier-idempotency, S-2) --------------------


def _clamped_fixture():
    """Words and segments where the transforms demonstrably fire, so a replay that
    silently drops segment data cannot pass:

    * word 0 is timed 0.9s BEFORE its segment starts, so _clamp_to_segments moves it;
    * segment 0 carries a non-zero no_speech_prob, which card_confidence reads from the
      SEGMENT list -- it exists nowhere on a word, so a sidecar without segments would
      report 0.0 for every card and the music/maybe_silence rules would go inert.
    """
    segments = [
        {"start": 1.0, "end": 3.0, "no_speech_prob": 0.42},
        {"start": 4.0, "end": 6.0, "no_speech_prob": 0.03},
    ]
    words = [
        {"text": "Buster", "start": 0.1, "end": 1.4, "prob": 0.9, "seg": 0},
        {"text": " Call.", "start": 1.5, "end": 2.9, "prob": 0.9, "seg": 0},
        {"text": " Run.", "start": 4.1, "end": 5.8, "prob": 0.8, "seg": 1},
    ]
    return words, segments


def test_the_fixture_actually_exercises_clamping_and_nsp():
    """Guard the guard: if the fixture stopped triggering either transform, the
    round-trip test below would pass while proving nothing."""
    from dubtitlerr.pipeline import reflow

    words, segments = _clamped_fixture()
    clamped = reflow._clamp_to_segments(reflow._normalize(words), segments)
    assert clamped[0]["start"] > words[0]["start"], "clamp did not move the leading word"
    cards = reflow.reflow(words, segments, audio_duration=7.0)
    assert any(c["no_speech_prob"] > 0 for c in cards), "no card carries a non-zero nsp"


def test_a_replay_from_the_sidecar_reproduces_the_original_cards(tmp_path):
    """The criterion the adversarial review flagged as most able to pass while broken:
    the replay must be compared against the ORIGINAL run, not against a second
    replay-shaped run that also omits segment data."""
    from dubtitlerr.pipeline import reflow

    words, segments = _clamped_fixture()
    audio_duration = 7.0
    original = reflow.reflow(words, segments, audio_duration=audio_duration)

    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, audio_duration, initial_prompt="Buster Call")
    doc = common.read_words(stem)
    replayed = reflow.reflow(doc["words"], doc["segments"], audio_duration=doc["audio_duration"])

    assert [(c["start"], c["end"], c["text"]) for c in replayed] == [(c["start"], c["end"], c["text"]) for c in original]
    assert [c["no_speech_prob"] for c in replayed] == [c["no_speech_prob"] for c in original]
    assert [c["source_start"] for c in replayed] == [c["source_start"] for c in original]


def test_a_replay_without_segments_would_lose_the_confidences(tmp_path):
    """Pins WHY segments are persisted. Without them every card reports nsp 0.0, and the
    music drop rule and maybe_silence flag go inert on the cheap path -- the exact
    dead-rule failure the 2026-08-21 review was written about."""
    from dubtitlerr.pipeline import reflow

    words, segments = _clamped_fixture()
    with_segments = reflow.reflow(words, segments, audio_duration=7.0)
    without = reflow.reflow(words, [], audio_duration=7.0)
    assert any(c["no_speech_prob"] > 0 for c in with_segments)
    assert all(c["no_speech_prob"] == 0.0 for c in without)


def test_the_sidecar_is_group_writable_and_atomic(tmp_path):
    """The words cache is one store row now, written atomically by the store (one
    transaction, so a crash cannot leave half a document). Pin the round trip."""
    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")
    path = stem + common.WORDS_SUFFIX
    assert store_seed.has(path, "words")
    assert store_seed.load(path, "words")["words"] == words


def test_a_sidecar_from_an_older_transcribe_version_is_treated_as_absent(tmp_path):
    """A crash between transcription and stamping leaves exactly this. Serving those
    words to the text tier would replay an older pipeline's transcript."""
    from dubtitlerr.pipeline import qc

    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")
    doc = store_seed.load(stem + common.WORDS_SUFFIX, "words")
    doc["transcribe_version"] = common.TRANSCRIBE_VERSION - 1
    store_seed.words(stem + common.WORDS_SUFFIX, doc)

    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec) is None
    assert rec.counters["words_version_mismatch"] == 1


def test_a_truncated_sidecar_is_counted_not_raised(tmp_path):
    """Half a sidecar must not poison a re-run."""
    from dubtitlerr.pipeline import qc

    stem = str(tmp_path / "ep")
    artifact_store.put(stem, "words", '{"schema_version": 1, "words": [')

    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec) is None
    assert rec.counters["words_missing"] == 1


def test_an_absent_sidecar_is_counted_not_raised(tmp_path):
    from dubtitlerr.pipeline import qc

    rec = qc.Recorder()
    assert common.read_words(str(tmp_path / "nope"), rec=rec) is None
    assert rec.counters["words_missing"] == 1


def test_a_readable_sidecar_counts_as_reused(tmp_path):
    from dubtitlerr.pipeline import qc

    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec) is not None
    assert rec.counters["words_reused"] == 1


def test_words_json_is_written_through_out_for_and_found_again(tmp_path, monkeypatch):
    """Writes redirect onto OUTPUT_ROOT; reads must follow the same convention. Getting
    this half-right makes the cache miss silently -- words_missing forever, and every
    episode re-transcribes while looking perfectly healthy."""
    media = tmp_path / "media"
    out = tmp_path / "out"
    (media / "Show").mkdir(parents=True)
    out.mkdir()
    monkeypatch.setattr(common, "MEDIA_ROOT", str(media))
    monkeypatch.setattr(common, "OUTPUT_ROOT", str(out))

    words, segments = _clamped_fixture()
    stem = str(media / "Show" / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")

    assert not os.path.exists(stem + common.WORDS_SUFFIX), "no beside-media words file"
    assert store_seed.has(stem + common.WORDS_SUFFIX, "words")
    assert common.read_words(stem) is not None, "read did not follow the redirect"


def test_the_words_suffix_is_parked_with_the_other_sidecars():
    """A parked old-version words row left live would be served to the cached path."""
    assert "words" in generate.STORE_SIDECAR_KINDS


def test_write_words_propagates_so_the_caller_must_handle_it(tmp_path, monkeypatch):
    """The store write deliberately does NOT swallow -- the srt and conf are the
    episode's product and a run that lost them must not report ok. words is different: it
    is a cache, and the transcription output is already committed by the time it is
    written. So process() wraps this call, and this test is what makes that wrapper
    load-bearing rather than decorative -- if write_words ever started swallowing, the
    counter in process() would go silent and an uncacheable episode would look healthy."""
    words, segments = _clamped_fixture()

    def boom(*a, **kw):
        raise OSError("store unavailable")

    monkeypatch.setattr(generate.artifact_store, "put_json", boom)
    with pytest.raises(OSError):
        generate.write_words(str(tmp_path / "ep"), words, segments, 7.0)


# --- per-tier staleness census (spec v5-two-tier-idempotency, S-4) -------------


def _stamped(tmp_path, name, **stamp_extra):
    """A stamp matching its video. The decoder identity defaults to TODAY'S, so a test
    about the version tiers is not accidentally also about a model mismatch; pass
    asr_model=/asr_backend= to state a different decoder."""
    v = tmp_path / name
    v.write_bytes(b"x" * (100 + len(name)))
    st = v.stat()
    if stamp_extra:
        doc = {"size": st.st_size, "mtime": st.st_mtime, "muxed": True, **common.decoder_stamp_identity()}
        doc.update(stamp_extra)
        artifact_store.put_json(str(v.with_suffix("")), "done", doc)
    return str(v)


def test_the_census_counts_each_tier_separately(tmp_path):
    """The number that did not exist while 236 episodes sat at v2 for weeks with nothing
    reporting it. transcribe-stale and text-stale are different costs -- GPU-hours versus
    CPU-minutes -- so one combined 'stale' count would hide the whole point of the split."""
    v2 = _stamped(tmp_path, "old.mkv", version=2)
    v4 = _stamped(tmp_path, "mid.mkv", version=4)
    cur = _stamped(
        tmp_path,
        "new.mkv",
        transcribe_version=common.TRANSCRIBE_VERSION,
        text_version=common.TEXT_VERSION,
    )

    census = generate._staleness_census([v2, v4, cur])

    assert census["transcribe_stale"] == 1, "only the v2 needs the decoder"
    assert census["text_stale"] == 2, "the v2 and the v4 both need text work"


def test_an_unstamped_file_counts_as_stale_in_both_tiers(tmp_path):
    """A never-processed episode is not 'current'; it is the maximum amount of work."""
    fresh = _stamped(tmp_path, "never.mkv")
    census = generate._staleness_census([fresh])
    assert census == {"transcribe_stale": 1, "text_stale": 1}


def test_the_census_survives_a_corrupt_stamp(tmp_path):
    """One hand-edited sidecar must not abort a sweep over hundreds of episodes."""
    bad = _stamped(tmp_path, "bad.mkv", version="not a number")
    census = generate._staleness_census([bad])
    assert census == {"transcribe_stale": 1, "text_stale": 1}


def test_the_census_is_reported_per_tier_in_lastrun():
    """A number with no reader sits unread -- `flag` was decorative for four days, and
    236 episodes sat two versions behind for weeks. These ride lastrun.json, which
    generate already writes per show and something already reads, rather than becoming a
    new artifact nobody opens. Asserted against the builder the writer itself uses, so
    the file and this test cannot disagree."""
    totals = {"cards_written": 3, "dropped_hallucination": 0, "collapsed_runs": 0, "token_runs_reduced": 0, "flagged": 1}
    census = {"transcribe_stale": 7, "text_stale": 12}
    doc = generate.build_lastrun("One Pace", 1.5, 20, 4, totals, census)
    assert doc["transcribe_stale"] == 7
    assert doc["text_stale"] == 12
    assert doc["episodes_transcribed"] == 4


def test_lastrun_reports_the_token_run_reductions():
    """The fourth arm's counter rides the same run report as collapsed_runs: a reduction
    the operator cannot see afterwards is one nobody can tune."""
    totals = {"cards_written": 3, "dropped_hallucination": 0, "collapsed_runs": 0, "token_runs_reduced": 2, "flagged": 0}
    census = {"transcribe_stale": 0, "text_stale": 0}
    doc = generate.build_lastrun("Chainsaw Man", 1.0, 12, 12, totals, census)
    assert doc["token_runs_reduced"] == 2


def test_card_word_probs_returns_nothing_for_an_implausible_window():
    """Measured: 20 of 401 gated cards carried MORE probabilities than they had words,
    because a 7s window swallows the neighbours'. One would have been flagged for repair
    purely on borrowed evidence. Empty, not the display window."""
    words = [
        {"prob": 0.9, "start": 0.5, "end": 1.0},
        {"prob": 0.4, "start": 3.0, "end": 3.5},
        {"prob": 0.8, "start": 6.0, "end": 6.5},
    ]
    card = {"text": "it", "start": 0.0, "end": 1.0, "source_start": 0.0, "source_end": 8.0}
    assert generate._card_word_probs(card, words) == []


def test_card_word_probs_is_unchanged_for_a_plausible_window():
    words = [{"prob": 0.9, "start": 0.5, "end": 1.0}, {"prob": 0.4, "start": 3.0, "end": 3.5}]
    card = {"text": "it", "start": 0.0, "end": 1.0, "source_start": 0.0, "source_end": 1.2}
    assert generate._card_word_probs(card, words) == [0.9]


# --- tier partition and the cached replay (spec v5, S-2 replay / S-9) ----------


def test_a_text_stale_episode_with_words_goes_to_the_text_queue(tmp_path, monkeypatch):
    """The 576 v4 episodes after adoption. They must NOT reach the GPU: that is the
    entire saving, and without this split a sweep re-transcribes all of them."""
    words, segments = _clamped_fixture()
    v = _stamped(tmp_path, "ep.mkv", transcribe_version=common.TRANSCRIBE_VERSION, version=4)
    monkeypatch.setattr(generate_config, "INITIAL_PROMPT", "p")
    generate.write_words(os.path.splitext(v)[0], words, segments, 7.0, initial_prompt="p")

    transcribe_todo, text_todo = generate.partition_todo([v])

    assert transcribe_todo == []
    assert text_todo == [v]


def test_a_text_stale_episode_without_words_must_be_retranscribed(tmp_path):
    """No sidecar means the cheap path cannot run. The episode transcribes ONCE and gains
    one -- a migration, not a bump -- rather than being silently skipped forever."""
    v = _stamped(tmp_path, "ep.mkv", transcribe_version=common.TRANSCRIBE_VERSION, version=4)

    transcribe_todo, text_todo = generate.partition_todo([v])

    assert transcribe_todo == [v]
    assert text_todo == []


def test_a_transcribe_stale_episode_is_never_sent_to_the_text_queue(tmp_path, monkeypatch):
    """A v2 stamp was decoded by an older pipeline; replaying its words would replay that
    older decoder's output."""
    words, segments = _clamped_fixture()
    v = _stamped(tmp_path, "ep.mkv", version=2)
    monkeypatch.setattr(generate_config, "INITIAL_PROMPT", "p")
    generate.write_words(os.path.splitext(v)[0], words, segments, 7.0, initial_prompt="p")

    transcribe_todo, text_todo = generate.partition_todo([v])

    assert transcribe_todo == [v]
    assert text_todo == []


def test_a_current_episode_is_in_neither_queue(tmp_path):
    v = _stamped(
        tmp_path,
        "ep.mkv",
        transcribe_version=common.TRANSCRIBE_VERSION,
        text_version=common.TEXT_VERSION,
    )
    assert generate.partition_todo([v]) == ([], [])


def test_a_model_stale_episode_goes_to_the_transcribe_queue(tmp_path, monkeypatch):
    """P12: the 34 FMA:B episodes stamped 4/11 by a turbo-class decoder. They read
    transcribe-fresh today because the stamp never recorded the model; once it does, a
    model change has to reach the same queue a TRANSCRIBE_VERSION bump reaches -- and the
    text tier with it, because the words are new."""
    monkeypatch.setenv("ASR_BACKEND", "local")
    monkeypatch.setenv("WHISPER_MODEL", "whisper-large-v3-subs")
    v = _stamped(
        tmp_path,
        "ep.mkv",
        transcribe_version=common.TRANSCRIBE_VERSION,
        text_version=common.TEXT_VERSION,
        asr_model="large-v3-turbo",  # what the Nov-10 run actually used
    )

    transcribe_todo, text_todo = generate.partition_todo([v])

    assert transcribe_todo == [v]
    assert text_todo == []


def test_a_current_model_episode_is_in_neither_queue(tmp_path):
    """Guardrail: a stamp recording today's model must never be queued. Written by the real
    write_stamp, so the reader and the writer are proven to agree."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    stem = os.path.splitext(str(v))[0]
    common.write_stamp(stem + common.STAMP_SUFFIX, str(v))

    assert generate.partition_todo([str(v)]) == ([], [])


def test_common_and_generate_agree_on_the_decoder_identity(monkeypatch):
    """Two derivations exist for two purposes -- generate.decoder_identity() is the frozen
    words.json identity, common.decoder_stamp_identity() is the stamp's. A drift in the
    model name or backend between them would make every stamp read stale on the run that
    wrote it, i.e. a permanent re-transcribe loop. Pinned on defaults (no env set)."""
    for name in ("ASR_BACKEND", "ASR_MODEL", "WHISPER_MODEL"):
        monkeypatch.delenv(name, raising=False)
    ident = common.decoder_stamp_identity()
    assert ident["asr_backend"] == generate.ASR_BACKEND
    assert ident["asr_model"] == generate.MODEL


def test_common_and_repair_agree_on_the_repair_identity(monkeypatch):
    """The repair identity is READ in one process (generate, to report drift) and WRITTEN in
    another (repair, into its summary). A drift between the two derivations would report a
    model switch on every request, or hide a real one -- the same failure mode the decoder
    identity has, and pinned the same way: on defaults, with no env set."""
    from dubtitlerr.pipeline import repair

    for name in ("REPAIR_MODEL", "REPAIR_MODEL_SECONDARY"):
        monkeypatch.delenv(name, raising=False)
    ident = common.repair_stamp_identity()
    assert ident == {"model": common.REPAIR_DEFAULT_MODEL, "model_secondary": common.REPAIR_DEFAULT_MODEL}
    assert ident["model"] == repair.MODEL
    assert ident["model_secondary"] == repair.MODEL_SECONDARY

    monkeypatch.setenv("REPAIR_MODEL", "r4-gemma-3-1b-q4")
    monkeypatch.setenv("REPAIR_MODEL_SECONDARY", "")  # the exporter's "no second model" value
    assert common.repair_stamp_identity() == {"model": "r4-gemma-3-1b-q4", "model_secondary": "r4-gemma-3-1b-q4"}

    monkeypatch.setenv("REPAIR_MODEL_SECONDARY", "second")
    assert common.repair_stamp_identity()["model_secondary"] == "second"


def test_a_poison_marked_episode_is_in_neither_queue(tmp_path):
    """The .fail marker wins over everything, as it does in needs_work()."""
    v = _stamped(tmp_path, "ep.mkv", version=4)
    artifact_store.put(os.path.splitext(v)[0], "fail", "")
    assert generate.partition_todo([v]) == ([], [])


def test_the_replay_writes_output_without_touching_a_model(tmp_path, monkeypatch):
    """The cheap tier proven cheap: a text-tier re-run must not construct WhisperModel.
    Asserted by making the constructor raise, not by timing."""
    words, segments = _clamped_fixture()
    v = _stamped(tmp_path, "ep.mkv", transcribe_version=common.TRANSCRIBE_VERSION, version=4)
    stem = os.path.splitext(v)[0]
    monkeypatch.setattr(generate_config, "INITIAL_PROMPT", "p")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="p")

    def _boom(*a, **k):
        raise AssertionError("a text-tier re-run loaded the whisper model")

    monkeypatch.setattr(generate, "WhisperModel", _boom)

    assert generate.process_text(v) == "ok"
    assert os.path.exists(stem + ".eng.dubtitles.srt.work")
    assert store_seed.has(stem + ".dubtitles.conf.json", "conf")


def test_the_replay_reports_when_the_sidecar_is_unusable(tmp_path, monkeypatch):
    v = _stamped(tmp_path, "ep.mkv", transcribe_version=common.TRANSCRIBE_VERSION, version=4)
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **k: None)
    assert generate.process_text(v) == "no-words"


# --- ffmpeg/ffprobe subprocess timeouts are env-overridable -------------------
# These were hard-coded literals (600 for the decode, 60 for each probe). On a slow
# NFS mount the decode has already timed out in production with no way to raise the
# limit short of editing the source. Each test below fails if a call site goes back
# to a literal, because a literal cannot see the monkeypatched module constant.


def _run_recording_kwargs(monkeypatch, stdout="{}"):
    """Replace generate.subprocess.run with one that records every kwarg it was given."""
    calls = []

    def run(cmd, **kw):
        calls.append(kw)
        return types.SimpleNamespace(stdout=stdout, returncode=0)

    monkeypatch.setattr(generate.subprocess, "run", run)
    return calls


def test_extract_wav_timeout_comes_from_ffmpeg_timeout(monkeypatch, tmp_path):
    """Breaks if extract_wav's ffmpeg call goes back to a hard-coded timeout."""
    calls = _run_recording_kwargs(monkeypatch)
    monkeypatch.setattr(generate_config, "FFMPEG_TIMEOUT", 1234)
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"x" * 2000)  # success check is stat-only; run() is faked
    generate.extract_wav("ep.mkv", 1, str(wav))
    assert calls[-1]["timeout"] == 1234  # the decode is the last call; a channel probe may run first


def test_eng_audio_index_timeout_comes_from_ffprobe_timeout(monkeypatch):
    """Breaks if the ffprobe that reads the video's audio streams goes back to a literal.
    This probe touches the same NFS file the decode does, and with a far smaller budget."""
    calls = _run_recording_kwargs(monkeypatch, stdout='{"streams": []}')
    monkeypatch.setattr(generate_config, "FFPROBE_TIMEOUT", 99)
    generate.eng_audio_index("ep.mkv")
    assert calls[0]["timeout"] == 99


def test_media_duration_timeout_comes_from_ffprobe_timeout(monkeypatch):
    """Breaks if the duration probe goes back to a literal."""
    calls = _run_recording_kwargs(monkeypatch, stdout='{"format": {"duration": "12.5"}}')
    monkeypatch.setattr(generate_config, "FFPROBE_TIMEOUT", 99)
    assert generate.media_duration("a.wav") == 12.5
    assert calls[0]["timeout"] == 99


def test_ffmpeg_timeout_defaults_match_the_pre_override_literals():
    """Breaks if the shipped default silently changes again. Raised 600 -> 1800
    (v0.2.0, storage/host checklist item 14): a 556 MB episode measured on the NAS
    failed at 600s. FFPROBE_TIMEOUT (a much smaller read) is untouched."""
    assert generate.FFMPEG_TIMEOUT == 1800
    assert generate.FFPROBE_TIMEOUT == 60


# --- delayed audio stream start correction ------------------------------------


def test_audio_start_time_uses_the_requested_stream_index(monkeypatch):
    """The correction must inspect the same audio stream that extract_wav maps, not
    whichever audio stream ffprobe happens to list first."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return types.SimpleNamespace(
            stdout=json.dumps(
                {
                    "streams": [
                        {"index": 1, "start_time": "0.0"},
                        {"index": 7, "start_time": "1.250"},
                    ]
                }
            ),
            returncode=0,
        )

    monkeypatch.setattr(generate.subprocess, "run", run)
    assert generate.audio_start_time("ep.mkv", 7) == pytest.approx(1.25)
    assert "stream=index,start_time" in calls[0]


def test_delayed_audio_shifts_cards_to_the_video_timeline(monkeypatch, tmp_path, capsys):
    """Synthetic delayed-audio fixture: Whisper starts at the WAV's zero, while the
    selected stream starts 1.25s into the video. The written cue must include that delay."""
    v = tmp_path / "delayed.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 7)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)

    def probe(cmd, **kw):
        path = cmd[-1]
        start = "0.0" if "zero" in path else "1.25"
        return types.SimpleNamespace(stdout=json.dumps({"streams": [{"index": 7, "start_time": start}]}), returncode=0)

    monkeypatch.setattr(generate.subprocess, "run", probe)
    monkeypatch.setattr(generate, "media_duration", lambda path: 5.0)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([_FakeSegment(0.0, 0.5, 0.05, [_FakeWord(" Hello.", 0.0, 0.5, 0.95)])]))

    assert generate.process(str(v)) == "ok"
    conf = store_seed.load(str(tmp_path / "delayed.dubtitles.conf.json"), "conf")
    assert conf[0]["start"] == pytest.approx(1.25 - reflow.LEAD_IN)
    assert conf[0]["end"] == pytest.approx(2.08 + reflow.LINGER)

    zero = tmp_path / "zero.mkv"
    zero.write_bytes(b"x" * 1000)
    assert generate.process(str(zero)) == "ok"
    zero_conf = store_seed.load(str(tmp_path / "zero.dubtitles.conf.json"), "conf")
    assert zero_conf[0]["start"] == pytest.approx(0.0)
    assert zero_conf[0]["end"] == pytest.approx(0.83 + reflow.LINGER)
    # the delayed card can spend its full lead-in; the zero-based one cannot go before
    # t=0, so the measured gap is the offset minus that difference in lead-in
    assert conf[0]["start"] - zero_conf[0]["start"] == pytest.approx(1.25 - reflow.LEAD_IN)
    assert conf[0]["end"] - zero_conf[0]["end"] == pytest.approx(1.25)

    output = capsys.readouterr().out
    assert output.count("audio start offset: branch=corrected") == 1


def test_zero_audio_start_preserves_pre_change_outputs_byte_for_byte(monkeypatch, tmp_path):
    """A zero start offset must be a true no-op.

    This compares a probe that returns 0.0 against one that returns None (the probe-failure
    path), not against the code as it stood before the offset existed -- so it pins that the
    two no-op routes agree, which is what can regress. The stronger claim, that a zero-offset
    episode is byte-identical to pre-change output, holds by construction: below the
    threshold _apply_audio_start_offset mutates nothing and returns its input."""
    model = _FakeModel([_FakeSegment(0.0, 0.5, 0.05, [_FakeWord(" Hello.", 0.0, 0.5, 0.95)])])
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 7)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "media_duration", lambda path: 5.0)
    monkeypatch.setenv("SKIP_IF_SRT", "0")

    baseline = tmp_path / "baseline.mkv"
    baseline.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "audio_start_time", lambda video, idx: None)
    monkeypatch.setattr(generate, "WMODEL", model)
    assert generate.process(str(baseline)) == "ok"

    zero = tmp_path / "zero.mkv"
    zero.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "audio_start_time", lambda video, idx: 0.0)
    assert generate.process(str(zero)) == "ok"

    assert (tmp_path / ("baseline" + generate.SUFFIX)).read_bytes() == (tmp_path / ("zero" + generate.SUFFIX)).read_bytes()
    for kind in ("conf", "words"):
        assert artifact_store.get("baseline", kind) == artifact_store.get("zero", kind)


def test_subframe_audio_start_does_not_shift_or_log(monkeypatch, tmp_path, capsys):
    """The measured -7ms Opus pre-skip population is below the 50ms threshold: output
    stays on the existing zero-based timeline and no offset branch is logged."""
    v = tmp_path / "preskip.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 7)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setattr(generate, "audio_start_time", lambda video, idx: -0.007)
    monkeypatch.setattr(generate, "media_duration", lambda path: 5.0)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([_FakeSegment(0.0, 0.5, 0.05, [_FakeWord(" Hello.", 0.0, 0.5, 0.95)])]))

    assert generate.process(str(v)) == "ok"
    conf = store_seed.load(str(tmp_path / "preskip.dubtitles.conf.json"), "conf")
    assert conf[0]["start"] == pytest.approx(0.0)
    assert conf[0]["end"] == pytest.approx(0.83 + reflow.LINGER)
    assert "audio start offset" not in capsys.readouterr().out


def test_a_negative_audio_start_is_reported_and_never_applied(capsys):
    """A negative container start means the audio begins BEFORE video zero, so correcting
    shifts cues below zero -- and ts_srt has no guard for that: ts_srt(-0.5) renders
    '-1:59:59,500', a malformed timestamp that corrupts the whole file silently.

    Correcting buys nothing here (a cue before the video starts is unrenderable however it
    is written), so the offset is refused and logged. The measured population already
    contains negative starts -- SAO S01E02-E24 at -7ms -- so this is a real shape, not a
    hypothetical; -7ms is merely below the threshold and never reached this branch.

    Breaks if the guard is dropped: `words` comes back shifted to -0.2 and the log says
    corrected."""
    words = [{"start": 0.0, "end": 0.5}]
    segments = [{"start": 0.0, "end": 0.5}]

    out = generate._apply_audio_start_offset(words, segments, 5.0, -0.2)

    assert words == [{"start": 0.0, "end": 0.5}], "a negative offset must not move the cues"
    assert segments == [{"start": 0.0, "end": 0.5}]
    assert out == 5.0
    printed = capsys.readouterr().out
    assert "branch=refused-negative" in printed
    assert "branch=corrected" not in printed


def _write_words_matching_identity(tmp_path, monkeypatch, initial_prompt="Custom prompt A", beam_size=7):
    monkeypatch.setattr(generate_config, "INITIAL_PROMPT", initial_prompt)
    monkeypatch.setenv("WHISPER_BEAM_SIZE", str(beam_size))
    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt=generate.INITIAL_PROMPT)
    return stem, generate.decoder_identity()


def test_read_words_rejects_a_model_mismatch(tmp_path, monkeypatch):
    from dubtitlerr.pipeline import qc

    stem, expect = _write_words_matching_identity(tmp_path, monkeypatch)
    expect = dict(expect, model="a-different-model")
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec, expect=expect) is None
    assert rec.counters["words_config_mismatch"] == 1


def test_read_words_keeps_a_transcript_whose_initial_prompt_changed(tmp_path, monkeypatch):
    """#402: a glossary acquire that learns a name changes the prompt; that alone must not send
    the show back to the GPU. The prompt stays recorded, it is just not compared."""
    from dubtitlerr.pipeline import qc

    stem, expect = _write_words_matching_identity(tmp_path, monkeypatch)
    expect = dict(expect, initial_prompt="a different prompt, Spell names correctly: Kira, Light")
    rec = qc.Recorder()
    doc = common.read_words(stem, rec=rec, expect=expect)
    assert doc is not None and doc["initial_prompt"] == "Custom prompt A"
    assert rec.counters.get("words_config_mismatch", 0) == 0
    assert rec.counters["words_reused"] == 1


def test_read_words_rejects_a_compute_type_mismatch(tmp_path, monkeypatch):
    from dubtitlerr.pipeline import qc

    stem, expect = _write_words_matching_identity(tmp_path, monkeypatch)
    expect = dict(expect, compute_type="float16")
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec, expect=expect) is None
    assert rec.counters["words_config_mismatch"] == 1


def test_read_words_rejects_a_beam_size_mismatch(tmp_path, monkeypatch):
    from dubtitlerr.pipeline import qc

    stem, expect = _write_words_matching_identity(tmp_path, monkeypatch)
    expect = dict(expect, beam_size=expect["beam_size"] + 1)
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec, expect=expect) is None
    assert rec.counters["words_config_mismatch"] == 1


def test_read_words_treats_a_missing_field_as_unknown_not_a_mismatch(tmp_path, monkeypatch):
    from dubtitlerr.pipeline import qc

    stem, expect = _write_words_matching_identity(tmp_path, monkeypatch)
    path = stem + common.WORDS_SUFFIX
    doc = store_seed.load(path, "words")
    del doc["compute_type"]
    del doc["beam_size"]
    doc["model"] = ""
    store_seed.words(path, doc)
    rec = qc.Recorder()
    result = common.read_words(stem, rec=rec, expect=expect)
    assert result is not None
    assert rec.counters["words_config_unknown"] == 1
    assert rec.counters.get("words_config_mismatch", 0) == 0


def test_read_words_counts_a_transcribe_version_ahead_of_current_as_a_mismatch(tmp_path):
    from dubtitlerr.pipeline import qc

    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")
    path = stem + common.WORDS_SUFFIX
    doc = store_seed.load(path, "words")
    doc["transcribe_version"] = common.TRANSCRIBE_VERSION + 1
    store_seed.words(path, doc)
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec) is None
    assert rec.counters["words_version_mismatch"] == 1


def test_partition_todo_and_process_text_request_the_decoder_identity():
    base = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dubtitlerr", "pipeline")
    gen = open(os.path.join(base, "generate.py")).read()
    scope = open(os.path.join(base, "generate_scope.py")).read()
    # Both readers must pin the decoder identity: the text tier asks whether cached words
    # came from this decoder, and the cache read in generate.py must ask the same question.
    assert "read_words(stem, expect=decoder_identity())" in scope
    assert "read_words(stem, rec=rec, expect=decoder_identity())" in gen


def test_build_lastrun_reports_the_words_counters():
    totals = {"cards_written": 0, "dropped_hallucination": 0, "collapsed_runs": 0, "token_runs_reduced": 0, "flagged": 0}
    census = {"transcribe_stale": 0, "text_stale": 0}
    words_totals = {"words_missing": 2, "words_version_mismatch": 1, "words_reused": 5}
    doc = generate.build_lastrun("One Pace", 1.0, 8, 8, totals, census, words_totals)
    assert doc["words_missing"] == 2
    assert doc["words_version_mismatch"] == 1
    assert doc["words_reused"] == 5


def test_build_lastrun_defaults_the_words_counters_to_zero_for_the_old_call_shape():
    totals = {"cards_written": 0, "dropped_hallucination": 0, "collapsed_runs": 0, "token_runs_reduced": 0, "flagged": 0}
    census = {"transcribe_stale": 0, "text_stale": 0}
    doc = generate.build_lastrun("One Pace", 1.0, 8, 8, totals, census)
    assert doc["words_missing"] == 0
    assert doc["words_version_mismatch"] == 0
    assert doc["words_reused"] == 0


def test_decoder_identity_reports_the_active_decoder_settings(monkeypatch):
    monkeypatch.setenv("WHISPER_BEAM_SIZE", "5")
    identity = generate.decoder_identity()
    assert identity == {
        "model": generate.MODEL,
        "initial_prompt": generate.INITIAL_PROMPT,
        "compute_type": generate.COMPUTE,
        "beam_size": 5,
    }


def test_lastrun_reports_the_active_decoder_not_the_local_default(monkeypatch):
    """lastrun.json's `model` field must name the decoder that ACTUALLY ran. An endpoint
    install once recorded WHISPER_MODEL (the local default) while the transcript came
    from ASR_MODEL -- a report naming the wrong decoder (owner decision 2026-11-20)."""
    _endpoint_decoder(monkeypatch)
    totals = {"cards_written": 0, "dropped_hallucination": 0, "collapsed_runs": 0, "token_runs_reduced": 0, "flagged": 0}
    census = {"transcribe_stale": 0, "text_stale": 0}
    doc = generate.build_lastrun("Chainsaw Man", 1.0, 1, 1, totals, census)
    assert doc["model"] == "whisper-large-v3-subs"


def _endpoint_decoder(monkeypatch, model="whisper-large-v3-subs", prompt="Endpoint prompt"):
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "endpoint")
    monkeypatch.setattr(generate_config, "ASR_MODEL", model)
    monkeypatch.setattr(generate_config, "ASR_URL", "https://asr.example.test/v1/audio/transcriptions")
    monkeypatch.setattr(generate_config, "INITIAL_PROMPT", prompt)


def test_an_endpoint_sidecar_round_trips_against_the_endpoint_identity(tmp_path, monkeypatch):
    """The live install runs ASR_BACKEND=endpoint, where decoder_identity() names ASR_MODEL.
    write_words() recorded WHISPER_MODEL on every backend, so every sidecar the pipeline
    wrote failed its own reuse check (model differs -> words_config_mismatch -> None) and
    the text tier could never replay. Reproduced before the fix: read_words returned None
    here and partition_todo sent every endpoint episode back to the GPU."""
    from dubtitlerr.pipeline import qc

    _endpoint_decoder(monkeypatch)
    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt=generate.INITIAL_PROMPT)

    expect = generate.decoder_identity()
    rec = qc.Recorder()
    doc = common.read_words(stem, rec=rec, expect=expect)
    assert doc is not None, "an endpoint install cannot reuse the sidecar it just wrote"
    assert rec.counters.get("words_config_mismatch", 0) == 0
    assert rec.counters.get("words_config_unknown", 0) == 0, "the sidecar must record every field the reader compares"
    assert doc["model"] == "whisper-large-v3-subs"
    assert doc["backend"] == "endpoint"
    # The recorded identity is backend + model: the address is transport, not identity
    # (owner decision 2026-11-20) -- a sidecar must not invalidate on an ASR_URL move.
    assert "url" not in doc and "url" not in expect


def test_a_local_sidecar_round_trips_and_keeps_its_frozen_field_set(tmp_path, monkeypatch):
    """The local identity is deliberately frozen: 366 live sidecars were written against
    this exact four-field dict, and adding or renaming a field in it would invalidate every
    one of them and force a full re-transcription of the library. The sidecar may record
    the backend on top (not compared under the local identity), but the four compared
    fields must not move."""
    from dubtitlerr.pipeline import qc

    stem, expect = _write_words_matching_identity(tmp_path, monkeypatch)
    doc = store_seed.load(stem + common.WORDS_SUFFIX, "words")
    assert {k for k in doc if k in ("model", "initial_prompt", "compute_type", "beam_size", "backend")} == {
        "model",
        "initial_prompt",
        "compute_type",
        "beam_size",
        "backend",
    }
    assert doc["backend"] == "local"
    assert set(expect) == {"model", "initial_prompt", "compute_type", "beam_size"}
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec, expect=expect) is not None
    assert rec.counters.get("words_config_mismatch", 0) == 0


def test_a_backend_switch_invalidates_the_sidecar_written_by_the_other_backend(tmp_path, monkeypatch):
    """Both backends read different model variables. Without a recorded backend, an
    endpoint sidecar read under the local identity could look current (same prompt,
    compute type and beam size) while its transcript came from a different service."""
    from dubtitlerr.pipeline import qc

    # endpoint -> local
    _endpoint_decoder(monkeypatch)
    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt=generate.INITIAL_PROMPT)
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    rec = qc.Recorder()
    assert common.read_words(stem, rec=rec, expect=generate.decoder_identity()) is None
    assert rec.counters["words_config_mismatch"] == 1

    # local -> endpoint, on a model name that happens to collide with the endpoint's
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate_config, "INITIAL_PROMPT", "same prompt")
    stem2 = str(tmp_path / "ep2")
    generate.write_words(stem2, words, segments, 7.0, initial_prompt="same prompt")
    _endpoint_decoder(monkeypatch, prompt="same prompt")
    monkeypatch.setattr(generate_config, "ASR_MODEL", generate.MODEL)
    rec = qc.Recorder()
    assert common.read_words(stem2, rec=rec, expect=generate.decoder_identity()) is None
    assert rec.counters["words_config_mismatch"] == 1


def test_write_words_persists_compute_type_and_beam_size(tmp_path, monkeypatch):
    monkeypatch.setenv("WHISPER_BEAM_SIZE", "7")
    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")
    doc = store_seed.load(stem + common.WORDS_SUFFIX, "words")
    assert doc["schema_version"] == common.WORDS_SCHEMA_VERSION
    assert doc["model"] == generate.MODEL
    assert doc["compute_type"] == generate.COMPUTE
    assert doc["beam_size"] == 7


def test_a_schema_1_sidecar_with_no_compute_fields_still_reads(tmp_path):
    words, segments = _clamped_fixture()
    stem = str(tmp_path / "ep")
    generate.write_words(stem, words, segments, 7.0, initial_prompt="x")
    path = stem + common.WORDS_SUFFIX
    doc = store_seed.load(path, "words")
    doc["schema_version"] = 1
    del doc["compute_type"]
    del doc["beam_size"]
    store_seed.words(path, doc)
    assert common.read_words(stem) is not None


# --- A6: the endpoint key is read from one named variable and never sent in clear text ----
#
# _asr_key() used to fall back to OPENROUTER_API_KEY, OPENAI_API_KEY and ASR_API_KEY, and the
# endpoint path sent whatever it found to ASR_URL with no check on the URL. Point ASR_URL at a
# plain-http LAN box with ASR_KEY_ENV left empty ("this endpoint is keyless") and an OpenRouter
# key sitting in the environment went to that box in clear text. The glossary and restore stages
# already refuse that through common.openai_endpoint_problem; this path now does too.


def test_asr_key_reads_only_the_named_variable(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setenv("OPENAI_API_KEY", "oa-key")
    monkeypatch.setenv("ASR_API_KEY", "asr-key")
    monkeypatch.setattr(generate_config, "ASR_KEY_ENV", "MY_ASR_KEY")
    monkeypatch.delenv("MY_ASR_KEY", raising=False)
    assert generate._asr_key() == ""
    monkeypatch.setenv("MY_ASR_KEY", " mine ")
    assert generate._asr_key() == "mine"


def test_an_empty_key_variable_name_sends_no_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-key")
    monkeypatch.setattr(generate_config, "ASR_KEY_ENV", "")
    assert generate._asr_key() == ""


@pytest.mark.parametrize(
    "url,keyed,refused",
    [
        ("http://192.168.1.50:11434/v1/audio/transcriptions", True, True),  # LAN, clear text
        ("http://user:pw@example.com/v1/audio/transcriptions", True, True),  # credentials in the URL
        ("https://openrouter.ai/api/v1/audio/transcriptions", True, False),
        ("http://127.0.0.1:11434/v1/audio/transcriptions", True, False),  # loopback
        ("http://192.168.1.50:11434/v1/audio/transcriptions", False, False),  # keyless LAN endpoint
    ],
)
def test_endpoint_key_problem(monkeypatch, url, keyed, refused):
    monkeypatch.setattr(generate_config, "ASR_URL", url)
    monkeypatch.setattr(generate, "_asr_key", lambda: "k" if keyed else "")
    assert bool(generate.endpoint_key_problem()) is refused


def test_a_key_is_never_posted_to_a_plain_http_lan_endpoint(monkeypatch, tmp_path):
    wav = _stub_endpoint(monkeypatch, tmp_path, '{"segments": [{"start": 0, "end": 1, "text": "hi"}]}')
    posted = []
    monkeypatch.setattr(generate, "_post_multipart", lambda *a, **k: posted.append(a) or (200, "{}"))
    monkeypatch.setattr(generate_config, "ASR_URL", "http://192.168.1.50:11434/v1/audio/transcriptions")
    with pytest.raises(generate.EndpointConfigError):
        generate.endpoint_transcribe(wav)
    assert posted == []


def test_an_endpoint_config_error_is_not_retried_as_an_endpoint_failure():
    # EndpointAsrError counts toward the three attempts that retire an episode as no-speech; a
    # misconfiguration must never retire an episode. Neither may it poison one (RuntimeError).
    assert not issubclass(generate.EndpointConfigError, generate.EndpointAsrError)
    assert not issubclass(generate.EndpointConfigError, RuntimeError)


# --- the endpoint mapper turns every response shape into the local decoder's words -----------
#
# Measured 2026-11-17 against llama-swap's whisper-server (whisper.cpp) on a full episode: its
# verbose_json "words" are TOKENS ("po","ch","ita"; " 60",",","000"), a leading space marking a
# word start, the shape faster-whisper's words already have. reflow strips each word and joins
# with spaces, so unmerged tokens shipped as "po ch ita". OpenAI's documented shape instead puts
# whole words at the TOP level with no probability. Both must reach reflow as whole words, with a
# confidence taken from the segment rather than a flat 1.0 that hides every card from repair.


def _map(monkeypatch, tmp_path, doc):
    wav = _stub_endpoint(monkeypatch, tmp_path, json.dumps(doc))
    return generate.endpoint_transcribe(wav)


def test_whisper_cpp_tokens_are_merged_into_words(monkeypatch, tmp_path):
    toks = [(" Tree", 0.84), ("cut", 0.99), ("ting", 1.0), (" nets", 1.0), (" 60", 0.92), (",", 1.0), ("000", 1.0)]
    toks += [(" yen", 1.0), (".", 1.0)]
    seg = {
        "start": 76.0,
        "end": 79.7,
        "avg_logprob": -0.2,
        "no_speech_prob": 0.01,
        "text": " Treecutting nets 60,000 yen.",
        "words": [{"word": w, "start": 76.0 + i * 0.3, "end": 76.3 + i * 0.3, "probability": p} for i, (w, p) in enumerate(toks)],
    }
    _segments, words = _map(monkeypatch, tmp_path, {"segments": [seg]})
    assert [w["text"] for w in words] == [" Treecutting", " nets", " 60,000", " yen."]
    first = words[0]
    assert (first["start"], first["end"], first["prob"]) == (76.0, 76.0 + 2 * 0.3 + 0.3, 0.84)  # span and weakest token
    assert {w["seg"] for w in words} == {0}


def test_word_level_responses_are_not_merged(monkeypatch, tmp_path):
    # faster-whisper-compatible servers send whole words with a leading space; OpenAI-style
    # servers send whole words with none. Neither may be glued together.
    for ws in ([" Hello", " there."], ["Hello", "there."]):
        tokens = [{"word": w, "start": i * 0.5, "end": i * 0.5 + 0.5, "probability": 0.9} for i, w in enumerate(ws)]
        seg = {"start": 0.0, "end": 1.0, "words": tokens}
        _s, words = _map(monkeypatch, tmp_path, {"segments": [seg]})
        assert [w["text"].strip() for w in words] == ["Hello", "there."], ws


def test_top_level_words_are_assigned_to_their_segments(monkeypatch, tmp_path):
    doc = {
        "segments": [
            {"start": 0.0, "end": 2.0, "text": "Hello there.", "avg_logprob": -0.1},
            {"start": 2.0, "end": 4.0, "text": "General Kenobi.", "avg_logprob": -1.2},
        ],
        "words": [
            {"word": "Hello", "start": 0.1, "end": 0.5},
            {"word": "there.", "start": 0.6, "end": 1.0},
            {"word": "General", "start": 2.1, "end": 2.6},
            {"word": "Kenobi.", "start": 2.7, "end": 3.4},
        ],
    }
    _s, words = _map(monkeypatch, tmp_path, doc)
    assert [(w["text"], w["seg"]) for w in words] == [("Hello", 0), ("there.", 0), ("General", 1), ("Kenobi.", 1)]
    # no word probability: the segment's own confidence, not 1.0
    assert words[0]["prob"] == pytest.approx(math.exp(-0.1)) and words[2]["prob"] == pytest.approx(math.exp(-1.2))


def test_a_segment_without_words_takes_its_own_confidence(monkeypatch, tmp_path):
    doc = {"segments": [{"start": 0.0, "end": 2.0, "text": " Mumbled line.", "avg_logprob": -2.5}]}
    _s, words = _map(monkeypatch, tmp_path, doc)
    assert len(words) == 1 and words[0]["prob"] == pytest.approx(math.exp(-2.5))


def test_a_run_without_show_name_still_finds_its_glossary(tmp_path, monkeypatch):
    """The glossary file is named after the show, so a run that lost SHOW_NAME can still
    name the show -- transcribing with no glossary silently ships wrong names."""
    import json

    from dubtitlerr.pipeline import generate

    gloss = tmp_path / "Chainsaw Man (2022) [tvdbid-397934].json"
    gloss.write_text(json.dumps({"show": "", "names": {"Denji": "Denji"}}), encoding="utf-8")
    monkeypatch.delenv("SHOW_NAME", raising=False)
    monkeypatch.setenv("GLOSSARY_FILE", str(gloss))
    generate.load_glossary()
    assert generate.INITIAL_PROMPT  # a prompt was derived, so the show was identified


# --- long files: the endpoint has an upload cap and a request timeout -------------


def test_plan_chunks_leaves_a_short_file_whole():
    assert generate.plan_chunks(600.0, []) == [(0.0, 600.0)]


def test_plan_chunks_cuts_at_targets_when_there_is_no_silence():
    pieces = generate.plan_chunks(1500.0, [])
    assert [round(a) for a, _b in pieces] == [0, 600, 1200]
    assert pieces[-1][1] == 1500.0


def test_plan_chunks_prefers_a_nearby_silence():
    pieces = generate.plan_chunks(1500.0, [(590.0, 600.0), (1210.0, 1220.0)])
    assert [round(a) for a, _b in pieces] == [0, 595, 1215]


def test_plan_chunks_covers_a_three_hour_film():
    pieces = generate.plan_chunks(3 * 3600.0, [])
    assert pieces[0][0] == 0.0 and pieces[-1][1] == 3 * 3600.0
    for a, b in pieces:
        assert b - a >= generate.CHUNK_MIN


def test_a_long_file_is_transcribed_in_pieces_with_times_offset(monkeypatch):
    monkeypatch.setattr(generate, "_wav_duration", lambda _p: 2000.0)
    monkeypatch.setattr(generate, "_detect_silences", lambda _p: [(590.0, 600.0), (1190.0, 1200.0), (1790.0, 1800.0)])
    monkeypatch.setattr(generate, "endpoint_key_problem", lambda: None)
    monkeypatch.setattr(generate, "_asr_key", lambda: "")
    monkeypatch.setattr(generate, "_cut_chunk", lambda _w, _a, _b, _out: True)
    seen = []

    def fake(wav, *a, **k):
        seen.append(wav)
        return (
            [{"start": 0.0, "end": 1.0, "no_speech_prob": 0.0}],
            [{"text": " hi", "start": 0.0, "end": 1.0, "prob": 0.9, "seg": 0}],
        )

    monkeypatch.setattr(generate, "_endpoint_request", fake)
    segments, words = generate.endpoint_transcribe("/tmp/episode.wav")
    assert len(seen) == 4
    assert [round(w["start"], 1) for w in words] == [0.0, 595.0, 1195.0, 1795.0]
    assert [w["seg"] for w in words] == [0, 1, 2, 3]
    assert [round(s["start"], 1) for s in segments] == [0.0, 595.0, 1195.0, 1795.0]


def test_scene_cuts_are_cached_beside_the_episode(tmp_path, monkeypatch):
    """80 s of decoding per episode must not repeat on every text-tier run."""
    video = tmp_path / "ep.mkv"
    video.write_bytes(b"")
    calls = []

    class R:
        stderr = "… pts_time:1.5 … pts_time:12.25 …"

    def fake_run(cmd, **_kw):
        calls.append(cmd)
        return R()

    monkeypatch.setattr(generate.subprocess, "run", fake_run)
    first = generate.scene_cuts(str(video))
    second = generate.scene_cuts(str(video))
    assert first == [1.5, 12.25]
    assert second == first
    assert len(calls) == 1  # second read came from the cache


def test_a_chunk_is_re_encoded_not_stream_copied(tmp_path, monkeypatch):
    """`-c copy` on a 16 kHz wav exits 0 with a 138-byte header and no audio: the
    endpoint then gets an empty chunk and the whole episode fails."""
    seen = {}

    class R:
        returncode = 0
        stderr = ""

    def fake_run(cmd, **_kw):
        seen["cmd"] = cmd
        out = cmd[-1]
        with open(out, "wb") as fh:
            fh.write(b"0" * 2048)
        return R()

    monkeypatch.setattr(generate.subprocess, "run", fake_run)
    assert generate._cut_chunk("/tmp/in.wav", 0.0, 60.0, str(tmp_path / "p.wav"))
    assert "pcm_s16le" in seen["cmd"]
    assert "copy" not in seen["cmd"]


def test_a_success_clears_the_failure_markers(tmp_path, monkeypatch):
    """A stale crash record on an episode that delivered misleads every later triage."""
    stem = str(tmp_path / "ep")
    artifact_store.put_text(stem, "crash", "{}")
    artifact_store.put_text(stem, "no-speech", "{}")
    monkeypatch.setattr(generate, "out_for", lambda p: p)
    generate._clear_failure_markers(stem)
    assert not artifact_store.exists(stem, "crash")
    assert not artifact_store.exists(stem, "no-speech")


def test_force_redo_parks_the_delivered_sidecar(tmp_path, monkeypatch):
    """A forced re-run must not leave last run's subtitle in place for the merge pass
    to find; it parks it exactly as a version bump would."""
    stem = tmp_path / "ep"
    for name in ("ep.custom.ass", "ep.custom.srt", "ep.eng.dubtitles.srt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    store_seed.words(str(stem) + common.WORDS_SUFFIX, {"words": []})
    monkeypatch.setenv("SIDECAR_SUFFIX", ".custom")
    generate.force_park_sidecars(str(stem))
    assert not (tmp_path / "ep.custom.ass").exists()
    assert not (tmp_path / "ep.eng.dubtitles.srt").exists()
    assert (tmp_path / "ep.custom.ass.stale").exists()
    assert (tmp_path / "ep.eng.dubtitles.srt.stale").exists()
    # the transcript is parked too, so a forced run re-does the text tier as well
    assert artifact_store.has_parked(str(stem), "words")


def test_force_redo_never_parks_a_sourced_dub_en_sidecar(tmp_path, monkeypatch):
    """force_park_sidecars only moves our own deliverables. A sourced .dub.en.* file is
    somebody else's lane even if SIDECAR_SUFFIX somehow points there."""
    stem = tmp_path / "ep"
    for name in ("ep.dub.en.ass", "ep.dub.en.srt", "ep.eng.dubtitles.srt"):
        (tmp_path / name).write_text("x", encoding="utf-8")
    monkeypatch.setenv("SIDECAR_SUFFIX", ".dub.en")
    generate.force_park_sidecars(str(stem))
    assert (tmp_path / "ep.dub.en.ass").exists()
    assert (tmp_path / "ep.dub.en.srt").exists()
    assert not (tmp_path / "ep.dub.en.ass.stale").exists()
    assert not (tmp_path / "ep.dub.en.srt.stale").exists()
    assert (tmp_path / "ep.eng.dubtitles.srt.stale").exists()


def test_force_redo_is_off_by_default(monkeypatch):
    monkeypatch.delenv("FORCE_REDO", raising=False)
    assert generate._force_redo() is False
    monkeypatch.setenv("FORCE_REDO", "1")
    assert generate._force_redo() is True
    monkeypatch.setenv("FORCE_REDO", "off")
    assert generate._force_redo() is False


def test_force_redo_parks_the_delivery_markers_not_just_the_files(tmp_path, monkeypatch):
    """Measured 2026-11-18: a forced season request finished "done" in nine minutes having
    produced nothing, because the `done` artifact still said already-muxed and the stage
    record still said mux ok. Un-delivering means removing those rows, not parking them:
    a stamp is derived state the next mux rewrites."""
    stem = str(tmp_path / "ep")
    (tmp_path / "ep.custom.ass").write_text("{}", encoding="utf-8")
    artifact_store.put_json(stem, "done", {"muxed": True})
    artifact_store.put_json(stem, "stages", {"mux": {"outcome": "ok"}})
    monkeypatch.setenv("SIDECAR_SUFFIX", ".custom")
    generate.force_park_sidecars(stem)
    assert not (tmp_path / "ep.custom.ass").exists()
    assert (tmp_path / "ep.custom.ass.stale").exists()
    assert not artifact_store.exists(stem, "done"), "stamp still marks the episode delivered"
    assert not artifact_store.exists(stem, "stages"), "stage record still marks the episode delivered"


# --- a long file cut into pieces: one silent piece must not fail the episode ------------------
#
# Every episode over ~11.5 minutes is now sent in ~10-minute pieces. A piece the endpoint answers
# with a valid transcription holding no speech (a long silence, an instrumental stretch) used to
# raise "endpoint returned no segments", failing the whole episode -- three times, after which it
# was retired as no-speech. That piece is simply empty. An error body is still a failure.


def _chunked(monkeypatch, tmp_path, bodies):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"\0" * 4096)
    monkeypatch.setattr(generate, "_asr_key", lambda: "")
    monkeypatch.setattr(generate, "endpoint_key_problem", lambda: "")
    monkeypatch.setattr(generate, "_wav_duration", lambda p: 1500.0)
    monkeypatch.setattr(generate, "_detect_silences", lambda p: [])

    def cut(src, a, b, out):
        open(out, "wb").write(b"\0" * 2048)
        return True

    def mp3(src, out):
        open(out, "wb").write(b"mp3")
        return True

    monkeypatch.setattr(generate, "_cut_chunk", cut)
    monkeypatch.setattr(generate, "_mp3_for_upload", mp3)
    it = iter(bodies)
    monkeypatch.setattr(generate, "_post_multipart", lambda *a, **k: (200, json.dumps(next(it))))
    return str(wav)


def _speech(text):
    return {
        "text": text,
        "segments": [
            {
                "start": 1.0,
                "end": 2.0,
                "avg_logprob": -0.1,
                "text": text,
                "words": [{"word": " " + text, "start": 1.0, "end": 2.0, "probability": 0.9}],
            }
        ],
    }


def test_a_piece_with_no_speech_is_skipped_not_fatal(monkeypatch, tmp_path):
    wav = _chunked(monkeypatch, tmp_path, [_speech("one"), {"text": "", "segments": []}, _speech("three")])
    segments, words = generate.endpoint_transcribe(wav)
    assert [w["text"].strip() for w in words] == ["one", "three"]
    assert words[1]["start"] == pytest.approx(1201.0)  # the third piece keeps its offset
    assert [w["seg"] for w in words] == [0, 1] and len(segments) == 2


def test_an_error_body_in_one_piece_still_fails_the_episode(monkeypatch, tmp_path):
    wav = _chunked(monkeypatch, tmp_path, [_speech("one"), {"error": {"message": "rate limited"}}, _speech("three")])
    with pytest.raises(generate.EndpointAsrError):
        generate.endpoint_transcribe(wav)


def test_a_file_with_no_speech_in_any_piece_still_fails(monkeypatch, tmp_path):
    wav = _chunked(monkeypatch, tmp_path, [{"text": "", "segments": []}] * 3)
    with pytest.raises(generate.EndpointAsrError):
        generate.endpoint_transcribe(wav)


# --- the endpoint call survives a transient 429 / 5xx / dropped connection --------------------


def _flaky(monkeypatch, tmp_path, failures):
    import urllib.error

    wav = _stub_endpoint(monkeypatch, tmp_path, "{}")
    calls, waits = [], []
    good = json.dumps({"text": "hi", "segments": [{"start": 0, "end": 1, "text": " hi"}]})

    def post(*a, **k):
        calls.append(1)
        if len(calls) <= len(failures):
            f = failures[len(calls) - 1]
            if isinstance(f, int):
                raise urllib.error.HTTPError("http://x", f, "err", {"Retry-After": "1"} if f == 429 else {}, None)
            raise f
        return 200, good

    monkeypatch.setattr(generate, "_post_multipart", post)
    monkeypatch.setattr(generate, "_retry_sleep", lambda s: waits.append(s))
    return wav, calls, waits


def test_a_transient_endpoint_error_is_retried(monkeypatch, tmp_path):
    import urllib.error

    wav, calls, waits = _flaky(monkeypatch, tmp_path, [503, urllib.error.URLError("connection reset")])
    _segments, words = generate.endpoint_transcribe(wav)
    assert [w["text"].strip() for w in words] == ["hi"] and len(calls) == 3
    assert waits == [2.0, 4.0]


def test_retry_after_is_honoured(monkeypatch, tmp_path):
    wav, calls, waits = _flaky(monkeypatch, tmp_path, [429])
    generate.endpoint_transcribe(wav)
    assert waits == [1.0]


def test_a_client_error_is_not_retried(monkeypatch, tmp_path):
    import urllib.error

    wav, calls, _waits = _flaky(monkeypatch, tmp_path, [401])
    with pytest.raises(urllib.error.HTTPError):
        generate.endpoint_transcribe(wav)
    assert len(calls) == 1


def test_retries_run_out_and_the_original_error_stands(monkeypatch, tmp_path):
    # Still an HTTPError, not an EndpointAsrError: an outage must not count toward retiring an
    # episode as no-speech (three EndpointAsrErrors do).
    import urllib.error

    wav, calls, _waits = _flaky(monkeypatch, tmp_path, [502, 502, 502, 502])
    with pytest.raises(urllib.error.HTTPError):
        generate.endpoint_transcribe(wav)
    assert len(calls) == 1 + generate.ENDPOINT_RETRIES


def test_whispercpp_verbose_json_fixture_maps_to_whole_words():
    """Contract test for the wire shape a whisper.cpp server emits.

    tests/fixtures/whispercpp_verbose_json.json is shaped like a real
    examples/server/server.cpp verbose_json response (its text is invented). The server
    returns "words" as TOKEN PIECES -- " Tree", "cut", "ting" -- where a leading space
    marks a word start. Mapping those without merging would ship "Tree cut ting", so the
    merge, the min-probability collapse and the per-segment fields are pinned here against
    the real shape rather than a hand-built dict: a whisper.cpp change that moves a field
    then fails a test instead of quietly degrading every transcript.
    """
    doc = json.load(open("tests/fixtures/whispercpp_verbose_json.json"))

    segments, words = generate._map_endpoint_doc(doc["segments"], doc.get("words") or [])

    assert [w["text"] for w in words] == [" Treecutting", " aviary", " Beacon"]
    assert words[0]["prob"] == pytest.approx(0.55)  # min() across the merged pieces
    assert words[0]["end"] == pytest.approx(0.8)  # max() across them
    assert words[0]["seg"] == 0 and words[2]["seg"] == 1
    assert [s["no_speech_prob"] for s in segments] == [pytest.approx(0.02), pytest.approx(0.41)]
    assert segments[1]["start"] == pytest.approx(120.0)
    # the segment shape carries no text and no logprob: production rebuilds cards from
    # words, and the judge derives its logprob from word probs (see asr_bakeoff.endpoint_run_shape)
    assert "text" not in segments[0] and "avg_logprob" not in segments[0]


def test_a_missing_leading_space_between_two_words_does_not_fuse_them():
    """The live CSM S01E03 shape, pinned as a test.

    whisper.cpp emitted `" them"` then `"straight."` with no leading space on the second
    piece. Treating that as a word-internal boundary welded them into `" themstraight"`,
    and the delivered line was only correct because the repair model split it back -- a
    model miss ships the fused word. The segment's own `text` carries the real boundary,
    so the pieces must stay separate words and reflow's space join must render them apart.

    The base text is asserted THROUGH reflow: that is the text repair targets are computed
    from, and the place the fused word used to surface.
    """
    segs = [
        {
            "start": 269.92,
            "end": 272.36,
            "text": " I'll murderize them straight.",
            "no_speech_prob": 0.0,
            "words": [
                {"word": " I'll", "start": 269.92, "end": 270.3, "probability": 0.7},
                {"word": " murderize", "start": 270.3, "end": 271.18, "probability": 0.99},
                {"word": " them", "start": 271.18, "end": 271.57, "probability": 0.57},
                {"word": "straight.", "start": 271.57, "end": 272.36, "probability": 0.99},
            ],
        }
    ]

    segments, words = generate._map_endpoint_doc(segs, [])

    assert [w["text"] for w in words] == [" I'll", " murderize", " them", "straight."]
    assert "themstraight" not in reflow._text(words)
    cards = reflow.reflow(words, segments, audio_duration=600.0)
    assert [c["text"] for c in cards] == ["I'll murderize them straight."]


def test_a_genuine_compound_in_the_segment_text_still_merges():
    """A word the decoder really heard as one unit is one word in the segment text too.

    "themstraight" as a segment word is the compound case the guard must NOT split: the
    pieces have not run past the segment's word, so the boundary is inside it.
    """
    segs = [
        {
            "start": 0.0,
            "end": 1.0,
            "text": " themstraight",
            "words": [
                {"word": " them", "start": 0.0, "end": 0.5, "probability": 0.9},
                {"word": "straight", "start": 0.5, "end": 1.0, "probability": 0.8},
            ],
        }
    ]

    _segments, words = generate._map_endpoint_doc(segs, [])

    assert [w["text"] for w in words] == [" themstraight"]
    assert words[0]["end"] == pytest.approx(1.0)


def test_punctuation_and_number_boundaries_keep_their_join():
    """The joins that ARE word-internal stay: punctuation ("them" + ",") and a thousands
    separator (" 2" + ",000", the break every thousands separator used to suffer). Both
    are visible in the segment text as one token, so the prefix test admits them.
    """
    segs = [
        {
            "start": 0.0,
            "end": 2.0,
            "text": " them, 2,000",
            "words": [
                {"word": " them", "start": 0.0, "end": 0.5, "probability": 0.9},
                {"word": ",", "start": 0.5, "end": 0.6, "probability": 0.9},
                {"word": " 2", "start": 0.6, "end": 0.8, "probability": 0.9},
                {"word": ",000", "start": 0.8, "end": 1.4, "probability": 0.99},
            ],
        }
    ]

    _segments, words = generate._map_endpoint_doc(segs, [])

    assert [w["text"] for w in words] == [" them,", " 2,000"]


def test_a_split_contraction_merges_across_apostrophe_shapes():
    """A server may render the apostrophe either way; the comparison must not care.

    Pinned because the key deliberately keeps the apostrophe (so "I'll" cannot become
    "Ill"), which leaves the straight and the curly form unequal unless they are
    normalised first -- and an unequal key would split a contraction the decoder
    genuinely emitted as one word.
    """
    segs = [
        {
            "start": 0.0,
            "end": 1.0,
            "text": " Don't",
            "words": [
                {"word": " Don", "start": 0.0, "end": 0.3, "probability": 0.9},
                {"word": "\u2019t", "start": 0.3, "end": 0.5, "probability": 0.9},
            ],
        }
    ]

    _segments, words = generate._map_endpoint_doc(segs, [])

    assert [w["text"] for w in words] == [" Don\u2019t"]


def test_without_segment_text_the_token_merge_is_unchanged():
    """No segment text means no evidence about where the words are; the old merge stands.

    This guard may only remove fusions the endpoint's own text contradicts. Turning an
    unreadable shape into new splits would be a different bug, and a worse one for the
    compounds (Gas-Gas, Gum-Gum) the merge exists to protect.
    """
    segs = [
        {
            "start": 0.0,
            "end": 1.0,
            "words": [
                {"word": " them", "start": 0.0, "end": 0.5, "probability": 0.9},
                {"word": "straight", "start": 0.5, "end": 1.0, "probability": 0.9},
            ],
        }
    ]

    _segments, words = generate._map_endpoint_doc(segs, [])

    assert [w["text"] for w in words] == [" themstraight"]


def test_the_endpoint_request_asks_for_segments_as_well_as_words(tmp_path, monkeypatch):
    """`no_speech_prob` lives only on SEGMENTS, and OpenRouter omits `segments` entirely
    when word granularity is the only thing asked for.

    Measured 2026-11-18 against openai/whisper-1: `verbose_json` alone returns segments
    (no_speech_prob 0.279); adding `timestamp_granularities[]=word` returns NO segments and
    no nsp at all; asking for BOTH word and segment returns both, with nsp intact. So the
    old single-granularity request silently cost the repair stage its music guard -- the
    endpoint path then rebuilt one synthetic whole-file segment, whose nsp is 0.0.

    whisper.cpp is unaffected by the extra field (same segments, same words either way), so
    this is safe on both endpoint flavours.
    """
    seen = {}

    def _capture(url, fields, filename, payload, content_type, headers, timeout):
        seen["fields"] = fields
        return (200, json.dumps({"segments": [], "text": ""}))

    def _fake_mp3(w, path):
        open(path, "wb").write(b"x" * 2048)  # the real one writes the file; the open below needs it
        return True

    monkeypatch.setattr(generate, "_mp3_for_upload", _fake_mp3)
    monkeypatch.setattr(generate, "_asr_key", lambda: "")
    monkeypatch.setattr(generate, "_post_multipart", _capture)
    monkeypatch.setattr(generate_config, "ASR_URL", "https://example.invalid/v1/audio/transcriptions")

    wav = tmp_path / "a.wav"
    wav.write_bytes(b"RIFF")
    try:
        generate.endpoint_transcribe(str(wav))
    except Exception:  # noqa: BLE001
        pass  # the shape of the reply is not what this test is about

    granules = [v for k, v in seen.get("fields", []) if k == "timestamp_granularities[]"]
    assert "word" in granules, "word timestamps are still required by reflow"
    assert "segment" in granules, "segments carry no_speech_prob; asking only for words loses it"


# --- no-English-tag audio fallbacks ------------------------------------------
# A fresh install meets two shapes the old selector refused: an untagged track whose
# TITLE still says English, and a genuinely dub-only mux with no language tags at all.
# The title is evidence; an untagged, untitled track is a guess, so it stays opt-in.


def _streams(*streams):
    return json.dumps({"streams": list(streams)})


def test_eng_audio_index_accepts_a_title_identified_english_track(monkeypatch):
    # A title saying English is evidence even when the language tag is missing. Breaks if the
    # selector only ever looks at tags and skips a perfectly good dub.
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams(
            {"index": 1, "tags": {"language": "und", "title": "English 5.1"}},
            {"index": 2, "tags": {"language": "jpn", "title": "Japanese 2.0"}},
        ),
    )
    assert generate.eng_audio_index("ep.mkv") == 1


def test_eng_audio_index_still_prefers_a_tagged_english_track(monkeypatch):
    # The fallback must never outrank real metadata.
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams(
            {"index": 1, "tags": {"language": "und", "title": "English 2.0"}},
            {"index": 2, "tags": {"language": "eng", "title": "English 5.1"}},
        ),
    )
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_does_not_assume_an_untagged_track_by_default(monkeypatch):
    # The old warning is still right: a Japanese-only mux must not be transcribed as English
    # by guesswork. Without the setting, an untagged track stays refused.
    monkeypatch.delenv("UND_AUDIO_AS_DUB", raising=False)
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams({"index": 1, "tags": {"language": "und", "title": "2.0"}}),
    )
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_uses_a_lone_untagged_track_when_enabled(monkeypatch, capsys):
    monkeypatch.setenv("UND_AUDIO_AS_DUB", "1")
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams({"index": 1, "tags": {"language": "und", "title": "2.0"}}),
    )
    assert generate.eng_audio_index("ep.mkv") == 1
    assert "untagged" in capsys.readouterr().out


def test_eng_audio_index_requires_exactly_one_untagged_track(monkeypatch):
    # Two untagged tracks is an ambiguous mux, not a dub-only one. The setting says "lone".
    monkeypatch.setenv("UND_AUDIO_AS_DUB", "1")
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams(
            {"index": 1, "tags": {"language": "und", "title": "2.0"}},
            {"index": 2, "tags": {"language": "und", "title": "5.1"}},
        ),
    )
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_ignores_an_untagged_commentary_title(monkeypatch):
    # "English Commentary" matches the language word; a commentary track is never the dub.
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams(
            {"index": 1, "tags": {"language": "und", "title": "English Commentary"}},
            {"index": 2, "tags": {"language": "jpn", "title": "Japanese 2.0"}},
        ),
    )
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_skips_an_english_commentary_track(monkeypatch):
    # A commentary track is never the dub, even when it carries the only eng/en tag.
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams(
            {"index": 1, "tags": {"language": "eng", "title": "English Commentary"}},
            {"index": 2, "tags": {"language": "eng", "title": "English 5.1"}},
        ),
    )
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_refuses_an_all_commentary_english_set(monkeypatch):
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams({"index": 1, "tags": {"language": "eng", "title": "English Commentary"}}),
    )
    assert generate.eng_audio_index("ep.mkv") is None


# --- the title fallback must require English ---------------------------------
# External review (2026-11-20, v0.4.11 container): DUB_TITLE matched a bare "dub", so
# "Spanish Dub" on an untagged track was transcribed as English, and titled[0] was
# first-match-wins with no English preference. A title is evidence about ONE track; it
# is never evidence about WHICH language the audio is when it names another language.
# Fixtures are ffprobe stream lists (`-show_entries stream=index:stream_tags=language,title`)
# taken from the shapes reported plus the tag vocabulary measured across 173 files of
# a real anime library on 2026-11-20.

_FFPROBE_FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "ffprobe"


def _ffprobe_fixture(name, monkeypatch):
    return _run_recording_kwargs(monkeypatch, stdout=(_FFPROBE_FIXTURES / f"{name}.json").read_text())


def test_eng_audio_index_rejects_a_spanish_dub_next_to_japanese(monkeypatch):
    # Review row 1: jpn + und "Spanish Dub". A bare "Dub" token is not English evidence.
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _ffprobe_fixture("und_spanish_dub", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_prefers_english_over_spanish_when_both_untagged(monkeypatch):
    # Review row 2: two untagged dub titles, Spanish listed first. First-match-wins used to
    # pick Spanish; the explicitly-English one must win.
    _ffprobe_fixture("und_spanish_and_english_dub", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_rejects_a_japanese_track_whose_title_mentions_eng_subs(monkeypatch):
    # Review row 3: jpn + und "Japanese (Eng subs) stereo". "Eng subs" describes subtitles,
    # and the title names Japanese, so the track is not the English dub.
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _ffprobe_fixture("und_japanese_eng_subs_stereo", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_accepts_a_title_identified_english_dub(monkeypatch):
    # Review row 4 (control): the one behaviour that must not regress.
    _ffprobe_fixture("und_english_dub_only", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_rejects_a_german_dubbed_title(monkeypatch):
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _ffprobe_fixture("und_german_dubbed", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_accepts_a_plain_dub_title_when_no_other_language_is_named(monkeypatch):
    # Review row 6: a bare "Dub" title names no language, so it stays accepted as before.
    _ffprobe_fixture("und_plain_dub", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_logs_which_title_track_it_picked_and_why(monkeypatch, capsys):
    # Real release titles: an untagged "Japanese 2.0" ahead of an untagged "English Dub".
    # The log line has to say which index and why, so a wrong pick is visible in lastrun.
    _ffprobe_fixture("und_real_release_titles", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") == 2
    out = capsys.readouterr().out
    assert "English" in out and "index 2" in out


def test_eng_audio_index_keeps_eng_tagged_libraries_unchanged(monkeypatch):
    # Acceptance guard: with a real eng tag the selector still takes the tagged track,
    # whatever the titles say (measured shape: Chainsaw Man JA+EN+ES mux).
    _ffprobe_fixture("eng_tagged_dual_audio", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_still_skips_a_tagged_english_commentary(monkeypatch):
    # Acceptance guard: the commentary exclusion has to survive the title rework.
    _ffprobe_fixture("eng_commentary_plus_dub", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") == 2


def test_eng_audio_index_ignores_zxx_and_untagged_tracks(monkeypatch):
    # zxx is "no linguistic content" (music/sfx); a bare untagged track is the opt-in path,
    # never the title path. Neither is English evidence.
    monkeypatch.delenv("UND_AUDIO_AS_DUB", raising=False)
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _ffprobe_fixture("und_zxx_and_untagged", monkeypatch)
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_rejects_an_untagged_latin_american_spanish_title(monkeypatch):
    # "Latin" alone is a language word; a title naming it is not the English dub.
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams(
            {"index": 1, "tags": {"language": "und", "title": "Latin American Spanish Dub"}},
        ),
    )
    assert generate.eng_audio_index("ep.mkv") is None


def test_eng_audio_index_rejects_a_title_that_only_names_subtitles(monkeypatch):
    # "English (soft subs)" on an untagged track describes a subtitle mux, not English audio.
    monkeypatch.setenv("REQUIRE_ENG", "1")
    _run_recording_kwargs(
        monkeypatch,
        stdout=_streams({"index": 1, "tags": {"language": "und", "title": "English (soft subs)"}}),
    )
    assert generate.eng_audio_index("ep.mkv") is None


# --- I.1: an APK/unsupported ASR backend must refuse before scheduling work -----------


def test_backend_config_problem_for_local_without_faster_whisper(monkeypatch):
    """The published image ships no faster-whisper. Selecting ASR_BACKEND=local there used to
    reach WhisperModel(...) in main() with WhisperModel=None -> a bare TypeError traceback."""
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", None)
    problem = generate.backend_config_problem()
    assert problem and "faster_whisper" in problem
    assert "ASR_BACKEND=endpoint" in problem and "pip install -e" in problem


def test_backend_config_problem_is_silent_for_endpoint_and_installed_local(monkeypatch):
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "endpoint")
    monkeypatch.setattr(generate, "WhisperModel", None)
    assert not generate.backend_config_problem()
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    assert not generate.backend_config_problem()


def test_backend_config_problem_rejects_a_typo_backend(monkeypatch):
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "endpointt")
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    problem = generate.backend_config_problem()
    assert problem and "endpointt" in problem and "local" in problem and "endpoint" in problem


def test_main_refuses_local_backend_without_faster_whisper_before_touching_any_episode(monkeypatch, tmp_path, capsys):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", None)

    def boom(*_a, **_k):
        raise AssertionError("a refused backend must not touch an episode")

    monkeypatch.setattr(generate, "process", boom)
    monkeypatch.setattr(generate, "extract_wav", boom)
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    with pytest.raises(SystemExit) as ei:
        generate.main()
    assert ei.value.code == 2
    out = capsys.readouterr().out
    assert "FATAL" in out and "faster_whisper" in out
    assert "ASR_BACKEND=endpoint" in out and "pip install -e" in out
    assert not artifact_store.exists(_fail_marker(str(v)), "fail"), "a configuration error must not poison the episode"


def test_process_does_not_poison_an_episode_when_the_local_backend_cannot_run(monkeypatch, tmp_path):
    """Direct process() (bypassing main's preflight) must fail before the in-flight FAIL
    marker and without extracting audio. Previously it wrote the marker, then raised
    RuntimeError, which main() treats as a CUDA crash: exit 3 and a poisoned episode."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", None)
    monkeypatch.setattr(generate, "WMODEL", None)
    monkeypatch.setattr(generate, "original_state", lambda video: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no extract")))

    with pytest.raises(generate.LocalBackendError) as ei:
        generate.process(str(v))
    assert "faster_whisper" in str(ei.value)
    assert not artifact_store.exists(_fail_marker(str(v)), "fail")


def test_process_accepts_a_model_handed_over_in_wmodl(monkeypatch, tmp_path):
    """Tests and programmatic callers patch generate.WMODEL directly without faster-whisper
    importable in the process (the module-level WhisperModel is then None). That is a loaded
    model, not a configuration error -- the pre-marker check must not reject it."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", None)
    monkeypatch.setattr(generate, "original_state", lambda video: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: None)
    assert generate.process(str(v)) == "no-eng-dub"  # got past the backend check to the next guard


def test_process_refuses_local_backend_when_no_model_is_loaded(monkeypatch, tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())  # importable, never loaded
    monkeypatch.setattr(generate, "WMODEL", None)
    monkeypatch.setattr(generate, "original_state", lambda video: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    with pytest.raises(generate.LocalBackendError) as ei:
        generate.process(str(v))
    assert "no Whisper model was loaded" in str(ei.value)
    assert not artifact_store.exists(_fail_marker(str(v)), "fail")


def test_main_treats_a_local_backend_configerror_during_the_loop_as_fatal(monkeypatch, tmp_path, capsys):
    """Belt and braces: if the backend becomes unavailable after preflight (e.g. settings
    applied mid-run), a LocalBackendError must stop the run with exit 2, not be counted as
    a per-episode crash or as a CUDA failure (exit 3)."""
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate_config, "ASR_BACKEND", "local")
    monkeypatch.setattr(generate, "WhisperModel", lambda *a, **kw: object())
    monkeypatch.setattr(
        generate, "process", lambda video: (_ for _ in ()).throw(generate.LocalBackendError("faster_whisper missing"))
    )
    monkeypatch.setattr(sys, "argv", ["generate.py", str(v)])

    with pytest.raises(SystemExit) as ei:
        generate.main()
    assert ei.value.code == 2
    assert "FATAL" in capsys.readouterr().out


# ---- #290: centre-channel extraction for surround dub tracks --------------------------------


def _capture_ffmpeg(monkeypatch, channels, fail_pan=False):
    calls = []

    def run(cmd, **kw):
        if cmd[0] == "ffprobe":
            return types.SimpleNamespace(returncode=0, stdout=json.dumps({"streams": [{"channels": channels}]}), stderr="")
        calls.append(cmd)
        af = cmd[cmd.index("-af") + 1] if "-af" in cmd else ""
        if fail_pan and generate.CENTER_PAN in af:
            return types.SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
        pathlib.Path(cmd[-1]).write_bytes(b"x" * 2000)
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(generate.subprocess, "run", run)
    return calls


def _af(cmd):
    return cmd[cmd.index("-af") + 1] if "-af" in cmd else ""


def test_surround_audio_is_transcribed_from_the_centre_channel_before_the_filter(monkeypatch, tmp_path):
    monkeypatch.setattr(generate.gc, "DIALOGUE_CENTER", True)
    monkeypatch.setattr(generate.gc, "AUDIO_FILTER", "highpass=f=80")
    calls = _capture_ffmpeg(monkeypatch, channels=6)
    assert generate.extract_wav("ep.mkv", 1, str(tmp_path / "a.wav"))
    assert len(calls) == 1 and _af(calls[0]) == f"{generate.CENTER_PAN},highpass=f=80"


def test_stereo_audio_keeps_the_plain_downmix(monkeypatch, tmp_path):
    monkeypatch.setattr(generate.gc, "DIALOGUE_CENTER", True)
    monkeypatch.setattr(generate.gc, "AUDIO_FILTER", "")
    calls = _capture_ffmpeg(monkeypatch, channels=2)
    assert generate.extract_wav("ep.mkv", 1, str(tmp_path / "a.wav"))
    assert len(calls) == 1 and "-af" not in calls[0]


def test_a_layout_without_a_centre_channel_falls_back_to_the_downmix(monkeypatch, tmp_path):
    monkeypatch.setattr(generate.gc, "DIALOGUE_CENTER", True)
    monkeypatch.setattr(generate.gc, "AUDIO_FILTER", "highpass=f=80")
    calls = _capture_ffmpeg(monkeypatch, channels=4, fail_pan=True)
    assert generate.extract_wav("ep.mkv", 1, str(tmp_path / "a.wav"))
    assert [_af(c) for c in calls] == [f"{generate.CENTER_PAN},highpass=f=80", "highpass=f=80"]


def test_the_setting_turns_centre_extraction_off(monkeypatch, tmp_path):
    monkeypatch.setattr(generate.gc, "DIALOGUE_CENTER", False)
    monkeypatch.setattr(generate.gc, "AUDIO_FILTER", "highpass=f=80")
    calls = _capture_ffmpeg(monkeypatch, channels=6)
    assert generate.extract_wav("ep.mkv", 1, str(tmp_path / "a.wav"))
    assert [_af(c) for c in calls] == ["highpass=f=80"]


# --- the caption lane (#360) --------------------------------------------------------------


def _lane_episode(monkeypatch, tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 1000)
    monkeypatch.setattr(generate, "eng_audio_index", lambda video: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda video, idx, wav: True)
    monkeypatch.setenv("SKIP_IF_SRT", "0")
    words = [_FakeWord(" Hullo", 0.0, 0.4, 0.95), _FakeWord(" their.", 0.4, 0.9, 0.9)]
    monkeypatch.setattr(generate, "WMODEL", _FakeModel([_FakeSegment(0.0, 0.9, 0.05, words)]))
    return v, str(tmp_path / "ep")


def _lane_of(text):
    from dubtitlerr.core import reftracks
    from dubtitlerr.pipeline import caption_lane

    us = caption_lane.units([reftracks.Event(0.0, 1.0, text)])
    heard = [
        {"text": " hullo", "start": 0.0, "end": 0.4, "prob": 0.9, "seg": 0},
        {"text": " their", "start": 0.4, "end": 0.9, "prob": 0.9, "seg": 0},
    ]
    ws, timed = caption_lane.timed_words(us, heard)
    info = {"track_index": 3, "overlap": 0.9, "caption_words": len(ws), "timed_words": timed}
    return caption_lane.Lane(ws, caption_lane.segments_for(ws, len(us)), info)


def test_a_caption_lane_episode_ships_the_caption_words_and_records_where_they_came_from(monkeypatch, tmp_path):
    from dubtitlerr.pipeline import caption_lane

    v, stem = _lane_episode(monkeypatch, tmp_path)
    monkeypatch.setattr(caption_lane, "prepare", lambda video, words: (_lane_of("Hello there."), "ok"))
    assert generate.process(str(v)) == "ok"
    conf = artifact_store.get_json(stem, "conf")
    assert " ".join(c["text"] for c in conf) == "Hello there."
    src = artifact_store.get_json(stem, caption_lane.TEXT_SOURCE_KIND)
    assert src["source"] == caption_lane.SOURCE_CAPTIONS and src["track_index"] == 3
    assert [w["text"] for w in artifact_store.get_json(stem, caption_lane.WORDS_KIND)["words"]] == [" Hello", " there."]
    # the transcript itself is stored untouched: a later build without the lane starts from it
    assert [w["text"] for w in artifact_store.get_json(stem, "words")["words"]] == [" Hullo", " their."]
    # and so are the cards it alone would have shipped, for measurement (#382)
    assert " ".join(c["text"] for c in artifact_store.get_json(stem, caption_lane.ASR_CONF_KIND)) == "Hullo their."


def test_a_transcript_build_records_why_and_clears_an_old_caption_word_list(monkeypatch, tmp_path):
    from dubtitlerr.pipeline import caption_lane

    v, stem = _lane_episode(monkeypatch, tmp_path)
    artifact_store.put_json(stem, caption_lane.WORDS_KIND, {"words": [{"text": " stale", "start": 0.0, "end": 0.1}]})
    artifact_store.put_json(stem, caption_lane.ASR_CONF_KIND, [{"text": "stale"}])
    monkeypatch.setattr(caption_lane, "prepare", lambda video, words: (None, "no confirmed dub-caption track"))
    assert generate.process(str(v)) == "ok"
    assert " ".join(c["text"] for c in artifact_store.get_json(stem, "conf")) == "Hullo their."
    src = artifact_store.get_json(stem, caption_lane.TEXT_SOURCE_KIND)
    assert src == {"source": "asr", "lane": "no confirmed dub-caption track"}
    assert not artifact_store.exists(stem, caption_lane.WORDS_KIND)
    assert not artifact_store.exists(stem, caption_lane.ASR_CONF_KIND), "conf itself is the transcript's cards"


def test_a_caption_lane_that_cannot_be_timed_falls_back_to_the_transcript(monkeypatch, tmp_path):
    from dubtitlerr.pipeline import caption_lane

    v, stem = _lane_episode(monkeypatch, tmp_path)
    monkeypatch.setattr(caption_lane, "prepare", lambda video, words: (_lane_of("Hello there."), "ok"))
    real = reflow.reflow
    calls = []

    def first_call_fails(words, segments, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise reflow.CascadeInfeasible(0, 1.0, 0.0, 1.0, 1.0)
        return real(words, segments, **kw)

    monkeypatch.setattr(reflow, "reflow", first_call_fails)
    assert generate.process(str(v)) == "ok"
    assert " ".join(c["text"] for c in artifact_store.get_json(stem, "conf")) == "Hullo their."
    src = artifact_store.get_json(stem, caption_lane.TEXT_SOURCE_KIND)
    assert src == {"source": "asr", "lane": "reflow could not time the caption cards"}
    assert not artifact_store.exists(stem, "fail"), "a lane fallback must not poison the episode"
    assert not artifact_store.exists(stem, caption_lane.ASR_CONF_KIND)


def test_transcript_cards_that_cannot_be_timed_are_dropped_not_fatal(monkeypatch, tmp_path):
    """#382: the transcript build beside a caption-lane episode is measurement only."""
    from dubtitlerr.pipeline import caption_lane

    v, stem = _lane_episode(monkeypatch, tmp_path)
    monkeypatch.setattr(caption_lane, "prepare", lambda video, words: (_lane_of("Hello there."), "ok"))
    real = reflow.reflow
    calls = []

    def second_call_fails(words, segments, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise reflow.CascadeInfeasible(0, 1.0, 0.0, 1.0, 1.0)
        return real(words, segments, **kw)

    monkeypatch.setattr(reflow, "reflow", second_call_fails)
    assert generate.process(str(v)) == "ok"
    assert " ".join(c["text"] for c in artifact_store.get_json(stem, "conf")) == "Hello there."
    assert not artifact_store.exists(stem, caption_lane.ASR_CONF_KIND)
    assert not artifact_store.exists(stem, "fail")
