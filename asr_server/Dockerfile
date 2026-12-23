# WhisperX transcription server for DubTitlerr (#527). Runs on an NVIDIA GPU or without one; see README.md here.
# Built with help of Claude (Anthropic).
FROM python:3.12-slim@sha256:d348349087e79cfc52b4a3eda389c62ff9cee8f71f01cafb9e0f4e3e7eb70c14
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY --from=ghcr.io/astral-sh/uv:0.11.14@sha256:1025398289b62de8269e70c45b91ffa37c373f38118d7da036fb8bb8efc85d97 /uv /usr/local/bin/uv
COPY requirements.txt requirements-gpu.txt ./
# The list is complete and exact, so nothing is resolved: pip spent over half an hour trying.
RUN uv pip install --system --no-cache --no-deps --require-hashes --index-strategy unsafe-best-match -r requirements.txt -r requirements-gpu.txt
# WhisperX fetches this file at the first request otherwise, which held it up for three minutes, and again after every
# update. Outside /models, because a volume there would hide it.
ENV NLTK_DATA=/usr/local/share/nltk_data
RUN python -c "import nltk, sys; sys.exit(not nltk.download('punkt_tab', download_dir='/usr/local/share/nltk_data'))"
COPY server.py .
# Models are downloaded to /models on the first start (about 2 GB); mount a folder there to keep them.
ENV HF_HOME=/models
VOLUME /models
EXPOSE 8178
HEALTHCHECK --interval=60s --timeout=5s --start-period=300s CMD python -c "import urllib.request as u; u.urlopen('http://127.0.0.1:8178/health', timeout=3)"
ENTRYPOINT ["python", "server.py", "--host", "0.0.0.0", "--cache", "/models"]
