"""A person's decisions on a drafted glossary (#537), kept apart from what wiki_build generates.

The draft file holds both: ``entries`` is made again whenever the show has new episodes, ``decisions`` is only
ever changed by a person, and a rebuild carries them over. A decision is about a name or a mishearing, not about
a row, so it still holds when the counts change.

The pipeline reads ``view`` (``glossary.read``), from the next run on. Until a person decides:

* an entry from the wiki is in,
* an undecided word is left alone: never changed, and never used to change another word,
* a mishearing is not applied.
"""

from __future__ import annotations

import hashlib
import json
import os

from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.glossary import glossary
from dubtitlerr.glossary.wiki_build import UNDECIDED, draft_path, fold, forms

KEEP, DROP = "keep", "drop"


def name_key(name: str) -> str:
    return fold(name)


def heard_key(heard: str, means: str) -> str:
    return f"{fold(heard)} > {fold(means)}"


def load(gloss_path: str) -> tuple[bytes, dict] | None:
    """(raw bytes, draft), or None when there is none or it cannot be read."""
    try:
        with open(draft_path(gloss_path), "rb") as f:
            raw = f.read()
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return (raw, data) if isinstance(data, dict) and isinstance(data.get("entries"), list) else None


def version(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def save(gloss_path: str, data: dict) -> bytes:
    path = draft_path(gloss_path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    raw = (json.dumps(data, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    atomic_write_bytes(path, raw)
    return raw


def carried(gloss_path: str) -> dict:
    """What a rebuild must keep from the draft on disk."""
    found = load(gloss_path)
    return {k: found[1][k] for k in ("decisions", "added", "fixes") if found[1].get(k)} if found else {}


def rebuilt(gloss_path: str, made: dict) -> dict:
    """The newly made draft with what a person did to the one on disk: every answer, and every name they added."""
    kept = carried(gloss_path)
    have = {name_key(e["name"]): e["kind"] for e in made["entries"]}
    data = {**made, **kept}
    for e in kept.get("added", []):
        key = name_key(e["name"])
        if key not in have:
            data["entries"] = [*data["entries"], e]
        elif have[key] == UNDECIDED and key not in data.get("decisions", {}):
            data = decide(data, [key], True)  # the subtitles use it by now, and a person said it is a name
    return data


def known_keys(data: dict) -> set:
    """Everything in the draft a decision can be about."""
    out = {name_key(e["name"]) for e in data["entries"]}
    return out | {heard_key(m["heard"], m["means"]) for e in data["entries"] for m in e.get("misheard_as", [])}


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
        data = {**data, "added": [*data.get("added", []), {"name": name, "kind": kind, "used": 0, "episodes": 0}]}
        return {**data, "entries": [*data["entries"], data["added"][-1]]}
    return decide(data, [key], True)


def correct(data: dict, heard: str, means: str | None) -> dict:
    """The draft with a correction a person typed in, or without the one for ``heard`` when ``means`` is None."""
    fixes = {k: v for k, v in data.get("fixes", {}).items() if fold(k) != fold(heard)}
    return {**data, "fixes": {**fixes, heard: means} if means else fixes}


def corrections(data: dict, person: dict | None = None) -> dict:
    """{heard: means} a person typed in here, or accepted earlier: in the review, or in the show's old glossary."""
    said = data.get("decisions") or {}
    old = {k: v for k, v in ((person or {}).get("hard_fixes") or {}).items() if said.get(heard_key(k, v)) != DROP}
    mine = data.get("fixes", {})
    return {**{k: v for k, v in old.items() if fold(k) not in map(fold, mine)}, **mine}


def view(data: dict, person: dict | None = None) -> dict:
    """The glossary this draft stands for: ``names``, ``phrases``, ``hard_fixes`` and ``protected``.

    A one-word name that is an ordinary English word ("Light") goes with the phrases: the model and the guards
    then know it, and no other word is ever changed to it. So does a word the show writes in lowercase
    ("cyberware"). The plural of a name is protected, or "Elrics" would
    become "Elric". ``person`` is what somebody decided in the show's earlier glossary; an answer here wins."""
    said = data.get("decisions") or {}
    entries = [e for e in data["entries"] if said.get(name_key(e["name"])) != DROP]
    kept = [e for e in entries if e["kind"] != UNDECIDED or said.get(name_key(e["name"])) == KEEP]
    protected = {e["name"] for e in entries if e["kind"] == UNDECIDED} - {e["name"] for e in kept}
    person = person or {}
    written = [f for e in kept for f in forms(e)]
    written += [n for n in [*(person.get("names") or []), *(person.get("phrases") or [])] if said.get(name_key(n)) != DROP]
    names, phrases = [], []
    for f in dict.fromkeys(written):
        (phrases if " " in f or f.islower() or glossary.is_english(fold(f)) else names).append(f)
    protected |= {n + "s" for n in names if not n.endswith("s")} | {n[:-1] for n in names if n.endswith("s") and len(n) > 5}
    fixes = corrections(data, person)
    typed = {fold(k) for k in data.get("fixes", {})}
    for m in (m for e in kept for m in e.get("misheard_as", [])):
        if said.get(heard_key(m["heard"], m["means"])) == KEEP and fold(m["heard"]) not in typed:
            fixes = {k: v for k, v in fixes.items() if fold(k) != fold(m["heard"])}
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
    heard = [heard_key(m["heard"], m["means"]) for e in data["entries"] for m in e.get("misheard_as", [])]
    return {"names": sum(k not in done for k in names), "misheard": sum(k not in done for k in heard)}
