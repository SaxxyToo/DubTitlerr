"""generate.py's settings: every knob, path and fixed literal the stage reads.

These were 40-odd assignments scattered through a 2,400-line module, which made the stage's
configuration impossible to review in one place and made splitting the module hazardous: a
constant read on both sides of a proposed seam is a seam split waiting to happen.

Read at import, as they always were. Environment overrides behave exactly as before -- this file
changes where the values are written down, not when or how they are read.
"""

import os
import re

from dubtitlerr.core import names
from dubtitlerr.glossary import glossary

# V2 C1: where per-show run summaries (<show>.lastrun.json) live -- same GLOSSARY_DIR
# convention as mine_glossary.py/repair.py, not the per-run GLOSSARY_FILE.
GLOSS_DIR = os.environ.get("GLOSSARY_DIR", "/config/glossaries")


# V2 A9 resolved, and the answer is per-GPU rather than global -- so this is a fallback,
# not really "the" model. WHISPER_MODEL as a container ENV (or a Settings row) wins over
# this default, and no image bakes a model any more: the value here only decides what a
# source checkout loads for the local backend.
#
# large-v3-turbo is the fallback because it fits EVERY card this runs on at the default
# beam_size=7, and because it is what the last baked image was built with -- the default
# names the artifact that used to ship. large-v3 does not
# fit the 3500g node's 4GB 1050ti: benched on a real episode it OOM'd at beam 7 and only
# fit forced down to greedy, where it came out WORSE (flagged=76, over_cps=111) than turbo
# at the full beam (flagged=35, over_cps=98, peak 1405 MiB). It still fits the 6GB 1060 at
# beam 7. Turbo is safe to default to because its known
# quality regression is on *translation*, and REQUIRE_ENG=1 means this pipeline only ever
# transcribes English audio to English text -- it never translates.
#
# NOT a TRANSCRIBE_VERSION bump. common.py names the whisper model as decoder-affecting and
# says nothing detects it mechanically -- but the library's 576 v4 stamps were produced by
# THIS decoder (the image has been turbo-built since the swap), so they are transcribe-fresh
# already. Bumping would burn ~2 GPU-days to record a bookkeeping change, which is the exact
# trade common.py's 4/7 adoption note declines. A downstream install that built with the old
# large-v3 default and then rebuilds DOES change decoder without a bump; the drift test in
# tests/test_dockerfile_copy.py cannot see that, and it is recorded here as the known gap.
MODEL = os.environ.get("WHISPER_MODEL", "large-v3-turbo")


COMPUTE = os.environ.get("COMPUTE_TYPE", "int8")


# cuda is the local backend's default device; cpu and auto exist so a card-less box can run
# the same code (settings: ASR_DEVICE). Inert when ASR_BACKEND=endpoint.
ASR_DEVICE = os.environ.get("ASR_DEVICE", "cuda")


MODEL_DIR = os.environ.get("MODEL_DIR", "/subgen/models")


# --- ASR backend -------------------------------------------------------------------
# "local"    : faster-whisper in-process. An optional dependency, installed from a
#              source checkout (`pip install -e ".[local]"`); no image bakes it.
# "endpoint" : an OpenAI-compatible /audio/transcriptions endpoint (OpenRouter, a
#              llama-swap whisper, the Nous gateway ...). No model, no torch, no GPU --
#              this is the backend the published image runs.
ASR_BACKEND = os.environ.get("ASR_BACKEND", "local").strip().lower()


ASR_URL = os.environ.get("ASR_URL", "http://host.docker.internal:11434/v1/audio/transcriptions").strip()


ASR_MODEL = os.environ.get("ASR_MODEL", "whisper-large-v3-turbo").strip()


ASR_KEY_ENV = os.environ.get("ASR_KEY_ENV", "").strip()


# #466 names pass: a second, keyless endpoint that keeps a names prompt (whisper.cpp with
# --max-context 64 --carry-initial-prompt). Empty = off. Only name spellings are taken from it.
ASR_NAMES_URL = os.environ.get("ASR_NAMES_URL", "").strip()


ASR_NAMES_MODEL = os.environ.get("ASR_NAMES_MODEL", "").strip()


ASR_TIMEOUT = int(os.environ.get("ASR_TIMEOUT", "900"))


ENDPOINT_MAX_ATTEMPTS = int(os.environ.get("ENDPOINT_MAX_ATTEMPTS", "3"))


FAIL_KIND = "fail"


CRASH_KIND = "crash"


NO_SPEECH_KIND = "no-speech"


ASR_REFERER = os.environ.get("ASR_REFERER", "https://github.com/SaxxyToo/dubtitlerr").strip()


