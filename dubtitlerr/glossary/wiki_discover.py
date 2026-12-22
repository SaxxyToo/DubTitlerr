"""Find the Fandom wiki of a show whose folder title does not lead to one.

``glossary_verify.wiki_candidates`` guesses subdomains from the English title. A wiki named after the
Japanese title (kusuriya for The Apothecary Diaries, jigokuraku for Hell's Paradise) is never guessed.
Two public sources supply what the guess lacks, neither needing a key:

* **AniDB's title list**: one gzip file with every title of every anime. AniDB asks for at most one
  download a day; it is kept under CACHE_DIR and refreshed weekly, so a library costs one request.
* **Wikidata**: an entry can name its Fandom wiki outright (property P4073).

Both can point at the wrong place (Wikidata also links general wikis such as Tropedia), so a wiki is
offered only when its own name matches a title of the show: see ``name_matches``. Measured on the
library's shows that found no wiki before (#508): 4 of 4 resolve, and no other show changes.
"""

from __future__ import annotations

import functools
import gzip
import io
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.core.common import log
from dubtitlerr.glossary import glossary_verify

ANIDB_TITLES_URL = "https://anidb.net/api/anime-titles.xml.gz"
ANIDB_MAX_AGE = 7 * 86400
ANIDB_RETRY_AFTER = 86400  # a failed download is not repeated the same day: AniDB bans clients that hammer it
ANIDB_MAX_BYTES = 20 * 1024 * 1024
ANIDB_MAX_XML = 200 * 1024 * 1024
WIKIDATA_API = "https://www.wikidata.org/w/api.php?format=json&"
P_FANDOM_WIKI = "P4073"
TITLE_LANGS = frozenset(("en", "x-jat"))  # English and romanised Japanese: what a subdomain is spelled in
MAX_TITLES = 12  # titles tried as subdomains, so one show cannot cost dozens of requests
MIN_EXACT = 4
MIN_CORE = 5  # a shorter wiki name ("Akame", "Logos") must equal a title, not merely begin one
_KIND = re.compile(r"anime|manga|animat|television|tv series|web series|light novel|visual novel|webtoon|manhwa|franchise", re.I)
_LANG_XML = "{http://www.w3.org/XML/1998/namespace}lang"


def fold(text) -> str:
    """Letters and digits only, accents removed: the key titles and wiki names are compared by."""
    s = unicodedata.normalize("NFKD", str(text or ""))
    return "".join(c for c in s.lower() if c.isascii() and c.isalnum())


def wiki_core(sitename) -> str:
    """'The Apothecary Diaries Wiki' -> 'theapothecarydiaries'."""
    return fold(re.sub(r"\b(wikia?|fandom|encyclop[a]?edia|database)\b", " ", str(sitename or ""), flags=re.I))


def name_matches(sitename, titles) -> str:
    """How a wiki's name relates to the show's titles: "exact", "part" (one begins the other) or "".

    ``titles[0]`` is the show's own title. Any other title shorter than MIN_EXACT is an abbreviation
    ("SnK", "AoT") that a different wiki can carry, so it matches nothing."""
    core = wiki_core(sitename)
    keys = {k for i, t in enumerate(titles) if (k := fold(t)) and (i == 0 or len(k) >= MIN_EXACT)}
    if not core:
        return ""
    if core in keys:
        return "exact"
    if any(k.startswith(core) and len(core) >= MIN_CORE or core.startswith(k) and len(k) >= MIN_CORE for k in keys):
        return "part"
    return ""


# --- AniDB -------------------------------------------------------------------------------------


def _download(url: str, limit: int) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "DubTitlerr-glossary-verify"})
    with glossary_verify._urlopen(req, timeout=glossary_verify.HTTP_TIMEOUT) as r:
        data = r.read(limit + 1)
    if len(data) > limit:
        raise ValueError("title list is larger than expected")
    return data


def _anidb_file() -> str | None:
    """Path of a usable cached title list, downloading it when it is missing or a week old. A failed
    download keeps the old copy, and is not retried for a day."""
    path = os.path.join(glossary_verify.CACHE_DIR, "anidb-titles.xml.gz")
    tried = path + ".tried"
    now = time.time()

    def age(p):
        try:
            return now - os.path.getmtime(p)
        except OSError:
            return None

    have = age(path)
    if have is not None and have < ANIDB_MAX_AGE:
        return path
    last = age(tried)
    if last is None or last >= ANIDB_RETRY_AFTER:
        try:
            os.makedirs(glossary_verify.CACHE_DIR, exist_ok=True)
            atomic_write_bytes(tried, b"")  # before the request: a crash must not turn into a retry loop
            data = _download(ANIDB_TITLES_URL, ANIDB_MAX_BYTES)
            _parse(data)  # never replace a good copy with an error page
            atomic_write_bytes(path, data)
            return path
        except Exception as e:  # noqa: BLE001 -- discovery is a fallback: without it the show simply has no wiki
            log(f"wiki discovery: AniDB title list not refreshed ({type(e).__name__})")
    return path if have is not None else None


def _parse(data: bytes) -> dict:
    """{folded title: [titles of every anime that carries it]} from the gzip title list."""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
        xml = f.read(ANIDB_MAX_XML + 1)
    if len(xml) > ANIDB_MAX_XML:
        raise ValueError("title list is larger than expected")
    index: dict = {}
    for anime in ET.fromstring(xml):
        titles = [t.text for t in anime if t.text and (t.get(_LANG_XML) in TITLE_LANGS or t.get("type") == "main")]
        for key in {fold(t) for t in titles} - {""}:
            index.setdefault(key, []).extend(titles)
    if not index:
        raise ValueError("no titles in the list")
    return index


