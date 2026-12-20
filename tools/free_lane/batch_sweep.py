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


RULES = """You repair numbered speech-recognition (ASR) lines from one episode of an English dub.

Rules for every line:
- Fix run-together sentences, missing punctuation, missing capitalisation at a sentence
  start, and obviously garbled ordinary words.
- Change a proper noun only when it is a clear misspelling of a REF spelling listed with
  that line.
- Never insert a name that is not already in the line. Keep wording and length almost
  identical.
- A line that needs no fix comes back EXACTLY as given.
- A REF line is a DIFFERENT translation of the same moment. Use it only to confirm a name
  or a garbled word. Never copy its wording and never include it in your output.

Output one JSON array, one object per input line, in input order, nothing else:
[{"i": 1, "line": "<corrected line>"}, {"i": 2, "line": "<corrected line>"}]
"""


def batch_prompt(group, gloss, arc, ep, with_ref=True):
    names = bf.repair._glossary_terms(gloss, arc, ep)
    head = RULES + f"\nCorrect spellings (verification only, not a list to insert): {names}.\n\n"
    body = [f"LINES from {ep} (format: <n> | line, <n>R| reference):"]
    for n, t in enumerate(group, 1):
        body.append(f"{n} | {t['text']}")
        ref = t["ref"]
        if ref and os.environ.get("REPAIR_REF_SCOPE", "") not in ("", "0"):
            from dubtitlerr.pipeline.repair_reference import ref_for_prompt

            ref = ref_for_prompt(t["text"], ref, gloss)
        if with_ref and ref:
            body.append(f"{n}R| {ref}")
    return head + "\n".join(body) + "\n"


def parse_reply(txt, n):
    """A list of ``n`` cleaned lines in index order, or None when the reply is unusable.

    Mirrors ``dubtitlerr.pipeline.repair_batch.parse`` deliberately, because production FALLS
    BACK to per-line requests on anything it rejects: a reply this tool scores but production
    discards makes every batching number here optimistic. So a row must carry its own ``i``,
    the indices must be unique and cover 1..n, and each line must be a string.

    Two defects this replaces: the numbered-list fallback called ``len()`` on the last
    ``re.Match`` (``TypeError``, killing the run), and the JSON path mapped replies
    positionally, so a reordered array was scored against the wrong originals.
    """
    s = (txt or "").strip()
    s = re.sub(r"^```(?:json)?|```$", "", s, flags=re.M).strip()
    try:
        data = json.loads(s)
    except Exception:  # noqa: BLE001
        # A numbered plain-text reply is still evidence, but only a complete one can be
        # scored: a partial group has no honest per-line answer for the gaps.
        d = {}
        for line in s.splitlines():
            m = re.match(r"\s*(\d+)[.)]\s*(.+)", line)
            if m:
                d[int(m.group(1))] = m.group(2).strip()
        if sorted(d) != list(range(1, n + 1)):
            return None
        return [m_clean(d[i]) for i in range(1, n + 1)]
    if isinstance(data, dict) and "results" in data:
        data = data["results"]
    if not isinstance(data, list):
        return None
    by_i = {}
    for item in data:
        if not isinstance(item, dict):
            return None
        try:
            i = int(item["i"])
        except (KeyError, TypeError, ValueError):
            return None
        v = item.get("line") or item.get("text") or item.get("corrected") or ""
        if not isinstance(v, str) or not 1 <= i <= n or i in by_i:
            return None
        by_i[i] = m_clean(v)
    return [by_i[i] for i in range(1, n + 1)] if len(by_i) == n else None


def gate(orig, new, ref, dur, gloss, prev, nxt):
    """The shipping bar production applies, including the cue context it supplies.

    ``repair.process`` passes ``prev_text``/``next_text`` into ``accept_repair``; omitting them
    silently disabled ``style:continuation-cap`` and ``style:continuation-break``, so every
    admitted rate this tool reported was measured against a weaker gate than the one that
    decides delivery.
    """
    return bf.repair.accept_repair(orig, new, ref, dur, gloss, prev_text=prev, next_text=nxt)


def m_clean(s):
    s = (s or "").strip().strip('"').strip()
    # Models sometimes echo the "n | " / "nR| " numbering from the prompt.
    return re.sub(r"^\s*\d+\s*R?\s*\|\s*", "", s)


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
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--models", help="JSON list of model configs")
    src.add_argument("--models-file", help="path to a JSON list of model configs")
    ap.add_argument("--refs-dir", default="./refs")
    ap.add_argument("--out", default="./results/batch_rows.jsonl")
    ap.add_argument("--group", type=int, default=5)
    ap.add_argument("--max-lines", type=int, default=370)
    ap.add_argument("--no-ref", action="store_true")
    ap.add_argument("--secrets", default="/config/secrets.json")
    ap.add_argument("--key-env", default="", help="read the default API key from this env var instead of --secrets")
    ap.add_argument("--per-min", type=int, default=17)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--max-calls", type=int, default=100)
    a = ap.parse_args()

    if a.models_file:
        with open(a.models_file) as fh:
            cfgs = json.load(fh)
    else:
        cfgs = json.loads(a.models)
    # A --key_env endpoint carries its own key (Google, Cloudflare); only ask for the
    # OpenRouter secrets file when at least one endpoint needs it.
    if a.key_env:
        key = os.environ.get(a.key_env, "")
        if not key:
            sys.exit(f"--key-env {a.key_env} is empty")
    elif any(c.get("key_env") for c in cfgs):
        key = ""
    else:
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
                    row["admitted"] = gate(t["text"], new, row["ref"], row["dur"], gloss, t.get("prev", ""), t.get("next", ""))
                with open(a.out, "a") as f:
                    f.write(json.dumps(row) + "\n")
            if calls["n"] % 10 == 0:
                print(f"  {calls['n']}/{len(work)} groups, last err={err}", flush=True)

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        list(ex.map(run, work))
    print("done", flush=True)


if __name__ == "__main__":
    main()
