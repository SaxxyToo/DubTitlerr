#!/usr/bin/env python3
"""Fit ``data/break_weights.json``: where official dub captions start a new card (#650).

Every pair of neighbouring words that our transcript and the captions both have, next to each other, is one
example: did the captions start a new card between them? The facts about the place come from
``dubtitlerr/pipeline/breaks.py``, the code that uses the weights, so the two cannot drift apart.

The printed test is honest about new shows: each show is judged by weights fitted on the other shows only.
The written weights are fitted on all of them. Shows made in English are left out: their captions follow
the script, not a dub.

Counts only. Nothing here prints or stores subtitle text. Needs numpy.

  uv run --with numpy python tools/gold/fit_breaks.py --db artifacts.db --candidates candidates.json --cache gold_cache [--write]
"""

import argparse
import json
import os
import sqlite3
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pysubs2
import score as g
from rapidfuzz.distance import Levenshtein

from dubtitlerr.core import reftracks
from dubtitlerr.core.data_lists import DATA_DIR
from dubtitlerr.pipeline import breaks, presentation, word_span

RIDGE = 1.0  # a light pull towards zero: a fact seen a handful of times gets no big weight


def examples(db, item, cache):
    """``[(facts, official break?)]`` for one episode, or [] without dub captions."""
    stem = item["stem"]
    try:
        doc = json.loads(g.load_text(db, stem, "words"))
    except (TypeError, ValueError):
        return []
    mapped = g.cache_dir(cache, stem)
    with open(os.path.join(mapped, "meta.json"), encoding="utf-8") as f:
        meta = json.load(f)
    gold = g.pick_gold(meta, mapped, " ".join(w["text"] for w in doc["words"]), reftracks, pysubs2)
    if not gold:
        return []
    silence = g.load_text(db, stem, "silence")
    words = presentation.clean_word_times(word_span.sanitise(doc["words"]), json.loads(silence)["regions"] if silence else [])
    words, _ = presentation.repair_word_times([w for w in words if w["start"] is not None and w["end"] is not None])
    toks = [w["text"].strip() for w in words]
    ours = [(n, i) for i, t in enumerate(toks) for n in g.norm_words(t)]
    captions = sorted((e.start, e.end, e.text) for e in g.spoken_events(gold["events"]))
    theirs = [(n, c) for c, (_, _, text) in enumerate(captions) for n in g.norm_words(text)]
    same = {}
    for op in Levenshtein.opcodes([n for n, _ in ours], [n for n, _ in theirs]):
        if op.tag == "equal":
            same.update(zip(range(op.src_start, op.src_end), range(op.dest_start, op.dest_end), strict=True))
    out = []
    places = breaks.places(toks, [(w["start"], w["end"]) for w in words])
    for k in range(1, len(ours)):
        i = ours[k][1]
        if i == ours[k - 1][1] + 1 and k in same and same.get(k - 1) == same[k] - 1:
            out.append((places[i - 1], theirs[same[k]][1] != theirs[same[k] - 1][1]))
    return out


def fit(x, y, ridge=RIDGE):
    """Logistic regression by Newton's method; column 0 is the constant and is not pulled to zero."""
    w, pull = np.zeros(x.shape[1]), np.full(x.shape[1], ridge)
    pull[0] = 1e-6
    for _ in range(50):
        p = 1 / (1 + np.exp(-np.clip(x @ w, -30, 30)))
        step = np.linalg.solve((x * (p * (1 - p))[:, None]).T @ x + np.diag(pull), x.T @ (y - p) - pull * w)
        w += step
        if np.abs(step).max() < 1e-6:
            break
    return w


def f1(said, true):
    hit = int((said & true).sum())
    return 200 * hit / max(1, int(said.sum() + true.sum()))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    for k in ("--db", "--candidates", "--cache"):
        ap.add_argument(k, required=True)
    ap.add_argument("--write", action="store_true", help=f"write data/{breaks.WEIGHTS_FILE}")
    ap.add_argument("--held-out", metavar="FILE", help="write the weights fitted without each show here, for a fair test")
    a = ap.parse_args(argv)
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    with open(a.candidates, encoding="utf-8") as f:
        items = [i for i in json.load(f) if not g.is_original(i)]
    rows = [(g.show_of(i["stem"]), *e) for i in items for e in examples(db, i, a.cache)]
    if not rows:
        ap.error("no episode has both a transcript and dub captions")
    names = ["always", *sorted({k for _, facts, _ in rows for k in facts})]
    column = {k: n for n, k in enumerate(names)}
    x, y, shows = np.zeros((len(rows), len(names))), np.array([r[2] for r in rows]), np.array([r[0] for r in rows])
    x[:, 0] = 1
    for n, (_, facts, _) in enumerate(rows):
        for k, v in facts.items():
            x[n, column[k]] = v
    said, without = np.zeros(len(rows), bool), {}
    for show in sorted(set(shows)):
        own = shows == show
        w = fit(x[~own], y[~own])
        said[own] = x[own] @ w > 0
        without[show] = dict(zip(names, w.round(3).tolist(), strict=True))
        print(f"{show[:40]:42s} places {own.sum():6d}  breaks {int(y[own].sum()):5d}  right {f1(said[own], y[own]):.1f}")
    print(
        f"{len(set(shows))} shows, {len(rows)} places, {len(names)} weights: right (F1) on shows not fitted on {f1(said, y):.1f}"
    )
    if a.held_out:
        with open(a.held_out, "w", encoding="utf-8") as f:
            json.dump(without, f)
    if a.write:
        doc = {
            "about": "Learned from official dub captions by tools/gold/fit_breaks.py. Do not edit by hand.",
            "shows": len(set(shows)),
            "places": len(rows),
            "right_on_new_shows": round(f1(said, y), 1),
            "weights": dict(zip(names, fit(x, y).round(3).tolist(), strict=True)),
        }
        (DATA_DIR / breaks.WEIGHTS_FILE).write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
        print(f"wrote data/{breaks.WEIGHTS_FILE}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
