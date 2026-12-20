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
