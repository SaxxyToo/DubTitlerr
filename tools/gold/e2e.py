#!/usr/bin/env python3
"""End-to-end repair harness: run the real repair stage on stored episodes, then score it.

`run` replays repair.process for each episode of a subset in a sandbox (its own artifact store,
a copy of the glossaries, empty decisions). The reference tracks are TRANSLATION tracks only,
from the gold cache: the dub captions are the answer key, so repair never sees them. The model
and backend come from --set (the same environment variables the pipeline reads). Nothing is
written beside the media.

`score` compares each arm's output with the dub captions, per card, against the text before
repair. Counts only; no subtitle text is printed.

    e2e.py run   --arm base --set REPAIR_BACKEND=llamacpp --set REPAIR_MODEL=... --set REPAIR_LLAMACPP_URL=...
    e2e.py score --arms base,candidate
"""

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import score as g  # noqa: E402

SUMMARY_KEYS = ("targets", "repaired", "unchanged", "rejected_guard", "llm_empty", "unreachable", "skipped_no_ref")


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _h(stem):
    return hashlib.sha1(stem.encode()).hexdigest()[:16]


def translation_tracks(rt, pysubs2, cache, stem, sample_text):
    """The episode's native translation-role tracks (dub-role and signs dropped), classified by the
    repo's own reftracks rules exactly as gold selection classifies them."""
    d = g.cache_dir(cache, stem)
    out = []
    for w in _load(os.path.join(d, "meta.json"))["tracks"]:
        if not w.get("ok") or rt.is_our_track(w["title"]):
            continue
        role, confirmed = rt.title_role(w["title"])
        if role == rt.ROLE_SIGNS:
            continue
        try:
            subs = pysubs2.load(os.path.join(d, w["file"]), encoding="utf-8")
        except Exception:  # noqa: BLE001
            continue
        ev = rt._dialogue_events(subs)
        ov = rt.overlap_score(ev, sample_text)
        if ov is not None:
            if confirmed and role == rt.ROLE_DUB:
                role = rt.ROLE_DUB if ov >= rt.OVERLAP_KEEP_MIN else rt.ROLE_TRANSLATION
            else:
                role = rt.ROLE_DUB if ov >= rt.OVERLAP_MIN else rt.ROLE_TRANSLATION
        if role == rt.ROLE_TRANSLATION and ev:
            out.append(rt.Track(w["index"], w["codec"], "eng", w["title"], rt.PROVENANCE_NATIVE, role, True, ov, ev))
    return out


def cmd_run(a):
    sb_root = os.path.join(a.workdir, "e2e", a.arm)
    shutil.rmtree(sb_root, ignore_errors=True)
    os.makedirs(os.path.join(sb_root, "decisions"), mode=0o700)
    shutil.copytree(os.path.join(a.config, "glossaries"), os.path.join(sb_root, "glossaries"))
    # Environment first: the pipeline modules read it at import time.
    os.environ.update(
        {
            "CONFIG_DIR": sb_root,
            "ARTIFACT_STORE": os.path.join(sb_root, "artifacts.db"),
            "GLOSSARY_DIR": os.path.join(sb_root, "glossaries"),
            "DECISIONS_DIR": os.path.join(sb_root, "decisions"),
        }
    )
    for kv in a.set:
        k, v = kv.split("=", 1)
        os.environ[k] = v
    sys.path.insert(0, g.REPO)
    import pysubs2

    from dubtitlerr.core import artifact_store, common, reftracks
    from dubtitlerr.glossary import glossary
    from dubtitlerr.pipeline import repair

    src = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    video_of = {c["stem"]: c["video"] for c in _load(a.candidates)}
    stems = _load(a.subset)[: a.limit or None]
    results, t_all = {}, time.time()
    for n, stem in enumerate(stems, 1):
        sb = os.path.join(sb_root, _h(stem), "ep")
        os.makedirs(os.path.dirname(sb))
        conf = json.loads(g.load_text(src, stem, "conf"))
        gp = os.path.join(sb_root, "glossaries", g.show_of(stem) + ".json")
        gl = glossary.load(gp) if os.path.exists(gp) else glossary.load_dict({})
        if a.regenerate_glossary:  # generate's glossary pass, under this checkout's rules, on the stored text
            for c in conf:
                c["text"] = glossary.correct(c["text"], gl)[0]
        artifact_store.put(sb, "words", g.load_text(src, stem, "words"))
        common.write_conf(sb, conf)
        with open(sb + repair.SRT_SUFFIX, "w", encoding="utf-8") as f:
            for i, c in enumerate(conf, 1):
                f.write(f"{i}\n{common.ts_srt(c['start'])} --> {common.ts_srt(c['end'])}\n{c['text']}\n\n")
        tracks = translation_tracks(reftracks, pysubs2, a.cache, stem, " ".join(c["text"] for c in conf))
        repair.find_video = lambda s, v=video_of[stem]: v
        repair.glossary_for = lambda v, gl=gl: gl
        reftracks.references = lambda v, sample_text=None, sub_langs=None, t=tracks: list(t)
        t0 = time.time()
        outcome = repair.process(sb)
        summ = artifact_store.get_json(sb, "repair-summary") or {}
        texts = [e.plaintext.replace("\n", " ") for e in pysubs2.load(sb + repair.SRT_SUFFIX).events]
        with open(os.path.join(sb_root, _h(stem), "out.json"), "w", encoding="utf-8") as f:
            json.dump({"stem": stem, "before": [c["text"] for c in conf], "texts": texts}, f)
        r = results[stem] = {
            "outcome": outcome,
            "secs": round(time.time() - t0, 1),
            "refs": len(tracks),
            **{k: summ.get(k) for k in SUMMARY_KEYS},
        }
        print(
            f"[{a.arm} {n}/{len(stems)}] {outcome}: targets {r['targets']} repaired {r['repaired']} "
            f"guard-rej {r['rejected_guard']} no-ref {r['skipped_no_ref']} unreachable {r['unreachable']} in {r['secs']}s",
            flush=True,
        )
    with open(os.path.join(a.workdir, "e2e", f"{a.arm}_summary.json"), "w", encoding="utf-8") as f:
        json.dump(results, f, indent=1)
    print(f"{a.arm} done in {(time.time() - t_all) / 60:.1f} min")
    return 0


