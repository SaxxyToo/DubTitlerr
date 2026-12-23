"""Build a show's glossary from its wiki: one entry per character, place, group or term (#537).

The wiki decides who exists and how they are spelled. The translation subtitles decide which of them
matter. The stored transcript shows how the speech model mishears them. A show without subtitles is
drafted from its transcript alone (``build_heard``). Everything found is a draft for a
person to approve; nothing here changes the glossary the pipeline reads (``draft.view`` does, on approval).

An entry::

    {"name": "Misa Amane", "kind": "character", "wiki_page": "Misa Amane",
     "short_names": ["Misa", "Amane"], "also_called": ["Second Kira"], "used": 454, "episodes": 26,
     "misheard_as": [{"heard": "Amani", "means": "Amane", "times": 17, "confirmed": 20}]}

``kind`` is one of KINDS, or UNDECIDED for a word the subtitles use as a name and the wiki does not have:
it is left alone until a person says what it is. ``confirmed`` counts the times the subtitle at that moment
has the name where the transcript has the other word.

Dub captions are never read (#479): ``reftracks.references`` skips them.

    python3 -m dubtitlerr.glossary.wiki_build <glossary.json> <show dir>

writes ``drafts/<show>.json`` beside the glossary.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import sys
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass, field

import jellyfish

from dubtitlerr.core import artifact_store, reftracks, song_spans
from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.core.common import log, stop_requested
from dubtitlerr.glossary import anilist_titles, glossary, glossary_lock, glossary_verify, mine_glossary, wiki_discover

DRAFT_VERSION = 1
KINDS = ("character", "place", "group", "term")
UNDECIDED = "undecided"
# The wiki categories that list each kind. A page listed twice keeps the first kind.
CATEGORIES = {
    "character": ("Characters",),
    "place": ("Locations", "Places"),
    "group": ("Organizations", "Groups", "Factions", "Affiliations"),
    "term": (
        "Terminology", "Terms", "Magic", "Spells", "Items", "Objects", "Weapons", "Techniques", "Abilities", "Races",
        "Species", "Rules",
    ),
}  # fmt: skip
_HEADINGS = {c.casefold() for cats in CATEGORIES.values() for c in cats} | {"anime", "manga", "music", "episodes"}
_SKIP_CATEGORY = re.compile(r"galler|image|file|quote|template|stub|voice|actor|staff|real", re.I)
CATEGORY_DEPTH = 2
LISTS_TTL = 7 * 86400
PAUSE = 0.2  # seconds between wiki requests

_CODE = re.compile(r"\bS(\d{1,2})[ ._-]*E(\d{1,4})\b", re.I)
WORD = re.compile(r"[^\W\d_][\w'’-]*")
_SMALL = frozenset("the of and de von van a an to in for no".split())
_HONORIFIC = re.compile(r"-(san|sama|chan|kun|dono|sensei|senpai|tan)$")
_MACRONS = str.maketrans("āīūēōĀĪŪĒŌ", "aiueoAIUEO")
TERM_USES, TERM_EPISODES = 5, 2  # a lowercase word this common in the subtitles is one of the show's own terms
SHORT_NAME_PROOF = 5  # times a mishearing of a three-letter name must be confirmed; a longer name needs two
NEAR = 4.0  # seconds either side of a subtitle cue in which the dub says the same line


def plain(text: str) -> str:
    """The text without accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def fold(text: str) -> str:
    """The key names are compared by: no accents, no case, straight apostrophes."""
    return plain(text).casefold().replace("’", "'")


def base(word: str) -> str:
    """The word without a possessive ending."""
    return re.sub(r"'s$|'$", "", word.replace("’", "'"))


def _untitled(page: str) -> str:
    """'Watari (film)' -> 'Watari'."""
    return re.sub(r"\s*\([^)]*\)", "", page).strip()


def _single(name: str) -> bool:
    return " " not in name


# --- The wiki's lists -----------------------------------------------------------------------------


def _ask(api: str, query: str) -> dict:
    """One wiki request, tried three times. Raises when the wiki does not answer: a partial list would
    silently drop characters."""
    for attempt in range(3):
        time.sleep(PAUSE * (1 + 10 * attempt))
        try:
            return glossary_verify._http_json(api + "?action=query&format=json&" + query)
        except Exception:
            if attempt == 2:
                raise
    raise AssertionError("unreachable")


def _members(api: str, category: str, depth: int, seen: set) -> list[str]:
    if category in seen:
        return []
    seen.add(category)
    pages: list[str] = []
    more = ""
    while True:
        query = "list=categorymembers&cmlimit=500&cmtype=page%7Csubcat&cmtitle=" + urllib.parse.quote("Category:" + category)
        answer = _ask(api, query + more)
        for m in answer.get("query", {}).get("categorymembers", []):
            title = m["title"]
            if m["ns"] == 14:
                if depth and not _SKIP_CATEGORY.search(title):
                    pages += _members(api, title.split(":", 1)[1], depth - 1, seen)
            elif m["ns"] == 0 and "/" not in title and not title.lower().startswith("list of"):
                pages.append(title)
        token = answer.get("continue", {}).get("cmcontinue")
        if not token:
            return pages
        more = "&cmcontinue=" + urllib.parse.quote(token)


