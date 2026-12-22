#!/usr/bin/env python3
"""Trigger a targeted Plex library folder refresh so a newly-written sidecar/track
is picked up. Env: PLEX_URL, PLEX_TOKEN, PLEX_SECTION (default 7), PLEX_PATH
(the Plex-side folder path to rescan).  Built with help of Claude (Anthropic).

A thin CLI around ``refresh()`` so the request can be tested without running a script: the
merge loop calls it as ``python3 -m dubtitlerr.pipeline.plex_refresh watch``.
"""

import os
import sys
import urllib.parse
import urllib.request

from dubtitlerr.core import safe_http

TIMEOUT = 20.0


def refresh(environ=None, opener=None, label=None):
    """Ask Plex to rescan one folder. Returns the line the CLI prints.

    The token travels in the ``X-Plex-Token`` header, never in the query string: a URL that
    carries a credential is written to every access log on the way (Plex's own, a reverse
    proxy's, a packet capture), and Plex accepts either form. Only the folder path, which is
    not a secret, stays in the query.
    """
    environ = os.environ if environ is None else environ
    base = (environ.get("PLEX_URL") or "").rstrip("/")
    if not base:
        raise SystemExit("PLEX_URL not set")
    tok = environ.get("PLEX_TOKEN") or ""
    if not tok:
        raise SystemExit("PLEX_TOKEN not set")
    sec = environ.get("PLEX_SECTION") or "7"
    path = environ.get("PLEX_PATH") or ""
    query = "?path=" + urllib.parse.quote(path) if path else ""
    request = urllib.request.Request(f"{base}/library/sections/{sec}/refresh{query}", headers={"X-Plex-Token": tok})
    opener = safe_http.open_same_host if opener is None else opener
    try:
        with opener(request, timeout=TIMEOUT) as answer:
            answer.read(1024)  # only that it answered matters
    except Exception as e:  # noqa: BLE001 -- a refresh is best-effort: the merge pass must never fail on it
        # Only the exception's class: a URLError's text can quote the request it failed on.
        return f"plex refresh fail: {type(e).__name__}"
    return f"plex refreshed: {label or sec}"


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    print(refresh(label=argv[0] if argv else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
