"""#520: the safe-fix batch -- preview touches nothing, apply writes and re-opens, undo is exact.

The fixture is the live shape `tests/test_gate_fix.py` uses: a card that was never wrapped, ringed
by punctuated padding so the split cannot sink the punctuation ratio. That module's helpers are
imported rather than copied so the two suites cannot drift about what a fixable refusal looks like.
"""

import os

import pytest
import store_seed
from test_gate_fix import LONG_LINE, padded, read, write_episode

from dubtitlerr.core import artifact_store
from dubtitlerr.review import review_safe_fix as sf
from dubtitlerr.review import review_server as rs


def fixable_episode(tmp_path, stem="ep01"):
    stem_path = write_episode(tmp_path, padded(100.0, 107.0, LONG_LINE), stem=stem)
    return stem_path, stem_path + ".eng.dubtitles.ass"


def clean_episode(tmp_path, stem="ep02"):
    cues = [(float(i), float(i) + 1.0, f"Line number {i} is spoken here.") for i in range(40)]
    stem_path = write_episode(tmp_path, cues, stem=stem)
    return stem_path, stem_path + ".eng.dubtitles.ass"


def test_preview_lists_the_defects_and_the_change_without_touching_a_byte(tmp_path):
    stem, path = fixable_episode(tmp_path)
    before = open(path, "rb").read()

    row = sf.preview(stem)

    assert row["outcome"] == "fixed", row
    assert row["would_pass"] is True
    assert row["defects"], "the gate findings are what the panel lists"
    assert row["actions"], "the fixers' actions are the batch"
    assert row["changes"], "a split must show a before/after row"
    assert open(path, "rb").read() == before, "a preview may not write"


def test_apply_writes_keeps_one_copy_and_reopens_the_episode_for_mux(tmp_path):
    stem, path = fixable_episode(tmp_path)
    store_seed.seed(stem + artifact_store.KIND_SUFFIXES["done"], "done", {"at": 1.0})
    assert store_seed.has(stem, "done")

    res = sf.apply(stem)

    assert res["applied"] is True, res
    assert res["sha_before"] != res["sha_after"]
    assert os.path.exists(path + sf.BACKUP_SUFFIX), "undo needs one pre-batch copy"
    assert res["requeued_for_mux"] is True, "the stamp is what makes a fix reach the video"
    assert not store_seed.has(stem, "done")
    assert "Line number" in read(path), "the surviving words are still there"


def test_undo_restores_the_file_byte_for_byte_and_verifies_it(tmp_path):
    stem, path = fixable_episode(tmp_path)
    before = open(path, "rb").read()
    assert sf.apply(stem)["applied"] is True

    res = sf.undo(stem)

    assert res["undone"] is True and res["verified"] is True
    assert open(path, "rb").read() == before


def test_undo_is_one_step(tmp_path):
    stem, path = fixable_episode(tmp_path)
    sf.apply(stem)
    assert sf.undo(stem)["undone"] is True
    assert not os.path.exists(path + sf.BACKUP_SUFFIX)
    assert sf.undo(stem)["reason"] == "nothing to undo for this episode"


def test_undo_never_puts_an_older_subtitle_over_a_rebuilt_one(tmp_path):
    """The pipeline rebuilt the episode after the fix: its file stays, and the old copy goes."""
    stem, path = fixable_episode(tmp_path)
    sf.apply(stem)
    with open(path, "a", encoding="utf-8") as f:
        f.write("; rebuilt\n")
    newer = open(path, "rb").read()

    res = sf.undo(stem)

    assert res["undone"] is False and "changed since" in res["reason"]
    assert open(path, "rb").read() == newer
    assert not os.path.exists(path + sf.BACKUP_SUFFIX)


def test_undo_is_refused_when_what_was_applied_is_unknown(tmp_path):
    stem, path = fixable_episode(tmp_path)
    sf.apply(stem)
    fixed = open(path, "rb").read()
    artifact_store.delete(stem, sf.APPLIED_KIND)
    assert sf.undo(stem)["undone"] is False
    assert open(path, "rb").read() == fixed


def test_undo_with_nothing_to_undo_says_so(tmp_path):
    stem, _path = fixable_episode(tmp_path)
    res = sf.undo(stem)
    assert res["undone"] is False and res["reason"] == "nothing to undo for this episode"


def test_apply_refuses_a_file_the_gate_already_passes(tmp_path):
    stem, path = clean_episode(tmp_path)
    before = open(path, "rb").read()

    res = sf.apply(stem)

    assert res["applied"] is False
    assert res["preview"]["outcome"] == "no-op"
    assert not os.path.exists(path + sf.BACKUP_SUFFIX), "a no-op leaves no copy behind"
    assert open(path, "rb").read() == before


def test_a_missing_stem_is_an_error_not_a_silent_success():
    assert sf.handle("") == {"error": "stem required"}


def test_handle_previews_by_default_and_applies_on_request(tmp_path):
    stem, path = fixable_episode(tmp_path)
    before = open(path, "rb").read()

    assert sf.handle(stem)["outcome"] == "fixed"
    assert open(path, "rb").read() == before

    assert sf.handle(stem, apply=True)["applied"] is True
    assert open(path, "rb").read() != before


@pytest.mark.parametrize("path", ["/api/safe-fix", "/api/safe-fix/undo"])
def test_the_routes_never_touch_a_file_outside_the_library(tmp_path, monkeypatch, path):
    """The stem comes from the browser. One the library walk did not find is refused before any file is opened."""
    stem, artifact = fixable_episode(tmp_path)
    before = open(artifact, "rb").read()
    monkeypatch.setattr(rs, "known_stems", list)
    for name in ("attempt", "load_artifact"):
        monkeypatch.setattr(sf.gate_fix, name, lambda *a, **k: pytest.fail("a file was opened"))
    for sent in (stem, "/etc/passwd", stem + "/../ep01", ""):
        assert rs._route("POST", path, path, {"stem": sent, "apply": True}, None, "", {})[1] == {"error": "unknown episode"}
    assert open(artifact, "rb").read() == before and not os.path.exists(artifact + sf.BACKUP_SUFFIX)


def test_the_routes_work_on_a_library_episode_and_only_true_applies(tmp_path, monkeypatch):
    stem, artifact = fixable_episode(tmp_path)
    os.chmod(artifact, 0o664)
    before = open(artifact, "rb").read()
    monkeypatch.setattr(rs, "known_stems", lambda: [stem])

    def post(path, **body):
        return rs._route("POST", path, path, {"stem": stem, **body}, None, "", {})[1]

    assert post("/api/safe-fix", apply="false")["would_pass"] is True
    assert open(artifact, "rb").read() == before
    assert post("/api/safe-fix", apply=True)["applied"] is True
    assert post("/api/safe-fix/undo")["verified"] is True
    assert open(artifact, "rb").read() == before
    assert os.stat(artifact).st_mode & 0o777 == 0o664  # undo keeps the file readable for the media server