def wiki_pages(api: str) -> dict:
    """{page title: {"kind", "also": [redirects]}} of every page in the wiki's lists."""
    pages: dict = {}
    for kind, categories in CATEGORIES.items():
        seen: set = set()
        for category in categories:
            for title in _members(api, category, CATEGORY_DEPTH, seen):
                pages.setdefault(title, {"kind": kind, "also": []})
    titles = list(pages)
    for i in range(0, len(titles), 40):
        query = "prop=redirects&rdlimit=500&rdnamespace=0&titles=" + urllib.parse.quote("|".join(titles[i : i + 40]))
        more = ""
        while True:
            answer = _ask(api, query + more)
            for page in answer.get("query", {}).get("pages", {}).values():
                if page.get("title") in pages:
                    pages[page["title"]]["also"] += [r["title"] for r in page.get("redirects", [])]
            token = answer.get("continue", {}).get("rdcontinue")
            if not token:
                break
            more = "&rdcontinue=" + urllib.parse.quote(token)
    return pages


def _cache(show: str, what: str) -> str:
    return os.path.join(glossary_verify.CACHE_DIR, re.sub(r"[^A-Za-z0-9]+", "_", show) + f"_{what}.json")


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("version") == DRAFT_VERSION else {}
    except (OSError, ValueError):
        return {}  # missing, unreadable or older: it is made again


