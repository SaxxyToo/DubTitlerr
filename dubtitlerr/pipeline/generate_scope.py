"""Which episodes a run touches, and the report that explains why.

Tiers decide whether a file can be served from cached words or must be transcribed;
`since`/`force` narrow the partition; the run report records what was chosen, so a surprising
sweep can be explained after the fact instead of re-run to find out.
"""

import json
import os

from dubtitlerr.core import artifact_store, common, names
from dubtitlerr.core.common import (
    STAMP_SUFFIX,
    atomic_write,
    delivered_file_missing,
    read_stamp,
    read_words,
    stale_tiers,
    stamp_valid,
)
from dubtitlerr.pipeline import generate_config as gc
from dubtitlerr.pipeline.generate_artifacts import decoder_identity
from dubtitlerr.pipeline.generate_common import log


def partition_todo(files):
    """Split outstanding work by TIER: ``(transcribe_todo, text_todo)``.

    An episode whose transcript is current and whose words.json is usable needs only the
    text stages, which cost CPU minutes. Without this split a TEXT_VERSION bump sends
    every one of those episodes back through the decoder -- for the live library that is
    576 episodes and roughly two GPU-days, which is precisely the cost the tier split
    exists to remove.

    An episode that is text-stale but has NO usable words.json goes to the transcribe
    queue: it transcribes once and gains a sidecar. That is a migration, not a bump, and
    it is far better than being skipped forever for want of a cache."""
    transcribe_todo, text_todo = [], []
    for v in files:
        tier = _tier_for_file(v)
        if tier == "transcribe":
            transcribe_todo.append(v)
        elif tier == "text":
            text_todo.append(v)
    return transcribe_todo, text_todo


def _tier_for_file(v):
    stem = os.path.splitext(v)[0]
    if artifact_store.exists(stem, gc.FAIL_KIND):
        return None  # poison marker wins, exactly as in needs_work()
    stamp = read_stamp(stem + STAMP_SUFFIX)
    stale = stale_tiers(stamp, v)
    if not stale and not delivered_file_missing(stamp, v):
        return None
    if "transcribe" in stale:
        return "transcribe"
    if read_words(stem, expect=decoder_identity()) is not None:
        return "text"
    return "transcribe"


def scope_report(files, since, statuses):
    """What a request's scope looks like on disk after this pass.

    Every in-scope episode lands in exactly one bucket: rebuilt by this request, delivered
    (a current stamp, untouched), awaiting the merge pass (a transcript from an earlier run
    that the merge loop has not published yet), or not done -- counted by reason. The
    request's done/failed decision is made from this (review_requests.verdict), never from
    generate's exit code alone: measured 2026-11-18, a forced request finished "done" in nine
    minutes having produced nothing.

    ``repair_stale`` rides alongside those buckets instead of inside them: it is not a work
    bucket but the reason a green request can still be a no-op for the stage the operator meant
    to exercise (see _repair_model_drift)."""
    rep = {
        "scope": len(files),
        "forced": _force_redo(),
        "since": since,
        "rebuilt": 0,
        "delivered": 0,
        "awaiting_merge": 0,
        # Episodes whose repair-summary names another model than today's -- the stage has not
        # run under the current Connection. 0 for an absent summary (unknown, not stale).
        "repair_stale": 0,
        # The episodes a .dubtitles.fail marker blocked, in full: review_requests.verdict
        # turns this into the failed request's remedy ("clear-crash <episode>"), and the
        # listing here is the only place that names them for that message.
        "crash_marked": [],
    }
    not_done = {}
    stale_models, current_models = set(), set()
    for v in files:
        stem = os.path.splitext(v)[0]
        drift = _repair_model_drift(stem)
        if drift is not None:
            rep["repair_stale"] += 1
            stale_models.add(drift[0])
            current_models.add(drift[1])
        if _rebuilt_since(stem, since):
            rep["rebuilt"] += 1
            continue
        stamp = read_stamp(stem + STAMP_SUFFIX)
        if stamp_valid(stamp, v) and not delivered_file_missing(stamp, v):
            key = "delivered"
        elif names.work_files(stem) or any(os.path.exists(stem + s) for s in names.HOUSE_SUFFIXES):
            key = "awaiting_merge"
        else:
            key = None
        if key and not (rep["forced"] and key == "delivered"):
            rep[key] += 1
            continue
        if key == "delivered":
            reason = "still delivered from an earlier run"
        elif artifact_store.exists(stem, gc.FAIL_KIND):
            reason = "prior crash (fail marker)"
            rep["crash_marked"].append(v)
        elif artifact_store.exists(stem, gc.NO_SPEECH_KIND):
            reason = "endpoint gave up (no-speech marker)"
        else:
            reason = statuses.get(v) or "not attempted"
        not_done[reason] = not_done.get(reason, 0) + 1
    rep["not_done"] = not_done
    if rep["repair_stale"]:
        rep["repair_models"] = {
            "recorded": ", ".join(sorted(stale_models)),
            "current": ", ".join(sorted(current_models)),
        }
    return rep


