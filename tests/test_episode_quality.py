"""Offline fixture tests for the per-episode quality report.

Covers the deterministic measurements (Q01-Q08 in the handoff matrix), the
content-addressed persistence contract, and the rule that the report is
observability only: it never rewrites a subtitle, never changes a gate decision
and never dispatches ASR.
"""

import hashlib
import json
import os
import shutil
import time

import pytest

from dubtitlerr.core import artifact_store, media_select
from dubtitlerr.pipeline import episode_quality as eq

ASS_HEADER = (
    "[Script Info]\nScriptType: v4.00+\n\n"
    "[V4+ Styles]\n"
    "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
    "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
    "Style: Dubtitles,Noto Sans,42,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,"
    "100,100,0,0,1,2,0,2,10,10,10,1\n"
    "Style: Signs,Noto Sans,36,&H00FFFFFF,&H000000FF,&H00000000,&H64000000,0,0,0,0,"
    "100,100,0,0,1,2,0,8,10,10,10,1\n\n"
    "[Events]\n"
    "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
)


def _report_view(stem):
    """The stored report with staleness applied, or None (what the review page reads)."""
    doc = artifact_store.get_json(stem, eq.QUALITY_KIND)
    return eq.apply_staleness(doc) if isinstance(doc, dict) else None


def ass(cues):
    """An ASS document from (start, end, style, text) tuples."""
    return ASS_HEADER + "".join(f"Dialogue: 0,{a},{b},{style},,0,0,0,,{text}\n" for a, b, style, text in cues)


def cue(cid, start_ms, end_ms, text, role="dialogue"):
    return {"id": cid, "start_ms": start_ms, "end_ms": end_ms, "text": text, "role": role}


def fixture_show(tmp_path, name="E01", cues=None, extra_rows=True):
    """A disposable episode: media file, sidecar ASS, and the words/qc rows a run writes."""
    show = tmp_path / "media" / "Show A"
    season = show / "Season 1"
    season.mkdir(parents=True, exist_ok=True)
    stem = str(season / name)
    (season / f"{name}.mkv").write_bytes(b"not a real video")
    rows = cues or [
        ("0:00:01.00", "0:00:03.00", "Dubtitles", "Hello there."),
        ("0:00:03.00", "0:00:05.00", "Dubtitles", "Hi!"),
    ]
    path = stem + ".eng.dubtitles.ass"
    with open(path, "w", encoding="utf-8") as f:
        f.write(ass(rows))
    if extra_rows:
        artifact_store.put_json(
            stem,
            "words",
            {
                "schema_version": 1,
                "backend": "endpoint",
                "model": "openai/whisper-1",
                "segments": [
                    {"start": 1.0, "end": 3.0, "no_speech_prob": 0.0},
                    {"start": 3.0, "end": 5.0, "no_speech_prob": 0.0},
                ],
                "words": [
                    {"text": "Hello", "start": 1.0, "end": 1.4, "prob": 0.9, "seg": 0},
                    {"text": " there", "start": 1.5, "end": 1.9, "prob": 0.8, "seg": 0},
                    {"text": "Hi!", "start": 3.0, "end": 3.4, "prob": 0.95, "seg": 1},
                ],
                "audio_duration": 24.0,
            },
        )
        artifact_store.put_json(stem, "qc", {"schema_version": 8, "counters": {}})
        artifact_store.put_json(stem, "stages", {"signs": {"outcome": "ok", "detail": "no-signs", "at": 1}})
    return stem, path


# --- pure evaluator: Q01-Q06 ------------------------------------------------------


def test_q01_shared_endpoint_is_not_an_overlap():
    ev = eq.evaluate([cue(0, 1000, 3000, "Hello there."), cue(1, 3000, 5000, "Hi!")])
    assert ev["dialogue_overlap"] == {"overlapping_cues": 0, "overlap_pairs": 0, "max_overlap_ms": 0}
    assert ev["dialogue_cues"] == 2
    assert ev["reading_speed"]["eligible"] == 2
    assert ev["reading_speed"]["over_limit"] == 0


