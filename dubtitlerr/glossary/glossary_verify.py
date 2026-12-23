#!/usr/bin/env python3
"""Glossary wiki-verifier — make any glossary's proper-noun spellings as accurate as the
hand-tuned One Pace one, automatically.

Hybrid approach: fetch the show's wiki main-namespace page index (Fandom MediaWiki API),
pre-match each glossary term to the top-K similar titles (deterministic), then a local LLM
(qwen3:8b) picks the canonical entity and prefers the DUB spelling. High-confidence matches
are applied to the glossary; low-confidence / no-match terms are kept and flagged for review.
Incremental (a ``verified`` set skips re-checks) and cached (page index per show). Resilient:
any wiki/LLM failure is a no-op, never stalls the pipeline.

What adjudicates is VERIFY_BACKEND (llamacpp | ollama | openai | decision; see the comment above resolve_backend): the local
qwen3:8b by default, a hosted OpenAI-compatible text model, or a decision model through glossary_decision. The hosted two are
opt-in; a misconfigured or unresolvable backend refuses the run (`note: refused: ...`) instead of marking terms "no match".

Reusable module + CLI — called by the mining hook in gen_loop, a standalone command, and
future community-repo front-ends. Source of truth = wiki/publisher (dub-preferred).
Built with help of Claude (Anthropic).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import difflib
import ipaddress
import json
import os
import re
import socket
import sys
import time
import urllib.parse
import urllib.request

from dubtitlerr.core import adjudication_journal, common
from dubtitlerr.core.common import llm_chat, stop_requested, wait_while_paused


def log(*a):
    print(*a, flush=True)


def _glossary():
    from dubtitlerr.glossary import glossary  # at call time, as elsewhere in this module

    return glossary


TOPK = 6  # candidate titles per term handed to the LLM
CAND_CUTOFF = 0.62  # min similarity for a candidate (0.5 let junk like blarghxyzqq->Largo in)
VERIFY_MODEL = os.environ.get("VERIFY_MODEL", "qwen3:8b")
OLLAMA = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/generate")
# VERIFY_BACKEND (llamacpp|ollama|openai|decision) picks what adjudicates, for verify AND acquire's LLM calls:
#   llamacpp / ollama  the local server (the default; VERIFY_LLAMACPP_URL / OLLAMA_URL, VERIFY_MODEL for ollama);
#   openai             a hosted OpenAI-compatible text model: VERIFY_OPENAI_URL, VERIFY_OPENAI_KEY_ENV (the NAME of the env
#                      var holding the key), VERIFY_MODEL (required), VERIFY_OPENAI_EXTRA_BODY (optional JSON object);
#   decision           a decision model through decision_client (see glossary_decision for its VERIFY_DECISION_* variables).
# Unset, it follows REPAIR_BACKEND so the whole pipeline can sit on one local model on a shared 8 GB GPU, but ONLY for the two
# legacy values: REPAIR_BACKEND=openai describes repair's chat-completions client, and inheriting it here used to send glossary
# prompts in Ollama's request shape. Any other REPAIR_BACKEND with VERIFY_BACKEND unset is refused (resolve_backend).
LEGACY_BACKENDS = common.LEGACY_BACKENDS
VERIFY_BACKENDS = (*LEGACY_BACKENDS, "openai", "decision")


def resolve_backend(env=None):
    """(backend, problem): the glossary stages' backend from the environment, or ("", why it is refused).

    VERIFY_BACKEND, when set and non-empty, must be one of VERIFY_BACKENDS. Unset, REPAIR_BACKEND is inherited only when it
    is llamacpp or ollama (unset too: ollama, the long-standing default); anything else must be answered explicitly."""
    env = os.environ if env is None else env
    explicit = (env.get("VERIFY_BACKEND") or "").strip()
    if explicit:
        if explicit in VERIFY_BACKENDS:
            return explicit, ""
        return "", f"VERIFY_BACKEND={explicit!r} is not one of {', '.join(VERIFY_BACKENDS)}"
    return common.inherit_repair_backend(
        env.get("REPAIR_BACKEND"), "the glossary stages", f"set VERIFY_BACKEND to one of {', '.join(VERIFY_BACKENDS)}"
    )


VERIFY_BACKEND, BACKEND_PROBLEM = resolve_backend()
VERIFY_LLAMACPP_URL = os.environ.get(
    "VERIFY_LLAMACPP_URL", os.environ.get("REPAIR_LLAMACPP_URL", "http://127.0.0.1:8080/v1/chat/completions")
)
# Adjudication returns a JSON object, not a subtitle line: it needs a real token budget and
# must not be truncated to its first line.
VERIFY_MAX_TOKENS = int(os.environ.get("VERIFY_MAX_TOKENS", "512"))
CACHE_DIR = os.environ.get("WIKI_CACHE_DIR", "/config/wiki_cache")
HTTP_TIMEOUT = int(os.environ.get("WIKI_HTTP_TIMEOUT", "20"))
WIKI_TTL = int(os.environ.get("WIKI_CACHE_TTL", str(30 * 24 * 3600)))  # refresh index monthly
VERIFY_WORKERS = int(os.environ.get("VERIFY_WORKERS", "4"))  # V2 C2: concurrent adjudicate() calls


class BackendConfigError(RuntimeError):
    """The glossary stages' backend is unresolved or misconfigured: nothing may be adjudicated (see backend_problem)."""


def backend_problem(backend=None):
    """Why a glossary stage must not run on ``backend`` (default: VERIFY_BACKEND), or "" when it is usable. Checked once before
    any work by verify() and acquire(), so a misconfiguration refuses the run instead of turning every term into a "no match".
    The env vars of the openai backend are read here, at call time, and only their NAMES appear in the message."""
    if backend is None:
        if VERIFY_BACKEND not in VERIFY_BACKENDS:
            return BACKEND_PROBLEM or f"VERIFY_BACKEND={VERIFY_BACKEND!r} is not one of {', '.join(VERIFY_BACKENDS)}"
        backend = VERIFY_BACKEND
    if backend == "decision":
        from dubtitlerr.glossary import glossary_decision

        why = glossary_decision.problem()
        if why:
            return why
        if glossary_decision.settings().fallback == "local":
            local = os.environ.get("VERIFY_DECISION_LOCAL_BACKEND", "").strip()
            if local and local not in LEGACY_BACKENDS:
                return f"VERIFY_DECISION_LOCAL_BACKEND must be one of {', '.join(LEGACY_BACKENDS)}"
    if backend == "openai":
        from dubtitlerr.pipeline import repair

        url = os.environ.get("VERIFY_OPENAI_URL", "").strip()
        key_env = os.environ.get("VERIFY_OPENAI_KEY_ENV", "").strip()
        if not url:
            return "VERIFY_BACKEND=openai needs VERIFY_OPENAI_URL"
        why = common.openai_endpoint_problem(url)
        if why:
            return f"VERIFY_OPENAI_URL is refused: {why}"
        if not key_env:
            return "VERIFY_BACKEND=openai needs VERIFY_OPENAI_KEY_ENV (the NAME of the env var holding the key)"
        if not os.environ.get(key_env, "").strip():
            return f"the env var {key_env} named by VERIFY_OPENAI_KEY_ENV is not set"
        if repair.clean_api_key(os.environ[key_env]) is None:
            return f"the key in env var {key_env} contains spaces or control characters"
        if not os.environ.get("VERIFY_MODEL", "").strip():
            return "VERIFY_BACKEND=openai needs VERIFY_MODEL (the default belongs to the local Ollama)"
        try:
            repair._parse_extra_body(os.environ.get("VERIFY_OPENAI_EXTRA_BODY", ""))
        except ValueError:
            return "VERIFY_OPENAI_EXTRA_BODY is not a valid JSON object"
    return ""


