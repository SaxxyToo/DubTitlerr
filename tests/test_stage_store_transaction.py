"""write_stage's read-modify-write must be ONE transaction, not a read then a write.

Two processes write the same episode's stages artifact (repair in the gen loop; mux/gate_fix
and merge_pass one-liners in the merge loop). A separate get_json_strict + put_json pair lets
both read the same document and the later writer drop the other's record -- a lost
``repair: refused`` un-blocks mux. The writer holds the store's write transaction across the
whole read-modify-write, exactly like append_jsonl.
"""

import threading
import time

from dubtitlerr.core import artifact_store, common


def _episode(tmp_path, monkeypatch):
    monkeypatch.setenv("ARTIFACT_STORE", str(tmp_path / "a.db"))
    artifact_store.reset_connections()
    return str(tmp_path / "ep")


def test_write_stage_blocks_on_an_in_flight_read_modify_write_and_keeps_both(tmp_path, monkeypatch):
    stem = _episode(tmp_path, monkeypatch)
    common.write_stage(stem, "repair", "ok")

    started, release = threading.Event(), threading.Event()

    def slow_update(current):
        started.set()
        release.wait(5)
        current = dict(current or {})
        current["signs"] = {"outcome": "ok", "at": 0}
        return current

    writer = threading.Thread(target=lambda: artifact_store.update_json(stem, "stages", slow_update))
    writer.start()
    assert started.wait(5), "the other writer never entered its transaction"

    done = threading.Event()

    def write_other():
        common.write_stage(stem, "mux", "ok")
        done.set()

    other = threading.Thread(target=write_other)
    other.start()
    time.sleep(0.25)
    assert not done.is_set(), "write_stage interleaved with an in-flight read-modify-write (no lock held)"
    release.set()
    writer.join(5)
    other.join(5)

    doc = common.read_stages(stem)
    assert doc["repair"]["outcome"] == "ok"
    assert doc["signs"]["outcome"] == "ok", "the concurrent writer's record was lost"
    assert doc["mux"]["outcome"] == "ok"


def test_clear_stage_removes_the_row_only_when_the_last_record_goes(tmp_path, monkeypatch):
    stem = _episode(tmp_path, monkeypatch)
    common.write_stage(stem, "repair", "ok")
    common.write_stage(stem, "mux", "ok")
    common.clear_stage(stem, "repair")
    assert set(common.read_stages(stem)) == {"mux"}
    common.clear_stage(stem, "mux")
    assert common.read_stages(stem) == {}
    assert artifact_store.get(stem, "stages") is None
