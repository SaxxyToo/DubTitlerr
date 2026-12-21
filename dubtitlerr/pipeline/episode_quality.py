#!/usr/bin/env python3
"""Per-episode quality report: deterministic measurements from data already on hand.

This is the read-only reporting layer the handoff asks for. It answers "why does this
episode need attention?" without transcription, model calls or any change to the
delivered subtitle. Everything here is derived from artifacts the pipeline already
wrote: the assembled sidecar (dialogue + signs), the stored words/qc rows, the stage
records, the unresolved queue and the show glossary.

Two halves, deliberately separate:

* :func:`evaluate` is pure. It takes normalised cue dicts plus an optional evidence
  mapping and returns the metric block. No file access, no database, no transport.
* :func:`record_episode_quality` is the collector/persistence wrapper that reads the
  sidecar and store, evaluates, and writes two store rows:

  - ``quality`` (kind) -- the versioned report, keyed by episode (stem) and carrying
    ``artifact_revision``, ``policy_revision`` and ``evaluator_version`` plus a
    ``content_digest`` over the canonical JSON without wall-clock values. Re-running
    identical input reuses the same row; changed thresholds produce a new revision.
  - ``quality.evidence`` (kind) -- the normalised cues + evidence snapshot, so a
    policy-only change can be re-evaluated with :func:`recompute_quality` without
    the sidecar or ASR.

Store-only kinds (never exported beside media) live in
``artifact_store.STORE_ONLY_KINDS``.

Determinism notes: all times are integer milliseconds. Visible text strips ASS override
blocks (``{...}``), converts ``\\N``/``\\n`` to line breaks and ``\\h`` to a space, strips
each line's outer whitespace and drops empty lines; characters are counted as Unicode
code points on the lines joined with one space, matching ``reflow.card_cps``'s
``len(text.replace("\\n", " "))``. No timestamps enter the report payload.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time

from dubtitlerr.core import artifact_store, names

SCHEMA_VERSION = 1
EVALUATOR_VERSION = 1
QUALITY_KIND = "quality"
EVIDENCE_KIND = "quality.evidence"

# The active display profile. Kept here as plain numbers (this module is imported on the
# shell-loop path and must stay free of the pysubs2 import chain); a contract test pins
# these to reflow/publish_gate so the two cannot drift.
DEFAULT_POLICY = {
    "max_cps": 17.0,
    "max_line": 42,
    "max_lines": 2,
    "max_chars": 84,
}

EPS = 1e-6  # same slack as reflow's card_cps threshold
MAX_FINDINGS = 200  # bounded line detail; findings_total keeps the real count
MIN_NAME_LEN = 3  # same floor publish_gate uses for glossary mishears

_MS_RE = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2})([.,](\d{1,3}))?\s*$")
_ASS_TAG = re.compile(r"\{[^}]*\}")
_SONG_STYLE = re.compile(r"(?i)song|lyric|karaoke|^op\b|^ed\b")
_SIGN_STYLE = re.compile(r"(?i)\b(sign|caption|title|credit|note|insert)")

_EVIDENCE_KEYS = (
    "source",
    "transcript_present",
    "timestamp_resolution",
    "independent_speech",
    "glossary_mishears",
    "merge",
    "unresolved",
    "review",
)


# --- canonical serialisation / policy / identity -----------------------------------


def canonical_json(obj) -> str:
    """Canonical JSON for digests: sorted keys, no insignificant whitespace, UTF-8 text."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def content_digest(obj) -> str:
    """Short stable digest of a JSON-serialisable document."""
    return hashlib.sha256(canonical_json(obj).encode("utf-8")).hexdigest()[:16]


def policy_revision(policy=None) -> str:
    """A recoverable policy id: ``qc-<12 hex>`` over the threshold values only."""
    pol = DEFAULT_POLICY if policy is None else policy
    body = {
        "max_cps": round(float(pol["max_cps"]), 6),
        "max_line": int(pol["max_line"]),
        "max_lines": int(pol["max_lines"]),
        "max_chars": int(pol["max_chars"]),
    }
    return "qc-" + hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()[:12]


def episode_identity(stem) -> dict:
    """Logical identity: last three path components (show / season / episode), hashed.

    No filesystem path is ever exposed as an identifier: the same episode mounted under a
    different root keeps its id, and the API sees only the hashed id plus the labels.
    """
    parts = [p for p in str(stem).replace("\\", "/").split("/") if p]
    episode = parts[-1] if parts else ""
    season = parts[-2] if len(parts) >= 2 else ""
    show = parts[-3] if len(parts) >= 3 else ""
    key = "dtq-v1|" + "|".join((show, season, episode))
    return {
        "episode_id": hashlib.sha256(key.encode("utf-8")).hexdigest()[:24],
        "show": show,
        "season": season,
        "episode": episode,
    }


# --- visible text -------------------------------------------------------------------


