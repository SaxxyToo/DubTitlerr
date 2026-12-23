"""Talking to a show's wiki: safe requests, addresses guessed from a title, and which wiki is the show's.

Every wiki address, saved or guessed, goes through ``_http_json``: https only, public hosts only, and a redirect is
checked like the first address.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
import urllib.parse
import urllib.request

CACHE_DIR = os.environ.get("WIKI_CACHE_DIR", "/config/wiki_cache")


HTTP_TIMEOUT = int(os.environ.get("WIKI_HTTP_TIMEOUT", "20"))


def _clean_title(title: str) -> str:
    return re.sub(r"\s*\(\d{4}\)|\s*\{[^}]*\}|\s*\[[^\]]*\]", "", title).strip()


def wiki_candidates(title: str) -> list[str]:
    """Candidate Fandom api.php URLs derived from a (messy) show title, best first."""
    t = _clean_title(title).lower()
    slug = re.sub(r"[^a-z0-9]", "", t)
    hyph = re.sub(r"[^a-z0-9]+", "-", t).strip("-")
    words = t.split()
    first = (words or [slug])[0]
    out: list[str] = []

    def add(s: str) -> None:
        api = f"https://{s}.fandom.com/api.php"
        if s and api not in out:
            out.append(api)

    add(slug)
    add(hyph)
    add(first)
    # A long title's tail is where the subdomain usually lives: "Demon Slayer Kimetsu no Yaiba"
    # -> kimetsu-no-yaiba, "Neon Genesis Evangelion" -> evangelion, "Samurai Champloo" -> champloo.
    # Longest tail first, so kimetsu-no-yaiba is tried before the single-word yaiba.
    if len(words) > 1:
        for k in (3, 2):
            if len(words) > k:
                add("-".join(words[-k:]))
        add(words[-1])
    return out


def _wiki_url_problem(url: str, schemes: tuple = ("https",)) -> str:
    """Why ``url`` may not be fetched as a wiki api, or "" when it may: a scheme in ``schemes`` (compared case-insensitively;
    urllib is case-insensitive too, so FILE:///x must not slip past a case-sensitive check), a host, no userinfo."""
    try:
        parts = urllib.parse.urlsplit((url or "").strip())
        host = parts.hostname
    except ValueError:
        return "unparseable url"
    if parts.scheme.lower() not in schemes:
        return f"scheme {parts.scheme!r} is not allowed"
    if not host:
        return "no host"
    if "@" in parts.netloc:
        return "credentials in the url"
    return _internal_host(host)


def _internal_host(host: str) -> str:
    """Why ``host`` is an internal address, or "". Literal names and IPs only (no DNS lookup): localhost and any private,
    loopback, link-local, reserved, multicast or unspecified IP, so a wiki value or a redirect cannot aim the fetch at the
    machine or its network."""
    host = host.strip("[]").rstrip(".").lower()
    if host == "localhost" or host.endswith(".localhost"):
        return "internal host"
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is None and re.fullmatch(r"(0x[0-9a-f]*|[0-9]+)(\.(0x[0-9a-f]*|[0-9]+))*", host):
        # Legacy IPv4 spellings the resolver accepts (2130706433, 127.1, 0177.0.0.1, 0x7f000001): parse them as it would.
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return "internal host"  # all digits but not an address, so not a public name either
    if ip is None:
        return ""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return "" if ip.is_global and not ip.is_multicast else "internal host"


_API_SUFFIX_RE = re.compile(r"(?:^|/)api\.php$", re.IGNORECASE)


def normalize_api(url: str) -> str | None:
    """Reduce any wiki URL to its MediaWiki api base; None for anything that is not an http(s) URL with a host and no
    credentials (file://, ftp://, javascript:, a bare word): resolve_wiki then finds no wiki. http is accepted here and refused
    at fetch time unless WIKI_ALLOW_HTTP=1, so a config naming it fails in one place.

    A path that already ENDS in api.php is kept: a plain MediaWiki does not necessarily serve the api at the host root
    (Wikipedia and Bulbapedia use /w/api.php), and reducing those to <host>/api.php would 404 on a valid config.
    Every other path (/wiki/Spandam, /w/index.php) is dropped, as before."""
    if _wiki_url_problem(url, ("https", "http")):
        return None
    parts = urllib.parse.urlsplit(url.strip())
    base = f"{parts.scheme.lower()}://{parts.netloc}".rstrip("/")
    path = parts.path or ""
    if _API_SUFFIX_RE.search(path):
        return base + path
    return base + "/api.php"


def _wiki_schemes() -> tuple:
    return ("https", "http") if os.environ.get("WIKI_ALLOW_HTTP") == "1" else ("https",)


class _GuardedRedirect(urllib.request.HTTPRedirectHandler):
    """Follows a redirect only to a URL that _wiki_url_problem accepts, so an https -> http / ftp redirect never leaves the
    machine (urllib would follow it and only the final geturl() check would refuse the already-made request). Raises ValueError,
    which callers of _http_json already swallow."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        problem = _wiki_url_problem(newurl, _wiki_schemes())
        if problem:
            raise ValueError(f"refused wiki url: redirect to {problem}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _urlopen(req, timeout=None):
    """urlopen with the guarded redirect handler (one seam for tests)."""
    return urllib.request.build_opener(_GuardedRedirect).open(req, timeout=timeout)


def _http_json(url: str) -> dict:
    """GET ``url`` as JSON. https only (http with WIKI_ALLOW_HTTP=1, for tests): a wiki value from a glossary or an override
    must not reach urlopen as file:// or ftp://. Raises ValueError for a refused URL (callers already swallow any exception),
    and for a response that ended up on a scheme that is not allowed (a redirect)."""
    problem = _wiki_url_problem(url, _wiki_schemes())
    if problem:
        raise ValueError(f"refused wiki url: {problem}")
    req = urllib.request.Request(url, headers={"User-Agent": "DubTitlerr-glossary-verify"})
    with _urlopen(req, timeout=HTTP_TIMEOUT) as r:
        final = r.geturl() if hasattr(r, "geturl") else url
        if _wiki_url_problem(final, _wiki_schemes()):
            raise ValueError("refused wiki url: redirected to a scheme that is not allowed")
        return json.loads(r.read())


def _wiki_knows_title(api: str, title: str) -> bool:
    """Does the wiki have a hit for the show's title?

    A hostname collision (the.fandom.com, demon.fandom.com, neon.fandom.com) answers siteinfo
    but knows nothing about the show: its search returns []. A failed search is not a verdict --
    keep the candidate (the siteinfo check already accepted it)."""
    url = api + "?action=query&list=search&srlimit=1&format=json&srsearch=" + urllib.parse.quote(_clean_title(title))
    try:
        j = _http_json(url)
    except Exception:  # noqa: BLE001
        return True
    return bool(j.get("query", {}).get("search"))


# An auto-resolved wiki this small is a stub or the wrong wiki. Measured 2026-12-20 on the
# library's stored choices: violet.fandom.com (4 articles) and the.fandom.com (37) were picked
# for Violet Evergarden and The Apothecary Diaries; every real show wiki in the library has 90+.
WIKI_MIN_ARTICLES = int(os.environ.get("WIKI_MIN_ARTICLES", "50"))


def _wiki_articles(query: dict) -> int | None:
    """The wiki's article count from a siteinfo answer, or None when it did not say."""
    try:
        return int(query["statistics"]["articles"])
    except (KeyError, TypeError, ValueError):
        return None


def resolve_wiki(title: str, override: str | None = None) -> str | None:
    """Resolve the show's Fandom MediaWiki API base (override wins; else probe candidates).

    When the show's main characters are known (AniList), the wiki must have them: see wiki_discover.by_cast.
    Otherwise an auto-resolved candidate must answer siteinfo, have a search hit for the title, and hold
    at least WIKI_MIN_ARTICLES articles when it reports a count. An override is taken as given. When
    no guess holds, wiki_discover looks the show up by its other titles."""
    if override:
        return normalize_api(override)  # None for a file:// / ftp:// / garbage value: no wiki
    from dubtitlerr.glossary import wiki_discover  # it imports this module

    if wiki_discover.main_cast(title):
        return wiki_discover.by_cast(title)
    return _guess_wiki(title) or wiki_discover.fallback(title)


def _guess_wiki(title: str) -> str | None:
    """The first subdomain guessed from the title that is the show's wiki, or None. Used when the show's cast is
    not known, so a guess from one word of the title counts only when the wiki is also named after the show:
    "reincarnation" answers for Mushoku Tensei: Jobless Reincarnation and is about something else (#646)."""
    from dubtitlerr.glossary import wiki_discover  # it imports this module

    guesses = wiki_candidates(title)
    for api in guesses:
        try:
            q = _http_json(api + "?action=query&meta=siteinfo&siprop=general|statistics&format=json").get("query", {})
            if not q.get("general"):
                continue
            n = _wiki_articles(q)
            if n is not None and n < WIKI_MIN_ARTICLES:
                continue  # a stub or a hostname collision, not the show's wiki
            named = wiki_discover.name_matches(q["general"].get("sitename"), [_clean_title(title)])
            if (api in guesses[:2] or named) and _wiki_knows_title(api, title):
                return api
        except Exception:  # noqa: BLE001, S112
            continue
    return None
