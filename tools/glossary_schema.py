#!/usr/bin/env python3
"""Report -- and optionally migrate -- the term registry of a glossary (schema 3).

Read-only by default: prints what the registry says about each glossary, including the two
numbers no other tool reports together -- how many verified terms are NOT in service, and how
many entries the flat lists duplicate.

    python tools/glossary_schema.py /path/to/glossaries
    python tools/glossary_schema.py /path/to/glossaries --migrate            # dry run
    python tools/glossary_schema.py /path/to/glossaries --migrate --write    # apply

The migration is ADDITIVE: `kinds`, `forms` and `status` are written, and `names`/`phrases` are
rewritten only by the same deduplication `glossary.load_dict` already applies at load time
(a repeat, a name that is also a phrase, a multi-word name that belongs in phrases). Every string
stays reachable, so a rollback is a `git checkout` of the JSON, and the pipeline's output is
unchanged by the file rewrite.

`status` is what makes "verified" usable: a term the wiki confirmed but this library never says
is `adjudicated` (coverage), not `in_service` (what a prompt or corrector may use). The
counts printed per glossary are the ones the audit needed and no existing tool produced.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dubtitlerr.glossary import glossary_acquire, glossary_lock, terms

SIDECAR = (".acquire-cache.json", ".lastrun.json", ".journal.json", ".cleanup.json", ".review-pending")


def _paths(target: str) -> list[str]:
    if target.endswith(".json"):
        return [target]
    out = []
    for path in sorted(glob.glob(os.path.join(target, "*.json"))):
        name = os.path.basename(path)
        if any(s in name for s in (".lock", ".bak-")) or name.endswith(SIDECAR):
            continue
        out.append(path)
    return out


def _load(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError) as exc:
        print(f"  unreadable: {exc}")
        return None
    if not isinstance(cfg, dict) or not (cfg.get("names") or cfg.get("phrases") or cfg.get("hard_fixes")):
        return None
    return cfg


def _llm(prompt: str) -> str:
    """One request through the pipeline's own adjudication transport (the verify backend and its
    settings), so this tool inherits whatever model, key and fallbacks the stages already use."""
    from dubtitlerr.core import common
    from dubtitlerr.glossary import glossary_verify

    settings = dict(glossary_verify.llm_settings())
    settings["max_tokens"] = 1200
    settings["first_line"] = False
    settings["openai_extra_body"] = settings.get("openai_extra_body") or '{"thinking": false}'
    return common.llm_chat(prompt, **settings) or ""


def classify(path: str, cfg: dict, write: bool) -> dict:
    """Name the kind of every term that has none recorded. One batched request per chunk."""
    reg = terms.normalize(cfg)
    known = set(reg["kinds"])
    candidates: list[str] = []
    seen = set()
    for text in list(cfg.get("names") or []) + list(cfg.get("phrases") or []) + list(cfg.get("verified") or []):
        key = terms.fold(str(text))
        if key and key not in known and key not in seen:
            seen.add(key)
            candidates.append(str(text))
    if not candidates:
        return {"asked": 0, "named": 0, "unanswered": 0}
    kinds_new, unanswered = terms.classify_terms(candidates, cfg.get("show") or os.path.basename(path)[:-5], llm=_llm)
    if write and kinds_new:
        with glossary_lock.locked(path, "schema-classify", announce=True) as held:
            if not held:
                return {"asked": len(candidates), "named": 0, "unanswered": len(candidates), "busy": True}
            # Re-read under the lock: the model requests take minutes, and a mine sweep, the editor
            # or the review policy may have written this file meanwhile. Merge only the new kinds
            # into the fresh copy, and never over a kind recorded since (a human edit wins).
            fresh = _load(path)
            if fresh is None:
                return {"asked": len(candidates), "named": 0, "unanswered": len(candidates), "unreadable": True}
            merged = {terms.fold(k): v for k, v in (fresh.get("kinds") or {}).items()}
            added = {k: v for k, v in kinds_new.items() if k not in merged}
            merged.update(added)
            fresh["kinds"] = dict(sorted(merged.items()))
            glossary_acquire._write_json(path, fresh)
        kinds_new = added
    return {"asked": len(candidates), "named": len(kinds_new), "unanswered": len(unanswered)}


def report(path: str, cfg: dict) -> dict:
    """One glossary's registry numbers. Pure."""
    cov = terms.coverage(cfg)
    reg = terms.normalize(cfg)
    raw_names = [str(n) for n in cfg.get("names") or []]
    folds = [terms.fold(n) for n in raw_names]
    return {
        "show": cfg.get("show") or os.path.basename(path)[:-5],
        "schema": cfg.get("schema", 2),
        "names": len(reg["names"]),
        "phrases": len(reg["phrases"]),
        "fixes": len(cfg.get("hard_fixes") or {}),
        "kinds": cov["by_kind"],
        "status": cov["by_status"],
        "in_service": cov["in_service"],
        "excluded_from_runtime": cov["excluded_from_runtime"],
        "verified": cov["verified"],
        "verified_not_in_service": cov["verified_not_in_service"],
        "duplicate_names": len(folds) - len(set(folds)),
        "promoted_to_phrases": reg["promoted_to_phrases"],
        "multiword_in_names": sum(1 for n in reg["names"] if " " in n.strip()),
        "inferred_kinds": len(reg["inferred"]),
    }


