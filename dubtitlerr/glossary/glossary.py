#!/usr/bin/env python3
"""Per-show glossary loading + name correction, shared by generate.py and repair.py.

The deterministic correction is tiered for PRECISION (the old blanket fuzzy matcher
mis-capitalized ordinary words like pirates->Pirate, along->Arlong):

  1. phrase hard_fixes   (multi-word keys, word-boundary, case-insensitive)
  2. exact-token hard_fixes
  3. guarded fuzzy       (only non-English tokens, length-scaled cutoff)
  4. phonetic match      (when jellyfish is installed)
  5. unique single-letter insertion/deletion after the other tiers miss

Recall for far mishears (spondum->Spandam) comes from curated hard_fixes; the rest is
left to the C3 LLM repair stage. ``name_suspect`` flags lines the LLM should look at.

Pure stdlib + a wordlist file — unit-testable without CUDA/LLM.
Built with help of Claude (Anthropic).
"""

from __future__ import annotations

import difflib
import json
import os
import re

from dubtitlerr.glossary import terms

try:  # V2 A4: tier-4 phonetic match. Optional dep -- degrade to the
    import jellyfish  # existing 3-tier behavior if it isn't installed (the image ships it).
except ImportError:
    jellyfish = None

# Guarded-fuzzy thresholds: short words demand near-identical matches.
MIN_FUZZY_LEN = 4
# Metaphone codes shorter than this collide too often ('soba' and 'Sabo' are both 'SB').
MIN_PHONETIC_CODE_LEN = 3
# ...except for a token the ASR capitalised like a name, where a 2-symbol code is allowed
# (lowercase 'soba' keeps the stricter 3). Measured against dub captions, see #279.
MIN_PHONETIC_CODE_LEN_NAMELIKE = 2
# A one-letter insert/delete away from a name ('arlong'/'along' aside: those are English words
# and stopped by the English-word gate first) is corrected rather than left to the LLM. With the
# gate in front it is a mishear far more often than not, see #279.
ONE_INDEL_AUTOFIX = True


def fuzzy_cutoff(n: int) -> float:
    return 0.95 if n <= 5 else (0.90 if n <= 7 else 0.84)


# Wordlist for the English-word gate: the apt `wamerican` dict in the image, plus a
# bundled fallback shipped in data/ at the repo root (also what the tests use).
WORDLIST_PATH = os.environ.get("WORDLIST_PATH", "/usr/share/dict/american-english")
_BUNDLED = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data", "common_words.txt")
_WORDS: set[str] | None = None
_HAS_EXTERNAL_WORDS = False


def _read_words(path: str) -> set[str]:
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return {ln.strip().lower() for ln in f if ln.strip() and "'" not in ln}
    except OSError:
        return set()


def _load_words() -> set[str]:
    global _WORDS, _HAS_EXTERNAL_WORDS
    if _WORDS is None:
        external = _read_words(WORDLIST_PATH)
        _HAS_EXTERNAL_WORDS = bool(external)
        _WORDS = _read_words(_BUNDLED) | external
    return _WORDS


_ORDINARY: set[str] | None = None


_ORDINARY_STATUS: str | None = None  # "ok" | "missing" once ordinary_words() has run


def _can_expand_matches() -> bool:
    """The bundled fallback alone misses too many ordinary words for these extra guesses."""
    _load_words()
    return _HAS_EXTERNAL_WORDS


def _read_lowercase_entries(path: str) -> set[str] | None:
    """The lowercase entries of a word list, or None when it cannot be read (distinct from an empty list)."""
    try:
        with open(path, encoding="utf-8", errors="ignore") as f:
            return {w for w in (ln.strip() for ln in f) if w and "'" not in w and w == w.lower()}
    except OSError:
        return None


def wordlist_status() -> str:
    """'ok' or 'missing' (the configured word list could not be read, so the guard runs on the bundled list alone)."""
    ordinary_words()
    return _ORDINARY_STATUS or "ok"


