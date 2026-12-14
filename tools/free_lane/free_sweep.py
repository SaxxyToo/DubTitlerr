#!/usr/bin/env python3
"""DubTitlerr repair bakeoff against OpenRouter free models (2026-12-08 sweep).

Reuses production's own prompt + gate (repair.build_prompt / repair.accept_repair via
tools/bakeoff helpers), so every free model is judged on exactly the lines and the
shipping bar production uses.

Runs in the dubtitlerr container:
  - reads the OpenRouter key from --secrets (default /config/secrets.json)
  - reads anchored refs from --refs-dir (default ./refs)
  - appends one JSON row per (model, episode, idx) to --out-dir/rows.jsonl
  - global rate limiter: free tier is 20 req/min per account; default 17/min
  - graceful stop when the free-model daily budget is nearly spent

Stages:
  screen : every chat-capable free model on N spread targets of S01E01
  deep   : named models on all 406 anchored lines (12 episodes), round-robin by episode

Resume-safe: a (model, episode, idx) already present in rows.jsonl is skipped, so a
screen row counts toward the deep run for that model.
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

CONF = "/config"  # the container's mounted config dir; override --secrets for elsewhere
OR_URL = "https://openrouter.ai/api/v1/chat/completions"
KEY_URL = "https://openrouter.ai/api/v1/key"


def load_key(path="/config/secrets.json"):
    with open(path) as fh:
        doc = json.load(fh)
    conns = doc.get("connections") or {}
    for name in ("openrouter-review", "openrouter-decide"):
        c = conns.get(name) or {}
        if c.get("api_key"):
            return c["api_key"]
    sys.exit("no OpenRouter key in /config/secrets.json connections")


class RateLimiter:
    """Token bucket: at most `per_min` requests in any 60 s window, shared by all threads."""

    def __init__(self, per_min):
        self.per_min = per_min
        self.lock = threading.Lock()
        self.calls = 0
        self.stamps = []

    def acquire(self):
        with self.lock:
            now = time.monotonic()
            self.stamps = [t for t in self.stamps if now - t < 60.0]
            if len(self.stamps) >= self.per_min:
                wait = 60.0 - (now - self.stamps[0]) + 0.05
            else:
                wait = 0.0
            if wait > 0:
                time.sleep(wait)
                now = time.monotonic()
                self.stamps = [t for t in self.stamps if now - t < 60.0]
            self.stamps.append(now)
            self.calls += 1
            return self.calls


def free_remaining(key):
    req = urllib.request.Request(KEY_URL, headers={"Authorization": "Bearer " + key})
    with urllib.request.urlopen(req, timeout=30) as r:
        info = json.load(r)["data"]
    fm = info.get("free_model_daily_requests") or {}
    return fm.get("remaining"), info


def post(url, body, key=None, timeout=150):
    headers = {"Content-Type": "application/json", "User-Agent": "DubTitlerr/repair"}
    if key:
        headers["Authorization"] = "Bearer " + key
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def one_call(model, prompt, key, limiter, cfg):
    """One request with a bounded retry ladder. Returns (text, latency, error_kind)."""
    variants = []
    body0 = {
        "temperature": 0,
        "max_tokens": cfg.get("max_tokens", 300),
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }
    extra = cfg.get("extra_body") or {}
    variants.append({**body0, **extra})
    if extra:
        variants.append(dict(body0))  # provider rejects the reasoning knob -> plain body

    last_err = None
    for attempt in range(3):
        for body in variants if attempt == 0 else variants[:1]:
            limiter.acquire()
            t0 = time.monotonic()
            try:
                use_key = os.environ.get(cfg["key_env"]) if cfg.get("key_env") else key
                resp = post(cfg.get("url") or OR_URL, body, None if cfg.get("no_key") else use_key)
                ch = resp["choices"][0]
                txt = (ch["message"].get("content") or "").strip()
                txt = bf._first_line(txt) if txt else ""
                if not txt:
                    if ch.get("finish_reason") == "length":
                        return "", time.monotonic() - t0, "truncated"
                    return "", time.monotonic() - t0, "empty"
                return txt, time.monotonic() - t0, None
            except urllib.error.HTTPError as e:
                detail = ""
                try:
                    detail = e.read().decode()[:400]
                except Exception:
                    pass
                last_err = f"HTTP {e.code} {detail}"
                if e.code == 429:
                    wait = 20.0
                    try:
                        wait = float(e.headers.get("Retry-After") or 20.0)
                    except (TypeError, ValueError):
                        pass
                    if "per-day" in detail or "daily" in detail.lower():
                        return "", time.monotonic() - t0, "DAILY_LIMIT"
                    time.sleep(min(max(wait, 10.0), 60.0))
                    continue
                if e.code == 400 and body is variants[0] and len(variants) > 1:
                    continue  # retry plain body
                if e.code in (500, 502, 503, 504):
                    time.sleep(5.0)
                    continue
                return "", time.monotonic() - t0, f"HTTP {e.code}"
            except Exception as e:  # noqa: BLE001
                last_err = type(e).__name__
                time.sleep(3.0)
                continue
        time.sleep(3.0)
    return "", 0.0, (last_err or "error")[:60]


def gate(orig, new, ref, dur, gloss, prev, nxt):
    """The shipping bar production applies, including the cue context it supplies.

    ``repair.process`` passes ``prev_text``/``next_text`` into ``accept_repair``; omitting them
    silently disabled ``style:continuation-cap`` and ``style:continuation-break``, so every
    admitted rate this tool reported was measured against a weaker gate than the one that
    decides delivery.
    """
    return bf.repair.accept_repair(orig, new, ref, dur, gloss, prev_text=prev, next_text=nxt)


def build_targets(refs_dir, gloss):
    """[{ep, idx, text, ref, prev, next, start, end}] for targets with a fansub ref."""
    out = []
    for name in sorted(os.listdir(refs_dir)):
        if not name.startswith("S01E") or not name.endswith(".json"):
            continue
        with open(os.path.join(refs_dir, name)) as fh:
            d = json.load(fh)
        ep = d.get("episode")
        for t in d["targets"]:
            if not t.get("ref") or bf.repair.skips_unanchored(t["ref"], gloss):
                continue
            out.append(
                {
                    "ep": ep,
                    "idx": t["idx"],
                    "text": t["text"],
                    "ref": t["ref"],
                    "prev": t.get("prev", ""),
                    "next": t.get("next", ""),
                    "start": t.get("start"),
                    "end": t.get("end"),
                    "arc": d.get("arc"),
                }
            )
    return out


def _lev(a, b, cap=3):
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _name_suspect(text, gloss):
    """True when a capitalised token is a near miss of a glossary name (ref worth showing)."""
    names = [n.lower() for n in gloss.get("names", []) if len(n) >= 3]
    if not names:
        return False
    for t in re.findall(r"[A-Za-z']+", (text or "")):
        if len(t) < 3 or t[0].islower():
            continue
        tl = t.lower()
        for nm in names:
            if abs(len(tl) - len(nm)) <= 2 and _lev(tl, nm) <= 2:
                return True
    return False


def round_robin(rows):
    """Interleave episodes so a partial run still covers the whole show."""
    by_ep = {}
    for r in rows:
        by_ep.setdefault(r["ep"], []).append(r)
    order, queues = [], [by_ep[k] for k in sorted(by_ep)]
    i = 0
    while any(i < len(q) for q in queues):
        for q in queues:
            if i < len(q):
                order.append(q[i])
        i += 1
    return order


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=("screen", "deep"), required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--models", help="JSON list of model configs")
    src.add_argument("--models-file", help="path to a JSON list of model configs")
    ap.add_argument("--refs-dir", default="./refs")
    ap.add_argument("--out-dir", default="./results")
    ap.add_argument("--limit", type=int, default=10, help="screen: lines from S01E01")
    ap.add_argument("--max-calls", type=int, default=None)
    ap.add_argument(
        "--max-lines", type=int, default=0, help="deep: judge only the first N targets (identical ordering for every model)"
    )
    ap.add_argument("--ref-scope", action="store_true", help="show the reference only on name-suspect lines")
    ap.add_argument("--no-ref", action="store_true", help="drop the fansub reference block (production unanchored path)")
    ap.add_argument(
        "--no-punct-rule",
        action="store_true",
        help="drop the punctuation/capitalisation MUST-fix clause from the prompt (measures punctuation-only churn)",
    )
    ap.add_argument(
        "--name-model",
        default="",
        help="model id used for name-suspect lines, with the FULL reference (hybrid routing); same endpoint and key",
    )
    ap.add_argument("--secrets", default="/config/secrets.json")
    ap.add_argument("--key-env", default="", help="read the OpenRouter key from this env var instead of --secrets")
    ap.add_argument("--per-min", type=int, default=17)
    ap.add_argument("--workers", type=int, default=6)
    a = ap.parse_args()

    if a.key_env:
        key = os.environ.get(a.key_env, "")
        if not key:
            sys.exit(f"--key-env {a.key_env} is empty")
        # The daily-quota probe only means anything for an OpenRouter key; Google and
        # Cloudflare keys are not accepted by that endpoint.
        remaining, info = None, {}
        print(f"key from ${a.key_env}; OpenRouter quota probe skipped", flush=True)
    else:
        key = load_key(a.secrets)
        remaining, info = free_remaining(key)
        print(f"free_model_daily_remaining={remaining} usage={info.get('usage')}", flush=True)

    gloss = glossary.load(os.path.join(a.refs_dir, "glossary.json"))
    targets = build_targets(a.refs_dir, gloss)
    print(f"anchored targets: {len(targets)} across {len({t['ep'] for t in targets})} episodes", flush=True)

    if a.models_file:
        with open(a.models_file) as fh:
            cfgs = json.load(fh)
    else:
        cfgs = json.loads(a.models)
    if a.stage == "screen":
        e1 = [t for t in targets if t["ep"] == "S01E01"]
        picked = bf.sample_targets(e1, a.limit, "spread")
        work = [dict(t, model=c.get("label") or c["model"], cfg=c) for c in cfgs for t in picked]
    else:
        ordered = round_robin(targets)
        if a.max_lines:
            ordered = ordered[: a.max_lines]
        work = [dict(t, model=c.get("label") or c["model"], cfg=c) for c in cfgs for t in ordered]

    os.makedirs(a.out_dir, exist_ok=True)
    rows_path = os.path.join(a.out_dir, "rows.jsonl")
    done = set()
    if os.path.exists(rows_path):
        with open(rows_path) as fh:
            for line in fh:
                try:
                    r = json.loads(line)
                    done.add((r["model"], r["ep"], r["idx"]))
                except Exception:  # noqa: BLE001 - a torn line must not stop a resume
                    pass
    work = [w for w in work if (w["model"], w["ep"], w["idx"]) not in done]
    print(f"work items: {len(work)} ({len(done)} already done)", flush=True)

    budget = None
    if a.max_calls is not None:
        budget = a.max_calls
    elif remaining is not None:
        budget = max(0, remaining - 25)
    limiter = RateLimiter(a.per_min)
    lock = threading.Lock()
    stop = threading.Event()
    counted = {"calls": 0, "daily": False}

    def run_one(w):
        if stop.is_set():
            return
        if budget is not None and counted["calls"] >= budget:
            stop.set()
            return
        cfg = w["cfg"]
        suspect = a.ref_scope and _name_suspect(w["text"], gloss)
        sub = ""
        if not a.no_ref:
            # Hybrid: a name-suspect line gets the BETTER model and the FULL reference. Scoping
            # exists to stop borrowing on ordinary lines; on a line whose name is in doubt the
            # reference is the only thing that carries the right spelling.
            sub = w["ref"] if (not a.ref_scope or suspect) else ""
        prompt = bf.repair.build_prompt(w["text"], sub, gloss, w["prev"], w["next"], w.get("arc"), w["ep"])
        if a.no_punct_rule:
            prompt = prompt.replace(
                "- You MUST fix: run-together sentences with missing punctuation, missing "
                "capitalisation at a sentence start, and obviously garbled ordinary words.",
                "- You MUST fix: run-together sentences (join them) and obviously garbled ordinary words.",
            )
        route = "name" if (suspect and a.name_model) else "std"
        model_id = a.name_model if route == "name" else (cfg.get("api_model") or cfg.get("model") or w["model"])
        txt, dt, err = one_call(model_id, prompt, key, limiter, cfg)
        with lock:
            counted["calls"] += 1
            if err == "DAILY_LIMIT":
                counted["daily"] = True
                stop.set()
            numeric = all(isinstance(w[k], (int, float)) for k in ("start", "end"))
            dur = (w["end"] - w["start"]) if numeric and w["end"] > w["start"] else None
            row = {
                "model": w["model"],
                "ep": w["ep"],
                "idx": w["idx"],
                "orig": w["text"],
                "route": route,
                "used_model": model_id,
                "ref": sub,
                "ref_orig": w["ref"],
                "out": txt,
                "dur": dur,
                "error": err,
                "latency_s": round(dt, 2),
            }
            if not err and dur is not None:
                new = glossary.correct(txt, gloss)[0]
                row["new"] = new
                row["inert"] = bf._norm(new) == bf._norm(w["text"])
                row["name"] = bf.changed_a_name(w["text"], new)
                row["borrow"] = False if a.no_ref else bf.repair.borrowed_from_ref(w["text"], new, w["ref"])
                row["admitted"] = gate(w["text"], new, sub, dur, gloss, w.get("prev", ""), w.get("next", ""))
            with open(rows_path, "a") as f:
                f.write(json.dumps(row) + "\n")
            n = counted["calls"]
            if n % 10 == 0:
                print(f"  [{n}/{len(work)}] {w['model']} {w['ep']} {w['idx']} err={err}", flush=True)

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        list(ex.map(run_one, work))

    print(f"done. calls={counted['calls']} daily_limit={counted['daily']}", flush=True)
    if not a.key_env:
        remaining2, _ = free_remaining(key)
        print(f"free_model_daily_remaining_after={remaining2}", flush=True)


if __name__ == "__main__":
    main()
