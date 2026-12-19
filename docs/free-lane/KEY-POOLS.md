# Key pools and rotation

**Status (2026-12-16):** implemented. `REPAIR_KEY_POOL` (repair chain) and `LLM_KEY_POOL`
(chat stages, after the primary) expand the same way; `dubtitlerr/pipeline/quota_ledger.py` keeps
the per-day ledger at `/config/quota.json`. The sections below are the design this implements.

The free lane's ceiling is not quality — the measured matrix shows free models doing the same
work as the paid one — it is **quota**. Every free bucket is per key (500/day on the Gemini free
tier, ~1,000/day on OpenRouter's shared pool), so a pool of independent keys multiplies the
daily supply. This is the design for using that without breaking the chain that already works.

## What exists

`REPAIR_FALLBACK_MODELS` already chains endpoints and already treats 429 as "fall through".
Rotation is therefore a *source of endpoints*, not new request logic: a pool is a list of
(model, key_env, url) triples, and the chain is the rotation.

## Design: `REPAIR_KEY_POOL`

A JSON setting, merge scope, same parser family as `REPAIR_FALLBACK_MODELS`:

```json
{
  "providers": [
    {"model": "google/gemini-3.5-flash-lite", "url": "https://openrouter.ai/api/v1/chat/completions",
     "key_envs": ["DT_FREE_KEY_A", "DT_FREE_KEY_B", "DT_FREE_KEY_C"]},
    {"model": "nvidia/nemotron-3-ultra-550b-a55b:free", "url": "https://openrouter.ai/api/v1/chat/completions",
     "key_envs": ["DT_FREE_KEY_A", "DT_FREE_KEY_B"]}
  ]
}
```

The pool expands at call time into the same ordered endpoint list the chain already consumes:
provider order outer, key order inner. The first endpoint that answers wins; a 429 advances to
the next key of the same model before spending a different model.

## Quota ledger (required, not optional)

Rotation without state just retries the dead key first on every line. A small local ledger —
`(canonical key env, model, UTC day)` → count, in `/config/quota.json`, written after each
call — lets the expansion skip a key that is already exhausted. POST counters reset on the UTC
day, but a provider's reset is not always UTC midnight (Google's is 08:00 UTC / midnight
Pacific), so exhaustion is governed by an absolute expiry: a 429's retry hint
(`RetryInfo.retryDelay`, "Please retry in …", `X-RateLimit-Reset`) survives the day rollover.
A 429 with no hint is a short escalating cooldown (60 s, doubling per consecutive 429, capped at
30 min) — never a day-long kill — and a successful response clears it. Several env names that
hold the same physical key resolve to one canonical env name, so aliases share one bucket.
The ledger is bookkeeping of *our* calls, not a scrape of the provider's own counter, so it can
only be optimistic. That is acceptable: an over-optimistic ledger degrades to 429s, which the
chain already handles.

Ledger rules:
1. Increment on every POST attempt, including transport retries (the provider counts them).
2. On a 429 without `Retry-After`: if the body carries a retry hint, set an absolute
   `exhausted_until`; otherwise apply the short exponential cooldown. A 2xx clears the flag.
3. Never log or store key values; buckets are named by a canonical env-var name only.

## What a pool does *not* fix

- **Terms of service.** Multiple accounts to multiply a free tier is the provider's call to
  make; some permit one key per account, some permit several projects per account. The pool
  mechanism is indifferent, but the operator must stay inside the provider's terms — one key
  per account is the safe reading of Gemini's and OpenRouter's free-tier docs.
- **Shared-pool contention.** OpenRouter's free endpoints are shared capacity; more keys do
  not raise the per-minute limit across the pool, only the per-key daily one.
- **Quality.** Pool members must each have been measured on the anchored bench, or the chain
  mixes vetted and unvetted models with nothing distinguishing them.

## Sequencing

1. This PR: the chain (`REPAIR_FALLBACK_MODELS`) and scoped reference. Merge as is.
2. `REPAIR_KEY_POOL` + ledger as its own PR, with tests for expansion order, exhaustion
   skipping, and ledger rollover at UTC midnight.
3. Only then consider batching (`REPAIR_BATCH_SIZE`), which multiplies both repair *and*
   quota needs and should not land on the same day as a new quota source.

## Capacity with pools (arithmetic, not a promise)

One Gemini key per free tier model ≈ 500 lines/day single-line. Three keys × two models +
OpenRouter's shared 1,000 ≈ 4,000 single-line / ~18,000 batched lines per day. The full library
repair sweep is ~30k lines, so a pooled free lane covers a sweep in under two days at zero
marginal cost — the paid model then exists only as the tail for endpoints that answer nothing.
