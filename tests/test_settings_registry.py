"""[S-1] The settings registry: schema, first-wave coverage, validation and the environment round trip."""

import os
import re

import pytest

from dubtitlerr.settings import settings_registry as reg

FIRST_WAVE = {
    "general": ["REVIEW_PORT", "REVIEW_BIND", "LOG_DETAIL"],
    "library": [
        "REQUIRE_ENG",
        "UND_AUDIO_AS_DUB",
        "SKIP_IF_SRT",
        "KEEP_LANGS",
        "SUB_LANGS",
        "MIN_FREE_GB",
        "REMOTE_PATH_MAPPINGS",
    ],
    "transcription": [
        "WHISPER_MODEL",
        "COMPUTE_TYPE",
        "WHISPER_BEAM_SIZE",
        "ASR_DEVICE",
        "ASR_BACKEND",
        "ASR_URL",
        "ASR_MODEL",
        "ASR_KEY_ENV",
        "ASR_TIMEOUT",
        "ASR_REFERER",
        "ENDPOINT_MAX_ATTEMPTS",
    ],
    "glossary": [
        "GLOSSARY_ARC_TAGS",
        "GLOSSARY_APPROVAL",
        "VERIFY_ARC_GATE",
        "MINE_MIN_COUNT",
        "ACQUIRE_MIN_SIM",
        "VERIFY_DECISION_TAU",
    ],
    "repair": [
        "REPAIR_UNANCHORED",
        "REPAIR_AUTO_DISMISS_WORDS",
        "REPAIR_EPISODE_DEADLINE",
    ],
    "output": [
        "SIGNS_MERGE",
        "DUB_FANSUB_FONT",
        "SIGNS_CROSS_TRACK_DEDUP",
        "REVIEW_GATE_SHOWS",
        "REVIEW_GATE_STALE_DAYS",
        "OUTPUT_MODE",
        "SIDECAR_SUFFIX",
        "MUX_KEEP_ALL_SUBS",
        "MERGE_INTERVAL",
    ],
    "schedule": ["MERGE_WINDOW", "WATCH_QUEUE_WINDOW_DAYS", "WATCH_QUEUE_PIN", "LIBRARY_SWEEP"],
    "connect": [
        "PLEX_URL",
        "PLEX_TOKEN",
        "PLEX_SECTION",
        "WATCHSTATE_URL",
        "WATCHSTATE_API_KEY",
        "JELLYFIN_URL",
        "JELLYFIN_API_KEY",
        "JELLYFIN_USER",
        "WEBHOOK_TOKEN",
    ],
}
FIELDS = ("key", "category", "label", "help", "type", "default", "advanced", "applies", "scope", "editable", "secret")


def test_schema_lists_every_first_wave_key_with_the_spec_fields():
    schema = reg.schema()
    by_key = {s["key"]: s for s in schema["settings"]}
    for category, keys in FIRST_WAVE.items():
        for key in keys:
            entry = by_key[key]
            assert entry["category"] == category and entry["editable"] is True, key
            assert all(field in entry for field in FIELDS), key
            assert entry["help"].strip() and entry["label"].strip(), key


def test_the_categories_are_the_nine_in_the_spec_order():
    assert [c["id"] for c in reg.schema()["categories"]] == [
        "general",
        "library",
        "transcription",
        "glossary",
        "repair",
        "connections",
        "output",
        "schedule",
        "connect",
    ]
    assert all(c["label"] and c["summary"] for c in reg.CATEGORIES)


def test_only_the_three_spec_keys_are_advanced_in_the_first_wave():
    advanced = {k for k, e in reg.REGISTRY.items() if e["first_wave"] and e["advanced"]}
    assert advanced == {"ACQUIRE_MIN_SIM", "VERIFY_DECISION_TAU", "REPAIR_EPISODE_DEADLINE"}


def test_restart_means_a_server_or_container_scope_and_back():
    for key, entry in reg.REGISTRY.items():
        reads_at_boot = set(entry["scope"]) <= {"server", "container"}
        assert (entry["applies"] == "restart") == reads_at_boot, key


