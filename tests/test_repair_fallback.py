"""REPAIR_FALLBACK_MODELS: a failed or refusing endpoint hands the line to the next one (#445)."""

import json

import pytest

from dubtitlerr.pipeline import repair, repair_http, repair_runtime

PRIMARY = "https://a.example.test/v1/chat/completions"
SECOND = "https://b.example.test/v1/chat/completions"
OK = {"choices": [{"message": {"content": "fixed line"}}]}


@pytest.fixture
def env(monkeypatch):
    monkeypatch.setattr(repair_http, "OPENAI_URL", PRIMARY)
    monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_REPAIR_KEY")
    monkeypatch.setenv("TEST_REPAIR_KEY", "sk-tes...6789")  # gitleaks:allow -- test fixture
    monkeypatch.setenv("REPAIR_EXTRA_BODY", "")
    monkeypatch.setenv("REPAIR_OPENAI_RETRIES", "0")
    monkeypatch.setenv("REPAIR_TRANSPORT_RETRIES", "0")
    monkeypatch.delenv("REPAIR_FALLBACK_MODELS", raising=False)
    monkeypatch.setattr(repair_runtime, "sleep", lambda *_: None)


def script(monkeypatch, outcomes):
    """outcomes keyed by url: an exception instance is raised, anything else returned."""
    calls = []

    def fake(url, body, timeout=180, headers=None):
        calls.append((url, body.get("model"), body.get("max_tokens")))
        out = outcomes[url]
        if isinstance(out, BaseException):
            out.not_sent = False
            raise out
        return out

    monkeypatch.setattr(repair_http, "_post_json", fake)
    return calls


def fallback(model="second/model", **kw):
    return json.dumps([{"model": model, "url": SECOND, "key_env": "TEST_REPAIR_KEY", **kw}])


def test_transport_failure_falls_back_to_the_next_endpoint(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset"), SECOND: OK})
    assert repair.llm_openai("P", None) == "fixed line"
    assert [c[0] for c in calls] == [PRIMARY, SECOND]
    assert calls[1][1] == "second/model"


def test_a_good_primary_answer_never_touches_the_fallback(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    calls = script(monkeypatch, {PRIMARY: OK})
    assert repair.llm_openai("P", None) == "fixed line"
    assert [c[0] for c in calls] == [PRIMARY]


def test_a_rejection_hands_the_line_to_the_next_endpoint(env, monkeypatch):
    """#445: a 400 from one endpoint (a model id it does not serve, a prompt over its context) says nothing about the
    next model, so the line moves on. The later answer wins and the line is not marked rejected."""
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    calls = script(monkeypatch, {PRIMARY: repair_http._HttpError(400, "HTTP 400: bad"), SECOND: OK})
    repair_http._take_reject()
    assert repair.llm_openai("P", None) == "fixed line"
    assert [c[0] for c in calls] == [PRIMARY, SECOND]
    assert repair_http._take_reject() is None


def test_a_rejection_from_every_endpoint_is_an_answer_not_an_outage(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    calls = script(
        monkeypatch,
        {PRIMARY: repair_http._HttpError(400, "HTTP 400: bad"), SECOND: repair_http._HttpError(422, "HTTP 422: bad")},
    )
    repair_http._take_reject()
    assert repair.llm_openai("P", None) == ""
    assert [c[0] for c in calls] == [PRIMARY, SECOND]
    assert repair_http._take_reject() == 422


def test_an_outage_then_a_rejection_is_still_not_an_outage(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    script(monkeypatch, {PRIMARY: repair_http._HttpError(400, "HTTP 400: bad"), SECOND: ConnectionResetError("reset")})
    assert repair.llm_openai("P", None) == ""


def test_server_error_falls_back(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    calls = script(monkeypatch, {PRIMARY: repair_http._HttpError(503, "HTTP 503: down"), SECOND: OK})
    assert repair.llm_openai("P", None) == "fixed line"
    assert [c[0] for c in calls] == [PRIMARY, SECOND]


def test_max_tokens_can_be_set_per_endpoint(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback(max_tokens=777))
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset"), SECOND: OK})
    assert repair.llm_openai("P", None) == "fixed line"
    assert calls[1][2] == 777


def test_a_bad_max_tokens_in_a_spec_does_not_crash_the_chain(env, monkeypatch):
    """A hand-edited chain value ("max_tokens": "1200") must not raise out of llm_openai:
    int() ran inside the endpoints list comprehension. Use the primary budget instead."""
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback(max_tokens="not-a-number"))
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset"), SECOND: OK})
    assert repair.llm_openai("P", None) == "fixed line"
    assert [c[0] for c in calls] == [PRIMARY, SECOND]
    assert calls[1][2] == repair_http.OPENAI_MAX_TOKENS


def test_a_malformed_fallback_list_is_ignored(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", "{not json")
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset")})
    assert repair.llm_openai("P", None) == repair.LLM_UNREACHABLE
    assert [c[0] for c in calls] == [PRIMARY]


def test_an_endpoint_with_no_key_is_skipped(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", json.dumps([{"model": "m", "url": SECOND, "key_env": "NOPE_UNSET"}]))
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset")})
    assert repair.llm_openai("P", None) == repair.LLM_UNREACHABLE
    assert [c[0] for c in calls] == [PRIMARY]  # the second was never asked


def test_all_endpoints_failing_is_unreachable(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", fallback())
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("a"), SECOND: TimeoutError("b")})
    assert repair.llm_openai("P", None) == repair.LLM_UNREACHABLE
    assert [c[0] for c in calls] == [PRIMARY, SECOND]


def test_a_comma_list_of_model_ids_is_accepted(env, monkeypatch):
    """The runbook's operator form: bare ids inherit the primary endpoint and key."""
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", "free/one:free, free/two:free")
    seen = []

    def fake(url, body, timeout=180, headers=None):
        seen.append(body["model"])
        if len(seen) == 1:
            raise ConnectionError("primary down")
        return {"choices": [{"message": {"content": "from fallback"}}]}

    monkeypatch.setattr(repair_http, "_post_json", fake)
    assert repair.llm_openai("P", "primary/model") == "from fallback"
    assert seen == ["primary/model", "free/one:free"]


def test_a_broken_json_array_is_still_an_error(env, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", '[{"model": "x"')
    calls = script(monkeypatch, {PRIMARY: ConnectionResetError("reset")})
    assert repair.llm_openai("P", None) == repair.LLM_UNREACHABLE
    assert [c[0] for c in calls] == [PRIMARY]
