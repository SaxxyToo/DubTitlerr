# DubTitlerr

**Dubtitles for anime: subtitles that say what the English dub actually says.**

Most anime already ships an English subtitle track, but it is a translation of the _Japanese_
audio — different wording, sometimes different meaning. Watching a dub with it on gives you
two scripts at once. DubTitlerr transcribes the dub audio itself, corrects the proper nouns,
and publishes the result as a subtitle your player picks up.

It runs as one container, per episode, incrementally.

> **This is a beta.** It is validated end to end on One Pace, Sword Art Online and Digimon. Other shows
> work and are also where the bugs are found. Version stamps may be invalidated without
> notice: pin your image tag.
> If you have pulled a newer image but are not ready to re-transcribe, stop the container until you are.

---

## Start here

| I want to…                                  | Go to                                                                                     |
| ------------------------------------------- | ----------------------------------------------------------------------------------------- |
| Install it on Unraid, TrueNAS, Synology or Docker | **[Install](Installation.md)**                                                |
| Get it running on one show, start to finish | **[Your first show](Your-First-Show.md)**                                                 |
| Solve one specific problem                  | **[How-to guides](How-To-Guides.md)**                                                     |
| Look up a variable, a filename, a schema    | **[Reference](Reference.md)**                                                             |
| Understand why it behaves the way it does   | **[Why it works this way](Why-It-Works-This-Way.md)**                                     |
| Pick a transcription model for your GPU     | **[Choosing an ASR model](Choosing-an-ASR-Model.md)**                                     |
| Pick the model that repairs the lines       | **[Choosing a repair model](Choosing-a-repair-model.md)**                                 |
| See the numbers behind the model choice     | **[ASR bakeoff data](ASR-bakeoff-data.md)**                                                |
| Read a design decision before reversing it  | **[Design decisions](Design-decisions.md)**                                                |
| Point an AI agent at the project            | **[Agent notes](https://github.com/SaxxyToo/DubTitlerr/blob/main/AGENTS.md)**              |

---

## What it does, per episode

1. **Transcribe** the English dub audio with Whisper, then reflow it into readable cards —
   sentence-split, at most two lines, timed to the spoken onset.
2. **Correct names** against a per-show glossary that is mined from your own files and
   checked against the show's wiki.
3. **Repair** the low-confidence and name-suspect lines with a small language model, local or a hosted API,
   anchored on the existing subtitle track where you have one.
4. **Gate** the result — drop hallucinated music and silence lines, collapse runaway
   repetition, and flag what it is unsure about for you to read.
5. **Add** the release's song lyrics and translated on-screen text at the top, as plain text.
   `SIGNS_MERGE=1` merges the original typeset signs instead.
6. **Check and publish.** A subtitle that fails the final check is held, and the previous one
   stays. A passing one is saved beside the video, or muxed into it.

The last step is a choice. By default the subtitle is saved beside the video as
`<episode><SIDECAR_SUFFIX>.ass`, or `.srt` when there is only dialogue (default `.eng.dubtitles`), and
the video is never opened for writing, so it is safe for seeded or hardlinked files. `OUTPUT_MODE=mux`
embeds it in the video file as a track instead.

Then it stops and waits for you. The lines it was unsure about are queued at
**http://localhost:8842**, and a verdict you give there applies to that line everywhere in
the show.

---

## What it does not do

- It does not translate. It transcribes English audio.
- It does not proofread. The review queue holds the lines the pipeline **doubted** — the ones
  it was confident about were never shown to anyone, and some are wrong.
- It does not re-mux an episode because you saved a verdict. That is a separate button, on
  purpose.

---

## Requirements

- **Transcription** goes to an OpenAI-compatible `/audio/transcriptions` endpoint (llama-swap,
  OpenRouter, a Nous gateway): no GPU, no model, no torch. In-process Whisper for an NVIDIA card —
  6 GB works, see [choosing a quantisation](How-To-Guides.md#choose-a-quantisation-for-your-card) —
  is available from a source checkout only; no image ships it.
- **Docker.** The NVIDIA container runtime is not needed for the shipped image.
- An OpenAI-compatible endpoint for repair: a small GGUF model you serve yourself, or a hosted
  API with a key (see [Repair with a hosted model](How-To-Guides.md#repair-with-a-hosted-model)).
- A library with English dub audio, laid out as `Show Name (Year)/Season 01/…S01E01…`.

**Image:** one artifact built from this repository's `Dockerfile` — the pipeline, the review UI and
ASR at an endpoint, under 1 GB. There is no separate "fork overlay" image.

---

## Roadmap

The [plan](../PLAN.md) sets the current direction, scoreboard and work order. The
**[Roadmap](Roadmap.md)** shows the same direction in plain language: now, next and later.

**This repository's `glossaries/` directory is a snapshot**, used by the tests and by the examples in
these docs. The pipeline reads whatever is mounted at `GLOSSARY_DIR` and never the copy in its own
source tree. Shared glossaries to install live in
[XenaRathon/DubTitlerr-glossaries](https://github.com/XenaRathon/DubTitlerr-glossaries): `git clone`
it into your `GLOSSARY_DIR`, and `git pull` to update.
