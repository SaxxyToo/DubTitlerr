# Free inference providers — verified limits (2026-12-09)

Only pools that speak the OpenAI chat-completions shape are listed, because that is what
`REPAIR_BACKEND=openai` and `REPAIR_FALLBACK_MODELS` can use. Groq is excluded by the owner's
decision (2026-12-09).

## Measured on this account

| pool | limit | evidence |
|---|---|---|
| OpenRouter free (`:free` models) | **1,000 requests/day**, ~20/min, one bucket for the account | 429 payload: `limit_source: openrouter_free_tier_daily`, `X-RateLimit-Limit: 1000` |
| Google AI Studio (`gemini-3.1-flash-lite`) | **500 requests/day per model**, free tier | 429 payload: `generate_content_free_tier_requests, limit: 500, model: gemini-3.1-flash-lite` |

Both quotas are per provider-model, so Gemini's cap multiplies by the number of distinct models
used (3.1-flash-lite, 3-flash, 3.7-flash, 2.5-flash-lite …), while the OpenRouter pool is one
shared bucket across every `:free` model.

## Cloudflare Workers AI — 10,000 neurons/day free

Official: Workers Free includes **10,000 Neurons/day**, resetting 00:00 UTC, and Workers AI
exposes an OpenAI-compatible `/v1/chat/completions`
(`https://api.cloudflare.com/client/v4/accounts/{account_id}/ai/v1`). Sources:
`developers.cloudflare.com/workers-ai/platform/pricing/` and
`.../configuration/open-ai-compatibility/`, read 2026-12-09.

Neuron budget is shared across all models. At a repair request of ≈600 input + 30 output
tokens:

| model | neurons/call | calls/day from the free allocation |
|---|---|---|
| `@cf/openai/gpt-oss-120b` | 21.1 | **≈473** |
| `@cf/openai/gpt-oss-20b` | 12.5 | ≈800 |
| `@cf/google/gemma-4-26b-a4b-it` | 6.3 | ≈1,590 |
| `@cf/qwen/qwen3-30b-a3b-fp8` | 3.7 | **≈2,710** |
| `@cf/meta/llama-3.2-3b-instruct` | 3.7 | ≈2,710 |
| `@cf/meta/llama-4-scout-17b` | 17.1 | ≈587 |
| `@cf/meta/llama-3.3-70b-instruct` | 22.1 | ≈452 |

The headline: **Cloudflare hosts the production model itself** (`gpt-oss-120b`) for ~473 free
requests/day, and a 30B MoE (`qwen3-30b-a3b`) for ~2,700. The same 10k neurons cannot be spent
twice; choose one shape per day.

## Not verified (no account on this box)

- **Mistral** — a free mode exists; limits are per model and published only in the console
  Limits page, so no number can be quoted yet (`help.mistral.ai` rate-limit article, read
  2026-12-09).
- **Hugging Face Inference Providers** — free users get a small monthly credit; not enough to
  matter for thousands of calls/day.

## Combined daily capacity

| combination | requests/day | lines/day at 5 lines/request |
|---|---|---|
| OpenRouter + 2 Gemini models | 2,000 | 10,000 |
| + 2 more Gemini models | 3,000 | 15,000 |
| plus Cloudflare (qwen3-30b) | **5,700** | 28,500 |
| same, but Cloudflare on `gpt-oss-120b` | 3,470 | 17,400 |

Production demand measured from the artifacts store: 61 episodes/day average ≈ 5,300 requests,
388 episodes on the peak day ≈ 33,700. So a four-pool chain **covers the average day outright**
and roughly half of a peak day without any paid call, before counting batching.

## Ordering the chain

Cheapest first, measured quality second:

1. `gpt-oss-120b` on Cloudflare (same model as production; ~473/day) — the quality-free option.
2. Gemini `3.1-flash-lite` (measured 16.8% word-changing; 500/day/model).
3. OpenRouter free `nemotron-3-ultra` (13.5%; 1,000/day shared).
4. Cloudflare `qwen3-30b-a3b` (~2,700/day) — untested on the bench.
5. Paid `gpt-oss-120b` (OpenRouter) for whatever remains.

`REPAIR_FALLBACK_MODELS` already implements this chain; entries need `url` and `key_env`
(Cloudflare also needs the account id inside the URL).
