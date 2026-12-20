"""Budget forecast and reservations (handoff WP E, first slice: estimate + reservation ledger).

Pure arithmetic tests first (exact microcurrency, unknown-is-unknown, billable rounding,
merged retry windows, token-priced repair separately, no implicit currency mixing), then
the persistent reservation ledger: cap checks, the B01 race, restart with an unresolved
reservation, settlement/duplicate/idempotency, uncertain-after-send, periods across
midnight and month rollover, and the persisted period timezone.
"""

import datetime
import json
import threading
import zoneinfo

import pytest

from dubtitlerr.pipeline import budget

UTC = datetime.timezone.utc
CHI = zoneinfo.ZoneInfo("America/Chicago")


def audio_price(per_minute="0.006", **over):
    env = {
        "ASR_PRICE_PER_MINUTE": per_minute,
        "ASR_PRICE_CURRENCY": "USD",
        "ASR_PRICE_ROUNDING_S": "1",
        "ASR_PRICE_REVISION": "pricing-2026-12-18",
        "ASR_PRICE_EFFECTIVE": "2026-12-18",
        "ASR_PRICE_SOURCE": "openrouter.ai audio pricing page",
    }
    env.update(over)
    return budget.audio_price_from_env(env)


def caps(**over):
    base = {
        "episode": None,
        "day": None,
        "month": None,
        "currency": "USD",
        "timezone": "UTC",
        "strict": False,
    }
    base.update(over)
    return base


# --- money ---------------------------------------------------------------------------


def test_microcurrency_parsing_is_exact_decimal_not_float():
    assert budget.parse_micro("0.006") == 6000
    assert budget.parse_micro("12") == 12_000_000
    assert budget.parse_micro("0.000001") == 1
    assert budget.parse_micro("") is None and budget.parse_micro(None) is None
    for bad in ("-1", "abc", "nan", "inf", "0.0000001"):
        with pytest.raises(budget.BudgetError):
            budget.parse_micro(bad)
    assert budget.format_micro(6000, "USD") == "USD 0.006"
    assert budget.format_micro(100_000, "USD") == "USD 0.1"


# --- prices are only what was configured ----------------------------------------------


def test_price_is_what_the_operator_configured_with_provenance():
    price = audio_price()
    assert price == {
        "kind": "audio",
        "unit": "per_minute",
        "amount_micro": 6000,
        "currency": "USD",
        "rounding_s": 1,
        "revision": "pricing-2026-12-18",
        "effective": "2026-12-18",
        "source": "openrouter.ai audio pricing page",
    }
    assert budget.audio_price_from_env({}) is None
    assert budget.token_price_from_env({}) is None


def test_unknown_price_is_unknown_never_zero():
    est = budget.estimate_audio(24 * 60, None)
    assert est["known"] is False and est["reason"] == "price_unknown"
    assert est["amount_micro"] is None
    tok = budget.estimate_tokens(1000, 500, None)
    assert tok["known"] is False and tok["reason"] == "price_unknown"
    assert tok["amount_micro"] is None
    # one side of a token price missing is still unknown
    price = budget.token_price_from_env({"REPAIR_PRICE_IN_PER_MTOK": "0.50", "REPAIR_PRICE_CURRENCY": "USD"})
    assert budget.estimate_tokens(1000, 500, price)["known"] is False
    assert budget.estimate_tokens(1000, 500, price)["reason"] == "price_unknown"


# --- estimates ------------------------------------------------------------------------


def test_the_handoff_example_500_episodes_of_24_minutes_at_0006_per_minute_is_72_usd():
    price = audio_price("0.006")
    one = budget.estimate_audio(24 * 60, price)
    assert one["known"] is True and one["amount_micro"] == 144_000  # USD 0.144
    total = sum(budget.estimate_audio(24 * 60, price)["amount_micro"] for _ in range(500))
    assert total == 72_000_000
    assert one["currency"] == "USD"
    assert one["price"]["revision"] == "pricing-2026-12-18"
    assert one["price"]["effective"] == "2026-12-18"
    assert one["price"]["source"] == "openrouter.ai audio pricing page"