def visible_text(raw) -> str:
    """The text a viewer sees: ASS override tags removed, line breaks kept as ``\\n``."""
    s = _ASS_TAG.sub("", str(raw or "")).replace("\\N", "\n").replace("\\n", "\n").replace("\\h", " ")
    lines = [ln.strip() for ln in s.split("\n")]
    return "\n".join(ln for ln in lines if ln)


def visible_chars(text) -> int:
    """Visible character count; a line break counts as the space it replaces (reflow rule)."""
    return len(str(text or "").replace("\n", " "))


# --- parsing (file format only; no store or transport) ---------------------------------


def _ms(stamp: str) -> int:
    m = _MS_RE.match(stamp or "")
    if not m:
        return 0
    h, mi, sec, frac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(5) or ""
    frac_ms = int(frac.ljust(3, "0")[:3]) if frac else 0
    return ((h * 60 + mi) * 60 + sec) * 1000 + frac_ms


def has_dialogue_style(text):
    head = text.partition("[Events]")[0]
    return any(m[1].strip().casefold() == "dubtitles" for m in re.finditer(r"^Style:\s*([^,]+)", head, re.M))


def ass_role(style, dialogue_style_present):
    key = style.strip().casefold()
    if key == "dubtitles":
        return "dialogue"
    if _SONG_STYLE.search(key):
        return "song"
    if dialogue_style_present or _SIGN_STYLE.search(key):
        return "sign"
    return "dialogue"


def parse_ass_events(text) -> list:
    """Every ``Dialogue:`` event in an ASS document as a cue dict.

    The dialogue style is ``Dubtitles`` when that style exists; otherwise (an adopted
    sidecar from another pipeline) styles that are clearly signs/songs are kept out and
    everything else counts as dialogue. The original override tags are preserved inside
    ``raw_text`` while ``text`` is the visible text, so styling is never rewritten or
    lost by the report.
    """
    head, sep, body = str(text or "").partition("[Events]")
    if not sep:
        return []
    dialogue_style_present = has_dialogue_style(head)
    fmt_line = next((ln for ln in body.splitlines() if ln.strip().lower().startswith("format:")), "")
    fields = []
    if fmt_line:
        fields = [f.strip().lower() for f in fmt_line.split(":", 1)[1].split(",")]
    if not fields:
        fields = ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
    index = {name: i for i, name in enumerate(fields)}
    nf = len(fields)
    cues = []
    for line in body.splitlines():
        if not line.startswith("Dialogue:"):
            continue
        parts = line.split(",", nf - 1)
        if len(parts) < nf:
            continue

        # parts[0] still carries the "Dialogue: " prefix, so field 0 lives there.
        def part(name, _parts=parts, _index=index):
            i = _index.get(name)
            if i is None:
                return ""
            return _parts[0] if i == 0 else _parts[i]

        style = part("style").strip()
        raw = parts[-1]
        role = ass_role(style, dialogue_style_present)
        cues.append(
            {
                "id": len(cues),
                "start_ms": _ms(part("start")),
                "end_ms": _ms(part("end")),
                "text": visible_text(raw),
                "raw_text": raw,
                "style": style,
                "role": role,
            }
        )
    return cues


_SRT_TIME = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")


def _srt_ms(stamp: str) -> int:
    m = _SRT_TIME.search(stamp or "")
    if not m:
        return 0
    h, mi, sec, frac = int(m.group(1)), int(m.group(2)), int(m.group(3)), m.group(4)
    return ((h * 60 + mi) * 60 + sec) * 1000 + int(frac.ljust(3, "0")[:3])


_JOINED_SRT = re.compile(r"\n(?=[ \t]*\d+:\d+:\d+[,.]\d+[ \t]*-->)")


def srt_blocks(text, *, strict=False):
    """Reject missing separators in work, recover the cues for diagnostics."""
    for block in re.split(r"\n\s*\n", str(text or "").replace("\r\n", "\n").strip()):
        lines = block.splitlines()
        if len(lines) < 3:
            yield lines
            continue
        body = "\n".join(lines[2:])
        pieces = _JOINED_SRT.split(body)
        if strict and len(pieces) > 1:
            raise ValueError("missing SRT separator")
        for i, piece in enumerate(pieces):
            body_lines = piece.splitlines()
            if i + 1 < len(pieces) and body_lines[-1].strip().isdigit():
                body_lines.pop()
            yield lines[:2] + body_lines if i == 0 else ["", *body_lines]


def parse_srt_cues(text) -> list:
    """SRT cues as dialogue events (visible text, integer milliseconds)."""
    cues = []
    for lines in srt_blocks(text):
        if len(lines) < 3 or "-->" not in lines[1]:
            continue
        a, _, b = lines[1].partition("-->")
        body = "\n".join(re.sub(r"<[^>]+>|\{[^}]*\}", "", x).strip() for x in lines[2:] if x.strip())
        cues.append(
            {
                "id": len(cues),
                "start_ms": _srt_ms(a),
                "end_ms": _srt_ms(b),
                "text": visible_text(body),
                "raw_text": body,
                "style": "",
                "role": "dialogue",
            }
        )
    return cues


