#!/usr/bin/env python3
"""Score the mechanics pass against the gold captions, without the artifacts DB.

Why this exists
---------------
The mechanics pass (#463) is blocked on a version decision, and the plan's standing rule is
that a change merges with before/after numbers. The gold harness needs a local copy of
``artifacts.db`` to map episodes to files; the media is mounted here and the manifest in
``tools/gold/gold_set.json`` already carries each episode's chosen caption track (index,
codec, sha256), so the answer key can be rebuilt and verified without the DB at all.

What it measures (a proxy, and labelled as one)
-----------------------------------------------
The pass changes case, spaces and ellipsis form, so the two numbers that matter are:

* **pronoun errors** -- aligned word pairs where our text has a standalone lowercase ``i``
  and the caption has ``I``. This is a count, not an estimate: the caption is the answer key,
  and every one of these is a word the dub captions capitalize and we do not.
* **capital agreement** -- of the aligned pairs that match case-insensitively, the share whose
  first letter's case also matches. The harness computes its own ``capitals`` figure with its
  own alignment; this is the same idea on the same alignment library, not the same code, so
  treat it as a proxy and compare it to itself before/after, never to the scoreboard.

Privacy: the cache holds caption TEXT. Keep it outside the repo, mode 700 (the tool enforces
the mode). Nothing prints text -- counts, shares and show names only.

What the first run measured (2026-12-21, e2e subset) -- read this before trusting a number:

* 18 of 26 episodes scored; 8 skipped on a **byte-level sha256 mismatch**. The manifest's hash is
  of the bytes the harness extracted with a pinned ffmpeg; another build writes the same captions
  in different container bytes. The check now falls back to the manifest's own cue and word
  counts and only skips when those disagree.
* **The caption subset is the wrong instrument for this pass.** Capital agreement came out
  99.739% -> 99.735%, pronoun errors 0 -> 0: those gold episodes are modern releases whose
  shipped text already tracks the captions, so there is no headroom. The class the pass fixes
  lives in older and non-caption deliveries (library audit: 35 977 cards, 2.6%).

``--mode sourced`` is the comparison that can decide it: the release's own captions sit beside
the delivery as ``<stem>.dub.en.ass.stale`` (or ``.bak-302``) from the retired sourced lane, so
the same episode can be measured ours-vs-captions on disk -- up to ~700 episodes, no extraction.

Usage
-----
    python3 tools/mechanics_gold.py --cache /root/gold-cache --subset e2e        # gold caption tracks
    python3 tools/mechanics_gold.py --cache /root/gold-cache --mode sourced     # on-disk sourced lane
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pysubs2

from dubtitlerr.pipeline import mechanics
from tools.gold import manifest as mf

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(REPO, "tools", "gold", "gold_set.json")
# Media roots to search: one or more --media-root, else MEDIA_ROOTS (colon-separated).
MEDIA_ROOTS: tuple[str, ...] = tuple(r for r in os.environ.get("MEDIA_ROOTS", "").split(os.pathsep) if r)
TEXT_CODECS = {"ass": ".ass", "ssa": ".ssa", "subrip": ".srt", "mov_text": ".srt", "webvtt": ".vtt"}
SIDECARS = (".eng.dubtitles.ass", ".eng.dubtitles.srt")

_TAG = re.compile(r"\{[^}]*\}")
_TOKEN = re.compile(r"[A-Za-z']+")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


_VIDEO_INDEX: dict[str, str] | None = None


def video_index() -> dict[str, str]:
    """``key_of`` -> video path, built once: the media tree is large and the walk is slow."""
    global _VIDEO_INDEX
    if _VIDEO_INDEX is None:
        index: dict[str, str] = {}
        for root in MEDIA_ROOTS:
            if not os.path.isdir(root):
                continue
            for dirpath, _dirs, files in os.walk(root):
                for name in files:
                    if name.lower().endswith((".mkv", ".mp4", ".m4v")):
                        path = os.path.join(dirpath, name)
                        key = mf.key_of(path)
                        if key:
                            index.setdefault(key, path)
        _VIDEO_INDEX = index
    return _VIDEO_INDEX


def find_video(key: str) -> str | None:
    return video_index().get(key)


def caption_path(cache: str, key: str, track: dict) -> str | None:
    """Extract the episode's gold caption track once, verify it by sha256, return the path."""
    directory = os.path.join(cache, key.replace("/", "_"))
    suffix = TEXT_CODECS.get(track["codec"], ".srt")
    path = os.path.join(directory, f"s{track['index']}{suffix}")
    if os.path.exists(path):
        return path
    video = find_video(key)
    if not video:
        return None
    os.makedirs(directory, mode=0o700, exist_ok=True)
    cmd = [
        "nice",
        "-n",
        "10",
        "ffmpeg",
        "-nostdin",
        "-y",
        "-v",
        "error",
        "-i",
        video,
        "-map",
        f"0:{track['index']}",
        "-c:s",
        "srt" if track["codec"] == "mov_text" else "copy",
        path,
    ]
    subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=1800)
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        return None
    return path


