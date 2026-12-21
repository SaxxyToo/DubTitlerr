"""Library test run, step 6: archived vs new delivered dubtitles (tools/gold/compare_runs.py)."""

import pysubs2
import pytest

from tools.gold import compare_runs as cr


def _ass(path, events, style="Dubtitles"):
    subs = pysubs2.SSAFile()
    subs.styles[style] = pysubs2.SSAStyle()
    subs.styles["OP"] = pysubs2.SSAStyle()
    for start, end, st, text in events:
        subs.events.append(pysubs2.SSAEvent(start=start, end=end, style=st, text=text))
    path.parent.mkdir(parents=True, exist_ok=True)
    subs.save(str(path))


def test_read_events_keeps_only_our_dialogue(tmp_path):
    p = tmp_path / "a.eng.dubtitles.ass"
    _ass(p, [(1000, 2000, "Dubtitles", "Go."), (1000, 1040, "OP", "{\\k4}la")])
    assert cr.read_events(str(p), pysubs2) == [(1.0, 2.0, "Go.")]


def test_a_file_without_our_style_is_not_ours(tmp_path):
    p = tmp_path / "a.dub.en.ass"
    _ass(p, [(1000, 2000, "Default", "Someone else's.")], style="Default")
    assert cr.read_events(str(p), pysubs2) is None


def test_find_file_prefers_the_current_name_and_mirrors_relative_paths(tmp_path):
    rel = "Show/Season 01/ep.mkv"
    _ass(tmp_path / "arch" / "Show/Season 01/ep.dub.en.ass", [(0, 1000, "Dubtitles", "Old name.")])
    _ass(tmp_path / "arch" / "Show/Season 01/ep.eng.dubtitles.ass", [(0, 1000, "Dubtitles", "New name.")])
    path, evs = cr.find_file(rel, pysubs2, str(tmp_path / "arch"))
    assert path.endswith(".eng.dubtitles.ass") and evs[0][2] == "New name."


def test_changes_counts_words_and_start_shifts():
    Lev = pytest.importorskip("rapidfuzz.distance").Levenshtein
    old = [(1.0, 2.0, "We should go."), (3.0, 4.0, "Right behind you.")]
    new = [(1.0, 2.0, "We should go now."), (3.6, 4.4, "Right behind you.")]
    c, shifts = cr.changes(Lev, old, new)
    assert c["words_added"] == 1 and c["words_removed"] == 0
    assert c["cards_text_changed"] == 1 and c["cards_same_text"] == 1
    assert shifts == [pytest.approx(0.6)] and c["start_later_0.5s"] == 1


def test_manifest_gives_the_archived_text_version(tmp_path):
    m = tmp_path / "manifest.tsv"
    m.write_text("path\tkind\ttext_version\nShow/ep.eng.dubtitles.ass\tsidecar\t18\n", encoding="utf-8")
    rows = cr.load_manifest(str(m))
    assert cr.text_version_of(rows, "Show/ep.mkv", str(tmp_path / "Show/ep.eng.dubtitles.ass"), str(tmp_path)) == "18"
    assert cr.text_version_of(rows, "Other/ep.mkv", None, str(tmp_path)) == "unknown"


def test_unknown_lane_is_reported_separately(monkeypatch):
    blocks = {}
    monkeypatch.setattr(cr, "_block", lambda title, rows: blocks.update({title: rows}))
    cr.report([{"lane": None}, {"lane": False}, {"lane": True}], {})
    assert len(blocks) == 3
    assert next(rows for title, rows in blocks.items() if title.startswith("transcript")) == [{"lane": False}]


def test_comparison_uses_scored_track_even_when_output_disagrees(tmp_path):
    from dubtitlerr.core import reftracks

    _ass(tmp_path / "track.ass", [(0, 2000, "Default", "Synthetic words here.")], style="Default")
    meta = {"tracks": [{"index": 0, "ok": True, "file": "track.ass", "title": "English"}]}
    events = cr.scored_events(meta, tmp_path, 0, reftracks, pysubs2)
    assert events and events[0].text == "Synthetic words here."
    assert not cr.scored_events(meta, tmp_path, 1, reftracks, pysubs2)


@pytest.mark.parametrize(
    ("payload", "expected"), [(None, False), ("{", None), ('{"source":"asr"}', False), ('{"source":"dub-captions"}', True)]
)
def test_a_missing_source_record_is_a_transcript_build(monkeypatch, payload, expected):
    """#479 removed the caption lane, so a build stores no source record; an unreadable one is unknown."""
    monkeypatch.setattr(cr.g, "load_text", lambda *_: payload)
    assert cr.g.recorded_lane(object(), "episode") is expected


def test_compare_uses_baseline_reference_when_new_output_is_unrelated(tmp_path):
    import json
    from pathlib import Path
    from types import SimpleNamespace

    from dubtitlerr.core import reftracks

    lev = pytest.importorskip("rapidfuzz.distance").Levenshtein
    args = SimpleNamespace(
        archive=tmp_path / "old",
        media_root=tmp_path / "new",
        cache=tmp_path,
        scores=tmp_path / "scores",
        candidates=tmp_path / "candidates",
        manifest="",
        db="",
        config="",
    )
    stem = "Show/ep"
    args.candidates.write_text(json.dumps([{"stem": stem, "video": str(args.media_root / "Show/ep.mkv")}]))
    args.scores.write_text(json.dumps([{"stem": stem, "gold_index": 0, "gold_offset_s": 10}]))
    cache = Path(cr.g.cache_dir(tmp_path, stem))
    ref = "Synthetic words here."
    _ass(cache / "track.ass", [(0, 2000, "Default", ref)], style="Default")
    (cache / "meta.json").write_text(json.dumps({"tracks": [{"index": 0, "ok": True, "file": "track.ass", "title": "English"}]}))
    for root, text in [(args.archive, ref), (args.media_root, "Completely different output.")]:
        _ass(root / "Show/ep.eng.dubtitles.ass", [(10000, 12000, "Dubtitles", text)])
    rows, skipped = cr.compare(args, pysubs2, lev, reftracks)
    assert not skipped
    assert cr.g.wer(rows[0]["old"]["W"]) == 0
    assert cr.g.wer(rows[0]["new"]["W"]) == 1
    args.scores.write_text("[]")
    assert cr.compare(args, pysubs2, lev, reftracks) == ([], {"missing_scored_reference": 1})
