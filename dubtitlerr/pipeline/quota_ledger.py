"""Per-day quota ledger for free-tier keys (REPAIR_KEY_POOL).

A free-tier key answers until its cap, then 429s every request. Retrying it costs a round trip per
line, and on the free lane there are thousands of lines. This records what we have spent:
(key_env, model, UTC day) -> POST count, plus whether a 429 without Retry-After marked that
bucket exhausted, and until when.

A bucket is one (key variable, model) pair: the Google free tier meters per model on one key
(gemini-3.5-flash-lite has 500/day, gemini-3.1-flash-lite another 500), so one key holds several
independent buckets. When the 429 body carries a retry hint ("Please retry in 16h36m",
X-RateLimit-Reset) the exhausted flag expires at that time; otherwise it lasts the UTC day.

The ledger is our own bookkeeping, not a scrape of the provider's counter -- it can only be
optimistic, and that is fine: an over-optimistic ledger degrades to 429s, which the chain
handles (docs/free-lane/KEY-POOLS.md).

Rules:
1. Increment on every POST attempt, transport retries included (the provider counts them).
2. Mark a bucket exhausted on the first 429 that carries no Retry-After, so a starved key is
   skipped until its quota comes back instead of costing a round trip per line.
3. Never store or log key values: keys are named by the env variable that holds them.
4. A new UTC day resets the counts (and any flag that has no expiry hint).
"""

import datetime
import json
import os
import threading
import time

from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write
from dubtitlerr.core.processing_state import config_dir

FILENAME = "quota.json"
LEDGER_ENV = "REPAIR_QUOTA_LEDGER"
_LOCK = threading.Lock()


def ledger_path(environ=None):
    environ = os.environ if environ is None else environ
    return environ.get(LEDGER_ENV) or os.path.join(config_dir(environ), FILENAME)


def utc_day(now=None):
    """The UTC calendar day a quota window belongs to (free tiers reset on a UTC clock)."""
    now = now or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    return now.astimezone(datetime.timezone.utc).strftime("%Y-%m-%d")


def load(path=None, day=None):
    """{key_env: {"count": int, "exhausted": bool}} for that UTC day; {} on a new day."""
    path = path or ledger_path()
    day = day or utc_day()
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict) or doc.get("day") != day:
        return {}
    keys = doc.get("keys")
    return keys if isinstance(keys, dict) else {}


def _update(key_env, mutate, path=None, day=None):
    path = path or ledger_path()
    day = day or utc_day()
    with _LOCK:
        keys = load(path, day)
        entry = keys.get(key_env)
        entry = dict(entry) if isinstance(entry, dict) else {}
        mutate(entry)
        keys[key_env] = entry
        doc = {"day": day, "keys": keys}
        try:
            atomic_write(path, lambda f: json.dump(doc, f, indent=2), mode=MODE_KEEP, quiet=True)
        except Exception:  # noqa: BLE001 -- bookkeeping: a failed write must never cost a call
            pass


def bucket(key_env, model=None):
    """The ledger key for one quota bucket: the key variable and the model it is spent on.

    A key with no model (a local backend, a pool row that names no model) is its own bucket.
    """
    if not key_env:
        return ""
    return f"{key_env}|{model}" if model else key_env


def record_attempt(key_env, posts=1, path=None, day=None, model=None):
    """Count the POSTs just sent for this bucket (transport retries included: the provider counts them)."""
    if not key_env or posts <= 0:
        return
    _update(
        bucket(key_env, model),
        lambda e: e.__setitem__("count", int(e.get("count", 0)) + int(posts)),
        path,
        day,
    )


def mark_exhausted(key_env, path=None, day=None, model=None, retry_in=None, now=None):
    """Mark this bucket spent. ``retry_in`` (seconds, the provider's own hint from a 429 body) sets
    when it comes back; without a hint the flag lasts until the UTC day rolls over."""
    if not key_env:
        return

    def mutate(entry):
        entry["exhausted"] = True
        entry["exhausted_until"] = None if retry_in is None else float(now if now is not None else time.time()) + float(retry_in)

    _update(bucket(key_env, model), mutate, path, day)


def is_exhausted(key_env, path=None, day=None, model=None, now=None):
    """True while this bucket is marked spent -- until its hint expires, or the end of the UTC day."""
    entry = load(path, day).get(bucket(key_env, model)) if key_env else None
    if not isinstance(entry, dict) or not entry.get("exhausted"):
        return False
    until = entry.get("exhausted_until")
    if until is None:
        return True
    return float(now if now is not None else time.time()) < float(until)