# GLOSSARY_APPROVAL (#450): the glossary is the source of truth and a person approves what enters it.
# With it on, nothing learned automatically (acquire, the miner, verify's expansions, the review
# policy's apply tier) writes a name or fix: each becomes a queued proposal with this reason, which
# the review page accepts or rejects, and the 14-day expiry leaves the glossary queue alone.
APPROVAL_REASON = "awaiting-approval"


def approval_required() -> bool:
    return os.environ.get("GLOSSARY_APPROVAL", "").strip().lower() in ("1", "true", "yes", "on")


def proposal(canonical: str, **evidence) -> dict:
    """A queued proposal awaiting a person: ``canonical`` is what accepting it writes."""
    return {"reason": APPROVAL_REASON, "canonical": canonical, **{k: v for k, v in evidence.items() if v is not None}}


def ordinary_words() -> set[str]:
    """The word list's entries that are spelled in LOWERCASE -- ordinary words, as opposed to proper names.

    is_english() lowercases the whole list, which is right for the fuzzy path (a name the dictionary also knows must not be
    rewritten) but loses the one signal that separates 'castle' from 'Hancock': the production list (wamerican) spells proper
    names capitalised and ordinary words lowercase. This keeps the original case and returns only the lowercase entries
    (bundled list included; entries with an apostrophe dropped, as in _read_words)."""
    global _ORDINARY, _ORDINARY_STATUS
    if _ORDINARY is None:
        bundled, listed = _read_lowercase_entries(_BUNDLED), _read_lowercase_entries(WORDLIST_PATH)
        _ORDINARY = (bundled or set()) | (listed or set())
        _ORDINARY_STATUS = "ok" if listed is not None else "missing"
        if listed is None:
            # Loud once, because the guard degrades quietly otherwise: on the 228-word bundled list it blocks 6 of 119 wrong
            # writes instead of 99, and the report would look healthy.
            print(
                f"word list {WORDLIST_PATH} unreadable: the common-word guard uses the {len(_ORDINARY)}-word bundled list "
                "(install wamerican or set WORDLIST_PATH)",
                flush=True,
            )
    return _ORDINARY


def is_ordinary_word(token: str) -> bool:
    """True if the list spells ``token`` (any case) as a lowercase word: 'castle', 'Castle' yes; 'Hancock' no."""
    core = token or ""
    lo, hi = 0, len(core)
    while lo < hi and not core[lo].isalpha():
        lo += 1  # 'castle!', '(castle)', curly quotes: leading and trailing non-letters are not part of the word
    while hi > lo and not core[hi - 1].isalpha():
        hi -= 1
    core = core[lo:hi]
    return bool(core) and core.lower() in ordinary_words()


def is_english(token: str) -> bool:
    """True if the bare token is a real English word (so the fuzzy must not rewrite it)."""
    return token.lower() in _load_words()


def load_dict(cfg: dict) -> dict:
    """Normalize a raw glossary dict into the views every consumer reads.

    ``terms.normalize`` supplies ``names``/``phrases`` deduplicated -- a repeated name, a name
    that is already a phrase, and a multi-word name (which the per-token tiers can never match and
    ``phrases`` already carries) are the only strings it moves, and it moves them to a list that
    still carries them, so the union a prompt or a corrector sees is unchanged. The registry fields
    (``terms``/``kinds``/``forms``/``status``) are passed through for the doctor, the editor and the
    coverage report; no consumer is required to read them.
    """
    reg = terms.normalize(cfg)
    token_fixes, phrase_fixes = {}, {}
    for k, v in reg["fixes"].items():
        key = str(k).lower()
        (phrase_fixes if " " in key else token_fixes)[key] = v
    return {
        "show": cfg.get("show", ""),
        "names": reg["names"],
        "phrases": reg["phrases"],
        "terms": reg["terms"],
        "kinds": reg["kinds"],
        "inferred": reg["inferred"],
        "forms": reg["forms"],
        "status": reg["status"],
        "excluded": reg["excluded"],
        "token_fixes": token_fixes,
        "phrase_fixes": phrase_fixes,
        "initial_prompt": cfg.get("initial_prompt") or "",
        # A2: whether this show's copies lack a fansub reference track, so repair may
        # run unanchored. Normalised here because load_dict drops every key it does not
        # name, so a field absent from this dict never reaches repair.skips_unanchored.
        "unanchored_repair": bool(cfg.get("unanchored_repair")),
        # Bug fix, S-16: this dict used to have no arc_tags/episode_tags key at all, so
        # repair.py's gloss = glossary_for(video) -> glossary.load(path) -> load_dict(...)
        # chain could never deliver a populated arc_tags to _glossary_terms, regardless
        # of what the glossary JSON file on disk held -- every existing arc-tag test
        # hand-built its gloss dict with arc_tags set directly, bypassing load_dict, so
        # this was never caught.
        "arc_tags": dict(cfg.get("arc_tags") or {}),
        "episode_tags": dict(cfg.get("episode_tags") or {}),
    }