# Wave 2: every registry entry the pipeline reads is editable. These are the ones the runtime cannot
# honour (or does not read at all), so they stay read-only with the reason the Settings row shows.
HELD_BACK = {
    "ANIME_ORDER",
    "DECISIONS_DIR",
    "REQUESTS_DIR",
    "SCHEDULE_FILE",
    "HEARTBEAT_PATH",
    "RESCAN_INTERVAL",
    "GLOSSARY_LOCK_WAIT",
    "WIKI_ALLOW_HTTP",
    "ACQUIRE_NO_CACHE",
    "VERIFY_NO_JOURNAL",
}


def test_every_registry_entry_is_editable_except_the_held_back_and_managed_ones():
    assert set(reg.READ_ONLY_REASONS) == HELD_BACK
    editable = {k for k, e in reg.REGISTRY.items() if e["editable"]}
    expected = {k for k, e in reg.REGISTRY.items() if e["managed_by"] is None and k not in HELD_BACK}
    assert editable == expected
    assert {k for k, e in reg.REGISTRY.items() if e["secret"] and e["editable"]} == {
        "PLEX_TOKEN",
        "WATCHSTATE_API_KEY",
        "JELLYFIN_API_KEY",
        "WEBHOOK_TOKEN",
        "JIMAKU_API_KEY",
        "BAZARR_API_KEY",
    }


def test_the_wave2_cleanup_keys_are_editable_store_rows():
    """S3: the six former bootstrap keys are editable, unmanaged rows (the wave-2 rule above does the work)."""
    for key in reg.WAVE2_EDITABLE:
        entry = reg.REGISTRY[key]
        assert entry["managed_by"] is None, key
        assert entry["editable"] is True, key
        assert key not in reg.READ_ONLY_REASONS, key
    assert {k for k, e in reg.REGISTRY.items() if e["secret"] and e["editable"]} == {
        "PLEX_TOKEN",
        "WATCHSTATE_API_KEY",
        "JELLYFIN_API_KEY",
        "WEBHOOK_TOKEN",
        "JIMAKU_API_KEY",
        "BAZARR_API_KEY",
    }


def test_a_held_back_key_is_read_only_with_a_precise_reason():
    for key in HELD_BACK:
        entry = reg.REGISTRY[key]
        assert entry["editable"] is False, key
        assert entry["managed_by"] is None, key
        assert entry["read_only_reason"].strip(), key


def test_each_category_gained_editable_keys_that_were_locked_before():
    """The wave graduates a representative key in every category the report counted as locked."""
    now = {e["category"] for e in reg.REGISTRY.values() if e["editable"] and not e["first_wave"] and e["managed_by"] is None}
    assert now == {"general", "transcription", "glossary", "repair", "output", "schedule", "connect", "connections"}


def test_the_bootstrap_cleanup_moved_the_library_paths_and_media_ids_out_of_the_forced_tier():
    """S3: nothing in container_run.sh needs these before settings.json can be read, so they are store-manageable.

    They keep `scope: container` / `applies: restart` because their readers cache the value at process start and the boot
    export is what carries it — the same shape MERGE_INTERVAL already had.
    """
    for key in ("ANIME_ROOT", "MERGE_ROOTS", "MUX_ROOTS", "MEDIA_UID", "MEDIA_GID"):
        entry = reg.REGISTRY[key]
        assert entry["managed_by"] is None, key
        assert entry["editable"] is True, key
        assert entry["scope"] == ["container"] and entry["applies"] == "restart", key
    for key in ("ANIME_ROOT", "MERGE_ROOTS", "MUX_ROOTS"):
        assert reg.REGISTRY[key]["advanced"] is False, "a moved library must be findable without Show Advanced"
    jimaku = reg.REGISTRY["JIMAKU_API_KEY"]
    assert jimaku["managed_by"] is None and jimaku["editable"] is True and jimaku["secret"] is True
    assert jimaku["scope"] == ["gen"] and jimaku["applies"] == "next_show"


