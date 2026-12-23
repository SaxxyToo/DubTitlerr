# WhisperX transcription server

> **You probably do not need this.** DubTitlerr has the same speech-to-text built in. Run it separately when the
> graphics card is in another computer than DubTitlerr.

Turns dub audio into words for DubTitlerr. It speaks the same `/v1/audio/transcriptions` format as other
Whisper servers, and it is the most accurate one measured for this project
([results](../docs/wiki/Choosing-an-ASR-Model.md)).

**You need** either an NVIDIA graphics card with about 3 GB free and the NVIDIA container toolkit, or about 4 GB of
free RAM and more patience. [Which model for which machine](../docs/wiki/Choosing-an-ASR-Model.md#pick-one-for-your-hardware).
The image is large because it holds PyTorch.

## Start it

From this folder:

```sh
docker build -t dubtitlerr-whisperx .
docker run -d --name dubtitlerr-whisperx --gpus all --restart unless-stopped \
  -p 8178:8178 -v whisperx-models:/models dubtitlerr-whisperx
```

The first start downloads about 2 GB of models, and the first episode another 0.4 GB. It is ready when this answers
with `"status": "ok"`:

```sh
curl http://localhost:8178/health
```

### Without a graphics card

Leave out `--gpus all` and add two options at the end:

```sh
docker run -d --name dubtitlerr-whisperx --restart unless-stopped \
  -p 8178:8178 -v whisperx-models:/models dubtitlerr-whisperx --device cpu --compute-type int8
```

An episode then takes about 6 minutes on a current desktop processor instead of 20 seconds. For a slow processor,
add `--model small.en`: about half the time, with somewhat more word errors. DubTitlerr waits up to 15 minutes for
each ten-minute piece of audio; raise `ASR_TIMEOUT` if yours needs longer.

### Connect DubTitlerr

Point DubTitlerr at it: see
[Choose where speech-to-text runs](../docs/wiki/How-To-Guides.md#choose-where-speech-to-text-runs).

> [!WARNING]
> The server has no password. Keep port 8178 on your own network.

## Options

Add these after the image name.

| Option | Default | What it does |
| --- | --- | --- |
| `--batch` | `4` | Chunks transcribed at once. `1` saves about 400 MB of graphics memory at almost the same speed. |
| `--model` | `large-v3-turbo` | Any faster-whisper model. A bigger one did not give better finished subtitles. |
| `--compute-type` | `int8_float16` | Number format. Use `int8` without a graphics card, or if an older card refuses the default. |
| `--device` | `cuda` | `cpu` runs without a graphics card. |

An episode takes about 20 seconds on a graphics card. One request runs at a time; others wait.

## Privacy

Audio stays on this machine. The server goes online only to download its models: at the first start, with the first episode, and after you change
the model. Usage reporting in the libraries it is built on is switched off.

## What it adds to WhisperX

- **How sure it is of each word.** DubTitlerr picks the lines to repair from that.
- **Words it cannot time.** WhisperX drops the words of a chunk its timing model fails on. This server keeps
  them and spreads them over the chunk.
- **A second try when it gets stuck.** The model sometimes repeats one phrase over and over, and the speech under it is
  lost. This server then listens to that chunk again without the names, and in shorter parts if that does not help.
- **Who speaks when.** `/v1/audio/speakers` takes a whole episode and returns its voices as numbers with their times.
  DubTitlerr uses it to give two people in one subtitle a dash each. It runs NVIDIA's
  [Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization) (OpenMDW 1.1 license): about 5 seconds
  an episode on an RTX 5060, 40 seconds on a desktop processor.

The three `requirements` files hold the exact versions, with checksums. DubTitlerr's own images install the same ones.