def load(path: str) -> dict:
    """Load a glossary JSON file via load_dict. Missing/blank -> empty (no-op) glossary."""
    if path and os.path.exists(path):
        try:
            return load_dict(json.load(open(path)))
        except Exception as e:  # noqa: BLE001
            print("glossary load failed:", path, e, flush=True)
    return load_dict({})


def tag_names_by_arc(gloss: dict, arc: str, arc_titles: set) -> int:
    """Tag this glossary's names with an arc they belong to. Returns how many were tagged.

    S-11. The tag is a SET of arcs, not one season, and it comes from wiki MEMBERSHIP
    rather than from which season's transcript happened to produce the name. Recording a
    single "the season that acquired it" contradicts the cross-arc case the spec already
    documents: Caesar Clown is a Punk Hazard antagonist who appears in Dressrosa, so a
    single-valued tag would demote him in one of the two arcs he is genuinely in.

    Matching is on the REDUCED form, so the glossary's short name matches the wiki's full
    title -- `Doflamingo` against `Donquixote Doflamingo`, `Luffy` against
    `Monkey D. Luffy`. A name the arc does not contain is left UNTAGGED rather than tagged
    falsely: untagged defaults IN at the consumer, whereas a wrong tag actively demotes a
    name in the arcs where it belongs.

    An empty ``arc_titles`` changes nothing. That is the [S-7] path -- an arc that would
    not resolve must not be able to clear tags that other arcs established."""
    if not arc_titles:
        return 0
    # Index the whole title AND each of its words, so a glossary short name matches a
    # fuller wiki title from either end: `Caesar` -> `Caesar Clown`, `Doflamingo` ->
    # `Donquixote Doflamingo`, `Luffy` -> `Monkey D. Luffy`. Words shorter than
    # MIN_FUZZY_LEN are skipped for the same reason the fuzzy tier skips them -- `D.` in
    # `Monkey D. Luffy` would match anything.
    reduced = set()
    for t in arc_titles:
        reduced.add(re.sub(r"[^a-z0-9]", "", t.lower()))
        for word in t.split():
            w = re.sub(r"[^a-z0-9]", "", word.lower())
            if len(w) >= MIN_FUZZY_LEN:
                reduced.add(w)
    tags = gloss.setdefault("arc_tags", {})
    tagged = 0
    for name in gloss.get("names") or []:
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        if not key or key not in reduced:
            continue
        arcs = tags.setdefault(name.lower(), [])
        if arc not in arcs:
            arcs.append(arc)
            arcs.sort()
        tagged += 1
    return tagged


def add_episode_tag(gloss: dict, term: str, episode_keys) -> None:
    """Record which episode(s) an ACQUIRED term's canonical came from [S-9]. Unlike
    tag_names_by_arc, this does not discover membership -- the caller already knows
    exactly which episodes produced this proposal. Keyed on the term AS PASSED:
    callers must pass the canonical spelling, since that is what
    repair._glossary_terms iterates via token_fixes/phrase_fixes' values, not the
    harvested variant."""
    if not episode_keys:
        return
    tags = gloss.setdefault("episode_tags", {})
    existing = set(tags.get(term.lower(), []))
    tags[term.lower()] = sorted(existing | set(episode_keys))


_SOURCE_EPISODES_RE = re.compile(r"Covers anime episode\(s\):\s*([^\n<]+)")


