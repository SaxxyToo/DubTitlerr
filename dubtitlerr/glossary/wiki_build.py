"""Build a show's glossary from the web: one entry per character, place, group or term (#537, #645).

The wiki decides who exists and how they are spelled; AniList finds the right wiki, says who the main characters are,
and stands in when there is no wiki. No video is opened, so everybody gets the same glossary whatever they own. What
one episode uses of it is ``episode_names``'s to say, with ``build`` (from subtitles) and ``build_heard`` (from a
transcript).

An entry::

    {"name": "Misa Amane", "kind": "character", "wiki_page": "Misa Amane", "cast": 4, "main": true,
     "short_names": ["Misa", "Amane"], "also_called": ["Second Kira"]}

``kind`` is one of KINDS, or UNDECIDED for a word an episode's subtitles use as a name and the wiki does not have: it is
left alone.

    python3 -m dubtitlerr.glossary.wiki_build <glossary.json>

writes them to the show's glossary file and leaves what a person decided in it alone (``draft``).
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

from dubtitlerr.core import song_spans
from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.core.common import log
from dubtitlerr.glossary import glossary, glossary_lock, wiki_api, wiki_discover

CACHE_VERSION = 1
DRAFT_VERSION = 2  # 2: every name of the wiki, and each episode picks its own (episode_names)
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

WORD = re.compile(r"[^\W\d_][\w'’-]*")
_SMALL = frozenset("the of and de von van a an to in for no".split())
_HONORIFIC = re.compile(r"-(san|sama|chan|kun|dono|sensei|senpai|tan)$")
_MACRONS = str.maketrans("āīūēōĀĪŪĒŌ", "aiueoAIUEO")
TERM_USES = 2  # times one episode's subtitles must have a made-up word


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
            return wiki_api._http_json(api + "?action=query&format=json&" + query)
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
    return os.path.join(wiki_api.CACHE_DIR, re.sub(r"[^A-Za-z0-9]+", "_", show) + f"_{what}.json")


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data.get("version") == CACHE_VERSION else {}
    except (OSError, ValueError):
        return {}  # missing, unreadable or older: it is made again


def _write(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    text = json.dumps({"version": CACHE_VERSION, **data}, ensure_ascii=False, indent=1)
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
    """``cues``: the translation subtitles, ``words``: the raw transcript; both as (start, end, text)."""

    cues: list = field(default_factory=list)
    words: list = field(default_factory=list)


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


# --- A show without a wiki ------------------------------------------------------------------------


def _short_vowels(word: str) -> str:
    """'kyoujurou' and 'kyojuro' are one name: a long vowel is written either way."""
    return re.sub(r"ou|oo|oh(?![aeiou])", "o", word).replace("uu", "u")


def cast_pages(people: list[dict], eps: list[Episode]) -> dict:
    """AniList's characters in the form of ``wiki_pages``, for a show without a wiki.

    AniList says who exists; the subtitles say how a name is written. It spells every long vowel ("Tanjirou"), and
    used as it stands that turned right names wrong: of 11 shows built this way, one lost 18 points of its names."""
    usage = _Usage(eps)
    written: dict = {}
    for key, n in usage.capital.items():
        written.setdefault(_short_vowels(key), collections.Counter())[key] += n

    def as_written(name):
        def one(m):
            ways = written.get(_short_vowels(fold(m[0])))
            return usage.written[ways.most_common(1)[0][0]].most_common(1)[0][0] if ways else m[0]

        return WORD.sub(one, name)

    pages: dict = {}
    for person in people:
        also = [as_written(a) for a in person["also"] if not glossary.is_ordinary_word(a)]
        page = pages.setdefault(as_written(person["name"]), {"kind": "character", "also": []})
        page["also"] += [a for a in also if a not in page["also"]]
    return pages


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


def _shared(things: list[dict], usage: _Usage, owners: dict) -> list[dict]:
    """Surnames several characters have, where the subtitles use one: it is a name, whoever is meant."""
    parts = {fold(p): p for t in things for p in t["parts"] if len(owners[fold(p)]) > 1}
    where = {p: usage.where[key] for key, p in parts.items() if usage.is_name(p)}
    return [
        {"name": p, "kind": "character", "used": usage.capital[fold(p)], "episodes": len(eps)} for p, eps in where.items() if eps
    ]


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
        else:
            out[fold(name)] = {
                "name": name,
                "kind": meta["kind"],
                "page": page,
                "also": also,
                "parts": _short_names(name, meta["kind"]),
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
    return {**entry, **({"short_names": short} if short else {}), **({"also_called": also} if also else {})}


def forms(entry: dict) -> list[str]:
    """Every way the entry's name is written."""
    return [entry["name"], *entry.get("short_names", []), *entry.get("also_called", [])]


# "BooTuber" and "BDs" are words; "GIYUsTOMIOKA" and "IbaraKi" are two lines run together or a misread picture.
_WELL_FORMED = re.compile(r"(?:[A-Z]?[^\WA-Z\d_]+|(?:[A-Z][^\WA-Z\d_]{2,})+|[A-Z]{2,5}s?)")
_STUTTER = re.compile(r"^(?:(\w{1,4})-)+(?=\1)")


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
        if n < TERM_USES or len(key) < 5 or "'" in key or key in taken:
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
            t["name"], {"name": t["name"], "kind": t["kind"], "wiki_page": t["page"], "used": 0, "episodes": 0}
        )
        if form != t["name"] and form not in forms(entry):
            entry.setdefault("short_names" if form in t["parts"] else "also_called", []).append(form)
    return _in_order([*entries.values(), *left])


