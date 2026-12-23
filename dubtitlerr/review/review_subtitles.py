"""Subtitle sources for one episode: what the release and Bazarr have, and what the pipeline uses (#479).

Read-only. Two lists:

* **Embedded tracks**, classified the way repair classifies them (``reftracks.classify``). A
  track is *used* exactly when ``reftracks.references`` would return it: release-native dialogue
  that is not dub-like, or, on an English-original show, its English captions too.
* **Bazarr**, only when ``BAZARR_URL`` and ``BAZARR_API_KEY`` are set: the subtitles Bazarr lists
  for the episode, and the languages it still reports missing. The pipeline reads embedded
  tracks only, so an external file is never used.

No subtitle text is returned, and neither the Bazarr address nor its key appears in a response.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from dubtitlerr.core import safe_http

TIMEOUT = 10  # seconds per Bazarr request; the panel is opened by a person who is waiting

USED = "used"
NOT_USED = "not used"
SIGNS = "signs"

WHY_REFERENCE = "repair reference"
WHY_ENGLISH_ORIGINAL = "repair reference (English-original show: its English captions are allowed)"
WHY_DUB = "dub captions: read for names and speakers only, never for the words (#479, #630)"
WHY_OURS = "our own dubtitle track"
WHY_SIGNS = "signs and songs: the signs merge may carry it"
WHY_UNREAD = "pictures, not text: read when the episode is next repaired"
WHY_EXTERNAL = "external file: the pipeline reads embedded tracks only"
WHY_EXTERNAL_DUB = "external dub captions: never read (#479)"

_DUB_FILE = re.compile(r"\.dub\.|\bsdh\b|\bcc\b", re.I)


class Unreachable(Exception):
    pass


def _sample_text(stem: str) -> str | None:
    """The transcript's words, so classification can measure overlap like repair does."""
    from dubtitlerr.core import artifact_store

    try:
        doc = artifact_store.get_json(stem, "words")
    except Exception:  # noqa: BLE001 - an unreadable record only means no overlap measurement
        return None
    words = doc.get("words") if isinstance(doc, dict) else None
    if not isinstance(words, list):
        return None
    return " ".join(w.get("text", "") for w in words if isinstance(w, dict)) or None


def embedded(video: str, stem: str) -> list[dict]:
    """One row per embedded text subtitle track, with whether repair uses it and why."""
    from dubtitlerr.core import picture_subs, reftracks
    from dubtitlerr.pipeline.repair_reference import captions_allowed

    english_original = captions_allowed(video)
    rows = []
    for t in reftracks.classify(video, sample_text=_sample_text(stem), read_pictures=False):
        if t.provenance == reftracks.PROVENANCE_OURS:
            status, why = NOT_USED, WHY_OURS
        elif t.role == reftracks.ROLE_SIGNS:
            status, why = SIGNS, WHY_SIGNS
        elif t.dub_like and not english_original:
            status, why = NOT_USED, WHY_DUB
        elif t.dub_like:
            status, why = USED, WHY_ENGLISH_ORIGINAL
        elif t.codec == picture_subs.CODEC and not t.events:
            status, why = NOT_USED, WHY_UNREAD
        else:
            status, why = USED, WHY_REFERENCE
        rows.append(
            {
                "index": t.index,
                "title": t.title,
                "language": t.lang,
                "codec": t.codec,
                "role": t.role,
                "overlap": None if t.role_overlap is None else round(t.role_overlap, 2),
                "lines": len(t.events),
                "status": status,
                "why": why,
            }
        )
    return rows


def _basename(path) -> str:
    return re.split(r"[\\/]", str(path or "").rstrip("/\\"))[-1]


def _show_dir_name(video: str) -> str:
    """The show folder: the video's parent, or its grandparent when the parent is a season folder."""
    parent = os.path.dirname(video)
    if re.fullmatch(r"(?i)season\s*\d+|specials|s\d+", os.path.basename(parent)):
        parent = os.path.dirname(parent)
    return os.path.basename(parent)


def _get(base: str, key: str, path: str, query: dict | None = None) -> dict:
    url = base + path + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
    req = urllib.request.Request(url, headers={"X-API-KEY": key, "Accept": "application/json"})
    try:
        with safe_http.open_same_host(req, TIMEOUT) as r:
            doc = json.loads(safe_http.read_limited(r))
    except urllib.error.HTTPError as e:
        raise Unreachable(f"Bazarr answered HTTP {e.code}") from e
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise Unreachable(f"Bazarr unreachable ({type(e).__name__})") from e
    if not isinstance(doc, dict):
        raise Unreachable("Bazarr answered with an unexpected shape")
    return doc


def bazarr(video: str, environ=None) -> dict:
    """What Bazarr lists for this episode. ``configured`` False when no Bazarr is set up."""
    env = os.environ if environ is None else environ
    base = (env.get("BAZARR_URL") or "").rstrip("/")
    key = env.get("BAZARR_API_KEY") or ""
    if not (base and key):
        return {"configured": False}
    try:
        show = _show_dir_name(video)
        series = [s for s in _get(base, key, "/api/series").get("data") or [] if isinstance(s, dict)]
        match = next((s for s in series if _basename(s.get("path")) == show), None)
        if match is None:
            return {"configured": True, "found": False, "why": "no Bazarr series has this show's folder"}
        eps = _get(base, key, "/api/episodes", {"seriesid[]": match.get("sonarrSeriesId")}).get("data") or []
        name = os.path.basename(video)
        ep = next((e for e in eps if isinstance(e, dict) and _basename(e.get("path")) == name), None)
        if ep is None:
            return {"configured": True, "found": False, "why": "Bazarr lists the show but not this file"}
    except Unreachable as e:
        return {"configured": True, "error": str(e)}
    subtitles = []
    for s in ep.get("subtitles") or []:
        if not isinstance(s, dict):
            continue
        file = _basename(s.get("path")) if s.get("path") else None
        hi = bool(s.get("hi"))
        if file is None:
            status, why = None, "embedded: see the tracks above"
        elif hi or _DUB_FILE.search(file):
            status, why = NOT_USED, WHY_EXTERNAL_DUB
        else:
            status, why = NOT_USED, WHY_EXTERNAL
        subtitles.append(
            {
                "language": s.get("name") or s.get("code2") or "",
                "code": s.get("code2") or "",
                "forced": bool(s.get("forced")),
                "hi": hi,
                "file": file,
                "status": status,
                "why": why,
            }
        )
    missing = [m.get("name") or m.get("code2") or "" for m in ep.get("missing_subtitles") or [] if isinstance(m, dict)]
    return {"configured": True, "found": True, "subtitles": subtitles, "missing": missing}


def sources(stem: str, video: str | None, environ=None) -> dict:
    """The panel's payload for one known episode stem."""
    if not video:
        return {"stem": stem, "error": "no video found for this episode"}
    try:
        tracks = embedded(video, stem)
        tracks_error = None
    except Exception as e:  # noqa: BLE001 - a probe failure must not hide the Bazarr half
        tracks, tracks_error = [], f"could not read the video's tracks ({type(e).__name__})"
    return {
        "stem": stem,
        "embedded": tracks,
        "embedded_error": tracks_error,
        "bazarr": bazarr(video, environ),
    }
