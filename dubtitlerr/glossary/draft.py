"""A show's glossary file: what the wiki build made, and what a person decided.

There is one file per show, ``GLOSSARY_DIR/<show>.json``::

    show, wiki, anilist_id, unanchored_repair    the show's settings, a person's
    decisions, added, fixes                      a person's answers, names and corrections
    built_from, episodes, entries, ...           made by wiki_build, again whenever the show has new episodes

A build never touches what a person did. A decision is about a name or a mishearing, not about a row, so it still
holds when the counts change.

The pipeline reads ``view`` (``glossary.read``), from the next run on. Until a person decides:

* an entry from the wiki is in,
* an undecided word is left alone: never changed, and never used to change another word,
* a mishearing is not applied.

Up to 0.9 a show had two files, its own and ``drafts/<show>.json``, and before that a flat list of names. Both are
still read. The first write makes one file of them and keeps the originals in ``replaced/``.
"""

from __future__ import annotations

import hashlib
import json
import os

from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write_bytes
from dubtitlerr.glossary import glossary
from dubtitlerr.glossary.wiki_build import UNDECIDED, fold, forms

SETTINGS = ("show", "wiki", "anilist_id", "unanchored_repair", "initial_prompt", "arc_tags", "episode_tags")
PERSON = ("decisions", "added", "fixes")
BUILT = ("version", "built_from", "better_wiki", "heard_only", "episodes", "entries")  # two from earlier versions
KEEP, DROP = "keep", "drop"


def name_key(name: str) -> str:
    return fold(name)


def heard_key(heard: str, means: str) -> str:
    return f"{fold(heard)} > {fold(means)}"


def _key(m: dict) -> str:
    return heard_key(m["heard"], m["means"])


