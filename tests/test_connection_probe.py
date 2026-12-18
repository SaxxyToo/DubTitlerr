"""The Probe action on a saved Connection: what it detects, what it stores, and what the export does with it.

A probe sends at most seven tiny synthetic requests. It finds out whether the model thinks, which known field switches
that off, whether JSON mode works and whether the model keeps to the one-line repair contract. The profile it stores
puts the working "thinking off" field into that Connection's requests, underneath the operator's own extra body.
"""

import json

import pytest

from dubtitlerr.settings import settings_api as api
from dubtitlerr.settings import settings_connections as conns
from dubtitlerr.settings import settings_probe as probe
from dubtitlerr.settings import settings_store as store

KEY = "sk-probe-key-0123456789abcdef"  # gitleaks:allow -- test fixture, not a real credential
URL = "https://api.example.test/v1/chat/completions"
FIXED = "It worked. Now we run."


def _chat(content, *, finish="stop", reasoning=None, reasoning_tokens=None):
    msg = {"role": "assistant", "content": content}
    if reasoning:
        msg["reasoning"] = reasoning
    reply = {"choices": [{"message": msg, "finish_reason": finish}]}
    if reasoning_tokens is not None:
        reply["usage"] = {"completion_tokens_details": {"reasoning_tokens": reasoning_tokens}}
    return reply


class Model:
    """A fake endpoint. ``thinks`` unless one of ``off_fields`` (a top-level body key) is sent; ``rejects`` 400s any body
    carrying one of its keys; ``json_ok`` honours response_format; ``line`` is its answer to the repair prompt."""

    def __init__(self, thinks=False, off_fields=(), rejects=(), json_ok=True, line=FIXED, think_shape="field"):
        self.thinks, self.off_fields, self.rejects = thinks, set(off_fields), set(rejects)
        self.json_ok, self.line, self.think_shape = json_ok, line, think_shape
        self.bodies = []

    def __call__(self, body):
        self.bodies.append(body)
        if self.rejects & set(body):
            return 400, None, "HTTP 400"
        thinking = self.thinks and not (self.off_fields & set(body))
        prompt = body["messages"][0]["content"] if "messages" in body else body["prompt"]
        if "response_format" in body:
            answer = '{"ok": true}' if self.json_ok else "ok"
        elif prompt == probe.PING:
            answer = "OK"
        else:
            answer = self.line
        if not thinking:
            return 200, _chat(answer), ""
        if self.think_shape == "inline":
            return 200, _chat(f"<think>hmm</think>\n{answer}"), ""
        if self.think_shape == "cutoff":
            return 200, _chat("", finish="length"), ""
        if self.think_shape == "tokens":
            return 200, _chat(answer, reasoning_tokens=40), ""
        return 200, _chat(answer, reasoning="Let me think."), ""


# -- what a probe detects -------------------------------------------------------------------------------------------


def test_a_model_that_does_not_think_needs_no_flag():
    model = Model()
    got = probe.run("openai", "m", {}, model)
    assert got == {"ok": True, "error": "", "requests": 3, "thinking": "not_needed", "flag": None, "json_mode": True,
                   "contract": "ok"}  # fmt: skip


@pytest.mark.parametrize("shape", ["field", "inline", "cutoff", "tokens"])
def test_thinking_is_seen_in_every_shape_and_the_first_working_flag_is_kept(shape):
    model = Model(thinks=True, off_fields={"reasoning"}, think_shape=shape)
    got = probe.run("openai", "m", {}, model)
    assert (got["thinking"], got["flag"]) == ("off", "reasoning.enabled")
    assert model.bodies[1]["reasoning"] == {"enabled": False}
    assert model.bodies[-1]["reasoning"] == {"enabled": False}  # the contract check runs with the flag on


def test_a_rejected_flag_is_skipped_for_the_next():
    model = Model(thinks=True, off_fields={"reasoning_effort"}, rejects={"reasoning"})
    got = probe.run("openai", "m", {}, model)
    assert (got["thinking"], got["flag"]) == ("off", "reasoning_effort:none")


def test_a_model_that_cannot_stop_thinking_is_reported_within_the_request_cap():
    model = Model(thinks=True)
    got = probe.run("openai", "m", {}, model)
    assert (got["thinking"], got["flag"]) == ("cannot_disable", None)
    assert got["requests"] == len(model.bodies) <= probe.MAX_REQUESTS


