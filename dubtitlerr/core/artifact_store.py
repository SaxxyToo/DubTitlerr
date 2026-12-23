#!/usr/bin/env python3
"""The central store for per-episode INTERNAL artifacts (P39).

The media tree is a delivery surface: players and users read it, and on this install it is
NFS-backed, so every extra entry costs scan, sweep and backup metadata traffic. The pipeline
used to keep 11-13 ``.dubtitles.*`` sidecars per episode beside the media -- stage records,
the transcript, qc counters, repair audits, unresolved-queue evidence. Measured 2026-11-22:
~8,477 files across ~700 episodes, 316 MB, for ~700 episodes of actual content.

This module moves those artifacts into ONE SQLite file in the config volume
(``$CONFIG_DIR/artifacts.db``), keyed by episode stem and artifact kind. One file, no
service, already inside the backed-up config volume.

What stays on the media tree, deliberately:

  * the media itself;
  * the delivered subtitles (``.eng.dubtitles.ass`` / ``.eng.dubtitles.srt``, and whatever
    name ``SIDECAR_SUFFIX`` gives them) -- Jellyfin and users read those;
  * nothing else. Not even the ``.dubtitles.done`` idempotency stamp: the store owns it
    (``common.write_stamp``/``read_stamp``), and its recorded size+mtime still answers
    "does this stamp describe this file?".

Large payloads are stored zlib-compressed (format version 2, below); every reader and writer
in this module packs and unpacks transparently, so callers still see the original bytes.

Stdlib only (sqlite3, zlib), on purpose: the shell loops' CLIs import pipeline helpers from a
minimal app directory with no pysubs2, and this module is on that path. Do not add a
``common`` import here.

Layout::

    artifacts(stem TEXT, kind TEXT, payload BLOB, meta TEXT, updated_at REAL,
              PRIMARY KEY (stem, kind))

``stem`` is the episode path without its extension (exactly what callers already pass to
``common.out_for``). ``meta`` is JSON for facts a reader needs without parsing the payload
(the done stamp's ``size``/``mtime`` live in the payload verbatim; ``meta`` also records the
source mtime and byte count for the migration).

CLI::

    python3 -m dubtitlerr.core.artifact_store sweep  ROOT [--apply]
    python3 -m dubtitlerr.core.artifact_store import ROOT [--apply]
    python3 -m dubtitlerr.core.artifact_store export [ROOT] [--apply]
    python3 -m dubtitlerr.core.artifact_store census ROOT
    python3 -m dubtitlerr.core.artifact_store stems  --kind K [--root R]
    python3 -m dubtitlerr.core.artifact_store has    --stem S --kind K
    python3 -m dubtitlerr.core.artifact_store get    --stem S --kind K
    python3 -m dubtitlerr.core.artifact_store put    --stem S --kind K  (payload on stdin)
    python3 -m dubtitlerr.core.artifact_store compact [--apply] [--vacuum]
    python3 -m dubtitlerr.core.artifact_store expand  [--apply] [--vacuum]
    python3 -m dubtitlerr.core.artifact_store version

On-disk format versions (``PRAGMA user_version``)::

    0  a store created before versioning: read as version 1
    1  the P39 table above, every payload stored as-is
    2  payloads of COMPRESS_MIN bytes or more may be stored zlib-compressed behind MAGIC

``_connect`` upgrades an older store in place (inside ``BEGIN IMMEDIATE``, so two processes
starting together cannot both run a step) and refuses a store newer than ``FORMAT_VERSION``
with :class:`StoreVersionError` instead of misreading it. Code from before versioning cannot
read compressed rows: run ``expand --apply`` before rolling back past version 2.

Every mutating subcommand is DRY RUN unless ``--apply`` is passed. Sweep and import are the
two destructive ones (they delete files from the media tree and, for import, take a copy
into the store first).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sqlite3
import sys
import threading
import time
import zlib

DB_FILENAME = "artifacts.db"
DB_MODE = 0o600
SCHEMA = """
CREATE TABLE IF NOT EXISTS artifacts (
    stem       TEXT NOT NULL,
    kind       TEXT NOT NULL,
    payload    BLOB NOT NULL,
    meta       TEXT NOT NULL DEFAULT '{}',
    updated_at REAL NOT NULL,
    PRIMARY KEY (stem, kind)
);
CREATE INDEX IF NOT EXISTS artifacts_kind ON artifacts (kind);
"""

FORMAT_VERSION = 2
# A stored payload that starts with MAGIC is zlib data. No artifact this store holds is
# text that starts with a NUL byte, and _pack wraps any payload that does, so the prefix is
# unambiguous.
MAGIC = b"\x00dtz\x01"
COMPRESS_MIN = 1024  # smaller payloads (stamps, markers) stay readable with the sqlite3 CLI
COMPRESS_LEVEL = 6


class StoreVersionError(RuntimeError):
    """The store was written by a newer format than this code understands."""


def _pack(raw: bytes) -> bytes:
    """The bytes to store for ``raw``: compressed when that saves at least a tenth."""
    if len(raw) >= COMPRESS_MIN or raw.startswith(b"\x00"):
        packed = MAGIC + zlib.compress(raw, COMPRESS_LEVEL)
        if raw.startswith(b"\x00") or len(packed) <= len(raw) * 0.9:
            return packed
    return raw


def decode_payload(stored) -> bytes:
    """The original bytes of one stored payload. Raises ValueError for damaged zlib data.

    Public for tools that read a copy of the store with their own SQL (tools/gold); a row
    from a version-1 store passes through unchanged.
    """
    blob = bytes(stored)
    if not blob.startswith(MAGIC):
        return blob
    try:
        return zlib.decompress(blob[len(MAGIC) :])
    except zlib.error as e:
        raise ValueError(f"damaged compressed payload: {e}") from e


def _store_version(conn: sqlite3.Connection) -> int:
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


# Format upgrades, keyed by the version they produce. Each runs inside the caller's
# BEGIN IMMEDIATE transaction and must not commit. 1 -> 2 changes no rows: compressed
# payloads only appear once code that can read them is writing.
MIGRATIONS = {
    2: lambda conn: None,
}


def _upgrade(conn: sqlite3.Connection, path: str) -> None:
    """Bring ``conn``'s store to FORMAT_VERSION, or refuse a newer one."""
    if _store_version(conn) == FORMAT_VERSION:
        return
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = _store_version(conn)  # re-read under the write lock: another process may have upgraded
        if version > FORMAT_VERSION:
            raise StoreVersionError(
                f"{path} is store format {version}; this code reads up to {FORMAT_VERSION}. Run the newer version, "
                "or run its `artifact_store expand --apply` before rolling back."
            )
        version = max(version, 1)
        while version < FORMAT_VERSION:
            version += 1
            MIGRATIONS[version](conn)
        conn.execute(f"PRAGMA user_version = {FORMAT_VERSION}")
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# kind -> filename suffix. Longest suffix wins on import (``.unresolved.counters.json``
# before ``.unresolved.jsonl`` is irrelevant -- different tails -- but ``repair-summary.json``
# vs ``repair.csv`` and the ``.jsonl`` family all need exact matching, not startswith).
KIND_SUFFIXES = {
    "done": ".dubtitles.done",
    "stages": ".dubtitles.stages.json",
    "words": ".dubtitles.words.json",
    "caption-words": ".dubtitles.caption-words.json",
    "text-source": ".dubtitles.text-source.json",
    "asr-conf": ".dubtitles.asr-conf.json",
    "cuts": ".dubtitles.cuts.json",
    "silence": ".dubtitles.silence.json",
    "qc": ".dubtitles.qc.json",
    "conf": ".dubtitles.conf.json",
    "text-build": ".dubtitles.text-build",
    "repair.csv": ".dubtitles.repair.csv",
    "repair-summary": ".dubtitles.repair-summary.json",
    "unresolved": ".dubtitles.unresolved.jsonl",
    "unresolved.counters": ".dubtitles.unresolved.counters.json",
    "unresolved.audit": ".dubtitles.unresolved.audit.jsonl",
    "gate-fix": ".dubtitles.gate-fix.json",
    "parked": ".dubtitles.parked.json",
    "restoration": ".dubtitles.restoration.json",
    "presentation": ".dubtitles.presentation.json",
    "dialogue-style": ".dubtitles.dialogue-style.json",
    "fail": ".dubtitles.fail",
    "crash": ".dubtitles.crash.json",
    "no-speech": ".dubtitles.no-speech",
    "mux.log": ".dubtitles.mux.log",
    "mux-recovery": ".dubtitles.mux-recovery",
}
SUFFIX_KINDS = {suffix: kind for kind, suffix in KIND_SUFFIXES.items()}

