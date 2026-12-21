"""Term identity: ``kind``, ``forms`` and ``status`` -- the vocabulary a glossary is built from.

A glossary today is four objects sharing one file: an ASR bias string, a corrector map, a term
list for the repair LLM, and a review ledger. They disagree because each stores the same concept
in a different shape:

* ``Asuka``, ``Sook`` and ``Soryu`` sit in ``names`` as if they were three people,
* ``Asuka Langley Soryu`` sits in ``phrases`` as the whole person,
* three ``hard_fixes`` entries re-spell the parts,
* and ``verified`` holds a fourth copy nothing reads.

Nothing in the file says those are one entity, so a rename means editing four fields and no
counter can tell "verified but unused" from "in service". The unit has to be the TERM, with the
lists derived from it.

This module is that layer, additively: it reads the three new keys when a glossary has them and
derives the same views a v2 file produces when it does not. ``glossary.load_dict`` calls
:func:`normalize`, so every consumer (``correct``, ``_glossary_terms``, the prompt builder, the
guards) sees the same deduplicated views without any of them changing.

Kinds decide behaviour, not just labels:

* ``honorific`` -- a common noun the dub capitalises at a sentence start. It must never enter the
  corrector or the prompt: ``senpai -> Sensei`` show-wide is exactly what "words are sacred"
  forbids, and Jujutsu Kaisen's live glossary carries that entry today.
* ``person``/``place``/``org``/``thing``/``technique`` -- the five kinds a prompt can name, so the
  model is told what it is looking at instead of being handed one undifferentiated list.
* ``unknown`` -- the default. Nothing is guessed into a kind that changes behaviour.

Statuses replace the ambiguous ``verified`` / ``known`` / ``flagged`` trio with one field per term:
``proposed`` (seen, not looked at), ``adjudicated`` (a model or a human judged the spelling against
the wiki, and the term was never heard in this library), ``in_service`` (the only status a runtime
consumer may use), ``flagged`` (a human said no), ``retired`` (was in service, removed).

The name ``adjudicated`` is deliberate, not a synonym for "correct": in a v2 file
``glossary_verify.apply_results`` appends every term it asked the model about -- including the ones
it answered "no-match" -- so the v2 field records that a question was ASKED, never that the spelling
is right. ``known`` is not an "already seen" list either: it is the REJECT list, spellings a human or
the pair model said to leave as spoken (a nickname, a distinct entity), deliberately kept out of
anchor evidence. Both v2 names mislead; the status map is where they get their real meaning.
"""

from __future__ import annotations

# Ordered: the order a prompt groups them in, most specific first.
KINDS = ("person", "place", "org", "thing", "technique", "honorific", "unknown")
# The only status a runtime consumer may put in front of a model or a corrector.
LIVE = "in_service"
# Statuses a consumer must never see, even while a stale list entry still names the term.
BURIED = ("flagged", "retired")
STATUSES = ("proposed", "adjudicated", LIVE, "flagged", "retired")

# Suffixes that name a place or an organisation strongly enough to classify without a model.
_PLACE_TAIL = (
    "city",
    "town",
    "village",
    "station",
    "island",
    "academy",
    "school",
    "tower",
    "castle",
    "palace",
    "temple",
    "shrine",
    "forest",
    "mountain",
    "river",
    "sea",
    "ocean",
    "district",
    "ward",
    "prefecture",
    "country",
    "kingdom",
    "empire",
    "realm",
    "world",
    "street",
    "avenue",
    "park",
    "bridge",
    "gate",
    "port",
    "harbor",
    "harbour",
    "prison",
    "hospital",
    "headquarters",
    "base",
    "camp",
)
_ORG_TAIL = (
    "corps",
    "company",
    "agency",
    "bureau",
    "guild",
    "order",
    "clan",
    "family",
    "army",
    "navy",
    "fleet",
    "division",
    "brigade",
    "squad",
    "unit",
    "team",
    "organization",
    "organisation",
    "association",
    "society",
    "institute",
    "institution",
    "council",
    "committee",
    "department",
    "ministry",
    "government",
    "party",
    "union",
    "syndicate",
    "cartel",
    "mafia",
    "yakuza",
)
_TECH_TAIL = (
    "style",
    "form",
    "art",
    "technique",
    "breathing",
    "jutsu",
    "spell",
    "magic",
    "ritual",
    "curse",
    "domain",
    "expansion",
    "stance",
    "kata",
    "slash",
)
# Titles and rank words the dub capitalises because they sit at the front of a name.
_HONORIFIC = frozenset(
    """
    senpai sempai sensei san sama kun chan dono senchou captain capt sir madam maam mister missus miss
    mr mrs ms dr doctor professor prof lord lady king queen prince princess emperor empress master
    mistress boss chief sergeant sarge lieutenant captain commander general admiral officer detective
    inspector doctor nurse teacher principal president chairman counsel attorney
    """.split()
)


