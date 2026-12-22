"""Per-day quota ledger for free-tier keys (REPAIR_KEY_POOL).

A free-tier key answers until its cap, then 429s every request. Retrying it costs a round trip per
line, and on the free lane there are thousands of lines. This records what we have spent:
(canonical key env, model, UTC day) -> POST count, plus whether a 429 marked that bucket
temporarily spent, and until when.

A bucket is one (key, model) pair: the Google free tier meters per model on one key
(gemini-3.5-flash-lite has 500/day, gemini-3.1-flash-lite another 500), so one key holds several
independent buckets. Two or more env names holding the same key value resolve to one canonical
env name, so aliases share one bucket.

Provider reset windows are NOT always the UTC day (Google resets at 08:00 UTC / midnight
Pacific). When a 429 carries a retry hint ("Please retry in 16h36m", RetryInfo.retryDelay,
X-RateLimit-Reset) the exhausted flag expires at that absolute time, even across UTC midnight.
A 429 with no hint is a short exponential cooldown (60 s, doubling per consecutive 429, capped
at 30 min), never a day-long kill; a successful response clears the flag and the counter.

The ledger is our own bookkeeping, not a scrape of the provider's counter -- it can only be
optimistic, and that is fine: an over-optimistic ledger degrades to 429s, which the chain
handles (docs/free-lane/KEY-POOLS.md).

Rules:
1. Increment on every POST attempt, transport retries included (the provider counts them).
2. Mark a bucket exhausted on a 429 without Retry-After: hint -> absolute expiry; no hint ->
   short cooldown, so a starved key is skipped for a while instead of costing a round trip per
   line, but a boundary burst can recover without manual clearing.
3. Never store or log key values: buckets are named by the canonical env variable that holds
   the key (never the key itself).
4. A new UTC day resets the counts. Exhaustion hints with a future absolute expiry survive the
   day rollover; day-long legacy flags with no expiry do not.
"""

import contextlib
import datetime
import fcntl
import json
import os
import threading
import time

from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write
from dubtitlerr.core.processing_state import config_dir

FILENAME = "quota.json"
LEDGER_ENV = "REPAIR_QUOTA_LEDGER"
BASE_429_COOLDOWN_S = 60.0
MAX_429_COOLDOWN_S = 1800.0
_LOCK = threading.Lock()


def ledger_path(environ=None):
    environ = os.environ if environ is None else environ
    return environ.get(LEDGER_ENV) or os.path.join(config_dir(environ), FILENAME)


def utc_day(now=None):
    """The UTC calendar day used for POST counters (not the provider's reset window)."""
    now = now or datetime.datetime.now(datetime.UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.UTC)
    return now.astimezone(datetime.UTC).strftime("%Y-%m-%d")


def load(path=None, day=None, now=None):
    """Buckets for that day: counts plus unexpired exhaustion flags.

    On a new day the counts reset. A bucket whose ``exhausted_until`` is still in the future
    (a provider hint that crosses UTC midnight) is carried over with count 0 so the key is not
    mistakenly tried again before the provider's reset. Legacy flags without an absolute expiry
    are only honoured on their own day.
    """
    path = path or ledger_path()
    day = day or utc_day()
    now_ts = time.time() if now is None else float(now)
    try:
        with open(path, encoding="utf-8") as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    keys = doc.get("keys")
    keys = keys if isinstance(keys, dict) else {}
    if doc.get("day") == day:
        return keys
    carried = {}
    for name, entry in keys.items():
        if not isinstance(entry, dict) or not entry.get("exhausted"):
            continue
        until = entry.get("exhausted_until")
        if until is None or not (float(until) > now_ts):
            continue
        carried[name] = {
            "count": 0,
            "exhausted": True,
            "exhausted_until": float(until),
            "consecutive_429": int(entry.get("consecutive_429", 1)),
        }
    return carried


def _write(path, day, keys):
    doc = {"day": day, "keys": keys}
    try:
        atomic_write(path, lambda f: json.dump(doc, f, indent=2), mode=MODE_KEEP, quiet=True)
    except Exception as exc:  # noqa: BLE001 -- bookkeeping: a failed write must never cost a call
        print(f"WARNING: quota ledger not saved ({type(exc).__name__})", flush=True)


