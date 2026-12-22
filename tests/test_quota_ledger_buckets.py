"""Quota ledger, per-(key, model) buckets, provider-hint expiry and the all-exhausted fast path."""

from dubtitlerr.core import llm_transport
from dubtitlerr.pipeline import quota_ledger


def test_a_key_holds_one_bucket_per_model(tmp_path):
    p = str(tmp_path / "q.json")
    quota_ledger.mark_exhausted("GOOGLE_API_KEY", path=p, day="2026-12-18", model="gemini-3.5-flash-lite")
    assert quota_ledger.is_exhausted("GOOGLE_API_KEY", path=p, day="2026-12-18", model="gemini-3.5-flash-lite") is True
    assert quota_ledger.is_exhausted("GOOGLE_API_KEY", path=p, day="2026-12-18", model="gemini-3.1-flash-lite") is False
    assert quota_ledger.is_exhausted("GOOGLE_API_KEY", path=p, day="2026-12-18", model="gemini-3.5-flash-lite") is True


def test_counts_are_per_bucket_too(tmp_path):
    p = str(tmp_path / "q.json")
    quota_ledger.record_attempt("K", 3, path=p, day="2026-12-18", model="m1")
    quota_ledger.record_attempt("K", 1, path=p, day="2026-12-18", model="m2")
    keys = quota_ledger.load(p, day="2026-12-18")
    assert keys["K|m1"]["count"] == 3
    assert keys["K|m2"]["count"] == 1


def test_an_exhausted_bucket_expires_at_the_provider_hint(tmp_path):
    p = str(tmp_path / "q.json")
    quota_ledger.mark_exhausted("K", path=p, day="2026-12-18", model="m", retry_in=600, now=1000.0)
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1001.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1599.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1600.0) is False
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=9999.0) is False


def test_without_a_hint_the_flag_is_a_short_escalating_cooldown(tmp_path):
    p = str(tmp_path / "q.json")
    quota_ledger.mark_exhausted("K", path=p, day="2026-12-18", model="m", now=1000.0)
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1001.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1059.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1060.0) is False
    # a second consecutive 429 doubles the cooldown (60 s -> 120 s)
    quota_ledger.mark_exhausted("K", path=p, day="2026-12-18", model="m", now=1060.0)
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1179.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1180.0) is False
    # a successful response clears the flag and resets the counter
    quota_ledger.record_success("K", path=p, day="2026-12-18", model="m", now=1180.0)
    quota_ledger.mark_exhausted("K", path=p, day="2026-12-18", model="m", now=1180.0)
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1239.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1240.0) is False


def test_a_provider_hint_survives_utc_midnight(tmp_path):
    """Google's reset is 08:00 UTC, not UTC midnight: an absolute hint carries over the day roll."""
    p = str(tmp_path / "q.json")
    quota_ledger.mark_exhausted("K", path=p, day="2026-12-18", model="m", retry_in=7200.0, now=1000.0)
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-18", model="m", now=1001.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-19", model="m", now=1100.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-19", model="m", now=8199.0) is True
    assert quota_ledger.is_exhausted("K", path=p, day="2026-12-19", model="m", now=8200.0) is False
    assert quota_ledger.load(p, day="2026-12-19", now=1100.0)["K|m"]["count"] == 0


def test_env_aliases_of_one_key_share_a_bucket(tmp_path, monkeypatch):
    """Four env names holding the same physical key must not count as four buckets."""
    p = str(tmp_path / "q.json")
    monkeypatch.setenv("QUOTA_ALIAS_B", "same-key-value")
    monkeypatch.setenv("QUOTA_ALIAS_A", "same-key-value")
    quota_ledger.record_attempt("QUOTA_ALIAS_B", 2, path=p, day="2026-12-18", model="m")
    quota_ledger.mark_exhausted("QUOTA_ALIAS_B", path=p, day="2026-12-18", model="m", retry_in=30, now=1000.0)
    assert quota_ledger.is_exhausted("QUOTA_ALIAS_A", path=p, day="2026-12-18", model="m", now=1001.0) is True
    keys = quota_ledger.load(p, day="2026-12-18")
    assert list(keys) == ["QUOTA_ALIAS_A|m"]
    assert keys["QUOTA_ALIAS_A|m"]["count"] == 2
    assert "same-key-value" not in open(p, encoding="utf-8").read()


def test_bucket_without_a_model_is_the_bare_key():
    assert quota_ledger.bucket("K", None) == "K"
    assert quota_ledger.bucket("K", "m") == "K|m"
    assert quota_ledger.bucket("", "m") == ""


