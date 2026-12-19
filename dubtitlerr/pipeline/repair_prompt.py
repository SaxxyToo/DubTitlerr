"""What the model is shown: the prompt, and the glossary terms that go into it.

The prompt is the contract between this stage and every backend model. It carries the ASR line,
the fansub reference (windowed to ``REF_WINDOW_CAP`` characters by ``repair_reference``), the
glossary's known names for the show and arc, and the rules the guard chain will enforce -- so a
model that follows it is not later refused for something it was never told.
"""

import os

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline.guards.names import _keep_name_parts

GLOSSARY_DIR = os.environ.get("GLOSSARY_DIR", "/config/glossaries")


def glossary_for(path, gloss_dir=GLOSSARY_DIR):
    """Resolve the show glossary for an episode by walking up to the first ancestor
    directory that has a matching <Show>.json in the glossary dir; else a no-op glossary.

    The returned dict carries ``glossary_id``, the glossary file's stem. The review UI lists
    shows by that name, so per-show state recorded here lands on the row the operator sees
    even when the file's ``show`` field is a display title ("Frieren: Beyond Journey's End"
    for the folder "Frieren Beyond Journey's End (2023) {tvdb-424536}").
    """
    d = os.path.dirname(os.path.abspath(path))
    while d and d != os.path.dirname(d):
        gp = os.path.join(gloss_dir, os.path.basename(d) + ".json")
        if os.path.exists(gp):
            cfg = glossary.load(gp)
            cfg["glossary_id"] = os.path.splitext(os.path.basename(gp))[0]
            return cfg
        d = os.path.dirname(d)
    return glossary.load("")


def _glossary_terms(gloss, arc=None, episode=None):
    """The reference-spelling list for the prompt, current episode first, then arc.

    S-13: the cap below is not cosmetic -- measured 2026-08-26 on the live One Pace
    glossary, 1000 chars holds 110 of 140 terms and silently drops 30, `Nico Robin` and
    `Rob Lucci` among them. Whatever sorts last is simply never shown to the model, so the
    order decides which names it can verify against.

    Weighting REORDERS; it never filters. Dropping an out-of-arc name would make things
    worse, not better: a name absent from the list reads to the model as unrecognised, and
    the documented failure (`Oimo` -> `Zoro`) is exactly a valid name being "corrected"
    into a listed one. Every term still fitting the cap is still offered -- the arc's names
    just get first claim on the budget.

    A term in several arcs is prioritised in all of them, so a recurring character is never
    demoted in an arc he genuinely appears in. With no arc, or a glossary carrying no tags
    -- which is every glossary in the library today -- the order is exactly as before.

    [S-9/S-10]: `episode` adds a THIRD, higher tier ahead of the arc tier, populated from
    `episode_tags`. Deliberately asymmetric versus the arc tier: an episode-UNTAGGED term
    is NOT defaulted into the episode-first tier the way an arc-untagged term defaults into
    the arc tier -- it simply falls through to the (unchanged) arc-tier logic below, which
    still applies its own untagged-defaults-IN rule. This is what keeps `episode=None`
    byte-identical to today's 2-tier behaviour: with no episode tier ever populated, the
    rest of the function runs exactly as it did before this parameter existed."""
    terms = list(gloss["names"]) + list(gloss["phrases"])
    terms += list(gloss["token_fixes"].values()) + list(gloss["phrase_fixes"].values())
    seen, out = set(), []
    for t in terms:  # de-dup, preserve order
        if t not in seen:
            seen.add(t)
            out.append(t)
    episode_tags = gloss.get("episode_tags") or {}
    episode_first = []
    if episode and episode_tags:
        episode_first = [t for t in out if episode in (episode_tags.get(t.lower()) or ())]
    episode_first_set = set(episode_first)
    remaining = [t for t in out if t not in episode_first_set]
    tags = gloss.get("arc_tags") or {}
    if arc and tags:
        # stable partition: in-arc terms keep their relative order, then the rest
        # An UNTAGGED name defaults IN. The 92 names already in the library predate
        # tagging; reading "no tags" as "not this arc" would demote the whole existing
        # glossary behind a handful of newly tagged ones, making the first weighted run a
        # strict subset of what the model already had. Only a name KNOWN to belong to other
        # arcs is demoted.
        in_arc = [t for t in remaining if arc in (tags.get(t.lower()) or (arc,))]
        arc_first = in_arc
    else:
        arc_first = []
    arc_first_set = set(arc_first)
    out = episode_first + arc_first + [t for t in remaining if t not in arc_first_set]
    # C12: cap the prompt size on WHOLE-TERM boundaries -- a raw [:1000] slice can cut a
    # name in half mid-word, which would feed the model a garbled "canonical spelling".
    result = ""
    for t in out:
        candidate = t if not result else f"{result}, {t}"
        if len(candidate) > 1000:
            break
        result = candidate
    return result


