"""Which of a show's names an episode is likely to say, for an episode without translation subtitles (#636).

An episode's own Japanese-audio subtitles are the best source and never come through here. Without them, the
wiki's page about the episode says who is in it, and the number of pages that link to a name says who matters
in the show. Neither depends on what else is in the user's library. Measured on 60 dubbed episodes, share of the
spoken names among the first 40: subtitles 97%, this 81%, use in the user's own library 78%, glossary order 65%.

Asked for at most once a week per show and once per episode; without an answer the glossary's order stands.
"""

from __future__ import annotations

import os
import re
import time
import urllib.parse
from collections import Counter

from dubtitlerr.core.common import log
from dubtitlerr.glossary import glossary_verify, wiki_build

MAX_LINK_REQUESTS = 60
MIN_PAGE = 800  # characters: a shorter page about an episode is a stub
TITLE_NEAR = 6000  # an episode's page gives its title near the top

_CODE = re.compile(r"\bS\d{1,2}[ ._-]*E\d{1,4}(?:-?E\d{1,4}|-\d{1,4})?\b", re.I)
_NFO_TITLE = re.compile(r"<title>\s*([^<]+?)\s*</title>", re.I)
_NO_TITLE = re.compile(r"(?:episode|ep|tba|part)?[\W\d]*", re.I)


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def episode_title(video: str) -> str:
    """The episode's title from the .nfo beside it, else from the file name; "" when neither has one."""
    stem = os.path.splitext(video)[0]
    found = ""
    try:
        with open(stem + ".nfo", encoding="utf-8", errors="replace") as f:
            m = _NFO_TITLE.search(f.read(20000))
        found = m.group(1) if m else ""
    except OSError:
        pass
    if not found:
        parts = _CODE.split(os.path.basename(stem), maxsplit=1)
        found = re.split(r"[\[(]", parts[1])[0] if len(parts) > 1 else ""
        found = re.sub(r"^[\s._-]*(?:\d{1,4}\s*-\s+)?", "", found).strip(" ._-")
        if " " not in found and "." in found:
            return ""  # a scene name: nothing says where the title ends
    return "" if _NO_TITLE.fullmatch(found) else found


def _texts(api: str, query: str) -> list[tuple[str, str]]:
    pages = wiki_build._ask(api, query + "&prop=revisions&rvprop=content&rvslots=main").get("query", {}).get("pages", {})
    out = []
    for p in pages.values():
        for rev in (p.get("revisions") or [])[:1]:
            text = (rev.get("slots") or {}).get("main", {}).get("*") or rev.get("*") or ""
            out.append((p.get("title", ""), text))
    return out


def episode_page(api: str, title: str) -> str:
    """The text of the wiki's page about the episode called ``title``, or ""."""
    want = _letters(title)

    def fits(page):
        name, text = page
        return len(text) >= MIN_PAGE and (
            want == _letters(name) or ("episode" in text.lower() and want in _letters(text[:TITLE_NEAR]))
        )

    direct = urllib.parse.quote("|".join([title, f"{title} (episode)", f"{title} (Episode)"]))
    search = "generator=search&gsrnamespace=0&gsrlimit=5&gsrsearch=" + urllib.parse.quote(f'"{title}" episode')
    for query in ("redirects=1&titles=" + direct, search):
        hits = [p for p in _texts(api, query) if fits(p)]
        if hits:
            return max(hits, key=lambda p: (want in _letters(p[0]), len(p[1])))[1]
    return ""


def link_counts(api: str, titles: list[str]) -> dict[str, int]:
    """{page title: how many pages link to it}. Stops after MAX_LINK_REQUESTS, so a huge wiki is counted in part."""
    counts: Counter = Counter()
    asked = 0
    for i in range(0, len(titles), 50):
        query = "prop=linkshere&lhlimit=max&lhnamespace=0&lhprop=title&titles=" + urllib.parse.quote("|".join(titles[i : i + 50]))
        more = ""
        while asked < MAX_LINK_REQUESTS:
            answer = wiki_build._ask(api, query + more)
            asked += 1
            for p in answer.get("query", {}).get("pages", {}).values():
                counts[p.get("title", "")] += len(p.get("linkshere") or [])
            token = answer.get("continue", {}).get("lhcontinue")
            if not token:
                break
            more = "&lhcontinue=" + urllib.parse.quote(token)
    return dict(counts)


def _links(api: str, show: str, names: list[str]) -> dict[str, int]:
    """{name in lower case: links to the most-linked page with that word in its title}, kept for a week."""
    path = wiki_build._cache(show, "wiki_links")
    old = wiki_build._read(path)
    wanted = {n.lower() for n in names}
    if old.get("api") == api and time.time() - old.get("at", 0) < wiki_build.LISTS_TTL and wanted <= set(old.get("asked", [])):
        return old["links"]
    lists = wiki_build._read(wiki_build._cache(show, "wiki_lists"))
    pages = lists["pages"] if lists.get("api") == api else wiki_build.cached_pages(api, show)
    words = {t: {w for x in [t, *m.get("also", [])] for w in re.findall(r"[^\W_]+", x.lower())} for t, m in pages.items()}
    titles = [t for t, ws in words.items() if ws & wanted or t.lower() in wanted]
    counts = link_counts(api, titles)
    links: dict[str, int] = {}
    for t in titles:
        for n in (words[t] | {t.lower()}) & wanted:
            links[n] = max(links.get(n, 0), counts.get(t, 0))
    wiki_build._write(path, {"api": api, "at": time.time(), "asked": sorted(wanted), "links": links})
    return links


def rank(names: list[str], show: str, wiki: str | None, video: str) -> list[str]:
    """``names``, the likeliest in this episode first. The given order when there is no wiki or it does not answer."""
    api = glossary_verify.normalize_api(wiki) if wiki else None
    if not api or not names:
        return list(names)
    said: dict[str, int] = {}
    links: dict[str, int] = {}
    title = episode_title(video)
    try:
        if title:
            path = wiki_build._cache(show, "wiki_episodes")
            kept = wiki_build._read(path)
            pages = kept.get("pages", {}) if kept.get("api") == api else {}
            if title not in pages:
                pages[title] = episode_page(api, title)
                wiki_build._write(path, {"api": api, "pages": pages})
            said = {n: len(re.findall(r"(?<!\w)" + re.escape(n) + r"(?!\w)", pages[title])) for n in names}
        links = _links(api, show, names)
    except Exception as e:  # noqa: BLE001 -- a refinement: the glossary's order stands in for what is missing
        log(f"names prompt: the wiki could not be read ({type(e).__name__})")
    return sorted(names, key=lambda n: (-said.get(n, 0), -links.get(n.lower(), 0)))
