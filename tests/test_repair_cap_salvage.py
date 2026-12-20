"""#339: a reply refused only for capitalising a continuation keeps its word fix.

The continuation-cap guard refuses a capital added to the card's first word where the previous
cue does not finish a sentence. On the gold run, 86 of 385 such refusals also carried a word fix
that passes every other guard (23 cards better, 1 worse). The reply is offered again with its first
word re-cased the way the original had it; case-only replies stay refused.
"""

import pytest
import repair_ref_stub
import store_seed

from dubtitlerr.core import artifact_store
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair


def gl():
    return glossary.load_dict({"names": [], "phrases": [], "hard_fixes": {}})


@pytest.mark.parametrize(
    "orig,new,expected",
    [
        ("waited by the brige.", "Waited by the bridge.", "waited by the bridge."),
        ("waited by the bridge.", "Waited by the bridge.", ""),  # case-only: nothing left to offer
        ("Waited by the brige.", "Waited by the bridge.", ""),  # the original was capitalised
        ("", "Waited.", ""),
    ],
)
def test_recase_first_word(orig, new, expected):
    assert repair._recase_first_word(orig, new) == expected


def _run(tmp_path, monkeypatch, reply):
    stem = str(tmp_path / "ep_cap")
    open(stem + repair.SRT_SUFFIX, "w").close()
    store_seed.conf(
        stem + repair.CONF_SUFFIX,
        [
            {"start": 0.0, "end": 2.0, "text": "We stood there and", "avg_logprob": -0.1, "no_speech_prob": 0.1},
            {"start": 2.0, "end": 4.5, "text": "waited by the brige for hours.", "avg_logprob": -0.9, "no_speech_prob": 0.1},
        ],
    )
    monkeypatch.setattr(repair, "find_video", lambda s: str(tmp_path / "ep_cap.mkv"))
    monkeypatch.setattr(repair, "glossary_for", lambda video: gl())
    monkeypatch.setattr(
        repair,
        "reference_tracks",
        repair_ref_stub.stub([(0.0, 2.0, "We stood there and"), (2.0, 4.5, "waited by the bridge for hours.")]),
    )
    monkeypatch.setattr(repair, "llm", lambda prompt, model=None: reply)
    # the bundled test word list is tiny: make "waited" an ordinary word so the capital is a style cap
    monkeypatch.setattr(glossary, "is_ordinary_word", lambda t: t.lower() == "waited")
    repair.process(stem + repair.CONF_SUFFIX)
    return stem


def test_a_capitalised_continuation_still_ships_its_word_fix(tmp_path, monkeypatch):
    stem = _run(tmp_path, monkeypatch, "Waited by the bridge for hours.")
    shipped = open(stem + repair.SRT_SUFFIX).read()
    assert "waited by the bridge for hours." in shipped
    assert "Waited by the bridge" not in shipped
    assert artifact_store.get_json(stem, "repair-summary")["salvaged"] == 1


def test_a_case_only_continuation_capital_stays_refused(tmp_path, monkeypatch):
    stem = _run(tmp_path, monkeypatch, "Waited by the brige for hours.")
    assert "Waited" not in open(stem + repair.SRT_SUFFIX).read()
    assert artifact_store.get_json(stem, "repair-summary")["salvaged"] == 0
