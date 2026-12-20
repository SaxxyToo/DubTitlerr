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

- Batching quality on a 550B-class model (measured only on the 4B).
- Whether a batch reply can be parsed reliably enough to gate line-by-line at 5+ lines.

## 11. Final 370-line matrix (2026-12-09, every model on the identical lines)

| model | admitted | word-changing | word% | name | borrow | errors | s/line |
|---|---|---|---|---|---|---|---|
| **gemini-3.1-flash-lite** (free) | 90 | **62** | **16.8%** | **27** | 38 | 0 | 3.7 |
| gpt-oss-120b (paid, production) | 97 | 57 | 15.6% | 22 | 32 | 5 | 1.8 |
| **gemini-3.5-flash-lite** (free) | 78 | 55 | 14.9% | 23 | 27 | 0 | **0.6** |
| nemotron-3-ultra (free, no reasoning) | 77 | 50 | 13.5% | 21 | 27 | 0 | 1.6 |
| nemotron-3-ultra (reasoning low) | 61 | 34 | 9.2% | 21 | 27 | 7 | 28.2 |
| qwen3.5:4b local (full ref) | 60 | 37 | 10.0% | 17 | 24 | 0 | 0.6 |
| qwen3.5:4b local (scoped ref) | 56 | 27 | 7.3% | 16 | 13 | 0 | 0.6 |
| qwen3.5:4b local (no ref) | 51 | 21 | 5.7% | 11 | 0 | 0 | 0.6 |

Four findings that settle earlier questions:

1. **A free model is at parity with the paid production model** on substantive repairs — and on this
   sample gemini-3.1-flash-lite is ahead on both word-changing (16.8 vs 15.6) and name fixes
   (27 vs 22). Its cost is borrowing: 38 vs 32 admitted ref-copies.
2. **Reasoning is a dead lever for the free 550B**: 9.2% word-changing with effort-low versus
   13.5% with reasoning off, at 28 s/line.
3. **Speed spreads 6×** across models of equal quality: gemini-3.5-flash-lite at 0.6 s/line vs
   gemini-3.1-flash-lite at 3.7 s under the same concurrency. For a request-metered free lane,
   that is throughput, not comfort.
4. `gemini-3-flash-preview` is quota-starved (49 of 72 attempts → 429); its free tier is
   20 requests/day, so it is not a pool at all. `gemini-flash-lite-latest` is not a third
   bucket: its 429 names `model: gemini-3.5-flash-lite, limit: 500`, i.e. an alias.

**Scoped reference, full samples.** gemini-3.1-flash-lite, 370 lines: borrow 38 → **14**
(−63%), name fixes 27 → 21, word-changing 62 → 42. gemini-3.5-flash-lite, 370 lines:
borrow 27 → **9** (−67%), name fixes 23 → 15, word-changing 55 → 35 — the cheapest borrowed
line of any single-line configuration, at the cost of a third of its name fixes. Ultra, 370:
borrow 27 → 16 (−41%), name 21 → 17, word 50 → 35. When lines are batched, batching has
already cut most of that borrowing (3.5: 27 → 15), so scoping adds only 15 → 12.

**Live-pipeline check (test host, 50-line episode, `REPAIR_BATCH_SIZE=5`,
`REPAIR_REF_SCOPE=1`, free endpoint).** Wrapping the transport around a real
`python -m dubtitlerr.pipeline.repair` run: 50 targets, 6 repaired, **14 HTTP calls — 9
batched, 5 single-line**. One group hit a 429 and its five lines fell back to per-line
requests instead of failing the episode; the stage then wrote the repaired SRT and recorded
`repaired`. That is the first evidence for batching outside the harness and unit tests.

**Full-length episode (264 lines, real dialogue, free endpoint, batched 5, paced).** 53 batch
requests, zero failures, 24 repairs admitted, 270 s wall (1.03 s/line) — one episode of the
real library shape inside a single free bucket-hour, not a 50-line sample.

