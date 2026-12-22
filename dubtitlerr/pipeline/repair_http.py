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

import contextvars
import http.client
import json
import math
import os
import time
import uuid

from dubtitlerr.core import llm_reply, llm_transport
from dubtitlerr.core.common import REPAIR_DEFAULT_MODEL, openai_endpoint_problem, stop_requested
from dubtitlerr.pipeline import budget, quota_ledger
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


# A rejected request gets no repair and the episode carries on; everything else that fails is outage-like and must never
# silently ship zero repairs. The list is llm_transport's, shared with the chat stages.
_REJECTED_STATUSES = llm_transport.REJECTED_STATUSES


_last_reject = None  # status of the last request-scoped rejection from llm_openai; read via _take_reject()


# A transport failure is NOT an empty reply. Both used to return "", which made a dead
# endpoint indistinguishable from "the model left the line alone" -- so every target on an
# episode landed in llm_empty, `fixed` stayed 0, and the srt was rebuilt from conf.json as
# raw ASR over whatever the last run shipped. A distinct sentinel is the smallest thing that
# lets the caller tell the two apart.
LLM_UNREACHABLE = "\x00unreachable"


_TRANSPORT_RETRIES_TOTAL = 0  # retries made by _post_with_transport_retries over the life of the process


_last_posts = 0  # POSTs made by the last _post_with_transport_retries call


_HttpError = llm_transport.HttpError  # the name tests and the decision client use

# The episode currently being repaired. Repair calls llm(prompt, model) through many test
# doubles with that exact signature, so the episode id travels in a context variable set by
# repair.process() instead of a new keyword argument on every call site.
_active_episode = contextvars.ContextVar("repair_active_episode", default=None)


def set_active_episode(episode_id):
    return _active_episode.set(episode_id)


def reset_active_episode(token):
    _active_episode.reset(token)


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
    """llm_transport.post_json with the repair stage's knobs: REPAIR_TIMEOUT_CONNECT/READ, REPAIR_REQUEST_DEADLINE and
    REPAIR_MIN_INTERVAL_MS pacing. Read at call time so a test (or a settings change) takes effect."""
    return llm_transport.post_json(
        url, body, headers, connect=TIMEOUT_CONNECT, read=TIMEOUT_READ, deadline=_request_deadline(), pace=_pace
    )


def llm_ollama(prompt, model=None):
    """Ollama /api/generate backend (the original/default path — byte-for-byte the same
    request shape and response parsing as before A1's dispatch refactor)."""
    body = llm_transport.ollama_body(prompt, model=model or MODEL, max_tokens=env_int("REPAIR_MAX_TOKENS", 80, lo=1))
    try:
        return llm_reply.subtitle_line(_post_json(OLLAMA, body).get("response", ""))
    except Exception as e:  # noqa: BLE001
        if _client_rejection(e):
            return ""
        log("  llm fail:", e)
        return LLM_UNREACHABLE


def llm_llamacpp(prompt, model):
    """llama.cpp (or a llama-swap proxy) over /v1/chat/completions; see llm_transport.llamacpp_body for why that endpoint
    and why thinking is off. An empty reply is "no repair", never text to embed: with thinking left on the model's
    monologue would otherwise land in a subtitle."""
    # 80 unless REPAIR_MAX_TOKENS is set: one subtitle line, with thinking off, fits easily.
    body = llm_transport.llamacpp_body(prompt, model=model or MODEL, max_tokens=env_int("REPAIR_MAX_TOKENS", 80, lo=1))
    try:
        content, _ = llm_transport.chat_choice(_post_json(LLAMACPP_URL, body))
        return llm_reply.subtitle_line(content)
    except Exception as e:  # noqa: BLE001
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
        except Exception as e:  # classified below, re-raised unchanged when not ours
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


_int_or = llm_transport.int_or


def _endpoint(spec, model, default_extra):
    return llm_transport.endpoint(
        spec, url=OPENAI_URL, model=model or MODEL, key_env=OPENAI_KEY_ENV, max_tokens=OPENAI_MAX_TOKENS, extra=default_extra
    )


