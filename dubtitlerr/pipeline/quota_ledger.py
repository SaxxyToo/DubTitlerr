"""Per-day quota ledger for free-tier keys (REPAIR_KEY_POOL).

A free-tier key answers until its daily cap, then 429s every request. Retrying it costs a
round trip per line, and on the free lane there are thousands of lines. This records what we
have spent: (key_env, UTC day) -> POST count, plus whether a 429 without Retry-After marked
the key exhausted for that day. The ledger is our own bookkeeping, not a scrape of the
provider's counter -- it can only be optimistic, and that is fine: an over-optimistic ledger
degrades to 429s, which the chain already handles (docs/free-lane/KEY-POOLS.md).

Rules:
1. Increment on every POST attempt, transport retries included (the provider counts them).
2. Mark a key exhausted for the day on the first 429 that carries no Retry-After, so a
   starved key is skipped until tomorrow instead of costing a round trip per line.
3. Never store or log key values: keys are named by the env variable that holds them.
4. A new UTC day resets everything: the file holds one day.
"""

import datetime
import json
import os
import threading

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


def record_attempt(key_env, posts=1, path=None, day=None):
    """Count the POSTs just sent for this key (transport retries included: the provider counts them)."""
    if not key_env or posts <= 0:
        return
    _update(key_env, lambda e: e.__setitem__("count", int(e.get("count", 0)) + int(posts)), path, day)


def mark_exhausted(key_env, path=None, day=None):
    """The day's cap for this key: skip it until the UTC day rolls over."""
    if not key_env:
        return
    _update(key_env, lambda e: e.__setitem__("exhausted", True), path, day)


def is_exhausted(key_env, path=None, day=None):
    entry = load(path, day).get(key_env) if key_env else None
    return bool(isinstance(entry, dict) and entry.get("exhausted"))
