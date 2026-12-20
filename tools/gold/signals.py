#!/usr/bin/env python3
"""Answer-key-free signals for every episode, the gold set's and the rest (plan section 1).

Most episodes carry no dub captions, so nothing scores their text. These signals need no answer
key and catch a change that only fits the gold set (plan rule 3): run the report on an artifact
store from before a change and one from after, and every show whose signals drift past the
DRIFT_* limits is marked. Gold-set episodes are reported in their own block, so the non-gold block
is the one that answers "did it carry over?".

Signals, per show:

* **text source:** episodes on the caption lane, on the transcript, or from before the lane (#360);
* **ASR confidence:** mean word probability, and the share of words under LOW_PROB;
* **words per minute** of audio: a fall points at words the transcription dropped;
* **repair:** low-confidence target cards per 100 cards, and the share of them with no
  translation reference to work from;
* **failures:** episodes failed or parked;
* **presentation** (with ``--media-root``): measure 4 on our delivered dialogue, read-only.

Counts only on stdout and in ``--out``. Nothing here prints or stores subtitle text.

  python tools/gold/signals.py --db COPY.db --candidates GOLD/candidates.json [--old-db OLD_COPY.db]
      [--media-root / --old-media-root ARCHIVE] [--out signals.json]
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import compare_runs as cr  # noqa: E402
import quality as q  # noqa: E402
import score as g  # noqa: E402

LOW_PROB = 0.5  # a word whisper gave less than even odds
# A show drifts when, between the old and the new store, any of these moves the wrong way by at
# least this much. Starting rules, not fitted.
DRIFT_LOW_PTS = 2.0  # low-confidence word share, points up
DRIFT_WPM_PCT = 5.0  # words per minute, percent down
DRIFT_TARGET_PTS = 3.0  # repair targets per 100 cards, up
DRIFT_PRES_PTS = 1.0  # presentation, points down
DRIFT_FAIL = 1  # failed or parked episodes, up


def _json(db, stem, kind):
    try:
        return json.loads(g.load_text(db, stem, kind) or "null")
    except ValueError:
        return None


def episode_signals(db, stem, media_root=None, pysubs2=None):
    """Counts for one episode from the artifact store (and its delivered file, if asked)."""
    c = Counter(episodes=1)
    if g.load_text(db, stem, "fail") is not None or g.load_text(db, stem, "parked") is not None:
        c["failed"] += 1
    src = _json(db, stem, "text-source")
    c["lane" if isinstance(src, dict) and src.get("source") == "dub-captions" else "asr" if src else "pre_lane"] += 1
    words = _json(db, stem, "words") or {}
    probs = [w.get("prob") for w in words.get("words") or [] if isinstance(w.get("prob"), (int, float))]
    c["words"] += len(probs)
    c["prob_sum_x1000"] += round(1000 * sum(probs))
    c["low_prob"] += sum(p < LOW_PROB for p in probs)
    c["audio_s"] += round(float(words.get("audio_duration") or 0))
    conf = _json(db, stem, "conf") or []
    c["cards"] += len(conf)
    rs = _json(db, stem, "repair-summary") or {}
    c["targets"] += int(rs.get("targets") or 0)
    c["no_ref"] += int(rs.get("skipped_no_ref") or 0)
    if media_root is not None and pysubs2 is not None:
        evs = delivered_events(media_root, stem, pysubs2)
        if evs:
            c["delivered"] += 1
            c.update({"p_" + k: v for k, v in q.presentation_counts(evs).items()})
    return c


STEM_PREFIX = "/media"  # where the pipeline sees the media share; --media-root replaces it


def delivered_events(media_root, stem, pysubs2):
    """Our delivered dialogue for ``stem``, the first of compare_runs.OURS that has any.

    ``stem`` is the pipeline's path; its STEM_PREFIX is swapped for ``media_root``."""
    rel = stem[len(STEM_PREFIX) :] if stem.startswith(STEM_PREFIX + "/") else stem
    base = os.path.join(media_root, rel.lstrip("/"))
    for suf in cr.OURS:
        evs = cr.read_events(base + suf, pysubs2) if os.path.exists(base + suf) else None
        if evs:
            return evs
    return None


def summary(c):
    """Rates from a show's (or a block's) summed counts; None where the denominator is empty."""

    def ratio(a, b, k=100.0):
        return k * a / b if b else None

    return {
        "episodes": c["episodes"],
        "lane": c["lane"],
        "asr": c["asr"],
        "pre_lane": c["pre_lane"],
        "failed": c["failed"],
        "mean_prob": ratio(c["prob_sum_x1000"], 1000 * c["words"], 1.0),
        "low_prob_pct": ratio(c["low_prob"], c["words"]),
        "wpm": ratio(c["words"], c["audio_s"], 60.0),
        "targets_per_100": ratio(c["targets"], c["cards"]),
        "no_ref_pct": ratio(c["no_ref"], c["targets"]),
        "delivered": c["delivered"],
        "presentation_pct": ratio(c["p_cards_ok"], c["p_cards"]),
    }