def fold(term: str | None) -> str:
    """The registry key for a term: whitespace-collapsed, casefolded. Unicode-safe, unlike .lower()."""
    return " ".join((term or "").split()).casefold()


def _words(term: str) -> list[str]:
    return [w.strip("\"'()[]{}.,!?;:").casefold() for w in (term or "").split() if w.strip()]


def classify(canonical: str, recorded: str | None = None) -> str:
    """Best kind for ``canonical`` with no model in the loop. Conservative by design: an
    unrecognised shape is ``unknown``, never a guess that changes a prompt or a guard.

    ``recorded`` is a kind already on file (a wiki infobox, a human edit); it wins.
    """
    if recorded in KINDS:
        return recorded
    term = (canonical or "").strip()
    if not term:
        return "unknown"
    words = _words(term)
    if len(words) == 1 and words[0] in _HONORIFIC:
        return "honorific"
    # An acronym: NERV, SEELE, MAGI, LCL. All-alpha only: EVA-01 is a designation, not an org.
    if term.isalpha() and len(term) >= 3 and term.upper() == term:
        return "org"
    last = words[-1] if words else ""
    if last in _PLACE_TAIL:
        return "place"
    if last in _ORG_TAIL:
        return "org"
    if last in _TECH_TAIL:
        return "technique"
    # A numbered designation (EVA-01, Tokyo-3, Unit 01) is a machine OR a place, and nothing on
    # the string decides which. `unknown` keeps the record honest; the batched classifier or a
    # human in the editor supplies the kind. Guessing here would put a place in the Things group
    # of a prompt with no evidence behind it.
    return "unknown"


