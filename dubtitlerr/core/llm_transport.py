"""The wire under every model call: one HTTP POST, the request bodies, and the fallback-chain loop.

The repair stage (``pipeline/repair_http``) and the chat stages (``common.llm_chat``: glossary
verify and acquire, punctuation restore) each kept a copy of these. They live here once, so a
change to what goes over the wire lands on every stage at the same time.

What still differs between the two callers stays with them: how many times a status is retried,
which HTTP statuses end a chain, and whether an empty reply moves on to the next endpoint. Those
are decisions about a stage, not about the wire.

stdlib only, and nothing from the pipeline: ``common`` imports this at module load.
"""

import http.client
import json
import socket
import threading
import urllib.parse


class HttpError(RuntimeError):
    """HTTP >= 300 from ``post_json``. ``status`` lets a caller log the code alone; ``retry_after`` is the raw
    Retry-After header (or None) for a caller that retries. The message carries at most 200 bytes of the body."""

    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def post_json(url, body, headers=None, *, connect, read, deadline, pace=None):
    """POST ``body`` as JSON and return the decoded reply.

    Connect and read timeouts are separate: urlopen() has one timeout for the connect and every
    read, so a server that accepts and then sends nothing looks like an unreachable host. The read
    timeout is per socket read, so a server that trickles a byte every few seconds would never trip
    it; a watchdog shuts the socket down when ``deadline`` seconds pass and the call raises
    TimeoutError("request deadline ...").

    ``pace`` (if given) runs before the connection is built. http.client never follows redirects,
    so a 3xx is an HttpError like a 4xx: its body is not a JSON answer. An exception raised before
    any byte was sent carries ``not_sent = True``; a caller may only re-send in that case, because
    a provider that has the request is usually still generating (and billing) it.
    """
    if pace is not None:
        pace()
    parsed = urllib.parse.urlsplit(url)
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(parsed.hostname, parsed.port, timeout=connect)
    expired = threading.Event()
    sock = []  # the connected socket; conn.sock is reset to None as soon as a will-close response arrives

    def _expire():  # shuts the socket down under whatever read is blocked on it
        expired.set()
        try:
            sock[0].shutdown(socket.SHUT_RDWR)
        except Exception:
            # The socket may never have connected, or is already shut down; the blocked read still wakes on `expired`.
            pass

    watchdog = threading.Timer(deadline, _expire)
    watchdog.daemon = True
    request_out = False  # set BEFORE conn.request() starts sending: from then on the server may have the request
    try:
        conn.connect()
        conn.sock.settimeout(read)
        sock.append(conn.sock)
        watchdog.start()
        path = (parsed.path or "/") + (("?" + parsed.query) if parsed.query else "")
        hdrs = {"Content-Type": "application/json", **(headers or {})}
        payload = json.dumps(body).encode()  # serialised first: a body that cannot be encoded fails before any byte is sent
        request_out = True
        conn.request("POST", path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        if resp.status >= 300:
            getheader = getattr(resp, "getheader", None)
            retry_after = getheader("Retry-After") if getheader else None
            raise HttpError(resp.status, f"HTTP {resp.status}: {data[:200]!r}", retry_after)
        return json.loads(data)
    except Exception as e:
        if expired.is_set():
            raise TimeoutError(f"request deadline of {deadline}s exceeded") from None
        e.not_sent = not request_out
        raise
    finally:
        watchdog.cancel()
        conn.close()


# -- request bodies -------------------------------------------------------------------------------------------------
# Every request is temperature 0. Thinking is switched off on the two local wires (Ollama's "think" flag, llama.cpp's
# chat_template_kwargs); a hosted provider gets whatever its extra body says, because the flag differs per provider.


def chat_body(prompt, *, model, max_tokens, extra=None):
    """An OpenAI-compatible chat/completions request. ``extra`` (the operator's extra body) may override temperature and
    max_tokens, never the model or the messages."""
    return {
        "temperature": 0,
        "max_tokens": max_tokens,
        **(extra or {}),
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
    }


def llamacpp_body(prompt, *, model, max_tokens):
    """llama.cpp's /v1/chat/completions. Not /completion: that applies no chat template, and a templated instruct model
    answers it with nothing but newlines. ``enable_thinking=false``: with thinking on, the model spends its whole budget on
    reasoning_content and returns an empty message. The model id is sent when there is one, because a multi-model proxy
    (llama-swap) routes by it and 404s a model-less request."""
    body = {
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": max_tokens,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    if model:
        body["model"] = model
    return body


def ollama_body(prompt, *, model):
    """Ollama's /api/generate. ``think: false`` keeps qwen3-class models from emitting reasoning (older models ignore it)."""
    return {"model": model, "prompt": prompt, "stream": False, "think": False, "options": {"temperature": 0}}


def chat_choice(answer):
    """(content, finish_reason) of a chat/completions reply's first choice. A malformed reply raises (KeyError,
    IndexError, TypeError), which every caller already treats as a failed call."""
    choice = answer["choices"][0]
    return choice["message"].get("content"), choice.get("finish_reason")


# -- endpoints and the fallback chain -------------------------------------------------------------------------------


def int_or(value, default):
    """int(value) when it parses, else default: a hand-edited chain value ("max_tokens": "1200") must not raise out of the
    endpoint list."""
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return int(default)


def endpoint(spec, *, url, model, key_env, max_tokens, extra):
    """One chain entry from a fallback or key-pool spec: each field the spec leaves out comes from the primary."""
    spec_extra = spec.get("extra_body")
    return {
        "url": spec.get("url") or url,
        "model": spec.get("model") or model,
        "key_env": spec.get("key_env") or key_env,
        "max_tokens": int_or(spec.get("max_tokens"), max_tokens),
        "extra": spec_extra if isinstance(spec_extra, dict) else extra,
    }


def skip_exhausted(endpoints, is_exhausted, log):
    """The endpoints whose key still has quota today. If every key is spent, all of them: trying beats certain silence."""
    alive = [ep for ep in endpoints if not is_exhausted(ep.get("key_env"))]
    if alive and len(alive) < len(endpoints):
        log(f"  quota: {len(endpoints) - len(alive)} endpoint(s) skipped (key exhausted today)")
        return alive
    return endpoints


# HTTP statuses about THIS request (bad payload, unknown model, too large, a content filter), not about the endpoint. Every
# other failure -- a 401/403 dead key, 408, 429, 5xx, a transport error -- is about the endpoint and moves to the next one.
REJECTED_STATUSES = frozenset({400, 404, 409, 413, 422})


def run_chain(prompt, endpoints, ask_one, log):
    """Ask each endpoint in turn until one answers. ``ask_one(prompt, ep)`` returns ("ok", text), ("denied", ""),
    ("empty", "") or ("fail", reason).

    "ok" and "denied" end the chain: a client rejection is an answer for this prompt, and another model would be asked the
    same rejected thing. "empty" (the model answered with nothing usable) and "fail" move on. With no "ok", the result is
    ("empty", "") if any endpoint answered empty -- a model was reached, so this is not an outage -- else ("fail", the last
    reason)."""
    text, answered_empty = "no endpoint", False
    for i, ep in enumerate(endpoints):
        kind, text = ask_one(prompt, ep)
        if kind in ("ok", "denied"):
            return kind, text
        if kind == "empty":
            answered_empty, text = True, "empty reply"
        if i < len(endpoints) - 1:
            log(f"  llm fallback {i + 2}/{len(endpoints)} ({ep['model']}, after {text})")
    return ("empty", "") if answered_empty else ("fail", text)