def collect_cues(artifact_path):
    """Read the assembled sidecar and return ``(cues, artifact_revision)``.

    ``artifact_revision`` is the first 16 hex of the file's SHA-256: findings are bound to
    the exact bytes evaluated, never to a transient ordinal across regenerations.
    """
    with open(artifact_path, "rb") as fh:
        raw = fh.read()
    revision = hashlib.sha256(raw).hexdigest()[:16]
    text = raw.decode("utf-8-sig", errors="replace")
    cues = parse_ass_events(text) if names.is_ass(str(artifact_path)) else parse_srt_cues(text)
    return cues, revision


# --- evidence helpers ----------------------------------------------------------------


def resolution_from_words(words_doc) -> str:
    """``word`` | ``segment`` | ``mixed`` | ``unknown`` from the stored words document.

    A decoder without word timestamps wraps a whole segment as one internal "word" that
    spans exactly the segment's interval (``generate.process`` does this). One such wrapped
    segment is segment provenance, never fabricated word confidence.
    """
    if not isinstance(words_doc, dict):
        return "unknown"
    segments = words_doc.get("segments")
    words = words_doc.get("words")
    if not isinstance(segments, list) or not isinstance(words, list) or not words:
        return "unknown"
    seg_bounds = []
    for s in segments:
        if not isinstance(s, dict):
            continue
        try:
            seg_bounds.append((float(s.get("start", 0.0)), float(s.get("end", 0.0))))
        except (TypeError, ValueError):
            continue
    by_seg: dict[int, list] = {}
    for w in words:
        if not isinstance(w, dict):
            continue
        seg = w.get("seg")
        if not isinstance(seg, int):
            return "unknown"
        by_seg.setdefault(seg, []).append(w)
    if not by_seg:
        return "unknown"
    wrapped = 0
    for seg, items in by_seg.items():
        if seg < 0 or seg >= len(seg_bounds):
            continue
        s0, s1 = seg_bounds[seg]
        if len(items) != 1:
            continue
        w = items[0]
        try:
            ws, we = float(w.get("start", 0.0)), float(w.get("end", 0.0))
        except (TypeError, ValueError):
            continue
        if abs(ws - s0) <= 0.001 and abs(we - s1) <= 0.001:
            wrapped += 1
    if wrapped == len(by_seg):
        return "segment"
    if wrapped == 0:
        return "word"
    return "mixed"


def _merge_intervals(intervals):
    """Union of ``[(start, end), ...]`` in integer units; drops empty intervals."""

    def _pair(item):
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            return None
        a, b = item
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)):
            return None
        return (int(a), int(b)) if b > a else None

    clean = sorted(p for p in (_pair(i) for i in intervals) if p is not None)
    out = []
    for a, b in clean:
        if out and a <= out[-1][1]:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def _overlap_total(a_intervals, b_intervals) -> int:
    total = 0
    i = j = 0
    while i < len(a_intervals) and j < len(b_intervals):
        a0, a1 = a_intervals[i]
        b0, b1 = b_intervals[j]
        lo, hi = max(a0, b0), min(a1, b1)
        if hi > lo:
            total += hi - lo
        if a1 <= b1:
            i += 1
        else:
            j += 1
    return total


# --- pure evaluator ------------------------------------------------------------------


def _normalise_cue(raw):
    if not isinstance(raw, dict):
        return None
    role = str(raw.get("role") or "dialogue").strip().lower() or "dialogue"
    try:
        start = int(round(float(raw.get("start_ms", 0))))
        end = int(round(float(raw.get("end_ms", 0))))
    except (TypeError, ValueError):
        return None
    text = visible_text(raw.get("text"))
    return {"id": raw.get("id"), "start_ms": start, "end_ms": end, "text": text, "role": role}


