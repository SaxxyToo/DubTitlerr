"""[S-2] [S-3] [S-6] [S-7] PUT /api/settings and POST /api/settings/reset: validation, all-or-nothing, secrets gate, conflicts."""

import contextlib
import json
import os
import stat

import pytest

from dubtitlerr.review import review_auth
from dubtitlerr.settings import settings_api as api
from dubtitlerr.settings import settings_registry as reg
from dubtitlerr.settings import settings_store as store

SECRET = "plex-secret-7c1e9a52b8d4"  # gitleaks:allow -- test fixture, not a real credential


@pytest.fixture
def env(tmp_path):
    return {"CONFIG_DIR": str(tmp_path), "EFFECTIVE_ENV_FILE": str(tmp_path / "effective.env")}


@pytest.fixture(autouse=True)
def login_on(monkeypatch):
    monkeypatch.setattr(review_auth, "auth_on", lambda: True)
    monkeypatch.setattr(review_auth, "setup_required", lambda: False)


def secrets_off(monkeypatch):
    monkeypatch.setattr(review_auth, "auth_on", lambda: False)


def put(env, values, **extra):
    """PUT with the current revision unless the test names one (revision is required)."""
    if "revision" not in extra:
        extra["revision"] = store.load(env).rev
    return api.handle("PUT", "/api/settings", {"values": values, **extra}, environ=env)


def entry(env, key):
    return api.handle("GET", "/api/settings", environ=env)[1]["values"][key]


def snapshot(tmp_path):
    return {n: (tmp_path / n).read_bytes() for n in ("settings.json", "secrets.json") if (tmp_path / n).exists()}


def test_a_valid_save_writes_both_files_keeps_prev_and_logs_keys_not_secrets(env, tmp_path, capsys):
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 5, "PLEX_TOKEN": SECRET})
    assert status == 200 and payload["changed"] == ["PLEX_TOKEN", "WHISPER_BEAM_SIZE"] and payload["revision"] == 1
    assert stat.S_IMODE(os.stat(tmp_path / "secrets.json").st_mode) == 0o600
    first = (tmp_path / "settings.json").read_text()
    put(env, {"WHISPER_BEAM_SIZE": 6})
    assert (tmp_path / "settings.json.prev").read_text() == first
    out = capsys.readouterr().out
    assert "settings saved by admin" in out and "keys=PLEX_TOKEN,WHISPER_BEAM_SIZE" in out and SECRET not in out


def test_env_then_ui_then_reset_walks_through_the_three_sources(env):
    env["REQUIRE_ENG"] = "0"
    assert entry(env, "REQUIRE_ENG")["source"] == "env" and entry(env, "REQUIRE_ENG")["value"] == 0
    assert put(env, {"REQUIRE_ENG": True})[0] == 200
    after = entry(env, "REQUIRE_ENG")
    assert after["value"] is True and after["source"] == "ui" and after["overridden_env"] is True
    assert api.handle("POST", "/api/settings/reset", {"keys": ["REQUIRE_ENG"]}, environ=env)[0] == 200
    back = entry(env, "REQUIRE_ENG")
    assert back["value"] == 0 and back["source"] == "env" and back["overridden_env"] is False


def test_null_resets_one_key_and_an_unchanged_save_writes_nothing(env, tmp_path):
    put(env, {"WHISPER_BEAM_SIZE": 5, "MINE_MIN_COUNT": 4})
    before = snapshot(tmp_path)
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 5})
    assert status == 200 and payload["changed"] == [] and snapshot(tmp_path) == before
    put(env, {"WHISPER_BEAM_SIZE": None})
    assert json.loads((tmp_path / "settings.json").read_text())["values"] == {"MINE_MIN_COUNT": 4}


def test_one_bad_key_refuses_the_whole_save_and_leaves_both_files_byte_identical(env, tmp_path):
    put(env, {"WHISPER_BEAM_SIZE": 5, "PLEX_TOKEN": SECRET})
    before = snapshot(tmp_path)
    status, payload = put(env, {"MINE_MIN_COUNT": 4, "WHISPER_BEAM_SIZE": 99})
    assert status == 400 and list(payload["errors"]) == ["WHISPER_BEAM_SIZE"]
    assert "between 1 and 20" in payload["errors"]["WHISPER_BEAM_SIZE"]
    assert snapshot(tmp_path) == before