def source_episodes(nfo_path: str) -> list[int]:
    """Absolute source-episode numbers from a re-cut show's per-episode .nfo, e.g.
    "Covers anime episode(s): 628 - 631" -> [628, 629, 630, 631]. Handles the range,
    comma and single forms, and mixes of them.

    Regex-only, no XML parser and a size-capped read -- .nfo files are untrusted
    third-party input, matching arc_for's precedent below. [] on any absence or
    malformed line; never raises."""
    try:
        with open(nfo_path, encoding="utf-8", errors="replace") as f:
            text = f.read(64 * 1024)
    except OSError:
        return []
    m = _SOURCE_EPISODES_RE.search(text)
    if not m:
        return []
    out: list[int] = []
    for part in m.group(1).split(","):
        part = part.strip()
        if not part:
            continue
        rng = re.match(r"^(\d+)\s*-\s*(\d+)$", part)
        if rng:
            lo, hi = int(rng.group(1)), int(rng.group(2))
            if lo <= hi:
                out.extend(range(lo, hi + 1))
            continue
        if part.isdigit():
            out.append(int(part))
    return out


def arc_for(video_path: str) -> str | None:
    """The arc name for an episode, from its season's ``season.nfo`` ``<title>``.

    Plex, Jellyfin and Sonarr already write this file, so the mapping costs nothing to
    obtain: verified 2026-08-26 across all 35 One Pace seasons, where Season 31 reads
    ``<title>Dressrosa</title>``.

    Returns None for anything it cannot answer -- no file, no title, unparseable content.
    Most of the library has no ``season.nfo`` at all, so absence is the COMMON case and not
    an error; the caller falls back to unweighted terms. A metadata file this pipeline does
    not own must never be able to fail an episode, which is why every failure returns None
    rather than raising.

    Read with a regex rather than an XML parser ON PURPOSE. `.nfo` files ship inside
    downloaded releases, so this is untrusted third-party input, and `xml.etree` is an XXE
    and entity-expansion surface (the security gate blocks it outright). The file has one
    fixed shape and one field is wanted from it, so a parser buys nothing and costs an
    attack surface plus a dependency. Size-capped for the same reason: a crafted `.nfo`
    must not be able to read a gigabyte into memory."""
    nfo = os.path.join(os.path.dirname(os.path.abspath(video_path)), "season.nfo")
    try:
        with open(nfo, encoding="utf-8", errors="ignore") as f:
            head = f.read(64 * 1024)
    except OSError:
        return None
    m = re.search(r"<title>(.*?)</title>", head, re.S | re.I)
    return (m.group(1).strip() or None) if m else None


def prompt_for(gloss: dict, show: str = "") -> str:
    """The exact ``initial_prompt`` this glossary and show hand whisper.

    ONE derivation, used both by generate.load_glossary() when transcribing and by
    stale_tier() when deciding whether a stored transcript is still current. Two copies
    would drift, and the drift would read as "the prompt changed" on every episode of
    every show -- a permanent, silent GPU queue.

    ``show`` (generate's SHOW_NAME) wins over the glossary's own ``show`` key, matching
    load_glossary()'s precedence."""
    show = show or gloss.get("show", "")
    return gloss.get("initial_prompt") or (
        f"This is {show}, a Japanese anime (English dub). Transcribe the spoken English accurately, with natural punctuation."
        if show
        else "Japanese anime, English dub. Transcribe the spoken English accurately, with natural punctuation."
    )


def stale_tier(stored_prompt: str | None, gloss: dict, show: str = "") -> str | None:
    """``"transcribe"`` if this glossary would now hand whisper a DIFFERENT prompt than
    the one that produced the stored transcript, else ``None``.

    The glossary reaches the decoder by exactly one route -- ``initial_prompt`` -- so
    that string is the whole test. Everything else a glossary drives (``names``,
    ``hard_fixes`` -> token/phrase fixes) is consumed by correct() at card level, long
    after the words exist, and is therefore CPU work on the text tier.

    This is why the comparison is on the prompt STRING and not on a hash of the glossary
    file: mine_glossary.py appends hard_fixes on every sweep of a watched show, so a file
    hash would mark every episode of that show transcription-stale for work that changed
    nothing about audio -> words -- re-queueing a whole series for the GPU.

    No stored prompt means no evidence the transcript matches this glossary, so it counts
    as stale: unknown provenance is not evidence of freshness."""
    if not stored_prompt:
        return "transcribe"
    return "transcribe" if stored_prompt != prompt_for(gloss, show) else None


