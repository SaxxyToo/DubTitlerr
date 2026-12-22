#!/usr/bin/env python3
"""ADDITIVE glossary mining. For one show: load its existing dictionary (if any), mine the
NEW (not-yet-dubtitled) episodes' embedded English subtitles for recurring proper nouns
(character/place names — the official spellings), and ADD any new ones to the dictionary.
Never rebuilds from scratch: curated names, hard_fixes and a curated initial_prompt are
preserved; mining only appends. Runs BEFORE generate (in gen_loop) so the grown dictionary
applies to the very episodes being transcribed, and grows again whenever new episodes appear.

BOOTSTRAP: the one deliberate exception to the per-episode skip below. A show can be generated
and delivered with no glossary at all (DAN DA DAN, 2026-11-19: mining admitted nothing, no
request file existed, both episodes show `glossary_version: none`), and delivery closes the
mining window for good — the skip admits nothing on a delivered show, and a sweep that admits
nothing writes no file at all, so nothing ever creates one (issue #319: the t-280 gap, Death
Note 37 eps / Vinland Saga 29). The DEFAULT path therefore bootstraps automatically: when
<show>.json does not exist, the sweep takes the bootstrap walk — DELIVERED episodes included —
instead of the delivered-skip new-episode walk. `--bootstrap` runs the same walk on demand and
refuses (exit 2) when a glossary file is present; once a file exists the ordinary
new-episodes-only window applies unchanged. Same gates (deny-list, MINE_MIN_COUNT, lowercase
share, mid-sentence) and still purely additive. Bounded to the most recent episodes that
actually carry a mineable English track (DEFAULT_BOOTSTRAP_LIMIT, or `--bootstrap-limit`), so a
rescue run cannot re-read a whole show: a file whose newest releases have no such track costs a
probe, not an extraction. Every sweep ends on an explicit `probed N / mineable M` line so a
zero-mineable run cannot look done. It writes only the glossary file, never the media tree.

CPU only (ffmpeg + pysubs2). Env: GLOSSARY_DIR (default /config/glossaries),
MINE_MIN_COUNT (a name must recur >= this across the new episodes, default 3).
Built with help of Claude (Anthropic).
"""

import argparse
import contextlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
from collections.abc import Collection

import pysubs2

from dubtitlerr.core import artifact_store, reftracks, toolcheck
from dubtitlerr.core.common import (
    NON_DIALOGUE_STYLE,
    SIGNS_TITLE,
    is_our_track,
    load_extras,
    stop_requested,
    stream_title,
)
from dubtitlerr.glossary import approval, glossary

EXTRA_DIRS = load_extras()  # data/extras.txt is the source (see common.load_extras)

GLOSS_DIR = os.environ.get("GLOSSARY_DIR", "/config/glossaries")
MIN_COUNT = int(os.environ.get("MINE_MIN_COUNT", "3"))


class MissingTool(RuntimeError):
    """An external binary the run cannot proceed without is not on PATH.

    Raised from the probe instead of returning "" so the caller can end the run with a named
    reason: a missing tool is the host's problem, not this episode's, and retrying it per file
    is how "12 probed / 0 mineable" came to look like an empty show.
    """


# Bootstrap's bound: the most recent N episode files, by path name. A rescue run exists to
# create a first glossary cheaply; walking a 400-episode show at ~37 s each is the sweep
# this bound prevents. Overridable per run with --bootstrap-limit.
DEFAULT_BOOTSTRAP_LIMIT = 12

PROMPT_REV = 3  # machine-prompt revision 3: the list is canonical spellings ONLY (the
# "Spell names correctly:" clause is a message to a language model, and the decoder consumes the
# string as prior text), multi-word terms lead, and the prompt is rebuilt whenever the glossary
# changes instead of only when this constant moves.
#
# Rev 2 fit the FULL name list to a token-safe budget instead of the historical top-30-by-count
# cut: a name rank 31+ never reached whisper, which then heard a similar-sounding common word and
# shipped it (issue #166). Rev 2 fixed the cut but introduced a freeze: once a
# file was at rev 2 the rebuild short-circuited, so names mined later never reached the decoder and
# names removed later kept biasing it. Measured on the 127 glossaries on hand: 79 list terms the
# glossary no longer has (several still bias terms they dropped), 72 hold
# in-service names the prompt never mentions.
#
# The prompt STRING is what stale_tier() compares, so a rebuild marks exactly the episodes whose
# transcript came from a different prompt transcribe-stale -- no global TRANSCRIBE_VERSION bump.
MAX_PROMPT_CHARS = 700  # whisper accepts ~224 prompt tokens; 700 ASCII chars of names
# stays inside it. A name is never split to fit: the list is cut between names only.

_MACHINE_PROMPT = re.compile(r"^This is .+, a Japanese anime \(English dub\)\.")


