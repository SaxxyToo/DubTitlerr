# DubTitlerr

[![CI](https://github.com/SaxxyToo/DubTitlerr/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/SaxxyToo/DubTitlerr/actions/workflows/ci.yml)
[![Latest release](https://img.shields.io/github/v/release/SaxxyToo/DubTitlerr?sort=semver&label=release)](https://github.com/SaxxyToo/DubTitlerr/releases)
[![Python 3.13+](https://img.shields.io/badge/python-3.13%2B-3776AB?logo=python&logoColor=white)](pyproject.toml)
[![License: GPL-3.0](https://img.shields.io/github/license/SaxxyToo/DubTitlerr)](LICENSE)
[![Status: beta](https://img.shields.io/badge/status-beta-orange)](#status)
[![Fork of XenaRathon/DubTitlerr](https://img.shields.io/badge/fork%20of-XenaRathon%2FDubTitlerr-informational)](https://github.com/XenaRathon/DubTitlerr)

DubTitlerr transcribes English dub audio into subtitles and shows the release's translated signs and song lyrics in the same track.

![The review workspace: a flagged repair with its dub audio evidence and the fansub reference beside it](docs/review-workspace.png)

The review workspace at `/review`: each repair the repair stage was unsure about arrives with its audio evidence, the line before and after, and the reference track, so a decision is one listen rather than a re-read.

## The problem

The English subtitles shipped with most anime translate the Japanese script, not the English dub, so watching dubbed with them on gives you two scripts at once.
Meanwhile the translated on-screen signs and songs live on a separate track, and most players show only one subtitle track at a time.
DubTitlerr produces one track with the dub dialogue at the bottom and the translated on-screen text and lyrics at the top.

## What this fork adds

Upstream DubTitlerr bakes a Whisper model into a ~13 GB image, needs an NVIDIA GPU for transcription, and muxes the result into the video file. This fork keeps the pipeline and drops the GPU stack from the shipped image — transcription goes to an endpoint — and adds these things:

| Addition | Why | Where |
| --- | --- | --- |
| **Endpoint ASR backend** (`ASR_BACKEND=endpoint`) | Transcribe through any OpenAI-compatible `/audio/transcriptions` — OpenRouter, a llama-swap whisper, a Nous gateway — so a node needs no model, no torch, no GPU and no CUDA | `dubtitlerr/pipeline/generate.py` |
| **One under-1 GB image** (`Dockerfile`) | Instead of ~13 GB: no torch, no ctranslate2, no baked model. The pipeline, the merge tooling and the review UI, with ASR at an endpoint | `Dockerfile` |
| **Sidecar delivery** (`OUTPUT_MODE=sidecar`) | Publish `<episode><SIDECAR_SUFFIX>.ass` beside the video instead of rewriting it (default suffix `.eng.dubtitles`) | `merge_pass.sh`, `dubtitlerr/pipeline/mux.py`, `dubtitlerr/pipeline/publish_gate.py` |
| **Outbound notifications** | Send Discord, ntfy or generic-webhook messages when a sweep or merge pass ends or fails, configured in Settings > Connect with a per-provider triggers list and Test button | `dubtitlerr/core/notify.py`, `web/src/pages/settings/NotificationsPanel.svelte` |
| **Agent-facing `/api/v1`** | A versioned, additive REST surface with a served OpenAPI document, so an agent or script can read status, queue, history and library and issue `run.request` / `system.restart` / `notification.test` with `X-Api-Key` | `dubtitlerr/review/review_api_v1.py`, `dubtitlerr/review/openapi.json` |

Everything downstream of transcription — reflow, glossary correction, LLM repair, hallucination gate, signs and songs, QC — runs identically on both backends.

## How it works

```mermaid
flowchart LR
    A[English dub audio] --> B[Transcribe<br/>local Whisper or endpoint]
    B --> C[Punctuate<br/>LLM]
    C --> D[Build cards<br/>from the words]
    D --> E[Drop invented<br/>text]
    E --> F[Fix names<br/>per-show glossary]
    F --> G[Repair unsure lines<br/>LLM]
    G --> H[Add signs<br/>and lyrics]
    H --> I[Join sentences, set timing,<br/>tidy punctuation]
    I --> J[Final check]
    J --> K[Publish sidecar<br/>or mux into file]
    J -. held episodes .-> R[Review page<br/>in the web UI]
    F -. new names .-> R
```

- Transcribe the English dub audio (the front-centre dialogue channel on surround tracks), either in-process with Whisper (large-v3-turbo by default) or through an OpenAI-compatible endpoint, restore sentence punctuation and capitals with an LLM, then reflow words into clean cards (at most 2 lines, 42 chars, about 17 cps, never shown before spoken).
- Never use the dub's own English captions, even when a release has them: most releases don't, so every install gets the same behaviour. They only score the project's accuracy. (English-original shows are the one exception: repair may consult their captions.)
- Correct names against a per-show glossary, created automatically from the show's fandom wiki and your files, then wiki-verified (curated hard_fixes plus a guarded fuzzy match).
- Repair low-confidence and name-suspect lines with an LLM over any OpenAI-compatible endpoint, anchored on the English subtitles for the Japanese audio when present. An episode with no subtitles is repaired from the glossary and the transcript.
- Drop hallucinated music, silence, and blocklist lines, collapse runaway repeats, and flag the uncertain for review.
- Show the release's English lyrics and translated on-screen text at the top as plain text. `SIGNS_MERGE=1` merges the original typeset signs and songs instead (off by default).
- Check the finished subtitle before publishing. An episode that fails is held and listed on the review page, and its previous subtitle stays in place.
- Publish `<episode><SIDECAR_SUFFIX>` beside the video, as `.ass`, or `.srt` when there is only dialogue (sidecar mode; default suffix `.eng.dubtitles`) or mux it in as a default Dubtitles track with the MKV fonts.
- Re-run safely: a versioned `done` stamp in the artifact store (`$CONFIG_DIR/artifacts.db`, matched to the file's size and mtime) makes the pipeline idempotent and incremental.

## ASR backends

`ASR_BACKEND` selects where transcription happens. Everything else in the pipeline is backend-agnostic.

| Variable | Default | Meaning |
| --- | --- | --- |
| `ASR_BACKEND` | `local` (source checkout); `endpoint` in the image, compose, `.env.example` | `local` uses in-process faster-whisper; `endpoint` posts to an OpenAI-compatible transcription API. A backend this process cannot run is refused with a `FATAL:` message before any episode is scheduled |
| `ASR_URL` | `http://host.docker.internal:11434/v1/audio/transcriptions` | Endpoint URL. Must be the full `/audio/transcriptions` path |
| `ASR_MODEL` | `whisper-large-v3-turbo` | Model name sent to the endpoint (the defaults match `compose.yaml`: a llama-swap whisper on the Docker host) |
| `ASR_KEY_ENV` | empty (keyless) | Which environment variable holds the endpoint key; it must name a transcription provider key (the setting page lists them), and empty means keyless. A key is sent only over https or to loopback, and only to the host the container's own `ASR_URL` names, so a stored `ASR_URL` cannot redirect it |
| `ASR_TIMEOUT` | `900` | Per-request timeout in seconds |
| `ASR_REFERER` | fork repo URL | Sent as `HTTP-Referer` to OpenRouter only |

Notes:

- Audio is converted to a 32 kbps mono mp3 before upload. A 24-minute episode is ~46 MB as 16 kHz wav and ~5.5 MB as that mp3; OpenRouter rejects uploads over 25 MB.
- The request asks for `verbose_json` with both word and segment granularity. An endpoint that returns only segment timestamps still works — each segment becomes one timed "word", which the reflow stage handles. Ask for both, because `no_speech_prob` lives on segments alone.
- The local model is never loaded in endpoint mode, and `faster_whisper` is an optional import, so the same code runs with the endpoint backend alone.
- `lastrun.json` records `backend`, `model` and `url` instead of a decoder name, so a run's provenance says which endpoint produced it.

Example — OpenRouter. **`openai/whisper-1` shuts down on 2027-02-26**, and it is the only hosted model that returns the word timestamps the pipeline needs; see [Choosing an ASR model](docs/wiki/Choosing-an-ASR-Model.md):

```sh
ASR_BACKEND=endpoint
ASR_URL=https://openrouter.ai/api/v1/audio/transcriptions
ASR_MODEL=openai/whisper-1
ASR_KEY_ENV=OPENROUTER_API_KEY
OPENROUTER_API_KEY=sk-or-v1-...
```

Example — a llama-swap whisper on the LAN (no key):

```sh
ASR_BACKEND=endpoint
ASR_URL=http://your-host:11434/v1/audio/transcriptions
ASR_MODEL=whisper-large-v3-turbo
ASR_KEY_ENV=          # keyless; a key is never sent over plain http to another machine
```

Measured on an 892-episode library: local CPU int8 at beam 7 runs 3.2× realtime; llama-swap's `whisper-large-v3-turbo` on a current GPU runs ~11× realtime; OpenRouter `whisper-1` costs $0.006/min (~$0.14 per 24-minute episode).

Which model to point the endpoint at, and what it costs you in accuracy or time, is measured in [Choosing an ASR model](docs/wiki/Choosing-an-ASR-Model.md) with the per-entrant numbers in [ASR bakeoff data](docs/wiki/ASR-bakeoff-data.md).

## Images

One image is built from this repository; each release publishes it to GHCR (see below).

| Image | Size | Contains | ASR |
| --- | --- | --- | --- |
| `dubtitlerr` (`Dockerfile`) | under 1 GB | `python:3.13-slim` + ffmpeg, mkvtoolnix, libarchive-tools, wamerican, tzdata, the runtime packages `uv.lock` resolves (pysubs2, jellyfish) + the review UI + the pipeline scripts | `ASR_BACKEND=endpoint` |

```sh
# pull the published release
docker compose pull && docker compose up -d
# ...or build the same image from source
docker compose up -d --build

# or build and run it directly
docker build -t dubtitlerr .
docker run -d --name dubtitlerr --stop-timeout 900 -p 8842:8842 --add-host=host.docker.internal:host-gateway \
  -v /path/to/anime:/media/anime-tv -v /path/to/config:/config \
  -e ANIME_ROOT=/media/anime-tv -e MERGE_ROOTS=/media/anime-tv \
  -e ASR_BACKEND=endpoint -e ASR_URL=http://host.docker.internal:11434/v1/audio/transcriptions \
  -e ASR_MODEL=whisper-large-v3-turbo \
  -e OUTPUT_MODE=sidecar \
  dubtitlerr
```

No ASR stack is baked in: the image transcribes through an OpenAI-compatible `/audio/transcriptions` endpoint (`ASR_BACKEND=endpoint`). In-process Whisper is still supported from a source checkout — `pip install -e ".[local]"` and `ASR_BACKEND=local` — but no published image carries it.

The image needs `mkvtoolnix` — the merge stage shells out to `mkvmerge` to read the video's subtitle streams and attachments. A build without it fails at the first merge pass with `FATAL: mkvmerge not found — image is misbuilt`.

`ANIME_ROOT`, `MERGE_ROOTS`, `MUX_ROOTS`, `MEDIA_UID`, `MEDIA_GID` and `JIMAKU_API_KEY` are also rows in **Settings** (General, and Connect for the key), stored in the config volume, so a deployment that keeps the defaults needs none of them on the command line. A stored value wins over the environment, and the environment wins over the built-in default. `REVIEW_AUTH` and `TZ` stay container values.

**Run the published release, or build your own.** Releases are published to GHCR by the release
workflow: `ghcr.io/saxxytoo/dubtitlerr:vX.Y.Z` (and `:latest`). Pin a release for reproducibility,
or follow `:latest`:

```sh
docker pull ghcr.io/saxxytoo/dubtitlerr:latest
```

There is one image. Releases used to publish the same bytes under a `:vX.Y.Z-lite` /
`:latest-lite` pair as well, from when this repository built two; those tags were retired, so a
deployment still pinned to one fails its next pull with "manifest unknown" instead of drifting
stale. Move it to `:vX.Y.Z` or `:latest`.

The image carries OCI labels (`org.opencontainers.image.version`, `…revision`), so `docker inspect`
answers which release an image is without starting it. Building locally (the quickstart above) is the
development path; pass `--build-arg DUBTITLERR_VERSION=$(python3 -m dubtitlerr --version | cut -d' ' -f2)
--build-arg VCS_REF=$(git rev-parse --short HEAD)` when you do, so the labels stay true. The tag
convention and the full release procedure are in [Cut a release](docs/wiki/How-To-Guides.md#cut-a-release).

The entrypoint is the supervisor and ignores arguments, so run a one-off command with
`docker run --rm --entrypoint sh dubtitlerr -c '...'`.

## Requirements

- Transcription: an OpenAI-compatible `/audio/transcriptions` endpoint (OpenRouter, a llama-swap whisper server, a Nous gateway). The image needs no GPU, no model and no CUDA. In-process Whisper for an NVIDIA GPU is available from a source checkout only (`pip install -e ".[local]"`, 6 GB is enough at int8).
- An OpenAI-compatible chat endpoint for repair (llama.cpp serving qwen3-4b-instruct by default, or a hosted API with a key). A hosted API receives the lines it repairs.
- ffmpeg and mkvtoolnix; both are baked into the image.
- From a source checkout, `pip install -e ".[local]"` adds in-process faster-whisper (`ASR_BACKEND=local`). It is an optional extra, not a base dependency: the endpoint backend, the image, CI and `pip install -e ".[dev]"` all run without it.

## Quickstart

```sh
git clone https://github.com/SaxxyToo/DubTitlerr && cd DubTitlerr
cp .env.example .env
# edit .env: set MEDIA_ROOT (ANIME_ROOT only if your in-container path differs)
docker compose pull && docker compose up -d
```

`--build` instead of `pull` builds the same image from source.

Then open `http://<host>:8842/review/setup` to create the admin account. You do not need to write an order file first: if `anime_order.txt` is missing, the first sweep queues every show folder under `ANIME_ROOT` that holds a video, newest first. `compose.yaml` and `.env.example` carry the full variable set; [Reference](docs/wiki/Reference.md) explains each one, and [Your first show](docs/wiki/Your-First-Show.md) is the end-to-end walkthrough.

## Documentation

| Page | What is there |
| --- | --- |
| [Plan](docs/PLAN.md) | Goal, scoreboard, work order and decisions log. |
| [Home](docs/wiki/Home.md) | Start here: install path, per-episode pipeline, requirements. |
| [Your first show](docs/wiki/Your-First-Show.md) | Full walkthrough: one season from model server to published track. |
| [How-to guides](docs/wiki/How-To-Guides.md) | Recipes for one problem each (queue, repair backend, accounts, webhooks, notifications, agent access). |
| [Reference](docs/wiki/Reference.md) | Every variable, glossary field, sidecar, stage outcome, notification field, and route. |
| [Why it works this way](docs/wiki/Why-It-Works-This-Way.md) | The reasoning behind the guards, queues, and defaults. |
| [Choosing an ASR model](docs/wiki/Choosing-an-ASR-Model.md) | What to transcribe with, local or over an endpoint. |
| [Choosing a repair model](docs/wiki/Choosing-a-repair-model.md) | What rewrites the doubtful lines, and why names decide it. |
| [ASR bakeoff data](docs/wiki/ASR-bakeoff-data.md) | The measurements behind those defaults, per entrant and per card. |
| [Design decisions](docs/wiki/Design-decisions.md) | The decisions that are expensive to rediscover. |
| [Roadmap](docs/wiki/Roadmap.md) | Unscheduled ideas, and the status of upstream items. |
| [Agent notes](AGENTS.md) | The rules for changing the code. |

## Status

The goal is dub subtitles that match the official dub captions from the major streaming services, measured on four numbers: words, names, punctuation and presentation. A gold set of episodes with official dub captions scores every accuracy change before it merges, show by show, with those captions hidden from the pipeline. [The plan](docs/PLAN.md) has the work order, the current numbers and the decisions log.

Beta. The endpoint backend and sidecar delivery are newer than the rest of the pipeline and have been run on a full library pass, not just unit tests. The version stamps are real — a change that raises one re-processes affected episodes — so pin a tag rather than tracking `main`.

CI runs the Python suite on 3.13 -- the image's own interpreter, against the package versions
`uv.lock` resolves -- with branch coverage, the Svelte checks and Playwright browser suite,
shellcheck, CodeQL, dependency review, a `Dockerfile` build and a documentation link check. Security reports go through [private advisories](https://github.com/SaxxyToo/DubTitlerr/security/advisories/new); contributions follow [CONTRIBUTING.md](CONTRIBUTING.md).

## License

GPL-3.0; see [LICENSE](LICENSE).
