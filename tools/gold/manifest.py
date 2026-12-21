"""The gold set as a committed manifest: which episodes and which caption track, never the text.

The answer key is the English dub captions carried by the releases in a library. That text is
the releases' own and stays outside the repo (see README, Privacy). What the repo keeps is
enough to rebuild the identical set from the same library and to prove it is identical:

- one entry per gold episode, keyed by ``show_key(show)`` and the episode code (``S02E03``), so
  no show name, file name or path is committed;
- per extracted English text track: stream index, codec, dialogue cue and word counts, and a
  KEYED fingerprint of the extracted bytes (HMAC-SHA256). A plain hash of a release's own track
  would let anyone holding the same release match it, publicly listing what this library holds;
  the key stays beside the private gold cache (``--key``, e.g. ``$GOLD_DIR/manifest.key``),
  so only someone with the key can verify;
- which track the scorer picks as the answer key (``gold_index``) and its overlap with the
  episode's transcript;
- the named subsets (wide, e2e, asr ...) and whether the episode has English-only audio.

Usage::

    python3 tools/gold/manifest.py build --key $GOLD_DIR/manifest.key --candidates $GOLD_DIR/candidates.json \\
        --cache $GOLD_DIR/cache --db COPY.db --subset wide=$GOLD_DIR/subset_e2e_wide.json --out tools/gold/gold_set.json
    python3 tools/gold/manifest.py candidates --manifest tools/gold/gold_set.json --db COPY.db \\
        --media-map /media=/where/you/mount/it --out $GOLD_DIR/candidates.json
    python3 tools/gold/score.py extract --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache
    python3 tools/gold/manifest.py verify --key $GOLD_DIR/manifest.key --manifest tools/gold/gold_set.json \\
        --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import sqlite3
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from tools.gold import score as g
from tools.gold.stats import show_key

_EPISODE = re.compile(r"\bS(\d{1,3})E(\d{1,4})\b", re.I)


def episode_code(stem: str) -> str | None:
    """``S02E03`` from a stem's file name, or None."""
    m = _EPISODE.search(os.path.basename(stem))
    return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}" if m else None


def key_of(stem: str) -> str | None:
    """The committed identity of an episode: hashed show plus its episode code."""
    code = episode_code(stem)
    return f"{show_key(g.show_of(stem))}/{code}" if code else None


VERSION = 2  # 2: track fingerprints are keyed (HMAC-SHA256), not plain sha256


def load_key(path: str, create: bool = False) -> bytes:
    """The private fingerprint key. ``build`` creates one (owner-only file) when none exists;
    ``verify`` needs the same key, so it never creates one."""
    if not os.path.exists(path):
        if not create:
            raise SystemExit(f"no manifest key at {path}: verify needs the key the manifest was built with")
        import secrets

        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32) + "\n")
    with open(path) as f:
        key = f.read().strip()
    if len(key) < 32:
        raise SystemExit(f"manifest key at {path} is too short")
    return key.encode()


def fingerprint(path: str, key: bytes) -> str:
    h = hmac.new(key, digestmod=hashlib.sha256)
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def _track_rows(meta: dict, cache: str, rt, pysubs2, key: bytes) -> list[dict]:
    rows = []
    for w in meta.get("tracks") or []:
        if not w.get("ok"):
            continue
        path = os.path.join(cache, w["file"])
        try:
            events = rt._dialogue_events(pysubs2.load(path, encoding="utf-8"))
        except Exception:  # noqa: BLE001 - an unreadable track is recorded without counts
            events = ()
        rows.append(
            {
                "index": w["index"],
                "codec": w["codec"],
                "cues": len(events),
                "words": sum(len(g.norm_words(e.text)) for e in events),
                "fingerprint": fingerprint(path, key),
            }
        )
    return rows


def _subsets(pairs: list[str]) -> dict[str, set[str]]:
    out = {}
    for pair in pairs or []:
        name, path = pair.split("=", 1)
        items = g._load_json(path) or []
        out[name] = {x if isinstance(x, str) else x.get("stem") for x in items}
    return out


