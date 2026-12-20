"""LOG_DETAIL: the detailed-log switch (registry row, python helper, shell helper, gate detail)."""

import os
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent

from dubtitlerr.core import detail  # noqa: E402
from dubtitlerr.pipeline import publish_gate  # noqa: E402
from dubtitlerr.settings import settings_registry as reg  # noqa: E402


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on", " True "])
def test_detail_enabled_reads_the_on_spellings(monkeypatch, value):
    monkeypatch.setenv("LOG_DETAIL", value)
    assert detail.enabled() is True


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off", "anything"])
def test_detail_enabled_is_off_by_default_and_for_other_values(monkeypatch, value):
    monkeypatch.setenv("LOG_DETAIL", value)
    assert detail.enabled() is False


def test_detail_is_off_when_the_variable_is_unset(monkeypatch):
    monkeypatch.delenv("LOG_DETAIL", raising=False)
    assert detail.enabled() is False


def test_detail_log_prints_only_when_on(monkeypatch, capsys):
    monkeypatch.delenv("LOG_DETAIL", raising=False)
    detail.log("hidden detail")
    assert capsys.readouterr().out == ""

    monkeypatch.setenv("LOG_DETAIL", "1")
    detail.log("shown detail")
    assert capsys.readouterr().out == "shown detail\n"


def test_log_detail_is_a_registered_editable_bool_for_gen_and_merge():
    entry = reg.REGISTRY["LOG_DETAIL"]
    assert entry["type"] == "bool"
    assert entry["default"] is False
    assert set(entry["scope"]) == {"gen", "merge"}
    assert entry["editable"] is True
    assert entry["label"].strip() and entry["help"].strip()


def test_publish_gate_stats_reports_the_numbers_behind_a_verdict():
    cues = [(0.0, 2.0, "Hello there."), (2.0, 4.0, "Now there.")]
    out = publish_gate.stats(cues, duration=4.0)
    assert out["cards"] == 2
    assert out["cover_pct"] == 100
    assert out["longest_line"] == len("Hello there.")
    assert out["over_chars"] == 0
    assert out["over_dur"] == 0


def test_detail_logged_shell_helper_matches_the_registry_spellings():
    script = f'. "{REPO / "shell" / "lib.sh"}" ; detail_logged && echo on || echo off'
    for value, want in [
        ("1", "on"),
        ("true", "on"),
        ("TRUE", "on"),
        ("yes", "on"),
        ("on", "on"),
        ("", "off"),
        ("0", "off"),
        ("false", "off"),
        ("no", "off"),
        ("off", "off"),
    ]:
        env = dict(os.environ, LOG_DETAIL=value)
        res = subprocess.run(["sh", "-c", script], capture_output=True, text=True, env=env)
        assert res.stdout.strip() == want, (value, res.stdout, res.stderr)
