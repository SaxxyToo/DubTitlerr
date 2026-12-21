#!/usr/bin/env python3
"""One dubtitle track on caption-lane episodes: archive the old ``.dub.en`` sidecar beside it.

Owner decision (docs/PLAN.md, 2026-12-20): on an episode whose text comes from the release's dub
captions (the caption lane), deliver ONE generated track instead of the sourced and generated
tracks side by side. The pipeline never writes a ``.dub.en.*`` file; the ones in a library are
older -- the retired sourced lane, or this deployment's earlier output under that name. Beside a
published ``.eng.dubtitles.*`` on a caption-lane episode, either kind shows the viewer the same
captions twice.

What it does, per episode the store records as caption-lane (``text-source`` = dub-captions):

* only when OUR ``.eng.dubtitles.ass`` or ``.srt`` is published (exists, non-empty), so no episode
  is ever left with no dubtitle;
* moves each ``<stem>.dub.en.ass`` / ``.srt`` into ``--archive``, keeping its path relative to
  ``--root``, and appends a row to ``<archive>/manifest.tsv`` (original path, archived path,
  sha256, size);
* never deletes, never touches a video or an embedded track, never touches a whisper episode.

Dry run by default. ``--apply`` refuses while a pipeline process is running. ``restore`` moves
every archived file in the manifest back, refusing to overwrite a file that has reappeared.

Usage::

    python3 tools/lane_single_track.py plan --root /media --archive /config/lane-sourced-archive
    python3 tools/lane_single_track.py plan --root /media --archive /config/lane-sourced-archive --apply
    python3 tools/lane_single_track.py restore --archive /config/lane-sourced-archive [--apply]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import os
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dubtitlerr.core import artifact_store, names
from dubtitlerr.pipeline import caption_lane

SOURCED_SUFFIXES = (".dub.en.ass", ".dub.en.srt")
MANIFEST = "manifest.tsv"
PIPELINE_NAMES = ("generate", "mux", "repair", "dub_signs_merge", "gen_loop.sh", "merge_pass.sh", "restoration")


def pipeline_is_live() -> bool:
    """True if a pipeline process is running. Matches script names and ``-m`` module names
    (``dubtitlerr.pipeline.mux``). Unreadable /proc counts as live: refusing is the safe answer."""
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return True
    me = str(os.getpid())
    for pid in pids:
        if pid == me:
            continue
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv = [t for t in f.read().decode("utf-8", "replace").split("\x00") if t]
        except OSError:
            continue
        for tok in argv[:4]:
            base = os.path.basename(tok)
            mod = tok.rsplit(".", 1)[-1] if tok.startswith("dubtitlerr.") else ""
            if base.removesuffix(".py") in PIPELINE_NAMES or base in PIPELINE_NAMES or mod in PIPELINE_NAMES:
                return True
    return False


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def _published(stem: str) -> bool:
    return any(os.path.isfile(stem + s) and os.path.getsize(stem + s) > 0 for s in names.HOUSE_SUFFIXES)


def lane_stems(root: str, store: str | None = None) -> list[str]:
    out = []
    for stem in artifact_store.stems(root, kind=caption_lane.TEXT_SOURCE_KIND, path=store):
        rec = artifact_store.get_json(stem, caption_lane.TEXT_SOURCE_KIND, path=store) or {}
        if rec.get("source") == caption_lane.SOURCE_CAPTIONS:
            out.append(stem)
    return sorted(out)


def plan(root: str, archive: str, store: str | None = None) -> tuple[list[tuple[str, str]], dict]:
    """``(moves, counts)``: each move is (sourced file, archive destination)."""
    root = os.path.abspath(root)
    counts = {"lane_episodes": 0, "with_sourced": 0, "not_published": 0, "files": 0}
    moves = []
    for stem in lane_stems(root, store):
        counts["lane_episodes"] += 1
        sourced = [stem + s for s in SOURCED_SUFFIXES if os.path.isfile(stem + s)]
        if not sourced:
            continue
        counts["with_sourced"] += 1
        if not _published(stem):
            counts["not_published"] += 1  # keep the old track until ours exists
            continue
        for path in sourced:
            rel = os.path.relpath(path, root)
            if rel.startswith(".."):
                continue
            moves.append((path, os.path.join(archive, rel)))
            counts["files"] += 1
    return moves, counts


def apply_moves(moves: list[tuple[str, str]], archive: str) -> int:
    os.makedirs(archive, exist_ok=True)
    manifest = os.path.join(archive, MANIFEST)
    done = 0
    with open(manifest, "a", newline="") as f:
        w = csv.writer(f, delimiter="\t")
        for src, dst in moves:
            if os.path.exists(dst):
                print(f"  skip (already archived): {os.path.basename(src)}")
                continue
            digest, size = _sha256(src), os.path.getsize(src)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.move(src, dst)
            w.writerow([src, dst, digest, size])
            f.flush()
            done += 1
    return done


def restore(archive: str, apply: bool) -> dict:
    counts = {"rows": 0, "restored": 0, "would_restore": 0, "skipped": 0}
    manifest = os.path.join(archive, MANIFEST)
    if not os.path.exists(manifest):
        return counts
    with open(manifest, newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    for src, dst, digest, _size in rows:
        counts["rows"] += 1
        if not os.path.exists(dst) or os.path.exists(src) or _sha256(dst) != digest:
            counts["skipped"] += 1  # gone, back already, or changed: never overwrite
            continue
        if apply:
            os.makedirs(os.path.dirname(src), exist_ok=True)
            shutil.move(dst, src)
            counts["restored"] += 1
        else:
            counts["would_restore"] += 1
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("plan", help="list (and with --apply, archive) .dub.en files on caption-lane episodes")
    p.add_argument("--root", required=True, help="media root the store's stems live under")
    p.add_argument("--archive", required=True, help="archive directory, outside the media root")
    p.add_argument("--store", default=None, help="artifact store path (default: the pipeline's)")
    p.add_argument("--apply", action="store_true")
    r = sub.add_parser("restore", help="move archived files back (dry run without --apply)")
    r.add_argument("--archive", required=True)
    r.add_argument("--apply", action="store_true")
    a = ap.parse_args(argv)

    if a.cmd == "restore":
        if a.apply and pipeline_is_live():
            print("REFUSING: a pipeline process is running")
            return 2
        print("restore:", restore(a.archive, a.apply))
        return 0

    root, archive = os.path.abspath(a.root), os.path.abspath(a.archive)
    if archive == root or archive.startswith(root.rstrip(os.sep) + os.sep):
        print("REFUSING: the archive must be outside the media root, or players will index it")
        return 2
    moves, counts = plan(root, archive, a.store)
    print("caption-lane single track:", counts)
    if not a.apply:
        print(f"dry run: {len(moves)} file(s) would move to the archive; --apply to move them")
        return 0
    if pipeline_is_live():
        print("REFUSING: a pipeline process is running -- stop it before moving delivered files")
        return 2
    print(f"archived {apply_moves(moves, archive)} file(s); manifest: {os.path.join(archive, MANIFEST)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