def drift(old, new):
    """The signals of one show that moved the wrong way past the DRIFT_* limits."""
    out = []

    def moved(key, limit, worse_if_up=True, pct=False):
        a, b = old.get(key), new.get(key)
        if a is None or b is None:
            return
        d = (b - a) / a * 100 if pct and a else b - a
        if (d if worse_if_up else -d) >= limit:
            out.append(key)

    moved("low_prob_pct", DRIFT_LOW_PTS)
    moved("wpm", DRIFT_WPM_PCT, worse_if_up=False, pct=True)
    moved("targets_per_100", DRIFT_TARGET_PTS)
    moved("presentation_pct", DRIFT_PRES_PTS, worse_if_up=False)
    if new["failed"] - old["failed"] >= DRIFT_FAIL:
        out.append("failed")
    return out


def collect(db_path, gold, media_root=None, pysubs2=None):
    """``{"gold"|"non-gold": {show: Counter}}`` for every episode with stored words."""
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    stems = [r[0] for r in db.execute("SELECT DISTINCT stem FROM artifacts WHERE kind='words'")]
    blocks = {"gold": {}, "non-gold": {}}
    for stem in sorted(stems):
        block = blocks["gold" if stem in gold else "non-gold"]
        block.setdefault(g.show_of(stem), Counter()).update(episode_signals(db, stem, media_root, pysubs2))
    return blocks


def _fmt(v, spec=".1f"):
    return "-" if v is None else format(v, spec)


def _line(label, s, flags=None):
    return (
        f"  {label[:30]:30} eps {s['episodes']:4}  lane {s['lane']:3} asr {s['asr']:3} pre-lane {s['pre_lane']:4}  "
        f"failed {s['failed']:2}  prob {_fmt(s['mean_prob'], '.3f')}  low {_fmt(s['low_prob_pct'])}%  "
        f"wpm {_fmt(s['wpm'])}  targets/100 {_fmt(s['targets_per_100'])}  no-ref {_fmt(s['no_ref_pct'])}%  "
        f"presentation {_fmt(s['presentation_pct'])}% ({s['delivered']} files)"
        + (f"  DRIFT: {', '.join(flags)}" if flags else "")
    )


def report(new, old=None):
    """Print each block, per show, with drift marks when ``old`` is given. Returns the drifted shows."""
    drifted = {}
    for name in ("non-gold", "gold"):
        shows = new.get(name) or {}
        if not shows:
            continue
        total = sum(shows.values(), Counter())
        print(f"\n==== {name}: {total['episodes']} episodes, {len(shows)} shows")
        print(_line("ALL", summary(total)))
        for sh in sorted(shows):
            flags = None
            if old is not None and sh in (old.get(name) or {}):
                flags = drift(summary(old[name][sh]), summary(shows[sh]))
                if flags:
                    drifted.setdefault(name, []).append(sh)
            print(_line(sh, summary(shows[sh]), flags))
    if old is not None:
        for name in ("non-gold", "gold"):
            print(f"{name}: shows drifted {len(drifted.get(name, []))}")
    return drifted


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", required=True, help="a copy of the artifact store (never the live one over NFS)")
    ap.add_argument("--old-db", default="", help="a copy from before the change, to mark drift")
    ap.add_argument("--candidates", required=True, help="gold candidates.json: these stems form the gold block")
    ap.add_argument(
        "--media-root",
        default=None,
        help=f"read delivered files for presentation, read-only: the folder the pipeline sees as {STEM_PREFIX}",
    )
    ap.add_argument("--old-media-root", default=None, help="where the old delivered files are (e.g. the archive root)")
    ap.add_argument("--repo", default=None, help="a DubTitlerr checkout (default: the one holding this tool)")
    ap.add_argument("--out", default="", help="write per-show counts as JSON (counts only)")
    a = ap.parse_args(argv)
    pysubs2 = None
    if a.media_root is not None or a.old_media_root is not None:
        sys.path.insert(0, a.repo or g.REPO)
        import pysubs2
    gold = {c["stem"] for c in g._load_json(a.candidates)}
    new = collect(a.db, gold, a.media_root, pysubs2)
    old = collect(a.old_db, gold, a.old_media_root, pysubs2) if a.old_db else None
    report(new, old)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump({k: {sh: dict(c) for sh, c in v.items()} for k, v in new.items()}, f, indent=1)
    return 0


if __name__ == "__main__":
    sys.exit(main())
