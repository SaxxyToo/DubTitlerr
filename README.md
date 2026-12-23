<div align="center">

<img src="docs/assets/dubtitlerr-icon.png" alt="" width="96">

# DubTitlerr

**English subtitles that match the English dub of your anime.**

[![Latest release](https://img.shields.io/github/v/release/SaxxyToo/DubTitlerr?sort=semver&label=release)](https://github.com/SaxxyToo/DubTitlerr/releases)
[![CI](https://github.com/SaxxyToo/DubTitlerr/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/SaxxyToo/DubTitlerr/actions/workflows/ci.yml)
[![Status: frozen](https://img.shields.io/badge/status-frozen-grey)](#project-status)
[![License: GPL-3.0](https://img.shields.io/github/license/SaxxyToo/DubTitlerr)](LICENSE)

[Quick start](#quick-start) · [Documentation](#documentation) · [Historical roadmap](docs/wiki/Roadmap.md) · [Releases](https://github.com/SaxxyToo/DubTitlerr/releases)

</div>

> [!IMPORTANT]
> **Development of DubTitlerr 0.9.x is frozen.** Its planned successor, [Captionarr](https://github.com/SaxxyToo/Captionarr), will be a separate open-source project with a clean installation. This repository keeps the original releases, experiments and issue history available. [Read the transition notes](#project-status).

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

Close to official dub captions, but not there yet. **About one name in eleven is still wrong.**

| | Now | Goal |
| --- | --- | --- |
| Words wrong, missing or added | 5.3% | 3% or less |
| Names spelled exactly right | 91% | 98% or more |
| Sentence endings (F1 score) | 94% | 95% or more |
| Subtitles that meet layout and timing rules | 99% | 100% |

Measured on version 0.9 against official dub captions, on 60 dubbed episodes from 11 shows ([full results](https://github.com/SaxxyToo/DubTitlerr/issues/610#issuecomment-7979143152)). The captions were taken out of the files first, so DubTitlerr never had them. Expect somewhat less on your own shows: it was tuned on these, and their name lists had been checked by a person. Results also vary by show, from about 2% to 17% wrong words. The [plan](docs/PLAN.md#1-goals-and-scoreboard) has the full method.

## What you need

| | |
| --- | --- |
| **Docker** | On the machine that can reach your library. |
| **Anime with an English dub** | In a folder that holds **only anime**, laid out like `Show Name (Year)/Season 01/… S01E01 …`. |
| **A processor or an NVIDIA graphics card** | Speech-to-text is built in. An episode takes about 6 minutes on a desktop processor or 20 seconds on a graphics card: [pick your image](docs/wiki/Installation.md#pick-your-image). A server elsewhere works too. |
| **A language model** | One you run yourself, such as llama.cpp, or a hosted service with an API key. |

> [!IMPORTANT]
> **Do not point DubTitlerr at a folder that mixes anime with other films or shows.** It treats everything in the folder as anime. Support for mixed movie folders was [proposed](docs/wiki/Roadmap.md#next) for this line.

**Privacy:** if you use a hosted service, the audio or subtitle lines it works on are sent to that company. The built-in speech-to-text keeps the audio at home; run the language model yourself to keep the lines at home too. Names are looked up on public wikis either way.

[Choosing a speech model](docs/wiki/Choosing-an-ASR-Model.md) and [choosing a repair model](docs/wiki/Choosing-a-repair-model.md) compare the options.

## Quick start

Pick your server. Each guide sets up the container and tries it on **one season**, without changing your video files.

| Server | How to install | File owner |
| --- | --- | --- |
| **[Unraid](docs/wiki/Installation.md#unraid)** | Template, filled in for you | `99:100` |
| **[TrueNAS](docs/wiki/Installation.md#truenas)** | Install via YAML | `568:568` |
| **[Synology](docs/wiki/Installation.md#synology)** | Container Manager project | Your `docker` user |
| **[Other Docker hosts](docs/wiki/Installation.md#other-docker-hosts)** | Docker Compose or `docker run` | Your own user |

**On Unraid, in short:**

1. In a terminal on your server, download the template:

   ```sh
   wget -O /boot/config/plugins/dockerMan/templates-user/my-dubtitlerr.xml \
     https://raw.githubusercontent.com/SaxxyToo/DubTitlerr/main/deploy/unraid/dubtitlerr.xml
   ```

2. Go to **Docker > Add Container**, choose the **dubtitlerr** template, check the anime folder, and press **Apply**.
3. Open the **WebUI** and follow [the first run](docs/wiki/Installation.md#first-run). DubTitlerr starts paused, so nothing happens until you press **Start**.

The template and these guides need version 0.9.0 or later.

### Folders

You map two folders, following the [TRaSH Guides](https://trash-guides.info/File-and-Folder-Structure/) layout:

| | On Unraid | Inside the container |
| --- | --- | --- |
| Anime | `/mnt/user/data/media/anime-tv` | `/data/media/anime-tv` |
| Settings | `/mnt/user/appdata/dubtitlerr` | `/config` |

DubTitlerr sees only your anime folder, so it can never touch your other shows or movies. Keep only anime in it.

Your folders can be somewhere else on the server. If you already run DubTitlerr, [keep the paths you have](docs/wiki/Installation.md#updating-from-073-or-earlier): changing them makes it process your library again.

**Updating:** this is beta software, and an update can make DubTitlerr process episodes again. Use a fixed [release](https://github.com/SaxxyToo/DubTitlerr/releases) tag instead of `latest` to choose when you update, and read the release notes first.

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
| Install it on my server | [Install](https://github.com/SaxxyToo/DubTitlerr/wiki/Installation) |
| Follow one show from start to finish | [Your first show](https://github.com/SaxxyToo/DubTitlerr/wiki/Your-First-Show) |
| Solve one problem | [How-to guides](https://github.com/SaxxyToo/DubTitlerr/wiki/How-To-Guides) |
| Look up a setting or file | [Reference](https://github.com/SaxxyToo/DubTitlerr/wiki/Reference) |
| Connect Sonarr, Radarr or Scryer | [Connect them](https://github.com/SaxxyToo/DubTitlerr/wiki/How-To-Guides#connect-sonarr-radarr-and-scryer) |
| Control it from a script or AI agent | [Drive DubTitlerr from an agent](https://github.com/SaxxyToo/DubTitlerr/wiki/How-To-Guides#drive-dubtitlerr-from-an-agent) |
| Read the historical plan | [Roadmap](https://github.com/SaxxyToo/DubTitlerr/wiki/Roadmap) |
| Browse everything | [Documentation home](https://github.com/SaxxyToo/DubTitlerr/wiki) |

The wiki is published from [`docs/wiki/`](docs/wiki) in this repository, so the two read the same files.

## Project status

The 0.9.x beta remains available for reference. Its [plan](docs/PLAN.md) and [roadmap](docs/wiki/Roadmap.md) record the work up to the freeze. Open issues and pull requests preserve the evidence behind that work. No additional 0.9.x releases are planned.

[Captionarr](https://github.com/SaxxyToo/Captionarr) will build on lessons from [the rebuild proposal](https://github.com/SaxxyToo/DubTitlerr/issues/664), with independent development and a separate installation. Keep your existing configuration and media intact. There is no automatic migration or required action for existing installations.

The owner plans to archive this repository after the successor reaches its first stable release. That is a separate maintainer action.

- [Report a security concern privately](https://github.com/SaxxyToo/DubTitlerr/security/advisories/new).
- [Read the maintenance instructions](AGENTS.md).

## Credits and license

DubTitlerr began as a fork of [XenaRathon/DubTitlerr](https://github.com/XenaRathon/DubTitlerr), which created the original pipeline. The two projects are now developed separately and [share work where it fits](https://github.com/SaxxyToo/DubTitlerr/issues/199).

Licensed under [GPL-3.0](LICENSE).
