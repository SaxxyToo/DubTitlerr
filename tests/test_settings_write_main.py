"""The exporter's command line, run in-process so coverage measures it (#370).

test_settings_export.py drives the same program as a subprocess, which coverage does not see. These tests call
main() directly: argument handling, the exit codes the shell loops rely on, and that stdout never carries anything
the shell's eval should not run."""

import pytest

from dubtitlerr.review import review_settings_write as w
from dubtitlerr.settings import settings_store as store


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    for key in ("WHISPER_BEAM_SIZE", "REQUIRE_ENG", "PLEX_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    return tmp_path


def save(cfg, values=None, secrets=None):
    env = {"CONFIG_DIR": str(cfg)}
    state = store.load(env)
    state.values.update(values or {})
    state.secret_values.update(secrets or {})
    store.save(state, env)


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["frobnicate"],
        ["export", "--bogus"],
        ["export", "--scope", "nowhere"],
        ["export", "--scope=nowhere"],
        ["snapshot", "--scope", "server"],
        ["export", "--secrets-only", "--plain"],
        ["snapshot", "--scope", "gen", "--secrets-only"],
    ],
)
def test_a_bad_command_line_is_exit_2_with_nothing_on_stdout(cfg, capsys, argv):
    assert w.main(argv) == 2
    out, err = capsys.readouterr()
    assert out == "" and "usage" in err


def test_plain_export_prints_only_the_stored_keys_of_the_scope(cfg, capsys):
    save(cfg, {"WHISPER_BEAM_SIZE": 5, "REQUIRE_ENG": False, "REVIEW_PORT": 9000})
    assert w.main(["export", "--scope=gen", "--plain"]) == 0
    out, err = capsys.readouterr()
    assert sorted(out.splitlines()) == ["REQUIRE_ENG=0", "WHISPER_BEAM_SIZE=5"] and err == ""


def test_reset_to_init_restores_every_unstored_key_and_plain_never_does(cfg, capsys):
    save(cfg, {"WHISPER_BEAM_SIZE": 5})
    assert w.main(["export", "--scope", "gen", "--reset-to-init"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "export WHISPER_BEAM_SIZE=5" in lines
    assert any(line.startswith('if [ -n "${_HAS_INIT_REQUIRE_ENG:-}" ]') for line in lines)
    assert not any("_HAS_INIT_WHISPER_BEAM_SIZE" in line for line in lines)
    assert w.main(["export", "--scope", "gen", "--reset-to-init", "--plain"]) == 0
    assert "_HAS_INIT_" not in capsys.readouterr().out


def test_snapshot_defines_the_restore_function_for_every_scope_key(cfg, capsys):
    assert w.main(["snapshot", "--scope", "merge"]) == 0
    out = capsys.readouterr().out
    assert "restore_runtime_env() {" in out
    for name in w.scope_names("merge"):
        assert f"_INIT_{name}=" in out and f"_HAS_INIT_{name}=" in out


def test_secrets_only_prints_the_secret_and_a_flag_never_the_container_value(cfg, capsys, monkeypatch):
    save(cfg, {}, {"PLEX_TOKEN": "stored token"})
    monkeypatch.setenv("PLEX_TOKEN", "container token")
    assert w.main(["export", "--scope", "merge", "--secrets-only"]) == 0
    out = capsys.readouterr().out
    assert "export PLEX_TOKEN='stored token'" in out and "export DT_BOOT_PLEX_TOKEN=1" in out
    assert "container token" not in out


def test_plain_and_boot_never_print_a_secret(cfg, capsys):
    save(cfg, {"WHISPER_BEAM_SIZE": 5}, {"PLEX_TOKEN": "stored token"})
    for flags in (["--plain"], ["--boot"]):
        assert w.main(["export", "--scope", "merge", *flags]) == 0
        assert "stored token" not in capsys.readouterr().out


def test_an_unreadable_settings_file_prints_nothing_and_says_so_once(cfg, capsys):
    (cfg / "settings.json").write_text("{ not json", encoding="utf-8")
    assert w.main(["export", "--scope", "gen"]) == 0
    out, err = capsys.readouterr()
    assert out == ""
    assert err.count("review_settings_write: ignored:") == 1


def test_an_unexpected_error_never_reaches_stdout_or_fails_the_loop(cfg, capsys, monkeypatch):
    def boom(**_kw):
        raise RuntimeError("odd file")

    monkeypatch.setattr(w, "export_assignments", boom)
    assert w.main(["export", "--scope", "gen"]) == 0
    out, err = capsys.readouterr()
    assert out == "" and "unexpected RuntimeError" in err


def test_migrate_reports_its_notes_on_stderr_only(cfg, capsys, monkeypatch):
    from dubtitlerr.settings import settings_migrate

    monkeypatch.setattr(settings_migrate, "migrate", lambda: ["runtime.env imported"])
    assert w.main(["migrate"]) == 0
    out, err = capsys.readouterr()
    assert out == "" and "migration: runtime.env imported" in err