def _one_indel(a: str, b: str) -> bool:
    """True if a and b differ by exactly one inserted/deleted char (e.g. along/arlong,
    frank/franky). Corrected only when ONE_INDEL_AUTOFIX is on, behind the English-word gate."""
    if abs(len(a) - len(b)) != 1:
        return False
    short, lng = (a, b) if len(a) < len(b) else (b, a)
    return any(lng[:i] + lng[i + 1 :] == short for i in range(len(lng)))


_TOKEN_RE = re.compile(r"^([^\w']*)([\w'][\w'-]*?)([^\w']*)$")

# Possessive suffixes a token hard_fix must survive (P18). When ASR hears a name wrong the
# apostrophe belongs to the TOKEN -- "Freeran's" -- so the exact-token map keyed on
# "freeran" never matched, and Frieren S01E27 shipped three such tokens while the same run
# corrected 16 "Frieren" and 4 "Serie". These four forms only: no stemming, and no bare
# plural ("Freerans" stays put -- a plural is not what the map was curated for).
#
# A separate pattern rather than more characters in _TOKEN_RE, because the curly apostrophe
# is not \w: "Freeran's" would otherwise split into core "Freeran" + post "'s" (fine) while
# "Freeran\u2019s" matches NOTHING, so the token comes back untouched. Widening _TOKEN_RE
# would also hand every "don\u2019t" to name_suspect() as an unknown capitalised proper noun,
# which is a repair-queue change this fix has no business making.
_POSSESSIVE_RE = re.compile(r"^([^\w'\u2019]*)([^\W\d_][\w-]*)(['\u2019]s|s['\u2019])([^\w'\u2019]*)$")


def _phonetic_match(token: str, names: list[str], min_code: int | None = None) -> str | None:
    """Tier 4 (V2 A4): match ``token`` to a glossary name by Metaphone code when the
    guarded-fuzzy tier (edit-distance based) misses -- e.g. "spondum" -> "Spandam",
    where the letters diverge enough to fail the fuzzy cutoff but the phonetics don't
    (both -> Metaphone "SPNTM"). Recall for far mishears without a curated hard_fix.

    Callers are expected to have already applied the English-word gate (``is_english``)
    to ``token`` -- this function does not re-check it, so it must never be called on a
    known English word (see ``_fix_token``, which gates before reaching any tier).

    Returns None (no-op) if ``jellyfish`` isn't installed -- the try/except ImportError
    at module load degrades this whole tier away gracefully."""
    if jellyfish is None or not names:
        return None
    code = jellyfish.metaphone(token)
    if len(code) < (MIN_PHONETIC_CODE_LEN if min_code is None else min_code):
        return None
    for nm in names:
        if jellyfish.metaphone(nm) == code:
            return nm
    return None


def _unique_indel(token: str, names: list[str]) -> str | None:
    """Require one insertion/deletion candidate and no equally close substitution."""
    winner = None
    for name in names:
        if abs(len(name) - len(token)) > 1 or not name.isalpha():
            continue
        other = name.lower()
        if len(other) == len(token):
            if sum(a != b for a, b in zip(token, other)) == 1:
                return None
        elif _one_indel(token, other):
            if winner is not None and name != winner:
                return None
            winner = name
    return winner


def _unique_substitution(token: str, names: list[str]) -> str | None:
    """The single glossary name one edit from ``token`` (substitution, insertion or deletion).

    The guarded-fuzzy tier's ratio cutoff is a proportion, so it refuses a one-letter
    substitution on a short name (0.80 at five letters, 0.83 at six, against 0.95/0.90) —
    measured on the gold set, 349 of the 702 near-miss names were refused by it. The
    safety is the one the indel tier already uses: a token one edit from two different
    names cannot say which, so it is left alone."""
    hits = {name for name in names if name.isalpha() and _one_edit(token, name.lower())}
    return hits.pop() if len(hits) == 1 else None


