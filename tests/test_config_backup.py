"""#560: the container's own snapshots of the config folder, and putting one back."""

import collections
import contextlib
import fcntl
import json
import os
import shutil
import sqlite3
import time

import pytest

from dubtitlerr.core import artifact_store, notify
from dubtitlerr.core import config_backup as cb


@pytest.fixture
def config(tmp_path, monkeypatch):
    d = tmp_path / "config"
    d.mkdir()
    for key in ("ARTIFACT_STORE", "GLOSSARY_DIR", "DECISIONS_DIR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CONFIG_DIR", str(d))
    artifact_store.reset_connections()
    artifact_store.put("/m/ep1", "words", "one")
    (d / "secrets.json").write_text('{"k": "v"}')
    os.chmod(d / "secrets.json", 0o600)
    (d / "glossaries" / "drafts").mkdir(parents=True)
    (d / "glossaries" / "drafts" / "Show.json").write_text('{"approved": true}')
    yield d
    artifact_store.reset_connections()


@pytest.fixture
def clock(monkeypatch):
    now = [time.time()]
    monkeypatch.setattr(cb.time, "time", lambda: now[0])
    return now


def _rows(path):
    with contextlib.closing(sqlite3.connect(path)) as db:
        return {r[0] for r in db.execute("SELECT stem FROM artifacts")}


def test_a_snapshot_is_complete_private_and_leaves_out_what_is_made_again(config):
    (config / "wiki_cache").mkdir()
    (config / "wiki_cache" / "big.json").write_text("x")
    (config / "heartbeat.json").write_text("{}")
    (config / "worker.lock").write_text("")
    (config / "link").symlink_to("/etc/hostname")
    snap = config / "backups" / cb.make("test")
    files = {str(p.relative_to(snap)) for p in snap.rglob("*") if p.is_file()}
    assert files == {"artifacts.db", "backup.json", "secrets.json", "glossaries/drafts/Show.json"}
    assert _rows(snap / "artifacts.db") == {"/m/ep1"}  # still in the live store's -wal when it was copied
    assert {(snap / name).stat().st_mode & 0o777 for name in ("secrets.json", "artifacts.db")} == {0o600}
    assert (config / "backups").stat().st_mode & 0o777 == snap.stat().st_mode & 0o777 == 0o700


def test_one_a_day_and_none_while_nothing_changes(config, clock):
    assert cb.run("due") and len(cb.names()) == 1
    assert cb.run("due") and len(cb.names()) == 1
    clock[0] += 25 * 3600
    assert cb.run("due") and len(cb.names()) == 1  # a day later, nothing changed
    (config / "settings.json").write_text("{}")
    os.utime(config / "settings.json", (clock[0], clock[0]))
    assert cb.run("due") and len(cb.names()) == 2


def test_an_update_is_backed_up_at_its_first_start_only(config, clock, monkeypatch):
    cb.run("now")
    clock[0] += 60
    assert cb.run("boot") and len(cb.names()) == 1
    monkeypatch.setattr(cb.dubtitlerr, "__version__", "99.0.0")
    assert cb.run("boot") and cb.run("boot")
    assert [cb._info(n)["reason"] for n in cb.names()] == ["asked", "update"]