def evaluate(cues, *, policy=None, evidence=None) -> dict:
    """Deterministic quality measurements over normalised cues and existing evidence.

    Pure: no I/O. ``cues`` is a list of ``{id, start_ms, end_ms, text, role}`` dicts
    (``role`` defaults to ``dialogue``; ``sign``/``song`` are kept apart from dialogue
    readability and anything else is counted as an unclassified event).
    """
    pol = {**DEFAULT_POLICY, **(policy or {})}
    ev = evidence if isinstance(evidence, dict) else {}
    reasons: list[str] = []

    normalised = [c for c in (_normalise_cue(c) for c in (cues or [])) if c is not None]
    dialogue = []
    unclassified = 0
    sign_song = 0
    for c in normalised:
        if c["role"] == "dialogue":
            dialogue.append(c)
        elif c["role"] in ("sign", "song"):
            sign_song += 1
        else:
            unclassified += 1

    invalid_ids = set()
    eligible = []
    for c in dialogue:
        if c["end_ms"] <= c["start_ms"]:
            invalid_ids.add(c["id"])
        else:
            eligible.append(c)

    findings: dict = {}

    def add_reason(cue_id, reason):
        findings.setdefault(str(cue_id), {"cue": None, "reasons": []})
        findings[str(cue_id)]["reasons"].append(reason)

    # Reading speed: visible characters / display seconds.
    max_cps = float(pol["max_cps"])
    over_cps = 0
    by_id = {str(c["id"]): c for c in dialogue}
    for c in eligible:
        cps = visible_chars(c["text"]) / (c["end_ms"] - c["start_ms"]) * 1000.0
        if cps > max_cps + EPS:
            over_cps += 1
            add_reason(c["id"], "reading_speed")

    # Line overflow: line count or visible line width (and the total-char ceiling).
    max_line, max_lines, max_chars = int(pol["max_line"]), int(pol["max_lines"]), int(pol["max_chars"])
    over_lines = over_width = over_overflow = 0
    for c in eligible:
        lines = c["text"].split("\n") if c["text"] else []
        bad_lines = len(lines) > max_lines
        bad_width = any(len(ln) > max_line for ln in lines)
        if bad_lines:
            over_lines += 1
        if bad_width:
            over_width += 1
        if bad_lines or bad_width or visible_chars(c["text"]) > max_chars:
            over_overflow += 1
            add_reason(c["id"], "line_overflow")

    # Dialogue overlap: interval sweep; adjacent endpoints do not overlap.
    ordered = sorted(eligible, key=lambda c: (c["start_ms"], c["end_ms"], str(c["id"])))
    active: list = []
    overlap_pairs = 0
    overlap_ids = set()
    max_overlap_ms = 0
    for c in ordered:
        active = [(end, cid) for end, cid in active if end > c["start_ms"]]
        for end, cid in active:
            overlap_pairs += 1
            overlap_ids.add(c["id"])
            overlap_ids.add(cid)
            max_overlap_ms = max(max_overlap_ms, min(end, c["end_ms"]) - c["start_ms"])
            add_reason(c["id"], "dialogue_overlap")
            add_reason(cid, "dialogue_overlap")
        active.append((c["end_ms"], c["id"]))

    for cid in invalid_ids:
        add_reason(cid, "invalid_duration")

    # Uncertain cues: distinct cue ids with unresolved evidence, all reasons kept.
    uncertain: dict[str, list[str]] = {}
    unresolved = ev.get("unresolved")
    if unresolved is None:
        reasons.append("unresolved_evidence_missing")
    else:
        for entry in unresolved:
            if not isinstance(entry, dict):
                continue
            cid = entry.get("cue_id")
            if cid is None:
                continue
            bucket = uncertain.setdefault(str(cid), [])
            for r in entry.get("reasons") or []:
                if r not in bucket:
                    bucket.append(str(r))
        for cid in sorted(uncertain, key=lambda k: (len(k), k)):
            uncertain[cid] = sorted(uncertain[cid])
            for r in uncertain[cid]:
                add_reason(cid, f"uncertain:{r}")
    uncertain_count = len(uncertain)

    # Name conflicts: known mishears under the active glossary; unavailable without one.
    mishears = ev.get("glossary_mishears")
    name_conflicts = None
    if mishears is None:
        reasons.append("glossary_missing")
    else:
        hits = []
        words = sorted({str(w) for w in mishears if len(str(w)) >= MIN_NAME_LEN}, key=str.casefold)
        for c in dialogue:
            text = c["text"]
            for w in words:
                if re.search(rf"(?<!\w){re.escape(w)}(?!\w)", text, re.I):
                    hits.append({"cue_id": c["id"], "word": w})
                    add_reason(c["id"], "name_conflict")
        name_conflicts = {"cues": len({str(h["cue_id"]) for h in hits}), "hits": hits}

    # Speech coverage proxy: independent speech intervals intersected with dialogue time.
    independent = ev.get("independent_speech")
    proxy = None
    if independent is None:
        reasons.append("independent_speech_intervals_missing")
    else:
        detected = _merge_intervals(independent)
        denominator = sum(b - a for a, b in detected)
        if denominator <= 0:
            reasons.append("independent_speech_empty")
        else:
            spoken = _merge_intervals([(c["start_ms"], c["end_ms"]) for c in eligible])
            numerator = _overlap_total(detected, spoken)
            proxy = {
                "numerator_ms": numerator,
                "denominator_ms": denominator,
                "ratio": round(numerator / denominator, 4),
            }

    # Merge integrity: what the composed file actually kept.
    merge = ev.get("merge")
    if not isinstance(merge, dict):
        merge = {"status": "no_source", "expected": None, "discovered": sign_song, "retained": sign_song}
    else:
        merge = {
            "status": str(merge.get("status") or "unknown"),
            "expected": merge.get("expected"),
            "discovered": merge.get("discovered", sign_song),
            "retained": merge.get("retained", sign_song),
        }

    resolution = str(ev.get("timestamp_resolution") or "unknown")
    if resolution == "unknown":
        reasons.append("transcript_evidence_missing" if ev.get("transcript_present") is False else "timestamp_resolution_unknown")

    review = ev.get("review")
    if not isinstance(review, dict):
        review_state = {"open": None, "resolved": None, "stale": None}
        reasons.append("review_state_unavailable")
    else:
        review_state = {
            "open": review.get("open"),
            "resolved": review.get("resolved"),
            "stale": review.get("stale"),
        }

    if not dialogue:
        reasons.append("no_dialogue_cues")

    # Assemble one finding row per cue with every reason that applies to it.
    rows = []
    for key in sorted(findings, key=lambda k: (by_id.get(k, {}).get("start_ms", -1), len(k), k)):
        cue = by_id.get(key)
        rows.append(
            {
                "cue_id": cue["id"] if cue else (int(key) if key.lstrip("-").isdigit() else key),
                "start_ms": cue["start_ms"] if cue else None,
                "end_ms": cue["end_ms"] if cue else None,
                "reasons": sorted(set(findings[key]["reasons"])),
            }
        )

    return {
        "dialogue_cues": len(dialogue),
        "unclassified_events": unclassified,
        "invalid_duration": len(invalid_ids),
        "reading_speed": {"over_limit": over_cps, "eligible": len(eligible), "limit": max_cps},
        "line_overflow": {
            "over_limit": over_overflow,
            "over_lines": over_lines,
            "over_width": over_width,
            "eligible": len(eligible),
            "max_line": max_line,
            "max_lines": max_lines,
        },
        "dialogue_overlap": {
            "overlapping_cues": len(overlap_ids),
            "overlap_pairs": overlap_pairs,
            "max_overlap_ms": max_overlap_ms,
        },
        "uncertain_cues": {"count": uncertain_count, "reasons": uncertain},
        "name_conflicts": name_conflicts,
        "speech_coverage_proxy": proxy,
        "merge_status": merge["status"],
        "merge": merge,
        "timestamp_resolution": resolution,
        "review_state": review_state,
        "unavailable_reasons": sorted(set(reasons)),
        "findings": rows[:MAX_FINDINGS],
        "findings_total": len(rows),
        "score": None,
    }