def _one_edit(a: str, b: str) -> bool:
    """Exactly one substitution at equal length, or exactly one inserted/deleted char."""
    if a == b:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    return _one_indel(a, b)


def _fix_token(tok: str, names: list[str], token_fixes: dict) -> tuple[str, int]:
    m = _TOKEN_RE.match(tok)
    pre, core, post = m.groups() if m else ("", "", "")
    low = core.lower()
    # Exact-token first, unchanged: a map key that already spells the whole token keeps
    # winning over the possessive reading of it.
    if low and low in token_fixes:
        return pre + token_fixes[low] + post, 1
    pm = _POSSESSIVE_RE.match(tok)
    if pm:
        p_pre, stem, suffix, p_post = pm.groups()
        fixed = token_fixes.get(stem.lower())
        if fixed is not None:
            return p_pre + fixed + suffix + p_post, 1
        # Reuse the same English and known-name guards on a bare singular stem.
        # The stem contains no apostrophes, so this cannot recurse again.
        if suffix.endswith("s") and stem.isalpha() and stem[0].isupper() and _can_expand_matches():
            candidate, changed = _fix_token(stem, names, {})
            if changed:
                return p_pre + candidate + suffix + p_post, 1
    if not m:
        return tok, 0
    if any(low == nm.lower() for nm in names):  # already a correct name -> leave
        return tok, 0
    if len(core) < MIN_FUZZY_LEN or "'" in core or is_english(low):
        return tok, 0
    cand = difflib.get_close_matches(core.title(), names, n=1, cutoff=fuzzy_cutoff(len(core)))
    if cand and cand[0].lower() != low and (ONE_INDEL_AUTOFIX or not _one_indel(low, cand[0].lower())):
        return pre + cand[0] + post, 1
    # A short (2-symbol) sound code only for a token written like a name.
    phon = _phonetic_match(low, names, MIN_PHONETIC_CODE_LEN_NAMELIKE if core[:1].isupper() else None)
    if phon and phon.lower() != low and (ONE_INDEL_AUTOFIX or not _one_indel(low, phon.lower())):
        # The fuzzy tier's one-letter rule applies here too: a one-letter insert/delete
        # ("spandm"/"Spandam") also Metaphones identically.
        return pre + phon + post, 1
    # Four-letter inputs are especially ambiguous. Keep the existing tiers for those.
    if ONE_INDEL_AUTOFIX and len(core) >= 5 and core.isalpha() and _can_expand_matches():
        # A token written like a name, one character from exactly one glossary name: the
        # ratio cutoff above refuses these on short names, and _unique_indel below only
        # covers insertions/deletions. Lowercase keeps the stricter tiers, like the
        # phonetic rule does.
        if core[:1].isupper():
            sub = _unique_substitution(low, names)
            if sub and sub.lower() != low:
                return pre + sub + post, 1
        unique = _unique_indel(low, names)
        if unique:
            return pre + unique + post, 1
    return tok, 0


MIN_REJOIN_LEN = 5
_SPLIT_FIRST_RE = re.compile(r"^([^\w']*)([^\W\d_]+)$")
_SPLIT_LAST_RE = re.compile(r"^([^\W\d_]+)((?:['’]s)?[^\w']*)$")


def _rejoin_targets(names: list[str]) -> dict[str, str]:
    """Lower-case spelling -> glossary spelling, for each single word of a glossary name the
    transcriber may write as two or three words ("full metal" for "Fullmetal")."""
    out: dict[str, str] = {}
    for name in names:
        for word in str(name).split():
            if len(word) >= MIN_REJOIN_LEN and word.isalpha() and not is_english(word.lower()):
                out.setdefault(word.lower(), word)
    return out


