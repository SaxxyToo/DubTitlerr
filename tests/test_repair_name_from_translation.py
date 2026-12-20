"""#339: a gained name the translation track writes capitalised is attested, not invented.

Measured on the 52-episode gold run: the invents_name guard refused 183 proposals, and the 120
whose gained words all appear in the reference window would have cut 132 word errors and added
73 correct caption names (102 cards better, 6 worse) had they been accepted.
"""

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair

TRANSLATION = "translation"


def gl(names=None):
    return glossary.load_dict({"names": names or [], "phrases": [], "hard_fixes": {}})


ORIG, NEW = "Tell Ricoh to wait.", "Tell Rikka to wait."


def test_a_name_the_translation_writes_is_admitted(monkeypatch):
    monkeypatch.delenv("REPAIR_NAME_FROM_TRANSLATION", raising=False)
    ref = "Tell Rikka to hold on."
    assert repair.invents_name(ORIG, NEW, gl())
    assert not repair.invents_name(ORIG, NEW, gl(), repair.name_exemption(ref, TRANSLATION))
    assert repair.rejecting_guard(ORIG, NEW, ref, 3.0, gl(), ref_role=TRANSLATION) != "invents_name"


def test_a_name_the_translation_does_not_write_is_still_refused(monkeypatch):
    monkeypatch.delenv("REPAIR_NAME_FROM_TRANSLATION", raising=False)
    ref = "Tell her to hold on."
    assert repair.rejecting_guard(ORIG, NEW, ref, 3.0, gl(), ref_role=TRANSLATION) == "invents_name"


def test_a_lowercase_translation_word_vouches_for_nothing(monkeypatch):
    monkeypatch.delenv("REPAIR_NAME_FROM_TRANSLATION", raising=False)
    # the model capitalised a common word the subtitler wrote in lowercase: still a fabrication
    assert repair.invents_name("tell the jester", "tell the Dester", gl(), repair.name_exemption("the dester sat", TRANSLATION))
    assert repair.name_exemption("all lowercase words", TRANSLATION) is None


def test_the_switch_restores_the_old_guard(monkeypatch):
    monkeypatch.setenv("REPAIR_NAME_FROM_TRANSLATION", "0")
    ref = "Tell Rikka to hold on."
    assert repair.name_exemption(ref, TRANSLATION) is None
    assert repair.rejecting_guard(ORIG, NEW, ref, 3.0, gl(), ref_role=TRANSLATION) == "invents_name"


def test_no_reference_or_an_unknown_role_vouches_for_nothing():
    assert repair.name_exemption("", TRANSLATION) is None
    assert repair.name_exemption("Tell Rikka to hold on.", None) is None


def test_a_dub_window_keeps_its_wider_exemption():
    assert repair.name_exemption("tell rikka", "dub") == {"tell", "rikka"}