def counts_match(path: str, track: dict) -> bool:
    """Fallback verification: the manifest's own cue and word counts, within 1%.

    The byte hash pins the harness's ffmpeg build; another build writes the same captions in
    different container bytes, so a hash mismatch alone must not throw the episode away.
    """
    subs = pysubs2.load(path)
    events = [e for e in subs.events if not e.is_comment and (e.text or "").strip()]
    words = len(tokens_with_case(" ".join(e.text for e in events)))
    want_cues, want_words = track.get("cues") or 0, track.get("words") or 0
    if not want_cues or not want_words:
        return False
    return abs(len(events) - want_cues) <= max(1, want_cues * 0.01) and abs(words - want_words) <= max(1, want_words * 0.01)


def tokens_with_case(text: str) -> list[str]:
    """Word tokens with their case. Override blocks are stripped first: ``{\\i1}`` is not a
    pronoun, and neither is ``\\pos``, so a tag must never reach the comparison."""
    return _TOKEN.findall(_TAG.sub(" ", text.replace("\\N", " ")))


def episode_text(path: str) -> str:
    subs = pysubs2.load(path)
    return " ".join(event.text for event in subs.events if not event.is_comment)


def measure(our: str, caption: str, Lev) -> dict:
    """Aligned-pair counts for the two metrics. ``our`` may already have had the pass applied."""
    hyp = [t.casefold() for t in tokens_with_case(our)]
    ref = [t.casefold() for t in tokens_with_case(caption)]
    hyp_case = tokens_with_case(our)
    ref_case = tokens_with_case(caption)

    pronoun_errors = 0
    aligned = 0
    caps_agree = 0
    for op in Lev.opcodes(hyp, ref):
        if op.tag not in ("equal", "replace"):
            continue
        for offset in range(op.src_end - op.src_start):
            ours = hyp_case[op.src_start + offset]
            theirs = ref_case[op.dest_start + offset]
            if ours.casefold() != theirs.casefold():
                continue
            aligned += 1
            if ours == "i" and theirs == "I":
                pronoun_errors += 1
            if ours[:1].isupper() == theirs[:1].isupper():
                caps_agree += 1
    return {"pronoun_errors": pronoun_errors, "aligned": aligned, "caps_agree": caps_agree}


SOURCED_SUFFIXES = (".dub.en.ass.stale", ".dub.en.ass.bak-302", ".dub.en.ass")


def sourced_pairs() -> list[tuple[str, str, str]]:
    """(key, our sidecar, the release's captions) for every episode that has both on disk."""
    pairs = []
    for root in MEDIA_ROOTS:
        if not os.path.isdir(root):
            continue
        for dirpath, _dirs, files in os.walk(root):
            for name in files:
                if not name.lower().endswith((".mkv", ".mp4", ".m4v")):
                    continue
                stem = os.path.join(dirpath, name[: -len(os.path.splitext(name)[1])])
                ours = next((stem + s for s in SIDECARS if os.path.exists(stem + s)), None)
                reference = next((stem + s for s in SOURCED_SUFFIXES if os.path.exists(stem + s)), None)
                if ours and reference:
                    pairs.append((mf.key_of(stem + ".mkv") or stem, ours, reference))
    return sorted(pairs)


