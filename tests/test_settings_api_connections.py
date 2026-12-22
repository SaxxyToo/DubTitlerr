"""[S-7] [S-8] Connections through PUT /api/settings and the Test action: keys are write-only, a new URL drops the stored key,
link-local targets are refused, and a stage can only name a connection that exists."""

import http.server
import json
import os
import socket
import stat
import threading
import urllib.error

import pytest

from dubtitlerr.settings import settings_api as api
from dubtitlerr.settings import settings_connections as conns
from dubtitlerr.settings import settings_store as store

KEY = "sk-conn-key-0123456789abcdef"  # gitleaks:allow -- test fixture, not a real credential
LOCAL = {"name": "local", "kind": "llamacpp", "url": "http://192.168.1.20:8090/v1/chat/completions", "model": "qwen3-4b-instruct"}
CLOUD = {
    "name": "cloud",
    "kind": "openai",
    "url": "https://api.example.test/v1/chat/completions",
    "model": "gpt-x",
    "api_key": KEY,
}


@pytest.fixture
def env(tmp_path):
    return {"CONFIG_DIR": str(tmp_path), "EFFECTIVE_ENV_FILE": str(tmp_path / "effective.env")}


@pytest.fixture(autouse=True)
def login_on(monkeypatch):
    monkeypatch.setattr(api, "_secrets_writable", lambda: True)