def test_the_operators_extra_body_wins_over_a_flag_under_test():
    model = Model(thinks=True, off_fields={"chat_template_kwargs"})
    probe.run("openai", "m", {"reasoning": {"effort": "low"}, "provider": {"order": ["x"]}}, model)
    assert all(b["reasoning"] == {"effort": "low"} and b["provider"] == {"order": ["x"]} for b in model.bodies)


def test_a_failing_plain_request_stops_the_probe():
    def refused(body):
        return 401, None, "HTTP 401"

    got = probe.run("openai", "m", {}, refused)
    assert got["ok"] is False and got["error"] == "HTTP 401" and got["requests"] == 1


def test_a_local_server_gets_no_flag_search():
    """llama.cpp and Ollama already send their own off switch; if the model still thinks, that is reported, not chased."""
    model = Model(thinks=True)
    got = probe.run("llamacpp", "m", {}, model)
    assert (got["thinking"], got["flag"], got["json_mode"]) == ("on_despite_flag", None, None)
    assert got["requests"] == 2 and all(b["chat_template_kwargs"] == {"enable_thinking": False} for b in model.bodies)


def test_json_mode_is_reported_when_it_does_not_hold():
    assert probe.run("openai", "m", {}, Model(json_ok=False))["json_mode"] is False
    assert probe.run("openai", "m", {}, Model(rejects={"response_format"}))["json_mode"] is False


@pytest.mark.parametrize(
    "line, expected",
    [
        (FIXED, "ok"),
        (f"Corrected line: {FIXED}", "wrapped"),
        (f"**{FIXED}**", "wrapped"),
        (probe.CONTRACT_LINE, "failed"),  # an echo is not a repair
        ("", "failed"),
        ("I fixed the punctuation for you, here it is: It worked. Now we run. Let me know!", "failed"),
    ],
)
def test_the_one_line_contract(line, expected):
    assert probe.run("openai", "m", {}, Model(line=line))["contract"] == expected


# -- what the export does with a profile ----------------------------------------------------------------------------


def _conn(**kw):
    base = {"name": "c", "kind": "openai", "url": URL, "model": "m", "model_secondary": "", "extra_body": {},
            "timeout_connect": 10.0, "timeout_read": 120.0}  # fmt: skip
    return {**base, **kw}


def _profile(conn, flag="reasoning.enabled"):
    return {"kind": conn["kind"], "url": conn["url"], "model": conn["model"], "thinking": "off", "flag": flag,
            "json_mode": True, "contract": "ok", "requests": 4, "probed_at": "2026-12-18T00:00:00Z"}  # fmt: skip


def _export(conn, profile, stage="repair"):
    state = store.State()
    state.connections, state.stages, state.conn_keys = [conn], {stage: conn["name"]}, {conn["name"]: KEY}
    state.probes = {conn["name"]: profile} if profile else {}
    return dict(conns.expand(state, "merge" if stage == "repair" else "gen"))


@pytest.mark.parametrize("stage, var", [("repair", "REPAIR_EXTRA_BODY"), ("restore", "RESTORE_OPENAI_EXTRA_BODY"),
                                        ("verify", "VERIFY_OPENAI_EXTRA_BODY")])  # fmt: skip
def test_the_working_flag_reaches_every_stage_that_uses_the_connection(stage, var):
    conn = _conn()
    assert json.loads(_export(conn, _profile(conn), stage)[var]) == {"reasoning": {"enabled": False}}


def test_the_operators_extra_body_wins_in_the_export():
    conn = _conn(extra_body={"reasoning": {"effort": "low"}, "x": 1})
    assert json.loads(_export(conn, _profile(conn))["REPAIR_EXTRA_BODY"]) == {"reasoning": {"effort": "low"}, "x": 1}


def test_a_stale_profile_is_not_applied():
    conn = _conn()
    stale = {**_profile(conn), "model": "an-earlier-model"}
    assert _export(conn, stale)["REPAIR_EXTRA_BODY"] == ""


def test_a_profile_naming_an_unknown_flag_is_never_applied():
    conn = _conn()
    assert conns.profile_problem({**_profile(conn), "flag": "evil"}, conn)
    assert _export(conn, {**_profile(conn), "flag": "evil"})["REPAIR_EXTRA_BODY"] == ""


# -- the API: probe, store, show, forget on change ------------------------------------------------------------------