def local_backend():
    """The local backend the decision backend falls back to (VERIFY_DECISION_FALLBACK=local): VERIFY_DECISION_LOCAL_BACKEND,
    else REPAIR_BACKEND when it is llamacpp or ollama, else ollama."""
    chosen = os.environ.get("VERIFY_DECISION_LOCAL_BACKEND", "").strip()
    if chosen in LEGACY_BACKENDS:
        return chosen
    inherited = os.environ.get("REPAIR_BACKEND", "").strip()
    return inherited if inherited in LEGACY_BACKENDS else "ollama"


def acquire_backend():
    """The backend acquire's LLM calls (tier B's term pick, tier C's pair merge) use. ACQUIRE_BACKEND, when set, wins
    (llamacpp, ollama, openai or decision). Unset, acquire follows VERIFY_BACKEND, except that VERIFY_BACKEND=decision means the
    LOCAL backend (local_backend(), as the decision fallback resolves it): on the blind acquire pairs the decision model scored
    47% against the local model's 72%, so acquire opts in to it explicitly. Read per call."""
    explicit = (os.environ.get("ACQUIRE_BACKEND") or "").strip()
    if explicit:
        return explicit
    return local_backend() if VERIFY_BACKEND == "decision" else VERIFY_BACKEND


def acquire_problem():
    """Why acquire must not run, or "" : an unknown ACQUIRE_BACKEND, else the same refusal rules verify applies to the backend
    acquire would use (a hosted choice needs its URL, key and model). A broken VERIFY_BACKEND does not refuse an acquire that does
    not use it."""
    explicit = (os.environ.get("ACQUIRE_BACKEND") or "").strip()
    if explicit and explicit not in VERIFY_BACKENDS:
        return f"ACQUIRE_BACKEND={explicit!r} is not one of {', '.join(VERIFY_BACKENDS)}"
    chosen = acquire_backend()
    if chosen == VERIFY_BACKEND:
        return backend_problem()  # no split from verify: exactly verify's own check
    return backend_problem(chosen)


def announce(stage, backend=None):
    """At the start of a run on a hosted backend (openai, decision), say which fields go to which host. Local backends say
    nothing: nothing leaves the machine."""
    backend = backend or VERIFY_BACKEND
    if backend == "decision":
        from dubtitlerr.glossary import glossary_decision

        glossary_decision.announce(stage)
    elif backend == "openai":
        host = urllib.parse.urlsplit(os.environ.get("VERIFY_OPENAI_URL", "")).hostname
        what = (
            "the show name, both spellings of each pair and up to a few transcript lines quoting each"
            if stage == "acquire"
            else "the show name, the term and its candidate wiki page titles"
        )
        log(
            f"glossary {stage}: sending {what} to {host} (model {os.environ.get('VERIFY_MODEL', '')}); "
            "nothing else leaves the machine"
        )


def begin_run(stage, backend=None):
    """Start of a verify / acquire run on ``backend`` (default VERIFY_BACKEND): announce a hosted backend and zero the decision
    counters."""
    backend = backend or VERIFY_BACKEND
    if backend in ("openai", "decision"):
        announce(stage, backend)
    if backend == "decision":
        from dubtitlerr.glossary import glossary_decision

        glossary_decision.reset()


def end_run(rep, backend=None):
    """End of a run: on the decision backend print the one summary line and add the counters to the report as `decision`.
    Any other backend: the report is returned untouched and nothing is printed."""
    if (backend or VERIFY_BACKEND) == "decision":
        from dubtitlerr.glossary import glossary_decision

        log(glossary_decision.summary_line())
        rep = {**rep, "decision": glossary_decision.counters()}
    return rep


def worker_count():
    """Concurrent adjudications in verify(): VERIFY_WORKERS for the local backends (as always); VERIFY_DECISION_WORKERS
    (default 1) for the decision backend, whose provider meters requests and rate-limits per key."""
    if VERIFY_BACKEND == "decision":
        from dubtitlerr.glossary import glossary_decision

        return glossary_decision.settings().workers
    return VERIFY_WORKERS


def llm_settings(backend=None):
    """The keyword arguments adjudication passes to common.llm_chat for ``backend`` (default: the configured one). For a legacy
    backend they are exactly the six the stages have always passed; the openai backend adds its three."""
    backend = backend or VERIFY_BACKEND
    kw = {
        "backend": backend,
        "ollama_url": OLLAMA,
        "llamacpp_url": VERIFY_LLAMACPP_URL,
        "model": VERIFY_MODEL,
        "max_tokens": VERIFY_MAX_TOKENS,
        "first_line": False,
    }
    if backend == "openai":
        kw.update(
            model=os.environ.get("VERIFY_MODEL", "").strip(),
            openai_url=os.environ.get("VERIFY_OPENAI_URL", "").strip(),
            openai_key_env=os.environ.get("VERIFY_OPENAI_KEY_ENV", "").strip(),
            openai_extra_body=os.environ.get("VERIFY_OPENAI_EXTRA_BODY", ""),
            openai_fallback=(
                os.environ.get("VERIFY_FALLBACK_MODELS", "").strip() or os.environ.get("LLM_FALLBACK_MODELS", "").strip() or None
            ),
        )
    return kw


def candidates(term: str, titles: list[str], k: int = TOPK) -> list[str]:
    """Top-k wiki titles most similar to `term` (>= CAND_CUTOFF). Pure/deterministic."""
    lower_map: dict[str, str] = {}
    for t in titles:
        lower_map.setdefault(t.lower(), t)
    hits = difflib.get_close_matches(term.lower(), list(lower_map), n=k, cutoff=CAND_CUTOFF)
    return [lower_map[h] for h in hits]


def pending_terms(gloss: dict) -> list[str]:
    """Names + phrases not yet in `verified` (incremental: skip already-verified terms)."""
    verified = set(gloss.get("verified", []))
    seen, out = set(), []
    for t in list(gloss.get("names", [])) + list(gloss.get("phrases", [])):
        if t not in verified and t not in seen:
            seen.add(t)
            out.append(t)
    return out


