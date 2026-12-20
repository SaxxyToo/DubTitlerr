"""Boot-time check for the external tools every work path shells out to.

The failure this guards against is silent, not loud: a missing binary makes one episode fail
per call site, and the summaries then read like ordinary work ("nothing mined", "no streams").
Measured 2026-12-20 on a host without ffprobe.
"""

import pytest

from dubtitlerr.core import toolcheck


def _path_with(monkeypatch, present):
    """Pretend only `present` is on PATH."""
    monkeypatch.setattr(toolcheck.shutil, "which", lambda name: f"/usr/bin/{name}" if name in present else None)


def test_missing_tools_names_only_what_is_absent(monkeypatch):
    _path_with(monkeypatch, {"ffmpeg", "mkvmerge"})
    missing = toolcheck.missing_tools()
    assert set(missing) == {"ffprobe", "bsdtar"}


def test_missing_tools_is_empty_when_everything_is_present(monkeypatch):
    _path_with(monkeypatch, set(toolcheck.TOOLS))
    assert toolcheck.missing_tools() == {}


def test_describe_pairs_each_tool_with_what_breaks(monkeypatch):
    _path_with(monkeypatch, set())
    text = toolcheck.describe({"ffprobe": "reading a video's stream and subtitle information"})
    assert "ffprobe" in text
    assert "subtitle" in text


def test_require_raises_and_names_the_binary(monkeypatch):
    _path_with(monkeypatch, {"ffmpeg", "mkvmerge", "bsdtar"})
    with pytest.raises(RuntimeError) as exc:
        toolcheck.require()
    assert "ffprobe" in str(exc.value)


def test_require_is_silent_when_everything_is_present(monkeypatch):
    _path_with(monkeypatch, set(toolcheck.TOOLS))
    toolcheck.require()  # no raise


def test_main_exits_non_zero_and_says_which_tool(monkeypatch, capsys):
    _path_with(monkeypatch, {"ffmpeg", "ffprobe", "bsdtar"})
    assert toolcheck.main([]) == 1
    err = capsys.readouterr().err
    assert "mkvmerge" in err
    assert "missing external tool" in err


def test_main_is_quiet_and_passes_at_boot_when_present(monkeypatch, capsys):
    _path_with(monkeypatch, set(toolcheck.TOOLS))
    assert toolcheck.main([]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