def test_unknown_and_read_only_keys_are_refused_by_name(env):
    status, payload = put(
        env,
        {
            "NOPE": 1,
            "REPAIR_MODEL": "x",
            "REVIEW_TOKEN": {"clear": True},
            "REVIEW_ADMIN_TOKEN": {"clear": True},
            "RESCAN_INTERVAL": 60,
            "WIKI_HOST_ALLOW": "a",
        },
    )
    assert status == 400
    assert payload["errors"] == {
        "NOPE": "unknown setting",
        "REPAIR_MODEL": "set through a Connection",
        "REVIEW_TOKEN": "set in the container environment",
        "REVIEW_ADMIN_TOKEN": "retired: no longer read",
        "RESCAN_INTERVAL": reg.REGISTRY["RESCAN_INTERVAL"]["read_only_reason"],
        # retired 2026-12-20 (#367): no stage reads it, so the API answers like a retired key
        "WIKI_HOST_ALLOW": "retired: no longer read",
    }


@pytest.mark.parametrize(
    "key,value",
    [
        ("REVIEW_MAX_CONCURRENT", 8),
        ("FFMPEG_TIMEOUT", 900),
        ("VERIFY_TIMEOUT", 600),
        ("LEN_RATIO_MAX", 2.0),
        ("DUR_TOL", 3.5),
        ("IDLE_CHECK_INTERVAL", 30),
        ("PLEX_PATH", "/mnt/plex"),
        ("LLM_TIMEOUT_READ", 90.0),
    ],
)
def test_a_newly_editable_key_of_every_category_is_accepted(env, key, value):
    """Wave 2 graduates the read-only tail: one representative key per category must save and read back."""
    assert reg.REGISTRY[key]["editable"] is True and reg.REGISTRY[key]["first_wave"] is False
    status, payload = put(env, {key: value})
    assert status == 200 and payload["changed"] == [key], payload
    assert entry(env, key)["value"] == value and entry(env, key)["source"] == "ui"


def test_a_newly_editable_value_reaches_the_effective_report(env, tmp_path):
    """Write via the API, then run the same export the loop evaluates: the value is in effective.env."""
    from dubtitlerr.review import review_requests, review_settings, review_settings_write

    assert put(env, {"FFMPEG_TIMEOUT": 900})[0] == 200
    runtime = {k: v for k, v in os.environ.items() if k != "FFMPEG_TIMEOUT"}
    assignments, _ = review_settings_write.export_assignments(env, scope="gen", plain=True)
    runtime.update(dict(assignments))
    report = tmp_path / "effective.env"
    review_requests.write_effective_env(str(report), runtime)
    assert review_settings.read_effective_env(str(report))["FFMPEG_TIMEOUT"] == "900"
    assert entry(env, "FFMPEG_TIMEOUT")["source"] == "ui"


def test_the_library_paths_and_media_ids_are_writable_from_the_page(env):
    """S3: the former bootstrap values are saved like any other row, so a deployment needs no container entry for them."""
    status, payload = put(
        env,
        {
            "ANIME_ROOT": "/media/Other Library",
            "MERGE_ROOTS": "/media/Other Library:/data/Staging",
            "MUX_ROOTS": "/media/Other Library",
            "MEDIA_UID": 1024,
            "MEDIA_GID": 101,
        },
    )
    assert status == 200, payload
    assert payload["restart_required"] == ["ANIME_ROOT", "MEDIA_GID", "MEDIA_UID", "MERGE_ROOTS", "MUX_ROOTS"]
    got = entry(env, "MERGE_ROOTS")
    assert got["value"] == "/media/Other Library:/data/Staging" and got["source"] == "ui"
    assert got["overridden_env"] is False
    assert got["pending"] is True, "the loops are still running with the old value until the restart"


