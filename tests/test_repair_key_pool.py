"""REPAIR_KEY_POOL + quota ledger: expansion order, exhausted-key skip, day rollover."""

import datetime
import json

import pytest

from dubtitlerr.pipeline import quota_ledger, repair, repair_http, repair_runtime

PRIMARY = "https://a.example.test/v1/chat/completions"
POOL_A = "https://pool-a.example.test/v1/chat/completions"
POOL_B = "https://pool-b.example.test/v1/chat/completions"
OK = {"choices": [{"message": {"content": "fixed line"}}]}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(repair_http, "OPENAI_URL", PRIMARY)
    monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_REPAIR_KEY")
    monkeypatch.setenv("TEST_REPAIR_KEY", "sk-tes...6789")  # gitleaks:allow -- test fixture
    monkeypatch.setenv("K_A", "sk-tes...aaaa")  # gitleaks:allow -- test fixture
    monkeypatch.setenv("K_B", "sk-tes...bbbb")  # gitleaks:allow -- test fixture
    monkeypatch.setenv("REPAIR_EXTRA_BODY", "")
    monkeypatch.setenv("REPAIR_OPENAI_RETRIES", "0")
    monkeypatch.setenv("REPAIR_TRANSPORT_RETRIES", "0")
    monkeypatch.delenv("REPAIR_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("REPAIR_KEY_POOL", raising=False)
    monkeypatch.setenv("REPAIR_QUOTA_LEDGER", str(tmp_path / "quota.json"))
    monkeypatch.setattr(repair_runtime, "sleep", lambda *_: None)


def script(monkeypatch, outcomes):
    """outcomes keyed by (url, key_env) or url: an exception instance is raised."""
    calls = []

    def fake(url, body, timeout=180, headers=None):
        key = (headers or {}).get("Authorization", "")
        calls.append((url, key))
        out = outcomes.get(url, outcomes)
        if isinstance(out, BaseException):
            out.not_sent = False
            raise out
        return out

    monkeypatch.setattr(repair_http, "_post_json", fake)
    return calls


def pool(*providers):
    return json.dumps({"providers": list(providers)})


def test_the_pool_expands_provider_outer_key_inner():
    """A 429 advances to the next key of the same model before spending a different model."""
    specs = repair_http.parse_key_pool(
        pool(
            {"model": "m1", "url": POOL_A, "key_envs": ["K_A", "K_B"]},
            {"model": "m2", "url": POOL_B, "key_envs": ["K_A"]},
        )
    )
    assert [(s["model"], s["key_env"], s["url"]) for s in specs] == [
        ("m1", "K_A", POOL_A),
        ("m1", "K_B", POOL_A),
        ("m2", "K_A", POOL_B),
    ]


def test_a_malformed_pool_is_ignored(env, monkeypatch):
    monkeypatch.setenv("REPAIR_KEY_POOL", "{not json")
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset")})
    assert repair.llm_openai("P", None) == repair.LLM_UNREACHABLE
    assert [c[0] for c in calls] == [PRIMARY]


def test_the_pool_endpoint_is_tried_after_the_primary(env, monkeypatch):
    monkeypatch.setenv("REPAIR_KEY_POOL", pool({"model": "m1", "url": POOL_A, "key_envs": ["K_A"]}))
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset"), POOL_A: OK})
    assert repair.llm_openai("P", None) == "fixed line"
    assert [c[0] for c in calls] == [PRIMARY, POOL_A]
    assert calls[1][1] == "Bearer sk-tes...aaaa"


def test_an_exhausted_key_is_skipped_until_the_day_rolls(env, monkeypatch):
    monkeypatch.setenv("REPAIR_KEY_POOL", pool({"model": "m1", "url": POOL_A, "key_envs": ["K_A", "K_B"]}))
    today = quota_ledger.utc_day()
    quota_ledger.mark_exhausted("K_A", day=today, model="m1")  # the ledger the pool would have written
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset"), POOL_A: OK})

    assert repair.llm_openai("P", None) == "fixed line"
    # K_A skipped: the first pool call is K_B
    assert [c[1] for c in calls if c[0] == POOL_A] == ["Bearer sk-tes...bbbb"]

    # a ledger for yesterday does not skip anything today
    yesterday = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    with open(quota_ledger.ledger_path(), "w") as f:
        json.dump({"day": yesterday, "keys": {"K_A": {"exhausted": True}}}, f)
    calls.clear()
    repair.llm_openai("P", None)
    assert [c[1] for c in calls if c[0] == POOL_A][0] == "Bearer sk-tes...aaaa"


def test_a_429_without_retry_after_marks_the_key_exhausted(env, monkeypatch):
    monkeypatch.setenv("REPAIR_KEY_POOL", pool({"model": "m1", "url": POOL_A, "key_envs": ["K_A"]}))
    script(monkeypatch, {PRIMARY: ConnectionResetError("reset"), POOL_A: repair_http._HttpError(429, "HTTP 429: quota")})
    repair.llm_openai("P", None)
    assert quota_ledger.is_exhausted("K_A", model="m1") is True


def test_a_429_with_retry_after_does_not_mark_the_key_exhausted(env, monkeypatch):
    """Retry-After is 'slow down', not 'the day's cap is gone'."""
    monkeypatch.setenv("REPAIR_KEY_POOL", pool({"model": "m1", "url": POOL_A, "key_envs": ["K_A"]}))
    script(
        monkeypatch, {PRIMARY: ConnectionResetError("reset"), POOL_A: repair_http._HttpError(429, "HTTP 429", retry_after="1")}
    )
    repair.llm_openai("P", None)
    assert quota_ledger.is_exhausted("K_A", model="m1") is False


def test_the_ledger_counts_the_posts_sent(env, monkeypatch):
    script(monkeypatch, {PRIMARY: OK})
    repair.llm_openai("P", None)
    counts = quota_ledger.load()
    assert sum(e.get("count", 0) for k, e in counts.items() if k.startswith("TEST_REPAIR_KEY")) == 1


def test_ledger_day_rollover_and_corrupt_file(tmp_path):
    p = str(tmp_path / "q.json")
    quota_ledger.record_attempt("K_A", 2, path=p, day="2026-12-15")
    assert quota_ledger.load(p, day="2026-12-15")["K_A"]["count"] == 2
    assert quota_ledger.load(p, day="2026-12-16") == {}  # a new day starts empty
    with open(p, "w") as f:
        f.write("{oops")
    assert quota_ledger.load(p, day="2026-12-15") == {}
