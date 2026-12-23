#!/usr/bin/env python3
"""Archived vs new delivered dubtitles, scored against the dub captions (library test run, step 6).

The library test run archives every delivered file, then rebuilds the text tier with current code.
This tool scores both sides on the four scoreboard measures (docs/PLAN.md section 1) and counts what
changed, per show, marking any show clearly worse (plan rule 3). Archived episodes are grouped by
their archived ``text_version`` so outputs of different pipeline versions never pool.

Both sides are scored the same way: the ``Dubtitles`` events of each file, each word timed by spreading
it over its own card, inside the padded caption coverage. That is the presentation-level view of
the delivered file. It differs from score.py's D column, which inherits coverage from the repaired
cards, so compare the two sides here with each other, not with the scoreboard.

Counts only on stdout and in --out. Nothing here prints or stores subtitle text.

  python tools/gold/compare_runs.py --archive ARCHIVE --media-root ROOT --manifest ARCHIVE/manifest.tsv \\
      --candidates GOLD/candidates.json --cache GOLD/gold_cache --scores GOLD/scores_v4.json \\
      --db NEW_STORE_COPY.db [--config CONFIG_SNAPSHOT] [--out report.json]
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import statistics
import sys
from collections import Counter

try:
    from . import quality as q
    from . import score as g
    from . import stats
except ImportError:  # run as a script from tools/gold
    import quality as q
    import score as g
    import stats

OURS = (*g.DELIVERY_SUFFIXES, ".embedded.dubtitles.ass")


def read_events(path, pysubs2):
    """``[(start, end, text)]`` of our dialogue in one file: the Dubtitles style of an .ass (none if
    the file lacks it: a sourced file is not ours), every event of an .srt."""
    try:
        subs = pysubs2.load(path, encoding="utf-8")
    except Exception:  # noqa: BLE001 - an unreadable file is reported as missing, not fatal
        return None
    evs = g.delivered_dialogue(subs, os.path.splitext(path)[1].lower())
    return sorted(evs, key=lambda x: x[0]) or None


def find_file(video_rel, pysubs2, root):
    """The first of our files for this video under ``root`` (archive or media), by OURS order."""
    stem = os.path.splitext(video_rel)[0]
    for suf in OURS:
        p = os.path.join(root, stem + suf)
        if os.path.exists(p):
            evs = read_events(p, pysubs2)
            if evs:
                return p, evs
    return None, None


def load_manifest(path):
    """``{relative path: row}`` from the archive's manifest.tsv (header row; any column order)."""
    if not path or not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    key = next((k for k in ("path", "relative_path", "rel_path") if rows and k in rows[0]), None)
    return {r[key]: r for r in rows} if key else {}


def text_version_of(manifest, video_rel, old_path, archive):
    """The archived episode's text_version from the manifest: its sidecar's row, else its video's."""
    for rel in (os.path.relpath(old_path, archive) if old_path else None, video_rel):
        row = manifest.get(rel) if rel else None
        if row and row.get("text_version"):
            return str(row["text_version"])
    return "unknown"


glossary_names = g.glossary_names


def score_side(Lev, evs, gev, cov, ref, ref_rich, names, same=None):
    """Measures 1, 3 (and 2) and 4 for one side's events."""
    hyp = [w for s, e, t in evs for w in g.timed_words(s, e, t, cov)]
    hyp_rich = q.respell([x for s, e, t in evs for x in q.timed_rich(s, e, t, cov)], same)
    return {
        "W": g.wer_counts(Lev, hyp, ref),
        "Q": q.quality_counts(Lev, hyp_rich, ref_rich, names),
        "P": q.presentation_counts(evs),
    }


def changes(Lev, old, new):
    """What the rebuild changed: cards, words added/removed, and start shifts of cards whose text
    is unchanged (matched in order by exact normalised text)."""
    c = Counter(cards_old=len(old), cards_new=len(new))
    ow = [w for _s, _e, t in old for w in g.norm_words(t)]
    nw = [w for _s, _e, t in new for w in g.norm_words(t)]
    for op in Lev.editops(ow, nw):
        c["words_removed" if op.tag == "delete" else "words_added" if op.tag == "insert" else "words_replaced"] += 1
    ot = [" ".join(g.norm_words(t)) for _s, _e, t in old]
    nt = [" ".join(g.norm_words(t)) for _s, _e, t in new]
    shifts = []
    for op in Lev.opcodes(ot, nt):
        if op.tag == "equal":
            for k in range(op.src_end - op.src_start):
                shifts.append(new[op.dest_start + k][0] - old[op.src_start + k][0])
        else:
            c["cards_text_changed"] += max(op.src_end - op.src_start, op.dest_end - op.dest_start)
    c["cards_same_text"] = len(shifts)
    c["start_moved_0.1s"] = sum(abs(x) > 0.1 for x in shifts)
    c["start_later_0.5s"] = sum(x > 0.5 for x in shifts)
    c["start_earlier_0.5s"] = sum(x < -0.5 for x in shifts)
    return c, shifts


