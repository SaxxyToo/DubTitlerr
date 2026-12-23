# Ground-truth scorer and end-to-end repair harness

Measures how close DubTitlerr's text is to what the English dub says, using episodes whose
release carries the dub's own English captions as the answer key. Accuracy changes are judged
by these numbers (see `docs/PLAN.md`).

**Privacy.** The gold cache and the harness workspace hold subtitle TEXT. Keep them outside the
repo, in a directory only you can read (`mkdir -m 700`). The tools print counts only; never
paste their caches into issues or PRs.

**Inputs.** A local copy of `artifacts.db` with its `-wal` and `-shm` (never open it over NFS),
a config snapshot directory holding `glossaries/`, and read access to the media. Nothing is
written beside the media. Set `WORDLIST_PATH` to the same word list the container uses
(Debian `wamerican`); without one the glossary stops with an error.

**What counts as said.** Song lines and on-screen text are left out of the answer key
(`score.spoken_events`). Dub captions write notes, signs and episode titles in capitals, and nobody
says them. The rule reads only the captions. Scores made before it are not comparable: score both
runs again.

## Fitting the subtitle breaks

`fit_breaks.py` learns from the dub captions where one card ends and the next begins, and writes
`data/break_weights.json`. It prints how often it is right on each show with weights fitted on the other shows
only, so the number says what to expect on a new show. Run it again after a change to `breaks.facts`, or with
more captions:

```sh
uv run --with numpy python tools/gold/fit_breaks.py --db COPY.db --candidates $GOLD_DIR/candidates.json \
    --cache $GOLD_DIR/cache --write
```

## The gold set in the repo

`tools/gold/gold_set.json` is the gold set as a manifest: 257 episodes from 13 shows, each with
the caption track the scorer uses as its answer key. It holds **no subtitle text, show names,
file names or paths**. An episode is keyed by `show_key(show)` (a hash) and its episode code
(`S02E03`). Each of its English text tracks is recorded by stream index, codec, cue and word
counts and a keyed fingerprint (HMAC-SHA256) of the extracted bytes, together with the chosen `gold_index`, its
overlap with the transcript, and the subsets it belongs to (`wide` 52, `e2e` 26, `asr` 26).

To rebuild the identical set from a library that holds these releases, and prove it is
identical:

```sh
python3 tools/gold/manifest.py candidates --manifest tools/gold/gold_set.json --db COPY.db \
    --media-map /media=/where/you/mount/it --out $GOLD_DIR/candidates.json
python3 tools/gold/score.py extract --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache
python3 tools/gold/manifest.py verify --key $GOLD_DIR/manifest.key --manifest tools/gold/gold_set.json \
    --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache   # match N, differs 0
```

Verification requires one candidate and one matching cached answer key per manifest episode.
Missing, duplicate or unlisted episodes and missing references fail verification. Use the full
candidate list for this check before selecting a smaller experimental subset.

The fingerprint key lives beside the private gold cache (`$GOLD_DIR/manifest.key`, created by
`build`, owner-only) and never enters the repo. A plain hash of a release's own track would let
anyone holding the same release match it, so the committed values are useless without the key.

After the gold set changes (new episodes, a re-extract), regenerate the manifest with
`manifest.py build` (see its docstring) and commit it, so every scored number names the set it
was measured on.

## Workflow

```sh
export GOLD_DIR=/path/outside/the/repo        # mode 700
python3 tools/gold/score.py candidates --db COPY.db --media-map /media=/where/you/mount/it --out $GOLD_DIR/candidates.json
python3 tools/gold/score.py extract --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache
uv run --with rapidfuzz python tools/gold/score.py score --candidates $GOLD_DIR/candidates.json \
    --cache $GOLD_DIR/cache --db COPY.db --config SNAPSHOT --out $GOLD_DIR/scores.json
python3 tools/gold/score.py report --out $GOLD_DIR/scores.json
```

`score` reports word error per stage (A raw ASR, B before repair, C after repair, D shipped),
by model and by show, plus line-level targeting and repair counts and cue timing. Each
episode's caption track is shifted onto the audio when it is offset, and the comparison is
restricted to caption-time coverage. Numbers are read as words ("2" and "two" score the same).

It also prints, for each show: deleted, inserted and substituted words before repair and as
shipped, glossary-name errors, and correct words that repair damaged. Each block gives pooled
(every word counts once) and equal-weighted (every show counts once) rates, the change with a
95% paired bootstrap interval (whole shows resampled), results by reference condition, and the
worst episodes. Live repair saw the dub captions, so the library's own repair numbers are
leaky; judge repair changes with the harness below.