def build_report(
    episode_id, artifact_revision, evaluation, *, policy=None, source="unknown", report_state=None, provenance=None
) -> dict:
    """Wrap an :func:`evaluate` result in the versioned, content-addressed report envelope."""
    pol = {**DEFAULT_POLICY, **(policy or {})}
    doc = {
        "schema_version": SCHEMA_VERSION,
        "episode_id": episode_id,
        "artifact_revision": artifact_revision,
        # What produced this subtitle: model(s), configuration, code revision and input
        # fingerprints recorded per episode (issue #287). All values come from store rows
        # already written by the pipeline; missing rows stay null, never guessed.
        "provenance": provenance,
        "policy_revision": policy_revision(pol),
        "policy": {
            "max_cps": round(float(pol["max_cps"]), 6),
            "max_line": int(pol["max_line"]),
            "max_lines": int(pol["max_lines"]),
            "max_chars": int(pol["max_chars"]),
        },
        "evaluator_version": EVALUATOR_VERSION,
        "report_state": report_state
        or ("unavailable" if "no_dialogue_cues" in evaluation.get("unavailable_reasons", []) else "complete"),
        # (state is derived after the payload fields are merged below)
        "source": source,
        **evaluation,
    }
    doc["content_digest"] = content_digest({k: v for k, v in doc.items() if k != "content_digest"})
    return doc


# --- collector (reads the sidecar + store) -------------------------------------------


def _log(*parts):
    try:
        from dubtitlerr.core.common import log

        log(*parts)
    except Exception:  # noqa: BLE001, S110 - logging must never be the thing that fails a report
        pass


def sidecar_for(stem):
    """The assembled/published subtitle for an episode, or None. Never a ``.dub.en.*`` file (#479)."""
    suffix = os.environ.get("SIDECAR_SUFFIX", ".eng.dubtitles") or ".eng.dubtitles"
    for cand in (
        stem + ".eng.dubtitles.ass",
        stem + ".eng.dubtitles.srt",
        stem + suffix + ".ass",
        stem + suffix + ".srt",
        stem + names.WORK_ASS,  # not yet published (#429)
        stem + names.WORK_SRT,
    ):
        if os.path.exists(cand):
            return cand
    return None


def _cue_for_entry(entry, dialogue):
    """The current dialogue cue a repair evidence entry refers to, or None.

    Binds by interval when the entry carries ``source_start``/``source_end``; falls back
    to an exact visible-text match. Never applies an old ordinal to different content.
    """
    try:
        s0 = entry.get("source_start")
        s1 = entry.get("source_end")
    except AttributeError:
        s0 = s1 = None
    if isinstance(s0, (int, float)) and isinstance(s1, (int, float)) and s1 > s0:
        a, b = int(round(s0 * 1000)), int(round(s1 * 1000))
        best = None
        for c in dialogue:
            overlap = min(b, c["end_ms"]) - max(a, c["start_ms"])
            if overlap > 0 and (best is None or overlap > best[0]):
                best = (overlap, c["id"])
        if best is not None:
            return best[1]
    text = str(entry.get("original_text") or "").strip()
    if text:
        for c in dialogue:
            if c["text"].strip() == text or c["raw_text"].strip() == text:
                return c["id"]
        flat = " ".join(text.split())
        for c in dialogue:
            if " ".join(c["text"].split()) == flat:
                return c["id"]
    return None


