#!/usr/bin/env python3
"""Batch-mode repair sweep: repair N consecutive lines per request.

Free tiers meter REQUESTS, not tokens. If a free model can repair 5 lines per call with
the same gate pass rate, the daily quota buys 5x the episodes. This measures the quality
cost of batching against the single-line production prompt on the same lines.

Output rows have the same shape as free_sweep.py so report.py scores them identically.
"""

import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _REPO)
sys.path.insert(0, os.path.join(_REPO, "tools"))

import bakeoff as bf  # noqa: E402

from dubtitlerr.glossary import glossary  # noqa: E402

OR_URL = "https://openrouter.ai/api/v1/chat/completions"


def load_key(path="/config/secrets.json"):
    with open(path) as fh:
        doc = json.load(fh)
    return (doc.get("connections") or {}).get("openrouter-review", {}).get("api_key")


RULES = """You fix speech-recognition errors in English-dub subtitle lines.

Rules:
- You MUST fix: run-together sentences with missing punctuation, missing capitalisation at a \
sentence start, and obviously garbled ordinary words.
- You MUST NOT change any proper noun unless it is an obvious phonetic misspelling of a \
reference spelling given below.
- Never insert a name that is not already in the line. A given name or surname said alone \
stays alone; a full name stays full.
- Do NOT turn ordinary words into names. Keep wording and length almost identical.
- Lines that need no fix must be returned EXACTLY as given.

Example -> ASR line: it worked Now we run
Corrected line: It worked. Now we run.

Return ONLY a JSON array with one object per input line, in the same order:
[{"i": 1, "line": "<corrected line>"}, {"i": 2, "line": "<corrected line>"}, ...]
No prose, no markdown fences, no rule text.
"""


def batch_prompt(group, gloss, arc, ep, with_ref=True):
    names = bf.repair._glossary_terms(gloss, arc, ep)
    head = RULES + f"\nReference spellings (VERIFICATION ONLY - not a list to insert): {names}.\n\n"
    body = [f"Lines from {ep}:"]
    for n, t in enumerate(group, 1):
        body.append(f"{n}. ASR: {t['text']}")
        if with_ref and t["ref"]:
            body.append(f"   different translation for this moment: {t['ref']}")
    return head + "\n".join(body) + "\n"


def parse_reply(txt, n):
    """Accept a JSON array of objects or strings; fall back to numbered/plain lines."""
    s = (txt or "").strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    try:
        data = json.loads(s)
    except Exception:
        d = {}
        for line in s.splitlines():
            m = re.match(r"\s*(\d+)[.)]\s*(.+)", line)
            if m:
                d[int(m.group(1))] = m.group(2).strip()
        if not d:
            return None
        return [m_clean(d.get(i + 1, "")) for i in range(len(m))]
    if isinstance(data, dict) and "results" in data:
        data = data["results"]
    if not isinstance(data, list):
        return None
    out = []
    for item in data[:n] if len(data) >= n else data:
        if isinstance(item, dict):
            v = item.get("line") or item.get("text") or item.get("corrected") or ""
        else:
            v = str(item)
        out.append(m_clean(v))
    if len(out) < n:
        out += [""] * (n - len(out))
    return out


def m_clean(s):
    return (s or "").strip().strip('"').strip()


class Limiter:
    def __init__(self, per_min):
        self.per_min, self.lock, self.stamps = per_min, threading.Lock(), []

    def acquire(self):
        with self.lock:
            now = time.monotonic()
            self.stamps = [t for t in self.stamps if now - t < 60]
            if len(self.stamps) >= self.per_min:
                time.sleep(60 - (now - self.stamps[0]) + 0.05)
                now = time.monotonic()
                self.stamps = [t for t in self.stamps if now - t < 60]
            self.stamps.append(now)