@pytest.fixture(autouse=True)
def mock_dns(monkeypatch):
    real_gai = socket.getaddrinfo

    def fake_gai(host, port, *args, **kwargs):
        if host == "api.example.test":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port or 443))]
        return real_gai(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", fake_gai)


def put(env, **body):
    if "revision" not in body:
        body["revision"] = store.load(env).rev
    return api.handle("PUT", "/api/settings", body, environ=env)


def listed(env):
    return {c["name"]: c for c in api.handle("GET", "/api/settings", environ=env)[1]["connections"]}


def test_a_connection_is_created_picked_for_a_stage_and_the_key_is_only_a_flag(env, tmp_path):
    status, payload = put(env, connections=[LOCAL, CLOUD], stages={"repair": "cloud", "verify": "local"})
    assert status == 200 and payload["changed"] == ["connection:cloud", "connection:local", "stages"]
    got = api.handle("GET", "/api/settings", environ=env)[1]
    assert got["stages"] == {"repair": "cloud", "verify": "local"}
    assert listed(env)["cloud"]["api_key"] == {"set": True} and listed(env)["local"]["api_key"] == {"set": False}
    assert KEY not in json.dumps(got)
    assert stat.S_IMODE(os.stat(tmp_path / "secrets.json").st_mode) == 0o600
    assert KEY in (tmp_path / "secrets.json").read_text() and KEY not in (tmp_path / "settings.json").read_text()


def test_a_changed_url_without_a_new_key_leaves_the_key_unset(env):
    put(env, connections=[CLOUD])
    moved = {k: v for k, v in CLOUD.items() if k != "api_key"} | {"url": "https://attacker.example.test/v1/chat/completions"}
    status, payload = put(env, connections=[moved])
    assert status == 200 and listed(env)["cloud"]["api_key"] == {"set": False}
    assert store.load(env).conn_keys == {}


def test_a_changed_url_with_a_key_in_the_same_save_keeps_that_key(env):
    put(env, connections=[CLOUD])
    moved = {**CLOUD, "url": "https://other.example.test/v1/chat/completions", "api_key": KEY + "-new"}
    assert put(env, connections=[moved])[0] == 200
    assert store.load(env).conn_keys == {"cloud": KEY + "-new"}


def test_an_unchanged_connection_without_a_key_field_keeps_its_key(env):
    put(env, connections=[CLOUD])
    kept = {k: v for k, v in CLOUD.items() if k != "api_key"} | {"model": "gpt-y"}
    assert put(env, connections=[kept])[0] == 200 and store.load(env).conn_keys == {"cloud": KEY}


def test_a_key_can_be_cleared_and_a_deleted_connection_takes_its_key_along(env):
    put(env, connections=[CLOUD, LOCAL])
    assert put(env, connections=[{**CLOUD, "api_key": {"clear": True}}, LOCAL])[0] == 200 and store.load(env).conn_keys == {}
    put(env, connections=[CLOUD, LOCAL])
    assert put(env, connections=[LOCAL])[0] == 200 and store.load(env).conn_keys == {} and list(listed(env)) == ["local"]


def test_a_link_local_url_is_refused_with_400_naming_the_field(env, tmp_path):
    status, payload = put(env, connections=[{**LOCAL, "url": "http://169.254.169.254/latest"}])
    assert (
        status == 400 and "link-local" in payload["errors"]["connections.local.url"] and not (tmp_path / "settings.json").exists()
    )


def test_a_stage_may_not_name_a_connection_that_does_not_exist_or_was_deleted(env):
    status, payload = put(env, connections=[LOCAL], stages={"repair": "ghost"})
    assert status == 400 and payload["errors"] == {"stages.repair": "points at a connection that does not exist"}
    put(env, connections=[LOCAL], stages={"repair": "local"})
    status, payload = put(env, connections=[])
    assert status == 400 and "stages.repair" in payload["errors"]
    assert (
        put(env, connections=[], stages={"repair": None})[0] == 200
        and api.handle("GET", "/api/settings", environ=env)[1]["stages"] == {}
    )


def test_key_rules_name_the_field(env):
    status, payload = put(env, connections=[{**LOCAL, "api_key": KEY}])
    assert status == 400 and "OpenAI" in payload["errors"]["connections.local.api_key"]
    status, payload = put(env, connections=[{**CLOUD, "url": "http://192.168.1.20/v1/chat/completions"}])
    assert status == 400 and "https" in payload["errors"]["connections.cloud.api_key"]
    status, payload = put(env, connections=[LOCAL, LOCAL])
    assert status == 400 and "already used" in payload["errors"]["connections.local.name"]


def test_a_connection_key_needs_login_and_writes_nothing_without_it(env, tmp_path, monkeypatch):
    monkeypatch.setattr(api, "_secrets_writable", lambda: False)
    assert put(env, connections=[CLOUD])[0] == 403 and not (tmp_path / "secrets.json").exists()
    assert put(env, connections=[LOCAL])[0] == 200, "a connection with no key is not a secret write"


def test_the_audit_line_names_the_connection_url_host_and_never_the_key(env, capsys):
    put(env, connections=[CLOUD])
    out = capsys.readouterr().out
    assert "connection:cloud" in out and "url connection cloud=https://api.example.test/v1/chat/completions" in out
    assert "connection:cloud.api_key" in out and KEY not in out


def test_refuse_two_different_ollama_connections_across_stages(env):
    oll1 = {"name": "oll1", "kind": "ollama", "url": "http://127.0.0.1:11434/api/generate"}
    oll2 = {"name": "oll2", "kind": "ollama", "url": "http://192.168.1.50:11434/api/generate"}
    status, payload = put(env, connections=[oll1, oll2], stages={"repair": "oll1", "verify": "oll2"})
    assert status == 400
    assert "stages.verify" in payload["errors"] or "stages.repair" in payload["errors"]


def test_decision_stage_refuses_host_decision_client_will_not_call(env):
    openai_bad = {"name": "bad_dec", "kind": "openai", "url": "https://api.openai.com/v1/chat/completions", "model": "gpt-4o"}
    status, payload = put(env, connections=[openai_bad], stages={"decision": "bad_dec"})
    assert status == 400
    assert "decision_client" in payload["errors"]["stages.decision"]


class Response:
    status = 200

    def read(self):
        return b"{}"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_test_action_probes_a_saved_connection_with_its_key_and_models_address(env):
    put(env, connections=[CLOUD])
    seen = []

    def opener(request, timeout=None):
        seen.append((request.full_url, request.get_header("Authorization"), timeout))
        return Response()

    status, payload = api.handle("POST", "/api/settings/test", {"connection": "cloud"}, environ=env, opener=opener)
    assert status == 200 and payload["ok"] is True
    # The hostname (api.example.test) is kept in the URL; socket is pinned
    assert seen == [("https://api.example.test/v1/models", f"Bearer {KEY}", 10.0)]
    assert KEY not in json.dumps(payload)


def test_a_failing_probe_cannot_carry_the_key_or_the_query(env):
    put(env, connections=[CLOUD])

    def opener(request, timeout=None):
        raise urllib.error.URLError(f"connection failed to {request.full_url}?key={KEY}")

    status, payload = api.handle("POST", "/api/settings/test", {"connection": "cloud"}, environ=env, opener=opener)
    assert status == 200 and payload["ok"] is False and KEY not in json.dumps(payload)


def test_testing_a_connection_that_does_not_exist_is_400_and_a_keyless_openai_one_says_so(env):
    assert api.handle("POST", "/api/settings/test", {"connection": "ghost"}, environ=env)[0] == 400
    put(env, connections=[{k: v for k, v in CLOUD.items() if k != "api_key"}])
    assert api.handle("POST", "/api/settings/test", {"connection": "cloud"}, environ=env)[1]["error"] == "API key not configured"


def test_the_test_action_is_an_admin_route():
    assert api.ROLE_ENTRIES[("POST", "/api/settings/test")] == "admin"


# --- S2: Fetch models -----------------------------------------------------------------------------------------------------


def test_the_model_list_address_strips_the_operation_the_url_names():
    assert conns.models_probe_url("openai", "https://h/v1/chat/completions") == "https://h/v1/models"
    assert conns.models_probe_url("llamacpp", "http://h:8090") == "http://h:8090/v1/models"
    assert conns.models_probe_url("openai", "http://h:9000/v1/audio/transcriptions") == "http://h:9000/v1/models"
    assert conns.models_probe_url("llamacpp", "http://h:8090/v1/") == "http://h:8090/v1/models"
    assert conns.models_probe_url("ollama", "http://h:11434/api/generate") == "http://h:11434/api/tags"
    assert conns.models_probe_url("ollama", "http://h:11434") == "http://h:11434/api/tags"


def test_a_model_list_keeps_the_names_a_connection_can_store():
    assert conns.model_ids("openai", {"data": [{"id": "qwen3-4b-instruct"}, {"id": "gpt-x"}, {"id": "bad name"}]}) == [
        "qwen3-4b-instruct",
        "gpt-x",
    ]
    assert conns.model_ids("ollama", {"models": [{"name": "llama3.2:3b"}, {"model": "qwen3:4b"}]}) == [
        "llama3.2:3b",
        "qwen3:4b",
    ]
    assert conns.model_ids("openai", {"data": "nope"}) == []
    assert conns.model_ids("openai", {"data": [{"id": "x"}, {"id": "x"}]}) == ["x"]


class ModelServer:
    """A local stand-in for llama-swap or Ollama: answers one path with one JSON body and records every request."""

    def __init__(self, path, body, status=200):
        seen = self.seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, self.headers.get("Authorization")))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(body if status < 400 else b"{}")

            def log_message(self, format, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.path = path
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def test_fetch_models_asks_a_keyless_openai_server_and_returns_its_ids(env):
    server = ModelServer("/v1/models", b'{"object":"list","data":[{"id":"qwen3-4b-instruct"},{"id":"qwen3-8b"}]}')
    try:
        put(env, connections=[{"name": "swap", "kind": "llamacpp", "url": server.url + "/v1/chat/completions"}])
        status, payload = api.handle("POST", "/api/settings/models", {"connection": "swap"}, environ=env)
    finally:
        server.close()
    assert status == 200 and payload["ok"] is True
    assert payload["models"] == ["qwen3-4b-instruct", "qwen3-8b"]
    assert server.seen == [("/v1/models", None)], "a keyless llama-swap probe carries no Authorization header"


def test_fetch_models_reads_ollama_api_tags(env):
    server = ModelServer("/api/tags", b'{"models":[{"name":"llama3.2:3b","model":"llama3.2:3b"}]}')
    try:
        put(env, connections=[{"name": "oll", "kind": "ollama", "url": server.url + "/api/generate"}])
        status, payload = api.handle("POST", "/api/settings/models", {"connection": "oll"}, environ=env)
    finally:
        server.close()
    assert status == 200 and payload["ok"] is True and payload["models"] == ["llama3.2:3b"]
    assert server.seen == [("/api/tags", None)]


def test_fetch_models_sends_a_stored_key_but_never_returns_it(env):
    server = ModelServer("/v1/models", b'{"data":[{"id":"gpt-x"}]}')
    try:
        put(env, connections=[{**CLOUD, "url": server.url + "/v1/chat/completions"}])
        status, payload = api.handle("POST", "/api/settings/models", {"connection": "cloud"}, environ=env)
    finally:
        server.close()
    # The key travels over plain http only because the host is loopback, the same rule key_problem applies.
    assert server.seen == [("/v1/models", f"Bearer {KEY}")]
    assert status == 200 and payload["ok"] is True and payload["models"] == ["gpt-x"]
    assert KEY not in json.dumps(payload)


def test_fetch_models_on_a_bad_target_is_a_clear_error_not_a_crash(env):
    assert api.handle("POST", "/api/settings/models", {"connection": "ghost"}, environ=env)[0] == 400
    server = ModelServer("/v1/models", b"{}", status=404)
    try:
        put(env, connections=[{"name": "gone", "kind": "llamacpp", "url": server.url + "/v1/chat/completions"}])
        status, payload = api.handle("POST", "/api/settings/models", {"connection": "gone"}, environ=env)
    finally:
        server.close()
    assert status == 200 and payload["ok"] is False and payload["error"] == "HTTP 404"
    other = ModelServer("/v1/models", b"not json")
    try:
        put(env, connections=[{"name": "junk", "kind": "llamacpp", "url": other.url + "/v1/chat/completions"}])
        status, payload = api.handle("POST", "/api/settings/models", {"connection": "junk"}, environ=env)
    finally:
        other.close()
    assert status == 200 and payload["ok"] is False and "JSON" in payload["error"]


def test_fetch_models_refuses_a_target_that_resolves_to_link_local(env, monkeypatch):
    put(env, connections=[{"name": "meta", "kind": "llamacpp", "url": "http://some-host.test:8090/v1/chat/completions"}])

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, *a, **kw: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))],
    )
    status, payload = api.handle("POST", "/api/settings/models", {"connection": "meta"}, environ=env)
    assert status == 200 and payload["ok"] is False and "link-local" in payload["error"]


