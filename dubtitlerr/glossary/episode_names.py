"""Which of a show's names one episode uses (#645).

The show's glossary holds every name its wiki has, hundreds of them, and is the same for everybody. Handed over whole
it does harm: a word is changed to a name nobody in the episode says. So each episode gets its own few, from

1. its own subtitles, when it has any. They say exactly which, and are read from the file that is being transcribed
   anyway. No other episode is ever opened.
2. otherwise the wiki's page about the episode, its summary in the .nfo beside the video, and the show's cast, main
   characters first. Its transcript adds the names it has right.

Measured on 60 dubbed episodes, raw transcripts, names right with the list given to the speech model: none 69.8%, from
the web 81.4%, from the episode's subtitles 85.9%. Forty names from the web were no better than twenty.

The choice is stored with the episode (``KIND``), so every later step works with the same names.
"""

from __future__ import annotations

import html
import os
import re
import urllib.parse
from collections import Counter

from dubtitlerr.core import artifact_store
from dubtitlerr.core.common import log
from dubtitlerr.glossary import glossary, wiki_api, wiki_build
from dubtitlerr.glossary.wiki_build import UNDECIDED, fold, forms

KIND = "episode-names"
WEB_MAX = 20
MIN_PAGE = 800  # characters: a shorter page about an episode is a stub
TITLE_NEAR = 6000  # an episode's page gives its title near the top
SUMMARY_WORTH = 3  # a summary is two sentences: a name in it counts as much as three on the page
MAIN_WORTH = 3
BIG_WIKI = 400  # entries: a game's wiki that also has the anime. A name must then be on the page twice

_CODE = re.compile(r"\bS\d{1,2}[ ._-]*E\d{1,4}(?:-?E\d{1,4}|-\d{1,4})?\b", re.I)
_NFO_TITLE = re.compile(r"<title>\s*([^<]+?)\s*</title>", re.I)
_NFO_PLOT = re.compile(r"<(?:plot|outline)>([^<]*)", re.I)
_NO_TITLE = re.compile(r"(?:episode|ep|tba|part)?[\W\d]*", re.I)
_NOT_THE_STORY = re.compile(
    r"staff|credit|voice|cast\b|trivia|navigation|reference|gallery|music|soundtrack|quote|note|manga|anime|difference|adapt|"
    r"external|production|video",
    re.I,
)


# --- The web ---------------------------------------------------------------------


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def _nfo(video: str) -> str:
    try:
        with open(os.path.splitext(video)[0] + ".nfo", encoding="utf-8", errors="replace") as f:
            return f.read(20000)
    except OSError:
        return ""


def episode_title(video: str) -> str:
    """The episode's title from the .nfo beside it, else from the file name; "" when neither has one."""
    m = _NFO_TITLE.search(_nfo(video))
    found = html.unescape(m.group(1)) if m else ""
    if not found:
        parts = _CODE.split(os.path.basename(os.path.splitext(video)[0]), maxsplit=1)
        found = re.split(r"[\[(]", parts[1])[0] if len(parts) > 1 else ""
        found = re.sub(r"^[\s._-]*(?:\d{1,4}\s*-\s+)?", "", found).strip(" ._-")
        if " " not in found and "." in found:
            return ""  # a scene name: nothing says where the title ends
    return "" if _NO_TITLE.fullmatch(found) else found


def summary(video: str) -> str:
    """The episode's title and summary, as Sonarr, Jellyfin or Plex wrote them beside the video."""
    text = _nfo(video)
    return html.unescape(" ".join([episode_title(video), *_NFO_PLOT.findall(text)])).strip()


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


def story(page: str) -> str:
    """The parts of a wiki page that tell what happens: no credits, notes, links or files."""
    page = re.sub(r"(?is)<ref[^>]*>.*?</ref>|<!--.*?-->|<gallery.*?</gallery>", " ", page)
    page = re.sub(r"\[\[(?:File|Image|Category)[^\]]*\]\]", " ", page)
    page = re.sub(r"\[\[([^\]|]*)\|([^\]]*)\]\]", r"\2", page).replace("[[", "").replace("]]", "")
    parts = re.split(r"(?m)^=+\s*(.*?)\s*=+\s*$", page)
    return " ".join([parts[0], *(body for head, body in zip(parts[1::2], parts[2::2]) if not _NOT_THE_STORY.search(head))])


def _page_for(api: str, show: str, title: str) -> str:
    """The episode's page, asked for once. "" without one, or while the wiki does not answer."""
    path = wiki_build._cache(show, "wiki_episodes")
    kept = wiki_build._read(path)
    pages = kept.get("pages", {}) if kept.get("api") == api else {}
    if title not in pages:
        try:
            pages[title] = episode_page(api, title)
        except Exception as e:  # noqa: BLE001 -- a refinement: the summary and the main characters are left
            log(f"episode names: the wiki could not be read ({type(e).__name__})")
            return ""
        wiki_build._write(path, {"api": api, "pages": pages})
    return pages[title]


