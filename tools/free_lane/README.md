# Free-lane repair bench

Measures LLM repair models against the **production prompt and the production gate**, with a
request budget in mind: free tiers meter requests per day, not tokens, so the harness tracks
calls per line as a first-class metric.

Two runners:

| file | what it does |
|---|---|
| `free_sweep.py` | one line per request; `screen` (spread sample) and `deep` (all anchored targets, episode round-robin) |
| `batch_sweep.py` | N consecutive lines per request, JSON-array reply, each line still scored by the gate |

`report.py` folds the rows into the table the model reviews use: admitted, **word-changing**
(the honest metric — punctuation/case restores are gate-admissible but are not repairs),
name-touch, ref-borrow, errors, latency.

## 1. Build the refs

The bench scores against anchored targets: ASR line + a different translation of the same
moment. `tools/bakeoff.py` writes those dumps.

```sh
python3 tools/bakeoff.py --conf "/media/…/Ep.dubtitles.conf.json" \
    --dump-refs refs/S01E01.json --refs-limit 50
```

Repeat per episode. `refs/glossary.json` is a copy of the show glossary (the prompt's name
list). Both live in `--refs-dir` (default `./refs`).

## 2. Run models

A model file is a JSON list; `model` is what the API is sent, `label` is what lands in rows
(use it to distinguish variants), and anything else is merged into the request body.

```json
[{"model": "nvidia/nemotron-3-ultra-550b-a55b:free", "label": "ultra",
  "max_tokens": 1200, "extra_body": {"reasoning": {"enabled": false}}}]
```

```sh
# one-off screen: every candidate, 10 spread lines of E01
python3 tools/free_lane/free_sweep.py --stage screen --models "$(cat models.json)" \
    --secrets ~/.config/dubtitlerr/secrets.json --limit 10

# deep: all 406 anchored lines, round-robin across episodes
python3 tools/free_lane/free_sweep.py --stage deep --models "$(cat models.json)" \
    --secrets ~/.config/dubtitlerr/secrets.json --max-lines 370 --workers 5 --per-min 17

# no reference at all (production's unanchored path)
… --stage deep --no-ref …

# reference only on name-suspect lines (REPAIR_REF_SCOPE=1 behaviour)
… --stage deep --ref-scope …

# five lines per request
python3 tools/free_lane/batch_sweep.py --models "$(cat models.json)" --group 5 \
    --max-lines 370 --out results/batch.jsonl
```

Rows append to `--out-dir/rows.jsonl`; a `(model, episode, idx)` already present is skipped,
so a run resumes where the quota stopped it.

## 3. Rate limiting

`--per-min` is a shared token bucket (OpenRouter free tier: 20 req/min, 1,000 req/day). The
runner stops cleanly on a per-day 429 and reports the remaining budget. Model files may carry
`"extra_body": {"reasoning": {"enabled": false}}`; providers that refuse it are retried once
without it.

## 4. Reading the results

```sh
python3 tools/free_lane/report.py results/rows.jsonl [model-name-for-a-hand-judge-dump]
```

`ship%` alone is misleading: `REPAIR_ACCEPT_PUNCT_CASE_ONLY` defaults on, so a line that only
gains a period counts as admitted. The `word` column is the substantive number; `borrow` is
admitted edits that import reference wording and are review work, not auto-ships.

## 5. What the 2026-12 run found

See `docs/free-lane/FINDINGS-2026-12.md`. Short form, 370 CSM S01 lines:

| model | admitted | word-changing | name-touch | borrow |
|---|---|---|---|---|
| gemini-3.1-flash-lite (AI Studio, free tier) | 24.3% | **16.8%** | 27 | 38 |
| nemotron-3-ultra-550b (OpenRouter free) | 20.8% | 13.5% | 21 | 27 |
| local qwen3.5:4b | 16.2% | 10.0% | 17 | 24 |

Packing five lines per request cut requests 4.6x and word repairs 41% on the 4B probe — 2.7x
more repair per request. Scoping the reference to name-suspect lines kept 94% of name fixes
while halving borrow (`REPAIR_REF_SCOPE=1` in the product).