def build_machine_prompt(show: str, names: list[str], keep_first=None, phrases=()) -> str:
    """The show's machine ``initial_prompt``: canonical spellings, fitted to MAX_PROMPT_CHARS.

    Multi-word terms lead, then ``keep_first`` (an existing prompt's own order -- usually the
    count-ranked core cast), then the remaining names. Two reasons for that order: a multi-word
    canonical is what the decoder actually mangles, and a bare surname list never fixes it; and
    whatever sorts last is dropped by the budget, so the least useful bias must sort last.

    Whole terms only: a term that would overflow the budget is excluded, never cut mid-token (a
    half name biases whisper toward a wrong spelling). Repeats are collapsed case-insensitively,
    so a name that is also a phrase is offered once.
    """
    title = re.sub(r"\s*\[tvdb-\d+\]|\s*\{tvdb-\d+\}|\s*\(\d{4}\)", "", show)
    head = f"This is {title}, a Japanese anime (English dub)."
    order: list[str] = []
    seen: set[str] = set()
    for n in list(phrases or []) + list(keep_first or []) + list(names):
        text = str(n).strip()
        key = " ".join(text.split()).casefold()
        if text and key not in seen:
            seen.add(key)
            order.append(text)
    chosen: list[str] = []
    for n in order:
        candidate = head + " " + ", ".join(chosen + [n]) + "."
        if len(candidate) > MAX_PROMPT_CHARS:
            continue  # skip this term, keep trying shorter ones: order is preference, not a cut
        chosen.append(n)
    if not chosen:
        return head
    return head + " " + ", ".join(chosen) + "."


def prompt_terms(text: str) -> list[str]:
    """The term list inside a machine prompt, for either shape this file has produced.

    Rev 2 wrote ``…(English dub). Spell names correctly: A, B, C.``; rev 3 writes
    ``…(English dub). A, B, C.``. Parsing both is what lets a rebuild keep the head order across
    the revision instead of re-sorting every show from scratch.
    """
    txt = str(text or "")
    for marker in ("Spell names correctly: ", "Attack names: "):
        if marker in txt:
            tail = txt.split(marker, 1)[1]
            break
    else:
        m = re.match(r"^This is .+?\(English dub\)\.\s*(.*)$", txt)
        tail = m.group(1) if m else txt
    return [t.strip() for t in tail.rstrip(".").split(",") if t.strip()]


def rebuild_machine_prompt(cfg: dict, show: str, counter=None) -> bool:
    """Rebuild ``cfg["initial_prompt"]`` in place when the glossary has moved. Returns True when
    the file needs writing.

    A rebuild happens for either of two reasons, and the second is the fix this exists for:

    * the stored prompt is older than PROMPT_REV (a composition change), or
    * the rendered prompt DIFFERS from the stored one (a term was mined or dropped since).

    Rev 2 only had the first, so after its one rebuild every machine prompt froze: names added
    later never reached whisper and names removed later kept biasing it. Rendering is cheap and
    deterministic, so comparing the string is both the cheapest and the only complete test.

    A curated (non-machine-shaped) prompt is preserved untouched -- the mining tool's central
    promise. The rebuild keeps the existing prompt's own order first, so the count-ranked core
    cast that was already biasing whisper stays at the head.
    """
    prompt = cfg.get("initial_prompt")
    rev = int(cfg.get("prompt_rev") or 1)
    # A buried term (recorded status flagged/retired) leaves the corrector at load time; it must
    # leave the decoder's prompt too, or a retired spelling keeps biasing whisper.
    from dubtitlerr.glossary import terms

    buried = {terms.fold(k) for k, v in (cfg.get("status") or {}).items() if v in terms.BURIED}
    names = [n for n in (cfg.get("names") or []) if terms.fold(str(n)) not in buried]
    phrases = [p for p in (cfg.get("phrases") or []) if terms.fold(str(p)) not in buried]
    if not prompt:
        if not names and not phrases:
            # A show with no glossary and nothing mined gets no file from a no-op sweep
            # (the mining contract); the prompt is created at its first real mine.
            return False
        ordered = sorted(names, key=lambda n: -counter.get(n, 0)) if counter else names
        cfg["initial_prompt"] = build_machine_prompt(show, ordered, phrases=phrases)
        cfg["prompt_rev"] = PROMPT_REV
        return True
    txt = str(prompt)
    if not _MACHINE_PROMPT.match(txt):
        return False
    # Keep the old prompt's ORDER, but only for terms the glossary still carries: an ordering hint
    # must never resurrect a name that was removed, which is exactly the stale-bias bug.
    allowed = {" ".join(str(t).split()).casefold() for t in names + phrases}
    keep = [t for t in prompt_terms(txt) if " ".join(t.split()).casefold() in allowed]
    rebuilt = build_machine_prompt(show, names, keep_first=keep, phrases=phrases)
    if rebuilt == txt and rev >= PROMPT_REV:
        return False
    cfg["initial_prompt"] = rebuilt
    cfg["prompt_rev"] = PROMPT_REV
    return True


