# Choosing an ASR model

ASR is speech recognition: the step that turns the dub audio into words.

## Pick one for your hardware

Use the built-in speech-to-text with one of these models, by setting **Endpoint model** in **Settings > Transcription** to
`whisperx-` and the name, such as `whisperx-small.en`. The [WhisperX server](../../asr_server/README.md) for another
computer runs the same models:

| Your machine | Model | An episode takes about | Memory it needs |
| --- | --- | --- | --- |
| NVIDIA card with 4 GB or more | `large-v3-turbo` | 20 seconds | 3 GB on the card |
| No graphics card | `large-v3-turbo` | 6 minutes | 4 GB of RAM |
| No graphics card and a slow processor | `small.en` | half as long as turbo | 4 GB of RAM |

**Turbo is the choice for almost everyone.** It is about as accurate without a graphics card as with one (5.85% and
6.01% word error on the same six episodes); only the speed changes. The times are for a 24-minute episode on an RTX 5060, and on 8 threads of an i5-14400F. A small
NAS processor will be slower. Turbo and `large-v3` have been measured in finished subtitles, after repair.

**Short on card memory?** Use the separate server with `--batch 1`. Turbo then peaks at 2.5 GB instead of 2.9 GB, at nearly
the same speed and with the same result.

**A bigger card does not need a bigger model.** `large-v3` makes fewer mistakes than turbo before repair, but the finished
subtitles are not measurably better (5.66% against 5.79% word error on 64 episodes, 86.6% against 86.3% of names right). It needs
4.6 GB instead of 2.9 GB, takes about twice as long, and one of its 66 episodes was held back for missing lines.

**An older NVIDIA card** may not support the default number format. Use the separate server with `--compute-type int8`. On the test card it
gave the same accuracy and memory use; it was not tried on an older one.

### How the models compare

All ran in WhisperX with each show's names in the prompt. Lower word error is better; scores are before repair.

**All 65 test episodes, 12 shows:**

| Model | Word error | Missing words | Names right | Peak card memory |
| --- | --- | --- | --- | --- |
| `large-v3` | **5.77%** | 3.20% | **80.0%** | 4.6 GB (batch 2) |
| `large-v3-turbo` | 6.34% | 3.20% | 76.0% | **2.9 GB** |
| `medium.en` | 6.30% | 3.54% | 76.3% | 3.9 GB |
| whisper.cpp with turbo, no names given | 7.18% | 3.73% | 64.5% | |

`large-v3` against turbo: -0.57 points of word error, 95% interval -0.88 to -0.30, better in 51 of 65 episodes. It
misses as many words as turbo, but gets more of the others right.

**After repair, on 64 episodes, that lead is gone:** -0.13 points, 95% interval -0.32 to +0.04. Counted over whole episodes, `large-v3`
is worse (7.46% against 5.99%).

`medium.en` is level with turbo: the difference is -0.05 points, with a 95% interval of -0.40 to +0.32. It needs
about 1 GB more, so there is no reason to pick it.

**Six episodes, six shows**, with speed and memory at batch 4, and the models that were not run on all 65:

| Model | Word error | Names right | Episode on the card | Peak card memory | Episode without a card | Peak RAM |
| --- | --- | --- | --- | --- | --- | --- |
| `large-v3` | 5.08% | 89.7% | 30 s | 5.4 GB | not run | |
| `large-v3-turbo` | 6.01% | 83.6% | 17 s | 2.9 GB | 6 min | 3.8 GB |
| `small.en` | 6.53% | 86.7% | 13 s | 2.4 GB | 3 min | 3.6 GB |
| `distil-large-v3.5` | 7.24% | 40.5% | not run | | 5 min | 3.5 GB |

Six episodes hold only 195 names, so do not rank models by names here. `medium.en` led turbo on these six and did not
on 65. The distil score is from the run without a card.

