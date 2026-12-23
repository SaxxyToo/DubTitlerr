#!/usr/bin/env python3
"""Daily snapshots of the config folder, made by the container itself (#560).

    python3 -m dubtitlerr.core.config_backup boot      before anything else at container start
    python3 -m dubtitlerr.core.config_backup due       hourly: makes one when the newest is a day old
    python3 -m dubtitlerr.core.config_backup now
    python3 -m dubtitlerr.core.config_backup list
    python3 -m dubtitlerr.core.config_backup restore NAME      with the app stopped

Losing ``artifacts.db`` costs a transcription of the whole library and every review decision. Each snapshot is
``$CONFIG_DIR/backups/<UTC time>/``: the store through SQLite's own backup, checked, and every other file a
person or the app cannot simply make again. The newest KEEP stay.

* **A failed snapshot removes nothing.** Old ones go only after a new one is complete and checked.
* **Before an update.** ``boot`` makes one when the newest was made by another version, before the new version
  changes any file.
* **Nothing changed, nothing made**, so an idle month does not push out the last useful snapshots.
* They hold the keys and accounts too, so only root can read them.
* They are on the same disk. They help against a damaged file, a bad update or a mistake, not a dead disk.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import fcntl
import fnmatch
import json
import os
import re
import shutil
import sqlite3
import sys
import time

import dubtitlerr
from dubtitlerr.core import artifact_store, builtin_asr
from dubtitlerr.core.atomic_file import atomic_write_bytes

KEEP = 7
EVERY = 23.5 * 3600  # a little under a day, so an hourly check does not drift later every day
SPARE = 200 * 1024 * 1024  # free space to leave
FOLDER, STORE, INFO, STATUS = "backups", "artifacts.db", "backup.json", "status.json"
NAME = re.compile(r"\d{8}T\d{6}Z")
# Made again by the app, or true only for the process that wrote it.
SKIP = (
    FOLDER,
    builtin_asr.FOLDER,
    "wiki_cache",
    "heartbeat.json",
    "effective.env",
    "merge-effective.env",
    "*.lock",
    "*.tmp",
    f"{STORE}*",
)
NETWORK = re.compile(r"nfs|cifs|smb|sshfs|rclone|9p|glusterfs|ceph")


class BackupError(Exception):
    """A snapshot or a restore that could not be done, in words for the log."""


def _log(message):
    print(f"backup: {message}", flush=True)


def config_dir() -> str:
    return os.path.abspath(artifact_store.config_dir())


def _root() -> str:
    return os.path.join(config_dir(), FOLDER)


def names() -> list[str]:
    """The complete snapshots, oldest first."""
    with contextlib.suppress(OSError):
        return sorted(n for n in os.listdir(_root()) if NAME.fullmatch(n) and os.path.isfile(os.path.join(_root(), n, INFO)))
    return []


def _info(name) -> dict:
    try:
        with open(os.path.join(_root(), name, INFO), encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _sources() -> list[tuple[str, str]]:
    """(file, its path inside a snapshot) for everything but the store. Links are never followed."""
    roots = [(config_dir(), "")]
    for key, sub in (("GLOSSARY_DIR", "glossaries"), ("DECISIONS_DIR", "decisions")):
        folder = os.path.abspath(os.environ.get(key) or os.path.join(config_dir(), sub))
        if not (folder + os.sep).startswith(config_dir() + os.sep):
            roots.append((folder, sub))
    # The store may be kept in a folder of its own. It is copied by SQLite, never as a file.
    store = {os.path.realpath(artifact_store.store_path()) + end for end in ("", "-wal", "-shm")}
    out = []
    for root, prefix in roots:
        for folder, subs, files in os.walk(root):
            top = folder == root and not prefix
            subs[:] = [s for s in subs if not os.path.islink(os.path.join(folder, s)) and not (top and _skipped(s))]
            for name in files:
                path = os.path.join(folder, name)
                if (
                    os.path.isfile(path)
                    and not os.path.islink(path)
                    and not (top and _skipped(name))
                    and not name.endswith(".lock")
                    and os.path.realpath(path) not in store
                ):
                    out.append((path, os.path.normpath(os.path.join(prefix, os.path.relpath(path, root)))))
    return out


def _skipped(name) -> bool:
    return any(fnmatch.fnmatch(name, pattern) for pattern in SKIP)


def _store_files() -> list[str]:
    store = artifact_store.store_path()
    return [p for p in (store, store + "-wal") if os.path.exists(p)]


def _size(paths) -> int:
    total = 0
    for path in paths:
        with contextlib.suppress(OSError):
            total += os.path.getsize(path)
    return total


def _newest_change(files) -> float:
    newest = 0.0
    for path in files:
        with contextlib.suppress(OSError):
            newest = max(newest, os.path.getmtime(path))
    return newest


def _copy_store(dest) -> None:
    """A consistent, checked, single-file copy, valid while the app is writing."""
    os.close(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    src = sqlite3.connect(artifact_store.store_path(), timeout=30)
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
            out.execute("PRAGMA journal_mode=DELETE")  # one file: no -wal beside it to lose or mix up
            found = out.execute("PRAGMA quick_check").fetchone()[0]
        finally:
            out.close()
    finally:
        src.close()
    if found != "ok":
        raise BackupError(f"the store is damaged ({str(found).splitlines()[0][:80]})")


def _copy_file(path, dest) -> None:
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    shutil.copy2(path, dest, follow_symlinks=False)


@contextlib.contextmanager
def _only_one():
    os.makedirs(_root(), mode=0o700, exist_ok=True)
    os.chmod(_root(), 0o700)
    with open(os.path.join(_root(), ".lock"), "a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BackupError("another backup is running") from None
        yield


def make(reason: str, prune: bool = True, raw_store: bool = False) -> str:
    """Make one snapshot and return its name. Raises BackupError, and then nothing old was removed.

    ``raw_store`` copies the store's files as they are: a damaged one is still worth setting aside before a restore."""
    with _only_one():
        for left in os.listdir(_root()):
            if left.startswith("partial-"):  # an earlier run was stopped half way
                shutil.rmtree(os.path.join(_root(), left), ignore_errors=True)
        files, store = _sources(), _store_files()
        need, free = _size([p for p, _ in files] + store), shutil.disk_usage(_root()).free
        if need + SPARE > free:
            raise BackupError(f"not enough free space: needs {(need + SPARE) // 2**20} MB, {free // 2**20} MB free")
        at = time.time()
        name = datetime.datetime.fromtimestamp(at, datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
        partial, final = os.path.join(_root(), "partial-" + name), os.path.join(_root(), name)
        if os.path.exists(final):
            raise BackupError("one was made this very second")
        try:
            os.mkdir(partial, 0o700)
            if store and raw_store:
                for path in store:
                    _copy_file(path, os.path.join(partial, STORE + path[len(artifact_store.store_path()) :]))
            elif store:
                _copy_store(os.path.join(partial, STORE))
            for path, inside in files:
                with contextlib.suppress(FileNotFoundError):  # replaced or removed meanwhile
                    _copy_file(path, os.path.join(partial, inside))
            info = {"at": at, "version": dubtitlerr.__version__, "reason": reason}
            atomic_write_bytes(os.path.join(partial, INFO), json.dumps(info).encode(), mode=0o600, fsync=True)
            os.rename(partial, final)
        except (OSError, sqlite3.Error) as e:
            raise BackupError(f"could not be written ({type(e).__name__}: {e})") from e
        finally:
            shutil.rmtree(partial, ignore_errors=True)
        if prune:
            for old in names()[:-KEEP]:
                shutil.rmtree(os.path.join(_root(), old), ignore_errors=True)
        return name


def _reason(when) -> str:
    """Why a snapshot is due now, or ""."""
    files = [p for p, _ in _sources()] + _store_files()
    if not files:
        return ""  # a new install
    have = names()
    if not have:
        return "first"
    last = _info(have[-1])
    if when == "boot":
        return "update" if last.get("version") != dubtitlerr.__version__ else ""
    made = float(last.get("at") or 0)
    if time.time() - max(made, _last_try()) < EVERY or _newest_change(files) <= made:
        return ""
    return "daily"


def _last_try() -> float:
    """When the daily backup last tried. One asked for by hand that failed must not put the daily one off."""
    try:
        with open(os.path.join(_root(), STATUS), encoding="utf-8") as f:
            doc = json.load(f)
            return 0.0 if doc.get("asked") else float(doc["at"])
    except (OSError, ValueError, KeyError, TypeError):
        return 0.0


def run(when) -> bool:
    """``boot``, ``due`` or ``now``: make one if it is time. False when it was due and failed. The result is kept in
    ``status.json``, and a failure is sent as a notification, once a day at most."""
    try:
        reason = "asked" if when == "now" else _reason(when)
        if not reason:
            return True
        name = make(reason)
        status = {"at": time.time(), "ok": True, "name": name}
        _log(f"made {name} ({reason}); {len(names())} kept")
    except (BackupError, OSError, sqlite3.Error) as e:
        status = {"at": time.time(), "ok": False, "error": str(e)}
        _log(f"FAILED: {e}. Older backups are kept")
        from dubtitlerr.core import notify

        notify.emit("pass.failed", f"The config backup failed: {e}", loop="backup", detail={"stage": "backup"})
    with contextlib.suppress(OSError):
        atomic_write_bytes(os.path.join(_root(), STATUS), json.dumps({**status, "asked": when == "now"}).encode(), mode=0o600)
    return status["ok"]


def state() -> dict:
    """What the page shows: the snapshots, newest first, and how the last attempt went. No paths."""
    made = []
    for name in reversed(names()):
        info = _info(name)
        size = _size(os.path.join(d, f) for d, _subs, files in os.walk(os.path.join(_root(), name)) for f in files)
        made.append(
            {"name": name, "at": info.get("at"), "version": info.get("version"), "reason": info.get("reason"), "size": size}
        )
    error = ""
    with contextlib.suppress(OSError, ValueError, AttributeError):
        with open(os.path.join(_root(), STATUS), encoding="utf-8") as f:
            error = str(json.load(f).get("error") or "")
    return {"backups": made, "keep": KEEP, "last_error": error}


def handle_now(_body=None) -> tuple:
    """POST /api/system/backup: make one now. 200 with the new state, or 500 with the reason it failed."""
    ok = run("now")
    doc = state()
    return (200, doc) if ok else (500, {"error": doc["last_error"] or "the backup failed", **doc})


def network_filesystem(path, mounts="/proc/self/mounts") -> str:
    """The type of the network filesystem ``path`` is on, or ""."""
    best, path = ("", ""), os.path.realpath(path)
    with contextlib.suppress(OSError), open(mounts, encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) < 3:
                continue
            at = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), parts[1])
            if (path + "/").startswith(at.rstrip("/") + "/") and len(at) >= len(best[0]):
                best = (at, parts[2])
    return best[1] if NETWORK.search(best[1]) else ""