def test_fetch_models_probes_the_transcription_endpoint_with_its_key_variable(env, tmp_path):
    server = ModelServer("/v1/models", b'{"data":[{"id":"openai/whisper-1"},{"id":"whisper-large-v3-turbo"}]}')
    secret = "sk-or-...-key"  # gitleaks:allow -- test fixture, not a real credential
    try:
        # The container's ASR_URL is the authority the key travels to; the stored value may
        # refine the path on that same host (here, the retry-safe /v1/audio/transcriptions).
        env["ASR_URL"] = server.url + "/v1/audio/transcriptions"
        put(
            env,
            values={"ASR_URL": server.url + "/v1/audio/transcriptions", "ASR_KEY_ENV": "OPENROUTER_API_KEY"},
            revision=store.load(env).rev,
        )
        env["OPENROUTER_API_KEY"] = secret
        status, payload = api.handle("POST", "/api/settings/models", {"endpoint": "transcription"}, environ=env)
    finally:
        server.close()
        env.pop("OPENROUTER_API_KEY", None)
    assert status == 200 and payload["ok"] is True
    assert payload["models"] == ["openai/whisper-1", "whisper-large-v3-turbo"]
    # The key travels only because the host is loopback, and the answer never carries it.
    assert server.seen == [("/v1/models", f"Bearer {secret}")]
    assert secret not in json.dumps(payload)
    assert not (tmp_path / "settings.json").read_text().count(secret)