def normalize(cfg: dict) -> dict:
    """The registry view of a raw glossary dict: terms, kinds, forms, statuses and the derived lists.

    Accepts a v2 file (``names``/``phrases``/``hard_fixes`` only) unchanged -- the three new keys
    are optional, and an absent one means the v2 behaviour, never a defaulted guess.

    Derived lists keep every string a v2 file would have offered. Deduplication removes only
    *repeats*: a case-insensitive duplicate inside ``names``, a name that is also a phrase, and a
    multi-word name (which the per-token tiers can never match, and which ``phrases`` already
    carries). Nothing is dropped for being in the wrong list without being present in the right one.

    The one exception is a RECORDED status of ``flagged`` or ``retired``: a term a human or the
    policy buried stops reaching the corrector, the guards and the repair list, even while a stale
    ``names`` entry still exists. That is the whole point of the status -- today a rejected term
    stays correctable until somebody hand-edits the list, which is why `glossary_audit` exists.
    """
    raw_names = [str(n) for n in (cfg.get("names") or []) if str(n).strip()]
    raw_phrases = [str(p) for p in (cfg.get("phrases") or []) if str(p).strip()]
    fixes = {str(k): v for k, v in (cfg.get("hard_fixes") or {}).items()}

    # RECORDED kinds drive behaviour; a merely inferred one is reported, never acted on. Inferring
    # "Sensei" as an honorific and silently dropping it from the corrector would change a live
    # show's output on an upgrade nobody reviewed, so the inference waits for `--migrate` or a
    # human in the editor.
    kinds = {fold(k): v for k, v in (cfg.get("kinds") or {}).items() if v in KINDS}
    statuses = {fold(k): v for k, v in (cfg.get("status") or {}).items() if v in STATUSES}
    # Only a RECORDED status buries a term. `flagged` is deliberately NOT read here: measured on the
    # 80 glossaries on hand, 25 carry flagged entries that are still live names (jinshi, kagura,
    # tamayo), because the queue holds review work, not verdicts. Hiding on that evidence would stop
    # correcting real characters show-wide on an upgrade nobody approved.
    blocked = {key for key, value in statuses.items() if value in BURIED}
    forms_in = cfg.get("forms") or {}
    forms = {}
    for k, v in forms_in.items():
        vals = [str(x) for x in v] if isinstance(v, (list, tuple)) else [str(v)]
        forms[fold(k)] = [x for x in vals if x.strip()]

    # A term recorded only through kinds/forms/status still exists (the registry is the identity).
    declared = {fold(n) for n in raw_names} | {fold(p) for p in raw_phrases}
    declared |= set(kinds) | set(statuses)
    originals: dict[str, str] = {}
    for text in raw_names + raw_phrases:
        originals.setdefault(fold(text), text)
    inferred = {key: classify(originals.get(key, key)) for key in declared if key not in kinds}
    inferred = {k: v for k, v in inferred.items() if v != "unknown"}

    phrases, seen_phrases = [], set()
    for p in raw_phrases:
        key = fold(p)
        if key and key not in seen_phrases and key not in blocked:
            seen_phrases.add(key)
            phrases.append(p)

    names, seen_names = [], set()
    promoted = 0
    for n in raw_names:
        key = fold(n)
        if not key or key in seen_names or key in blocked:
            continue
        if len(key.split()) > 1:  # multi-word: the token tiers can never match it
            promoted += 1
            if key not in seen_phrases:
                seen_phrases.add(key)
                phrases.append(n)
            continue
        if key in seen_phrases:  # already carried by phrases; the LLM list dedupes anyway
            continue
        if kinds.get(key) == "honorific":  # a common noun must not be corrected or prompted
            continue
        seen_names.add(key)
        names.append(n)

    # A fix whose CANONICAL is buried is dropped with its term: keeping "zolo -> Zoro" alive after
    # Zoro is retired would resurrect exactly what was retired. A buried VARIANT keeps its fix:
    # retiring the misheard "Zolo" is precisely the case where "zolo -> Zoro" must go on working.
    fixes = {k: v for k, v in fixes.items() if fold(str(v)) not in blocked}

    live = set(seen_names) | seen_phrases
    for v in fixes.values():
        if str(v).strip():
            live.add(fold(str(v)))
    statuses = {
        key: statuses.get(key) or ("flagged" if key in {fold(f) for f in (cfg.get("flagged") or {})} else "in_service")
        for key in live
    }

    return {
        "terms": {k: {"canonical": k, "kind": kinds.get(k, inferred.get(k, "unknown"))} for k in sorted(live)},
        "kinds": kinds,
        "inferred": inferred,
        "forms": forms,
        "status": statuses,
        "fixes": fixes,
        "excluded": sorted(blocked),
        "names": names,
        "phrases": phrases,
        "promoted_to_phrases": promoted,
        "declared": sorted(declared),
    }


def kind_of(kinds: dict, term: str) -> str:
    """The recorded kind of ``term``, or ``unknown``. Case/whitespace-insensitive."""
    return (kinds or {}).get(fold(term), "unknown")


def is_correctable(term: str, kinds: dict) -> bool:
    """False for a term a corrector must never rewrite: an honorific is ordinary speech."""
    return kind_of(kinds, term) != "honorific"


