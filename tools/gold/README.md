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
(Debian `wamerican`); without it the glossary falls back to a small built-in list and name
matching behaves unlike production.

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

## End-to-end repair harness

`e2e.py run` replays the real `repair.process` on a subset of episodes in a sandbox, with
translation tracks only as references (the dub captions are the answer key, so repair never
sees them). The backend and model come from `--set`, using the pipeline's own variables. A
local model costs nothing; a paid model needs the owner's approval, with the key exported in
the owner's own shell.

```sh
uv run --with rapidfuzz python tools/gold/e2e.py run --arm base --subset SUBSET.json \
    --candidates $GOLD_DIR/candidates.json --cache $GOLD_DIR/cache --db COPY.db --config SNAPSHOT \
    --set REPAIR_BACKEND=llamacpp --set REPAIR_LLAMACPP_URL=... --set REPAIR_MODEL=...
uv run --with rapidfuzz python tools/gold/e2e.py score --arms base,change --subset SUBSET.json \
    --cache $GOLD_DIR/cache --db COPY.db --scores $GOLD_DIR/scores.json
```

Run one arm on `main` and one on the branch under test (or with `--regenerate-glossary` when the
change is in the glossary pass), then score both. `score` prints word error per arm and, per
card, how many lines each arm helped, hurt or broke.
