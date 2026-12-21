"""The shared wire under both model callers (repair_http and common.llm_chat).

Both callers used to carry their own copy of the HTTP call, the request bodies and the fallback
loop. These tests pin the shared pieces, and that both callers put the same request on the wire
for the same endpoint.
"""

import socket

import pytest
from fake_servers import FakeServer, chat_reply

from dubtitlerr.core import common, llm_transport
from dubtitlerr.pipeline import repair_http

KEY = "sk-test-0123456789"  # gitleaks:allow -- test fixture, not a real credential


def _post(url, **kw):
    return llm_transport.post_json(url, {"q": 1}, connect=5, read=5, deadline=30, **kw)


# -- post_json ------------------------------------------------------------------------------------------------------


def test_post_json_returns_the_decoded_reply_and_merges_headers():
    srv = FakeServer(lambda req: (200, {"ok": True}))
    try:
        assert _post(srv.url, headers={"Authorization": "Bearer x"}) == {"ok": True}
    finally:
        srv.close()
    assert srv.requests[0]["auth"] == "Bearer x"
    assert srv.requests[0]["body"] == {"q": 1}


@pytest.mark.parametrize("status", [302, 404, 429, 503])
def test_post_json_raises_http_error_for_3xx_and_up(status):
    srv = FakeServer(lambda req: (status, {"error": "no"}))
    try:
        with pytest.raises(llm_transport.HttpError) as e:
            _post(srv.url)
    finally:
        srv.close()
    assert e.value.status == status
    assert str(e.value).startswith(f"HTTP {status}: ")


def test_pace_runs_before_the_connection():
    order = []
    srv = FakeServer(lambda req: (order.append("served") or 200, {}))
    try:
        _post(srv.url, pace=lambda: order.append("paced"))
    finally:
        srv.close()
    assert order == ["paced", "served"]


def test_a_refused_connection_is_marked_not_sent():
    with socket.socket() as s:  # a port nothing listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(OSError) as e:
        _post(f"http://127.0.0.1:{port}/v1")
    assert e.value.not_sent is True


def test_the_chat_stages_keep_raising_a_runtime_error_with_the_same_text(monkeypatch):
    """common._post_json used to raise RuntimeError("HTTP <status>: ...") itself; HttpError is one."""
    srv = FakeServer(lambda req: (500, {"error": "boom"}))
    try:
        with pytest.raises(RuntimeError, match=r"^HTTP 500: "):
            common._post_json(srv.url, {})
    finally:
        srv.close()


# -- request bodies -------------------------------------------------------------------------------------------------


def test_chat_body_lets_extra_override_sampling_but_never_the_model_or_messages():
    body = llm_transport.chat_body(
        "P", model="m", max_tokens=10, extra={"temperature": 0.7, "max_tokens": 99, "model": "evil", "messages": []}
    )
    assert body["temperature"] == 0.7 and body["max_tokens"] == 99
    assert body["model"] == "m"
    assert body["messages"] == [{"role": "user", "content": "P"}]


def test_llamacpp_body_turns_thinking_off_and_omits_an_empty_model():
    body = llm_transport.llamacpp_body("P", model="", max_tokens=80)
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert "model" not in body
    assert llm_transport.llamacpp_body("P", model="m", max_tokens=80)["model"] == "m"


def test_ollama_body_turns_thinking_off():
    body = llm_transport.ollama_body("P", model="m")
    assert body == {"model": "m", "prompt": "P", "stream": False, "think": False, "options": {"temperature": 0}}


# -- endpoints and the chain ----------------------------------------------------------------------------------------


def test_an_endpoint_inherits_every_field_its_spec_leaves_out():
    primary = {"url": "u", "model": "m", "key_env": "K", "max_tokens": 50, "extra": {"a": 1}}
    assert llm_transport.endpoint({}, **primary) == primary
    ep = llm_transport.endpoint({"model": "n", "max_tokens": "bad", "extra_body": {"b": 2}}, **primary)
    assert ep == {"url": "u", "model": "n", "key_env": "K", "max_tokens": 50, "extra": {"b": 2}}


