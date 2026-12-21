"""Tests for tools/mechanics_audit.py: lane split, file discovery and one counted file.

The audit is a measurement, so its own arithmetic has to be trustworthy: a lane mix-up would
report our defects as the control's and vice versa, which is the one mistake that would make
the tool lie about whether a rule pays.
"""

import os
import sys

import pysubs2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import mechanics_audit as audit


def make(path, style="Dubtitles", text="go , now ."):
    subs = pysubs2.SSAFile()
    subs.info["PlayResX"], subs.info["PlayResY"] = "1920", "1080"
    subs.styles[style] = pysubs2.SSAStyle()
    subs.append(pysubs2.SSAEvent(start=1000, end=2000, style=style, text=text))
    subs.save(path)


def test_sourceless_track_is_ours(tmp_path):
    path = tmp_path / "episode.ass"
    make(path)
    subs = pysubs2.load(str(path))
    assert audit.lane_of(str(path), subs) == "ours"


def test_sourced_name_is_reference_even_with_the_same_style(tmp_path):
    path = tmp_path / "episode_sourced.ass"
    make(path)
    subs = pysubs2.load(str(path))
    assert audit.lane_of(str(path), subs) == "reference"


def test_foreign_style_is_reference(tmp_path):
    path = tmp_path / "other.ass"
    make(path, style="Default")
    subs = pysubs2.load(str(path))
    assert audit.lane_of(str(path), subs) == "reference"


def test_files_under_walks_and_filters(tmp_path):
    make(tmp_path / "a.ass")
    make(tmp_path / "b.srt", style="Default")
    (tmp_path / "notes.txt").write_text("ignore me")
    found = [os.path.basename(p) for p in audit.files_under([str(tmp_path)])]
    assert found == ["a.ass", "b.srt"]


def test_scan_counts_one_event_per_rule(tmp_path):
    path = tmp_path / "episode.ass"
    make(path, text="go , now . and  again")
    seen = {}
    row = audit.scan(str(path), 1, seen)
    assert row["events"] == 1
    assert row["rules"]["space_before_punct"] == 1
    assert row["rules"]["double_space"] == 1
    assert seen[("ours", "space_before_punct")][0]["before"] == "go , now . and  again"