def scored_events(meta, cache, index, rt, pysubs2):
    """Use the reference paired with the saved offset, independent of either delivery."""
    for track in meta["tracks"]:
        if track.get("ok") and track["index"] == index:
            try:
                subs = pysubs2.load(os.path.join(cache, track["file"]), encoding="utf-8")
            except Exception:  # noqa: BLE001 - count unreadable references as missing
                return None
            return rt._dialogue_events(subs)
    return None


def compare(a, pysubs2, Lev, rt):
    scores = {r["stem"]: r for r in g._load_json(a.scores)}
    manifest = load_manifest(a.manifest)
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True) if a.db else None
    eps, skipped = [], Counter()
    for it in g._load_json(a.candidates):
        if g.is_original(it):
            skipped["english_original"] += 1
            continue
        video = it["video"]
        try:
            rel = os.path.relpath(video, a.media_root)
        except ValueError:
            skipped["outside_media_root"] += 1
            continue
        if rel.startswith(".."):
            skipped["outside_media_root"] += 1
            continue
        old_path, old = find_file(rel, pysubs2, a.archive)
        new_path, new = find_file(rel, pysubs2, a.media_root)
        if not old or not new:
            skipped["not_archived" if not old else "no_new_file"] += 1
            continue
        d = g.cache_dir(a.cache, it["stem"])
        mp = os.path.join(d, "meta.json")
        if not os.path.exists(mp):
            skipped["no_gold"] += 1
            continue
        score = scores.get(it["stem"], {})
        if score.get("gold_index") is None or score.get("gold_offset_s") is None:
            skipped["missing_scored_reference"] += 1
            continue
        events = scored_events(g._load_json(mp), d, score["gold_index"], rt, pysubs2)
        if not events:
            skipped["no_gold"] += 1
            continue
        off = float(score["gold_offset_s"])
        gev = [(e.start + off, e.end + off, e.text) for e in g.spoken_events(events)]
        cov = g.merge_intervals([(s - g.PAD, e + g.PAD) for s, e, _t in gev])
        ref = [w for _s, _e, t in gev for w in g.norm_words(t)]
        ref_rich = [x for _s, _e, t in gev for x in q.rich_words(t)]
        show = g.show_of(it["stem"])
        listed = glossary_names(a.config, show)
        names, same = q.caption_names(ref_rich, listed), q.same_names(ref_rich, listed)
        so, sn = (score_side(Lev, evs, gev, cov, ref, ref_rich, names, same) for evs in (old, new))
        if g.wer(sn["W"]) > g.SUSPECT_WER and g.wer(so["W"]) > g.SUSPECT_WER:
            skipped["suspect_gold"] += 1
            continue
        ch, shifts = changes(Lev, old, new)
        eps.append(
            {
                "show": show,
                "lane": g.recorded_lane(db, it["stem"]) if db is not None else None,
                "text_version": text_version_of(manifest, rel, old_path, a.archive),
                "old": so,
                "new": sn,
                "changes": dict(ch),
                "shift_median": statistics.median(shifts) if shifts else None,
            }
        )
    return eps, skipped


def _sum(eps, side, key):
    return sum((Counter(e[side][key]) for e in eps), Counter())


