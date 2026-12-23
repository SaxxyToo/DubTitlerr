# syntax=docker/dockerfile:1

# The two DubTitlerr images: the pipeline, the review UI, and WhisperX for speech-to-text.
#
#   docker build -t dubtitlerr .                    # speech-to-text on the processor
#   docker build --target gpu -t dubtitlerr:gpu .   # on an NVIDIA graphics card
#
# The app reaches it as an OpenAI-compatible /audio/transcriptions endpoint, so either image can
# use a server elsewhere instead: set ASR_URL and ASR_MODEL. The speech models are not baked in;
# they are downloaded to the config folder at the first transcription.
#
# Local (in-process) transcription still exists for a source checkout:
#   pip install -e ".[local]"   # adds faster-whisper; then ASR_BACKEND=local
#
# The ENTRYPOINT is the supervisor and ignores arguments; for a one-off command use
#   docker run --rm --entrypoint sh dubtitlerr -c '...'
#
# Base images are pinned by digest, not only by tag: a tag can be repointed at a new
# interpreter between two builds of the same commit, which would ship a Python CI never
# tested. Dependabot's `docker` ecosystem (.github/dependabot.yml) moves these on a
# reviewed PR instead of them moving on their own.
#
# One interpreter everywhere: this base, pyproject's requires-python, CI's test job and
# scripts/check.sh are all 3.13. tests/test_build_versions.py fails if they drift apart.

FROM node:24-alpine@sha256:deb5d6677935319519001805859a80efb24b45a7e9e291f574809f3b938eba6f AS review-ui
WORKDIR /ui
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run check && npm run build

# The runtime dependency set is whatever uv.lock resolves, exported with hashes so pip
# installs exactly those artifacts and nothing else. The old shape hand-typed
# `pysubs2==x jellyfish==y` and carried a test whose only job was noticing when those
# pins drifted from the lockfile; exporting from the lock deletes the second source of
# truth instead of policing it. `--no-emit-project` because the image ships the source
# tree, not an installed wheel; `--frozen` so a build never re-resolves anything.
FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS deps
# The uv image is distroless -- no /bin/sh, so it cannot be a BUILD stage's base and run a
# RUN step. Its binary is copied into the same base the runtime uses instead, which also means
# the lock is exported by the same interpreter that will install it.
COPY --from=ghcr.io/astral-sh/uv:0.11.14@sha256:1025398289b62de8269e70c45b91ffa37c373f38118d7da036fb8bb8efc85d97 /uv /usr/local/bin/uv
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv export --frozen --no-dev --no-emit-project --format requirements-txt --output-file /req.txt

FROM python:3.13-slim@sha256:608ead88b4be5e5f73e861b3fc7cc07076c9565a907051140a252e4d7be36534 AS app

ENV PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    APP_DIR=/app \
    ASR_BACKEND=endpoint