def _log_scope(rep):
    """One log line carrying the evidence the run report holds: what force asked for and
    what the disk shows. `forced=1 rebuilt=N` is how an operator tells a real rebuild from
    the 2026-11-22 no-op, which looked like a clean run in the old summary.

    `repair_stale=N` answers the second half of that question -- whether the work included the
    repair stage, or only the tier below it (see _repair_model_drift). It names both models and
    says which way the run goes, so "rebuilt=12" cannot read as "the new model's repairs shipped"."""
    not_done = sum((rep.get("not_done") or {}).values())
    line = (
        f"scope: forced={int(bool(rep.get('forced')))} rebuilt={rep.get('rebuilt', 0)} "
        f"delivered={rep.get('delivered', 0)} awaiting_merge={rep.get('awaiting_merge', 0)}"
    )
    if rep.get("repair_stale"):
        models = rep.get("repair_models") or {}
        outcome = "re-runs at the next merge pass" if rep.get("forced") else "force=true re-runs it"
        line += (
            f" repair_stale={rep['repair_stale']}"
            f" (repair model {models.get('recorded', '?')} -> {models.get('current', '?')}; {outcome})"
        )
    if not_done:
        line += f" not_done={not_done}"
    log(line)


def _write_run_report(rep):
    """RUN_REPORT: where gen_loop wants the scope report for the request it is serving."""
    path = os.environ.get("RUN_REPORT", "").strip()
    if not path:
        return
    try:
        atomic_write(path, lambda f: json.dump(rep, f, indent=2))
    except OSError as e:
        log("  run report write failed:", e)


def _forced_partition(todo):
    """Split a forced rebuild by what the disk can serve: ``(transcribe_todo, text_todo)``.

    force means "start over", not "re-transcribe". The stored word list IS the decoder's
    output, and every stage a rebuild exists to re-run (reflow, glossary correction, the
    hallucination gates, layout re-validation, the srt/conf write) sits below it. So an
    episode with a usable words.json replays through the text tier and costs CPU minutes;
    only one without usable words goes back through the decoder. That is the same saving
    partition_todo makes for a version bump, and a forced request has no reason to pay
    GPU-days for audio it has already decoded.
    """
    transcribe_todo, text_todo = [], []
    for v in todo:
        stem = os.path.splitext(v)[0]
        if read_words(stem, expect=decoder_identity()) is not None:
            text_todo.append(v)
        else:
            transcribe_todo.append(v)
    return transcribe_todo, text_todo


def _rebuilt_since(stem, since):
    """True when this episode's transcript record was written at or after ``since``.

    Both tiers write the ``conf`` store row on success and nothing else does, so the row's
    ``updated_at`` (``artifact_store.mtime``) is the evidence that THIS request rebuilt the
    episode -- across resume passes, and whatever the in-process counters of any one pass say.
    """
    if since is None:
        return False
    try:
        written = artifact_store.mtime(stem, "conf")
    except Exception:  # noqa: BLE001 - an unreadable store reads as "not rebuilt by this request"
        return False
    return written is not None and written >= since


def _repair_model_drift(stem):
    """``(recorded, current)`` model labels when an episode's last repair is not today's -- else None.

    None when the recorded identity IS today's, and also when the summary records no ``model`` at
    all: that is UNKNOWN, not stale, because the population that predates the field must not read
    as "the model changed" on every request.

    Labels rather than a boolean, because the run report has to name which model ran and which one
    is configured now -- "12 repair stale" without the two names is the same puzzle in a new place.

    WHY THE REPORT NEEDS IT. No tier version can see a repair-model change (see
    ``common.repair_stamp_identity``), the delivered stamp does not carry one, and repair is the
    only text stage that calls a model -- so a request issued to exercise a newly selected
    Connection reports a full text-tier rebuild while the stage under test has not run. Measured
    2026-11-24 on Chainsaw Man S01: five forced requests green with ``rebuilt=12``, twelve
    summaries still naming the previous model. Counting them here is what lets the run report and
    the request verdict say so instead of reading as a successful experiment.
    """
    try:
        doc = artifact_store.get_json(stem, "repair-summary")
    except Exception:  # noqa: BLE001 - an unreadable summary is "unknown", never an exception
        return None
    if not isinstance(doc, dict):
        return None
    recorded = doc.get("model")
    if not isinstance(recorded, str) or not recorded.strip():
        return None
    recorded = recorded.strip()
    raw_secondary = doc.get("model_secondary")
    recorded_secondary = raw_secondary.strip() if isinstance(raw_secondary, str) else ""
    current = common.repair_stamp_identity()
    # The settings catalog scopes REPAIR_MODEL_SECONDARY to the merge process, so this one may not
    # carry it at all. Compare the retry model ONLY when the value was actually supplied here: the
    # `or model` fallback would otherwise make every configured second model read as drift on
    # every request, on every episode, forever.
    configured_secondary = (os.environ.get("REPAIR_MODEL_SECONDARY") or "").strip()
    if recorded == current["model"] and (not configured_secondary or recorded_secondary == configured_secondary):
        return None
    if recorded != current["model"]:
        return recorded, current["model"]
    # Same primary, different retry model -- name both sides so the line is not "X -> X".
    return (
        f"{recorded} (2nd: {recorded_secondary or 'none'})",
        f"{current['model']} (2nd: {configured_secondary})",
    )


def _force_redo():
    return os.environ.get("FORCE_REDO", "").strip().lower() not in ("", "0", "false", "no", "off")


def _request_since():
    """REQUEST_SINCE: epoch seconds when the request being served started (gen_loop sets it
    once per request, so it is the same across the resume passes after a crash). None when
    generate runs outside a request."""
    raw = os.environ.get("REQUEST_SINCE", "").strip()
    try:
        return float(raw) if raw else None
    except ValueError:
        return None
