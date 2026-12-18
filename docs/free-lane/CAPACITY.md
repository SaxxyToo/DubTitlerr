# Repair demand vs free supply — measured from production artifacts

Source: a production `artifacts.db`, all 970 `repair-summary` records written between 2026-11-23
and 2026-12-08. One record per episode that ran the repair stage.

## Demand

| metric | value |
|---|---|
| episodes with a repair summary | 970 |
| target lines, total | 86,438 |
| target lines per episode (median) | **87** |
| anchored targets (a reference track existed) | 64,173 (74.2%) |
| unanchored targets (no reference at all) | 22,265 (25.8%) |
| admitted repairs | 14,557 (22.7% of anchored targets) |
| returned unchanged | 25,608 (39.9%) |
| refused by the gate | 23,578 (36.7%) |
| unreachable calls | 424 (0.7%) |
| model | `openai/gpt-oss-120b` on 943 episodes, `qwen3.5:4b` on 27 |

Average pace over the window: **61 episodes/day ≈ 5,300 model requests/day**. Peak day
(2026-12-07): **388 episodes ≈ 33,700 requests**.

Two things this settles:

1. **The 25.8% without a reference is skipped, not repaired.** `skips_unanchored` drops every
   target of an unanchored episode unless the glossary opts in: 100 episodes carried 8,813
   targets and produced **zero** repairs. So production repair always has a reference today —
   the no-reference path is latent coverage, not live work. Turning it on would add ~9k lines
   of lower-confidence work, not re-balance existing work.
2. **One request per target line is the cost driver.** 87 calls per episode is the unit that
   every capacity calculation has to use.

## Admitted rate by reference role (production, same summaries)

| anchor mode | episodes | anchored targets | repaired | repaired % |
|---|---|---|---|---|
| native-dub | 64 | 5,315 | 1,762 | **33.2%** |
| mixed | 194 | 16,540 | 4,325 | 26.1% |
| native-translation | 585 | 39,942 | 8,080 | 20.2% |
| none | 100 | 0 | 0 | — (skipped) |

Dub-role references are the most productive, translation-role the least: same model, same
gate, 13 points apart. And the 27 episodes that ran on `qwen3.5:4b` repaired 16.4% of anchored
targets versus 20–33% for `gpt-oss-120b` — a production-side hint that matches the bench (the
local 4B under-reaches).

## Supply

| pool | requests/day | notes |
|---|---|---|
| OpenRouter free | 1,000 | one bucket for the whole account; ~20/min |
| Google AI Studio free | 500 **per model** | gemini-3.1-flash-lite measured; several models ⇒ several buckets |
| Groq free | excluded | owner decision 2026-12-09 |

Realistic free supply with 4–6 Gemini models: **≈3,000–4,000 requests/day**.

## Coverage

| scenario | free coverage of the average day (5,300 calls) | of the peak day (33,700 calls) |
|---|---|---|
| one line per request | ~60% | ~9% |
| 5 lines per request (bench: 4.6×) | >100% | ~45% |

So free models are not a replacement for the paid model at peak; they are an **overflow
sponge**. At the average pace, batching plus a few Gemini buckets can absorb the whole repair
load. At a 388-episode sweep, roughly half still has to go to the paid model or run locally.

## Cost

`openai/gpt-oss-120b` at $0.09/M input and $0.36/M output, a repair request ≈ 600 input + 30
output tokens ⇒ ≈ $0.000065/line. 87 lines/episode ⇒ **≈ $0.006/episode**, ≈ $0.35/day at the
average pace and ≈ $2.20 on a peak day. The key's monthly usage (~$20) is consistent with a few
sweep days plus the other stages.

## What this implies

- **Batching is not optional.** It is the difference between 9% and 45% of a peak day. It is
  also the only free-side lever that scales linearly without new providers.
- **Local inference is the only unbounded zero-marginal-cost capacity.** 87 lines at ~1.5 s is
  ~2 minutes of GPU per episode; a 388-episode sweep is ~10 hours of GPU, competing with ASR
  and the other LLM users on the same 8 GB card.
- **The free lane's job is the overflow**, plus the review queue's proposals — not a wholesale
  replacement.
- **Any measurement must include the unanchored 25.8%**: a change that only improves anchored
  prompts leaves a quarter of the work untouched.