def test_fetch_models_will_not_redirect_the_key_to_another_host(env):
    """ASR_URL is admin-writable and the key is not: a stored URL that names a different host
    than the container's must not receive the key at all. This is the exfiltration path --
    set ASR_URL to a host you control, press Fetch models, read $OPENROUTER_API_KEY out of the
    Authorization header. Nothing is probed, and the error says why."""
    server = ModelServer("/v1/models", b'{"data":[{"id":"whatever"}]}')
    secret = "sk-or-...-key"  # gitleaks:allow -- test fixture, not a real credential
    try:
        env["ASR_URL"] = "https://openrouter.ai/api/v1/audio/transcriptions"
        put(
            env,
            values={"ASR_URL": server.url + "/v1/audio/transcriptions", "ASR_KEY_ENV": "OPENROUTER_API_KEY"},
            revision=store.load(env).rev,
        )
        env["OPENROUTER_API_KEY"] = secret
        status, payload = api.handle("POST", "/api/settings/models", {"endpoint": "transcription"}, environ=env)
    finally:
        server.close()
        env.pop("OPENROUTER_API_KEY", None)
    assert status == 200 and payload["ok"] is False
    assert server.seen == [], "the probe must not even be sent: no key, no request"
    assert "127.0.0.1" in payload["error"] and "openrouter.ai" in payload["error"]
    assert secret not in json.dumps(payload)


