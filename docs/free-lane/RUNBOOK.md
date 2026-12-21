# Free lane runbook

Everything below is measured on the CSM S01 bench (406 anchored lines; 370 scored on every
model) with the production prompt and the production gate. Numbers are word-changing repairs,
because the gate's punctuation path inflates "shipped" counts.

## Model choice

| need | model | why |
|---|---|---|
| most substantive repairs | `google/gemini-3.1-flash-lite` | 16.8% word-changing, 27 name fixes, but 38 borrows and ~3.7 s/line |
| best throughput | `gemini-3.1-flash-lite`, batch 5, scoped | 37 word-changing + 21 name fixes per 370 lines at 81 requests, 0.9 s/line |
| OpenRouter-only pool | `nvidia/nemotron-3-ultra-550b-a55b:free` | 13.5% word-changing; reasoning variants are worse and 18× slower |
| never | `gemini-3-flash-preview` | free tier is **20 requests/day** (429: "limit: 20, model: gemini-3-flash") |
| never | `2.5-flash`, `2.5-flash-lite` | 404, retired for new keys |

`gemini-flash-lite-latest` is an **alias for `gemini-3.5-flash-lite`**, not a third bucket —
its 429 names `model: gemini-3.5-flash-lite, limit: 500`. There are exactly two 500/day
Gemini buckets: `3.5-flash-lite` (with its `flash-lite-latest` alias) and `3.1-flash-lite`.

Local `qwen3.5:4b` is behind all of these (10.0% full-ref, 7.3% scoped, 5.7% no-ref).

## Reference handling

`REPAIR_REF_SCOPE=1` shows the reference only where a name is suspect.

| model | borrow, full ref | borrow, scoped | word-changing cost |
|---|---|---|---|
| gemini-3.1-flash-lite (370 lines) | 38 | **14** | −32% |
| gemini-3.5-flash-lite (370 lines) | 27 | **9** | −36% |
| nemotron-3-ultra (370 lines) | 27 | 16 | −30% |

All at full sample. Scoping is the strongest single lever against borrowing on a
single-line run; on a batched run batching has already done most of that work.

Scoping costs name fixes too, and not evenly: 3.1 keeps 21 of 27 (names −22%) while 3.5
keeps 15 of 23 (−35%). Where name coverage matters more than queue noise, 3.1 scoped or
3.5 batched (19 names, 15 borrows, 81 requests) are the better shapes.

Default: on for the free lane. Borrowed lines are the loudest complaint in review and the
queue is the bottleneck, not raw volume.

## What the reference is for — and what it is not

Measured, 370 lines: name fixes come from the MODEL, not from the reference.

- gemini-3.1 scoped gets **21** name fixes with a reference on only ~19% of lines.
- gemini-3.5 scoped gets **15** on the same lines.
- Routing 3.5's name-suspect lines to 3.1 *with the full reference* recovers **nothing**.

The reference's measurable job is borrowing control. Of the +8 name fixes a full reference buys
over a scoped one, all 8 land on lines whose reference carries a name the line lacks — and a
text-only detector for those flags 73% of the corpus, which is far too loose to route on. So:
choose the model for name coverage, and use scoping to keep the queue quiet.

## Pacing a free run — the limit is per minute, not just per day

A free key allows roughly **15 requests per minute**, not only 500 per day. The stage sends
the next group the moment the previous reply lands, so an unpaced 264-line episode (53 batch
requests) trips 429s, exhausts its two retries, and is REFUSED after five consecutive
failures — measured, not theorised.

Set `REPAIR_MIN_INTERVAL_MS=4500` (≈13 requests/min) for any free-endpoint run through the
pipeline. The sweeps in `tools/free_lane/` already pace themselves with `--per-min`; this is
the same guard for the stage.

## The fallback chain, drilled

