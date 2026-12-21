"""Where our subtitle lives while it is built, and where viewers find it (#429).

Players and Plex index every ``.srt``/``.ass`` beside a video. The pipeline used to build
its subtitle at the delivered name itself, so a raw transcript was visible from the moment
it was written, a version rebuild moved the delivered file aside before a replacement
existed, and a review verdict deleted the delivered ``.ass``. The working copy now carries
a ``.work`` extension no player reads; the delivered ``<stem>.eng.dubtitles.<ext>`` changes
only at publish, by one atomic swap (``mux.finalize_sidecar``).

Dependency-free on purpose: ``publish_gate`` and ``gate_fix`` import this without pulling in
``common``.
"""

from __future__ import annotations

import hashlib
import os

# The house name every delivered sidecar uses unless SIDECAR_SUFFIX says otherwise. Nothing
# but this pipeline writes it (sourced dubtitles use ``.dub.en``).
HOUSE_SUFFIX = ".eng.dubtitles"
HOUSE_SRT = HOUSE_SUFFIX + ".srt"
HOUSE_ASS = HOUSE_SUFFIX + ".ass"
HOUSE_SUFFIXES = (HOUSE_ASS, HOUSE_SRT)

WORK_EXT = ".work"
WORK_SRT = HOUSE_SRT + WORK_EXT
WORK_ASS = HOUSE_ASS + WORK_EXT
WORK_SUFFIXES = (WORK_ASS, WORK_SRT)  # mux's preference order: the signs-merged .ass first


def subtitle_ext(path: str) -> str:
    """``.ass`` or ``.srt`` for a working or delivered subtitle path (the ``.work`` tail ignored)."""
    p = str(path).lower()
    if p.endswith(WORK_EXT):
        p = p[: -len(WORK_EXT)]
    return os.path.splitext(p)[1]


def is_ass(path: str) -> bool:
    return subtitle_ext(path) == ".ass"


def work_files(stem: str) -> list[str]:
    """This episode's working subtitle files that exist, ``.ass`` first."""
    return [stem + s for s in WORK_SUFFIXES if os.path.exists(stem + s)]


def stem_of(path: str) -> str | None:
    """The episode stem of a working or house-named subtitle path, else None."""
    for s in WORK_SUFFIXES + HOUSE_SUFFIXES:
        if path.endswith(s):
            return path[: -len(s)]
    return None


def subtitle_revision(path: str, data: bytes) -> str:
    """Bind gate approval to both the subtitle format and the exact input bytes."""
    fmt = "ass" if is_ass(path) else "srt"
    return fmt + "-" + hashlib.sha256(data).hexdigest()