def test_billable_rounding_is_per_request_and_rounds_up():
    price = {
        "kind": "audio",
        "unit": "per_second",
        "amount_micro": 1000,
        "currency": "USD",
        "rounding_s": 10,
        "revision": "r",
        "effective": "2026-12-18",
        "source": "test",
    }
    est = budget.estimate_audio(10.2, price)
    assert est["amount_micro"] == 20_000  # 10.2 s -> 20 s billable
    assert est["billable_seconds"] == 20
    # each request rounds on its own (two 10.2 s requests -> 40 s, not 30 s)
    two = budget.estimate_audio(None, price, request_durations_s=[10.2, 10.2])
    assert two["billable_seconds"] == 40 and two["amount_micro"] == 40_000


def test_overlapping_retry_windows_are_merged_clamped_and_costed_once():
    price = {
        "kind": "audio",
        "unit": "per_second",
        "amount_micro": 1000,
        "currency": "USD",
        "rounding_s": 1,
        "revision": "r",
        "effective": "2026-12-18",
        "source": "test",
    }
    est = budget.estimate_audio(60, price, retry_windows=[(10, 25), (20, 30), (55, 70)])
    assert est["known"] is True
    assert est["breakdown"]["retry_windows_s"] == [[10, 30], [55, 60]]
    assert est["breakdown"]["retry_seconds"] == 25
    assert est["billable_seconds"] == 85
    assert est["amount_micro"] == 85_000


def test_minute_pricing_rounds_securely_for_fractional_micro_charges():
    price = audio_price("0.001")  # 1000 micro/min
    est = budget.estimate_audio(1, price)  # 1 s = 16.666.. micro -> ceil 17
    assert est["amount_micro"] == 17


def test_token_priced_repair_is_estimated_separately_and_rounds_up():
    price = budget.token_price_from_env(
        {
            "REPAIR_PRICE_IN_PER_MTOK": "0.50",
            "REPAIR_PRICE_OUT_PER_MTOK": "1.50",
            "REPAIR_PRICE_CURRENCY": "USD",
            "REPAIR_PRICE_REVISION": "repair-2026-12",
            "REPAIR_PRICE_EFFECTIVE": "2026-12-18",
            "REPAIR_PRICE_SOURCE": "provider pricing page",
        }
    )
    est = budget.estimate_tokens(1_000_000, 200_000, price)
    assert est["known"] is True and est["amount_micro"] == 800_000  # 0.50 + 0.30
    assert est["breakdown"]["input_micro"] == 500_000
    assert est["breakdown"]["output_micro"] == 300_000
    assert est["price"]["revision"] == "repair-2026-12"
    tiny = budget.estimate_tokens(1, 0, price)
    assert tiny["amount_micro"] == 1  # 0.5 micro rounded up, never rounded away


def test_audio_and_repair_estimates_only_combine_in_one_currency_or_with_explicit_fx():
    usd = budget.estimate_audio(60, audio_price("0.006"))
    tok = budget.estimate_tokens(
        1_000_000,
        0,
        budget.token_price_from_env({"REPAIR_PRICE_IN_PER_MTOK": "0.5", "REPAIR_PRICE_OUT_PER_MTOK": "0.5"}),
    )
    mixed = budget.combine_estimates([usd, tok])
    assert mixed["known"] is True and mixed["amount_micro"] == usd["amount_micro"] + tok["amount_micro"]

    eur_price = audio_price("0.006", ASR_PRICE_CURRENCY="EUR")
    eur = budget.estimate_audio(60, eur_price)
    refused = budget.combine_estimates([usd, eur])
    assert refused["known"] is False and refused["reason"] == "currency_mismatch"
    converted = budget.combine_estimates([usd, eur], currency="USD", fx={"EUR->USD": "1.10"})
    assert converted["known"] is True
    assert converted["amount_micro"] == usd["amount_micro"] + round(eur["amount_micro"] * 1.1)
    # an estimate that is unknown makes the combined forecast unknown too
    unknown = budget.combine_estimates([usd, budget.estimate_audio(60, None)])
    assert unknown["known"] is False and unknown["reason"] == "price_unknown"


# --- caps from env --------------------------------------------------------------------


def test_caps_from_env_default_to_off_and_parse_exact_amounts():
    off = budget.caps_from_env({})
    assert off == caps()
    parsed = budget.caps_from_env({"BUDGET_CAP_DAY": "5", "BUDGET_CAP_CURRENCY": "eur", "BUDGET_TIMEZONE": "America/Chicago"})
    assert parsed == caps(day=5_000_000, currency="EUR", timezone="America/Chicago")