def _write(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps({"version": DRAFT_VERSION, **data}, ensure_ascii=False, indent=1)
    atomic_write_bytes(path, text.encode("utf-8"))


def cached_pages(api: str, show: str) -> dict:
    """wiki_pages, kept for a week. When the wiki does not answer, the last complete copy is used."""
    path = _cache(show, "wiki_lists")
    old = _read(path)
    if old.get("api") == api and time.time() - old.get("at", 0) < LISTS_TTL:
        return old["pages"]
    try:
        pages = wiki_pages(api)
    except Exception as e:  # noqa: BLE001 -- any failure to fetch is answered the same way
        log(f"wiki build: {show}: the wiki's lists could not be read ({type(e).__name__})")
        return old["pages"] if old.get("api") == api else {}
    if pages:
        _write(path, {"api": api, "at": time.time(), "pages": pages})
    return pages


# --- What the show says ---------------------------------------------------------------------------


@dataclass
class Episode:
    """``cues``: the translation subtitles, ``words``: the raw transcript; both as (start, end, text). ``code``: "S01E03"."""

    cues: list = field(default_factory=list)
    words: list = field(default_factory=list)
    code: str = ""


def transcript_words(doc) -> list:
    """The stored transcript's words. The speech model returns pieces: one without a leading space continues
    the word before it."""
    out: list = []
    for w in (doc or {}).get("words") or []:
        text = str(w.get("text") or "")
        if out and text and not text[0].isspace():
            out[-1][1], out[-1][2] = w.get("end"), out[-1][2] + text
        elif text.strip():
            out.append([w.get("start"), w.get("end"), text])
    return [(a, b, t.strip()) for a, b, t in out if a is not None and b is not None]


def earlier_pages(api: str, pages: dict, cfg: dict) -> dict:
    """``pages`` plus the names of the show's earlier glossary that have a wiki page outside its lists. They
    still need to be said to become entries."""
    listed = {fold(_untitled(t)) for page, meta in pages.items() for t in [page, *meta.get("also", [])]}
    ask = [n for n in dict.fromkeys([*(cfg.get("names") or []), *(cfg.get("phrases") or [])]) if fold(n) not in listed]
    ask = [n for n in ask if len(n) > 3 and n[0].isupper() and "|" not in n and not glossary.is_ordinary_word(n)]
    out = dict(pages)
    for i in range(0, len(ask), 40):
        try:
            query = _ask(api, "redirects=1&titles=" + urllib.parse.quote("|".join(ask[i : i + 40]))).get("query", {})
        except Exception as e:  # noqa: BLE001 - the lists alone still make a draft
            log(f"wiki build: earlier names not looked up ({type(e).__name__})")
            break
        came_from = {r["to"]: r["from"] for r in query.get("redirects", [])}
        for page in query.get("pages", {}).values():
            title = page.get("title", "")
            if "missing" in page or page.get("ns", 0) != 0 or title in out or "/" in title or title.startswith("List of"):
                continue
            asked = came_from.get(title)
            out[title] = {"kind": "term", "also": [asked] if asked and fold(asked) != fold(title) else []}
    return out


def episodes(show: str, show_dir: str, transcripts: list | None = None) -> list[Episode]:
    """Every episode's subtitles and transcript; ``transcripts`` also collects those without subtitles.

    Reading subtitles means reading the whole video, so the cues are kept under WIKI_CACHE_DIR and a video is
    read once; the cache is saved after each one, so a stopped run goes on where it was."""
    path = _cache(show, "subtitle_cues")
    seen = _read(path).get("episodes", {})
    out = []
    for folder, dirs, files in os.walk(show_dir):
        dirs[:] = sorted(d for d in dirs if d.lower() not in mine_glossary.EXTRA_DIRS)
        for name in sorted(files):
            if not name.lower().endswith((".mkv", ".mp4", ".m4v")) or mine_glossary.SKIP_FILE_RE.search(name):
                continue
            video = os.path.join(folder, name)
            words = transcript_words(artifact_store.get_json(os.path.splitext(video)[0], "words"))
            key = os.path.relpath(video, show_dir)
            try:
                st = os.stat(video)
            except OSError:
                continue
            stamp = [st.st_size, int(st.st_mtime), bool(words)]  # with a transcript, dub captions are also told by their words
            if seen.get(key, {}).get("stamp") != stamp and not stop_requested():
                tracks = reftracks.references(video, sample_text=" ".join(w[2] for w in words) or None)
                cues = [[e.start, e.end, e.text] for e in tracks[0].events] if tracks else []
                if cues:  # none found, or a failed read, is asked again
                    seen[key] = {"stamp": stamp, "cues": cues}
                    _write(path, {"episodes": seen})
            cues = seen.get(key, {}).get("cues", [])
            if transcripts is not None and words:
                transcripts.append(words)
            if cues:
                code = _CODE.search(name)
                out.append(Episode([tuple(c) for c in cues], words, f"S{int(code[1]):02d}E{int(code[2]):02d}" if code else ""))
    return out


def _sung(eps: list[Episode]) -> set:
    """The cue texts that are song lyrics: romaji, or the same line in episode after episode. A short cue
    must also hold no English word (two words) or look like romaji (one): people do say "Cyberpsycho!" again
    and again."""
    seen: dict = collections.defaultdict(set)
    for i, ep in enumerate(eps):
        for _start, _end, text in ep.cues:
            seen[text].add(i)
    out = set()
    for text, where in seen.items():
        words = song_spans.tokens(text)
        if len(words) == 2:
            foreign = not any(map(glossary.is_ordinary_word, words))
        else:
            foreign = len(words) > 2 or all(map(song_spans._romaji_shaped, words))
        if (len(where) > 2 and foreign) or song_spans.is_lyric_shaped(text):
            out.add(text)
    return out


class _Usage:
    """How the subtitles write each word."""

    def __init__(self, eps: list[Episode]):
        self.capital: collections.Counter = collections.Counter()
        self.inside: collections.Counter = collections.Counter()  # with a capital, not first in its sentence
        self.lower: collections.Counter = collections.Counter()
        self.spoken: collections.Counter = collections.Counter()  # lowercase, outside the songs
        self.lower_in: dict = collections.defaultdict(set)
        self.lower_written: dict = collections.defaultdict(collections.Counter)
        self.where: dict = collections.defaultdict(set)
        self.written: dict = collections.defaultdict(collections.Counter)
        self.exact: collections.Counter = collections.Counter()
        self.texts = []
        self.codes = [ep.code for ep in eps]
        sung = _sung(eps)
        for i, ep in enumerate(eps):
            for _start, _end, text in ep.cues:
                for sentence in re.split(r"[.!?…]+|\n", text.replace("\\N", " ")):
                    for n, m in enumerate(WORD.finditer(sentence)):
                        word = base(m[0])
                        key = fold(word)
                        self.exact[word] += 1
                        if word[:1].isupper():
                            self.capital[key] += 1
                            self.inside[key] += n > 0
                            self.where[key].add(i)
                            self.written[key][word] += 1
                        else:
                            self.lower[key] += 1
                            if text not in sung:
                                self.spoken[key] += 1
                                self.lower_in[key].add(i)
                                self.lower_written[key][word] += 1
            self.texts.append(" ".join(fold(" ".join(t.replace("\\N", " ").split())) for _s, _e, t in ep.cues))

    def spelling(self, name: str) -> str:
        """The wiki's spelling as subtitles write it: no long-vowel marks, and no other accent the subtitles
        leave out."""

        def one(m):
            word = m[0].translate(_MACRONS)
            bare = plain(word)
            return bare if self.exact[base(bare)] > self.exact[base(word)] else word

        return WORD.sub(one, name)

    def is_name(self, word: str, character: bool = False) -> bool:
        """Used as a name: an English word must be written with a capital inside sentences, and mostly so. A
        ``character`` whose own page has exactly this title ("Rebecca") needs less, if it is never in lowercase."""
        key = fold(word)
        if not glossary.is_english(key):
            return self.capital[key] >= 1
        if character and self.capital[key] >= 3 and self.inside[key] and not self.lower[key]:
            return True
        return self.inside[key] >= 3 and self.lower[key] <= 0.25 * (self.capital[key] + self.lower[key])

    def phrase(self, name: str) -> tuple[int, set]:
        pattern = re.compile(r"(?<!\w)" + re.escape(fold(name)) + r"(?!\w)")
        counts = [len(pattern.findall(t)) for t in self.texts]
        return sum(counts), {i for i, n in enumerate(counts) if n}


# --- Entries --------------------------------------------------------------------------------------


def _short_names(name: str, kind: str) -> list[str]:
    """The given name and surname of a character. An English word counts only beside a name that is not one:
    Light Yagami has both, Demon King has none."""
    words = name.split()
    if kind != "character" or not 1 < len(words) < 4 or "'s" in name:
        return []
    parts = [w for w in words if len(base(w)) > 2 and w.casefold() not in _SMALL]
    english = [w for w in parts if glossary.is_ordinary_word(w)]  # "Light", not "Reggie"
    return [w for w in parts if w not in english or (len(words) == 2 and len(english) == 1)]


def show_people(show: str, anilist_id: int | None = None) -> list[dict]:
    """The show's characters as AniList has them, kept for a week. Without an answer the last copy is used, so an
    entry does not lose its details and get them back; [] when there is none."""
    path = _cache(show, "people")
    old = _read(path)
    if old.get("anilist_id") == anilist_id and time.time() - old.get("at", 0) < LISTS_TTL:
        return old["people"]
    year = re.search(r"\((\d{4})\)", show)
    name, aired = anilist_titles.search_name(show), int(year[1]) if year else None
    media, how = anilist_titles.resolve(name, aired, explicit_id=anilist_id)
    if how == "no-match":  # a folder name loses punctuation; AniDB's title list has it
        media, how = anilist_titles.resolve(name, aired, aliases=wiki_discover.anidb_titles(name))
    found = anilist_titles.people(media["id"]) if media else []
    if found:
        _write(path, {"anilist_id": anilist_id, "at": time.time(), "people": found})
        return found
    return old.get("people", []) if old.get("anilist_id") == anilist_id else []


def with_people(pages: dict, people: list[dict]) -> dict:
    """``pages`` with what AniList knows of each character: its other names join the page's redirects, so
    "Okarun" is known to be Ken Takakura, and ``about`` holds the role, gender and who it is. A title that is one
    ordinary word ("General") names nobody and is left out.

    A page and a person are one when a full name of either is a full name of the other, in any order."""

    def keys(names):
        return {" ".join(sorted(_short_vowels(fold(_untitled(n))).split())) for n in names}

    out = {t: dict(m) for t, m in pages.items()}
    by_name: dict = {}
    for title, meta in out.items():
        if meta["kind"] == "character":
            for k in keys([title, *meta.get("also", [])]):
                by_name.setdefault(k, title)
    for person in people:
        title = next((by_name[k] for k in sorted(keys([person["name"]])) + sorted(keys(person["also"])) if k in by_name), None)
        if title is None or "about" in out[title]:
            continue
        have = keys([title, *out[title].get("also", [])])
        out[title]["also"] = [
            *out[title].get("also", []),
            *(a for a in person["also"] if not keys([a]) & have and not glossary.is_ordinary_word(a)),
        ]
        out[title]["about"] = {k: person[k] for k in ("role", "gender", "who") if person.get(k)}
    return out


def _things(pages: dict, usage: _Usage) -> list[dict]:
    """One record per thing on the wiki. Two pages of one name (a film's version of a character) are one."""
    out: dict = {}
    for page, meta in pages.items():
        name = usage.spelling(_untitled(page))
        possessive = re.search(r"['’]s ", name)  # "Light's watch", "Kira's Kingdom": about a thing, not its name
        if (
            not name
            or name.casefold() in _HEADINGS
            or name.casefold().endswith(" characters")
            or (possessive and meta["kind"] != "place")
        ):
            continue
        also = []
        for other in meta.get("also", []):
            alias = usage.spelling(_untitled(other))
            swapped = sorted(fold(alias).split()) == sorted(fold(name).split())  # "Yagami Light"
            if alias and not swapped and fold(alias) not in map(fold, also):
                also.append(alias)
        same = out.get(fold(name))
        if same:
            same["also"] += [a for a in also if a not in same["also"]]
            same["page"] = min(same["page"], page, key=len)
            same["about"] = same["about"] or meta.get("about", {})
        else:
            out[fold(name)] = {
                "name": name,
                "kind": meta["kind"],
                "page": page,
                "also": also,
                "parts": _short_names(name, meta["kind"]),
                "about": meta.get("about", {}),
            }
    return list(out.values())


def _owners(things: list[dict]) -> dict:
    """{form: names of the things it stands for}. A page or redirect of exactly that name comes before a page
    that only has it as a given name: "Lucy" is who the wiki sends you to, not every Lucy it has."""
    out: dict = {}
    for level in ("name", "also", "parts"):
        found: dict = collections.defaultdict(set)
        for t in things:
            for form in [t["name"]] if level == "name" else t[level]:
                found[fold(form)].add(t["name"])
        for form, names in found.items():
            out.setdefault(form, names)
    return collections.defaultdict(set, out)


def _used(thing: dict, usage: _Usage, owners: dict) -> dict | None:
    """The thing's entry when the subtitles use it, else None. A surname two characters share is no evidence
    for either."""
    said, count, where = [], 0, set()
    for form in dict.fromkeys([thing["name"], *thing["also"], *thing["parts"]]):
        own = form == thing["name"] or owners[fold(form)] == {thing["name"]}
        if _single(form):
            if usage.is_name(form, thing["kind"] == "character" and form == thing["name"]):
                said.append(form)
                if own:
                    count += usage.capital[fold(form)]
                    where |= usage.where[fold(form)]
        else:
            n, eps = usage.phrase(form)
            if n >= (1 if thing["kind"] == "character" else 2):
                said.append(form)
                count += n
                where |= eps
    title = fold(thing["name"])
    if thing["kind"] == "term" and _single(title) and not _ordinary(title) and usage.spoken[title] > count:
        thing = {**thing, "name": thing["name"].lower()}  # the wiki titles every page with a capital: "Automail"
        said = [thing["name"], *(f for f in said if fold(f) != title)]
        count += usage.spoken[title]
        where |= usage.lower_in[title]
    if not any(not _single(f) or f == thing["name"] or owners[fold(f)] == {thing["name"]} for f in said):
        return None
    entry = {"name": thing["name"], "kind": thing["kind"], "wiki_page": thing["page"], "used": count, "episodes": len(where)}
    short = [f for f in said if f in thing["parts"]]
    also = [f for f in said if f != thing["name"] and f not in thing["parts"]]
    seen = sorted({usage.codes[i] for i in where} - {""})
    more = {"short_names": short, "also_called": also, "in": seen, **thing.get("about", {})}
    return {**entry, **{k: v for k, v in more.items() if v}}


def forms(entry: dict) -> list[str]:
    """Every way the entry's name is written."""
    return [entry["name"], *entry.get("short_names", []), *entry.get("also_called", [])]


# "BooTuber" and "BDs" are words; "GIYUsTOMIOKA" and "IbaraKi" are two lines run together or a misread picture.
_WELL_FORMED = re.compile(r"(?:[A-Z]?[^\WA-Z\d_]+|(?:[A-Z][^\WA-Z\d_]{2,})+|[A-Z]{2,5}s?)")
_STUTTER = re.compile(r"^(?:(\w{1,4})-)+(?=\1)")


def _short_vowels(word: str) -> str:
    """'kyoujurou' and 'kyojuro' are one name: a long vowel is written either way."""
    return re.sub(r"ou|oo|oh(?![aeiou])", "o", word).replace("uu", "u")


def _same_word(key: str, taken: set, short: set) -> bool:
    """The word is a known name or an ordinary word in other clothes: an honorific, a stutter, a plural, a
    long vowel written out."""
    bare = _HONORIFIC.sub("", key)
    stem = _STUTTER.sub("", bare)
    if (bare != key or stem != bare) and glossary.is_ordinary_word(stem):
        return True
    variants = {bare, stem, key + "s", key[:-1] if key.endswith("s") else key, key}
    return bool(variants & taken) or bool({_short_vowels(v) for v in variants} & short)


def _undecided(entries: list[dict], usage: _Usage, shared: set = frozenset()) -> list[dict]:
    """Words the subtitles use as names and the wiki's lists do not have, or have for several people
    (``shared``) with nothing to say which one is meant."""
    taken = {fold(w) for e in entries for f in forms(e) for w in f.split()}
    short = {_short_vowels(w) for w in taken}
    out = []
    for key, n in usage.capital.items():
        word = usage.written[key].most_common(1)[0][0].strip("-")
        if n < 2 or len(key) < 3 or not usage.inside[key] or usage.lower[key] > 0.25 * n:
            continue
        if _same_word(fold(word), taken, short) or not all(_WELL_FORMED.fullmatch(p) for p in re.split(r"[-'’]", word) if p):
            continue
        if "'" in key or key.endswith("-") or word.isupper():
            continue
        if glossary.is_english(key) and not (key in shared and usage.is_name(key)):
            continue
        out.append({"name": word, "kind": UNDECIDED, "used": n, "episodes": len(usage.where[key])})
    return out


_ENDINGS = ("ness", "less", "able", "ish", "ing", "ers", "er", "ed", "es", "ly", "s", "y")


def _ordinary(word: str) -> bool:
    """An English word, or one with an ending the word list leaves out ("doin", "flatlined")."""
    if glossary.is_ordinary_word(word) or glossary.is_ordinary_word(word + "g"):
        return True
    stems = (word[: -len(e)] for e in _ENDINGS if word.endswith(e) and len(word) > len(e) + 2)
    return any(glossary.is_ordinary_word(s + end) for s in stems for end in ("", "e", "y"))


_FUNCTION_WORDS = frozenset("i it is you we he she they that what in on to of a the do did not be l ll ve re".split())


def _misread(key: str, taken: set) -> bool:
    """A piece of text that is no word: a capital I read as l ("ltadori"), two words run together ("itis"), a
    fragment, or a sound ("ohohoh")."""
    if len(key) < 4 or re.fullmatch(r"(\w{1,3}?)\1+", key) or (key[0] == "l" and "i" + key[1:] in taken):
        return True
    return any(key[:n] in _FUNCTION_WORDS and key[n:] in _FUNCTION_WORDS for n in range(1, len(key)))


def _terms(entries: list[dict], usage: _Usage) -> list[dict]:
    """Words the show made up and writes in lowercase ("cyberware"): no list has them and no capital marks them."""
    taken = {fold(w) for e in entries for f in forms(e) for w in f.split()}
    out = []
    for key, n in usage.spoken.items():
        if n < TERM_USES or len(usage.lower_in[key]) < TERM_EPISODES or "'" in key or key in taken:
            continue
        if _misread(key, taken):
            continue
        if _ordinary(key) or all(map(_ordinary, key.split("-"))) or usage.capital[key] > n:
            continue
        word = usage.lower_written[key].most_common(1)[0][0]
        out.append({"name": word, "kind": "term", "used": n, "episodes": len(usage.lower_in[key])})
    return out


def _sounds_like(heard: str, name: str) -> bool:
    if jellyfish.jaro_winkler_similarity(heard, name) >= 0.82:
        return True
    if jellyfish.levenshtein_distance(heard, name) <= max(1, len(name) // 4):
        return True
    return heard[0] == name[0] and jellyfish.metaphone(heard) == jellyfish.metaphone(name)


def _run_together(heard: str, name: str) -> bool:
    """'jufa' or 'tau-fa' for a name of two words, 'ju fa' or 'tao fa'."""
    run = name.replace(" ", "")
    return abs(len(heard) - len(run)) <= 1 and _sounds_like(heard.replace("-", ""), run)


def _spelled(ways: collections.Counter, key: str) -> str:
    """How the transcript mostly writes the word ``key`` stands for, with a capital."""
    word = ways.most_common(1)[0][0] if ways else key
    return word[:1].upper() + word[1:]


def _mishearings(entries: list[dict], pages: dict, usage: _Usage, eps: list[Episode]) -> dict:
    """{heard: (name, confirmed, times)}: words the transcript has where the subtitle has a name.

    A word is never one when it is an ordinary English word, is in the wiki's lists or is used by the subtitles
    themselves: it may be somebody else. A first name the word list happens to know ("Conan") can be one. A name
    of two words is also looked for run together ("Jufa" for Ju Fa)."""
    targets, joined = {}, {}
    for e in entries:
        for form in [e["name"], *e.get("short_names", []), *e.get("also_called", [])]:
            english_ok = e["kind"] == "character" and form not in e.get("also_called", [])
            if e["kind"] != UNDECIDED and _single(form) and len(form) > 2:
                if english_ok or form.islower() or not glossary.is_english(fold(form)):
                    targets[fold(form)] = form
            elif e["kind"] != UNDECIDED and len(form.split()) == 2 and len(form) > 4:
                joined[fold(form)] = form
    listed = {fold(base(w)) for page, meta in pages.items() for t in [page, *meta.get("also", [])] for w in WORD.findall(t)}
    pairs: dict = collections.defaultdict(collections.Counter)
    times: collections.Counter = collections.Counter()
    as_heard: dict = collections.defaultdict(collections.Counter)  # an accent in it must match when it is applied
    for ep in eps:
        words = [(start, base(re.sub(r"^\W+|\W+$", "", text))) for start, _end, text in ep.words]
        times.update(fold(w) for _s, w in words)
        for _s, w in words:
            as_heard[fold(w)][w] += 1
        for start, end, text in ep.cues:
            written = {fold(base(w)): w for w in WORD.findall(text)}
            named = {k for k, w in written.items() if k in targets and (w[:1].isupper() or targets[k].islower())}
            line = fold(text)
            together = {n for n in joined if n in line}
            if not named and not together:
                continue
            near = {(round(s, 1), w) for s, w in words if start - NEAR <= s <= end + NEAR}
            said = {fold(w) for _s, w in near}
            for _s, word in near:
                key = fold(word)
                if len(key) < 3 or key in listed or usage.capital[key] or usage.lower[key] or glossary.is_ordinary_word(key):
                    continue
                runs = [n for n in together if _run_together(key, n)]
                for name in runs or named - said:
                    cased = runs or word[:1].isupper() or (targets[name].islower() and abs(len(key) - len(name)) <= 2)
                    if cased and (runs or _sounds_like(key, name)):
                        pairs[key][name] += 1
    out = {}
    for heard, names in pairs.items():
        name, n = names.most_common(1)[0]
        proof = SHORT_NAME_PROOF if min(len(name), len(heard)) < 4 else 2
        if n >= proof and n >= 0.7 * sum(names.values()):
            out[_spelled(as_heard[heard], heard)] = (targets.get(name) or joined[name], n, times[heard])
    return out


# A show without translation subtitles has only its transcript to go by (#558). Measured on 11 shows with their
# subtitles hidden: of 77 words found this way, 62 were the right name and 12 a wrong one.
HEARD_TIMES = 5
HEARD_ALIKE = 0.88
HEARD_LEAD = 0.02  # how much better the best name must fit than the next


def spoken(eps: list[list]) -> list[Episode]:
    """Transcripts as episodes: each sentence stands in for a subtitle."""
    out = []
    for words in eps:
        cues, line = [], []
        for start, end, text in words:
            line.append((start, end, text))
            if text[-1:] in ".?!\u2026" or len(line) >= 25:
                cues.append((line[0][0], line[-1][1], " ".join(t for _s, _e, t in line)))
                line = []
        if line:
            cues.append((line[0][0], line[-1][1], " ".join(t for _s, _e, t in line)))
        out.append(Episode(cues, []))
    return out


def _unknown(usage: _Usage, pages: dict) -> dict:
    """{word: times}: words the transcript keeps writing as a name that are neither English nor on the wiki."""
    listed = {fold(base(w)) for page, meta in pages.items() for t in [page, *meta.get("also", [])] for w in WORD.findall(t)}
    out = {}
    for key, n in usage.capital.items():
        bare = _HONORIFIC.sub("", key)
        plural = key.endswith("s") and key[:-1] in listed
        if n < HEARD_TIMES or len(key) < 4 or "'" in key or bare in listed or plural or glossary.is_ordinary_word(key):
            continue
        if usage.lower[key] <= 0.1 * n and usage.inside[key] >= 0.2 * n:
            out[key] = n
    return out


def _closest(heard: str, names: dict, said: set) -> str | None:
    """The one name ``heard`` sounds like, or None when none does or two do. A name the transcript also has
    right, or one that sounds the same, fits better."""
    fits = []
    for name in names:
        if _sounds_like(heard, name):
            same_sound = jellyfish.metaphone(heard) == jellyfish.metaphone(name)
            fits.append((jellyfish.jaro_winkler_similarity(heard, name) + 0.03 * (name in said) + 0.03 * same_sound, name))
    fits.sort(reverse=True)
    if not fits or fits[0][0] < HEARD_ALIKE or (len(fits) > 1 and fits[0][0] - fits[1][0] < HEARD_LEAD):
        return None
    return fits[0][1]


def build_heard(pages: dict, eps: list[Episode]) -> list[dict]:
    """The entries of a show without subtitles, from ``spoken`` episodes.

    The wiki's names the transcript has right are in. A name it never has right ("Freeran" for Frieren) is in
    because of what it is heard as; each such word is a mishearing for a person to confirm. What is left over is
    listed as undecided, so nothing changes it."""
    usage = _Usage(eps)
    things = _things(pages, usage)
    owners = _owners(things)
    entries = {t["name"]: e for t in things if (e := _used(t, usage, owners))}
    said = {fold(f) for e in entries.values() for f in forms(e)}
    names = {}
    for t in things:
        for form in [t["name"], *t["also"], *t["parts"]] if t["kind"] != "term" else []:
            if _single(form) and len(form) > 3 and not glossary.is_ordinary_word(form) and owners[fold(form)] == {t["name"]}:
                names.setdefault(fold(form), (form, t))
    left = []
    for heard, times in sorted(_unknown(usage, pages).items()):
        name = _closest(heard, names, said)
        if name is None:
            word = usage.written[heard].most_common(1)[0][0]
            left.append({"name": word, "kind": UNDECIDED, "used": times, "episodes": len(usage.where[heard])})
            continue
        form, t = names[name]
        entry = entries.setdefault(
            t["name"], {"name": t["name"], "kind": t["kind"], "wiki_page": t["page"], "used": 0, "episodes": 0, **t["about"]}
        )
        if form != t["name"] and form not in forms(entry):
            entry.setdefault("short_names" if form in t["parts"] else "also_called", []).append(form)
        entry.setdefault("misheard_as", []).append(
            {"heard": _spelled(usage.written[heard], heard), "means": form, "times": times, "confirmed": 0}
        )
    return _in_order([*entries.values(), *left])


HEARD_ONLY_TIMES = 2  # times the transcripts must have a wiki name the subtitles never write


def _split_names(names: dict, eps: list[Episode]) -> dict:
    """{(two words as heard, name): times}: one name the speech model wrote as two words, "Kuro Rushi".

    Both words have a capital. When both are ordinary words they must spell the name exactly ("Judge Man" for
    Judgeman); otherwise a near miss counts too."""
    found: collections.Counter = collections.Counter()
    longer = {n for n in names if len(n) > 5}
    for ep in eps:
        for _start, _end, text in ep.cues:
            words = [m[0] for m in WORD.finditer(text)]
            for a, b in zip(words, words[1:]):
                if not (a[0].isupper() and b[0].isupper()) or len(a) < 2 or len(b) < 2:
                    continue
                if fold(a) in names or fold(base(b)) in names:
                    continue  # the name itself beside another word
                run = fold(a) + fold(base(b))
                near = [run] if run in longer else []
                if not near and not (glossary.is_english(fold(a)) and glossary.is_english(fold(base(b)))):
                    alike = (n for n in longer if n[0] == run[0] and abs(len(n) - len(run)) <= 2)
                    near = [n for n in alike if jellyfish.jaro_winkler_similarity(run, n) >= 0.93]
                if len(near) == 1:
                    found[f"{a} {base(b)}", near[0]] += 1
    return found


def _only_heard(things: list[dict], owners: dict, entries: list[dict], eps: list[Episode]) -> list[dict]:
    """Entries for the wiki's names that the dub says and the subtitles do not: a different translation, or an
    episode without subtitles. ``eps`` are ``spoken`` transcripts."""
    usage = _Usage(eps)
    have = {e["name"] for e in entries}
    known = {fold(f) for e in entries for f in forms(e)} | {fold(m["heard"]) for e in entries for m in e.get("misheard_as", [])}
    missing = [t for t in things if t["name"] not in have and t["name"].lower() not in have]
    out: dict = {}
    names = {}
    for t in missing:
        entry = _used(t, usage, owners)
        plain_word = _single(t["name"]) and glossary.is_ordinary_word(t["name"])
        if entry and entry["used"] >= HEARD_ONLY_TIMES and not plain_word:
            out[t["name"]] = entry
        for form in [t["name"], *t["also"], *t["parts"]]:
            if _single(form) and fold(form) not in known and owners[fold(form)] == {t["name"]}:
                names[fold(form)] = (form, t)
    split: dict = collections.defaultdict(collections.Counter)
    for (heard, name), times in _split_names(names, eps).items():
        split[name][heard] += times
    for name, ways in split.items():
        if sum(ways.values()) < HEARD_ONLY_TIMES:
            continue
        form, t = names[name]
        entry = out.setdefault(
            t["name"],
            {"name": t["name"], "kind": t["kind"], "wiki_page": t["page"], "used": 0, "episodes": 0, **t["about"]},
        )
        if form not in forms(entry):
            entry.setdefault("short_names" if form in t["parts"] else "also_called", []).append(form)
        entry["misheard_as"] = [{"heard": h, "means": form, "times": n, "confirmed": 0} for h, n in ways.most_common()]
    return list(out.values())


def _in_order(entries: list[dict]) -> list[dict]:
    for e in entries:
        if "misheard_as" in e:
            e["misheard_as"].sort(key=lambda m: (-m["times"], m["heard"]))
    order = (*KINDS, UNDECIDED)
    return sorted(entries, key=lambda e: (order.index(e["kind"]), -e["used"], e["name"]))


def build(pages: dict, eps: list[Episode], said: list[Episode] | None = None) -> list[dict]:
    """The show's entries: by kind, then most used first. ``said`` is every transcript, as ``spoken`` episodes."""
    usage = _Usage(eps)
    things = _things(pages, usage)
    owners = _owners(things)
    entries = [e for e in (_used(t, usage, owners) for t in things) if e]
    entries += _terms(entries, usage)
    entries += _undecided(entries, usage, {f for f, names in owners.items() if len(names) > 1})
    for heard, (name, confirmed, times) in _mishearings(entries, pages, usage, eps).items():
        for e in entries:  # a surname two characters share is filed under the first, most used one
            if e["kind"] != UNDECIDED and fold(name) in map(fold, forms(e)):
                row = {
                    "heard": heard[0].lower() + heard[1:] if name.islower() else heard,
                    "means": name,
                    "times": times,
                    "confirmed": confirmed,
                }
                e.setdefault("misheard_as", []).append(row)
                break
    if said:
        entries += _only_heard(things, owners, entries, said)
    return _in_order(entries)


# --- Draft ----------------------------------------------------------------------------------------


def draft_path(gloss_path: str) -> str:
    folder, name = os.path.split(gloss_path)
    return os.path.join(folder, "drafts", name)


def wiki_doubt(entries: list[dict], show: str, api: str) -> dict:
    """{} when the wiki knows the show, else {"better_wiki": api or None}: most of the names the subtitles use
    are not on it, so it is likely a stub or another show's. A person decides; the wiki is not switched here."""
    used: collections.Counter = collections.Counter()
    for e in entries:
        used[e["kind"] == UNDECIDED] += e["used"]
    if used[True] <= used[False]:
        return {}
    better = [c["api"] for c in wiki_discover.discover(show) if c["api"] != api and wiki_discover.big_enough(c)]
    return {"better_wiki": better[0] if better else None}


KEEP_SHARE = 0.8  # a draft made from more episodes than this allows for is better than what could be made now


def _better_draft(gloss_path: str, api: str, episodes: int, heard_only: bool) -> str:
    """Why the draft on disk should stay, or "". A folder with fewer episodes than it was made from (some removed,
    a share half mounted, a test copy) would drop the names only the others have."""
    from dubtitlerr.glossary import draft  # it imports this module

    found = draft.load(gloss_path)
    old = found[1] if found else {}
    if not old.get("entries") or old.get("wiki") != api:
        return ""  # nothing to lose, or a person chose another wiki
    if heard_only and not old.get("heard_only"):
        return "kept: made with subtitles, and none can be read now"
    if episodes < KEEP_SHARE * (old.get("episodes") or 0):
        return f"kept: made from {old['episodes']} episodes, {episodes} now"
    return ""


def run(gloss_path: str, show_dir: str) -> dict:
    """Write the show's draft; returns a report of counts."""
    try:
        with open(gloss_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        return {"note": f"load-failed: {type(e).__name__}"}
    show = cfg.get("show") or os.path.basename(gloss_path)[:-5]
    api = glossary_verify.resolve_wiki(show, cfg.get("wiki"))
    pages = cached_pages(api, show) if api else {}
    if not pages:
        return {"show": show, "wiki": api, "note": "no wiki lists"}
    pages = with_people(earlier_pages(api, pages, cfg), show_people(show, cfg.get("anilist_id")))
    transcripts: list = []
    eps = episodes(show, show_dir, transcripts)
    if stop_requested():  # half the subtitles may be unread: not the time to decide there are none
        return {"show": show, "wiki": api, "note": "stopped"}
    heard_only = not eps
    if heard_only:
        eps = spoken(transcripts)
    if not eps:
        return {"show": show, "wiki": api, "pages": len(pages), "note": "no translation subtitles and no transcript"}
    if kept := _better_draft(gloss_path, api, len(eps), heard_only):
        log(f"wiki build: {show}: {kept}")
        return {"show": show, "wiki": api, "episodes": len(eps), "note": kept}
    entries = build_heard(pages, eps) if heard_only else build(pages, eps, spoken(transcripts))
    doubt = wiki_doubt(entries, show, api)
    if doubt:
        log(f"wiki build: {show}: most names in the subtitles are not on {api}; better: {doubt['better_wiki'] or 'none found'}")
    from dubtitlerr.glossary import draft  # it imports this module

    with glossary_lock.locked(gloss_path, "wiki-build") as got:  # a person may be deciding on the page right now
        if not got:
            return {"show": show, "wiki": api, "note": "glossary busy"}
        made = {"version": DRAFT_VERSION, "show": show, "wiki": api, "episodes": len(eps), **doubt}
        made |= {"heard_only": True} if heard_only else {}
        made["entries"] = entries
        draft.save(gloss_path, {**made, **draft.carried(gloss_path)})
    counts = collections.Counter(e["kind"] for e in entries)
    heard = sum(len(e.get("misheard_as", [])) for e in entries)
    return {"show": show, "wiki": api, "pages": len(pages), "episodes": len(eps), **counts, "misheard": heard, **doubt}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Draft a show's glossary from its wiki.")
    ap.add_argument("glossary")
    ap.add_argument("show_dir")
    a = ap.parse_args(argv)
    log("wiki build: " + json.dumps(run(a.glossary, a.show_dir), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