# Reports and the in-flight sidecar journal have no beside-media filename. Never
# export or prune the journal as a report. It can hold the only previous delivery.
STORE_ONLY_KINDS = (
    "quality",
    "quality.evidence",
    "sidecar-pending",
    "safe-fix",
    "picture-text",
    "speaker-turns",
    "episode-names",
)

# A parked artifact is the previous payload of a live kind, kept in the store under
# ``<kind>.parked`` while a rebuild is in flight. Parking exists for the reason the old
# ``<name>.stale`` rename did: a replacement that fails must leave the previous generation
# one step away from being served again. The live row is deleted so nothing reads the
# superseded payload while the rebuild runs, and unpark() restores it verbatim.
PARK_SUFFIX = ".parked"

# Artifact classes the sweep removes outright. ``stale``/``bak`` are parked copies from a
# superseded run (a replacement was written, or the operator moved them aside); ``mux.log``
# is a one-line post-mux note whose content mux's log already carries; ``mux-recovery`` is a
# marker a human resolves, and a resolved marker is junk. None of them is ever imported.
JUNK_KINDS = ("stale", "bak", "mux.log", "mux-recovery")

# Suffixes that belong beside media and must never be imported, swept or rekeyed.
DELIVERABLE_MARKERS = (
    ".eng.dubtitles.ass",
    ".eng.dubtitles.srt",
    ".dubtitles.ass",
    ".dubtitles.srt",
    ".eng.dubtitles.ass.work",  # the working copies (#429)
    ".eng.dubtitles.srt.work",
)

_LOCK = threading.Lock()
# One connection per (store path, thread): sqlite connections are thread-affine, and the
# review server answers requests on a thread pool while the pipeline writes from its own
# process. Sharing one handle across threads raises ProgrammingError; a per-thread handle
# keeps every caller on the same store without a global write lock.
_CONNS: dict[tuple[str, int], sqlite3.Connection] = {}


def config_dir(environ=None) -> str:
    environ = os.environ if environ is None else environ
    return environ.get("CONFIG_DIR") or "/config"


def store_path(environ=None) -> str:
    """Where the store lives: ``$ARTIFACT_STORE``, else ``$CONFIG_DIR/artifacts.db``."""
    environ = os.environ if environ is None else environ
    explicit = (environ.get("ARTIFACT_STORE") or "").strip()
    if explicit:
        return explicit
    return os.path.join(config_dir(environ), DB_FILENAME)


