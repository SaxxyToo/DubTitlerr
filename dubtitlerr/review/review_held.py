"""#450: the episodes the final check held back, for the review page.

The owner's decision (#450): only two things reach a person -- an episode the final check refused,
with a one-line reason, and a name decision the glossary cannot settle. Name decisions are the
Glossary page's proposals. This module is the other half: every episode that is held today.

An episode is held when either
* gate_fix gave up on it and parked it (the ``parked`` store row, with gate_fix's one-line summary), or
* the publish gate refused it and nothing parked it (``mux`` stage ``refused``, e.g. GATE_FIX=0).

A held episode keeps whatever subtitle it already had: only the publish step writes the delivered
file, and it never runs for a refused episode (merge_pass.sh). Read-only: nothing here changes a
record.
"""

from __future__ import annotations

import os

from dubtitlerr.core import artifact_store, common, merge_scope

PARK_KIND = "parked"  # gate_fix.PARK_KIND; not imported so the review server stays light (a test pins it)
STAGES_KIND = "stages"
LIMIT = 200
REASON_MAX = 240


def _one_line(text, fallback: str) -> str:
    line = " ".join(str(text or "").split())
    if not line:
        return fallback
    return line if len(line) <= REASON_MAX else line[: REASON_MAX - 1].rstrip() + "…"


def _where(stem: str, roots) -> tuple[str, str]:
    """(show, episode) for display: the show folder below a library root, and the file name."""
    for root in roots or []:
        if root and os.path.abspath(stem).startswith(os.path.abspath(root).rstrip(os.sep) + os.sep):
            return merge_scope.show_of(os.path.abspath(stem), os.path.abspath(root)), os.path.basename(stem)
    parent = os.path.basename(os.path.dirname(stem))
    if parent.lower().startswith("season") or parent.lower().startswith("specials"):
        parent = os.path.basename(os.path.dirname(os.path.dirname(stem)))
    return parent, os.path.basename(stem)


def held(roots=None, limit: int = LIMIT) -> dict:
    """{"held": [{show, episode, kind, at, reason, faults}], "total": n}, newest first."""
    rows: dict[str, dict] = {}
    for stem in artifact_store.stems(kind=PARK_KIND):
        try:
            doc = artifact_store.get_json(stem, PARK_KIND)
        except Exception:  # noqa: BLE001 - one unreadable row must not hide the rest
            doc = None
        if not isinstance(doc, dict) or not doc.get("parked"):
            continue
        fails = doc.get("fails") if isinstance(doc.get("fails"), list) else []
        rows[stem] = {
            "kind": "parked",
            "at": doc.get("at") if isinstance(doc.get("at"), (int, float)) else None,
            "reason": _one_line(doc.get("summary"), "the final check refused it and the automatic fix gave up"),
            "faults": len(fails),
        }
    for stem in artifact_store.stems(kind=STAGES_KIND):
        if stem in rows:
            continue
        mux = common.read_stages(stem).get("mux") or {}
        if mux.get("outcome") != "refused":
            continue
        rows[stem] = {
            "kind": "refused",
            "at": mux.get("at") if isinstance(mux.get("at"), (int, float)) else None,
            "reason": _one_line(None, "the final check refused it"),
            "faults": None,
        }
    out = []
    for stem, row in rows.items():
        show, episode = _where(stem, roots)
        out.append({"show": show, "episode": episode, **row})
    out.sort(key=lambda r: (-(r["at"] or 0), r["show"], r["episode"]))
    return {"held": out[:limit], "total": len(out)}
