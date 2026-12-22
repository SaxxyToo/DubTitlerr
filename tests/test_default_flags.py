"""Phase 27: the defaults the maintainer decided on (2026-10-09). 'Unset' now means the new default; the old value restores the
legacy behaviour. One place per flag, read per call."""

from dubtitlerr.core import unresolved
from dubtitlerr.glossary import glossary
from dubtitlerr.glossary import glossary_verify as gv
from dubtitlerr.pipeline import repair


def test_the_whole_word_guard_always_runs():
    assert gv.auto_writes("Usop", "Usopp") is False  # a respelling is flagged, not written
    assert gv.auto_writes("Luffy", "Monkey D. Luffy") is True


def test_the_common_word_guard_always_runs(monkeypatch):
    monkeypatch.setattr(glossary, "is_ordinary_word", lambda t: t.lower() == "castle")
    assert gv.write_decision("castle", "Castle Rock") == "common-word"


def test_auto_dismiss_defaults_to_6_and_off_disables_it(monkeypatch):
    monkeypatch.delenv("REPAIR_AUTO_DISMISS_WORDS", raising=False)
    assert unresolved.auto_dismiss_threshold() == 6
    for raw, expect in (("", 6), ("  ", 6), ("off", None), ("OFF", None), ("0", 0), ("3", 3)):
        monkeypatch.setenv("REPAIR_AUTO_DISMISS_WORDS", raw)
        assert unresolved.auto_dismiss_threshold() == expect, raw


def test_transport_retries_default_to_2_and_0_restores_one_attempt(monkeypatch):
    monkeypatch.delenv("REPAIR_TRANSPORT_RETRIES", raising=False)
    assert repair._transport_retries() == 2
    monkeypatch.setenv("REPAIR_TRANSPORT_RETRIES", "0")
    assert repair._transport_retries() == 0  # legacy


def test_the_default_on_common_word_guard_survives_a_missing_word_list_and_says_so_once(monkeypatch, capsys, tmp_path):
    """An image without wamerican: verify must not break, the guard runs on the bundled list, and the line is printed once."""
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(tmp_path / "no-such-list"))
    monkeypatch.setattr(glossary, "_ORDINARY", None)
    monkeypatch.setattr(glossary, "_ORDINARY_STATUS", None)
    g = {"show": "S", "names": ["Nami", "Zoro"], "phrases": [], "hard_fixes": {}}
    out = gv.apply_results(
        g, {"Nami": {"canonical": "Nami Two", "confidence": "high"}, "Zoro": {"canonical": "Roronoa Zoro", "confidence": "high"}}
    )
    assert out["flagged"]["Zoro"] == glossary.proposal("Roronoa Zoro")
    assert gv._common_word_block(0) == {"blocked": 0, "wordlist": "missing"}
    assert capsys.readouterr().out.count("unreadable") == 1
