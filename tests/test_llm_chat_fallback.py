"""The chat stages (verify, acquire, restore) get the same fallback chain the repair stage has.

A free-chain 429 on the primary must not fail the call: the next endpoint answers instead, the
way REPAIR_FALLBACK_MODELS already does for repair. A client rejection (4xx) from the primary is an
answer and stops the chain, exactly as repair treats it; from a fallback it only skips that provider
(#445), because a 400 there usually means the model id or payload dialect is wrong for that
endpoint, not that the prompt is bad.
"""

import json

from fake_servers import FakeServer, chat_reply

from dubtitlerr.core import common
from dubtitlerr.glossary import glossary_verify as gv
from dubtitlerr.pipeline import punctuation as pu

KEY = "sk-tes...6789"  # gitleaks:allow -- test fixture, not a real credential


def _no_sleep(monkeypatch):
    monkeypatch.setenv("TEST_PROVIDER_KEY", KEY)
    monkeypatch.setattr(common.time, "sleep", lambda s: None)


def _ok(text):
    return lambda req: (200, chat_reply(text))


def _chat(url, fallback=None, **kw):
    return common.llm_chat(
        "P",
        backend="openai",
        openai_url=url,
        openai_key_env="TEST_PROVIDER_KEY",
        model="primary-model",
        first_line=False,
        openai_fallback=fallback,
        **kw,
    )


def test_a_429_on_the_primary_moves_to_the_fallback(monkeypatch):
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (429, {"error": "rate"}))
    good = FakeServer(_ok("from the fallback"))
    try:
        out = _chat(bad.url, json.dumps([{"model": "backup", "url": good.url}]))
    finally:
        bad.close()
        good.close()
    assert out == "from the fallback"
    assert len(good.requests) == 1 and good.requests[0]["body"]["model"] == "backup"


def test_a_client_rejection_from_the_primary_stops_the_chain(monkeypatch):
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (400, {"error": "bad request"}))
    good = FakeServer(_ok("must not be asked"))
    try:
        out = _chat(bad.url, json.dumps([{"model": "backup", "url": good.url}]))
    finally:
        bad.close()
        good.close()
    assert out == ""
    assert good.requests == []  # a 4xx from the endpoint the request was built for is an answer


def test_a_400_from_a_fallback_does_not_swallow_the_endpoint_behind_it(monkeypatch):
    """#445, live: a verify pass timed out on the primary, got HTTP 400 from the first fallback, and
    the two healthy endpoints behind it were never asked. A fallback that rejects the model id or the
    payload on every call must skip, not end the chain."""
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (500, {}))
    reject = FakeServer(lambda r: (400, {"error": "unknown model"}))
    good = FakeServer(_ok("the third endpoint"))
    chain = [{"model": "backup", "url": reject.url}, {"model": "third", "url": good.url}]
    try:
        out = _chat(bad.url, json.dumps(chain))
    finally:
        bad.close()
        reject.close()
        good.close()
    assert out == "the third endpoint"
    assert len(reject.requests) == 1 and len(good.requests) == 1
    assert good.requests[0]["body"]["model"] == "third"


def test_a_good_primary_answer_never_touches_the_fallback(monkeypatch):
    _no_sleep(monkeypatch)
    good = FakeServer(_ok("primary answer"))
    spare = FakeServer(_ok("spare"))
    try:
        out = _chat(good.url, json.dumps([{"model": "backup", "url": spare.url}]))
    finally:
        good.close()
        spare.close()
    assert out == "primary answer"
    assert spare.requests == []


def test_a_fallback_spec_inherits_the_primary_url_key_and_budget(monkeypatch):
    _no_sleep(monkeypatch)

    def reply(r):
        return (429, {}) if r["body"].get("model") == "primary-model" else (200, chat_reply("second"))

    srv = FakeServer(reply)
    try:
        out = _chat(srv.url, json.dumps([{"model": "backup"}]), max_tokens=77)
    finally:
        srv.close()
    assert out == "second"
    assert srv.requests[-1]["body"]["model"] == "backup"
    assert srv.requests[-1]["body"]["max_tokens"] == 77
    assert srv.requests[-1]["auth"] == f"Bearer {KEY}"


def test_a_malformed_fallback_value_is_ignored_and_the_primary_still_answers(monkeypatch):
    _no_sleep(monkeypatch)
    srv = FakeServer(_ok("primary ok"))
    try:
        out = _chat(srv.url, "{not json")
    finally:
        srv.close()
    assert out == "primary ok"


def test_a_truncated_primary_reply_moves_to_the_fallback(monkeypatch):
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (200, {"choices": [{"message": {"role": "assistant", "content": ""}, "finish_reason": "length"}]}))
    good = FakeServer(_ok("full answer"))
    try:
        out = _chat(bad.url, json.dumps([{"model": "backup", "url": good.url}]))
    finally:
        bad.close()
        good.close()
    assert out == "full answer"


def test_the_shared_env_chain_applies_when_no_explicit_chain_is_passed(monkeypatch):
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (500, {}))
    good = FakeServer(_ok("via LLM_FALLBACK_MODELS"))
    monkeypatch.setenv("LLM_FALLBACK_MODELS", json.dumps([{"model": "m2", "url": good.url}]))
    try:
        out = _chat(bad.url)
    finally:
        bad.close()
        good.close()
    assert out == "via LLM_FALLBACK_MODELS"


def test_the_verify_stage_takes_its_own_chain_before_the_shared_one(monkeypatch):
    monkeypatch.setenv("VERIFY_FALLBACK_MODELS", '[{"model": "verify-backup"}]')
    monkeypatch.setenv("LLM_FALLBACK_MODELS", '[{"model": "shared"}]')
    assert gv.llm_settings("openai")["openai_fallback"] == '[{"model": "verify-backup"}]'