def test_the_two_documented_exclusions_stay_out_of_the_store():
    """REVIEW_AUTH gates the store's own write path; TZ is not read by the pipeline at all."""
    auth = reg.REGISTRY["REVIEW_AUTH"]
    assert auth["managed_by"] == "bootstrap" and auth["editable"] is False
    assert "container environment" in auth["help"]
    assert "TZ" not in reg.REGISTRY


def test_the_reclassified_values_are_validated_as_paths_and_ids():
    assert reg.validate("ANIME_ROOT", "/media/Anime Library") == "/media/Anime Library"
    with pytest.raises(reg.Invalid, match="must be an absolute path"):
        reg.validate("ANIME_ROOT", "media/Anime Library")
    with pytest.raises(reg.Invalid, match="must be at least 0"):
        reg.validate("MEDIA_UID", -1)
    assert reg.validate("MEDIA_GID", 100) == 100


def test_validate_accepts_canonical_values_and_rejects_the_rest():
    assert reg.validate("REQUIRE_ENG", False) is False
    assert reg.validate("WHISPER_BEAM_SIZE", 5) == 5
    assert reg.validate("MIN_FREE_GB", 5) == 5.0
    assert reg.validate("COMPUTE_TYPE", "float16") == "float16"
    assert reg.validate("REVIEW_GATE_SHOWS", "Show A:Show B") == "Show A:Show B"
    for key, bad, message in [
        ("REQUIRE_ENG", 1, "must be true or false"),
        ("WHISPER_BEAM_SIZE", True, "must be a whole number"),
        ("WHISPER_BEAM_SIZE", 99, "must be between 1 and 20"),
        ("COMPUTE_TYPE", "int3", "must be one of"),
        ("ACQUIRE_MIN_SIM", 1.5, "must be between 0 and 1"),
        ("REVIEW_PORT", 0, "must be between 1 and 65535"),
        ("MERGE_WINDOW", "9-5", "use HH:MM-HH:MM"),
        ("PLEX_URL", "http://user:pw@plex.lan:32400", "must not contain a user name or password"),
        ("PLEX_URL", "ftp://plex.lan", "must be an http(s) URL"),
        ("PLEX_URL", "http://plex.lan/$(id)", "must be an http(s) URL"),
        ("WATCH_QUEUE_PIN", "two\nlines", "one line"),
        ("NOT_A_KEY", 1, "unknown setting"),
        ("PLEX_TOKEN", "abc", "secret field"),
        ("REVIEW_GATE_SHOWS", "One,Two", "use colon-separated show folder names"),
    ]:
        with pytest.raises(reg.Invalid, match=re.escape(message)):
            reg.validate(key, bad)


def test_environment_strings_round_trip_through_the_registry():
    assert reg.from_env("REQUIRE_ENG", "0") == (False, True)
    assert reg.from_env("REQUIRE_ENG", "banana") == ("banana", False)
    assert reg.from_env("LIBRARY_SWEEP", "dry-run") == (False, True)
    assert reg.from_env("WHISPER_BEAM_SIZE", "7") == (7, True)
    assert reg.from_env("WHISPER_BEAM_SIZE", "") == (None, True)
    assert reg.from_env("MIN_FREE_GB", "2.5") == (2.5, True)
    assert reg.to_env(True) == "1" and reg.to_env(False) == "0" and reg.to_env(7) == "7" and reg.to_env(0.72) == "0.72"


def test_keys_for_scope_hands_a_merge_pass_the_gen_keys_too():
    assert "WHISPER_BEAM_SIZE" in reg.keys_for_scope("gen")
    assert "REPAIR_UNANCHORED" not in reg.keys_for_scope("gen")
    assert {"WHISPER_BEAM_SIZE", "REPAIR_UNANCHORED"} <= set(reg.keys_for_scope("merge"))
    assert "REVIEW_PORT" in reg.keys_for_scope("server") and "MERGE_INTERVAL" in reg.keys_for_scope("container")