@contextlib.contextmanager
def _ledger_lock(path):
    """One writer at a time, threads and processes: both loops keep their counts in this file. A folder that cannot
    hold a lock file costs the lock, never the call."""
    with _LOCK:
        try:
            fd = os.open(path + ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            yield
            return
        try:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)  # and with it the lock


def _update(key_env, mutate, path=None, day=None, now=None):
    path = path or ledger_path()
    day = day or utc_day()
    # Name the bucket outside the ledger lock: aliases are resolved once against os.environ.
    with _ledger_lock(path):
        keys = load(path, day, now=now)
        entry = keys.get(key_env)
        entry = dict(entry) if isinstance(entry, dict) else {}
        mutate(entry)
        keys[key_env] = entry
        _write(path, day, keys)


def key_identity(key_env, environ=None):
    """Canonical env name for this key's value; aliases of one physical key share a bucket.

    Never stores or returns the key value: if two or more env vars hold the exact same
    non-empty value, the lexicographically first name is the bucket name for all of them.
    With no value visible (tests, local backends), the env name itself is used.
    """
    if not key_env:
        return ""
    env = os.environ if environ is None else environ
    raw = (env.get(key_env) or "").strip()
    if not raw:
        return key_env
    aliases = sorted(name for name, value in env.items() if name and (value or "").strip() == raw)
    return aliases[0] if aliases else key_env


def bucket(key_env, model=None, environ=None):
    """The ledger key for one quota bucket: canonical key env and the model it is spent on.

    A key with no model (a local backend, a pool row that names no model) is its own bucket.
    """
    key_name = key_identity(key_env, environ)
    if not key_name:
        return ""
    return f"{key_name}|{model}" if model else key_name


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
    """Mark this bucket spent.

    ``retry_in`` (seconds, the provider's own hint from a 429 body) sets an absolute
    ``exhausted_until`` that is honoured across UTC midnight. Without a hint, the cooldown is
    short and exponential per consecutive 429 (60 s -> 120 s -> ... capped at 30 min), never a
    day-long kill; a successful response resets it.
    """
    if not key_env:
        return
    now_ts = time.time() if now is None else float(now)

    def mutate(entry):
        consecutive = int(entry.get("consecutive_429", 0)) + 1
        entry["exhausted"] = True
        entry["consecutive_429"] = consecutive
        if retry_in is not None:
            entry["exhausted_until"] = now_ts + float(retry_in)
        else:
            cooldown = min(MAX_429_COOLDOWN_S, BASE_429_COOLDOWN_S * (2 ** (consecutive - 1)))
            entry["exhausted_until"] = now_ts + cooldown

    _update(bucket(key_env, model), mutate, path, day, now=now_ts)


def record_success(key_env, path=None, day=None, model=None, now=None):
    """A request succeeded: clear this bucket's exhaustion flag and consecutive-429 counter."""
    if not key_env:
        return
    path = path or ledger_path()
    day = day or utc_day()
    now_ts = time.time() if now is None else float(now)
    bucket_name = bucket(key_env, model)
    with _LOCK:
        keys = load(path, day, now=now_ts)
        entry = keys.get(bucket_name)
        if not isinstance(entry, dict) or not (entry.get("exhausted") or entry.get("consecutive_429")):
            return
        entry = dict(entry)
        entry.pop("exhausted", None)
        entry.pop("exhausted_until", None)
        entry.pop("consecutive_429", None)
        keys[bucket_name] = entry
        _write(path, day, keys)


def is_exhausted(key_env, path=None, day=None, model=None, now=None):
    """True while this bucket is marked spent and its absolute expiry is still in the future."""
    if not key_env:
        return False
    entry = load(path, day, now=now).get(bucket(key_env, model))
    if not isinstance(entry, dict) or not entry.get("exhausted"):
        return False
    until = entry.get("exhausted_until")
    if until is None:
        return True  # legacy same-day flag with no expiry
    now_ts = time.time() if now is None else float(now)
    return now_ts < float(until)