# Lowercase-share gate (see admit): ordinary words show up lowercase in the same text.
# Measured over five shows: real names sit at 0.0, the highest real word-name is Merry at 0.10;
# plain junk runs 0.62 (School) to 0.95 (Life). 0.6 does NOT clear every ordinary word: Triple .55,
# Door .56, Mayor .54, Editor .52, Pirates .51, Knight/Giant/Dose/Quick .50 stay admitted on purpose
# (Door is half of "Heaven's Door", Mayor may be a name). Series terms Stand/Fruit/Straw/Sword are
# dropped by design. Guard: at least 3 lowercase sightings.
MAX_LOWER_SHARE = 0.6
MIN_LOWER_EVIDENCE = 3
MIN_SHARE_FLOOR = 0.3  # a lower MINE_MAX_LOWER_SHARE would drop real names (Heaven .25): ignored
SKIP_FILE_RE = re.compile(r"\bNC(ED|OP|BD)\b|-\s*scene\b|creditless", re.I)
# words that are capitalized for position/grammar, not proper nouns — never mine these.
# V2 C8: sourced from data/common_proper_noun_deny.txt (one word per line, # comments
# allowed) so the deny-list can be tuned without a code change; falls back to this exact
# inline set if the file is missing/unreadable (backward-compatible).
_COMMON_FALLBACK = """the a an and or but of to in on at is was are were be been being have has had do does did
will would can could should shall may might must i you he she it we they me him her us them my your his
her its our their this that these those with from for not no nor yes all out up down here there then now
what who whom whose when where why how which while because if so as than too very just only even still
oh ah hey hmm well yeah yes okay ok hello goodbye please thank thanks sorry sir madam mister missus doctor
get got go going gone come came see saw seen know knew known think thought say said tell told want need
make made take took give gave find found let look looked good bad great little big small new old one two
three four five six seven eight nine ten first last next every some any many much more most right left
wait stop help yes mom dad mother father brother sister friend everyone someone something nothing
today tomorrow yesterday day night morning time year hand way thing people man woman boy girl
master lady lord king queen captain general doctor mister""".split()


# The repo's data/ folder, found from this file -- not the working directory.
_COMMON_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "common_proper_noun_deny.txt"
)


def _load_common(path: str = _COMMON_PATH) -> set:
    try:
        with open(path, encoding="utf-8") as f:
            words = {ln.strip().lower() for ln in f if ln.strip() and not ln.startswith("#")}
    except OSError:
        words = set()
    return words or set(_COMMON_FALLBACK)


COMMON = _load_common()


# A backstop against a wedged ffmpeg, not a budget. 120s was not enough: the miner walks
# every episode of a show back to back over a network mount, and a cold or contended pass is
# far slower than any single warm measurement suggests. Tunable like MINE_MIN_COUNT.
EXTRACT_TIMEOUT = 600.0


def _extract_timeout() -> float:
    """Read at CALL time so the env var can be set for one run without a restart."""
    try:
        return float(os.environ.get("MINE_EXTRACT_TIMEOUT", EXTRACT_TIMEOUT))
    except ValueError:
        return EXTRACT_TIMEOUT


def _episode_timeout() -> float:
    """MINE_EPISODE_TIMEOUT (default 180s): how long one episode may take before it is skipped."""
    try:
        return float(os.environ.get("MINE_EPISODE_TIMEOUT", "180"))
    except ValueError:
        return 180.0


