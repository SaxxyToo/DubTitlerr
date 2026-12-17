"""The repair model transport: dispatch, HTTP, retries and deadlines.

One job: get a prompt to a model and a reply back, over the OpenAI-compatible REST API so a
hosted endpoint and a local llama.cpp server stay drop-in replacements. This module owns the
operator knobs that describe a backend (``REPAIR_BACKEND``, the URLs, timeouts, token cap) and
nothing about what to ask -- the prompt is ``repair_prompt``'s, the verdict is the guard chain's.

The shared clock, retry budget and retry sleep are ``repair_runtime``'s, not globals here: the
episode orchestrator sets the budget and reads how much of a call was backoff, so one module
owning that state is what stops a frozen clock from freezing half an episode.

A transport failure is NOT an empty reply. It returns ``LLM_UNREACHABLE`` so the caller can
tell "the model said nothing" from "the model was never asked" -- treat those the same and a
dead host looks like a quiet day.
"""

import http.client
import json
import math
import os
import socket
import threading
import time
import urllib.parse

from dubtitlerr.core.common import REPAIR_DEFAULT_MODEL, stop_requested
from dubtitlerr.pipeline import quota_ledger
from dubtitlerr.pipeline import repair_runtime as rt
from dubtitlerr.pipeline.repair_common import env_int, log, log_once

OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")


# qwen3-4b-instruct, not nanbeige4.2-3b -- flipped 2026-09-01 on a live anchored bake-off
# against real production data (Trigun, MARRIAGETOXIN, Serial Experiments Lain), each
# scored on a real embedded fansub anchor. Four real candidates were compared
# (nanbeige4.2-3b, gemma3n-e2b, phi4-mini, qwen3-4b-instruct, all four on real repair
# targets, not synthetic ones); qwen3-4b-instruct was the only one with zero
# hallucinations, zero severe content drops, and zero verbatim-reference-copy instances --
# nanbeige and gemma3n-e2b both imported the reference verbatim on the same Trigun line
# ("4:30 p.m." -> the reference's "1:30 pm."), and phi4-mini fabricated an entire line
# ("How'd he live?" -> "I'm confused.") on MARRIAGETOXIN. This is a DIFFERENT qwen variant
# from the one the original C1 bake-off rejected (qwen3.5:9b, the 84.1%-verbatim-import
# offender the comment here used to describe) -- not a reversal of that finding, a fresh
# measurement of a model that didn't exist when C1 ran. qwen3-4b-instruct was also the
# 2026-08-31 unanchored verdict-bake-off's exact-match leader (59/90 vs nanbeige's 43/90).
MODEL = os.environ.get("REPAIR_MODEL", REPAIR_DEFAULT_MODEL)


# llamacpp, not ollama. The owner swapped to it on measurement -- it was the stronger
# performer -- and it is what both arms of the quant A/B run on, so the default matches
# what the numbers in the README will have been taken on. It costs a beta user a harder
# install than `ollama pull`; the quickstart carries that, and OLLAMA_URL still works for
# anyone who prefers it.
REPAIR_BACKEND = os.environ.get("REPAIR_BACKEND", "llamacpp")


# Loopback, not a LAN address. The previous default named a host that was DEAD, so the
# documented default could not have worked for anybody -- including the maintainer, who was
# passing this explicitly and had no reason to notice.
LLAMACPP_URL = os.environ.get("REPAIR_LLAMACPP_URL", "http://127.0.0.1:8090/v1/chat/completions")


OPENAI_URL = os.environ.get("REPAIR_OPENAI_URL", "")


OPENAI_KEY_ENV = os.environ.get("REPAIR_OPENAI_KEY_ENV", "")


OPENAI_MAX_TOKENS = env_int("REPAIR_MAX_TOKENS", 1024, lo=1)


TIMEOUT_CONNECT = float(os.environ.get("REPAIR_TIMEOUT_CONNECT", "10"))


TIMEOUT_READ = float(os.environ.get("REPAIR_TIMEOUT_READ", "120"))


# HTTP statuses that are about THIS request (bad payload, unknown model, too large, a content filter),
# not about the backend: the line gets no repair and the episode carries on. Everything else that fails
# (401/403 bad key, 408, 429, 5xx, transport) is outage-like: it must never silently ship zero repairs.
_REJECTED_STATUSES = frozenset({400, 404, 409, 413, 422})


