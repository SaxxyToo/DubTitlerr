"""Two rules for requests that carry a key: it never follows a redirect to another host, and an answer has a size limit.

urllib repeats every header, the key included, on whatever host a redirect names.
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 64 * 1024 * 1024


class TooLarge(OSError):
    """The answer is longer than the caller allows."""


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if new.hostname != old.hostname or (old.scheme == "https" and new.scheme != "https"):
            raise urllib.error.HTTPError(req.full_url, code, "refused a redirect to another host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_same_host(req, timeout):
    """``urlopen`` that refuses a redirect to another host, or from https to http, as an HTTPError."""
    return urllib.request.build_opener(_SameHost).open(req, timeout=timeout)


def read_limited(resp, limit: int = MAX_BYTES) -> bytes:
    body = resp.read(limit + 1)
    if len(body) > limit:
        raise TooLarge(f"answer over {limit} bytes")
    return body
