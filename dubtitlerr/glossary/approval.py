"""Show-level glossary approval (#450): the owner approves each show's glossary once.

Nothing learned automatically changes a glossary: acquire, verify and the miner leave
``awaiting-approval`` flags (``proposals``). The review page lists them with every entry's source; **Approve** accepts the
proposals still pending, through glossary_acquire.record_decision (the same function as a single
accept), and records ``approval: {state, at, by}`` in the file. Until a show is approved its
page says so. Nothing is held for it since #645.

Approval is per show and survives later proposals: a name learned after approval waits in the
queue as before, and the approved glossary keeps working meanwhile. Approving covers every entry
the file holds: no automatic step removes or replaces one of its fixes afterwards.

CLI, for gen_loop.sh (stdlib + the glossary package only):

    python3 -m dubtitlerr.glossary.approval ensure <glossary.json>
        writes an empty glossary when the show has none: it holds the show's settings and what a person accepts
"""

from __future__ import annotations

import argparse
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


def is_starter(cfg: dict) -> bool:
    """An empty glossary nobody has approved: what ``ensure`` writes, before anything was found or decided."""
    return not is_approved(cfg) and not any(cfg.get(k) for k in ("names", "phrases", "hard_fixes", "flagged", "known"))


def ensure(path: str) -> bool:
    """Give a show without a glossary an empty one. A release with no English subtitles has nothing to
    mine, so without this the show would be held with nothing on the review page to approve."""
    from dubtitlerr.glossary import glossary_acquire, glossary_lock

    with glossary_lock.locked(path, "approval") as ok:
        if not ok or os.path.exists(path):
            return False
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        show = os.path.splitext(os.path.basename(path))[0]
        glossary_acquire._write_json(path, {"show": show, "initial_prompt": "", "names": [], "phrases": [], "hard_fixes": {}})
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Give a show an empty glossary file when it has none.")
    ap.add_argument("action", choices=("ensure",))
    ap.add_argument("glossary", help="<glossary.json>")
    a = ap.parse_args(argv)
    if ensure(a.glossary):
        print(f"glossary: {os.path.basename(a.glossary)[:-5]} had no file; it has an empty one now")
    return 0


if __name__ == "__main__":
    sys.exit(main())