def collect_evidence(stem, cues) -> dict:
    """Existing evidence about this episode: words/QC rows, stages, unresolved, glossary."""
    dialogue = [c for c in cues if c.get("role") == "dialogue"]
    ev: dict = {}

    words = artifact_store.get_json(stem, "words")
    transcript_present = isinstance(words, dict)
    resolution = resolution_from_words(words) if transcript_present else "unknown"
    if transcript_present:
        backend = str(words.get("backend") or "").strip().lower()
        if not backend:
            backend = "local" if "compute_type" in words else "unknown"
        source = backend if backend in ("endpoint", "local") else "unknown"
    else:
        qc = artifact_store.get_json(stem, "qc")
        conf = artifact_store.get_json(stem, "conf")
        source = "adopted" if qc is None and conf is None else "unknown"

    unresolved_entries = None
    try:
        from dubtitlerr.core import unresolved as unresolved_mod

        unresolved_entries = unresolved_mod.items(stem)
    except Exception:  # noqa: BLE001 - an unreadable queue is missing evidence, not a failed report
        unresolved_entries = None
    review = None
    uncertain = None
    if unresolved_entries is not None:
        open_entries = [e for e in unresolved_entries if isinstance(e, dict) and not e.get("resolved") and not e.get("expired")]
        resolved_count = sum(1 for e in unresolved_entries if isinstance(e, dict) and e.get("resolved"))
        review = {"open": len(open_entries), "resolved": resolved_count, "stale": 0}
        uncertain = []
        for entry in open_entries:
            cid = _cue_for_entry(entry, dialogue)
            if cid is None:
                continue
            uncertain.append({"cue_id": cid, "reasons": [str(entry.get("reason") or "unresolved")]})

    glossary_mishears = None
    glossary_path = None
    try:
        from dubtitlerr.pipeline import publish_gate

        gp = publish_gate.glossary_for(stem)
        if gp and os.path.exists(gp):
            glossary_path = gp
            glossary_mishears = publish_gate.glossary_mishears(gp)
    except Exception:  # noqa: BLE001 - a broken glossary is unavailable evidence
        glossary_mishears = None

    stages = artifact_store.get_json(stem, "stages")
    stages = stages if isinstance(stages, dict) else {}
    sig = stages.get("signs") if isinstance(stages.get("signs"), dict) else None
    sign_song = sum(1 for c in cues if c.get("role") in ("sign", "song"))
    if sig is None:
        status = "no_source" if sign_song == 0 else "unknown"
    else:
        outcome = str(sig.get("outcome") or "")
        detail = str(sig.get("detail") or "")
        if outcome == "ok" and detail == "no-signs":
            status = "no_source"
        elif outcome == "ok":
            status = "succeeded" if sign_song > 0 else "partial"
        elif outcome in ("build-error", "crashed", "no-video", "extract-failed"):
            status = "failed"
        else:
            status = "unknown"
    merge = {
        "status": status,
        "expected": None,
        "discovered": sign_song,
        "retained": sign_song if status in ("succeeded", "partial", "no_source") else 0,
    }

    repair_doc = artifact_store.get_json(stem, "repair-summary")
    repair_doc = repair_doc if isinstance(repair_doc, dict) else None
    done = artifact_store.get_json(stem, "done")
    done = done if isinstance(done, dict) else None
    ev.update(
        {
            "source": source,
            "transcript_present": transcript_present,
            "timestamp_resolution": resolution,
            # No independent speech detector result is persisted today; honest null, never 0.
            "independent_speech": None,
            "glossary_mishears": glossary_mishears,
            "merge": merge,
            "unresolved": uncertain,
            "review": review,
            "provenance": _provenance(
                words if isinstance(words, dict) else {}, transcript_present, done, repair_doc, glossary_path
            ),
        }
    )
    return ev


def _file_fingerprint(path):
    """First 16 hex of a file's SHA-256, or None when unreadable."""
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()[:16]
    except Exception:  # noqa: BLE001 - a missing glossary is missing evidence, not a failed report
        return None