def test_defaults_do_not_change_behaviour_when_no_caps_are_set(tmp_path):
    path = str(tmp_path / "budget.json")
    r = budget.reserve("r1", 1_000_000, caps=caps(), path=path, at=datetime.datetime(2026, 12, 18, 12, tzinfo=UTC))
    assert r["ok"] is True and r["enforced"] is False
    assert not (tmp_path / "budget.json").exists(), "no caps means the ledger is never created"


# --- reservations, caps, periods -----------------------------------------------------


def test_reserve_enforces_day_cap_and_reports_next_eligible_midnight(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)
    assert budget.reserve("r1", 80_000, caps=c, path=path, at=at)["ok"] is True
    refused = budget.reserve("r2", 30_000, caps=c, path=path, at=at)
    assert refused["ok"] is False and refused["reason"] == "day_cap"
    assert refused["next_eligible"] == "2026-12-19T00:00:00+00:00"
    st = budget.usage(caps=c, path=path, at=at)
    assert st["day"]["committed_micro"] == 80_000
    assert st["day"]["remaining_micro"] == 20_000
    assert st["paused"] is False  # 20_000 still left


def test_a_single_request_larger_than_the_cap_is_distinct_from_waiting(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    refused = budget.reserve("big", 60_000, caps=caps(day=50_000), path=path, at=at)
    assert refused["ok"] is False and refused["reason"] == "day_exceeds_cap"
    assert refused["next_eligible"] is None


def test_episode_cap_is_scoped_to_one_episode(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(episode=100_000)
    assert budget.reserve("r1", 60_000, episode_id="ep1", caps=c, path=path, at=at)["ok"] is True
    r2 = budget.reserve("r2", 60_000, episode_id="ep1", caps=c, path=path, at=at)
    assert r2["ok"] is False and r2["reason"] == "episode_cap"
    assert budget.reserve("r3", 60_000, episode_id="ep2", caps=c, path=path, at=at)["ok"] is True
    st = budget.usage(caps=c, path=path, at=at, episode_id="ep1")
    assert st["episode"]["committed_micro"] == 60_000 and st["episode"]["remaining_micro"] == 40_000


def test_a_reservation_in_another_currency_is_refused(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    r = budget.reserve("r1", 10_000, currency="EUR", caps=caps(day=100_000), path=path, at=at)
    assert r["ok"] is False and r["reason"] == "currency_mismatch"


def test_b01_race_two_simultaneous_reservations_only_one_dispatches(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)  # USD 0.10
    barrier = threading.Barrier(2)
    results = {}

    def worker(name):
        barrier.wait(timeout=5)
        results[name] = budget.reserve(name, 80_000, caps=c, path=path, at=at)

    threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    oks = [n for n, r in results.items() if r["ok"]]
    refused = [r for r in results.values() if not r["ok"]]
    assert len(oks) == 1, results
    assert len(refused) == 1 and refused[0]["reason"] == "day_cap"
    assert budget.usage(caps=c, path=path, at=at)["day"]["committed_micro"] == 80_000


def test_restart_with_an_unresolved_reservation_cannot_double_charge(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)
    assert budget.reserve("r1", 80_000, caps=c, path=path, at=at)["ok"] is True

    # "restart": every function reads the ledger from disk; nothing is cached in memory.
    again = budget.reserve("r2", 80_000, caps=c, path=path, at=at)
    assert again["ok"] is False and again["reason"] == "day_cap"

    # The connection died after sending: it stays charged until reconciled.
    u = budget.mark_uncertain("r1", path=path, at=at)
    assert u["ok"] is True and u["status"] == "uncertain"
    still = budget.reserve("r2", 80_000, caps=c, path=path, at=at)
    assert still["ok"] is False and still["reason"] == "day_cap"
    blocked = budget.release("r1", path=path, at=at)
    assert blocked["ok"] is False and blocked["reason"] == "uncertain_unreconciled"

    reconciled = budget.release("r1", reconciled=True, path=path, at=at)
    assert reconciled["ok"] is True
    assert budget.reserve("r2", 80_000, caps=c, path=path, at=at)["ok"] is True


def test_duplicate_reservation_id_never_dispatches_twice(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)
    assert budget.reserve("same", 30_000, caps=c, path=path, at=at)["ok"] is True
    dup = budget.reserve("same", 30_000, caps=c, path=path, at=at)
    assert dup["ok"] is False and dup["reason"] == "already_reserved"
    assert budget.usage(caps=c, path=path, at=at)["day"]["committed_micro"] == 30_000


def test_settlement_releases_the_unused_part_and_is_idempotent(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)
    budget.reserve("r1", 80_000, caps=c, path=path, at=at)
    s = budget.settle("r1", 30_000, at=at, path=path)
    assert s["ok"] is True and s["released_micro"] == 50_000 and s["overrun_micro"] == 0
    assert budget.usage(caps=c, path=path, at=at)["day"]["committed_micro"] == 30_000
    assert budget.usage(caps=c, path=path, at=at)["day"]["remaining_micro"] == 70_000
    # a replayed settlement does not charge again
    dup = budget.settle("r1", 30_000, at=at, path=path)
    assert dup["ok"] is True and dup["duplicate"] is True
    assert budget.usage(caps=c, path=path, at=at)["day"]["committed_micro"] == 30_000
    assert budget.settle("nope", 1, at=at, path=path)["reason"] == "unknown_reservation"


def test_settlement_can_record_an_overrun_above_the_reserved_upper_bound(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)
    budget.reserve("r1", 10_000, caps=c, path=path, at=at)
    s = budget.settle("r1", 15_000, at=at, path=path)
    assert s["ok"] is True and s["overrun_micro"] == 5_000
    assert budget.usage(caps=c, path=path, at=at)["day"]["committed_micro"] == 15_000


def test_day_rolls_at_local_midnight_and_month_keeps_counting(tmp_path):
    path = str(tmp_path / "budget.json")
    c = caps(day=100_000, month=150_000, timezone="America/Chicago")
    before_midnight = datetime.datetime(2026, 12, 18, 23, 59, tzinfo=CHI)
    after_midnight = datetime.datetime(2026, 12, 19, 0, 1, tzinfo=CHI)
    assert budget.reserve("r1", 100_000, caps=c, path=path, at=before_midnight)["ok"] is True
    # local day rolled over: day budget is free again, month budget is not
    r2 = budget.reserve("r2", 100_000, caps=c, path=path, at=after_midnight)
    assert r2["ok"] is False and r2["reason"] == "month_cap"
    assert r2["next_eligible"] == "2027-01-01T00:00:00-06:00"
    st = budget.usage(caps=c, path=path, at=after_midnight)
    assert st["day"]["committed_micro"] == 0 and st["month"]["committed_micro"] == 100_000
    assert st["paused"] is False or st["month"]["remaining_micro"] == 50_000


def test_day_cap_resets_at_local_midnight_and_month_cap_resets_at_month_start(tmp_path):
    path = str(tmp_path / "budget.json")
    c = caps(day=60_000, timezone="America/Chicago")
    d1 = datetime.datetime(2026, 12, 18, 23, 59, tzinfo=CHI)
    d2 = datetime.datetime(2026, 12, 19, 0, 1, tzinfo=CHI)
    assert budget.reserve("a", 60_000, caps=c, path=path, at=d1)["ok"] is True
    assert budget.reserve("b", 60_000, caps=c, path=path, at=d1)["reason"] == "day_cap"
    assert budget.reserve("b", 60_000, caps=c, path=path, at=d2)["ok"] is True

    # month cap: usage in Dec blocks Dec 31 but not Jan 1 (local time) -- separate ledger
    path2 = str(tmp_path / "budget2.json")
    c2 = caps(month=100_000, timezone="America/Chicago")
    dec31 = datetime.datetime(2026, 12, 31, 23, 59, tzinfo=CHI)
    assert budget.reserve("m1", 100_000, caps=c2, path=path2, at=dec31)["ok"] is True
    jan1 = datetime.datetime(2027, 1, 1, 0, 1, tzinfo=CHI)
    assert budget.reserve("m2", 100_000, caps=c2, path=path2, at=jan1)["ok"] is True


def test_the_ledger_persists_its_period_timezone_and_refuses_another(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    assert budget.reserve("r1", 1000, caps=caps(day=100_000, timezone="UTC"), path=path, at=at)["ok"] is True
    import json as _json

    doc = _json.loads(open(path).read())
    assert doc["period_timezone"] == "UTC" and doc["boundary"] == "calendar_local_midnight"
    r2 = budget.reserve("r2", 1000, caps=caps(day=100_000, timezone="America/Chicago"), path=path, at=at)
    assert r2["ok"] is False and r2["reason"] == "timezone_mismatch"
    st = budget.usage(caps=caps(day=100_000, timezone="America/Chicago"), path=path, at=at)
    assert st["ok"] is False and st["reason"] == "timezone_mismatch"


def test_strict_mode_holds_paid_dispatch_when_the_upper_bound_is_unknown(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    strict = caps(day=100_000, strict=True)
    held = budget.reserve("r1", None, caps=strict, path=path, at=at)
    assert held["ok"] is False and held["reason"] == "upper_bound_unavailable"
    # without strict, the default stays best-effort: allowed and not recorded
    lenient = caps(day=100_000, strict=False)
    allowed = budget.reserve("r1", None, caps=lenient, path=path, at=at)
    assert allowed["ok"] is True and allowed["enforced"] is False


def test_paused_reason_and_next_eligible_are_reported_when_a_cap_is_full(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=50_000)
    budget.reserve("r1", 50_000, caps=c, path=path, at=at)
    st = budget.usage(caps=c, path=path, at=at)
    assert st["paused"] is True
    assert st["paused_reason"] == "day_cap"
    assert st["next_eligible"] == "2026-12-19T00:00:00+00:00"


def test_budget_hold_reasons_are_named_apart_from_provider_429_and_credentials():
    """The handoff asks the four causes be distinguishable; budget names only its own."""
    assert {
        "day_cap",
        "month_cap",
        "episode_cap",
        "day_exceeds_cap",
        "month_exceeds_cap",
        "episode_exceeds_cap",
        "upper_bound_unavailable",
        "currency_mismatch",
        "timezone_mismatch",
        "uncertain_unreconciled",
    } <= set(budget.BUDGET_HOLD_REASONS)
    assert "provider_429" not in budget.BUDGET_HOLD_REASONS
    assert "bad_credentials" not in budget.BUDGET_HOLD_REASONS


def test_an_episode_cap_refuses_a_request_that_has_no_episode_id(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(episode=1)  # 1 micro
    refused = budget.reserve("r1", 1526, episode_id=None, caps=c, path=path, at=at)
    assert refused["ok"] is False and refused["reason"] == "episode_id_required"
    assert budget.reserve("r1", 1, episode_id="ep1", caps=c, path=path, at=at)["ok"] is True


def test_totals_do_not_mix_currencies_when_the_cap_currency_changes(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    usd = caps(day=100_000, currency="USD")
    eur = caps(day=100_000, currency="EUR")
    assert budget.reserve("u1", 60_000, currency="USD", caps=usd, path=path, at=at)["ok"] is True
    assert budget.reserve("e1", 50_000, currency="EUR", caps=eur, path=path, at=at)["ok"] is True
    assert budget.usage(caps=eur, path=path, at=at)["day"]["committed_micro"] == 50_000
    assert budget.usage(caps=usd, path=path, at=at)["day"]["committed_micro"] == 60_000
    held = budget.reserve("e2", 60_000, currency="EUR", caps=eur, path=path, at=at)
    assert held["ok"] is False and held["reason"] == "day_cap"


def test_reserve_reopens_a_released_reservation_but_keeps_settled_and_uncertain_blocking(tmp_path):
    path = str(tmp_path / "budget.json")
    at = datetime.datetime(2026, 12, 18, 12, tzinfo=UTC)
    c = caps(day=100_000)
    assert budget.reserve("r1", 6000, caps=c, path=path, at=at)["ok"] is True
    assert budget.release("r1", reason="http_401", path=path, at=at)["ok"] is True
    again = budget.reserve("r1", 6000, caps=c, path=path, at=at)
    assert again["ok"] is True
    doc = json.loads(open(path, encoding="utf-8").read())
    assert doc["reservations"]["r1"]["status"] == "reserved"
    assert budget.settle("r1", 6000, path=path, at=at)["ok"] is True
    blocked = budget.reserve("r1", 6000, caps=c, path=path, at=at)
    assert blocked["ok"] is False and blocked["reason"] == "already_settled"
    assert budget.reserve("r2", 6000, caps=c, path=path, at=at)["ok"] is True
    assert budget.mark_uncertain("r2", reason="timeout", path=path, at=at)["ok"] is True
    held = budget.reserve("r2", 6000, caps=c, path=path, at=at)
    assert held["ok"] is False and held["reason"] == "uncertain_unreconciled"
