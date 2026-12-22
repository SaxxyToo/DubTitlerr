#!/usr/bin/env python3
"""Export the live glossaries into the public glossaries/ folder (#359).

Reads a deployment's live glossaries (its config volume's ``glossaries/*.json``), keeps only the
public fields, runs the accuracy gates and writes the passing ones into ``glossaries/`` under the
existing ``{tvdb-N}`` file names. Output is deterministic (sorted keys, final newline), so a
refresh diff shows only real glossary changes.

Public fields (everything else stays private): show, wiki, names, phrases, hard_fixes, verified,
known, initial_prompt. Run history, review rulings, queue and review policy, episode tags and
flags are never copied.

Gates, offline:
  * every hard fix passes the #340 guard (no fix rewriting an ordinary English word, an
    inflection/plural or a nation name);
  * no name is an ordinary dictionary word unless it is in ``verified``;
  * every name is in ``verified`` (``--wiki`` checks the ones that are not against the show's
    wiki instead, and adds the #349 stub-wiki floor).

A glossary that fails a gate is listed for review and is NOT published.

  python tools/export_glossaries.py --live /config/glossaries --out glossaries [--wiki]
      [--report report.json]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from collections.abc import Callable

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dubtitlerr.glossary import glossary, review_policy

# The public surface of a glossary file. Anything not listed here stays in the deployment.
PUBLIC_FIELDS = ("show", "wiki", "names", "phrases", "hard_fixes", "verified", "known", "initial_prompt")

_TVDB_IN_SHOW = re.compile(r"\s*\[tvdbid-(\d+)\]\s*$")
_TVDB_IN_FILE = re.compile(r"\{tvdb-(\d+)\}")


def public_view(doc: dict) -> dict:
    """Only the public fields of one glossary, in PUBLIC_FIELDS order.

    ``verified`` is cut to the terms in service (in names, phrases or a hard-fix value):
    the live file also carries words only the verify run saw (and the private ``flagged``
    park list that explains the rest), and the committed glossaries must hold the
    glossary-doctor invariant (verified stays reachable).
    """
    view = {key: doc[key] for key in PUBLIC_FIELDS if key in doc}
    if "verified" in view:
        live = set(view.get("names") or []) | set(view.get("phrases") or [])
        live |= {v for v in (view.get("hard_fixes") or {}).values() if isinstance(v, str)}
        view["verified"] = [v for v in view["verified"] if v in live]
    return view


def _tvdb_of(doc: dict) -> str | None:
    m = _TVDB_IN_SHOW.search(str(doc.get("show") or ""))
    return m.group(1) if m else None


def target_name(doc: dict, out_dir: str) -> str:
    """The file name for one glossary: the repo's existing ``{tvdb-N}`` name when one is there,
    else the show name with ``[tvdbid-N]`` rewritten to ``{tvdb-N}`` (or ``<show>.json``)."""
    tvdb = _tvdb_of(doc)
    if os.path.isdir(out_dir):
        for name in sorted(os.listdir(out_dir)):
            m = _TVDB_IN_FILE.search(name)
            if tvdb and m and m.group(1) == tvdb and name.endswith(".json"):
                return name
    show = str(doc.get("show") or "").strip()
    if not show:
        raise ValueError("glossary without a show name")
    if tvdb:
        m = _TVDB_IN_SHOW.search(show)
        assert m is not None
        return f"{show[: m.start()].strip()} {{tvdb-{tvdb}}}.json"
    return f"{show}.json"


def hard_fix_problems(doc: dict) -> list[str]:
    """The #340 guard: a fix that rewrites an ordinary word, an inflection or a nation name."""
    out = []
    fixes = doc.get("hard_fixes") or {}
    for key in sorted(fixes):
        value = fixes[key]
        if not isinstance(value, str):
            continue
        why = review_policy._distinct_term(key, value)
        if why:
            out.append(f"hard fix {key} -> {value}: {why}")
    return out


def _fold(value: str) -> str:
    return review_policy._fold(value)


def name_problems(doc: dict, wiki_titles: set[str] | None = None) -> list[str]:
    """Names the glossary has not proven: not in ``verified`` (nor, with a wiki, on the wiki),
    or an ordinary dictionary word that is not verified."""
    out = []
    verified = {str(n) for n in (doc.get("verified") or []) if isinstance(n, str)}
    for name in doc.get("names") or []:
        if not isinstance(name, str):
            continue
        if name in verified:
            continue
        if wiki_titles is not None and _fold(name) in wiki_titles:
            continue
        if glossary.is_ordinary_word(name):
            out.append(f"name is an ordinary word and not verified: {name}")
        else:
            out.append(f"name not verified: {name}")
    return out


def check(doc: dict, wiki_titles: set[str] | None = None) -> list[str]:
    """Every offline gate plus, when ``wiki_titles`` is given, the wiki-backed name gate."""
    return hard_fix_problems(doc) + name_problems(doc, wiki_titles)


def _wiki_json(api: str) -> Callable[[str], dict]:
    from dubtitlerr.glossary import glossary_verify

    return lambda url: glossary_verify._http_json(url)