def cmd_build(a) -> int:
    import pysubs2

    from dubtitlerr.core import reftracks as rt

    fp_key = load_key(a.key, create=True)
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    subsets = _subsets(a.subset)
    entries, skipped, duplicates = {}, 0, []
    for cand in g._load_json(a.candidates) or []:
        stem = cand["stem"]
        key = key_of(stem)
        d = g.cache_dir(a.cache, stem)
        meta = g._load_json(os.path.join(d, "meta.json"))
        if not key or not meta:
            skipped += 1
            continue
        if key in entries:
            # Two files share a show and episode code (two releases, a v2). The manifest can name
            # only one; keep the first and say so instead of overwriting without a word.
            duplicates.append(key)
            continue
        words_doc = json.loads(g.load_text(db, stem, "words") or "null") or {}
        sample = " ".join(w.get("text", "") for w in words_doc.get("words") or [])
        gold = g.pick_gold(meta, d, sample, rt, pysubs2) if sample else None
        entries[key] = {
            "key": key,
            "english_original": g.is_original(cand),
            "gold_index": gold["index"] if gold else None,
            "gold_overlap": round(gold["overlap"], 3) if gold and gold.get("overlap") is not None else None,
            "tracks": _track_rows(meta, d, rt, pysubs2, fp_key),
            "subsets": sorted(n for n, stems in subsets.items() if stem in stems),
        }
    doc = {
        "version": VERSION,
        "fingerprint": "hmac-sha256, key kept beside the private gold cache",
        "about": "DubTitlerr gold set: episodes and caption tracks only, no subtitle text (tools/gold/manifest.py).",
        "episodes": [entries[k] for k in sorted(entries)],
    }
    with open(a.out, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    with_gold = sum(1 for e in entries.values() if e["gold_index"] is not None)
    print(f"gold set: {len(entries)} episodes, {with_gold} with an answer-key track, {skipped} skipped")
    if duplicates:
        print(f"  {len(duplicates)} duplicate episode key(s) kept once: {', '.join(sorted(set(duplicates))[:10])}")
    return 0


def cmd_candidates(a) -> int:
    """candidates.json for the manifest's episodes, found in a local store by their committed key."""
    want = {e["key"]: e for e in g._load_json(a.manifest)["episodes"]}
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    out, found, duplicates = [], set(), 0
    for (stem,) in db.execute("SELECT DISTINCT stem FROM artifacts WHERE kind = 'conf' ORDER BY stem"):
        key = key_of(stem)
        if key not in want:
            continue
        if key in found:
            duplicates += 1  # a second file for an episode already matched: first by name wins
            continue
        host = g.map_path(stem, a.media_map)
        video = next((host + ext for ext in (".mkv", ".mp4", ".m4v") if os.path.exists(host + ext)), None)
        if not video:
            continue
        found.add(key)
        out.append({"stem": stem, "video": video, "english_original": g.is_original(want[key])})
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    print(f"gold set {len(want)} episodes: {len(found)} found in this library, {len(want) - len(found)} missing")
    if duplicates:
        print(f"  {duplicates} extra file(s) share an episode key; verify will flag one that differs")
    return 0


def cmd_verify(a) -> int:
    """Check a local gold cache against the manifest: same answer-key bytes per episode."""
    doc = g._load_json(a.manifest)
    if int(doc.get("version") or 1) < 2:
        raise SystemExit("manifest has unkeyed fingerprints (version 1): rebuild it with this tool")
    fp_key = load_key(a.key)
    want = {e["key"]: e for e in doc["episodes"]}
    counts = {
        "match": 0,
        "differs": 0,
        "not cached": 0,
        "no answer key": 0,
        "duplicate": len(doc["episodes"]) - len(want),
        "unlisted": 0,
    }
    seen = set()
    for cand in g._load_json(a.candidates) or []:
        e = want.get(key_of(cand["stem"]))
        if not e:
            counts["unlisted"] += 1
            continue
        if e["key"] in seen:
            counts["duplicate"] += 1
            continue
        seen.add(e["key"])
        if e["gold_index"] is None:
            counts["no answer key"] += 1
            continue
        d = g.cache_dir(a.cache, cand["stem"])
        try:
            meta = g._load_json(os.path.join(d, "meta.json")) or {}
        except (OSError, ValueError):
            counts["not cached"] += 1
            continue
        track = next((t for t in meta.get("tracks") or [] if t["index"] == e["gold_index"] and t.get("ok")), None)
        if not track:
            counts["not cached"] += 1
            continue
        expect = next((t["fingerprint"] for t in e["tracks"] if t["index"] == e["gold_index"]), None)
        try:
            got = fingerprint(os.path.join(d, track["file"]), fp_key)
        except OSError:
            counts["not cached"] += 1
            continue
        counts["match" if expect and hmac.compare_digest(got, expect) else "differs"] += 1
    counts["missing"] = len(want) - len(seen)
    print("gold cache vs manifest: " + ", ".join(f"{k} {v}" for k, v in counts.items()))
    complete = counts["match"] == len(want) and not counts["duplicate"] and not counts["unlisted"]
    return 0 if want and complete else 1


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    key_help = "private fingerprint key, kept beside the gold cache (e.g. $GOLD_DIR/manifest.key)"
    b.add_argument("--key", required=True, help=key_help + "; created when missing")
    b.add_argument("--candidates", required=True)
    b.add_argument("--cache", required=True)
    b.add_argument("--db", required=True)
    b.add_argument("--subset", action="append", default=[], help="NAME=FILE, a JSON list of stems")
    b.add_argument("--out", required=True)
    c = sub.add_parser("candidates")
    c.add_argument("--manifest", required=True)
    c.add_argument("--db", required=True)
    c.add_argument("--media-map", action="append", default=[])
    c.add_argument("--out", required=True)
    v = sub.add_parser("verify")
    v.add_argument("--key", required=True, help=key_help)
    v.add_argument("--manifest", required=True)
    v.add_argument("--candidates", required=True)
    v.add_argument("--cache", required=True)
    a = ap.parse_args(argv)
    return {"build": cmd_build, "candidates": cmd_candidates, "verify": cmd_verify}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
