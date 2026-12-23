"""AniList as the name source for a show that has no wiki.

Acquire checks the transcript's names against the show's wiki. A show with no wiki had nothing to be
checked against, so every misheard name stayed. AniList answers with one keyless call: the show's cast
and its episode titles.

It is used only when no wiki is found. On 11 shows that have a wiki, every missing name AniList's cast
could supply was already among the wiki's page titles, and the wiki had about three times as many.

AniList carries the romaji or English name, not the spelling the dub script chose, so nothing from here
is applied by itself: acquire queues it for a person (see ``apply_proposals``).

Resolution is strict. An explicit ``anilist_id`` in the glossary wins. Otherwise a candidate counts only
when one of its titles equals one of the show's, ignoring punctuation and case, and the year agrees.
Two matches are reported as ambiguous and not guessed at: a wrong anime would check the whole season
against another show's cast.

A network, schema or cache failure returns no terms and the reason. Nothing here raises into a sweep.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

from dubtitlerr.glossary import glossary_verify

ANILIST_URL = "https://graphql.anilist.co"
HTTP_TIMEOUT = 20
CACHE_TTL = 14 * 24 * 3600  # a show's cast does not move weekly
MAX_PER_PAGE = 50
RETRY_PAUSE = 5  # seconds before asking again after a rate limit or a passing error

# Cast sizes measured on the library's own shows: main + supporting reaches a few hundred entries on
# a long shounen title, and every name past the first few hundred is a one-scene bit part that the
# verify gate would refuse anyway. The cap keeps one anime from flooding a glossary prompt.
CAST_CAP = 300
MAX_ALIASES = 3  # other titles searched, after the folder title's own variants

MEDIA_FIELDS = """id episodes format title { romaji english } startDate { year } synonyms"""

SEARCH_QUERY = "query ($search: String) { Page(perPage: 10) { media(search: $search, type: ANIME) { " + MEDIA_FIELDS + " } } }"
ONE_MEDIA_QUERY = "query ($id: Int) { Media(id: $id, type: ANIME) { " + MEDIA_FIELDS + " } }"
TERMS_QUERY = """
query ($id: Int, $page: Int) {
  Media(id: $id, type: ANIME) {
    id episodes
    title { romaji english }
    characters(perPage: 50, page: $page, sort: [ROLE, RELEVANCE]) {
      pageInfo { hasNextPage }
      nodes { name { full } }
    }
    streamingEpisodes { title }
  }
}
"""

PEOPLE_QUERY = """
query ($id: Int, $page: Int) {
  Media(id: $id, type: ANIME) {
    characters(perPage: 50, page: $page, sort: [ROLE, RELEVANCE]) {
      pageInfo { hasNextPage }
      edges { role node { name { full alternative } gender description } }
    }
  }
}
"""
WHO_MAX = 160  # characters of the line that says who somebody is
_SPOILER = re.compile(r"~!.*?(?:!~|\Z)", re.S)
_FACT = re.compile(r"^\s*(?:__|\*\*)[^\n]*?:\s*(?:__|\*\*)[^\n]*$", re.M)  # "__Height:__ 171 cm"
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_ABBREVIATION = re.compile(r"\b(?:Mr|Mrs|Ms|Dr|St|Jr|Sr|Lt|Col|Gen|Prof|No|vs)\.$")

_YEAR_SUFFIX = re.compile(r"[\s(\[{]+(?:19|20)\d\d[\])}]?\s*$")
_TVDB_TAG = re.compile(r"[\s(\[{]+(?:tvdbid|tvdb)[-: ]*\d+[\])}]?\s*$", re.I)
_NOT_ALNUM = re.compile(r"[^0-9a-z]+")
_EPISODE_NUMBER = re.compile(r"^\s*(?:episode|ep\.?)\s*(\d+)\s*[-–:]?\s*", re.I)


def search_name(show: str) -> str:
    """The string to hand AniList's search: the library folder's own suffixes removed.

    A library folder carries what the *arr stack appends -- "Show Title (2019) [tvdbid-123]". Sent
    verbatim that string matches nothing, because AniList indexes titles, not folder names. The
    year and the id tag come off; the punctuation inside the title stays, since search tolerates it.
    """
    text = _TVDB_TAG.sub(" ", show or "")
    text = _YEAR_SUFFIX.sub(" ", text)
    return " ".join(text.split())


def search_ladder(show: str) -> list[str]:
    """Search strings to try, widest first.

    AniList's search is a token match and a long title with a subtitle ("Show: Beyond the End")
    over-constrains it, so the full name can return nothing while the first words return the show.
    Narrowing is safe here only because ``_match`` then demands exact normalised equality: a short
    query cannot sneak a different anime through, it can only fail to find ours.
    """
    full = search_name(show)
    words = full.split()
    out = [full]
    for n in (4, 3, 2):
        if len(words) > n:
            out.append(" ".join(words[:n]))
    if len(words) > 1:
        out.append(words[0])
    seen, unique = set(), []
    for q in out:
        if q and q not in seen:
            seen.add(q)
            unique.append(q)
    return unique


def normalise(name: str) -> str:
    """Comparison key: case, punctuation, spacing and a trailing year all fall away.

    The library's directory names come from the *arr stack ("Frieren Beyond Journeys End (2023)")
    while AniList answers with its own title ("Frieren: Beyond Journey's End"). Apostrophes and
    colons are exactly what differs, so they must not decide a match.
    """
    text = _TVDB_TAG.sub(" ", name or "")
    text = _YEAR_SUFFIX.sub(" ", text)
    return _NOT_ALNUM.sub("", text.casefold())


def _graphql(query: str, variables: dict) -> dict:
    """One POST. Tests replace this seam; every caller treats a raise as 'no answer'."""
    body = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(
        ANILIST_URL,
        data=body,
        headers={"Content-Type": "application/json", "User-Agent": "DubTitlerr-glossary-anilist"},
    )
    # One retry, only for the two answers that mean "ask again later": AniList rate-limits by the
    # minute and a sweep must not lose a show to a 429 it could have waited out.
    for attempt in (0, 1, 2):
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as r:
                payload = json.loads(r.read())
            break
        except urllib.error.HTTPError as exc:
            if attempt == 2 or exc.code not in (429, 500, 502, 503, 504):
                raise
            time.sleep(RETRY_PAUSE * (attempt + 1))
    if payload.get("errors"):
        first = payload["errors"][0]
        raise ValueError("anilist: " + str(first.get("message"))[:120])
    return payload.get("data") or {}


def _match(media: dict, wanted: set, year: int | None, episodes: int | None) -> bool:
    """A candidate is the show only when one of its titles is a ``wanted`` one, and known facts agree."""
    keys = {normalise(media.get("title", {}).get("romaji") or ""), normalise(media.get("title", {}).get("english") or "")}
    keys |= {normalise(s) for s in (media.get("synonyms") or [])}
    if not wanted & keys:
        return False
    if episodes is not None and media.get("episodes") and media["episodes"] != episodes:
        return False
    start = (media.get("startDate") or {}).get("year")
    if year is not None and start and abs(int(start) - int(year)) > 1:
        return False  # a sequel year apart is a different cour, not this season
    return True


def resolve(
    show: str, year: int | None = None, episodes: int | None = None, explicit_id: int | None = None, aliases=()
) -> tuple[dict | None, str]:
    """(media, method) -- method is explicit|search|no-match|ambiguous|error.

    ``aliases`` are the show's other titles (AniDB's list): a folder name that lost its punctuation can find
    nothing in AniList's search where the Japanese title does.

    Ambiguity is answered as ambiguity. Two candidates with the same title (a reboot, a recap film,
    a second cour listed apart) are not broken by taking the first: the caller has an ``anilist_id``
    field for exactly that.
    """
    try:
        if explicit_id:
            media = (_graphql(ONE_MEDIA_QUERY, {"id": int(explicit_id)}) or {}).get("Media")
            if not media:
                return None, "no-match"
            return media, "explicit"
        wanted = {normalise(t) for t in (show, *aliases)} - {""}
        hits: list = []
        for query in dict.fromkeys([*search_ladder(show), *list(aliases)[:MAX_ALIASES]]):
            page = _graphql(SEARCH_QUERY, {"search": query}) or {}
            candidates = (page.get("Page") or {}).get("media") or []
            hits = [m for m in candidates if _match(m, wanted, year, episodes)]
            if hits:
                break
        if not hits:
            return None, "no-match"
        if len(hits) > 1:
            # A candidate whose episode count matches breaks the tie; two remain ambiguous.
            if episodes is not None:
                exact = [m for m in hits if m.get("episodes") == episodes]
                if len(exact) == 1:
                    return exact[0], "search"
            return None, "ambiguous"
        return hits[0], "search"
    except Exception as exc:  # noqa: BLE001 -- a sweep must never die on a metadata call
        return None, "error: " + type(exc).__name__


def _cache_path(media_id: int) -> str:
    return os.path.join(glossary_verify.CACHE_DIR, "anilist-" + str(int(media_id)) + ".json")


def _cached(media_id: int, ttl: int | None = None) -> dict | None:
    try:
        with open(_cache_path(media_id)) as fh:
            entry = json.load(fh)
        if (time.time() - entry.get("fetched_at", 0)) < (CACHE_TTL if ttl is None else ttl):
            return entry
    except (OSError, ValueError):
        return None  # a missing, stale or corrupt entry only means the API is asked again
    return None


def _store(media_id: int, entry: dict) -> None:
    try:
        os.makedirs(glossary_verify.CACHE_DIR, exist_ok=True)
        tmp = _cache_path(media_id) + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(entry, fh)
        os.replace(tmp, _cache_path(media_id))
    except OSError:
        pass  # a read-only cache dir costs a refetch, never the run


def episode_number(title: str) -> int | None:
    """The number a streaming-episode title states ("Episode 8 - The Journey's End")."""
    m = _EPISODE_NUMBER.match(title or "")
    return int(m.group(1)) if m else None


def fetch_cast(media_id: int, ttl: int | None = None) -> tuple[dict, str]:
    """({characters, episode_titles, title, episodes}, method) for one anime id, cached to disk.

    Paged: a long shounen carries hundreds of cast entries and the first page is not the cast. The
    cap is applied after the pages, so it truncates a complete list rather than pretending a page is
    the whole thing.
    """
    if not media_id:
        return {}, "no-match"
    entry = _cached(media_id, ttl)
    if entry is None:
        names: list[str] = []
        titles: list[str] = []
        media: dict = {}
        page = 1
        try:
            while page <= 12:  # 12 * 50 = 600 entries, past CAST_CAP on every title measured
                data = _graphql(TERMS_QUERY, {"id": int(media_id), "page": page}) or {}
                media = data.get("Media") or {}
                if not media:
                    return {}, "no-match"
                nodes = (media.get("characters") or {}).get("nodes") or []
                names += [n["name"]["full"] for n in nodes if (n.get("name") or {}).get("full")]
                if page == 1:
                    titles = [e.get("title") or "" for e in (media.get("streamingEpisodes") or [])]
                has_next = ((media.get("characters") or {}).get("pageInfo") or {}).get("hasNextPage")
                if not has_next or len(names) >= CAST_CAP:
                    break
                page += 1
        except Exception as exc:  # noqa: BLE001
            return {}, "error: " + type(exc).__name__
        entry = {
            "fetched_at": time.time(),
            "anilist_id": int(media_id),
            "title": (media.get("title") or {}).get("english") or (media.get("title") or {}).get("romaji") or "",
            "episodes": media.get("episodes"),
            "characters": names[:CAST_CAP],
            "episode_titles": [t for t in titles if t],
        }
        _store(media_id, entry)
    return entry, "cache" if entry.get("characters") else "empty"


def who(description: str | None) -> str:
    """The first sentence of a character's description, without spoilers, links or fact lines; "" when none is left."""
    text = _LINK.sub(r"\1", _FACT.sub("", _SPOILER.sub("", description or "")))
    text = " ".join(re.sub(r"[_*~`#<>]+|\bimg\d*\(\S*\)", " ", text).split())
    line = ""
    for part in re.split(r"(?<=[.!?])\s+", text):
        line = f"{line} {part}".strip()
        if not _ABBREVIATION.search(line):
            break
    if len(line) > WHO_MAX:
        line = line[:WHO_MAX].rsplit(" ", 1)[0].rstrip(",;:") + "…"
    return line