The first attempt at it, without pacing, was **refused**: 429s from the second minute on, five
consecutive failures, and the stage correctly declined to write an SRT it could not repair.
The free tier meters **~15 requests/minute** (14 succeeded in 28 s, then everything 429'd), so
`REPAIR_MIN_INTERVAL_MS` now paces outbound POSTs; 4500 ms (≈13/min) is the free-lane value.

**Fallback chain, drilled live.** Primary pointed at a closed port: 8 of 8 calls refused, 8 of
8 crossed to gemini-3.5-flash-lite, episode finished `repaired`. Each dead primary costs two
transport retries before the handoff, so the working endpoint belongs first in the chain.

## What an admitted repair actually is

517 admitted repairs across the recorded runs, split by the kind of change:

| kind | share |
|---|---|
| substantive (a word changed) | **54%** |
| punctuation or case only | **41%** |
| verbatim reference text | 5% |

It is tempting to call the 41% queue noise — the pipeline has a deterministic
`punctuation.restore()` before reflow, so why pay a model for it? Tested directly: the same 370
lines with the prompt's "you MUST fix punctuation and capitalisation" clause removed.

| 3.1 scoped, 370 lines | admitted | punct-only | word-changing | name | borrow |
|---|---|---|---|---|---|
| clause present | 80 | 38 | 42 | 21 | 14 |
| clause removed | 86 | **36** | 50 | 21 | 16 |

The clause is not the cause. The model repairs punctuation because the ASR text genuinely lacks
it, so those admissions are real work, not churn, and the instruction stays.

**What those 271 punctuation-only admits actually contain** (hand-classified by shape, shortest
lines read):

| shape | count | verdict |
|---|---|---|
| mark added mid-line (interjection/vocative commas, sentence splits) | 126 (46%) | legitimate, often the best repair in the line — `ah excellent work denji someone on the black market` → `Ah, excellent work, Denji. Someone on the black market.` |
| terminal mark added | 55 (20%) | legitimate — `i'm only smoking` → `I'm only smoking.` |
| mark removed | 43 (16%) | legitimate — an unbalanced leading quote: `"Please, ma'am.` → `Please, ma'am.` |
| mark changed in place | 41 (15%) | legitimate — a line-final comma becoming a period |
| `?` ↔ `.` / `!` (sentence type changed) | 6 + a few | **the only risky class**: a tone judgement the gate cannot verify from text (`Cerebral!` → `Cerebral?`, `Did you say something.` → `Did you say something?`) |

So the 41% is not noise and the earlier "queue noise" framing was wrong. The one thing worth a
reviewer's attention is the ~2–3% where the sentence TYPE changes, and those already land in the
queue; what is missing is a label on the entry saying so.

## What did not work

**Hybrid name routing** (`--name-model`): ordinary lines to 3.5 with a scoped reference,
name-suspect lines to 3.1 with the FULL reference. 370 lines, same gate:

| config | admitted | word | name | borrow | buckets used |
|---|---|---|---|---|---|
| 3.5 scoped | 60 | 35 | 15 | 9 | one |
| 3.1 scoped | 80 | 42 | **21** | 14 | one |
| hybrid | 63 | 40 | **15** | 12 | two |

No name recovery at all, and it costs a second bucket. The reason is in the name analysis
below: names are a property of the model, not of the reference.

**Where names come from.** The reference buys +8 name fixes over a scoped run, and **all 8 sit
on lines whose reference carries a name the line lacks** — none come from elsewhere. But a
text-only detector for those lines flags 73% of the corpus, far too loose to route on, while the
glossary-based check flags 19% and does not land on them. Conclusion: pick the model for name
coverage; treat the reference as a borrowing control.

## Batched 3.1 is the throughput winner

Full sample, all four shapes on the same 370 lines (365 scored for the 3.1 rows; Gemini returned
five 503s on the batched run):

| shape | requests | admitted | word | name | borrow | word per 370 |
|---|---|---|---|---|---|---|
| **3.1 batch 5 + scoped** | **81** | 68 | **37** | **21** | 17 | **37.5** |
| 3.5 batch 5 + scoped | 81 | 49 | 28 | 19 | 12 | 28.4 |
| 3.1 single-line + scoped | 370 | 80 | 42 | 21 | 14 | 42.6 |
| 3.5 single-line + scoped | 370 | 60 | 35 | 15 | 9 | 35.0 |

Batching on 3.1 keeps **88% of its single-line word quality (37 vs 42) and all of its name
coverage (21)** for 22% of the requests. On 3.5 the same trade keeps 80% of the words and loses
name coverage (19 vs 15 — this one gains, but the base is weaker). 3.1 batched is the shape to
run: it is the only configuration that is simultaneously the best on names, within 12% of the
best word count, and a quarter of the request cost.

**Full-length episode, live stage, same shape.** 264 lines → 53 batch requests, **zero failures**,
27 repairs, 235 s wall (0.89 s/line, ~15 episodes/hour on one free bucket). The earlier 3.5 run
of the same episode took 271 s for 24 repairs.

## Second show: precision on text that is already shipped

The CSM bench measures repair of ASR output. To ask the opposite question — does the model
invent work on subtitles that are already correct — 86 Eighty Six S01E01 was rebuilt as a bench:
input = the `.eng.dubtitles.srt` we shipped, reference = the episode's dub caption track
(`role=dub`), 370 lines, batched 3.1 + scoped. This show is a legitimate target: Japanese
original audio, English dub track.

| | |
|---|---|
| lines scored | 318 (52 × 503: the free tier was under load) |
| admitted | **38 (11.9%)** — 27 punctuation/case only, 11 word-changing |
| name fixes | 0 |
| borrows | 0 |
| pure tail truncations | **0** |

Every word-changing admit is a real defect the earlier pass left behind: split words re-joined
(`Pro cessor.` → `Processor.`, `I 'll` → `I'll`, `salv age` → `salvage`), a mis-heard idiom
(`Another clean bell of health.` → `Another clean **bill** of health.`), a garbled name
(`Glory to Son Magnolia` → `San Magnolia`), and an ASR run-on repaired
(`so take care not to-We 86 are in human, right?` → `So take care not to. We are inhuman, right?`).

So on valid output the model behaves: it neither invents repairs nor truncates lines. The
`tail_truncated` guard is NOT justified by this run (0 hits); it is justified by CSM, where real
ASR fragments produced 3 pure truncations in 610 admits (`have no clue what the fuck's going on,`
→ `have no clue what the fuck's`, dropping spoken words).

**A first attempt at this test used Blue Eye Samurai and was invalid** — that show is
English-original, has no dub, and should have no dubtitles at all. Its numbers are withdrawn; see
the library defect below, which is what that mistake surfaced.

## Library defect found by that mistake: dubtitles on English-original shows

Blue Eye Samurai and Afro Samurai are English-original (the owner's convention classes both as
`seriesType=standard` in a `anime-tv` folder). They should never carry dubtitles, yet the library
holds **13 sidecars across the two shows**:

| show | `.eng.dubtitles.srt` | `.dub.en.*` |
|---|---|---|
| Blue Eye Samurai | 8 | 8 |
| Afro Samurai | 5 | 7 |

`grep -rn "english_original\|original_language" dubtitlerr/` returned nothing before 2026-12-14: the
pipeline had no English-original guard, so a sweep would keep producing them. **Fixed** — see
below. The 13 existing files are parked by decision (not deleted).

## The guard

`generate.process()` now stops before any transcription when every audio track is English
(`media_select.english_original`), writing the stage outcome `english-original`. It is a PASSED
outcome, so a sweep records a legitimate skip instead of a failure that would block the mux.

- The probe is the one the pipeline already runs to pick the English track; no Sonarr lookup, so
  it holds for any library layout.
- An `und`/untagged track never counts as English: unknown is not English, and a lone untagged
  track is the `UND_AUDIO_AS_DUB` case rather than evidence about the show.
- A probe failure answered False (fail-open) at first; #307 changed it to **fail closed**: an
  unreadable track list skips the episode this pass and retries later, recording the reason —
  one ffprobe error must never let an English original through to repair and publish.

Tests: `tests/test_english_original.py` (4) + three `process()` cases in `tests/test_generate.py`.