def forms_for(forms: dict, canonical: str) -> list[str]:
    """Every spelling recorded for ``canonical``, itself included, order preserved, deduped."""
    key = fold(canonical)
    out = [canonical]
    seen = {key}
    for f in (forms or {}).get(key) or []:
        k = fold(f)
        if k and k not in seen:
            seen.add(k)
            out.append(f)
    return out


def status_map(cfg: dict, in_service: set[str], flagged: set[str]) -> dict:
    """The status of every term a file knows about, for a migration or a coverage report.

    ``in_service`` is the derived live set (names, phrases, hard_fixes values) as ``fold`` keys.
    A term named only in ``verified`` is coverage, not service -- that distinction is the whole
    point: 30 of the 127 glossaries on hand carry verified terms the pipeline never sees. It is also
    not evidence of correctness: ``apply_results`` records every adjudication, no-match included, so
    this list answers "was this term asked about?" and nothing more.
    """
    statuses = {fold(k): v for k, v in (cfg.get("status") or {}).items() if v in STATUSES}
    out = {}
    for term in (cfg.get("names") or []) + (cfg.get("phrases") or []):
        out[fold(str(term))] = statuses.get(fold(str(term))) or LIVE
    for value in (cfg.get("hard_fixes") or {}).values():
        out.setdefault(fold(str(value)), LIVE)
    for term in cfg.get("verified") or []:
        key = fold(str(term))
        out.setdefault(key, "adjudicated")
    for term in cfg.get("known") or []:
        out.setdefault(fold(str(term)), "proposed")
    # The review queue is WORK, not a verdict: a queued term that is still in the lists stays in
    # service. Writing "flagged" over it would bury a live name the moment the migration runs (25
    # of 80 glossaries queue live names: jinshi, kagura, tamayo). Only a term nothing else names
    # takes the queue's word.
    for term in flagged:
        out.setdefault(fold(str(term)), "flagged")
    # A recorded status is a verdict and always survives, including for a term no list names any
    # more (a retired misspelling whose fix is the only thing left of it).
    out.update(statuses)
    return dict(sorted(out.items()))


def coverage(cfg: dict) -> dict:
    """Counts per kind and status -- what a reviewer needs to see instead of two shadow lists."""
    reg = normalize(cfg)
    by_kind: dict[str, int] = {}
    for meta in reg["terms"].values():
        by_kind[meta["kind"]] = by_kind.get(meta["kind"], 0) + 1
    by_status: dict[str, int] = {}
    for status in reg["status"].values():
        by_status[status] = by_status.get(status, 0) + 1
    verified = {fold(str(t)) for t in cfg.get("verified") or []}
    return {
        "by_kind": dict(sorted(by_kind.items())),
        "by_status": dict(sorted(by_status.items())),
        "in_service": sum(1 for s in reg["status"].values() if s == LIVE),
        "excluded_from_runtime": len(reg["excluded"]),
        "verified": len(verified),
        "verified_not_in_service": len({t for t in verified if t not in reg["status"] or reg["status"][t] != LIVE}),
    }


def migrate(cfg: dict) -> tuple[dict, dict]:
    """Return (v3 copy, report). Additive: every v2 key survives untouched, so a rollback is a
    checkout. ``kinds``/``forms``/``status`` are written; ``names``/``phrases``/``hard_fixes`` are
    rewritten only by the dedup rules ``normalize`` already applies, which keep every string.
    """
    import json as _json

    out = _json.loads(_json.dumps(cfg))
    before = coverage(out)
    reg = normalize(out)

    kinds = dict(out.get("kinds") or {})
    for key, meta in reg["terms"].items():
        kinds.setdefault(key, meta["kind"])

    # A case-only hard_fix ("shinji" -> "Shinji") is a FORM of the term, not a mishear: record it
    # as a form so the fix keeps working while the file stops looking like 57 edit decisions.
    forms = {fold(k): list(v) for k, v in (out.get("forms") or {}).items()}
    for key, value in (out.get("hard_fixes") or {}).items():
        low_key, text = fold(str(key)), str(value)
        if low_key == fold(text):
            forms.setdefault(fold(text), [])
            if text not in forms[fold(text)]:
                forms[fold(text)].append(text)

    out["names"] = reg["names"]
    out["phrases"] = reg["phrases"]
    out["kinds"] = dict(sorted(kinds.items()))
    if forms:
        out["forms"] = dict(sorted(forms.items()))
    in_service = {fold(n) for n in reg["names"]} | {fold(p) for p in reg["phrases"]}
    in_service |= {fold(str(v)) for v in (out.get("hard_fixes") or {}).values()}
    flagged = set(out.get("flagged") or {})
    out["status"] = status_map(out, in_service, flagged)
    out["schema"] = 3
    return out, {"before": before, "after": coverage(out), "promoted_to_phrases": reg["promoted_to_phrases"]}


