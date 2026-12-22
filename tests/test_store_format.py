"""Store format versions and payload compression (artifact_store format 2).

A store created before versioning (user_version 0) is read as format 1 and upgraded in place;
a newer store is refused instead of misread. Large payloads are stored zlib-compressed and
every reader sees the original bytes; ``compact`` converts old rows and ``expand`` is the
rollback path back to plain rows.
"""

import json
import os
import sqlite3
import threading

import pytest

from dubtitlerr.core import artifact_store as store


@pytest.fixture(autouse=True)
def _fresh_store(monkeypatch, tmp_path):
    monkeypatch.delenv("ARTIFACT_STORE", raising=False)
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    store.reset_connections()
    yield
    store.reset_connections()


def _raw_rows(path):
    conn = sqlite3.connect(path)
    try:
        return {(s, k): bytes(p) for s, k, p in conn.execute("SELECT stem, kind, payload FROM artifacts")}
    finally:
        conn.close()


def _user_version(path):
    conn = sqlite3.connect(path)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


def _legacy_store(path, rows):
    """A format-1 store exactly as pre-versioning code left it: user_version 0, plain payloads."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(store.SCHEMA)
    for stem, kind, payload in rows:
        conn.execute("INSERT INTO artifacts VALUES (?,?,?,?,?)", (stem, kind, payload, "{}", 1.0))
    conn.commit()
    conn.close()


BIG = json.dumps({"words": [{"w": "word", "s": i / 10, "e": i / 10 + 0.1, "p": 0.9} for i in range(400)]})


def test_a_new_store_is_created_at_the_current_format():
    store.put("/m/show/ep01", "stages", "{}")
    assert _user_version(store.store_path()) == store.FORMAT_VERSION


def test_a_pre_versioning_store_is_upgraded_and_reads_unchanged():
    path = store.store_path()
    _legacy_store(path, [("/m/show/ep01", "words", BIG.encode()), ("/m/show/ep01", "stages", b"{}")])
    assert store.get_text("/m/show/ep01", "words") == BIG
    assert _user_version(path) == store.FORMAT_VERSION
    assert _raw_rows(path)[("/m/show/ep01", "words")] == BIG.encode(), "upgrading rewrites no rows"


def test_a_newer_store_is_refused_not_misread():
    path = store.store_path()
    _legacy_store(path, [])
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {store.FORMAT_VERSION + 1}")
    conn.commit()
    conn.close()
    with pytest.raises(store.StoreVersionError):
        store.get("/m/show/ep01", "stages")
    store.reset_connections()
    with pytest.raises(store.StoreVersionError):  # not cached as a usable connection
        store.get("/m/show/ep01", "stages")


def test_two_processes_upgrading_at_once_run_each_step_once(monkeypatch):
    path = store.store_path()
    _legacy_store(path, [])
    calls = []
    monkeypatch.setitem(store.MIGRATIONS, 2, lambda conn: calls.append(1))
    barrier = threading.Barrier(4)
    errors = []

    def open_store():
        barrier.wait()
        try:
            store.get("/m/show/ep01", "stages")
        except Exception as e:  # noqa: BLE001 - collected and asserted below
            errors.append(e)

    threads = [threading.Thread(target=open_store) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    assert calls == [1]
    assert _user_version(path) == store.FORMAT_VERSION


def test_large_payloads_are_stored_compressed_and_read_back_exactly():
    store.put("/m/show/ep01", "words", BIG)
    stored = _raw_rows(store.store_path())[("/m/show/ep01", "words")]
    assert stored.startswith(store.MAGIC)
    assert len(stored) < len(BIG) / 3
    assert store.get_text("/m/show/ep01", "words") == BIG
    assert store.get_json("/m/show/ep01", "words") == json.loads(BIG)


def test_small_payloads_stay_plain_for_the_sqlite_cli():
    store.put("/m/show/ep01", "stages", '{"transcribe": "ok"}')
    assert _raw_rows(store.store_path())[("/m/show/ep01", "stages")] == b'{"transcribe": "ok"}'


def test_incompressible_payloads_stay_plain():
    noise = b"\x01" + os.urandom(4095)  # not NUL: a payload that starts with NUL is always packed
    store.put("/m/show/ep01", "words", noise)
    assert _raw_rows(store.store_path())[("/m/show/ep01", "words")] == noise
    assert store.get("/m/show/ep01", "words") == noise


def test_a_payload_starting_with_nul_cannot_be_mistaken_for_compressed_data():
    for tricky in (store.MAGIC + b"not zlib", b"\x00" + os.urandom(4095)):
        store.put("/m/show/ep01", "stages", tricky)
        assert _raw_rows(store.store_path())[("/m/show/ep01", "stages")].startswith(store.MAGIC)
        assert store.get("/m/show/ep01", "stages") == tricky


def test_jsonl_appends_and_read_modify_write_work_on_compressed_rows():
    rows = [{"i": i, "text": "x" * 40} for i in range(60)]
    store.write_jsonl("/m/show/ep01", "unresolved", rows)
    assert _raw_rows(store.store_path())[("/m/show/ep01", "unresolved")].startswith(store.MAGIC)
    store.append_jsonl("/m/show/ep01", "unresolved", {"i": 60})
    assert [r["i"] for r in store.read_jsonl("/m/show/ep01", "unresolved")] == list(range(61))

    store.put_json("/m/show/ep01", "qc", {"k": "v" * 2000})
    store.update_json("/m/show/ep01", "qc", lambda doc: {**doc, "n": 1})
    assert store.get_json("/m/show/ep01", "qc") == {"k": "v" * 2000, "n": 1}


def test_park_and_unpark_keep_compressed_payloads_intact():
    store.put("/m/show/ep01", "words", BIG)
    assert store.park("/m/show/ep01", "words")
    assert store.get_text("/m/show/ep01", store.parked_kind("words")) == BIG
    assert store.unpark("/m/show/ep01", "words")
    assert store.get_text("/m/show/ep01", "words") == BIG


def test_a_damaged_compressed_payload_reads_as_absent_in_fail_open_readers_and_raises_in_strict_ones():
    store.put("/m/show/ep01", "qc", BIG)
    conn = sqlite3.connect(store.store_path())
    conn.execute("UPDATE artifacts SET payload=? WHERE kind='qc'", (store.MAGIC + b"garbage",))
    conn.commit()
    conn.close()
    assert store.get_json("/m/show/ep01", "qc") is None
    assert store.get_text("/m/show/ep01", "qc") is None
    with pytest.raises(ValueError):
        store.get_json_strict("/m/show/ep01", "qc")
    with pytest.raises(ValueError):
        store.update_json("/m/show/ep01", "qc", lambda doc: doc)


def test_export_writes_the_original_bytes(tmp_path):
    stem = str(tmp_path / "media" / "show" / "ep01")
    store.put(stem, "words", BIG)
    result = store.export_tree(str(tmp_path / "media"), apply=True)
    assert result["exported"] == 1
    with open(stem + store.suffix_for_kind("words"), encoding="utf-8") as f:
        assert f.read() == BIG


def test_compact_converts_old_rows_and_is_a_dry_run_by_default():
    path = store.store_path()
    _legacy_store(path, [("/m/show/ep01", "words", BIG.encode()), ("/m/show/ep01", "stages", b"{}")])

    dry = store.compact()
    assert dry["changed"] == 1 and not dry["applied"]
    assert _raw_rows(path)[("/m/show/ep01", "words")] == BIG.encode()

    done = store.compact(apply=True, vacuum=True)
    assert done["changed"] == 1 and done["failed"] == 0
    assert done["stored_bytes_after"] < done["stored_bytes_before"]
    rows = _raw_rows(path)
    assert rows[("/m/show/ep01", "words")].startswith(store.MAGIC)
    assert rows[("/m/show/ep01", "stages")] == b"{}"
    assert store.get_text("/m/show/ep01", "words") == BIG
    assert store.compact(apply=True)["changed"] == 0, "a second run has nothing left to do"


def test_expand_returns_every_row_to_plain_and_marks_format_1():
    store.put("/m/show/ep01", "words", BIG)
    result = store.expand(apply=True)
    assert result["changed"] == 1
    assert _raw_rows(store.store_path())[("/m/show/ep01", "words")] == BIG.encode()
    assert _user_version(store.store_path()) == 1


def test_compact_does_not_overwrite_a_row_changed_by_another_writer(monkeypatch):
    path = store.store_path()
    _legacy_store(path, [("/m/show/ep01", "words", BIG.encode())])
    store.get("/m/show/ep01", "words")  # connect (and upgrade) first
    newer = json.dumps({"words": [], "pad": "y" * 3000})
    real_pack = store._pack

    def pack_then_race(raw):
        packed = real_pack(raw)
        if raw == BIG.encode():  # a writer lands between compact's read and its update
            other = sqlite3.connect(path)
            other.execute("UPDATE artifacts SET payload=? WHERE kind='words'", (newer.encode(),))
            other.commit()
            other.close()
        return packed

    monkeypatch.setattr(store, "_pack", pack_then_race)
    result = store.compact(apply=True)
    assert result["changed"] == 0
    assert store.get_text("/m/show/ep01", "words") == newer


def test_cli_version_and_compact(capsys):
    path = store.store_path()
    _legacy_store(path, [("/m/show/ep01", "words", BIG.encode())])
    assert store.main(["--store", path, "version"]) == 0
    assert f"store format {store.FORMAT_VERSION}" in capsys.readouterr().out
    assert store.main(["--store", path, "compact"]) == 0
    assert "dry run" in capsys.readouterr().out
    assert store.main(["--store", path, "compact", "--apply", "--vacuum"]) == 0
    assert _raw_rows(path)[("/m/show/ep01", "words")].startswith(store.MAGIC)
