"""Process plumbing shared by the repair modules: the logger, the env-int reader and the once-logger.

These are small, but every other repair module needs them, so they live below all of them to
keep the import graph acyclic (``repair`` -> ``repair_http`` -> ``repair_common``).
"""

import os

# Tags already logged once. Shared by env_int (a bad env value must warn once, not per card) and
# log_once (the same config problem repeats identically for every card). ONE set, in this
# module: an imported copy per consumer would give a test a set that nothing reads.
_LOGGED_ONCE: set = set()


def log(*a):
    print(*a, flush=True)


def env_int(name, default, lo=None, hi=None):
    """An integer env var, read safely: unset -> ``default``; not an integer -> ``default`` plus one
    warning that names the variable (never its content); otherwise clamped to lo..hi. A typo in one
    of these must not take down importing the repair module for every backend."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError:
        if name not in _LOGGED_ONCE:
            _LOGGED_ONCE.add(name)
            print(f"  WARNING {name} is not a whole number; using {default}", flush=True)
        return default
    if lo is not None:
        value = max(value, lo)
    if hi is not None:
        value = min(value, hi)
    return value


def log_once(tag, *a):
    """Log a config problem on the first call only (it repeats identically for every card)."""
    if tag not in _LOGGED_ONCE:
        _LOGGED_ONCE.add(tag)
        log(*a)