def wiki_titles(api: str, names: list[str], get_json: Callable[[str], dict] | None = None) -> set[str]:
    """Folded titles of ``names`` that exist on the wiki (redirects followed), in batches of 50."""
    import urllib.parse

    get_json = get_json or _wiki_json(api)
    found: set[str] = set()
    pending = sorted({n for n in names if isinstance(n, str) and n.strip()})
    for i in range(0, len(pending), 50):
        batch = pending[i : i + 50]
        url = api + "?action=query&redirects=1&format=json&titles=" + urllib.parse.quote("|".join(batch))
        try:
            q = get_json(url).get("query", {})
        except Exception:  # noqa: BLE001, S112 - an unreachable wiki proves nothing
            continue
        for page in (q.get("pages") or {}).values():
            if isinstance(page, dict) and "missing" not in page and page.get("title"):
                found.add(_fold(str(page["title"])))
    return found


def wiki_articles(api: str, get_json: Callable[[str], dict] | None = None) -> int | None:
    """The wiki's article count, or None when the wiki did not say."""

    get_json = get_json or _wiki_json(api)
    try:
        q = get_json(api + "?action=query&meta=siteinfo&siprop=statistics&format=json").get("query", {})
    except Exception:  # noqa: BLE001
        return None
    try:
        return int(q["statistics"]["articles"])
    except (KeyError, TypeError, ValueError):
        return None


def wiki_gate(doc: dict, get_json: Callable[[str], dict] | None = None) -> tuple[list[str], set[str] | None]:
    """The #349 stub-wiki floor and the wiki titles for the unverified names."""
    from dubtitlerr.glossary.glossary_verify import WIKI_MIN_ARTICLES

    api = str(doc.get("wiki") or "").strip()
    if not api:
        return ["no wiki"], None
    n = wiki_articles(api, get_json)
    if n is None:
        return ["wiki did not report an article count"], None
    if n < WIKI_MIN_ARTICLES:
        return [f"wiki has only {n} articles (< {WIKI_MIN_ARTICLES})"], None
    verified = {str(x) for x in (doc.get("verified") or []) if isinstance(x, str)}
    loose = [n for n in (doc.get("names") or []) if isinstance(n, str) and n not in verified]
    return [], wiki_titles(api, loose, get_json)


def _load_live(live_dir: str) -> list[tuple[str, dict]]:
    out = []
    for name in sorted(os.listdir(live_dir)):
        if not name.endswith(".json") or name.startswith("."):
            continue
        if any(x in name for x in (".acquire", ".bak", ".cleanup", ".archived", ".review-audit", ".lastrun")):
            continue
        path = os.path.join(live_dir, name)
        try:
            doc = json.load(open(path, encoding="utf-8"))  # noqa: SIM115
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("show"):
            out.append((name, doc))
    return out


def dump(doc: dict) -> str:
    """Deterministic JSON: sorted keys, two-space indent, final newline."""
    return json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def export(live_dir: str, out_dir: str, wiki: bool = False, write: bool = True, get_json=None) -> dict:
    """Check every live glossary and write the passing ones into ``out_dir``."""
    os.makedirs(out_dir, exist_ok=True)
    report: dict = {"published": [], "held": []}
    for src, doc in _load_live(live_dir):
        problems: list[str] = []
        titles = None
        if wiki:
            wproblems, titles = wiki_gate(doc, get_json)
            problems += wproblems
        problems += check(doc, titles)
        name = target_name(doc, out_dir)
        if problems:
            report["held"].append({"source": src, "show": doc.get("show"), "target": name, "problems": problems})
            continue
        view = public_view(doc)
        if write:
            with open(os.path.join(out_dir, name), "w", encoding="utf-8", newline="\n") as f:
                f.write(dump(view))
        report["published"].append(
            {
                "file": name,
                "show": view.get("show"),
                "names": len(view.get("names") or []),
                "phrases": len(view.get("phrases") or []),
                "hard_fixes": len(view.get("hard_fixes") or {}),
                "verified": len(view.get("verified") or []),
                "known": len(view.get("known") or []),
            }
        )
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--live", required=True, help="directory holding the live glossaries (*.json)")
    parser.add_argument("--out", default="glossaries", help="repo glossaries/ folder to write into")
    parser.add_argument("--wiki", action="store_true", help="check unverified names and the article floor on the show's wiki")
    parser.add_argument("--report", help="write the per-show report JSON here")
    parser.add_argument("--dry-run", action="store_true", help="check only; write nothing to --out")
    args = parser.parse_args(argv)

    report = export(args.live, args.out, wiki=args.wiki, write=not args.dry_run)
    print(f"published: {len(report['published'])}")
    for row in report["published"]:
        print(
            f"  {row['file']}: names={row['names']} phrases={row['phrases']} "
            f"hard_fixes={row['hard_fixes']} verified={row['verified']} known={row['known']}"
        )
    print(f"held: {len(report['held'])}")
    for row in report["held"]:
        print(f"  {row['target']}: " + "; ".join(row["problems"][:6]))
    if args.report:
        with open(args.report, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2, sort_keys=True)
            f.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
