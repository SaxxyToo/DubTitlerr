"""repair_edits: parse, validate and apply edit-list replies (REPAIR_CONTRACT=edits)."""

import pytest

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair_edits as re_mod


@pytest.fixture(autouse=True)
def word_list(monkeypatch, tmp_path):
    wl = tmp_path / "words"
    wl.write_text(
        "before\nbright\nthere\nsaw\nhello\nshadow\nlight\ndark\nwait\nto\ni\ntold\nfor\nthe\nboat\nwe\nneed\nget\nsorrow\nlark\n"
    )
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(wl))
    monkeypatch.setattr(glossary, "_WORDS", None)


def _gloss(names=("Zoro", "Nami")):
    return glossary.load_dict({"show": "T", "names": list(names)})


def _marked():
    """The shape repair_candidates.marked_words returns for 'i told Zorro to wait'."""
    return [
        {
            "id": "w1",
            "text": "Zorro",
            "start": 7,
            "end": 12,
            "candidates": [
                {"id": "c1", "text": "Zoro"},
                {"id": "c2", "text": "Sorrow"},
            ],
        }
    ]


def _run(edits, text="i told Zorro to wait", marked=None, ref="I told Zoro to wait."):
    accepted, refused = re_mod.check_edits(edits, text, marked or _marked(), _gloss(), ref)
    return accepted, refused, re_mod.apply_edits(text, accepted)


# -- parse_reply ---------------------------------------------------------------------------


def test_parse_reads_an_object_with_an_edits_list():
    assert re_mod.parse_reply('{"edits": [{"pick": "w1", "choose": "c1"}]}') == [{"pick": "w1", "choose": "c1"}]


def test_parse_reads_a_bare_list():
    assert re_mod.parse_reply('[{"fix": "befor", "to": "before"}]') == [{"fix": "befor", "to": "before"}]


def test_parse_reads_none_and_no_changes_and_empty_as_an_empty_list():
    assert re_mod.parse_reply("NONE") == []
    assert re_mod.parse_reply("none.") == []
    assert re_mod.parse_reply("no changes") == []
    assert re_mod.parse_reply("") == []
    assert re_mod.parse_reply("   \n ") == []


def test_parse_strips_reasoning_and_wrappers():
    text = '<think>hmm, Zorro should be Zoro</think>{"edits": [{"pick": "w1", "choose": "c1"}]}'
    assert re_mod.parse_reply(text) == [{"pick": "w1", "choose": "c1"}]
    assert re_mod.parse_reply('Sure:\n```json\n{"edits": []}\n```') == []


def test_parse_returns_none_for_no_answer_shapes():
    assert re_mod.parse_reply("I would change Zorro to Zoro") is None
    assert re_mod.parse_reply('{"answer": "Zoro"}') is None  # object without an edits list
    assert re_mod.parse_reply('{"edits": "none"}') is None  # an edits value that is not a list


# -- check_edits / apply_edits ---------------------------------------------------------------


def test_a_pick_applies_the_offered_candidate():
    accepted, refused, out = _run([{"pick": "w1", "choose": "c1"}])
    assert refused == [] and len(accepted) == 1
    assert out == "i told Zoro to wait"


def test_a_pick_of_an_unknown_word_id_is_refused():
    _a, refused, out = _run([{"pick": "w9", "choose": "c1"}])
    assert [r for r, _ in refused] == ["unknown_word"] and out == "i told Zorro to wait"


def test_a_pick_of_an_unknown_candidate_id_is_refused():
    _a, refused, out = _run([{"pick": "w1", "choose": "c9"}])
    assert [r for r, _ in refused] == ["unknown_candidate"] and out == "i told Zorro to wait"


def test_a_fix_applies_and_keeps_the_original_capitalisation():
    _a, refused, out = _run([{"fix": "Befor", "to": "before"}], text="Befor dark")
    assert refused == [] and out == "Before dark"


def test_a_fix_of_a_multi_word_or_non_word_target_is_refused():
    _a, refused, _out = _run([{"fix": "befor", "to": "before now"}], text="befor dark")
    assert [r for r, _ in refused] == ["not_a_word"]
    _a, refused, _out = _run([{"fix": "befor", "to": "beforx"}], text="befor dark")
    assert [r for r, _ in refused] == ["not_a_word"]


def test_a_fix_may_only_use_a_word_in_the_reference_when_not_english():
    _a, refused, out = _run([{"fix": "Namo", "to": "Nami"}], text="Namo!", ref="Nami!", marked=[])
    assert refused == [] and out == "Nami!"


def test_a_fix_beyond_the_distance_bound_is_refused():
    _a, refused, out = _run([{"fix": "dark", "to": "shadow"}], text="it is dark here")
    assert [r for r, _ in refused] == ["too_far"] and out == "it is dark here"


def test_a_fix_may_not_turn_a_glossary_name_into_something_else():
    _a, refused, out = _run([{"fix": "Zoro", "to": "Zoro!"}], text="i told Zoro to wait", marked=[])
    # a glossary name may only be changed by a pick
    assert [r for r, _ in refused] == ["name_to_word"] and out == "i told Zoro to wait"


def test_a_fix_requires_the_word_exactly_once_in_the_line():
    _a, refused, _out = _run([{"fix": "befor", "to": "before"}], text="no such word here")
    assert [r for r, _ in refused] == ["not_in_line"]
    _a, refused, _out = _run([{"fix": "dark", "to": "light"}], text="dark and dark")
    assert [r for r, _ in refused] == ["not_in_line"]


def test_two_edits_on_the_same_word_are_both_refused():
    edits = [{"pick": "w1", "choose": "c1"}, {"pick": "w1", "choose": "c2"}]
    _a, refused, out = _run(edits)
    assert [r for r, _ in refused] == ["overlap", "overlap"] and out == "i told Zorro to wait"


def test_one_refused_edit_does_not_take_the_others_with_it():
    edits = [{"pick": "w1", "choose": "c9"}, {"fix": "wait", "to": "wait"}, {"fix": "told", "to": "there"}]
    accepted, refused, out = _run(edits)
    assert [r for r, _ in refused] == ["unknown_candidate", "too_far"]
    assert len(accepted) == 1
    assert out == "i told Zorro to wait"


def test_punctuation_around_the_word_is_preserved():
    accepted, refused = re_mod.check_edits([{"pick": "w1", "choose": "c1"}], "Zorro, wait!", _marked_at_zero(), _gloss())
    assert refused == [] and len(accepted) == 1
    assert re_mod.apply_edits("Zorro, wait!", accepted) == "Zoro, wait!"


def _marked_at_zero():
    return [
        {
            "id": "w1",
            "text": "Zorro",
            "start": 0,
            "end": 5,
            "candidates": [{"id": "c1", "text": "Zoro"}],
        }
    ]


def test_malformed_edits_are_refused_not_fatal():
    _a, refused, out = _run(["pick w1 c1", {"pick": 1}, {}])
    assert [r for r, _ in refused] == ["malformed", "malformed", "malformed"] and out == "i told Zorro to wait"
