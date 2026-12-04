"""Issue #160: a delivery must record the version of the BUILD it publishes.

The bug: the merge/delivery path stamped ``done`` with the code's CURRENT TEXT_VERSION
even when the cards being published were built by an older text tier. A version bump's
re-derive could therefore be silently swallowed -- 206 episodes on the production
library read "text-fresh" while their cards predated the fix they were supposed to get.

The fix: the text stage writes a ``text-build`` marker (version in force when the cards
were built); ``write_stamp`` records the marker's version instead of the constant. A
missing marker keeps the old behaviour (every build before the marker existed).
"""

from __future__ import annotations

from dubtitlerr.core import artifact_store, common


def _video(tmp_path):
    v = tmp_path / "ep.mkv"
    v.write_bytes(b"x" * 100)
    return str(v)


def _stem(tmp_path):
    return str(tmp_path / "ep")


def test_write_conf_records_the_text_build_marker(tmp_path):
    """write_conf persists the build's TEXT_VERSION beside the cards it wrote."""
    stem = _stem(tmp_path)
    common.write_conf(stem, [{"start": 0.0, "end": 1.0, "text": "hello"}])
    marker = artifact_store.get_json(stem, "text-build")
    assert isinstance(marker, dict)
    assert marker["text_version"] == common.TEXT_VERSION


def test_stamp_without_a_marker_keeps_todays_behaviour(tmp_path):
    """No text-build marker (builds before the marker existed) -> current constant."""
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, _video(tmp_path))
    doc = common.read_stamp(sp)
    assert doc["text_version"] == common.TEXT_VERSION
    assert doc["version"] == common.TEXT_VERSION


def test_stamp_records_the_build_version_not_the_current_constant(tmp_path, monkeypatch):
    """THE regression: build under version N, deliver under N+1 -> the stamp says N."""
    stem = _stem(tmp_path)
    built_at = common.TEXT_VERSION
    common.write_conf(stem, [{"start": 0.0, "end": 1.0, "text": "hello"}])  # build at N
    monkeypatch.setattr(common, "TEXT_VERSION", built_at + 1)  # deploy of N+1
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    common.write_stamp(sp, _video(tmp_path))  # delivery of the OLD build under N+1
    doc = common.read_stamp(sp)
    assert doc["text_version"] == built_at
    assert doc["version"] == built_at


def test_stale_tiers_flags_a_delivery_of_an_older_build(tmp_path, monkeypatch):
    """A delivered old build must read text-stale so the sweep re-derives it (#160)."""
    stem = _stem(tmp_path)
    built_at = common.TEXT_VERSION
    common.write_conf(stem, [{"start": 0.0, "end": 1.0, "text": "hello"}])
    monkeypatch.setattr(common, "TEXT_VERSION", built_at + 1)
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    video = _video(tmp_path)
    common.write_stamp(sp, video)
    stale = common.stale_tiers(common.read_stamp(sp), video)
    assert "text" in stale  # the episode will re-derive, not be silently skipped


def test_a_current_build_delivers_current(tmp_path):
    """No false stale: build and deliver at the same version reads fresh."""
    stem = _stem(tmp_path)
    common.write_conf(stem, [{"start": 0.0, "end": 1.0, "text": "hello"}])
    sp = str(tmp_path / ("ep" + common.STAMP_SUFFIX))
    video = _video(tmp_path)
    common.write_stamp(sp, video)
    doc = common.read_stamp(sp)
    assert doc["text_version"] == common.TEXT_VERSION
    assert "text" not in common.stale_tiers(doc, video)
