#!/usr/bin/env python3
"""Count where a kept sign's text box lands on top of the dialogue line.

Why this exists
---------------
The merge puts signs one layer above the dialogue and never checks whether the two occupy the
same part of the picture. A sign typeset at the bottom of the frame (`\\an2\\pos(x,930)` in a
1080-high script) draws through the first line of a two-line Dubtitles card. Measured on the
one fixture that carries such a sign: 9 sign-box/card-box overlaps in an episode -- real, and
invisible to every existing check, because nothing in the pipeline renders or measures.

This tool is the measurement half: it reports how many signs would land on a dialogue card,
per file and library-wide, so the fix (lift the card, or move the sign) can be sized before it
is written. Nothing is modified.

What counts as a collision
--------------------------
Both boxes are derived from what the renderer will do, not from the tags alone:
  * a sign's box is its `\\pos`/`\\move` anchor plus the style (or inline `\\fs`) size, with the
    alignment's anchor point (`\\an1/2/3` bottom, `7/8/9` top); no anchor means the style
    alignment, no position means the style's margins;
  * a Dubtitles card's box is the bottom of the frame less the style's `MarginV`, one line
    height per `\\N`-separated line.
A sign whose box comes within GAP pixels of a card's box, at a moment the two overlap in time,
is a collision. Signs drawn by `\\p` (vector) are skipped: their box is the path, not the text.

Usage
-----
    python3 tools/signs_collision.py "/media/Anime Library" --name "*.eng.dubtitles.ass"
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pysubs2

DIALOGUE_STYLE = "Dubtitles"
GAP = 12.0  # px at 1080p: boxes closer than this read as touching
_SUFFIXES = (".ass", ".ssa")
_POS = re.compile(r"\\pos\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)\s*\)")
_MOVE = re.compile(r"\\move\(\s*(-?[\d.]+)\s*,\s*(-?[\d.]+)")
_AN = re.compile(r"\\an(\d)")
_FS = re.compile(r"\\fs([\d.]+)")
# A drawing starts at \p1..\p9. "\\p" alone also matches \pos, which every positioned sign
# carries -- the substring test that was here first counted zero signs because of it.
_DRAWING = re.compile(r"\\p[1-9]")
# A style family, so a report can tell a typeset sign from karaoke. Karaoke is intentionally
# overlaid on the picture; a sign under the dialogue line is not.
_KARAOKE = re.compile(r"op|ed|kara|lyric|song|romaji|kanji|theme", re.I)


def family(style: str) -> str:
    return "karaoke" if _KARAOKE.search(style or "") else "sign"


def playres(subs: pysubs2.SSAFile) -> tuple[int, int]:
    def one(key, default):
        try:
            value = int(float(str(subs.info.get(key, default)).strip()))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    return one("PlayResX", 384), one("PlayResY", 288)


def _font_size(subs, event, play_h):
    style = subs.styles.get(event.style)
    size = float(getattr(style, "fontsize", 20) or 20) if style else 20.0
    inline = _FS.search(event.text or "")
    return float(inline.group(1)) if inline else size


def box(subs, event, play_h) -> tuple[float, float]:
    """(top, bottom) of the event's text box, in script units."""
    lines = max(1, (event.text or "").count("\\N") + 1)
    height = _font_size(subs, event, play_h) * 1.2 * lines
    anchor = _AN.search(event.text or "")
    style = subs.styles.get(event.style)
    align = int(anchor.group(1)) if anchor else 2
    if not anchor and style is not None:
        try:
            align = int(getattr(style, "alignment", 2))
        except (TypeError, ValueError):
            align = 2
    anchor_pos = _POS.search(event.text or "") or _MOVE.search(event.text or "")
    if anchor_pos:
        y = float(anchor_pos.group(2))
        if align in (1, 2, 3):
            return y - height, y
        if align in (7, 8, 9):
            return y, y + height
        return y - height / 2, y + height / 2
    margin = float(getattr(style, "marginv", 10) or 10) if style else 10.0
    if align in (1, 2, 3):
        return play_h - margin - height, play_h - margin
    if align in (7, 8, 9):
        return margin, margin + height
    return play_h / 2 - height / 2, play_h / 2 + height / 2


def collision_count(subs: pysubs2.SSAFile) -> dict:
    play_w, play_h = playres(subs)
    dialogue = [e for e in subs.events if e.style == DIALOGUE_STYLE and not e.is_comment]
    signs = [e for e in subs.events if e.style != DIALOGUE_STYLE and not e.is_comment and not _DRAWING.search(e.text or "")]
    if not signs or not dialogue:
        return {"signs": len(signs), "cards": len(dialogue), "collisions": 0, "examples": []}
    card_boxes = [(event, box(subs, event, play_h)) for event in dialogue]
    hits = []
    for sign in signs:
        top, bottom = box(subs, sign, play_h)
        if bottom < play_h * 0.60:  # upper 60% cannot reach the dialogue band
            continue
        for card, (card_top, card_bottom) in card_boxes:
            if sign.start >= card.end or sign.end <= card.start:
                continue
            if top < card_bottom + GAP and bottom > card_top - GAP:
                hits.append(
                    {
                        "at": round(sign.start / 1000, 1),
                        "style": sign.style,
                        "family": family(sign.style),
                        "sign": [round(top), round(bottom)],
                        "card": [round(card_top), round(card_bottom)],
                    }
                )
                break
    return {
        "signs": len(signs),
        "cards": len(dialogue),
        "collisions": len(hits),
        "by_family": {
            "sign": sum(1 for h in hits if h["family"] == "sign"),
            "karaoke": sum(1 for h in hits if h["family"] == "karaoke"),
        },
        "playres": [play_w, play_h],
        "examples": hits[:3],
    }


def files_under(paths, patterns):
    found = []
    for path in paths:
        if os.path.isdir(path):
            for root, _dirs, names in os.walk(path):
                found.extend(os.path.join(root, n) for n in names if n.lower().endswith(_SUFFIXES))
        elif path.lower().endswith(_SUFFIXES):
            found.append(path)
    if patterns:
        found = [p for p in found if any(fnmatch.fnmatch(os.path.basename(p), pat) for pat in patterns)]
    return sorted(found)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="files or directories")
    parser.add_argument("--name", action="append", default=[], help="only basenames matching this glob")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--json", dest="json_path")
    args = parser.parse_args(argv)
    if not args.paths:
        parser.error("give at least one file or directory")

    paths = files_under(args.paths, args.name)
    if args.limit:
        paths = paths[: args.limit]
    rows = []
    scanned_signs = 0
    for path in paths:
        try:
            subs = pysubs2.load(path)
        except Exception as error:  # noqa: BLE001 - a file pysubs2 cannot read is reported
            print(f"skip {os.path.basename(path)}: {error}", file=sys.stderr)
            continue
        result = collision_count(subs)
        scanned_signs += result["signs"]
        if result["collisions"]:
            rows.append({"path": path, **result})
    total = sum(r["collisions"] for r in rows)
    signs = sum(r["by_family"]["sign"] for r in rows)
    karaoke = sum(r["by_family"]["karaoke"] for r in rows)
    print(f"files {len(paths)}  signs {scanned_signs}  sign-on-dialogue collisions {total}  in {len(rows)} files")
    print(f"  typeset signs {signs}   karaoke/OP/ED {karaoke}")
    for row in sorted(rows, key=lambda r: -r["collisions"])[:10]:
        print(f"  {row['collisions']:4d}  {os.path.basename(row['path'])[:80]}  playres {row['playres']}")
    if args.json_path:
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, indent=1)
        print(f"wrote {args.json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
