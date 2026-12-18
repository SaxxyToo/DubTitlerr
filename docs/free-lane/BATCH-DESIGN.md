# Batching the repair stage — `REPAIR_BATCH_SIZE`

Implemented: `dubtitlerr/pipeline/repair_batch.py` builds one request per group and parses the
numbered reply; `repair.process` prefetches the next group and falls back to per-line requests
whenever a group fails. Off unless `REPAIR_BATCH_SIZE` >= 2 on an OpenAI-compatible backend.

Why: free tiers meter **requests**, not tokens. The bench measures a batch of ~4.6
consecutive lines per call at 81 requests instead of 370, keeping 22 of 37 word-changing
repairs (2.7x repair per request). At 1,000 requests/day that is 10 vs ~46 episodes of
capacity. The product currently sends one line per request.

## Where it plugs in

`dubtitlerr/pipeline/repair.py`, inside `repair()`:

1. `targets = [(i, c) for i, c in enumerate(conf) if is_target(c, gloss)]` — the work list.
2. Per card: reference selection → `skips_unanchored` → `prev_text`/`next_text` →
   `build_prompt(...)` → `llm(prompt)` → `glossary.correct` → `guard_accepts/accept_repair`
   → queue/resolve.

Batching touches only the middle: build N prompts, send one request, dispatch the N answers
into the existing per-card path unchanged. Everything downstream of the answer stays
identical, so the gate, the queue and every counter keep their meaning.

## Shape

```
REPAIR_BATCH_SIZE=5        # 1 (default) keeps today's behaviour byte-identical
REPAIR_BATCH_FORMAT=json   # json | numbered
```

Pre-pass per group of 5 consecutive *targets* of the same episode:

- build each prompt exactly as today (same reference policy, same prev/next context),
- ask for `[{"i":1,"line":"..."}, ...]`,
- store answers in `{card_index: text}`.

The main loop then uses `answers.get(i)` instead of `llm(prompt)` and records
`llm_calls += len(group)` (requests are what a free tier counts; the summary should expose
both `llm_calls` and `llm_requests`).

## Failure handling (the part that must not be hand-waved)

| failure | behaviour |
|---|---|
| group request fails (5xx/timeout) | fall back to per-line requests for that group |
| reply not parseable | fall back to per-line requests for that group |
| reply has fewer than N entries | missing lines fall back to per-line requests |
| one line's answer fails the gate | that line is rejected as today; the other four are unaffected |
| `finish_reason=length` on a group | re-ask that group with the remaining lines, then fall back |

A group is a transport optimization only: it must never change which lines pass the gate.

## Risks

- **Ordering and identity.** A JSON array position is not an identity. Validate `i` against
  the requested indices; never zip by position alone.
- **Context drift.** Batching replaces the ±1 line window with the group's own context; a
  model may rewrite a whole line to match a neighbour. The gate catches length/content
  changes but not style; the bench's per-line metrics are the check.
- **Prompt injection.** Lines are untrusted ASR text; keep the XML wrapping the reference and
  the "return only JSON" contract, and treat the reply as data.
- **Second pass.** The optional second pass runs per line today; batching must not silently
  change which lines get one.
- **Counters.** `unreachable`/`rejected_4xx` are per-call today; a group failure would
  otherwise count as N unreachable lines. Attribute the failure to the request, then let the
  per-line fallback decide the line-level counters.

## Test plan

1. `REPAIR_BATCH_SIZE=1` produces byte-identical results to today on a fixture episode.
2. A fake LLM that returns a shuffled/reordered array → lines are matched by `i`, not order.
3. A fake LLM that returns 3 of 5 entries → 3 lines use batch answers, 2 fall back.
4. A fake LLM that raises on the group call → all 5 lines fall back, no counter inflation.
5. A batch answer that the gate refuses → only that line is rejected.
6. End-to-end on an episode with `REPAIR_BATCH_SIZE=5` vs `1`: same admitted set within the
   measured quality loss (docs point to ~40% fewer per-line repairs).

## Bench evidence so far

- `tools/free_lane/batch_sweep.py` — 370 lines, qwen3.5:4b, 5-line groups: 43 admits / 22
  word-changing / 81 requests vs 60 / 37 / 370 single-line.
- gemini-3.5-flash-lite, same 370 lines: **81 requests instead of 370**, 44 admitted /
  **28 word-changing (7.6%)** vs 78 / 55 (14.9%) single-line, and name fixes held at 19 of 23.
  Per request that is 0.35 word edits against 0.15 — **2.3× more repair per call**, at about
  half the per-line rate. At a 500-request/day bucket: 500 one-line calls ≈ 75 word edits/day
  vs 2,285 batched lines ≈ 174.
- nemotron-3-ultra-550b, same 370 lines: 81 requests, 54 admitted / **31 word-changing
  (8.5%)** vs 77 / 50 (13.5%) single-line, 5 unparsed lines, name fixes 19 of 21. That is
  0.38 word edits per request against 0.14 — **2.8× more repair per request**.
- Across the three models measured (qwen 4B, gemini-3.5, ultra 550B) batching costs 37–49% of
  the per-line rate and returns 2.3–2.8× the repairs per request. It is a quota lever, not a
  quality lever.
- Batching STACKS with the scoped reference (ultra, 370 lines, all four cells measured):

  | mode | admitted | word-changing | name | borrow | requests |
  |---|---|---|---|---|---|
  | single-line, full ref | 77 | 50 | 21 | 27 | 370 |
  | single-line, scoped | 67 | 35 | 17 | 16 | 370 |
  | batch 5, full ref | 54 | 31 | 19 | 18 | 81 |
  | batch 5, scoped | 48 | 28 | 17 | **12** | **81** |

  The two levers compound: word-changing −44% and borrowing −56% against the single-line
  full-reference baseline, for 4.6× fewer requests.

  But most of the borrowing relief comes from batching itself. On gemini-3.5, 370 lines:
  single/full-ref 27 borrows → batch/full-ref **15** → batch/scoped **12**. So scoping is
  worth having when lines are sent one at a time, and adds little once they are batched —
  seeing five lines at once already stops the model from copying a neighbour's wording.
- Parse reliability: gemini 370/370 lines across 81 groups (zero failures); ultra 365/370
  (5 lines unparsed in the batch reply).
- Live stage, not just the harness: a 50-line bench episode through
  `python -m dubtitlerr.pipeline.repair` on a test host cost **14 HTTP calls — 9 batched, 5
  single-line** — after one group took a 429 and its five lines fell back per-line instead of
  failing the episode. 6 repairs applied, episode recorded `repaired`.
