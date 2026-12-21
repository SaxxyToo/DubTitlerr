#!/usr/bin/env python3
"""Report which mechanical text rules would fire on real cards, before any of them is built.

Why this exists
---------------
Measure 3 (punctuation, grammar, capitalisation) is the weakest scoreboard row, and every
mechanical fix today is done by the repair model. Subtitle Edit ships 40 deterministic fixes
with a report-mode count each, so a user enables only the rules that pay; we had no equivalent
count, so any "let's add a mechanics pass" argument was an opinion. This tool produces the
number instead.

The control is the sourced-caption lane: a rule that fires on the official captions disagrees
with the target, so its count is not a defect count. Files carrying a ``Dubtitles`` style are
ours; everything else is read as reference.

Usage
-----
    python3 tools/mechanics_audit.py tests/fixtures/artifacts
    python3 tools/mechanics_audit.py /path/to/library --json /tmp/mechanics.json
    python3 tools/mechanics_audit.py FILE --examples 3 --quiet

Reads ``.ass``, ``.ssa``, ``.srt`` and ``.vtt`` through pysubs2. Nothing is written except the
optional JSON; no file is modified.
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pysubs2

from dubtitlerr.pipeline import mechanics

SUFFIXES = (".ass", ".ssa", ".srt", ".vtt")
OURS_STYLE = "Dubtitles"
# Styles that are never dialogue: a karaoke romaji syllable "i" is a glyph, and a sign's text is
# typeset per character. The pass will only ever see dialogue cards, so the audit must too --
# counting the rest is how the first library run reported 2.6% and meant 0.4%.
NON_DIALOGUE = re.compile(r"sign|op\b|ed\b|kara|lyric|song|title|credit|romaji|kanji|typeset", re.I)


def lane_of(path: str, subs: pysubs2.SSAFile) -> str:
    """``ours`` for our output, ``reference`` for the control lane.

    In the library the lanes are directories, so the style decides. The fixtures are one
    directory, where the sourced lane is named for what it is (``*_sourced.ass``) -- and it
    carries the same ``Dubtitles`` style as our own output, so the name has to win there.
    """
    name = os.path.basename(path).lower()
    if "sourced" in name:
        return "reference"
    if name.endswith(".srt"):
        # The .srt sidecar is only ever ours (``<stem>.eng.dubtitles.srt``, dialogue-only
        # episodes); a style cannot say so, because SRT carries none.
        return "ours"
    return "ours" if OURS_STYLE in subs.styles else "reference"


def files_under(paths: list[str], patterns: list[str] | None = None) -> list[str]:
    """Every subtitle file under ``paths``; ``patterns`` (fnmatch globs) filter by basename.

    The library keeps work files and backups beside the delivered sidecar (``.work``,
    ``.pre-gate-fix.bak``), and a season can hold other subtitle files entirely, so a name
    filter is how a scan says "delivered dubtitles only" instead of trusting the extension.
    """
    found: list[str] = []
    for path in paths:
        if os.path.isdir(path):
            for root, _dirs, names in os.walk(path):
                found.extend(os.path.join(root, name) for name in names if name.lower().endswith(SUFFIXES))
        elif path.lower().endswith(SUFFIXES):
            found.append(path)
    if patterns:
        found = [p for p in found if any(fnmatch.fnmatch(os.path.basename(p), pat) for pat in patterns)]
    return sorted(found)


def stamp(ms: int) -> str:
    seconds = max(0, ms) // 1000
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"


def scan(path: str, examples: int, seen: dict[tuple[str, str], list]) -> dict:
    """Count, per rule, the events a rule would change in one file."""
    subs = pysubs2.load(path, encoding="utf-8")
    lane = lane_of(path, subs)
    counts: Counter[str] = Counter()
    events = 0
    typeset = 0
    off_lane = 0
    dialogue_style = OURS_STYLE in subs.styles
    for event in subs.events:
        if event.is_comment or not (event.text or "").strip():
            continue
        style = event.style or ""
        # With our dialogue style present, its name decides -- the name heuristic must not run
        # against it ("Dubtitles" contains "title"). Without it (a file we did not write), fall
        # back to the style-name heuristic.
        if (dialogue_style and style != OURS_STYLE) or (not dialogue_style and NON_DIALOGUE.search(style)):
            off_lane += 1
            continue
        events += 1
        if mechanics.is_typeset(event.text):
            typeset += 1
        for rule, (before, after) in mechanics.audit(event.text).items():
            counts[rule] += 1
            bag = seen.setdefault((lane, rule), [])
            if len(bag) < examples:
                bag.append(
                    {
                        "file": os.path.basename(path),
                        "at": stamp(event.start),
                        "before": before.strip()[:120],
                        "after": after.strip()[:120],
                    }
                )
    return {"path": path, "lane": lane, "events": events, "typeset": typeset, "off_lane": off_lane, "rules": dict(counts)}


def report(rows: list[dict], examples: dict[tuple[str, str], list], quiet: bool) -> None:
    totals: dict[str, Counter[str]] = defaultdict(Counter)
    events: dict[str, int] = defaultdict(int)
    typeset: dict[str, int] = defaultdict(int)
    off_lane: dict[str, int] = defaultdict(int)
    for row in rows:
        totals[row["lane"]].update(row["rules"])
        events[row["lane"]] += row["events"]
        typeset[row["lane"]] += row.get("typeset", 0)
        off_lane[row["lane"]] += row.get("off_lane", 0)

    for lane in ("ours", "reference"):
        if not totals.get(lane) and not events.get(lane):
            continue
        label = "ours (delivered)" if lane == "ours" else "reference (source captions)"
        print(f"\n== {label}: {events[lane]} events in {sum(1 for r in rows if r['lane'] == lane)} files")
        if typeset[lane]:
            print(
                f"   ({typeset[lane]} events are per-character typesetting and are not checked:"
                f" {typeset[lane] / events[lane]:.1%})"
            )
        if not totals[lane]:
            print("   no rule fires")
            continue
        print(f"   {'rule':<26}{'events':>7}{'share':>8}   first example")
        for rule, count in totals[lane].most_common():
            share = f"{count / max(1, events[lane]):.1%}"
            example = (examples.get((lane, rule)) or [{}])[0]
            where = f"{example.get('file', '')} @{example.get('at', '')}" if example else ""
            detail = f"{example.get('before', '')!r} -> {example.get('after', '')!r}" if example else ""
            mark = "" if mechanics.applies(rule) else " !"
            print(f"   {rule:<26}{count:>7}{share:>8}{mark:<2} {where} {detail}")

    quiet or print(f"\nscanned {len(rows)} files, {sum(events.values())} events")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__ and __doc__.splitlines()[0])
    parser.add_argument("paths", nargs="*", help="files or directories to scan")
    parser.add_argument("--json", dest="json_path", help="write the full result here")
    parser.add_argument("--examples", type=int, default=2, help="examples kept per rule (default 2)")
    parser.add_argument("--quiet", action="store_true", help="totals only, no per-rule table")
    parser.add_argument("--list-rules", action="store_true", help="print the audited rules and what each fixes")
    parser.add_argument("--name", action="append", default=[], help="only basenames matching this glob (repeatable)")
    parser.add_argument("--limit", type=int, default=0, help="scan at most this many files")
    args = parser.parse_args(argv)

    if args.list_rules:
        width = max(len(name) for name in mechanics.rule_names())
        for rule in mechanics.RULES:
            mark = " " if rule.applies else "!"
            print(f"{mark} {rule.name:<{width}}  {rule.why}")
        print("  (! = report only: fires on a defect the rule cannot repair)")
        print(f"{mechanics.ITALIC_RULE:<{width}}  an \\i1 or <i> with no matching off tag")
        return 0

    if not args.paths:
        parser.error("give at least one file or directory")

    examples: dict[tuple[str, str], list] = defaultdict(list)
    rows = []
    paths = files_under(args.paths, args.name)
    if args.limit:
        paths = paths[: args.limit]
    for path in paths:
        try:
            rows.append(scan(path, args.examples, examples))
        except Exception as error:  # noqa: BLE001 - a file pysubs2 cannot read is reported, not fatal
            print(f"skip {os.path.basename(path)}: {error}", file=sys.stderr)

    report(rows, examples, args.quiet)
    if args.json_path:
        payload = {
            "files": rows,
            "examples": {f"{lane}/{rule}": hits for (lane, rule), hits in examples.items()},
        }
        with open(args.json_path, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=1)
        print(f"wrote {args.json_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
