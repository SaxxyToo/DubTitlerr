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
import re
import shutil
import sqlite3
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import quality as q
import score as g
import stats

NEAR_DUP = 0.85  # word-sequence similarity at which a reference counts as a copy of the answer key;
# real translation tracks measured at most 0.63 on the standard subset
SUMMARY_KEYS = ("targets", "repaired", "unchanged", "rejected_guard", "llm_empty", "unreachable", "skipped_no_ref")


def _load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _h(stem):
    return hashlib.sha1(stem.encode()).hexdigest()[:16]


_ARM_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def validate_arm(name):
    """Arm names become path components: only a simple name is allowed."""
    if not isinstance(name, str) or not _ARM_RE.match(name):
        raise SystemExit(f"invalid arm name {name!r}")
    return name


def parse_arms(value):
    names = [x.strip() for x in str(value or "").split(",") if x.strip()]
    if not names:
        raise SystemExit("no arms given")
    for n in names:
        validate_arm(n)
    if len(set(names)) != len(names):
        raise SystemExit(f"duplicate arm name in {value!r}")
    return names


def arm_dir(workdir, arm):
    """Resolved arm output directory, strictly inside <workdir>/e2e."""
    validate_arm(arm)
    root = os.path.realpath(os.path.join(workdir, "e2e"))
    target = os.path.realpath(os.path.join(root, arm))
    try:
        inside = os.path.commonpath([root, target]) == root and target != root
    except ValueError:
        inside = False
    if not inside:
        raise SystemExit(f"arm {arm!r} escapes the work directory")
    return target


def prepare_arm_dir(workdir, arm):
    """Validate, clear ONLY this arm's owned output, and return it.

    Refuses symlinked arm paths and anything resolving outside <workdir>/e2e; the
    recursive delete runs only after containment is proven.
    """
    validate_arm(arm)
    root = os.path.realpath(os.path.join(workdir, "e2e"))
    raw = os.path.join(root, arm)
    if os.path.islink(raw):
        raise SystemExit(f"arm {arm!r} is a symlink; refusing to clean it")
    target = arm_dir(workdir, arm)
    if os.path.isdir(target):
        shutil.rmtree(target)
    elif os.path.exists(target):
        raise SystemExit(f"arm path {arm!r} is not a directory")
    os.makedirs(target)
    return target