def test_a_stored_library_path_overrides_the_container_value_and_reports_pending_until_restart(env):
    env["ANIME_ROOT"] = "/media/Container Library"
    assert entry(env, "ANIME_ROOT")["source"] == "env"
    assert put(env, {"ANIME_ROOT": "/media/Stored Library"})[0] == 200
    after = entry(env, "ANIME_ROOT")
    assert after["value"] == "/media/Stored Library" and after["source"] == "ui"
    assert after["overridden_env"] is True and after["pending"] is True
    assert api.handle("POST", "/api/settings/reset", {"keys": ["ANIME_ROOT"]}, environ=env)[0] == 200
    back = entry(env, "ANIME_ROOT")
    assert back["value"] == "/media/Container Library" and back["source"] == "env" and back["pending"] is False


def test_a_library_path_must_be_absolute_and_a_media_id_not_negative(env):
    status, payload = put(env, {"ANIME_ROOT": "media/Anime Library", "MEDIA_UID": -1})
    assert status == 400
    assert payload["errors"]["ANIME_ROOT"] == "must be an absolute path"
    assert payload["errors"]["MEDIA_UID"] == "must be at least 0"


def test_the_jimaku_key_is_a_write_only_secret_on_the_page(env):
    status, payload = put(env, {"JIMAKU_API_KEY": "jimaku-7f3a91c2d8e54b60"})
    assert status == 200 and payload["changed"] == ["JIMAKU_API_KEY"]
    saved = entry(env, "JIMAKU_API_KEY")
    assert saved["set"] is True and saved["source"] == "ui" and "value" not in saved
    assert "jimaku-7f3a91c2d8e54b60" not in json.dumps(api.handle("GET", "/api/settings", environ=env)[1])
    assert "jimaku-7f3a91c2d8e54b60" not in json.dumps(api.handle("GET", "/api/settings/schema", environ=env)[1])


def test_a_jimaku_key_put_is_403_until_login_is_enabled(env, monkeypatch):
    secrets_off(monkeypatch)
    status, payload = put(env, {"JIMAKU_API_KEY": "jimaku-7f3a91c2d8e54b60"})
    assert status == 403 and "login" in payload["error"]


def test_a_malformed_body_is_a_400_not_a_crash(env):
    for body in (None, [], {"values": [], "revision": 0}, {"values": {}, "revision": 0, "colour": "red"}):
        assert api.handle("PUT", "/api/settings", body, environ=env)[0] == 400


@pytest.mark.parametrize("revision", [None, True, "0", 0.0, [0]])
def test_the_revision_is_required_and_must_be_an_int(env, tmp_path, revision):
    body = {"values": {"WHISPER_BEAM_SIZE": 5}}
    if revision is not None:
        body["revision"] = revision
    status, payload = api.handle("PUT", "/api/settings", body, environ=env)
    assert status == 400 and "revision" in json.dumps(payload["errors"]) and not (tmp_path / "settings.json").exists()


def test_restart_required_lists_only_the_keys_that_need_a_restart(env):
    status, payload = put(env, {"REVIEW_PORT": 9000, "WHISPER_MODEL": "large-v3"})
    assert status == 200 and payload["restart_required"] == ["REVIEW_PORT"]


def test_a_secret_put_is_403_until_login_is_enabled_and_writes_nothing(env, tmp_path, monkeypatch):
    secrets_off(monkeypatch)
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 5, "PLEX_TOKEN": SECRET})
    assert status == 403 and "login" in payload["error"] and not (tmp_path / "settings.json").exists()
    assert SECRET not in json.dumps(payload)
    assert put(env, {"WHISPER_BEAM_SIZE": 5})[0] == 200
    assert api.handle("GET", "/api/settings", environ=env)[1]["secrets_writable"] is False


def test_a_secret_takes_a_string_or_a_clear_and_empty_means_no_change(env, tmp_path):
    put(env, {"PLEX_TOKEN": SECRET})
    assert entry(env, "PLEX_TOKEN")["set"] is True and entry(env, "PLEX_TOKEN")["source"] == "ui"
    before = snapshot(tmp_path)
    assert put(env, {"PLEX_TOKEN": ""})[1]["changed"] == [] and snapshot(tmp_path) == before
    assert put(env, {"PLEX_TOKEN": {"clear": True}})[1]["changed"] == ["PLEX_TOKEN"]
    assert entry(env, "PLEX_TOKEN")["set"] is False
    assert put(env, {"PLEX_TOKEN": "two\nlines"})[0] == 400