def _read(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _second_file(gloss_path: str) -> str:
    folder, name = os.path.split(gloss_path)
    return os.path.join(folder, "drafts", name)


def _joined(own: dict, made: dict) -> dict:
    """One glossary out of a show's own file and a build. ``own`` is an old glossary: only its settings, and the names
    and fixes a person accepted in it, are kept."""
    from dubtitlerr.core import reset_state  # it imports glossary_lock

    person = reset_state.clean_glossary(own)[0]
    data = {k: own[k] for k in SETTINGS if own.get(k)} | {k: made[k] for k in (*PERSON, *BUILT) if k in made}
    said = data.get("decisions") or {}
    have = {fold(f): e for e in data["entries"] for f in forms(e)}
    for name in [*(person.get("names") or []), *(person.get("phrases") or [])]:
        entry = have.get(fold(name))
        if said.get(name_key(name)) != DROP and (entry is None or entry["kind"] == UNDECIDED):
            data = add(data, name, "term")
    heard = {fold(k) for k in data.get("fixes", {})}
    heard |= {fold(m["heard"]) for e in data["entries"] for m in e.get("misheard_as", []) if said.get(_key(m)) == KEEP}
    old = {
        k: v for k, v in (person.get("hard_fixes") or {}).items() if fold(k) not in heard and said.get(heard_key(k, v)) != DROP
    }
    return {**data, "fixes": {**old, **data.get("fixes", {})}} if old else data


def load(gloss_path: str) -> dict | None:
    """The show's glossary, or None when nothing was built yet or it cannot be read."""
    own = _read(gloss_path)
    if isinstance(own.get("entries"), list):
        return own
    made = _read(_second_file(gloss_path))
    if not isinstance(made.get("entries"), list):
        return None
    return _joined(own, {**made, "built_from": made.get("wiki")})


def version(data: dict) -> str:
    """Changes when the entries or a person's answers do; a saved wiki is not a conflict for somebody answering."""
    part = {k: data.get(k) for k in ("entries", *PERSON)}
    return hashlib.sha256(json.dumps(part, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(gloss_path: str, data: dict) -> None:
    """Write the one file, a person's part first. What it replaces is kept once, in ``replaced/``."""
    second, folder = _second_file(gloss_path), os.path.dirname(gloss_path)
    own = _read(gloss_path)
    kept = isinstance(own.get("entries"), list) or set(own) == {"show"} or not os.path.exists(gloss_path)
    old = [] if kept else [gloss_path]  # also one that cannot be read
    for path in [*old, *([second] if os.path.exists(second) else [])]:
        copy = os.path.join(folder, "replaced", os.path.relpath(path, folder))
        if not os.path.exists(copy):
            os.makedirs(os.path.dirname(copy), exist_ok=True)
            with open(path, "rb") as f:
                atomic_write_bytes(copy, f.read())
    first = {k: data[k] for k in (*SETTINGS, *PERSON) if k in data}
    last = {k: data[k] for k in BUILT if k in data}
    other = {k: v for k, v in data.items() if k not in first and k not in last}
    text = json.dumps({**first, **other, **last}, ensure_ascii=False, indent=1) + "\n"
    atomic_write_bytes(gloss_path, text, mode=MODE_KEEP, fsync=True)
    if os.path.exists(second):
        os.unlink(second)


def make_one_file(gloss_path: str) -> bool:
    """Join a show's two files; False when there is nothing to join. The caller holds the glossary's lock."""
    if not os.path.exists(_second_file(gloss_path)):
        return False
    data = load(gloss_path)
    if data:
        save(gloss_path, data)
    return bool(data)


def _settled(data: dict) -> dict:
    """A person's answers to questions an earlier version asked, as names and corrections of their own: the entries
    they were about are gone after a rebuild."""
    said = data.get("decisions") or {}
    for e in data["entries"]:
        if e["kind"] == UNDECIDED and said.get(name_key(e["name"])) == KEEP and e not in data.get("added", []):
            data = {**data, "added": [*data.get("added", []), {"name": e["name"], "kind": "term"}]}
        for m in e.get("misheard_as", []):
            if said.get(_key(m)) == KEEP and fold(m["heard"]) not in map(fold, data.get("fixes", {})):
                data = correct(data, m["heard"], m["means"])
    return data


def rebuilt(gloss_path: str, made: dict) -> dict:
    """The newly made glossary with what is a person's in the one on disk: settings, answers, names and corrections."""
    before = load(gloss_path)
    if before is None:
        return _joined(_read(gloss_path), made)
    data = {**{k: v for k, v in _settled(before).items() if k not in BUILT}, **made}
    have = {name_key(e["name"]): e["kind"] for e in made["entries"]}
    for e in data.get("added", []):
        key = name_key(e["name"])
        if key not in have:
            data["entries"] = [*data["entries"], e]
        elif have[key] == UNDECIDED and key not in data.get("decisions", {}):
            data = decide(data, [key], True)  # the subtitles use it by now, and a person said it is a name
    return data


def known_keys(data: dict) -> set:
    """Everything in the draft a decision can be about."""
    out = {name_key(e["name"]) for e in data["entries"]}
    return out | {_key(m) for e in data["entries"] for m in e.get("misheard_as", [])}


def decide(data: dict, keys: list[str], keep: bool | None) -> dict:
    """The draft with one answer given for every key; None takes an answer back. KeyError for a key it does not have."""
    known = known_keys(data)
    decisions = dict(data.get("decisions") or {})
    for key in keys:
        if key not in known:
            raise KeyError(key)
        if keep is None:
            decisions.pop(key, None)
        else:
            decisions[key] = KEEP if keep else DROP
    return {**data, "decisions": decisions}


def add(data: dict, name: str, kind: str) -> dict:
    """The draft with a name a person typed in. A name it has already is only kept, not listed twice."""
    key = name_key(name)
    if key not in {name_key(e["name"]) for e in data["entries"]}:
        data = {**data, "added": [*data.get("added", []), {"name": name, "kind": kind}]}
        return {**data, "entries": [*data["entries"], data["added"][-1]]}
    return decide(data, [key], True)


def correct(data: dict, heard: str, means: str | None) -> dict:
    """The draft with a correction a person typed in, or without the one for ``heard`` when ``means`` is None."""
    fixes = {k: v for k, v in data.get("fixes", {}).items() if fold(k) != fold(heard)}
    return {**data, "fixes": {**fixes, heard: means} if means else fixes}


def view(data: dict, episode: list | None = None) -> dict:
    """What the pipeline uses: ``names``, ``phrases``, ``hard_fixes`` and ``protected``.

    A one-word name that is an ordinary English word ("Light") goes with the phrases: the model and the guards
    then know it, and no other word is ever changed to it. So does a word the show writes in lowercase
    ("cyberware"). The plural of a name is protected, or "Elrics" would become "Elric"."""
    said = data.get("decisions") or {}
    if episode is not None:  # the names one episode uses, and those a person added
        have = {fold(e["name"]) for e in episode if e["kind"] != UNDECIDED}
        data = {**data, "entries": [*episode, *(e for e in data.get("added", []) if fold(e["name"]) not in have)]}
    entries = [e for e in data["entries"] if said.get(name_key(e["name"])) != DROP]
    kept = [e for e in entries if e["kind"] != UNDECIDED or said.get(name_key(e["name"])) == KEEP]
    protected = {e["name"] for e in entries if e["kind"] == UNDECIDED} - {e["name"] for e in kept}
    names, phrases = [], []
    for f in dict.fromkeys(f for e in kept for f in forms(e)):
        (phrases if " " in f or f.islower() or glossary.is_english(fold(f)) else names).append(f)
    protected |= {n + "s" for n in names if not n.endswith("s")} | {n[:-1] for n in names if n.endswith("s") and len(n) > 5}
    fixes = dict(data.get("fixes", {}))
    typed = {fold(k) for k in fixes}
    for m in (m for e in kept for m in e.get("misheard_as", [])):
        if said.get(_key(m)) == KEEP and fold(m["heard"]) not in typed:
            fixes[m["heard"]] = m["means"]
    known = {fold(n) for n in names} | {fold(k) for k in fixes}
    return {
        "names": names,
        "phrases": phrases,
        "hard_fixes": fixes,
        "protected": sorted(w for w in protected if fold(w) not in known),
    }


def left(data: dict) -> dict:
    """{"names": n, "misheard": n} still waiting for a person."""
    done = data.get("decisions") or {}
    names = [name_key(e["name"]) for e in data["entries"] if e["kind"] == UNDECIDED]
    heard = [_key(m) for e in data["entries"] for m in e.get("misheard_as", [])]
    return {"names": sum(k not in done for k in names), "misheard": sum(k not in done for k in heard)}
