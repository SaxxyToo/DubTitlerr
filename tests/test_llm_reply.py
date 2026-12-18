"""Model replies are cleaned the same way on every path before anything judges them.

A correct answer in a different wrapper must not read as "the model did nothing", and a
wrapper must never ship inside a subtitle. Each shape below is one a real model produces:
a thinking block, the prompt's own "Corrected line:" label echoed back, a chat preamble,
markdown emphasis, a code fence, curly quotes.
"""

import json

import pytest

from dubtitlerr.core import common, llm_reply
from dubtitlerr.glossary import glossary_verify as gv
from dubtitlerr.pipeline import repair_batch, repair_http

ANSWER = "It worked. Now we run."

SHAPES = {
    "plain": ANSWER,
    "straight quotes": f'"{ANSWER}"',
    "curly quotes": f"\u201c{ANSWER}\u201d",
    "prompt label": f"Corrected line: {ANSWER}",
    "prompt label, quoted": f'Corrected line: "{ANSWER}"',
    "think block": f"<think>\nTwo sentences ran together.\n</think>\n\n{ANSWER}",
    "thinking block": f"<thinking>Fix the punctuation.</thinking>\n{ANSWER}",
    "closing tag only": f"Two sentences ran together.\n</think>\n{ANSWER}",
    "chat preamble": f"Sure! Here is the corrected line:\n{ANSWER}",
    "bold": f"**{ANSWER}**",
    "italic underscores": f"_{ANSWER}_",
    "inline code": f"`{ANSWER}`",
    "code fence": f"```\n{ANSWER}\n```",
    "think then label then bold": f"<think>ok</think>\nCorrected line: **{ANSWER}**",
}


@pytest.mark.parametrize("name", sorted(SHAPES))
def test_every_wrapper_comes_off_the_answer(name):
    assert llm_reply.subtitle_line(SHAPES[name]) == ANSWER


@pytest.mark.parametrize(
    "line",
    [
        "- Run! - I'm running!",  # dialogue dashes are subtitle text, not a list bullet
        "...and then he left.",
        "'Cause I said so.",  # a leading apostrophe is not a quote to strip
        "Listen to me: we leave at dawn.",
        "He said *what*?",  # emphasis inside the line is the line's own
        "Answer: the sea.",  # only the prompt's own labels are stripped
    ],
)
def test_real_subtitle_text_is_left_alone(line):
    assert llm_reply.subtitle_line(line) == line


def test_a_reply_that_is_only_reasoning_is_no_answer():
    assert llm_reply.subtitle_line("<think>\nThe line has two sentences and") == ""
    assert llm_reply.subtitle_line("<think>all of it</think>") == ""
    assert llm_reply.subtitle_line("") == ""
    assert llm_reply.subtitle_line(None) == ""
    assert llm_reply.subtitle_line([{"type": "text", "text": ANSWER}]) == ""


def test_a_non_text_reply_never_raises_out_of_llm_chat(monkeypatch):
    monkeypatch.setattr(common, "_post_json", lambda url, body: _reply([{"type": "text", "text": ANSWER}]))
    assert common.llm_chat("P", backend="llamacpp", llamacpp_url="http://127.0.0.1:1") == ""


def test_a_note_after_the_answer_is_dropped():
    assert llm_reply.subtitle_line(f"{ANSWER}\n(Added the missing full stop.)") == ANSWER


def test_strip_reasoning_keeps_multi_line_answers_whole():
    reply = '<think>pick {"a"} or {"b"}</think>\n{"canonical": "Zoro", "confidence": "high", "dub_note": ""}'
    assert llm_reply.strip_reasoning(reply) == '{"canonical": "Zoro", "confidence": "high", "dub_note": ""}'
    two = "first sentence restored.\nsecond sentence restored."
    assert llm_reply.strip_reasoning(f"<think>x</think>\n{two}") == two


# -- every transport uses it ---------------------------------------------------------------