def refs_fingerprint(tracks):
    """Stable identity of the translation references an arm used for one episode."""
    payload = [
        (t.index, t.lang, t.role, [(round(e.start, 3), round(e.end, 3), e.text) for e in t.events])
        for t in sorted(tracks, key=lambda t: (t.index, t.lang, t.role))
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def lineage_record(run_id, episode, at=None):
    """The run's own lineage claim for one episode: stage `repair` over parent `conf`, and the
    TEXT_VERSION the run's code was at. Worker-stamped and UNVERIFIED until `score` checks the
    records agree -- a stage-to-stage delta scored across text versions measures version drift,
    not the change under test (#321)."""
    from dubtitlerr.core.common import TEXT_VERSION

    return {
        "run_id": run_id,
        "episode": episode,
        "stage": "repair",
        "parent_stage": "conf",
        "text_version": TEXT_VERSION,
        "at": round(time.time(), 3) if at is None else at,
    }


def validate_lineage(summaries, arms, subset):
    """Every arm must have a complete summary and the same reference identity per episode."""
    for arm in arms:
        if arm not in summaries or not isinstance(summaries[arm], dict):
            raise SystemExit(f"missing summary for arm {arm}")
        missing = [s for s in subset if s not in summaries[arm]]
        if missing:
            raise SystemExit(f"incomplete summary for arm {arm}: {len(missing)} episodes missing")
    for stem in subset:
        fps = {}
        for arm in arms:
            rec = summaries[arm].get(stem) or {}
            fp = rec.get("refs_fp")
            if not fp:
                raise SystemExit(f"missing reference identity for arm {arm}")
            if rec.get("no_subtitles"):  # #479's no-subtitles row: by design it saw no track at all
                if rec.get("refs"):
                    raise SystemExit(f"arm {arm}: ran with --no-subtitles but recorded reference tracks")
                continue
            fps.setdefault(fp, []).append(arm)
        if len(fps) > 1:
            raise SystemExit("reference identity differs across arms for an episode")


def conf_fingerprint(conf):
    """Identify the source cards before any arm-specific glossary regeneration."""
    return hashlib.sha256(json.dumps(conf, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def replay_fingerprint(gold, output):
    """Bind the private run summary to the reference events and delivered card contents."""
    reference = [(e.start, e.end, e.text) for e in gold["events"]]
    return conf_fingerprint([gold["index"], reference, output["times"], output["texts"]])


def validate_output(arm, stem, summary, output, conf_fp, allow_mixed=False):
    """Bind the scored file to its summary and the source cards used for the baseline."""

    def refuse(reason):
        raise SystemExit(f"unverified lineage: arm {arm}: {reason}")

    if not isinstance(output, dict) or output.get("stem") != stem:
        refuse("wrong episode")
    for key in ("arm", "refs_fp", "gold_index", "lineage", "conf_fp"):
        if output.get(key) != summary.get(key):
            refuse(f"output disagrees with summary ({key})")
    if output.get("gold_index") is None:
        refuse("missing answer-key index")
    if output.get("arm") != arm and not (allow_mixed and "arm" not in output):
        refuse("wrong or missing arm")
    if not output.get("conf_fp") and allow_mixed:
        print(f"UNVERIFIED LINEAGE: arm {arm} lacks source card identity (exploration only)")
    elif output.get("conf_fp") != conf_fp:
        refuse("missing or changed source cards")
    times, texts = output.get("times"), output.get("texts")
    if not isinstance(times, list) or not isinstance(texts, list) or len(times) != len(texts):
        refuse("incomplete timing or text rows")


def validate_run_lineage(summaries, arms, subset, allow_mixed=False):
    """Every scored lineage record must name one text version. A stage-to-stage delta across
    text versions measures version drift, not the change under test (#321), so mixed or
    missing lineage text versions refuse the score by default. ``allow_mixed`` is exploration
    only: it prints UNVERIFIED LINEAGE so no such number can pass for a tuning result."""
    versions, missing = {}, 0
    runs = {arm: set() for arm in arms}
    for stem in subset:
        for arm in arms:
            rec = ((summaries.get(arm) or {}).get(stem) or {}).get("lineage") or {}
            if not isinstance(rec, dict):
                raise SystemExit(f"unverified lineage: malformed record for arm {arm}")
            if rec and (rec.get("episode"), rec.get("stage"), rec.get("parent_stage")) != (stem, "repair", "conf"):
                raise SystemExit(f"unverified lineage: incorrect episode or stage for arm {arm}")
            run_id = rec.get("run_id")
            v = rec.get("text_version")
            if not isinstance(run_id, str) or not run_id.strip() or isinstance(v, bool) or not isinstance(v, int):
                missing += 1
            else:
                runs[arm].add(run_id)
                versions[v] = versions.get(v, 0) + 1
    problems = [f"multiple runs for arm {arm}" for arm, ids in runs.items() if len(ids) > 1]
    if missing:
        problems.append(f"missing lineage text version on {missing} episode records")
    if len(versions) > 1:
        problems.append("mixed lineage text versions " + ", ".join(str(v) for v in sorted(versions)))
    if problems:
        if not allow_mixed:
            raise SystemExit("unverified lineage: " + "; ".join(problems))
        print("UNVERIFIED LINEAGE: " + "; ".join(problems) + " (--allow-mixed: exploration only, not a tuning result)")
    return not problems


def load_offsets(path):
    """Per-episode caption offsets at full stored precision (no rounding)."""
    return {r["stem"]: float(r.get("gold_offset_s") or 0.0) for r in _load(path)}


def translation_tracks(rt, pysubs2, cache, stem, sample_text):
    """The episode's native translation-role tracks (dub-role and signs dropped), classified by the
    repo's own reftracks rules exactly as gold selection classifies them."""
    d = g.cache_dir(cache, stem)
    out = []
    for w in _load(os.path.join(d, "meta.json"))["tracks"]:
        if not w.get("ok") or rt.is_our_track(w["title"]):
            continue
        role, confirmed = rt.title_role(w["title"])
        # The pipeline skips a dub-like title whatever its overlap measures (#481); so does the harness.
        if role == rt.ROLE_SIGNS or rt.dub_like_title(w["title"] or ""):
            continue
        try:
            subs = pysubs2.load(os.path.join(d, w["file"]), encoding="utf-8")
        except Exception:  # noqa: BLE001, S112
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


def respell_cards(conf, other_words, names):
    """#466: the names pass applied to stored cards (the pipeline applies it to the word list
    before cards exist; the cards hold the same words). Each whitespace-separated token is one
    word with its card's times. Returns how many words were respelled; ``conf`` changes in place."""
    from dubtitlerr.pipeline import names_pass

    cards, words = [], []
    for c in conf:
        parts = re.split(r"(\s+)", c["text"])
        cards.append(parts)
        for pi in range(0, len(parts), 2):
            if parts[pi]:
                words.append({"text": parts[pi], "start": c["start"], "end": c["end"], "_at": (len(cards) - 1, pi)})
    every = list(words)
    n = names_pass.respell(words, other_words, names)
    kept = {id(w) for w in words}
    for w in every:
        ci, pi = w["_at"]
        parts = cards[ci]
        if id(w) in kept:
            parts[pi] = w["text"]
        else:  # merged into the word before it: drop the token and the space that led to it
            parts[pi] = ""
            if pi:
                parts[pi - 1] = ""
            elif pi + 1 < len(parts):
                parts[pi + 1] = ""
    for c, parts in zip(conf, cards):
        c["text"] = "".join(parts)
    return n


def _words(events):
    return [x for e in events for x in g.norm_words(e.text)]


def isolation_check(tracks, gold):
    """Raise unless repair's references are free of the answer key: neither the gold track itself
    nor a near-duplicate of it (normalised word-sequence similarity >= NEAR_DUP)."""
    from rapidfuzz.distance import Levenshtein as Lev

    if gold is None:
        raise RuntimeError("no answer-key track: the episode cannot be scored, so it must not be run")
    gw = _words(gold["events"])
    for t in tracks:
        if t.index == gold["index"]:
            raise RuntimeError(f"isolation: the answer-key track (index {t.index}) reached repair")
        sim = Lev.normalized_similarity(_words(t.events), gw)
        if sim >= NEAR_DUP:
            raise RuntimeError(f"isolation: track {t.index} is a near-duplicate of the answer key (similarity {sim:.2f})")


def _gold_for(rt, pysubs2, cache, db, stem):
    d = g.cache_dir(cache, stem)
    words = json.loads(g.load_text(db, stem, "words"))["words"]
    return g.pick_gold(_load(os.path.join(d, "meta.json")), d, " ".join(w["text"] for w in words), rt, pysubs2)


def cmd_subset(a):
    """The standard e2e subset: per dubbed show, the 2 episodes with translation tracks whose stem
    hash sorts lowest, plus the `--no-ref` lowest-hash episodes with none. English originals are
    never picked. Deterministic and blind to results."""
    sys.path.insert(0, g.REPO)
    import pysubs2

    from dubtitlerr.core import reftracks as rt

    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    cands = [c for c in _load(a.candidates) if not g.is_original(c)]
    with_ref, no_ref = {}, []
    for c in sorted(cands, key=lambda c: _h(c["stem"])):
        stem = c["stem"]
        if not os.path.exists(os.path.join(g.cache_dir(a.cache, stem), "meta.json")):
            continue
        conf = g.transcript_conf(db, stem)
        if not conf:  # a caption-lane episode stored before asr-conf (#382): nothing to measure
            continue
        if _gold_for(rt, pysubs2, a.cache, db, stem) is None:
            continue
        n = len(translation_tracks(rt, pysubs2, a.cache, stem, " ".join(x["text"] for x in conf)))
        if n:
            with_ref.setdefault(g.show_of(stem), []).append(stem)
        else:
            no_ref.append(stem)
    picked = [s for show in sorted(with_ref) for s in with_ref[show][: a.per_show]] + no_ref[: a.no_ref]
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(picked, f, indent=1)
    print(
        f"subset: {len(picked)} episodes ({len(with_ref)} shows with translation tracks, "
        f"{min(a.no_ref, len(no_ref))} with no reference)"
    )
    return 0


def _fixed_references(tracks):
    """Stand-in for ``reftracks.references`` that returns this episode's chosen tracks.

    It takes any arguments, so a new keyword in the pipeline's call (``include_captions``, #481)
    cannot turn into an exception that repair catches as "unanchored".
    """

    def references(video, *args, **kwargs):
        return list(tracks)

    return references


def cmd_run(a):
    validate_arm(a.arm)
    sb_root = prepare_arm_dir(a.workdir, a.arm)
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
    # One run id for this arm run, stamped into every episode's lineage record and exported as
    # GOLD_RUN_ID so anything the run spawns can carry the same id. Local bookkeeping only:
    # generated when unset, and --set GOLD_RUN_ID=... pins it. Safe and local (#321).
    run_id = os.environ.setdefault("GOLD_RUN_ID", f"gold-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{os.urandom(3).hex()}")
    sys.path.insert(0, g.REPO)
    import pysubs2

    from dubtitlerr.core import artifact_store, common, reftracks
    from dubtitlerr.core.atomic_file import atomic_write_bytes
    from dubtitlerr.glossary import glossary
    from dubtitlerr.pipeline import repair

    src = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    video_of = {c["stem"]: c["video"] for c in _load(a.candidates)}
    stems = _load(a.subset)[: a.limit or None]
    lane = [s for s in stems if not g.transcript_conf(src, s)]
    if lane:
        raise SystemExit(
            f"{len(lane)} subset episodes have no transcript cards: caption-lane builds from before asr-conf "
            "(#382) store only the captions. Rebuild them, or the subset, before measuring."
        )
    results, t_all = {}, time.time()
    for n, stem in enumerate(stems, 1):
        sb = os.path.join(sb_root, _h(stem), "ep")
        os.makedirs(os.path.dirname(sb))
        conf = g.transcript_conf(src, stem)
        conf_fp = conf_fingerprint(conf)
        gp = os.path.join(sb_root, "glossaries", g.show_of(stem) + ".json")
        gl = glossary.load(gp) if os.path.exists(gp) else glossary.load_dict({})
        respelled = None
        if a.names_pass:  # #466: name spellings from a second transcription (sha1-named words files)
            npf = os.path.join(a.names_pass, _h(stem) + ".json")
            if os.path.exists(npf):
                respelled = respell_cards(conf, _load(npf).get("words") or [], gl.get("names") or [])
        if a.regenerate_glossary:  # generate's glossary pass, under this checkout's rules, on the stored text
            for c in conf:
                c["text"] = glossary.correct(c["text"], gl)[0]
        artifact_store.put(sb, "words", g.load_text(src, stem, "words"))
        common.write_conf(sb, conf)
        with open(sb + repair.SRT_SUFFIX, "w", encoding="utf-8") as f:
            for i, c in enumerate(conf, 1):
                f.write(f"{i}\n{common.ts_srt(c['start'])} --> {common.ts_srt(c['end'])}\n{c['text']}\n\n")
        # --no-subtitles (#479): the release offers repair no subtitle track at all.
        tracks = (
            [] if a.no_subtitles else translation_tracks(reftracks, pysubs2, a.cache, stem, " ".join(c["text"] for c in conf))
        )
        refs_fp = refs_fingerprint(tracks)
        gold = _gold_for(reftracks, pysubs2, a.cache, src, stem)
        isolation_check(tracks, gold)
        repair.find_video = lambda s, v=video_of[stem]: v
        repair.glossary_for = lambda v, gl=gl: gl
        reftracks.references = _fixed_references(tracks)
        t0 = time.time()
        outcome = repair.process(sb)
        summ = artifact_store.get_json(sb, "repair-summary") or {}
        evs = pysubs2.load(sb + repair.SRT_SUFFIX).events
        texts = [e.plaintext.replace("\n", " ") for e in evs]
        times = [(e.start / 1000, e.end / 1000) for e in evs]
        lin = lineage_record(run_id, stem)
        output = {
            "stem": stem,
            "gold_index": gold["index"],
            "refs_fp": refs_fp,
            "arm": a.arm,
            "conf_fp": conf_fp,
            "lineage": lin,
            "before": [c["text"] for c in conf],
            "texts": texts,
            "times": times,
        }
        atomic_write_bytes(os.path.join(sb_root, _h(stem), "out.json"), json.dumps(output), mode=0o600, fsync=True)
        r = results[stem] = {
            "replay_fp": replay_fingerprint(gold, output),
            "outcome": outcome,
            "secs": round(time.time() - t0, 1),
            "refs": len(tracks),
            "no_subtitles": bool(a.no_subtitles),
            "refs_fp": refs_fp,
            "gold_index": gold["index"],
            "arm": a.arm,
            "conf_fp": conf_fp,
            "lineage": lin,
            "names_respelled": respelled,
            **{k: summ.get(k) for k in SUMMARY_KEYS},
        }
        print(
            f"[{a.arm} {n}/{len(stems)}] {outcome}: targets {r['targets']} repaired {r['repaired']} "
            f"guard-rej {r['rejected_guard']} no-ref {r['skipped_no_ref']} unreachable {r['unreachable']} in {r['secs']}s",
            flush=True,
        )
        atomic_write_bytes(
            os.path.join(a.workdir, "e2e", f"{a.arm}_summary.json"), json.dumps(results, indent=1), mode=0o600, fsync=True
        )
    print(f"{a.arm} done in {(time.time() - t_all) / 60:.1f} min")
    return 0


def cmd_score(a):
    """Every arm against the text before repair, per episode. Fails loudly on a missing output;
    an arm that changed the card count is scored at episode level only and counted apart."""
    sys.path.insert(0, g.REPO)
    import pysubs2
    from rapidfuzz.distance import Levenshtein as Lev

    from dubtitlerr.core import reftracks as rt

    arms = parse_arms(a.arms)
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    offsets = load_offsets(a.scores)
    subset = _load(a.subset)
    missing = [
        (arm, s) for s in subset for arm in arms if not os.path.exists(os.path.join(a.workdir, "e2e", arm, _h(s), "out.json"))
    ]
    if missing:
        raise SystemExit(f"{len(missing)} arm outputs missing (first arm: {missing[0][0]}); run every arm on the whole subset")
    summaries = {}
    for arm in arms:
        p = os.path.join(a.workdir, "e2e", f"{arm}_summary.json")
        if not os.path.exists(p):
            raise SystemExit(f"missing summary for arm {arm}")
        summaries[arm] = _load(p)
    validate_lineage(summaries, arms, subset)
    validate_run_lineage(summaries, arms, subset, allow_mixed=a.allow_mixed)
    eps = []
    for stem in subset:
        outs = {arm: _load(os.path.join(a.workdir, "e2e", arm, _h(stem), "out.json")) for arm in arms}
        conf = g.transcript_conf(db, stem)
        conf_fp = conf_fingerprint(conf)
        for arm, o in outs.items():
            validate_output(arm, stem, summaries[arm][stem], o, conf_fp, allow_mixed=a.allow_mixed)
        gold = _gold_for(rt, pysubs2, a.cache, db, stem)
        if not gold:
            raise SystemExit("missing answer-key track")
        for arm, o in outs.items():
            saved = summaries[arm][stem].get("replay_fp")
            if saved and replay_fingerprint(gold, o) != saved:
                raise SystemExit(f"arm {arm}: reference or saved output changed since the run")
            if not saved and not a.allow_mixed:
                raise SystemExit(f"arm {arm}: missing replay identity (legacy results require --allow-mixed for exploration)")
            if not saved:
                print(f"UNVERIFIED REPLAY: legacy arm {arm} lacks reference and output identity")
            if o.get("gold_index") is not None and o["gold_index"] != gold["index"]:
                raise SystemExit(f"arm {arm}: answer-key track changed since the run; rerun it")
        off = offsets.get(stem, 0.0)
        gev = [rt.Event(e.start + off, e.end + off, e.text) for e in gold["events"] if not g.is_song(e.text)]
        cov = g.merge_intervals([(e.start - g.PAD, e.end + g.PAD) for e in gev])
        ref = [x for e in gev for x in g.norm_words(e.text)]
        cards = {"before": [(c["start"], c["end"], c["text"]) for c in conf]}
        for arm, o in outs.items():
            times = o["times"]
            cards[arm] = [(t[0], t[1], x) for t, x in zip(times, o["texts"], strict=True)]
        rows = {k: [g.timed_words(st, en, t, cov) for st, en, t in v] for k, v in cards.items()}
        ref_rich = [x for e in gev for x in q.rich_words(e.text)]
        names = q.caption_names(ref_rich, g.glossary_names(a.config, g.show_of(stem)))
        ep = {
            "stem": stem,
            "refs": any(summaries[arm].get(stem, {}).get("refs") for arm in arms),
            "W": {},
            "Q": {},
            "N": {},
            "L": {},
            "reseg": [],
        }
        rich = {}
        for k, rw in rows.items():
            ep["W"][k] = g.wer_counts(Lev, [x for r in rw for x in r], ref)
            rich[k] = [x for st, en, t in cards[k] for x in q.timed_rich(st, en, t, cov)]
            ep["Q"][k] = q.quality_counts(Lev, rich[k], ref_rich, names)
        for arm in arms:
            ep["N"][arm] = q.name_changes(Lev, rich["before"], rich[arm], ref_rich, names)
        pos = g.gold_cursor(Lev, [x for r in rows["before"] for x in r], ref)
        for arm in arms:
            c = ep["L"][arm] = Counter()
            if len(rows[arm]) != len(rows["before"]):
                ep["reseg"].append(arm)
                continue
            k0 = 0
            for i, bw in enumerate(rows["before"]):
                span = ref[pos[k0] : pos[k0 + len(bw)]]
                k0 += len(bw)
                aw = rows[arm][i]
                if not bw or aw == bw:
                    continue
                eb, ea = Lev.distance(bw, span), Lev.distance(aw, span)
                c["changed"] += 1
                c["helped"] += ea < eb
                c["hurt"] += ea > eb
                c["broke_correct"] += eb == 0 and ea > 0
                c["net"] += eb - ea
        eps.append(ep)
    print(f"episodes scored: {len(eps)}")
    recarded = recarded_arms(eps, arms)
    if recarded:
        print(
            f"NOT COMPARABLE on word error: {', '.join(recarded)} changed the card timing. Words are placed by their "
            "card's times, so re-timed cards move words across the caption windows: rebuilding cards alone, with every "
            "word unchanged, reads as +1.2 points (#512). Compare such arms on text alone."
        )
    for arm in arms:
        n = sum(arm in e["reseg"] for e in eps)
        if n:
            print(f"  {arm}: {n} episodes changed segmentation (episode-level word error only, no per-card counts)")
    groups = [
        ("HEADLINE: dub captions hidden, translation track visible", [e for e in eps if e["refs"]]),
        ("no translation track", [e for e in eps if not e["refs"]]),
    ]
    for title, grp in groups:
        if grp:
            _score_group(title, grp, arms, summaries)
    return 0


def _errs(c):
    return c["sub"] + c["del"] + c["ins"]


def recarded_arms(eps, arms):
    """Arms that changed the card count of any episode, in ``arms`` order."""
    changed = {arm for e in eps for arm in e["reseg"]}
    return [arm for arm in arms if arm in changed]


def show_check(eps, x, y):
    """Per show, arm ``x`` against arm ``y`` on word errors: (shows better, shows worse, shows
    clearly worse by stats.clearly_worse, sorted)."""
    better = worse = 0
    flagged = []
    for sh in sorted({g.show_of(e["stem"]) for e in eps}):
        se = [e for e in eps if g.show_of(e["stem"]) == sh]
        ex, ey = sum(_errs(e["W"][x]) for e in se), sum(_errs(e["W"][y]) for e in se)
        better += ey < ex
        worse += ey > ex
        if stats.clearly_worse(ex, ey, sum(e["W"][y]["ref"] for e in se)):
            flagged.append(sh)
    return better, worse, flagged


def _show_metrics(eps, keys):
    """Keep the individual error types visible even if pooled word error improves."""
    for show in sorted({g.show_of(e["stem"]) for e in eps}):
        rows = [e for e in eps if g.show_of(e["stem"]) == show]
        before = sum(_errs(e["W"]["before"]) for e in rows)
        for key in keys:
            words, quality = Counter(), Counter()
            for row in rows:
                words.update(row["W"][key])
                quality.update(row["Q"][key])
            metrics = q.summary(quality)
            errors = _errs(words)
            flag = " CLEARLY WORSE" if stats.clearly_worse(before, errors, words["ref"]) else ""
            print(
                f"    {show}  {key}  WER {100 * g.wer(words):.2f}%  errors {errors - before:+d} vs before  "
                f"missing words {words['del']}  substitutions {words['sub']}  extra {words['ins']}  "
                f"names {q.fmt(metrics['names'])} ({quality['names']} occurrences)  "
                f"ends F1 {q.fmt(metrics['end_f1'])}  commas F1 {q.fmt(metrics['comma_f1'])}  "
                f"capitals {q.fmt(metrics['caps'])}{flag}"
            )


def arm_has_no_subtitles(summaries, arm):
    """True when ``arm`` ran with --no-subtitles. Mixed runs of one arm are refused."""
    flags = {bool(r.get("no_subtitles")) for r in summaries.get(arm, {}).values() if isinstance(r, dict)}
    if len(flags) > 1:
        raise SystemExit(f"arm {arm}: some episodes ran with --no-subtitles and some without; rerun it")
    return flags == {True}


def _score_group(title, eps, arms, summaries):
    print(f"\n==== {title}: {len(eps)} episodes, {len({g.show_of(e['stem']) for e in eps})} shows")
    keys = ("before", *arms)
    pooled = {k: Counter() for k in keys}
    for e in eps:
        for k in keys:
            pooled[k].update(e["W"][k])
    shows = sorted({g.show_of(e["stem"]) for e in eps})
    per_show = {
        k: [stats.rate(sum((Counter(e["W"][k]) for e in eps if g.show_of(e["stem"]) == sh), Counter())) for sh in shows]
        for k in keys
    }
    print(f"  {'arm':24} {'pooled':>8} {'equal-wt':>8}")
    for k in keys:
        note = "  (no subtitles)" if k != "before" and arm_has_no_subtitles(summaries, k) else ""
        print(f"  {k:24} {100 * g.wer(pooled[k]):7.2f}% {100 * stats.equal_weighted(per_show[k]):7.2f}%{note}")
    print("  paired change in word error (shows resampled, 95% CI):")
    pairs = [("before", arm) for arm in arms] + [(arms[0], arm) for arm in arms[1:]]
    for x, y in pairs:
        ch, lo, hi = stats.paired_ci(
            [(_errs(e["W"][x]), _errs(e["W"][y]), e["W"][x]["ref"]) for e in eps],
            groups=[g.show_of(e["stem"]) for e in eps],
        )
        print(f"    {x} -> {y}: {ch:+.2f} points ({lo:+.2f} to {hi:+.2f})")
    print("  show by show (plan rule 3: no show clearly worse):")
    for x, y in pairs:
        better, worse, flagged = show_check(eps, x, y)
        print(
            f"    {x} -> {y}: {len(shows)} shows, better {better}, worse {worse}, clearly worse {len(flagged)}"
            + (f"  [{', '.join(sh[:24] for sh in flagged)}]" if flagged else "")
        )
    print("  scoreboard (docs/PLAN.md): words = word error; the rest = share right on aligned words")
    for k in keys:
        qc = sum((Counter(e["Q"].get(k) or {}) for e in eps), Counter())
        sm = q.summary(qc)
        print(
            f"    {k:22} words {100 * g.wer(pooled[k]):5.2f}%  names {q.fmt(sm['names'])}  "
            f"sentence ends F1 {q.fmt(sm['end_f1'])}  ? F1 {q.fmt(sm['q_f1'])}  commas F1 {q.fmt(sm['comma_f1'])}  "
            f"capitals {q.fmt(sm['caps'])}  (names {qc['names']})"
        )
    _show_metrics(eps, keys)
    print("  names vs the text before repair (net = fixed - broken - inserted):")
    for arm in arms:
        n = sum((Counter(e["N"].get(arm) or {}) for e in eps), Counter())
        net = n["fixed"] - n["broken"] - n["inserted"]
        print(
            f"    {arm:22} fixed {n['fixed']:5}  broken {n['broken']:4}  inserted {n['inserted']:4}  "
            f"missed {n['missed']:5}  right both times {n['unchanged_correct']:5}  net {net:+5}"
        )
    print("  what each arm changed (per card, vs the text before repair):")
    for arm in arms:
        c = sum((e["L"][arm] for e in eps), Counter())
        t = Counter()
        for e in eps:
            v = summaries[arm].get(e["stem"]) or {}
            t.update({k: v.get(k) or 0 for k in SUMMARY_KEYS})
        sent = t["targets"] - t["skipped_no_ref"]
        per = f"{c['net'] / sent:+.3f}" if sent else "-"
        print(
            f"    {arm:22} changed {c['changed']:5}  helped {c['helped']:5}  hurt {c['hurt']:4}  "
            f"broke a correct card {c['broke_correct']:4}  net errors removed {c['net']:+5}  "
            f"per attempt {per}  (targets {t['targets']}, sent {sent}, repaired {t['repaired']}, "
            f"left alone {t['unchanged']}, guard refused {t['rejected_guard']})"
        )
    for arm in arms:
        worst = sorted(eps, key=lambda e: -g.wer(e["W"][arm]))[:3]
        print(f"  worst for {arm}: " + "; ".join(f"{g.episode_label(e['stem'])} {100 * g.wer(e['W'][arm]):.1f}%" for e in worst))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    env = os.environ.get
    sp = sub.add_parser("subset")
    sp.add_argument("--candidates", required=True)
    sp.add_argument("--cache", required=True)
    sp.add_argument("--db", required=True)
    sp.add_argument("--out", required=True)
    sp.add_argument("--per-show", type=int, default=2)
    sp.add_argument("--no-ref", type=int, default=4)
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
            p.add_argument(
                "--no-subtitles",
                action="store_true",
                help="give repair no subtitle track at all (#479's no-subtitles row); score it beside a normal arm",
            )
            p.add_argument("--names-pass", help="dir of names-pass transcripts (<sha1(stem)[:16]>.json) to respell cards from")
            p.add_argument("--limit", type=int, default=0)
        else:
            p.add_argument("--arms", required=True, help="comma-separated arm names")
            p.add_argument("--scores", required=True, help="score.py output (for per-episode caption offsets)")
            p.add_argument(
                "--config", default="", help="config snapshot with glossaries/ (glossary names join the names measure)"
            )
            p.add_argument(
                "--allow-mixed",
                action="store_true",
                help="score despite mixed/missing lineage text versions, printing UNVERIFIED LINEAGE (exploration only)",
            )
    a = ap.parse_args(argv)
    return {"subset": cmd_subset, "run": cmd_run, "score": cmd_score}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