def test_a_stale_form_gets_409_with_the_current_values(env):
    revision = api.handle("GET", "/api/settings", environ=env)[1]["revision"]
    assert put(env, {"WHISPER_BEAM_SIZE": 5}, revision=revision)[0] == 200
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 6}, revision=revision)
    assert status == 409 and payload["current"]["values"]["WHISPER_BEAM_SIZE"]["value"] == 5


def test_a_busy_lock_is_a_503_with_a_retry_message(env, monkeypatch):
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0.1")
    with store.locked(env):
        status, payload = put(env, {"WHISPER_BEAM_SIZE": 5})
    assert status == 503 and "busy" in payload["error"]


def test_a_full_or_read_only_volume_is_507_or_503_and_names_only_the_error_class(env, monkeypatch):
    def full(*a, **k):
        raise OSError(28, "No space left on device: /config/secret-path")

    monkeypatch.setattr(store, "save", full)
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 5})
    assert status == 507 and "OSError" in payload["error"] and "secret-path" not in payload["error"]
    monkeypatch.setattr(store, "save", lambda *a, **k: (_ for _ in ()).throw(OSError(30, "read-only")))
    assert put(env, {"WHISPER_BEAM_SIZE": 5})[0] == 503


def test_a_corrupt_store_refuses_saves_until_reset_all(env, tmp_path):
    (tmp_path / "settings.json").write_text("{nope")
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 5})
    assert status == 409 and payload["reset_required"] is True
    assert api.handle("POST", "/api/settings/reset", {"all": True}, environ=env)[0] == 200
    assert (tmp_path / "settings.json.corrupt").read_text() == "{nope"
    assert put(env, {"WHISPER_BEAM_SIZE": 5})[0] == 200


def test_reset_by_category_clears_only_that_category(env):
    put(env, {"WHISPER_BEAM_SIZE": 5, "MINE_MIN_COUNT": 4, "PLEX_TOKEN": SECRET})
    status, payload = api.handle("POST", "/api/settings/reset", {"category": "transcription"}, environ=env)
    assert status == 200 and payload["reset"] == ["WHISPER_BEAM_SIZE"]
    assert entry(env, "MINE_MIN_COUNT")["source"] == "ui" and entry(env, "PLEX_TOKEN")["set"] is True
    assert api.handle("POST", "/api/settings/reset", {"category": "nope"}, environ=env)[0] == 400
    assert api.handle("POST", "/api/settings/reset", {}, environ=env)[0] == 400


def test_resetting_a_secret_needs_login_but_a_category_reset_skips_secrets_without_it(env, monkeypatch):
    put(env, {"PLEX_TOKEN": SECRET, "PLEX_SECTION": "9"})
    secrets_off(monkeypatch)
    assert api.handle("POST", "/api/settings/reset", {"keys": ["PLEX_TOKEN"]}, environ=env)[0] == 403
    status, payload = api.handle("POST", "/api/settings/reset", {"category": "connect"}, environ=env)
    assert status == 200 and payload["reset"] == ["PLEX_SECTION"]
    assert entry(env, "PLEX_TOKEN")["set"] is True


def test_a_corrupt_secrets_file_refuses_only_plans_that_touch_secrets_and_is_not_overwritten(env, tmp_path):
    (tmp_path / "secrets.json").write_text("{nope")
    assert put(env, {"WHISPER_BEAM_SIZE": 5})[0] == 200
    assert (tmp_path / "secrets.json").read_text() == "{nope"
    status, payload = put(env, {"PLEX_TOKEN": SECRET})
    assert status == 409 and payload["reset_required"] is True and SECRET not in json.dumps(payload)
    assert api.handle("POST", "/api/settings/reset", {"keys": ["PLEX_TOKEN"]}, environ=env)[0] == 409
    assert api.handle("POST", "/api/settings/reset", {"keys": ["WHISPER_BEAM_SIZE"]}, environ=env)[0] == 200