def test_q01_real_overlap_is_counted_between_dialogue_cues_only():
    ev = eq.evaluate([cue(0, 1000, 3000, "Hello there."), cue(1, 2500, 4000, "Hi!")])
    assert ev["dialogue_overlap"]["overlap_pairs"] == 1
    assert ev["dialogue_overlap"]["overlapping_cues"] == 2
    assert ev["dialogue_overlap"]["max_overlap_ms"] == 500
    reasons = {f["cue_id"]: f["reasons"] for f in ev["findings"]}
    assert "dialogue_overlap" in reasons[0] and "dialogue_overlap" in reasons[1]


def test_q02_sign_overlapping_dialogue_is_not_a_dialogue_overlap_and_keeps_styling():
    ev = eq.evaluate(
        [
            cue(0, 1000, 3000, "Hello there."),
            cue(1, 2000, 2500, "{\\pos(10,20)}STOP", role="sign"),
            cue(2, 3000, 5000, "Hi!"),
        ]
    )
    assert ev["dialogue_cues"] == 2
    assert ev["dialogue_overlap"] == {"overlapping_cues": 0, "overlap_pairs": 0, "max_overlap_ms": 0}
    assert ev["merge"]["discovered"] == 1
    assert ev["reading_speed"]["eligible"] == 2


def test_q03_zero_duration_is_counted_and_excluded_from_rates_and_overflow():
    ev = eq.evaluate(
        [
            cue(0, 1000, 3000, "Hello there."),
            cue(1, 2000, 2000, "Zero."),
            cue(2, 3000, 4000, "{\\i1}Hi{\\i0}"),
        ]
    )
    assert ev["invalid_duration"] == 1
    assert ev["reading_speed"]["eligible"] == 2
    assert ev["line_overflow"]["eligible"] == 2
    # The invalid cue is still a dialogue cue and is listed with its reason.
    assert ev["dialogue_cues"] == 3
    reasons = {f["cue_id"]: f["reasons"] for f in ev["findings"]}
    assert reasons[1] == ["invalid_duration"]


def test_q03_ass_control_codes_and_line_breaks_are_measured_as_visible_text():
    assert eq.visible_text("{\\i1}Hello{\\i0}\\Nthere") == "Hello\nthere"
    assert eq.visible_chars(eq.visible_text("{\\an8}Hi{\\pos(1,2)}!")) == 3
    long = "A" * 43
    ev = eq.evaluate([cue(0, 0, 5000, f"{{\\pos(1,2)}}{long}")])
    assert ev["line_overflow"]["over_width"] == 1
    assert ev["line_overflow"]["over_limit"] == 1
    # Two lines, both within width: not an overflow.
    ev2 = eq.evaluate([cue(0, 0, 5000, "A" * 40 + "\\N" + "B" * 40)])
    assert ev2["line_overflow"]["over_limit"] == 0
    # A third line is an overflow even when short.
    ev3 = eq.evaluate([cue(0, 0, 5000, "a\\Nb\\Nc")])
    assert ev3["line_overflow"]["over_lines"] == 1
    assert ev3["line_overflow"]["over_limit"] == 1


def test_q04_segment_only_words_keep_segment_provenance_and_fabricate_no_confidence():
    doc = {
        "segments": [{"start": 0.0, "end": 2.5, "no_speech_prob": 0.0}, {"start": 2.5, "end": 5.0, "no_speech_prob": 0.0}],
        "words": [
            {"text": "Hello there.", "start": 0.0, "end": 2.5, "prob": 0.5, "seg": 0},
            {"text": "Hi!", "start": 2.5, "end": 5.0, "prob": 0.5, "seg": 1},
        ],
    }
    assert eq.resolution_from_words(doc) == "segment"
    # Word-level: several words inside each segment, none spanning the whole segment.
    word_doc = {
        "segments": [{"start": 1.0, "end": 3.0, "no_speech_prob": 0.0}],
        "words": [
            {"text": "Hello", "start": 1.0, "end": 1.4, "prob": 0.9, "seg": 0},
            {"text": "there.", "start": 1.5, "end": 1.9, "prob": 0.9, "seg": 0},
        ],
    }
    assert eq.resolution_from_words(word_doc) == "word"
    mixed = {
        "segments": [{"start": 0.0, "end": 2.5}, {"start": 2.5, "end": 5.0}],
        "words": [
            {"text": "Hello there.", "start": 0.0, "end": 2.5, "prob": 0.5, "seg": 0},
            {"text": "Hi", "start": 2.5, "end": 3.0, "prob": 0.5, "seg": 1},
            {"text": "there.", "start": 3.1, "end": 3.6, "prob": 0.5, "seg": 1},
        ],
    }
    assert eq.resolution_from_words(mixed) == "mixed"
    assert eq.resolution_from_words(None) == "unknown"
    ev = eq.evaluate([cue(0, 0, 2500, "Hello there.")], evidence={"timestamp_resolution": "segment"})
    assert ev["timestamp_resolution"] == "segment"
    report = eq.build_report("ep", "rev", ev, policy=eq.DEFAULT_POLICY, source="endpoint")
    assert report["timestamp_resolution"] == "segment"
    assert "word_confidence" not in report
    assert "confidence" not in report