def test_retry_hint_reads_the_google_body():
    body = (
        b'[{\n  "error": {\n    "code": 429,\n    "message": "You exceeded your current quota... '
        b'Please retry in 16h36m48.403919009s.",\n    "status": "RESOURCE_EXHAUSTED"\n  }\n}]'
    )
    hint = llm_transport.retry_hint(body)
    assert hint is not None
    assert abs(hint - (16 * 3600 + 36 * 60 + 48.403919009)) < 0.01


def test_retry_hint_reads_seconds_only_and_retry_delay():
    assert llm_transport.retry_hint(b"Please retry in 57s.") == 57.0
    assert llm_transport.retry_hint(b'{"details": [{"retryDelay": "30s"}]}') == 30.0


def test_retry_hint_reads_openrouter_rate_limit_reset():
    body = b'{"error": {"metadata": {"headers": {"X-RateLimit-Reset": "1797638400000"}}}}'
    assert llm_transport.retry_hint(body, now=1797600000.0) == 38400.0


def test_retry_hint_is_none_when_the_body_says_nothing():
    assert llm_transport.retry_hint(b'{"error": "quota"}') is None
    assert llm_transport.retry_hint(b"") is None
    assert llm_transport.retry_hint(b"retry in ") is None


def test_http_error_carries_the_hint_from_the_body(monkeypatch):
    """post_json hands the parsed hint to HttpError so the callers can mark the bucket until then."""

    class FakeResponse:
        status = 429

        def getheader(self, name):
            return None

        def read(self):
            return b"Please retry in 2h0m0s."

    class FakeSock:
        def settimeout(self, t):
            pass

        def shutdown(self, how):
            pass

    class FakeConnection:
        def __init__(self, *a, **k):
            self.sock = FakeSock()

        def connect(self):
            pass

        def request(self, *a, **k):
            pass

        def getresponse(self):
            return FakeResponse()

        def close(self):
            pass

    monkeypatch.setattr(llm_transport.http.client, "HTTPSConnection", FakeConnection)
    try:
        llm_transport.post_json("https://example.test/x", {"a": 1}, connect=5, read=5, deadline=30)
    except llm_transport.HttpError as e:
        assert e.status == 429
        assert e.retry_in == 7200.0
    else:
        raise AssertionError("expected HttpError")


def test_an_all_exhausted_chain_skips_the_call_fast(tmp_path, monkeypatch):
    """No endpoint left alive -> the pool is not walked at all (issue #256)."""
    from dubtitlerr.pipeline import repair, repair_http, repair_runtime

    monkeypatch.setattr(repair_http, "OPENAI_URL", "https://a.example.test/v1/chat/completions")
    monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_REPAIR_KEY")
    monkeypatch.setenv("TEST_REPAIR_KEY", "sk-tes...6789")  # gitleaks:allow -- test fixture
    monkeypatch.setenv("REPAIR_EXTRA_BODY", "")
    monkeypatch.setenv("REPAIR_OPENAI_RETRIES", "0")
    monkeypatch.setenv("REPAIR_TRANSPORT_RETRIES", "0")
    monkeypatch.delenv("REPAIR_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("REPAIR_KEY_POOL", raising=False)
    monkeypatch.setenv("REPAIR_QUOTA_LEDGER", str(tmp_path / "quota.json"))
    monkeypatch.setattr(repair_runtime, "sleep", lambda *_: None)

    calls = []

    def fake(url, body, timeout=180, headers=None):
        calls.append(url)
        return {"choices": [{"message": {"content": "fixed"}}]}

    monkeypatch.setattr(repair_http, "_post_json", fake)

    quota_ledger.mark_exhausted("TEST_REPAIR_KEY", model=repair_http.MODEL)
    assert repair.llm_openai("P", None) == repair.LLM_UNREACHABLE
    assert calls == []


def test_two_processes_never_lose_each_others_counts(tmp_path):
    """The generate and merge loops write one file (#562)."""
    import json
    import subprocess
    import sys

    path = tmp_path / "quota.json"
    code = """
import sys
from dubtitlerr.pipeline import quota_ledger
for _ in range(60):
    quota_ledger._update(sys.argv[2], lambda e: e.update(count=e.get("count", 0) + 1), path=sys.argv[1], day="d")
"""
    procs = [subprocess.Popen([sys.executable, "-c", code, str(path), key]) for key in ("A", "B", "A")]
    assert [p.wait() for p in procs] == [0, 0, 0]
    keys = json.loads(path.read_text())["keys"]
    assert (keys["A"]["count"], keys["B"]["count"]) == (120, 60)
