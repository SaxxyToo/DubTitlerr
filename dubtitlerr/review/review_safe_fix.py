"""#520: the safe-fix batch -- preview what the fixers will do, apply it as one unit, undo once.

The publish gate refuses a file over layout faults the pipeline itself introduced, and
`pipeline/gate_fix.py` already owns the bounded, deterministic repair for every one of them. What
was missing is the operator's access to it: until now the only route was to wait for the pipeline's
next pass, so a file whose only faults are safe-fixable sat refused while nobody could press the
button.

This module is that button, and it adds no fixer of its own. It calls `gate_fix.attempt` twice at
most (once dry, once for real) and does exactly three things around it:

* **Preview** -- the gate findings, the actions the fixers would take per cue, and the exact text
  before/after, so the operator sees the change before it lands. `attempt(dry_run=True)` supplies
  this; the dry run writes nothing (that contract is `gate_fix`'s own).
* **Apply** -- one copy of the artifact is kept first, then the real attempt, then the mux stamp is
  dropped so the merge pass picks the corrected sidecar up. A stamp is what makes an episode
  "already muxed"; dropping it is how a human change reaches the video (the same mechanism
  `review_apply.apply_episode` uses).
* **Undo** -- the kept copy is put back byte for byte and the hash is compared, so "undo" is a fact
  and not a hope. One batch, one undo step: the copy is replaced per batch, never accumulated.
  Undo only ever reverses the batch itself: if the file is no longer the one the batch wrote (the
  pipeline rebuilt the episode since), the older copy is discarded and nothing is restored.

What it will not do: apply anything the gate would still refuse (`gate_fix` already refuses to
write a partial fix, and this module never bypasses that), touch an episode whose artifact is
missing, or invent an action `gate_fix` did not report.
"""

from __future__ import annotations

import hashlib
import os

from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write_bytes
from dubtitlerr.pipeline import gate_fix

BACKUP_SUFFIX = ".safefix.bak"
APPLIED_KIND = "safe-fix"  # store record: which file the last batch wrote, and its hash
_DROP = ("drop-music",)


def _sha(path: str) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def _cue_rows(path: str, text: str) -> list[dict]:
    """The cues of a rendered product, as (start, end, text) rows, for a before/after view.

    Parsed with the renderer's own inverse so the before/after view cannot disagree with the gate
    about what a cue is; ``path`` is what tells the parser which format the text is in.
    """
    rows = []
    for idx, (start, end, body) in enumerate(gate_fix._parse_rendered(path, text)):
        rows.append({"index": idx, "start": start, "end": end, "text": body.replace("\n", " ")})
    return rows


def _diff(before: list[dict], after: list[dict]) -> list[dict]:
    """Cues whose text or timing differ, with both sides. Index-aligned: a dropped music card
    shifts nothing because the renderer keeps the surviving cues in order and the row count
    difference is reported separately."""
    out = []
    for i, b in enumerate(before):
        a = after[i] if i < len(after) else None
        if a is None or a["text"] != b["text"] or a["start"] != b["start"] or a["end"] != b["end"]:
            out.append({"index": i, "before": b, "after": a})
    return out


def preview(stem: str, duration: float | None = None) -> dict:
    """What the safe-fix batch would do, without touching a byte."""
    result = gate_fix.attempt(stem, duration=duration, dry_run=True)
    path = result.get("artifact")
    product = result.get("product")
    payload = {
        "stem": stem,
        "artifact": os.path.basename(path) if path else None,
        "outcome": result.get("outcome"),
        "summary": result.get("summary"),
        "defects": list(result.get("fails") or []),
        "defects_after": list(result.get("fails_after") or []),
        "actions": list(result.get("fixes") or []),
        "corrections": list(result.get("corrections") or []),
        "would_pass": not (result.get("fails_after") or []) and result.get("outcome") in ("fixed", "corrected"),
        "changes": [],
    }
    if product and path:
        try:
            before_text = open(path, encoding="utf-8-sig", errors="replace").read()  # noqa: SIM115 - one read, closed below
        except OSError:
            before_text = ""
        if before_text:
            payload["changes"] = _diff(_cue_rows(path, before_text), _cue_rows(path, product))
    return payload