def test_the_restore_connection_rows_reach_the_generate_loop():
    """punctuation.restore runs inside generate.py, which only receives gen-scope keys. A restore
    Connection that stayed merge-only would never be applied where the generate-side pass reads it."""
    restore_rows = {
        "RESTORE_BACKEND",
        "RESTORE_MODEL",
        "RESTORE_LLAMACPP_URL",
        "RESTORE_OPENAI_URL",
        "RESTORE_OPENAI_KEY_ENV",
    }
    assert restore_rows <= set(reg.keys_for_scope("gen"))
    assert restore_rows <= set(reg.keys_for_scope("merge"))


def test_anime_order_is_read_only_and_not_first_wave():
    assert "ANIME_ORDER" in reg.REGISTRY
    entry = reg.REGISTRY["ANIME_ORDER"]
    assert entry["editable"] is False
    assert entry["first_wave"] is False
    assert "root" in entry["read_only_reason"]
    assert entry["category"] == "schedule"
    assert entry["type"] == "string"


def test_review_gate_shows_and_stale_days_help_and_rules():
    shows = reg.REGISTRY["REVIEW_GATE_SHOWS"]
    assert "colon-separated" in shows["help"].lower()
    assert "comma" not in shows["help"].lower()
    stale = reg.REGISTRY["REVIEW_GATE_STALE_DAYS"]
    assert "log line" in stale["help"].lower()


def test_pinned_scopes_for_decisions_requests_schedule_heartbeat():
    assert set(reg.REGISTRY["DECISIONS_DIR"]["scope"]) == {"merge", "server"}
    assert set(reg.REGISTRY["REQUESTS_DIR"]["scope"]) == {"gen", "server"}
    assert set(reg.REGISTRY["SCHEDULE_FILE"]["scope"]) == {"gen", "server"}
    assert set(reg.REGISTRY["HEARTBEAT_PATH"]["scope"]) == {"container", "gen", "merge", "server"}


def test_path_list_validation_accepts_absolute_and_rejects_relative():
    assert reg.validate("MUX_ROOTS", "/data/a:/data/b") == "/data/a:/data/b"
    assert reg.validate("MUX_ROOTS", "") == ""
    for bad in ("relative/path", "/absolute:relative", "rel/one:/data/two"):
        with pytest.raises(reg.Invalid, match="must be absolute paths separated by colons"):
            reg.validate("MUX_ROOTS", bad)


def test_from_env_rejects_bad_enum_and_malformed_numbers():
    assert reg.from_env("COMPUTE_TYPE", "invalid_enum") == ("invalid_enum", False)
    assert reg.from_env("WHISPER_BEAM_SIZE", "not_an_int") == ("not_an_int", False)
    assert reg.from_env("MIN_FREE_GB", "not_a_float") == ("not_a_float", False)
    assert reg.from_env("MIN_FREE_GB", "nan") == ("nan", False)
    assert reg.from_env("MIN_FREE_GB", "inf") == ("inf", False)
    assert reg.from_env("MIN_FREE_GB", "-inf") == ("-inf", False)


def test_url_help_mentions_tokens():
    for key in ("PLEX_URL", "WATCHSTATE_URL", "JELLYFIN_URL"):
        assert "tokens belong in a secret field" in reg.REGISTRY[key]["help"]


def test_the_web_category_list_matches_the_registry():
    """web/src/lib/route.js hard-codes the nine categories so the sidebar can render before the schema loads."""
    text = open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "web", "src", "lib", "route.js")).read()
    listed = re.findall(r"\{ id: '([a-z]+)', label: '([A-Za-z]+)' \}", text)
    assert listed == [(c["id"], c["label"]) for c in reg.CATEGORIES]


def test_a_url_with_a_query_or_fragment_is_refused_everywhere():
    assert "query" in reg.url_problem("http://127.0.0.1:32400/?X-Plex-Token=abc")
    assert "query" in reg.url_problem("http://127.0.0.1:32400/#frag")
    assert reg.url_problem("http://127.0.0.1:32400/path") == ""
    with pytest.raises(reg.Invalid):
        reg.validate("PLEX_URL", "http://127.0.0.1:32400/?X-Plex-Token=abc")


def test_rescan_interval_is_read_by_the_server_too():
    assert set(reg.REGISTRY["RESCAN_INTERVAL"]["scope"]) == {"gen", "server"}