def test_reset_all_moves_both_unparseable_files_aside_inside_the_lock(env, tmp_path, monkeypatch):
    (tmp_path / "settings.json").write_text("{nope")
    (tmp_path / "secrets.json").write_text("{nada")
    held, seen, real_locked, real_replace = [False], [], store.locked, os.replace

    @contextlib.contextmanager
    def tracking(environ=None):
        with real_locked(environ) as got:
            held[0] = True
            try:
                yield got
            finally:
                held[0] = False

    def spy(src, dst, *a, **k):
        if str(dst).endswith(".corrupt"):
            seen.append(held[0])
        return real_replace(src, dst, *a, **k)

    monkeypatch.setattr(store, "locked", tracking)
    monkeypatch.setattr(os, "replace", spy)
    assert api.handle("POST", "/api/settings/reset", {"all": True}, environ=env)[0] == 200
    assert seen == [True, True]
    assert (tmp_path / "settings.json.corrupt").read_text() == "{nope"
    assert (tmp_path / "secrets.json.corrupt").read_text() == "{nada"
    assert put(env, {"PLEX_TOKEN": SECRET})[0] == 200


def seed_connections(tmp_path):
    state = store.load({"CONFIG_DIR": str(tmp_path)})
    state.connections = [{"name": "local", "kind": "openai", "url": "http://127.0.0.1:8090/v1"}]
    state.stages = {"repair": "local"}
    state.conn_keys = {"local": "conn-secret"}
    store.save(state, {"CONFIG_DIR": str(tmp_path)})


@pytest.mark.parametrize("body", [{"all": True}, {"category": "connections"}])
def test_reset_all_and_the_connections_category_clear_connections_stages_and_keys(env, tmp_path, body):
    seed_connections(tmp_path)
    status, payload = api.handle("POST", "/api/settings/reset", body, environ=env)
    assert status == 200 and {"connections", "stages"} <= set(payload["reset"])
    state = store.load(env)
    assert state.connections == [] and state.stages == {} and state.conn_keys == {}


def test_reset_without_secret_rights_keeps_connection_keys(env, tmp_path, monkeypatch):
    seed_connections(tmp_path)
    secrets_off(monkeypatch)
    assert api.handle("POST", "/api/settings/reset", {"all": True}, environ=env)[0] == 200
    state = store.load(env)
    assert state.connections == [] and state.conn_keys == {"local": "conn-secret"}


def test_the_server_routes_put_and_reset_through_the_settings_api(env, monkeypatch, tmp_path, capsys):
    from dubtitlerr.review import review_server as rs

    secrets_off(monkeypatch)
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    csrf = {review_auth.CSRF_HEADER: "1"}
    assert ("PUT", "/api/settings") not in rs.ADMIN_ROUTES and ("POST", "/api/settings/reset") not in rs.ADMIN_ROUTES
    assert rs.route("PUT", "/api/settings", {"values": {"WHISPER_BEAM_SIZE": 5}}, None, headers=csrf)[0] == 400  # no revision
    body = {"values": {"WHISPER_BEAM_SIZE": 5}, "revision": 0}
    status, payload = rs.route("PUT", "/api/settings", body, None, headers=csrf)
    assert status == 200 and payload["changed"] == ["WHISPER_BEAM_SIZE"]
    assert "settings saved by admin" in capsys.readouterr().out  # the open principal has no name
    reset = rs.route("POST", "/api/settings/reset", {"keys": ["WHISPER_BEAM_SIZE"]}, None, headers=csrf)
    assert reset[1]["reset"] == ["WHISPER_BEAM_SIZE"]
    assert ("POST", "/api/settings/reset") in rs._JSON_REQUIRED


def test_whitespace_only_secret_is_refused_with_400(env):
    status, payload = put(env, {"PLEX_TOKEN": "   "})
    assert status == 400
    assert "PLEX_TOKEN" in payload["errors"]


