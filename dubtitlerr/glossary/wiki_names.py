"""Suggest names the show's own subtitles use and its wiki lists, but its glossary lacks.

The miner reads a show's newest episodes once and skips whatever is already delivered, and acquire only
looks at spellings that differ from the wiki. A name that is spelled right and simply never entered the
glossary falls between the two. Measured on 11 shows (#508 follow-up): the glossaries held 78% of the
name uses in the dub, and the wikis list most of the rest.

A word is suggested when all of these hold:

* it is a word of a wiki page title (in capitals there, outside any "(disambiguation)");
* the translation subtitles write it at least ``MIN_COUNT`` times, once or more inside a sentence;
* it is not an English word, not in the glossary, and no person has turned it down.

Nothing is written into the glossary: each suggestion waits in the queue (``awaiting-approval``) for a
person, and accepting it adds the name. Reading a subtitle track means reading the whole video file, so
each episode's word counts are kept under WIKI_CACHE_DIR and an episode is read once.

    python3 -m dubtitlerr.glossary.wiki_names <glossary.json> <show dir>
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys

from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.core.common import log, stop_requested
from dubtitlerr.glossary import glossary, glossary_lock, glossary_verify, mine_glossary

MIN_COUNT = 2
CACHE_VERSION = 1
VIDEO = (".mkv", ".mp4")
_TITLE_WORD = re.compile(r"[^\W\d_][\w'’-]*")
_PARENS = re.compile(r"\([^)]*\)")


# --- Evidence: which words the subtitles use ------------------------------------------------------


def _cache_path(show: str) -> str:
    return os.path.join(glossary_verify.CACHE_DIR, re.sub(r"[^A-Za-z0-9]+", "_", show) + "_subtitle_names.json")


def _load_cache(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") == CACHE_VERSION and isinstance(data.get("episodes"), dict):
            return data["episodes"]
    except (OSError, ValueError, AttributeError):
        pass  # missing or unreadable: the episodes are read again
    return {}


def _save_cache(path: str, episodes: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = json.dumps({"version": CACHE_VERSION, "episodes": episodes}, ensure_ascii=False)
    atomic_write_bytes(path, data.encode("utf-8"))


def _videos(show_dir: str) -> list[str]:
    only = os.environ.get("GENERATE_ONLY_RE", "")
    try:
        wanted = re.compile(only) if only else None
    except re.error:
        return []  # the miner and generate refuse the same pattern
    out = []
    for folder, dirs, files in os.walk(show_dir):
        dirs[:] = [d for d in dirs if d.lower() not in mine_glossary.EXTRA_DIRS]
        for name in files:
            if name.lower().endswith(VIDEO) and not mine_glossary.SKIP_FILE_RE.search(name):
                if wanted is None or wanted.search(name):
                    out.append(os.path.join(folder, name))
    return sorted(out)


def _count(text: str) -> dict:
    """{word: [times written with a capital, 1 when once inside a sentence]}, the miner's own counting."""
    bare: dict = {}
    middle: set = set()
    mine_glossary.mine_text(text, bare, {}, middle)
    return {w: [n, int(w in middle)] for w, n in bare.items()}


def evidence(show: str, show_dir: str) -> tuple[dict, int, int]:
    """({word: (count, episodes, inside a sentence)}, episodes read now, episodes known).

    A request's episode filter limits what is read now; words of episodes read earlier still count. The
    cache is saved after every episode, so a timeout or a stop keeps what was read."""
    path = _cache_path(show)
    episodes = _load_cache(path)
    read = 0
    for video in _videos(show_dir):
        try:
            st = os.stat(video)
        except OSError:
            continue
        key = os.path.relpath(video, show_dir)
        stamp = [st.st_size, int(st.st_mtime)]
        if episodes.get(key, {}).get("stamp") == stamp:
            continue
        if stop_requested():
            log(f"stop requested: leaving wiki names after {read} episodes")
            break
        try:
            with mine_glossary._deadline(mine_glossary._episode_timeout(), f"reading {key}"):
                text = mine_glossary.eng_sub_text(video)
        except TimeoutError as e:
            log(f"wiki names: skipped {key}: {e}")
            continue
        read += 1
        if not text:
            continue  # no subtitles, or a failed read: not remembered, and asking again costs one ffprobe
        episodes[key] = {"stamp": stamp, "words": _count(text)}
        _save_cache(path, episodes)
    total: dict = {}
    for ep in episodes.values():
        for word, (n, inside) in ep["words"].items():
            count, eps, mid = total.get(word, (0, 0, False))
            total[word] = (count + n, eps + 1, mid or bool(inside))
    return total, read, len(episodes)


