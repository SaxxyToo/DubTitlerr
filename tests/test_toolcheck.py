"""Boot-time check for the external tools every work path shells out to.

The failure this guards against is silent, not loud: a missing binary makes one episode fail
per call site, and the summaries then read like ordinary work ("nothing mined", "no streams").
Measured 2026-12-20 on a host without ffprobe.

Two tiers matter: ffmpeg/ffprobe/mkvmerge are load-bearing (no file can be produced or
delivered), while bsdtar only opens .rar reference packs and already degrades per archive.
"""

import pytest

from dubtitlerr.core import toolcheck


def _path_with(monkeypatch, present):
    """Pretend only `present` is on PATH."""
    monkeypatch.setattr(toolcheck.shutil, "which", lambda name: f"/usr/bin/{name}" if name in present else None)


def test_missing_tools_names_only_what_is_absent(monkeypatch):
    _path_with(monkeypatch, {"ffmpeg", "mkvmerge"})
    missing = toolcheck.missing_tools()
    assert set(missing) == {"ffprobe", "bsdtar", "tesseract"}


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


def test_require_ignores_a_missing_optional_tool(monkeypatch):
    """bsdtar must not make a caller abort: only .rar reference packs are affected."""
    _path_with(monkeypatch, set(toolcheck.REQUIRED))
    toolcheck.require()  # no raise


def test_main_exits_non_zero_and_says_which_required_tool(monkeypatch, capsys):
    _path_with(monkeypatch, {"ffmpeg", "ffprobe", "bsdtar"})
    assert toolcheck.main([]) == 1
    err = capsys.readouterr().err
    assert "mkvmerge" in err
    assert "REQUIRED" in err


def test_main_warns_about_an_optional_tool_but_passes(monkeypatch, capsys):
    """The measured case: ffmpeg, ffprobe and mkvmerge present, no bsdtar."""
    _path_with(monkeypatch, set(toolcheck.REQUIRED))
    assert toolcheck.main([]) == 0
    err = capsys.readouterr().err
    assert "bsdtar" in err
    assert "optional" in err


def test_main_is_quiet_and_passes_at_boot_when_present(monkeypatch, capsys):
    _path_with(monkeypatch, set(toolcheck.TOOLS))
    assert toolcheck.main([]) == 0
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""


def test_a_missing_required_package_is_named(monkeypatch):
    """jellyfish is a declared dependency, so its absence is a broken install, not a choice."""
    monkeypatch.setattr(toolcheck, "_has_module", lambda name: False)
    missing = toolcheck.missing_modules(toolcheck.REQUIRED_MODULES)
    assert "jellyfish" in missing


def test_required_modules_are_empty_when_installed(monkeypatch):
    monkeypatch.setattr(toolcheck, "_has_module", lambda name: True)
    assert toolcheck.missing_modules(toolcheck.REQUIRED_MODULES) == {}


def test_main_refuses_when_phonetic_matching_would_be_lost(monkeypatch, capsys):
    """Without jellyfish the guarded import drops tier 4 silently; boot must not pass."""
    _path_with(monkeypatch, set(toolcheck.TOOLS))
    monkeypatch.setattr(toolcheck, "_has_module", lambda name: False)
    assert toolcheck.main([]) == 1
    err = capsys.readouterr().err
    assert "jellyfish" in err
    assert "REQUIRED" in err


def test_require_raises_for_a_missing_required_package(monkeypatch):
    _path_with(monkeypatch, set(toolcheck.TOOLS))
    monkeypatch.setattr(toolcheck, "_has_module", lambda name: False)
    with pytest.raises(RuntimeError) as exc:
        toolcheck.require()
    assert "jellyfish" in str(exc.value)


def test_main_refuses_without_a_word_list(monkeypatch, capsys, tmp_path):
    """Without it the name guards cannot tell `castle` from `Hancock`."""
    from dubtitlerr.glossary import glossary

    _path_with(monkeypatch, set(toolcheck.TOOLS))
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(tmp_path / "none"))
    monkeypatch.setattr(glossary, "_ORDINARY", None)
    assert toolcheck.main([]) == 1
    err = capsys.readouterr().err
    assert "wamerican" in err and "REQUIRED" in err