@functools.lru_cache(maxsize=1)
def _index(path: str, mtime: float) -> dict:
    with open(path, "rb") as f:
        return _parse(f.read())


def anidb_titles(title: str) -> list[str]:
    """Every English and romanised title AniDB lists for the show, or []."""
    try:
        path = _anidb_file()
        found = _index(path, os.path.getmtime(path)).get(fold(title), []) if path else []
    except Exception as e:  # noqa: BLE001 -- see _anidb_file
        log(f"wiki discovery: AniDB title list unreadable ({type(e).__name__})")
        return []
    return list(dict.fromkeys(found))


# --- Wikidata ----------------------------------------------------------------------------------


def wikidata(title: str, known=()) -> tuple[list[str], list[str]]:
    """(titles, wiki subdomains) of the Wikidata entries that are this show: an entry counts only when
    its label or an alias equals ``title`` or one of the ``known`` titles, and it describes a series."""
    want = {fold(t) for t in (title, *known)} - {""}
    get = glossary_verify._http_json
    try:
        # Punctuation is search syntax there ("Toradora!" would negate the next word).
        q = urllib.parse.quote(re.sub(r"[^\w\s]", " ", title).strip() + " anime")
        hits = get(WIKIDATA_API + "action=query&list=search&srlimit=8&srsearch=" + q).get("query", {}).get("search", [])
        found = [h.get("title", "") for h in hits]
        # The franchise or the novel often holds the wiki link, and only the title-prefix search ranks those.
        q = urllib.parse.quote(title)
        hits = get(WIKIDATA_API + "action=wbsearchentities&language=en&type=item&limit=8&search=" + q).get("search", [])
        found += [h.get("id", "") for h in hits]
        ids = "|".join(i for i in dict.fromkeys(found) if re.fullmatch(r"Q\d+", i))
        if not ids:
            return [], []
        ents = get(
            WIKIDATA_API
            + "action=wbgetentities&props=claims%7Clabels%7Caliases%7Cdescriptions&languages=en&ids="
            + urllib.parse.quote(ids)
        ).get("entities", {})
    except Exception as e:  # noqa: BLE001 -- includes a 429: treated as "nothing found"
        log(f"wiki discovery: Wikidata not available ({type(e).__name__})")
        return [], []
    titles: list[str] = []
    wikis: list[str] = []
    for ent in ents.values():
        names = [ent.get("labels", {}).get("en", {}).get("value", "")]
        names += [a.get("value", "") for a in ent.get("aliases", {}).get("en", [])]
        if not _KIND.search(ent.get("descriptions", {}).get("en", {}).get("value", "")) or not want & {fold(n) for n in names}:
            continue
        titles += names
        for claim in ent.get("claims", {}).get(P_FANDOM_WIKI, []):
            sub = claim.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(sub, str) and re.fullmatch(r"[a-z0-9-]+", sub):  # "de.akamegakill" is another language's wiki
                wikis.append(sub)
    return list(dict.fromkeys(t for t in titles if t)), list(dict.fromkeys(wikis))


# --- Candidates --------------------------------------------------------------------------------


def probe(api: str) -> dict | None:
    """{api, site, sitename, articles} of a MediaWiki that answers, else None. ``api`` is rebuilt from the
    wiki's own address, so two subdomains of one wiki are recognised as one."""
    try:
        q = glossary_verify._http_json(api + "?action=query&meta=siteinfo&siprop=general|statistics&format=json").get("query", {})
        general = q["general"]
        site = str(general.get("base") or api)
        parts = urllib.parse.urlsplit(site)
        own = glossary_verify.normalize_api(f"https://{parts.netloc}") if parts.netloc.endswith(".fandom.com") else api
        return {
            "api": own or api,
            "site": site,
            "sitename": str(general["sitename"]),
            "articles": glossary_verify._wiki_articles(q),
        }
    except Exception:  # noqa: BLE001 -- no such wiki, or no answer
        return None


def discover(title: str) -> list[dict]:
    """Wikis whose name matches the show, best first: [{api, site, sitename, articles, match, linked}].

    Exact names come before partial ones, then the larger wiki. ``linked`` says Wikidata names it."""
    clean = glossary_verify._clean_title(title)
    titles = [clean, *anidb_titles(clean)]
    more, linked = wikidata(clean, titles)
    titles = list(dict.fromkeys([*titles, *more]))
    apis = [f"https://{w}.fandom.com/api.php" for w in linked]
    named = set(apis)
    for t in titles[:MAX_TITLES]:
        # The whole title only: the guess's fallbacks (first word, tail) are for the folder title.
        apis += glossary_verify.wiki_candidates(t) if t == clean else glossary_verify.wiki_candidates(t)[:2]
    apis = list(dict.fromkeys(apis))
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(probe, apis))
    found: dict = {}
    for api, hit in zip(apis, answers):
        match = name_matches(hit["sitename"], titles) if hit else ""
        if not match:
            continue
        row = found.setdefault(hit["api"], {**hit, "match": match, "linked": False})
        row["linked"] = row["linked"] or api in named
    return sorted(found.values(), key=lambda c: (c["match"] != "exact", -(c["articles"] or 0), c["api"]))


def big_enough(candidate: dict) -> bool:
    """Not a stub: the same floor the title guess uses. A wiki that reports no count passes."""
    return candidate["articles"] is None or candidate["articles"] >= glossary_verify.WIKI_MIN_ARTICLES


def fallback(title: str) -> str | None:
    """The wiki to use when the title guess found none, or None."""
    for c in discover(title):
        if big_enough(c):
            log(f"wiki discovery: {glossary_verify._clean_title(title)}: using {c['sitename']} ({c['api']})")
            return c["api"]
    return None