def build_adjudication_prompt(term: str, cands: list[str], show: str) -> str:
    """Prompt asking the LLM to pick the canonical (dub-preferred) spelling among candidates."""
    cl = "\n".join(f"- {c}" for c in cands) or "- (none)"
    return (
        f"You verify the canonical spelling of a proper noun from the anime/manga {show}.\n"
        f'Term as transcribed/mined: "{term}"\n'
        f"Candidate official wiki page titles:\n{cl}\n\n"
        "Pick the ONE candidate that is the SAME entity as the term and give its canonical "
        "spelling. If the English DUB spells it differently from the wiki/manga, PREFER the dub "
        "spelling and say so in dub_note.\n"
        "Use confidence 'high' ONLY when you are certain a candidate is the same named entity as "
        "the term (a clear misspelling/variant of it). If the term is garbled beyond recognition, "
        "or no candidate is clearly the same entity, return confidence 'none' and empty canonical. "
        "Do NOT guess.\n"
        'Reply ONLY as JSON: {"canonical": "<spelling or empty>", '
        '"confidence": "high|low|none", "dub_note": "<short or empty>"}'
    )


def parse_adjudication_checked(text: str) -> tuple[dict, bool]:
    """(adjudication, decoded): the parsed reply, and whether a JSON object could actually be found AND decoded in it.

    When ``decoded`` is False (no braces, or braces around something that is not JSON) the adjudication is the plain no-match it
    always was, so a run behaves as before; the flag lets the caller keep it out of the journal as "unavailable".

    The decoded ``canonical`` and ``confidence`` are passed through with their JSON types: a list or number there is malformed
    data, and clean_adjudication (which every consumer runs, and which counts the repair) turns it into a no-match. Coercing it
    with str() here used to hand clean_adjudication a plausible-looking string such as "['Zoro', 'Bogus']"."""
    none = {"canonical": "", "confidence": "none", "dub_note": ""}
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return none, False
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return none, False
    conf = d.get("confidence", "none")
    if isinstance(conf, str):
        conf = conf.lower()
        if conf not in ("high", "low", "none"):
            conf = "low"
    return {"canonical": d.get("canonical", "") or "", "confidence": conf, "dub_note": str(d.get("dub_note", "") or "")}, True


# ---- the journal (adjudication_journal.py): what an answer depended on, and the call that remembers it
# -----------------------------

# Bump on a DELIBERATE change to what a stored answer would mean; the digest of the rendered templates below also
# changes by itself
# when a prompt is edited, so an edit cannot be forgotten.
PROMPT_VERSION = "1"


def prompt_version(kind: str) -> str:
    """PROMPT_VERSION plus a digest of the prompt template for ``kind`` ('pick' here; acquire adds 'pair')."""
    if kind == "pair":
        from dubtitlerr.glossary import glossary_acquire

        sample = glossary_acquire.build_merge_prompt("VARIANT", "CANONICAL", ["CTX-V"], ["CTX-C"], "SHOW")
    else:
        sample = build_adjudication_prompt("TERM", ["CAND"], "SHOW")
    return f"{PROMPT_VERSION}:{adjudication_journal.digest(sample)[:8]}"


def backend_identity(backend: str | None, kind: str) -> dict:
    """The part of an answer's provenance that names WHO answered: backend, model and (for the decision model) its threshold."""
    b = backend or VERIFY_BACKEND
    ident: dict = {"backend": b}
    if b == "decision":
        from dubtitlerr.glossary import glossary_decision

        s = glossary_decision.settings()
        ident.update(
            model=s.model,
            tau=s.acquire_tau if kind == "pair" else s.tau,
            client=glossary_decision.DECISION_CLIENT_VERSION,  # bumped whenever its prompts or scoring change
            url=adjudication_journal.digest(s.url or s.provider),
        )
    else:
        kw = llm_settings(b)
        ident["model"] = kw.get("model", "")
        # WHICH server answered: llama.cpp ignores the model name (one GGUF is loaded), so the URL is what names it. Hashed with
        # the rest; never a key. max_tokens is deliberately not keyed (an operational dial: a truncated reply is "unavailable").
        url = kw.get("openai_url") if b == "openai" else kw.get("llamacpp_url") if b == "llamacpp" else kw.get("ollama_url")
        ident["url"] = adjudication_journal.digest(url or "")
        if b == "openai":
            ident["extra_body"] = adjudication_journal.digest(kw.get("openai_extra_body") or "")
    return ident


def open_verify_journal(show: str, read: bool = True):
    """The verify stage's journal for ``show`` (under WIKI_CACHE_DIR). ``read=False`` (--force) never
    serves a stored answer but still writes the fresh ones."""
    name = re.sub(r"[^A-Za-z0-9]+", "_", show) + ".verify.journal.jsonl"
    return adjudication_journal.Journal(os.path.join(CACHE_DIR, name), "verify", read=read)


def adjudicate_journaled(term: str, cands: list[str], show: str, journal, backend: str | None = None) -> dict | None:
    """adjudicate(), but a completed answer is read from / written to ``journal`` (None = no journal). A term with no
    candidates is
    never asked, so never journaled. The call is made exactly as before (``backend`` only when it differs from VERIFY_BACKEND)."""

    def ask():
        if backend in (None, VERIFY_BACKEND):
            return adjudicate(term, cands, show)
        return adjudicate(term, cands, show, backend=backend)

    if journal is None or not cands:
        return ask()
    key = adjudication_journal.pick_key(term)
    prov = {
        "stage": "pick",
        "show": show,
        "term": term,
        "cands": adjudication_journal.digest(cands),
        "prompt": prompt_version("pick"),
        **backend_identity(backend, "pick"),
    }
    hit = journal.lookup(key, prov)
    if hit is not None:
        return hit
    adj = ask()
    journal.record(key, prov, adj)  # refuses None, "unavailable" and a local fallback's answer
    return adj


def adjudicate(term: str, cands: list[str], show: str, backend: str | None = None) -> dict | None:
    """LLM pick -> {'canonical': str, 'confidence': 'high'|'low'|'none', 'dub_note': str}. ``backend`` defaults to VERIFY_BACKEND;
    acquire passes acquire_backend().

    Raises BackendConfigError when the backend is unusable. Only the decision backend with
    VERIFY_DECISION_FALLBACK=none can return None: the call failed and the term must stay pending, not become a "no match"."""
    if not cands:
        return {"canonical": "", "confidence": "none", "dub_note": ""}
    problem = backend_problem() if backend in (None, VERIFY_BACKEND) else backend_problem(backend)
    if problem:
        raise BackendConfigError(problem)
    backend = backend or VERIFY_BACKEND
    if backend == "decision":
        from dubtitlerr.glossary import glossary_decision

        # The local fallback's answer is marked: it must never be remembered as if the decision model had given it.
        return glossary_decision.adjudicate_verify(
            term, cands, show, local=lambda: {**_adjudicate_llm(term, cands, show, local_backend()), "fallback": True}
        )  # None = left pending (a failed call with VERIFY_DECISION_FALLBACK=none)
    return _adjudicate_llm(term, cands, show, backend)