def _budget_begin(body, episode_id=None, what="repair"):
    """Reserve a conservative token-cost upper bound for one paid model POST (caps on only).

    ``what`` names the work in the log. Only repair knows its episode, so the per-episode cap applies to repair
    alone: every other call counts towards the day and the month.

    Upper bound: the serialized chat request's UTF-8 bytes + 32 for the chat template as
    the prompt-token ceiling (a byte-level BPE tokenizer emits at most one token per byte),
    and the request's own max_tokens for the completion. Returns an entry to settle/mark
    uncertain, None when no caps are set (default: behaviour unchanged, no ledger) or the
    upper bound is unknown under non-strict mode; raises budget.BudgetHoldError when the
    ledger refuses the dispatch.
    """
    caps = budget.caps_from_env()
    if what != "repair":
        caps = {**caps, "episode": None}
    if not budget.caps_enabled(caps):
        return None
    if episode_id is None and what == "repair":
        episode_id = _active_episode.get()
    price = budget.token_price_from_env()
    serialized = json.dumps(body, ensure_ascii=False, sort_keys=True).encode("utf-8")
    prompt_upper = len(serialized) + 32
    raw_max = body.get("max_tokens") or body.get("max_completion_tokens") or OPENAI_MAX_TOKENS
    try:
        max_out = max(0, int(raw_max))
    except (TypeError, ValueError):
        max_out = int(OPENAI_MAX_TOKENS)
    est = budget.estimate_tokens(prompt_upper, max_out, price)
    upper = est["amount_micro"] if est.get("known") else None
    currency = (price or {}).get("currency") or caps.get("currency") or budget.DEFAULT_CURRENCY
    rid = f"{what.split()[0]}:{uuid.uuid4().hex[:16]}"
    path = budget.ledger_path()
    res = budget.reserve(rid, upper, currency=currency, episode_id=episode_id, caps=caps, path=path)
    if not res.get("ok"):
        if upper is None:
            log_once(f"budget-price:{what}", f"  {what}: held: BUDGET_STRICT needs a price. Set {budget.REPAIR_PRICES}")
        raise budget.BudgetHoldError(res)
    if not res.get("enforced"):
        log_once(f"budget-price:{what}", budget.not_counted(what, budget.REPAIR_PRICES))
        return None
    return (rid, upper, price, path)


def _budget_settle(entry, answer):
    """Settle a successful POST against reported usage, else the reserved bound."""
    if not entry:
        return
    rid, reserved, price, path = entry
    used = reserved
    try:
        usage = answer.get("usage") if isinstance(answer, dict) else None
        if isinstance(usage, dict) and isinstance(price, dict):
            pt, ct = usage.get("prompt_tokens"), usage.get("completion_tokens")
            if isinstance(pt, int) and isinstance(ct, int) and pt >= 0 and ct >= 0:
                est = budget.estimate_tokens(pt, ct, price)
                if est.get("known"):
                    used = est["amount_micro"]
        budget.settle(rid, used, path=path)
    except Exception as e:  # noqa: BLE001 - an accounting failure must not discard a good reply
        log(f"  warning: budget settle failed for {rid}: {type(e).__name__}")


def _budget_failed(entry, exc):
    """Release when nothing could be billed (not sent, or a definitive HTTP answer such as
    4xx/429/5xx); an ambiguous transport failure after sending stays charged as uncertain."""
    if not entry:
        return
    rid, _reserved, _price, path = entry
    try:
        if getattr(exc, "not_sent", False) or isinstance(exc, _HttpError):
            budget.release(rid, reason=f"not_billed:{type(exc).__name__}", path=path)
        else:
            budget.mark_uncertain(rid, reason=type(exc).__name__, path=path)
    except Exception as e:  # noqa: BLE001 - bookkeeping must not mask the transport error
        log(f"  warning: budget update failed for {rid}: {type(e).__name__}")


