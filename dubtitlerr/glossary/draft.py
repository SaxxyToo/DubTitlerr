"""A person's decisions on a drafted glossary (#537), kept apart from what wiki_build generates.

The draft file holds both: ``entries`` is made again whenever the show has new episodes, ``decisions`` and
``approved`` are only ever changed by a person, and a rebuild carries them over. A decision is about a name
or a mishearing, not about a row, so it still holds when the counts change.

Until a person decides:

* an entry from the wiki is in,
* an undecided word is left alone: never changed, and never used to change another word,
* a mishearing is not applied.
"""

from __future__ import annotations

import hashlib
import json
import os

from dubtitlerr.core.atomic_file import atomic_write_bytes
from dubtitlerr.glossary.wiki_build import UNDECIDED, draft_path, fold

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
    return {k: found[1][k] for k in ("decisions", "approved") if found[1].get(k)} if found else {}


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


def left(data: dict) -> dict:
    """{"names": n, "misheard": n} still waiting for a person."""
    done = data.get("decisions") or {}
    names = [name_key(e["name"]) for e in data["entries"] if e["kind"] == UNDECIDED]
    heard = [heard_key(m["heard"], m["means"]) for e in data["entries"] for m in e.get("misheard_as", [])]
    return {"names": sum(k not in done for k in names), "misheard": sum(k not in done for k in heard)}