def _line(title, eps, check=False):
    wo, wn = _sum(eps, "old", "W"), _sum(eps, "new", "W")
    qo, qn = q.summary(_sum(eps, "old", "Q")), q.summary(_sum(eps, "new", "Q"))
    po, pn = _sum(eps, "old", "P"), _sum(eps, "new", "P")
    ch, lo, hi = stats.paired_ci(
        [(_errs(e["old"]["W"]), _errs(e["new"]["W"]), e["new"]["W"]["ref"]) for e in eps],
        groups=[e["show"] for e in eps],
    )
    better = sum(_errs(e["new"]["W"]) < _errs(e["old"]["W"]) for e in eps)
    worse = sum(_errs(e["new"]["W"]) > _errs(e["old"]["W"]) for e in eps)
    pct = lambda p: 100 * p["cards_ok"] / p["cards"] if p.get("cards") else float("nan")  # noqa: E731
    return (
        f"  {title[:34]:<34} eps {len(eps):>3}  words {100 * g.wer(wo):5.2f}% -> {100 * g.wer(wn):5.2f}% "
        f"({ch:+.2f}, {lo:+.2f} to {hi:+.2f}; better {better} worse {worse})  "
        f"names {q.fmt(qo['names'])} -> {q.fmt(qn['names'])}  "
        f"ends F1 {q.fmt(qo['end_f1'])} -> {q.fmt(qn['end_f1'])}  commas F1 {q.fmt(qo['comma_f1'])} -> {q.fmt(qn['comma_f1'])}  "
        f"capitals {q.fmt(qo['caps'])} -> {q.fmt(qn['caps'])}  presentation {pct(po):5.1f}% -> {pct(pn):5.1f}%"
        + ("  CLEARLY WORSE" if check and stats.clearly_worse(_errs(wo), _errs(wn), wn["ref"]) else "")
    )


def _errs(c):
    return c["sub"] + c["del"] + c["ins"]


def report(eps, skipped):
    print(f"episodes compared: {len(eps)}; skipped: {dict(skipped)}")
    if any(e.get("lane") is None for e in eps):
        print("WARNING: no --db given or incomplete source records. Unknown episodes are grouped separately.")
    blocks = (
        ("transcript episodes (whisper + repair)", [e for e in eps if e.get("lane") is False]),
        ("unknown source (excluded from transcript gains)", [e for e in eps if e.get("lane") is None]),
        ("built from dub captions by the removed lane (#479): not a transcript gain", [e for e in eps if e.get("lane")]),
    )
    for title, grp in blocks:
        if grp:
            _block(title, grp)


def _block(title, eps):
    print(f"\n==== {title}: archived -> new (plan rule 3: no show clearly worse)")
    for tv in sorted({e["text_version"] for e in eps}):
        sub = [e for e in eps if e["text_version"] == tv]
        print(f" archived text_version {tv}:")
        print(_line("ALL", sub))
        for show in sorted({e["show"] for e in sub}):
            print(_line(show, [e for e in sub if e["show"] == show], check=True))
    ch = sum((Counter(e["changes"]) for e in eps), Counter())
    print(
        f" what changed: cards {ch['cards_old']} -> {ch['cards_new']}, cards with changed text {ch['cards_text_changed']}, "
        f"words added {ch['words_added']} removed {ch['words_removed']} replaced {ch['words_replaced']}; "
        f"of {ch['cards_same_text']} same-text cards, start moved >0.1 s {ch['start_moved_0.1s']} "
        f"(later >0.5 s {ch['start_later_0.5s']}, earlier >0.5 s {ch['start_earlier_0.5s']})"
    )


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--archive", required=True, help="archive root (relative paths mirror the media root)")
    ap.add_argument("--media-root", required=True, help="the media root the candidates' video paths sit under")
    ap.add_argument("--manifest", default="", help="the archive's manifest.tsv (text_version per episode)")
    ap.add_argument("--candidates", required=True)
    ap.add_argument("--cache", required=True)
    ap.add_argument("--scores", required=True, help="score.py output with gold_index and gold_offset_s per episode")
    ap.add_argument("--config", default="", help="config snapshot with glossaries/ (glossary names join the names measure)")
    ap.add_argument("--db", default="", help="a copy of the new artifact store: old caption-lane builds are reported apart")
    ap.add_argument("--repo", default=None, help="a DubTitlerr checkout (default: the one holding this tool)")
    ap.add_argument("--out", default="", help="write per-episode counts as JSON (counts only)")
    a = ap.parse_args(argv)
    sys.path.insert(0, a.repo or g.REPO)
    import pysubs2
    from rapidfuzz.distance import Levenshtein as Lev

    from dubtitlerr.core import reftracks as rt

    eps, skipped = compare(a, pysubs2, Lev, rt)
    report(eps, skipped)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({"episodes": eps, "skipped": dict(skipped)}, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
