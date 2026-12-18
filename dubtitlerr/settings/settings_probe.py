"""Probe a saved Connection: does its model think, can that be switched off, does JSON mode work, does it keep to one line.

At most ``MAX_REQUESTS`` tiny requests, every prompt synthetic. ``run`` takes the sender as an argument, so the logic is
testable without a network and the settings API decides how a request leaves (pinned address, key in the header only).

The result is a profile the export applies: the "thinking off" fields that worked go into the Connection's request body
underneath the operator's own extra body, so an operator who set one keeps it. A profile names a flag from
``settings_connections.THINKING_OFF``; it never carries free-form JSON.
"""

import json

from dubtitlerr.core import llm_reply, llm_transport
from dubtitlerr.settings import settings_connections as conns

MAX_REQUESTS = 7
PING = "Reply with the single word OK and nothing else."
JSON_PING = 'Reply with exactly this JSON object and nothing else: {"ok": true}'
CONTRACT_LINE = "it worked Now we run"  # synthetic: two sentences run together, the prompt's own worked example
PING_TOKENS = 64
CONTRACT_TOKENS = 256

THINKING_STATES = ("not_needed", "off", "cannot_disable", "on_despite_flag")
CONTRACT_STATES = ("ok", "wrapped", "failed")


def _message(kind, payload):
    """(content, finish_reason, reasoning seen) from one reply, or None when the reply has no usable shape."""
    try:
        if kind == "ollama":
            content = payload.get("response")
            return content, payload.get("done_reason"), bool(payload.get("thinking"))
        content, finish = llm_transport.chat_choice(payload)
        msg = payload["choices"][0]["message"]
    except (KeyError, IndexError, TypeError, AttributeError):
        return None
    usage = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    details = usage.get("completion_tokens_details") if isinstance(usage.get("completion_tokens_details"), dict) else {}
    reasoning_tokens = details.get("reasoning_tokens")
    reasoning = bool(msg.get("reasoning_content") or msg.get("reasoning")) or (
        isinstance(reasoning_tokens, int) and reasoning_tokens > 0
    )
    return content, finish, reasoning


def _thinks(kind, payload):
    """True when the reply shows reasoning: a reasoning field or reasoning tokens, a <think> block, or nothing but a cut-off."""
    got = _message(kind, payload)
    if got is None:
        return False
    content, finish, reasoning = got
    text = content if isinstance(content, str) else ""
    return reasoning or "<think" in text.lower() or (not llm_reply.strip_reasoning(text) and finish == "length")


def _answers(kind, payload):
    """True when the reply carries an answer once reasoning and wrappers are removed."""
    got = _message(kind, payload)
    return got is not None and bool(llm_reply.subtitle_line(got[0]))


def _body(kind, model, prompt, max_tokens, extra):
    if kind == "llamacpp":
        return llm_transport.llamacpp_body(prompt, model=model, max_tokens=max_tokens)
    if kind == "ollama":
        return llm_transport.ollama_body(prompt, model=model)
    return llm_transport.chat_body(prompt, model=model, max_tokens=max_tokens, extra=extra)


def _contract(kind, payload):
    """How the model kept to the one-line repair contract on a synthetic line: through the real prompt, cleanup and gate."""
    from dubtitlerr.glossary import glossary  # at call time: the gate pulls in the pipeline
    from dubtitlerr.pipeline.guards.chain import accept_repair

    got = _message(kind, payload) if payload is not None else None
    raw = got[0] if got and isinstance(got[0], str) else ""
    line = llm_reply.subtitle_line(raw)
    if not line or line == CONTRACT_LINE or not accept_repair(CONTRACT_LINE, line, "", 3.0, glossary.load("")):
        return "failed"
    return "ok" if line == raw.strip() else "wrapped"


def contract_prompt():
    from dubtitlerr.glossary import glossary
    from dubtitlerr.pipeline.repair_prompt import build_prompt

    return build_prompt(CONTRACT_LINE, "", glossary.load(""))


def run(kind, model, extra, post):
    """Probe one endpoint. ``post(body) -> (status, payload | None, error)``: status 0 for a request that never got an
    answer. ``extra`` is the operator's own extra body; the flags under test go underneath it, as the export sends them.

    Returns {"ok", "error", "requests", "thinking", "flag", "json_mode", "contract"}. ``ok`` is False only when the
    plain request itself failed; the other fields are then None."""
    extra = dict(extra or {})
    sent = 0

    def ask(prompt, max_tokens, more=None):
        nonlocal sent
        sent += 1
        return post(_body(kind, model, prompt, max_tokens, {**(more or {}), **extra}))

    status, payload, error = ask(PING, PING_TOKENS)
    if status != 200 or payload is None:
        return {"ok": False, "error": error or f"HTTP {status}", "requests": sent,
                "thinking": None, "flag": None, "json_mode": None, "contract": None}  # fmt: skip

    flag, flag_body = None, {}
    if not _thinks(kind, payload):
        thinking = "not_needed"
    elif kind != "openai":
        thinking = "on_despite_flag"  # llama.cpp and Ollama already send their own off switch
    else:
        thinking = "cannot_disable"
        for name, fields in conns.THINKING_OFF.items():
            if sent >= MAX_REQUESTS - 2:
                break
            status, payload, _ = ask(PING, PING_TOKENS, fields)
            if status == 200 and payload is not None and not _thinks(kind, payload) and _answers(kind, payload):
                thinking, flag, flag_body = "off", name, fields
                break

    json_mode = None
    if kind == "openai" and sent < MAX_REQUESTS - 1:
        status, payload, _ = ask(JSON_PING, PING_TOKENS, {**flag_body, "response_format": {"type": "json_object"}})
        json_mode = False
        got = _message(kind, payload) if status == 200 and payload is not None else None
        if got and isinstance(got[0], str):
            try:
                json_mode = json.loads(llm_reply.strip_reasoning(got[0])) == {"ok": True}
            except ValueError:
                json_mode = False

    status, payload, _ = ask(contract_prompt(), CONTRACT_TOKENS, flag_body)
    contract = _contract(kind, payload if status == 200 else None)
    return {"ok": True, "error": "", "requests": sent, "thinking": thinking, "flag": flag, "json_mode": json_mode,
            "contract": contract}  # fmt: skip