def _ask_endpoint(prompt, ep, raw=False, episode_id=None):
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
    problem = openai_endpoint_problem(ep["url"])  # the rule every other stage already applies before sending a key
    if problem:
        log(f"  llm fail: the repair endpoint is refused: {problem}")
        return "fail", "refused endpoint"
    body = llm_transport.chat_body(prompt, model=ep["model"], max_tokens=ep["max_tokens"], extra=ep["extra"])
    headers = {"Authorization": f"Bearer {key}", "User-Agent": "DubTitlerr/repair"}
    retries = _openai_retries()
    posts = 0  # POSTs sent for this line, transport retries included: never more than retries + 1
    for attempt in range(retries + 1):
        if attempt and stop_requested():
            return "fail", "soft stop"
        try:
            entry = _budget_begin(body, episode_id=episode_id)
            try:
                try:
                    answer = _post_with_transport_retries(ep["url"], body, headers, retries + 1 - posts)
                except BaseException as exc:
                    _budget_failed(entry, exc)
                    raise
                else:
                    _budget_settle(entry, answer)
            finally:
                posts += _last_posts
                quota_ledger.record_attempt(ep.get("key_env"), _last_posts, model=ep.get("model"))
            quota_ledger.record_success(ep.get("key_env"), model=ep.get("model"))
            content, finish = llm_transport.chat_choice(answer)
            out = llm_reply.strip_reasoning(content) if raw else llm_reply.subtitle_line(content)
            if not out and finish == "length":
                log(
                    "  llm fail: truncated (finish_reason=length): raise REPAIR_MAX_TOKENS"
                    " or disable reasoning via REPAIR_EXTRA_BODY"
                )
                return "fail", "truncated"
            return ("ok", out) if out else ("empty", "")
        except budget.BudgetHoldError:
            raise  # a local budget hold must stop paid dispatch, not fall through to a fallback
        except _HttpError as e:
            if e.status == 429 and not e.retry_after:
                # No Retry-After: the provider is saying the bucket's cap is gone, not "slow down".
                # The hint in the body (when there is one) says when the bucket comes back.
                quota_ledger.mark_exhausted(ep.get("key_env"), model=ep.get("model"), retry_in=getattr(e, "retry_in", None))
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
        except Exception as e:  # noqa: BLE001
            log(f"  llm fail: {type(e).__name__}")
            return "fail", type(e).__name__
    return "fail", "retries exhausted"


def llm_openai(prompt, model, raw=False, episode_id=None):
    """Any OpenAI-compatible chat API (OpenRouter, Kilo, CommandCode, NVIDIA, Cerebras, ...).

    Only choices[0].message.content is read; reasoning_content is ignored on purpose (some
    models put their monologue there and the answer in content). Empty content means "no
    repair". The key is looked up by NAME at call time and only the name is ever logged.
    The explicit User-Agent matters: CommandCode's Cloudflare 403s Python's default one.
    No chat_template_kwargs -- that is llama.cpp-only; use REPAIR_EXTRA_BODY for provider flags.

    REPAIR_FALLBACK_MODELS chains further endpoints: when one returns no usable reply the
    next is tried, so a single free upstream hanging or 5xxing does not cost the episode.
    A client rejection (4xx) moves on too (#445); only when every endpoint rejects is the line left unrepaired.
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
    endpoints = llm_transport.skip_exhausted(
        endpoints, lambda ep: quota_ledger.is_exhausted(ep.get("key_env"), model=ep.get("model")), log
    )
    try:
        kind, text = llm_transport.run_chain(
            prompt, endpoints, lambda p, ep: _ask_endpoint(p, ep, raw=raw, episode_id=episode_id), log
        )
    except budget.BudgetHoldError as e:
        res = e.result
        reason = res.get("reason")
        next_at = res.get("next_eligible")
        log_once(
            f"budget-hold:{reason}",
            f"  BUDGET HOLD: {reason}" + (f" — next eligible {next_at}" if next_at else ""),
        )
        return LLM_UNREACHABLE  # existing outage guard refuses the rewrite; nothing was sent
    if kind == "ok":
        _take_reject()  # an earlier endpoint's rejection was answered by a later one: the line was not rejected (#445)
        return text
    return LLM_UNREACHABLE if kind == "fail" else ""  # denied or empty: a model was reached and had no repair


def llm(prompt, model=None, episode_id=None):
    """Dispatch to the backend configured by REPAIR_BACKEND (ollama|llamacpp|openai, default
    llamacpp). model=None uses the backend's default
    (REPAIR_MODEL); pass it explicitly for the two-pass secondary-model re-check (A3)."""
    if REPAIR_BACKEND == "llamacpp":
        return llm_llamacpp(prompt, model or MODEL)
    if REPAIR_BACKEND == "openai":
        if episode_id is None:
            return llm_openai(prompt, model)  # preserve the 2-arg seam existing test doubles patch
        return llm_openai(prompt, model, episode_id=episode_id)
    return llm_ollama(prompt, model)