@contextlib.contextmanager
def _deadline(seconds: float, what: str):
    """Hard-abort one episode's work after ``seconds``.

    SIGALRM interrupts blocking syscalls, so a wedged ffmpeg, a stalled media mount or a
    wait on a lock cannot stop the sweep. Observed 2026-11-17: a mine run sat 17 minutes
    at 0% CPU holding the glossary lock, the queued run never reached generation, and
    nothing in the log said which episode it was on. A skip is a per-episode loss; a
    wedge is the whole queue.
    """
    if seconds <= 0 or not hasattr(signal, "SIGALRM"):
        yield
        return

    def _boom(_signum, _frame):
        raise TimeoutError(f"{what} exceeded {seconds:.0f}s")

    previous = signal.signal(signal.SIGALRM, _boom)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def eng_sub_text(video):
    """Return plaintext of the video's English (or und) ASS/SSA/SRT subtitle, or ''.

    Our own previously-muxed dubtitle (common.is_our_track) is excluded: this selector
    bypasses common.eng_sub_streams(), so it needs the same guard, otherwise a
    regeneration would re-mine last version's spellings out of its own output and
    reinforce its errors into the glossary. No fallback — a file whose only English sub
    is our dubtitle mines nothing."""
    try:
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
                # NO -nostdin. That is an ffmpeg option; ffprobe has no such flag and takes
                # the NEXT argument -- the video path -- as its value, then exits 1 with an
                # empty stdout. json.loads("") raised straight into the handler below, so
                # this returned "" for every file on every show, and the miner's summary
                # ("0 new ep(s), no new terms") read exactly like a normal no-op. Found
                # 2026-08-28 on Sword Art Online: two English fansub tracks per episode,
                # nothing mined, no glossary -- and with no glossary decisions.show_for
                # returns "", so the show gets no decision store and the review page refuses
                # every verdict. stdin=DEVNULL below is what actually keeps ffprobe off the
                # terminal; the flag was never doing that job.
                video,
            ],
            capture_output=True,
            text=True,
            timeout=60,
            stdin=subprocess.DEVNULL,
        )
        streams = json.loads(r.stdout).get("streams", [])
    except Exception as exc:
        # SAID, not swallowed. "" is the right answer for a release with no fansub track,
        # and that is common -- but a broken probe must not be indistinguishable from it.
        # Silence is how a wrong argument list ran against the whole library unnoticed.
        # A MISSING binary is a different thing again: it is not this episode's problem, it
        # is the host's, so it aborts the run instead of being retried per file (measured
        # 2026-12-20: a host without ffprobe reported 12 probed / 0 mineable, twice, and both
        # shows stayed without a glossary).
        if isinstance(exc, FileNotFoundError):
            raise MissingTool("ffprobe") from exc
        print(f"mine: could not read subtitle streams from {video}: {exc}")
        return ""
    cand = [
        s
        for s in streams
        if ((s.get("tags") or {}).get("language") or "").lower() in ("eng", "en", "und", "")
        and s.get("codec_name") in ("ass", "ssa", "subrip")
        and not is_our_track(stream_title(s))
        # Dub captions are scoring-only (#479): the glossary may not learn from them either.
        and not reftracks.dub_like_title(stream_title(s) or "")
        # A SIGNS/SONGS track is not a script, and the first English track is not
        # necessarily the dialogue one. Measured on Sword Art Online E01: track 2 is
        # "S&S English" -- 3,233 events, 2,142 of them Opening-Romaji karaoke, plus signs,
        # UI text and "Next Episode" cards, and almost no dialogue -- while the real script
        # is track 3. Mining the first one admitted 418 "names" including Above, Again,
        # Address and Episode, which then became words the Whisper prompt was told to spell
        # correctly. SIGNS_TITLE is mux's own test for this, reused so the two cannot
        # disagree; it matches "S&S" and "Forced" alike.
        and not SIGNS_TITLE.search(stream_title(s) or "")
    ]
    # No fallback to a signs track, for the same reason there is none to our own dubtitle:
    # junk in the glossary becomes junk in the prompt and junk in glossary.correct's name
    # list, applied to every future episode. Mining nothing is the better failure.
    if not cand:
        return ""
    idx = cand[0]["index"]
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "s.ass")
        try:
            # NO `-c:s copy`, deliberately, and NOT common.extract_sub which tries that
            # first. Measured 2026-08-28 on one 352MB AV1 episode over the media mount:
            # `-c:s copy` took 51.7s and the plain path 0.8s, for a byte-identical 586,559
            # byte result. 60x, the wrong way round, on the shape of file this walks 25 of.
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-nostdin", "-i", video, "-map", f"0:{idx}", out],
                capture_output=True,
                timeout=_extract_timeout(),
                stdin=subprocess.DEVNULL,
            )
        except Exception as exc:  # noqa: BLE001
            # A per-episode failure is a per-episode loss. This call was outside any try, so
            # a TimeoutExpired propagated out of main() and killed the whole run -- throwing
            # away every term mined from the episodes before it (E11 of Sword Art Online,
            # 2026-08-28, taking the ten already mined with it). Reported for the same reason
            # the probe failure is: a show that mines nothing and a show that could not be
            # read must not look the same.
            print(f"mine: could not extract subtitles from {video}: {exc}")
            return ""
        if not os.path.exists(out):
            return ""
        try:
            subs = pysubs2.load(out)
        except Exception:  # noqa: BLE001
            return ""
        # Skipping the furniture INSIDE the track, not just the wrong track. See
        # common.NON_DIALOGUE_STYLE for the measurement and for why this is a heuristic.
        return "\n".join(ev.plaintext for ev in subs if not ev.is_comment and not NON_DIALOGUE_STYLE.search(ev.style or ""))


REVIEW_REASON = "possessive_floor_crossing"
# A trailing possessive: ASCII apostrophe or U+2019, then "s". chr(0x2019) is BUILT, never
# typed as a literal -- a curly apostrophe pasted into this repo's source has been silently
# normalised to ASCII before, which disables the guard while leaving a passing-looking test.
_POSS_RE = re.compile("['" + chr(0x2019) + "]s$")