def _adjudicate_llm(term: str, cands: list[str], show: str, backend: str) -> dict:
    out = llm_chat(build_adjudication_prompt(term, cands, show), **llm_settings(backend))
    # "unavailable" = no real answer (the backend returned nothing, or nothing a JSON object could be found in). It
    # still reads as a
    # no-match to apply_results, exactly as before; the flag only keeps it out of the journal so it stays retryable.
    if not out:
        return {"canonical": "", "confidence": "none", "dub_note": "", "unavailable": True}
    parsed, decoded = parse_adjudication_checked(out)
    if not decoded:  # nothing a JSON object could be decoded from: retryable, never journaled (still a no-match for this run)
        parsed["unavailable"] = True
    return parsed


def _shape_list(names: list, phrases: list, term: str) -> list:
    """Which list a term belongs in BY SHAPE. `names` feeds glossary.correct()'s per-token
    tiers (`_TOKEN_RE` matches one token), so a multi-word string there can never match; the
    multi-word path is `phrases`, which feeds repair's term list."""
    return phrases if " " in term.strip() else names


def _whole_word(term: str, canon: str) -> bool:
    """The term's words occur in the canonical as a contiguous, whole-word run (token-wise, casefolded)."""
    if len(re.findall(r"[^\W\d_]", term)) < 2:
        return False  # a one-letter or letterless term ('D', '3') is a whole word of almost any title
    t, c = re.findall(r"\w+", term.casefold()), re.findall(r"\w+", canon.casefold())
    return bool(t) and any(c[i : i + len(t)] == t for i in range(len(c) - len(t) + 1))


def auto_writes(term: str, canon: str) -> bool:
    """Whether a high-confidence ``canon`` for ``term`` is WRITTEN (True) or flagged for review (False).

    The canonical must be an expansion of the term (glossary_acquire.is_expansion, a substring rule that alone would also
    write near-respellings: 'Usop' -> 'Usopp', 'Burn' -> 'Coburn') and contain it as a whole word (token-wise, casefolded),
    which is how the bake-off's expansion gold is defined. Anything else is flagged 'respelling-needs-review'. A term with
    fewer than two letters ('D', '3', 'G-5') never passes: it is flagged for review, never lost (the term itself stays in
    the glossary and the reviewer can accept the write). 'Dr. K' has three letters and is not held back."""
    # Imported at call time, NOT at module scope: glossary_acquire imports this module (a hard cycle otherwise).
    from dubtitlerr.glossary.glossary_acquire import is_expansion

    if not is_expansion(term, canon):
        return False
    return _whole_word(term, canon)


_gate_noop_logged = False


def write_decision(term: str, canon: str) -> str:
    """'write', 'respelling' or 'common-word'. ONE place for apply_results and the report's counts.

    Check order:
      1. Not an expansion (is_expansion / whole-word guard) -> 'respelling'.
      2. The term is a single token AND the word list spells it
         in LOWERCASE
         (glossary.is_ordinary_word: 'castle', 'government' yes; 'Hancock', 'Rayleigh', which wamerican spells capitalised,
         no) -> 'common-word', flagged for review, nothing deleted (a reviewer's 'y' in glossary_acquire --review writes it).
      3. Otherwise -> 'write'."""
    if not auto_writes(term, canon):
        return "respelling"
    # Common-word guard.
    if " " not in term.strip():
        from dubtitlerr.glossary import glossary

        if glossary.is_ordinary_word(term):
            return "common-word"
    return "write"


def is_no_match(adj) -> bool:
    """The adjudication apply_results would flag 'no-match' (not a high confidence answer, and not low-with-a-candidate)."""
    adj, _bad = clean_adjudication(adj)
    conf, canon = adj["confidence"], adj["canonical"]
    return (conf != "high" or not canon) and not (conf == "low" and canon)


def clean_adjudication(adj) -> tuple[dict, bool]:
    """(a well-formed {'canonical': str, 'confidence': 'high'|'low'|'none'}, whether anything had to be repaired).

    A backend, a monkeypatch or a future parser can hand apply_results a list, a string, None, or a dict whose canonical is not
    a string. None of that may write a name or crash the run: it becomes a no-match (and is counted). An unknown confidence word
    becomes 'low', as parse_adjudication_checked does. dub_note and other fields are dropped; nothing downstream reads them."""
    if not isinstance(adj, dict):
        return {"canonical": "", "confidence": "none"}, adj is not None
    canon, conf = adj.get("canonical", ""), adj.get("confidence", "none")
    bad = False
    if canon is None:
        canon = ""
    elif not isinstance(canon, str):
        canon, bad = "", True
    if isinstance(conf, str):
        conf = conf.strip().lower()
        if conf not in ("high", "low", "none"):
            conf, bad = "low", True
    else:
        conf, bad = "none", True
    if bad and not canon:
        conf = "none"
    return {"canonical": canon, "confidence": conf}, bad


def apply_results(gloss: dict, results: dict) -> dict:
    """Apply per-term adjudications. Pure; preserves unknown fields (curated hard_fixes,
    initial_prompt, wiki, …) by deep-copying the input.

    NEVER REPLACES A TERM IN PLACE. Until 2026-08-21 a high-confidence canonical was written
    over the existing entry (`lst[i] = canon`). That deleted 17 names and 6 phrases from the
    live One Pace glossary -- `Doflamingo`, `Hancock`, `Lucci`, `Rayleigh`, `Kaido`,
    `Trafalgar` and more -- leaving them only in `verified`, which nothing reads at runtime.
    The short form is what the fuzzy and Metaphone tiers match a mishear against; the long
    canonical is what the repair LLM needs. They are not alternatives.

    So the original term ALWAYS survives, and the canonical is handled by kind:

      EXPANSION  (`Doflamingo` -> `Donquixote Doflamingo`): the same entity written longer.
                 Added alongside, routed by shape. Additive and safe -- worst case is one
                 unused phrase, never a lost correction.
      RESPELLING (`Raftel` -> `Ratel`, `Jabra` -> `Jabari`): different letters for what may
                 be a different entity. This is the class that goes wrong, so it is never
                 auto-applied -- it is flagged for `glossary_acquire.py --review`.

    That split is measured, not assumed. Over the 12 canonicals the 2026-08-21 verify run
    produced for One Pace, judged against the dub: every one of the four WRONG respellings
    (`Arabasta`, `Ratel`, `Jabari`, and `Kaidou`'s wiki-over-dub form) is a respelling, and
    six of six correct expansions are expansions. Auto-applying respellings had a measured
    error rate above half.

    A corpus-corroboration guard was designed and REJECTED for this: scored against the real
    463-episode transcript corpus it lands 2 of 8, and it fails toward APPLYing wrong names
    (`Arabasta` outnumbers `Alabasta` 108 to 35 in the transcripts). The corpus is Whisper's
    own output, so it votes for its own mishearing."""
    g = json.loads(json.dumps(gloss))
    names, phrases = g.setdefault("names", []), g.setdefault("phrases", [])
    verified = set(g.get("verified", []))
    flagged = dict(g.get("flagged", {}))
    for term, adj in results.items():
        verified.add(term)
        adj, _bad = clean_adjudication(adj)
        canon = adj["canonical"]
        conf = adj["confidence"]
        # NOTE (Sol F13, kept on purpose): a high-confidence answer that AFFIRMS the term (canon == term) takes neither branch
        # below, so an earlier flag for it (copied from `flagged` above) stays in the review queue. Clearing it would let a fresh
        # model answer erase evidence another stage or an earlier run put there.
        if conf == "high" and canon and canon != term:
            # Imported at call time, NOT at module scope: glossary_acquire imports this
            # module, so a top-level import is a hard cycle (ImportError on the
            # acquire-first order only -- verify-first appears to work, which is exactly
            # how it would reach production unnoticed).
            decision = write_decision(term, canon)
            if decision == "write":
                if not any(canon == t for t in (*names, *phrases)):
                    flagged[term] = _glossary().proposal(canon)  # #450: the expansion waits for a person
            else:
                flagged[term] = {
                    "reason": "respelling-needs-review" if decision == "respelling" else decision,
                    "canonical": canon,
                }
        elif conf != "high" or not canon:
            if conf == "low" and canon:
                # A candidate to accept or reject: a decision, so it keeps the candidate (older files hold the bare string).
                flagged[term] = {"reason": "low-confidence", "canonical": canon}
            # else no candidate at all: verified and counted (`no_match`), but not queued, because there is nothing to accept or
            # reject (measured on a One Pace rebuild: 578 of 687 flags were these). Entries already stored stay as they are.
    g["verified"] = sorted(verified)
    if flagged:
        g["flagged"] = flagged
    return g