# --- Suggestions ----------------------------------------------------------------------------------


def title_words(titles) -> dict:
    """{casefolded word: the shortest page title that has it}, capitalised words only."""
    out: dict = {}
    for title in titles:
        for word in _TITLE_WORD.findall(_PARENS.sub(" ", title)):
            if word[0].isupper():
                key = word.casefold()
                if key not in out or len(title) < len(out[key]):
                    out[key] = title
    return out


def _taken(cfg: dict) -> set:
    """Words that must not be suggested: in the glossary, in the queue, or turned down by a person.

    ``known`` alone is not a refusal: acquire files every correctly spelled name there by itself."""
    out = {str(k).casefold() for k in (cfg.get("flagged") or {})}
    for key in ("names", "phrases", "hard_fixes"):
        for term in cfg.get(key) or []:
            out |= {w.casefold() for w in _TITLE_WORD.findall(str(term))}
    for term, ruling in (cfg.get("review_rulings") or {}).items():
        if isinstance(ruling, dict) and ruling.get("by") == "operator" and ruling.get("decision") == "dismiss":
            out.add(str(term).casefold())
    return out


def suggest(words: dict, titles, cfg: dict) -> dict:
    """{name: queue entry} for every word that qualifies, most used first."""
    pages = title_words(titles)
    taken = _taken(cfg)
    out = {}
    for word, (count, eps, inside) in sorted(words.items(), key=lambda i: (-i[1][0], i[0])):
        key = word.casefold()
        if count < MIN_COUNT or not inside or key in taken or key not in pages:
            continue
        if glossary.is_english(word) or glossary.is_ordinary_word(word):
            continue
        out[word] = glossary.proposal(word, source="wiki", wiki_page=pages[key], variant_count=count, episodes=eps)
    return out


def run(gloss_path: str, show_dir: str) -> dict:
    try:
        with open(gloss_path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as e:
        return {"note": f"load-failed: {type(e).__name__}"}
    show = cfg.get("show") or os.path.basename(gloss_path)[:-5]
    if not glossary.has_word_list():
        # The bundled fallback list misses most English words, so ordinary words would be suggested as names.
        return {"show": show, "note": "no word list (WORDLIST_PATH)"}
    api = glossary_verify.resolve_wiki(show, cfg.get("wiki"))
    titles = glossary_verify.fetch_titles(api, show) if api else []
    if not titles:
        return {"show": show, "wiki": api, "note": "no wiki titles"}
    words, read, known = evidence(show, show_dir)
    rep = {"show": show, "wiki": api, "read": read, "episodes": known, "suggested": 0}
    if not suggest(words, titles, cfg):
        return rep
    with glossary_lock.locked(gloss_path, "wiki-names") as got:
        if not got:
            return {**rep, "note": "glossary busy"}
        with open(gloss_path, encoding="utf-8") as f:
            cfg = json.load(f)  # as it is now: a person may have edited it while the episodes were read
        new = suggest(words, titles, cfg)
        if new:
            from dubtitlerr.glossary import glossary_acquire

            cfg["flagged"] = {**(cfg.get("flagged") or {}), **new}
            glossary_acquire._write_json(gloss_path, cfg)
    return {**rep, "suggested": len(new)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Suggest names the subtitles and the show's wiki share.")
    ap.add_argument("glossary")
    ap.add_argument("show_dir")
    a = ap.parse_args(argv)
    log("wiki names: " + json.dumps(run(a.glossary, a.show_dir), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
