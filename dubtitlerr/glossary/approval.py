"""Show-level glossary approval (#450): the owner approves each show's glossary once.

Nothing learned automatically changes a glossary: acquire, verify and the miner leave
``awaiting-approval`` flags (``proposals``). The review page lists them with every entry's source; **Approve** accepts the
proposals still pending, through glossary_acquire.record_decision (the same function as a single
accept), and records ``approval: {state, at, by}`` in the file. Until a show is approved its
episodes are held: generate transcribes nothing for it (``held``).

Approval is per show and survives later proposals: a name learned after approval waits in the
queue as before, and the approved glossary keeps working meanwhile. Approving covers every entry
the file holds: no automatic step removes or replaces one of its fixes afterwards.

CLI, for gen_loop.sh (stdlib + the glossary package only):

    python3 -m dubtitlerr.glossary.approval count <glossary.json>
        prints the number of pending proposals (0 when the file is missing)
    python3 -m dubtitlerr.glossary.approval ensure <glossary.json>
        writes an empty glossary when the show has none, so there is something to approve
    python3 -m dubtitlerr.glossary.approval notify <glossary.json> <count before>
        sends ``review.pending`` when the prep steps added proposals
    python3 -m dubtitlerr.glossary.approval waiting <glossary dir>
        sends one ``review.pending`` naming the shows that wait for a first approval; each show once
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

from dubtitlerr.glossary import glossary

APPROVED = "approved"
WITHDRAWN = "withdrawn"
AWAITING = "awaiting"  # the owner has been told once that this show waits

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

    A missing or unreadable glossary is held too: there is nothing a person has approved, so the
    episodes would be transcribed against nothing checked. gen_loop gives such a show an empty
    glossary first (``ensure``), so it can be approved."""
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
    if not path or not os.path.exists(path):
        return 0
    try:
        with open(path, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return 0
    return len(proposals(cfg)) if isinstance(cfg, dict) else 0


def is_starter(cfg: dict) -> bool:
    """A glossary nobody has approved that holds nothing but the wiki's or acquire's own proposals: what
    ``ensure`` writes, before the miner found anything or a person decided anything.

    Those proposals name their ``source`` and the miner's do not. They come from the wiki or the transcript,
    so they say nothing about whether the subtitles were mined: a show that gains subtitles later still is."""
    if is_approved(cfg) or any(cfg.get(k) for k in ("names", "phrases", "hard_fixes", "known")):
        return False
    flagged = cfg.get("flagged") or {}
    return isinstance(flagged, dict) and all(
        isinstance(m, dict) and _reason(m) == glossary.APPROVAL_REASON and m.get("source") in ("wiki", "transcript")
        for m in flagged.values()
    )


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


def announce_waiting(directory: str) -> list:
    """The shows newly waiting for a first approval; tells the owner about all of them in one notice.
    Each file then carries ``approval: {state: awaiting}``, so a show is announced once."""
    from dubtitlerr.core import notify
    from dubtitlerr.glossary import glossary_acquire, glossary_lock
    from dubtitlerr.glossary.review_policy import SIDECAR

    told = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return told
    for name in names:
        path = os.path.join(directory, name)
        if not name.endswith(".json") or SIDECAR.search(name) or not os.path.isfile(path):
            continue
        with glossary_lock.locked(path, "approval") as ok:
            if not ok:
                continue  # busy: the next sweep announces it
            try:
                with open(path, encoding="utf-8") as f:
                    cfg = json.load(f)
                if not isinstance(cfg, dict) or isinstance(cfg.get("approval"), dict):
                    continue
                at = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
                glossary_acquire._write_json(path, {**cfg, "approval": {"state": AWAITING, "at": at, "by": "system"}})
            except (OSError, ValueError):
                continue
        told.append(name[:-5])
    if told:
        more = f" and {len(told) - 5} more" if len(told) > 5 else ""
        notify.emit(
            "review.pending",
            f"{len(told)} show(s) wait for glossary approval; nothing new is transcribed for them until then: "
            + ", ".join(told[:5])
            + more,
            counts={"shows_awaiting_approval": len(told)},
            loop="generate",
            detail={"shows": told, "kind": "glossary-approval"},
        )
    return told


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Glossary approval helpers for the loops.")
    ap.add_argument("action", choices=("count", "ensure", "notify", "waiting"))
    ap.add_argument("glossary", help="<glossary.json>, or the glossary directory for `waiting`")
    ap.add_argument("before", nargs="?", type=int, default=0)
    a = ap.parse_args(argv)
    if a.action == "ensure":
        if ensure(a.glossary):
            print(f"approval: {os.path.basename(a.glossary)[:-5]} had no glossary; an empty one now waits for approval")
        return 0
    if a.action == "waiting":
        announce_waiting(a.glossary)
        return 0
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
