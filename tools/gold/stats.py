"""Shared reporting rules for the gold tools: show weighting, paired uncertainty, the no-worse check."""

import hashlib
import random

# Rule 3 of docs/PLAN.md: no show clearly worse. A show is clearly worse when a change adds at
# least this many word errors there AND they amount to at least this many points of its words.
# The count stops a short show flagging on one or two words; the share stops a long show hiding
# a real loss in its size.
CLEARLY_WORSE_ERRS = 10
CLEARLY_WORSE_PTS = 0.5


def show_key(show):
    """A show's identity in committed files: a hash, so no library names enter the repo."""
    return hashlib.sha1(show.encode("utf-8")).hexdigest()[:12]


def clearly_worse(errs_before, errs_after, ref_words):
    """True when going from ``errs_before`` to ``errs_after`` word errors, on the same
    ``ref_words`` reference words, makes a show clearly worse (see CLEARLY_WORSE_*)."""
    added = errs_after - errs_before
    return bool(ref_words) and added >= CLEARLY_WORSE_ERRS and 100 * added / ref_words >= CLEARLY_WORSE_PTS


def rate(c):
    """Word error rate of a counts dict with sub/del/ins/ref."""
    return (c["sub"] + c["del"] + c["ins"]) / c["ref"] if c and c.get("ref") else float("nan")


def equal_weighted(per_show_rates):
    """Mean of per-show rates: every show counts once, however many words it has."""
    vals = [r for r in per_show_rates if r == r]
    return sum(vals) / len(vals) if vals else float("nan")


def paired_ci(pairs, groups=None, reps=2000, seed=1):
    """95% bootstrap interval for the change in pooled word error.

    ``pairs`` holds one (errors_a, errors_b, ref_words) per episode, a and b scored on the same
    reference. Returns (change, low, high) in percentage points of b minus a.

    ``groups`` names each episode's show. When given, whole shows are resampled: episodes of one
    show share voices, mix and glossary, so resampling them one by one makes the interval too
    narrow. Without it, episodes are resampled one by one.
    """
    if not pairs:
        return float("nan"), float("nan"), float("nan")
    if groups is not None and len(groups) != len(pairs):
        raise ValueError("groups must name one show per pair")

    def change(sample):
        ref = sum(p[2] for p in sample)
        return 100 * (sum(p[1] for p in sample) - sum(p[0] for p in sample)) / ref if ref else 0.0

    if groups is None:
        clusters = [[p] for p in pairs]
    else:
        by_show = {}
        for p, g in zip(pairs, groups):
            by_show.setdefault(g, []).append(p)
        clusters = list(by_show.values())
    rng = random.Random(seed)
    boots = sorted(change([p for _ in clusters for p in clusters[rng.randrange(len(clusters))]]) for _ in range(reps))
    return change(pairs), boots[int(0.025 * reps)], boots[int(0.975 * reps) - 1]