def test_q05_adopted_sidecar_without_audio_evidence_labels_unavailable_metrics(tmp_path, monkeypatch):
    stem, path = fixture_show(tmp_path, extra_rows=False)

    def no_asr(*_a, **_k):
        raise AssertionError("the quality report must never dispatch ASR")

    from dubtitlerr.pipeline import generate

    monkeypatch.setattr(generate, "process", no_asr)
    monkeypatch.setattr(generate, "endpoint_transcribe", no_asr)
    report = eq.record_episode_quality(stem, artifact_path=path)
    assert report["source"] == "adopted"
    assert report["report_state"] == "complete"
    assert report["timestamp_resolution"] == "unknown"
    assert report["dialogue_cues"] == 2
    assert report["speech_coverage_proxy"] is None
    assert report["name_conflicts"] is None
    assert "transcript_evidence_missing" in report["unavailable_reasons"]
    assert "independent_speech_intervals_missing" in report["unavailable_reasons"]
    assert "glossary_missing" in report["unavailable_reasons"]
    assert report["score"] is None


def test_q06_one_cue_with_several_unresolved_reasons_counts_once(tmp_path):
    ev = eq.evaluate(
        [cue(0, 0, 500, "This line is far too fast for the card width."), cue(1, 1000, 2000, "Fine.")],
        evidence={
            "unresolved": [
                {"cue_id": 0, "reasons": ["low_confidence", "verdict_owed"]},
                {"cue_id": 0, "reasons": ["verdict_owed", "low_confidence", "decision_unfittable"]},
            ]
        },
    )
    assert ev["uncertain_cues"]["count"] == 1
    assert ev["uncertain_cues"]["reasons"]["0"] == ["decision_unfittable", "low_confidence", "verdict_owed"]
    reasons = {f["cue_id"]: f["reasons"] for f in ev["findings"]}
    # One finding row for cue 0 carrying every reason.
    rows = [f for f in ev["findings"] if f["cue_id"] == 0]
    assert len(rows) == 1
    assert {"reading_speed", "line_overflow"} <= set(rows[0]["reasons"])
    assert "uncertain:decision_unfittable" in reasons[0]
    assert "uncertain:low_confidence" in reasons[0]
    assert "uncertain:verdict_owed" in reasons[0]


# --- pure evaluator: other metrics -------------------------------------------------


def test_speech_coverage_proxy_uses_the_union_of_both_interval_sets():
    ev = eq.evaluate(
        [cue(0, 1000, 3000, "Hello.")],
        evidence={"independent_speech": [[0, 2000], [1500, 4000], [6000, 7000]]},
    )
    # detected union = [0,4000] (4000 ms) + [6000,7000] (1000 ms) = 5000 ms
    # dialogue = [1000,3000] -> intersection 2000 ms
    assert ev["speech_coverage_proxy"] == {"numerator_ms": 2000, "denominator_ms": 5000, "ratio": 0.4}
    empty = eq.evaluate([cue(0, 0, 1000, "Hi.")], evidence={"independent_speech": []})
    assert empty["speech_coverage_proxy"] is None
    assert "independent_speech_empty" in empty["unavailable_reasons"]


def test_name_conflicts_are_glossary_driven_and_unavailable_without_a_glossary():
    evidence = {"glossary_mishears": ["oscar", "nami"]}
    ev = eq.evaluate([cue(0, 0, 1000, "Oscar is here."), cue(1, 1000, 2000, "Nami!")], evidence=evidence)
    assert ev["name_conflicts"]["cues"] == 2
    assert {h["word"] for h in ev["name_conflicts"]["hits"]} == {"oscar", "nami"}
    missing = eq.evaluate([cue(0, 0, 1000, "Oscar is here.")], evidence={"glossary_mishears": None})
    assert missing["name_conflicts"] is None
    assert "glossary_missing" in missing["unavailable_reasons"]


