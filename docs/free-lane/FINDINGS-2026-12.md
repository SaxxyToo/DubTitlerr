# Free-model repair lane — findings, December 2026

Bench: the CSM S01 anchored set (406 ref-anchored lines across 12 episodes), production
prompt, production gate. "Admitted" = `accept_repair` would write it; **word-changing**
excludes punctuation/case-only admissions (they are gate-admissible but not repairs);
"borrow" = admitted edits that import the reference's wording.

## 1. What the free pool can do

All 13 chat-capable OpenRouter free models were screened; four were usable, two were dead on
arrival by construction (reasoning-mandatory models that never emit content), and four were
upstream-429 for the whole window.

| model | lines | admitted | word-changing | name-touch | borrow | errors |
|---|---|---|---|---|---|---|
| gemini-3.1-flash-lite (Google AI Studio, free tier) | 370 | 90 (24.3%) | **62 (16.8%)** | 27 | 38 | 0 |
| nemotron-3-ultra-550b:free (OpenRouter) | 370 | 77 (20.8%) | 50 (13.5%) | 21 | 27 | 0 |
| nemotron-3.5-super-vl:free | 194 | 34 (17.7%) | 20 (10.3%) | 12 | 12 | 2 |
| nemotron-3.5-lightning:free | 194 | 32 (16.5%) | 18 (9.3%) | 10 | 7 | 0 |
| muse-ember-1.1:free | 163 | 21 (14.8%) | 14 (9.9%) | 11 | 9 | 21 (truncation) |
| local qwen3.5:4b (reference point) | 370 | 60 (16.2%) | 37 (10.0%) | 17 | 24 | 0 |
| cand-gemma-3-1b (2026-11 champion) | 406 | 98 (24.1%) | 60 (14.8%) | 7 | 33 | 0 |

Free models are **not** behind on volume of substantive work. The defect is borrowing: 54% of
ultra's word-changing admissions and 61% of gemini's import fansub wording. Those are review
work, not safe auto-ships.

Dead on arrival, measured, not assumed:

- `recursive/flint-v1.1`, `~flint-latest`, `liquid/lfm-3-1.7b` — reasoning is mandatory and
  never terminates inside a sane output budget (one line exhausted 6,000 tokens / 225 s with
  no content; disabling reasoning is a hard 400).
- `scaledown/toolcall` — tool-call endpoint, rejects a plain chat body.
- `nemotron-3-nano-omni-reasoning` — replies by copying the reference line verbatim.
- `google/gemma-4-31b`, `gemma-4-26b`, `particle-1` — shared free upstreams were 429 for the
  whole first window.

## 2. Reference handling (A/B, same 370 lines, qwen3.5:4b)

| ref setting | admits | word-changing | name-touch | borrow |
|---|---|---|---|---|
| full reference | 60 | 37 | 17 | 24 |
| **name-scoped reference** | **56** | **27** | **16** | **13** |
| no reference | 51 | 21 | 11 | 0 |

Scoping shows the reference only when a capitalised token is within edit distance 2 of a
glossary name (18% of lines). It keeps 94% of name fixes and 73% of word repairs while halving
borrow — and it avoided a ref-induced wrong name (`Meowie`→`Pochita`) that the full-reference
run produced. Dropping the reference entirely costs 43% of substantive repairs, so "no fansub
at all" is a real quality loss, not just a simplification.

Shipped as the opt-in `REPAIR_REF_SCOPE=1` (default off, so existing runs are unchanged).

## 6. Request packing (batching)

Free tiers meter requests. Same 370 lines, local qwen3.5:4b, ~4.6 consecutive lines per call:

| | admitted | word-changing | requests | word per request |
|---|---|---|---|---|
| 1 line/call | 60 | 37 | 370 | 0.10 |
| 5 lines/call | 43 | 22 | 81 | **0.27** |

Batching costs ~40% of per-line work but produces 2.7x more repair per request and 4.6x fewer
calls. At 1,000 requests/day that is the difference between roughly 10 and 46 episodes of
capacity. It needs a repair-stage batch path (group lines, JSON reply, gate each line
independently); the bench implementation is `tools/free_lane/batch_sweep.py`.

## 7. Availability and quota (operational facts)

- OpenRouter free tier: 1,000 requests/day, ~20/min. The `X-RateLimit-Reset` header advertised
  a reset that had already passed while calls still returned `remaining: 0` — probe before
  scheduling a run.
- Free upstreams are **per-model volatile**. During one window `nemotron-3-ultra` hung past
  60 s on every config while lightning, super-vl, gemma and muse answered in 0.6–3.0 s; the
  next morning gemma served normally. A pinned single model is a coin flip at peak hours.
- A second free pool exists: Google AI Studio's free tier served 370/370 with no errors at
  ~1 s/line, then hit its hard cap: **500 requests/day per model**
  (`generate_content_free_tier_requests`, model `gemini-3.1-flash-lite`), resetting on a ~24 h
  clock. The limit is per model, so a chain across several Gemini models multiplies the daily
  budget (3.1-flash-lite, 3-flash, 2.5-flash, 2.5-flash-lite each carry their own 500).

## 8. Consensus lane

Running a free model and a local model on the same lines and keeping only **byte-identical**
outputs yields 25/370 lines (6.8%). Hand-read: ~92% clearly correct (Tenshi→Denji,
Pojita→Pochita, Meowie→Meowy ×4, `th warted`→`thwarted`, punctuation). The miss that matters:
both models wrote `Cerebral!` → `Disgusting!` by copying the reference, so agreement needs a
word-overlap guard before any auto-ship tier.

## 9. Recommended shape

```
lines → local model (free GPU) → settled lines ship
              └→ refused/uncertain → free cloud, batched, health-checked provider chain
                     ├→ gate + overlap check → review queue
                     └→ anything else → paid model (only these)
```

with a hard per-episode request budget and a paid fallback when the free chain is unhealthy.
This makes free models a sponge for 80–90% of calls that degrades instead of failing, rather
than a replacement for the paid model.

The provider chain is implemented: `REPAIR_FALLBACK_MODELS` (JSON array of endpoints) moves a
line to the next endpoint when the current one returns no usable reply; client 4xx stays a
"no repair" answer. The reference scoping is `REPAIR_REF_SCOPE=1`. Batching is specified in
`BATCH-DESIGN.md` and not yet implemented.

## 10. Open questions

- Reasoning budget for the big free models (free in request terms, untested — the first
  attempt coincided with quota exhaustion and returned 400s).
- Batching quality on a 550B-class model (measured only on the 4B).
- Whether a batch reply can be parsed reliably enough to gate line-by-line at 5+ lines.
