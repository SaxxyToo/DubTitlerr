"""Scoreboard measures 2-4 (docs/PLAN.md section 1): names, punctuation/capitalisation, presentation.

Measure 1 (word error) compares words with case and punctuation removed (score.norm_words). The
measures here keep what that throws away. ``rich_words`` yields exactly the words norm_words
yields, each tagged with whether the source token was capitalised and which punctuation followed
it, so both sides align with the same edit operations the word error uses. Only words that align
exactly are compared for punctuation and capitals: a missing word is already a word error and
must not count twice.

Counts only. Nothing here prints or stores subtitle text.
"""

import os
import re
from collections import Counter

try:
    from . import score as g
except ImportError:  # run as a script from tools/gold (e2e.py imports `score` the same way)
    import score as g

SENT_END = frozenset(".?!")
ABBREV = frozenset(("mr", "mrs", "ms", "dr", "st", "jr", "sr", "vs"))
FRAME = 1 / 23.976
MAX_LINE = 42  # Netflix English timed-text guide
MAX_LINES = 2
MIN_DUR = 5 / 6  # 20 frames
MAX_DUR = 7.0
MIN_GAP = 2 * FRAME
CHAIN_BELOW = 12 * FRAME  # a gap this short should be closed to MIN_GAP


def _punct_after(line, end):
    """The punctuation class right after a token: one of . ? ! , … or ''."""
    j = end
    tail = []
    while j < len(line) and not line[j].isalnum():
        tail.append(line[j])
        j += 1
    t = "".join(tail)
    if "?" in t:
        return "?"
    if "!" in t:
        return "!"
    if "..." in t or "…" in t:
        return "…"
    if "." in t:
        return "."
    if "," in t or ";" in t or ":" in t:
        return ","
    return ""


def rich_words(text):
    """``[(word, capitalised, punct_after)]`` with the words of ``score.norm_words(text)``.

    ``capitalised`` belongs to the first word a source token expands to ("2nd" -> "second"),
    ``punct_after`` to the last. If the token walk ever disagrees with norm_words (an odd
    Unicode case mapping), the attributes are dropped for that text rather than misaligned."""
    out = []
    for line in (text or "").replace("\\N", "\n").replace("’", "'").split("\n"):
        line = g.SPEAKER.sub("", g.BRACKETS.sub(" ", line))
        line = re.sub(r"(?<=\d),(?=\d{3})", "", line).replace("%", " percent")
        spaced = g.DASHES.sub(lambda m: " " * len(m.group()), line)
        low = spaced.lower()
        if len(low) != len(spaced):
            return [(w, None, None) for w in g.norm_words(text)]
        for m in g.TOKEN.finditer(low):
            t = g.CANON.get(m.group(), m.group())
            ws = [w for w in g._number_words(t).split() if w not in g.FILLERS]
            if not ws:
                continue
            cap = line[m.start()].isupper()
            punct = _punct_after(line, m.end())
            if punct == "." and m.group() in ABBREV:  # "Mr." ends no sentence
                punct = ""
            for i, w in enumerate(ws):
                out.append((w, cap if i == 0 else False, punct if i == len(ws) - 1 else ""))
    if [w for w, _, _ in out] != g.norm_words(text):
        return [(w, None, None) for w in g.norm_words(text)]
    return out


def timed_rich(start, end, text, cov):
    """``score.timed_words`` with attributes kept."""
    rw = rich_words(text)
    n = len(rw)
    return [x for i, x in enumerate(rw) if g.covered(cov, start + (end - start) * (i + 0.5) / max(n, 1))]


def all_caps(rich):
    """Captions written in capitals carry no case information."""
    caps = [c for _, c, _ in rich if c is not None]
    return bool(caps) and sum(caps) / len(caps) > 0.6


_DICT = None


def dictionary():
    """The production word list (WORDLIST_PATH), lowercased; empty when unset."""
    global _DICT
    if _DICT is None:
        path = os.environ.get("WORDLIST_PATH", "")
        words = set()
        if path and os.path.exists(path):
            with open(path, encoding="utf-8", errors="ignore") as f:
                words = {w.strip().lower() for w in f if w.strip()}
        _DICT = words
    return _DICT