def _norm(stem: str) -> str:
    """One canonical key shape for reads and writes: absolute, normalized, no trailing /."""
    return os.path.normpath(os.path.abspath(stem))


def _root_clause(base: str) -> tuple[str, list[str]]:
    """Exact subtree test for one normalized root: the stem itself, or anything under it.

    Not ``LIKE base || '/%'``: SQLite treats ``_`` and ``%`` in the pattern as wildcards and
    matches LIKE case-insensitively for ASCII, so a root holding an underscore also selected a
    sibling folder (``/lib/Show_1`` matched ``/lib/ShowX1``) and ``/lib/show`` matched
    ``/lib/Show``. `substr` compares the prefix exactly, which is what a folder query means.
    """
    prefix = base + os.sep
    return "(stem=? OR substr(stem, 1, ?) = ?)", [base, len(prefix), prefix]


def _connect(path: str | None = None) -> sqlite3.Connection:
    path = path or store_path()
    key = (path, threading.get_ident())
    with _LOCK:
        conn = _CONNS.get(key)
        if conn is not None:
            return conn
        parent = os.path.dirname(path) or "."
        os.makedirs(parent, mode=0o700, exist_ok=True)
        with contextlib.suppress(FileExistsError):  # private from the start: SQLite gives -wal and -shm this file's mode
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, DB_MODE))
        conn = sqlite3.connect(path, timeout=30.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=30000")
        conn.executescript(SCHEMA)
        conn.commit()
        try:
            _upgrade(conn, path)
        except Exception:
            conn.close()
            raise
        _CONNS[key] = conn
        return conn


def reset_connections() -> None:
    """Close cached connections (tests switch ``ARTIFACT_STORE`` between cases)."""
    with _LOCK:
        for conn in _CONNS.values():
            try:
                conn.close()
            except Exception:  # noqa: BLE001, S110
                pass
        _CONNS.clear()


def _encode(data) -> bytes:
    if isinstance(data, bytes):
        return data
    if isinstance(data, bytearray):
        return bytes(data)
    if isinstance(data, str):
        return data.encode("utf-8")
    raise TypeError(f"artifact payload must be str or bytes, not {type(data).__name__}")


def _decode_text(raw: bytes):
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


# --- writes -----------------------------------------------------------------------


def _base_kind(kind: str):
    """The live kind behind ``kind``, or None.

    Accepts every kind in ``KIND_SUFFIXES`` and its ``<kind>.parked`` form. Parked kinds are
    store-only: they have no filename suffix, so import/export/sweep never see them.
    """
    if kind in KIND_SUFFIXES or kind in STORE_ONLY_KINDS:
        return kind
    if kind.endswith(PARK_SUFFIX):
        base = kind[: -len(PARK_SUFFIX)]
        if base in KIND_SUFFIXES:
            return base
    return None


def _require_kind(kind: str) -> None:
    if _base_kind(kind) is None:
        raise ValueError(f"unknown artifact kind {kind!r}")


def parked_kind(kind: str) -> str:
    """The store kind holding ``kind``'s parked payload."""
    _require_kind(kind)
    return kind + PARK_SUFFIX


def put(stem: str, kind: str, data, meta: dict | None = None, path: str | None = None) -> None:
    """Insert or replace one artifact. ``meta`` keys are MERGED into the stored document, so
    a writer can refresh payload and provenance without dropping what import recorded."""
    _require_kind(kind)
    conn = _connect(path)
    key = _norm(stem)
    doc = dict(meta or {})
    try:
        conn.execute("BEGIN IMMEDIATE")  # one writer at a time: review server and pipeline both write
        if doc:
            row = conn.execute("SELECT meta FROM artifacts WHERE stem=? AND kind=?", (key, kind)).fetchone()
            if row:
                try:
                    previous = json.loads(row[0])
                except ValueError:
                    previous = {}
                if isinstance(previous, dict):
                    previous.update(doc)
                    doc = previous
        conn.execute(
            "INSERT INTO artifacts (stem, kind, payload, meta, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(stem, kind) DO UPDATE SET payload=excluded.payload, meta=excluded.meta, "
            "updated_at=excluded.updated_at",
            (key, kind, _pack(_encode(data)), json.dumps(doc, sort_keys=True), time.time()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def put_text(stem: str, kind: str, text: str, meta: dict | None = None, path: str | None = None) -> None:
    put(stem, kind, text, meta=meta, path=path)


def put_json(stem: str, kind: str, obj, meta: dict | None = None, path: str | None = None) -> None:
    put(stem, kind, json.dumps(obj), meta=meta, path=path)


def append_jsonl(stem: str, kind: str, obj, path: str | None = None) -> None:
    """Append one JSON line atomically (read-modify-write under the store's own transaction).

    The old on-disk log was one append; the store has no append, so the whole row is rewritten.
    That is fine at this size (P33 caps the queue at a few hundred lines) and keeps the
    ``items()`` contract -- one JSON object per line, torn tails impossible.
    """
    conn = _connect(path)
    key = _norm(stem)
    try:
        conn.execute("BEGIN IMMEDIATE")  # the read-modify-write must not interleave with another writer
        row = conn.execute("SELECT payload, meta FROM artifacts WHERE stem=? AND kind=?", (key, kind)).fetchone()
        body = decode_payload(row[0]) if row else b""
        try:
            meta = json.loads(row[1]) if row else {}
        except ValueError:
            meta = {}
        line = json.dumps(obj, ensure_ascii=False)
        new = body + (b"\n" if body and not body.endswith(b"\n") else b"") + line.encode("utf-8") + b"\n"
        conn.execute(
            "INSERT INTO artifacts (stem, kind, payload, meta, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(stem, kind) DO UPDATE SET payload=excluded.payload, meta=excluded.meta, "
            "updated_at=excluded.updated_at",
            (key, kind, _pack(new), json.dumps(meta, sort_keys=True), time.time()),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# Sentinel a ``update_json`` callback returns to say "nothing to change": the row is left
# exactly as it was (and a missing row is NOT created).
UNCHANGED = object()


def update_json(stem: str, kind: str, fn, path: str | None = None):
    """Read-modify-write one JSON artifact inside a single ``BEGIN IMMEDIATE`` transaction.

    ``fn(current)`` receives the parsed document (``None`` when the row is absent) and returns
    the new document, or :data:`UNCHANGED` to leave the row alone. Raising from ``fn`` -- or a
    payload that is not JSON -- rolls the transaction back and propagates, so a refusal leaves
    the stored record byte-identical. This is the writer-side twin of :func:`append_jsonl`:
    two processes writing different keys of the same document can no longer drop each other's
    keys the way a separate get_json + put_json pair does.
    """
    _require_kind(kind)
    conn = _connect(path)
    key = _norm(stem)
    try:
        conn.execute("BEGIN IMMEDIATE")  # the read-modify-write must not interleave with another writer
        row = conn.execute("SELECT payload, meta FROM artifacts WHERE stem=? AND kind=?", (key, kind)).fetchone()
        current = json.loads(decode_payload(row[0])) if row is not None else None
        new = fn(current)
        if new is UNCHANGED:
            conn.commit()
            return current
        if new is None:  # an empty document removes the row, as clear_stage always did
            conn.execute("DELETE FROM artifacts WHERE stem=? AND kind=?", (key, kind))
            conn.commit()
            return None
        meta = {}
        if row is not None:
            try:
                meta = json.loads(row[1])
            except ValueError:
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
        conn.execute(
            "INSERT INTO artifacts (stem, kind, payload, meta, updated_at) VALUES (?,?,?,?,?) "
            "ON CONFLICT(stem, kind) DO UPDATE SET payload=excluded.payload, meta=excluded.meta, "
            "updated_at=excluded.updated_at",
            (key, kind, _pack(_encode(json.dumps(new))), json.dumps(meta, sort_keys=True), time.time()),
        )
        conn.commit()
        return new
    except Exception:
        conn.rollback()
        raise


def write_jsonl(stem: str, kind: str, rows, path: str | None = None) -> None:
    """Replace one artifact with ``rows`` as JSONL: one object per line, in order.

    The whole-record rewrite pairs with :func:`append_jsonl` for the kinds whose payload is a
    line-oriented log (the unresolved queue and its audit). Empty ``rows`` stores an empty
    payload, exactly like the empty file the file-based writer left behind.
    """
    lines = [json.dumps(row, ensure_ascii=False) for row in rows or [] if isinstance(row, dict)]
    put_text(stem, kind, "".join(line + "\n" for line in lines), path=path)


def touch(stem: str, kind: str, when: float | None = None, path: str | None = None) -> bool:
    """Set one artifact's ``updated_at`` (its mtime for readers that ask for age).

    False when the row is absent. Used by the staleness tests and by any caller that must
    age a record without rewriting its payload.
    """
    conn = _connect(path)
    with conn:
        cur = conn.execute(
            "UPDATE artifacts SET updated_at=? WHERE stem=? AND kind=?",
            (time.time() if when is None else float(when), _norm(stem), kind),
        )
    return cur.rowcount > 0


def delete(stem: str, kind: str, path: str | None = None) -> bool:
    """Remove one artifact; False when it was not there."""
    conn = _connect(path)
    with conn:
        cur = conn.execute("DELETE FROM artifacts WHERE stem=? AND kind=?", (_norm(stem), kind))
    return cur.rowcount > 0


def delete_kind(kind: str, path: str | None = None) -> int:
    conn = _connect(path)
    with conn:
        cur = conn.execute("DELETE FROM artifacts WHERE kind=?", (kind,))
    return cur.rowcount


def park(stem: str, kind: str, path: str | None = None) -> bool:
    """Move the live payload of ``kind`` aside as ``<kind>.parked``. False when absent.

    This is the store form of the old ``<name>.stale`` rename: the live row goes away so no
    reader serves the superseded generation while a rebuild runs, and the payload survives
    one call away. A failed rebuild therefore still leaves the previous artifact recoverable
    with ``unpark`` (and, unlike a file rename, nothing lands beside the media).
    """
    raw = get(stem, kind, path=path)
    if raw is None:
        return False
    previous = meta(stem, kind, path=path)
    put(stem, parked_kind(kind), raw, meta={**previous, "parked_from": kind, "parked_at": time.time()}, path=path)
    delete(stem, kind, path=path)
    return True


def unpark(stem: str, kind: str, path: str | None = None) -> bool:
    """Restore ``<kind>.parked`` as the live ``kind``. False when nothing was parked."""
    raw = get(stem, parked_kind(kind), path=path)
    if raw is None:
        return False
    previous = meta(stem, parked_kind(kind), path=path)
    for key in ("parked_from", "parked_at"):
        previous.pop(key, None)
    put(stem, kind, raw, meta=previous, path=path)
    delete(stem, parked_kind(kind), path=path)
    return True


def has_parked(stem: str, kind: str, path: str | None = None) -> bool:
    return exists(stem, parked_kind(kind), path=path)


# --- reads ------------------------------------------------------------------------


def get(stem: str, kind: str, path: str | None = None) -> bytes | None:
    """The original payload bytes, or None when absent. Damaged compressed data raises ValueError."""
    conn = _connect(path)
    row = conn.execute("SELECT payload FROM artifacts WHERE stem=? AND kind=?", (_norm(stem), kind)).fetchone()
    return None if row is None else decode_payload(row[0])


def get_text(stem: str, kind: str, path: str | None = None) -> str | None:
    try:
        raw = get(stem, kind, path=path)
    except ValueError:
        return None
    return None if raw is None else _decode_text(raw)


def get_json(stem: str, kind: str, path: str | None = None):
    """Parsed payload or None. A corrupt payload reads as absent, never as an exception: this
    sits in the hot path of stage and review readers, which must fail open."""
    try:
        raw = get(stem, kind, path=path)
        return None if raw is None else json.loads(raw)
    except ValueError:
        return None


def get_json_strict(stem: str, kind: str, path: str | None = None):
    """Parsed payload, or None only when the row is ABSENT. A row that exists but holds bytes
    that are not JSON raises ValueError.

    ``get_json`` deliberately reads a corrupt payload as absent: its callers only ask whether a
    stage ran and must fail open. A read-modify-write WRITER cannot use that answer -- it would
    rewrite the row from an empty document and drop every sibling record -- so it needs
    "absent" and "unreadable" told apart.
    """
    raw = get(stem, kind, path=path)
    if raw is None:
        return None
    return json.loads(raw)


def read_jsonl(stem: str, kind: str, path: str | None = None) -> list:
    """Every well-formed object line, in order. A corrupt line is skipped, like the file
    reader it replaces -- a torn append costs the last entry, not the queue."""
    text = get_text(stem, kind, path=path)
    if not text:
        return []
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            out.append(entry)
    return out


def exists(stem: str, kind: str, path: str | None = None) -> bool:
    conn = _connect(path)
    row = conn.execute("SELECT 1 FROM artifacts WHERE stem=? AND kind=?", (_norm(stem), kind)).fetchone()
    return row is not None


def meta(stem: str, kind: str, path: str | None = None) -> dict:
    conn = _connect(path)
    row = conn.execute("SELECT meta FROM artifacts WHERE stem=? AND kind=?", (_norm(stem), kind)).fetchone()
    if not row:
        return {}
    try:
        doc = json.loads(row[0])
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def mtime(stem: str, kind: str, path: str | None = None) -> float | None:
    conn = _connect(path)
    row = conn.execute("SELECT updated_at FROM artifacts WHERE stem=? AND kind=?", (_norm(stem), kind)).fetchone()
    return None if row is None else float(row[0])


def kinds(stem: str, path: str | None = None) -> list:
    conn = _connect(path)
    rows = conn.execute("SELECT kind FROM artifacts WHERE stem=? ORDER BY kind", (_norm(stem),)).fetchall()
    return [r[0] for r in rows]


def stems(root: str | None = None, kind: str | None = None, path: str | None = None) -> list:
    """Distinct episode stems, optionally limited to one artifact kind and one tree.

    ``root`` is a directory prefix; matching is on the normalized absolute path, so it works
    for the media root the stages use and for a test tmpdir.
    """
    conn = _connect(path)
    sql = "SELECT DISTINCT stem FROM artifacts"
    where, args = [], []
    if kind:
        where.append("kind=?")
        args.append(kind)
    if root:
        base = _norm(root)
        clause, clause_args = _root_clause(base)
        where.append(clause)
        args += clause_args
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY stem"
    return [r[0] for r in conn.execute(sql, args)]


def list_meta(
    kind: str, *, root: str | None = None, limit: int = 50, offset: int = 0, path: str | None = None
) -> tuple[list[dict], int]:
    """``(rows, total)`` for one artifact kind, ordered by stem for stable pagination.

    Reads only the small ``meta``/``updated_at`` columns -- never ``payload`` -- so a
    library-page request costs one COUNT and one page query regardless of episode count,
    and needs no filesystem access. Callers that want richer view state (staleness) apply
    it to the returned meta dicts.
    """
    _require_kind(kind)
    conn = _connect(path)
    where, args = ["kind=?"], [kind]
    if root:
        base = _norm(root)
        clause, clause_args = _root_clause(base)
        where.append(clause)
        args += clause_args
    clause = " WHERE " + " AND ".join(where)
    total = int(conn.execute("SELECT COUNT(*) FROM artifacts" + clause, args).fetchone()[0])
    rows = conn.execute(
        "SELECT stem, meta, updated_at FROM artifacts" + clause + " ORDER BY stem LIMIT ? OFFSET ?",
        [*args, int(limit), int(offset)],
    ).fetchall()
    out = []
    for stem, meta_raw, updated_at in rows:
        try:
            meta = json.loads(meta_raw) if meta_raw else {}
        except ValueError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        out.append({"stem": stem, "meta": meta, "updated_at": updated_at})
    return out, total


def stats(root: str | None = None, path: str | None = None) -> dict:
    """Row counts and STORED payload bytes per kind (after compression), optionally limited to one tree."""
    conn = _connect(path)
    sql = "SELECT kind, COUNT(*), COALESCE(SUM(LENGTH(payload)), 0) FROM artifacts"
    args = []
    if root:
        base = _norm(root)
        clause, clause_args = _root_clause(base)
        sql += " WHERE " + clause
        args = clause_args
    sql += " GROUP BY kind ORDER BY kind"
    rows = conn.execute(sql, args).fetchall()
    return {"kinds": {r[0]: {"count": r[1], "bytes": r[2]} for r in rows}, "rows": sum(r[1] for r in rows)}


def _same_payload(stored, raw: bytes) -> bool:
    try:
        return decode_payload(stored) == raw
    except ValueError:
        return False


def _recode(compress: bool, apply: bool, vacuum: bool, path: str | None, batch: int) -> dict:
    """Rewrite stored payloads packed (``compress``) or as-is, in short transactions.

    Each batch is its own ``BEGIN IMMEDIATE`` so the pipeline and the review server keep
    writing between batches; a row changed meanwhile is simply re-read by the next pass.
    ``vacuum`` then rebuilds the file to hand the freed pages back to the disk -- that step
    needs free space about the size of the store and briefly blocks writers.
    """
    conn = _connect(path)
    if compress:
        where = "length(payload) >= ? AND substr(payload, 1, ?) != ?"
        args = [COMPRESS_MIN, len(MAGIC), MAGIC]
    else:
        where = "substr(payload, 1, ?) = ?"
        args = [len(MAGIC), MAGIC]
    before = os.path.getsize(conn.execute("PRAGMA database_list").fetchone()[2] or path or store_path())
    seen = changed = stored_before = stored_after = failed = 0
    last = 0
    while True:
        rows = conn.execute(
            f"SELECT rowid, payload FROM artifacts WHERE rowid > ? AND {where} ORDER BY rowid LIMIT ?",
            [last, *args, batch],
        ).fetchall()
        if not rows:
            break
        last = rows[-1][0]
        updates = []
        for rowid, stored in rows:
            seen += 1
            try:
                raw = decode_payload(stored)
            except ValueError:
                failed += 1
                continue
            new = _pack(raw) if compress else raw
            stored_before += len(stored)
            stored_after += len(new)
            if new != bytes(stored):
                updates.append((new, rowid, bytes(stored)))
        if apply and updates:
            try:
                conn.execute("BEGIN IMMEDIATE")
                for new, rowid, old in updates:
                    # Only if the row still holds what was read: a concurrent writer wins.
                    cur = conn.execute("UPDATE artifacts SET payload=? WHERE rowid=? AND payload=?", (new, rowid, old))
                    changed += cur.rowcount
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        elif not apply:
            changed += len(updates)
    if apply and not compress:
        conn.execute("PRAGMA user_version = 1")  # every row is plain again: readable by pre-versioning code
        conn.commit()
    if apply and vacuum:
        conn.commit()
        conn.execute("VACUUM")
    after = os.path.getsize(conn.execute("PRAGMA database_list").fetchone()[2] or path or store_path())
    return {
        "applied": apply,
        "rows": seen,
        "changed": changed,
        "failed": failed,
        "stored_bytes_before": stored_before,
        "stored_bytes_after": stored_after,
        "file_bytes_before": before,
        "file_bytes_after": after,
    }


def compact(apply: bool = False, vacuum: bool = False, path: str | None = None, batch: int = 200) -> dict:
    """Compress every large payload still stored as-is (rows written before format 2)."""
    return _recode(True, apply, vacuum, path, batch)


def expand(apply: bool = False, vacuum: bool = False, path: str | None = None, batch: int = 200) -> dict:
    """Store every payload as-is again and mark the store format 1: the rollback path.

    Stop the pipeline first, or rows it writes afterwards are compressed again.
    """
    return _recode(False, apply, vacuum, path, batch)


# --- suffix <-> kind --------------------------------------------------------------


def suffix_for_kind(kind: str) -> str:
    return KIND_SUFFIXES[kind]


def split_artifact_name(name: str):
    """``(stem_suffixless_path, kind)`` for an internal artifact filename, else ``(None, None)``.

    Matching is by exact suffix, longest first, so ``x.dubtitles.unresolved.audit.jsonl`` is
    not mistaken for the ``unresolved`` queue and ``x.dubtitles.conf.json.bak`` (junk) is not
    imported. Deliverables are excluded before the lookup.
    """
    for marker in DELIVERABLE_MARKERS:
        if name.endswith(marker):
            return None, None
    for suffix in sorted(SUFFIX_KINDS, key=len, reverse=True):
        if name.endswith(suffix):
            return name[: -len(suffix)], SUFFIX_KINDS[suffix]
    return None, None


def is_junk_name(name: str) -> bool:
    """True for a sidecar the sweep owns: parked copies, mux notes, resolved recovery markers.

    Also covers the operator-parked crash marker ``<stem>.dubtitles.fail.archived-<date>``:
    a .fail marker is retried by deleting it, so an archived one is only a record nobody
    reads, and the owner's rule is that the media tree carries nothing but the media and its
    subtitles.
    """
    if ".dubtitles." not in name:
        return False
    if ".dubtitles.fail.archived-" in name:
        return True
    return name.endswith((".stale", ".bak", ".mux.log", ".mux-recovery"))


# --- migration --------------------------------------------------------------------


def _walk_artifacts(root: str, include_junk: bool = False):
    """Yield ``(path, stem, kind)`` for every recognized internal artifact under ``root``."""
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if is_junk_name(name) and not include_junk:
                continue
            stem_tail, kind = split_artifact_name(name)
            if kind is None or stem_tail is None:
                continue
            if stem_tail:
                yield os.path.join(dirpath, name), _norm(os.path.join(dirpath, stem_tail)), kind


def import_tree(root: str, apply: bool = False, path: str | None = None) -> dict:
    """Copy every internal artifact under ``root`` into the store.

    Idempotent: a file whose payload and size/mtime already match is left alone, so a second
    run imports nothing. With ``apply`` the file is removed only AFTER its row is committed --
    a crash mid-run leaves a duplicate (harmless, next run reconciles), never a lost artifact.
    """
    plan = []
    inserted = updated = unchanged = failed = 0
    for filepath, stem, kind in _walk_artifacts(root):
        try:
            st = os.stat(filepath)
            with open(filepath, "rb") as fh:
                payload = fh.read()
        except OSError as exc:
            failed += 1
            plan.append({"path": filepath, "kind": kind, "action": "failed", "error": str(exc)})
            continue
        conn = _connect(path)
        row = conn.execute("SELECT payload, meta FROM artifacts WHERE stem=? AND kind=?", (stem, kind)).fetchone()
        same = False
        if row is not None:
            prev_meta = {}
            try:
                prev_meta = json.loads(row[1]) or {}
            except ValueError:
                prev_meta = {}
            same = (
                _same_payload(row[0], payload)
                and prev_meta.get("size") == st.st_size
                and abs(float(prev_meta.get("mtime") or 0) - st.st_mtime) < 0.001
            )
        if same:
            unchanged += 1
            plan.append({"path": filepath, "kind": kind, "action": "unchanged"})
            if apply:
                _remove_quietly(filepath)
            continue
        action = "updated" if row is not None else "inserted"
        plan.append({"path": filepath, "kind": kind, "action": action, "bytes": len(payload)})
        if not apply:
            if row is None:
                inserted += 1
            else:
                updated += 1
            continue
        try:
            put(stem, kind, payload, meta={"mtime": st.st_mtime, "size": st.st_size, "imported_from": filepath}, path=path)
            _remove_quietly(filepath)
            if row is None:
                inserted += 1
            else:
                updated += 1
        except (OSError, sqlite3.Error, ValueError) as exc:
            failed += 1
            plan[-1]["action"] = "failed"
            plan[-1]["error"] = str(exc)
    return {
        "root": _norm(root),
        "applied": bool(apply),
        "inserted": inserted,
        "updated": updated,
        "unchanged": unchanged,
        "failed": failed,
        "total": len(plan),
        "items": plan,
    }


def export_tree(root: str | None = None, apply: bool = False, path: str | None = None, kind: str | None = None) -> dict:
    """Write store rows back out as files, reconstructing the original paths.

    The reversibility belt: after an import, ``export --apply`` restores every artifact
    byte-for-byte at ``<stem><suffix>``. Rows are never deleted by export.
    """
    from dubtitlerr.core.atomic_file import atomic_write_bytes

    rows = []
    conn = _connect(path)
    sql = "SELECT stem, kind, payload, meta FROM artifacts"
    where, args = [], []
    if root:
        base = _norm(root)
        clause, clause_args = _root_clause(base)
        where.append(clause)
        args += clause_args
    if kind:
        where.append("kind=?")
        args.append(kind)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY stem, kind"
    for stem, row_kind, stored, meta_raw in conn.execute(sql, args):
        if row_kind not in KIND_SUFFIXES:
            # Parked rows (``<kind>.parked``) are store-only bookkeeping; there is no filename
            # to reconstruct, so export leaves them in place.
            continue
        suffix = suffix_for_kind(row_kind)
        target = stem + suffix
        payload = decode_payload(stored)
        rows.append({"path": target, "kind": row_kind, "bytes": len(payload)})
        if not apply:
            continue
        try:
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            atomic_write_bytes(target, bytes(payload))
            try:
                doc = json.loads(meta_raw)
            except ValueError:
                doc = {}
            if isinstance(doc, dict) and doc.get("mtime"):
                os.utime(target, (float(doc["mtime"]), float(doc["mtime"])))
        except OSError as exc:
            rows[-1]["error"] = str(exc)
    return {"applied": bool(apply), "exported": len(rows), "items": rows}


def sweep_tree(root: str, apply: bool = False, path: str | None = None) -> dict:
    """Remove the junk classes from the media tree (and any rows the store holds for them).

    Patterns: ``*.stale`` (parked replacement copies), ``*.bak`` (including
    ``*.pre-gate-fix.bak``), ``*.dubtitles.mux.log`` (one-line mux notes) and
    ``*.dubtitles.mux-recovery`` (a marker whose incident a human already resolved).
    Deliverables are untouchable.
    """
    junk = []
    freed = 0
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if not is_junk_name(name):
                continue
            filepath = os.path.join(dirpath, name)
            if any(filepath.endswith(m) for m in DELIVERABLE_MARKERS):
                continue
            try:
                size = os.stat(filepath).st_size
            except OSError:
                size = 0
            junk.append({"path": filepath, "bytes": size, "class": _junk_class(name)})
            freed += size
            if apply:
                _remove_quietly(filepath)
    removed_rows = 0
    if apply:
        for kind in JUNK_KINDS:
            removed_rows += delete_kind(kind, path=path)
    return {
        "root": _norm(root),
        "applied": bool(apply),
        "files": len(junk),
        "bytes": freed,
        "store_rows": removed_rows,
        "items": junk,
    }


def _junk_class(name: str) -> str:
    for marker, label in (
        (".dubtitles.fail.archived-", "archived"),
        (".stale", "stale"),
        (".mux-recovery", "mux-recovery"),
        (".mux.log", "mux.log"),
        (".bak", "bak"),
    ):
        if marker in name:
            return label
    return "junk"


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        print(f"warning: could not remove {path}: {exc}", file=sys.stderr)


# --- CLI --------------------------------------------------------------------------


def _print_plan(result: dict, verb: str) -> None:
    items = result.get("items") or []
    if verb == "sweep":
        by_class = {}
        for item in items:
            by_class.setdefault(item["class"], 0)
            by_class[item["class"]] += 1
        summary = ", ".join(f"{k}={v}" for k, v in sorted(by_class.items())) or "nothing"
        print(f"sweep {result['root']}: {result['files']} file(s), {result['bytes']} bytes ({summary})")
        if not result["applied"] and result["files"]:
            print("dry run: pass --apply to delete")
    elif verb == "import":
        print(
            f"import {result['root']}: {result['total']} artifact(s) -- "
            f"inserted={result['inserted']} updated={result['updated']} "
            f"unchanged={result['unchanged']} failed={result['failed']}"
        )
        if not result["applied"] and result["total"]:
            print("dry run: pass --apply to write the store and remove migrated files")
    elif verb == "export":
        print(f"export: {result['exported']} artifact(s)")
        if not result["applied"] and result["exported"]:
            print("dry run: pass --apply to write the files")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Central store for per-episode internal artifacts.")
    ap.add_argument("--store", default=None, help="override the store path (default $ARTIFACT_STORE or $CONFIG_DIR/artifacts.db)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name, help_text in (
        ("sweep", "remove junk sidecars (.stale/.bak/.mux.log/.mux-recovery) from a tree"),
        ("import", "copy internal artifacts under a tree into the store"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("root")
        p.add_argument("--apply", action="store_true", help="actually change things (default: dry run)")

    p = sub.add_parser("export", help="write store artifacts back out as files")
    p.add_argument("root", nargs="?", default=None)
    p.add_argument("--kind", default=None)
    p.add_argument("--apply", action="store_true")

    p = sub.add_parser("census", help="count artifacts in a tree and in the store")
    p.add_argument("root")

    p = sub.add_parser("stems", help="print stems holding one artifact kind")
    p.add_argument("--kind", required=True)
    p.add_argument("--root", default=None)

    p = sub.add_parser("has", help="exit 0 when an artifact exists")
    p.add_argument("--stem", required=True)
    p.add_argument("--kind", required=True)

    p = sub.add_parser("get", help="write one artifact payload to stdout")
    p.add_argument("--stem", required=True)
    p.add_argument("--kind", required=True)

    p = sub.add_parser("put", help="store one artifact payload from stdin")
    p.add_argument("--stem", required=True)
    p.add_argument("--kind", required=True)

    p = sub.add_parser("delete", help="remove one artifact row (a marker a human resolved)")
    p.add_argument("--stem", required=True)
    p.add_argument("--kind", required=True)

    p = sub.add_parser("kinds", help="list the artifact kinds one stem holds")
    p.add_argument("--stem", required=True)

    for name, help_text in (
        ("compact", "compress large payloads still stored as-is"),
        ("expand", "store every payload as-is again (before rolling back to pre-versioning code)"),
    ):
        p = sub.add_parser(name, help=help_text)
        p.add_argument("--apply", action="store_true", help="actually rewrite rows (default: dry run)")
        p.add_argument(
            "--vacuum", action="store_true", help="then rebuild the file to return freed space (needs free disk ~ store size)"
        )

    sub.add_parser("version", help="print the store format version")

    args = ap.parse_args(argv)
    store = args.store

    if args.cmd == "sweep":
        result = sweep_tree(args.root, apply=args.apply, path=store)
        _print_plan(result, "sweep")
        return 0
    if args.cmd == "import":
        result = import_tree(args.root, apply=args.apply, path=store)
        _print_plan(result, "import")
        return 1 if result["failed"] else 0
    if args.cmd == "export":
        result = export_tree(args.root, apply=args.apply, path=store, kind=args.kind)
        _print_plan(result, "export")
        return 0
    if args.cmd == "census":
        tree = {}
        files = 0
        for _path_item, _stem, kind in _walk_artifacts(args.root):
            files += 1
            tree[kind] = tree.get(kind, 0) + 1
        print(json.dumps({"media_tree": {"files": files, "kinds": tree}, "store": stats(path=store)}, indent=2, sort_keys=True))
        return 0
    if args.cmd == "stems":
        for stem in stems(root=args.root, kind=args.kind, path=store):
            print(stem)
        return 0
    if args.cmd == "has":
        return 0 if exists(args.stem, args.kind, path=store) else 1
    if args.cmd == "get":
        raw = get(args.stem, args.kind, path=store)
        if raw is None:
            return 1
        sys.stdout.buffer.write(raw)
        return 0
    if args.cmd == "put":
        put(args.stem, args.kind, sys.stdin.buffer.read(), path=store)
        return 0
    if args.cmd == "delete":
        return 0 if delete(args.stem, args.kind, path=store) else 1
    if args.cmd == "kinds":
        for kind in kinds(args.stem, path=store):
            print(kind)
        return 0
    if args.cmd in ("compact", "expand"):
        fn = compact if args.cmd == "compact" else expand
        result = fn(apply=args.apply, vacuum=args.vacuum and args.apply, path=store)
        print(
            f"{args.cmd}: {result['changed']} of {result['rows']} row(s) "
            f"{'rewritten' if result['applied'] else 'would be rewritten'}; "
            f"payload bytes {result['stored_bytes_before']:,} -> {result['stored_bytes_after']:,}; "
            f"file bytes {result['file_bytes_before']:,} -> {result['file_bytes_after']:,}; failed={result['failed']}"
        )
        if not result["applied"]:
            print("dry run: pass --apply to rewrite the rows (and --vacuum to shrink the file)")
        return 1 if result["failed"] else 0
    if args.cmd == "version":
        conn = _connect(store)
        print(f"store format {_store_version(conn)}; this code writes format {FORMAT_VERSION}")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
