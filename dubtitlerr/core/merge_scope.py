"""Which episodes a request-driven merge pass may touch (#401).

With LIBRARY_SWEEP off, merge_pass.sh only walks show folders that have a run request. A
request can name one season or a set of episodes. That narrowing used to stop at the generate
stage, so the merge pass rebuilt every season of a requested show. merge_pass.sh now writes
the request scopes to a JSON file and names it in MERGE_SCOPE_FILE:

    {"<show folder>": ["<filename regex>", ...], ...}

An empty regex means the whole show. Every merge step (the presentation and restoration
sweeps, the per-episode loop and the closing census) keeps a stem only if its show is not
named in the file, or one of that show's regexes matches the stem's file name. The regexes
are the request's own GENERATE_ONLY_RE, so generate and merge agree on what was asked for.

Unset variable, or a file that cannot be read: no filter, which is the pre-#401 behaviour.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterable

ENV = "MERGE_SCOPE_FILE"


def load(path: str | None = None) -> dict[str, list[re.Pattern | None]] | None:
    """The scope map, compiled. None when no scope applies (unset, unreadable or malformed)."""
    path = path if path is not None else os.environ.get(ENV, "")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    scope: dict[str, list[re.Pattern | None]] = {}
    for show, patterns in raw.items():
        if not isinstance(show, str) or not isinstance(patterns, list):
            continue
        compiled: list[re.Pattern | None] = []
        for p in patterns:
            if not isinstance(p, str) or not p:
                compiled = [None]  # the whole show
                break
            try:
                compiled.append(re.compile(p))
            except re.error:
                compiled = [None]  # an unusable filter must not hide the show
                break
        scope[show] = compiled or [None]
    return scope


def keeps(show: str, stem: str, scope: dict | None) -> bool:
    """True if the merge pass may touch this stem of this show."""
    if scope is None or show not in scope:
        return True
    name = os.path.basename(stem)
    return any(rx is None or rx.search(name) for rx in scope[show])


def show_of(stem: str, root: str) -> str:
    """The show folder a stem lives in: the first path part below the library root."""
    rel = os.path.relpath(stem, root)
    return rel.split(os.sep, 1)[0]


def filter_under(stems: Iterable[str], root: str, scope: dict | None = None) -> list[str]:
    """Stems under a library root, minus those outside their show's requested scope."""
    if scope is None:
        scope = load()
    return [s for s in stems if keeps(show_of(s, root), s, scope)]


def filter_show(stems: Iterable[str], show_dir: str, scope: dict | None = None) -> list[str]:
    """Stems found under one show folder (a sweep root), minus those outside its scope."""
    if scope is None:
        scope = load()
    show = os.path.basename(os.path.normpath(show_dir))
    return [s for s in stems if keeps(show, s, scope)]


def main(argv: list[str] | None = None) -> int:
    """`filter ROOT`: read stems on stdin, print the ones in scope (merge_pass.sh's loop)."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "filter":
        print("usage: python3 -m dubtitlerr.core.merge_scope filter ROOT", file=sys.stderr)
        return 2
    stems = [line.rstrip("\n") for line in sys.stdin if line.strip()]
    for stem in filter_under(stems, args[1]):
        print(stem)
    return 0


if __name__ == "__main__":
    sys.exit(main())