def rejoin_split_names(text: str, names: list[str]) -> tuple[str, int]:
    """Rejoin a glossary name the transcriber split into two or three words.

    Only an exact join fires: the parts, read together without spaces, must spell one word
    of a glossary name (five letters or more, not an English word). Punctuation may lead the
    first part and trail the last (a possessive included); none may sit between parts, so
    "full, metal" stays apart. Measured on the gold tuning set (2026-12-20): 359 joins,
    702 errors removed, no episode worse. The per-token tiers cannot do this, because each
    half on its own is an ordinary word or too short to match.
    """
    targets = _rejoin_targets(names)
    if not targets:
        return text, 0
    toks = text.split()
    out, i, n = [], 0, 0
    while i < len(toks):
        hit = None
        for k in (3, 2):
            if i + k > len(toks):
                continue
            first = _SPLIT_FIRST_RE.match(toks[i])
            last = _SPLIT_LAST_RE.match(toks[i + k - 1])
            mids = toks[i + 1 : i + k - 1]
            if not first or not last or not all(m.isalpha() for m in mids):
                continue
            word = (first.group(2) + "".join(mids) + last.group(1)).lower()
            if word in targets:
                hit = (k, first.group(1) + targets[word] + last.group(2))
                break
        if hit:
            out.append(hit[1])
            i += hit[0]
            n += 1
        else:
            out.append(toks[i])
            i += 1
    return (" ".join(out), n) if n else (text, 0)


# Joiners a token can carry a name across: a hyphen ("Divied-san"), the Unicode hyphens, an en or em dash ("Divied—wait").
_COMPOUND_SPLIT_RE = re.compile(r"([-\u2010\u2011\u2013\u2014])")


def _fix_compound(tok: str, token_fixes: dict) -> tuple[str, int]:
    """Exact token fixes inside a hyphenated or dash-joined token (#396).

    The publish gate finds a mishear wherever it stands between non-word characters, so it
    flags "Divied-san" and "Divied—wait." while the per-token tiers see one token and leave
    it: the correction lane could never clear such a finding and the episode parked for good.
    Only the curated exact map applies to the parts; the fuzzy and phonetic tiers do not, so
    no ordinary compound is guessed at."""
    parts = _COMPOUND_SPLIT_RE.split(tok)
    if len(parts) == 1:
        return tok, 0
    n = 0
    for i in range(0, len(parts), 2):
        if parts[i]:
            parts[i], ch = _fix_token(parts[i], [], token_fixes)
            n += ch
    return "".join(parts), n


def correct(text: str, gloss: dict) -> tuple[str, int]:
    """Apply the tiered correction to one line; return (corrected, n_changes)."""
    n = 0
    for key in sorted(gloss["phrase_fixes"], key=len, reverse=True):  # phrases first
        # A function replacement, not the value itself: a str is a re template, so a backslash or \g<0> in a
        # hard_fixes value (hand-edited or from the web editor) would raise or silently change the replacement.
        text, c = re.compile(r"\b" + re.escape(key) + r"\b", re.I).subn(lambda _m, v=gloss["phrase_fixes"][key]: v, text)
        n += c
    # Split names next: after curated phrase fixes (which win), before the per-token tiers.
    text, c = rejoin_split_names(text, gloss["names"])
    n += c
    out = []
    for tok in text.split():
        new, ch = _fix_token(tok, gloss["names"], gloss["token_fixes"])
        if not ch and gloss["token_fixes"]:
            new, ch = _fix_compound(tok, gloss["token_fixes"])
        out.append(new)
        n += ch
    return " ".join(out), n


def name_suspect(text: str, gloss: dict) -> bool:
    """True if the line likely contains a mis-spelled name (near a glossary name but not
    exact) or an unknown capitalized proper-noun-like token — a candidate for LLM repair."""
    names = gloss["names"]
    names_lower = {n.lower() for n in names}
    for tok in text.split():
        m = _TOKEN_RE.match(tok)
        if not m:
            continue
        core = m.group(2)
        low = core.lower()
        if len(core) < MIN_FUZZY_LEN or low in names_lower or is_english(low):
            continue
        if core[0].isupper():  # unknown proper noun
            return True
        if names and difflib.get_close_matches(core.title(), names, n=1, cutoff=0.78):
            return True  # lowercase near-name mishear
    return False