Primary pointed at a closed port, `REPAIR_FALLBACK_MODELS` carrying the real endpoint:
8 of 8 calls were refused, 8 of 8 crossed to gemini-3.5-flash-lite, and the episode finished
`repaired` (3 fixes). Two operational notes: each dead primary costs two transport retries
before the handoff, so **put the working endpoint first** and keep the chain for outages. A
client 4xx (400, 404, 409, 413, 422) moves to the next endpoint as well: it is about the request
as that model saw it (an id the provider does not serve, a prompt over its context), and the
next model may take it (#445). Only when every endpoint rejects is the line left unrepaired.

## The chat stages: verify, acquire, restore

`LLM_FALLBACK_MODELS` gives the three chat stages the chain repair has: same shape (JSON array
of endpoint specs or a comma list of model ids), same semantics -- transport failure, 5xx, 429
after retries, a truncated or empty answer, or a client 4xx, moves to the next endpoint (#445). `VERIFY_FALLBACK_MODELS` (verify and acquire) and
`RESTORE_FALLBACK_MODELS` (restore) override it for that stage. With none set the stages call
their primary connection only, as before.

```sh
LLM_FALLBACK_MODELS='[{"model":"gemini-3.1-flash-lite","url":"https://generativelanguage.googleapis.com/v1beta/openai/chat/completions","key_env":"GOOGLE_API_KEY"},{"model":"nvidia/nemotron-3-ultra-550b-a55b:free","url":"https://openrouter.ai/api/v1/chat/completions","key_env":"OPENROUTER_API_KEY","extra_body":{"reasoning":{"enabled":false}}}]'
```

Point the stage connections (verify, acquire, restore) at the Gemini free connection first and
let this chain cover a quota wall. Unlike repair there is no per-request pacing here: the
chat stages are per-show or per-run, not per-line.

## Batching

`REPAIR_BATCH_SIZE=5` groups five lines per request.

| model | requests for 370 lines | word-changing | per request |
|---|---|---|---|
| gemini-3.5 | 370 → 81 | 14.9% → 7.6% | 0.15 → 0.35 |
| ultra 550B | 370 → 81 | 13.5% → 8.5% | 0.14 → 0.38 |
| qwen3.5:4b | 370 → 81 | 10.0% → 6.0% | — |

Batching is a quota lever: 2.3–2.8× the repairs per request for 37–49% less per line. Use it
only when the daily bucket, not quality, is binding.

It stacks with scoping (ultra, 370 lines): single/full-ref 50 word-changing and 27 borrows →
batch/scoped **28 and 12 for 81 requests instead of 370**. If a library sweep has to fit a
free bucket, batch + scope is the configuration; if a single show is being piloted, single-line
with scoping is the honest number.

## Chain

Order matters more than the model: the first endpoint that answers wins, and a client 4xx is
an answer (no fall-through). The env var is a **JSON array of endpoint objects**; a bare
comma list of model ids is also accepted, and each id then inherits the primary's url, key
and flags (that is the same OpenRouter endpoint with a different model).

```sh
REPAIR_MODEL=gemini-3.1-flash-lite
REPAIR_FALLBACK_MODELS=gemini-3.5-flash-lite,nemotron-3-ultra-550b-a55b:free
REPAIR_BATCH_SIZE=5
REPAIR_REF_SCOPE=1
REPAIR_MIN_INTERVAL_MS=4500
```

3.1 batched is the measured best shape: 37 word-changing repairs and 21 name fixes per 370 lines
at 81 requests, versus 28 and 19 for batched 3.5. 3.5 is the first fallback, ultra the second,
and the paid model only if the operator deliberately appends it.

Shorthand, identical in effect when every endpoint is the same provider:

```sh
REPAIR_FALLBACK_MODELS=google/gemini-3.1-flash-lite,nvidia/nemotron-3-ultra-550b-a55b:free
```

`openai/gpt-oss-120b` stays as the paid tail — it is not worse, just not free.

## Quota arithmetic

| pool | per day | lines/day, single-line | lines/day, batched 5 |
|---|---|---|---|
| gemini-3.5-flash-lite (incl. `flash-lite-latest`) | 500 | 500 | 2,285 |
| gemini-3.1-flash-lite | 500 | 500 | 2,285 |
| OpenRouter free (shared) | 1,000 | 1,000 | 4,570 |

Two Gemini buckets plus OpenRouter is **2,000 requests/day single-line, ≈9,100 batched lines**
(4,570 + 4,570); an episode is ~30–40 lines, so the free lane covers a full library sweep
without touching the paid model. Quota errors carry their own reset time (`retry in 3h46m`
from a 429 at 22:15 = ~02:00 America/Chicago).

## What to watch in production

1. Borrow rate per 100 admits (target ≤20 with scoping).
2. Unparsed batch replies (ultra: 5 of 370 in one run).
3. 429 rate per model — a starved model should fall through, not retry.