def run_sourced(args) -> int:
    from rapidfuzz.distance import Levenshtein as Lev

    pairs = sourced_pairs()
    if args.limit:
        pairs = pairs[: args.limit]
    rows = []
    for key, ours, reference in pairs:
        our_text = episode_text(ours)
        ref_text = episode_text(reference)
        if not our_text or not ref_text:
            continue
        fixed, _counts = mechanics.apply(our_text)
        rows.append(
            {
                "key": key,
                "before": measure(our_text, ref_text, Lev),
                "after": measure(fixed, ref_text, Lev),
                "cards_with_lower_i": sum(1 for e in pysubs2.load(ours).events if "lone_lower_i" in mechanics.audit(e.text)),
            }
        )

    aligned = sum(r["before"]["aligned"] for r in rows)
    before = sum(r["before"]["pronoun_errors"] for r in rows)
    after = sum(r["after"]["pronoun_errors"] for r in rows)
    caps_before = sum(r["before"]["caps_agree"] for r in rows)
    caps_after = sum(r["after"]["caps_agree"] for r in rows)
    cards = sum(r["cards_with_lower_i"] for r in rows)

    print(f"episodes with both lanes {len(rows)}")
    print(f"cards carrying a lowercase pronoun {cards}")
    print(f"aligned word pairs {aligned}")
    print(f"pronoun errors vs the release's captions  before {before}   after {after}")
    if aligned:
        print(f"capital agreement  before {caps_before / aligned:.3%}   after {caps_after / aligned:.3%}")
    for row in sorted(rows, key=lambda r: -r["before"]["pronoun_errors"])[:8]:
        print(f"  {row['key']}: cards {row['cards_with_lower_i']}  confirmed {row['before']['pronoun_errors']}")
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump({"rows": rows}, handle, indent=1)
        print(f"wrote {args.json_path}")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cache", required=True, help="gold cache (created, mode 700, outside the repo)")
    parser.add_argument("--mode", default="gold", choices=("gold", "sourced"), help="which reference lane")
    parser.add_argument("--subset", default="e2e", help="e2e | wide | asr | all (gold mode)")
    parser.add_argument("--limit", type=int, default=0, help="stop after this many episodes")
    parser.add_argument("--media-root", action="append", help="library folder to search; repeatable")
    parser.add_argument("--json", dest="json_path", help="write the per-episode result here")
    args = parser.parse_args(argv)
    global MEDIA_ROOTS
    if args.media_root:
        MEDIA_ROOTS = tuple(args.media_root)
    if not MEDIA_ROOTS:
        parser.error("give --media-root (repeatable) or set MEDIA_ROOTS")

    os.makedirs(args.cache, mode=0o700, exist_ok=True)
    if args.mode == "sourced":
        return run_sourced(args)

    from rapidfuzz.distance import Levenshtein as Lev

    os.chmod(args.cache, 0o700)
    with open(MANIFEST, encoding="utf-8") as handle:
        episodes = json.load(handle)["episodes"]
    if args.subset != "all":
        episodes = [e for e in episodes if args.subset in e["subsets"]]
    if args.limit:
        episodes = episodes[: args.limit]

    rows = []
    skipped = []
    for entry in episodes:
        key = entry["key"]
        track = next((t for t in entry["tracks"] if t["index"] == entry["gold_index"]), None)
        if not track or not track.get("words"):
            skipped.append((key, "no gold track"))
            continue
        cap = caption_path(args.cache, key, track)
        if not cap:
            skipped.append((key, "extract failed"))
            continue
        if sha256(cap) != track["sha256"] and not counts_match(cap, track):
            skipped.append((key, "sha256 mismatch and count mismatch"))
            continue
        video = find_video(key)
        sidecar = None
        if video:
            stem = video[: -len(os.path.splitext(video)[1])]
            sidecar = next((stem + suffix for suffix in SIDECARS if os.path.exists(stem + suffix)), None)
        if not sidecar:
            skipped.append((key, "no delivered sidecar"))
            continue

        caption = episode_text(cap)
        our = episode_text(sidecar)
        fixed, _counts = mechanics.apply(our)
        before = measure(our, caption, Lev)
        after = measure(fixed, caption, Lev)
        rows.append({"key": key, "show": key.split("/")[0], "before": before, "after": after})

    total_before = sum(r["before"]["pronoun_errors"] for r in rows)
    total_after = sum(r["after"]["pronoun_errors"] for r in rows)
    aligned = sum(r["before"]["aligned"] for r in rows)
    caps_before = sum(r["before"]["caps_agree"] for r in rows)
    caps_after = sum(r["after"]["caps_agree"] for r in rows)

    print(f"episodes scored {len(rows)}   skipped {len(skipped)}")
    for _key, why in skipped[:10]:
        print(f"  skip {why}")
    print(f"aligned word pairs {aligned}")
    print(f"pronoun errors  before {total_before}   after {total_after}")
    if aligned:
        print(f"capital agreement  before {caps_before / aligned:.3%}   after {caps_after / aligned:.3%}")

    per_show: dict[str, list[int]] = {}
    for row in rows:
        bag = per_show.setdefault(row["show"], [0, 0])
        bag[0] += row["before"]["pronoun_errors"]
        bag[1] += row["after"]["pronoun_errors"]
    for show, (b, a) in sorted(per_show.items(), key=lambda kv: -kv[1][0])[:8]:
        print(f"  show {show}: before {b} after {a}")

    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump({"rows": rows, "skipped": skipped}, handle, indent=1)
        print(f"wrote {args.json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