def _provenance(words_doc, transcript_present, done, repair_doc, glossary_path):
    """Per-episode provenance from the rows already on hand: model(s), configuration,
    code revision, input fingerprints. Path-free; anything unknown stays null.

    - code: the fork version, the tier versions that produced the sidecar (from the done
      stamp; text_version is the build version that built the cards, see common.write_stamp)
      and the evaluator version.
    - asr: the decoder identity recorded in the words row (backend/model/model_version,
      local compute_type/beam_size, initial_prompt, transcribe_version).
    - repair: the model pair recorded in the repair-summary row.
    - config: delivery mode and which stages ran (done stamp) + show glossary fingerprint.
    - inputs: the video's stat fingerprint from the done stamp (size + mtime) and the audio
      duration the decoder saw.
    """
    try:
        from dubtitlerr import __version__ as app_version
    except Exception:  # noqa: BLE001
        app_version = None
    try:
        from dubtitlerr.core.common import TRANSCRIBE_VERSION
    except Exception:  # noqa: BLE001
        TRANSCRIBE_VERSION = None
    asr = None
    if transcript_present:
        asr = {
            "backend": words_doc.get("backend"),
            "model": words_doc.get("model"),
            "model_version": words_doc.get("model_version"),
            "compute_type": words_doc.get("compute_type"),
            "beam_size": words_doc.get("beam_size"),
            "initial_prompt": words_doc.get("initial_prompt"),
            "transcribe_version": words_doc.get("transcribe_version"),
        }
    repair = None
    if repair_doc:
        repair = {
            "model": repair_doc.get("model"),
            "model_secondary": repair_doc.get("model_secondary"),
        }
    if done:
        output_mode = done.get("mode")
        stages = done.get("stages")
    else:
        output_mode = stages = None
    return {
        "code": {
            "version": app_version,
            "transcribe_version": TRANSCRIBE_VERSION,
            "text_version": (done or {}).get("text_version", (done or {}).get("version")),
            "evaluator_version": EVALUATOR_VERSION,
        },
        "asr": asr,
        "repair": repair,
        "config": {
            "output_mode": output_mode,
            "stages": stages,
            "glossary_fingerprint": _file_fingerprint(glossary_path) if glossary_path else None,
        },
        "inputs": {
            "video_size": (done or {}).get("size"),
            "video_mtime": (done or {}).get("mtime"),
            "audio_duration": words_doc.get("audio_duration") if transcript_present else None,
        },
    }


# --- persistence ---------------------------------------------------------------------


def _summary_meta(report, identity, computed_at) -> dict:
    """Small, path-free facts a library list can serve without parsing report payloads."""
    return {
        "episode_id": identity["episode_id"],
        "show": identity["show"],
        "season": identity["season"],
        "episode": identity["episode"],
        "report_state": report.get("report_state"),
        "source": report.get("source"),
        "schema_version": report.get("schema_version"),
        "evaluator_version": report.get("evaluator_version"),
        "policy_revision": report.get("policy_revision"),
        "artifact_revision": report.get("artifact_revision"),
        "content_digest": report.get("content_digest"),
        "dialogue_cues": report.get("dialogue_cues"),
        "invalid_duration": report.get("invalid_duration"),
        "reading_speed": report.get("reading_speed"),
        "line_overflow": report.get("line_overflow"),
        "dialogue_overlap": report.get("dialogue_overlap"),
        "uncertain_cues": (report.get("uncertain_cues") or {}).get("count"),
        "name_conflicts": None if report.get("name_conflicts") is None else report["name_conflicts"].get("cues"),
        "speech_coverage_proxy": report.get("speech_coverage_proxy"),
        "merge_status": report.get("merge_status"),
        "timestamp_resolution": report.get("timestamp_resolution"),
        "review_state": report.get("review_state"),
        "unavailable_reasons": report.get("unavailable_reasons") or [],
        "findings_total": report.get("findings_total"),
        "computed_at": round(float(computed_at), 3),
    }


def _persist_report(stem, report, identity):
    """Store the report unless the identical logical report is already there."""
    existing = artifact_store.get_json(stem, QUALITY_KIND)
    if (
        isinstance(existing, dict)
        and existing.get("content_digest") == report.get("content_digest")
        and existing.get("report_state") == report.get("report_state")
    ):
        return existing
    artifact_store.put_json(stem, QUALITY_KIND, report, meta=_summary_meta(report, identity, time.time()))
    return report


def _persist_evidence(stem, cues, evidence, identity, artifact_revision):
    doc = {
        "schema_version": SCHEMA_VERSION,
        "episode_id": identity["episode_id"],
        "artifact_revision": artifact_revision,
        "cues": cues,
        "evidence": evidence,
    }
    existing = artifact_store.get_json(stem, EVIDENCE_KIND)
    if existing == doc:
        return
    artifact_store.put_json(
        stem,
        EVIDENCE_KIND,
        doc,
        meta={"episode_id": identity["episode_id"], "artifact_revision": artifact_revision},
    )


def _error_report(identity, reason) -> dict:
    """A visible computation-failure record: never a clean-looking zero report."""
    doc = {
        "schema_version": SCHEMA_VERSION,
        "episode_id": identity["episode_id"],
        "artifact_revision": None,
        "policy_revision": policy_revision(),
        "evaluator_version": EVALUATOR_VERSION,
        "report_state": "error",
        "source": "unknown",
        "provenance": None,
        "error": reason,
        "dialogue_cues": None,
        "unavailable_reasons": ["report_computation_failed"],
        "findings": [],
        "findings_total": 0,
        "score": None,
    }
    doc["content_digest"] = content_digest({k: v for k, v in doc.items() if k != "content_digest"})
    return doc