_last_reject = None  # status of the last request-scoped rejection from llm_openai; read via _take_reject()


# A transport failure is NOT an empty reply. Both used to return "", which made a dead
# endpoint indistinguishable from "the model left the line alone" -- so every target on an
# episode landed in llm_empty, `fixed` stayed 0, and the srt was rebuilt from conf.json as
# raw ASR over whatever the last run shipped. A distinct sentinel is the smallest thing that
# lets the caller tell the two apart.
LLM_UNREACHABLE = "\x00unreachable"


_TRANSPORT_RETRIES_TOTAL = 0  # retries made by _post_with_transport_retries over the life of the process


_last_posts = 0  # POSTs made by the last _post_with_transport_retries call


class _HttpError(RuntimeError):
    """HTTP >= 400 from _post_json. Same text as before; ``status`` lets a caller log the code
    alone and ``retry_after`` is the raw Retry-After header (or None) for a caller that retries."""

    def __init__(self, status, message, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _openai_retries():
    """REPAIR_OPENAI_RETRIES (default 2, clamped to 0..5; garbage -> 2 with one warning), read per call."""
    return env_int("REPAIR_OPENAI_RETRIES", 2, lo=0, hi=5)


def _client_rejection(e):
    """True (after recording it) when ``e`` is an HTTP error about this one request: the caller returns ""
    for the line instead of reporting the backend unreachable. Shared by every backend."""
    global _last_reject
    if isinstance(e, _HttpError) and e.status in _REJECTED_STATUSES:
        log(f"  llm fail: HTTP {e.status} (the request was rejected; no repair for this line)")
        _last_reject = e.status
        return True
    return False


def _take_reject():
    global _last_reject
    status, _last_reject = _last_reject, None
    return status


def _retry_wait(retry_after, attempt):
    """Seconds to wait before retry number ``attempt`` (0-based): a finite Retry-After of
    0 or more, capped at 30 s; anything else (absent, nan, inf, negative, an HTTP-date) backs
    off 2 s then 4 s."""
    try:
        wait = float(retry_after)
        if math.isfinite(wait) and wait >= 0:
            return min(wait, 30.0)
    except (TypeError, ValueError):
        # An absent or non-numeric Retry-After falls through to the 2 s/4 s backoff: the header is untrusted input.
        pass
    return 2.0 * 2**attempt


def clean_api_key(raw):
    """The key from an env value, or None when it is unusable. Strips surrounding whitespace
    (a CRLF .env leaves a trailing \\r); anything left that is not printable, space-free ASCII
    is a config error -- http.client would refuse it with an error text that quotes the key."""
    key = (raw or "").strip()
    if not key or any(not 33 <= ord(ch) <= 126 for ch in key):
        return None
    return key


def _parse_extra_body(raw):
    """REPAIR_EXTRA_BODY -> dict, ValueError on bad JSON. Parsed per call by llm_openai, not
    at import: a typo must not take down every importer, and must not silently send requests
    without the provider flag the operator meant."""
    if not raw.strip():
        return {}
    try:
        extra = json.loads(raw)
    except ValueError as e:
        raise ValueError(f"REPAIR_EXTRA_BODY is not valid JSON: {e}") from e
    if not isinstance(extra, dict):
        raise ValueError("REPAIR_EXTRA_BODY must be a JSON object")
    return extra


def _request_deadline():
    """REPAIR_REQUEST_DEADLINE: wall-clock seconds one HTTP request may take in total (default 300, min 10).
    REPAIR_TIMEOUT_READ is per socket read, so a server that trickles a byte every few seconds never trips it."""
    return env_int("REPAIR_REQUEST_DEADLINE", 300, lo=10)


def _min_interval_s():
    """REPAIR_MIN_INTERVAL_MS -> the floor between outbound POSTs, in seconds (0 = off).

    Free tiers meter requests per MINUTE (a Gemini flash-lite free key allows roughly
    fifteen), and the stage otherwise sends the next group the instant the last reply lands.
    A whole-episode run at that pace trips 429s the retry policy can only paper over, and
    five consecutive failures refuse the episode. Pacing is the fix; retries are not.
    """
    try:
        ms = int(os.environ.get("REPAIR_MIN_INTERVAL_MS", "0") or 0)
    except ValueError:
        return 0.0
    return max(0, min(ms, 600_000)) / 1000.0


_last_post_at = 0.0


def _pace():
    """Sleep until ``REPAIR_MIN_INTERVAL_MS`` has passed since the previous POST started."""
    gap = _min_interval_s()
    if gap <= 0:
        return
    global _last_post_at
    wait = _last_post_at + gap - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    _last_post_at = time.monotonic()


def _post_json(url, body, headers=None):
    """POST body (dict) as JSON to url with separate connect (TIMEOUT_CONNECT) and read
    (TIMEOUT_READ) timeouts (V2 A2). stdlib's urllib.request.urlopen only exposes a single
    timeout for the whole call (connect + every read), so we go one layer lower via
    http.client: the connect timeout is set on the connection itself (used for connect()),
    then the read timeout is set on the underlying socket right after connecting.
    ``headers`` are added to the default Content-Type (used by the openai backend)."""
    _pace()  # REPAIR_MIN_INTERVAL_MS: client-side pacing, before the connection is built
    parsed = urllib.parse.urlsplit(url)
    conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
    conn = conn_cls(parsed.hostname, parsed.port, timeout=TIMEOUT_CONNECT)
    deadline = _request_deadline()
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
    request_out = False  # set BEFORE conn.request() starts sending: from then on the server may have the request (and bill it)
    try:
        conn.connect()
        conn.sock.settimeout(TIMEOUT_READ)
        sock.append(conn.sock)
        watchdog.start()
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query
        hdrs = {"Content-Type": "application/json", **(headers or {})}
        payload = json.dumps(body).encode()  # serialised first: a body that cannot be encoded fails before any byte is sent
        request_out = True
        conn.request("POST", path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        if resp.status >= 300:  # http.client never follows redirects; a 3xx body is not a JSON answer
            getheader = getattr(resp, "getheader", None)
            retry_after = getheader("Retry-After") if getheader else None
            raise _HttpError(resp.status, f"HTTP {resp.status}: {data[:200]!r}", retry_after)
        return json.loads(data)
    except Exception as e:
        if expired.is_set():
            raise TimeoutError(f"request deadline of {deadline}s exceeded") from None
        e.not_sent = not request_out  # read by _is_transport_error: only a failure before transmission started may be re-sent
        raise
    finally:
        watchdog.cancel()
        conn.close()


def llm_ollama(prompt, model=None):
    """Ollama /api/generate backend (the original/default path — byte-for-byte the same
    request shape and response parsing as before A1's dispatch refactor)."""
    # think=False keeps qwen3/qwen3.5 from emitting <think> blocks (ignored by qwen2.5)
    body = {"model": model or MODEL, "prompt": prompt, "stream": False, "think": False, "options": {"temperature": 0}}
    try:
        out = _post_json(OLLAMA, body).get("response", "").strip()
        return out.splitlines()[0].strip().strip('"').strip() if out else ""
    except Exception as e:
        if _client_rejection(e):
            return ""
        log("  llm fail:", e)
        return LLM_UNREACHABLE


def llm_llamacpp(prompt, model):
    """llama.cpp backend, via the OpenAI-compatible /v1/chat/completions endpoint.

    This previously posted a RAW prompt to /completion, which applies NO chat template.
    Verified against a live Nanbeige 4.2-3B server, that path returns nothing but newlines
    -- 200 tokens of "\n" -- because a templated instruct model never sees its template.
    It could only ever have worked for a base/completion model, so REPAIR_BACKEND=llamacpp
    was effectively broken for the models anyone would actually use.

    ``chat_template_kwargs.enable_thinking=false`` is required by this fork: with the
    template applied but thinking still on, the model spends its whole budget on
    reasoning_content and returns an empty message (measured empty after 114s at
    max_tokens=512; correct output in 4.3s with thinking off). An empty reply is treated as
    "no repair" -- never as text to embed, which would put the model's monologue in a
    subtitle.

    ``model`` is sent like llm_ollama/llm_openai do. A single-model llama.cpp server
    ignores the value, but a multi-model OpenAI-compatible proxy (llama-swap) routes BY
    model id and answers a model-less request with 404 "no model id could be identified";
    the configured REPAIR_MODEL is what makes that sweep work."""
    body = {
        "model": model or MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": 80,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    try:
        msg = _post_json(LLAMACPP_URL, body)["choices"][0]["message"]
        out = (msg.get("content") or "").strip()
        return out.splitlines()[0].strip().strip('"').strip() if out else ""
    except Exception as e:
        if _client_rejection(e):
            return ""
        log("  llm fail:", e)
        return LLM_UNREACHABLE


def transport_retries_total():
    return _TRANSPORT_RETRIES_TOTAL


def _transport_retries():
    """REPAIR_TRANSPORT_RETRIES (default 2, clamped 0..5; garbage -> 2; 0 = the legacy single attempt), read per call.
    One transient OSError cost a Wano episode a line."""
    return env_int("REPAIR_TRANSPORT_RETRIES", 2, lo=0, hi=5)


def _is_transport_error(e):
    """A failure known to happen BEFORE transmission started: connection refused, DNS, a connect timeout, a reset while
    connecting (``_post_json`` sets ``e.not_sent``). A failure once sending has begun is ambiguous (the server may hold the
    body), and so are a read timeout, RemoteDisconnected and IncompleteRead: a provider is usually still generating (and
    billing) the request, so re-sending would pay twice. Not an HTTP answer (_HttpError), not the request-deadline watchdog,
    not a body that parsed badly."""
    if isinstance(e, _HttpError) or not getattr(e, "not_sent", False):
        return False
    if isinstance(e, TimeoutError) and str(e).startswith("request deadline"):
        return False
    return isinstance(e, (OSError, http.client.HTTPException))


def _post_with_transport_retries(url, body, headers, posts_left=None):
    """_post_json, retried on a transport error (see _is_transport_error) up to REPAIR_TRANSPORT_RETRIES times with a short
    backoff (0.5 s, 1 s, ...), the backoff spent from REPAIR_RETRY_SLEEP_BUDGET like the status retries. ``posts_left`` caps the
    POSTs of this call (llm_openai passes what its REPAIR_OPENAI_RETRIES allowance has left, so the two layers never multiply).
    An HTTP answer (4xx/5xx, including 429) is raised at once: llm_openai's own status retry owns those. The POSTs made are
    left in ``_last_posts`` (also when it raises)."""
    global _TRANSPORT_RETRIES_TOTAL, _last_posts
    tries = _transport_retries()
    if posts_left is not None:
        tries = min(tries, max(0, posts_left - 1))
    _last_posts = 0
    for k in range(tries + 1):
        _last_posts += 1
        try:
            return _post_json(url, body, headers=headers)
        except Exception as e:  # noqa: BLE001 -- classified below, re-raised unchanged when not ours
            wait = 0.5 * 2**k
            if (
                k < tries
                and _is_transport_error(e)
                and not stop_requested()
                and not rt.deadline_passed()
                and (rt.retry_budget_left is None or wait <= rt.retry_budget_left)
            ):
                _TRANSPORT_RETRIES_TOTAL += 1
                log(f"  llm retry {k + 1}/{tries} after {type(e).__name__} (request not sent)")
                rt.retry_sleep(wait)
                continue
            raise


def parse_fallback_specs(raw, var_name="REPAIR_FALLBACK_MODELS"):
    """Parse a fallback chain: a JSON array of endpoint specs, or a comma list of model ids.

    Each array entry is an object:

        {"model": "...", "url": "...", "key_env": "NAME",
         "max_tokens": 1200, "extra_body": {"reasoning": {"enabled": false}}}

    Fields left out inherit the primary endpoint. Parsed per call so a typo cannot break
    imports; a malformed value is logged once (the variable name only, never the content)
    and ignored.

    A bare comma list of model ids is also accepted -- ``model-a:free,model-b:free`` -- each
    inheriting the primary's url, key and flags. A model id never contains a comma, so the
    cheap form is unambiguous; a value that starts with ``[`` is always read as JSON so a
    broken array stays an error instead of turning into a list of junk model ids.
    """
    raw = (raw or "").strip()
    if not raw:
        return []
    specs = None
    if raw.startswith("[") or raw.startswith("{"):
        try:
            specs = json.loads(raw)
        except ValueError:
            log_once(f"fallback-json:{var_name}", f"  llm fail: {var_name} is not valid JSON")
            return []
    else:
        for piece in raw.split(","):
            piece = piece.strip()
            if piece:
                specs = (specs or []) + [{"model": piece}]
    if not isinstance(specs, list):
        log_once(f"fallback-json:{var_name}", f"  llm fail: {var_name} must be a JSON array or a comma list")
        return []
    return [s for s in specs if isinstance(s, dict)]


def _fallback_specs():
    """REPAIR_FALLBACK_MODELS: the repair stage's fallback chain (see parse_fallback_specs).

    Tried in order when the primary call returns no usable reply: transport failure, 5xx,
    429 after retries, or a length-truncated answer.
    """
    return parse_fallback_specs(os.environ.get("REPAIR_FALLBACK_MODELS", ""), "REPAIR_FALLBACK_MODELS")


def parse_key_pool(raw):
    """REPAIR_KEY_POOL: {"providers": [{"model", "url", "key_envs": [...], "max_tokens", "extra_body"}]}.

    Expands to a flat endpoint-spec list: provider order outer, key order inner, so a 429
    advances to the next key of the same model before spending a different model. A
    malformed value is logged once (the variable name only, never the content) and ignored.
    """
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        doc = json.loads(raw)
    except ValueError:
        log_once("key-pool-json", "  llm fail: REPAIR_KEY_POOL is not valid JSON")
        return []
    providers = doc.get("providers") if isinstance(doc, dict) else None
    if not isinstance(providers, list):
        log_once("key-pool-json", '  llm fail: REPAIR_KEY_POOL must be {"providers": [...]}')
        return []
    out = []
    for p in providers:
        if not isinstance(p, dict):
            continue
        key_envs = p.get("key_envs")
        if not isinstance(key_envs, list):
            key_envs = [p["key_env"]] if p.get("key_env") else []
        for k in key_envs:
            if isinstance(k, str) and k.strip():
                spec = dict(p)
                spec.pop("key_envs", None)
                spec.pop("key_env", None)
                spec["key_env"] = k.strip()
                out.append(spec)
    return out


def _pool_specs():
    """REPAIR_KEY_POOL: a pool of (model, url, key_env) endpoints, expanded per call."""
    return parse_key_pool(os.environ.get("REPAIR_KEY_POOL", ""))


def _int_or(value, default):
    """int(value) when it parses, else default: a hand-edited chain value ("max_tokens": "1200")
    must not raise out of the endpoints list."""
    try:
        return int(value or default)
    except (TypeError, ValueError):
        return int(default)


def _endpoint(spec, model, default_extra):
    extra = spec.get("extra_body")
    return {
        "url": spec.get("url") or OPENAI_URL,
        "model": spec.get("model") or (model or MODEL),
        "key_env": spec.get("key_env") or OPENAI_KEY_ENV,
        "max_tokens": _int_or(spec.get("max_tokens"), OPENAI_MAX_TOKENS),
        "extra": extra if isinstance(extra, dict) else default_extra,
    }


def _ask_endpoint(prompt, ep, raw=False):
    """One endpoint, one request. Returns ("ok", text) | ("denied", "") | ("fail", reason).

    ``raw`` keeps the whole reply for the batch path (REPAIR_BATCH_SIZE); the default
    returns only the first line, which is the single-line contract.

    "denied" is a client rejection: the endpoint heard us and refused this line, which is
    today's "no repair for this line" answer and must NOT be retried on another model.
    """
    key_name = ep["key_env"] or "REPAIR_OPENAI_KEY_ENV"
    raw_key = os.environ.get(ep["key_env"], "") if ep["key_env"] else ""
    if not ep["url"] or not raw_key.strip():
        log(f"  llm fail: {ep['url'] or 'no URL'} or key {key_name} is unset")
        return "fail", "not configured"
    key = clean_api_key(raw_key)
    if key is None:
        log(f"  llm fail: key {key_name} contains spaces or control characters (CRLF .env?)")
        return "fail", "bad key"
    body = {
        "temperature": 0,
        "max_tokens": ep["max_tokens"],
        **ep["extra"],
        "model": ep["model"],
        "messages": [{"role": "user", "content": prompt}],
    }
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "DubTitlerr/repair"}
    retries = _openai_retries()
    posts = 0  # POSTs sent for this line, transport retries included: never more than retries + 1
    for attempt in range(retries + 1):
        if attempt and stop_requested():
            return "fail", "soft stop"
        try:
            try:
                answer = _post_with_transport_retries(ep["url"], body, headers, retries + 1 - posts)
            finally:
                posts += _last_posts
                quota_ledger.record_attempt(ep.get("key_env"), _last_posts)
            choice = answer["choices"][0]
            out = (choice["message"].get("content") or "").strip()
            if not out and choice.get("finish_reason") == "length":
                log(
                    "  llm fail: truncated (finish_reason=length): raise REPAIR_MAX_TOKENS"
                    " or disable reasoning via REPAIR_EXTRA_BODY"
                )
                return "fail", "truncated"
            return "ok", out if raw else (out.splitlines()[0].strip().strip('"') if out else "")
        except _HttpError as e:
            if e.status == 429 and not e.retry_after:
                # No Retry-After: the provider is saying the day's cap is gone, not "slow down".
                quota_ledger.mark_exhausted(ep.get("key_env"))
            if _client_rejection(e):
                return "denied", ""
            if (e.status == 429 or e.status >= 500) and attempt < retries and posts < retries + 1:
                if stop_requested() or rt.deadline_passed():
                    log(f"  llm fail: HTTP {e.status} (retry skipped: soft stop or episode deadline)")
                    return "fail", f"HTTP {e.status}"
                wait = _retry_wait(e.retry_after, attempt)
                if rt.retry_budget_left is None or wait <= rt.retry_budget_left:
                    log(f"  llm retry {attempt + 1}/{retries} after HTTP {e.status}")
                    rt.retry_sleep(wait)
                    continue
                log_once("retry-budget", "  llm: retry sleep budget spent for this episode (REPAIR_RETRY_SLEEP_BUDGET)")
            log(f"  llm fail: HTTP {e.status}")
            return "fail", f"HTTP {e.status}"
        except Exception as e:
            log(f"  llm fail: {type(e).__name__}")
            return "fail", type(e).__name__
    return "fail", "retries exhausted"


def llm_openai(prompt, model, raw=False):
    """Any OpenAI-compatible chat API (OpenRouter, Kilo, CommandCode, NVIDIA, Cerebras, ...).

    Only choices[0].message.content is read; reasoning_content is ignored on purpose (some
    models put their monologue there and the answer in content). Empty content means "no
    repair". The key is looked up by NAME at call time and only the name is ever logged.
    The explicit User-Agent matters: CommandCode's Cloudflare 403s Python's default one.
    No chat_template_kwargs -- that is llama.cpp-only; use REPAIR_EXTRA_BODY for provider flags.

    REPAIR_FALLBACK_MODELS chains further endpoints: when one returns no usable reply the
    next is tried, so a single free upstream hanging or 5xxing does not cost the episode.
    A client rejection (4xx) is still an answer for that line and stops the chain.
    """
    global _last_reject
    _last_reject = None
    try:
        extra = _parse_extra_body(os.environ.get("REPAIR_EXTRA_BODY", ""))
    except ValueError:
        log_once("extra-body", "  llm fail: REPAIR_EXTRA_BODY is not a valid JSON object")  # name only, never the content
        return LLM_UNREACHABLE
    endpoints = [
        {
            "url": OPENAI_URL,
            "model": model or MODEL,
            "key_env": OPENAI_KEY_ENV,
            "max_tokens": OPENAI_MAX_TOKENS,
            "extra": extra,
        }
    ]
    endpoints += [_endpoint(spec, model, extra) for spec in _pool_specs()]
    endpoints += [_endpoint(spec, model, extra) for spec in _fallback_specs()]
    alive = [ep for ep in endpoints if not quota_ledger.is_exhausted(ep.get("key_env"))]
    if alive and len(alive) < len(endpoints):
        log(f"  quota: {len(endpoints) - len(alive)} endpoint(s) skipped (key exhausted today)")
        endpoints = alive
    for i, ep in enumerate(endpoints):
        kind, text = _ask_endpoint(prompt, ep, raw=raw)
        if kind == "ok":
            return text
        if kind == "denied":
            return ""
        if i < len(endpoints) - 1:
            log(f"  llm fallback {i + 2}/{len(endpoints)} ({ep['model']}, after {text})")
    return LLM_UNREACHABLE


def llm(prompt, model=None):
    """Dispatch to the backend configured by REPAIR_BACKEND (ollama|llamacpp|openai, default
    llamacpp). model=None uses the backend's default
    (REPAIR_MODEL); pass it explicitly for the two-pass secondary-model re-check (A3)."""
    if REPAIR_BACKEND == "llamacpp":
        return llm_llamacpp(prompt, model or MODEL)
    if REPAIR_BACKEND == "openai":
        return llm_openai(prompt, model)
    return llm_ollama(prompt, model)