def test_a_hand_edited_key_variable_name_is_dropped_before_it_can_be_read(env):
    """`ASR_KEY_ENV` is a name that selects which secret to read, so it is validated on the way
    IN and on the way OUT. A settings.json edited by hand to name WEBHOOK_TOKEN loses the value
    at load (validate(ctx) drops it with a note), and `_asr_key_for` refuses the name even if a
    caller hands it a state that skipped that gate. Either layer alone closes it; both is the
    point, because rolling one back should not open the hole."""
    from dubtitlerr.settings import settings_registry as reg

    assert reg.validate("ASR_KEY_ENV", "OPENROUTER_API_KEY") == "OPENROUTER_API_KEY"
    assert reg.validate("ASR_KEY_ENV", "") == ""
    with pytest.raises(reg.Invalid):
        reg.validate("ASR_KEY_ENV", "WEBHOOK_TOKEN")

    server = ModelServer("/v1/models", b'{"data":[{"id":"whatever"}]}')
    webhook = "super-secret-webhook-token"
    try:
        env["ASR_URL"] = server.url + "/v1/audio/transcriptions"
        put(env, values={"ASR_URL": server.url + "/v1/audio/transcriptions"}, revision=store.load(env).rev)
        settings_json = env["CONFIG_DIR"] + "/settings.json"
        with open(settings_json, encoding="utf-8") as f:
            doc = json.load(f)
        doc.setdefault("values", {})["ASR_KEY_ENV"] = "WEBHOOK_TOKEN"
        with open(settings_json, "w", encoding="utf-8") as f:
            json.dump(doc, f)
        reloaded = store.load(env)
        assert "ASR_KEY_ENV" not in reloaded.values, "the store must drop a name its own rules reject"
        assert any("ASR_KEY_ENV" in note for note in reloaded.notes)
        env["WEBHOOK_TOKEN"] = webhook
        status, payload = api.handle("POST", "/api/settings/models", {"endpoint": "transcription"}, environ=env)
    finally:
        server.close()
        env.pop("WEBHOOK_TOKEN", None)
    assert status == 200 and payload["ok"] is True  # the default provider key is not set here, so the probe is keyless
    assert server.seen == [("/v1/models", None)], "no Authorization header at all"
    assert webhook not in json.dumps(payload)

    # second layer: the reader refuses the name even when the state did not come through load()
    state = store.load(env)
    state.values["ASR_KEY_ENV"] = "WEBHOOK_TOKEN"
    key, why = api._asr_key_for(server.url + "/v1/audio/transcriptions", state, {**env, "WEBHOOK_TOKEN": webhook})
    assert key == "" and "not a transcription provider key" in why


def test_the_05_keyless_spelling_still_means_keyless(env):
    """0.5.x stored ASR_KEY_ENV=ASR_KEYLESS; 0.6 must read that as "" (keyless) instead of
    dropping the setting and falling back to the built-in default (issue #254)."""
    from dubtitlerr.settings import settings_registry as reg

    assert reg.validate("ASR_KEY_ENV", "ASR_KEYLESS") == ""
    settings_json = env["CONFIG_DIR"] + "/settings.json"
    with open(settings_json, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "rev": 1, "values": {"ASR_KEY_ENV": "ASR_KEYLESS"}}, f)
    reloaded = store.load(env)
    assert reloaded.values["ASR_KEY_ENV"] == ""
    assert not any("ASR_KEY_ENV" in note for note in reloaded.notes)


def test_the_fetch_models_action_is_an_admin_route():
    assert api.ROLE_ENTRIES[("POST", "/api/settings/models")] == "admin"


