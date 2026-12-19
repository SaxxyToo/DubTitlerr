"""Shared reporting rules for the gold tools: holdout shows, show weighting, paired uncertainty."""

import hashlib
import json
import os
import random

HOLDOUT_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "holdout.json")


def show_key(show):
    """A show's identity in committed files: a hash, so no library names enter the repo."""
    return hashlib.sha1(show.encode("utf-8")).hexdigest()[:12]


def holdout_keys(path=HOLDOUT_FILE):
    """Hashes of the final-holdout shows: reported separately, never used for tuning or fitting."""
    try:
        with open(path, encoding="utf-8") as f:
            return set(json.load(f)["shows"])
    except (OSError, ValueError, KeyError):
        return set()


def is_holdout(show, keys=None):
    return show_key(show) in (holdout_keys() if keys is None else keys)


def pick_holdout(shows, n=2):
    """The rule that chose holdout.json: the n shows whose key sorts lowest. Deterministic and blind
    to every result, so nobody picks the shows a change happens to do well or badly on."""
    return sorted(show_key(s) for s in set(shows))[:n]


def rate(c):
    """Word error rate of a counts dict with sub/del/ins/ref."""
    return (c["sub"] + c["del"] + c["ins"]) / c["ref"] if c and c.get("ref") else float("nan")


def equal_weighted(per_show_rates):
    """Mean of per-show rates: every show counts once, however many words it has."""
    vals = [r for r in per_show_rates if r == r]
    return sum(vals) / len(vals) if vals else float("nan")


def paired_ci(pairs, reps=2000, seed=1):
    """95% bootstrap interval for the change in pooled word error, resampling episodes.

    ``pairs`` holds one (errors_a, errors_b, ref_words) per episode, a and b scored on the same
    reference. Returns (change, low, high) in percentage points of b minus a.
    """
    if not pairs:
        return float("nan"), float("nan"), float("nan")

    def change(sample):
        ref = sum(p[2] for p in sample)
        return 100 * (sum(p[1] for p in sample) - sum(p[0] for p in sample)) / ref if ref else 0.0

    rng = random.Random(seed)
    boots = sorted(change([pairs[rng.randrange(len(pairs))] for _ in pairs]) for _ in range(reps))
    return change(pairs), boots[int(0.025 * reps)], boots[int(0.975 * reps) - 1]