def cmd_score(a):
    sys.path.insert(0, g.REPO)
    import pysubs2
    from rapidfuzz.distance import Levenshtein as Lev

    from dubtitlerr.core import reftracks as rt

    arms = a.arms.split(",")
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    offsets = {r["stem"]: r.get("gold_offset_s") or 0.0 for r in _load(a.scores)}
    W = {k: Counter() for k in ("before", *arms)}
    L = {k: Counter() for k in arms}
    skipped = 0
    for stem in _load(a.subset):
        outs = {}
        for arm in arms:
            p = os.path.join(a.workdir, "e2e", arm, _h(stem), "out.json")
            outs[arm] = _load(p) if os.path.exists(p) else None
        conf = json.loads(g.load_text(db, stem, "conf"))
        if any(o is None or len(o["texts"]) != len(conf) for o in outs.values()):
            skipped += 1
            continue
        d = g.cache_dir(a.cache, stem)
        words = json.loads(g.load_text(db, stem, "words"))["words"]
        gold = g.pick_gold(_load(os.path.join(d, "meta.json")), d, " ".join(w["text"] for w in words), rt, pysubs2)
        off = offsets.get(stem, 0.0)
        gev = [rt.Event(e.start + off, e.end + off, e.text) for e in gold["events"] if not g.is_song(e.text)]
        cov = g.merge_intervals([(e.start - g.PAD, e.end + g.PAD) for e in gev])
        ref = [x for e in gev for x in g.norm_words(e.text)]
        texts = {"before": [c["text"] for c in conf], **{arm: o["texts"] for arm, o in outs.items()}}
        rows = {k: [g.timed_words(c["start"], c["end"], t, cov) for c, t in zip(conf, v)] for k, v in texts.items()}
        for k, rw in rows.items():
            W[k].update(g.wer_counts(Lev, [x for r in rw for x in r], ref))
        pos = g.gold_cursor(Lev, [x for r in rows["before"] for x in r], ref)
        k0 = 0
        for i, bw in enumerate(rows["before"]):
            span = ref[pos[k0] : pos[k0 + len(bw)]]
            k0 += len(bw)
            if not bw:
                continue
            eb = Lev.distance(bw, span)
            for arm in arms:
                aw = rows[arm][i]
                if aw == bw:
                    continue
                ea = Lev.distance(aw, span)
                c = L[arm]
                c["changed"] += 1
                c["helped"] += ea < eb
                c["hurt"] += ea > eb
                c["broke_correct"] += eb == 0 and ea > 0
                c["net"] += eb - ea
    print(f"episodes scored: {len(_load(a.subset)) - skipped} (skipped: {skipped})")
    print("\n== word error vs dub captions")
    for k in ("before", *arms):
        print(f"  {k:24} {100 * g.wer(W[k]):6.2f}%")
    print("\n== what each arm changed (per card, vs the text before repair)")
    for arm in arms:
        c = L[arm]
        print(
            f"  {arm:24} changed {c['changed']:5}  helped {c['helped']:5}  hurt {c['hurt']:4}  "
            f"broke a correct card {c['broke_correct']:4}  net word errors removed {c['net']:+5}"
        )
    for arm in arms:
        p = os.path.join(a.workdir, "e2e", f"{arm}_summary.json")
        if os.path.exists(p):
            t = Counter()
            for v in _load(p).values():
                t.update({k: v.get(k) or 0 for k in SUMMARY_KEYS})
            print(
                f"  {arm:24} targets {t['targets']}, sent {t['targets'] - t['skipped_no_ref']}, repaired {t['repaired']}, "
                f"left alone {t['unchanged']}, guard refused {t['rejected_guard']}, no reference {t['skipped_no_ref']}"
            )
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    env = os.environ.get
    for name in ("run", "score"):
        p = sub.add_parser(name)
        wd = env("GOLD_DIR")
        p.add_argument("--workdir", default=wd, required=not wd, help="gold workspace (default $GOLD_DIR)")
        p.add_argument("--subset", required=True, help="JSON list of stems")
        p.add_argument("--cache", required=True)
        p.add_argument("--db", required=True)
        if name == "run":
            p.add_argument("--arm", required=True)
            p.add_argument("--candidates", required=True)
            p.add_argument("--config", required=True, help="config snapshot holding glossaries/")
            p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="environment for the arm")
            p.add_argument("--regenerate-glossary", action="store_true", help="re-run the glossary pass on stored text")
            p.add_argument("--limit", type=int, default=0)
        else:
            p.add_argument("--arms", required=True, help="comma-separated arm names")
            p.add_argument("--scores", required=True, help="score.py output (for per-episode caption offsets)")
    a = ap.parse_args(argv)
    return cmd_run(a) if a.cmd == "run" else cmd_score(a)


if __name__ == "__main__":
    sys.exit(main())