def test_skip_exhausted_drops_exhausted_buckets_and_stops_when_all_are_spent():
    eps = [{"key_env": "A", "model": "m1"}, {"key_env": "B", "model": "m1"}]
    logged = []
    assert llm_transport.skip_exhausted(eps, lambda ep: ep["key_env"] == "A", logged.append) == [eps[1]]
    assert logged == ["  quota: 1 endpoint(s) skipped (key exhausted today)"]
    assert llm_transport.skip_exhausted(eps, lambda ep: True, logged.append) == []
    assert logged[-1] == "  quota: every endpoint is exhausted today - skipping this call"
    assert llm_transport.skip_exhausted([], lambda ep: True, logged.append) == []


@pytest.mark.parametrize(
    "answers, expected, asked",
    [
        ([("ok", "a")], ("ok", "a"), 1),
        ([("denied", "")], ("denied", ""), 1),
        ([("fail", "HTTP 503"), ("ok", "b")], ("ok", "b"), 2),
        ([("fail", "x"), ("fail", "y")], ("fail", "y"), 2),
    ],
)
def test_run_chain(answers, expected, asked):
    it = iter(answers)
    seen = []
    eps = [{"model": f"m{i}"} for i in range(len(answers))]
    result = llm_transport.run_chain("P", eps, lambda p, ep: (seen.append(ep["model"]), next(it))[1], lambda *a: None)
    assert result == expected
    assert len(seen) == asked


def test_run_chain_with_no_endpoints_is_a_failure():
    assert llm_transport.run_chain("P", [], lambda p, ep: ("ok", "x"), lambda *a: None) == ("fail", "no endpoint")


def test_a_rejection_from_a_fallback_endpoint_does_not_end_the_chain():
    """#445: a 400 from a fallback says something about that provider (model id, payload dialect), not
    about the prompt -- the endpoints behind it were never asked."""
    answers = iter([("fail", "TimeoutError"), ("denied", ""), ("ok", "c")])
    seen = []
    eps = [{"model": f"m{i}"} for i in range(3)]
    logged = []
    result = llm_transport.run_chain("P", eps, lambda p, ep: (seen.append(ep["model"]), next(answers))[1], logged.append)
    assert result == ("ok", "c")
    assert seen == ["m0", "m1", "m2"]
    assert logged[1] == "  llm fallback 3/3 (m1, after a rejection)"


def test_a_chain_that_only_saw_a_fallback_rejection_reports_denied():
    """Nothing answered, but a model did refuse this prompt: that is an answer, not an outage."""
    answers = iter([("fail", "TimeoutError"), ("denied", "")])
    eps = [{"model": "m0"}, {"model": "m1"}]
    assert llm_transport.run_chain("P", eps, lambda p, ep: next(answers), lambda *a: None) == ("denied", "")


def test_an_empty_reply_after_a_fallback_rejection_still_reads_as_empty():
    answers = iter([("fail", "HTTP 503"), ("denied", ""), ("empty", "")])
    eps = [{"model": f"m{i}"} for i in range(3)]
    assert llm_transport.run_chain("P", eps, lambda p, ep: next(answers), lambda *a: None) == ("empty", "")


# -- both callers, one wire -----------------------------------------------------------------------------------------


def test_repair_and_the_chat_stages_send_the_same_request_to_the_same_endpoint(monkeypatch):
    """Everything but the User-Agent (which names the stage) is identical."""
    monkeypatch.setenv("TEST_KEY", KEY)
    for var in ("REPAIR_FALLBACK_MODELS", "REPAIR_KEY_POOL", "LLM_FALLBACK_MODELS", "LLM_KEY_POOL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REPAIR_EXTRA_BODY", '{"reasoning": {"enabled": false}}')
    srv = FakeServer(lambda req: (200, chat_reply("Fixed.")))
    try:
        monkeypatch.setattr(repair_http, "OPENAI_URL", srv.url)
        monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_KEY")
        monkeypatch.setattr(repair_http, "OPENAI_MAX_TOKENS", 64)
        assert repair_http.llm_openai("P", "m") == "Fixed."
        out = common.llm_chat(
            "P", backend="openai", openai_url=srv.url, openai_key_env="TEST_KEY", model="m", max_tokens=64,
            openai_extra_body='{"reasoning": {"enabled": false}}',
        )  # fmt: skip
        assert out == "Fixed."
    finally:
        srv.close()
    repair_req, chat_req = srv.requests
    assert repair_req["body"] == chat_req["body"]
    assert repair_req["auth"] == chat_req["auth"] == f"Bearer {KEY}"
    assert (repair_req["ua"], chat_req["ua"]) == ("DubTitlerr/repair", "DubTitlerr/glossary")
