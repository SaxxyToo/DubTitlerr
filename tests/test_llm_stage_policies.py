"""Repair and the chat stages (glossary verify/acquire, punctuation restore) follow the same rules.

Each test is one place the two had drifted apart:
  * a dead or unauthorised key (401/403) moves on to the next endpoint on every stage;
  * an empty reply tries the next endpoint on every stage, and repair still reads "nobody had
    an answer" as no repair, not as an outage;
  * a key is only ever sent over https or to loopback, repair included;
  * restore takes an extra request body like repair and verify;
  * llama.cpp repair honours REPAIR_MAX_TOKENS when it is set.
"""

import json

import pytest

from dubtitlerr.core import common
from dubtitlerr.pipeline import punctuation, repair_http
from dubtitlerr.settings import settings_connections as conns

KEY = "sk-test-0123456789"  # gitleaks:allow -- test fixture, not a real credential
PRIMARY = "https://primary.example.test/v1/chat/completions"
BACKUP = "https://backup.example.test/v1/chat/completions"


def _reply(content, finish="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}]}


@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setenv("TEST_KEY", KEY)
    for var in ("REPAIR_FALLBACK_MODELS", "REPAIR_KEY_POOL", "LLM_FALLBACK_MODELS", "LLM_KEY_POOL", "REPAIR_TRANSPORT_RETRIES"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("REPAIR_EXTRA_BODY", "")
    monkeypatch.setattr(common.time, "sleep", lambda s: None)
    monkeypatch.setattr(repair_http.rt, "retry_sleep", lambda s: None)
    monkeypatch.setattr(repair_http, "OPENAI_URL", PRIMARY)
    monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_KEY")


def _script(monkeypatch, *outcomes):
    """repair_http._post_json answers from ``outcomes`` in order and records each URL it was asked."""
    asked = []
    it = iter(outcomes)

    def fake(url, body, headers=None):
        asked.append(url)
        out = next(it)
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(repair_http, "_post_json", fake)
    return asked


def _chat(**kw):
    return common.llm_chat("P", backend="openai", openai_url=PRIMARY, openai_key_env="TEST_KEY", model="m", **kw)


# -- a dead key moves on --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403])
def test_a_dead_key_on_a_chat_stage_moves_to_the_next_endpoint(quiet, monkeypatch, status):
    asked = _script(monkeypatch, repair_http._HttpError(status, f"HTTP {status}: b''"), _reply("From the backup."))
    out = _chat(openai_fallback=json.dumps([{"model": "b", "url": BACKUP}]))
    assert out == "From the backup."
    assert asked == [PRIMARY, BACKUP]


def test_a_rejected_request_moves_to_the_next_chat_endpoint(quiet, monkeypatch):
    """#445: a 400 is about the request as that endpoint saw it; the next model may take it."""
    asked = _script(monkeypatch, repair_http._HttpError(400, "HTTP 400: b''"), _reply("From the backup."))
    assert _chat(openai_fallback=json.dumps([{"model": "b", "url": BACKUP}])) == "From the backup."
    assert asked == [PRIMARY, BACKUP]


def test_a_request_every_chat_endpoint_rejects_is_denied_not_an_outage(quiet, monkeypatch):
    asked = _script(monkeypatch, repair_http._HttpError(400, "HTTP 400: b''"), repair_http._HttpError(413, "HTTP 413: b''"))
    assert _chat(openai_fallback=json.dumps([{"model": "b", "url": BACKUP}])) == ""
    assert common.llm_last_outcome() == "denied"
    assert asked == [PRIMARY, BACKUP]


# -- an empty reply tries the next endpoint -------------------------------------------------------------------------


def test_an_empty_repair_reply_tries_the_next_endpoint(quiet, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", json.dumps([{"model": "b", "url": BACKUP}]))
    asked = _script(monkeypatch, _reply(""), _reply("Fixed by the backup."))
    assert repair_http.llm_openai("P", None) == "Fixed by the backup."
    assert asked == [PRIMARY, BACKUP]


def test_every_endpoint_empty_is_no_repair_not_an_outage(quiet, monkeypatch):
    """An episode refuses itself after a run of unreachable lines; a model that answered nothing is not that."""
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", json.dumps([{"model": "b", "url": BACKUP}]))
    _script(monkeypatch, _reply(""), _reply(""))
    assert repair_http.llm_openai("P", None) == ""


def test_an_outage_then_an_empty_answer_is_no_repair(quiet, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", json.dumps([{"model": "b", "url": BACKUP}]))
    _script(monkeypatch, OSError("down"), _reply(""))
    assert repair_http.llm_openai("P", None) == ""


def test_an_outage_on_every_endpoint_is_still_unreachable(quiet, monkeypatch):
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", json.dumps([{"model": "b", "url": BACKUP}]))
    _script(monkeypatch, OSError("down"), OSError("down"))
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE


# -- a key only travels over https or to loopback -------------------------------------------------------------------


def test_repair_never_sends_a_key_over_plain_http_to_another_machine(quiet, monkeypatch, capsys):
    monkeypatch.setattr(repair_http, "OPENAI_URL", "http://192.0.2.10:8080/v1/chat/completions")
    asked = _script(monkeypatch, _reply("must not be asked"))
    assert repair_http.llm_openai("P", None) == repair_http.LLM_UNREACHABLE
    assert asked == []
    assert "only be sent over https" in capsys.readouterr().out


def test_repair_still_sends_a_key_to_loopback_over_http(quiet, monkeypatch):
    monkeypatch.setattr(repair_http, "OPENAI_URL", "http://127.0.0.1:8080/v1/chat/completions")
    asked = _script(monkeypatch, _reply("Fixed."))
    assert repair_http.llm_openai("P", None) == "Fixed."
    assert asked == ["http://127.0.0.1:8080/v1/chat/completions"]


def test_a_refused_fallback_url_is_skipped_and_the_next_one_answers(quiet, monkeypatch):
    chain = [{"model": "b", "url": "http://192.0.2.10/v1/chat/completions"}, {"model": "c", "url": BACKUP}]
    monkeypatch.setenv("REPAIR_FALLBACK_MODELS", json.dumps(chain))
    asked = _script(monkeypatch, OSError("down"), _reply("From c."))
    assert repair_http.llm_openai("P", None) == "From c."
    assert "192.0.2.10" not in " ".join(asked)


# -- restore takes an extra body ------------------------------------------------------------------------------------


def test_restore_sends_its_extra_body(monkeypatch):
    monkeypatch.setattr(punctuation, "RESTORE_BACKEND", "openai")
    monkeypatch.setattr(punctuation, "RESTORE_OPENAI_URL", PRIMARY)
    monkeypatch.setattr(punctuation, "RESTORE_OPENAI_KEY_ENV", "TEST_KEY")
    monkeypatch.setattr(punctuation, "RESTORE_OPENAI_EXTRA_BODY", '{"reasoning": {"enabled": false}}')
    monkeypatch.setenv("TEST_KEY", KEY)
    monkeypatch.delenv("RESTORE_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("LLM_KEY_POOL", raising=False)
    bodies = []
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: bodies.append(body) or _reply("a b."))
    assert punctuation._ask("P", 2) == "a b."
    assert bodies[0]["reasoning"] == {"enabled": False}


@pytest.mark.parametrize(
    "env, expected",
    [
        ({}, ""),
        ({"REPAIR_EXTRA_BODY": '{"x": 1}'}, '{"x": 1}'),  # follows repair, like the restore URL and key do
        ({"REPAIR_EXTRA_BODY": '{"x": 1}', "RESTORE_OPENAI_EXTRA_BODY": ""}, ""),  # set empty: deliberately none
        ({"RESTORE_OPENAI_EXTRA_BODY": '{"y": 2}'}, '{"y": 2}'),
    ],
)
def test_restore_extra_body_falls_back_to_repairs(monkeypatch, env, expected):
    for var in ("REPAIR_EXTRA_BODY", "RESTORE_OPENAI_EXTRA_BODY"):
        monkeypatch.delenv(var, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    assert punctuation.restore_extra_body() == expected


def test_a_hosted_restore_connection_exports_its_extra_body():
    conn = {
        "name": "r", "kind": "openai", "url": PRIMARY, "model": "m", "model_secondary": "",
        "extra_body": {"reasoning": {"enabled": False}}, "timeout_connect": 10.0, "timeout_read": 120.0,
    }  # fmt: skip
    env = dict(conns._stage_env("restore", conn, KEY, {}))
    assert json.loads(env["RESTORE_OPENAI_EXTRA_BODY"]) == {"reasoning": {"enabled": False}}


def test_a_local_restore_connection_clears_a_stale_extra_body():
    conn = {
        "name": "r", "kind": "llamacpp", "url": "http://127.0.0.1:8090/v1/chat/completions", "model": "m",
        "model_secondary": "", "extra_body": {}, "timeout_connect": 10.0, "timeout_read": 120.0,
    }  # fmt: skip
    env = dict(conns._stage_env("restore", conn, "", {}))
    assert env["RESTORE_OPENAI_EXTRA_BODY"] == ""


# -- llama.cpp repair honours REPAIR_MAX_TOKENS ---------------------------------------------------------------------


@pytest.mark.parametrize("value, expected", [(None, 80), ("512", 512)])
def test_llamacpp_repair_token_cap(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("REPAIR_MAX_TOKENS", raising=False)
    else:
        monkeypatch.setenv("REPAIR_MAX_TOKENS", value)
    bodies = []
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: bodies.append(body) or _reply("Fixed."))
    assert repair_http.llm_llamacpp("P", "m") == "Fixed."
    assert bodies[0]["max_tokens"] == expected
