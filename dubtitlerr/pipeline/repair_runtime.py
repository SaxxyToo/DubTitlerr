"""The repair stage's shared runtime state: the clock, the retry sleep, and an episode's time budget.

These were module globals in ``repair`` read and written from both sides of the stage: the
transport loop sleeps and asks whether the episode is out of time, while the episode
orchestrator sets the budget and measures how much of the call was backoff. Keeping them here
means:

* a test that freezes the clock has ONE name to patch -- ``repair_runtime.time`` -- and cannot
  freeze half an episode by patching the wrong module;
* the transport can move to ``repair_http`` without importing its own caller to reach this
  state.

Nothing here is a setting: these are per-process, per-episode values. The operator knobs
(``REPAIR_BACKEND``, timeouts, retry budget) stay where they are read.
"""

import time

# Seconds spent in retry backoff during the current episode. Callers subtract it from elapsed
# time because backoff is not model time; see the latency figure in repair.py.
retry_slept = 0.0

# Seconds of retry sleep this episode may still spend; None = unlimited (no episode running).
retry_budget_left = None

# time.monotonic() value after which this episode is out of time; None = no limit.
episode_deadline_at = None

# time.monotonic() when the episode started, and its limit in seconds (0 = unlimited). Read by
# the progress line, not by the transport.
episode_started_at = None
episode_limit_s = 0


def sleep(seconds):
    """Sleep between retries. Indirection so a test can run the retry loop without sleeping."""
    time.sleep(seconds)


def retry_sleep(seconds):
    """Account ``seconds`` of backoff, then actually sleep them."""
    global retry_slept, retry_budget_left
    sleep(seconds)
    retry_slept += seconds
    if retry_budget_left is not None:
        retry_budget_left -= seconds


def deadline_passed():
    """True when the episode's time budget is spent. No limit set means never passed."""
    return episode_deadline_at is not None and time.monotonic() >= episode_deadline_at