def ask(model, prompt, key, lim, cfg):
    body = {
        "model": model,
        "temperature": 0,
        "max_tokens": cfg.get("max_tokens", 900),
        "messages": [{"role": "user", "content": prompt}],
    }
    body.update(cfg.get("extra_body") or {})
    use_key = os.environ.get(cfg["key_env"]) if cfg.get("key_env") else key
    headers = {"Content-Type": "application/json", "User-Agent": "DubTitlerr/batch"}
    if not cfg.get("no_key"):
        headers["Authorization"] = "Bearer " + use_key
    for attempt in range(3):
        lim.acquire()
        try:
            req = urllib.request.Request(cfg.get("url") or OR_URL, data=json.dumps(body).encode(), headers=headers)
            with urllib.request.urlopen(req, timeout=180) as r:
                d = json.load(r)
            return (d["choices"][0]["message"].get("content") or ""), None
        except urllib.error.HTTPError as e:
            detail = e.read().decode()[:200]
            if e.code == 429:
                if "per-day" in detail:
                    return "", "DAILY_LIMIT"
                time.sleep(20)
                continue
            if e.code == 400 and cfg.get("extra_body") and attempt == 0:
                body.pop("reasoning", None)
                continue
            return "", f"HTTP {e.code}"
        except Exception:  # noqa: BLE001
            time.sleep(3)
    return "", "error"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--refs-dir", default="./refs")
    ap.add_argument("--out", default="./results/batch_rows.jsonl")
    ap.add_argument("--group", type=int, default=5)
    ap.add_argument("--max-lines", type=int, default=370)
    ap.add_argument("--no-ref", action="store_true")
    ap.add_argument("--secrets", default="/config/secrets.json")
    ap.add_argument("--per-min", type=int, default=17)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-calls", type=int, default=100)
    a = ap.parse_args()

    key = load_key(a.secrets)
    gloss = glossary.load(os.path.join(a.refs_dir, "glossary.json"))
    by_ep = {}
    for name in sorted(os.listdir(a.refs_dir)):
        if name.startswith("S01E") and name.endswith(".json"):
            with open(os.path.join(a.refs_dir, name)) as fh:
                d = json.load(fh)
            rows = [
                dict(t, ep=d["episode"], arc=d.get("arc"))
                for t in d["targets"]
                if t.get("ref") and not bf.repair.skips_unanchored(t["ref"], gloss)
            ]
            rows.sort(key=lambda t: t["idx"])
            if rows:
                by_ep[d["episode"]] = rows
    # same target set as the single-line runs: first N anchored lines, episode round-robin
    ordered = []
    i = 0
    while any(i < len(v) for v in by_ep.values()):
        for ep in sorted(by_ep):
            if i < len(by_ep[ep]):
                ordered.append(by_ep[ep][i])
        i += 1
    ordered = ordered[: a.max_lines]
    ep_order = {}
    for t in ordered:
        ep_order.setdefault(t["ep"], []).append(t)
    groups = []
    for ep, rows in ep_order.items():
        for j in range(0, len(rows), a.group):
            groups.append((ep, rows[j : j + a.group]))

    cfgs = json.loads(a.models)
    work = [(c, g) for c in cfgs for g in groups]
    print(f"targets={len(ordered)} groups={len(groups)} work={len(work)}", flush=True)

    lim = Limiter(a.per_min)
    lock = threading.Lock()
    calls = {"n": 0}

    def run(item):
        cfg, (ep, group) = item
        if calls["n"] >= a.max_calls:
            return
        prompt = batch_prompt(group, gloss, group[0].get("arc"), ep, not a.no_ref)
        txt, err = ask(cfg.get("api_model") or cfg["model"], prompt, key, lim, cfg)
        parsed = parse_reply(txt, len(group)) if not err else None
        with lock:
            calls["n"] += 1
            if err == "DAILY_LIMIT":
                print("DAILY LIMIT", flush=True)
                raise SystemExit
            for n, t in enumerate(group):
                line = parsed[n] if parsed else ""
                row = {
                    "model": cfg.get("label") or cfg["model"],
                    "ep": ep,
                    "idx": t["idx"],
                    "orig": t["text"],
                    "ref": "" if a.no_ref else t["ref"],
                    "out": line,
                    "dur": (t["end"] - t["start"]) if t.get("end", 0) > t.get("start", 0) else None,
                    "error": err or (None if (parsed and line) else "parse"),
                    "latency_s": 0,
                    "batch": len(group),
                }
                if not row["error"]:
                    new = glossary.correct(line, gloss)[0]
                    row["new"] = new
                    row["inert"] = bf._norm(new) == bf._norm(t["text"])
                    row["name"] = bf.changed_a_name(t["text"], new)
                    row["borrow"] = False if a.no_ref else bf.repair.borrowed_from_ref(t["text"], new, t["ref"])
                    row["admitted"] = bf.repair.accept_repair(t["text"], new, row["ref"], row["dur"], gloss)
                with open(a.out, "a") as f:
                    f.write(json.dumps(row) + "\n")
            if calls["n"] % 10 == 0:
                print(f"  {calls['n']}/{len(work)} groups, last err={err}", flush=True)

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        list(ex.map(run, work))
    print("done", flush=True)


if __name__ == "__main__":
    main()