def _in_order(entries: list[dict]) -> list[dict]:
    order = (*KINDS, UNDECIDED)
    return sorted(entries, key=lambda e: (order.index(e["kind"]), -e["used"], e["name"]))


def build(pages: dict, eps: list[Episode]) -> list[dict]:
    """The names, terms and unknown words ``eps`` use: by kind, then most used first."""
    usage = _Usage(eps)
    things = _things(pages, usage)
    owners = _owners(things)
    entries = [e for e in (_used(t, usage, owners) for t in things) if e]
    have = {fold(f) for e in entries for f in forms(e)}
    entries += [e for e in _shared(things, usage, owners) if fold(e["name"]) not in have]
    entries += _terms(entries, usage)
    entries += _undecided(entries, usage, {f for f, names in owners.items() if len(names) > 1})
    return _in_order(entries)


# --- The show's glossary ----------------------------------------------------------------------------


def _name_key(name: str) -> tuple:
    return tuple(sorted(fold(name).split()))  # wikis differ in which name comes first


def from_web(pages: dict, people: list[dict]) -> list[dict]:
    """Every name the wiki has, as entries. ``cast``: its place in AniList's list, the most important first; ``main``:
    AniList calls it a main character."""
    known: dict = {}
    for place, p in enumerate(people, 1):
        for n in [p["name"], *p["also"]]:
            known.setdefault(_name_key(n), (place, p.get("main", False)))
    things = _things(pages, _Usage([]))
    owners = _owners(things)
    out = []
    for t in things:
        short = [p for p in t["parts"] if owners[fold(p)] == {t["name"]}]
        keys = [_name_key(n) for n in [t["name"], *t["also"]]] if t["kind"] == "character" else []
        out.append(
            {"name": t["name"], "kind": t["kind"], "wiki_page": t["page"]}
            | next(({"cast": known[k][0]} | ({"main": True} if known[k][1] else {}) for k in keys if k in known), {})
            | ({"short_names": short} if short else {})
            | ({"also_called": t["also"]} if t["also"] else {})
        )
    return sorted(out, key=lambda e: (KINDS.index(e["kind"]), e.get("cast", len(people) + 1), e["name"]))


def from_cast(people: list[dict]) -> list[dict]:
    """AniList's characters as entries, for a show without a wiki."""
    out = {}
    for place, p in enumerate(people, 1):
        also = [a for a in p["also"] if a != p["name"] and not glossary.is_ordinary_word(a)]
        entry = {"name": p["name"], "kind": "character", "cast": place} | ({"main": True} if p.get("main") else {})
        out.setdefault(p["name"], entry | ({"also_called": also} if also else {}))
    return list(out.values())


def run(gloss_path: str) -> dict:
    """Build the show's glossary from the web; returns a report of counts. No video is opened."""
    from dubtitlerr.glossary import draft  # it imports this module

    if not os.path.exists(gloss_path):  # there from the start, so a person can choose the show's wiki
        os.makedirs(os.path.dirname(gloss_path) or ".", exist_ok=True)
        empty = json.dumps({"show": os.path.basename(gloss_path)[:-5]}, ensure_ascii=False) + "\n"
        atomic_write_bytes(gloss_path, empty.encode())
    try:
        with open(gloss_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        return {"note": f"load-failed: {type(e).__name__}"}
    with glossary_lock.locked(gloss_path, "wiki-build") as got:
        if got and draft.make_one_file(gloss_path):
            log(f"wiki build: {os.path.basename(gloss_path)[:-5]}: its two files are one now")
    before = draft.load(gloss_path) or {}
    cfg = before or cfg
    show = cfg.get("show") or os.path.basename(gloss_path)[:-5]
    # a wiki found earlier is not looked for again; the one saved on the page comes first
    api = wiki_api.resolve_wiki(show, cfg.get("wiki") or before.get("built_from"))
    pages = cached_pages(api, show) if api else {}
    if api and not pages:
        return {"show": show, "wiki": api, "note": "no wiki lists"}
    if not api and before.get("entries") and (before.get("built_from") or wiki_discover.unsettled(show)):
        return {"show": show, "wiki": None, "note": "kept: its wiki is not found now"}
    people = wiki_discover.people(show, cfg.get("anilist_id"))
    entries = from_web(pages, people) if api else from_cast(people)
    if not entries:
        return {"show": show, "wiki": api, "note": "neither a wiki nor AniList knows this show"}
    made = {"version": DRAFT_VERSION, "built_from": api, "entries": entries}
    if (before.get("version"), before.get("built_from"), before.get("entries")) == tuple(made.values()):
        return {"show": show, "wiki": api, "entries": len(entries), "note": "nothing new"}
    if api and wiki_discover.has_cast(api, wiki_discover.main_cast(show)) is False:
        made["better_wiki"] = wiki_discover.fallback(show)
        log(f"wiki build: {show}: none of its main characters are on {api}; better: {made['better_wiki'] or 'none found'}")
    with glossary_lock.locked(gloss_path, "wiki-build") as got:  # a person may be deciding on the page right now
        if not got:
            return {"show": show, "wiki": api, "note": "glossary busy"}
        draft.save(gloss_path, draft.rebuilt(gloss_path, made))
    counts = collections.Counter(e["kind"] for e in entries)
    return {"show": show, "wiki": api, **counts, "main": sum(bool(e.get("main")) for e in entries)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build a show's glossary from its wiki.")
    ap.add_argument("glossary")
    log("wiki build: " + json.dumps(run(ap.parse_args(argv).glossary), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