# --- the batched classifier (decision: a model names the kind, the editor can overrule) ---------

KIND_HELP = (
    "person = a character: given name, surname or full name (Shinji, Asuka Langley Soryu).\n"
    "place = a location (Tokyo-3, the GeoFront).\n"
    "org = an organisation, corps, clan, army, agency or faction (NERV, SEELE, the Survey Corps).\n"
    "thing = an object, machine, weapon, artifact or creature (EVA-01, Prog Knife, AT Field, LCL).\n"
    "technique = a named move, spell, style or form (Domain Expansion, Water Breathing).\n"
    "honorific = a title or rank a dub capitalises at the front of a name (senpai, sensei, captain)."
)


def kind_prompt(terms_in: list[str], show: str = "") -> str:
    """One batched request: name the kind of every term, one per line.

    A list, not JSON: the repair and verify prompts in this pipeline already speak numbered lines
    and the models answer them reliably; a JSON object invites prose, quoting and truncation. One
    term per line also means a malformed answer loses one term instead of the whole reply.
    """
    listing = "\n".join(f"- {t}" for t in terms_in)
    return (
        f"Classify each English-dub name or term from the anime {show or 'this show'}. "
        "Answer with one line per input, in the same order, as NAME: KIND. No other text.\n"
        f"{KIND_HELP}\n"
        "Use unknown when the term alone does not decide it.\n\n"
        f"{listing}"
    )


def parse_kinds(reply: str, candidates: list[str]) -> dict:
    """``{fold(term): kind}`` from a ``NAME: KIND`` reply. Unparsed lines and invalid kinds are
    dropped, never guessed: an unanswered term stays unknown, which is the safe state."""
    by_fold = {fold(t): t for t in candidates}
    out: dict[str, str] = {}
    for line in (reply or "").splitlines():
        line = line.strip().lstrip("-*•").strip()
        if ":" not in line:
            continue
        name, _, kind = line.rpartition(":")
        key = fold(name)
        if kind.strip().casefold() in KINDS and key in by_fold:
            out[key] = kind.strip().casefold()
    return out


def classify_terms(terms_in: list[str], show: str = "", llm=None, batch: int = 40) -> tuple[dict, list]:
    """Classify ``terms_in`` in batches. Returns ``({fold(term): kind}, unanswered_terms)``.

    ``llm`` is a callable taking one prompt and returning the model's text; the CLI passes the
    pipeline's own ``common.llm_chat`` with the verify stage's settings, and a test passes a fake.
    A term the model does not answer for stays ``unknown`` and is returned in ``unanswered`` so a
    reviewer sees what the pass could not name instead of assuming it was answered.
    """
    if llm is None:
        raise ValueError("classify_terms needs an llm callable; the CLI supplies the verify backend")
    kinds: dict[str, str] = {}
    unanswered: list[str] = []
    queue = [str(t) for t in terms_in if str(t).strip()]
    for start in range(0, len(queue), max(1, batch)):
        chunk = queue[start : start + max(1, batch)]
        reply = llm(kind_prompt(chunk, show)) or ""
        got = parse_kinds(reply, chunk)
        kinds.update(got)
        unanswered.extend(t for t in chunk if fold(t) not in got)
    return kinds, unanswered
