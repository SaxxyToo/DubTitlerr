"""The batched kind classifier: one request per chunk, honest about what it could not name.

The registry's rule is that a kind must be EVIDENCE, not a guess: `terms.classify` only reads shapes
it can prove, and everything else is `unknown` until a model or a human says otherwise. This file
pins the model path -- prompt shape, parsing, batching, and the write -- with a fake model, so the
suite never calls one.
"""

from __future__ import annotations

import json

from dubtitlerr.glossary import terms
from tools import glossary_schema


def test_the_prompt_offers_every_term_and_every_kind():
    prompt = terms.kind_prompt(["Shinji", "Tokyo-3"], "Neon Genesis Evangelion")
    assert "- Shinji" in prompt and "- Tokyo-3" in prompt
    for kind in ("person", "place", "org", "thing", "technique", "honorific"):
        assert kind in prompt
    assert "NAME: KIND" in prompt


def test_parsing_reads_the_three_shapes_a_model_actually_answers_with():
    reply = "- Shinji: person\n* Tokyo-3: place\nNERV: org\n\n"
    assert terms.parse_kinds(reply, ["Shinji", "Tokyo-3", "NERV"]) == {
        "shinji": "person",
        "tokyo-3": "place",
        "nerv": "org",
    }


def test_parsing_is_case_insensitive_on_both_sides():
    assert terms.parse_kinds("SHINJI: Person", ["shinji"]) == {"shinji": "person"}


def test_parsing_keeps_a_name_that_contains_a_dot():
    assert terms.parse_kinds("Monkey D. Luffy: person", ["Monkey D. Luffy"]) == {"monkey d. luffy": "person"}


def test_parsing_drops_an_invalid_kind_and_a_name_that_was_never_asked_about():
    reply = "Shinji: wizard\nZoro: person\n"
    assert terms.parse_kinds(reply, ["Shinji"]) == {}


def test_a_term_the_model_skips_is_reported_unanswered_not_defaulted():
    asked = ["Shinji", "Asuka", "Rei"]
    calls = []

    def fake(prompt):
        calls.append(prompt)
        return "Shinji: person\nAsuka: person"

    kinds, unanswered = terms.classify_terms(asked, "NGE", llm=fake, batch=10)
    assert kinds == {"shinji": "person", "asuka": "person"}
    assert unanswered == ["Rei"]
    assert len(calls) == 1


def test_batching_splits_the_work_and_merges_the_answers():
    def fake(prompt):
        names = [line[2:] for line in prompt.splitlines() if line.startswith("- ")]
        return "\n".join(f"{n}: person" for n in names)

    kinds, unanswered = terms.classify_terms(["A", "B", "C", "D", "E"], "X", llm=fake, batch=2)
    assert sorted(kinds) == ["a", "b", "c", "d", "e"]
    assert unanswered == []


def test_classify_terms_refuses_to_run_without_a_transport():
    try:
        terms.classify_terms(["Zoro"], "One Piece")
    except ValueError as exc:
        assert "llm" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("an unset llm must not silently produce nothing")


# --- the tool ------------------------------------------------------------------------------


def _glossary(tmp_path, names, kinds=None):
    path = tmp_path / "Show.json"
    cfg = {"show": "Show", "names": names}
    if kinds:
        cfg["kinds"] = kinds
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def test_the_tool_asks_only_for_terms_with_no_recorded_kind(tmp_path, capsys, monkeypatch):
    asked = []

    def fake(prompt):
        asked.extend(line[2:] for line in prompt.splitlines() if line.startswith("- "))
        return "\n".join(f"{t}: person" for t in asked)

    monkeypatch.setattr(glossary_schema, "_llm", fake)
    path = _glossary(tmp_path, ["Shinji", "NERV"], kinds={"nerv": "org"})
    assert glossary_schema.main([str(tmp_path), "--classify", "--write"]) == 0
    assert asked == ["Shinji"]  # NERV already answered
    out = json.loads(path.read_text(encoding="utf-8"))
    assert out["kinds"] == {"nerv": "org", "shinji": "person"}


def test_the_tool_writes_nothing_without_write(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(glossary_schema, "_llm", lambda prompt: "Shinji: person")
    path = _glossary(tmp_path, ["Shinji"])
    before = path.read_text(encoding="utf-8")
    assert glossary_schema.main([str(tmp_path), "--classify"]) == 0
    assert path.read_text(encoding="utf-8") == before


def test_a_write_made_during_the_model_requests_is_kept(tmp_path, capsys, monkeypatch):
    """The requests take minutes; a mine sweep or the editor may write the file meanwhile. The
    tool must merge its kinds into the file as it is now, not overwrite it with its first read."""
    path = _glossary(tmp_path, ["Shinji", "Asuka"])

    def fake(prompt):
        # meanwhile: a sweep adds a name, and a human records a kind for Asuka
        cfg = json.loads(path.read_text(encoding="utf-8"))
        cfg["names"].append("Rei")
        cfg["kinds"] = {"asuka": "place"}
        path.write_text(json.dumps(cfg), encoding="utf-8")
        return "Shinji: person\nAsuka: person"

    monkeypatch.setattr(glossary_schema, "_llm", fake)
    assert glossary_schema.main([str(tmp_path), "--classify", "--write"]) == 0
    out = json.loads(path.read_text(encoding="utf-8"))
    assert out["names"] == ["Shinji", "Asuka", "Rei"]  # the sweep's write survives
    assert out["kinds"] == {"asuka": "place", "shinji": "person"}  # the human's kind wins