def build_prompt(asr, sub, gloss, prev_text="", next_text="", arc=None, episode=None, alts=None):
    """Build the repair prompt. Every element here is the result of a measured sweep over
    real conf.json targets (3 shows x 40 targets, temperature 0), not authorship taste.

    Two failure modes had to be balanced against each other:
      * qwen3.5:9b, told only what NOT to do, rewrote 42% of lines and pasted glossary
        names over correct text ("Border Control" -> "Cipher Pol", "Neptune" ->
        "Nefertari Vivi", "Uchihime" -> "Uchiha" -- a name from another franchise).
      * nanbeige4.2-3b, given the same prohibitions, went inert: 0 safe fixes across 120
        targets, returning the input verbatim, losing the real repairs it used to make.

    What resolved both at once:
      * the name list framed as VERIFICATION ONLY, never as material to apply;
      * an explicit POSITIVE DUTY -- rules phrased only as prohibitions produce a model
        that does nothing, which is not a repair stage;
      * NO worked example of leaving a name alone. Counter-intuitive, but it over-anchored
        inaction: removing it was the single biggest gain in the sweep (nanbeige 12 -> 16
        safe fixes, qwen 6 -> 23) *and* name edits went down for both;
      * nothing after the ASR line. An earlier version put a trailing "Remember:" reminder
        there and the model echoed that rule text into the subtitle output.

    Measured on 120 targets: qwen 6 -> 23 safe fixes (17 -> 14 name edits), nanbeige
    0 -> 16 safe fixes (1 -> 2 name edits), zero prompt leaks or length blowups for either.

    prev_text/next_text are extra context only -- never part of what gets corrected.

    ``alts`` (second-opinion ASR, see asr_agreement): what other speech-recognition passes over
    the SAME audio heard for this line, where they differ from it. Unlike the reference they
    are evidence of the dub's own words, so the model may take wording from them. Quoted as
    data in tags like the reference, and placed before the ASR line for the same reason."""
    names = _glossary_terms(gloss, arc, episode)
    head = "You fix speech-recognition errors in one English-dub subtitle line.\n"
    name_line = (f"Reference spellings (VERIFICATION ONLY - this is NOT a list of names to insert): {names}.\n") if names else ""
    # Only with reference spellings to refer to AND the name-part check on (REPAIR_KEEP_NAME_PARTS, default on): the rule and the
    # check switch on together, so REPAIR_KEEP_NAME_PARTS=0 costs no prompt change (and no stale human verdicts).
    parts_rule = (
        "- Write each name exactly as the line says it: a given name or surname said alone stays alone, and a full "
        "name stays full. The reference spellings list long forms only for spelling - never add or remove a name part "
        "because of them.\n"
        if names and _keep_name_parts()
        else ""
    )
    ref_intro = (
        (
            "A DIFFERENT translation of this moment is quoted below; use it only to "
            "resolve garbled words and confirm names, never to copy its wording.\n"
        )
        if sub
        else ""
    )
    rules = (
        "Rules:\n"
        "- You MUST fix: run-together sentences with missing punctuation, missing "
        "capitalisation at a sentence start, and obviously garbled ordinary words.\n"
        "- You MUST NOT change any proper noun unless it is an obvious phonetic "
        "misspelling of a reference spelling above.\n"
        "- Never insert a name that is not already in the line.\n"
        f"{parts_rule}"
        "- Do NOT turn ordinary words into names. Keep the wording and length almost identical.\n\n"
        "Example -> ASR line: it worked Now we run\n"
        "Corrected line: It worked. Now we run.\n"
        "(Two sentences were run together with no punctuation. That IS damage - fix it.)\n\n"
        "Return ONLY the corrected line - no quotes, no notes, no rule text.\n\n"
    )
    # C9: the fansub reference is untrusted third-party text -- keep it wrapped in an XML
    # tag so it reads as quoted DATA, not instructions (prompt-injection guard). Context
    # and reference come BEFORE the ASR line: anything trailing it gets echoed into output.
    prev_line = f'Previous line (for context): "{prev_text}"\n' if prev_text else ""
    next_line = f'Next line (for context): "{next_text}"\n' if next_text else ""
    ref_line = f"<official_subtitle_reference>{sub}</official_subtitle_reference>\n" if sub else ""
    alt_intro, alt_lines = "", ""
    if alts:
        alt_intro = (
            "Other speech-recognition passes over the SAME audio heard this line differently (shown below). They can "
            "be wrong too, but where they differ from the ASR line one of them is often right: use their words when "
            "they make more sense in context.\n"
        )
        alt_lines = "".join(f"<other_asr_pass>{a}</other_asr_pass>\n" for a in alts)
    context = f"{prev_line}{next_line}{ref_line}{alt_lines}"
    return f"{head}{name_line}{ref_intro}{alt_intro}{rules}{context}ASR line: {asr}\nCorrected line:"