def record_episode_quality(stem, artifact_path=None):
    """Evaluate one episode's assembled sidecar and persist its quality report.

    Never raises and never changes the subtitle. Returns the report dict, or None when
    there is no sidecar or the store is unwritable. A persistent evaluation failure is
    recorded as ``report_state='error'`` (best effort) so it stays visible instead of
    masquerading as a clean episode.
    """
    path = artifact_path or sidecar_for(stem)
    if not path or not os.path.exists(path):
        return None
    identity = episode_identity(stem)
    try:
        cues, revision = collect_cues(path)
        evidence = collect_evidence(stem, cues)
        evaluation = evaluate(cues, policy=None, evidence=evidence)
        report = build_report(
            identity["episode_id"],
            revision,
            evaluation,
            policy=None,
            source=str(evidence.get("source") or "unknown"),
            provenance=evidence.get("provenance"),
        )
    except Exception as e:  # noqa: BLE001 - reporting is observability, never publication
        _log(f"  quality report failed for {os.path.basename(stem)}: {type(e).__name__}")
        try:
            failed = _error_report(identity, type(e).__name__)
            artifact_store.put_json(stem, QUALITY_KIND, failed, meta=_summary_meta(failed, identity, time.time()))
        except Exception:  # noqa: BLE001, S110 - the diagnostic is best effort
            pass
        return None
    try:
        report = _persist_report(stem, report, identity)
        _persist_evidence(stem, cues, evidence, identity, revision)
    except Exception as e:  # noqa: BLE001 - a store failure must not fail an episode that generated correctly
        _log(f"  quality report write failed for {os.path.basename(stem)}: {type(e).__name__}")
        return None
    return report


def recompute_quality(stem):
    """Re-evaluate the stored evidence snapshot under the current policy -- no sidecar, no ASR.

    This is what makes a policy-only change cheap: the transcript and cue snapshot are
    already in the store; only the thresholds changed.
    """
    ev = artifact_store.get_json(stem, EVIDENCE_KIND)
    if not isinstance(ev, dict) or not isinstance(ev.get("cues"), list):
        return None
    identity = episode_identity(stem)
    evidence = ev.get("evidence") if isinstance(ev.get("evidence"), dict) else {}
    try:
        evaluation = evaluate(ev["cues"], policy=None, evidence=evidence)
        report = build_report(
            identity["episode_id"],
            str(ev.get("artifact_revision") or "unknown"),
            evaluation,
            policy=None,
            source=str(evidence.get("source") or "unknown"),
            provenance=(evidence or {}).get("provenance"),
        )
        return _persist_report(stem, report, identity)
    except Exception as e:  # noqa: BLE001 - recomputation is advisory
        _log(f"  quality recompute failed for {os.path.basename(stem)}: {type(e).__name__}")
        return None


def report_staleness(doc: dict) -> tuple[bool, str | None]:
    """One staleness rule for the report payload and the API's list projection.

    Returns ``(is_stale, reason)`` where reason is ``policy_changed`` or
    ``evaluator_changed``. Error reports are never marked stale. Both the detail view
    (``apply_staleness``) and the list summary call this, so they cannot disagree.
    """
    if not isinstance(doc, dict) or doc.get("report_state") in ("error",):
        return False, None
    current = policy_revision()
    if doc.get("policy_revision") and doc.get("policy_revision") != current:
        return True, "policy_changed"
    if doc.get("evaluator_version") not in (None, EVALUATOR_VERSION):
        return True, "evaluator_changed"
    return False, None


def apply_staleness(doc: dict) -> dict:
    """A view of the report with current-policy staleness applied (the stored payload is untouched)."""
    if not isinstance(doc, dict):
        return doc
    out = dict(doc)
    if out.get("report_state") in ("error",):
        return out
    stale, reason = report_staleness(out)
    if stale:
        out["report_state"] = "stale"
        out["stale_reason"] = reason
        if reason == "policy_changed":
            out["current_policy_revision"] = policy_revision()
    return out


def report_view(stem):
    """The stored report for an episode with staleness applied, or None."""
    doc = artifact_store.get_json(stem, QUALITY_KIND)
    return apply_staleness(doc) if isinstance(doc, dict) else None


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="Evaluate or recompute one episode's quality report")
    ap.add_argument("--stem", required=True, help="episode stem (path without extension)")
    ap.add_argument(
        "--recompute", action="store_true", help="re-evaluate stored evidence under the current policy (no sidecar/ASR)"
    )
    ap.add_argument("--json", action="store_true", help="print the report as JSON")
    a = ap.parse_args(argv)
    report = recompute_quality(a.stem) if a.recompute else record_episode_quality(a.stem)
    if report is None:
        print("quality: no report (missing sidecar/evidence or unwritable store)")
        return 2
    if a.json:
        print(json.dumps(report, indent=1, sort_keys=True))
    else:
        print(
            f"quality: {report.get('episode_id')} state={report.get('report_state')} "
            f"cues={report.get('dialogue_cues')} reasons={','.join(report.get('unavailable_reasons') or []) or '-'}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