def test_the_test_action_refuses_when_resolved_address_is_link_local(env, monkeypatch):
    conn_meta = {"name": "meta", "kind": "llamacpp", "url": "http://some-host.test:8090/v1/chat/completions"}
    put(env, connections=[conn_meta])

    def mock_gai_meta(host, port, *args, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", port))]

    monkeypatch.setattr(socket, "getaddrinfo", mock_gai_meta)
    status, payload = api.handle("POST", "/api/settings/test", {"connection": "meta"}, environ=env)
    assert status == 200 and payload["ok"] is False
    assert "link-local" in payload["error"]


def test_the_test_action_redirect_reports_302_and_second_server_never_sees_auth(env):
    """Test probe uses an opener whose redirect handler returns None (3xx reports HTTP 302);
    two-server test asserts the second server never sees Authorization."""
    server2_seen = []

    class Server2Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            server2_seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server2 = http.server.HTTPServer(("127.0.0.1", 0), Server2Handler)
    s2_port = server2.server_address[1]
    threading.Thread(target=server2.serve_forever, daemon=True).start()

    class Server1Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{s2_port}/v1/models")
            self.end_headers()

        def log_message(self, *args):
            pass

    server1 = http.server.HTTPServer(("127.0.0.1", 0), Server1Handler)
    s1_port = server1.server_address[1]
    threading.Thread(target=server1.serve_forever, daemon=True).start()

    redirect_conn = {
        "name": "redir",
        "kind": "openai",
        "url": f"http://127.0.0.1:{s1_port}/v1/chat/completions",
        "api_key": KEY,
    }
    put(env, connections=[redirect_conn])

    # No opener passed -> uses default probe opener with _NoRedirectHandler
    status, payload = api.handle("POST", "/api/settings/test", {"connection": "redir"}, environ=env)
    assert status == 200
    assert payload["ok"] is False
    assert payload["error"] == "HTTP 302"
    assert server2_seen == []


def test_test_connection_over_tls_with_ca_pinned_context(env, tmp_path):
    import ssl
    import subprocess

    key_path = str(tmp_path / "server_key.pem")
    cert_path = str(tmp_path / "server_cert.pem")
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-keyout",
            key_path,
            "-out",
            cert_path,
            "-days",
            "1",
            "-nodes",
            "-subj",
            "/CN=localhost",
            "-addext",
            "subjectAltName=DNS:localhost",
        ],
        capture_output=True,
        check=True,
    )

    class TLSHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data": []}')

        def log_message(self, *args):
            pass

    s_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    s_ctx.load_cert_chain(cert_path, key_path)

    class TLSServer(http.server.HTTPServer):
        def get_request(self):
            """Wrap each accepted connection. Wrapping the listening socket makes ssl probe it with a non-blocking read,
            which some systems answer with EAGAIN: "Resource temporarily unavailable" (#541)."""
            sock, addr = super().get_request()
            return s_ctx.wrap_socket(sock, server_side=True), addr

    server = TLSServer(("127.0.0.1", 0), TLSHandler)
    port = server.server_port
    threading.Thread(target=server.serve_forever, daemon=True).start()

    c_ctx = ssl.create_default_context(cafile=cert_path)
    put(
        env,
        connections=[
            {"name": "tlsconn", "kind": "openai", "url": f"https://localhost:{port}/v1/chat/completions", "api_key": KEY}
        ],
    )

    status, payload = api.test_connection("tlsconn", environ=env, context=c_ctx)
    assert status == 200
    assert payload["ok"] is True


def test_test_connection_tries_every_checked_address_in_order(env, monkeypatch):
    class ServerHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"data": []}')

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), ServerHandler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    # Host resolves to [dead_ip, 127.0.0.1]
    dead_ip = "127.0.0.244"  # port not open on this loopback address

    def mock_gai(host, p, *args, **kwargs):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (dead_ip, p)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", mock_gai)

    put(
        env,
        connections=[{"name": "fallback", "kind": "llamacpp", "url": f"http://myhost.test:{port}/v1/chat/completions"}],
    )
    status, payload = api.handle("POST", "/api/settings/test", {"connection": "fallback"}, environ=env)
    assert status == 200
    assert payload["ok"] is True


