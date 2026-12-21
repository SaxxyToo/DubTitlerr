"""llm_last_outcome tells a dead or slow endpoint apart from a model with nothing to say (#450)."""

from dubtitlerr.core import common, llm_transport, unresolved
from dubtitlerr.pipeline import punctuation


def _openai(monkeypatch, outcome):
    monkeypatch.setattr(llm_transport, "run_chain", lambda prompt, endpoints, ask_one, log: outcome)
    monkeypatch.setenv("T_KEY", "k")
    return common.llm_chat("p", backend="openai", openai_url="https://example.invalid/v1", openai_key_env="T_KEY", model="m")


def test_each_hosted_outcome_is_named(monkeypatch):
    assert _openai(monkeypatch, ("ok", "Hello.")) == "Hello."
    assert common.llm_last_outcome() == "ok"
    assert _openai(monkeypatch, ("fail", "TimeoutError")) == ""
    assert common.llm_last_outcome() == "fail:TimeoutError"
    assert _openai(monkeypatch, ("empty", "")) == ""
    assert common.llm_last_outcome() == "empty"
    assert _openai(monkeypatch, ("denied", "")) == ""
    assert common.llm_last_outcome() == "denied"


def test_a_local_transport_failure_is_named(monkeypatch):
    def boom(url, body):
        raise TimeoutError

    monkeypatch.setattr(common, "_post_json", boom)
    assert common.llm_chat("p", backend="llamacpp", llamacpp_url="http://127.0.0.1:1/x") == ""
    assert common.llm_last_outcome() == "fail:TimeoutError"


def test_punctuation_records_why_a_run_got_no_answer(monkeypatch):
    seen = []
    monkeypatch.setattr(punctuation, "RESTORE_PUNCTUATION", "1")
    monkeypatch.setattr(punctuation, "RESTORE_PROBLEM", "")
    monkeypatch.setattr(punctuation, "RESTORE_MIN_RUN", 2)

    def ask(prompt, n_words):
        common._set_llm_outcome("fail", "TimeoutError")
        return ""

    monkeypatch.setattr(punctuation, "_ask", ask)
    monkeypatch.setattr(unresolved, "record", lambda stem, stage, reason, **f: seen.append((stage, reason, f)) or True)
    words = [
        {"text": t, "seg": i // 4, "start": i, "end": i + 0.5}
        for i, t in enumerate("so you made it here i was starting to think you got lost".split())
    ]
    segments = [{"start": 0, "end": 1}, {"start": 1, "end": 2}, {"start": 2, "end": 3}]
    punctuation.restore(words, segments, stem="/media/x/ep")
    assert seen and seen[0][:2] == ("punctuation", "llm_empty")
    assert seen[0][2]["llm_outcome"] == "fail:TimeoutError"
