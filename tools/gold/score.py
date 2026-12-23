#!/usr/bin/env python3
"""Ground-truth scorer for DubTitlerr: how close is each stage's text to the dub's own captions?

Gold = the episode's native dub-caption track (a transcript of the English dub, as classified
by the repo's own reftracks rules). Hypotheses, per episode:

    A raw      - ASR words (artifact `words`)
    B conf     - generate's cards before repair (artifact `conf`)
    C repaired - B with repair.csv's admitted changes applied
    D shipped  - dialogue events ("Dubtitles" style) of <stem>.eng.dubtitles.ass or its SRT fallback

Subcommands (see tools/gold/README.md for the whole workflow):
    candidates - list the library episodes whose video carries an English text subtitle track.
    extract    - one ffmpeg pass per episode pulls every English text track to a LOCAL cache.
                 The media is only read (ffprobe/ffmpeg input); nothing is written beside it.
    score      - counts only. Never prints or writes subtitle text, only numbers.
    report     - reprint the report from a saved score file.

The cache holds subtitle TEXT: keep it outside the repo, readable only by you (mode 700).

Caveat built into the design: in episodes where repair was given the dub captions as its
reference, the B->C improvement is leaky (an upper bound), not a fair estimate. The
end-to-end harness (tools/gold/e2e.py) measures repair with translation references only.
"""

import argparse
import csv
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import stats

classify = None
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TEXT_CODECS = {"ass": ".ass", "ssa": ".ass", "subrip": ".srt", "mov_text": ".srt"}
LANGS = {"eng", "en", "und", ""}
PAD = 1.0  # seconds of slack around gold cues when deciding coverage
SUSPECT_WER = 0.60  # conf-stage WER above this = gold track probably misaligned/mismatched


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def cache_dir(root, stem):
    return os.path.join(root, hashlib.sha1(stem.encode()).hexdigest()[:16])


# ------------------------------------------------------------------ extract
def probe(video):
    r = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "s",
            "-show_entries",
            "stream=index,codec_name:stream_tags=language,title",
            "-of",
            "json",
            video,
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=120,
    )
    return json.loads(r.stdout or "{}").get("streams", [])


def extract_one(item, root):
    stem, video = item["stem"], item["video"]
    d = cache_dir(root, stem)
    meta_path = os.path.join(d, "meta.json")
    if os.path.exists(meta_path):
        return "cached"
    os.makedirs(d, mode=0o700, exist_ok=True)
    want = []
    for st in probe(video):
        codec = st.get("codec_name") or ""
        lang = ((st.get("tags") or {}).get("language") or "").lower()
        if codec in TEXT_CODECS and lang in LANGS:
            want.append(
                {
                    "index": st["index"],
                    "codec": codec,
                    "title": (st.get("tags") or {}).get("title") or "",
                    "file": f"s{st['index']}{TEXT_CODECS[codec]}",
                }
            )
    if want:
        cmd = ["nice", "-n", "10", "ionice", "-c3", "ffmpeg", "-nostdin", "-y", "-v", "error", "-i", video]
        for w in want:
            cmd += ["-map", f"0:{w['index']}", "-c:s", "srt" if w["codec"] == "mov_text" else "copy", os.path.join(d, w["file"])]
        subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=1800)
    for w in want:
        p = os.path.join(d, w["file"])
        w["ok"] = os.path.exists(p) and os.path.getsize(p) > 0
    with open(meta_path, "w") as f:
        json.dump({"stem": stem, "video": video, "tracks": want}, f)
    return f"{sum(w['ok'] for w in want)}/{len(want)} tracks"


def map_path(path, maps):
    """Rewrite a stored (container) path with the first matching CONTAINER=HOST prefix."""
    for m in maps:
        src, dst = m.split("=", 1)
        if path == src or path.startswith(src.rstrip("/") + "/"):
            return dst.rstrip("/") + path[len(src.rstrip("/")) :]
    return path


def is_original(item):
    """Read native candidate booleans and the string flags written by older manifests."""
    return str(item.get("english_original")).lower() == "true"


def english_original(video):
    """Every audio track English: the pipeline's own predicate (media_select). Such episodes have no
    dub, are never published (#281), and are excluded from every result here."""
    sys.path.insert(0, REPO)
    from dubtitlerr.core import media_select

    try:
        streams = media_select.probe_audio_streams(video, timeout=120)
    except media_select.MediaProbeError:
        return False
    return bool(streams) and media_select.english_original(streams)


def cmd_candidates(a):
    """Episodes in the store whose video exists and carries an English text subtitle track."""
    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    stems = [r[0] for r in db.execute("SELECT DISTINCT stem FROM artifacts WHERE kind = 'conf' ORDER BY stem")]
    out, seen = [], Counter()
    for stem in stems:
        host = map_path(stem, a.media_map)
        video = next((host + ext for ext in (".mkv", ".mp4", ".m4v") if os.path.exists(host + ext)), None)
        if not video:
            seen["no video"] += 1
            continue
        try:
            streams = probe(video)
        except Exception:  # noqa: BLE001
            seen["probe failed"] += 1
            continue
        if any(
            (s.get("codec_name") or "") in TEXT_CODECS and ((s.get("tags") or {}).get("language") or "").lower() in LANGS
            for s in streams
        ):
            out.append({"stem": stem, "video": video, "english_original": english_original(video)})
            seen["english text track"] += 1
        else:
            seen["no english text track"] += 1
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    print(f"episodes in the store {len(stems)}: {dict(seen)}")
    return 0


def cmd_extract(a):
    items = _load_json(a.candidates)
    if a.limit:
        items = items[: a.limit]
    os.makedirs(a.cache, mode=0o700, exist_ok=True)
    done = Counter()
    with ThreadPoolExecutor(a.jobs) as ex:
        for i, res in enumerate(ex.map(lambda it: _safe(extract_one, it, a.cache), items), 1):
            done[res.split(" ")[0] if res.startswith("err") else ("cached" if res == "cached" else "extracted")] += 1
            if i % 10 == 0 or i == len(items):
                print(f"[{i}/{len(items)}] {dict(done)}", flush=True)
    return 0


def _safe(fn, item, root):
    try:
        return fn(item, root)
    except Exception as e:  # noqa: BLE001
        return f"err:{type(e).__name__}"