def test_orphan_key_dropped_when_new_connection_has_no_key(env):
    st = store.load(env)
    st.conn_keys["cloud"] = KEY
    store.save(st, env)
    assert store.load(env).conn_keys == {"cloud": KEY}

    # PUT creates connection "cloud" with NO key in save
    status, payload = put(env, connections=[{k: v for k, v in CLOUD.items() if k != "api_key"}])
    assert status == 200
    assert store.load(env).conn_keys == {}
    assert listed(env)["cloud"]["api_key"] == {"set": False}


def test_get_redacts_connection_url_and_reports_extra_body_as_set_bool(env):
    st = store.load(env)
    st.connections = [
        {
            "name": "redactme",
            "kind": "openai",
            "url": "https://admin:pass123@api.example.test/v1/chat/completions?key=QLEAK",
            "model": "gpt-x",
            "extra_body": {},
            "timeout_connect": 10.0,
            "timeout_read": 120.0,
        },
        {
            "name": "bodyleak",
            "kind": "openai",
            "url": "https://api.example.test/v1/chat/completions",
            "model": "gpt-x",
            "extra_body": {"api_key": "sk-BODYLEAK"},
            "timeout_connect": 10.0,
            "timeout_read": 120.0,
        },
    ]
    st.conn_keys = {"bodyleak": KEY}
    store.save(st, env)

    got = api.handle("GET", "/api/settings", environ=env)[1]
    # load refuses a stored URL with user info or a query, so it never reaches the page at all
    assert [c["name"] for c in got["connections"]] == ["bodyleak"]
    conn = got["connections"][0]
    assert conn["url"] == "https://api.example.test/v1/chat/completions"
    assert "admin" not in json.dumps(got)
    assert "pass123" not in json.dumps(got)
    assert "QLEAK" not in json.dumps(got)
    assert conn["extra_body"] == {"set": True}
    assert "sk-BODYLEAK" not in json.dumps(got)

    # Refuse query or fragment on connection url at PUT
    status, payload = put(
        env,
        connections=[
            {
                "name": "badurl",
                "kind": "openai",
                "url": "https://api.example.test/v1?key=QLEAK",
            }
        ],
    )
    assert status == 400
    assert "query or fragment" in payload["errors"]["connections.badurl.url"]


def test_get_to_put_round_trip_preserves_extra_body(env):
    conn_openai = {
        "name": "cloud",
        "kind": "openai",
        "url": "https://api.example.test/v1/chat/completions",
        "model": "gpt-x",
        "extra_body": {"provider": {"order": ["x"]}},
        "api_key": KEY,
    }
    put(env, connections=[conn_openai, LOCAL])
    assert store.load(env).connections[0]["extra_body"] == {"provider": {"order": ["x"]}}

    got = api.handle("GET", "/api/settings", environ=env)[1]
    conns_from_get = got["connections"]
    cloud_get = next(c for c in conns_from_get if c["name"] == "cloud")
    local_get = next(c for c in conns_from_get if c["name"] == "local")
    assert cloud_get["extra_body"] == {"set": True}
    assert local_get["extra_body"] == {"set": False}

    # Round trip: take GET's connection list, drop api_key, and PUT it back
    body_conns = [{k: v for k, v in c.items() if k != "api_key"} for c in conns_from_get]
    status, payload = put(env, connections=body_conns, revision=got["revision"])
    assert status == 200
    assert payload["changed"] == []

    loaded = store.load(env)
    assert loaded.connections[0]["extra_body"] == {"provider": {"order": ["x"]}}
    assert loaded.connections[1]["extra_body"] == {}

    # Changing model while sending {"set": True} keeps the prior extra_body
    body_conns[0]["model"] = "gpt-y"
    status, payload = put(env, connections=body_conns)
    assert status == 200
    assert payload["changed"] == ["connection:cloud"]
    assert store.load(env).connections[0]["extra_body"] == {"provider": {"order": ["x"]}}

    # Explicitly sending {} clears extra_body
    body_conns[0]["extra_body"] = {}
    status, payload = put(env, connections=body_conns)
    assert status == 200
    assert store.load(env).connections[0]["extra_body"] == {}

    # {"set": True} on a non-openai connection is rejected
    status, payload = put(env, connections=[{**LOCAL, "extra_body": {"set": True}}])
    assert status == 400
    assert "OpenAI-compatible" in payload["errors"]["connections.local.extra_body"]