def test_merge_status_distinguishes_no_source_succeeded_failed_and_disabled():
    cases = {
        "no_source": {"status": "no_source", "expected": None, "discovered": 0, "retained": 0},
        "succeeded": {"status": "succeeded", "expected": None, "discovered": 3, "retained": 3},
        "partial": {"status": "partial", "expected": 5, "discovered": 4, "retained": 4},
        "failed": {"status": "failed", "expected": 5, "discovered": 0, "retained": 0},
        "disabled": {"status": "disabled", "expected": 5, "discovered": 0, "retained": 0},
    }
    for wanted, merge in cases.items():
        ev = eq.evaluate([cue(0, 0, 1000, "Hi.")], evidence={"merge": merge})
        assert ev["merge_status"] == wanted
        assert ev["merge"] == merge


def test_review_state_is_reported_as_counts_or_unavailable():
    ev = eq.evaluate([cue(0, 0, 1000, "Hi.")], evidence={"review": {"open": 2, "resolved": 5, "stale": 1}})
    assert ev["review_state"] == {"open": 2, "resolved": 5, "stale": 1}
    missing = eq.evaluate([cue(0, 0, 1000, "Hi.")])
    assert missing["review_state"] == {"open": None, "resolved": None, "stale": None}
    assert "review_state_unavailable" in missing["unavailable_reasons"]


def test_unclassified_events_are_counted_separately():
    ev = eq.evaluate([cue(0, 0, 1000, "Hi."), cue(1, 0, 1000, "???", role="unknown-role")])
    assert ev["dialogue_cues"] == 1
    assert ev["unclassified_events"] == 1


# --- report envelope, determinism, persistence ------------------------------------


def test_report_is_deterministic_and_has_no_wall_clock_value():
    cues = [cue(0, 0, 1000, "Hello there."), cue(1, 2000, 3000, "Hi!")]
    evidence = {"timestamp_resolution": "word", "review": {"open": 1, "resolved": 0, "stale": 0}}
    a = eq.build_report("ep-1", "rev-1", eq.evaluate(cues, evidence=evidence), policy=eq.DEFAULT_POLICY, source="endpoint")
    time.sleep(0.01)
    b = eq.build_report("ep-1", "rev-1", eq.evaluate(cues, evidence=evidence), policy=eq.DEFAULT_POLICY, source="endpoint")
    assert a == b
    assert eq.canonical_json(a) == eq.canonical_json(b)
    assert (
        a["content_digest"]
        == hashlib.sha256(eq.canonical_json({k: v for k, v in a.items() if k != "content_digest"}).encode()).hexdigest()[:16]
    )
    # No timestamp-shaped key or value was baked into the report.
    assert "computed_at" not in a and "at" not in a
    # A policy change produces a different revision, so a report cannot silently outlive its thresholds.
    tighter = {**eq.DEFAULT_POLICY, "max_cps": 12.0}
    changed = eq.build_report(
        "ep-1", "rev-1", eq.evaluate(cues, evidence=evidence, policy=tighter), policy=tighter, source="endpoint"
    )
    assert changed["policy_revision"] != a["policy_revision"]


def test_policy_revision_is_recoverable_from_the_report():
    report = eq.build_report("ep-1", "rev-1", eq.evaluate([cue(0, 0, 1000, "Hi.")]), policy=eq.DEFAULT_POLICY, source="endpoint")
    assert report["policy"] == eq.DEFAULT_POLICY
    assert report["policy_revision"] == eq.policy_revision(eq.DEFAULT_POLICY)