def apply(stem: str, duration: float | None = None) -> dict:
    """Run the batch for real: keep one copy, fix through gate_fix, re-open the episode for mux."""
    preview_row = preview(stem, duration=duration)
    if not preview_row["would_pass"]:
        return {
            "stem": stem,
            "applied": False,
            "preview": preview_row,
            "reason": "the batch would not make this file pass the gate",
        }

    path = _artifact_path(stem)
    if not path or not os.path.exists(path):
        return {"stem": stem, "applied": False, "reason": "no subtitle artifact"}

    before_sha = _sha(path)
    keep = path + BACKUP_SUFFIX
    try:
        with open(path, "rb") as src, open(keep, "wb") as dst:
            dst.write(src.read())
    except OSError as exc:
        return {"stem": stem, "applied": False, "reason": f"could not keep a copy: {type(exc).__name__}"}

    result = gate_fix.attempt(stem, duration=duration, dry_run=False)
    after_sha = _sha(path)
    if result.get("outcome") not in ("fixed", "corrected"):
        _restore(keep, path)
        return {
            "stem": stem,
            "applied": False,
            "reason": result.get("summary") or result.get("outcome"),
            "outcome": result.get("outcome"),
        }
    remembered = _remember(stem, path, after_sha)
    requeued = _drop_stamp(stem)
    return {
        "stem": stem,
        "applied": True,
        "outcome": result.get("outcome"),
        "summary": result.get("summary"),
        "changes": preview_row["changes"],
        "sha_before": before_sha,
        "sha_after": after_sha,
        "requeued_for_mux": requeued,
        "undo_available": remembered,
    }


def undo(stem: str) -> dict:
    """Put the kept copy back, byte for byte, and prove it. Refused once the file has moved on."""
    path = _artifact_path(stem)
    if not path:
        return {"stem": stem, "undone": False, "reason": "no subtitle artifact"}
    keep = path + BACKUP_SUFFIX
    if not os.path.exists(keep):
        return {"stem": stem, "undone": False, "reason": "nothing to undo for this episode"}
    if not _still_ours(stem, path):
        _forget(stem, keep)
        return {
            "stem": stem,
            "undone": False,
            "reason": "the subtitle has changed since this fix, so the older version was not put back",
        }
    expected = _sha(keep)
    if not _restore(keep, path):
        return {"stem": stem, "undone": False, "reason": "restore failed"}
    _forget(stem, keep)
    requeued = _drop_stamp(stem)
    return {
        "stem": stem,
        "undone": True,
        "sha": _sha(path),
        "expected": expected,
        "verified": _sha(path) == expected,
        "requeued_for_mux": requeued,
    }


def _restore(keep: str, path: str) -> bool:
    try:
        with open(keep, "rb") as src:
            data = src.read()
        atomic_write_bytes(path, data, mode=MODE_KEEP)
        return True
    except OSError:
        return False


def _remember(stem: str, path: str, sha: str | None) -> bool:
    """Record what the batch wrote. False means no undo will be offered: without the record there is
    no telling the batch's file from a newer one."""
    from dubtitlerr.core import artifact_store

    try:
        artifact_store.put_json(stem, APPLIED_KIND, {"file": os.path.basename(path), "sha256": sha})
        return bool(sha)
    except Exception:  # noqa: BLE001 - the fix itself landed; only its undo is unavailable
        return False


def _still_ours(stem: str, path: str) -> bool:
    from dubtitlerr.core import artifact_store

    try:
        doc = artifact_store.get_json(stem, APPLIED_KIND)
    except Exception:  # noqa: BLE001 - unreadable reads as "cannot tell", and undo is refused
        return False
    now = _sha(path)
    return isinstance(doc, dict) and doc.get("file") == os.path.basename(path) and now is not None and doc.get("sha256") == now


def _forget(stem: str, keep: str) -> None:
    """The undo step is spent, or can no longer apply: drop the copy and its record."""
    from dubtitlerr.core import artifact_store

    try:
        os.remove(keep)
    except OSError:
        pass  # a leftover copy is harmless: without the record it can never be restored
    try:
        artifact_store.delete(stem, APPLIED_KIND)
    except Exception:  # noqa: BLE001, S110 - a leftover record only matches the file it describes
        pass


def _artifact_path(stem: str) -> str | None:
    path, _cues, _render = gate_fix.load_artifact(stem)
    return path


def _drop_stamp(stem: str) -> bool:
    """Re-open the episode for the merge pass, the way review_apply does after a verdict."""
    from dubtitlerr.core import artifact_store

    try:
        return bool(artifact_store.delete(stem, "done"))
    except Exception:  # noqa: BLE001 - a missing store must not lose the fix that already landed
        return False


def handle(stem: str, apply: bool = False) -> dict:
    """The route's entry point: one stem in, preview or apply out. No stem is a plain error, not
    a silent no-op, so a caller that forgot it sees the refusal."""
    if not stem:
        return {"error": "stem required"}
    return globals()["apply"](stem) if apply else preview(stem)