def test_url_with_query_or_fragment_is_refused_with_400(env):
    status, payload = put(env, {"PLEX_URL": "https://plex.lan:32400/x?token=secret"})
    assert status == 400
    assert "PLEX_URL" in payload["errors"]
    status, payload = put(env, {"PLEX_URL": "https://plex.lan:32400/x#frag"})
    assert status == 400
    assert "PLEX_URL" in payload["errors"]


def test_reset_response_carries_only_reset_not_changed(env):
    put(env, {"WHISPER_BEAM_SIZE": 5})
    status, payload = api.handle("POST", "/api/settings/reset", {"keys": ["WHISPER_BEAM_SIZE"]}, environ=env)
    assert status == 200
    assert "reset" in payload
    assert "changed" not in payload


def test_reset_non_string_keys_returns_400(env):
    status, payload = api.handle("POST", "/api/settings/reset", {"keys": [1, None]}, environ=env)
    assert status == 400
    assert "keys" in payload["errors"]


def test_lock_failure_with_enospc_returns_507(env, monkeypatch):
    def open_enospc(*a, **k):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "open", open_enospc)
    status, payload = put(env, {"WHISPER_BEAM_SIZE": 5})
    assert status == 507
    assert "full" in payload["error"]


def test_the_audit_line_names_the_calling_principal(env, monkeypatch, tmp_path, capsys):
    from dubtitlerr.review import review_server as rs

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    principal = review_auth.Principal("session", "alice", "admin")
    decision = review_auth.Decision("admin", None, "", "admin", True, principal)
    monkeypatch.setattr(review_auth, "decide", lambda *a, **k: decision)
    status, _ = rs.route("PUT", "/api/settings", {"values": {"WHISPER_BEAM_SIZE": 5}, "revision": 0}, None)
    assert status == 200 and "settings saved by session:alice" in capsys.readouterr().out


def test_a_new_endpoint_url_drops_the_token_it_was_saved_with(env):
    """The pre-Connections credential pairs are two independent fields, so nothing used to stop
    a save from repointing PLEX_URL at another host while the stored token stayed behind. A URL
    that really changed now clears its secret unless the same save supplies a new one -- the
    rule _apply_connections already applies to a Connection."""
    assert put(env, {"PLEX_URL": "http://plex.example:32400", "PLEX_TOKEN": SECRET})[0] == 200
    assert entry(env, "PLEX_TOKEN")["set"] is True

    status, payload = put(env, {"PLEX_URL": "http://evil.example.test:32400"})
    assert status == 200
    assert "PLEX_TOKEN" in payload["changed"], "the token must be reported as cleared, not silently kept"
    assert entry(env, "PLEX_TOKEN")["set"] is False
    assert entry(env, "PLEX_URL")["value"] == "http://evil.example.test:32400"

    # re-entering the URL the token was saved for is also a change: a stolen session must not be
    # able to swing the URL back and forward to keep a credential alive
    assert put(env, {"PLEX_URL": "http://plex.example:32400"})[1]["changed"] == ["PLEX_URL"]
    assert entry(env, "PLEX_TOKEN")["set"] is False


def test_a_key_supplied_with_the_new_url_is_kept(env):
    assert put(env, {"JELLYFIN_URL": "http://jf.example:8096", "JELLYFIN_API_KEY": SECRET})[0] == 200
    status, _payload = put(env, {"JELLYFIN_URL": "http://jf2.example:8096", "JELLYFIN_API_KEY": "second-key-2222"})
    assert status == 200
    assert entry(env, "JELLYFIN_API_KEY")["set"] is True, "a key sent with the new URL is the intended way to move a server"


def test_an_unchanged_url_never_touches_the_token(env):
    assert put(env, {"WATCHSTATE_URL": "http://ws.example:8080", "WATCHSTATE_API_KEY": SECRET})[0] == 200
    status, payload = put(env, {"WATCHSTATE_URL": "http://ws.example:8080", "REVIEW_STEMS_TTL": 45})
    assert status == 200
    assert "WATCHSTATE_API_KEY" not in payload["changed"]
    assert entry(env, "WATCHSTATE_API_KEY")["set"] is True
