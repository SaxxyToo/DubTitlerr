<div align="center">

<img src="docs/assets/dubtitlerr-icon.png" alt="" width="96">

# DubTitlerr

**English subtitles that match the English dub of your anime.**

[![Latest release](https://img.shields.io/github/v/release/SaxxyToo/DubTitlerr?sort=semver&label=release)](https://github.com/SaxxyToo/DubTitlerr/releases)
[![CI](https://github.com/SaxxyToo/DubTitlerr/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/SaxxyToo/DubTitlerr/actions/workflows/ci.yml)
[![Status: beta](https://img.shields.io/badge/status-beta-orange)](#project-status)
[![License: GPL-3.0](https://img.shields.io/github/license/SaxxyToo/DubTitlerr)](LICENSE)

[Quick start](#quick-start) · [Documentation](#documentation) · [Roadmap](docs/wiki/Roadmap.md) · [Releases](https://github.com/SaxxyToo/DubTitlerr/releases)

</div>

Most anime comes with English subtitles translated from the **Japanese** audio. Watch the English dub with them on, and what you read is not what you hear.

DubTitlerr listens to the dub and writes subtitles for what is actually said. It runs on your own server, works through your library, and saves subtitles your media player can pick up.

![The review inbox: a line's audio, the original transcript and the proposed correction](docs/review-workspace.png)

*The review page. Listen to a line DubTitlerr was unsure about, then keep, reject or correct it. The show pictured is made up.*

## What it does

- **Writes down the dub.** Subtitles come from the English audio, not from the Japanese translation.
- **Gets names right more often.** Each show has its own list of names, checked against the show's wiki.
- **Repairs doubtful lines.** A language model corrects lines that were hard to hear, using the existing subtitles as a hint when there are any.
- **Keeps signs and songs.** Translated on-screen text and lyrics from your release appear at the top of the screen.
- **Lets you decide.** Uncertain lines wait on a review page with their audio.
- **Checks before publishing.** A subtitle that fails the final check is held, and the one you had stays in place.
- **Picks up new episodes.** Sonarr, Radarr and Scryer can tell it when something arrives.

It does not translate, and it does not download video, audio or dub subtitles. It works on files you already have.

## How accurate is it?

Good enough to follow a show, but not yet as good as official dub captions. **Names are the weakest part.**

| | Now | Goal |
| --- | --- | --- |
| Words wrong, missing or added | 6.9% | 3% or less |
| Names spelled exactly right | 77% | 98% or more |
| Sentence endings (F1 score) | 89% | 95% or more |
| Subtitles that meet layout and timing rules | 98% | 100% |

Measured on 2026-12-21 against official dub captions, on 44 episodes from 11 shows that also have translated subtitles. DubTitlerr never sees those captions; they are only the answer key. Results vary by show and are a little lower without translated subtitles. The [plan](docs/PLAN.md#1-goals-and-scoreboard) has the full method.

## What you need

| | |
| --- | --- |
| **Docker** | On the machine that can reach your library. The DubTitlerr container itself needs no graphics card. |
| **Anime with an English dub** | In a folder that holds **only anime**, laid out like `Show Name (Year)/Season 01/… S01E01 …`. |
| **A speech-to-text server** | A Whisper server with an OpenAI-compatible address that returns word timings. The tested setup is `whisper-large-v3-turbo` through llama-swap and whisper.cpp, on a machine with a graphics card. |
| **A language model** | One you run yourself, such as llama.cpp, or a hosted service with an API key. |

> [!IMPORTANT]
> **Do not point DubTitlerr at a folder that mixes anime with other films or shows.** It treats everything in the folder as anime. Support for mixed movie folders is [planned](docs/wiki/Roadmap.md#next).

**Privacy:** if you use a hosted service, the audio or subtitle lines it works on are sent to that company. Run both servers yourself to keep them at home. Names are looked up on public wikis either way.

[Choosing a speech model](docs/wiki/Choosing-an-ASR-Model.md) and [choosing a repair model](docs/wiki/Choosing-a-repair-model.md) compare the options.

## Quick start

This sets up DubTitlerr and tries it on **one season**, without changing your video files. For more help with each step, follow [Your first show](docs/wiki/Your-First-Show.md).

**1. Download it and create your settings file.**

```sh
git clone https://github.com/SaxxyToo/DubTitlerr && cd DubTitlerr
cp .env.example .env
```

**2. Edit `.env`.**

| Setting | What to enter |
| --- | --- |
| `MEDIA_ROOT` | The folder on your server that contains your anime folder, such as `/srv/media` |
| `ANIME_ROOT` | The anime folder as the container sees it. `/srv/media/Anime` becomes `/media/Anime` |
| `ASR_URL` | Your speech-to-text server's full address, ending in `/audio/transcriptions` |
| `MEDIA_UID`, `MEDIA_GID` | The user and group that own your media files |

**3. Start it.**

```sh
docker compose pull && docker compose up -d
```

**4. Create your account** at `http://<your-server>:8842/review/setup`.

**5. Choose safe settings for a first try.** DubTitlerr starts paused, so nothing is processed yet.

- **Settings > Output:** make sure **Output mode** is `sidecar`, so subtitles are saved beside the video. The other choice, `mux`, rewrites the video file to put them inside it, and is the default up to 0.7.3.
- **Settings > Schedule:** turn off **Sweep the whole library**, so only what you ask for is processed.
- **Settings > Connections:** add your language model, test it, and select it for the repair and punctuation stages.

**6. Run one season.** Queue it on the **Runs** page, then press **Start** in **Settings > General**. In versions after 0.7.3, each show then waits until you approve its list of names on the **Glossary** page.

When it finishes, look for a file ending in `.eng.dubtitles.ass` or `.eng.dubtitles.srt` beside each episode, and choose that subtitle in your player. You may need to rescan your library first. When you are happy with the result, turn the library sweep back on.

<details>
<summary>Use <code>docker run</code> instead of Compose</summary>

```sh
docker run -d --name dubtitlerr --restart unless-stopped --stop-timeout 900 \
  -p 8842:8842 --add-host=host.docker.internal:host-gateway \
  -v /path/to/anime:/media/anime -v /path/to/config:/config \
  -e ANIME_ROOT=/media/anime -e MERGE_ROOTS=/media/anime -e MUX_ROOTS=/media/anime \
  -e ASR_BACKEND=endpoint \
  -e ASR_URL=http://host.docker.internal:11434/v1/audio/transcriptions \
  -e ASR_MODEL=whisper-large-v3-turbo \
  -e OUTPUT_MODE=sidecar \
  ghcr.io/saxxytoo/dubtitlerr:latest
```

`--stop-timeout 900` gives an episode in progress time to finish when you stop the container.

</details>

**Updating:** this is beta software, and an update can make DubTitlerr process episodes again. Set `DUBTITLERR_TAG` in `.env` to a [release](https://github.com/SaxxyToo/DubTitlerr/releases) to choose when you update, and read the release notes first.

## How it works

```mermaid
flowchart LR
    A[English dub audio] --> B[Write down<br/>the words]
    B --> C[Fix names and<br/>doubtful lines]
    C --> D[Add signs<br/>and lyrics]
    D --> E[Set timing<br/>and check]
    E --> F[Subtitle beside<br/>or inside the video]
    C -. unsure .-> R[You review]
    E -. fails the check .-> R
```

Finished episodes are remembered, so later runs only handle what is new or out of date. [Why it works this way](docs/wiki/Why-It-Works-This-Way.md) explains the reasoning, and the [Reference](docs/wiki/Reference.md) covers every step and setting.

## Documentation

| I want to… | Read |
| --- | --- |
| Set it up from start to finish | [Your first show](docs/wiki/Your-First-Show.md) |
| Solve one problem | [How-to guides](docs/wiki/How-To-Guides.md) |
| Look up a setting or file | [Reference](docs/wiki/Reference.md) |
| Connect Sonarr, Radarr or Scryer | [Connect them](docs/wiki/How-To-Guides.md#connect-sonarr-radarr-and-scryer) |
| Control it from a script or AI agent | [Drive DubTitlerr from an agent](docs/wiki/How-To-Guides.md#drive-dubtitlerr-from-an-agent) |
| See what is coming | [Roadmap](docs/wiki/Roadmap.md) |
| Browse everything | [Documentation home](docs/wiki/Home.md) |

## Project status

DubTitlerr is in **beta**. It has been run across a full TV library, but expect rough edges and changes between versions. Anime movies are not properly supported yet; they are [next on the roadmap](docs/wiki/Roadmap.md#next).

- **Found a bug or have an idea?** [Open an issue](https://github.com/SaxxyToo/DubTitlerr/issues/new/choose).
- **Found a security problem?** [Report it privately](https://github.com/SaxxyToo/DubTitlerr/security/advisories/new).
- **Want to contribute?** Start with [CONTRIBUTING.md](CONTRIBUTING.md) and the [plan](docs/PLAN.md). AI agents should also read [AGENTS.md](AGENTS.md).

## Credits and license

DubTitlerr began as a fork of [XenaRathon/DubTitlerr](https://github.com/XenaRathon/DubTitlerr), which created the original pipeline. The two projects are now developed separately and [share work where it fits](https://github.com/SaxxyToo/DubTitlerr/issues/199). This version uses a smaller image, under 1 GB, that sends audio to a speech-to-text server instead of running the model itself.

Licensed under [GPL-3.0](LICENSE).
