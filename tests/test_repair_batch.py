"""REPAIR_BATCH_SIZE: whole-group proposals, and the fail-safe that keeps them optional."""

import json

import pytest

from dubtitlerr.pipeline import repair_batch as rbt
from dubtitlerr.pipeline import repair_http as rh

ITEMS = [
    {"text": "look out denji", "ref": "Look out, Denji!", "prev": "", "next": "run"},
    {"text": "what is it", "ref": "", "prev": "look out denji", "next": ""},
]


def test_ten_lines_a_request_by_default(monkeypatch):
    """The plan's decided size (#284, #498). It used to be off unless a hidden variable was set."""
    monkeypatch.setattr(rh, "REPAIR_BACKEND", "openai")
    for raw in (None, "", "  "):
        monkeypatch.delenv("REPAIR_BATCH_SIZE", raising=False)
        if raw is not None:
            monkeypatch.setenv("REPAIR_BATCH_SIZE", raw)
        assert rbt.size() == 10 and rbt.enabled() is True


@pytest.mark.parametrize("raw", ["0", "1"])
def test_zero_or_one_turns_batching_off(monkeypatch, raw):
    monkeypatch.setattr(rh, "REPAIR_BACKEND", "openai")
    monkeypatch.setenv("REPAIR_BATCH_SIZE", raw)
    assert rbt.enabled() is False


def test_size_clamps_and_parses(monkeypatch):
    monkeypatch.setenv("REPAIR_BATCH_SIZE", "5")
    assert rbt.size() == 5
    monkeypatch.setenv("REPAIR_BATCH_SIZE", "999")
    assert rbt.size() == 20
    monkeypatch.setenv("REPAIR_BATCH_SIZE", "not a number")
    assert rbt.size() == 10


def test_enabled_needs_the_openai_backend(monkeypatch):
    monkeypatch.setenv("REPAIR_BATCH_SIZE", "5")
    monkeypatch.setattr(rh, "REPAIR_BACKEND", "llamacpp")
    assert rbt.enabled() is False
    monkeypatch.setattr(rh, "REPAIR_BACKEND", "openai")
    assert rbt.enabled() is True


def test_prompt_numbers_lines_and_only_carries_real_references():
    text = rbt.prompt(ITEMS, "Denji")
    assert "1 | look out denji" in text
    assert "1R| Look out, Denji!" in text
    assert "2 | what is it" in text
    assert "2R|" not in text
    assert "Output one JSON array" in text


def test_parse_accepts_a_fenced_reply():
    got = rbt.parse('```json\n[{"i": 1, "line": "Look out, Denji."}, {"i": 2, "line": "What is it?"}]\n```', 2)
    assert got == {1: "Look out, Denji.", 2: "What is it?"}


def test_parse_strips_an_echoed_line_number():
    assert rbt.parse('[{"i": 1, "line": "1 | Look out, Denji."}]', 1) == {1: "Look out, Denji."}


@pytest.mark.parametrize(
    "reply",
    [
        "",
        rh.LLM_UNREACHABLE,
        "no json here",
        '[{"i": 1, "line": "only one of two"}]',  # short reply
        '[{"i": 1, "line": "a"}, {"i": 1, "line": "b"}]',  # duplicate index
        '[{"i": 0, "line": "out of range"}]',
        '[{"i": 1, "line": 42}]',  # non-string line
    ],
)
def test_parse_refuses_incomplete_replies(reply):
    assert rbt.parse(reply, 2) is None


def test_propose_maps_group_positions_and_never_raises(monkeypatch):
    monkeypatch.setenv("REPAIR_BATCH_SIZE", "5")
    monkeypatch.setattr(rh, "REPAIR_BACKEND", "openai")
    monkeypatch.setattr(
        rh, "llm_openai", lambda prompt, model=None, raw=False: json.dumps([{"i": 1, "line": "A."}, {"i": 2, "line": "B."}])
    )
    assert rbt.propose(ITEMS, "Denji") == {0: "A.", 1: "B."}

    def boom(*_a, **_k):
        raise RuntimeError("backend died")

    monkeypatch.setattr(rh, "llm_openai", boom)
    assert rbt.propose(ITEMS, "Denji") == {}


def test_propose_does_nothing_when_batching_is_off(monkeypatch):
    monkeypatch.setattr(rh, "REPAIR_BACKEND", "openai")
    monkeypatch.setenv("REPAIR_BATCH_SIZE", "0")
    called = []
    monkeypatch.setattr(rh, "llm_openai", lambda *a, **k: called.append(1) or "[]")
    assert rbt.propose(ITEMS, "Denji") == {}
    assert called == []
