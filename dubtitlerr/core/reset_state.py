#!/usr/bin/env python3
"""Reset a show's (or one season's) stored pipeline history for a clean re-run (#450).

    python3 -m dubtitlerr.core.reset_state --show "Show (2020) [tvdbid-1]" [--season 1]
        [--transcripts] [--glossary] --backup DIR [--apply]

Without ``--apply`` it is a dry run: it prints what it would do, counts only, and changes nothing.

What a reset does, inside the scope:

* **Always: derived outputs.** Every stored artifact built after transcription is deleted:
  cards, repair, restoration, presentation, gate-fix, park records, the review queue
  (``unresolved``) and its audit, rows the removed caption lane left, and any ``.parked`` copy. The transcript
  (``words``) and the audio analyses (``silence``, ``cuts``) are kept, and the episode's ``done``
  stamp is marked text-stale (``text_version`` 0) rather than deleted, so the next pass rebuilds
  the text from the stored words on the CPU. Deleting the stamp would re-transcribe on the GPU.
* **``--transcripts``:** the transcript, the audio analyses and the stamp go too, so the episode
  is transcribed again from the audio.
* **``--glossary``** (whole show only): the glossary is rebuilt from what a person decided. It keeps
  ``show``, ``wiki``, ``anilist_id``, the wiki-confirmed names (``verified``) and what a person
  decided: the fixes and names they accepted, and every ruling, so nothing they refused is asked
  again. Everything learned automatically goes: mined names, fixes,
  acquired and flagged entries, automatic rulings, the machine prompt.
  The files beside it (acquire cache and journal, audits, run summaries, old ``.bak`` copies) move
  into the backup. A glossary marked ``_curated`` is hand-written and is left alone, and so is one built from
  the wiki: it holds nothing but the build, which every sweep renews, and what a person decided.

* **Always: unfinished subtitles.** An episode the final check held keeps its working subtitle
  (``*.eng.dubtitles.<ext>.work``) beside the video. It was built from the history being cleared,
  and generation skips an episode that has one, so the next pass would publish it without repair.
  It moves into the backup.

The published subtitles beside the videos are never touched: a rebuild replaces one only when it
passes the final check.

Before ``--apply`` changes anything it writes the backup: a consistent snapshot of the whole store
(sqlite's backup API, safe while the store is live) and a copy of every glossary file in scope.
A backup directory that already holds a store snapshot is refused, so one reset cannot overwrite
the backup of another.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import sqlite3
import sys

from dubtitlerr.core import artifact_store, common, names
from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write_bytes
from dubtitlerr.glossary import glossary_lock

AUDIO_KINDS = ("words", "silence", "cuts")  # made from the audio; kept unless --transcripts ("cuts" is no longer written, #650)
STAMP_KIND = "done"
# An interrupted delivery: this record is the only trace of where the good copy is (#619).
UNFINISHED_KINDS = ("sidecar-pending", "mux-recovery")
# Files beside a glossary that are not one; older versions wrote more of them.
SIDECAR = re.compile(r"\.(acquire-cache|lastrun|journal|cleanup)\.json$|\.review-pending|\.bak-")
GLOSSARY_KEEP = ("show", "wiki", "anilist_id", "verified")  # verified = names the wiki confirmed
HUMAN_MARKS = ("review", "human", "operator")  # record_decision signs entries "review" and rulings "operator"


_SEASON = re.compile(r"(?i)season\b.*|specials?|s\d+")


def season_dir(season: int) -> str:
    return f"Season {season:02d}"


def stems_in_scope(show: str, season: int | None, path: str | None = None) -> list[str]:
    """Stored stems under ``<root>/<show>/[Season NN/]``, matched on whole path segments.

    The show folder holds the episode or its season folder. A folder further up (the library itself) matches
    nothing, or its name would reset every show in it."""
    out = []
    for stem in artifact_store.stems(path=path):
        parts = stem.split("/")
        if show not in parts:
            continue
        i = len(parts) - 1 - parts[::-1].index(show)
        if len(parts) > i + 2 and not _SEASON.fullmatch(parts[i + 1]):
            continue
        if season is not None and (len(parts) < i + 3 or parts[i + 1] != season_dir(season)):
            continue
        out.append(stem)
    return out


def stems_left_out(show: str, stems: list[str], path: str | None = None) -> int:
    """Episodes with ``show`` in their path that the reset does not touch: in another subfolder ("OVA"), or because
    ``show`` is a folder further up. Reported, so neither passes unseen."""
    inside = set(stems)
    return sum(show in s.split("/")[:-1] and s not in inside for s in artifact_store.stems(path=path))


def plan_store(stems: list[str], transcripts: bool, path: str | None = None) -> dict:
    """{"delete": [(stem, kind)], "stale_stamp": [stem]} for the scope."""
    delete, stale = [], []
    for stem in stems:
        for kind in artifact_store.kinds(stem, path=path):
            base = kind[: -len(".parked")] if kind.endswith(".parked") else kind
            if transcripts or (base not in AUDIO_KINDS and kind != STAMP_KIND):
                delete.append((stem, kind))
            elif kind == STAMP_KIND:
                stale.append(stem)
    return {"delete": delete, "stale_stamp": stale}


def work_files(stems: list[str]) -> list[str]:
    """Unfinished working subtitles of these episodes, beside the video or under OUTPUT_ROOT."""
    found = []
    for stem in stems:
        places = [stem]
        if common.OUTPUT_ROOT and stem.startswith(common.MEDIA_ROOT):
            places.append(common.OUTPUT_ROOT + stem[len(common.MEDIA_ROOT) :])  # out_for() would create the folder
        for place in dict.fromkeys(places):
            found += names.work_files(place)
    return list(dict.fromkeys(found))


def _is_human(meta) -> bool:
    if not isinstance(meta, dict):
        return False
    who = str(meta.get("run") or meta.get("by") or "").casefold()
    return any(who.startswith(m) for m in HUMAN_MARKS) or bool(meta.get("human"))


def clean_glossary(doc: dict) -> tuple[dict, dict]:
    """(new glossary, counts of what was dropped by section). Keeps show, wiki and human entries.

    An accepted proposal is stored in two places: its record in ``acquired`` says a person decided,
    and the fix or name itself sits in ``hard_fixes``, ``names`` or ``phrases`` as a bare string.
    Both are kept, or the record would survive while the fix it describes stopped working."""
    new = {k: doc[k] for k in GLOSSARY_KEEP if k in doc}
    dropped = {}
    acquired = doc.get("acquired") if isinstance(doc.get("acquired"), dict) else {}
    accepted = {str(t).casefold(): str(m.get("canonical") or "") for t, m in acquired.items() if _is_human(m)}
    accepted_names = {c.casefold() for c in accepted.values() if c}
    for section, value in doc.items():
        if section in GLOSSARY_KEEP:
            continue
        if isinstance(value, dict):
            if section == "hard_fixes":
                human = {k: v for k, v in value.items() if v and accepted.get(str(k).casefold()) == v}
            else:
                human = {k: v for k, v in value.items() if _is_human(v)}
            if human:
                new[section] = human
            n = len(value) - len(human)
        elif isinstance(value, list):
            kept = [v for v in value if section in ("names", "phrases") and str(v).casefold() in accepted_names]
            if kept:
                new[section] = kept
            n = len(value) - len(kept)
        else:
            n = 1
        if n:
            dropped[section] = n
    return new, dropped


def glossary_files(glossary_dir: str, show: str) -> tuple[str, list[str]]:
    """(the glossary file, the files beside it that belong to this show)."""
    main = os.path.join(glossary_dir, show + ".json")
    found = [f for f in glob.glob(os.path.join(glob.escape(glossary_dir), glob.escape(show) + ".*")) if f != main]
    # "Show.2.json" is the glossary of a show called "Show.2", not a file of "Show".
    others = tuple(f[: -len("json")] for f in found if f.endswith(".json") and not SIDECAR.search(os.path.basename(f)))
    beside = [f for f in found if not f.endswith(".lock") and not f.startswith(others)]
    return main, sorted(beside)


def snapshot_store(dest: str, path: str | None = None) -> None:
    src = sqlite3.connect(path or artifact_store.store_path())
    try:
        out = sqlite3.connect(dest)
        try:
            src.backup(out)
        finally:
            out.close()
    finally:
        src.close()
    check = sqlite3.connect(dest)
    try:
        if check.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise SystemExit(f"store snapshot failed its integrity check: {dest}")
    finally:
        check.close()


def run(args, path: str | None = None) -> dict:
    stems = stems_in_scope(args.show, args.season, path=path)
    plan = plan_store(stems, args.transcripts, path=path)
    unfinished = work_files(stems)
    report = {
        "scope": {"show": args.show, "season": args.season},
        "episodes": len(stems),
        "episodes_left_out": stems_left_out(args.show, stems_in_scope(args.show, None, path=path), path=path),
        "artifacts_to_delete": len(plan["delete"]),
        "stamps_marked_text_stale": len(plan["stale_stamp"]),
        "unfinished_subtitles_moved": len(unfinished),
        "transcripts": bool(args.transcripts),
        "applied": bool(args.apply),
    }
    by_kind: dict[str, int] = {}
    for _, kind in plan["delete"]:
        by_kind[kind] = by_kind.get(kind, 0) + 1
    report["delete_by_kind"] = dict(sorted(by_kind.items()))

    gloss = None
    if args.glossary:
        if args.season is not None:
            raise SystemExit("--glossary resets a whole show; leave out --season")
        main, beside = glossary_files(args.glossary_dir, args.show)
        if not os.path.exists(main):
            gloss = {"file": "missing"}
        else:
            doc = json.load(open(main))  # noqa: SIM115
            if doc.get("_curated"):
                gloss = {"file": "curated, left alone"}
            elif "entries" in doc:
                gloss = {"file": "built from the wiki, left alone"}
            else:
                new, dropped = clean_glossary(doc)
                gloss = {"dropped": dropped, "kept_sections": sorted(new), "files_moved": len(beside)}
        report["glossary"] = gloss

    # Read in every run, so a dry run says it too.
    held = [s for s in stems if any(artifact_store.exists(s, k, path=path) for k in UNFINISHED_KINDS)]
    report["interrupted_deliveries"] = len(held)
    if not args.apply:
        return report
    if held:
        raise SystemExit(
            "nothing was reset: a delivery was interrupted for these episodes, and a reset would lose its good copy. "
            "Let a merge pass finish it, or resolve the mux-recovery record (How-To Guides):\n  " + "\n  ".join(held)
        )

    os.makedirs(args.backup, exist_ok=True)
    snap = os.path.join(args.backup, "artifacts.db")
    if os.path.exists(snap):
        raise SystemExit(f"backup directory already holds a store snapshot: {args.backup}")
    snapshot_store(snap, path=path)
    if gloss and "dropped" in gloss:
        gdir = os.path.join(args.backup, "glossaries")
        os.makedirs(gdir, exist_ok=True)
        main, beside = glossary_files(args.glossary_dir, args.show)
        with glossary_lock.locked(main, "reset") as got:
            if not got:
                raise SystemExit("the glossary is in use; nothing was reset. Pause processing, then use a new --backup folder")
            shutil.copy2(main, gdir)
            for f in beside:
                shutil.move(f, os.path.join(gdir, os.path.basename(f)))
            with open(main, encoding="utf-8") as fh:
                new, _ = clean_glossary(json.load(fh))
            atomic_write_bytes(main, json.dumps(new, indent=2, ensure_ascii=False).encode("utf-8"), mode=MODE_KEEP)

    # Before the store changes: a reset that stops here can be run again and still finds the rest.
    for i, src in enumerate(unfinished):
        dest = os.path.join(args.backup, "unfinished", str(i))
        os.makedirs(dest, exist_ok=True)
        shutil.move(src, os.path.join(dest, os.path.basename(src)))
    for stem, kind in plan["delete"]:
        artifact_store.delete(stem, kind, path=path)
    for stem in plan["stale_stamp"]:
        doc = artifact_store.get_json(stem, STAMP_KIND, path=path) or {}
        doc["text_version"] = 0
        doc["version"] = 0
        artifact_store.put_json(stem, STAMP_KIND, doc, path=path)
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--show", required=True, help="the show's folder name, exactly")
    ap.add_argument("--season", type=int, help="limit to one season (Season NN)")
    ap.add_argument("--transcripts", action="store_true", help="also delete transcripts: re-transcribe on the GPU")
    ap.add_argument("--glossary", action="store_true", help="rebuild the show's glossary from human decisions only")
    ap.add_argument("--glossary-dir", default=os.environ.get("GLOSSARY_DIR", "/config/glossaries"))
    ap.add_argument("--backup", help="directory for the backup (required with --apply)")
    ap.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    args = ap.parse_args(argv)
    if args.apply and not args.backup:
        ap.error("--apply needs --backup DIR")
    unusable = not args.show.strip() or args.show in (".", "..") or _SEASON.fullmatch(args.show)
    if unusable or re.search(r"[/\\]", args.show):
        ap.error("--show is one folder name")
    print(json.dumps(run(args), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
