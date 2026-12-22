# WhisperX transcription server

Turns dub audio into words for DubTitlerr. It speaks the same `/v1/audio/transcriptions` format as other
Whisper servers, and it is the most accurate one measured for this project
([results](../docs/wiki/Choosing-an-ASR-Model.md)).

**You need** an NVIDIA graphics card with about 3 GB free and the NVIDIA container toolkit. The image is
large because it holds PyTorch.

## Start it

From this folder:

```sh
docker build -t dubtitlerr-whisperx .
docker run -d --name dubtitlerr-whisperx --gpus all --restart unless-stopped \
  -p 8178:8178 -v whisperx-models:/models dubtitlerr-whisperx
```

The first start downloads about 2 GB of models. It is ready when this answers `{"status": "ok"}`:

```sh
curl http://localhost:8178/health
```

Then point DubTitlerr at it: see
[Point transcription at a server](../docs/wiki/How-To-Guides.md#point-transcription-at-a-server).

> [!WARNING]
> The server has no password. Keep port 8178 on your own network.

## Options

Add these after the image name.

| Option | Default | What it does |
| --- | --- | --- |
| `--batch` | `4` | Chunks transcribed at once. `1` saves about 400 MB of graphics memory at almost the same speed. |
| `--model` | `large-v3-turbo` | Any faster-whisper model. Only turbo has been measured from start to finish. |
| `--compute-type` | `int8_float16` | Number format on the card. |

An episode takes about 20 seconds. One request runs at a time; others wait.

## What it adds to WhisperX

- **How sure it is of each word.** DubTitlerr picks the lines to repair from that.
- **Words it cannot time.** WhisperX drops the words of a chunk its timing model fails on. This server keeps
  them and spreads them over the chunk.

`requirements.txt` holds the exact versions the results were measured with.