@pytest.fixture
def openai_env(monkeypatch):
    monkeypatch.setattr(repair_http, "OPENAI_URL", "https://api.example.test/v1/chat/completions")
    monkeypatch.setattr(repair_http, "OPENAI_KEY_ENV", "TEST_REPAIR_KEY")
    monkeypatch.setenv("TEST_REPAIR_KEY", "sk-test-0123456789")  # gitleaks:allow -- test fixture, not a real credential
    monkeypatch.setenv("REPAIR_EXTRA_BODY", "")
    monkeypatch.delenv("REPAIR_FALLBACK_MODELS", raising=False)
    monkeypatch.delenv("REPAIR_KEY_POOL", raising=False)
    monkeypatch.delenv("REPAIR_OPENAI_RETRIES", raising=False)
    monkeypatch.delenv("REPAIR_TRANSPORT_RETRIES", raising=False)


def _reply(content, finish="stop"):
    return {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": finish}]}


@pytest.mark.parametrize("name", ["think block", "prompt label", "chat preamble", "bold"])
def test_repair_openai_path(openai_env, monkeypatch, name):
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: _reply(SHAPES[name]))
    assert repair_http.llm_openai("P", None) == ANSWER


@pytest.mark.parametrize("name", ["think block", "prompt label", "chat preamble", "bold"])
def test_repair_ollama_path(monkeypatch, name):
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: {"response": SHAPES[name]})
    assert repair_http.llm_ollama("P") == ANSWER


@pytest.mark.parametrize("name", ["think block", "prompt label", "chat preamble", "bold"])
def test_repair_llamacpp_path(monkeypatch, name):
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: _reply(SHAPES[name]))
    assert repair_http.llm_llamacpp("P", "m") == ANSWER


def test_reasoning_cut_off_by_the_token_cap_is_a_truncation_not_an_answer(openai_env, monkeypatch, capsys):
    """Inline reasoning that hit max_tokens leaves nothing to use; it is reported as truncated (and so
    moves on to the next endpoint in a chain) exactly like an empty reply cut off by the cap."""
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: _reply("<think>\nFirst, the", "length"))
    kind, _ = repair_http._ask_endpoint(
        "P",
        {"url": repair_http.OPENAI_URL, "key_env": "TEST_REPAIR_KEY", "model": "m", "max_tokens": 80, "extra": {}},
    )
    assert kind == "fail"
    assert "truncated" in capsys.readouterr().out


def test_batch_rows_are_cleaned_too():
    reply = '<think>two rows</think>\n```json\n[{"i": 1, "line": "**It worked.**"}, {"i": 2, "line": "\\"Now we run.\\""}]\n```'
    assert repair_batch.parse(reply, 2) == {1: "It worked.", 2: "Now we run."}


@pytest.mark.parametrize("name", ["think block", "prompt label", "chat preamble", "bold"])
def test_chat_stages_openai_path(monkeypatch, name):
    monkeypatch.setenv("TEST_PROVIDER_KEY", "sk-test-0123456789")  # gitleaks:allow -- test fixture, not a real credential
    monkeypatch.setattr(repair_http, "_post_json", lambda url, body, headers=None: _reply(SHAPES[name]))
    out = common.llm_chat(
        "P", backend="openai", openai_url="https://api.example.test/v1/chat/completions",
        openai_key_env="TEST_PROVIDER_KEY", model="m",
    )  # fmt: skip
    assert out == ANSWER


@pytest.mark.parametrize("backend", ["ollama", "llamacpp"])
def test_chat_stages_local_paths(monkeypatch, backend):
    raw = SHAPES["think block"]
    fake = (lambda url, body: {"response": raw}) if backend == "ollama" else (lambda url, body: _reply(raw))
    monkeypatch.setattr(common, "_post_json", fake)
    assert common.llm_chat("P", backend=backend, ollama_url="http://127.0.0.1:1", llamacpp_url="http://127.0.0.1:1") == ANSWER


def test_adjudication_survives_braces_inside_reasoning(monkeypatch):
    """The adjudication parser grabs the outermost {...}; a brace in the reasoning used to widen that
    span into something that is not JSON, and a correct verdict was journalled as unavailable."""
    verdict = {"canonical": "Roronoa Zoro", "confidence": "high", "dub_note": ""}
    raw = f'<think>options are {{"Zoro"}} or {{"Zolo"}}</think>\n{json.dumps(verdict)}'
    monkeypatch.setattr(common, "_post_json", lambda url, body: _reply(raw))
    out = common.llm_chat("P", backend="llamacpp", llamacpp_url="http://127.0.0.1:1", first_line=False, max_tokens=200)
    parsed, decoded = gv.parse_adjudication_checked(out)
    assert decoded and parsed["canonical"] == "Roronoa Zoro"
