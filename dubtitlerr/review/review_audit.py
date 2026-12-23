#!/usr/bin/env python3
"""P33 audit-first surface: what the app decided, why, and one-tap undo.

Until now the review workspace opened on a pending gate: a list of questions the pipeline
could not settle, with no record of the decisions it HAD taken. That is backwards. Most of
the daily volume is decisions the app already made (P32 dismisses noise, tier-2 applies a
corroborated respelling, P33 expires a stale item); the exceptions are few. This module is
the feed of those auto decisions and the undo that makes them safe:

    GET  /api/audit          recent auto decisions, newest first, with their evidence
    POST /api/audit/undo     reverse one, restoring the prior state and recording the reversal

The source is each episode's own audit (P33 expiry and queue bound). Every reversal appends its own line: an undo
is itself a decision, and the next reader must see it.

An id is derived from the record's own content (kind, target, at), never a list offset: a
stale tab must never undo a different decision than the one it showed.
"""

from __future__ import annotations

import hashlib
import json
import os

from dubtitlerr.core import artifact_store, decisions, queue_hygiene, queue_policy, unresolved

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def glossary_dir() -> str:
    return os.environ.get("GLOSSARY_DIR") or getattr(decisions, "GLOSSARY_DIR", "/config/glossaries")


def media_roots() -> list:
    roots = []
    for name in ("MEDIA_ROOT", "ANIME_ROOT", "DUB_MEDIA_ROOT"):
        value = (os.environ.get(name) or "").strip()
        if value:
            roots.append(value)
            break
    return roots or ["/data/media"]


def _queue_audit_stems() -> list:
    """Every episode stem holding a queue audit row, limited to the configured media roots."""
    stems = []
    for root in media_roots():
        try:
            stems += artifact_store.stems(root=root, kind=unresolved.AUDIT_KIND)
        except Exception:  # noqa: BLE001, S110
            # An unreadable store contributes no rows; the glossary files still do.
            pass
    return sorted(set(stems))


def item_id(kind: str, target: str, at, extra: str = "") -> str:
    return hashlib.sha256(json.dumps([kind, target, at, extra]).encode()).hexdigest()[:16]


def _at(rec: dict) -> float:
    value = rec.get("at")
    try:
        return float(value)
    except (TypeError, ValueError):
        return queue_policy.parse_time(rec.get("at_iso")) or 0.0


def _queue_item(rec: dict, stem: str) -> dict:
    kind = str(rec.get("kind") or "")
    return {
        "id": item_id("queue", f"{stem}|{rec.get('index')}", _at(rec), kind),
        "kind": "queue",
        "decision": kind,
        "at": _at(rec),
        "show": os.path.basename(os.path.dirname(os.path.dirname(stem))),
        "stem": stem,
        "index": rec.get("index"),
        "reason": f"{rec.get('stage', '')}/{rec.get('reason', '')}",
        "original_text": rec.get("original_text"),
        "days": rec.get("days"),
        "by": "auto" if kind != "undo-expiry" else "operator",
        "undoable": kind in ("expiry", "queue-bound"),
        "detail": rec,
    }


def feed(limit: int = DEFAULT_LIMIT, show: str = "") -> dict:
    """Recent auto decisions across every queue, newest first. Fails open with []."""
    try:
        limit = max(1, min(int(limit), MAX_LIMIT))
    except (TypeError, ValueError):
        limit = DEFAULT_LIMIT
    items: list = []
    for stem in _queue_audit_stems():
        for rec in unresolved.audit(stem, limit):
            if isinstance(rec, dict):
                items.append(_queue_item(rec, stem))
    if show:
        wanted = show.strip().casefold()
        items = [i for i in items if str(i.get("show") or "").casefold() == wanted]
    items.sort(key=lambda i: i["at"], reverse=True)
    counts: dict = {}
    for i in items:
        counts[i["decision"]] = counts.get(i["decision"], 0) + 1
    return {
        "decisions": items[:limit],
        "counts": dict(sorted(counts.items())),
        "undoable": sum(1 for i in items if i["undoable"]),
        "policy": queue_policy.POLICY_VERSION,
    }


def _find(item_id_: str, show: str = "") -> dict | None:
    for item in feed(MAX_LIMIT, show)["decisions"]:
        if item["id"] == item_id_:
            return item
    return None


def _undo_queue(item: dict) -> tuple:
    stem = str(item.get("stem") or "")
    try:
        index = int(item.get("index"))
    except (TypeError, ValueError):
        return 422, {"error": "not an expiry record"}
    if unresolved.undo_expire(stem, index):
        return 200, {"ok": True, "restored": {"stem": stem, "index": index}, "id": item["id"]}
    return 409, {"error": "that entry is no longer expired (already restored or rewritten)"}


def undo(item_id_: str) -> tuple:
    """Reverse one auto decision: (status, payload). Restores the prior state and audits it."""
    if not isinstance(item_id_, str) or not item_id_.strip():
        return 400, {"error": "id required"}
    item = _find(item_id_.strip())
    if item is None:
        return 404, {"error": "no such decision (or it aged out of the audit)"}
    if not item["undoable"]:
        return 409, {"error": "that decision is not reversible from here"}
    if item["kind"] == "queue":
        return _undo_queue(item)
    return 409, {"error": "unknown decision source"}


def queues() -> dict:
    """Queue health for the audit view: what is open, by class, with the self-report.

    Every number here is derived from the same counters that bound the queues, so the page
    cannot show a pile the pipeline does not have."""
    out = {"policy": queue_policy.POLICY_VERSION, "expiry_days": queue_policy.EXPIRY_DAYS, "max": queue_policy.QUEUE_MAX}
    out["glossary"] = queue_hygiene.sweep_glossaries(glossary_dir())
    return out