- **Do not use `distil-large-v3.5`.** It misses fewer words but gets most names wrong.
- **WhisperX runs only Whisper models.** Parakeet, Canary and Qwen are compared [further down](#the-result).

Memory is the most the whole process was seen using. An idle server shows less, and other programs on the card
need room too. The raw results are in [#527](https://github.com/SaxxyToo/DubTitlerr/issues/527).

---

## Background

The rest of this page is understanding-oriented. It is the evidence behind `WHISPER_MODEL` and `COMPUTE_TYPE`'s
defaults (see [Reference](Reference.md#transcription)) — what else was tried, why it lost,
and what would have to change for the answer to be different.

If you want a value looked up, see [Reference](Reference.md). If you want to pick a
quantisation for the _repair_ model rather than the transcription model, see
[How-to guides](How-To-Guides.md#choose-a-quantisation-for-your-card) — a separate decision.

---

## The result

**Whisper wins.** `large-v3` for quality, `large-v3-turbo` for speed. Nothing tested beats
it, on either GPU generation tested. That is the entire content of `WHISPER_MODEL`'s and
`COMPUTE_TYPE`'s defaults — they are not arbitrary, they are the winner of this bakeoff.

| Model                 | Precision |                              GTX 1060 (6 GB, Pascal) | RTX 2070 Super (8 GB, Turing) |
| --------------------- | --------- | ---------------------------------------------------: | ----------------------------: |
| **large-v3**          | int8      |                                           **18.93%** |                    **18.25%** |
| large-v3-turbo        | int8      |                                               20.76% |                        21.71% |
| Qwen3-ASR-1.7B        | fp16      |                                               23.69% |                        23.47% |
| parakeet-tdt-0.6b-v3  | fp16      |                                               28.55% |         crashed every attempt |
| parakeet-tdt_ctc-110m | fp16      |                                               29.04% |         crashed every attempt |
| Qwen3-ASR-0.6B        | fp16      |                                               29.11% |                        29.11% |
| canary-180m-flash     | fp16      |                                               72.72% |                        73.30% |
| canary-1b-v2          | fp16      |                                          OOM at load |  loaded; transcription broken |
| canary-qwen-2.5b      | —         | not tested — disqualified before running (see below) |

Figures are word error rate against a real reference transcript — not agreement between
models, an actual ground-truth script (how that happened is below). Lower is better. The
per-entrant numbers behind this table — VRAM peak, load and wall time, confidence
distributions — are in [ASR bakeoff data](ASR-bakeoff-data.md).

---

## How this was measured

Every candidate that claims to beat Whisper on public leaderboards — NVIDIA NeMo's
Parakeet and Canary family, Alibaba's Qwen3-ASR — lives outside faster-whisper's
CTranslate2 stack, so the project's existing `tools/model_bakeoff.py` (which only speaks
CT2) could not judge them. `tools/asr_bakeoff.py` was built for this: it loads each
candidate stack **strictly sequentially**, with a full VRAM offload proven between loads,
transcribes the same three episodes on the pipeline's own audio path
(`generate.eng_audio_index` / `generate.extract_wav`), and scores every entrant by the
pipeline's own judge (blocklist hits, and no_speech_prob/logprob where a stack provides
them).

The three episodes were chosen for range: a normal 24-minute episode, a second-show
sanity check, and a 142-minute movie with heavy music and mixed calm/action audio, picked
specifically to stress a model across the full range of noise conditions a season
actually contains.

**The reference transcript is real, not assumed.** Most dub audio has no ground truth to
score against, so the default comparison is cross-model agreement — how much two models'
output differs, which tells you they disagree, not which one is right. One of the test
movies turned out to have a subtitle track _mislabelled_ "SDH": rather than sound-only
captions, it was the actual professional English dub script. That made a genuine WER
number possible instead of just an agreement number — the reference is real dialogue,
scored against real transcription, the way WER is supposed to work.

**The precision floors are not equal, and that is stated in every report, not buried.**
Whisper ran int8 — production's own default, chosen because Pascal cannot run efficient
fp16 (see below). Neither NeMo nor Qwen3-ASR has a working int8 inference path: NeMo's
route runs through a separate TensorRT Model Optimizer export pipeline days away from a
same-day bakeoff, and the standard `torch.quantization` route is a documented
compatibility dead end against these architectures. So every non-whisper entrant here ran
at fp16, the best available without a multi-day export project. A whisper-int8 number and
a Qwen-fp16 number are directly comparable on WER — WER measures transcription
correctness, not precision — but their VRAM figures are not: fp16 costs roughly double
what int8 does for a model of the same size, and that gap is baked into every VRAM number
above, not a fair fight between the stacks.

---

## What each finding actually means

### Pascal cannot run Whisper at fp16 at all

`large-v3-turbo` at `--compute-type float16` did not fail slowly on the GTX 1060 — it
failed to load, with a hard `ValueError`: the target device does not support efficient
float16 computation. This is not a preference; Pascal genuinely lacks the tensor-core path
fp16 needs. `COMPUTE_TYPE=int8` is not a quality/speed tradeoff on this hardware. It is
the only mode that runs.

### canary-1b-v2 does not fit 6 GB, and that is a real, hardware-specific ceiling

On the 1060 it failed to load — out of memory, even at fp16, even with nothing else
resident. On the 2070 Super it **loaded cleanly** at a 7.8 GB peak. Same model, same
weights, same precision: the only variable was VRAM. This confirms the earlier OOM was a
genuine capacity line at 6 GB, not something a smaller batch size or a code fix would move
— chasing it further on Pascal would be chasing a wall, not a bug.

### canary-180m-flash needed real fixes before its numbers meant anything

The first pass through canary-180m-flash didn't produce a merely-worse transcript — it
produced repetition-collapse: `itsssssssssssssss`, `It's awesome.` repeated forty times.
Two things were wrong, not one. First, the harness never passed `source_lang`,
`target_lang`, or `pnc` — canary is a multitask model and silently mis-decodes without an
explicit task. Second, its internal chunk size (300 seconds, copied from Parakeet, which
tolerates it) was far too long for canary's fixed-length generation cap — a chunk that
long guarantees the decoder runs out of budget mid-sentence and starts repeating. Dropping
the chunk to 40 seconds and adding the task kwargs turned garbage into the coherent, if
mediocre, 72–73% numbers above. Both fixes are now permanent in `asr_bakeoff.py` — the
lesson generalizes to any future NeMo multitask model tried here.

### Parakeet is real but broken on this specific Turing environment

Both Parakeet variants crashed identically, every single attempt, with a fatal CUDA
"illegal memory access" inside PyTorch's pinned-memory allocator — always on the second
`transcribe()` call, always the same stack trace. This reproduced with and without an
explicit `gc.collect()` around it, which ruled out the first suspect. The common factor is
the torch build this environment resolved: `2.14.0+cu130`, a considerably newer combination
than the `2.6.0+cu124` the 1060's environment landed on, where Parakeet ran without
incident. This reads as a real bug in that specific bleeding-edge torch/CUDA pairing, not
a limitation of Turing hardware — Parakeet's own numbers on the 1060 (28.55%, 29.04%) are
competitive. A from-scratch environment pinned to a known-good torch version is the
follow-up this would need, not more debugging inside the current one.

### Qwen3-ASR needed two real fixes, and still has a real cost

The 0.6B model's first honest run OOM'd on a 6 GB card — its own package chunks
internally up to 20 minutes per pass, and even that is still one non-windowed attention
pass, too large for 6 GB. External pre-chunking at 60 seconds fixed it. Separately, left
unconstrained, the model drifted into hallucinating **Chinese-language lyrics** during a
background song in an English-dub episode — `language="English"` forces text-only English
output and stopped it. Both fixes are permanent in the harness.

Even fixed, Qwen3-ASR-1.7B is real: 23.5–23.7% WER, the closest non-whisper contender
tested, and its 0.6B sibling landed at _the same_ 29.11% on both GPU generations — a
level of cross-hardware consistency that argues these are real model-quality ceilings, not
noise. But it is roughly **7x slower than whisper** on a single file with batch size 1 on
a consumer card — the vendor's published throughput numbers assume large-batch,
server-scale concurrency, a shape this pipeline's one-episode-at-a-time workload never
produces.

### canary-qwen-2.5b looked like the leaderboard winner and was disqualified before it ran

Public benchmarks put `nvidia/canary-qwen-2.5b` ahead of everything else tested here on
English WER. It was never actually run. Word-level timestamps are a hard requirement for
this pipeline — no timing, no subtitle cues — and canary-qwen turned out not to have any.
This was checked directly against NeMo's `SALM` model class source (the model card's own
usage section doesn't mention timestamps either, but the source was the actual proof): the
only public inference method is `generate()`, prompted chat-style
(`"Transcribe the following: <audio>"`), returning plain generated text. No `transcribe()`
method, no alignment output, nothing timestamp-shaped anywhere in the class. A model that
cannot produce timing cannot produce a dubtitle, regardless of its WER — disqualified on
architecture, not on a bad result.

---

## If you transcribe through an endpoint

Everything above is the **local** backend: the model runs inside the container on your own card, and
the choice is `WHISPER_MODEL` plus `COMPUTE_TYPE`. The **endpoint** backend
(`ASR_BACKEND=endpoint`) sends the same audio to an OpenAI-compatible `/audio/transcriptions`
endpoint and never loads a model at all — so the choice of model moves to whoever serves that
endpoint, and `WHISPER_MODEL` / `COMPUTE_TYPE` stop applying.

That changes the tradeoff, because a serving host has different constraints from a container sharing
a card with everything else. The measured comparison, from an RTX 5060 serving `whisper.cpp` through
`llama-swap` on the pipeline's own audio path:

| | `large-v3-turbo` | `large-v3` |
| --- | ---: | ---: |
| WER (mean of four episodes with a real dub reference) | 20.43% | **18.01%** |
| Wall time | **1.00×** | 1.46× |
| `no_speech_prob` alive, max | 0.0005, 1.9e-05 | **0.166, 0.9248** |
| Segments the music guard could act on | **0** | **12** |
| Cards on cue | **91.79%** | 91.57% |
| Median absolute onset error | **136.6 ms** | 145.2 ms |

**Recommendation: stay on `large-v3-turbo` unless you specifically want the confidence guard armed.**
It is ~1.5× faster, its timing is indistinguishable in practice, and its WER penalty is real but
modest (2.4 pp, and on one of four episodes it was *better*). Choose `large-v3` when the extra
accuracy matters more than the time, and accept one caveat honestly: large-v3 also emits the
silence-and-music hallucination family about 1.7× more often — same patterns, all caught by the
existing blocklist filter, but not explained. See
[ASR bakeoff data](ASR-bakeoff-data.md#the-confidence-signal-which-is-the-reason-this-run-happened).

Two endpoint-specific traps worth knowing:

- **`no_speech_prob` only exists on segments.** An endpoint asked for word granularity alone may
  omit segment data entirely, in which case the confidence signal a guard reads is simply absent.
  Ask for both granularities.
- **A serving sidecar is a separate security boundary.** The endpoint receives your audio; keep it
  on a trusted network unless you mean to send a commercial dub script to a third party.

### Hosted endpoints, and a date worth knowing

If you point `ASR_URL` at a hosted provider, what decides whether it works at all is which fields come
back:

| Provider | Word timestamps | `no_speech_prob` | Notes |
| --- | --- | --- | --- |
| OpenAI `whisper-1` | word + segment | **yes**, per segment, with `avg_logprob` and `compression_ratio` | The only hosted shape carrying both signals — and it is being withdrawn. |
| OpenRouter | word + segment | **not normalized** — present or missing depending on which upstream provider serves the request | Fine for speed, not something to build a guard on. |
| Cloudflare Workers AI (`whisper-large-v3-turbo`) | word | thresholds as request knobs, not as output | Turbo's signal is dead in every backend; see below. |
| `gpt-4o-transcribe` / `gpt-transcribe` family | **no** | no | Plain JSON text. Token logprobs on request, but no segment confidences and no timestamp granularity control. |

**`whisper-1` shuts down on 2027-02-26.** OpenAI gave notice on 2026-08-26 for `whisper-1`, the
whole `gpt-4o-transcribe` family, and `/v1/audio/translations`. This lands harder here than it looks,
because **`timestamp_granularities[]` is supported by `whisper-1` alone** — the recommended
replacements return text, not word timings, and the API reference says so plainly. A pipeline that
builds subtitle cues out of word-level timing cannot migrate by changing a model ID.

The practical answer is the reason this fork's endpoint backend exists: point the endpoint at
something you control. `llama-swap` serving `whisper.cpp` returns the same signal set `whisper-1`
did — word timestamps, and a live `no_speech_prob` from `large-v3` — with no shutdown date attached.
The deprecation notice makes the general point for anyone relying on any of the withdrawn
capabilities: check the output formats and metadata you need *before* migrating, because swapping the
model ID does not preserve every one.

---

## Later rounds (December 2026)

The upstream project re-ran the comparison on newer entrants, against real subtitle tracks on
Kaguya and One Piece episodes
([upstream: Choosing an ASR model](https://github.com/XenaRathon/DubTitlerr/blob/main/docs/wiki/Choosing-an-ASR-Model.md#a-second-round-kaguya-december-2026),
[Choosing a model](https://github.com/XenaRathon/DubTitlerr/blob/main/docs/wiki/Choosing-a-Model.md#speech-recognition-asr)). Its results:

- **Everything tied with `large-v3-turbo` or lost.** `large-v3`, Cohere Transcribe 2 and Gemini
  transcribe-1 were within the noise of turbo once pooled across both shows. Cohere's small model
  (nano) was clearly worse.
- **Beam size 1, 3 or 7 made no measurable difference.**
- **Separating the vocals first (Demucs) did not help.**
- **The prompt does not teach Whisper names.** Two very different `initial_prompt`s gave
  word-for-word identical transcripts of three One Pace episodes, with every one of 15 arc names
  appearing the same number of times
  ([upstream result](https://github.com/XenaRathon/DubTitlerr/blob/main/docs/Adversarial%20Reviews/RESULTS-2026-08-26-ab-prompt-comparison.md)).
  This is why a glossary update no longer re-transcribes a show
  ([#402](https://github.com/SaxxyToo/DubTitlerr/issues/402)). Names are fixed after transcription,
  by the glossary and repair.

This project then ran its own comparison on the gold set, scoring raw transcripts against the hidden
dub captions ([#397](https://github.com/SaxxyToo/DubTitlerr/issues/397), 26 episodes, 13 shows):

| Model | Word errors | Names right | Sentence ends F1 | Commas F1 |
| --- | ---: | ---: | ---: | ---: |
| **`whisper-large-v3-turbo`** (local) | **7.82%** | 50.5% | 85.6% | 75.5% |
| GPT Audio Mini, runaway chunks replaced by whisper | 8.89% | 58.7% | 93.0% | 77.1% |
| Gemini 3.5 Flash Lite | 9.97% | 36.8% | 93.1% | 74.6% |

`large-v3` on the same audio (22 episodes) tied with turbo on words, at +0.04 points, and was worse on
sentence ends. The paid models punctuate better but lose words, so local whisper stays.

**A names prompt helps names and hurts words.** On a server that repeats the prompt for every
window, names rose from 54.2% to 62.0% and word errors from 7.54% to 9.09% (24 episodes,
[#450](https://github.com/SaxxyToo/DubTitlerr/issues/450)). With `--max-context 0`, whisper.cpp ignores
the prompt altogether.

**WhisperX uses the names without losing words.** It runs the same large-v3-turbo model, but cuts the audio
at pauses in the speech, starts every chunk fresh with the title and names in front of it, and times the
words with a second model. Finished subtitles after repair, 55 episodes from 11 shows
([#527](https://github.com/SaxxyToo/DubTitlerr/issues/527)):

| | whisper.cpp server | WhisperX with names |
| --- | --- | --- |
| Word error, captioned lines | 6.67% | **5.58%** |
| Word error, whole episode | 7.40% | **5.79%** |
| Names right | 80.9% | **86.1%** |
| Lines starting more than 0.5 s off | 42.7% | **33.4%** |

The word error gain is 0.74 to 1.42 points (95% interval), and no show got more than 0.23 points worse. The
whisper.cpp side was measured before its split words were joined
([#581](https://github.com/SaxxyToo/DubTitlerr/pull/581)). With that included, the gap before repair is
7.25% to 6.18% on 65 episodes. To run it, see [the server](../../asr_server/README.md).

What did not help: whisper.cpp's own voice detection (it cuts real lines), removing the music first,
overlapping chunks, and the quiet-speech audio filter DubTitlerr used to apply. A 32 kbps mp3 upload cost
WhisperX 1.7 points, so audio is now sent as FLAC.

**The names are picked for each episode** (#636). The names, places and terms the episode's Japanese-audio
subtitles say are sent, the most used ones last, and nothing they do not say. Without such subtitles, the
glossary's names are ranked by the wiki's page about the episode, then by how many wiki pages link to them.
The episode's title goes to the show's wiki for that, and the answer is kept. Neither way depends on how much
of the show is in the library.

**It also makes names appear where nobody speaks.** WhisperX writes a name from the prompt over music
or a grunt, and is very unsure of it. A piece that holds only show names, each under 15% sure, is left
out before cards are made (#634): on 60 dubbed episodes that removed 125 name words the captions do not have
and 2 they do.

### Does the engine matter?

Hardly. Four programs can run the same turbo model. Each was scored on its own way of handling a long file, and
again with WhisperX's method: chunks cut at pauses, the show's names in front of each, and WhisperX's word
timing. Raw transcripts of 12 episodes, one per show ([#527](https://github.com/SaxxyToo/DubTitlerr/issues/527)):

| Engine | Word error, its own way | Word error, WhisperX's method | Names right, own way to WhisperX's | Seconds an episode | Peak card memory |
| --- | ---: | ---: | ---: | ---: | ---: |
| **faster-whisper** (what WhisperX uses) | 7.20% | 6.93% | 63% to 77% | **9** | **1.6 GB** |
| whisper.cpp | 8.81% | 6.76% | 60% to 73% | 20 | 2.1 GB |
| openai/whisper | 6.78% | 7.07% | 63% to 78% | 26 | 5.4 GB |
| transformers | 12.06% | 9.21% | 61% to 78% | 21 | 3.7 GB |

- **The first three are level** with WhisperX's method. With 12 episodes, gaps under about 0.7 points mean nothing.
- **The names add 9 to 14 points** of names right on every engine, compared with the same chunks without them.
- **Cutting at pauses** raises sentence ends by 3 to 4 points on every engine.
- **transformers** got stuck repeating itself in the settings used here.

The seconds and memory leave out the word timing step.

The model matters less than how it is fed. On the whisper.cpp server, about 40% of
the remaining word errors are words the transcription never wrote, which no later step can recover.

---

## When this could change

- **A from-scratch Turing (or newer) environment, torch version pinned deliberately rather
  than left to `pip`'s resolver**, to get a real Parakeet number on non-Pascal hardware —
  the crash here looks like a dependency-version bug, not a hardware limit.
- **Qwen3-ASR's inference speed**, if a batching or serving change closes the ~7x gap to
  whisper for single-file workloads — it is already the strongest non-whisper contender on
  quality.
- **A production int8 export for NeMo or Qwen3-ASR**, which would remove the fp16-vs-int8
  asymmetry entirely and let VRAM numbers be compared as directly as the WER numbers
  already are.

Until one of those changes, turbo is not a placeholder default. It is the measured answer.

---

## Where the field stands (November 2026)

None of this changes the default today. It is here so nobody re-derives it.

**Turbo's dead `no_speech_prob` is not a quirk of this pipeline.** It is a documented property of the
model across every backend that has been asked about it: Faster-Whisper users report every turbo
segment at `0.0` ([faster-whisper#1028](https://github.com/SYSTRAN/faster-whisper/issues/1028)),
`whisper.cpp` users report `--no-speech-thold` simply discarding turbo output
([whisper.cpp#2696](https://github.com/ggml-org/whisper.cpp/issues/2696)), and the same behaviour was
raised against OpenAI's own implementation
([openai/whisper#2363](https://github.com/openai/whisper/discussions/2363)). The bakeoff above reached
the conclusion by measurement first; those reports are worth reading because they show the collapse
surviving quantisation, backend and host.

**Distillation carries the failure forward.** A 2026 study of Whisper hallucination found the model
emits words on 61.9% of pure room-tone clips, and that students fitted on a teacher's correct outputs
still inherit its failure modes ([arXiv 2609.32560](https://arxiv.org/abs/2609.32560)). Expect any
distilled variant — turbo included — to keep the collapsed `no_speech_prob` rather than recover it.

**The open-weight field has moved past Whisper, but not in a direction that helps here.** More than
twenty open-weight models now beat `large-v3` on the Open ASR Leaderboard, whose average changed on
2026-11-02 when the two LibriSpeech sets were dropped — so numbers published before that date are not
comparable with numbers after it. The leaders are mostly non-Whisper: NeMo's Parakeet and Canary,
Qwen3-ASR, Granite Speech, and the larger Nemotron Transcribe models. Every one of them fails the same
architectural test this page already applied to `canary-qwen-2.5b` — **word timestamps without
`no_speech_prob`, or sometimes neither.** A better word error rate does not build a card, and a guard
needs a confidence signal to read. That is why the default has not moved.

**Hallucination is a documented Whisper-family property, not an implementation bug.** OpenAI's own
transcription code falls back on temperature when `avg_logprob < -1.0` or the gzip compression ratio
exceeds 2.4, with `no_speech_threshold` 0.6 checked alongside the logprob
([Whisper paper](https://cdn.openai.com/papers/whisper.pdf)) — the same three signals this pipeline's
gate reads, so the gate is not improvised. Work since has put the share of *harmful* hallucinations
around 38–40% of all of them, rising with longer non-vocal pauses
([Careless Whisper, 2024](https://arxiv.org/abs/2402.08021)).