def _fmt(r: dict) -> str:
    kinds = ", ".join(f"{k}:{v}" for k, v in r["kinds"].items()) or "-"
    return (
        f"  {r['show']}  [schema {r['schema']}]\n"
        f"    names {r['names']}  phrases {r['phrases']}  fixes {r['fixes']}  "
        f"in-service {r['in_service']}  buried {r['excluded_from_runtime']}  verified {r['verified']} "
        f"(not in service: {r['verified_not_in_service']})\n"
        f"    kinds: {kinds}   inferred: {r['inferred_kinds']}\n"
        f"    duplicate names {r['duplicate_names']}  multiword-in-names {r['multiword_in_names']}  "
        f"moved-to-phrases {r['promoted_to_phrases']}"
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "glossary schema").splitlines()[0])
    ap.add_argument("target", help="a glossary .json or a directory of them")
    ap.add_argument("--migrate", action="store_true", help="show the schema-3 migration result")
    ap.add_argument("--write", action="store_true", help="with --migrate: write the migrated file")
    ap.add_argument(
        "--classify", action="store_true", help="ask the model to name each term's kind (paid requests even without --write)"
    )
    ap.add_argument("--json", action="store_true", help="machine-readable report")
    args = ap.parse_args(argv)

    paths = _paths(args.target)
    if not paths:
        print(f"no glossaries found under {args.target}")
        return 1

    rows, changed = [], 0
    for path in paths:
        cfg = _load(path)
        if cfg is None:
            continue
        row = report(path, cfg)
        if args.classify:
            row["classify"] = classify(path, cfg, args.write)
        if args.migrate:
            new, rep = terms.migrate(cfg)
            row["migrate"] = {"promoted_to_phrases": rep["promoted_to_phrases"], "before": rep["before"], "after": rep["after"]}
            if args.write:
                with glossary_lock.locked(path, "schema", announce=True) as held:
                    if not held:
                        print(f"  busy, skipped: {path}")
                        continue
                    glossary_acquire._write_json(path, new)
                changed += 1
        rows.append(row)

    if args.json:
        print(json.dumps(rows, indent=2, sort_keys=True))
    else:
        print(f"{len(rows)} glossary file(s) under {args.target}")
        for row in rows:
            print(_fmt(row))
            if "classify" in row:
                c = row["classify"]
                print(f"    classify: asked {c['asked']}, named {c['named']}, unanswered {c['unanswered']}")
            if "migrate" in row:
                after = row["migrate"]["after"]
                print(f"    -> migrated: in-service {after['in_service']}, kinds {after['by_kind']}, status {after['by_status']}")
        if args.migrate:
            print(f"\n{'wrote' if args.write else 'would write (dry run)'}: {changed if args.write else len(rows)} file(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