def test_library_sweep_is_an_editable_bool_read_by_the_builder_and_the_merge_pass():
    entry = reg.REGISTRY["LIBRARY_SWEEP"]
    assert (entry["type"], entry["default"], entry["applies"]) == ("bool", True, "next_sweep")
    assert set(entry["scope"]) == {"gen", "merge"}
    assert entry["label"] == "Sweep the whole library"
    assert "only runs queued requests" in entry["help"]
    assert reg.from_env("LIBRARY_SWEEP", "off") == (False, True)


def test_a_duplicate_or_mis_scoped_definition_is_refused_without_mutating_the_registry():
    """`python -O` strips asserts; these checks have to survive it.

    A duplicate key silently overwriting the live entry would change a default on the
    Settings page with no trace, so the guard is a real exception and the registry is left
    exactly as it was.
    """
    before = dict(reg.REGISTRY)
    with pytest.raises(ValueError, match="duplicate setting key: REVIEW_PORT"):
        reg._add("REVIEW_PORT", "general", "x", "y", "int", 1, "server", "restart")
    with pytest.raises(ValueError, match="invalid definition for setting TEST_BAD_SCOPE"):
        reg._add("TEST_BAD_SCOPE", "general", "x", "y", "int", 1, "not-a-scope", "restart")
    assert reg.REGISTRY == before


# --- #367: the sidecar suffix and the retired wiki allowlist ------------------------------


def test_an_upper_case_dub_en_suffix_is_refused_too():
    """The reserved check compares case-insensitively: a stored .DUB.EN resolves to the same
    name mux refuses, and endswith() on the raw text would have let it through."""
    for bad in (".dub.en", ".DUB.EN", ".Dub.En"):
        with pytest.raises(reg.Invalid, match="reserved for sourced dubtitles"):
            reg.validate("SIDECAR_SUFFIX", bad)
    assert reg.validate("SIDECAR_SUFFIX", ".eng.dubtitles") == ".eng.dubtitles"


def test_wiki_host_allow_is_retired_but_still_accepts_a_stored_value():
    """Retired, not deleted: a deleted row drops a stored settings.json value silently."""
    entry = reg.REGISTRY["WIKI_HOST_ALLOW"]
    assert entry.get("managed_by") == "retired"
    assert entry.get("editable") is False
    assert reg.validate("WIKI_HOST_ALLOW", "wiki.example.org") == "wiki.example.org"


# #505: one pipeline (docs/PLAN.md rule 1). An on/off setting may describe the installation or a person's preference,
# never subtitle quality. The second group is still to be removed; nothing may be added to it.
ALLOWED_SWITCHES = {
    "BUDGET_STRICT",
    "LIBRARY_SWEEP",
    "LOG_DETAIL",
    "MUX_KEEP_ALL_SUBS",
    "PUBLISH_APPLY",
    "REQUIRE_ENG",
    "REQUIRE_TOKEN",
    "REVIEW_COOKIE_SECURE",
    "SIGNS_MERGE",
    "SKIP_IF_SRT",
    "UND_AUDIO_AS_DUB",
    "WIKI_ALLOW_HTTP",
}
SWITCHES_BEING_REMOVED = {
    "ACQUIRE_NO_CACHE",
    "DUB_FANSUB_FONT",
    "GLOSSARY_APPROVAL",
    "GLOSSARY_ARC_TAGS",
    "REPAIR_ACCEPT_PUNCT_CASE_ONLY",
    "REPAIR_GUARD_TERMINAL_PUNCT",
    "REPAIR_UNANCHORED",
    "SIGNS_CROSS_TRACK_DEDUP",
    "VERIFY_ARC_GATE",
    "VERIFY_COMMON_WORD_ARC_RESCUE",
    "VERIFY_NO_JOURNAL",
    "VERIFY_QUEUE_NO_MATCH",
    "VERIFY_REFUSE_EXIT",
}


def test_no_new_on_off_setting_without_a_decision():
    switches = {key for key, entry in reg.REGISTRY.items() if entry["type"] == "bool"}
    assert switches == ALLOWED_SWITCHES | SWITCHES_BEING_REMOVED