def _count(name: str, text: str) -> int:
    return len(re.findall(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text))


def _from_web(data: dict, video: str) -> dict:
    """The names the web expects in this episode, and the first WEB_MAX of them word by word for the speech model."""
    api, title = wiki_api.normalize_api(data.get("built_from") or ""), episode_title(video)
    plot = summary(video)
    text = story(_page_for(api, data.get("show") or "", title)) if api and title else ""
    entries = [e for e in data["entries"] if e["kind"] != UNDECIDED]
    chosen, words = [], Counter()
    for e in entries:
        on_page = sum(_count(f, text) for f in forms(e) if not glossary.is_ordinary_word(f))
        in_plot = sum(_count(f, plot) for f in forms(e) if not glossary.is_ordinary_word(f))
        if on_page or in_plot:
            chosen.append(e)
        if len(entries) > BIG_WIKI and not e.get("cast") and not in_plot and on_page < 2:
            continue
        said = set(forms(e))
        if e["kind"] == "character":
            said = {w for f in said for w in f.split() if len(w) > 2 and w[0].isupper()}
        for f in said:
            if not f[-1].isalpha() or "/" in f or any(c.isdigit() for c in f) or glossary.is_ordinary_word(f):
                continue
            if " " not in f and glossary.is_english(fold(f)) and not e.get("cast"):
                continue
            worth = (
                _count(f, text) + SUMMARY_WORTH * _count(f, plot) + (MAIN_WORTH if e.get("main") else 1 if e.get("cast") else 0)
            )
            if worth:
                words[f] = max(words[f], worth - e.get("cast", 0) / 1000)  # equal ones by importance in the show
    ranked = [w for w, _ in sorted(words.items(), key=lambda x: (-x[1], x[0]))]
    single = {w for w in ranked if " " not in w}
    ranked = [w for w in ranked if " " not in w or not set(w.split()) <= single]
    return {"from": "web", "entries": chosen, "prompt": ranked[:WEB_MAX]}


# --- The episode -----------------------------------------------------------------


def _pages(data: dict, eps: list) -> dict:
    """The show's entries in the form ``wiki_build.build`` reads. AniList's names, used when there is no wiki, are
    spelled as the episode spells them."""
    entries = [e for e in data["entries"] if e["kind"] != UNDECIDED]
    if not data.get("built_from"):
        return wiki_build.cast_pages([{"name": e["name"], "also": e.get("also_called", [])} for e in entries], eps)
    return {e.get("wiki_page") or e["name"]: {"kind": e["kind"], "also": e.get("also_called", [])} for e in entries}


def pick(data: dict, video: str, tracks) -> dict:
    """The names of ``video``, before it is transcribed. ``tracks`` are its English subtitles, of any kind: names may
    come from all of them (#630), but only a translation's own words are looked at (#479)."""
    tracks = [t for t in tracks if t.events]
    if not tracks:
        return _from_web(data, video)
    best = next((t for t in tracks if not t.dub_like), tracks[0])
    ep = [wiki_build.Episode([(e.start, e.end, e.text) for e in best.events], [])]
    entries = wiki_build.build(_pages(data, ep), ep)
    return {"from": "subtitles", "entries": [e for e in entries if e["kind"] != UNDECIDED or not best.dub_like]}


def with_heard(data: dict, chosen: dict, words) -> dict:
    """``chosen`` and the show's names the transcript has right. An episode with subtitles needs no more."""
    said = wiki_build.transcript_words({"words": words})
    if chosen["from"] == "subtitles" or not said:
        return chosen
    ep = wiki_build.spoken([said])
    heard = wiki_build.build_heard(_pages(data, ep), ep)
    have = {fold(e["name"]) for e in heard}  # these come with only the ways the name is said here
    return {**chosen, "entries": [*heard, *(e for e in chosen["entries"] if fold(e["name"]) not in have)]}


def store(stem: str, data: dict, chosen: dict) -> None:
    artifact_store.put_json(stem, KIND, {**chosen, "built_from": data.get("built_from")})


def stored(stem: str, data: dict) -> dict | None:
    """What was chosen for the episode, or None: nothing yet, or from another wiki."""
    found = artifact_store.get_json(stem, KIND)
    ok = isinstance(found, dict) and isinstance(found.get("entries"), list) and found.get("built_from") == data.get("built_from")
    return found if ok else None


def of_episode(stem: str, data: dict) -> list[dict]:
    """The episode's entries for a later step. One made before this was stored goes by its transcript, which needs
    neither the web nor the video."""
    found = stored(stem, data)
    if found is None:
        doc = artifact_store.get_json(stem, "words") or {}
        found = with_heard(data, {"from": "transcript", "entries": []}, doc.get("words") or [])
        if doc:
            store(stem, data, found)
    return found["entries"]