def caption_names(ref_rich, glossary_names=(), words=None):
    """Name words from the captions themselves, so a name our glossary lacks is still scored.

    A caption word counts as a name when it is capitalised mid-sentence and is not a dictionary
    word; glossary names (normalised) are added. Without a word list only glossary names are used."""
    words = dictionary() if words is None else words
    names = {w for n in glossary_names for w in g.norm_words(str(n))}
    if not words:
        return names
    prev_end = True
    for w, cap, p in ref_rich:
        if cap and not prev_end and len(w) > 1 and w not in words and not w.isdigit():
            names.add(w)
        prev_end = p in SENT_END or p == "…"
    return names


def _sound_spelling(word):
    """A name without what romanisations differ in: apostrophes, long vowels, "tch" for "cch"."""
    word = word.replace("'", "")
    for a, b in (("ou", "o"), ("oo", "o"), ("uu", "u"), ("tch", "ch"), ("cch", "ch")):
        word = word.replace(a, b)
    return word


def same_names(ref_rich, glossary_names, words=None):
    """{our spelling: the captions' spelling} for one name written two ways ("Zenin" and "Zen'in").

    A viewer reads the glossary's spelling in every episode, so it is no mistake. Decided from the captions and the
    glossary alone, never from the text being scored. Left out: a caption word the glossary has too, an ordinary word,
    two glossary names that sound alike, and a glossary spelling the captions also use (then they are two names)."""
    words = dictionary() if words is None else words
    listed = {w for n in glossary_names for w in g.norm_words(str(n))}
    by_sound = {}
    for w in listed:
        by_sound.setdefault(_sound_spelling(w), set()).add(w)
    said = {w for w, _, _ in ref_rich}
    out = {}
    for w in said:
        base = w.removesuffix("'s")
        ours = by_sound.get(_sound_spelling(base), ())
        if len(base) < 4 or base in listed or base in words or len(ours) != 1:
            continue
        (mine,) = ours
        if mine not in said and f"{mine}'s" not in said:
            out[mine + w[len(base) :]] = w
    return out


def respell(hyp_rich, same):
    """The text with each name of ``same`` in the captions' spelling. For names and punctuation; word error keeps the text."""
    return [(same.get(w, w), c, p) for w, c, p in hyp_rich] if same else hyp_rich


def quality_counts(Lev, hyp_rich, ref_rich, names):
    """Measures 2 and 3 for one episode and one stage, as counts that pool across episodes."""
    c = Counter()
    hyp = [w for w, _, _ in hyp_rich]
    ref = [w for w, _, _ in ref_rich]
    hit = set()
    case_ok = not all_caps(ref_rich) and not all_caps(hyp_rich)
    for op in Lev.opcodes(hyp, ref):
        if op.tag != "equal":
            continue
        for k in range(op.src_end - op.src_start):
            h, r = hyp_rich[op.src_start + k], ref_rich[op.dest_start + k]
            hit.add(op.dest_start + k)
            if h[2] is None or r[2] is None:
                continue
            c["aligned"] += 1
            he, re_ = h[2] in SENT_END, r[2] in SENT_END
            c["end_tp"] += he and re_
            c["end_fp"] += he and not re_
            c["end_fn"] += re_ and not he
            hq, rq = h[2] == "?", r[2] == "?"
            c["q_tp"] += hq and rq
            c["q_fp"] += hq and not rq
            c["q_fn"] += rq and not hq
            hc, rc = h[2] == ",", r[2] == ","
            c["comma_tp"] += hc and rc
            c["comma_fp"] += hc and not rc
            c["comma_fn"] += rc and not hc
            if case_ok:
                c["cap_n"] += 1
                c["cap_ok"] += h[1] == r[1]
                c["cap_missing"] += r[1] and not h[1]
                c["cap_extra"] += h[1] and not r[1]
    for i, (w, _, _) in enumerate(ref_rich):
        if w in names:
            c["names"] += 1
            c["names_ok"] += i in hit
    return dict(c)


