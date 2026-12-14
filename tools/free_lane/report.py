#!/usr/bin/env python3
"""Final table + hand-judge dump for the 2026-12-08 OpenRouter free-model sweep."""

import json
import re
import sys
from collections import defaultdict

WORD = re.compile(r"[A-Za-z']+")
SKIP = {"openai/gpt-oss-120b"}  # 402 control (no credits on this key)


def norm(s):
    return " ".join((s or "").split()).lower()


def apos(s):
    return (s or "").replace("\u2019", "'").replace("\u2018", "'")


def wl(s):
    return WORD.findall(apos(s).lower())


def classify(r):
    o, n = r.get("orig") or "", r.get("new") or r.get("out") or ""
    if r.get("error"):
        return "error"
    if norm(o) == norm(n):
        return "inert"
    if norm(apos(o)) == norm(apos(n)):
        return "glyph"
    if wl(o) == wl(n):
        return "surface"
    if r.get("borrow"):
        return "borrow"
    return "edit"


def load(path):
    rows = {}
    with open(path) as fh:
        for line in fh:
            if not line.strip():
                continue
            r = json.loads(line)
            if r["model"] in SKIP:
                continue
            rows[(r["model"], r["ep"], r["idx"])] = r
    return list(rows.values())


def main(path):
    rows = load(path)
    by = defaultdict(list)
    for r in rows:
        by[r["model"]].append(r)
    print(
        f"{'model':<44} {'rows':>5} {'gate':>5} {'err':>5} {'ship':>5} {'ship%':>6} {'inert%':>7} "
        f"{'glyph':>6} {'breach':>7} {'EDIT':>5} {'name':>5} {'s/req':>6}"
    )

    def _judged(rows_):
        # Rows the harness actually put through the gate. free_sweep leaves ``admitted`` off a
        # row whose card duration is unknown, and counting those as "did not ship" understated
        # ship% and distorted inert% in exactly the columns the docs quote.
        return [r for r in rows_ if "admitted" in r]

    def _rate(kv):
        j = _judged(kv[1])
        return sum(1 for r in j if r.get("admitted")) / max(1, len(j))

    rank = sorted(by.items(), key=lambda kv: -_rate(kv))
    for m, rs in rank:
        ok = [r for r in rs if not r.get("error")]
        judged = _judged(ok)
        adm = [r for r in judged if r.get("admitted")]
        k = defaultdict(int)
        for r in adm:
            k[classify(r)] += 1
        lat = [r["latency_s"] for r in ok if r.get("latency_s") is not None]
        n = max(1, len(judged))
        print(
            f"{m:<44} {len(rs):>5} {len(judged):>5} {len(rs) - len(ok):>5} {len(adm):>5} {100 * len(adm) / n:>5.1f}% "
            f"{100 * sum(1 for r in judged if r.get('inert')) / n:>6.1f}% {k['glyph']:>6} {k['borrow']:>7} "
            f"{k['edit'] + k['surface']:>5} {sum(1 for r in adm if r.get('name')):>5} {sum(lat) / max(1, len(lat)):>6.1f}"
        )
    if len(sys.argv) > 2:
        dump(rows, sys.argv[2])


def dump(rows, model):
    adm = [r for r in rows if r["model"] == model and r.get("admitted")]
    adm.sort(key=lambda r: (r["ep"], r["idx"]))
    print(f"\n=== HAND-JUDGE DUMP: {model} — {len(adm)} admitted edits ===")
    for r in adm:
        kind = classify(r)
        print(f"[{r['ep']} {r['idx']} {kind}{' NAME' if r.get('name') else ''}]")
        print(f"  orig: {r['orig']}")
        print(f"  new : {r.get('new')}")
        print(f"  ref : {r['ref'][:120]}")


if __name__ == "__main__":
    main(sys.argv[1])
