# How-to guides

Recipes. Each solves a single problem and assumes a working install — if you do not have
one, start with [Your first show](Your-First-Show.md).

---

## Turn on unanchored repair for a dub-only show

**An episode with no English subtitles at all needs no setup.** It is repaired from the glossary and
the transcript automatically.

**Problem:** your copies do carry a subtitle track, but repair still skips many lines because nothing
in that track overlaps them, and mangled names stay on screen. This setting repairs those lines from
the glossary alone.

**Check whether this is you.** List an episode's subtitle tracks:

```sh
ffprobe -v error -select_streams s \
  -show_entries stream=index:stream_tags=language,title \
  -of default=noprint_wrappers=1 "Show - S01E01.mkv"
```

An English track carrying full dialogue means most lines are anchored, and turning this on is
usually not worth it. A _Signs and Songs_ track counts as no reference. A track that turns out to be **native dub
captions** does not count either: the pipeline never uses them (#479).

> Seasons of one show can differ. Check the season you are about to process.

**Do it.** Add one key to that show's glossary file:

```json
{
  "show": "Show Name",
  "unanchored_repair": true,
  "names": ["..."]
}
```

The next repair pass sends glossary-only prompts for unanchored lines instead of skipping
them.

The Glossary page also shows this as a one-click banner when the repair stage has recorded
affected episodes (`/config/unanchored.jsonl`, append-only). The JSON key remains the source
of truth and is the way to set it from a script.

**Know the trade.** Glossary-only repair can fabricate names — measured turning `Oimo` into
`Zoro`. Review the results rather than turning this on and walking away. Reasoning:
[Why it works this way](Why-It-Works-This-Way.md#anchored-and-unanchored-repair).

If an unanchored repair ships something wrong, reject that line on the review page and apply
decisions; that is recorded and replayed.

---

## Use a dub with no audio language tag

**Problem:** the file's only audio track has no language tag (`und`, or none at all). The
selector refuses it as a sub-only release and the episode is skipped with `no-eng-dub`.

**Check what is there:**

```sh
ffprobe -v error -select_streams a \
  -show_entries stream=index:stream_tags=language,title \
  -of default=noprint_wrappers=1 "Show - S01E01.mkv"
```

A track whose **title** names English audio (`English`, `Eng 5.1`, `English Dub`) is accepted
automatically, even when the language tag is missing — the title is evidence. A title that only
says **Dub**/`Dubbed` is accepted only when it names no other language: `Spanish Dub`, `German
Dubbed` and `Japanese (Eng subs) stereo` are all refused, because a title is evidence about one
track, never about which language it carries. Several titled tracks: the explicitly-English one
wins and the log line says which index it picked and why.

A track with neither a tag nor a titled language is a guess: set **Settings > Library > Use a
lone untagged track** (`UND_AUDIO_AS_DUB=1`) only when the release is dub-only. A Japanese-only
file would be transcribed as English and produce garbage.

`REQUIRE_ENG=0` remains the blunt override: it takes the first audio stream whatever its tag.
Prefer the setting above, which fires only when there is exactly one audio track.

---

## See what subtitles each episode has

**Problem:** repair works best when an episode carries English subtitles for the Japanese audio. You
want to know which episodes have them, and which have no usable audio, without running `ffprobe` on
every file by hand.

**Do it.** Run the read-only route report over your media root:

```sh
python3 tools/references_report.py --root "/data/media/anime-tv" \
  --json /config/reports/references.json
```

It prints per-show counts and writes the JSON. Each episode gets one **axis** and one **route**:

| Axis                 | Meaning                                                     | Route      |
| -------------------- | ----------------------------------------------------------- | ---------- |
| `native-translation` | a native English translation: repair can use it             | `generate` |
| `both`               | a translation and a dub-caption track: only the first is used | `generate` |
| `native-dub`         | dub captions only: skipped, so there is nothing to anchor on | `generate` |
| `none`               | no native English dialogue text (picture-based only, signs/ours only) | `generate` |

`unfillable` is the other route, for an episode with no readable audio stream to transcribe. Dub
captions never change the route (#479).

**What the route does not do.** The pipeline does not read this report. It is a planning aid, and
strictly read-only: the only file it writes is its own report, and it refuses a `--json` path inside
a scanned root.

**Depth.** By default the report runs on **metadata**: one `ffprobe` per episode, with roles from
the title rules and an explicit `Dub`/`Dubtitle` title confirmed. That is fast enough for a whole
library and is the right first pass. `--verify-content` runs the full classifier — every text
stream extracted and parsed, the episode's own ASR text confirming or overturning the title prior
— which is the measured role, but costs roughly 40 s per track on a 1.4 GB episode. Use it for
one show, not for 900 episodes.

`--show` filters to one show, `--limit` caps episodes per show for a smoke run, and `--jobs`
sets the parallelism (default 4).

---

## Queue a whole library, in watch order

**Problem:** the default order spends hours on seasons you watched years ago before reaching
the arc you are on.

**Choose the shows and their order** in `/config/anime_order.txt`, one folder name per line.
`#` comments and blanks are ignored:

```
One Pace (1999)
Cowboy Bebop (1998)
# Trigun (1998)   <- queued but paused
```

**No media server?** You do not have to write this file by hand. If `anime_order.txt` is
missing, the generate loop builds it from the top level of `ANIME_ROOT` on the first sweep:
every folder holding a video becomes a show, newest episode first. It never overwrites an
existing file. Once Plex, WatchState or Jellyfin is configured, the watch queue owns the
file again.

**Jump to where you actually are** with `/config/season_priority.txt`:

```
# Show folder name : start season
One Pace (1999):20
```

Seasons at or after the start go first, ascending; earlier ones wrap around after. The same
episodes, resequenced so the next arc lands soonest.

**This file has no default path.** Point at it explicitly:

```yaml
SEASON_PRIORITY_FILE: /config/season_priority.txt
```

Without that variable the log says `watch-order disabled` and the file is never read.
`SEASON_START` is a global fallback for when you have no per-show file.

When you move further along, bump the number and restart the container.

---

## Redo an episode from scratch

The pipeline never reads its own previous output here: stages that look at embedded subtitles skip the track named `Dubtitles`, and the mux replaces the old `Dubtitles` track in the same pass that adds the new one, so re-running needs no separate strip step for the old track.

Library-wide regeneration follows the pipeline's version stamps, `TRANSCRIBE_VERSION` and `TEXT_VERSION` in `common.py`. When a release raises one, episodes whose stamp records an older version are redone on later sweeps and their track is replaced in place; a failed run leaves the old track untouched. The reasoning behind the two-tier split is in [Design decisions](Design-decisions.md#1-idempotency-is-keyed-on-two-version-tiers-not-one).

Delete its sidecars and completion stamp:

```sh
rm "Show - S01E05".dubtitles.done \
   "Show - S01E05".eng.dubtitles.srt \
   "Show - S01E05".eng.dubtitles.ass \
   "Show - S01E05".eng.dubtitles.srt.work \
   "Show - S01E05".eng.dubtitles.ass.work \
   "Show - S01E05".dubtitles.conf.json
```

The next sweep re-transcribes it.

**To redo only the text, not the audio pass**, keep `.dubtitles.words.json`. Word-level
confidences live there, so the text tier replays without the GPU.

**This does not remove the already-muxed track.** To strip it from the video first:

```sh
mkvmerge -o out.mkv --subtitle-tracks '!<id>' in.mkv
```

---

## Reset a show for a clean re-run

A version bump rebuilds the text, but a lot outlives it: repair and gate-fix records, parked rows, the review queue and everything the glossary learned automatically. `reset_state` clears that for one show or season, so the next pass rebuilds it from the transcript (or the audio) with today's code alone.

Stop the pipeline first, then look before you change anything. Without `--apply` it is a dry run that prints counts:

```sh
docker exec dubtitlerr python3 -m dubtitlerr.core.reset_state --show "Show (2020) [tvdbid-1]" --season 1
```

| Flag | Effect |
|---|---|
| *(none)* | Deletes every stored output built after transcription, including the review queue. Keeps the transcript and audio analyses, and marks the episode's stamp text-stale, so the rebuild runs on the CPU. |
| `--transcripts` | Also deletes the transcript, the audio analyses and the stamp: the episode is transcribed again on the GPU. |
| `--glossary` | Whole show only. Rebuilds the glossary from the wiki: it keeps `show`, `wiki`, the wiki-confirmed names and entries a person made, and drops everything learned automatically. The files beside it (acquire cache, journals, audits, old backups) move into the backup. A glossary marked `_curated` is left alone. |
| `--apply --backup DIR` | Makes the changes, after writing a consistent snapshot of the whole store and a copy of the show's glossary files to `DIR`. A `DIR` that already holds a snapshot is refused. |

An episode the final check held has an unfinished subtitle (`.work`) beside its video. A reset moves it into `DIR/unfinished`, so the next pass rebuilds the episode instead of publishing the old attempt.

The published subtitles beside the videos are not touched. A rebuilt episode replaces its subtitle only when it passes the final check.

To undo, stop the pipeline and put the snapshot's `artifacts.db` and the glossary files back.

---

## Recover an episode that crashed

**Problem:** one episode is skipped every sweep, and requests that include it fail.

A hard crash leaves a poison marker so the pipeline does not loop on it. List every marker in the
library, then clear the one you mean to retry:

```sh
python3 -m dubtitlerr.review.review_requests crash-marked
python3 -m dubtitlerr.review.review_requests clear-crash "Show - S01E05.mkv"
```

`crash-marked` prints the episode path for each live marker, with the exception generate recorded
when there is one. `clear-crash` deletes the marker (the crash record is kept as history); the
next request or sweep then transcribes the episode normally. Both commands run inside the
container, and the library root comes from `ANIME_ROOT`.

The crash record names the exception, so you can still decide whether to retry at all — or read
it directly from the store (it defaults to `$CONFIG_DIR/artifacts.db`, or `$ARTIFACT_STORE` when
set):

```sh
python3 -m dubtitlerr.core.artifact_store --store "$CONFIG_DIR/artifacts.db" has --stem "Show - S01E05" --kind fail
python3 -m dubtitlerr.core.artifact_store --store "$CONFIG_DIR/artifacts.db" get --stem "Show - S01E05" --kind crash
```

`python3 -m dubtitlerr.core.artifact_store ... delete --stem "Show - S01E05" --kind fail` clears
the marker directly; `clear-crash` does the same with a listing and a library-root containment
check, so prefer it.

From 0.2.2, stopping the container with `docker stop` no longer leaves this marker, so one now
means a real crash. A SIGKILL or a power cut during transcription can still leave one. See
[Stop the container without losing work](#stop-the-container-without-losing-work).

---

## Stop the container without losing work

**Problem:** you stop the container on a schedule or by hand, and an episode that was being
transcribed is skipped from then on.

Before 0.2.2 the entrypoint ignored SIGTERM. `docker stop` waited out its grace period while the
loops kept starting new episodes, then sent SIGKILL. The episode killed mid-transcription kept
its `fail` poison marker in the artifact store, so every later sweep skipped it. From 0.2.2 the
container stops softly: it starts no new work, lets the unit already running finish, and exits 0.

1. Set the grace period above your longest single unit of work. That is one episode's
   transcription, or one mux including a cross-device copy. Start with 900 seconds and tune it
   from your logs, using the time between episode start lines and the mux timestamps.

   ```sh
   docker stop -t 900 dubtitle-builder
   ```

2. Check how it ended. The exit code is 0 after a soft stop and 137 if the grace ran out and
   SIGKILL landed. The container log ends with `soft stop complete`.

   ```sh
   docker inspect -f '{{.State.ExitCode}}' dubtitle-builder
   ```

If you run a nightly window, `deploy/` has the systemd units for it. `dubtitlerr-window-open`
runs `docker start` at 00:00 and `dubtitlerr-window-close` runs `docker stop -t 900` at 10:00
(America/New_York), each from its own timer. The close unit logs the exit code, prints a warning
when it is not 0, and deletes orphan `*.muxtmp.mkv` files. It skips any episode that has a live
`mux-recovery` row in the artifact store. The units use the author's container name and library
path, so edit those and the times before you install them.

Releases up to 0.2.2 check the stop flag only before a glossary step starts, so an acquire step
that is already running ends at its own end or at `ACQUIRE_TIMEOUT`. Set the grace period
accordingly or stop between steps.

---

## Start the app without processing the library

**Problem:** you want the review UI, API or operators up — but starting the container must not
immediately begin a generate sweep and a merge pass over the library.

The app keeps a processing state in the config volume, and **boot defaults to paused**. Starting
the container now brings up the review server only: no sweep, no merge pass, no episode touched.

1. Start (or recreate) the container as usual. The log line says which state boot honored:

   ```text
   ==== dubtitle-builder up ... — processing=paused merge_interval=600s rescan=21600s ====
   ```

   `processing paused — holding` appears once from each loop. The review UI answers on its port.

2. Open **Settings → General**. The **Processing** panel shows `Paused`, who last changed it and
   when (or that it is the boot default). Press **Start** to process normally; the loops resume at
   their next boundary (≤ `PROCESSING_POLL_INTERVAL`, 15 s).

3. Press **Pause** to stop starting new work without stopping the app. The unit in flight
   (show, sweep, stem or glossary term) finishes, then each loop holds. The UI and API stay up.
   Press **Start** to continue.

4. Press **Stop** for the old soft stop from the UI: the unit drains, the container exits, and the
   restart policy brings the UI back. It returns idle because `stopped` is persisted; Start
   resumes processing. `docker stop` behaves exactly as before and writes no state.

**Before a recreate, with the container down.** Set the state explicitly from the host, so the
next boot cannot start on the library:

```sh
python3 -m dubtitlerr.core.processing_state pause --config-dir /path/to/dubtitlerr-config --by deploy
python3 -m dubtitlerr.core.processing_state show  --config-dir /path/to/dubtitlerr-config
```

The first prints `paused`; the second confirms it. The file is
`/path/to/dubtitlerr-config/processing.json`. From an agent or script with the app up, the same
transition is `POST /api/v1/command` with `{"name": "system.pause"}` (admin API key).

If the state file is corrupt, the app reads it as paused and keeps the UI up; Start writes a
fresh file. Deleting the file has the same effect as the first boot: paused.

---

## Resolve a mux recovery marker

**Problem:** the merge pass reports `recovery pending` for an episode and will not touch it.

For an `.mkv` source, the muxed file replaces the original. When the rename crosses
filesystems, mux falls back to a copy that overwrites the episode in place. If that copy fails
partway, the episode file may be damaged and the temp file may be the only complete copy. Mux
then keeps the temp file as `<episode>.muxtmp.mkv.recovered`, writes a `mux-recovery` row in the
artifact store (formerly `<episode>.dubtitles.mux-recovery`), and skips that episode on every
pass until you resolve it. Each pass reports `MERGE PASS INCOMPLETE` while the row exists, and
the warning line prints the exact `get` and `delete` commands for that episode.

1. Read the row. The `kept` field is the path of the complete copy.

   ```sh
   python3 -m dubtitlerr.core.artifact_store --store "$CONFIG_DIR/artifacts.db" get --stem "Show - S01E05" --kind mux-recovery
   ```

2. Check that the kept file plays and has the tracks you expect.

   ```sh
   ffprobe "<the path from kept>"
   ```

3. Move the kept file over the episode's `.mkv`, then delete the row.

   ```sh
   mv "<the path from kept>" "Show - S01E05.mkv"
   python3 -m dubtitlerr.core.artifact_store --store "$CONFIG_DIR/artifacts.db" delete --stem "Show - S01E05" --kind mux-recovery
   ```

If the kept file does not play either, restore the episode from your own copy of the release and
delete the row. The next pass treats the episode like any other.

---

## See why an episode was not muxed

**Problem:** an episode has an `.srt` but never gets muxed.

Each stage records its outcome beside the video:

```sh
cat "Show - S01E05".dubtitles.stages.json
```

Read the stages in order (`repair`, `signs`, `mux`). The first one with a failed outcome is the
reason mux was skipped. [Stage outcomes](Reference.md#stage-outcomes) lists which outcomes count as
failures. The merge pass log has a matching `skip mux:` line, for example
`skip mux: repair failed (...)`.

Fix the cause. You do not need to delete anything: the merge pass clears a stage's record before
it runs that stage again, and a failed episode is retried on every pass.

---

## Check subtitles before they are delivered

**Problem:** you want to know whether a subtitle will be published, or why one was held back.

Nothing to turn on. The publish gate runs on every assembled sidecar before delivery, refuses the
ones that are not fit to publish, and has no warn-only mode and no variable that disables it. The
checks, the numbers and the one repair attempt are in
[the publish gate](Reference.md#the-publish-gate).

A refusal leaves three traces: `skip mux: publish gate failed` in the merge pass log (with
`after gate_fix: <finding>` when the repair attempt ran and still failed), a `mux` stage record of
`refused` with detail `publish-gate` in `<stem>.dubtitles.stages.json`, and — if a notification
provider subscribes to it — an `episode.refused` message naming the finding.

**Read the finding.** Each line names one check and the number it saw, for example
`52% of cards end with punctuation (sentence-final cards only)` or `first cue at 402s (cold open
missing?)`. To see it again, run the gate by hand on the working file:

```sh
python3 -m dubtitlerr.pipeline.publish_gate "Show - S01E05"
```

Add `--json` for the machine-readable form, or `--max-line` to try a different line budget before
you decide anything.

| Finding | Usually means | What to do |
| --- | --- | --- |
| Coverage below 90% | transcription stopped early, or the video runs far past the dialogue | redo the episode; check the log for an ASR timeout |
| Fewer than 6 cards a minute | almost no speech was found: the selected audio track, or a music-only episode | check which track `ffprobe` shows as the default |
| Punctuation under 50% | the transcription came back unpunctuated | check the punctuation restore stage before redoing the episode |
| A line over 46, a card over 88 characters or over 7.5 s | layout, not content — `gate_fix` normally resolves it | if it stayed refused, redo the episode so cards are laid out again |
| First card after 290 s | the dub has no dialogue early, or the audio starts late | nothing, if the show really opens in silence |
| More than 15% lowercase orphans | the transcription began mid-sentence and the start was lost | redo the episode |
| A glossary mishear | the show's glossary calls the word wrong and the wrong form survived | fix the glossary, then redo the episode |

An episode that passes is untouched. A fixed one is delivered without being re-transcribed.

---

## Fix a held episode's layout without redoing it

**Problem:** the gate refused an episode for layout — a line over 46 characters, a card over 88, a
card on screen longer than 7.5 seconds — and you would rather fix those cards than transcribe again.

Open the episode in the review page and press **Fix layout defects**. The panel runs the same
deterministic fixer the merge pass uses (`dubtitlerr.pipeline.gate_fix`) and shows, before anything is
written:

- the gate findings that are holding the file,
- every card it would change, before and after,
- whether the result would pass at all.

**Apply** writes the batch, keeps one copy and re-opens the episode for mux, so the next merge pass
delivers it without transcribing or repairing again. **Undo** reopens the panel on the same episode,
restores that copy byte for byte and reports whether the hash matched.

When the panel says the fixer cannot make the episode pass, nothing is written — a partial fix would
hide the finding that still holds the file. Re-run the episode instead
([redo an episode from scratch](How-To-Guides.md#redo-an-episode-from-scratch)).

From a script the same three steps are `POST /api/safe-fix` with `{"stem": …}` to preview,
`{"stem": …, "apply": true}` to write, and `POST /api/safe-fix/undo` to revert.

---

## Switch between sidecar and mux

**Problem:** you want the subtitle embedded in the video, or beside it.

Sidecar is the default: the subtitle is written as `<stem><SIDECAR_SUFFIX>.<ass|srt>` next to the
video and the video is never opened for writing. Mux embeds it as a `Dubtitles` track and rewrites
the video.

Change it in **Settings > Output > Output mode**, or with `OUTPUT_MODE=mux` in the container
environment. A saved change takes effect at the next merge pass, not immediately.

What the choice costs:

- **Muxing rewrites the video.** On a seeded or hardlinked library stay on sidecar: a remux breaks
  the share, and a copy of the video costs its own space.
- **Switching does not mean re-transcribing.** A sidecar delivery is not counted as delivered for
  mux, so after you switch, the next pass embeds episodes that are already finished. The same holds
  in reverse.
- **In mux mode `KEEP_LANGS` decides** which audio and subtitle tracks survive; `MUX_KEEP_ALL_SUBS=1`
  keeps every subtitle track instead of applying that whitelist.
- **Rename the sidecar** with **Sidecar filename suffix** (`SIDECAR_SUFFIX`, default
  `.eng.dubtitles`). A suffix ending in `.dub.en` is refused, because that name belongs to sourced
  dubtitles.

---

## Hold a show until you have reviewed it

**Problem:** you do not want unreviewed output written into videos for a show you care about.

```yaml
REVIEW_GATE_SHOWS: "One Pace (1999):Cowboy Bebop (1998)"
```

Colon-separated **directory** names. Those episodes are transcribed and repaired as usual but
are **not muxed** until their review queue is settled.

A hold older than `REVIEW_GATE_STALE_DAYS` (default 7) is reported loudly and **stays held**.
The timer buys a warning, never a release — auto-releasing unreviewed output is the thing
the gate exists to prevent.

Empty by default: an install that has not opted in behaves exactly as before.

---

## Fix a repair stage that silently does nothing

**Problem:** the pipeline runs, the log shows repair targets, and every line comes back
unchanged. No errors.

**Check the model is actually replying:**

```sh
curl -s http://127.0.0.1:8090/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"messages":[{"role":"user","content":"Reply with the word ok"}],"max_tokens":8}' \
  | python3 -m json.tool
```

Look at `choices[0].message`. Two failures look identical from the pipeline's side:

| What you see                              | Cause                                   | Fix                                                                    |
| ----------------------------------------- | --------------------------------------- | ---------------------------------------------------------------------- |
| `content` empty, `reasoning_content` full | The model is thinking and never answers | `--jinja` **and** `--chat-template-kwargs '{"enable_thinking":false}'` |
| `content` empty, nothing else             | The chat template was never applied     | `--jinja`                                                              |

**`--jinja` is required** for `chat_template_kwargs` (specifically `enable_thinking:false`,
which `repair.py` always sends) to take effect at all. Without it the server loads, answers
`/health` with `200`, and a thinking-capable model — `qwen3-4b-instruct`, the default,
included — spends its whole budget on reasoning and returns empty content forever.

Do not use `/health` as a readiness check. It reports `200` while weights are still
loading. Ask for a real completion instead, as above.

---

## Choose where speech-to-text runs

**Problem:** you want another model, or another computer to transcribe the dub audio.

**Built in** is the default: WhisperX, which makes the fewest mistakes of everything measured. It is told the show's
names, so it spells them best. It runs on the processor, or on the card with the `-gpu` image
([pick your image](Installation.md#pick-your-image)). It starts when a show has something to transcribe and stops
afterwards. To change its model, set **Endpoint model** in **Settings > Transcription** to one of these:

`whisperx-large-v3-turbo` (default), `whisperx-large-v3`, `whisperx-medium.en`, `whisperx-small.en`
([compare](Choosing-an-ASR-Model.md#pick-one-for-your-hardware)).

Changing the model makes DubTitlerr transcribe every episode again, because stored transcripts belong to the model that
made them.

**Switching an existing install to the built-in one.** An install that used another server keeps it after the
update. To switch, set these two in **Settings > Transcription**. This transcribes the library again unless the model name stays the same:

```sh
ASR_URL=http://127.0.0.1:8178/v1/audio/transcriptions
ASR_MODEL=whisperx-large-v3-turbo
```

**A server on your own network.** Set its address and the model name it expects. It must speak the OpenAI
`/audio/transcriptions` format and return word timings. It needs no key, and a key is never sent over plain http to
another machine. For the [WhisperX server](../../asr_server/README.md) on a computer with a graphics card:

```sh
ASR_URL=http://your-host:8178/v1/audio/transcriptions
ASR_MODEL=whisperx-large-v3-turbo
```

For another Whisper server, such as llama-swap:

```sh
ASR_URL=http://your-host:11434/v1/audio/transcriptions
ASR_MODEL=whisper-large-v3-turbo
```

The [Reference](Reference.md#asr-backend) lists every variable.

**OpenRouter.** `openai/whisper-1` shuts down on 2027-02-26, and it is the only hosted model that
returns the word timings the pipeline needs. Your audio is sent to the provider. `compose.yaml` passes
on only the variables it lists, so add `OPENROUTER_API_KEY: ${OPENROUTER_API_KEY:-}` to its
`environment:` block:

```sh
ASR_URL=https://openrouter.ai/api/v1/audio/transcriptions
ASR_MODEL=openai/whisper-1
ASR_KEY_ENV=OPENROUTER_API_KEY
OPENROUTER_API_KEY=sk-or-v1-...
```

**What to expect.** Audio is sent as lossless mono FLAC in pieces of about ten minutes, each under
OpenRouter's 25 MB limit. Measured on this project's library, `whisper-large-v3-turbo` on a current GPU
ran at about 11 times real time. OpenRouter's `whisper-1` cost $0.006 a minute, about $0.14 an episode.

**From a source checkout**, `pip install -e ".[local]"` and `ASR_BACKEND=local` run faster-whisper in the same
process on an NVIDIA card. The published images use WhisperX instead.

---

## Repair with a hosted model

**Problem:** you have a key for an OpenAI-compatible API and want repair to use it instead of a
model you serve yourself.

**Know where your text goes.** Every repair request carries the dub line, the lines around it,
the glossary names and the overlapping fansub line. All of it goes to the provider. Read the
provider's data terms before you point a real library at it.

**1. Pick a model that answers in one short line.** Repair asks for one corrected line. A model
without reasoning works best, or one whose reasoning you can switch off. A reasoning model that
spends its whole token budget thinking returns empty content, and repair counts that as the
backend being unreachable.

**2. Give the container the key by name.** Put the key in an environment variable on the host
and pass that variable through. `REPAIR_OPENAI_KEY_ENV` holds the variable's _name_; the key
itself stays out of config files, command lines and logs.

```yaml
environment:
  REPAIR_BACKEND: openai
  REPAIR_OPENAI_URL: https://api.example.com/v1/chat/completions
  REPAIR_MODEL: vendor/model-x
  REPAIR_OPENAI_KEY_ENV: EXAMPLE_API_KEY
  EXAMPLE_API_KEY: ${EXAMPLE_API_KEY}
```

Compose fills `${EXAMPLE_API_KEY}` from your shell or from a `.env` file beside `compose.yaml`.

**3. Switch reasoning off if the model reasons.** Put the provider's switch in
`REPAIR_EXTRA_BODY`. The switch differs by provider, so read the provider's documentation. As
one example, LongCat's API accepts `{"thinking":{"type":"disabled"}}`.

**4. Try a few lines before a whole episode.** `tools/bakeoff.py` sends real target lines from
one episode to the model and scores each reply with repair's own gate:

```sh
python3 tools/bakeoff.py --conf "<stem>.dubtitles.conf.json" \
    --glossary "glossaries/<Show>.json" \
    --openai-url https://api.example.com/v1/chat/completions \
    --key-env EXAMPLE_API_KEY \
    --extra-body '{"thinking":{"type":"disabled"}}' \
    --models vendor/model-x --limit 12
```

It ends with a table of results. If most lines come back as `<EMPTY ...>` or `<ERROR ...>`, fix
that first. `<ERROR rate-limited ...>` means the provider is throttling you, and
`<ERROR truncated ...>` means the model ran out of tokens before it answered, so reasoning is
still on or `REPAIR_MAX_TOKENS` is too low.

**5. Run one episode and read the summary.** Queue one show and wait for repair to finish an
episode. Then read the stored summary:
`python3 -m dubtitlerr.core.artifact_store get --stem <stem> --kind repair-summary`.
Repair worked when `unreachable` is
`0` and `repaired` is above `0`. `llm_empty` counts the targets the model answered with nothing,
and `rejected_4xx` counts the ones the provider refused as a request. The `stages` artifact
(`--kind stages`) shows the stage as `ok`.

**6. If repair refuses an episode.** The stage shows `backend-unreachable` and the `.srt` is
left as it was. The log says why: too many failed targets, too many in a row, or the episode
deadline. [When repair refuses an episode](Reference.md#repair) lists each rule and its
variable. The episode is tried again on the next pass.

---

## Use a decision model for glossary verification

**Problem:** the local model that checks glossary names against the wiki picks wrong titles. On a
rebuild of the One Pace glossary it wrote 106 expansions, 13 of them right. A decision model picks
among the wiki's candidates and reports how confident it is; on the same audit it wrote 87
expansions, 38 of them right.

**Know where your text goes.** Each decision sends the **show name, the term and the candidate
wiki titles** to the provider. No dialogue goes. CommandCode's `typesafe/jev`, the model the
maintainer uses, bills per call; the OpenRouter decision models bill about $0.00002 per call.
(`inception/mercury-decide:free`, the old free default, was retired upstream in November 2026;
the live set is `typesafe/jev-1.13`, `upstage/solar-decide-flash` and `openai/gpt-6-luna-decisions`.)

**1. Give the container the key by name.** The key lives in a host environment variable. Config
carries only the variable's name.

```yaml
environment:
  VERIFY_BACKEND: decision
  VERIFY_DECISION_MODEL: typesafe/jev
  COMMANDCODE_API_KEY: ${COMMANDCODE_API_KEY}
```

`VERIFY_DECISION_KEY_ENV` defaults to `COMMANDCODE_API_KEY` for CommandCode models and
`OPENROUTER_JEV_API_KEY` for OpenRouter ones. Set it only when you use a different name.

**2. Try it on a copy.** Verify rewrites the glossary it is given.

```sh
cp "/config/glossaries/<Show>.json" /tmp/<Show>.try.json
python3 -m dubtitlerr.glossary.glossary_verify /tmp/<Show>.try.json --force
```

**3. Read the last lines.** Verify prints one summary line,
`decision backend: model=typesafe/jev calls=986 ok=985 failures=1 fallbacks=0 pending=1`. A
failed call leaves its term pending for the next sweep. After five failed terms in a row the run
stops calling the provider (`VERIFY_DECISION_BREAKER`), so an outage costs five requests and not a
night's worth. `VERIFY_DECISION_FALLBACK=local` lets the local model answer instead.

**4. Know what acquisition does.** `glossary_acquire.py` asks a same-entity question. On the
audit set the decision model was worse than the local one at it (47% against 72%), so acquire
stays on the local model when verify uses the decision model. `ACQUIRE_BACKEND=decision` changes that.

---

## See what the builder is doing

**Problem:** you want to know whether the loop is working, waiting, or stuck.

The **Dashboard** has a Builder heartbeat section: how long ago the builder last reported, when the
last sweep ended, how old the library index cache is, and which show it is on right now. A heartbeat
that stops moving while a sweep is expected to run is the fastest sign of trouble.

The same numbers are machine-readable:

```sh
curl -s http://localhost:8842/healthz
curl -s -H "X-API-Key: $KEY" http://localhost:8842/api/v1/queue
```

`/healthz` is public — it is what the image's own `HEALTHCHECK` reads — and answers `200 {"ok":true}`
or `503` with a list of reasons: `no heartbeat yet`, `stale: no progress for Ns`, `stale: last sweep
end …`, `roots_readable is false`, or `order_file_present is false`. An idle, paused or stopped app
reports healthy: a loop that is not supposed to be running is not a fault.

Two thresholds decide "stale": no progress for 3 hours, and a last sweep end older than
3 × `RESCAN_INTERVAL` — 18 hours at the default six-hour interval. Both live in
`dubtitlerr/core/heartbeat.py` and are the same numbers `loop.state` uses in
`/api/v1/system/status`, so the two surfaces cannot disagree.

The document itself is `$HEARTBEAT_PATH`, `/config/heartbeat.json` by default. `gen_loop.sh` writes
the sweep fields, `merge_pass.sh` writes the merge fields, and each write merges into the file rather
than replacing it.

For what is queued: `/api/v1/queue` lists pending and running requests with counts, and
[Run requests on disk](Reference.md#run-requests-on-disk) says where the files live when a request
looks stuck.

---

## Triage the review queue

**Problem:** the review queue is long, and most of it is not worth your time.

**Glossary flags.** Run the review on the glossary and the show folder:

```sh
python3 -m dubtitlerr.glossary.glossary_acquire "/config/glossaries/<Show>.json" "/data/media/anime-tv/<Show>" --review
```

Without `--apply` it only shows what it would do. Add `--apply` to write your answers. Decisions
come first, in this order: `respelling-needs-review`, `common-word`, `not-in-arc-pages`,
`low-confidence`, `possessive_floor_crossing`. Terms with no wiki candidate are collapsed into one
line, because there is nothing to accept or reject. `--all` lists them, and `--prune-no-match`
removes the stored ones.

If a stage holds the glossary while you answer, your answers wait up to ten minutes, and are then
saved beside the glossary and applied at the next `--review`. An answer is applied only to the
proposal you saw. If the term was flagged again with another canonical in the meantime, the answer
is skipped and the log says so.

**Repair rejections.** The review page lists them. A rejection that changed more than six words is
kept in the file but hidden from the default view, because in a blind sample of 100 real
rejections no acceptable fix needed more than that. Show them with the all-reasons view. Raise
`REPAIR_AUTO_DISMISS_WORDS` to see more by default, or set it to `off` to see all.

**Read the anchor chip first.** Each row carries a chip naming what its repair was anchored on,
and a **Filter by reference anchor** control selects one class:

| Chip                     | What it means                                                                                                   |
| ------------------------ | --------------------------------------------------------------------------------------------------------------- |
| **Dub-anchored**         | The reference was the release's own dub captions. The closest record of the dub wording — but follow the audio.   |
| **Translation-anchored** | The reference was a separate translation. A strong hint for who and what the line is about, not the wording.      |
| **Unanchored**           | No reference was kept. Nothing downstream can repair this line again without a guess.                            |
| **Unclassified**         | Queued before roles were recorded. The anchor exists; its role is unknown, so treat it as a reference.           |

A chip also shows the provenance when one was recorded (`Dub-anchored · native`). Use the class to
decide how hard a row is worth reading: a translation-anchored proposal that reads beautifully may
still be the fansub's line rather than the dub's, while an unanchored row is the only one where
invention has no upper bound. Legacy entries with no role are `Unclassified`, never `Unanchored` —
they do have a reference, which is a different question from having none.

**The reading-speed chip.** Every card carries one: its characters per second, computed from that
card's own text and timing. It turns a warning colour when the card breaks a limit the gate enforces —
too many characters on a line, too many lines, too many characters for the card — and hovering it says
which. A card with no timing shows a muted `— CPS` instead of a number, because a guessed reading
speed would be worse than none.

**What to expect.** On the Wano run, about four in five rejections were right, so the queue is
mostly confirming a guard. The ones worth finding are casing, punctuation and single-name
respellings. See [Why the queues are smaller](Why-It-Works-This-Way.md#why-the-queues-are-smaller).

---

## Bootstrap a glossary for a show that shipped without one

**Problem:** a show was transcribed and delivered with no glossary at all, so every episode so far
went out with no name protection — no cast list in the decoder prompt, no `hard_fixes`, no anchors
for repair. Its `glossaries/<Show>.lastrun.json` says `"glossary_version": "none"` and there is no
`<Show>.json` beside it.

**Why it used to stay broken on its own:** mining is the only stage that creates a glossary, and
mining skips any episode that carries a delivery stamp or an `.eng.dubtitles.*` file — that skip is
what stops a re-mining loop, and it never expires. Until #319 a delivered show was past the mining
window forever. The default sweep now bootstraps on its own: when no `<Show>.json` exists it mines
delivered episodes too — the same bounded walk as the `--bootstrap` command below — so the nightly
loop creates the file without operator action. The command below is the on-demand rescue. ACQUIRE
and VERIFY both require the glossary file to already exist.

**Check the gap first.**

```sh
python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d.get("show"), d.get("glossary_version"), d.get("no_glossary"))' \
  /config/glossaries/<Show>.lastrun.json
```

**Bootstrap it.** One command, from the app directory, with the same `GLOSSARY_DIR` the pipeline
uses (`/config/glossaries` by default):

```sh
GLOSSARY_DIR=/config/glossaries \
  python3 -m dubtitlerr.glossary.mine_glossary /anime/<Show> --bootstrap
```

It mines the show's **delivered** episodes too — their embedded English subtitle tracks are still
there — and writes `<Show>.json` only if it admits at least one term. It refuses (exit 2) and reads
nothing when a glossary file already exists: bootstrap creates a first glossary, it is not a way to
widen the normal mining window.

**What it does not change:** the same gates as normal mining (deny-list, `MINE_MIN_COUNT`, the
lowercase-share gate, mid-sentence), still purely additive, and it writes only the glossary file —
never the media tree. It is bounded to the **12 most recent episodes that carry an English subtitle
track**: newest first, and an episode with nothing to mine costs a track probe, not an extraction.
On DAN DA DAN that distinction is the whole run — the newest 12 files are season 2, which ships no
English track, so a bound counted in *files* would have mined nothing and looked finished.

```sh
# a longer look (the value is a floor of 1; 0 or junk falls back to 12)
python3 -m dubtitlerr.glossary.mine_glossary /anime/<Show> --bootstrap --bootstrap-limit 24
```

**Read the result before trusting it.** Terms that only crossed the recurrence floor on possessive
evidence land in `flagged`, not `names` — review them on the Glossary page. Episodes already
delivered keep the spellings they shipped with; the glossary protects what is generated next
(regenerate one with a request if the names matter). Then let the nightly loop take over:
`ACQUIRE` and `VERIFY` now have a file to work on.

---

## Choose a quantisation for your card

**Problem:** you want Whisper and the repair model resident at once on one card.

This project runs **Q6_K**. On-disk weights, measured 2026-09-02:

| Quantisation | Size on disk |
| ------------ | ------------ |
| `Q8_0`       | 4.0 GB       |
| **`Q6_K`**   | **3.1 GB**   |
| `Q5_K_M`     | 2.7 GB       |
| `Q4_K_M`     | 2.4 GB       |

On a 6 GB card, Q8_0 leaves roughly 2 GB — tight alongside Whisper, and not necessarily
enough depending on your Whisper model and compute type. Q6_K buys back most of a
gigabyte, which is why it is the one this project settled on.

Options, cheapest first:

1. **A smaller quantisation.** Q5_K_M or Q4_K_M go further still. The quality cost below
   Q6_K is not measured here; the table above is sizes, not quality.
2. **Two cards.** Whisper on one, the repair model on the other. Nothing assumes they share
   a device — the repair stage talks to an HTTP endpoint.
3. **Sequential.** Run the transcription sweep and the merge sweep at different times, one
   model resident at a time. `generate.py` loads Whisper lazily and its process exits between
   shows, so this costs wall-clock rather than quality.

**Check what is actually resident** before blaming the pipeline for an OOM:

```sh
nvidia-smi --query-gpu=memory.used,memory.total --format=csv
```

If another process holds the card, Whisper can CUDA-OOM. The pipeline exits cleanly and the
loop restarts with a fresh context, so it self-heals once VRAM frees — but do not run two
transcriptions on one small card at once.

---

## Compare speech models (developer tools)

**Problem:** you want numbers for a speech model on your own library instead of trusting a
leaderboard.

Two tools, both in `tools/`, both run from a source checkout:

- **`tools/asr_bakeoff.py`** A/Bs whole models on the same episodes, through the pipeline's own audio
  path and judge, so the comparison is the thing the pipeline actually does. It drives Whisper
  through CTranslate2 (`large-v3-turbo`, `large-v3`, any CT2 name, with `--compute-type`), NVIDIA
  NeMo (`nvidia/parakeet-tdt-0.6b-v3`, `nvidia/canary-1b-v2`, `nvidia/canary-180m-flash`,
  `nvidia/canary-qwen-2.5b`) and `Qwen/Qwen3-ASR-1.7B`. The NeMo and Qwen arms run fp16 only — there
  is no quantised path for them — and they import libraries the image does not ship, so run those
  arms where the packages exist.
- **`tools/model_bakeoff.py`** compares two faster-whisper models strictly one after the other and
  reports the `no_speech_prob` and `avg_logprob` distributions, blocklist hits, wall clock per
  episode and peak card memory.

```sh
python3 tools/asr_bakeoff.py --help
python3 tools/model_bakeoff.py --help
```

The numbers that decided the current defaults — and the published reports behind
[Choosing an ASR model](Choosing-an-ASR-Model.md) — are in
[ASR bakeoff data](ASR-bakeoff-data.md) and `docs/asr-bakeoff/`. Read
[how this was measured](Choosing-an-ASR-Model.md#how-this-was-measured) before comparing your
result with those: episode choice moves the word error rate more than the model does.

---

## Sign in and manage accounts

**Problem:** you need to control access to the review workspace, add user accounts, or rotate keys.

**First-run setup.** On a fresh install without accounts, browse to `http://<host>:8842`. The server opens `/review/setup` to create your initial administrator account. Alternatively, set `REVIEW_USERNAME` and `REVIEW_PASSWORD` (or `REVIEW_PASSWORD_FILE`) in `compose.yaml` to seed the admin account once on first boot.

**Sign in and roles.** Sign in with your username and password at `http://<host>:8842/review`.

- **admin:** manages accounts, changes settings, tests connections, and rotates the admin API key.
- **user:** reviews episodes, submits verdicts, and changes their own password.
- Read and write routes both require authentication.

**Manage user accounts.** Signed in as an administrator, open **Settings > General** (`#/settings/general`) and scroll to **Accounts**. You can create accounts, promote or demote users between `admin` and `user`, reset passwords, or delete accounts. The server refuses to delete or demote the last remaining administrator.

**Change your password.** Click your username in the navigation bar and select **Change Password**.

**Automate with the admin API key.** External scripts send the `X-Api-Key` header instead of browser cookies. The key is stored in `/config/apikey`. You can view, copy, or reset it under **Settings > General > Security**.

**Disable authentication.** Set `REVIEW_AUTH=off` in your container environment only if you run DubTitlerr on an isolated, trusted network.

---

## Recover an administrator account

**Problem:** you forgot your administrator password or got locked out of the web UI.

**Run the recovery tool inside the container.** Execute `review_users.py reset-admin` with your administrator username:

```sh
docker compose exec dubtitlerr python3 -m dubtitlerr.review.review_users reset-admin <username>
```

The command generates a new 16-character password that stays until changed, prints it to your terminal, and clears existing sessions for that account. Sign in with the new password and update it when you are ready.

If `users.json` is unreadable or corrupt, the tool moves the file aside as `users.json.corrupt-<timestamp>` and creates a fresh administrator account with `<username>`.

---

## Point a show at its wiki

**Problem:** a show's glossary has few names, or names from something else, because automatic detection found no wiki or the wrong one. Check this before you approve a glossary.

**Requirement:** the show must already have a glossary file in `GLOSSARY_DIR`. Shows without a glossary cannot set a wiki URL here yet.

**1. Open the Glossary page.** In the web UI, open **Glossary** (`#/glossary`) and select your show.

**2. Click Find wikis.** The list shows each wiki whose name matches one of the show's titles, with its size, and marks the one in use. A wiki in use whose name does not match the show is flagged. Open a wiki by its link to check it, then click **Use this wiki**. That saves it, and you are done.

**3. Or enter the address yourself.** In the **Wiki** field above the term tables, enter the MediaWiki site or API URL (for example `https://naruto.fandom.com` or `https://naruto.fandom.com/api.php`). Leaving the field empty clears the override and restores automatic detection.

**4. Test the URL.** Click **Test wiki** to verify the endpoint before saving. DubTitlerr queries the siteinfo API and displays the confirmed site name.

**5. Respect URL constraints.** URLs must use `https` unless `WIKI_ALLOW_HTTP=1` is set in the container environment. The server refuses loopback addresses, private network IPs, link-local addresses, and embedded credentials.

**6. Save.** Click **Save wiki** to write the address to the show's glossary file. A saved wiki is used as it is and never re-checked, so names already taken from a wrong wiki stay until you delete them.

---

## Run only what you queue

**Problem:** you want DubTitlerr to process only episodes you explicitly queue, instead of sweeping your entire media library continuously.

**1. Turn off library sweep.** In the web UI, open **Settings > Schedule** and set **Sweep the whole library** (`LIBRARY_SWEEP`) to **Off**. You can also set `LIBRARY_SWEEP: "false"` in `compose.yaml`.

**2. Know what changes.**

- The generation loop disables root library walks and only processes requests waiting in the run queue.
- The merge pass only checks show directories with requests that are pending, running, or finished in the last 7 days, leaving the rest of the library untouched.

**3. Queue episodes.** Open the **Runs** page (`#/runs`) to queue a show, season, or episode regex, or trigger runs automatically through the Sonarr, Radarr and Scryer webhooks.

---

## Connect Sonarr, Radarr and Scryer

**Problem:** you want newly downloaded episodes queued automatically when Sonarr, Radarr or Scryer imports them.

**1. Set the webhook token.** In `compose.yaml` (or in Settings > Connect > Webhook), set `WEBHOOK_TOKEN`:

```yaml
WEBHOOK_TOKEN: your-secret-webhook-token
```

When this variable is unset, webhook routes return 404.

**2. Map remote paths if needed.** With the [TRaSH Guides folders](Installation.md#folders), Sonarr and DubTitlerr see the same `/data/media` path and you can skip this. If yours differ, set `REMOTE_PATH_MAPPINGS` to `their path=DubTitlerr's path`:

```yaml
REMOTE_PATH_MAPPINGS: "/tv/anime=/data/media/anime-tv"
```

**3. Add the webhook notification in Sonarr or Radarr.**
Go to **Settings > Connect > Add Notification > Webhook**:

- **URL:** `http://<host>:8842/api/webhook/sonarr` (or `/api/webhook/radarr`)
- **Method:** `POST`
- **Headers:** add `X-Webhook-Token: your-secret-webhook-token` (or append `?token=your-secret-webhook-token` to the URL)
- **Triggers:** enable **On Download** and **On Upgrade**.

Click **Test** in Sonarr or Radarr to confirm the connection.

**4. Optional: add the webhook notification in Scryer.** Point Scryer's webhook plugin at:

`http://<host>:8842/api/webhook/scryer?token=your-secret-webhook-token`

Put the token in the URL: Scryer's plugin cannot send headers. Scryer's `import_complete` event queues a Download, or an Upgrade when `import.upgrade` is true; its `upgrade` event queues an Upgrade. Other Scryer events return 200 and are ignored, with one log line naming the event type and reason. A Scryer test event returns `webhook works, nothing enqueued`.

On all three routes, a payload that cannot be read returns `200 ignored` with reason `unusable payload`, deeply nested JSON returns `400`, and a failed queue write returns `500` with `queue unavailable`. The log line for these names only the source and the exception class.

---

## Configure LLM connections

**Problem:** you want to use local or remote LLM backends without restarting the container or editing Compose files.

**1. Open Connections.** In the web UI, go to **Settings > Connections** (`#/settings/connections`).

**2. Add a connection.**

- Enter a name and select a kind (`llama.cpp`, `Ollama`, or `OpenAI-compatible`).
- Set the endpoint URL and model name.
- For OpenAI-compatible providers, enter the API key in the write-only key field. Keys are stored in `secrets.json` (mode 0600) and never returned to the browser. An OpenAI-compatible connection needs a key; if your server requires none (llama-swap, vLLM with `--api-key` off), add it as the **llama.cpp** kind, which speaks the same `/v1/chat/completions` API and sends no key.
- Click **Test** to send a probe completion and verify the endpoint.

**3. Assign stages.** Pick which connection runs each stage (Repair, Restore, Verify, Decision, and Acquire). Restore accepts llama.cpp, Ollama or an OpenAI-compatible connection; an OpenAI-compatible one needs a model. Stages without an assigned connection keep their container environment defaults.

---

## Restart the container from the web UI

**Problem:** you changed a setting marked "Restart required" and want to apply it without terminal access.

**1. Save your changes.** When you save a restart-required setting (such as port, bind address, or webhook paths), DubTitlerr prompts you with two choices:

- **Restart Now:** asks the builder to finish the current episode in flight and exit cleanly. Docker brings the container back up automatically under `restart: unless-stopped`.
- **Restart Later:** keeps running the current process and displays a "Restart pending" banner until the next container restart.

**2. Reconnection.** While the builder restarts, the web UI displays a reconnecting overlay and resumes your session once the new instance answers.

---

## Share your glossaries and verdicts

**Problem:** curated glossaries and reviewed seasons are trapped on one machine.

`GLOSSARY_DIR` and `DECISIONS_DIR` are plain directories of JSON, one file per show, designed
to be committed to git. A `git pull` on the host is what makes them current: the container
reads whatever is in the mount.

```sh
cd ~/dubtitlerr/glossaries && git init && git add . && git commit -m "glossaries"
```

The admin API key is deliberately stored **beside** `DECISIONS_DIR` (at `/config/apikey`), never inside it, so a
credential never rides along with a directory you publish.

Community glossaries live in their own repository with a pull-request path for contributions.

---

## Get notified when runs finish

**Problem:** you want a message when a sweep or a merge pass ends, or when one fails, without
watching the log.

**1. Open the panel.** As an admin, go to **Settings > Connect** (`#/settings/connect`) and find the
**Notifications** list. A signed-in non-admin sees the providers read-only.

**2. Add a provider and pick its kind.**

- **Discord.** In Discord, open the channel's settings, then **Integrations > Webhooks > New
  Webhook**, and copy the webhook URL. In DubTitlerr, name the provider (for example `discord-runs`),
  choose `Discord`, and paste the URL into the write-only **Webhook URL** field.
- **ntfy.** Choose `ntfy`, then enter the server (`https://ntfy.sh`, or your own instance's base URL)
  and a topic. If the topic needs an access token, enter it in the write-only **Token** field.
  Subscribe to the same topic in the ntfy app or at `https://ntfy.sh/<topic>`.
- **Webhook.** Choose `Webhook` and paste the endpoint URL — anything that accepts a JSON `POST`,
  such as Notifiarr or a small script of your own. It receives the envelope described in
  [Reference](Reference.md#notifications).

**3. Pick triggers.** Tick the events this provider should receive:

| Trigger             | Sent when |
| ------------------- | --------- |
| Run requested       | a run request is queued from the UI or the API |
| Sweep completed     | a generation sweep ends |
| Merge completed     | a merge pass ends |
| Pass failed         | a loop or stage fails: a stalled generate pass, a merge pass that cannot start, the generate loop exiting |
| Review pending      | a sweep ends with unresolved review items |
| Episode delivered   | every episode a merge pass delivers — one message each, so it starts unticked |
| Episode refused     | every episode a merge pass parks after the publish gate refused it — one message per distinct finding |

**4. Save, then Test.** Save the list and click **Test** on the provider. A saved provider answers
with one test message (`DubTitlerr test notification`); an error names the failure without ever
showing the URL or token. The Test path is the same code the pipeline uses, so a passing Test is
evidence the next real event will arrive.

**5. Confirm on the next pass.** `Sweep completed` and `Merge completed` arrive at the end of the
next pass. A notification that fails (the endpoint is down, the token is wrong) writes one log line
and is retried once; it never blocks, fails or delays a run.

If you would rather send a test from the shell:

```sh
docker exec dubtitlerr python3 -m dubtitlerr.core.notify test --name discord-runs
```

Secrets stay write-only: after saving, the page shows **set** or **not set** and never the value.
Changing a provider's kind, or changing an ntfy server, drops its stored secret unless you enter a
new one in the same save. The values live in `secrets.json` (mode 0600), and no log line carries
them.

---

## Drive DubTitlerr from an agent

**Problem:** an agent or script should read the pipeline's state and start runs without a browser.

**1. Get the admin API key.** In the web UI, open the **Security** page, which reads
`GET /api/apikey`, or read `/config/apikey` (mode 0600) on the host. Rotating the key from that page
(`POST /api/apikey/reset`) invalidates the old one immediately.

**2. Keep the key out of the repository.** Put it in the agent's environment or secret store; never
in a config file you commit:

```sh
export DUBTITLER_URL=http://<host>:8842
export DUBTITLER_KEY="$(cat /path/to/apikey)"
```

**3. Read state.** Every `/api/v1` read requires a signed-in user or the API key; the key is an admin
credential, so it covers reads and writes.

```sh
curl -sS -H "X-Api-Key: $DUBTITLER_KEY" "$DUBTITLER_URL/api/v1/system/status"
curl -sS -H "X-Api-Key: $DUBTITLER_KEY" "$DUBTITLER_URL/api/v1/queue"
curl -sS -H "X-Api-Key: $DUBTITLER_KEY" "$DUBTITLER_URL/api/v1/history?limit=25&offset=0"
curl -sS -H "X-Api-Key: $DUBTITLER_KEY" "$DUBTITLER_URL/api/v1/library"
```

`status` reports the version tier, boot id, loop state (`running`, `idle`, `stalled`, `stopping`,
`unknown`), queue depth, library cache age and health in one call — enough for an agent to decide
whether to queue work before asking.

**4. Queue work with the command endpoint.** Every write is `POST /api/v1/command` with
`{"name": ..., "params": {...}}`:

```sh
curl -sS -X POST -H "X-Api-Key: $DUBTITLER_KEY" -H "Content-Type: application/json" \
  -d '{"name": "run.request", "params": {"show": "Frieren", "season": 1, "episode_re": "E0[1-3]"}}' \
  "$DUBTITLER_URL/api/v1/command"
```

`run.request` takes the same fields as the Runs page: `show` (required, must be an existing folder
under `ANIME_ROOT`), `season`, `episode_re`, `require_eng`, `force`. An identical request that is
still pending returns **409** with the existing request id instead of queueing a second copy.

**5. Configure or test a notification from the same surface.**

```sh
curl -sS -X POST -H "X-Api-Key: $DUBTITLER_KEY" -H "Content-Type: application/json" \
  -d '{"name": "notification.test", "params": {"name": "discord-runs"}}' \
  "$DUBTITLER_URL/api/v1/command"
```

`GET /api/v1/notifications` lists providers with their secrets reported as set or not set;
`POST /api/v1/notifications` creates one and `PUT /api/v1/notification/<name>` merges into an
existing one (an omitted secret keeps the stored one; `{"clear": true}` drops it). The body shape is
the same `notifications` list Settings saves.

**6. Point the agent at the spec.** `GET /api/v1/openapi.json` (also
`$DUBTITLER_URL/api/v1/openapi.json`) is the full surface: every path, method, parameter, response
and the required role, carried as `x-dubtitlerr-role` on each operation. Reads need `user`, writes
need `admin`, and the spec is checked against the live route table by the test suite, so an agent can
trust it over anything in prose.

A valid `X-Api-Key` also exempts the request from the browser's `X-DubTitlerr-Request` CSRF header,
so send the key and a JSON body and nothing else. Secret-bearing values are never returned by any
`/api/v1` route.

---

## Cut a release

**Problem:** you want to ship a numbered release, and "which build is this?" answerable six months
later without reading a commit log.

A release is seven steps. The version is written in exactly one place — `dubtitlerr/__init__.py`'s
`__version__` — and every other copy of it is either derived from that file or checked against it
by `tests/test_version.py`, which fails on drift.

**What the number means here.** Major, minor, patch, judged against what an operator or a library
user can observe:

| Bump | When |
| --- | --- |
| **major** (`1.0.0`) | a change that breaks a contract: a CLI flag or stage name removed or renamed, an environment variable or glossary/config key dropped, an output file name or `.ass` shape that existing consumers would break on, or a `TRANSCRIBE_VERSION`/`TEXT_VERSION` bump that re-processes existing episodes without warning |
| **minor** (`0.5.0`) | a new feature that existing configs, libraries and outputs survive: a new output mode, a new endpoint, a new review-page capability |
| **patch** (`0.4.1`) | fixes only: a crash, a wrong line, a doc correction, a bug in a stage that changes nothing about the contract |

**Do it.**

1. **Bump the version** in `dubtitlerr/__init__.py`. Nothing else: `pyproject.toml` reads it
   (`dynamic = ["version"]`), `uv.lock` carries no copy, and the image labels take it from the
   build command.
2. **Run the suite**: `scripts/check.sh` (and `--dash` if you touched a shell loop). The version
   tests in `tests/test_version.py` are part of it.
3. **Open the version-bump PR** and get it reviewed like any other change.
4. **Merge it to `main`.** The tag goes on the merge commit of `main`, never on a feature branch —
   a tag is what people fetch, so it has to name a commit that contains nothing unmerged.
5. **Tag it, annotated:** `git tag -a vX.Y.Z -m "dubtitlerr X.Y.Z" && git push origin vX.Y.Z`.
   An annotated tag records who released it and when; a lightweight tag is a bare pointer. The
   release workflow rejects a tag that is not semver or that points at a commit outside `main`.
6. **Review the release page.** After both images publish, the workflow creates the GitHub
   release with `--generate-notes`. Edit that page to add what an operator must do (a
   `TRANSCRIBE_VERSION` bump, a glossary or config change) and any known regression. Do not
   delete or move the tag to fix notes; the tag is the release's identity.

7. **Publish the wiki** from the tag: `python3 tools/sync_wiki.py --ref vX.Y.Z`. It renders
   `docs/wiki` into the GitHub wiki, rewrites the links for wiki URLs, pushes, then fetches every page
   and checks every cross-page link and anchor. `--dry-run` first when a release changed the
   documentation a lot. A release that does not touch `docs/wiki` is a no-op. `--check` asks the same
   question without publishing (exit 1 when the wiki is behind), and the `wiki-drift` CI job reports
   the answer after every merge to `main`, so a docs change that was never published is visible
   without waiting for the next release.

   The direction is one way: `docs/wiki` is the source and the wiki is the copy. An edit made in the
   wiki's own editor is overwritten by the next publish, which is what keeps the two from drifting
   apart one page at a time.

**The tag publishes the image; hosts pull.** Pushing `vX.Y.Z` runs the release workflow
(`.github/workflows/release.yml`): the full CI gate re-runs first, then both images build and
publish to GHCR, labelled from the tag and the checkout:

- `ghcr.io/saxxytoo/dubtitlerr:vX.Y.Z` and `:latest` — speech-to-text on the processor.
- `ghcr.io/saxxytoo/dubtitlerr:vX.Y.Z-gpu` and `:latest-gpu` — on an NVIDIA card.

`latest` follows the newest release, never `main`. Nothing is pushed unless both images were built. The `:vX.Y.Z-lite` / `:latest-lite` aliases that older releases also published
were retired: a deployment pinned to one fails its next pull with "manifest unknown", which is
preferable to a stale image behind a tag that keeps resolving.

Hosts pull instead of building: the same bytes everywhere. Each image carries
OCI labels (`org.opencontainers.image.version`, `…revision`) fed by the build args, so
`docker inspect` answers the release question without a running container. If a same-version
rebuild was not byte-identical, keep a locally date-suffixed rollback tag
(`docker tag ghcr.io/saxxytoo/dubtitlerr:vX.Y.Z dubtitlerr:rollback-2026-11-19`).

**Check it landed.** `python3 -m dubtitlerr --version` on the host, `docker logs <container> | head`
for the `dubtitlerr <version>` boot banner, `GET /api/v1/system/status` → `version.app`, and the
review page's sidebar footer. All four read the same constant; if one disagrees, the image was built
from a different tree.

**What runs on a tag.** Pushing `vX.Y.Z` triggers the release workflow: `validate-tag` rejects a
non-semver tag or one whose commit is not on `main`, the full CI gate re-runs, then both images
publish to GHCR. A final job creates the GitHub release page if it does not exist. Watch it with
`gh run list --workflow release` / `gh run watch`. If a job fails, fix the cause and re-run that
run (`gh run rerun <id> --failed`) rather than deleting the tag — the tag names the release; the
images it failed to produce are the thing that is missing, not the tag.

---

## Report a problem, or ask for a feature

Include:

1. The **log lines around the failure**.
2. The `repair-summary` artifact
   (`python3 -m dubtitlerr.core.artifact_store get --stem <stem> --kind repair-summary`) — it names
   the model, the rules and the counts.
3. The `crash` artifact
   (`python3 -m dubtitlerr.core.artifact_store get --stem <stem> --kind crash`), if there is one.
4. Whether the show is **anchored or unanchored**, plus the `ffprobe` track listing from the
   first recipe on this page.

Do not include the video.

For a feature request, describe what you are trying to do rather than what to build: there is often a
shorter route through settings that already exist, and the maintainer will know it. Search the
[open issues](https://github.com/SaxxyToo/DubTitlerr/issues) first — that is where status lives, not
in these pages.