def _fold(w):
    """Strip a trailing possessive 's / U+2019s. Every other word comes back unchanged,
    including internal-apostrophe names (Kin'emon, D'Arby) and a bare trailing quote."""
    return _POSS_RE.sub("", w)


_announced = set()  # overrides already printed this process: one line each, never per word


def _env_num(name, default, cast, low, high):
    """Read at CALL time so the env var can be set for one run without a restart. A value that
    does not parse, is not finite, or falls outside [low, high] gives the default. The first
    time a non-default value is in effect, one line says so (a typo'd override that silently
    changes what is admitted is otherwise invisible in the logs)."""
    try:
        v = cast(os.environ.get(name, default))
        ok = math.isfinite(v) and low <= v <= high
    except (ValueError, TypeError, ArithmeticError):  # ArithmeticError: OverflowError on a huge int
        return default
    if not ok:
        return default
    if v != default and (name, v) not in _announced:
        _announced.add((name, v))
        print(f"mine: {name}={v} (default {default})")
    return v


def mine_text(text, bare, poss, midsentence, forms=None, lower=None):
    """Count capitalized proper-noun candidates into TWO lanes and track which appear
    MID-sentence (not just sentence-initial, where any word is capitalized).

    `bare` counts the plain form, `poss` the possessive one. Before D5 the ^[A-Z][a-z]{3,}$
    test ran against a core that still carried its `'s`, so `Brownbeard's`/`Vegapunk's` matched
    nothing and were counted as NEITHER form -- the evidence was split and then discarded.

    Possessives are never merged into `bare` and never added to `midsentence`. Both gates on
    the auto-append lane (the count floor and the mid-sentence requirement) therefore see
    exactly what they saw before this change, which is what makes the fold safe without an
    English-dictionary gate: possessive evidence can REINFORCE a candidate but can never
    ORIGINATE one. admit() reads the second lane.

    `forms` (optional) collects the SURFACE spellings behind each folded key --
    {folded: {surface: count}} -- so a consumer can show a reviewer the evidence a term
    was escalated on rather than a bare number. Purely observational: no admission rule
    reads it, and it exists here rather than in the caller so there is exactly one
    tokeniser and one fold in the repo (D3a needs the forms; task 13).

    `lower` (optional) counts the all-lowercase tokens the candidate regex would accept in
    capitalised form ({"like": n}) -- the evidence admit() uses to tell an ordinary word
    ("Like") from a name ("Alice", which the text never writes lowercase). Observational
    only, and off by default."""
    for sent in re.split(r"[.!?…]+|\n", text):
        # Position is judged from the match span in `sent`, not from an index over the
        # >=3-char matches: a name preceded only by short words ("My Alice", "Oh Alice") had
        # i == 0 and was never admitted. An opening quote is not a preceding word.
        for m in re.finditer(r"[A-Za-z][A-Za-z'’\-]{2,}", sent):
            w = m.group(0)
            core = w.strip("'’-")
            folded = _fold(core)
            if not re.match(r"^[A-Z][a-z]{3,}$", folded):
                if lower is not None and re.match(r"^[a-z]{4,}$", folded):  # "school's" counts for "school"
                    lower[folded] = lower.get(folded, 0) + 1
                continue
            if forms is not None:
                seen = forms.setdefault(folded, {})
                seen[core] = seen.get(core, 0) + 1
            if folded != core:  # possessive: reinforces, never originates
                poss[folded] = poss.get(folded, 0) + 1
                continue
            bare[core] = bare.get(core, 0) + 1
            if re.search(r"[A-Za-z0-9]", sent[: m.start()]):  # not the first word of the sentence
                midsentence.add(core)