# V2 A8: optional pre-transcription audio cleanup (default highpass + dynamic-range
# compand, tuned for noisy/quiet anime dub tracks). Empty string ("") disables it
# entirely (the old, pre-A8 ffmpeg command) -- set WHISPER_AUDIO_FILTER="" to opt out.
AUDIO_FILTER = os.environ.get(
    "WHISPER_AUDIO_FILTER", "highpass=f=80,compand=attacks=0.001:decays=0.2:points=-80/-80|-30/-15|0/-3|20/-3"
)

# Surround dub tracks keep dialogue on the front-centre channel. A plain mono downmix averages it
# with music and effects; transcribing the centre channel alone removed 378 of 4,010 word errors
# on 22 gold episodes (#290: 10 of the 11 surround episodes better, 1 worse; stereo unchanged).
# The audio filter still runs after it. "0" restores the plain downmix.
DIALOGUE_CENTER = os.environ.get("WHISPER_DIALOGUE_CENTER", "1").strip().lower() not in ("0", "false", "no", "off")


# ffmpeg/ffprobe wall-clock limits. Both were literals until a full decode timed out
# on a slow NFS mount with no way to raise the ceiling short of editing this file. The
# probe budget is the tighter of the two and reads the SAME remote file the decode does,
# so it is overridable for the same reason.
FFMPEG_TIMEOUT = int(os.environ.get("FFMPEG_TIMEOUT", "1800"))


FFPROBE_TIMEOUT = int(os.environ.get("FFPROBE_TIMEOUT", "60"))


AUDIO_START_THRESHOLD = 0.05  # ignore codec pre-skip and sub-frame timestamp noise


UID = int(os.environ.get("MEDIA_UID", "1000"))


GID = int(os.environ.get("MEDIA_GID", "100"))


SUFFIX = names.WORK_SRT  # the working srt; the delivered name is only written at publish (#429)


INITIAL_PROMPT = ""


QC_SUFFIX = ".dubtitles.qc.json"


CONF_SUFFIX = ".dubtitles.conf.json"


STALE_SUFFIX = ".stale"  # parked DELIVERABLE copies, not deleted -- see park_stale_sidecars


# The transcript/diagnostics cluster used to be sidecars. It is now store rows (P39):
#   conf  -- per-cue confidences repair.py reads
#   qc    -- quality counters
#   words -- the decoder's word list a text-tier replay reads
# Parking any of them is artifact_store.park(); nothing is renamed beside the media.
STORE_SIDECAR_KINDS = ("conf", "qc", "words", "caption-words", "text-source", "asr-conf")


# What still lives beside the media and is parked with a .stale rename: the WORKING
# subtitles (#429). The delivered house-named file is not here: it stays visible until
# publish replaces it, so a rebuild never leaves an episode without a dubtitle. Only an
# explicit forced redo (force_park_sidecars) moves the delivered file aside.
FILE_SIDECAR_SUFFIXES = names.WORK_SUFFIXES

# The sourced dubtitle lane's names beside the media. They are somebody else's files:
# never in FILE_SIDECAR_SUFFIXES, never parked/renamed, never selected as our delivery
# target, and never allowed to make an episode count as generated/done (SKIP_IF_SRT).
SOURCED_SUFFIXES = (".dub.en.ass", ".dub.en.srt")
if set(FILE_SIDECAR_SUFFIXES) & set(SOURCED_SUFFIXES):  # a real check: `python -O` strips asserts (#361)
    raise RuntimeError("a sidecar suffix collides with the sourced .dub.en names")


MAX_CASCADE_EVENTS = 25  # per episode: the worst displacements, not one per moved card


CHUNK_TARGET = 600.0  # seconds of audio per request when the file is long


CHUNK_SLACK = 90.0  # how far from a target a silence may sit and still be preferred


CHUNK_MIN = 30.0  # never emit a piece shorter than this


SCENE_THRESHOLD = 0.30


CUTS_VERSION = 1


ENDPOINT_RETRIES = 2  # extra tries after a 429, a 5xx or a dropped connection (the glossary stages' policy)


# Plex "local extras" subfolders + creditless/scene clips — never real episodes, often
# mismatched junk from the scraper, and a frequent source of malformed-clip crashes. The
# --root walk prunes these so a library run only ever transcribes actual episodes.
SKIP_FILE_RE = re.compile(r"\bNCED\b|\bNCOP\b|\bNCBD\b|-\s*scene\b|creditless", re.I)


# whisper.cpp's control tokens, if a server is built to emit them ("[_BEG_]", "[_TT_150]").
_SPECIAL_TOKEN = re.compile(r"^\s*(?:\[_[A-Z]+_?\d*\]|<\|[^|]*\|>)\s*$")


# The glossary this run loaded, and NOT a constant: load_glossary() replaces it
# (generate_config.GLOSS = ...) and every reader -- the prompt, the name correction, the
# artifact writer's version stamp -- reads this one name.
GLOSS = glossary.load("")