# --- bounded flag storage (P24) -------------------------------------------------------
#
# VERIFY/ACQUIRE re-run every sweep, and any term the wiki still cannot settle is proposed
# and flagged again: Frieren reached 798 queued entries of which ~666 were guard verdicts
# (english-word, below-floor, sentence-initial-only, ...). Those classes carry NO human
# decision -- they say "this is not a name", they are recomputed deterministically every
# run, and nobody can act on them. Kept as entries they bury the ~30 real review items and
# grow without bound.
#
# So on WRITE (not in apply_results, which stays pure and cheap) the guard classes are moved
# out of `flagged` into `archived_flags`: counts per class plus a total, recomputed each run
# so a steady state is stable. The full entries are appended to `<glossary>.archived.jsonl`
# beside the file, deduplicated by term+reason, so the evidence the queue used to hold is
# preserved without the pile. Entry-form `flagged` is left for the classes a human decides.
ARCHIVED_FLAG_REASONS = frozenset(
    {
        "english-word",
        "sentence-initial-only",
        "common-word",
        "below-floor",
        "no-match",
    }
)


def flag_reason(meta) -> str:
    """The reason of a `flagged` entry, tolerating the legacy bare-string form."""
    return meta if isinstance(meta, str) else str((meta or {}).get("reason") or "")


def _archived_entries_by_key(path: str) -> set:
    """(term, reason) pairs already in the archive log, so a rerun appends nothing twice."""
    keys = set()
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    doc = json.loads(line)
                except ValueError:
                    continue
                if isinstance(doc, dict):
                    keys.add((str(doc.get("term", "")).lower(), str(doc.get("reason", ""))))
    except OSError:
        # No archive yet (or unreadable): nothing was logged before, so every pair is new.
        pass
    return keys


def finalize_flags(gloss: dict, gloss_path: str | None = None, titles=None) -> dict:
    """Resolve the review queue by policy (P32); kept as the verify/acquire write-path entry point.

    Guard classes are dismissed only behind their guardrail (no wiki title, no cast, no hard_fix)
    and every such verdict is remembered in ``review_rulings``; decision classes are archived to
    counts, and tier-2 entries are applied or surfaced. ``titles`` is the show's wiki title list --
    without it a tier-1 verdict is left queued, because the exact-title exemption cannot be applied.
    Returns ``{"archived": n, "counts": {...}, "flagged": n}`` plus the policy report's other keys.
    """
    from dubtitlerr.glossary import review_policy

    return review_policy.apply_policy(gloss, gloss_path, titles=titles)