# wamerican: the common-word guard (glossary.py, punctuation.py) reads /usr/share/dict.
# tzdata: MERGE_WINDOW and the schedule window read local time.
# libarchive-tools: bsdtar, for the .rar archives Jimaku entries ship (core/refs/acquire.py).
# tesseract-ocr: reads picture-based (PGS) subtitles (core/picture_subs.py).
# hadolint ignore=DL3008,DL3013
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg mkvtoolnix libarchive-tools tesseract-ocr ca-certificates wamerican tzdata util-linux \
 && rm -rf /var/lib/apt/lists/*

# jellyfish is not optional: glossary.py's phonetic name tier switches itself off when the
# import fails. Both runtime packages arrive from the lock's hash-verified export above.
COPY --from=deps /req.txt /tmp/req.txt
RUN pip install --no-cache-dir --require-hashes -r /tmp/req.txt && rm /tmp/req.txt

EXPOSE 8842
# OCI labels: what a `docker inspect` answers without starting the container. The version is
# passed in, never written into the image -- a literal copy of dubtitlerr/__init__.py's
# __version__ here would survive a bump and label the wrong release. Build it named for the
# release it carries:
#   V=$(python3 -m dubtitlerr --version | cut -d' ' -f2)
#   docker build --build-arg DUBTITLERR_VERSION="$V" \
#     --build-arg VCS_REF=$(git rev-parse --short HEAD) -t "dubtitlerr:$V" .
ARG DUBTITLERR_VERSION=dev
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="dubtitlerr" \
      org.opencontainers.image.version="${DUBTITLERR_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.source="https://github.com/SaxxyToo/DubTitlerr"
HEALTHCHECK --interval=5m --timeout=10s --start-period=10m --retries=3 CMD python3 -c "import os,urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:%s/healthz' % os.environ.get('REVIEW_PORT', '8842'), timeout=5).status==200 else 1)"

WORKDIR /app
ENV PYTHONPATH=/app
# Named one by one: `COPY . /app/` would also bake in whatever else lies in the checkout, a config folder with keys
# included. tools/ is here because the subtitle publishing service and hand repairs run it from the image.
COPY container_run.sh gen_loop.sh merge_pass.sh LICENSE /app/
COPY shell/ /app/shell/
COPY data/ /app/data/
COPY tools/ /app/tools/
COPY dubtitlerr/ /app/dubtitlerr/
COPY --from=review-ui /ui/dist/ /app/web/dist/

# NO `USER` ON PURPOSE. This image runs as root, and that is a requirement, not an oversight:
#   * generate.py chowns every sidecar it writes to MEDIA_UID:MEDIA_GID (default 99:100)
#     inside a bind-mounted media library. chown needs CAP_CHOWN, which a non-root USER does
#     not have; a fixed image user would either fail to set the ownership Plex and the host
#     need, or require the library to be world-writable.
#   * the media and config bind mounts carry host ownership the image cannot know at build
#     time. The operator pins the result with MEDIA_UID/GID, not with a passwd entry.
#   * the review server writes decisions, accounts and its token under the config volume as
#     the same user that owns the sidecars.
# Dropping to USER would trade a working chown for a per-deployment rebuild. A deployment
# whose mounts are already owned by one fixed uid can run the container as that uid itself
# (`docker run --user`); the pipeline honours MEDIA_UID/GID for everything it creates.
#
# The .sh scripts keep the 644 mode git gives them: every one of them is started as
# `sh /app/<script>.sh`, so an exec bit was never load-bearing. This file used to carry a
# `chmod +x /app/*.sh 2>/dev/null || true` layer whose `|| true` would have swallowed the
# very failure the layer existed to prevent.
ENTRYPOINT ["sh", "/app/container_run.sh"]

# --- the two published images: the same app, with speech-to-text built in ---
# `docker build .` makes the one for the processor; `--target gpu` the one for an NVIDIA card. core/builtin_asr.py starts it.
# WhisperX lives in its own environment, so its 130 packages and the app's three never meet.
FROM app AS speech
COPY --from=ghcr.io/astral-sh/uv:0.11.14@sha256:1025398289b62de8269e70c45b91ffa37c373f38118d7da036fb8bb8efc85d97 /uv /usr/local/bin/uv
COPY asr_server/requirements.txt /opt/whisperx/
# The lists are complete and exact, so nothing is resolved.
RUN uv venv /opt/whisperx/venv \
 && VIRTUAL_ENV=/opt/whisperx/venv uv pip install --no-cache --no-deps --require-hashes -r /opt/whisperx/requirements.txt
# WhisperX would download this file at the first transcription, which held it up for three minutes.
ENV NLTK_DATA=/usr/local/share/nltk_data
RUN /opt/whisperx/venv/bin/python -c "import nltk, sys; sys.exit(not nltk.download('punkt_tab', download_dir='$NLTK_DATA'))"

FROM speech AS gpu
COPY asr_server/requirements-gpu.txt /opt/whisperx/
RUN VIRTUAL_ENV=/opt/whisperx/venv uv pip install --no-cache --no-deps --require-hashes --index-strategy unsafe-best-match -r /opt/whisperx/requirements-gpu.txt
COPY asr_server/server.py /opt/whisperx/
RUN echo cuda > /opt/whisperx/device

FROM speech AS cpu
COPY asr_server/requirements-cpu.txt /opt/whisperx/
RUN VIRTUAL_ENV=/opt/whisperx/venv uv pip install --no-cache --no-deps --require-hashes --index-strategy unsafe-best-match -r /opt/whisperx/requirements-cpu.txt
COPY asr_server/server.py /opt/whisperx/
RUN echo cpu > /opt/whisperx/device
