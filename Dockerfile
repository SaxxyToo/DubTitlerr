# The DubTitlerr image: the pipeline, the review UI, and ASR through an
# OpenAI-compatible /audio/transcriptions endpoint (OpenRouter, llama-swap whisper,
# Nous gateway...).
#
# Transcription is an endpoint call, so none of the ASR stack is baked in: no torch,
# no ctranslate2, no Whisper weights. That keeps the image at a few hundred MB
# instead of ~13 GB, and it is the only image this repository publishes. Set
# ASR_BACKEND=endpoint plus ASR_URL / ASR_MODEL / ASR_KEY_ENV at runtime.
#
# Local (in-process) transcription still exists for a source checkout:
#   pip install -e ".[local]"   # adds faster-whisper; then ASR_BACKEND=local
#
#   docker build -t dubtitlerr .
#
# The ENTRYPOINT is the supervisor and ignores arguments; for a one-off command use
#   docker run --rm --entrypoint sh dubtitlerr -c '...'

FROM node:24-alpine AS review-ui
WORKDIR /ui
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run check && npm run build

FROM python:3.11-slim

ENV PYTHONUNBUFFERED=1 \
    DEBIAN_FRONTEND=noninteractive \
    APP_DIR=/app \
    ASR_BACKEND=endpoint

# wamerican: the common-word guard (glossary.py, punctuation.py) reads /usr/share/dict.
# tzdata: MERGE_WINDOW and the schedule window read local time.
# libarchive-tools: bsdtar, for the .rar archives Jimaku entries ship (core/refs/acquire.py).
# hadolint ignore=DL3008,DL3013
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg mkvtoolnix libarchive-tools ca-certificates wamerican tzdata util-linux \
 && rm -rf /var/lib/apt/lists/*

# jellyfish: glossary.py's phonetic name tier switches itself off when the import fails.
# Pinned to the versions uv.lock resolves for this image's interpreter (python 3.11), because an
# unpinned install makes the image a different artifact from the one the lockfile and the OSV
# dependency review are about. tests/test_dockerfile_pins.py fails if these drift from uv.lock.
RUN pip install --no-cache-dir pysubs2==1.8.1 jellyfish==1.3.0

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
COPY . /app/
COPY --from=review-ui /ui/dist/ /app/web/dist/
RUN chmod +x /app/*.sh 2>/dev/null || true

# NO `USER` ON PURPOSE. This image runs as root, and that is a requirement, not an oversight:
#   * generate.py chowns every sidecar it writes to MEDIA_UID:MEDIA_GID (default 1000:100)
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
ENTRYPOINT ["sh", "/app/container_run.sh"]