# ------------------------------------------------------------------ text normalisation
BRACKETS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\{[^}]*\}")
SPEAKER = re.compile(r"^\s*[A-Z][A-Z0-9 .'&\-]{0,30}:\s+")
DASHES = re.compile(r"[\-‐-―/…]|\.\.\.")
TOKEN = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")
FILLERS = frozenset("uh um hmm mm mmm mhm er erm".split())
CANON = {
    "ok": "okay",
    "alright": "all right",
    "mr": "mister",
    "mrs": "missus",
    "ms": "miss",
    "dr": "doctor",
    "gonna": "going to",
    "wanna": "want to",
    "gotta": "got to",
}


_ONES = (
    "zero one two three four five six seven eight nine ten "
    "eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen"
).split()
_TENS = "_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()
_ORD = {
    "one": "first",
    "two": "second",
    "three": "third",
    "five": "fifth",
    "eight": "eighth",
    "nine": "ninth",
    "twelve": "twelfth",
}
ORDINAL = re.compile(r"^(\d+)(st|nd|rd|th)$")


def _spell(n):
    """Integer as the words a dub would say ("2" and "two" score the same). Years read as years."""
    if n < 20:
        return _ONES[n]
    if n < 100:
        return _TENS[n // 10] + ("" if n % 10 == 0 else " " + _ONES[n % 10])
    if 1100 <= n <= 1999 or 2010 <= n <= 2099:  # 1990 -> nineteen ninety, 2024 -> twenty twenty four
        hi, lo = divmod(n, 100)
        return _spell(hi) + (" hundred" if lo == 0 else " oh " + _ONES[lo] if lo < 10 else " " + _spell(lo))
    if n < 1000:
        return _ONES[n // 100] + " hundred" + ("" if n % 100 == 0 else " " + _spell(n % 100))
    for size, name in ((10**9, "billion"), (10**6, "million"), (1000, "thousand")):
        if n >= size:
            return _spell(n // size) + " " + name + ("" if n % size == 0 else " " + _spell(n % size))
    return str(n)


def _number_words(t):
    m = ORDINAL.match(t)
    if m:
        w = _spell(int(m.group(1))).split()
        last = w[-1]
        w[-1] = _ORD.get(last, (last[:-1] + "ieth") if last.endswith("y") else last + "th")
        return " ".join(w)
    if t.isdigit() and len(t) <= 12:
        return _spell(int(t))
    return t


def norm_words(text):
    """Lowercase word list; SDH cues, speaker labels, fillers and punctuation removed."""
    out = []
    for line in (text or "").replace("\\N", "\n").replace("’", "'").split("\n"):
        line = SPEAKER.sub("", BRACKETS.sub(" ", line))
        line = re.sub(r"(?<=\d),(?=\d{3})", "", line).replace("%", " percent")
        line = DASHES.sub(" ", line).casefold()
        for t in TOKEN.findall(line):
            t = CANON.get(t, t)
            t = _number_words(t)
            for w in t.split():
                if w not in FILLERS:
                    out.append(w)
    return out


def timed_words(start, end, text, cov):
    """Words of one card whose estimated time (spread evenly over the card) is in coverage."""
    ws = norm_words(text)
    n = len(ws)
    return [w for i, w in enumerate(ws) if covered(cov, start + (end - start) * (i + 0.5) / max(n, 1))]


def is_song(text):
    return "♪" in (text or "") or "♫" in (text or "")


CAPS_TRACK = 0.3  # a track with more capital cues than this writes everything in capitals


def is_on_screen(text):
    """Two or more words, all in capitals: how dub captions write text shown in the picture."""
    lines = (text or "").replace("\\N", "\n").split("\n")
    letters = [c for line in lines for c in SPEAKER.sub("", BRACKETS.sub(" ", line)) if c.isalpha()]
    return len(letters) >= 4 and all(c.isupper() for c in letters) and len(norm_words(text)) >= 2


def spoken_events(events):
    """The caption cues the answer key may use: no song lyrics and no on-screen text.

    Captions also write out notes, signs and episode titles that nobody says. On 61 scored episodes
    capitals mark about 116 cues, and two transcriptions heard 1% of their words. The rule reads the
    caption track alone, never our output, so it cannot favour one run over another."""
    events = [e for e in events if not is_song(e.text)]
    flagged = [is_on_screen(e.text) for e in events]
    if sum(flagged) > CAPS_TRACK * len(events):
        return events
    return [e for e, f in zip(events, flagged, strict=True) if not f]


# ------------------------------------------------------------------ gold selection
def pick_gold(meta, cache, sample_text, rt, pysubs2):
    best = None
    for w in meta["tracks"]:
        if not w.get("ok"):
            continue
        title = w["title"]
        if rt.is_our_track(title):
            continue
        role, confirmed = rt.title_role(title)
        if role == rt.ROLE_SIGNS:
            continue
        try:
            subs = pysubs2.load(os.path.join(cache, w["file"]), encoding="utf-8")
        except Exception:  # noqa: BLE001, S112
            continue
        events = rt._dialogue_events(subs)
        ov = rt.overlap_score(events, sample_text)
        if ov is not None:
            if confirmed and role == rt.ROLE_DUB:
                role = rt.ROLE_DUB if ov >= rt.OVERLAP_KEEP_MIN else rt.ROLE_TRANSLATION
            else:
                role = rt.ROLE_DUB if ov >= rt.OVERLAP_MIN else rt.ROLE_TRANSLATION
        if role != rt.ROLE_DUB:
            continue
        if best is None or (ov or 0) > (best["overlap"] or 0):
            best = {
                "index": w["index"],
                "title_kind": "dub-title"
                if rt.DUB_TITLE.search(title)
                else ("caption-title" if rt.CAPTION_TITLE.search(title) else "untitled/other"),
                "overlap": ov,
                "events": events,
            }
    return best


# ------------------------------------------------------------------ alignment helpers
def merge_intervals(iv):
    iv = sorted(iv)
    out = []
    for s, e in iv:
        if out and s <= out[-1][1]:
            out[-1][1] = max(out[-1][1], e)
        else:
            out.append([s, e])
    return out


def covered(intervals, t):
    lo, hi = 0, len(intervals)
    while lo < hi:
        m = (lo + hi) // 2
        if intervals[m][1] < t:
            lo = m + 1
        else:
            hi = m
    return lo < len(intervals) and intervals[lo][0] <= t <= intervals[lo][1]


def wer_counts(Lev, hyp, ref):
    c = Counter()
    for op in Lev.editops(hyp, ref):
        c[op.tag] += 1
    # editops(hyp -> ref): 'insert' = word missing from hyp (deletion error), 'delete' = extra word
    return {"sub": c["replace"], "del": c["insert"], "ins": c["delete"], "ref": len(ref), "hyp": len(hyp)}


def gold_cursor(Lev, hyp, ref):
    """pos[k] = number of gold words consumed before hyp word k (len(hyp)+1 entries)."""
    pos = [0] * (len(hyp) + 1)
    for op in Lev.opcodes(hyp, ref):
        if op.tag in ("equal", "replace"):
            n1, n2 = op.src_end - op.src_start, op.dest_end - op.dest_start
            for k in range(n1):
                pos[op.src_start + k] = op.dest_start + min(k, n2)
        elif op.tag == "delete":  # extra hyp words
            for k in range(op.src_start, op.src_end):
                pos[k] = op.dest_start
        # 'insert': gold words with no hyp counterpart; attributed to the following hyp word
    pos[len(hyp)] = len(ref)
    # monotone fix-up for replace blocks of unequal length
    for k in range(1, len(pos)):
        pos[k] = max(pos[k], pos[k - 1])
    return pos


def _positions(cues, start_end_text):
    words, first, last = [], [], []
    for ci, cue in enumerate(cues):
        s, e, t = start_end_text(cue)
        ws = norm_words(t)
        for i, w in enumerate(ws):
            words.append(w)
            first.append((ci, s) if i == 0 else None)
            last.append((ci, e) if i == len(ws) - 1 else None)
    return words, first, last


def timing_offsets(Lev, d_ev, gold_ev):
    """Shipped-vs-gold onset/offset deltas (seconds) where cue boundaries coincide on a matched word.

    Only boundaries that both files put at the same word are compared: merges and splits are a
    segmentation choice, not a sync error. Returns the delta lists (numbers only).
    """
    dw, df, dl = _positions(d_ev, lambda c: c)
    gw, gf, gl = _positions(gold_ev, lambda e: (e.start, e.end, e.text))
    starts, ends = [], []
    for op in Lev.opcodes(dw, gw):
        if op.tag != "equal":
            continue
        for k in range(op.src_end - op.src_start):
            i, j = op.src_start + k, op.dest_start + k
            if df[i] and gf[j]:
                starts.append(round(df[i][1] - gf[j][1], 3))
            if dl[i] and gl[j]:
                ends.append(round(dl[i][1] - gl[j][1], 3))
    return {"start": starts, "end": ends}


# ------------------------------------------------------------------ score
def load_text(db, stem, kind):
    r = db.execute("SELECT payload FROM artifacts WHERE stem=? AND kind=?", (stem, kind)).fetchone()
    if not r:
        return None
    p = r[0]
    if isinstance(p, str):
        return p
    sys.path.insert(0, REPO)
    from dubtitlerr.core.artifact_store import decode_payload  # format-2 stores compress large payloads

    return decode_payload(p).decode("utf-8")


def caption_lane(db, stem):
    """True when the episode's cards were built from its dub captions by the removed caption lane
    (#360, removed in #479). Such an episode is scored against the very text it shipped, so its
    delivered stages are no measure of the transcript or of repair: the scorer leaves it out and
    counts it. The e2e
    harness measures transcript + repair on it from ``asr-conf`` (#382), see
    :func:`transcript_conf`."""
    return recorded_lane(db, stem) is True


def recorded_lane(db, stem):
    """True for a build from the dub captions, False for a transcript build, None for an unreadable
    or unrecognized source record. Since #479 removed the caption lane a build stores no source
    record, so a missing record means a transcript build."""
    text = load_text(db, stem, "text-source")
    if not text:
        return False
    try:
        doc = json.loads(text)
    except ValueError:
        return None
    source = doc.get("source") if isinstance(doc, dict) else None
    return source == "dub-captions" if source in ("dub-captions", "asr") else None


def transcript_conf(db, stem):
    """The transcript's own card list: ``conf``, or ``asr-conf`` on a caption-lane episode.

    None when a caption-lane episode has no ``asr-conf`` (built before #382): its ``conf`` is
    the captions, so there is nothing to measure."""
    kind = "asr-conf" if caption_lane(db, stem) else "conf"
    try:
        return json.loads(load_text(db, stem, kind) or "null")
    except ValueError:
        return None


def _artifact_doc(db, stem, kind):
    try:
        doc = json.loads(load_text(db, stem, kind) or "{}")
    except ValueError:
        return {}
    return doc if isinstance(doc, dict) else {}


def _version_of(doc, *keys):
    for k in keys:
        v = doc.get(k)
        if isinstance(v, bool):
            return None
        if isinstance(v, int):
            return v
    return None


def stage_lineage(db, stem):
    """Text-version lineage of one episode's delivered column: the version its cards were
    BUILT at (the ``text-build`` marker) against the version its ``done`` stamp records for
    the DELIVERED file. The shipped column is only one lineage when the two agree: a delivery
    that republishes older cards, or a stamp that cannot say, makes any pooled figure measure
    version drift instead of what the pipeline did (#321, #277). Internal JSON rows only; no
    subtitle text is read here."""
    build = _version_of(_artifact_doc(db, stem, "text-build"), "text_version")
    delivered = _version_of(_artifact_doc(db, stem, "done"), "text_version", "version")
    return {"text_build": build, "delivered": delivered, "verified": build is not None and build == delivered}


def repair_problem(db, stem):
    """Detect incompatible cached repairs. Timestamp order alone cannot prove shared provenance."""
    times = dict(
        db.execute(
            "SELECT kind, updated_at FROM artifacts WHERE stem=? AND kind IN ('conf','repair.csv','repair-summary')",
            (stem,),
        )
    )
    if len(times) != 3 or any(t is None for t in times.values()):
        return "incomplete"
    if min(times["repair.csv"], times["repair-summary"]) < times["conf"]:
        return "stale"
    raw = load_text(db, stem, "stages")
    if raw is not None:
        try:
            record = json.loads(raw).get("repair", {})
            outcome = record.get("outcome")
        except (AttributeError, ValueError):
            return "malformed"
        if outcome == "backend-unreachable":
            return "backend-unreachable"
        if outcome != "ok":
            return "unconfirmed"
    return None


def deliverable(lin, allow_mixed=False):
    """Whether one episode may carry the shipped (D) column: only a same-version lineage pair,
    unless the operator passed --allow-mixed (exploration only; the report labels those)."""
    return bool(lin.get("verified")) or allow_mixed


DELIVERY_SUFFIXES = (".eng.dubtitles.ass", ".eng.dubtitles.srt", ".dub.en.ass")


def delivered_dialogue(subs, ext):
    """Exclude comments and ASS styles that carry signs or songs."""
    return [
        (e.start / 1000, e.end / 1000, e.plaintext)
        for e in subs.events
        if not e.is_comment and (ext == ".srt" or e.style == "Dubtitles")
    ]


def shipped_events(video, pysubs2):
    """Our delivered dubtitle: `.eng.dubtitles.*` since the #302 rename. A `.dub.en.*` file is
    sourced now (someone else's), so only a `.dub.en.ass` carrying our Dubtitles style is read as
    ours (an episode the rename has not reached yet)."""
    stem = video.rsplit(".", 1)[0]
    for suffix in DELIVERY_SUFFIXES:
        p = stem + suffix
        if os.path.exists(p):
            ext = os.path.splitext(p)[1]
            evs = delivered_dialogue(pysubs2.load(p, encoding="utf-8"), ext)
            if not evs and p.endswith(".dub.en.ass"):
                continue  # a sourced file (no Dubtitles style) is not ours: no shipped column, not 100% deleted
            return ext, evs
    return None, None


def glossary_names(config, show):
    """The names in use in this snapshot: the approved wiki-built glossary when there is one, like the pipeline.
    Read each time: a later run may replace the glossary in the same directory."""
    if not config:
        return []
    from dubtitlerr.glossary import glossary

    try:
        return list(glossary.read(os.path.join(config, "glossaries", show + ".json")).get("names") or [])
    except (OSError, ValueError):
        return []


def _gloss_for(a, glossary, gloss_cache, show):
    if show not in gloss_cache:
        gp = os.path.join(a.config, "glossaries", show + ".json")
        try:
            gloss_cache[show] = glossary.load(gp) if os.path.exists(gp) else glossary.load_dict({})
        except Exception:  # noqa: BLE001
            gloss_cache[show] = glossary.load_dict({})
    return gloss_cache[show]


def _q():
    """tools/gold/quality, imported lazily: it imports this module."""
    try:
        from . import quality
    except ImportError:
        import quality
    return quality


def _matched(Lev, hyp, ref):
    """Words of ``hyp`` that align exactly to ``ref``."""
    return sum(op.src_end - op.src_start for op in Lev.opcodes(hyp, ref) if op.tag == "equal")


def caption_offset(raw_words, gold_ev, Lev):
    # Some caption tracks are offset from the audio (Death Note: ~6 s). Estimate the offset from
    # raw ASR word onsets at cue starts both sides agree on, and shift the captions onto the audio.
    aw, at = [], []
    for w in raw_words:
        for x in norm_words(w.get("text", "")):
            aw.append(x)
            at.append(w.get("start"))
    gw, gf, _ = _positions(gold_ev, lambda e: (e.start, e.end, e.text))
    offs = sorted(
        at[op.src_start + k] - gf[op.dest_start + k][1]
        for op in Lev.opcodes(aw, gw)
        if op.tag == "equal"
        for k in range(op.src_end - op.src_start)
        if gf[op.dest_start + k] and at[op.src_start + k] is not None
    )
    offset = offs[len(offs) // 2] if len(offs) >= 20 else 0.0
    return offset if abs(offset) > 0.5 else 0.0


def score_episode(item, a, db, rt, pysubs2, Lev, glossary, repair_targets, gloss_cache):
    stem, video = item["stem"], item["video"]
    lin = stage_lineage(db, stem)
    d = cache_dir(a.cache, stem)
    mp = os.path.join(d, "meta.json")
    if not os.path.exists(mp):
        return {"stem": stem, "status": "not-extracted", "lineage": lin}
    if caption_lane(db, stem):
        # Built by the caption lane, removed in #479: its delivered text is the answer key itself.
        # Left out and counted until the #450 re-run rebuilds it from the transcript.
        return {"stem": stem, "status": "built-from-captions", "lineage": lin, "english_original": is_original(item)}
    meta = _load_json(mp)
    words_doc = json.loads(load_text(db, stem, "words") or "null")
    conf = json.loads(load_text(db, stem, "conf") or "null")
    summ = json.loads(load_text(db, stem, "repair-summary") or "{}")
    if not words_doc or not conf:
        return {"stem": stem, "status": "no-asr-artifacts", "lineage": lin}
    raw_words = words_doc.get("words") or []
    sample_text = " ".join(w.get("text", "") for w in raw_words)
    gold = pick_gold(meta, d, sample_text, rt, pysubs2)
    if not gold:
        return {"stem": stem, "status": "no-dub-track", "lineage": lin}
    gold_ev = spoken_events(gold["events"])
    offset = caption_offset(raw_words, gold_ev, Lev)
    if offset:
        gold_ev = [rt.Event(e.start + offset, e.end + offset, e.text) for e in gold_ev]
    cov = merge_intervals([(e.start - PAD, e.end + PAD) for e in gold_ev])
    ref = [w for e in gold_ev for w in norm_words(e.text)]
    ref_rich = [x for e in gold_ev for x in _q().rich_words(e.text)]

    # A raw: word-level timing
    A_units = [((w["start"] + w["end"]) / 2, w.get("text", "")) for w in raw_words]
    A = [w for t, txt in A_units if covered(cov, t) for w in norm_words(txt)]

    # A refused retry deliberately leaves the previous repair log in place.
    # Retain offsets for fresh harness runs even when cached comparisons are unsafe.
    problem = repair_problem(db, stem)
    if problem:
        lin["repair_problem"] = problem
        if not a.allow_mixed:
            b_rich = [x for c in conf for x in _q().timed_rich(c["start"], c["end"], c.get("text", ""), cov)]
            listed = _gloss_for(a, glossary, gloss_cache, show_of(stem)).get("names") or []
            names_b = _q().caption_names(ref_rich, listed)
            b_rich = _q().respell(b_rich, _q().same_names(ref_rich, listed))
            return {
                "Q": {"B": _q().quality_counts(Lev, b_rich, ref_rich, names_b)},
                "stem": stem,
                "status": "unverified repair: " + problem,
                "english_original": is_original(item),
                "lineage": lin,
                "gold_index": gold["index"],
                "gold_offset_s": offset,
                "A": wer_counts(Lev, A, ref),
                "B": wer_counts(Lev, [w for c in conf for w in timed_words(c["start"], c["end"], c["text"], cov)], ref),
                "C": None,
                "D": None,
            }

    # B/C: conf rows, plus repair.csv applied in order
    rep_rows = list(csv.DictReader(io.StringIO(load_text(db, stem, "repair.csv") or "")))
    texts_c = [c.get("text", "") for c in conf]
    unmatched = applied = 0
    rep_ref = {}
    ptr = 0
    for r in rep_rows:
        o, n = r.get("orig", ""), r.get("repaired", "")
        if n == o or not n:
            continue
        j = next((k for k in range(ptr, len(conf)) if conf[k].get("text", "") == o), None)
        if j is None:
            j = next((k for k in range(len(conf)) if conf[k].get("text", "") == o and texts_c[k] == o), None)
        if j is None:
            unmatched += 1
            continue
        texts_c[j] = n
        rep_ref[j] = r.get("ref", "")
        applied += 1
        ptr = j + 1

    B_rows, C_rows = [], []
    B_rich, C_rich = [], []
    for k, c in enumerate(conf):
        bw = timed_words(c["start"], c["end"], c.get("text", ""), cov)
        if bw:
            B_rows.append((k, bw))
            C_rows.append((k, timed_words(c["start"], c["end"], texts_c[k], cov)))
            B_rich += _q().timed_rich(c["start"], c["end"], c.get("text", ""), cov)
            C_rich += _q().timed_rich(c["start"], c["end"], texts_c[k], cov)
    B = [w for _, ws in B_rows for w in ws]
    C = [w for _, ws in C_rows for w in ws]

    # D shipped. Its cue timing is reshaped by presentation (merges, lead-in), so coverage is
    # inherited from the repaired cards by word alignment rather than read off D's own times.
    ext, d_ev = shipped_events(video, pysubs2)
    D = None
    if d_ev is not None:
        c_all, c_flag = [], []
        for k, c in enumerate(conf):
            ws = norm_words(texts_c[k])
            n = max(len(ws), 1)
            for i, w in enumerate(ws):
                c_all.append(w)
                c_flag.append(covered(cov, c["start"] + (c["end"] - c["start"]) * (i + 0.5) / n))
        d_all = [w for _s, _e, txt in d_ev for w in norm_words(txt)]
        d_flag = [None] * len(d_all)
        for op in Lev.opcodes(d_all, c_all):
            for k in range(op.src_start, op.src_end):
                j = min(op.dest_start + (k - op.src_start), op.dest_end - 1) if op.dest_end > op.dest_start else None
                d_flag[k] = c_flag[j] if j is not None else None
        last = False
        for k in range(len(d_flag)):  # extra shipped words take their neighbour's flag
            if d_flag[k] is None:
                d_flag[k] = last
            last = d_flag[k]
        D = [w for w, f in zip(d_all, d_flag) if f]
        d_rich_all = [x for _s, _e, txt in d_ev for x in _q().rich_words(txt)]
        D_rich = [x for x, f in zip(d_rich_all, d_flag) if f] if len(d_rich_all) == len(d_flag) else None
        res_timing = timing_offsets(Lev, d_ev, gold_ev)
    else:
        D_rich = None
        res_timing = None

    res = {
        "stem": stem,
        "status": "ok",
        "model": str(summ.get("model") or "unknown"),
        "anchor_mode": summ.get("anchor_mode"),
        "gold_index": gold["index"],
        "english_original": is_original(item),
        "gold_title_kind": gold["title_kind"],
        "gold_overlap": gold["overlap"],
        "gold_words": len(ref),
        "gold_cues": len(gold_ev),
        "gold_offset_s": offset,
        "asr_words_total": len(raw_words),
        "asr_words_in_coverage": len(A),
        "repair_rows": len(rep_rows),
        "repair_applied": applied,
        "repair_unmatched": unmatched,
        "shipped_ext": ext,
        "A": wer_counts(Lev, A, ref),
        "B": wer_counts(Lev, B, ref),
        "C": wer_counts(Lev, C, ref),
        "D": wer_counts(Lev, D, ref) if D is not None and deliverable(lin, a.allow_mixed) else None,
        "lineage": lin,
        "timing": res_timing,
    }

    # line level on B: which conf rows are wrong, were they targets, what did repair do
    show = show_of(stem)
    gloss = _gloss_for(a, glossary, gloss_cache, show)
    pos = gold_cursor(Lev, B, ref)
    lc = Counter()
    feats = []
    reps = []
    damaged = 0
    k0 = 0
    for (k, bw), (_, cw) in zip(B_rows, C_rows):
        span = ref[pos[k0] : pos[k0 + len(bw)]]
        k0 += len(bw)
        eb = Lev.distance(bw, span)
        tgt = repair_targets.is_target(conf[k], gloss)
        lc["rows"] += 1
        wp = conf[k].get("word_probs") or []
        feats.append(
            [
                round(float(conf[k].get("avg_logprob", 0.0)), 4),
                round(min(wp), 4) if wp else None,
                round(float(conf[k].get("no_speech_prob", 0.0)), 6),
                len(bw),
                int(tgt),
                eb,
                int(glossary.name_suspect(conf[k].get("text", ""), gloss)),
                round(float(conf[k]["end"] - conf[k]["start"]), 2),
            ]
        )
        lc["rows_target"] += tgt
        lc["word_err"] += eb
        if eb:
            lc["rows_wrong"] += 1
            lc["rows_wrong_target"] += tgt
            lc["word_err_in_targets"] += eb if tgt else 0
        else:
            lc["rows_right_target"] += tgt
        if cw != bw:
            damaged += _matched(Lev, bw, span) - min(_matched(Lev, bw, span), _matched(Lev, cw, span))
            ec = Lev.distance(cw, span)
            lc["repaired"] += 1
            lc["rep_helped"] += ec < eb
            lc["rep_hurt"] += ec > eb
            lc["rep_same"] += ec == eb
            lc["rep_fixed_fully"] += ec == 0 and eb > 0
            lc["rep_broke_correct"] += eb == 0 and ec > 0
            lc["rep_words_gained"] += eb - ec
            kind = classify(conf[k].get("text", ""), texts_c[k], rep_ref.get(k, "")) if classify else "?"
            had = set(norm_words(conf[k].get("text", "")))
            added = [w for w in norm_words(texts_c[k]) if w not in had]
            in_ref = set(norm_words(rep_ref.get(k, "")))
            reps.append(
                [
                    kind,
                    eb,
                    ec,
                    len(bw),
                    round(float(conf[k].get("avg_logprob", 0.0)), 3),
                    int(glossary.name_suspect(conf[k].get("text", ""), gloss)),
                    len(added),
                    sum(w in in_ref for w in added),
                    int(bool(rep_ref.get(k))),
                    sum(1 for w in set(norm_words(conf[k].get("text", ""))) - set(norm_words(texts_c[k])) if w in in_ref),
                    len(set(norm_words(conf[k].get("text", ""))) - set(norm_words(texts_c[k]))),
                ]
            )
        elif tgt and eb:
            lc["target_wrong_left"] += 1
    names = {w for n in gloss.get("names") or [] for w in norm_words(str(n))}
    # Scoreboard measures 2 and 3 (docs/PLAN.md): names drawn from the captions as well as the
    # glossary, so a name the glossary lacks is still scored; punctuation and capitals on
    # aligned words.
    all_names = _q().caption_names(ref_rich, gloss.get("names") or [])
    same = _q().same_names(ref_rich, gloss.get("names") or [])
    for stage, hyp_rich in (("B", B_rich), ("C", C_rich), ("D", D_rich)):
        if hyp_rich is None or res[stage] is None:
            continue
        res.setdefault("Q", {})[stage] = _q().quality_counts(Lev, _q().respell(hyp_rich, same), ref_rich, all_names)
    if d_ev is not None and res["D"] is not None:
        res["presentation"] = _q().presentation_counts(d_ev)
    for stage, hyp in (("B", B), ("C", C), ("D", D)):
        if hyp is None or res[stage] is None:  # D withheld: unverified lineage is not named either
            continue
        hit = set()
        for op in Lev.opcodes(hyp, ref):
            if op.tag == "equal":
                hit.update(range(op.dest_start, op.dest_end))
        res[stage]["names"] = sum(1 for i, w in enumerate(ref) if w in names)
        res[stage]["name_err"] = sum(1 for i, w in enumerate(ref) if w in names and i not in hit)
    lc["words_damaged"] = damaged
    res["lines"] = dict(lc)
    res["repairs"] = reps  # [kind, errors_before, errors_after, n_words, avg_logprob, name_suspect]
    res["row_features"] = feats  # [avg_logprob, min_word_prob, nsp, n_words, is_target, errors, name_suspect, dur]
    return res


def cmd_score(a):
    sys.path.insert(0, a.repo or REPO)
    os.environ.setdefault("GLOSSARY_DIR", os.path.join(a.config, "glossaries"))
    import pysubs2
    from rapidfuzz.distance import Levenshtein as Lev

    from dubtitlerr.core import reftracks as rt
    from dubtitlerr.glossary import glossary
    from dubtitlerr.pipeline import repair_targets

    global classify
    try:
        from tools.repair_standings import classify
    except Exception:  # noqa: BLE001
        classify = None

    db = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    items = _load_json(a.candidates)
    if a.limit:
        items = items[: a.limit]
    gloss_cache = {}
    out = []
    for i, it in enumerate(items, 1):
        try:
            out.append(score_episode(it, a, db, rt, pysubs2, Lev, glossary, repair_targets, gloss_cache))
        except Exception as e:  # noqa: BLE001  (type only: a message could carry text)
            out.append({"stem": it["stem"], "status": f"error:{type(e).__name__}"})
        if i % 25 == 0:
            print(f"scored {i}/{len(items)}", file=sys.stderr, flush=True)
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    report(out)
    return 0


# ------------------------------------------------------------------ report
def wer(c):
    return (c["sub"] + c["del"] + c["ins"]) / c["ref"] if c and c["ref"] else float("nan")


SEASON = re.compile(r"^(season\s*\d+|specials?|s\d{1,2})$", re.I)


def show_of(stem):
    """The show's directory name: the parent of the season folder, else the episode's parent."""
    parts = [p for p in stem.split("/") if p]
    for i in range(len(parts) - 1, 0, -1):
        if SEASON.match(parts[i]):
            return parts[i - 1]
    return parts[-2] if len(parts) > 1 else stem


def report(rows):
    st = Counter(r["status"] for r in rows)
    print("episodes:", dict(st))
    forced = sum(1 for r in rows if r.get("C") and (r.get("lineage") or {}).get("repair_problem"))
    if forced:
        print(f"UNVERIFIED LINEAGE: {forced} cached repair scores included for exploration only")
    ok = [r for r in rows if r["status"] == "ok"]
    suspect = [r for r in ok if wer(r["B"]) > SUSPECT_WER]
    good = [r for r in ok if wer(r["B"]) <= SUSPECT_WER]
    eo = [r for r in good if is_original(r)]
    if eo:
        print(f"English-original episodes scored apart (own row at the end): {len(eo)}")
        good = [r for r in good if not is_original(r)]
    print(
        f"gold suspect (conf WER > {SUSPECT_WER:.0%}, excluded below): {len(suspect)}"
        + (f"  [{', '.join(sorted(Counter(show_of(r['stem'])[:24] for r in suspect)))}]" if suspect else "")
    )
    print("gold track titles:", dict(Counter(r["gold_title_kind"] for r in good)))
    sh = [r for r in good if r.get("gold_offset_s")]
    print(
        f"caption tracks shifted onto the audio (offset > 0.5 s): {len(sh)}"
        + (f"  [{', '.join(sorted({show_of(r['stem'])[:20] for r in sh}))}]" if sh else "")
    )

    def agg(group, stage):
        c = Counter()
        for r in group:
            if r.get(stage):
                c.update(r[stage])
        return c

    def stage_line(label, group):
        parts = []
        for s in "ABC":
            c = agg(group, s)
            parts.append(f"{wer(c) * 100:5.1f}%" if c["ref"] else "    -")
        n = sum(r["gold_words"] for r in group)
        print(f"{label[:34]:34} {len(group):4} {n:8}  " + "  ".join(parts))

    print("\n== word error rate by stage (A raw ASR, B before repair, C after repair, D shipped separately below)")
    print(f"{'':34} {'eps':>4} {'goldwds':>8}  {'A raw':>6} {'B conf':>6} {'C rep':>6}")
    stage_line("ALL", good)
    for m in sorted({r["model"] for r in good}):
        stage_line("model " + m, [r for r in good if r["model"] == m])
    print()
    for sh in sorted({show_of(r["stem"]) for r in good}):
        stage_line(sh, [r for r in good if show_of(r["stem"]) == sh])

    # The delivered column is one lineage per text version only. Where the card build and the
    # delivery stamp disagree (or cannot say), the column is withheld and counted here -- the
    # shipped figure must never pool one version's file against another version's cards (#321).
    unver = [r for r in good if not (r.get("lineage") or {}).get("verified")]
    print("\n== delivered (D) column by text version (card build vs delivery stamp; never pooled across versions)")
    label = "includes exploratory scores" if any(r.get("D") for r in unver) else "shipped column withheld"
    print(f"unverified lineage: {len(unver)} of {len(good)} episodes ({label})")
    for (v, verified), rs in _delivery_groups(good).items():
        c = agg(rs, "D")
        n_have = sum(1 for r in rs if r.get("D"))
        forced = n_have if not verified else 0
        rate = f"{wer(c) * 100:5.2f}%" if c["ref"] else "    -"
        note = "" if n_have == len(rs) else f"  ({len(rs) - n_have} with no shipped column)"
        if forced:
            note += f"  UNVERIFIED LINEAGE: {forced} shipped by --allow-mixed"
        print(f"  delivered text version {v if v is not None else 'unknown'}: {len(rs):4} eps  D {rate}{note}")

    c = agg(good, "B")
    print(
        f"\n== error mix before repair (B): substitutions {c['sub']}  missing words {c['del']}  "
        f"extra words {c['ins']}  of {c['ref']} gold words"
    )

    L = Counter()
    for r in good:
        L.update(r.get("lines") or {})
    rw = L["rows_wrong"]
    print("\n== cards (conf rows in gold coverage)")
    print(f"cards {L['rows']}  wrong vs gold {rw} ({100 * rw / max(L['rows'], 1):.1f}%)  word errors {L['word_err']}")
    print(f"repair targets {L['rows_target']}: wrong {L['rows_wrong_target']}, already right {L['rows_right_target']}")
    print(
        f"target recall: {100 * L['rows_wrong_target'] / max(rw, 1):.1f}% of wrong cards are targets; "
        f"{100 * L['word_err_in_targets'] / max(L['word_err'], 1):.1f}% of word errors sit in targets"
    )
    print(f"wrong targets repair left as-is: {L['target_wrong_left']}")
    print("\n== repair effect (LEAKY: these episodes gave repair the dub captions as reference)")
    rp = L["repaired"]
    print(f"changed cards {rp}: helped {L['rep_helped']}  hurt {L['rep_hurt']}  no change in errors {L['rep_same']}")
    print(
        f"fully fixed {L['rep_fixed_fully']}  broke a correct card {L['rep_broke_correct']}  "
        f"net word errors removed {L['rep_words_gained']}"
    )
    un = sum(r.get("repair_unmatched", 0) for r in good)
    ap = sum(r.get("repair_applied", 0) for r in good)
    print(f"(repair.csv changes mapped onto cards: {ap}, unmatched {un})")
    _delivery_reports("all shows", good)
    # Before repair (B) is valid on every episode, including those whose cached repair is
    # refused for lineage; repair (C) and delivered (D) only where lineage is verified.
    before = [r for r in rows if r.get("B") and r["B"].get("ref") and wer(r["B"]) <= SUSPECT_WER]
    usable = [r for r in before if "english_original" in r and not is_original(r)]
    eo_b = [r for r in before if is_original(r)]
    unknown = len(before) - len(usable) - len(eo_b)
    if unknown:
        print(f"before repair: excluded {unknown} legacy rows with unknown original audio")
    scoreboard_report("all shows", good, usable)
    if eo_b:
        scoreboard_report("English originals (own row, never in the headline)", eo, eo_b)


def scoreboard_report(title, rows, b_rows=None):
    """The four numbers of docs/PLAN.md section 1, per stage and per show. Counts only.

    ``rows`` have verified repair lineage; ``b_rows`` (default ``rows``) is every episode whose
    before-repair text can be scored."""
    b_rows = rows if b_rows is None else b_rows
    q = _q()

    def pooled(group, stage):
        w, qc = Counter(), Counter()
        for r in group:
            if r.get(stage):
                w.update({k: r[stage].get(k, 0) for k in ("sub", "del", "ins", "ref", "hyp")})
                qc.update((r.get("Q") or {}).get(stage) or {})
        return w, qc

    def line(label, group, stage):
        w, qc = pooled(group, stage)
        if not w["ref"]:
            return
        sm = q.summary(qc)
        print(
            f"  {label[:30]:30} {stage}  words {100 * wer(w):5.2f}%  names {q.fmt(sm['names'])}  "
            f"sentence ends F1 {q.fmt(sm['end_f1'])}  ? F1 {q.fmt(sm['q_f1'])}  commas F1 {q.fmt(sm['comma_f1'])}  "
            f"capitals {q.fmt(sm['caps'])}  (names {qc['names']}, aligned words {qc['aligned']})"
        )

    print(
        f"\n== SCOREBOARD, {title}: before repair on {len(b_rows)} episodes, after repair on {len(rows)} "
        "with verified lineage (words = word error; the rest = share right)"
    )
    line(f"ALL before repair ({len(b_rows)})", b_rows, "B")
    line(f"ALL same episodes ({len(rows)})", rows, "B")
    line(f"ALL after repair ({len(rows)})", rows, "C")
    verified = [r for r in rows if (r.get("lineage") or {}).get("verified")]
    line(f"ALL delivered, verified lineage ({len(verified)})", verified, "D")
    pc = Counter()
    for r in verified:
        pc.update(r.get("presentation") or {})
    if pc["cards"]:
        print(
            f"  presentation (delivered, verified lineage): cards meeting every rule {100 * pc['cards_ok'] / pc['cards']:5.1f}%  "
            f"over {q.MAX_LINE} chars {pc['over_line']}  over {q.MAX_LINES} lines {pc['over_lines']}  "
            f"too short {pc['too_short']}  too long {pc['too_long']}  gap faults {pc['gap_fault']} of {pc['gaps']}  "
            f"(cards {pc['cards']})"
        )
    for sh in sorted({show_of(r["stem"]) for r in b_rows}):
        line(sh, [r for r in b_rows if show_of(r["stem"]) == sh], "B")


def _delivery_groups(rows):
    """Separate versions and keep exploratory rows out of verified comparisons."""
    groups = {}
    for row in rows:
        lin = row.get("lineage") or {}
        version = _version_of(lin, "delivered")
        key = (version, bool(lin.get("verified") and version is not None))
        groups.setdefault(key, []).append(row)
    return groups


def _delivery_reports(title, rows):
    """Both sides of each comparison must cover the same episodes."""
    for (version, verified), group in _delivery_groups(r for r in rows if _shipped(r)).items():
        label = f"{title}, delivered text version {version if version is not None else 'unknown'}"
        if not verified:
            label += " (UNVERIFIED LINEAGE)"
        per_show_report(label, group)
        _delivery_stats(group)


def _delivery_stats(good):
    ws = sorted(wer(r["D"]) for r in good)
    if ws:
        q = lambda p: ws[int(p * (len(ws) - 1))] * 100  # noqa: E731
        print(
            f"\n== shipped word error per episode: best {q(0):.1f}%  p25 {q(0.25):.1f}%  median {q(0.5):.1f}%  "
            f"p75 {q(0.75):.1f}%  worst {q(1):.1f}%"
        )
        print(
            "   episodes under 2%: "
            + str(sum(w < 0.02 for w in ws))
            + "   under 5%: "
            + str(sum(w < 0.05 for w in ws))
            + "   10%+: "
            + str(sum(w >= 0.10 for w in ws))
            + f"   of {len(ws)}"
        )

    def tstats(vals):
        if not vals:
            return "-"
        v = sorted(vals)
        a = sorted(abs(x) for x in v)
        n = len(v)
        return (
            f"n {n:6}  median {v[n // 2]:+.2f}s  |d|<=0.25s {100 * sum(x <= 0.25 for x in a) / n:5.1f}%  "
            f"<=0.5s {100 * sum(x <= 0.5 for x in a) / n:5.1f}%  >1s {100 * sum(x > 1 for x in a) / n:5.1f}%"
        )

    print("\n== timing: shipped cue boundary minus dub-caption boundary, where both break at the same word")
    allS = [x for r in good if r.get("timing") for x in r["timing"]["start"]]
    allE = [x for r in good if r.get("timing") for x in r["timing"]["end"]]
    print("  starts " + tstats(allS))
    print("  ends   " + tstats(allE))
    for sh in sorted({show_of(r["stem"]) for r in good}):
        v = [x for r in good if show_of(r["stem"]) == sh and r.get("timing") for x in r["timing"]["start"]]
        print(f"  {sh[:30]:30} starts " + tstats(v))


def _shipped(r):
    """A repaired card is not evidence of delivery."""
    return r.get("D")


def episode_label(stem):
    """Show plus the SxxEyy code when the name carries one; never the episode title."""
    m = re.search(r"S\d{1,2}E\d{1,3}", stem, re.I)
    return f"{show_of(stem)[:28]} {m.group(0).upper() if m else '(no code)'}"


def per_show_report(title, group):
    """Per-show before/after, pooled and equal-weighted, by reference condition, worst episodes, CIs."""
    if not group:
        return
    print(f"\n==== {title}: {len(group)} episodes")

    def tot(rs, stage):
        c = Counter()
        for r in rs:
            st = _shipped(r) if stage == "D" else r.get(stage)
            if st:
                c.update(st)
        return c

    shows = sorted({show_of(r["stem"]) for r in group})
    print(
        f"{'show':30} {'eps':>3} {'words':>7} | before repair: {'err':>6} {'sub':>5} {'del':>5} {'ins':>5} {'nameErr':>7} | "
        f"shipped: {'err':>6} {'sub':>5} {'del':>5} {'ins':>5} {'nameErr':>7} | {'damaged':>7}"
    )
    rates = {"B": [], "C": [], "D": []}
    for sh in shows:
        rs = [r for r in group if show_of(r["stem"]) == sh]
        b, d = tot(rs, "B"), tot(rs, "D")
        dmg = sum((r.get("lines") or {}).get("words_damaged", 0) for r in rs)
        for k in rates:
            rates[k].append(wer(tot(rs, k)))
        print(
            f"{sh[:30]:30} {len(rs):3} {b['ref']:7} | {'':15}{100 * wer(b):5.2f}% {b['sub']:5} {b['del']:5} {b['ins']:5} "
            f"{b['name_err']:7} | {'':9}{100 * wer(d):5.2f}% {d['sub']:5} {d['del']:5} {d['ins']:5} {d['name_err']:7} | {dmg:7}"
        )
    print(
        "pooled (every word counts once):        " + "  ".join(f"{k} {100 * wer(tot(group, k)):5.2f}%" for k in ("B", "C", "D"))
    )
    print(
        "equal-weighted (every show counts once): "
        + "  ".join(f"{k} {100 * stats.equal_weighted(rates[k]):5.2f}%" for k in ("B", "C", "D"))
    )
    for k, lab in (("C", "after repair"), ("D", "shipped")):
        pairs, shows_of_pairs = [], []
        for r in group:
            st = _shipped(r) if k == "D" else r.get(k)
            if st and r["B"]["ref"]:
                shows_of_pairs.append(show_of(r["stem"]))
                pairs.append((r["B"]["sub"] + r["B"]["del"] + r["B"]["ins"], st["sub"] + st["del"] + st["ins"], r["B"]["ref"]))
        ch, lo, hi = stats.paired_ci(pairs, groups=shows_of_pairs)
        print(f"change before repair -> {lab}: {ch:+.2f} points (95% CI {lo:+.2f} to {hi:+.2f}, shows resampled)")
    conds = Counter(r.get("anchor_mode") or "unknown" for r in group)
    print("by reference condition (repair's anchor mode; live repair saw the dub captions, so these are leaky):")
    for cnd in sorted(conds):
        rs = [r for r in group if (r.get("anchor_mode") or "unknown") == cnd]
        print(
            f"  {cnd:14} {len(rs):4} eps  before {100 * wer(tot(rs, 'B')):5.2f}%  after repair {100 * wer(tot(rs, 'C')):5.2f}%  "
            f"shipped {100 * wer(tot(rs, 'D')):5.2f}%"
        )
    worst = sorted(group, key=lambda r: -wer(_shipped(r)))[:5]
    print("worst episodes (shipped): " + "; ".join(f"{episode_label(r['stem'])} {100 * wer(_shipped(r)):.1f}%" for r in worst))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidates")
    c.add_argument("--db", required=True, help="a LOCAL copy of artifacts.db (with its -wal and -shm)")
    c.add_argument(
        "--media-map",
        action="append",
        default=[],
        metavar="CONTAINER=HOST",
        help="rewrite the store's media paths to where this machine reads them (repeatable)",
    )
    c.add_argument("--out", required=True)
    e = sub.add_parser("extract")
    e.add_argument("--candidates", required=True)
    e.add_argument("--cache", required=True)
    e.add_argument("--jobs", type=int, default=2)
    e.add_argument("--limit", type=int, default=0)
    s = sub.add_parser("score")
    for k in ("--candidates", "--cache", "--db", "--config", "--out"):
        s.add_argument(k, required=True)
    s.add_argument("--repo", default=None, help="a DubTitlerr checkout (default: the one holding this tool)")
    s.add_argument("--limit", type=int, default=0)
    s.add_argument(
        "--allow-mixed",
        action="store_true",
        help="deliver the shipped (D) column even when the lineage text versions differ or are missing (exploration only)",
    )
    r = sub.add_parser("report")
    r.add_argument("--out", required=True)
    a = ap.parse_args(argv)
    if a.cmd == "candidates":
        return cmd_candidates(a)
    if a.cmd == "extract":
        return cmd_extract(a)
    if a.cmd == "score":
        return cmd_score(a)
    report(_load_json(a.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
