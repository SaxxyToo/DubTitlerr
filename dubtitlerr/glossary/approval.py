"""Show-level glossary approval (#450): the owner approves each show's glossary once.

With ``GLOSSARY_APPROVAL`` on (glossary.approval_required), nothing learned automatically changes
a glossary: acquire, verify, the miner and the review policy leave ``awaiting-approval`` flags
(``proposals``). The review page lists them with every entry's source; **Approve** accepts the
proposals still pending, through glossary_acquire.record_decision (the same function as a single
accept), and records ``approval: {state, at, by}`` in the file. Until a show is approved its
episodes are held: generate transcribes nothing for it (``held``).

Approval is per show and survives later proposals: a name learned after approval waits in the
queue as before, and the approved glossary keeps working meanwhile.

CLI, for gen_loop.sh (stdlib + the glossary package only):

    python3 -m dubtitlerr.glossary.approval count <glossary.json>
        prints the number of pending proposals (0 when approval is off or the file is missing)
    python3 -m dubtitlerr.glossary.approval notify <glossary.json> <count before>
        sends ``review.pending`` when the prep steps added proposals
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from dubtitlerr.glossary import glossary

APPROVED = "approved"
WITHDRAWN = "withdrawn"

# Where an entry came from, as the page labels it. Checked in this order.
SOURCE_PERSON = "person"
SOURCE_WIKI = "wiki"
SOURCE_ACQUIRE = "acquire"
SOURCE_NONE = "no-record"


def is_approved(cfg: dict) -> bool:
    rec = cfg.get("approval")
    return isinstance(rec, dict) and rec.get("state") == APPROVED


def _reason(meta) -> str:
    return meta if isinstance(meta, str) else str((meta or {}).get("reason") or "")


def proposals(cfg: dict) -> list:
    """The flagged terms that wait for approval, in file order."""
    flagged = cfg.get("flagged")
    if not isinstance(flagged, dict):
        return []
    return [t for t, m in flagged.items() if _reason(m) == glossary.APPROVAL_REASON]


def _fold(s) -> str:
    return str(s).casefold()


def sources(cfg: dict) -> dict:
    """{"names": {term: source}, "phrases": {...}, "hard_fixes": {...}} for the page's labels.

    A name is ``wiki`` when verify confirmed it (``verified``), ``person`` or ``acquire`` when an
    acquired record put it there, and otherwise ``no-record``: the file does not say where it came
    from (the miner, an editor add or an old migration), and the page says so rather than guess. A
    hard fix is ``person`` when a reviewer accepted it, ``acquire`` when a run wrote it, else
    ``no-record``."""
    verified = cfg.get("verified") or []
    if isinstance(verified, dict):
        verified = list(verified)
    wiki = {_fold(v) for v in verified}
    acquired = cfg.get("acquired") if isinstance(cfg.get("acquired"), dict) else {}
    by_canon = {}
    for rec in acquired.values():
        if isinstance(rec, dict) and rec.get("canonical"):
            human = rec.get("run") == "review" or rec.get("reason") == "human"
            by_canon.setdefault(_fold(rec["canonical"]), SOURCE_PERSON if human else SOURCE_ACQUIRE)
    out = {"names": {}, "phrases": {}, "hard_fixes": {}}
    for key in ("names", "phrases"):
        for term in cfg.get(key) or []:
            f = _fold(term)
            out[key][str(term)] = (
                by_canon.get(f)
                if by_canon.get(f) == SOURCE_PERSON
                else (SOURCE_WIKI if f in wiki else by_canon.get(f, SOURCE_NONE))
            )
    lower_acq = {_fold(k): v for k, v in acquired.items()}
    for term in cfg.get("hard_fixes") or {}:
        rec = lower_acq.get(_fold(term))
        if not isinstance(rec, dict):
            out["hard_fixes"][str(term)] = SOURCE_NONE
        elif rec.get("run") == "review" or rec.get("reason") == "human":
            out["hard_fixes"][str(term)] = SOURCE_PERSON
        else:
            out["hard_fixes"][str(term)] = SOURCE_ACQUIRE
    return out


def approve(cfg: dict, by: str, at: str) -> tuple[dict, int, int]:
    """(new cfg, accepted, left) -- accept every pending proposal a person may accept, then record
    the approval. A proposal whose accept would be refused (an unsafe canonical) stays flagged."""
    from dubtitlerr.glossary import glossary_acquire  # heavy; only the write path needs it

    new = cfg
    accepted = 0
    for term in proposals(cfg):
        meta = (new.get("flagged") or {}).get(term)
        if glossary_acquire.accept_effect(term, meta) in ("refused", "none"):
            continue
        new = glossary_acquire.record_decision(new, term, accept=True)
        accepted += 1
    new = dict(new)
    new["approval"] = {"state": APPROVED, "at": at, "by": by}
    return new, accepted, len(proposals(new))


def withdraw(cfg: dict, by: str, at: str) -> dict:
    new = dict(cfg)
    new["approval"] = {"state": WITHDRAWN, "at": at, "by": by}
    return new


def held(path: str) -> str:
    """Why generate must not process this show now, or "" when it may.

    Off unless GLOSSARY_APPROVAL is on. A missing or unreadable glossary is held too: there is
    nothing a person has approved, so the episodes would be transcribed against nothing checked."""
    if not glossary.approval_required():
        return ""
    if not path or not os.path.exists(path):
        return "no glossary file yet, so nothing has been approved"
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return "the glossary could not be read"
    if not isinstance(cfg, dict) or not is_approved(cfg):
        return "the glossary awaits approval on the review page"
    return ""


def _count(path: str) -> int:
    if not glossary.approval_required() or not path or not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return 0
    return len(proposals(cfg)) if isinstance(cfg, dict) else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Glossary approval helpers for the loops.")
    ap.add_argument("action", choices=("count", "notify"))
    ap.add_argument("glossary")
    ap.add_argument("before", nargs="?", type=int, default=0)
    a = ap.parse_args(argv)
    n = _count(a.glossary)
    if a.action == "count":
        print(n)
        return 0
    if n > a.before:
        from dubtitlerr.core import notify

        show = os.path.splitext(os.path.basename(a.glossary))[0]
        notify.emit(
            "review.pending",
            f"{show}: {n - a.before} new glossary name(s) to approve ({n} waiting)",
            counts={"glossary_proposals": n, "new": n - a.before},
            loop="generate",
            detail={"show": show, "kind": "glossary-approval"},
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
