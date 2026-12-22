"""Two rules for requests that carry a key: it never follows a redirect to another server, and an answer has a size limit.

urllib repeats every header, the key included, on whatever server a redirect names. Another port is another server:
one machine often runs many.
"""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

MAX_BYTES = 64 * 1024 * 1024


class TooLarge(OSError):
    """The answer is longer than the caller allows."""


def _port(url) -> int | None:
    return url.port or {"http": 80, "https": 443}.get(url.scheme)


def _same_server(old, new) -> bool:
    """The same host and port, or that host's own step from http up to https."""
    if new.hostname != old.hostname:
        return False
    if new.scheme == old.scheme:
        return _port(new) == _port(old)
    return (old.scheme, new.scheme) == ("http", "https") and _port(new) in (443, _port(old))


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old, new = urllib.parse.urlsplit(req.full_url), urllib.parse.urlsplit(newurl)
        if not _same_server(old, new):
            raise urllib.error.HTTPError(req.full_url, code, "refused a redirect to another server", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def open_same_host(req, timeout):
    """``urlopen`` that refuses a redirect to another host or port, or from https to http, as an HTTPError."""
    return urllib.request.build_opener(_SameHost).open(req, timeout=timeout)


def read_limited(resp, limit: int = MAX_BYTES) -> bytes:
    body = resp.read(limit + 1)
    if len(body) > limit:
        raise TooLarge(f"answer over {limit} bytes")
    return body