def admit(bare, poss, midsentence, min_count=None, common=None, existing: Collection = frozenset(), lower=None, dropped=None):
    """Two-lane admission -> (new_names, review_queue).

        bare >= min_count                              -> auto-append (unchanged behaviour)
        bare <  min_count and bare + poss >= min_count  -> review queue, REVIEW_REASON

    Possessive evidence may raise a candidate into VISIBILITY; it may never raise one into
    the glossary unattended. Deliberately NO English-dictionary gate on this path: 13 of this
    show's 81 glossary names are dictionary words (Brook, Robin and Chopper are Straw Hats),
    so a gate would make 16% of the cast permanently unmineable -- trading a false positive
    for a systematic false negative on the names that matter most.

    The mid-sentence requirement gates BOTH lanes, as it always has: without it every
    sentence-initial word would queue for review.

    `lower` (from mine_text) adds the lowercase-share gate on BOTH lanes: a candidate whose
    lowercase form is lower / (lower + bare + possessive) >= MINE_MAX_LOWER_SHARE, with at least
    MINE_MIN_LOWER_EVIDENCE lowercase sightings, is an ordinary word and is skipped (and
    appended to `dropped` when given). This is evidence from the text, not a dictionary:
    Brook is kept as long as the text only ever writes it capitalised."""
    min_count = MIN_COUNT if min_count is None else min_count
    common = COMMON if common is None else common
    new, queue = [], {}
    max_share = _env_num("MINE_MAX_LOWER_SHARE", MAX_LOWER_SHARE, float, MIN_SHARE_FLOOR, 1)
    min_evidence = _env_num("MINE_MIN_LOWER_EVIDENCE", MIN_LOWER_EVIDENCE, int, 1, math.inf)
    for t in sorted(midsentence):
        if t.lower() in common or t.lower() in existing:
            continue
        b, p = bare.get(t, 0), poss.get(t, 0)
        if b + p < min_count:
            continue
        lo = lower.get(t.lower(), 0) if lower else 0
        if lo >= min_evidence and lo / (lo + b + p) >= max_share:
            if dropped is not None:
                dropped.append(t)
            continue
        if b >= min_count:
            new.append(t)
        else:
            queue[t] = {"reason": REVIEW_REASON, "bare": b, "possessive": p}
    return new, queue


def mine(text, min_count=None, common=None, existing: Collection = frozenset()):
    """mine_text + admit over one block of text -> (new_names, review_queue)."""
    bare, poss, mid = {}, {}, set()
    lower = {}
    mine_text(text, bare, poss, mid, lower=lower)
    return admit(bare, poss, mid, min_count, common, existing, lower)


def queue_for_review(cfg, queue):
    """Record the crossing lane in the glossary's `flagged` review queue -> newly-added terms.

    Never overwrites an entry another producer (glossary_verify, glossary_acquire, or a human
    decision) wrote for the same term: the crossing lane is the weakest evidence in the file
    and must not displace a stronger reason already in front of a reviewer. Its own entries
    are refreshed, since each sweep re-counts only the not-yet-dubtitled episodes."""
    flagged = cfg.get("flagged") or {}
    added = []
    for term, meta in queue.items():
        cur = flagged.get(term)
        if isinstance(cur, str):
            cur = {"reason": cur}
        if cur and cur.get("reason") != REVIEW_REASON:
            continue
        if cur is None:
            added.append(term)
        flagged[term] = meta
    if flagged:
        cfg["flagged"] = flagged
    return sorted(added)


def _bootstrap_limit(explicit: int | str | None = None) -> int:
    """How many episodes a bootstrap may read: the flag's value, else DEFAULT_BOOTSTRAP_LIMIT.
    A value that is not positive gives the default -- an unbounded bootstrap is the one
    failure this bound exists to prevent."""
    if explicit is None:
        return DEFAULT_BOOTSTRAP_LIMIT
    try:
        value = int(explicit)
    except (TypeError, ValueError):
        return DEFAULT_BOOTSTRAP_LIMIT
    return value if value > 0 else DEFAULT_BOOTSTRAP_LIMIT


def _parse_args(argv):
    parser = argparse.ArgumentParser(
        prog="mine_glossary.py",
        description="ADDITIVE glossary mining for one show: append recurring proper nouns from "
        "the embedded English subtitles of its not-yet-dubtitled episodes.",
    )
    parser.add_argument("show_dir")
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="run the bootstrap walk on demand: create the FIRST glossary for a show delivered "
        "without one, mining delivered episodes too. Refused when the show already has a "
        "glossary. The default path bootstraps by itself whenever no glossary exists; this "
        "flag is the manual rescue.",
    )
    parser.add_argument(
        "--bootstrap-limit",
        type=int,
        default=None,
        help=f"most recent episodes a bootstrap may read (default {DEFAULT_BOOTSTRAP_LIMIT})",
    )
    return parser.parse_args(argv)


def main(argv=None):
    args = _parse_args(argv)
    show_dir = args.show_dir.rstrip("/")
    show = os.path.basename(show_dir)
    gpath = os.path.join(GLOSS_DIR, show + ".json")
    from dubtitlerr.glossary import glossary_lock

    with glossary_lock.locked(gpath, "mine") as ok:  # the whole read-count-write: a missing tool is checked first below
        if not ok:
            return 0
        if args.bootstrap and os.path.exists(gpath) and not _is_starter(gpath):
            # The gate, checked inside the lock so a concurrent writer cannot slip between the
            # test and the read. Bootstrap exists to create the first glossary; on a show that
            # has one, the ordinary window (new episodes only) is what should apply.
            print(
                f"mine[{show}]: bootstrap refused: {gpath} already exists.\n"
                "  Bootstrap only creates the FIRST glossary; this show has one, so its "
                "normal mining window (new episodes only) applies. Nothing was read or written."
            )
            return 2
        try:
            _mine(show_dir, show, gpath, bootstrap=args.bootstrap, bootstrap_limit=_bootstrap_limit(args.bootstrap_limit))
        except MissingTool as exc:
            # A host problem, not an episode problem: name the binary and stop, instead of
            # summarising a dozen unreadable files as "NOTHING MINEABLE".
            print(
                f"mine[{show}]: {exc} is not on PATH -- nothing was read or written.\n"
                f"  {toolcheck.describe({str(exc): toolcheck.TOOLS[str(exc)]})}\n"
                "  The container image installs it (ffmpeg); a host needs the same package on PATH."
            )
            return 3
    return 0