def test_record_persists_report_and_summary_meta_without_exposing_paths(tmp_path):
    stem, path = fixture_show(tmp_path)
    report = eq.record_episode_quality(stem, artifact_path=path)
    assert report["report_state"] == "complete"
    assert report["source"] == "endpoint"
    assert report["timestamp_resolution"] == "word"
    stored = artifact_store.get_json(stem, eq.QUALITY_KIND)
    assert stored == report
    meta = artifact_store.meta(stem, eq.QUALITY_KIND)
    assert meta["episode_id"] == report["episode_id"]
    assert meta["show"] == "Show A" and meta["season"] == "Season 1" and meta["episode"] == "E01"
    assert meta["dialogue_cues"] == 2
    assert meta["policy_revision"] == report["policy_revision"]
    assert meta["content_digest"] == report["content_digest"]
    blob = eq.canonical_json(report) + json.dumps(meta)
    assert str(tmp_path) not in blob
    assert "eng.dubtitles" not in blob
    # The evidence snapshot is stored separately so a policy change can be re-evaluated without ASR.
    evidence = artifact_store.get_json(stem, eq.EVIDENCE_KIND)
    assert evidence["artifact_revision"] == report["artifact_revision"]
    assert len(evidence["cues"]) == 2
    assert [c["role"] for c in evidence["cues"]] == ["dialogue", "dialogue"]


def test_recording_identical_input_reuses_the_report_and_repeated_evaluation_is_identical(tmp_path, monkeypatch):
    stem, path = fixture_show(tmp_path)
    first = eq.record_episode_quality(stem, artifact_path=path)
    puts = []
    real_put = artifact_store.put_json
    monkeypatch.setattr(artifact_store, "put_json", lambda *a, **k: puts.append(a[:2]) or real_put(*a, **k))
    second = eq.record_episode_quality(stem, artifact_path=path)
    assert second == first
    assert puts == [], "identical evaluation must reuse the stored row instead of rewriting it"


def test_recording_leaves_the_subtitle_bytes_and_mtime_untouched(tmp_path):
    from dubtitlerr.pipeline import publish_gate

    stem, path = fixture_show(tmp_path)
    before = (open(path, "rb").read(), os.stat(path).st_mtime_ns)
    gate_before = publish_gate.evaluate(publish_gate.load_cues(stem)[1], 24.0)
    eq.record_episode_quality(stem, artifact_path=path)
    after = (open(path, "rb").read(), os.stat(path).st_mtime_ns)
    assert after == before
    # The report is read-only: the publish gate sees the exact same file and decision.
    assert publish_gate.load_cues(stem)[0] == path
    assert publish_gate.evaluate(publish_gate.load_cues(stem)[1], 24.0) == gate_before


def test_report_write_failure_is_never_fatal(tmp_path, monkeypatch):
    stem, path = fixture_show(tmp_path)

    def boom(*_a, **_k):
        raise OSError("store is full")

    monkeypatch.setattr(artifact_store, "put_json", boom)
    assert eq.record_episode_quality(stem, artifact_path=path) is None
    assert os.path.exists(path)


def test_a_missing_sidecar_writes_nothing(tmp_path):
    stem, path = fixture_show(tmp_path)
    os.remove(path)
    assert eq.record_episode_quality(stem) is None
    assert artifact_store.get_json(stem, eq.QUALITY_KIND) is None


# --- Q07 / Q08: old database and report-only policy change ------------------------


def test_q07_an_old_store_without_reports_is_untouched_by_reading(tmp_path):
    stem, _path = fixture_show(tmp_path, extra_rows=True)
    # The store has the normal artifacts but no quality row: reading must report nothing
    # and must not backfill a report.
    assert artifact_store.get_json(stem, eq.QUALITY_KIND) is None
    assert _report_view(stem) is None
    assert artifact_store.get_json(stem, eq.QUALITY_KIND) is None


def test_q08_policy_change_marks_the_old_report_stale_and_recompute_needs_no_asr(tmp_path, monkeypatch):
    stem, path = fixture_show(tmp_path)
    first = eq.record_episode_quality(stem, artifact_path=path)
    assert _report_view(stem)["report_state"] == "complete"
    before_bytes = open(path, "rb").read()

    from dubtitlerr.pipeline import generate

    def no_asr(*_a, **_k):
        raise AssertionError("recompute must not transcribe")

    monkeypatch.setattr(generate, "process", no_asr)
    monkeypatch.setattr(generate, "endpoint_transcribe", no_asr)
    # A report-only policy change: tighter reading speed limit (6 cps: card 0 is 6.0 cps
    # exactly at the limit -> slack allows it; use 5 cps so "Hello there." is over and "Hi!" is not).
    monkeypatch.setitem(eq.DEFAULT_POLICY, "max_cps", 5.0)
    stale = _report_view(stem)
    assert stale["report_state"] == "stale"
    assert stale["stale_reason"] == "policy_changed"
    assert stale["content_digest"] == first["content_digest"]
    recomputed = eq.recompute_quality(stem)
    assert recomputed["policy_revision"] != first["policy_revision"]
    assert recomputed["report_state"] == "complete"
    assert recomputed["reading_speed"]["over_limit"] == 1  # "Hello there." (12 chars / 2 s = 6 cps) is now over 5 cps
    assert _report_view(stem)["report_state"] == "complete"
    assert open(path, "rb").read() == before_bytes


