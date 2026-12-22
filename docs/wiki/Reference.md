# Reference

Information-oriented. Values, shapes and filenames, looked up rather than read.

Every default below is the value in the code, not the value in a compose example. Where a
default differs between modules, that is stated rather than smoothed over.

---

## Container

**Image:** pulled from GHCR, built by the release workflow from this repository's `Dockerfile`
(`ghcr.io/saxxytoo/dubtitlerr:<vX.Y.Z>`): endpoint ASR only, no model, no CUDA.

**Tags:** the release's git tag (`vX.Y.Z`), annotated, on the commit in `main`. Pushing it
runs `.github/workflows/release.yml`: the full CI gate re-runs, then the image publishes as
`:vX.Y.Z` and `:latest` -- two tags, one image. The `-lite` pair releases used to publish as well
was retired; a deployment still pinned to it fails its next pull with "manifest unknown". Hosts pull instead of building; the moving `:latest`
follows the newest release, never `main`. A locally date-suffixed tag
(`dubtitlerr:rollback-2026-11-19`) is the rollback slot for a same-version rebuild — see
[Cut a release](How-To-Guides.md#cut-a-release).

**Entrypoint:** `container_run.sh`, which starts three loops in one container:

| Loop     | Script             | Cadence                                   | Work                                              |
| -------- | ------------------ | ----------------------------------------- | ------------------------------------------------- |
| Generate | `gen_loop.sh`      | continuous, then `RESCAN_INTERVAL` idle   | GPU: mine, acquire, verify, transcribe            |
| Merge    | `merge_pass.sh`    | every `MERGE_INTERVAL`                    | CPU + LLM: repair, merge signs, mux, Plex refresh |
| Review   | `dubtitlerr/review/review_server.py` | restarts after `REVIEW_RESTART` s on exit | HTTP review UI                                    |

**Stage order within `gen_loop.sh`:** `dubtitlerr.pipeline.watch_queue` → `dubtitlerr.glossary.mine_glossary` →
`dubtitlerr.glossary.glossary_acquire` → `dubtitlerr.glossary.glossary_verify` → `dubtitlerr.pipeline.generate`

**Stage order within `merge_pass.sh`:** `dubtitlerr.pipeline.repair` → `dubtitlerr.pipeline.dub_signs_merge` →
`dubtitlerr.pipeline.mux` → `dubtitlerr.pipeline.plex_refresh`

Script stems are shorthand for the pipeline package: `generate.py` is `dubtitlerr/pipeline/generate.py`,
`common.py` is `dubtitlerr/core/common.py`, `glossary_*` live in `dubtitlerr/glossary/`, `review_*` in
`dubtitlerr/review/`, `settings_*` in `dubtitlerr/settings/`. The shells drive stages as
`python3 -m dubtitlerr.<sub>.<module>`.

`mine_glossary.py` bootstraps a show that has no `<Show>.json`: its sweep re-mines the show's
already-delivered episodes to create that first glossary (newest first, bounded to the most
recent episodes that carry a mineable English track), so a delivered show is never stuck
fileless. `--bootstrap` runs the same walk on demand (gen_loop never passes it) and refuses
when a glossary file already exists. See
[Bootstrap a glossary for a show that shipped without one](How-To-Guides.md#bootstrap-a-glossary-for-a-show-that-shipped-without-one).

A failed repair or signs stage skips mux for that episode. The episode is retried on the next
pass. See [Stage outcomes](#stage-outcomes).

**Stopping:** the entrypoint traps SIGTERM and SIGINT and does not forward them to the work. It
creates the stop flag file (`STOP_FLAG`, default `/tmp/dubtitlerr.stop`) and prints
`soft stop requested`. While the flag exists, no loop starts a new show, episode, glossary step
or mux. The unit already running finishes, then the container prints `soft stop complete` and
exits 0. The flag is deleted at startup, so a stale flag never stops a fresh run. What the fresh
run then does is decided by the persisted processing state (below), not by a hard-coded boot.
`docker stop` sends SIGKILL once its `-t` grace period is over (10 seconds by default), so set
`-t` above your longest single unit of work. Inside the glossary steps, `mine_glossary.py`,
`glossary_acquire.py` and `glossary_verify.py` also check the flag between episodes, terms and
escalation pairs. Releases up to 0.2.2 check it only before a glossary step starts, so an
acquire step runs to its end or to `ACQUIRE_TIMEOUT`.

The container runs as **root** so the pipeline can chown into a bind-mounted media tree:
`python3 -m dubtitlerr.pipeline.generate` writes each sidecar as `MEDIA_UID:MEDIA_GID`, and
`chown` needs `CAP_CHOWN`. The one image (`Dockerfile`) is endpoint ASR only and under 1 GB;
in-process Whisper is a source-checkout extra (`pip install -e ".[local]"`), not an image.

---

## Version

**Source of truth:** `dubtitlerr/__init__.py`, the `__version__` literal. One string, one file.
`pyproject.toml` declares `dynamic = ["version"]` and reads that attribute; `uv.lock` stores no
version for the project; `tests/test_version.py` fails if any surface below stops agreeing with it.

| Surface | What it shows |
| --- | --- |
| `python3 -m dubtitlerr --version` | `dubtitlerr X.Y.Z` — on the host, in the image, no network |
| Container boot log (`docker logs`) | `==== dubtitle-builder up dubtitlerr X.Y.Z …` and `#### gen_loop up dubtitlerr X.Y.Z …` |
| `GET /api/v1/system/status` → `version.app` | `"X.Y.Z"` (always a string; the field is no longer null) |
| Review page sidebar footer | `DubTitlerr X.Y.Z`, fetched from that route after sign-in |
| `docker inspect <image>` | `org.opencontainers.image.version`, `…revision` (git sha), `…title`, `…source` |

`version.transcribe_version` and `version.text_version` are a different thing: the pipeline's
output-contract stamps from `dubtitlerr/core/common.py`, which decide whether a change re-processes
already-processed episodes. A release that bumps either of them says so in its notes.

**Docker build arguments:** `DUBTITLERR_VERSION` (default `dev`) and `VCS_REF` (default `unknown`).
The image takes them; no image hardcodes the version, because a literal in a Dockerfile would
survive a bump and label the wrong release. The release workflow passes both from the tag and the
checkout (`version` = the tag minus its `v`, `revision` = the short sha), so a published image
labels itself correctly with no build command to remember.

**Cutting a release:** semver per [Cut a release](How-To-Guides.md#cut-a-release); the tag is
annotated (`vX.Y.Z`) and points at the merge commit on `main`.

---

## Staleness

An episode is **done** only when its stored `done` artifact matches the file on disk (size and
mtime), is current in both output tiers, and was produced by the decoder running today. Everything
else is stale and is regenerated the next time the pipeline reaches it.

| Signal in the stamp | Current value comes from | Stale when |
| --- | --- | --- |
| `transcribe_version` | `common.TRANSCRIBE_VERSION` | behind — audio → words changed |
| `text_version` | `common.TEXT_VERSION` | behind — anything after the word list changed |
| `asr_backend` + `asr_model` | `common.decoder_stamp_identity()` (`ASR_BACKEND`, then `ASR_MODEL` for the endpoint backend or `WHISPER_MODEL` for the local one) | different from today's, **or absent** |

**When to bump `TEXT_VERSION`.** One question decides it: *would re-running an already-processed
episode produce different output?* If yes, **bump** — episodes stamped at the old number carry
sidecars the current code would not produce, and only a bump asks for them to be re-decided. If the
change only affects episodes not yet processed, or touches no product code at all (tests, docs),
**do not** bump: a bump is a library-wide text re-pass and it should buy something.

It is not a judgement about size, and the tell is usually in the change's own justification. A fix
that cites existing library cases it intends to correct — *"across the store, N refusals of this
shape"* — is asking for those cases to be re-decided, which is a bump by definition. So is a
refusal-path change that salvages a **written** repair out of a refused reply: a card that was
previously left alone now carries a name fix, so a re-run differs. Conversely, a follow-up that
only adds tests and documentation changes nothing an episode would produce.

Bumping is also how a fix reaches the episodes that **already exist** rather than only the ones
processed after the deploy. Without it, a change that only matters to already-stamped episodes never
arrives — the fix sits dormant until some unrelated text-tier change forces the next re-pass.

The pin lives in `tests/test_common.py`: the pin test's docstring **and** its assertion, and the
convention with it is that `TRANSCRIBE_VERSION` must not follow a text bump.

A **model change is not a version bump.** Switching `WHISPER_MODEL` or `ASR_MODEL` changes the
transcript without changing the code, and the tier numbers cannot see it, so the decoder identity is
recorded in every new stamp and compared directly. A different model marks the episode stale in
**both** tiers — new words invalidate everything derived from them — which is the same shape as a
`TRANSCRIBE_VERSION` bump. Neither constant is raised for this: a bump would mark the whole library
stale at once, and a model change is an operator action, not a release.

**Grandfathering.** A stamp with no `asr_model`/`asr_backend` was written before the model was
recorded, i.e. by a decoder that is very likely not the one running now. It reads **stale**, not
"unknown, so assume fine" — that population is the gap this check exists to close (~200 episodes at
introduction). Moving back to a model an episode already recorded makes it current again: the
comparison is against the recorded identity, not a one-way ratchet.

**No bursts.** Staleness only marks the episode; nothing rebuilds it here. The generate loop walks
the watch-queue order file, so a library-wide model change re-transcribes the shows actually being
watched, one sweep at a time. A watched show does regenerate in full, because a subtitle track's
value is in the episodes ahead of the viewer. To rebuild a single episode or show on demand, use a
review request (`generate` scope) — a full-library rebuild is never automatic.

`stamp_valid()` is still exactly "nothing stale", so every existing caller keeps its meaning:
generate skips a stamped episode, mux treats it as delivered, `tools/export_subtitles.py` exports it.
The one behaviour worth knowing: on an install that predates the model field, those callers will see
the whole library as stale until each episode is regenerated once.

---

## Processing state and controls

The app can be **up without touching the library**. That is the boot default: starting the
container brings up the review UI and API, and processing waits for an explicit Start.

The state is one tiny JSON file in the config volume, so it survives a recreate:

`$CONFIG_DIR/processing.json` (`PROCESSING_STATE_FILE` overrides the path):

```json
{"state": "paused", "by": "user:alice", "at": "2026-11-19T18:02:11Z"}
```

| State     | What the loops do                                                                                                                                                    |
| --------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `running` | Work at the normal cadence.                                                                                                                                          |
| `paused`  | Finish the unit in flight (show, sweep, stem, term), then hold at the boundary, polling every `PROCESSING_POLL_INTERVAL`. UI and API stay up. Nothing is killed.       |
| `stopped` | The existing soft stop: persist `stopped`, write `STOP_FLAG`, drain the unit, exit the container. With a restart policy the UI returns idle; Start resumes.            |

**Boot honors the file.** `container_run.sh` writes `paused` only when the file is missing (by
`boot`), then starts the loops. A stored `running` behaves like earlier releases; `paused` and
`stopped` start no sweep and no merge pass but keep the review server. A corrupt or unknown file
is read as `paused`. A missing file is `paused` for the app; a stage run directly outside the
container with no state file keeps working, because there is no app boot to honor.

**Controls.** Settings → General shows the current state, who changed it and when, with Start /
Pause / Stop for an admin. The same transitions are available as API routes:

| Method | Path                     | Role   | Effect                                            |
| ------ | ------------------------ | ------ | ------------------------------------------------- |
| GET    | `/api/system/processing` | `user` | Current state, `by`, `at`, and whether it is the boot default |
| POST   | `/api/system/start`      | `admin` | Persist `running`; clear a stale `STOP_FLAG`; 202 |
| POST   | `/api/system/pause`      | `admin` | Persist `paused`; 202                              |
| POST   | `/api/system/stop`       | `admin` | Persist `stopped`; write `STOP_FLAG`; 202         |

The `/api/v1` command endpoint carries the additive commands `system.start`, `system.pause` and
`system.stop`; `GET /api/v1/system/status` reports the same `processing` object.

**Host-side, with the container down.** The deploy flow should set `paused` before a recreate:

```sh
python3 -m dubtitlerr.core.processing_state pause --config-dir /path/to/config --by deploy
python3 -m dubtitlerr.core.processing_state show --config-dir /path/to/config
```

`init` writes `paused` only when no file exists; `start`, `pause` and `stop` are the same
transitions as the API. `--stop-flag PATH` lets `stop` also write the flag outside the container.

**Boundary points.** Generate holds before a sweep, before each show and while idling; merge
holds before each stem; glossary verification holds before each term. A request that was
running when a stop arrived is re-queued exactly as before.

Notifications for state changes are deliberately not emitted: the state file and the Settings
panel are the reporting surface, and a notification failure must never be able to affect the
control path.

---

## Worker coordination and interrupted sidecar delivery

Run one worker per library. The supervisor claims the config directory before clearing
the stop flag. Generation, merge, mux and the presentation and restoration sweeps also
take a nonblocking advisory lock on the open video while they work. A busy episode waits
for another pass. The video is opened read-only for locking, and process exit releases
the lock. This requires compatible filesystem locking across mounts. Copies, a replacement
inode and independent stores do not share a durable record of work.

In sidecar mode the artifact store temporarily holds a `sidecar-pending` record with the
previous subtitle, file metadata and the new delivery identity. Keep this store private.
The working subtitle remains available until publication commits. An interruption before
the delivery stamp commits allows the next pass to restore the previous subtitle and retry.
After the stamp commits, recovery finishes cleanup. If the destination has changed independently,
the worker refuses recovery and preserves the evidence. Inspect the working file, delivered
file and stamp together before intervening. Never clear pending records as ordinary cache data.
This recovery applies to external subtitles only. Embedded video delivery has separate recovery rules.

## Per-episode files

Only three things belong beside the video: the media itself, the delivered subtitle
(`.eng.dubtitles.srt` / `.eng.dubtitles.ass` — the house name; there is no deployment
override by default), and while an episode is being built its working copy
(`.eng.dubtitles.srt.work` / `.eng.dubtitles.ass.work`). The `.work` extension is one no
player or library scanner reads, so a raw transcript is never offered to a viewer, and the
delivered file changes only at publish, when the finished working file replaces it in one
atomic rename (#429). A rebuild leaves the delivered file in place until then; publishing a
different extension than last time removes our previous house-named file. A sourced dubtitle beside the video
(`<stem>.dub.en.<ass|srt>`) belongs to another lane: the pipeline never writes, renames,
parks, adopts or counts it as ours, and sidecar delivery refuses rather than replace a
foreign file already at its destination (keeping our assembled artifact for a retry).
Sidecar publication applies the same `has_room` low-disk preflight as mux mode (returns
`skip-no-room`, keeping our assembled artifact for a later pass), installs the video's owner
and the group-writable `0664` mode, and rolls the rename back if the stamp write fails. A
house-named destination is always ours. For a custom `SIDECAR_SUFFIX`, the sidecar stamp
records the delivered file name, size and SHA-256 and authorizes replacing only that exact
file (an old stamp without output identity refuses rather than overwrite an unrelated file).
An episode in flight when #429 was deployed has its working copy at the house name; the
merge pass copies it to the `.work` name once (never moves it) unless the episode is
delivered or its stamp is from an older version.
the central store described under [Internal artifact store](#internal-artifact-store-p39), and
a kind stays in this table only until its writer and every reader are migrated in the same
change. The merged `.ass.work` is published as `...eng.dubtitles.ass`, so it shows up as the Dubtitles track with signs included. If the sidecar came from subgen with `SKIP_IF_EXTERNAL_SUBTITLES_EXIST`, replacing the `.srt` with the merged `.ass` does not trigger a re-transcribe loop.

| Suffix                           | Written by                                                   | Read by                                      | Contents                                                                                                            |
| -------------------------------- | ------------------------------------------------------------ | -------------------------------------------- | ------------------------------------------------------------------------------------------------------------------- |
| `.eng.dubtitles.srt.work`        | `generate.py`, `repair.py`, `review_apply.py`                | `dub_signs_merge.py`, `mux.py`               | Working copy: the dialogue transcript from the dub audio                                                            |
| `.eng.dubtitles.ass.work`        | `dub_signs_merge.py`                                         | `mux.py`                                     | Working copy: dialogue plus signs, songs and credits                                                                |
| `.eng.dubtitles.srt` / `.ass`    | `mux.py` (sidecar publish only)                              | players, re-pass stages                      | The delivered subtitle                                                                                              |
| `.muxtmp.mkv.recovered`          | `mux.py`                                                     | you                                          | The complete muxed file that failed copy kept. The store's `mux-recovery` row names its path                        |
| `.dubtitles.mux.log`             | `mux.py`                                                     | -                                            | Tracks dropped, defaults set                                                                                        |

### Internal artifact store (P39)

Every `.dubtitles.*` file in the table above (not the `.eng.dubtitles.*` deliverables) is an
internal artifact. They live in one SQLite database in the config volume:

    $CONFIG_DIR/artifacts.db          (mode 0600, WAL; $ARTIFACT_STORE overrides the path)

Schema: `artifacts(stem, kind, payload, meta, updated_at)`, primary key `(stem, kind)`. `stem`
is the episode path without its extension — the same key the pipeline already uses for
`common.out_for` — and `kind` is the suffix class (`conf`, `words`, `stages`, `done`,
`unresolved`, …). There is no service to run and no port to open.

**Format versions and compression.** The store records its on-disk format in `PRAGMA user_version`.
Format 2 stores any payload of 1 KiB or more zlib-compressed (behind a short marker) when that
saves at least a tenth; small rows such as stamps and stage records stay plain, so the `sqlite3`
CLI can still read them. Every reader in `artifact_store` returns the original bytes, and tools
that query a copy of the store with their own SQL decode with `artifact_store.decode_payload`.
On start the pipeline upgrades an older store in place without rewriting rows, and refuses a
store written by a newer format instead of misreading it.

Rows written before format 2 stay plain until you compact them. On a production-sized copy
(15,667 rows) compaction rewrote 9,825 rows in about 8 s and shrank the file from 561 MB to
112 MB. Reads of the largest kind (`words`) went from about 0.05 ms to 0.6 ms; writes spend
about 5 ms compressing a 350 KB transcript. Rows are rewritten in batches of 200, each its own
short transaction, so the pipeline can keep running; a row another writer changes meanwhile
is left to that writer.

```bash
python3 -m dubtitlerr.core.artifact_store version                    # store format and the code's format
python3 -m dubtitlerr.core.artifact_store compact                    # dry run: rows and bytes it would change
python3 -m dubtitlerr.core.artifact_store compact --apply --vacuum   # rewrite, then return the freed space
```

`--vacuum` rebuilds the file to hand the freed pages back to the disk. It needs free space
about the size of the store and briefly blocks writers, so run it while the pipeline is paused.

**Rolling back past format 2.** Code from before format 2 reads a compressed row as damaged
and treats it as absent, which would send those episodes back through transcription. Before
rolling back to such a version, stop the pipeline and run
`python3 -m dubtitlerr.core.artifact_store expand --apply` with the current version: it stores
every row plain again and marks the store format 1.

**`artifacts.db` is the one file that must be in the config-volume backup.** Before P39 the
per-episode state lived beside the media, so a media-tree backup carried it; now a media backup
carries only the media and the delivered subtitles. Losing the config volume costs a full
re-transcription of every episode and destroys the review-queue evidence. `deploy/dubtitlerr-config-backup.sh`
(systemd `deploy/dubtitlerr-config-backup.{service,timer}`) snapshots the config volume daily and
takes the store through `sqlite3 ".backup"`, which is consistent while the pipeline is running —
a plain `cp` of a live WAL database needs its `-wal`/`-shm` pair and can still tear. To restore,
stop the container, put the snapshot's `artifacts.db` back as `$CONFIG_DIR/artifacts.db`, and
start it; the rows are the episode state.

Why: the media tree used to carry 11–13 artifacts per episode (~8,477 files, 316 MB, measured
2026-11-22). It is NFS-backed, so each entry also costs scan, sweep and backup metadata
traffic. The store keeps the same information with one file in an already-persisted volume.

Kinds that used to sit beside the video now live only here:

| Kind     | Old suffix             | Written by                                                   | Read by                                               | Contents                                                                                          |
| -------- | ---------------------- | ------------------------------------------------------------ | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------- |
| `done`   | `.dubtitles.done`      | `common.write_stamp` (`mux.py`, migration tools)              | `generate.py`, `mux.py`, `review_*`, `tools/*`        | Completion stamp: muxed size, mtime, tier versions, decoder identity (`asr_backend`, `asr_model`)  |
| `stages` | `.dubtitles.stages.json` | `repair.py`, `dub_signs_merge.py`, `mux.py`, `merge_pass.sh` | `merge_pass.sh`, `mux.py`, `review_status.py`         | One outcome per stage (repair, signs, mux). See [Stage outcomes](#stage-outcomes)                  |
| `words`  | `.dubtitles.words.json` | `generate.py`                                                | `generate.py`                                         | Per-word confidences and audio duration, plus the decoder identity (`backend`, `model`) it was produced under; lets a text-tier re-run skip the GPU |
| `conf`   | `.dubtitles.conf.json` | `generate.py`, `repair.py`                                   | `repair.py`, `glossary_acquire.py`, `recreate_srt.py`, `review_*`, `unresolved.py`, `mux.py` | Per-cue `avg_logprob` and `no_speech_prob`, the decisions every repair-stage reader shares |
| `qc`     | `.dubtitles.qc.json`   | `generate.py`                                                | `mux.py`                                              | Quality counters, cps quantiles, layout violations, and duration flags (schema version 5: overlong and drip_chain) |
| `cuts`   | `.dubtitles.cuts.json` | `generate.py`                                                | `generate.py`                                         | Scene-cut cache for the sign/song timing pass, keyed by the video's own fingerprint                |
| `silence` | `.dubtitles.silence.json` | `generate.py` (`silence_regions`)                        | `generate.py`                                         | Measured dub-audio silence regions (ffmpeg `silencedetect`, noise=-30dB d=0.25) on the words' timeline, keyed by the source file's fingerprint (path+size+mtime); feeds the silence-anchored card decomposition. Born in the store — it never sat beside the video |
| `repair.csv` | `.dubtitles.repair.csv` | `repair.py`                                            | `artifact_store get` / `export` (audit)               | Audit trail: original, repaired, reference, latency                                               |
| `repair-summary` | `.dubtitles.repair-summary.json` | `repair.py`                                 | `repair.py` (prior-repairs guard), `mux.py`, `review_status.py`, `tools/reclaim_orphans.py` | Targets, repaired, skipped, latency, model, rules, and `anchor_mode` |
| `unresolved`          | `.dubtitles.unresolved.jsonl`            | `unresolved.record` (`repair.py`, `punctuation.py`, `restoration.py`) | `unresolved.py`, `review_server.py`, `review_requests.py`, `review_audit.py`, `queue_hygiene.py`, `tools/*` | Rejections awaiting human triage (the review queue), one JSON object per line |
| `unresolved.counters` | `.dubtitles.unresolved.counters.json`    | `unresolved.record`                                          | `unresolved.metrics`, the queue hygiene digest        | P33 per-day/per-class counters and the sampling state                                             |
| `unresolved.audit`    | `.dubtitles.unresolved.audit.jsonl`      | `unresolved.expire`/`enforce`/`undo_expire`                  | `review_audit.py` (`/api/audit`, undo)                | The bounded expiry/queue-bound/undo ring (P33)                                                    |
| `gate-fix`   | `.dubtitles.gate-fix.json` | `gate_fix.py`                                             | `gate_fix.py` (`--parked`, park signature), `merge_pass.sh` | One attempt record per gate-fixer run: fails before/after, actions, corrections, music cues dropped |
| `parked`     | `.dubtitles.parked.json`   | `gate_fix.py`                                             | `gate_fix.py` (`--parked`)                            | The refusal a give-up stands for, the attempt stamp, and the glossary fingerprint; keeps the episode parked until something changes |
| `restoration` | `.dubtitles.restoration.json` | `restoration.py`                                      | `restoration.py` (epoch), `presentation.py`           | Restoration epoch, fingerprint and counters; a stale/missing stamp means the pass re-runs |
| `presentation` | `.dubtitles.presentation.json` | `presentation.py`                                    | `presentation.py` (epoch)                             | Presentation epoch, outcome and card counters                                                                 |
| `fail`       | `.dubtitles.fail`          | `generate.py`                                             | `generate.py`, `review_requests.py`, `review_status.py`, `merge_pass.sh`, `tools/reclaim_orphans.py` | Poison marker while an episode is in flight / after a hard crash. See [Crash-marked episodes](#crash-marked-episodes) |
| `crash`      | `.dubtitles.crash.json`    | `generate.py`                                             | `review_requests.py`                                  | Exception type, message and time from that crash; read by the `crash-marked` listing            |
| `no-speech`  | `.dubtitles.no-speech`     | `generate.py`                                             | `generate.py` (scope report, retry suppression)       | Endpoint gave up after the attempt limit: attempts, exception, message and time                   |
| `mux-recovery` | `.dubtitles.mux-recovery` | `mux.py`                                                  | `mux.py`                                             | Written when a failed cross-device copy may have damaged the episode. While the row exists, mux refuses that episode |
| `quality`    | store-only             | `episode_quality.record_episode_quality` (`mux.py`)          | `review_api_v1` (`/api/v1/quality`), `episode_quality` | Per-episode quality report: deterministic metrics, findings and provenance, keyed by artifact revision and policy digest. See [Episode quality report](#episode-quality-report) |
| `quality.evidence` | store-only       | `episode_quality.record_episode_quality` (`mux.py`)          | `episode_quality.recompute_quality`                  | Normalised cue + evidence snapshot so a policy-only change re-evaluates without the sidecar or ASR                     |

`quality` and `quality.evidence` are **store-only** kinds (`artifact_store.STORE_ONLY_KINDS`):
derived, regenerable reports with no beside-media filename, so import/export/sweep skip them.

A parked artifact is the previous generation of a live kind, kept under `<kind>.parked` while a
rebuild runs (`artifact_store.park`/`unpark`). The live row is deleted so nothing serves the
superseded payload; a failed rebuild leaves the old payload one call from being restored, and no
`.stale` file is written beside the media.

The `done` payload is byte-identical to the old file, so `stamp_valid` decides exactly as it
did: a size or mtime mismatch, an older tier, or another decoder reads stale. The
`repair.csv` and `repair-summary` payloads are the old CSV and indented JSON text byte for
byte, so `prior_repairs` still refuses to overwrite shipped repairs on the same evidence. No
code reads the old beside-media file any more; `import --apply` is the only route from an
existing file into the store, and `export --apply` writes it back out.

One CLI, `python3 -m dubtitlerr.core.artifact_store`, owns storage and migration. Every
mutating subcommand is a **dry run unless `--apply` is passed**:

| Subcommand | Purpose |
| ---------- | ------- |
| `sweep ROOT` | Remove the orphan classes from the media tree: `*.stale`, `*.bak` (including `*.pre-gate-fix.bak`), `*.dubtitles.mux.log`, `*.dubtitles.mux-recovery`, `*.dubtitles.fail.archived-*`. Never touches a deliverable |
| `import ROOT` | Copy every internal artifact under `ROOT` into the store, then remove the file. Idempotent: a second run imports nothing. A crash mid-run can only duplicate, never lose |
| `export [ROOT]` | Write store rows back out as `<stem><suffix>` files, byte for byte. The reversibility belt; rows are kept |
| `census ROOT` | Count artifacts in a tree and in the store |
| `stems --kind K [--root R]` | Print the stems holding one kind — the shell loops' replacement for `find -name` |
| `has / get / put / delete / kinds` | Existence check, payload to stdout, payload from stdin, remove one row (`delete` — how an operator resolves a `mux-recovery` or `fail` marker), and the kinds one stem holds |

`import --apply` is the point of no return for files; run `export --apply` to undo it. Run
`sweep` before `import`, so junk is deleted rather than migrated.

A `.stale` suffix is appended to prior-version working files during a version upgrade, e.g.
`.eng.dubtitles.srt.work.stale`; the delivered file stays until the rebuild publishes (a
forced redo is the exception and parks it as `.eng.dubtitles.srt.stale`). The stored `done` artifact is the only already-done signal: an embedded Dubtitles track alone does not count, so episodes muxed before stamps existed regenerate on the first sweep. Run `scripts/migrate_write_v1_stamps.py` first (dry run by default, `--apply` to write); it writes `done` rows into the store, never touches media, and never overwrites an existing stamp.

Per **show** rather than per episode: `.lastrun.json` and the glossary's
`.acquire-cache.json`.

Beside each glossary: `<glossary>.json.lock` (an advisory lock; the file is harmless to delete),
`<glossary>.json.review-pending` (answers a human gave while a stage held the lock, applied at the next `--review`)
and `<glossary>.json.review-pending.bad` (a pending file that did not parse; kept, never trusted).

### Crash-marked episodes

`generate.py` writes a `fail` row (kind `fail`, formerly `<stem>.dubtitles.fail`) in the
artifact store before it starts transcribing an episode and removes it once that episode's
words are written. A process killed hard — a redeploy, a restart, a power cut — leaves the row
behind, and every later pass refuses that episode (`skip-prior-crash`). Stopping the container
softly no longer leaves one (0.2.2 and later), so a marker left by a kill means the episode
needs one recovery step.

A request whose scope contains a marked episode is filed **failed**, never "done with a gap": the
episode has no transcript, and calling the request done would hide that. Its message names the
blocked episodes and the remedy, and `crash-marked` is the listing the message points at:

```sh
python3 -m dubtitlerr.review.review_requests crash-marked [LIBRARY_ROOT]
python3 -m dubtitlerr.review.review_requests clear-crash [--root LIBRARY_ROOT] EPISODE [EPISODE ...]
```

`crash-marked` queries the store once, prints one `<stem>` per live `fail` row (tab, then the
exception from the `crash` row when generate recorded one) and writes nothing. `clear-crash`
deletes the `fail` row for each episode it is given — the stem, the video path, or the old
`<stem>.dubtitles.fail` filename all name the same row — and keeps the `crash` record as
history. `LIBRARY_ROOT` defaults to `ANIME_ROOT`; removal is confined to that root and only ever
deletes a `fail` row, so a mistyped path cannot delete media. After clearing, the next request
(or the next sweep) processes the episode normally.

There is no file to remove by hand. To clear one marker directly, use the store CLI (it defaults
to `$CONFIG_DIR/artifacts.db`, or `$ARTIFACT_STORE` when set):

```sh
python3 -m dubtitlerr.core.artifact_store --store "$CONFIG_DIR/artifacts.db" has    --stem "<stem>" --kind fail
python3 -m dubtitlerr.core.artifact_store --store "$CONFIG_DIR/artifacts.db" delete --stem "<stem>" --kind fail
```

`has` prints nothing and exits 0/1; `delete` exits 0 when it removed a row and 1 when there was
none — the same answer `clear-crash` gives, without the library-root guard, so prefer
`clear-crash` for a mistype-prone path.

### Review queue entries

The `unresolved` artifact holds one JSON object per line. Entries stay in the log after they
are resolved; the review view filters them. Keys: `stage`, `reason`, `original_text`,
`proposed_text`, `avg_logprob`, `resolved`, and since this release `guard` (the check that refused
a repair) and, for dismissed entries, `dismissed` and `changes`. A repair entry whose card had an
anchored reference also carries `ref_role`, `ref_provenance` and `ref_track_title`; its
`reference` holds at most 300 characters. See [Repair references](#repair-references).

| Reason                   | Stage       | Meaning                                                                                                                                                                                    |
| ------------------------ | ----------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `no_reference`           | repair      | No fansub anchor overlapped the card. Not in the primary view                                                                                                                              |
| `rejected_guard`         | repair      | The model proposed an edit and `accept_repair` refused it. `guard` names the check: `length_ratio`, `fits_card`, `invents_name`, `vouched_name`, `ref_borrow`, `terminal_punct`, `negation_flip`, the cue-flow style labels `style:continuation-break` / `style:tone-flattened` / `style:continuation-cap`, and others |
| `rejected_name_invented` | repair      | The model substituted a proper noun that is in neither the glossary nor the original                                                                                                       |
| `rejected_name_part`     | repair      | The repair added or dropped part of a multi-word name the line already had a piece of                                                                                                      |
| `decision_unfittable`    | repair      | A human verdict whose text does not fit the card. The transcript text stands and the reviewer is told                                                                                      |
| `llm_empty`              | repair      | The model answered with nothing                                                                                                                                                            |
| `rejected_guard`         | punctuation | The punctuation-restore stage's own guard refused a proposal                                                                                                                               |

A rejected repair that changes more than `REPAIR_AUTO_DISMISS_WORDS` words carries
`"dismissed": true` and a `changes` count. The review page's default view and
`unresolved.pending(primary_only=True)` skip it; the all-reasons view and the command-line `--all`
show it. A stored human verdict is looked up before any guard runs, so dismissing never overrides one.

---

## Stage outcomes

The episode's `stages` artifact holds one record per stage (`repair`, `signs`, `mux`). Each
record has an `outcome` and a `detail`. For example, an episode that mux refused because of a
recovery marker has this mux record (the other stages are left out):

```json
{"mux": {"outcome": "crashed", "detail": "recovery-pending"}}
```

A stage writes its record when it returns. `merge_pass.sh` clears a stage's record before it
runs that stage again, so an old failure never stands in for a new result. A run that dies
mid-stage leaves a `crashed` record.

| Outcome                                                                                   | Counts as | Meaning                                                                                                           |
| ----------------------------------------------------------------------------------------- | --------- | ----------------------------------------------------------------------------------------------------------------- |
| `ok`                                                                                      | passed    | The stage finished                                                                                                |
| `no-video`                                                                                | passed    | There is no media file for the stem                                                                               |
| `english-original`                                                                        | passed    | Every audio track is English, so the show has no dub and gets no dubtitles; generate stops before transcribing, and mux refuses to publish a sidecar made before that check |
| `probe-failed`                                                                           | failed    | The English-original probe could not answer (ffprobe error/unknown). Fail closed (#307): the episode is skipped this pass and retried later, never processed on an unreadable track list |
| `no-reference`                                                                            | passed    | Older records only. Nothing writes it any more                                                                    |
| `refused`                                                                                 | failed    | Repair declined to overwrite repairs that already shipped. The `.srt` on disk is raw speech recognition           |
| `stopped`                                                                                 | failed    | Repair saw a soft stop between two targets and quit before it rewrote the `.srt`. The next pass runs repair again |
| `crashed`, `timeout`, `unwritable`, `backend-unreachable`, `extract-error`, `build-error` | failed    | The stage failed for the reason in its name                                                                       |

A failed outcome blocks mux for that episode. The merge pass prints a `skip mux:` line for each
episode it holds back and reports `MERGE PASS INCOMPLETE` at the end. That includes an episode
repair stopped for a soft stop: the next pass clears the `stopped` record and repairs it again.

**The publish gate, and what happens after it refuses.** Before mux the merge pass runs
`dubtitlerr.pipeline.publish_gate` on the assembled sidecar. It refuses a file that does not cover
the episode, is not punctuated as text, does not fit the screen (more than 46 characters on a line,
more than 88 characters a card, or more than 7.5 seconds per card), or still contains a name the
show's glossary calls a mishear. A refusal is not a dead end: `dubtitlerr.pipeline.gate_fix` makes one
deterministic, model-free repair attempt — re-wrap an over-long line, split a card at a word,
sentence or clause boundary, or end an over-duration card where its own spoken words end — then
the gate is re-run on the file it wrote. If it passes, delivery continues normally. If it does not,
the episode is parked exactly as before (mux stage `refused`, a `skip mux:` line, counted in
`MERGE PASS INCOMPLETE`) and an `episode.refused` notification names the finding, once per distinct
refusal. The attempt is recorded in the `gate-fix` artifact (cards touched, before/after
duration and length, outcome) and as the `gate_fix` stage record; an episode that already passes
is not touched at all. `GATE_FIX=0` disables just the attempt.

With the publish gate enabled, the merge loop passes the approved subtitle format and
SHA-256 digest to the publisher for this episode only. A successful repair requires a
fresh approval. Sidecar delivery checks the bytes it installs. Embedded delivery runs
mkvmerge on a private copy of the approved bytes and checks the working file again
before replacing the video. A mismatch records `subtitle-changed-after-gate` and leaves
the episode for another pass. Direct mux invocations and `PUBLISH_GATE=0` bypass this
handoff.

When both working files exist, the gate, fixer and mux all prefer the ASS. Invalid UTF-8,
incomplete SRT blocks and truncated ASS events in a working file stop evaluation. The gate
also refuses empty cards or timestamps outside the range `0 <= start < end`, including
nonfinite values. A second SRT timestamp line inside a card indicates a missing blank
separator. The gate refuses that working file and the quality report recovers both cards.

When the video duration is known, every dialogue card must start before the end and
finish within 10 ms of the video boundary or earlier. That allowance covers one ASS
timestamp tick. Coverage stops at the video boundary, and cards outside the allowed
range cannot satisfy coverage or density checks. These checks leave timings intact.

For ASS files with a declared Dubtitles style, only that style counts as dialogue.
Otherwise the gate, quality report and repair tool exclude recognized sign and song
styles and treat other styles as dialogue.

For a caption build the gate checks the working dialogue against the selected `caption-words`
in order, including case, fillers and speaker labels. It tolerates changes in punctuation,
curly apostrophes and line wrapping. Missing caption evidence or a word mismatch holds the
file for review. The same comparison runs before the fixer can save a rewrite. Historical
deliveries can predate the stored words, so this rule only applies to working files.

**Independent speech audit.** Run from the repository root with a mono 16-bit PCM WAV
at 16 kHz, aligned to the same episode and cut as both subtitles. Use trusted local files.

```sh
uv run --no-project --python 3.13 --with pysubs2==1.8.1 --with webrtcvad-wheels \
    python -m tools.speech_audit dub.wav previous.ass candidate.ass.work
```

The audit reads the full audio in 30 ms frames. JSON reports the share of detected speech
covered before and after, total milliseconds lost and gained, and half-open time ranges
in milliseconds. `uncovered` includes speech missed by both versions. `lost` identifies
previously covered speech, even if a gain elsewhere kept the overall score unchanged.
The revision fields identify the subtitle files. Exit 1 flags any loss, 0 means no loss
detected, and 2 means the comparison lacked usable evidence. A truncated WAV or a
baseline with no overlap with detected speech returns 2. In the latter case the JSON
still shows the uncovered intervals to help diagnose alignment. Review the intervals by ear.
Music or effects can trigger WebRTC, and a card can cover speech without transcribing it
correctly. No model endpoint, database write or automatic publication decision is involved.

A line the ASR emitted as one run of a single letter — a real 57-character `'A' + 'H'×56`
scream, a long laugh — has no word boundary to wrap or split at, so it gets a **line break**
(`\N` in `.ass`, a newline in `.srt`) instead, at an even split inside the 46-character budget.
A couple of stray **letters** in the token (the scream's leading `A`, two closing letters) do not
disqualify it, and neither does punctuation: Berserk S01E16 ships `'A' + 'H'×57 + '!'` and its
exclamation mark rides on the run rather than competing with it. That is pure layout: strip the
breaks and the card's text is byte-identical, and its timing does not move. The audit records it as
`action: "wrap-run"`. A token that carries a **word in front of a long run** wraps the same way:
Demon Slayer S01E19 ships `'DOWN' + 'N'×48` (52 characters, four distinct letters, so the stray
count reads it as a word), and any token holding a run of at least 20 identical characters in a
row breaks inside that run — that card's 49-N run splits 27 / 25 characters — so the word stays
whole on the first line. The break cannot rescue a card whose **total** is over 88 characters (a
446-character run is over even wrapped), and a token that *alternates* rather than repeats
(`Kekekekeke…`, whose minority is half the token) is not a run — both of those refusals stand.

A card whose whole text is **one token** has no boundary at all, so when its duration is the only
fault there is nothing for a wrap or a split to do. Two shapes still resolve without touching a
character. A word the stream repeats — the card is a repetition artifact — ends where its **first**
utterance ends, and that now holds even when the card's text and the word stream disagree on the
spelling: the glossary renames a character after the words were written, as in Toradora S01E18,
where `Ryuuji?` is displayed over 13.4 s while the words say `Ryuji?` five times in a row. A card
with nothing to trim to — Cowboy Bebop S01E20 shipped `Hello?` over 19.1 s with no word stream at
all, and Toradora S01E24 shipped `Ryu!` across the whole 27.5 s OP — has its display **clamped to
the gate's own 7.5 s budget**. That is a documented duration exception, not a layout repair:
everything the viewer must read is on screen from the card's first frame, no character and no start
time moves, the clamp never reaches the next card, and the gate still judges the file. The audit
records `action: "clamp-duration"` with that reason. A repeated-character run is deliberately not
clamped: it keeps its own break-then-refuse path.

Faults that need a transcript edit rather than a layout one — coverage, punctuation, a cold open, a
single unbroken token that is not a run — are reported as unsupported rather than attempted. A
**known mishear** is the exception: the product may have been assembled before the glossary's own fix
landed, so `gate_fix` re-applies the show's `glossary.correct()` rules to the stored cues' parsed text
(one physical line at a time, so breaks and timing never move), re-gates the result in memory and
writes it only if it now passes. The audit records it as `outcome: "corrected"` with the before/after
text per card. An uncorrectable mishear, or a partial correction that leaves another finding, still
parks. The park's attempt stamp carries a glossary fingerprint, so editing the glossary retries that
show's parked episodes exactly once — the same discipline `GATE_FIX_EPOCH` and the version bumps
already follow.

**Song spans are not dialogue.** A dub re-uses the Japanese OP/ED, and the English ASR renders
sung Japanese as pseudo-romaji with an occasional English adaptation line (`Osoresu ni susume yo.`
/ `Holy brave.` / `Furikaereba itsumo.`). `dubtitlerr.core.song_spans` recognises such a region —
two or more cards that hold no recognised English word *and* whose tokens are all romaji-shaped,
grouped when they start within 8 s of each other — and the gate leaves the span out of its
punctuation, layout and mishear checks; `gate_fix` leaves its cards' bytes alone. So the ending-song
romaji can no longer be reported as a known mishear (a show glossary legitimately carries a
`Furikaereba -> Frieren` rule admitted from dialogue), and the lyric lines are not measured as
subtitles. The span is conservative by construction: a terse English line with no function word
("Confirming ID.", "Weak Kingsley.") is *not* a lyric because its consonant clusters are unspellable
in romaji; a lone romaji-looking card is still dialogue; and a region covering more than a quarter
of the file's cards, or running longer than 180 s, is treated as a broken transcript rather than a
song. Nothing is deleted or rewritten: the release's own lyric and sign events stay where the merge
put them, and a styled `.ass` still ships them.

The punctuation floor is a **minimum, not a quality bar**: a card counts as punctuated when it ends
with any punctuation mark, clauses included, because a subtitle cut at a comma is still punctuated
text continuing a sentence. It sits at 50% of cards, well under the real sidecars measured
2026-11-21 (the lowest is 60.9%) and well above the unpunctuated raw-ASR band (which tops out at
27.1%, the 0.0% Death Note control included).

The over-duration trim ends a card where **its own** first utterance ends. A word may start up to a
second before the card (the assembler places the card boundary at the segment boundary and the word
at its onset), so the trim still finds the run it was written for. The trade-off is deliberate and
documented: when the word stream repeats the line later, those later utterances were never part of
the card's text and stay unsubbed rather than being duplicated onto a card that never displayed them.

**A collapsed repetition run is the same trade-off with one more step.** The hallucination pass
folds four or more consecutive identical one-word cards into one card spanning the whole run
(`hallucination.collapse_runs`: first start, last end). A short exclamation therefore ships as a
single card over its entire run — 86 Eighty-Six S01E22's `Princess!` over 8.35 s (six utterances,
the first a zero-length word), Berserk S01E06's `Griffith!` over 14.55 s (four shouts, the first
0.52 s). Ending the card at its first utterance would leave it shorter than the 0.83 s minimum
display time, which is why that path gave up and parked both episodes. Such a card now ends at the
end of its **contiguous repeat** instead — the occurrences of its exact words spaced no more than a
pause (0.5 s) apart, capped at the 7.5 s budget. The text still appears once (a repair may not
duplicate words), the caption covers the cry it describes, and a repetition separated by real
silence (Berserk's last shout, 10 s later) stays outside the chain and unsubbed. A card whose
first utterance is short and *not* repeated is still not repairable: it parks.

`llm-empty` is a name in the code's outcome list, but repair never writes it. When a model
answers a target with nothing, repair counts it as `llm_empty` in the repair summary, queues the
line for review, and the stage still records `ok`.

---

## Repair references

A **reference** is native release text the repair stage may consult for one card. Two independent
axes decide whether a track can serve that role; both are classified in
`dubtitlerr/core/reftracks.py`.

| Axis       | Values                        | Rule                                                                                                                                       |
| ---------- | ----------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------ |
| Provenance | `native`, `ours`              | `ours` is a track whose title is exactly `common.TRACK_NAME` (`"Dubtitles"`), the marker this pipeline muxes itself. `is_reference` requires `native` and a role other than `signs`, so our own output is never a reference |
| Role       | `dub`, `translation`, `signs` | `dub` is captions of the English dub itself; `translation` is a separate localisation; `signs` is signs/songs/forced and is never dialogue |

Only English tracks are considered (`SUB_LANGS`). `ass`, `ssa`, `subrip` and `mov_text` are read;
bitmap codecs (PGS, VobSub) are not text and are ignored.

### Role classification

The title is the prior; the content is the evidence. `title_role` (`reftracks.py:320`) maps a
title to a role. When the episode's ASR text is supplied, word-bigram overlap (`classify`,
`reftracks.py:339`) confirms or overrides it.

| Title evidence                                         | Role          | Confirmed from the title? |
| ------------------------------------------------------ | ------------- | ------------------------- |
| `common.SIGNS_TITLE` match (`Signs & Songs`, `S&S`, `Forced`, `Songs`) | `signs`       | yes                       |
| explicit dub marker (`dub`, `dubtitle`, `dubbed`)      | `dub`         | yes                       |
| `SDH` / `CC` / `dialog(ue)` only                       | `dub`         | no — provisional          |
| any other title, or an empty title                     | `translation` | no — provisional          |

Measured word-bigram overlap decides the provisional rows:

| Constant           | Value  | Effect                                                                                       |
| ------------------ | ------ | -------------------------------------------------------------------------------------------- |
| `OVERLAP_MIN`      | `0.55` | A provisional title becomes `dub` at or above this, `translation` below it                    |
| `OVERLAP_KEEP_MIN` | `0.30` | An explicit dub title is only overturned below this, so measurement must be decisive to beat it |
| `MIN_SAMPLE_TOKENS`| `40`   | Below this many distinct sample words the score is noise and the title prior stands           |

`role_confirmed` records whether the role came from an explicit title or from measurement;
`role_overlap` holds the score (`null` when unmeasured). A classifier failure is never an episode
failure: the episode is treated as unanchored (`repair.py:537`).

### Selection, per card

Repair picks **one** reference track per card from those whose dialogue cues overlap the card's
audio window (`select_reference`, `repair.py:553`). The order is fixed:

1. role, `dub` before `translation`;
2. the track holding the most overlapping characters;
3. the lowest stream index.

Only that one track's overlapping cues are joined, capped at `REF_WINDOW_CAP` = `300` characters
(`repair.py:528`). There is no cross-track join: a dub caption and a fansub line are never
concatenated into one reference.

`REPAIR_REF_CLASSIC=1` restores the pre-classification merged pool (`overlap_ref` over every English subtitle
stream) exactly. It is a rollback and A/B switch, not a stored setting; the classifier is not
called on that path, and the summary reports `anchor_mode: "unclassified"`.

### What each role does to the gates

`accept_repair` and `rejecting_guard` (`repair.py:1195`) take the recorded `ref_role`. For
`translation`, and for a reference with no recorded role, every gate behaves exactly as measured
before this change.

For `dub`, a proposal whose **every added word** appears in that card's dub-caption window is
**all-vouched** (`dub_vouches`, `repair.py:722`). That changes three checks:

| Check                | Classic                        | All-vouched, `ref_role=dub`                                                          |
| -------------------- | ------------------------------ | ------------------------------------------------------------------------------------ |
| `ref_borrow`         | `MAX_REF_BORROW` borrowed words refuse | Skipped — the same words are attestation, not leakage                        |
| `length_ratio` upper | `LEN_RATIO_MAX` = `1.5`        | `REPAIR_GATE_DUB_VOUCHED_MAX_RATIO` = `3.0`                                          |
| `invents_name`       | A fabricated proper noun refuses | A gained name core that appears in the dub window is exempt (`dub_name_exemption`, `repair.py:709`) |

Everything else still applies, unchanged for both roles: `empty`, `unchanged`, `terminal_punct`,
`name_part`, `vouched_name`, the `LEN_RATIO_MIN` lower bound and `fits_card`. If **any** added
word is absent from the dub window, the proposal falls back to the classic gates unchanged.
`REPAIR_GATE_DUB_VOUCHED=0` restores classic semantics everywhere; like `REPAIR_REF_CLASSIC` it is
a rollback switch, not a stored setting.

### A refused reply loses the name it carried

Every guard judges a whole proposal, and a refusal discards all of it -- so a reply whose only
virtue is a correct proper noun ships nothing unless the stage can cut it down (see below).
Measured on Chainsaw Man S01E03 (`Meowie` -> `Meowy`, 2026-11-24), the gate does **not** refuse the
spelling: the one-token swap is admitted
with a reference, without one, and riding a split fix, and the live run recorded those admissions
(`Meowie may already be dead, but still, I can't give up.` -> `Meowy may ...` was admitted by
`accept_repair`). What gets refused is the line the name arrives on -- `ref_borrow` when the model
hands back the fansub's own sentence, `content_drop` when it also drops a word -- and the corrected
name goes with it. A later run that replies with the name alone ships the fix, so two builds of one
episode can differ in a name with no gate change between them.

Across the store (276 recorded one-token, glossary-name-only refusals over 23 shows, replayed
against the current gate on 2026-11-24): 202 refuse on `fits_card` (the longer spelling does not fit
a card already at or over the profile -- genuinely undisplayable, not misjudged), 25 on
`invents_name`, 7 on `length_ratio`, 4 on `ref_borrow`, **0 on `content_drop`**. The content-drop
guard does not over-match proper-noun corrections, and this class needs no gate change.

Two consequences for measuring a build:

- Never judge a build from `<stem>.eng.dubtitles.srt.work` while a pass is running. `generate` rewrites
  that file from the raw ASR card list at the start of every pass and `repair` edits it afterwards,
  so mid-run it holds unrepaired spellings (measured 2026-11-24 12:56: the srt carried `Meowie`
  eight times for an episode whose delivered sidecar carried `Meowy` where the gate had admitted
  it). Compare the finished sidecar, or wait for the pass to end.
- `glossary.correct` will not snap this name variant (`Meowie` -> `Meowy`: 0 changes). The names
  list matches on exact, hard-fix, fuzzy and phonetic tiers, then (only with the external word list
  loaded) a unique one-letter insertion or deletion on inputs of five or more letters; a capitalized
  singular possessive is matched on its bare stem. This pair is two edits apart and below the fuzzy
  tier, so the LLM repair is the only route to the correct spelling -- and why a reply that cannot
  be cut down still costs it.

Second reported instance, `Yet there's no escaping, Mishima.` -> `Makima` (same show, S01E05): the
gate **admits** it with the card's translation reference, and the live run recorded no proposal for
that line at all -- it was one of 56 `unchanged` replies out of 100 targets, so there was nothing
to refuse. The gate refuses that swap only on a card with no reference (`vouched_name`, S-14, older
than #121), and an unreferenced card on a show without `unanchored_repair` is not sent to the model
in the first place. Its cause is glossary coverage: this show lists **both** `Mishima` and `Makima`
as canonical names (`Mishima` is right in S01E09), so the prompt vouches for the wrong spelling on
the S01E05 card. Fix the glossary, not the gate. For the same reason S01E09's `Shuzo Mishima.` ->
`Shuuzou Mishima.` is refused as `invents_name` on every run: `Shuuzou` is not listed.

### Salvaging a name fix out of a refused reply

Because every refusal is correct about its LINE, the fix is not the gate: it is to cut the reply
down. On the refusal path only, `repair.salvage_name_fixes` keeps just the same-length word
replacements whose destination is a listed glossary name and whose source is not itself a name,
and reverts every other change to the original card. The elided `...cat, Meowie, away.` reply
`...cat, Meowy.` therefore yields `...cat, Meowy, away.`: the one-token spelling fix, with the
dropped word restored and the reply's own punctuation not carried over (only the word is taken).

The cut-down is then offered to `accept_repair` as its own candidate. Every guard still judges it
-- a spelling that still does not fit the card is still refused -- and it queues as an ordinary
`repair_applied` proposal, flagged `salvaged`, while the raw reply's refusal stays recorded as the
evidence for why it was cut. `repair-summary` counts them in `salvaged`, a subset of `repaired`;
the target is counted once, so the summary buckets still add up to `targets`. No guard's behaviour
changes outside that path.

### Recording

| Where                                   | Fields                                                                                                                                  |
| --------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------- |
| Queue entry (`unresolved` artifact) | `ref_role`, `ref_provenance`, `ref_track_title` (absent or null when the card had no anchored reference); `reference` holds at most 300 characters |
| `repair-summary`                        | `anchor_mode`: `native-dub`, `native-translation`, `mixed`, `none`, or `unclassified` (rollback path only)                              |
| Review server entry                     | the three fields above plus a normalised `ref_class`: `dub`, `translation`, `unanchored`, `unclassified`                                |
| Shared pairs (`/api/shared`)            | `ref_class` only when every episode in the pair agrees; otherwise `null`                                                                |

`ref_class` is `unanchored` only when the entry has no reference text at all. An entry that has
reference text but no recorded role — every entry queued before this change — is `unclassified`,
which is a different question: the anchor exists, its role is unknown. Older queue entries without
these fields still read.

### External reference acquisition (Jimaku)

A release that ships no subtitle track has nothing to classify, which is also the case
`glossary_acquire` documents: no mineable track means no names. `dubtitlerr/core/refs/` fills that
gap by fetching one Japanese track from [Jimaku](https://jimaku.cc) (the Kitsunekko successor,
keyed to AniList IDs) and **refusing it unless it provably belongs to this video**. An acquired
track has `translation` provenance, never `dub`: it is the original-language wording, which is a
disambiguation anchor, not the dub's text.

| Step | Module | What it decides |
| --- | --- | --- |
| entry | `core/refs/match.py` | Is this the series, and the season? `Season 2`, `II`, `第2期`; a later cour (`Part 2`, 第2クール) never matches |
| file | `core/refs/match.py` | Does the file name state **this** episode? `S01E05`, `1x05`, `- 05`, `第5話`, `05v2`, `01-04`; a season pack names no episode and is never used |
| encoding | `core/subtitle_encoding.py` | BOM, then strict UTF-8, then the language's codecs (`ja`: cp932/Shift-JIS/EUC-JP/ISO-2022-JP), then scored legacy codepages |
| admission | `core/subtitle_fit.py` | Overrun, coverage, and — when a witness exists — line-start agreement at the best offset |

Admission constants, measured against this repo's own artifacts (28 cross-episode pairs):

| Constant | Value | Meaning |
| --- | --- | --- |
| `MIN_SHARE` | `0.60` | Share of the candidate's line starts that find a witness start within 0.3 s at the best offset |
| `MIN_LIFT` | `0.10` | How far that share must beat the same measurement at an arbitrary offset (a dense track scores ~0.72 by density alone) |
| `MIN_CUES` | `20` | A shorter track can coincide by luck; the 5- and 12-cue fixture slices scored 0.60 against unrelated episodes |
| `MAX_OFFSET` | `90` s | Beyond this the candidate is another cut, and the search must not be talked into finding an offset |
| `OVER_RUN` | 10 % or 120 s | Cues ending past this are a different cut, not a stray sign |

The lane is a module CLI, not a loop stage — nothing is muxed and no glossary entry is admitted from
it:

```bash
JIMAKU_API_KEY=... python3 -m dubtitlerr.core.refs.acquire \
  --anilist-id 154587 --season 1 --episode 5 --video /media/.../Show.S01E05.mkv --out /tmp/refs
```

Exit status `0` means a reference was admitted, `1` means none passed (reasons on stdout as JSON),
`2` is a usage or key error. Downloads are https-only and restricted to `jimaku.cc` hosts. `.zip`
members are read with the stdlib; `.rar` needs `bsdtar` from `libarchive-tools`, which both images
carry — without it the archive is reported as unextractable rather than silently skipped.

---

## Environment variables

Every variable in this section is editable from **Settings** under its category, at the boundary the Settings row shows. The exceptions are the bootstrap values, the Connection-managed keys and the short list of [rows that stay read-only](#rows-that-stay-read-only).

### Paths and roots

| Var              | Default                     | Meaning                                            |
| ---------------- | --------------------------- | -------------------------------------------------- |
| `MEDIA_ROOT`     | `/media`                    | Media mount                                        |
| `OUTPUT_ROOT`    | _(empty)_                   | Write sidecars elsewhere than beside the video     |
| `ANIME_ROOT`     | `/media/Anime Library`      | Root the generate loop walks. Editable in Settings > General; requires a restart |
| `MERGE_ROOTS`    | `/media/Anime Library`      | Roots the merge pass walks (colon-separated). Editable in Settings > General; requires a restart |
| `MUX_ROOTS`      | `/media/Anime Library`      | Roots `mux.py` walks. Editable in Settings > General; requires a restart |
| `ANIME_ORDER`    | `/config/anime_order.txt`   | Show order file; if missing, the builder queues the library tree |
| `GLOSSARY_DIR`   | `/config/glossaries`        | Per-show glossaries                                |
| `DECISIONS_DIR`  | `/config/decisions`         | Per-show verdict stores                            |
| `WIKI_CACHE_DIR` | `/config/wiki_cache`        | Cached Fandom wiki responses                       |
| `MODEL_DIR`      | `/subgen/models`            | Whisper model directory                            |

> **`ANIME_ROOT`, `MERGE_ROOTS` and `MUX_ROOTS` share one default,** `/media/Anime Library`,
> which is where `compose.yaml` mounts the media volume. A library elsewhere needs all three set
> to the same path, in Settings > General or in the container environment.

### Transcription

| Var                                  | Default          | Meaning                                                                                        |
| ------------------------------------ | ---------------- | ---------------------------------------------------------------------------------------------- |
| `WHISPER_MODEL`                      | `large-v3-turbo` | Local backend only. Whisper model, installed from a source checkout. `large-v3` scores higher; see [Choosing an ASR model](Choosing-an-ASR-Model.md) |
| `COMPUTE_TYPE`                       | `int8`           | Local backend only. Precision. On Pascal cards `float16` does not load at all — this is not a quality knob there   |
| `WHISPER_BEAM_SIZE`                  | `7`              | Beam width                                                                                     |
| `REQUIRE_ENG`                        | `1`              | Skip episodes with no English audio track                                                      |
| `UND_AUDIO_AS_DUB`                   | `0`              | Treat a file's only audio track as the English dub when it has no language tag. Off by default; a Japanese-only file would be transcribed as English |
| `WHISPER_DIALOGUE_CENTER`            | `1`              | On surround audio (3+ channels), transcribe only the front-centre dialogue channel instead of a mono mix of every channel; a layout with no centre channel falls back to the mix. On the gold set it cut raw word error from 8.1% to 7.4% (#290) |
| `SKIP_IF_SRT`                        | `1`              | Skip an episode that already has OUR working `.eng.dubtitles.srt.work`; a sourced `.dub.en.srt` never counts |
| `SHOW_NAME`                          | _(empty)_        | Override the show name derived from the path                                                   |
| `GLOSSARY_FILE`                      | _(empty)_        | Override the glossary resolved from the show                                                   |
| `FFMPEG_TIMEOUT` / `FFPROBE_TIMEOUT` | `1800` / `60`    | Seconds                                                                                        |

### ASR backend

`ASR_BACKEND` decides where transcription happens. Everything downstream — reflow, glossary
correction, repair, the hallucination gate, the signs merge — is identical on both paths, so this is
the only place the choice shows up. [Choosing an ASR model](Choosing-an-ASR-Model.md) is about which
model to point an endpoint at.

| Var                                  | Default                                            | Meaning                                                                                                                                                                                    |
| ------------------------------------ | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `ASR_BACKEND`                        | `local`                                            | `local` runs Whisper in-process, which needs `pip install -e ".[local]"` from a source checkout — no image ships it; `endpoint` posts the audio to an OpenAI-compatible `/audio/transcriptions` URL and needs no local model, no torch and no CUDA |
| `ASR_URL`                            | `http://host.docker.internal:11434/v1/audio/transcriptions` | Full `/audio/transcriptions` URL, used when the backend is `endpoint`                                                                                                                      |
| `ASR_MODEL`                          | `whisper-large-v3-turbo`                           | Model name sent to the endpoint — for a router, this must be the router's entry name. **Read the shutdown note below before relying on the default**                                        |
| `ASR_KEY_ENV`                        | empty (keyless)                                    | Which environment variable holds the endpoint key. Only a transcription provider key may be named here (`OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `GROQ_API_KEY`, `DEEPGRAM_API_KEY`, `ASSEMBLYAI_API_KEY`, `ELEVENLABS_API_KEY`, `FIREWORKS_API_KEY`, `TOGETHER_API_KEY`, `ASR_API_KEY`); empty sends no key. A key is sent only over https or loopback, and only to the host the container's own `ASR_URL` names |
| `ENDPOINT_MAX_ATTEMPTS` | `3` | Consecutive endpoint failures before an episode is marked no-speech and stops retrying |
| `ASR_NAMES_URL`                      | empty (off)                                        | Names pass: a second, keyless `/audio/transcriptions` URL whose decoder keeps a prompt (whisper.cpp `--max-context 64 --carry-initial-prompt`). Each endpoint-transcribed episode is sent there again with the glossary names as the prompt, ranked by how often the episode's translation subtitles say them; only name spellings are copied into the main transcript, where the two line up word for word. All other words and times stay. No key is sent and the paid-audio budget does not apply. A failed second pass is counted (`names_pass_failed`) and the episode continues. |
| `ASR_NAMES_MODEL`                    | empty (same as `ASR_MODEL`)                        | Model name sent to `ASR_NAMES_URL`. |
| `ASR_TIMEOUT`                        | `900`                                              | Per-request timeout, seconds                                                                                                                                                               |
| `ASR_REFERER`                        | this fork's URL                                    | `HTTP-Referer`, sent to OpenRouter only; other endpoints ignore it                                                                                                                         |
| `ASR_DEVICE`                         | `cuda`                                             | Device faster-whisper runs on. `local` backend only; ignored in endpoint mode                                                                                                              |
| `OUTPUT_MODE`                        | `mux`                                              | `mux` embeds the subtitle as a Dubtitles track and rewrites the video; `sidecar` leaves it beside the video and never opens the video for writing                                          |
| `SIDECAR_SUFFIX`                     | `.eng.dubtitles`                                   | Sidecar mode only. House/upstream name is `.eng.dubtitles`; `.dub.en` is the sourced lane and is refused as a delivery target. The builder parks a delivered sidecar on a forced rebuild but never parks `<stem>.dub.en.*` |

> **The `ASR_*` defaults match `compose.yaml`:** a keyless llama-swap `whisper-large-v3-turbo` on the
> Docker host. Hosted `openai/whisper-1` shuts down on **2027-02-26**, and no replacement returns
> word-level timestamps — the `timestamp_granularities[]` parameter that provides them is supported
> by `whisper-1` alone. Point the endpoint at a server you run, or at a provider that returns both word timings and a live
> `no_speech_prob`; [Choosing an ASR model](Choosing-an-ASR-Model.md#hosted-endpoints-and-a-date-worth-knowing)
> compares the hosted options field by field.

Where the backend value comes from: **compose.yaml**, **.env.example**, the README `docker run`
and the image itself (`ENV ASR_BACKEND=endpoint` in the `Dockerfile`) all select `endpoint`,
because no image ships the local ASR stack. The settings registry keeps `local` as the
source-checkout default; a stored setting or an explicit `-e ASR_BACKEND=...` wins over the image
default. A backend that cannot run here (a typo, or `local` where faster-whisper is not installed)
is refused **before scheduling any episode** — `generate.main` logs one `FATAL:` line naming the
fix and exits 2, and `generate.process` raises `LocalBackendError` before the in-flight `fail`
marker, so a configuration mistake is never mistaken for a CUDA crash or a poisoned episode.

#### Word tokens must reconstruct with sane spacing

The `words` artifact is the text tier's input, and reflow rebuilds every card from it: each
word's text is stripped and joined with a single space (the hyphen, dash and `,N` / `.N`
number cases in `reflow._text` are the only exceptions). That join is where every space
between two words comes from, so each word record must hold what the segment text holds —
one entry per word, neither a token piece nor two words welded together. A fused word here
reaches the delivered subtitle unless the repair model happens to split it, and repair may
miss or "fix" it by dropping one of the words.

The endpoint adapter (`generate._map_endpoint_doc`) is where the invariant is easiest to
break. A whisper.cpp token stream marks a word start with a leading space, and the adapter
merges pieces without one into the previous word. That signal alone is not proof of a
word-internal boundary: whisper also drops the space when the boundary falls between two
words it heard separately, and merging those shipped `themstraight` on Chainsaw Man S01E03.
The adapter therefore consults the segment's own `text`: pieces merge only while the
accumulated text is still a prefix of the segment word at the cursor. A genuine compound is
one word there and keeps merging; two words the segment text separates stay separate, as do
the punctuation and thousands-separator joins (`them`+`,`, `2`+`,000`) the segment text
shows as one token. With no segment text there is no evidence either way and the merge
behaves exactly as before.

Consequence for debugging: a fused word in a delivered subtitle is a word-list defect, not
a repair defect — inspect the `words` row first. The normalisation runs during
transcription, so records already written keep their text; a stored fused word needs a
re-transcription, not a text-tier rebuild.

### Repair

| Var                                  | Default                                            | Meaning                                                                                                                                                                                                                                                                                                             |
| ------------------------------------ | -------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `REPAIR_MODEL`                       | `qwen3-4b-instruct`                                | Repair model                                                                                                                                                                                                                                                                                                        |
| `REPAIR_BACKEND`                     | `llamacpp`                                         | `llamacpp`, `ollama` or `openai` (any OpenAI-compatible chat API; see the rows below)                                                                                                                                                                                                                               |
| `REPAIR_LLAMACPP_URL`                | `http://127.0.0.1:8090/v1/chat/completions`        | llama.cpp chat endpoint. The server behind it **must** be started with `--jinja`, or `chat_template_kwargs.enable_thinking=false` is silently ignored and a thinking-capable model burns its whole budget on reasoning and returns empty content                                                                    |
| `OLLAMA_URL`                         | `http://127.0.0.1:11434/api/generate`              | Ollama endpoint                                                                                                                                                                                                                                                                                                     |
| `REPAIR_MODEL_SECONDARY`             | _(same as primary)_                                | Second-opinion model for name changes                                                                                                                                                                                                                                                                               |
| `REPAIR_UNANCHORED` | _(off)_ | Repair lines that no reference overlaps, on every show. The reference install turned it on on 2026-09-06. Prefer the per-show `unanchored_repair` glossary field: on episodes that have a subtitle track the global setting gained nothing on the gold set and cost more calls. |
| `REPAIR_TRANSLATION_NAMES` | `1` | Respell a near-miss name the way the translation subtitles spell it a few seconds away. No model call; dictionary words never change. |
| `REPAIR_UNANCHORED_NO_TRACK`         | `1`                                                | An episode with no English subtitle track at all is repaired from the glossary and transcript alone, as if its show declared `unanchored_repair`. Episodes that have a track keep skipping lines no reference overlaps. Measured on the gold set (#339): word error 6.98% → 6.76% and names 60.5% → 64.7% on the 8 track-less episodes, no show clearly worse. `0` turns it off. |
| `DECISIONS_APPLY`                    | `1`                                                | Apply stored human verdicts during repair                                                                                                                                                                                                                                                                           |
| `LOGPROB_MIN`                        | `-0.4`                                             | Below this average logprob, a line is a repair target                                                                                                                                                                                                                                                               |
| `NSP_MAX`                            | `0.5`                                              | Above this no-speech probability, a line is skipped                                                                                                                                                                                                                                                                 |
| `LEN_RATIO_MIN` / `LEN_RATIO_MAX`    | `0.6` / `1.5`                                      | Accepted length change                                                                                                                                                                                                                                                                                              |
| `MAX_REF_BORROW`                     | `3`                                                | Words a repair may take from the reference                                                                                                                                                                                                                                                                          |
| `REPAIR_REF_CLASSIC`                 | _(unset)_                                          | `1` restores the classic merged reference pool instead of one classified track per card. Rollback and A/B only: the classifier is not called and `anchor_mode` reports `unclassified`. Not a stored setting                                                                                                         |
| `REPAIR_GATE_DUB_VOUCHED`            | `1`                                                | `0` restores the classic gates everywhere, so a native dub-caption reference no longer vouches for added words. Rollback switch only, not a stored setting. See [Repair references](#repair-references)                                                                                                             |
| `REPAIR_NAME_FROM_TRANSLATION`       | `1`                                                | A repair may adopt a name the translation reference writes capitalised: the `invents_name` guard no longer counts it as invented. Measured on the gold run: the refusals this lifts would have removed 132 word errors and added 73 correct names (102 cards better, 6 worse). `0` restores the old guard. Rollback switch only, not a stored setting. |
| `REPAIR_GATE_DUB_VOUCHED_MAX_RATIO`  | `3.0`                                              | Longest repair ratio allowed when a native dub-caption reference attests every added word. The lower bound is still `LEN_RATIO_MIN`, and `fits_card` still decides displayability                                                                                                                                   |
| `REPAIR_PHONETIC_MIN`                | `0.75`                                             | Phonetic similarity floor for a name correction                                                                                                                                                                                                                                                                     |
| `REPAIR_TIMEOUT_CONNECT` / `_READ`   | `10` / `120`                                       | Seconds. `_READ` applies to each socket read, not to the whole request; see `REPAIR_REQUEST_DEADLINE`                                                                                                                                                                                                               |
| `REPAIR_OPENAI_URL`                  | _(unset)_                                          | Full chat-completions URL of an OpenAI-compatible API. Used when `REPAIR_BACKEND=openai`                                                                                                                                                                                                                            |
| `REPAIR_OPENAI_KEY_ENV`              | _(unset)_                                          | The **name** of the environment variable that holds the API key, and `openai` repair refuses to run without it. The key is read at call time, a trailing CR or LF is stripped, and its value is never logged. For a self-hosted server that requires no key, use `REPAIR_BACKEND=llamacpp` instead: it posts the same chat-completions request with no `Authorization` header           |
| `REPAIR_MAX_TOKENS`                  | `1024`                                             | `max_tokens` for the `openai` backend, and for `llamacpp` when set (unset, llama.cpp repair asks for `80`: one line with thinking off). A reasoning model that spends all of it thinking returns empty content, which repair counts as the backend being unreachable. A value that is not a number logs a warning and uses the default                                                                               |
| `REPAIR_EXTRA_BODY`                  | _(unset)_                                          | JSON object merged into the request body, for provider options such as `{"enable_thinking": false}`. It cannot replace `model` or `messages`. A value that is not a JSON object makes every call fail as unreachable                                                                                                |
| `REPAIR_FALLBACK_MODELS`             | _(unset)_                                          | JSON array of extra hosted endpoints tried, in order, when the repair model returns no usable reply (transport failure, 5xx, 429 after retries, length-truncated). Each entry: `{"model", "url", "key_env", "max_tokens", "extra_body"}`; omitted fields inherit the primary connection. A client 4xx is an answer for that line and does **not** fall through. Malformed JSON is logged once and ignored                                                       |
| `LLM_FALLBACK_MODELS`               | _(unset)_                                          | JSON array (or comma list) of endpoints tried by the chat stages — verify, acquire, restore — when the primary returns no usable reply: transport failure, 5xx, 429 after retries, truncated or empty answer. A client 4xx is an answer and does not fall through. Same shape as `REPAIR_FALLBACK_MODELS`                                                                                     |
| `VERIFY_FALLBACK_MODELS`             | _(unset)_                                          | The chain for verify and acquire; overrides `LLM_FALLBACK_MODELS` when set                                                                                                                                                                                                                                                                                                                     |
| `RESTORE_FALLBACK_MODELS`            | _(unset)_                                          | The chain for the restore (punctuation) stage; overrides `LLM_FALLBACK_MODELS` when set                                                                                                                                                                                                                                                                                                        |
| `REPAIR_REF_SCOPE`                   | `0`                                                | `1` shows the fansub reference slice only on lines where a name is suspicious, instead of on every line. Cuts reference borrowing at a measured cost of ~30% of word-changing repairs; byte-identical to today when unset                                                                                                                                                                                                                                                      |
| `REPAIR_BATCH_SIZE`                  | `0`                                                | Lines per request in the repair stage (2–20; `0`/`1` = one line per request). Only acts on an OpenAI-compatible backend. Measured: 5 lines per request gives 2.3–2.8× the repairs per request at 37–49% of the per-line rate, so use it when the daily request bucket is the binding constraint. Any transport failure, unparsable reply or short group falls back to per-line requests                                                                                                |
| `REPAIR_OPENAI_RETRIES`              | `2`                                                | Retries after HTTP 429 or 5xx, so three attempts in all. Each waits the `Retry-After` value (at most 30 s), or 2 s and then 4 s when there is none                                                                                                                                                                  |
| `REPAIR_RETRY_SLEEP_BUDGET`          | `600`                                              | Seconds of retry waiting allowed per episode. Once spent, each remaining target gets one attempt                                                                                                                                                                                                                    |
| `REPAIR_REQUEST_DEADLINE`            | `300`                                              | Seconds one HTTP request may take in total, connect plus response (minimum 10). A server that trickles bytes defeats `REPAIR_TIMEOUT_READ`, so this caps the whole request                                                                                                                                          |
| `REPAIR_EPISODE_DEADLINE`            | `3600`                                             | Seconds repair may spend on one episode; `0` turns it off. Past it, the episode is refused like an outage. The slowest of 1,631 production episodes took 897 s                                                                                                                                                      |
| `REPAIR_UNREACHABLE_REFUSE_PCT`      | `10`                                               | Refuse an episode when the backend failed this percent (1 to 100) or more of the targets that reached it                                                                                                                                                                                                            |
| `REPAIR_MAX_CONSECUTIVE_UNREACHABLE` | `5`                                                | This many failures in a row count as an outage and end the episode                                                                                                                                                                                                                                                  |
| `REPAIR_TRANSPORT_RETRIES`           | `2` (0 to 5)                                       | Retries on the `openai` backend after a failure that is known to happen before the request is sent: connection refused, DNS, connect timeout. A read timeout or a dropped connection after sending is never retried, because the provider may already have the request. `0` turns it off                            |
| `REPAIR_KEEP_NAME_PARTS`             | `1`                                                | A name said alone stays alone, and a full name stays full. Repair refuses a proposal that adds or drops a name part next to a name the line already has, and adds one sentence about it to the prompt when the glossary lists names. `0` turns both off. See [stored verdicts](#stored-verdicts-and-prompt-changes) |
| `REPAIR_AUTO_DISMISS_WORDS`          | `6`                                                | A repair or punctuation proposal a guard refused that changes more than this many words is still written to the queue file, marked `dismissed`, but the primary review view skips it. `off` turns it off. Words added plus words dropped are counted, so re-spacing a known phrase counts as no change                                      |
| `REPAIR_ACCEPT_PUNCT_CASE_ONLY`      | _(off)_                                            | `1` lets a proposal that only **adds** a `.` or `,` (and makes a safe case change) skip the "one more visible character" layout check. It never accepts removed or changed punctuation. Added commas can still change meaning, so audit a sample before you rely on it                                              |
| `REPAIR_GUARD_TERMINAL_PUNCT`        | _(off)_                                            | `1` refuses a proposal that adds or removes a terminal `?`, swaps `!` and `?`, or turns a trailing ellipsis into `.` or `!`. On 451 real pairs it refused 21, and most of those were corrections, so it is off                                                                                                      |
| `REPAIR_GUARD_CUE_STYLE`             | `1`                                                | `0` turns off the three cue-flow style guards, which refuse a proposal that looks well-formed but breaks the delivered house style: a period added where the next cue continues the sentence (`style:continuation-break`), a capital added to a card-initial word at a continuation (`style:continuation-cap`), or the ASR's `!`/`?` replaced by a period (`style:tone-flattened`). Each refusal is counted separately in `repair-summary` |
| `REPAIR_GUARD_NEGATION`              | `1`                                                | `0` turns off the negation-polarity guard, which refuses a proposal that adds or drops negation — the line's truth conditions reversed, which no other check can see (`It's futile.` → `It's not futile.`). Symmetric on purpose: the gate cannot tell an ASR drop being restored from a hallucinated `not`, and a refusal keeps the safe line. Contraction expansions (`ain't` → `not`, `isn't` → `is not`) and spaced contractions (`don 't` → `don't`) keep the polarity and pass |

**When repair refuses an episode.** Repair leaves the `.srt` as it was, records
`backend-unreachable`, and retries the episode on a later pass when:

- the backend failed `REPAIR_UNREACHABLE_REFUSE_PCT` percent or more of the targets that reached it,
- `REPAIR_MAX_CONSECUTIVE_UNREACHABLE` failures came in a row, or
- the episode ran past `REPAIR_EPISODE_DEADLINE`.

A failure is a connection error, a timeout, HTTP 401, 403, 408, 429 or 5xx, a missing or
malformed key, or (on the `openai` backend) an empty reply that hit the token limit. HTTP 400,
404, 409, 413 and 422 mean the model rejected that one request: the line keeps its transcript text
and is queued like an empty reply, with no retry. If every request of an episode is rejected that
way, the episode is refused, because the model id or the URL is probably wrong. These rules apply
to every backend, not only `openai`.

#### Stored verdicts and prompt changes

A human verdict is keyed on the pair of original line and proposed text. Anything that changes
what the model proposes can therefore leave an approved verdict that no longer matches. The line
is then recorded as `verdict_stale_proposal` and the new proposal is judged on its own merits.
Rejected verdicts are untouched, and an approved verdict that still matches keeps applying.

`REPAIR_KEEP_NAME_PARTS=1` adds a sentence to the repair prompt whenever the glossary lists names,
so the first repair of an already-reviewed episode can produce proposals that differ from the ones
you approved. It does not make a stamped episode repair again: the `.dubtitles.done` stamp holds
version numbers and never the prompt. Only an episode repaired again for another reason sees the
new wording. Set `REPAIR_KEEP_NAME_PARTS=0` to restore the old prompt.

The same blindness applies to the model, with one addition: a repair **Connection** switch cannot
invalidate a delivered episode either (repair is a text stage; `TEXT_VERSION` describes the code,
not the weights), so a request issued to exercise the new model reports its text-tier work and
`repair_stale=N` — the episodes whose `repair-summary` still names the previous model. The merge
pass runs repair on any episode a forced request un-delivered, so a forced request is the way to
re-run the stage under a new model; a request that rebuilds nothing at all is filed failed rather
than "done, 12 delivered".

### Punctuation restore

| Var                   | Default                            | Meaning                                    |
| --------------------- | ---------------------------------- | ------------------------------------------ |
| `RESTORE_PUNCTUATION` | `1`                                | Enable the punctuation-restore stage       |
| `RESTORE_MODEL`       | _(falls back to `REPAIR_MODEL`)_   | Model for this stage                       |
| `RESTORE_BACKEND`     | _(falls back to `REPAIR_BACKEND`)_ | Backend for this stage: `llamacpp`, `ollama` or `openai` |
| `RESTORE_OPENAI_URL` / `RESTORE_OPENAI_KEY_ENV` | _(fall back to the `REPAIR_*` pair)_ | Required when `RESTORE_BACKEND=openai`: the chat-completions URL, and the **name** of the variable holding the key (the `openai` backend refuses without one) |
| `RESTORE_OPENAI_EXTRA_BODY` | _(falls back to `REPAIR_EXTRA_BODY`)_ | JSON object merged into hosted restore requests, for provider flags such as turning reasoning off. Set by the restore Connection; empty means none |
| `RESTORE_MIN_RUN`     | `2`                                | Minimum run of unpunctuated cues to act on |
| `RESTORE_MAX_TOKENS`  | `2048`                             | Generation cap                             |

### Glossary mining, acquisition and verification

| Var                  | Default                            | Meaning                                                                                                  |
| -------------------- | ---------------------------------- | -------------------------------------------------------------------------------------------------------- |
| `MINE_MIN_COUNT`     | `3`                                | Occurrences before a mined term is kept                                                                  |
| `ACQUIRE`            | `1`                                | Run the acquisition step (`gen_loop.sh`)                                                                 |
| `ACQUIRE_APPLY`      | `True`                             | Apply acquired proper nouns by default; explicit 0, false, no, off, or dry-run enables dry-run mode      |
| `ACQUIRE_MIN_COUNT`  | `3`                                | Occurrences before a candidate is considered                                                             |
| `ACQUIRE_MIN_SHARE`  | `0.80`                             | Share of occurrences that must agree                                                                     |
| `ACQUIRE_MIN_SIM`    | `0.72`                             | Similarity floor for a candidate match                                                                   |
| `ACQUIRE_UNSEEN_SIM` | `0.98`                             | Similarity above which a term counts as already known                                                    |
| `ACQUIRE_GROWTH_MAX` | `2`                                | Cap on glossary growth per pass                                                                          |
| `ACQUIRE_NO_CACHE`   | _(unset)_                          | Bypass the acquire cache on dry runs                                                                     |
| `VERIFY_MODEL`       | `qwen3:8b`                         | Adjudication model for wiki verification                                                                 |
| `VERIFY_BACKEND`     | _(unset)_                          | Backend for verification and acquisition. See [Decision backend](#decision-backend) for what unset means |
| `VERIFY_WORKERS`     | `4`                                | Concurrent wiki lookups                                                                                  |
| `WIKI_HTTP_TIMEOUT`  | `20`                               | Seconds                                                                                                  |
| `WIKI_CACHE_TTL`     | `2592000`                          | 30 days, in seconds                                                                                      |
| `WORDLIST_PATH`      | `/usr/share/dict/american-english` | The real-English-word gate                                                                               |

### Glossary write guards and the review queue

Verify turns a model's pick into one of three outcomes: a name written to the glossary, a flag
for a human, or a record that nobody sees. These variables choose which. The first two guards
were measured on 163 blind-judged writes from a rebuild of the One Pace glossary: unguarded, the
Jev decision backend wrote 87 expansions of which 45% were right; with both guards it wrote 29,
86% right, and sent 58 to the queue.

| Var                               | Default | Meaning                                                                                                                                                                                                                                                                                                                    |
| --------------------------------- | ------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VERIFY_WRITE_WHOLE_WORD`         | `1`     | An expansion (`Zoro` → `Roronoa Zoro`) is written only when the term is a whole word of the title and has at least two letters. Anything else is flagged `respelling-needs-review`. `0` restores the older substring rule, which wrote `Usop` → `Usopp` and `Burn` → `Coburn`                                              |
| `VERIFY_SKIP_COMMON_WORDS`        | `1`     | A one-word term that `WORDLIST_PATH` spells in lowercase (`castle`, `government`) is flagged `common-word` instead of written. Names the list capitalises (`Hancock`) are not affected. If the list cannot be read, the guard falls back to a 228-word list, logs it once, and the verify report shows `wordlist: missing` |
| `VERIFY_COMMON_WORD_ARC_RESCUE`   | _(off)_ | `1` lifts a common-word block when the title is on an arc page. On the audit set it let 58 of 99 wrong writes back in, because ordinary words sit on arc pages, so it stays off                                                                                                                                            |
| `VERIFY_QUEUE_NO_MATCH`           | `0`     | A term with no wiki candidate is recorded in `verified` and counted (`no_match` in the report) but not flagged. `1` flags each one. On the One Pace rebuild this removed 578 of 687 queue items, none of which carried a decision                                                                                          |
| `VERIFY_QUEUE_BLOCKED_EXPANSIONS` | `1`     | `0` records an expansion a guard blocked, when the title has **more tokens** than the term, without queuing it. A same-length respelling such as `Usop` → `Usopp` is always queued, because it is a spelling fix and not an added name part                                                                                |
| `VERIFY_REFUSE_EXIT`              | _(off)_ | `1` makes a refused `--tag-arcs`, verify or acquire run exit 2 instead of 0. `gen_loop.sh` treats any non-zero exit except 124 as "continuing", so inside the loop it only shows up in the log                                                                                                                             |

`GLOSSARY_APPROVAL=1` (default off) makes every glossary change wait for a person. Acquire,
verify, the miner and the review policy's automatic tier then leave an `awaiting-approval` flag
instead of writing a name or a fix, an automatic `apply` ruling is no longer replayed (a ruling by
a person still is), and the expiry sweep leaves these flags in place, so a name decision never
disappears unanswered.

Each show's glossary is also approved once, as a whole, on the review page's **Glossary** tab.
A show waiting for approval is marked "needs approval" in the show list, and its page lists every
name, phrase and hard fix with where it came from: **wiki** (verify confirmed it), **you** (a
person accepted it), **learned** (acquire wrote it) or **no record** (the file does not say). An
admin presses **Approve glossary**, which accepts every proposal still pending (one that would be
refused stays under Flagged terms) and records who approved it and when; **Withdraw approval**
puts the show back on hold. While approval is on:

- the generate step transcribes no episode of a show whose glossary is missing, unreadable or not
  approved, and logs `held: N episode(s) wait because …`. The merge pass is not held;
- `glossary_audit --fix` only reports and removes nothing;
- when the glossary step leaves new proposals for a show, a `review.pending` notification goes
  out with the counts, as they come.

Two settings undo each other's work. `VERIFY_ARC_GATE=1` together with
`VERIFY_QUEUE_BLOCKED_EXPANSIONS=0` hides every name that misses an arc page from every human.
Setting `REPAIR_AUTO_DISMISS_WORDS` below 4 hides fixes a human would have accepted.

### Decision backend

With `VERIFY_BACKEND=decision`, verify asks a decision model to pick among the wiki candidates
instead of asking a chat model to write JSON. Each call sends the **show name, the term and the
candidate titles** to the provider; no dialogue leaves the machine. Acquire stays on the local
model unless you set `ACQUIRE_BACKEND=decision`.

| Var                             | Default                                                                               | Meaning                                                                                                                                                                                                                                                                     |
| ------------------------------- | ------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VERIFY_BACKEND`                | _(unset)_                                                                             | `llamacpp`, `ollama`, `openai` or `decision`. Unset follows `REPAIR_BACKEND` only when that is `llamacpp` or `ollama`; with `REPAIR_BACKEND=openai` the stage **refuses** until you set it                                                                                  |
| `ACQUIRE_BACKEND`               | _(unset)_                                                                             | Backend for acquire's LLM calls. Unset, acquire follows `VERIFY_BACKEND`, except that when that is `decision` it uses the local backend: the decision model scored 47% against the local model's 72% on the blind acquire pairs. `ACQUIRE_BACKEND=decision` opts acquire in |
| `VERIFY_DECISION_MODEL`         | `typesafe/jev-1.13` | Decision model. Live OpenRouter set (2026-11-26): the default `typesafe/jev-1.13`, `upstage/solar-decide-flash`, `openai/gpt-6-luna-decisions`; `mercury-decide:free` and `pplx-decider` were retired upstream and are refused. CommandCode serves `typesafe/jev` (paid). Span models are refused: they score one candidate at a time |
| `VERIFY_DECISION_URL`           | _(the provider's endpoint)_                                                           | Override the endpoint. It must be https and on the provider's host                                                                                                                                                                                                          |
| `VERIFY_DECISION_KEY_ENV`       | `OPENROUTER_JEV_API_KEY` for OpenRouter models, `COMMANDCODE_API_KEY` for CommandCode | The **name** of the variable that holds the key, never the key. Read at call time, never logged                                                                                                                                                                             |
| `VERIFY_DECISION_TAU`           | `0.5` (0 to 1)                                                                        | A pick at or above this confidence is `high` and may be written; below it, it is flagged                                                                                                                                                                                    |
| `ACQUIRE_DECISION_TAU`          | `0.8` (0.5 to 1)                                                                      | The same threshold for acquire's same-entity question                                                                                                                                                                                                                       |
| `VERIFY_DECISION_FALLBACK`      | `none`                                                                                | `none`: a failed call leaves the term pending for the next sweep. `local`: the local model decides instead                                                                                                                                                                  |
| `VERIFY_DECISION_LOCAL_BACKEND` | `REPAIR_BACKEND` if that is `llamacpp` or `ollama`, else `ollama`                     | The local backend the fallback uses                                                                                                                                                                                                                                         |
| `VERIFY_DECISION_BREAKER`       | `5` (0 to 1000)                                                                       | After this many failed terms in a row the provider is not called again this run. `0` turns the breaker off                                                                                                                                                                  |
| `VERIFY_DECISION_WORKERS`       | `1` (1 to 16)                                                                         | Concurrent decisions. One keeps a rate limit from multiplying                                                                                                                                                                                                               |
| `VERIFY_DECISION_RETRIES`       | `0` (0 to 5)                                                                          | Retries after a 429 or 5xx inside one call. The next sweep retries anyway                                                                                                                                                                                                   |
| `VERIFY_OPENAI_URL`             | _(unset)_                                                                             | Chat-completions URL for `VERIFY_BACKEND=openai`                                                                                                                                                                                                                            |
| `VERIFY_OPENAI_KEY_ENV`         | _(unset, no default name)_                                                            | The name of the variable that holds that key                                                                                                                                                                                                                                |
| `VERIFY_OPENAI_EXTRA_BODY`      | _(unset)_                                                                             | JSON object merged into the request body                                                                                                                                                                                                                                    |

At the end of a run verify prints one line, for example
`decision backend: model=typesafe/jev calls=986 ok=985 failures=1 fallbacks=0 pending=1`.

### Arc tags and wiki scope

The arc stage fetches the wiki pages for each arc (or, for shows with no arc names, a scope you
configure) and stores the titles in the glossary. Names are then tagged with their arcs, which
puts the current arc's names first in the repair prompt, and the titles can gate verify's writes.
See [Glossary file](#glossary-file) for the stored keys.

| Var                 | Default                     | Meaning                                                                                                                                                                                                                                                             |
| ------------------- | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `GLOSSARY_ARC_TAGS` | `0` (read by `gen_loop.sh`) | `1` runs the `--tag-arcs` pass for each show, between acquire and verify                                                                                                                                                                                  |
| `ARC_TAGS_TIMEOUT`  | `600`                       | Seconds one `--tag-arcs` run may take                                                                                                                                                                                                                               |
| `ARC_MIN_TITLES`    | `10`                        | An arc with fewer wiki titles counts as missing. The smallest real One Piece arc has 38                                                                                                                                                                             |
| `VERIFY_ARC_GATE`   | _(off)_                     | `1` flags a would-be write whose title is on no arc page (`not-in-arc-pages`). It does nothing, and says so once, unless every arc of the show has stored titles with finished redirects. On the audit set it blocked 45 of 119 wrong writes and 8 of 42 right ones |
| `WIKI_HOST_ALLOW`   | _(unset)_                   | Legacy, no longer consulted: `wiki_scope` accepts any public https host whose URL ends in `api.php` (P22). Kept so an existing config still validates                                                                                                               |
| `WIKI_ALLOW_HTTP`   | _(unset)_                   | `1` lets `glossary_verify` fetch an `http://` wiki, for tests. `wiki_scope` is always https                                                                                                                                                                         |
| `WIKI_MIN_ARTICLES` | `50`                        | A wiki found automatically must hold at least this many articles, so a small wiki that shares the show's name is skipped for the next candidate. A wiki set by hand is used as given; the glossary audit warns when a stored wiki is smaller (#349)                 |

Every wiki fetch is https-only. A redirect to another scheme is refused before the request is made.

### Glossary locks

| Var                              | Default | Meaning                                                                                                                                                            |
| -------------------------------- | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `GLOSSARY_LOCK_WAIT`             | `5`     | Seconds an unattended stage waits for a busy glossary. After that it logs `glossary busy: <stage> skipped` and exits 0, so the nightly loop never waits on a human |
| `GLOSSARY_LOCK_WAIT_INTERACTIVE` | `600`   | Seconds a human's `--review`, `--revert` or `--prune-no-match` waits for the final write. On a timeout the answers are saved and applied at the next `--review`    |

### Mux

| Var                       | Default                  | Meaning                                                                                           |
| ------------------------- | ------------------------ | ------------------------------------------------------------------------------------------------- |
| `KEEP_LANGS`              | `eng,en,dut,nld,nl,und,` | Audio and subtitle languages kept                                                                 |
| `SUB_LANGS`               | `eng,en,und,`            | Subtitle languages considered as a reference                                                      |
| `MIN_FREE_GB`             | `5`                      | Skip a mux below this free space rather than failing                                              |
| `DUR_TOL`                 | `2`                      | Seconds of duration mismatch tolerated                                                            |
| `DUB_SUFFIX`              | (retired)                | Retired by #429: the signs merge reads the working `.eng.dubtitles.srt.work`                     |
| `MUX_KEEP_ALL_SUBS` | `0` | Keep every embedded subtitle track when muxing. Off applies `KEEP_LANGS`, which can drop a mislabeled English track |
| `SIGNS_MERGE` | `0` | `1` merges the release's signs and songs exactly as typeset. Off, its English lyrics and translated on-screen text show at the top as plain text |
| `DUB_FANSUB_FONT` | `1` | With `SIGNS_MERGE=1`: reuse the font the fansub track asked for |
| `SIGNS_CROSS_TRACK_DEDUP` | `1` | With `SIGNS_MERGE=1`: remove a sign that two tracks both carry |
| `RESTORATION_PASS` | `1` | Run the punctuation, capitals, spacing and house-style pass. `0` leaves every card as its source produced it |
| `RESTORATION_REPASS` | `1` | Run that pass once per restoration epoch on episodes already delivered |
| `PRESENTATION_REPASS` | `1` | Rebuild card structure and display timing once per presentation epoch on episodes already delivered |
| `REVIEW_GATE_SHOWS`       | _(empty)_                | Shows whose episodes wait for review before muxing                                                |
| `REVIEW_GATE_STALE_DAYS`  | `7`                      | A hold older than this is reported loudly and **stays held**. It buys a log line, never a release |
| `MEDIA_UID` / `MEDIA_GID` | `1000` / `100`           | Ownership set on written files. Editable in Settings > General; requires a restart |

The muxed `Dubtitles` track is appended last and flagged default, so the relative order of the other subtitle tracks is unchanged while players pick it up through the default flag. An MP4 or M4V source is removed only after the remuxed MKV verifies and the stamp writes. If the stamp write itself fails, the new MKV is rolled back and the original file is left untouched, so a failed run always leaves something complete on disk. Plex reads `.ass` sidecars and renders styling and positioning on direct-play clients; transcoding clients burn them in.

### Review server

| Var                     | Default                | Meaning                                                                                                                                           |
| ----------------------- | ---------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| `REVIEW_PORT`           | `8842`                 | Listen port. Editable in Settings > General; requires container restart                                                                           |
| `REVIEW_BIND`           | `0.0.0.0`              | Listen address. Editable in Settings > General; requires container restart                                                                        |
| `REVIEW_TOKEN`          | _(retired for web UI)_ | Retired for browser access. On initial startup without an API key file, an existing value is imported once into `/config/apikey` and then retired |
| `REVIEW_AUTH`           | _(unset)_              | Set to `off` to disable authentication entirely (see Authentication). Container environment only: it is decided before the settings store can be read, and every secrets write is gated on it, so the page never offers it |
| `REVIEW_MAX_CONCURRENT` | `16`                   | Concurrent request cap                                                                                                                            |
| `REVIEW_STEMS_TTL`      | `30`                   | Seconds an episode listing is cached                                                                                                              |
| `REVIEW_RESTART`        | `15`                   | Seconds before restarting the server after an exit                                                                                                 |
| `BAZARR_URL` / `BAZARR_API_KEY` | _(empty)_ | Optional, read-only: the review page then lists the subtitles Bazarr knows for an episode. The pipeline never uses them |
| `REMOTE_PATH_MAPPINGS` | _(empty)_ | `remote=local` pairs that map the paths in a Sonarr or Radarr webhook onto library paths. Requires a restart |

### Logging

| Var          | Default | Meaning                                                                                                                                                            |
| ------------ | ------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `LOG_DETAIL` | `off`   | Print extra detail in the container log: the publish-gate checklist, gate_fix attempts and repair decisions (Settings > General). Off keeps the normal output |

### Ordering and watch queue

| Var                                        | Default                     | Meaning                                                                                                                                                                                                                   |
| ------------------------------------------ | --------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `LIBRARY_SWEEP`                            | `True`                      | When True (default), loops sweep the whole library. When False, generator processes only queued requests and merge pass covers shows with requests pending, running, or finished in the last 7 days (Settings > Schedule) |
| `SEASON_START`                             | `0`                         | Global watch-order start season                                                                                                                                                                                           |
| `SEASON_PRIORITY_FILE`                     | _(unset)_                   | Per-show start seasons                                                                                                                                                                                                    |
| `WATCH_QUEUE_WINDOW_DAYS`                  | _(unset: step skipped)_     | Days of watch history to consider                                                                                                                                                                                         |
| `WATCH_QUEUE_PIN`                          | _(unset)_                   | Always queue this show first, watched or not                                                                                                                                                                              |
| `WATCHSTATE_URL` / `WATCHSTATE_API_KEY`    | _(empty)_                   | WatchState source                                                                                                                                                                                                         |
| `JELLYFIN_URL` / `JELLYFIN_API_KEY` / `JELLYFIN_USER` | _(empty)_ / _(empty)_ / _(empty: every user)_ | Jellyfin direct watch source; an empty user aggregates all users                                                                                                                                        |
| `PLEX_URL` / `PLEX_TOKEN` / `PLEX_SECTION` | _(empty)_ / _(empty)_ / `7` | Plex refresh and watch source                                                                                                                                                                                             |
| `PLEX_PATH`                                | _(empty)_                   | Path prefix Plex sees, if it differs                                                                                                                                                                                      |
| `JIMAKU_API_KEY`                           | _(empty: acquisition off)_  | Free key from jimaku.cc; used by `dubtitlerr.core.refs.acquire` to fetch a Japanese reference track for a show whose release ships none. Write-only secret in Settings > Connect |

**How a watched show finds its folder:** by the show's TVDB id first — WatchState's
`parent.guid_tvdb`, the `tvdb://` Guid on the Plex show, or Jellyfin's `ProviderIds.Tvdb` —
against the `{tvdb-N}` in the folder name. Without an id it falls back to the title: exact,
then with the `(YYYY)` kept, then with it stripped, then case/punctuation-insensitive. A
title two folders share (e.g. `JoJo's Bizarre Adventure` for both the 1993 and 2012 series)
is reported as unmatched, never guessed — so name your folders `Title (YYYY) {tvdb-N}` and
the id settles it.

**No media server, no order file.** On the first sweep the generate loop builds
`anime_order.txt` from the top level of `ANIME_ROOT`: every folder holding a video becomes a
show, newest episode first. It never overwrites an existing file, so a hand-written list or a
watch-queue result stays authoritative. This is the fresh-install bootstrap, not a watch-order
replacement — once Plex, WatchState or Jellyfin is configured, that source owns the queue.

### Loop cadence

| Var                                        | Default                | Meaning                                                                                                                                                  |
| ------------------------------------------ | ---------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `MERGE_INTERVAL`                           | `600`                  | Seconds between merge passes                                                                                                                             |
| `MERGE_WINDOW`                             | _(empty, always)_      | Hours a merge sweep may run, `HH:MM-HH:MM`. May cross midnight. The end is exclusive. Set it when the repair backend is only up part of the day          |
| `STOP_FLAG`                                | `/tmp/dubtitlerr.stop` | File the entrypoint creates on SIGTERM/SIGINT or an API Stop. While it exists, loops stop starting work. Deleted at startup. Unset (manual runs), nothing ever stops |
| `PROCESSING_STATE_FILE`                    | `$CONFIG_DIR/processing.json` | Persisted `running` / `paused` / `stopped` state, with who and when. Created as `paused` at boot when absent |
| `PROCESSING_POLL_INTERVAL`                 | `15`                   | Seconds a paused loop sleeps between boundary checks                                                                                                    |
| `RESCAN_INTERVAL`                          | `21600`                | Idle seconds after a full generate sweep                                                                                                                 |
| `ACQUIRE_TIMEOUT`                          | `1800`                 | Seconds                                                                                                                                                  |
| `VERIFY_TIMEOUT`                           | `1200`                 | Seconds                                                                                                                                                  |
| `AUDIT_TIMEOUT`                            | `300`                  | Seconds the per-show names-hygiene audit may take (read-only; a timeout just logs)                                                                       |
| `LLM_TIMEOUT_CONNECT` / `LLM_TIMEOUT_READ` | `10` / `120`           | Seconds                                                                                                                                                  |

---

## Settings pages

Every environment variable the pipeline reads has a row under **Settings** in the web UI, in nine categories: General, Library, Transcription, Glossary, Repair, Connections, Output, Schedule and Connect. `#/settings` shows one card per category. `#/settings/<category>` shows the rows of that category.

**Connect** carries more than rows. Besides `PLEX_URL`, `PLEX_TOKEN`, `PLEX_SECTION`, `WATCHSTATE_URL`, `WATCHSTATE_API_KEY`, `JELLYFIN_URL`, `JELLYFIN_API_KEY`, `JELLYFIN_USER`, `PLEX_PATH` and the webhook access rows, it holds the **Notifications** panel. Notification providers are a user-defined list stored beside Connections and have no environment variable; see [Notifications](#notifications).

**Transcription** carries the endpoint model picker. **Fetch endpoint models** posts `{"endpoint": "transcription"}` to `POST /api/settings/models`, probes the saved `ASR_URL` (with `/audio/transcriptions` stripped, at its `/v1/models`), and fills `ASR_MODEL` — only on **Save Changes**. The row also states the hard requirement: the endpoint model must return word timestamps (the `timestamp_granularities[]` parameter). `openai/whisper-1` is the only hosted model that does, it retires on **2027-02-26**, and no hosted replacement returns them; [Choosing an ASR model](Choosing-an-ASR-Model.md#hosted-endpoints-and-a-date-worth-knowing) compares the options. `WHISPER_MODEL` is a local model file rather than a server listing, so it keeps its free-text field.

Every row the pipeline reads is editable, with two exceptions that the page explains on the row itself. The bootstrap values ("Set in the container environment"), the keys derived from a Connection ("Set through a Connection") and the retired keys ("Retired: no longer read") stay read-only because another surface owns them. A short list of rows the running processes cannot honour also stays read-only, each carrying its own reason (see [Rows that stay read-only](#rows-that-stay-read-only)). For a signed-in user who is not an admin, the rows that would be editable are read-only and say "Only an admin can change settings". **Show Advanced** in the toolbar reveals the rows that rarely change — the tuning knobs are advanced rows, so turn it on to see most of the glossary, repair and transcription thresholds. The bootstrap values always list, under General.

**What the container keeps.** Two values are not editable, and the read order is the reason:

- `REVIEW_AUTH` (authentication mode) is the switch that decides whether the review server enforces roles, and every write to `secrets.json` is gated on it. A page that could set it would make the store's own write path self-authorising: a stolen session could turn authentication off, and turning it back on would depend on the state it may have just replaced. It is read when the server starts, before the page exists, so it stays in the container environment.
- `TZ` is not a DubTitlerr setting at all: nothing in the pipeline reads it. It reaches the C library (log timestamps, and `time.localtime` for the merge window) from the container runtime, so it belongs to the deployment.

Everything else that used to be "needed before the store can be read" is now a normal row: `ANIME_ROOT`, `MERGE_ROOTS`, `MUX_ROOTS`, `MEDIA_UID` and `MEDIA_GID` under General (stored in `settings.json`, applied at the next restart, and overriding a container value), and `JIMAKU_API_KEY` under Connect as a write-only secret. A deployment that seeds them in the container environment keeps working unchanged: a stored value wins over the environment, the environment wins over the default, and a row with neither falls back to the default above.

Where a value comes from, in order: what you saved in the UI (**Set here**), else the container's environment (**From the container**), else the built-in default (**Default**). A saved value that hides an environment value reads "Overrides the container value". Resetting a row removes your saved value, so the container value or the default applies again.

Saved values live in `$CONFIG_DIR/settings.json` (values, Connections and stage choices) and `$CONFIG_DIR/secrets.json` (the secrets, mode 0600). Each save keeps one `.prev` copy of each file and writes one log line that names the keys and never a secret value.

| A row says       | The change applies                                                                                                                                                                                                                                                                        |
| Restart required | after the builder restarts. The rows you can change that need one are the web port and address, the review server's concurrency and episode-list cache, the merge interval and window, the library roots (`ANIME_ROOT`, `MERGE_ROOTS`, `MUX_ROOTS`), the media ids (`MEDIA_UID`, `MEDIA_GID`), the webhook token and path mappings. The read-only rows carry the same badge, for example the sign-in values, the container paths and the timing-comparison tool thresholds. |

After a save that changed a restart-only row the page offers **Restart Now** and **Restart Later**. Restart Now asks the builder to finish the episode in flight and stop. Restart Later leaves a "Restart pending" banner until the next start. The banner appears whenever a saved restart-only value is not running yet. The container comes back only with a restart policy of `unless-stopped` or `always`, and the supplied `compose.yaml` sets `unless-stopped`.

#### Rows that stay read-only

Eleven rows stay read-only because the running processes cannot honour an edit, and each row says why:

| Row | Why it stays read-only |
| --- | --- |
| `ANIME_ORDER` | The watch queue rewrites this file as root, so a saved path could be overwritten by a show list. |
| `DECISIONS_DIR`, `REQUESTS_DIR`, `SCHEDULE_FILE`, `HEARTBEAT_PATH`, `RESCAN_INTERVAL`, `GLOSSARY_LOCK_WAIT` | The web server is long-lived and reads these at startup, while the loops re-read them at every boundary. A saved value would reach the loops but not the server until the container restarts, so the two would disagree about where requests, verdicts, the schedule or the heartbeat live, or about how long a glossary lock waits. |
| `WIKI_ALLOW_HTTP` | The web server checks a glossary's `wiki` URL against it in the running process, so a saved value would not reach that check until a restart. |
| `WIKI_HOST_ALLOW` | No stage reads this value; it is listed for documentation only. |
| `ACQUIRE_NO_CACHE`, `VERIFY_NO_JOURNAL` | These read presence, not truth: any exported value, including `0`, turns the cache or the journal off. A stored "off" could therefore never be turned back on from the page. |

Everything else in this section's tables is editable from the Settings page. A value saved there takes effect at the boundary the row shows.

**Connections** are named LLM servers: a kind (llama.cpp, Ollama or OpenAI-compatible), a URL, a model, a second model for repair, an extra request body and connect and read timeouts. Each stage (repair, restore, verify, decision, acquire) picks one. A stage with no Connection keeps the container's own settings. Only an admin can save them or run Test.

Rules a saved Connection obeys:

- The URL must not carry a query or a fragment. Tokens belong in a secret field.
- Addresses in 169.254.0.0/16 and fe80::/10 are refused, and so are the cloud metadata addresses 100.100.100.200 and fd00:ec2::254. Loopback and LAN addresses are fine.
- An API key is write-only. You can set it or clear it, and nothing ever shows it again. It is 8 to 512 characters on one line. Only an OpenAI-compatible Connection holds one, and it is only sent over https, or to a loopback host. An OpenAI-compatible Connection **needs** a key: a self-hosted OpenAI-compatible server that requires none (llama-swap, vLLM with `--api-key` off) belongs on the **llama.cpp** kind, which sends the same `/v1/chat/completions` request with no `Authorization` header.
- The extra request body is write-only too. The page shows Set or Not set and a Replace body field. Only an OpenAI-compatible Connection carries one.
- Changing a URL or a kind clears the stored key unless you enter the key in the same save.
- The decision stage accepts only the hosts the decision client calls: openrouter.ai, api.commandcode.ai, or loopback.
- Verify and acquire can each **Follow the decision stage** instead of naming a connection. Acquire on the decision model
  uses `ACQUIRE_DECISION_TAU` (default 0.8) as its cut-off; verify can keep its own text model at the same time.
- **Test** asks the server to probe a saved Connection with its own timeouts.
- **Probe** asks a saved Connection's model a few questions and remembers the answers. It sends at most seven small synthetic requests (admin-only `POST /api/settings/probe` with `{"connection": "<name>"}`), to that Connection's own address only, the same way **Test** does, with the key in the header. It finds out:
  - whether the model thinks before answering, and if so which known request field turns that off. It tries `reasoning: {enabled: false}` (OpenRouter), `chat_template_kwargs: {enable_thinking: false}` (vLLM, SGLang, llama.cpp), then `reasoning_effort` `none` and `minimal` (OpenAI-style), and keeps the first that gets a plain answer. A llama.cpp or Ollama Connection already sends its own off switch, so a probe only reports whether the model still thinks;
  - whether JSON mode (`response_format: json_object`) works;
  - whether the model answers a repair prompt with one clean line (ok), with a wrapper the pipeline strips (wrapped), or not usefully (failed).

  The stage settings then send the field that worked, underneath the Connection's own extra request body, which always wins. A probe never changes a token limit. Changing the Connection's URL, kind or model forgets the probe. `GET /api/settings` shows each probe under `probes` (what it found and when, never the URL or the key). Each saved Connection card shows its last probe in one line, and a hosted Connection that has never been probed says **Not probed yet**. Like **Test**, **Probe** works only on a saved, unedited Connection.
- **Fetch models** asks the server what it offers and fills the Model field from the answer. The probe is one admin-only `POST /api/settings/models` with `{"connection": "<name>"}`; the server reads the stored key, never returns it, and never follows a redirect. An OpenAI-compatible or llama.cpp Connection is asked at its base `/v1/models`, Ollama at `/api/tags`, and the two operations are stripped from the stored URL first (`/chat/completions`, `/audio/transcriptions`, `/api/generate`). A server that needs no key (a llama-swap on loopback) answers fine; a server that does not answer at all leaves the free-text field as the fallback. Picking an id only fills the field: nothing is saved until **Save Changes**, like every other edit.

Model choice, in short (the pages linked below argue it): repair tolerates a small 3–4B instruct model, restore runs the same family as repair, and verify, decision and acquire reason over names and need a capable model. The Connections page carries these hints under each stage picker and links [Choosing a repair model](Choosing-a-repair-model.md).

Secrets (the Plex token, the WatchState and Jellyfin keys, the Jimaku key, the webhook token, Connection keys and notification credentials) are entered only by a signed-in admin. Until login is enabled the page shows "available after login is enabled" and a plain set or not set.

The first start after the upgrade imports the keys an existing `runtime.env` carried: `REPAIR_MODEL`, `VERIFY_BACKEND`, `VERIFY_DECISION_MODEL`, `REQUIRE_ENG` and `ACQUIRE_APPLY`. A `REPAIR_PROFILE` choice becomes the repair stage. The old `RUNTIME_VERIFY_BACKENDS` and `RUNTIME_DECISION_MODELS` opt-in filter still applies to what is imported. The file is renamed `runtime.env.migrated`, or an empty one is written so the import runs once. Under its own `profiles.migrated` marker, each `REPAIR_PROFILES` entry becomes a Connection. `REPAIR_PROFILES`, `RUNTIME_VERIFY_BACKENDS` and `RUNTIME_DECISION_MODELS` are retired: nothing reads them after that, and General lists them while they are still set.

### Notifications

The **Notifications** panel under Settings > Connect (`#/settings/connect`) is a list of outbound providers. Each one is a destination: a name, a kind, a `triggers` list, and that kind's fields. An admin saves the list and runs Test; a signed-in non-admin sees the providers read-only. Resetting the Connect category clears the list.

Providers live in `$CONFIG_DIR/settings.json` under `notifications` (visible fields) and `$CONFIG_DIR/secrets.json` under `notifications.<name>` (the write-only parts, mode 0600). `dubtitlerr/core/notify.py` reads exactly those keys, so the panel and the sender cannot disagree about the file layout. There is no environment variable and no config file of its own: an install with no providers is a silent no-op.

**Kinds and fields.**

| Kind      | Visible fields     | Write-only secret | Sends |
| --------- | ------------------ | ----------------- | ----- |
| `discord` | `link_url` (optional) | `url` (webhook) | `POST` one embed per event (below) to the webhook URL |
| `ntfy`    | `server`, `topic`  | `token` (optional)| `POST server/topic` with the summary as the body, `Title: <event>`, `Priority: 5` on `pass.failed` and `default` otherwise, `Authorization: Bearer <token>` when a token is set |
| `webhook` | _(none)_           | `url`             | `POST` the JSON envelope (below) verbatim |

| Field      | Applies to     | Rule |
| ---------- | -------------- | ---- |
| `name`     | all            | letters, digits, `.`, `_`, `-`; up to 64 characters; unique |
| `kind`     | all            | `discord`, `ntfy` or `webhook` |
| `enabled`  | all            | `false` stores the provider and never sends to it |
| `triggers` | all            | a list of event names from the table below; empty means nothing is sent |
| `server`   | `ntfy`         | required; an http(s) URL passing the guards below |
| `topic`    | `ntfy`         | required; letters, digits, `_`, `-`; up to 64 characters |
| `url`      | `discord`, `webhook` | required; http(s), one line, 1 to 512 characters, passing the guards below |
| `token`    | `ntfy`         | optional; one line without spaces or control characters, 1 to 512 characters |
| `link_url` | `discord`      | optional; an http(s) URL passing the guards below. Absent (or unusable, if edited by hand) means the embed carries no link |

The webhook envelope is `{"event", "at", "host", "loop", "summary", "counts", "detail"}`. It has no `version` field: the repo exposes no runtime application version, so inventing one would give a consumer nothing it could check.

**The Discord embed.** One embed per event: the event's title, a severity colour (green for a completed sweep, merge or delivery; blurple for `run.requested`; amber for `review.pending` and `episode.refused`; red for `pass.failed`), the summary as its description, the `counts` (and scalar `detail` entries) as inline fields, a footer naming the host and loop, and a UTC timestamp. Every string is clipped to Discord's per-embed limits, and `allowed_mentions` stays empty so a summary can never ping a role. With `link_url` set, the embed's title also links to the review-workspace view the event belongs to — `#/runs` for `run.requested`, `#/inbox` for `review.pending`, `#/dashboard` otherwise. The link names a view, not an episode: the workspace's hash router addresses views only. The `ntfy` and `webhook` kinds are unchanged.

**Triggers.**

| Event               | Sent when | Carries |
| ------------------- | --------- | ------- |
| `run.requested`     | a run request is created from the web UI or the API (in-process, by the review server) | summary naming the show |
| `sweep.completed`   | a generation sweep ends | `shows`, `failed`, `review_pending` |
| `merge.completed`   | a merge pass ends | `delivered`, `failed`, `total_done` |
| `pass.failed`       | a loop or stage failure fence: a stalled generate pass, a merge pass that cannot start (missing `ffmpeg`, `mkvmerge`, `pysubs2` or library root), or the generate loop exiting | `detail`: `{"stage", "reason"}` |
| `review.pending`    | a generation sweep ends with unresolved review items (count > 0) | `pending` |
| `episode.delivered` | a merge pass delivers an episode. Off by default in the panel, because it is one message per episode | `detail`: `{"mode": "mux"}` or `"sidecar"` |
| `episode.refused` | a merge pass parks an episode its publish gate refused, after the one deterministic repair attempt. Opt in per provider in the panel: a parked episode is a thing a human has to see | `detail`: `{"stage": "publish-gate"}` |

A provider receives only the events its `triggers` list names. For `episode.delivered` and
`episode.refused` the merge pass asks once per pass whether any enabled provider subscribes
(`python3 -m dubtitlerr.core.notify subscribed`), so an unsubscribed install pays no per-episode
subprocess. A refusal is escalated once per distinct finding: re-attempting the same un-normalizable
file on the next pass keeps the merge log line but does not repeat the message.

**Delivery semantics.**

- One request per provider per event, with a single 10-second timeout: urllib exposes one timeout covering connect and reads, so connect cannot be bounded separately from reads.
- A timeout, a network error or a 5xx retries **once**. A 4xx does not retry.
- Delivery never raises and never fails or stalls a run: the loops call it with `|| true`, the review server calls it in-process around a request that is already written, and the CLI exits 0 even when every delivery failed. A failure is one log line naming the provider, the event and the outcome.
- **Secrets never reach a log.** No message contains a webhook URL, a token, or the exception text; the log records only the outcome (`ok`, `HTTP <status>`, `timeout`, `network error`).
- URL safety mirrors Connections: http(s) only, no user name or password in the URL, and a refusal for link-local (`169.254.0.0/16`, `fe80::/10`) and cloud metadata addresses however they are spelled. Loopback and LAN hosts are allowed. A redirect is followed only into the same safe URL space.
- An unusable `settings.json` or `secrets.json`, an unknown kind, or a missing secret is logged and skipped; nothing else in the pipeline changes.

**Test button.** Save the provider first, then click Test. The page enables the button only when the provider exists on the server and its kind, server and topic match what is stored, with no unsaved secret typed into the row — Test exercises the saved configuration, not a draft. The page calls `POST /api/settings/test` with `{"notification": "<name>"}` (admin), which reaches the same code path as the CLI and sends a `notification.test` event to that provider regardless of `enabled` or its triggers. Discord and webhook providers hold their URL as a write-only secret, so the URL must be entered and saved before the button can work.

The same sender is available without the UI:

```sh
python3 -m dubtitlerr.core.notify test  --name <provider>
python3 -m dubtitlerr.core.notify send  --event sweep.completed --summary "..." --counts '{"shows": 12}'
python3 -m dubtitlerr.core.notify subscribed --event episode.delivered   # exit 0 when some provider subscribes
```

---

## Glossary file

`$GLOSSARY_DIR/<Show folder name>.json`. Keys not listed here are ignored on load. The wiki-verifier is reusable on its own: it makes any mined or community-submitted glossary as accurate as a hand-curated one.

```json
{
  "show": "One Piece",
  "wiki": "https://onepiece.fandom.com/api.php",
  "initial_prompt": "This is One Piece. Spell names correctly: Luffy, Zoro, ...",
  "unanchored_repair": false,
  "names": ["Luffy", "Zoro", "Spandam"],
  "phrases": ["Enies Lobby", "Water 7"],
  "hard_fixes": { "ruffy": "Luffy", "spondum": "Spandam" },
  "verified": ["Luffy", "Zoro"],
  "flagged": { "Raftel": { "reason": "respelling-needs-review", "canonical": "Ratel" } }
}
```

| Key                  | Type   | Meaning                                                                                                                                                                   |
| -------------------- | ------ | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `show`               | string | Display name, used in prompts                                                                                                                                             |
| `wiki`               | string | MediaWiki API URL override (editable on the Glossary page with admin Test verification; empty auto-detects)                                                               |
| `initial_prompt`     | string | Passed to Whisper. **Measured to make no difference** to output; kept for compatibility                                                                                   |
| `unanchored_repair`  | bool   | `true` when your copies of this show carry no English subtitles for the Japanese audio                                                                                    |
| `names`              | list   | Proper nouns                                                                                                                                                              |
| `phrases`            | list   | Multi-word terms                                                                                                                                                          |
| `hard_fixes`         | object | Exact replacements. A key containing a space is matched as a phrase, otherwise as a token. Keys are lowercased on load                                                    |
| `verified`           | list   | Verifier bookkeeping                                                                                                                                                      |
| `flagged`            | object | Terms a human still has to decide, or that the verifier could not confirm. Each value is a reason string or an object `{"reason", "canonical", ...}`. See the table below |
| `known`              | list   | Terms a human marked correct as they stand                                                                                                                                |
| `acquired`           | object | Provenance of each name acquisition or a human review wrote                                                                                                               |
| `review_rulings`     | object | Durable review verdicts, keyed by the casefolded term: `{decision: "dismiss"\|"apply", reason, canonical, by: "auto"\|"operator", policy}`. A dismissed variant never re-queues |
| `review_policy`      | object | Last per-tier counter snapshot written by the review policy (P33 reads this)                                                                                              |
| `arc_titles`         | object | Arc name (or `scope:<rung>:<season>`) to the wiki titles stored for it. Written by `--tag-arcs`                                                                           |
| `arc_coverage`       | object | Per arc: how many titles, whether redirects finished, whether it is waived or stale. The gate trusts this                                                                 |
| `arc_titles_missing` | list   | Arcs whose fetch came back empty, partial or under `ARC_MIN_TITLES`. While it is non-empty the arc gate does nothing                                                      |
| `arc_tags`           | object | Lower-cased name to the arcs it belongs to                                                                                                                                |
| `arc_aliases`        | object | `{"Water Seven": "Water 7"}`: the wiki page to fetch for a season whose arc has another name. You write it                                                                |
| `arc_waived`         | list   | Seasons you accept as covered with no wiki titles, such as seasons that are not arcs. You write it                                                                        |
| `wiki_scope`         | object | Scope for a show with no arc names. See [Wiki scope](#wiki-scope)                                                                                                         |

**Flag reasons.** What a human sees in `python3 -m dubtitlerr.glossary.glossary_acquire --review`:

| Reason                      | What it asks                                                                                                    | `y` does                            |
| --------------------------- | --------------------------------------------------------------------------------------------------------------- | ----------------------------------- |
| `respelling-needs-review`   | The model picked a different spelling, or a same-length expansion the whole-word guard refused                  | Writes the fix                      |
| `common-word`               | An ordinary one-word term the model wants to expand                                                             | Writes the expansion to `phrases`   |
| `not-in-arc-pages`          | The title is on no arc page (only with `VERIFY_ARC_GATE=1`)                                                     | Writes the expansion to `phrases`   |
| `expansion-guarded`         | An expansion a guard blocked, shown only when `VERIFY_QUEUE_BLOCKED_EXPANSIONS=1` and the title has more tokens | Writes the expansion to `phrases`   |
| `low-confidence`            | The model had a candidate and was not sure                                                                      | Accepts the candidate               |
| `possessive_floor_crossing` | A possessive form that crossed the mining floor                                                                 | Keeps both forms                    |
| `unseen-needs-evidence`     | A real spelling difference the transcript never corroborates                                                    | Accepts the candidate               |
| `conflicts-with-curated-fix`| The proposal disagrees with a fix a person owns                                                                 | Overrides the curated fix           |
| `no-wiki-match`             | A tier-B candidate from a different lookup, not on this wiki's title list                                       | Accepts the candidate               |
| `no-match`                  | No candidate. Not queued unless `VERIFY_QUEUE_NO_MATCH=1`                                                       | Marks the term correct as it stands |

`--review` lists decisions first, in that order, and collapses the no-match terms into one line;
`--review --all` lists them too, and `--review --prune-no-match` removes the stored ones.
An answer is applied only to the proposal the human saw: if the term was flagged again with a
different canonical before the answer could be written, the answer is skipped and logged.

### Wiki scope

A show whose seasons carry no arc names (Naruto, Pokémon, a one-season show) gets its spelling
universe from a `wiki_scope` block in its glossary. `--tag-arcs` resolves one scope per library
season, or one for the whole show, and stores only **complete** results: a failed request, a
partial listing or an unparseable table stores nothing. The library files need an `SxxExx` tag in
their names for the season and episode scopes.

| Rung          | Reads                                                                                                                                       | Use for                                           |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| `arc_index`   | An index page with one table per part (arc, chapters, episodes). Library episodes are mapped to the table's numbering with `season_offsets` | Naruto, Naruto Shippuden                          |
| `season_page` | One wiki page per season, with episode codes and episode titles dropped                                                                     | Pokémon (`S01` to `S25` on Bulbapedia)            |
| `whole_wiki`  | Every page of the wiki, with chapter, volume and episode pages dropped                                                                      | One-season shows (Marriagetoxin, Chainsmoker Cat) |

```json
{
  "wiki_scope": {
    "rung": "arc_index",
    "wiki": "https://naruto.fandom.com/api.php",
    "index_page": "Plot of Naruto",
    "part": "Part II",
    "season_offsets": { "2": 32, "3": 53 }
  }
}
```

A whole-wiki scope tags no names and is left out of the arc gate's universe, because it contains
every page verify could propose. Do not rely on a wiki's `Category:Characters`: Chainsmoker Cat's
has one member of 33. The full key list is in the docstring of `wiki_scope.py`.

The `wiki` URL is not Fandom-only: any public https MediaWiki `api.php` works, Wikipedia included
(`https://en.wikipedia.org/w/api.php`). Automatic probing still suggests `*.fandom.com` candidates
only; a plain MediaWiki is an explicit per-show choice. A URL that is not an `api.php` endpoint, a
non-https URL, or an internal/link-local host is refused before any request.

### Names-hygiene audit

`glossary_audit` cross-references a glossary's `names` against its own `flagged` map and the wiki
cache, and **acts on** entries that are junk-classified yet still listed as names: a flag reason
(`english-word`, `sentence-initial-only`, `common-word`, `no-match`, `below-floor`)
or a capitalised ordinary English word with no exact wiki page. An exact wiki title protects a name
however ordinary it looks (`Fern`, `Hero`, `Land`), and a lowercase entry (`mana`, `mage`) is treated
as curated prompt vocabulary, never junk. It runs in the nightly sweep right after VERIFY with
`--fix`, which removes what it reported and logs the removal to `<glossary>.cleanup.json` (newest 20
runs); a second sweep finds nothing and writes no new log entry. Without a cached wiki index nothing
is removed: the entries are listed as `unevaluated` rather than guessed, because the exact-title
check is what protects real cast. By hand:

```sh
python3 -m dubtitlerr.glossary.glossary_audit "/config/glossaries/<Show>.json" [--titles FILE] [--fix]
```

Exit `0` = nothing left to fix (clean, or clean after `--fix`), `1` = junk reported but not removed
(`--fix` had no wiki to decide on, or the report-only mode was used), `2` = the glossary could not be
read.

### Review policy: tiers, durable verdicts and backfill

VERIFY and ACQUIRE re-classify the same unsettled terms every sweep, so guard verdicts used to pile
up as review entries (Frieren: ~666 of 798; the live library reached 1,877, 82% of them
`english-word`). The review policy now resolves each generated verdict by tier, at generation time:

| Tier | Reasons | What happens |
| ---- | ------- | ------------ |
| 1 | `english-word`, `below-floor`, `sentence-initial-only` | Dismissed into `archived_flags` counts + `.archived.jsonl`. **Guardrail:** only when the variant matches no exact wiki title, no cast term (`names`/`phrases`/`known`/`acquired`) and no `hard_fix`; without cached wiki titles the verdict is queued (fail-closed) |
| 2 | `respelling-needs-review`, `possessive_floor_crossing` | The correction is applied as a `hard_fix` only when the canonical is already a glossary canonical (names/phrases/fix value), the effect is a spelling fix, and no curated fix disagrees. Anything else is queued |
| 3 | `unseen-needs-evidence`, `conflicts-with-curated-fix`, `no-wiki-match`, and every unknown reason | Queued: the only entries that need a person |
| — | `common-word`, `no-match` | Collapsed to counts (P24); neither carries a decision |

Every dismissal/approval (auto or operator) writes a durable `review_rulings` entry, so the same
variant+reason cannot re-enter the queue on a later sweep. Auto decisions also append a JSON line to
`<glossary>.review-audit.jsonl` with the shape shared with the P33 audit view:

```json
{"at": 1795319493.2, "term": "Magic", "reason": "english-word", "decision": "dismiss",
 "tier": 1, "canonical": "Magic Knight", "applied": null, "guard": null,
 "by": "auto", "policy": "p32-v1", "show": "Frieren ..."}
```

`undo` removes an auto ruling and the fix only if the policy wrote it (a human-owned `run: review`
fix is never touched). Drain an existing pile with the backfill tool; it reads each show's cached
wiki titles and leaves the file byte-identical when nothing is due:

```sh
python3 -m dubtitlerr.glossary.review_policy "/config/glossaries/<Show>.json" [--titles FILE] [--dry-run]
python3 -m dubtitlerr.glossary.review_policy --dir /config/glossaries --dry-run   # whole library
python3 -m dubtitlerr.glossary.review_policy "/config/glossaries/<Show>.json" --undo <Term>
```

A bulk rewrite first copies the glossary to `<file>.bak-p32-<UTC stamp>`. Exit `0` = drained or
nothing due, `1` = a load/write failure, `2` = bad arguments.

### Queue hygiene: the app owns its backlog (P33)

P32 stops the noise at the source; the queues that remain are still bounded and self-reporting, and
every automatic decision is inspectable and reversible from the workspace.

| Rule | Value | What it does |
| ---- | ----- | ------------ |
| Expiry | 14 days | An open review item with no action is dismissed, audited and reversible (`undo`). Applied at read, persisted by the sweep |
| Bound | 200 per queue | Oldest open items are expired first, so a pile can never sit at 700. Sampled evidence is capped at 25 lines per class per day |
| Self-report | class ≥ 50 | The sweep reports each class over threshold with a resolution proposal instead of waiting for someone to notice |
| Audit | 500 lines per file | A bounded ring: newest records survive, so the audit cannot become the next growing log |

The review workspace opens on **Recent decisions** (`#/audit`): what the app decided, why, and a
one-tap undo. The pending queues (`#/inbox`, `/api/episode`) are the exception list. Undo restores
the prior state and records the reversal (`decision: "restore"`, `by: "operator"`).

At the top of that page, **Held episodes** (`GET /api/held`) lists every episode the final check
refused, newest first, with its show, when it was held and a one-line reason: gate_fix's summary when
it parked the episode, else "the final check refused it". A held episode keeps the subtitle it had
before; only the publish step writes the delivered file, and it does not run for a refused episode.
The list is read-only; an episode leaves it when a later pass delivers it.

The queue hygiene sweep:

```sh
python3 -m dubtitlerr.core.queue_hygiene [--glossary-dir DIR] [--media-root DIR] [--dry-run] [--json] [--notify]
```

The sweep runs at the end of every generate pass. Notifications are batched: one `review.digest`
event per sweep, and `review.pending` fires only for the exception classes (P32 tier 3 plus
`decision_unfittable`/`verdict_owed`) — there are no per-item notifications.

The `unresolved` artifact is now counters + sampled evidence, not an append-only log: every record bumps
the `unresolved.counters` artifact (per day and per class), while evidence lines are kept
only up to the daily sample cap. `unresolved.metrics(stem)` returns the per-day aggregates, and
queue expiry/undo events go to the `unresolved.audit` artifact.

### Bounded flag storage

Guard verdicts still land in `archived_flags` as counts by class
(`{"counts": {"english-word": 412, "below-floor": 180, ...}, "total": 666}`), recomputed on each
write and therefore stable across reruns, while their full entries are appended (deduplicated by
term+reason) to `<glossary>.archived.jsonl`. Entry-form `flagged` is kept for the classes a human
actually decides: `respelling-needs-review`, `low-confidence`, `unseen-needs-evidence`,
`conflicts-with-curated-fix`, `possessive_floor_crossing`, `transcript-new-term`, `no-wiki-match`
(and acquire's `share-too-close`/`not-in-arc-pages`/`expansion-guarded`).

`glossary_verify` can be run by hand:

```sh
python3 -m dubtitlerr.glossary.glossary_verify "/config/glossaries/<Show>.json" [--wiki URL] [--force]
```

---

## Decision store

`$DECISIONS_DIR/<Show folder name>.json`. One store per show, intended to be committed to
git.

An entry is keyed on the **normalised text pair**, never on episode or line number:

```json
{
  "orig": "dothamingo's coming",
  "proposed": "doflamingo's coming",
  "verdict": "correct",
  "text": "Doflamingo's coming.",
  "run": "review",
  "at": 1756600000.0
}
```

**Verdicts:** `accept`, `reject`, `correct`, `force`.

`force` admits a repair the mechanical gate refused. It overrides the judgement checks but
never the card-fit check, because card timing is immutable.

**Normalisation for matching:** case and runs of whitespace are folded; the curly apostrophe
`'` is folded to `'`. **Punctuation is otherwise kept** — it is part of a line's identity.

---

## Review server routes

The review server is started by `container_run.sh` and listens on `REVIEW_BIND` and `REVIEW_PORT` (default `0.0.0.0:8842`).
Access is controlled by `ROUTE_ROLES`. Every route requires a specific role: `public`, `user`, or `admin`. Unlisted routes fail closed and require `admin`.

| Method | Path                      | Role      | Purpose                                                                  |
| ------ | ------------------------- | --------- | ------------------------------------------------------------------------ |
| GET    | `/healthz`                | `public`  | Health probe: 200/503 from the builder heartbeat (see Heartbeat and health) |
| GET    | `/api/auth-mode`          | `public`  | Return setup_required and accounts_ok status                             |
| POST   | `/api/login`              | `public`  | Authenticate with username and password; sets session cookie             |
| POST   | `/api/setup`              | `public`  | Create initial administrator account (409 if already set up); loopback only, or with the `X-Api-Key` printed at first boot |
| GET    | `/review`, `/review/*`    | `public`  | Single-page application assets and review workspace                      |
| POST   | `/api/webhook/sonarr`     | `public`* | Sonarr webhook receiver (*requires `WEBHOOK_TOKEN` header or query)      |
| POST   | `/api/webhook/radarr`     | `public`* | Radarr webhook receiver (*requires `WEBHOOK_TOKEN` header or query)      |
| POST   | `/api/webhook/scryer`     | `public`* | Scryer webhook receiver (*requires `WEBHOOK_TOKEN`; Scryer sends it as `?token=`) |
| GET    | `/`, `/index.html`        | `public`  | Redirects to `/review/`; the server-rendered page is gone                |
| GET    | `/shared`                 | `public`  | Redirects to `/review/#/shared`                                          |
| GET    | `/api/audio`              | `user`    | Audio dialogue clip playback for cue review                              |
| GET    | `/api/episodes`           | `user`    | List episodes with pending review items                                  |
| GET    | `/api/shows`              | `user`    | List library shows                                                       |
| GET    | `/api/episode`            | `user`    | One episode's queue in decision order                                    |
| POST   | `/api/decide`             | `user`    | Record human verdicts on episode cues                                    |
| GET    | `/api/shared`             | `user`    | Repair pairs occurring across multiple episodes                          |
| POST   | `/api/shared`             | `user`    | Record verdicts on shared lines                                          |
| POST   | `/api/apply`              | `user`    | Rewrite subtitle and drop done stamp for re-mux                          |
| GET    | `/api/requests`           | `user`    | List queued and recent run requests                                      |
| GET    | `/api/schedule`           | `user`    | Read schedule window configuration                                       |
| GET    | `/api/settings`           | `user`    | Read effective settings values                                           |
| GET    | `/api/settings/schema`    | `user`    | Read settings registry schema metadata                                   |
| GET    | `/api/status`             | `user`    | Read builder status, active sweeps, and heartbeat                        |
| GET    | `/api/glossary`           | `user`    | List glossary shows or read one show glossary                            |
| POST   | `/api/glossary`           | `user`*   | Add, update, or delete glossary terms (*editing `wiki` requires `admin`) |
| GET    | `/api/me`                 | `user`    | Return authenticated username and role                                   |
| PUT    | `/api/me/password`        | `user`    | Self-service password change for currently signed-in user                |
| POST   | `/api/logout`             | `user`    | End session and revoke session token                                     |
| POST   | `/api/glossary/wiki-test` | `admin`   | Probe MediaWiki siteinfo for a wiki URL override                         |
| POST   | `/api/requests`           | `admin`   | Enqueue a new run request                                                |
| PUT    | `/api/schedule`           | `admin`   | Update schedule window settings                                          |
| PUT    | `/api/settings`           | `admin`   | Save setting values, connections, and stage assignments                  |
| POST   | `/api/settings/reset`     | `admin`   | Reset settings to environment or built-in defaults                       |
| POST   | `/api/settings/test`      | `admin`   | Test an LLM connection endpoint                                          |
| POST   | `/api/settings/models`    | `admin`   | List the models a saved Connection or the transcription endpoint offers  |
| POST   | `/api/settings/probe`     | `admin`   | Probe a saved Connection's model and store what it found                 |
| POST   | `/api/system/restart`     | `admin`   | Trigger a soft stop and restart of the builder container                 |
| GET    | `/api/system/processing`  | `user`    | Read the persisted processing state, who changed it and when            |
| POST   | `/api/system/start`       | `admin`   | Start processing: persist `running` and clear a stale stop flag          |
| POST   | `/api/system/pause`       | `admin`   | Pause after the unit in flight: persist `paused`                         |
| POST   | `/api/system/stop`        | `admin`   | Soft stop: persist `stopped`, write the stop flag, drain, exit           |
| GET    | `/api/apikey`             | `admin`   | Retrieve current administrator API key                                   |
| POST   | `/api/apikey/reset`       | `admin`   | Rotate administrator API key                                             |
| GET    | `/api/users`              | `admin`   | List user accounts and roles                                             |
| POST   | `/api/users`              | `admin`   | Create a new user account                                                |
| PUT    | `/api/users/*`            | `admin`   | Update a user's role or password                                         |
| DELETE | `/api/users/*`            | `admin`   | Delete a user account                                                    |
| GET    | `/api/v1/system/status`   | `user`    | Version, uptime, loop state, queue depth, library cache and health       |
| GET    | `/api/v1/health`          | `user`    | The `/healthz` check with a JSON body                                    |
| GET    | `/api/v1/queue`           | `user`    | Queued and running run requests, with counts                             |
| GET    | `/api/v1/history`         | `user`    | Recent deliveries and stage outcomes, paged                              |
| GET    | `/api/v1/library`         | `user`    | Shows in the library                                                     |
| GET    | `/api/v1/quality`         | `user`    | Episodes with a quality report, paged (summary metadata only)            |
| GET    | `/api/v1/quality/*`       | `user`    | One episode's full quality report by opaque episode id                   |
| POST   | `/api/v1/command`         | `admin`   | `{"name", "params"}`: `run.request`, `system.restart`, `system.start`, `system.pause`, `system.stop`, `notification.test` |
| GET    | `/api/v1/notifications`   | `user`    | List notification providers (secrets reported as set or not set)         |
| POST   | `/api/v1/notifications`   | `admin`   | Create a notification provider                                           |
| GET    | `/api/v1/notification/*`  | `user`    | Read one notification provider                                           |
| PUT    | `/api/v1/notification/*`  | `admin`   | Update one notification provider                                         |
| DELETE | `/api/v1/notification/*`  | `admin`   | Delete one notification provider                                         |
| GET    | `/api/v1/settings`        | `user`    | Effective settings, read-only, secrets masked                            |
| GET    | `/api/v1/apikey/info`     | `user`    | API key rotation state, never the key                                    |
| GET    | `/api/v1/openapi.json`    | `user`    | The OpenAPI document for this surface                                    |

### Episode quality report

`dubtitlerr/pipeline/episode_quality.py` records a deterministic quality report for each
episode when mux publishes it (both mux and sidecar modes), from data already on hand:

- the assembled sidecar (`Dubtitles` = dialogue; other styles = signs/songs),
- the stored `words` row (timestamp resolution: `word`, `segment`, `mixed`, `unknown`; and
  the decoder source `endpoint` / `local`, or `adopted` when no transcript evidence exists),
- `stages.signs`, `unresolved` items and the show glossary (mishear names).

`evaluate()` is pure; `record_episode_quality()` collects and persists. The store rows are
`quality` (report) and `quality.evidence` (normalised cues + evidence snapshot), and the
`quality` row's `meta` carries the summary the library list reads without parsing payloads.
The report carries `artifact_revision` (sidecar digest), `policy_revision` (`qc-<digest>` of
the thresholds in `DEFAULT_POLICY`, pinned to `reflow` by a test), `evaluator_version` and a
`content_digest` over canonical JSON with no wall-clock values: identical input reuses the
same logical report, and a threshold change marks the stored report `stale` (visible in the
API) instead of silently reusing old verdicts.

`provenance` records what produced the subtitle from rows already on hand (never guessed;
missing rows stay null): code revision (`version`, tier versions from the done stamp, the
evaluator version), ASR decoder identity from the `words` row (backend, model, model version,
local compute type/beam size, initial prompt, transcribe version), the repair model pair from
`repair-summary`, configuration (delivery mode, stages that ran, show glossary fingerprint),
and input fingerprints (video size/mtime from the done stamp, audio duration). It is stored
in both the report and the `quality.evidence` snapshot, so recompute keeps it.

Metrics: `dialogue_cues`, `invalid_duration`, `reading_speed` (over_limit/eligible),
`line_overflow`, `dialogue_overlap` (adjacent endpoints do not overlap; signs never count),
`uncertain_cues` (distinct cue ids, all reasons kept), `name_conflicts` (null without a
glossary), `speech_coverage_proxy` (null until independent speech intervals are persisted),
`merge_status`, `timestamp_resolution`, `review_state`, plus `unavailable_reasons` and a
bounded `findings` list (per-cue ids/intervals/reasons; `findings_total` is complete).
`score` is always null: these are descriptive measurements, not measured accuracy.

Recompute under a changed policy without ASR or the sidecar:

    python3 -m dubtitlerr.pipeline.episode_quality --stem "<stem>" --recompute [--json]

Report states the API exposes: `complete` (clean, or with labelled unavailable metrics),
`unavailable` (no dialogue could be evaluated), `stale` (report was produced under another
policy/evaluator revision), `error` (computation failed; never a clean-looking zero report).
A report failure never blocks publication. Capture runs after the delivery stamp is written,
so a first publication records its own delivery mode and video size/mtime (never null) and a
re-delivery never carries the previous stamp's provenance. The list and detail API views
apply one staleness rule (policy revision or evaluator version). No filesystem path is exposed as an identifier:
the id is a hash of show/season/episode.

### Budget forecast and caps

`dubtitlerr/pipeline/budget.py` answers "what will this cost?" and enforces optional hard
caps before a paid request is dispatched (handoff WP E, estimate + ledger slice). It is
stdlib-only and off by default: with no `BUDGET_CAP_*` set, `reserve()` returns
`{"ok": True, "enforced": False}` and never creates a ledger, so existing installs behave
exactly as before.

- **Rates are only what you configure** (`ASR_PRICE_PER_MINUTE` + currency, rounding,
  revision, effective date and source; token prices `REPAIR_PRICE_IN_PER_MTOK` /
  `REPAIR_PRICE_OUT_PER_MTOK`). An unset or partial price is *unknown*
  (`{"known": false, "reason": "price_unknown"}`), never zero. Every estimate repeats the
  price revision, effective date and source.
- **Money is integer micro units** (1 unit = 1e-6 of the currency), parsed with exact
  decimals; more than 6 decimal places is a config error. Audio and token-priced repair
  are estimated separately and `combine_estimates` refuses mixed currencies unless an
  explicit `fx` rate is passed.
- **Billable rounding is per request, upward** (`ASR_PRICE_ROUNDING_S`); overlapping retry
  windows are merged to their union and clamped to the media duration before costing.
- **Reservations**: with caps set (`BUDGET_CAP_EPISODE`, `BUDGET_CAP_DAY`, `BUDGET_CAP_MONTH`
  in `BUDGET_CAP_CURRENCY`), `reserve()` takes an exclusive `flock` on
  `$CONFIG_DIR/budget.json.lock`, checks committed reservations plus the new upper bound
  against all three caps, and records the reservation before the caller dispatches.
  Periods are calendar days/months in `BUDGET_TIMEZONE`; the ledger persists the timezone and
  boundary rule it was created with and refuses another. A hold reports a reason from
  `BUDGET_HOLD_REASONS` and, for day/month caps, `next_eligible`. An episode cap requires
  `episode_id`: a reservation carrying none is refused (`episode_id_required`) instead of
  skipping the scope; the ASR and repair dispatch pass the episode stem. Committed totals
  count only reservations in the cap currency, so changing `BUDGET_CAP_CURRENCY` does not
  add foreign-currency totals. A content-addressed ASR reservation includes the episode id,
  so identical audio on two episodes is two reservations, not a duplicate.
- **Settlement**: `settle(id, used_micro)` releases the unused headroom, records any overrun,
  and is idempotent; `mark_uncertain(id)` keeps a sent-but-unanswered request fully charged
  until reconciled; `release(id)` refuses an uncertain entry unless `reconciled=True`;
  uncertain and settled reservation ids never dispatch again; a released reservation
  (confirmed non-billing, e.g. clean 401) may be re-opened for the same id. A success after a retried
  timeout/connection/5xx attempt settles for every attempt that may have been billed (within
  the reserved bound), not only the final one. `BUDGET_STRICT=1` holds a paid dispatch
  whose upper bound is unknown.
- **Dispatch wiring (endpoint ASR)**: `generate._endpoint_request` reserves before the POST
  when caps are set — conservative bound covering the billable duration (per-request
  rounding) and all `ENDPOINT_RETRIES` attempts — under a content-addressed id
  (`asr:<model>:<mp3 digest>`), so the same audio chunk cannot be billed twice. A 200
  settles at one request; a definitive 4xx refusal releases; a timeout / dropped
  connection / 5xx / crash leaves the attempt `uncertain` at the full bound. `generate.main`
  logs `BUDGET HOLD: <reason> — next eligible <iso>`, clears the in-flight marker (never
  poisons) and stops the sweep on a `day_cap`/`month_cap` hold. With no caps set none of
  this runs and no ledger is created.
- **Dispatch wiring (repair tokens)**: with caps set, `repair_http._ask_endpoint` reserves
  per paid chat POST a conservative token upper bound — the serialized request's UTF-8
  bytes + 32 (chat-template overhead) as the prompt ceiling, the request's own
  `max_tokens` as the completion ceiling. A success settles against the provider's
  reported `usage` when present (else the reserved bound); a not-sent transport error or
  a definitive HTTP answer releases; an ambiguous failure after sending stays `uncertain`
  at the full bound. A hold logs `BUDGET HOLD: <reason>` once and returns the existing
  unreachable sentinel, so the outage guard refuses the rewrite and no fallback endpoint
  is tried. The local backends (llama.cpp/Ollama) are not wired: they cost nothing.
- Provider 429s remain `quota_ledger.py`'s concern, bad credentials the endpoint
  preflight's — neither is reported as local budget exhaustion.

Status / estimate from the CLI:

    python3 -m dubtitlerr.pipeline.budget --status [--episode-id <ep>]
    python3 -m dubtitlerr.pipeline.budget --estimate-audio <seconds>

### Heartbeat and health

`/healthz`, `/api/v1/health`, `loop.state` in `/api/v1/system/status` and the Dashboard's
"Builder heartbeat" figure all read **one** JSON document, `$HEARTBEAT_PATH` (default
`/config/heartbeat.json`). The running loops write it, so an install that is doing work always has
a fresh one:

| Writer          | When                                              | Fields it sets                                                                                          |
| --------------- | ------------------------------------------------- | ------------------------------------------------------------------------------------------------------- |
| `gen_loop.sh`   | at the start of every sweep                        | `last_sweep_start`, `roots_readable`, `current_show` (cleared)                                           |
| `gen_loop.sh`   | before each show, and before each run request      | `current_show`                                                                                           |
| `gen_loop.sh`   | when the sweep's show loop finishes                | `last_sweep_end`, `current_show` (cleared), `roots_readable`, `order_file_present`, `sweep_shows`, `sweep_failed` |
| `gen_loop.sh`   | on every idle poll while waiting for a rescan      | `last_beat` (liveness only)                                                                              |
| `merge_pass.sh` | when a merge pass starts, and when it ends         | `merge_last_start`, `merge_last_end`, `merge_delivered`, `merge_failed`                                   |

Every write merges into the existing document (so the two loops never drop each other's fields),
is atomic, and is best-effort: a heartbeat that cannot be written is never allowed to fail or delay
a sweep, the same rule runtime notifications follow. A misbuilt image without the writer module
still runs — it just has no heartbeat, so `/healthz` stays at `503`.

**What the readers decide.** `RESCAN_INTERVAL` (default 21600 s, six hours) is the loop's idle
period between sweeps; a heartbeat is **stale** once `last_sweep_end` is older than three idle
periods (`STALE_SWEEP_MULTIPLIER × RESCAN_INTERVAL` — 18 hours by default). One constant, in
`dubtitlerr/core/heartbeat.py`, so the two routes cannot disagree:

| Heartbeat state                                             | `/healthz` and `/api/v1/health`                    | `loop.state` |
| ----------------------------------------------------------- | -------------------------------------------------- | ------------ |
| no document at all                                          | `503`, reason `no heartbeat yet`                   | `unknown`    |
| a sweep is in progress (no `last_sweep_end` yet)             | `503`, reason `stale: no sweep has completed yet`  | `running`    |
| `last_sweep_end` within `3 × RESCAN_INTERVAL`                | `200`, `{"ok": true}`                              | `idle`       |
| `last_sweep_end` older than that                             | `503`, reason `stale: last sweep ended Ns ago`     | `stalled`    |
| `roots_readable` / `order_file_present` is false             | `503`, with that reason                            | reported in `loop` |
| the soft-stop flag exists                                    | unchanged                                          | `stopping`   |

A container that has not yet **completed** a sweep is unhealthy on purpose: at this granularity an
in-progress sweep cannot be told from one wedged mid-episode, and that is the failure the probe
exists to catch. An install with `LIBRARY_SWEEP=off` reports `order_file_present: true` at sweep
end, because no order file gated its request-only run. `current_show` is what the Dashboard shows
while a sweep works on a show.

The container healthcheck in `compose.yaml` is a TCP connect to the review port, not a `/healthz`
request, so Docker can read healthy while `/healthz` is `503`. If that distinction matters, point
your own monitor at `/healthz` (public) or `/api/v1/health` (API key).

### `/api/v1`: the external contract

`/api/v1` is the **frozen, additive** contract for external consumers: agents, scripts and future
tools. The classic `/api/*` routes above remain the web UI's backend and move with it; nothing in v1
renames, moves or changes them. The two surfaces share one role table and one auth path.

- **Roles.** Every v1 read requires `user`; every v1 write, including `POST /api/v1/command`,
  requires `admin`. A v1 path the module does not serve still fails closed at the role table, so it
  needs `admin` rather than falling open.
- **Auth.** `X-Api-Key` is an admin credential throughout; a valid key also exempts a request from
  the browser CSRF header, so an agent sends the key and a JSON body and nothing else.
- **No stored secret is returned.** A notification reports its URL or token as `{"set": true}`;
  `GET /api/v1/settings` reuses the masked Settings shape; `GET /api/v1/apikey/info` returns rotation
  state only.
- **Commands.** `run.request` takes the same body as `POST /api/requests` (`show` required;
  `season`, `episode_re`, `require_eng`, `webhook`, `force` optional) and returns that route's status
  code through the envelope `{"name", "ok", "result"}`, including the 409 for an identical pending
  request. `force: true` means *start over*: every in-scope episode is rebuilt from its cached ASR
  words (the stored `.dubtitles.words.json`; no re-transcription unless the words are missing),
  overriding the freshness stamps, and the run's summary line reports `forced=1 rebuilt=N`. A forced
  request that rebuilds nothing is filed as failed. A repair-model switch is reported separately:
  repair is the only text stage that calls a model, and no tier version sees which weights ran, so
  the report compares each episode's recorded repair identity (`repair-summary`'s `model` /
  `model_secondary`) with today's and adds `repair_stale=N (repair model <recorded> -> <current>)`.
  A forced request that rebuilt the text tier but left the stage behind that switch is filed **done
  with that advisory** (the merge pass re-runs repair); a request that rebuilt nothing because every
  episode is current is filed **failed**, naming the remedy (`force=true`). Without this a model
  experiment finished green with `rebuilt: 12` while the stage under test never ran (2026-11-24,
  Chainsaw Man S01). `system.restart` writes the soft-stop flag. `system.start`, `system.pause` and
  `system.stop` persist the same processing state the Settings panel controls (start clears a
  stale stop flag; stop also writes it). `notification.test` needs `params.name`.
- **History paging.** `limit` defaults to 25 and must be 1 to 200; `offset` is 0 or more. A value out
  of range is a 400 rather than a clamp. The first call after a library walk reads up to two small
  sidecars per episode, capped at 5,000 episodes; past the cap the response carries
  `truncated: true`.
- **Deliberately absent:** removing a queued request, scoped or multiple API keys, config writes
  beyond notifications, and an event stream.
- **The spec.** The static `dubtitlerr/review/openapi.json` is served at `/api/v1/openapi.json`; each
  operation carries `x-dubtitlerr-role`. `tests/test_review_api_v1_openapi.py` compares the spec with
  the live role table and fails when a path or a role drifts, so the document is never a stale
  description of the surface.

### Authentication and security

Authentication uses role-based access control with two roles: `admin` and `user`.

- **User sessions:** Browsers authenticate against scrypt password hashes in `$CONFIG_DIR/users.json`. A successful login sets an HttpOnly, SameSite=Strict session cookie backed by `$CONFIG_DIR/sessions.json`.
- **CSRF protection:** Browser state-changing requests (POST, PUT, DELETE) must provide an `X-DubTitlerr-Request: 1` header. Origin headers are validated against Host and X-Forwarded-Host headers.
- **Admin API key:** Automation scripts send the `X-Api-Key` header instead of browser cookies. The key is stored with mode 0600 at `$CONFIG_DIR/apikey`. `X-Review-Token` is accepted as a deprecated alias for the API key.
- **First-run setup:** When no accounts exist, unauthenticated requests to protected routes return 409, directing browsers to `/review/setup`. Setting `REVIEW_USERNAME` and `REVIEW_PASSWORD` (or `REVIEW_PASSWORD_FILE`) automatically creates the initial admin account at first boot.
- **Disabling authentication:** Setting `REVIEW_AUTH=off` disables role checks on all routes and treats all requests as administrator. Only use this on a private, trusted network.
- **Audit logging:** Actions that modify settings, connections, accounts, glossaries, or trigger container restarts write log lines that explicitly name the acting user or API key principal.
