"""Budget enforcement at the paid repair (token-priced) dispatch boundary (WP E wiring).

Caps are opt-in. With caps set, each paid chat POST reserves a conservative token-cost
upper bound (serialized request bytes + template overhead as the prompt ceiling, the
request's own max_tokens as the completion ceiling) before any network call, settles
against the provider's reported usage when present (else the reserved bound), releases on
a definitive HTTP answer or a not-sent transport error, keeps an ambiguous after-send
failure charged as uncertain, and on a hold logs the reason and returns the existing
LLM_UNREACHABLE sentinel (the outage guard refuses the rewrite -- nothing is sent and no
fallback endpoint is tried).
"""

import json
import os

import pytest

from dubtitlerr.pipeline import budget, repair_common, repair_http, repair_runtime

OK = {"choices": [{"message": {"content": "fixed line"}, "finish_reason": "stop"}]}
OK_USAGE = {
    "choices": [{"message": {"content": "fixed line"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1000, "completion_tokens": 20},
}


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(repair_http, "OPENAI_URL", "https://api.example.test/v1/chat/completions")
    monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_REPAIR_KEY")
    monkeypatch.setenv("TEST_REPAIR_KEY", "sk-tes...6789")  # gitleaks:allow -- test fixture
    monkeypatch.setenv("REPAIR_EXTRA_BODY", "")
    monkeypatch.setenv("REPAIR_OPENAI_RETRIES", "0")
    monkeypatch.setenv("REPAIR_TRANSPORT_RETRIES", "0")
    monkeypatch.delenv("REPAIR_KEY_POOL", raising=False)
    monkeypatch.delenv("REPAIR_FALLBACK_MODELS", raising=False)
    monkeypatch.setattr(repair_runtime, "sleep", lambda _s: None)
    repair_common._LOGGED_ONCE.clear()
    ledger = str(tmp_path / "budget.json")
    for k, v in {
        "BUDGET_LEDGER": ledger,
        "BUDGET_CAP_CURRENCY": "USD",
        "BUDGET_TIMEZONE": "UTC",
        "BUDGET_CAP_EPISODE": "",
        "BUDGET_CAP_DAY": "",
        "BUDGET_CAP_MONTH": "",
        "BUDGET_STRICT": "0",
        "REPAIR_PRICE_IN_PER_MTOK": "0.50",
        "REPAIR_PRICE_OUT_PER_MTOK": "1.50",
        "REPAIR_PRICE_CURRENCY": "USD",
        "REPAIR_PRICE_REVISION": "repair-test",
        "REPAIR_PRICE_EFFECTIVE": "2026-12-18",
        "REPAIR_PRICE_SOURCE": "test",
    }.items():
        monkeypatch.setenv(k, v)
    return ledger


def script(monkeypatch, *outcomes):
    calls = []

    def fake(url, body, timeout=180, headers=None):
        calls.append(body)
        out = outcomes[min(len(calls), len(outcomes)) - 1]
        if isinstance(out, BaseException):
            raise out
        return out

    monkeypatch.setattr(repair_http, "_post_json", fake)
    return calls


def test_without_caps_the_repair_path_is_unchanged_and_no_ledger_is_written(env, monkeypatch):
    calls = script(monkeypatch, OK_USAGE)
    assert repair_http.llm_openai("P", None) == "fixed line"
    assert len(calls) == 1
    assert not os.path.exists(env), "caps off must not create a budget ledger"


def test_a_successful_repair_settles_against_the_providers_reported_usage(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    script(monkeypatch, OK_USAGE)
    assert repair_http.llm_openai("P", None) == "fixed line"

    doc = json.loads(open(env, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    # 1000 prompt tokens * USD 0.50/Mtok = 500 micro; 20 completion * 1.50/Mtok = 30 micro
    assert entry["status"] == "settled" and entry["settled_micro"] == 530
    assert entry["amount_micro"] > 530, "the reserved upper bound must have been conservative"
    assert budget.usage(caps=budget.caps_from_env(), path=env)["day"]["committed_micro"] == 530


def test_without_reported_usage_the_reserved_bound_is_settled_not_refunded(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    script(monkeypatch, OK)
    assert repair_http.llm_openai("P", None) == "fixed line"
    doc = json.loads(open(env, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["status"] == "settled"
    assert entry["settled_micro"] == entry["amount_micro"]


def test_a_cap_hold_refuses_the_paid_call_and_returns_the_unreachable_sentinel(env, monkeypatch, capsys):
    monkeypatch.setenv("BUDGET_CAP_DAY", "0.0005")  # 500 micro, below the reserved bound
    calls = script(monkeypatch, OK_USAGE)
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE
    assert calls == [], "a held request must never reach the provider"
    out = capsys.readouterr().out
    assert "BUDGET HOLD: day_exceeds_cap" in out
    assert not os.path.exists(env) or json.loads(open(env).read())["reservations"] == {}


def test_an_ambiguous_timeout_after_sending_stays_charged_uncertain(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    exc = TimeoutError("read timed out")
    exc.not_sent = False
    script(monkeypatch, exc)
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE

    doc = json.loads(open(env, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["status"] == "uncertain"
    upper = entry["amount_micro"]
    assert budget.usage(caps=budget.caps_from_env(), path=env)["day"]["committed_micro"] == upper


def test_a_definitive_http_refusal_releases_the_reservation(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    script(monkeypatch, repair_http._HttpError(503, "x", None))
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE
    doc = json.loads(open(env, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["status"] == "released"
    assert budget.usage(caps=budget.caps_from_env(), path=env)["day"]["committed_micro"] == 0


def test_a_transport_error_before_sending_releases_the_reservation(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    exc = ConnectionResetError("reset before send")
    exc.not_sent = True
    script(monkeypatch, exc)
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE
    doc = json.loads(open(env, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["status"] == "released"
    assert budget.usage(caps=budget.caps_from_env(), path=env)["day"]["committed_micro"] == 0


def test_a_repair_reservation_without_an_episode_id_is_refused_when_an_episode_cap_is_set(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_EPISODE", "0.000001")  # 1 micro
    body = {"model": "m", "messages": [{"role": "user", "content": "x"}], "max_tokens": 10}
    with pytest.raises(budget.BudgetHoldError) as ei:
        repair_http._budget_begin(body)
    assert ei.value.result["reason"] == "episode_id_required"


def test_the_paid_repair_call_passes_the_episode_id_and_honors_its_cap(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_EPISODE", "0.000001")  # 1 micro: never enough for a request
    calls = script(monkeypatch, OK_USAGE)
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE
    assert calls == []
    assert repair_http.llm_openai("P", None, episode_id="ep1") == repair_http.LLM_UNREACHABLE
    assert calls == [], "a reservation over the episode cap must not reach the provider"

    monkeypatch.setenv("BUDGET_CAP_EPISODE", "1")  # 1 USD
    assert repair_http.llm_openai("P", None, episode_id="ep1") == "fixed line"
    assert len(calls) == 1
    doc = json.loads(open(env, encoding="utf-8").read())
    entry = next(iter(doc["reservations"].values()))
    assert entry["episode_id"] == "ep1" and entry["status"] == "settled"
    assert budget.usage(caps=budget.caps_from_env(), path=env, episode_id="ep1")["episode"]["committed_micro"] == 530


@pytest.mark.parametrize("strict", ["", "1"])
def test_a_cap_without_prices_says_so_instead_of_passing_in_silence(env, monkeypatch, capsys, strict):
    from dubtitlerr.pipeline import repair_common

    monkeypatch.setattr(repair_common, "_LOGGED_ONCE", set(), raising=False)
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    monkeypatch.setenv("BUDGET_STRICT", strict)
    monkeypatch.delenv("REPAIR_PRICE_IN_PER_MTOK", raising=False)
    monkeypatch.delenv("REPAIR_PRICE_OUT_PER_MTOK", raising=False)
    calls = script(monkeypatch, OK_USAGE)
    repair_http.llm_openai("P", None)
    out = capsys.readouterr().out
    assert len(calls) == (0 if strict else 1)
    assert ("repair: held: BUDGET_STRICT needs" if strict else "the spending limit does NOT apply to repair") in out
    assert "REPAIR_PRICE_IN_PER_MTOK" in out


# -- the other stages (#594): punctuation and the glossary checks go through common.llm_chat -----------------------


def _chat():
    from dubtitlerr.core import common

    url = "https://api.example.test/v1/chat/completions"
    out = common.llm_chat("P", backend="openai", openai_url=url, openai_key_env="TEST_REPAIR_KEY", model="m", openai_fallback="")
    return out, common.llm_last_outcome()


def test_every_chat_stage_counts_towards_the_same_limit(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    script(monkeypatch, OK_USAGE)
    assert _chat()[0] == "fixed line"
    repair_http.llm_openai("P", None)
    doc = json.loads(open(env, encoding="utf-8").read())
    assert sorted(k.split(":")[0] for k in doc["reservations"]) == ["other", "repair"]
    assert budget.usage(caps=budget.caps_from_env(), path=env)["day"]["committed_micro"] == 2 * 530


def test_a_reached_limit_stops_the_other_stages_before_anything_is_sent(env, monkeypatch, capsys):
    monkeypatch.setenv("BUDGET_CAP_DAY", "0.000001")
    calls = script(monkeypatch, OK_USAGE)
    assert _chat() == ("", "fail:budget hold") and calls == []
    assert "BUDGET HOLD" in capsys.readouterr().out


def test_a_per_episode_limit_does_not_block_calls_that_belong_to_no_episode(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_EPISODE", "0.000001")
    assert len(script(monkeypatch, OK_USAGE)) == 0
    assert _chat()[0] == "fixed line" and not os.path.exists(env)


def test_a_failed_call_is_not_charged_and_an_unclear_one_stays_charged(env, monkeypatch):
    monkeypatch.setenv("BUDGET_CAP_DAY", "1")
    unclear = TimeoutError("read timed out")
    unclear.not_sent = False
    script(monkeypatch, repair_http._HttpError(400, None), unclear)
    _chat()
    _chat()
    states = [r["status"] for r in json.loads(open(env, encoding="utf-8").read())["reservations"].values()]
    assert sorted(states) == ["released", "uncertain"]