**Scoreboard.** The report ends with the four numbers of `docs/PLAN.md` section 1, per stage and
per show (`tools/gold/quality.py`):

1. **Words:** word error, as above (case and punctuation ignored).
2. **Names:** caption name words our text spells right. Names come from the captions themselves
   (capitalised mid-sentence, not in `WORDLIST_PATH`) plus the show's glossary, so a name the
   glossary lacks is still scored. One name written two ways counts as right when our spelling is the
   glossary's and the two differ only by an apostrophe, a long vowel or "tch" for "cch" (`same_names`).
   Word error still counts it.
3. **Punctuation and capitals:** on words that align exactly, sentence ends (`.` `?` `!`),
   question marks and commas as F1, and capital letters as share agreeing. Captions written in
   capitals are left out of the capitals figure. A missing word is a word error and is not
   counted again here.
4. **Presentation** (delivered files only): the share of cards meeting the timed-text rules
   (42 characters a line, 2 lines, 20 frames to 7 s, 2-frame gaps, no 3–11-frame gaps).

Before repair is scored on every episode. After repair and delivered are scored only where
lineage is verified. `e2e.py score` prints measures 1–3 for each arm; pass `--config` to add
glossary names.

**Text-version lineage.** The shipped (D) column is one lineage only when an episode's
`text-build` marker (the version its cards were built at) and its `done` stamp (the version
its delivered file records) agree. Where they differ, or either is missing, `score` withholds
the shipped column and the report counts the unverified episodes and breaks the delivered
column out per text version (issue #321). Timing, rankings and paired comparisons use only
episodes with a delivered score in the same version and verification group. A missing
delivery never borrows the repair score.
`--allow-mixed` delivers the column anyway for exploration; the report labels those numbers
UNVERIFIED LINEAGE.

**Exclusions and the no-worse check.** English originals (every audio track English) have no
dub, so they are excluded and counted. There is no final holdout any more (owner decision,
2026-12-20): every show is scored. Instead a change must not make any show clearly worse (plan
rule 3): `stats.clearly_worse` flags a show that gains at least 10 word errors amounting to at
least 0.5 points of its words. `e2e.py score` lists flagged shows per arm pair, and
`compare_runs.py` marks them `CLEARLY WORSE`.

## End-to-end repair harness

`e2e.py run` replays the real `repair.process` on a subset of episodes in a sandbox, with
translation tracks only as references (the dub captions are the answer key, so repair never
sees them). The backend and model come from `--set`, using the pipeline's own variables. A
local model costs nothing; a paid model needs the owner's approval, with the key exported in
the owner's own shell.

```sh
uv run --with rapidfuzz python tools/gold/e2e.py subset --candidates $GOLD_DIR/candidates.json \
    --cache $GOLD_DIR/cache --db COPY.db --out $GOLD_DIR/subset.json
uv run --with rapidfuzz python tools/gold/e2e.py run --arm base --subset $GOLD_DIR/subset.json \
    --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache --db COPY.db --config SNAPSHOT \
    --set REPAIR_BACKEND=llamacpp --set REPAIR_LLAMACPP_URL=... --set REPAIR_MODEL=...
uv run --with rapidfuzz python tools/gold/e2e.py score --arms base,change --subset $GOLD_DIR/subset.json \
    --cache $GOLD_DIR/cache --db COPY.db --scores $GOLD_DIR/scores.json
```

`subset` picks the standard set, blind to results: per dubbed show, the two episodes with
translation tracks whose stem hash sorts lowest, plus four episodes with no reference. English
originals are never picked.

**Isolation guard.** Before each episode, `run` finds the answer-key track and refuses to start
if that track, or a near-duplicate of it (normalised word-sequence similarity 0.85 or more),
would reach repair. Real translation tracks measured at most 0.63. The answer-key track index is
recorded per episode. Each completed episode gets an atomic output and summary checkpoint.
The private summary also fingerprints the reference events, output timing and words. A changed
reference or output stops scoring. Older summaries without this check require `--allow-mixed`
for exploration. Keep these private files with the run. Starting another run under the same
arm name clears the earlier output, so use a fresh name to keep it.

Each show gets the same breakdown before repair and for each arm. Check missing words,
substitutions and extra words separately. The table also gives the change in errors, name
accuracy, punctuation and capitalization. Reports use saved outputs without calling a model.

Run one arm on `main` and one on the branch under test (or with `--regenerate-glossary` when the
change is in the glossary pass), then score both. Arm names are restricted to simple path
components; run cleanup is confined to `<workdir>/e2e/<arm>`, and `score` stops if any arm is
missing an episode or summary, or if the arms used different reference-track identities for
an episode. Reference offsets are kept at full precision. It reports the headline block
(translation-reference episodes: the dub captions hidden, the translation track visible, as most
viewers have) and no-reference episodes separately. Each block gives pooled and equal-weighted word error per arm, paired
95% intervals (before to each arm, and first arm to each other arm), the show-by-show check, and per card how many
lines each arm helped, hurt or broke. It also gives net errors removed per attempted line, so
arms with different budgets compare fairly, and the worst episodes. An arm that changed the card
count is scored at episode level only and listed separately.

**No-subtitles row (#479).** Run an extra arm with `--no-subtitles`: repair gets no subtitle
track at all, as for a release that carries none. Score it beside a normal arm on the same
subset. It appears in the headline block marked `(no subtitles)`, so the two rows compare the
same episodes with and without the translation track. The reference-identity check skips such
arms, and refuses one that recorded a track.

**Run lineage.** `run` stamps a lineage record (`run_id`, `episode`, `stage` repair over
`parent_stage` conf, `text_version`, `at`) into every episode's `out.json` and the arm summary,
under one run id exported as `GOLD_RUN_ID` (generated when unset; `--set GOLD_RUN_ID=...` pins
it; local bookkeeping only). `e2e.py score` refuses to score records whose lineage text versions
are mixed or missing (`SystemExit: unverified lineage: ...`): a stage-to-stage delta across text
versions measures version drift, not the change under test. `--allow-mixed` scores anyway for
exploration and prints UNVERIFIED LINEAGE -- never tune on that output.

Each arm can have its own run ID. Within an arm, all episodes must belong to the same
run. Both the summary and the episode output record the arm and a fingerprint of the
source cards before any arm-specific glossary pass. Scoring checks the fingerprint
against the current database and checks that output and summary agree on the episode,
stage lineage, answer key and translation references. Rerun arms after changing the
source cards. Older outputs without a card fingerprint require explicit exploration.
A contradictory output and summary or a known source mismatch stops scoring even in
exploration mode. Resegmentation is allowed when each output text has a timing pair.

**Cached repair checks.** Routine scoring excludes stage comparisons for episodes where
the repair CSV or summary is missing or predates the generated cards, or a stored stage
document cannot confirm a successful repair. Their raw and generated scores and alignment
offsets remain available in JSON. An explicit exploratory run with `--allow-mixed` labels
the report. Timestamp ordering can disprove a shared run but cannot establish one.

## Answer-key-free signals

Most library episodes carry no dub captions, so nothing scores their text. `signals.py` reads an
artifact-store copy and reports, per show, signals that need no answer key: text source (caption
lane, transcript, or built before the lane), mean ASR word probability and the share of words
under 0.5, words per minute of audio, repair targets per 100 cards and the share of them with no
translation reference, failed or parked episodes, and, with `--media-root`, presentation (measure
4) on our delivered dialogue, read-only. Gold-set episodes form their own block, so the non-gold
block shows whether a gold result carried over (plan rule 3).

```sh
uv run --with rapidfuzz --with pysubs2 python tools/gold/signals.py --db NEW_COPY.db \
    --old-db OLD_COPY.db --candidates $GOLD_DIR/candidates.json \
    --media-root MEDIA --old-media-root ARCHIVE --out signals.json
```

With `--old-db`, a show is marked `DRIFT` when a signal moves the wrong way past its limit: low-
confidence share up 2 points, words per minute down 5%, targets per 100 cards up 3, presentation
down 1 point, or one more failed episode. The limits are starting rules, not fitted. `--media-root`
is the folder the pipeline sees as `/media`; episodes whose files have moved are counted as
missing, not scored. Counts only; no subtitle text.

## English-original rows and old caption-lane builds

English originals are scored in their own scoreboard block and never join the headline. The
caption lane was removed in #479: dub captions are the answer key only. An episode an older build
made from its captions (its `text-source` record says `dub-captions`) is left out of the scores
and counted as `built-from-captions` until the #450 re-run rebuilds it. `compare_runs.py --db
NEW_COPY.db` reports such episodes in their own block, so caption text never reads as a
transcript gain; an unreadable source record goes to a separate unknown group. A build with no
source record is a transcript build.

Use the same extraction cache and baseline `score.py` output for both deliveries. The comparison
reads the reference track index and time offset together from that output. It counts episodes
missing either field under `missing_scored_reference`. Regenerate older score files with the
baseline artifacts to include those episodes. Overlapping dialogue now counts as a gap fault,
so rescore both sides before comparing presentation percentages.


The selected caption check compares stored `caption-words` with delivered dialogue in order,
including capitalization, fillers and speaker labels. It ignores line wrapping and most
punctuation. Missing evidence is unverified. This check measures preservation after selection,
separately from the normalized comparison with the gold track. It does not block publication.