def test_a_new_install_has_nothing_to_back_up(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("ARTIFACT_STORE", raising=False)
    assert cb.run("boot") and cb.names() == []


def test_the_newest_seven_stay(config, clock):
    for _ in range(cb.KEEP + 2):
        clock[0] += 60
        cb.make("test")
    assert len(cb.names()) == cb.KEEP


def test_a_damaged_store_fails_the_backup_removes_nothing_and_is_told_once(config, clock, monkeypatch):
    for i in range(600):
        artifact_store.put(f"/m/{i}", "words", os.urandom(300).hex())
    for _ in range(cb.KEEP):
        clock[0] += 60
        cb.make("good")
    artifact_store.reset_connections()
    with open(config / "artifacts.db", "r+b") as f:
        f.seek(4096 * 5)
        f.write(b"\xff" * 4096)
    told = []
    monkeypatch.setattr(notify, "emit", lambda *a, **k: told.append(a))
    clock[0] += 25 * 3600
    os.utime(config / "secrets.json", (clock[0], clock[0]))
    before = cb.names()
    assert cb.run("due") is False
    assert cb.run("due") is True  # not every hour
    assert cb.names() == before and len(told) == 1
    assert json.loads((config / "backups" / "status.json").read_text())["ok"] is False
    assert not [n for n in os.listdir(config / "backups") if n.startswith("partial-")]


def test_a_full_disk_is_said_and_nothing_is_written(config, monkeypatch):
    usage = collections.namedtuple("usage", "total used free")
    monkeypatch.setattr(cb.shutil, "disk_usage", lambda _p: usage(1, 1, cb.SPARE))
    with pytest.raises(cb.BackupError, match="not enough free space"):
        cb.make("test")
    assert cb.names() == []


def test_a_half_made_snapshot_is_never_listed_and_is_cleared(config):
    half = config / "backups" / "partial-20200101T000000Z"
    half.mkdir(parents=True)
    (config / "backups" / "20200102T000000Z").mkdir()  # no backup.json: not a complete one
    assert cb.names() == []
    cb.make("test")
    assert not half.exists()


def test_restore_puts_everything_back_and_can_be_undone(config, clock):
    name = cb.make("good")
    artifact_store.put("/m/ep2", "words", "two")
    (config / "secrets.json").write_text("broken")
    (config / "glossaries" / "drafts" / "Show.json").write_text("{}")
    (config / "later.json").write_text("made since")
    # The app was killed: its side files are still there, and hold ep2.
    shutil.copy(config / "artifacts.db-wal", config / "keep-wal")
    artifact_store.reset_connections()
    os.replace(config / "keep-wal", config / "artifacts.db-wal")
    clock[0] += 60
    aside = cb.restore(name)
    assert _rows(config / "artifacts.db") == {"/m/ep1"}
    assert json.loads((config / "secrets.json").read_text()) == {"k": "v"}
    assert (config / "secrets.json").stat().st_mode & 0o777 == 0o600
    assert "approved" in (config / "glossaries" / "drafts" / "Show.json").read_text()
    assert (config / "later.json").exists()
    clock[0] += 60
    cb.restore(aside)
    assert (config / "secrets.json").read_text() == "broken"


def test_a_damaged_store_can_be_replaced(config, clock):
    name = cb.make("good")
    artifact_store.reset_connections()
    (config / "artifacts.db").write_bytes(b"not a database at all" * 500)
    clock[0] += 60
    cb.restore(name)
    assert _rows(config / "artifacts.db") == {"/m/ep1"}


def test_restore_is_refused_while_the_app_runs_or_for_an_unknown_name(config, capsys):
    name = cb.make("good")
    with open(config / "worker.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert cb.main(["restore", name]) == 1
    assert "Stop the container first" in capsys.readouterr().out
    assert cb.main(["restore", "../../etc"]) == 1
    assert len(cb.names()) == 1


def test_folders_kept_elsewhere_are_included_and_restored_there(config, tmp_path, monkeypatch, clock):
    other = tmp_path / "names"
    other.mkdir()
    (other / "Show.json").write_text("good")
    monkeypatch.setenv("GLOSSARY_DIR", str(other))
    name = cb.make("test")
    (other / "Show.json").write_text("bad")
    clock[0] += 60
    cb.restore(name)
    assert (other / "Show.json").read_text() == "good"


def test_a_config_folder_on_a_network_share_is_recognised(tmp_path):
    mounts = tmp_path / "mounts"
    mounts.write_text(
        "/dev/sda1 / ext4 rw 0 0\nnas:/x /mnt/my\\040nas nfs4 rw 0 0\n/dev/sdb /mnt/my\\040nas/local btrfs rw 0 0\n"
    )
    assert cb.network_filesystem("/mnt/my nas/config", str(mounts)) == "nfs4"
    assert cb.network_filesystem("/mnt/my nas/local/config", str(mounts)) == ""
    assert cb.network_filesystem("/mnt/my nas2", str(mounts)) == ""


def test_the_page_can_list_and_make_one_as_an_admin_only(config, monkeypatch):
    from dubtitlerr.review import review_auth
    from dubtitlerr.review import review_server as rs

    for key in (("GET", "/api/system/backups"), ("POST", "/api/system/backup")):
        assert review_auth.ROUTE_ROLES[key] == "admin"
    assert rs.ADMIN_ROUTES[("GET", "/api/system/backups")]({}) == (200, {"backups": [], "keep": cb.KEEP, "last_error": ""})
    status, doc = rs.ADMIN_ROUTES[("POST", "/api/system/backup")]({})
    assert status == 200 and [b["reason"] for b in doc["backups"]] == ["asked"] and doc["backups"][0]["size"] > 0
    assert str(config) not in json.dumps(doc)

    monkeypatch.setattr(cb, "make", lambda *_a, **_k: (_ for _ in ()).throw(cb.BackupError("no room")))
    status, doc = rs.ADMIN_ROUTES[("POST", "/api/system/backup")]({})
    assert status == 500 and doc["error"] == "no room" and len(doc["backups"]) == 1
    assert cb.state()["last_error"] == "no room"


def test_a_store_in_its_own_folder_is_copied_once_and_never_as_a_file(config, monkeypatch):
    artifact_store.reset_connections()
    monkeypatch.setenv("ARTIFACT_STORE", str(config / "db" / "mine.db"))
    artifact_store.put("/m/ep9", "words", "nine")
    snap = config / "backups" / cb.make("test")
    assert _rows(snap / "artifacts.db") == {"/m/ep9"}
    assert not [p.name for p in snap.rglob("mine.db*")]


def test_a_failed_backup_by_hand_does_not_put_the_daily_one_off(config, clock, monkeypatch):
    monkeypatch.setattr(notify, "emit", lambda *_a, **_k: None)
    cb.run("now")
    clock[0] += 25 * 3600
    os.utime(config / "secrets.json", (clock[0], clock[0]))
    with monkeypatch.context() as m:
        m.setattr(cb, "make", lambda *_a, **_k: (_ for _ in ()).throw(cb.BackupError("no room")))
        assert cb.run("now") is False
    assert cb.run("due") and len(cb.names()) == 2


def test_a_link_to_a_network_share_is_recognised(tmp_path):
    share = tmp_path / "share"
    share.mkdir()
    (tmp_path / "config").symlink_to(share)
    mounts = tmp_path / "mounts"
    mounts.write_text(f"/dev/sda1 / ext4 rw\nnas:/x {share} nfs4 rw\n")
    assert cb.network_filesystem(str(tmp_path / "config"), str(mounts)) == "nfs4"