def people(media_id: int) -> list[dict]:
    """[{name, also, role, gender, who}] of the show's characters, the most important first, or [] without an answer.
    Names AniList marks as spoilers are not asked for."""
    if not media_id:
        return []
    found: list[dict] = []
    try:
        for page in range(1, CAST_CAP // 50 + 1):
            chars = ((_graphql(PEOPLE_QUERY, {"id": int(media_id), "page": page}) or {}).get("Media") or {}).get(
                "characters"
            ) or {}
            for e in chars.get("edges") or []:
                node = e.get("node") or {}
                name = node.get("name") or {}
                if not name.get("full"):
                    continue
                # "Okarun (オカルン)": the part a subtitle can write
                also = [a.split("(")[0].strip() for a in name.get("alternative") or [] if a]
                found.append(
                    {
                        "name": name["full"],
                        "also": [a for a in dict.fromkeys(also) if len(a) > 2 and a.isascii() and a != name["full"]],
                        "role": "main" if e.get("role") == "MAIN" else "side",
                        "gender": (node.get("gender") or "").lower(),
                        "who": who(node.get("description")),
                    }
                )
            if not (chars.get("pageInfo") or {}).get("hasNextPage"):
                break
    except Exception:  # noqa: BLE001 -- a refinement: the wiki's entries stand without it
        return []
    return found


def universe(
    show: str,
    year: int | None = None,
    episodes: int | None = None,
    explicit_id: int | None = None,
    aliases=(),
) -> tuple[set[str], dict]:
    """(terms, detail) -- the show's cast plus its episode titles, or an empty set with the reason.

    Terms are returned as the strings AniList prints. Callers compare them the way they compare any
    other harvest (normalised), and the verify gate decides what is really a name of this show.
    """
    media, method = resolve(show, year, episodes, explicit_id, aliases)
    detail: dict = {"method": method}
    if not media:
        detail["reason"] = method
        return set(), detail
    entry, how = fetch_cast(media.get("id"), None)
    detail.update(
        {
            "method": method,
            "cache": how,
            "anilist_id": media.get("id"),
            "title": entry.get("title") or "",
            "episodes": entry.get("episodes"),
            "characters": len(entry.get("characters") or []),
            "episode_titles": len(entry.get("episode_titles") or []),
        }
    )
    if not entry.get("characters") and not entry.get("episode_titles"):
        detail["reason"] = how
        return set(), detail
    terms = set(entry.get("characters") or [])
    for title in entry.get("episode_titles") or []:
        terms.add(_EPISODE_NUMBER.sub("", title).strip() or title)
    return {t for t in terms if t}, detail