def test_the_verify_stage_falls_back_to_the_shared_chain_when_its_own_is_unset(monkeypatch):
    monkeypatch.delenv("VERIFY_FALLBACK_MODELS", raising=False)
    monkeypatch.setenv("LLM_FALLBACK_MODELS", '[{"model": "shared"}]')
    assert gv.llm_settings("openai")["openai_fallback"] == '[{"model": "shared"}]'


def test_with_neither_chain_set_the_verify_stage_passes_none(monkeypatch):
    monkeypatch.delenv("VERIFY_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)
    assert gv.llm_settings("openai").get("openai_fallback") is None


def test_the_restore_stage_passes_its_chain_to_llm_chat(monkeypatch):
    monkeypatch.setenv("RESTORE_FALLBACK_MODELS", '[{"model": "restore-backup"}]')
    seen = {}
    monkeypatch.setattr(pu, "llm_chat", lambda prompt, **kw: seen.update(kw) or "")
    pu._ask("P", 10)
    assert seen["openai_fallback"] == '[{"model": "restore-backup"}]'


def test_restore_falls_back_to_the_shared_chain(monkeypatch):
    monkeypatch.delenv("RESTORE_FALLBACK_MODELS", raising=False)
    monkeypatch.setenv("LLM_FALLBACK_MODELS", '[{"model": "shared"}]')
    seen = {}
    monkeypatch.setattr(pu, "llm_chat", lambda prompt, **kw: seen.update(kw) or "")
    pu._ask("P", 10)
    assert seen["openai_fallback"] == '[{"model": "shared"}]'


def test_a_bad_max_tokens_in_a_fallback_spec_does_not_raise(monkeypatch):
    """llm_chat never raises; a malformed max_tokens in the chain must fall back to the
    primary's budget instead of crashing the call."""
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (500, {}))
    good = FakeServer(_ok("ok"))
    try:
        out = _chat(bad.url, json.dumps([{"model": "backup", "url": good.url, "max_tokens": "not-a-number"}]))
    finally:
        bad.close()
        good.close()
    assert out == "ok"


def test_the_llm_key_pool_endpoint_is_tried_after_the_primary(monkeypatch, tmp_path):
    """LLM_KEY_POOL expands into the chat chain the same way it does for repair."""
    _no_sleep(monkeypatch)
    monkeypatch.setenv("REPAIR_QUOTA_LEDGER", str(tmp_path / "quota.json"))
    monkeypatch.setenv("POOL_KEY_A", KEY)
    bad = FakeServer(lambda r: (429, {"error": "rate"}))
    good = FakeServer(_ok("from the pool"))
    monkeypatch.setenv(
        "LLM_KEY_POOL",
        json.dumps({"providers": [{"model": "pool-model", "url": good.url, "key_envs": ["POOL_KEY_A"]}]}),
    )
    try:
        out = _chat(bad.url)
    finally:
        bad.close()
        good.close()
    assert out == "from the pool"
    assert good.requests[0]["body"]["model"] == "pool-model"
    assert good.requests[0]["auth"] == f"Bearer {KEY}"


def test_an_exhausted_chat_key_is_skipped(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    from dubtitlerr.pipeline import quota_ledger

    monkeypatch.setenv("REPAIR_QUOTA_LEDGER", str(tmp_path / "quota.json"))
    monkeypatch.setenv("POOL_KEY_A", KEY)
    quota_ledger.mark_exhausted("TEST_PROVIDER_KEY", model="primary-model")  # the primary key is spent for today
    good = FakeServer(_ok("from the pool"))
    monkeypatch.setenv(
        "LLM_KEY_POOL",
        json.dumps({"providers": [{"model": "pool-model", "url": good.url, "key_envs": ["POOL_KEY_A"]}]}),
    )
    try:
        out = _chat("http://127.0.0.1:1/unused")
    finally:
        good.close()
    assert out == "from the pool"
    assert len(good.requests) == 1


def test_a_chat_429_without_retry_after_marks_the_key_exhausted(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    from dubtitlerr.pipeline import quota_ledger

    monkeypatch.setenv("REPAIR_QUOTA_LEDGER", str(tmp_path / "quota.json"))
    monkeypatch.setenv("POOL_KEY_A", KEY)
    bad = FakeServer(lambda r: (429, {"error": "quota"}))
    monkeypatch.setenv(
        "LLM_KEY_POOL",
        json.dumps({"providers": [{"model": "pool-model", "url": bad.url, "key_envs": ["POOL_KEY_A"]}]}),
    )
    try:
        _chat("http://127.0.0.1:1/unused")
    finally:
        bad.close()
    assert quota_ledger.is_exhausted("POOL_KEY_A", model="pool-model") is True


def test_a_fallback_spec_may_carry_extra_body_as_an_object(monkeypatch):
    """Chain specs carry extra_body as a JSON object (the live nemotron spec has
    {"reasoning": {"enabled": false}}). The chat path handed that dict to
    repair_http._parse_extra_body (expects a string) -> AttributeError: 'dict' object has
    no attribute 'strip'. Live 2026-12-17: verify failed rc=1."""
    _no_sleep(monkeypatch)
    bad = FakeServer(lambda r: (500, {}))
    good = FakeServer(_ok("ok"))
    spec = [{"model": "backup", "url": good.url, "extra_body": {"reasoning": {"enabled": False}}}]
    try:
        out = _chat(bad.url, json.dumps(spec))
    finally:
        bad.close()
        good.close()
    assert out == "ok"
    assert good.requests[0]["body"].get("reasoning") == {"enabled": False}