def _is_starter(gpath) -> bool:
    """The file is only the empty glossary approval.ensure wrote: there is nothing in it to protect."""
    try:
        with open(gpath, encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        return False
    return isinstance(cfg, dict) and approval.is_starter(cfg)


def _mine(show_dir, show, gpath, bootstrap=False, bootstrap_limit=DEFAULT_BOOTSTRAP_LIMIT):
    cfg = {"show": show, "initial_prompt": "", "names": [], "hard_fixes": {}}
    has_file = os.path.exists(gpath)
    if has_file:
        try:
            cfg.update(json.load(open(gpath)))  # noqa: SIM115
        except Exception as e:  # noqa: BLE001
            print("mine: bad glossary, starting fresh:", e)
    # ISSUE #319: the DEFAULT path auto-bootstraps a show with no glossary file. The
    # delivered-skip below admits nothing on a delivered show, and a sweep that admits nothing
    # writes no file at all -- so a show delivered without one stayed fileless forever (the
    # t-280 gap: Death Note 37 eps, Vinland Saga 29). With no file there is nothing to protect
    # from re-mining, so the bootstrap walk (newest first, bounded) is the right window; once a
    # file exists the ordinary new-episodes-only window applies unchanged. No switch, no
    # per-show mode: this is the one default path for every show.
    if not has_file or approval.is_starter(cfg):
        bootstrap = True
    existing = {n.lower() for n in cfg.get("names", [])}
    # #450: a name a person rejected (known) or that already waits in the queue is not proposed again.
    existing |= {str(n).lower() for n in cfg.get("known") or []}
    existing |= {str(n).lower() for n in (cfg.get("flagged") or {})}

    counter, poss, mid, lower = {}, {}, set(), {}
    mined_eps = 0
    read_eps = 0
    # A request's scope (gen_loop passes the request's GENERATE_ONLY_RE): mine only the episodes
    # the run is about. Measured 2026-11-18: a one-season request mined 38 episodes to serve 28.
    # An invalid pattern mines nothing -- generate.py refuses it too, and the whole show would be
    # exactly the out-of-scope work this exists to prevent.
    only = os.environ.get("GENERATE_ONLY_RE", "")
    try:
        only_rx = re.compile(only) if only else None
    except re.error as e:
        print(f"mine[{show}]: invalid GENERATE_ONLY_RE {only!r} ({e}); mining nothing")
        return

    episodes = []
    for dp, dns, fs in os.walk(show_dir):
        dns[:] = [d for d in dns if d.lower() not in EXTRA_DIRS]
        for fn in fs:
            if not fn.lower().endswith((".mkv", ".mp4")) or SKIP_FILE_RE.search(fn):
                continue
            if only_rx is not None and not only_rx.search(fn):
                continue
            episodes.append(os.path.join(dp, fn))
    if bootstrap:
        # "Most recent" = last by path name, which is episode order for the SxxExx naming every
        # media server uses (and season order across the season folders). Newest-first, because
        # the bound counts episodes that actually carry something to mine: DAN DA DAN's newest
        # 12 files (all of S2) hold no English subtitle track at all, and a plain "last 12
        # files" bound would have mined nothing while looking like a completed run -- measured
        # 2026-11-19. A file with no mineable track costs one ffprobe and no extraction.
        # Sorted ONLY here: the ordinary path keeps os.walk's order untouched, so a bootstrap
        # run cannot change what a normal sweep admits.
        episodes.sort(reverse=True)
        print(
            f"mine[{show}]: BOOTSTRAP -- no glossary for this show, mining delivered episodes too "
            f"(up to {bootstrap_limit} that carry an English subtitle track)"
        )

    for path in episodes:
        if bootstrap and mined_eps >= bootstrap_limit:
            print(f"mine[{show}]: bootstrap bound reached ({bootstrap_limit} mineable episode(s))")
            break
        fn = os.path.basename(path)
        stem = os.path.splitext(path)[0]
        # only NEW episodes -> each episode mined exactly once, additively. "Not new" is a
        # pipeline transcript OR a delivery stamp: delivery removes the transcript (mux deletes
        # it, sidecar mode renames it to SIDECAR_SUFFIX), so without the stamp check every
        # delivered episode read as new and was re-mined on every run.
        #
        # BOOTSTRAP is the single gated exception, and the default path reaches it automatically
        # for a show with no glossary file (issue #319): with no file there is nothing to
        # re-mine INTO, so the loop this skip prevents cannot start -- and on a delivered show
        # this skip would keep a first file from ever being created. The gate is the refusal in
        # main() -- explicit --bootstrap on a show that HAS a glossary exits 2 -- so this branch
        # is only ever reached for a show that has one.
        if not bootstrap and (
            artifact_store.exists(stem, "done")
            or any(os.path.exists(stem + suf) for suf in (".eng.dubtitles.ass", ".eng.dubtitles.srt"))
        ):
            continue
        # Soft stop (SIGTERM at window close). Between episodes is the safe point: nothing
        # is persisted until the whole walk is counted, so leave WITHOUT writing -- a
        # glossary admitted from half the episodes would apply MIN_COUNT to a partial
        # tally. The unmined episodes still have no dubtitle, so the next sweep re-reads them.
        if stop_requested():
            print(f"stop requested: leaving mine after {read_eps} episodes")
            return
        read_eps += 1
        print(f"mine[{show}]: {read_eps} {fn}", flush=True)
        try:
            with _deadline(_episode_timeout(), f"mining {fn}"):
                txt = eng_sub_text(path)
        except TimeoutError as exc:
            print(f"mine[{show}]: skipped {fn}: {exc}", flush=True)
            continue
        if txt:
            mine_text(txt, counter, poss, mid, lower=lower)
            mined_eps += 1

    # ISSUE #319: every sweep ends on explicit counts. A zero-mineable run used to end on
    # "0 new ep(s), no new terms", which reads like a completed no-op -- the counts make an
    # empty window visible instead of done. `probed` is the episodes whose subtitle streams
    # were actually read (the delivered-skip and the scope filter never reach a probe);
    # `mineable` is the ones that yielded text.
    print(
        f"mine[{show}]: probed {read_eps} / mineable {mined_eps}" + ("" if mined_eps else " -- NOTHING MINEABLE in this window")
    )

    dropped = []
    new, queue = admit(counter, poss, mid, MIN_COUNT, COMMON, existing, lower, dropped)
    if dropped:
        print(f"mine[{show}]: lowercase gate dropped {len(dropped)} ordinary word(s) -> {dropped[:15]}")
    queued = queue_for_review(cfg, queue)  # D5: the crossing lane goes to a human, never auto-appended
    if cfg.get("flagged"):
        # P32: resolve the crossing lane by policy before writing -- a durable verdict (or an
        # already-canonical term) must not reach the queue. Fail-open: a policy error leaves
        # the flags in place, which is the safe direction (the queue is bounded by P33).
        try:
            from dubtitlerr.glossary import review_policy

            review_policy.apply_policy(cfg, gpath if os.path.exists(gpath) else None)
        except Exception as e:  # noqa: BLE001 -- never lose a queued term to a policy crash
            print(f"mine[{show}]: review policy skipped: {type(e).__name__}: {e}")
        still = cfg.get("flagged") or {}
        queued = [t for t in queued if any(str(k).lower() == t.lower() for k in still)]
    if new:
        # #450: a mined name is a proposal until a person accepts it on the review page.
        flagged = cfg.get("flagged") or {}
        for term in new:
            if not any(str(k).lower() == term.lower() for k in flagged):
                flagged[term] = glossary.proposal(term, variant_count=counter.get(term))
        cfg["flagged"] = flagged
        queued = sorted(set(queued) | set(new))
        new = []
    cfg["names"] = cfg.get("names", []) + new
    prompt_rebuilt = rebuild_machine_prompt(cfg, show, counter)
    if not new and not queued and not prompt_rebuilt:
        print(f"mine[{show}]: {mined_eps} new ep(s), no new terms (dict has {len(existing)})")
        return
    if prompt_rebuilt:
        print(
            f"mine[{show}]: initial_prompt rebuilt to rev {PROMPT_REV} "
            f"({len(cfg.get('names') or [])} names, {len(cfg['initial_prompt'])} chars)"
        )
    os.makedirs(GLOSS_DIR, exist_ok=True)
    from dubtitlerr.glossary import glossary_acquire  # local: glossary_acquire imports this module

    glossary_acquire._write_json(gpath, cfg)  # atomic: a failed write leaves the curated glossary intact
    review = f" | {len(queued)} queued for review: {queued[:5]}" if queued else ""
    print(f"mine[{show}]: +{len(new)} terms from {mined_eps} new ep(s) -> {new[:15]}{review}")


if __name__ == "__main__":
    sys.exit(main())