def name_hits(Lev, hyp_rich, ref_rich, names):
    """(caption name positions the text spells right, name words in the text that match no caption word).

    A name position is right when the aligner pairs it with the same word, as in quality_counts.
    The second number counts name words (``names``) the text has where the captions have
    something else or nothing: a name put in the wrong place, or the wrong name."""
    hyp = [w for w, _, _ in hyp_rich]
    ref = [w for w, _, _ in ref_rich]
    hit, matched = set(), set()
    for op in Lev.opcodes(hyp, ref):
        if op.tag == "equal":
            hit.update(range(op.dest_start, op.dest_end))
            matched.update(range(op.src_start, op.src_end))
    right = {i for i, w in enumerate(ref) if w in names and i in hit}
    stray = sum(1 for j, w in enumerate(hyp) if w in names and j not in matched)
    return right, stray


NAME_CHANGE_FIELDS = ("fixed", "broken", "inserted", "missed", "unchanged_correct")


def name_changes(Lev, before_rich, after_rich, ref_rich, names):
    """What a stage did to names, against the captions (the upstream project's name score, #339).

    Per caption name position: fixed (wrong before, right after), broken (right before, wrong
    after), missed (wrong both times), unchanged_correct (right both times). inserted is the rise
    in stray name words (name_hits) from before to after, floored at 0. net = fixed - broken -
    inserted. Word error rate cannot credit a name repair; this can."""
    n_idx = [i for i, (w, _, _) in enumerate(ref_rich) if w in names]
    rb, sb = name_hits(Lev, before_rich, ref_rich, names)
    ra, sa = name_hits(Lev, after_rich, ref_rich, names)
    c = Counter()
    for i in n_idx:
        b, a = i in rb, i in ra
        c["fixed" if a and not b else "broken" if b and not a else "unchanged_correct" if a else "missed"] += 1
    c["inserted"] = max(0, sa - sb)
    c["net"] = c["fixed"] - c["broken"] - c["inserted"]
    return dict(c)


def presentation_counts(events):
    """Measure 4 on delivered cards ``[(start, end, text)]``: Netflix timed-text rules."""
    c = Counter()
    ev = sorted(events, key=lambda e: e[0])
    for i, (s, e, t) in enumerate(ev):
        lines = [ln for ln in (t or "").replace("\\N", "\n").split("\n") if ln.strip()]
        plain = [re.sub(r"\{[^}]*\}", "", ln) for ln in lines]
        dur = e - s
        long_line = any(len(ln) > MAX_LINE for ln in plain)
        many = len(plain) > MAX_LINES
        short, longd = dur < MIN_DUR - 1e-6, dur > MAX_DUR + 1e-6
        c["cards"] += 1
        c["over_line"] += long_line
        c["over_lines"] += many
        c["too_short"] += short
        c["too_long"] += longd
        bad_gap = False
        if i + 1 < len(ev):
            gap = ev[i + 1][0] - e
            c["gaps"] += 1
            # Half a frame of slack each way: delivered times are rounded to centiseconds.
            bad_gap = gap < MIN_GAP - FRAME / 2 or MIN_GAP + FRAME / 2 < gap < CHAIN_BELOW
            c["gap_fault"] += bad_gap
        c["cards_ok"] += not (long_line or many or short or longd or bad_gap)
    return dict(c)


def f1(tp, fp, fn):
    return 2 * tp / (2 * tp + fp + fn) if tp + fp + fn else None


def summary(q):
    """The headline numbers of measures 2 and 3 from pooled counts."""
    q = Counter(q)
    return {
        "names": q["names_ok"] / q["names"] if q["names"] else None,
        "end_f1": f1(q["end_tp"], q["end_fp"], q["end_fn"]),
        "q_f1": f1(q["q_tp"], q["q_fp"], q["q_fn"]),
        "comma_f1": f1(q["comma_tp"], q["comma_fp"], q["comma_fn"]),
        "caps": q["cap_ok"] / q["cap_n"] if q["cap_n"] else None,
    }


def fmt(v, pct=True):
    if v is None:
        return "-"
    return f"{100 * v:5.1f}%" if pct else f"{v:.3f}"