def restore(name) -> str:
    """Put the files of snapshot ``name`` back; returns the name of the one made of what they replaced.

    Files made since stay. Refused while the app runs, by the same lock that keeps two containers off one folder."""
    if name not in names():
        raise BackupError(f"there is no backup called {name}")
    with open(os.path.join(config_dir(), "worker.lock"), "a") as worker:
        try:
            fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise BackupError("the app is running. Stop the container first") from None
        aside = make("before a restore", prune=False, raw_store=True)
        source, store = os.path.join(_root(), name), artifact_store.store_path()
        where = {"glossaries": os.environ.get("GLOSSARY_DIR"), "decisions": os.environ.get("DECISIONS_DIR")}
        for folder, _subs, files in os.walk(source):
            for file in files:
                path = os.path.join(folder, file)
                inside = os.path.relpath(path, source)
                if inside == INFO or inside.startswith(STORE):
                    continue
                top, _, rest = inside.partition(os.sep)
                dest = os.path.join(where[top], rest) if rest and where.get(top) else os.path.join(config_dir(), inside)
                _put_back(path, dest)
        if os.path.exists(os.path.join(source, STORE)):
            for side in ("-wal", "-shm"):  # they belong to the store being replaced and would damage this one
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(store + side)
            _put_back(os.path.join(source, STORE), store)
            if os.path.exists(os.path.join(source, STORE + "-wal")):
                _put_back(os.path.join(source, STORE + "-wal"), store + "-wal")
        return aside


def _put_back(path, dest) -> None:
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    temp = dest + ".restore.tmp"
    shutil.copy2(path, temp)
    st = os.stat(path)
    with contextlib.suppress(PermissionError):
        os.chown(temp, st.st_uid, st.st_gid)
    os.replace(temp, dest)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Snapshots of the config folder.")
    sub = ap.add_subparsers(dest="action", required=True)
    for action in ("boot", "due", "now", "list"):
        sub.add_parser(action)
    sub.add_parser("restore").add_argument("name")
    a = ap.parse_args(argv)
    if a.action == "list":
        for name in names():
            info = _info(name)
            print(f"{name}  version {info.get('version', '?')}  {info.get('reason', '')}")
        return 0
    if a.action == "restore":
        try:
            aside = restore(a.name)
        except (BackupError, OSError, sqlite3.Error) as e:
            _log(f"not restored: {e}")
            return 1
        _log(f"restored {a.name}. What it replaced is in {aside}")
        return 0
    if a.action == "boot":
        kind = network_filesystem(config_dir())
        if kind:
            _log(
                f"WARNING: the config folder is on a network share ({kind}). The database can be damaged there; use a local disk"
            )
    return 0 if run(a.action) else 1


if __name__ == "__main__":
    sys.exit(main())