class _Resp:
    def __init__(self, status, payload):
        self.status, self._raw = status, json.dumps(payload).encode()

    def read(self, n=-1):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_secrets_writable", lambda: True)
    monkeypatch.setattr(conns, "check_test_target", lambda url: (url, ["203.0.113.9"], ""))
    return {"CONFIG_DIR": str(tmp_path), "EFFECTIVE_ENV_FILE": str(tmp_path / "effective.env")}


def _put(env, **body):
    body.setdefault("revision", store.load(env).rev)
    return api.handle("PUT", "/api/settings", body, environ=env)


def _opener_for(model, seen):
    def opener(request, timeout=None):
        seen.append({"url": request.full_url, "auth": request.get_header("Authorization"),
                     "ua": request.get_header("User-agent"), "timeout": timeout})  # fmt: skip
        status, payload, _ = model(json.loads(request.data))
        return _Resp(status, payload)

    return opener


def test_a_probe_stores_a_profile_the_page_shows_and_the_export_applies(env, tmp_path):
    cloud = {"name": "cloud", "kind": "openai", "url": URL, "model": "m", "api_key": KEY}
    assert _put(env, connections=[cloud], stages={"repair": "cloud"})[0] == 200
    seen = []
    model = Model(thinks=True, off_fields={"reasoning"})
    status, got = api.handle("POST", "/api/settings/probe", {"connection": "cloud"}, environ=env,
                             opener=_opener_for(model, seen))  # fmt: skip
    assert status == 200 and got["ok"] is True
    assert got["profile"]["thinking"] == "off" and got["profile"]["flag"] == "reasoning.enabled"
    assert all(s["url"] == URL and s["auth"] == f"Bearer {KEY}" and s["ua"] == "DubTitlerr/probe" for s in seen)
    assert all(s["timeout"] <= api.PROBE_TIMEOUT_CAP for s in seen)

    page = api.handle("GET", "/api/settings", environ=env)[1]
    assert page["probes"]["cloud"]["flag"] == "reasoning.enabled"
    assert "url" not in page["probes"]["cloud"] and KEY not in json.dumps(page)
    exported = dict(conns.expand(store.load(env), "merge"))
    assert json.loads(exported["REPAIR_EXTRA_BODY"]) == {"reasoning": {"enabled": False}}


def test_changing_the_model_forgets_the_profile(env):
    cloud = {"name": "cloud", "kind": "openai", "url": URL, "model": "m", "api_key": KEY}
    _put(env, connections=[cloud], stages={"repair": "cloud"})
    api.handle("POST", "/api/settings/probe", {"connection": "cloud"}, environ=env,
               opener=_opener_for(Model(thinks=True, off_fields={"reasoning"}), []))  # fmt: skip
    assert "cloud" in store.load(env).probes
    status, payload = _put(env, connections=[{**cloud, "model": "m2", "api_key": None}], stages={"repair": "cloud"})
    assert status == 200 and "connection:cloud" in payload["changed"]
    assert store.load(env).probes == {}
    assert dict(conns.expand(store.load(env), "merge"))["REPAIR_EXTRA_BODY"] == ""


def test_a_hosted_connection_without_a_key_is_not_probed(env):
    _put(env, connections=[{"name": "cloud", "kind": "openai", "url": URL, "model": "m"}], stages={})
    status, got = api.handle("POST", "/api/settings/probe", {"connection": "cloud"}, environ=env,
                             opener=_opener_for(Model(), []))  # fmt: skip
    assert status == 200 and got == {"ok": False, "error": "API key not configured", "profile": None}


def test_an_unknown_connection_is_a_400(env):
    assert api.handle("POST", "/api/settings/probe", {"connection": "nope"}, environ=env)[0] == 400


def test_a_failed_probe_stores_nothing(env):
    cloud = {"name": "cloud", "kind": "openai", "url": URL, "model": "m", "api_key": KEY}
    _put(env, connections=[cloud], stages={"repair": "cloud"})

    def refuse(request, timeout=None):
        return _Resp(503, {"error": "busy"})

    status, got = api.handle("POST", "/api/settings/probe", {"connection": "cloud"}, environ=env, opener=refuse)
    assert status == 200 and got["ok"] is False and got["error"] == "HTTP 503"
    assert store.load(env).probes == {}


def test_the_probe_route_is_admin_only():
    from dubtitlerr.review import review_auth

    assert api.ROLE_ENTRIES[("POST", "/api/settings/probe")] == "admin"
    assert review_auth.ROUTE_ROLES[("POST", "/api/settings/probe")] == "admin"
