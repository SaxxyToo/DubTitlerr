"""REPAIR_MIN_INTERVAL_MS: client-side pacing so a free tier's per-minute quota holds."""

from dubtitlerr.pipeline import repair_http as rh


def test_min_interval_off_by_default(monkeypatch):
    monkeypatch.delenv("REPAIR_MIN_INTERVAL_MS", raising=False)
    assert rh._min_interval_s() == 0.0


def test_min_interval_parses_and_clamps(monkeypatch):
    monkeypatch.setenv("REPAIR_MIN_INTERVAL_MS", "4500")
    assert rh._min_interval_s() == 4.5
    monkeypatch.setenv("REPAIR_MIN_INTERVAL_MS", "-100")
    assert rh._min_interval_s() == 0.0
    monkeypatch.setenv("REPAIR_MIN_INTERVAL_MS", "nonsense")
    assert rh._min_interval_s() == 0.0
    monkeypatch.setenv("REPAIR_MIN_INTERVAL_MS", "99999999")
    assert rh._min_interval_s() == 600.0  # ten minutes is the ceiling


def test_pace_sleeps_the_remainder_of_the_gap(monkeypatch):
    monkeypatch.setenv("REPAIR_MIN_INTERVAL_MS", "1000")
    clock = {"now": 100.0}
    slept = []
    monkeypatch.setattr(rh.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(rh.time, "sleep", slept.append)

    rh._last_post_at = 0.0
    rh._pace()  # first call: no previous post, nothing to wait for
    assert slept == []

    clock["now"] = 100.6
    rh._pace()  # 0.6 s after the last post, so 0.4 s remains
    assert slept and abs(slept[-1] - 0.4) < 1e-6


def test_pace_is_a_no_op_when_unset(monkeypatch):
    monkeypatch.delenv("REPAIR_MIN_INTERVAL_MS", raising=False)
    slept = []
    monkeypatch.setattr(rh.time, "sleep", slept.append)
    rh._last_post_at = 999.0
    rh._pace()
    assert slept == []