def _append_archived(path: str, entries: list) -> None:
    """Append archive evidence, one JSON object per line, skipping pairs already logged."""
    seen = _archived_entries_by_key(path)
    fresh = [e for e in entries if (str(e.get("term", "")).lower(), str(e.get("reason", ""))) not in seen]
    if not fresh:
        return
    at = round(time.time(), 3)
    try:
        with open(path, "a", encoding="utf-8") as f:
            for entry in fresh:
                f.write(json.dumps({"at": at, **entry}, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass  # the counts still record what moved; a lost audit line must not fail the write


def _clean_title(title: str) -> str:
    return re.sub(r"\s*\(\d{4}\)|\s*\{[^}]*\}|\s*\[[^\]]*\]", "", title).strip()


def wiki_candidates(title: str) -> list[str]:
    """Candidate Fandom api.php URLs derived from a (messy) show title, best first."""
    t = _clean_title(title).lower()
    slug = re.sub(r"[^a-z0-9]", "", t)
    hyph = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    words = t.split()
    first = (words or [slug])[0]
    out: list[str] = []

    def add(s: str) -> None:
        api = f"https://{s}.fandom.com/api.php"
        if s and api not in out:
            out.append(api)

    add(slug)
    add(hyph)
    add(first)
    # A long title's tail is where the subdomain usually lives: "Demon Slayer Kimetsu no Yaiba"
    # -> kimetsu-no-yaiba, "Neon Genesis Evangelion" -> evangelion, "Samurai Champloo" -> champloo.
    # Longest tail first, so kimetsu-no-yaiba is tried before the single-word yaiba.
    if len(words) > 1:
        for k in (3, 2):
            if len(words) > k:
                add("-".join(words[-k:]))
        add(words[-1])
    return out


def _wiki_url_problem(url: str, schemes: tuple = ("https",)) -> str:
    """Why ``url`` may not be fetched as a wiki api, or "" when it may: a scheme in ``schemes`` (compared case-insensitively;
    urllib is case-insensitive too, so FILE:///x must not slip past a case-sensitive check), a host, no userinfo."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        host = parts.hostname
    except ValueError:
        return "unparseable url"
    if parts.scheme.lower() not in schemes:
        return f"scheme {parts.scheme!r} is not allowed"
    if not host:
        return "no host"
    if "@" in parts.netloc:
        return "credentials in the url"
    return _internal_host(host)


def _internal_host(host: str) -> str:
    """Why ``host`` is an internal address, or "". Literal names and IPs only (no DNS lookup): localhost and any private,
    loopback, link-local, reserved, multicast or unspecified IP, so a wiki value or a redirect cannot aim the fetch at the
    machine or its network."""
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return "internal host"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None and re.fullmatch(r"(0x[0-9a-f]*|[0-9]+)(\.(0x[0-9a-f]*|[0-9]+))*", host):
        # Legacy IPv4 spellings the resolver accepts (2130706433, 127.1, 0177.0.0.1, 0x7f000001): parse them as it would.
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return "internal host"  # all digits but not an address, so not a public name either
    if ip is None:
        return ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return "" if ip.is_global and not ip.is_multicast else "internal host"


_API_SUFFIX_RE = re.compile(r"(?:^|/)api\.php$", re.IGNORECASE)


def normalize_api(url: str) -> str | None:
    """Reduce any wiki URL to its MediaWiki api base; None for anything that is not an http(s) URL with a host and no
    credentials (file://, ftp://, javascript:, a bare word): resolve_wiki then finds no wiki. http is accepted here and refused
    at fetch time unless WIKI_ALLOW_HTTP=1, so a config naming it fails in one place.

    A path that already ENDS in api.php is kept: a plain MediaWiki does not necessarily serve the api at the host root
    (Wikipedia and Bulbapedia use /w/api.php), and reducing those to <host>/api.php would 404 on a valid config.
    Every other path (/wiki/Spandam, /w/index.php) is dropped, as before."""
    if _wiki_url_problem(url, ("https", "http")):
        return None
    parts = urllib.parse.urlsplit(url.strip())
    base = f"{parts.scheme.lower()}://{parts.netloc}".rstrip("/")
    path = parts.path or ""
    if _API_SUFFIX_RE.search(path):
        return base + path
    return base + "/api.php"


def allpages_url(api: str, apcontinue: str | None = None) -> str:
    u = api + "?action=query&list=allpages&apnamespace=0&aplimit=500&apfilterredir=nonredirects&format=json"
    if apcontinue:
        u += "&apcontinue=" + urllib.parse.quote(apcontinue)
    return u


def parse_allpages(resp: dict) -> tuple[list[str], str | None]:
    titles = [p["title"] for p in resp.get("query", {}).get("allpages", [])]
    return titles, resp.get("continue", {}).get("apcontinue")


def _wiki_schemes() -> tuple:
    return ("https", "http") if os.environ.get("WIKI_ALLOW_HTTP") == "1" else ("https",)


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to a URL that _wiki_url_problem accepts, so an https -> http / ftp redirect never leaves the
    machine (urllib would follow it and only the final geturl() check would refuse the already-made request). Raises ValueError,
    which callers of _http_json already swallow."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        problem = _wiki_url_problem(newurl, _wiki_schemes())
        if problem:
            raise ValueError(f"refused wiki url: redirect to {problem}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urlopen(req, timeout=None):
    """urlopen with the guarded redirect handler (one seam for tests)."""
    return urllib.request.build_opener(_GuardedRedirect).open(req, timeout=timeout)


def _http_json(url: str) -> dict:
    """GET ``url`` as JSON. https only (http with WIKI_ALLOW_HTTP=1, for tests): a wiki value from a glossary or an override
    must not reach urlopen as file:// or ftp://. Raises ValueError for a refused URL (callers already swallow any exception),
    and for a response that ended up on a scheme that is not allowed (a redirect)."""
    problem = _wiki_url_problem(url, _wiki_schemes())
    if problem:
        raise ValueError(f"refused wiki url: {problem}")
    req = urllib.request.Request(url, headers={"User-Agent": "DubTitlerr-glossary-verify"})
    with _urlopen(req, timeout=HTTP_TIMEOUT) as r:
        final = r.geturl() if hasattr(r, "geturl") else url
        if _wiki_url_problem(final, _wiki_schemes()):
            raise ValueError("refused wiki url: redirected to a scheme that is not allowed")
        return json.loads(r.read())


def _wiki_knows_title(api: str, title: str) -> bool:
    """Does the wiki have a hit for the show's title?

    A hostname collision (the.fandom.com, demon.fandom.com, neon.fandom.com) answers siteinfo
    but knows nothing about the show: its search returns []. A failed search is not a verdict --
    keep the candidate (the siteinfo check already accepted it)."""
    url = api + "?action=query&list=search&srlimit=1&format=json&srsearch=" + urllib.parse.quote(_clean_title(title))
    try:
        j = _http_json(url)
    except Exception:  # noqa: BLE001
        return True
    return bool(j.get("query", {}).get("search"))


# An auto-resolved wiki this small is a stub or the wrong wiki. Measured 2026-12-20 on the
# library's stored choices: violet.fandom.com (4 articles) and the.fandom.com (37) were picked
# for Violet Evergarden and The Apothecary Diaries; every real show wiki in the library has 90+.
WIKI_MIN_ARTICLES = int(os.environ.get("WIKI_MIN_ARTICLES", "50"))


def _wiki_articles(query: dict) -> int | None:
    """The wiki's article count from a siteinfo answer, or None when it did not say."""
    try:
        return int(query["statistics"]["articles"])
    except (KeyError, TypeError, ValueError):
        return None


def resolve_wiki(title: str, override: str | None = None) -> str | None:
    """Resolve the show's Fandom MediaWiki API base (override wins; else probe candidates).

    When the show's main characters are known (AniList), the wiki must have them: see wiki_discover.by_cast.
    Otherwise an auto-resolved candidate must answer siteinfo, have a search hit for the title, and hold
    at least WIKI_MIN_ARTICLES articles when it reports a count. An override is taken as given. When
    no guess holds, wiki_discover looks the show up by its other titles."""
    if override:
        return normalize_api(override)  # None for a file:// / ftp:// / garbage value: no wiki
    from dubtitlerr.glossary import wiki_discover  # it imports this module

    if wiki_discover.main_cast(title):
        return wiki_discover.by_cast(title)
    return _guess_wiki(title) or wiki_discover.fallback(title)


def _guess_wiki(title: str) -> str | None:
    """The first subdomain guessed from the title that is the show's wiki, or None. Used when the show's cast is
    not known, so a guess from one word of the title counts only when the wiki is also named after the show:
    "reincarnation" answers for Mushoku Tensei: Jobless Reincarnation and is about something else (#646)."""
    from dubtitlerr.glossary import wiki_discover  # it imports this module

    guesses = wiki_candidates(title)
    for api in guesses:
        try:
            q = _http_json(api + "?action=query&meta=siteinfo&siprop=general|statistics&format=json").get("query", {})
            if not q.get("general"):
                continue
            n = _wiki_articles(q)
            if n is not None and n < WIKI_MIN_ARTICLES:
                continue  # a stub or a hostname collision, not the show's wiki
            named = wiki_discover.name_matches(q["general"].get("sitename"), [_clean_title(title)])
            if (api in guesses[:2] or named) and _wiki_knows_title(api, title):
                return api
        except Exception:  # noqa: BLE001, S112
            continue
    return None


def _extract_links(wt: str) -> set[str]:
    """[[...]] links from wikitext, templates/refs stripped, non-entity links dropped
    (Category:/File:/Image:/w: namespaces, lowercase-first, bare Chapter/Episode/Volume
    N)."""
    for _ in range(4):  # nested templates
        wt = re.sub(r"\{\{[^{}]*\}\}", " ", wt)
    wt = re.sub(r"<ref[^>]*>.*?</ref>", " ", wt, flags=re.S)
    wt = re.sub(r"<[^>]+>", " ", wt)
    out = set()
    for link in re.findall(r"\[\[([^\]|#]+)(?:\|[^\]]*)?\]\]", wt):
        link = link.strip()
        if not link or link[:1].islower():
            continue
        if link.startswith(("Category:", "File:", "Image:", "w:")):
            continue
        if re.match(r"^(Chapter|Episode|Volume)\s+\d+$", link):
            continue
        out.add(link)
    return out


# Longer/more specific alternatives first so e.g. "Plot Details" is matched as itself
# rather than the engine settling for a partial "Plot" attempt that then fails the
# trailing \s*== and backtracks anyway -- correct either order, but this is the clearer one.
_PLOT_SECTION_RE = re.compile(
    r"==\s*(?:Plot Details|Short Summary|Long Summary|Plot|Synopsis|Summary)\s*==(.*?)(?=\n==[^=]|\Z)",
    re.S | re.I,
)


def plot_section_links(wikitext: str) -> set[str]:
    """Entity links from a wiki EPISODE page's plot/summary section(s) -- the per-episode
    candidate primitive [S-2]. Measured 2026-08-29 on SAO's wiki (==Plot==): 26-30 correct
    links per episode versus 1,281+ franchise-wide, zero navbox pollution.

    Different wikis use different headings for the same content, discovered 2026-09-01
    testing per-episode-acquire against real library data: One Piece Fandom uses "Short
    Summary"/"Long Summary" (the latter usually an unpopulated {{Empty section}} stub, not
    "Plot" at all) -- its OWN primary target show, silently inert until this fix. Jujutsu
    Kaisen uses "Plot Details". Spy x Family and My Hero Academia use "Synopsis"/"Summary"
    with no "Plot" heading. Every matching heading on the page is unioned rather than only
    the first: Cowboy Bebop's wiki populates both "Plot" and "Synopsis" with distinct real
    content on the same page, and an empty/stub section like {{Empty section}} naturally
    extracts to no links via _extract_links's own template-strip, so it costs nothing to
    include it in the union. Pure/no network; the caller supplies wikitext already fetched."""
    links: set[str] = set()
    for m in _PLOT_SECTION_RE.finditer(wikitext):
        links |= _extract_links(m.group(1))
    return links


def resolve_redirects(wiki_api: str, titles: set[str]) -> set[str]:
    """Both redirect directions in one MediaWiki call per chunk of <=50 titles [S-3]:
    an input title that is itself a redirect resolves to its target (query.redirects),
    and other pages redirecting TO a resolved target are pulled in too (each page's
    own "redirects" list) -- 'Kirito' linked in prose resolves to 'Kirigaya Kazuto',
    and 'Kirigaya Kazuto' linked directly still admits 'Kirito' as an alias. Fails
    open to the unresolved input set on any error -- never drops a title outright."""
    if not titles:
        return set()
    out = set(titles)
    items = sorted(titles)
    for i in range(0, len(items), 50):
        chunk = items[i : i + 50]
        url = (
            wiki_api
            + "?action=query&redirects=1&prop=redirects&rdlimit=500&format=json&titles="
            + urllib.parse.quote("|".join(chunk))
        )
        try:
            resp = _http_json(url)
        except Exception:  # noqa: BLE001, S112
            continue  # this chunk's titles stay unresolved, already in `out`
        q = resp.get("query", {})
        for r in q.get("redirects", []):
            frm, to = r.get("from"), r.get("to")
            if frm and to:
                out.discard(frm)
                out.add(to)
        for page in q.get("pages", {}).values():
            title = page.get("title")
            if not title:
                continue
            out.add(title)
            for inc in page.get("redirects", []):
                inc_title = inc.get("title")
                if inc_title:
                    out.add(inc_title)
    return out


def fetch_episode_titles(wiki_api: str, show_key: str, page_title: str) -> list[str]:
    """Cached Plot-section entity titles for one wiki episode page [S-4]. One JSON
    cache file per SHOW (not per page), each page entry independently WIKI_TTL-gated
    -- mirrors fetch_titles' TTL-file pattern, not acquire_cache's token-verdict
    cache. Only positive results are cached, mirroring fetch_titles' own asymmetry:
    a missing page is retried every call rather than cached empty forever."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache_path = os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9]+", "_", show_key) + "_episodes.json")
    try:
        doc = json.load(open(cache_path))  # noqa: SIM115
    except (OSError, ValueError):
        doc = {}
    pages = doc.get("pages", {}) if doc.get("api") == wiki_api else {}
    entry = pages.get(page_title)
    if entry and (time.time() - entry.get("fetched_at", 0)) < WIKI_TTL:
        return entry["titles"]
    url = wiki_api + "?action=parse&prop=wikitext&format=json&page=" + urllib.parse.quote(page_title)
    try:
        wt = _http_json(url)["parse"]["wikitext"]["*"]
    except Exception:  # noqa: BLE001
        return []
    titles = sorted(resolve_redirects(wiki_api, plot_section_links(wt)))
    if titles:
        pages[page_title] = {"fetched_at": time.time(), "titles": titles}
        json.dump({"api": wiki_api, "pages": pages}, open(cache_path, "w"))  # noqa: SIM115
    return titles


def episode_page_titles(wiki_api: str, show_key: str, page_titles: list[str]) -> tuple[set[str], list[str], list[str]]:
    """Union Plot-section titles across several wiki pages, reporting which pages
    resolved and which didn't [S-5] -- the split S-13's partial-mapping status
    needs, without a second pass over the same pages."""
    union: set[str] = set()
    resolved: list[str] = []
    failed: list[str] = []
    for title in page_titles:
        titles = fetch_episode_titles(wiki_api, show_key, title)
        if titles:
            union |= set(titles)
            resolved.append(title)
        else:
            failed.append(title)
    return union, resolved, failed


def fetch_titles(wiki_api: str, show_key: str) -> list[str]:
    """Cached main-namespace (ns=0) page-title list for the wiki."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    cache = os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9]+", "_", show_key) + ".json")
    try:
        c = json.load(open(cache))  # noqa: SIM115
        if c.get("api") == wiki_api and (time.time() - c.get("fetched_at", 0)) < WIKI_TTL:
            return c["titles"]
    except (OSError, ValueError):
        # Cache miss: a stale, missing or corrupt entry only means the wiki is queried again.
        pass
    titles: list[str] = []
    cont = None
    complete = True
    for _ in range(40):  # page cap (40 * 500 = 20k titles)
        try:
            resp = _http_json(allpages_url(wiki_api, cont))
        except Exception:  # noqa: BLE001
            complete = False
            break
        ts, cont = parse_allpages(resp)
        titles += ts
        if not cont:
            break
    else:
        complete = False  # the page cap: still more to list
    # Cache only a complete listing: a page error mid-read used to poison title
    # verification with half the wiki for the whole 30-day TTL.
    if titles and complete:
        json.dump({"api": wiki_api, "fetched_at": time.time(), "titles": titles}, open(cache, "w"))  # noqa: SIM115
    return titles


_STOPPED = object()  # _one's marker for a term skipped by the soft stop (None is "could not be adjudicated")


def verify(gloss_path: str, override: str | None = None, force: bool = False) -> dict:
    """Orchestrate verification of one glossary file; returns a report. Resilient — any failure
    leaves the glossary unchanged and is reported in `note`, never raised.

    On a hosted backend the run opens by saying which fields go to which host; on the decision backend it ends with one
    summary line and the report gains `decision` (calls / ok / failures / fallbacks / pending). A term whose decision call
    failed with VERIFY_DECISION_FALLBACK=none stays pending (counted in the report's `pending`), not verified, not flagged."""
    from dubtitlerr.glossary import glossary_lock

    with glossary_lock.locked(gloss_path, "verify") as ok:  # the whole read-adjudicate-write: a busy glossary skips the stage
        if not ok:
            return {"note": "glossary busy: verify skipped"}
        usable = not backend_problem()
        if usable:
            begin_run("verify")
        rep = _verify(gloss_path, override, force)
        return end_run(rep) if usable else rep


def _verify(gloss_path: str, override: str | None = None, force: bool = False) -> dict:
    try:
        gloss = json.load(open(gloss_path))  # noqa: SIM115
    except (OSError, ValueError) as e:
        return {"note": f"load-failed: {e}"}
    show = gloss.get("show") or os.path.splitext(os.path.basename(gloss_path))[0]
    if force:
        gloss["verified"] = []
    terms = pending_terms(gloss)
    rep = {"show": show, "checked": 0, "applied": 0, "flagged": 0}
    if not terms:
        return {**rep, "note": "nothing pending"}
    problem = backend_problem()
    if problem:
        log(f"glossary verify refused: {problem}")
        return {**rep, "note": f"refused: {problem}"}
    pinned = override or gloss.get("wiki")
    api = resolve_wiki(show, pinned)
    if not api:
        return {**rep, "note": "wiki unresolved (set a 'wiki' override)"}
    titles = fetch_titles(api, show)
    if not titles:
        return {**rep, "wiki": api, "note": "no titles fetched"}
    # sanity gate (auto-resolved only): if NONE of the known names exist on this wiki, it's
    # almost certainly the wrong wiki — refuse to verify rather than corrupt the glossary.
    if not pinned and len(gloss.get("names", [])) >= 3:
        tl = {t.lower() for t in titles}
        if not any(n.lower() in tl for n in gloss.get("names", [])):
            return {**rep, "wiki": api, "note": "wiki mismatch (no known names found) — set a 'wiki' override"}

    # V2 C2: adjudicate() is one blocking HTTP call to the local Ollama server per term --
    # a glossary with dozens of pending terms serialized those one at a time. Run them
    # concurrently (I/O-bound, so threads are fine); ThreadPoolExecutor.map preserves the
    # input order in its output, so zipping it back onto `terms` keeps the exact same
    # dict ordering/semantics as the old comprehension, just built concurrently.
    # Soft stop (SIGTERM at window close): the flag is checked before each term's adjudication,
    # so a term is either fully adjudicated or skipped. Skipped terms are left out of `results`
    # and therefore stay pending (apply_results marks every term in it as verified); the next
    # sweep picks them up. Everything completed is written once, atomically, below.
    # Each completed answer goes to the journal the moment it exists (adjudication_journal), so a kill loses only the call in
    # flight; a rerun reuses them and asks only what is left.
    journal = open_verify_journal(show, read=not force)  # --force asks again; its fresh answers still replace the stored ones

    def _one(t):
        if stop_requested():
            return _STOPPED
        # Pause boundary: the term in flight finishes its call, then this worker holds before
        # starting the next one. A soft stop that arrives while holding stops the verification
        # exactly as it always has (the term stays pending for the next sweep).
        if not wait_while_paused():
            return _STOPPED
        return adjudicate_journaled(t, candidates(t, titles), show, journal)

    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count()) as ex:
        adjudications = list(ex.map(_one, terms))
    # None = the decision backend could not answer (fallback none): that term stays pending like a stopped one, but is not a stop.
    done = {t: a for t, a in zip(terms, adjudications) if a is not None and a is not _STOPPED}
    stopped = any(a is _STOPPED for a in adjudications)
    pending = sum(1 for a in adjudications if a is None)
    if stopped:
        log(f"stop requested: leaving verify after {len(done)} terms")
        if not done:
            return {**rep, "wiki": api, "note": "stopped"}
    if pending:
        log(f"{pending} of {len(terms)} terms left pending: the decision backend could not answer them")
        if not done:
            return {**rep, "wiki": api, "pending": pending, "note": "no adjudications (decision backend unavailable)"}
    results, malformed = {}, 0
    for t, a in done.items():
        results[t], bad = clean_adjudication(a)  # a list, a string or a non-string canonical is a no-match, counted below
        malformed += bad
    new = apply_results(gloss, results)
    new.setdefault("wiki", api)
    # P24: guard verdicts become counts, not entries (evidence moves to .archived.jsonl).
    archived = finalize_flags(new, gloss_path, titles)
    # Imported at call time for the same cycle reason as is_expansion below.
    from dubtitlerr.glossary.glossary_acquire import _write_json

    try:
        _write_json(gloss_path, new)
    except OSError as e:
        try:
            os.remove(gloss_path + ".tmp")
        except OSError:
            # Best effort: the `.tmp` is overwritten on the next write, and the OSError above is already logged.
            pass
        return {**rep, "wiki": api, "note": f"write-failed: {e}"}
    if journal is not None and not stopped:
        journal.compact()  # a clean apply: latest line per key, nothing older than the journal's age limit
    # Count what ACTUALLY happened, not what was proposed. Before 2026-08-21 every
    # high-confidence changed term was written straight into names/phrases, so "proposed"
    # and "applied" were the same number. They no longer are: a respelling is escalated,
    # not applied, and reporting it as applied would hide the escalation entirely.
    changed = [t for t, a in results.items() if a["confidence"] == "high" and a["canonical"] and a["canonical"] != t]
    decisions = [write_decision(t, results[t]["canonical"]) for t in changed]
    applied = decisions.count("write")
    common_word_blocked = decisions.count("common-word")
    return {
        "show": show,
        "wiki": api,
        "checked": len(done),
        "applied": applied,
        "escalated": len(changed) - applied,
        "no_match": sum(1 for a in results.values() if is_no_match(a)),
        "common_word": {"blocked": common_word_blocked},
        "flagged": len(new.get("flagged", {})),
        **({"archived_flags": archived["counts"]} if archived["archived"] else {}),
        **({"review_policy": archived["tiers"]} if archived.get("tiers") and archived["archived"] else {}),
        **({"pending": pending} if pending else {}),
        **({"malformed": malformed} if malformed else {}),
        **({"note": "stopped"} if stopped else {}),
    }


def main():
    ap = argparse.ArgumentParser(description="Wiki-verify a DubTitlerr glossary.")
    ap.add_argument("glossary", help="path to <show>.json")
    ap.add_argument("--wiki", help="override wiki URL/api.php")
    ap.add_argument(
        "--force",
        action="store_true",
        help="re-verify all terms (ignore 'verified') and ask the model again: the adjudication journal is not read, "
        "but the fresh answers are written to it",
    )
    a = ap.parse_args()
    rep = verify(a.glossary, a.wiki, a.force)
    log(json.dumps(rep, ensure_ascii=False))
    sys.exit(0)


if __name__ == "__main__":
    main()