# --- ASS/SRT parsing ---------------------------------------------------------------


def test_ass_events_are_split_by_style_into_dialogue_sign_and_song(tmp_path):
    stem, path = fixture_show(
        tmp_path,
        cues=[
            ("0:00:01.00", "0:00:03.00", "Dubtitles", "{\\i1}Hello there.{\\i0}"),
            ("0:00:03.00", "0:00:04.00", "Signs", "{\\pos(10,20)}STOP"),
            ("0:00:05.00", "0:00:08.00", "Song", "La la la"),
        ],
    )
    cues, revision = eq.collect_cues(path)
    assert revision == hashlib.sha256(open(path, "rb").read()).hexdigest()[:16]
    assert [c["role"] for c in cues] == ["dialogue", "sign", "song"]
    assert cues[0]["text"] == "Hello there."
    assert cues[0]["start_ms"] == 1000 and cues[0]["end_ms"] == 3000


def test_srt_sidecars_parse_as_dialogue_only(tmp_path):
    stem = str(tmp_path / "Show" / "Season 1" / "E02")
    os.makedirs(os.path.dirname(stem))
    path = stem + ".eng.dubtitles.srt"
    with open(path, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:03,500\n<i>Hello there.</i>\n\n2\n00:00:04,000 --> 00:00:05,000\nHi!\n")
    cues, _rev = eq.collect_cues(path)
    assert [(c["start_ms"], c["end_ms"], c["text"], c["role"]) for c in cues] == [
        (1000, 3500, "Hello there.", "dialogue"),
        (4000, 5000, "Hi!", "dialogue"),
    ]


def test_collect_evidence_reads_unresolved_and_stage_evidence(tmp_path):
    stem, path = fixture_show(
        tmp_path,
        cues=[
            ("0:00:01.00", "0:00:03.00", "Dubtitles", "Hello there."),
            ("0:00:03.00", "0:00:04.00", "Signs", "STOP"),
        ],
    )
    artifact_store.put_json(stem, "stages", {"signs": {"outcome": "ok", "detail": "", "at": 1}})
    artifact_store.write_jsonl(
        stem,
        "unresolved",
        [
            {
                "stage": "repair",
                "reason": "verdict_owed",
                "resolved": False,
                "ts": "2026-12-18T00:00:00Z",
                "original_text": "Hello there.",
            },
            {
                "stage": "repair",
                "reason": "accepted",
                "resolved": True,
                "accepted": True,
                "ts": "2026-12-18T00:00:00Z",
                "original_text": "Hi!",
            },
        ],
    )
    report = eq.record_episode_quality(stem, artifact_path=path)
    assert report["merge_status"] == "succeeded"
    assert report["merge"]["discovered"] == 1 and report["merge"]["retained"] == 1
    assert report["uncertain_cues"]["count"] == 1
    assert report["uncertain_cues"]["reasons"]["0"] == ["verdict_owed"]
    assert report["review_state"] == {"open": 1, "resolved": 1, "stale": 0}


def test_report_records_model_config_code_and_input_provenance(tmp_path):
    stem, path = fixture_show(tmp_path)
    artifact_store.put_json(stem, "repair-summary", {"model": "gpt-oss-120b", "model_secondary": "gpt-oss-120b"})
    artifact_store.put_json(
        stem,
        "done",
        {
            "size": 12345,
            "mtime": 1700000000.0,
            "mode": "sidecar",
            "stages": {"repair": True},
            "text_version": 21,
            "transcribe_version": 4,
            "version": 21,
            "asr_backend": "endpoint",
            "asr_model": "openai/whisper-1",
        },
    )
    report = eq.record_episode_quality(stem, artifact_path=path)
    assert report is not None
    prov = report["provenance"]
    assert prov["asr"]["backend"] == "endpoint"
    assert prov["asr"]["model"] == "openai/whisper-1"
    assert prov["repair"] == {"model": "gpt-oss-120b", "model_secondary": "gpt-oss-120b"}
    assert prov["config"]["output_mode"] == "sidecar"
    assert prov["config"]["stages"] == {"repair": True}
    assert prov["config"]["glossary_fingerprint"] is None
    assert prov["inputs"]["video_size"] == 12345 and prov["inputs"]["audio_duration"] == 24.0
    from dubtitlerr import __version__

    assert prov["code"]["version"] == __version__
    assert prov["code"]["text_version"] == 21 and prov["code"]["transcribe_version"] == 4
    stored = artifact_store.get_json(stem, eq.QUALITY_KIND)
    assert stored["provenance"] == prov
    assert artifact_store.get_json(stem, eq.EVIDENCE_KIND)["evidence"]["provenance"] == prov
    assert eq.recompute_quality(stem)["provenance"] == prov


def test_provenance_stays_null_when_rows_are_missing(tmp_path):
    stem, path = fixture_show(tmp_path, extra_rows=False)
    report = eq.record_episode_quality(stem, artifact_path=path)
    assert report is not None
    prov = report["provenance"]
    assert prov["asr"] is None and prov["repair"] is None
    assert prov["inputs"]["video_size"] is None and prov["inputs"]["audio_duration"] is None
    assert prov["config"]["output_mode"] is None
    assert prov["code"]["version"]


def test_episode_identity_is_derived_from_the_logical_path_not_the_mount_prefix(tmp_path):
    a = eq.episode_identity("/media/Show A/Season 1/E01")
    b = eq.episode_identity("/other/mount/Show A/Season 1/E01")
    assert a == b
    assert set(a) == {"episode_id", "show", "season", "episode"}
    assert a["show"] == "Show A" and a["season"] == "Season 1" and a["episode"] == "E01"
    assert "/" not in a["episode_id"]


# --- contract with the live display profile ----------------------------------------


def test_policy_defaults_match_the_display_profile():
    """The pure module carries plain numbers; this pins them to the pipeline's own profile."""
    from dubtitlerr.pipeline import reflow

    assert eq.DEFAULT_POLICY == {
        "max_cps": reflow.MAX_CPS,
        "max_line": reflow.MAX_LINE,
        "max_lines": reflow.MAX_LINES,
        "max_chars": reflow.MAX_CHARS,
    }


# --- publication integration --------------------------------------------------------


def _mux_ready(tmp_path, monkeypatch, mode):
    from dubtitlerr.pipeline import mux

    monkeypatch.setattr(mux, "OUTPUT_MODE", mode)
    # subprocess.run is faked for mkvmerge below; the English-original probe (ffprobe) has its own
    # tests in test_mux_english_original.py.
    monkeypatch.setattr(mux, "original_state", lambda stem, *, video=None: (media_select.ORIGINAL_DUBBED, ""))
    monkeypatch.setattr(mux, "identify", lambda p: {"tracks": [{"id": 0, "type": "audio", "properties": {"language": "eng"}}]})
    monkeypatch.setattr(mux, "verify", lambda orig, out: "ok")
    monkeypatch.setattr(mux.os, "chown", lambda *a, **kw: None)
    monkeypatch.setattr(mux.subprocess, "run", lambda cmd, **kw: open(cmd[cmd.index("-o") + 1], "wb").write(b"muxed"))
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    sidecar = tmp_path / ("ep" + mux.ASS_SUFFIX)
    with open(sidecar, "w", encoding="utf-8") as f:
        f.write(ass([("0:00:01.00", "0:00:02.00", "Dubtitles", "Hello there.")]))
    return mux, str(v), str(tmp_path / "ep")


@pytest.mark.parametrize("mode", ["mux", "sidecar"])
def test_mux_records_a_quality_report_without_changing_publication(tmp_path, monkeypatch, mode):
    mux, video, stem = _mux_ready(tmp_path, monkeypatch, mode)
    before = open(stem + mux.ASS_SUFFIX, "rb").read()
    result = mux.process(video, apply=True)
    assert result == ("muxed" if mode == "mux" else "sidecar")
    report = _report_view(stem)
    assert report is not None and report["report_state"] == "complete"
    assert report["dialogue_cues"] == 1
    if mode == "mux":
        # The source sidecar is unchanged until mux's normal cleanup removes it.
        assert before.startswith(b"[Script Info]")
    else:
        assert open(stem + ".eng.dubtitles.ass", "rb").read() == before


@pytest.mark.parametrize("mode", ["mux", "sidecar"])
def test_a_quality_report_failure_never_blocks_publication(tmp_path, monkeypatch, mode):
    mux, video, stem = _mux_ready(tmp_path, monkeypatch, mode)

    def boom(*_a, **_k):
        raise RuntimeError("quality exploded")

    monkeypatch.setattr(eq, "record_episode_quality", boom)
    assert mux.process(video, apply=True) == ("muxed" if mode == "mux" else "sidecar")


def test_a_dry_run_records_nothing(tmp_path, monkeypatch):
    mux, video, stem = _mux_ready(tmp_path, monkeypatch, "sidecar")
    assert mux.process(video, apply=False) == "plan"
    assert artifact_store.get_json(stem, eq.QUALITY_KIND) is None


@pytest.mark.parametrize("mode", ["mux", "sidecar"])
def test_quality_is_captured_after_the_stamp_so_first_publication_provenance_is_complete(tmp_path, monkeypatch, mode):
    mux, video, stem = _mux_ready(tmp_path, monkeypatch, mode)
    assert mux.process(video, apply=True) == ("muxed" if mode == "mux" else "sidecar")
    report = _report_view(stem)
    assert report is not None
    prov = report["provenance"]
    assert prov["config"]["output_mode"] == mode
    assert prov["inputs"]["video_size"] == (5 if mode == "mux" else 100)
    assert prov["inputs"]["video_mtime"] is not None


def test_sidecar_redelivery_refreshes_provenance_to_the_new_stamp(tmp_path, monkeypatch):
    mux, video, stem = _mux_ready(tmp_path, monkeypatch, "sidecar")
    assert mux.process(video, apply=True) == "sidecar"
    first = _report_view(stem)
    assert first["provenance"]["inputs"]["video_size"] == 100

    # Change the video: the old stamp no longer matches, so this is a re-delivery.
    with open(video, "wb") as f:
        f.write(b"z" * 250)
    # What the new transcription leaves for the merge pass.
    shutil.copy(stem + ".eng.dubtitles.ass", stem + mux.ASS_SUFFIX)
    assert mux.process(video, apply=True) == "sidecar"
    second = _report_view(stem)
    assert second["provenance"]["inputs"]["video_size"] == 250
    assert second["provenance"]["config"]["output_mode"] == "sidecar"
    assert second["provenance"]["inputs"]["video_mtime"] == os.stat(video).st_mtime


# --- failure visibility and CLI ------------------------------------------------------


def test_an_evaluation_failure_is_recorded_as_a_visible_error_state(tmp_path, monkeypatch):
    stem, path = fixture_show(tmp_path)

    def boom(_path):
        raise RuntimeError("bad ass")

    monkeypatch.setattr(eq, "collect_cues", boom)
    assert eq.record_episode_quality(stem, artifact_path=path) is None
    stored = artifact_store.get_json(stem, eq.QUALITY_KIND)
    assert stored["report_state"] == "error"
    assert stored["dialogue_cues"] is None, "a computation failure must never look like a clean zero report"
    assert "report_computation_failed" in stored["unavailable_reasons"]
    assert artifact_store.meta(stem, eq.QUALITY_KIND)["report_state"] == "error"
    assert _report_view(stem)["report_state"] == "error"


def test_cli_recomputes_from_stored_evidence_without_the_sidecar(tmp_path, capsys):
    stem, path = fixture_show(tmp_path)
    assert eq.record_episode_quality(stem, artifact_path=path) is not None
    os.remove(path)
    assert eq.main(["--stem", stem, "--recompute"]) == 0
    assert "quality:" in capsys.readouterr().out
    assert eq.main(["--stem", str(tmp_path / "nope")]) == 2


def test_cli_json_reports_the_stored_evidence_and_never_reads_the_sidecar_on_recompute(tmp_path, capsys, monkeypatch):
    stem, path = fixture_show(tmp_path)
    eq.record_episode_quality(stem, artifact_path=path)

    def no_cues(*_a, **_k):
        raise AssertionError("recompute must not re-read the subtitle")

    monkeypatch.setattr(eq, "collect_cues", no_cues)
    assert eq.main(["--stem", stem, "--recompute", "--json"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["dialogue_cues"] == 2
    assert printed["report_state"] == "complete"
