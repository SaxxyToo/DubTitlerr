"""Unit tests for glossary.py (C1). Pure functions; wordlist from the bundled fallback."""

import json
import os

import pytest

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import publish_gate


def gloss(names=None, phrases=None, hard_fixes=None, prompt="", show="Test"):
    return glossary.load_dict(
        {
            "show": show,
            "names": names or [],
            "phrases": phrases or [],
            "hard_fixes": hard_fixes or {},
            "initial_prompt": prompt,
        }
    )


# --- T1: scaffold / contracts ------------------------------------------------


def test_module_constants_present():
    assert glossary.MIN_FUZZY_LEN == 4
    assert glossary.fuzzy_cutoff(4) == 0.95
    assert glossary.fuzzy_cutoff(12) < glossary.fuzzy_cutoff(4)


# --- T2: is_english gate + load_dict -----------------------------------------


def test_is_english_recognizes_common_words_case_insensitively():
    assert glossary.is_english("work")
    assert glossary.is_english("Work")
    assert glossary.is_english("along")
    assert glossary.is_english("pirates")


def test_is_english_rejects_proper_nouns_and_mishears():
    assert not glossary.is_english("spondum")
    assert not glossary.is_english("Spandam")
    assert not glossary.is_english("Luffy")


def test_load_dict_splits_phrase_and_token_fixes():
    g = glossary.load_dict(
        {
            "show": "One Pace",
            "names": ["Luffy"],
            "phrases": ["Enies Lobby"],
            "hard_fixes": {"Spondum": "Spandam", "Eddie's Lobby": "Enies Lobby"},
            "initial_prompt": "p",
        }
    )
    assert g["token_fixes"] == {"spondum": "Spandam"}
    assert g["phrase_fixes"] == {"eddie's lobby": "Enies Lobby"}
    assert g["names"] == ["Luffy"]
    assert g["phrases"] == ["Enies Lobby"]
    assert g["initial_prompt"] == "p"


def test_load_blank_path_is_noop_glossary():
    g = glossary.load("")
    assert g["names"] == [] and g["token_fixes"] == {} and g["phrase_fixes"] == {}


# --- T3: correct() tiered ----------------------------------------------------


def test_correct_does_not_touch_real_english_words():
    g = gloss(names=["Arlong", "Franky", "Spandam", "Alabasta"])
    for line in ["those pirates ran", "frank work along the line", "seven of them fall"]:
        assert glossary.correct(line, g) == (line, 0)


def test_correct_applies_exact_token_hard_fix_case_insensitive_keeps_punct():
    g = gloss(hard_fixes={"spondum": "Spandam"})
    assert glossary.correct("then Spondum, the chief", g)[0] == "then Spandam, the chief"


def test_correct_applies_phrase_hard_fix():
    g = gloss(hard_fixes={"eddie's lobby": "Enies Lobby"})
    assert glossary.correct("we reach Eddie's Lobby soon", g)[0] == "we reach Enies Lobby soon"


def test_correct_guarded_fuzzy_fires_on_non_english_substitution_misspelling():
    g = gloss(names=["Alabasta"])
    assert glossary.correct("bound for Arabasta", g)[0] == "bound for Alabasta"


@pytest.mark.parametrize(
    "line, want",
    [
        ("the full metal alchemist", "the Fullmetal alchemist"),
        ("Full Metal's coat", "Fullmetal's coat"),
        ('"spa ndam," he said', '"Spandam," he said'),
        ("then spa n dam left", "then Spandam left"),
    ],
)
def test_correct_rejoins_a_name_split_into_words(line, want):
    g = gloss(names=["Fullmetal", "Spandam"])
    assert glossary.correct(line, g) == (want, 1)


@pytest.mark.parametrize(
    "line",
    [
        "full, metal",  # punctuation between the parts
        "full metals",  # not an exact join
        "pi rates",  # target is an English word (not joinable)
        "spa 4dam",  # digits are not letters
    ],
)
def test_correct_leaves_near_joins_alone(line):
    g = gloss(names=["Fullmetal", "Spandam", "Pirates"])
    assert glossary.rejoin_split_names(line, g["names"]) == (line, 0)


def test_rejoin_ignores_short_and_english_name_words():
    assert glossary._rejoin_targets(["Ed", "Fullmetal Pirates", "Mao"]) == {"fullmetal": "Fullmetal"}


def test_correct_fixes_a_one_char_indel_from_a_name():
    g = gloss(names=["Spandam"])
    assert glossary.correct("it was Spandm", g) == ("it was Spandam", 1)


def test_one_char_indel_still_stops_at_an_ordinary_english_word():
    g = gloss(names=["Arlong"])
    assert glossary.correct("come along now", g)[0] == "come along now"


def test_a_capitalised_one_letter_substitution_on_a_short_name_is_fixed(monkeypatch):
    # Five letters: the ratio cutoff is 0.95 and a single substitution scores 0.80, so the
    # guarded-fuzzy tier cannot reach this class. The token is written like a name.
    monkeypatch.setattr(glossary, "_can_expand_matches", lambda: True)
    g = gloss(names=["Casca"])
    assert glossary.correct("Then Caspa spoke", g) == ("Then Casca spoke", 1)


def test_a_lowercase_one_letter_substitution_stays_put(monkeypatch):
    monkeypatch.setattr(glossary, "_can_expand_matches", lambda: True)
    g = gloss(names=["Casca"])
    assert glossary.correct("then caspa spoke", g) == ("then caspa spoke", 0)


def test_a_substitution_one_letter_from_two_names_is_left_alone():
    # Unit level: the integration case is unreachable for pairs that also collide
    # phonetically, which the earlier tier owns.
    assert glossary._unique_substitution("casca", ["Caspa", "Casta"]) is None


def test_a_substitution_whose_token_is_an_english_word_stays_put(monkeypatch, tmp_path):
    words = tmp_path / "words"
    words.write_text("sober\nthan\nyou\n", encoding="utf-8")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(words))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_HAS_EXTERNAL_WORDS", True)
    monkeypatch.setattr(glossary, "_can_expand_matches", lambda: True)
    g = gloss(names=["Saber"])
    assert glossary.correct("Sober than you", g)[0] == "Sober than you"


def test_unique_substitution_wants_exactly_one_candidate():
    assert glossary._unique_substitution("casca", ["casca", "casto"]) is None  # two candidates
    assert glossary._unique_substitution("casca", ["caspa", "cascaa"]) is None  # sub + indel
    assert glossary._unique_substitution("casca", ["casco"]) == "casco"
    assert glossary._unique_substitution("casca", ["casc"]) == "casc"  # one indel is enough


def test_short_sound_code_only_for_a_token_written_like_a_name():
    pytest.importorskip("jellyfish")
    g = gloss(names=["Sabo"])
    assert glossary.correct("then Zabu left", g)[0] == "then Sabo left"  # 2-symbol code, capitalised
    assert glossary.correct("then zabu left", g)[0] == "then zabu left"  # lowercase keeps the 3-symbol floor


def test_correct_phrase_runs_before_token_and_noop_without_glossary():
    g = gloss(phrases=["Water Seven"], hard_fixes={"water seven": "Water Seven"})
    assert glossary.correct("from water seven port", g)[0] == "from Water Seven port"
    assert glossary.correct("anything at all", gloss()) == ("anything at all", 0)


# --- T4: name_suspect --------------------------------------------------------


def test_name_suspect_flags_unknown_capitalized_proper_noun():
    assert glossary.name_suspect("I saw Krieg coming", gloss(names=["Luffy"]))


def test_name_suspect_flags_lowercase_near_name_misspelling(monkeypatch):
    """Pin the word set: this assertion's result depends on whether the OS wordlist is
    installed. It passed locally only because /usr/share/dict/american-english is absent
    here and present (104k words) in the container -- so it was testing the dev box, not
    the behaviour."""
    monkeypatch.setattr(glossary, "_WORDS", {"we", "beat", "today", "the", "saw"})
    assert glossary.name_suspect("we beat zorro today", gloss(names=["Zoro"]))


def test_name_suspect_does_not_flag_a_misspelling_that_is_a_real_english_word(monkeypatch):
    """The C1 English-word gate, doing its job -- and the real production behaviour for
    this exact pair: `zorro` IS in the container's dictionary, so a Whisper mishear of
    Zoro as Zorro is deliberately NOT corrected. Recorded so the gate's cost is visible
    rather than discovered."""
    monkeypatch.setattr(glossary, "_WORDS", {"we", "beat", "today", "zorro"})
    assert not glossary.name_suspect("we beat zorro today", gloss(names=["Zoro"]))


def test_name_suspect_ignores_clean_line_of_english_and_known_names():
    assert not glossary.name_suspect("Luffy hit the pirates", gloss(names=["Luffy"]))


def test_name_suspect_ignores_sentence_initial_english_word():
    # a capitalized word that IS a known English word must not be flagged as a name
    assert not glossary.name_suspect("Maybe the people come", gloss(names=["Luffy"]))


# --- T5: tier-4 phonetic match (V2 A4) ---------------------------------------


def test_phonetic_matches_spondum():
    # "spondum"/"Spandam" both Metaphone to "SPNTM", but the letters diverge enough
    # (SequenceMatcher ratio ~0.71) to fail the guarded-fuzzy cutoff (0.90 at len 7) --
    # exactly the far-mishear case tier 4 exists to recover.
    g = gloss(names=["Spandam"])
    assert glossary.correct("it was Spondum today", g)[0] == "it was Spandam today"


def test_phonetic_ignores_short_metaphone_codes():
    # "soba" (noodles) and "Sabo" both Metaphone to the 2-char "SB": too collision-prone
    # to trust, and "soba" is absent from the production word list.
    g = gloss(names=["Sabo", "Sanji"])
    assert glossary._phonetic_match("soba", ["Sabo", "Sanji"]) is None
    assert glossary.correct("he ate soba", g) == ("he ate soba", 0)
    assert glossary.correct("he ate soba.", g) == ("he ate soba.", 0)


def test_phonetic_does_not_match_english_word():
    # "frank" Metaphones identically to "Franky" (FRNK) but is a real English word --
    # the is_english() gate (checked before any correction tier fires) must still block
    # it, same as it already does for the fuzzy tier.
    g = gloss(names=["Franky"])
    assert glossary.correct("frank told him so", g) == ("frank told him so", 0)


def test_phonetic_graceful_if_jellyfish_missing(monkeypatch):
    monkeypatch.setattr(glossary, "jellyfish", None)
    assert glossary._phonetic_match("spondum", ["Spandam"]) is None
    g = gloss(names=["Spandam"])
    # No hard_fix and the fuzzy cutoff rejects it (see test_phonetic_matches_spondum) --
    # without jellyfish this must degrade to a no-op, not raise.
    assert glossary.correct("it was Spondum today", g) == ("it was Spondum today", 0)


def test_hard_fix_never_fires_inside_a_longer_token():
    """glossary_acquire writes short variants as hard_fixes; token-level substitution is
    what keeps 'Hoshi' from rewriting the middle of 'Shirahoshi'."""
    g = glossary.load_dict({"names": [], "hard_fixes": {"hoshi": "Hoshi"}})
    out, n = glossary.correct("Shirahoshi met Hoshi", g)
    assert out == "Shirahoshi met Hoshi"
    assert "ShiraHoshi" not in out


# --- prompt derivation and tier classification (spec v5, S-3) -----------------


def test_prompt_for_prefers_the_glossarys_own_prompt():
    g = glossary.load_dict({"show": "One Pace", "initial_prompt": "Luffy, Zoro, Nami"})
    assert glossary.prompt_for(g) == "Luffy, Zoro, Nami"


def test_prompt_for_falls_back_to_a_show_neutral_prompt():
    g = glossary.load_dict({"show": "One Pace"})
    p = glossary.prompt_for(g)
    assert "One Pace" in p and "English dub" in p


def test_prompt_for_falls_back_again_with_no_show_at_all():
    p = glossary.prompt_for(glossary.load_dict({}))
    assert "Japanese anime" in p and "One Pace" not in p


def test_an_explicit_show_overrides_the_glossarys_own():
    """generate.load_glossary() prefers SHOW_NAME over the glossary's `show` key; the
    derivation used for comparison has to agree with it or every episode of a show with
    both set would read as prompt-changed forever."""
    g = glossary.load_dict({"show": "Wrong Show"})
    assert "Right Show" in glossary.prompt_for(g, show="Right Show")


def test_a_hard_fixes_only_edit_does_not_change_the_prompt():
    """mine_glossary.py appends hard_fixes on EVERY sweep of a watched show. Those never
    reach initial_prompt, so they must not mark anything transcription-stale -- hashing
    the glossary FILE would flag every episode of the show and re-queue it for the GPU."""
    before = glossary.load_dict({"show": "One Pace", "hard_fixes": {"hockey": "Haki"}})
    after = glossary.load_dict({"show": "One Pace", "hard_fixes": {"hockey": "Haki", "buster": "Buster"}})
    assert glossary.prompt_for(before) == glossary.prompt_for(after)
    assert glossary.stale_tier(glossary.prompt_for(before), after) is None


def test_a_prompt_changing_edit_is_transcription_stale():
    before = glossary.load_dict({"show": "One Pace", "initial_prompt": "Luffy, Zoro"})
    after = glossary.load_dict({"show": "One Pace", "initial_prompt": "Luffy, Zoro, Nami"})
    assert glossary.stale_tier(glossary.prompt_for(before), after) == "transcribe"


def test_an_unknown_stored_prompt_is_transcription_stale():
    """No stored prompt means no evidence the transcript matches the current glossary.
    Unknown provenance is not evidence of freshness."""
    g = glossary.load_dict({"show": "One Pace"})
    assert glossary.stale_tier(None, g) == "transcribe"
    assert glossary.stale_tier("", g) == "transcribe"


def test_a_names_only_edit_does_not_change_the_prompt_either():
    """`names` drives correct(), not the decoder -- only initial_prompt reaches whisper."""
    before = glossary.load_dict({"show": "One Pace", "names": ["Luffy"]})
    after = glossary.load_dict({"show": "One Pace", "names": ["Luffy", "Zoro"]})
    assert glossary.stale_tier(glossary.prompt_for(before), after) is None


def test_arc_for_reads_the_season_nfo_title(tmp_path):
    """[S-1] The arc name comes from season.nfo, which Plex/Jellyfin/Sonarr already write.
    Verified on the live library: One Pace/Season 31/season.nfo says <title>Dressrosa</title>."""
    d = tmp_path / "One Pace" / "Season 31"
    d.mkdir(parents=True)
    (d / "season.nfo").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n<season>\n  <seasonnumber>31</seasonnumber>\n'
        "  <title>Dressrosa</title>\n</season>\n"
    )
    assert glossary.arc_for(str(d / "One Pace - S31E01 - Whatever.mkv")) == "Dressrosa"


def test_arc_for_returns_none_without_a_season_nfo(tmp_path):
    """Most of the library has no season.nfo. That is a normal state, not an error: the
    caller falls back to unweighted terms rather than failing the episode."""
    d = tmp_path / "Some Show" / "Season 01"
    d.mkdir(parents=True)
    assert glossary.arc_for(str(d / "ep.mkv")) is None


def test_arc_for_survives_a_malformed_season_nfo(tmp_path):
    """A truncated or non-XML season.nfo must not raise -- a metadata file this pipeline
    does not own must never be able to fail a transcription."""
    d = tmp_path / "Some Show" / "Season 02"
    d.mkdir(parents=True)
    (d / "season.nfo").write_text("<season><title>Unclosed")
    assert glossary.arc_for(str(d / "ep.mkv")) is None


def test_source_episodes_parses_a_range(tmp_path):
    p = tmp_path / "ep.nfo"
    p.write_text("<plot>Dressrosa!\n\nCovers anime episode(s): 628 - 631\n</plot>")
    assert glossary.source_episodes(str(p)) == [628, 629, 630, 631]


def test_source_episodes_parses_comma_and_single_and_mixed_forms(tmp_path):
    p1 = tmp_path / "a.nfo"
    p1.write_text("Covers anime episode(s): 628, 630, 645")
    assert glossary.source_episodes(str(p1)) == [628, 630, 645]
    p2 = tmp_path / "b.nfo"
    p2.write_text("Covers anime episode(s): 628")
    assert glossary.source_episodes(str(p2)) == [628]
    p3 = tmp_path / "c.nfo"
    p3.write_text("Covers anime episode(s): 628-630, 645")
    assert glossary.source_episodes(str(p3)) == [628, 629, 630, 645]


def test_source_episodes_absent_line_and_missing_file(tmp_path):
    p = tmp_path / "d.nfo"
    p.write_text("<plot>No mapping here.</plot>")
    assert glossary.source_episodes(str(p)) == []
    assert glossary.source_episodes(str(tmp_path / "missing.nfo")) == []


def test_source_episodes_survives_a_truncated_file(tmp_path):
    p = tmp_path / "e.nfo"
    p.write_bytes(b"Covers anime episode(s): 6")  # cut mid-number, still parses as [6]
    assert glossary.source_episodes(str(p)) == [6]


def test_load_dict_propagates_arc_and_episode_tags():
    cfg = {
        "show": "One Piece",
        "names": ["Doflamingo"],
        "arc_tags": {"doflamingo": ["Dressrosa"]},
        "episode_tags": {"doflamingo": ["S31E01"]},
    }
    out = glossary.load_dict(cfg)
    assert out["arc_tags"] == {"doflamingo": ["Dressrosa"]}
    assert out["episode_tags"] == {"doflamingo": ["S31E01"]}


def test_load_dict_defaults_tags_to_empty_when_absent():
    out = glossary.load_dict({"show": "X"})
    assert out["arc_tags"] == {}
    assert out["episode_tags"] == {}


def test_load_reaches_repair_glossary_terms_through_the_real_load_path(tmp_path):
    """The regression this task exists to fix: _glossary_terms must see
    arc_tags written by glossary.load(path), not only a hand-built test dict.
    Before the fix, load_dict's returned dict had no "arc_tags" key at all, so
    repair.py:process()'s gloss = glossary_for(video) -> glossary.load(path)
    chain could never deliver a populated arc_tags to _glossary_terms, no
    matter what the glossary JSON file on disk held."""
    from dubtitlerr.pipeline import repair

    # An UNTAGGED name defaults IN to every arc's tier (repair.py:183), so tagging
    # only Doflamingo to Dressrosa would not demote an untagged Zoro relative to
    # it -- both would land in the same in-arc bucket, in original list order,
    # and the assertion below would pass even without load_dict ever seeing
    # arc_tags at all (verified: this was my first draft and it passed by
    # coincidence pre-fix). Zoro is explicitly tagged to a DIFFERENT arc here so
    # it is excluded from Dressrosa's in-arc set and genuinely demoted, listed
    # first in `names` so demotion is the only thing that can put Doflamingo
    # ahead of it.
    p = tmp_path / "Show.json"
    p.write_text(
        json.dumps(
            {
                "show": "Show",
                "names": ["Zoro", "Doflamingo"],
                "arc_tags": {"doflamingo": ["Dressrosa"], "zoro": ["Enies Lobby"]},
            }
        )
    )
    gloss = glossary.load(str(p))
    terms = repair._glossary_terms(gloss, arc="Dressrosa").split(", ")
    assert terms.index("Doflamingo") < terms.index("Zoro")


def test_add_episode_tag_writes_sorted_unioned_keys():
    g = {}
    glossary.add_episode_tag(g, "Doflamingo", {"S31E02", "S31E01"})
    assert g["episode_tags"]["doflamingo"] == ["S31E01", "S31E02"]
    glossary.add_episode_tag(g, "Doflamingo", {"S31E03"})
    assert g["episode_tags"]["doflamingo"] == ["S31E01", "S31E02", "S31E03"]


def test_add_episode_tag_is_a_noop_with_no_episode_keys():
    g = {}
    glossary.add_episode_tag(g, "Doflamingo", set())
    assert "episode_tags" not in g


def test_tag_names_by_arc_marks_only_names_the_arc_actually_contains():
    """[S-11] Tags come from wiki arc membership, so a name the arc does not contain is
    left untagged rather than tagged falsely -- untagged defaults IN at the consumer, and a
    wrong tag would actively demote a name in the arcs it belongs to."""
    g = glossary.load_dict({"names": ["Doflamingo", "Spandam", "Luffy"], "hard_fixes": {}})
    n = glossary.tag_names_by_arc(g, "Dressrosa", {"Donquixote Doflamingo", "Rebecca", "Monkey D. Luffy"})
    assert g["arc_tags"]["doflamingo"] == ["Dressrosa"]
    assert g["arc_tags"]["luffy"] == ["Dressrosa"]
    assert "spandam" not in g["arc_tags"]
    assert n == 2


def test_tag_names_by_arc_accumulates_arcs_for_a_recurring_character():
    """A character in two arcs must be tagged with BOTH. Caesar Clown is a Punk Hazard
    antagonist present in Dressrosa; a single-valued tag would exclude him from one of
    them, which is the contradiction the round-1 review caught."""
    g = glossary.load_dict({"names": ["Caesar"], "hard_fixes": {}})
    glossary.tag_names_by_arc(g, "Punk Hazard", {"Caesar Clown"})
    glossary.tag_names_by_arc(g, "Dressrosa", {"Caesar Clown"})
    assert g["arc_tags"]["caesar"] == ["Dressrosa", "Punk Hazard"]


def test_tag_names_by_arc_is_idempotent():
    """Re-running a sweep must not duplicate tags."""
    g = glossary.load_dict({"names": ["Doflamingo"], "hard_fixes": {}})
    for _ in range(3):
        glossary.tag_names_by_arc(g, "Dressrosa", {"Donquixote Doflamingo"})
    assert g["arc_tags"]["doflamingo"] == ["Dressrosa"]


def test_tag_names_by_arc_ignores_an_empty_title_set():
    """[S-7]: an arc that would not resolve yields no titles, and must therefore change
    nothing rather than clearing existing tags."""
    g = glossary.load_dict({"names": ["Doflamingo"], "hard_fixes": {}})
    glossary.tag_names_by_arc(g, "Dressrosa", {"Donquixote Doflamingo"})
    glossary.tag_names_by_arc(g, "Gaimon", set())
    assert g["arc_tags"]["doflamingo"] == ["Dressrosa"]


# --- possessive hard_fix forms (P18: Frieren S01E27) --------------------------
#
# Frieren S01E27 shipped three uncorrected tokens while the same run corrected 16x
# "Frieren" and 4x "Serie": "Freeran's" and "Zeria's". Both mishears are curated in
# hard_fixes, but the apostrophe is INTERNAL to the token -- neither leading nor
# trailing punctuation -- so the exact-token key ("freeran") never matched it.
#
# The fix is deliberately narrow: ONLY the four possessive suffixes are recognised,
# and the suffix is carried into the replacement byte-for-byte. No stemming, no
# plural without an apostrophe ("Freerans"), no partial-token rewrites.

FRIEREN_FIXES = {"Freeran": "Frieren", "Zeria": "Serie"}
FIXTURE_ASS = os.path.join(os.path.dirname(__file__), "fixtures", "frieren_s01e27_possessives.ass")


def test_possessive_singular_straight_apostrophe():
    g = gloss(hard_fixes=FRIEREN_FIXES)
    assert glossary.correct("Look who it is. Freeran's kid.", g) == ("Look who it is. Frieren's kid.", 1)


def test_possessive_singular_curly_apostrophe_preserved_byte_for_byte():
    g = gloss(hard_fixes=FRIEREN_FIXES)
    out, n = glossary.correct("The fault here is all Freeran\u2019s.", g)
    assert out == "The fault here is all Frieren\u2019s."
    assert "\u2019" in out and "'" not in out
    assert n == 1


def test_possessive_plural_straight_apostrophe():
    g = gloss(hard_fixes=FRIEREN_FIXES)
    assert glossary.correct("Freerans' house", g) == ("Frierens' house", 1)


def test_possessive_plural_curly_apostrophe_preserved_byte_for_byte():
    g = gloss(hard_fixes=FRIEREN_FIXES)
    out, n = glossary.correct("Freerans\u2019 house", g)
    assert out == "Frierens\u2019 house"
    assert n == 1


def test_possessive_match_is_case_insensitive_and_keeps_the_suffix():
    g = gloss(hard_fixes=FRIEREN_FIXES)
    assert glossary.correct("freeran's kid", g) == ("Frieren's kid", 1)
    assert glossary.correct("FREERAN's kid", g) == ("Frieren's kid", 1)
    assert glossary.correct("Zeria's intuition", g) == ("Serie's intuition", 1)


def test_possessive_keeps_surrounding_punctuation_and_quotes():
    g = gloss(hard_fixes=FRIEREN_FIXES)
    assert glossary.correct('"Freeran\'s."', g) == ('"Frieren\'s."', 1)
    assert glossary.correct("(Freeran's)", g) == ("(Frieren's)", 1)


def test_possessive_never_fires_without_a_possessive_suffix():
    """The guards: a longer token that merely STARTS with the mishear, and the bare
    plural with no apostrophe, must both be left alone."""
    g = gloss(hard_fixes=FRIEREN_FIXES)
    for line in ["Freeranx", "Freerans", "Freeranarchy"]:
        assert glossary.correct(line, g) == (line, 0)


def test_possessive_leaves_an_already_correct_name_alone():
    g = gloss(hard_fixes=FRIEREN_FIXES, names=["Frieren", "Serie"])
    for line in ["Frieren's kid.", "Frieren\u2019s intuition", "Serie's exam"]:
        assert glossary.correct(line, g) == (line, 0)


def test_possessive_still_applies_the_plain_exact_token_fix():
    """Unchanged behaviour: the bare token, with or without surrounding punctuation."""
    g = gloss(hard_fixes=FRIEREN_FIXES)
    assert glossary.correct("Said Freeran quietly", g) == ("Said Frieren quietly", 1)
    assert glossary.correct("Frieren? No, Freeran.", g) == ("Frieren? No, Frieren.", 1)
    assert glossary.correct("It is Freeran", g) == ("It is Frieren", 1)


def test_phrase_fix_word_boundary_already_covers_possessives():
    """The card asked whether phrase_fixes has the same gap. It does not: the trailing
    \\b sits between the phrase's final letter and the apostrophe, so the possessive
    tail is simply carried through."""
    g = gloss(hard_fixes={"graaf granat": "Graf Granat"})
    assert glossary.correct("Graf Granat's men", g) == ("Graf Granat's men", 0)
    assert glossary.correct("graaf granat's men", g) == ("Graf Granat's men", 1)
    assert glossary.correct("graaf granat\u2019s men", g) == ("Graf Granat\u2019s men", 1)


def _correct_body(body, g):
    """Correct one cue body the way generate.py does: LINE by LINE, so a \\N break
    survives (correct() joins its tokens with single spaces)."""
    fixed, n = zip(*(glossary.correct(line, g) for line in body.split("\n")))
    return "\n".join(fixed), sum(n)


def test_e27_fixture_lines_all_get_corrected():
    """The three live survivors, byte-for-byte from the shipped sidecar."""
    text = open(FIXTURE_ASS, encoding="utf-8").read()
    cues = publish_gate.parse_ass(text, style="Dubtitles")
    assert [c[2] for c in cues] == [
        "Look who it is. Freeran's kid.",
        "The fault here is all Freeran's.",
        "Like I said, Zeria's intuition\nis always right, after all.",
    ]
    g = gloss(hard_fixes=FRIEREN_FIXES)
    fixed = [_correct_body(body, g) for _, _, body in cues]
    assert [f[0] for f in fixed] == [
        "Look who it is. Frieren's kid.",
        "The fault here is all Frieren's.",
        "Like I said, Serie's intuition\nis always right, after all.",
    ]
    assert [f[1] for f in fixed] == [1, 1, 1]


def test_e27_fixture_clears_the_gates_mishear_check(tmp_path):
    """The gate is what caught and parked E27; after the fix its mishear test must be
    silent. The uncorrected lines are checked first, so the assertion cannot pass on a
    mishear list that never contained these words."""
    gloss_path = tmp_path / "Frieren.json"
    gloss_path.write_text(json.dumps({"show": "Frieren", "hard_fixes": FRIEREN_FIXES}))
    mishears = publish_gate.glossary_mishears(str(gloss_path))
    assert {"Freeran", "Zeria"} <= {w for w in mishears}, mishears

    text = open(FIXTURE_ASS, encoding="utf-8").read()
    cues = publish_gate.parse_ass(text, style="Dubtitles")
    g = gloss(hard_fixes=FRIEREN_FIXES)

    def gate_hits(cs):
        return [f for f in publish_gate.evaluate(cs, mishears=mishears) if f.startswith("known mishear")]

    assert gate_hits(cues), "the raw E27 lines must still trip the gate"
    healed = [(a, b, _correct_body(body, g)[0]) for a, b, body in cues]
    assert gate_hits(healed) == []


@pytest.fixture
def external_dictionary(monkeypatch, tmp_path):
    path = tmp_path / "words"
    path.write_text("along\nthat\nexample\n", encoding="utf-8")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(path))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_HAS_EXTERNAL_WORDS", False)


@pytest.mark.parametrize("missing", [True, False])
def test_no_expansion_with_missing_or_empty_dictionary(monkeypatch, tmp_path, missing):
    path = tmp_path / "words"
    if not missing:
        path.write_text("", encoding="utf-8")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(path))
    monkeypatch.setattr(glossary, "jellyfish", None)
    g = gloss(names=["Velrix"], hard_fixes={"verax": "Velrix"})
    assert glossary.correct("Verix Verix's Verax’s", g) == ("Verix Verix's Velrix’s", 1)


@pytest.mark.parametrize("token, expected", [("Verix!", "Velrix!"), ("(Veltrix)", "(Velrix)")])
def test_unique_indel_after_other_tiers_miss(monkeypatch, token, expected, external_dictionary):
    monkeypatch.setattr(glossary, "jellyfish", None)
    assert glossary.correct(token, gloss(names=["Velrix"])) == (expected, 1)


@pytest.mark.parametrize("other", ["Verrix", "Varix"])
def test_indel_abstains_on_competing_one_edit_name(monkeypatch, other, external_dictionary):
    monkeypatch.setattr(glossary, "jellyfish", None)
    for names in (["Velrix", other], [other, "Velrix"]):
        assert glossary.correct("Verix", gloss(names=names)) == ("Verix", 0)


@pytest.mark.parametrize("suffix", ["'s", "’s"])
def test_guarded_name_possessive_keeps_punctuation_and_is_idempotent(suffix, external_dictionary):
    g = gloss(names=["Velrix"])
    value = f"(Velrix{suffix}!)"
    assert glossary.correct(f"(Verix{suffix}!)", g) == (value, 1)
    assert glossary.correct(value, g) == (value, 0)


def test_name_possessive_preserves_exact_fixes_and_guards(monkeypatch, external_dictionary):
    monkeypatch.setattr(glossary, "is_english", lambda w: w.lower() in {"along", "that"})
    g = gloss(names=["Arlong", "Thart", "Velrix"])
    for token in ("Along's", "That’s", "verix’s", "Ve3ix", "Ver", "Verix's's"):
        assert glossary.correct(token, g) == (token, 0)
    special = gloss(names=["Velrix"], hard_fixes={"verix's": "Curated", "verix": "Chosen"})
    assert glossary.correct("Verix's Verix’s", special) == ("Curated Chosen’s", 2)


def test_extra_indel_does_not_expand_four_letter_names(external_dictionary, monkeypatch):
    monkeypatch.setattr(glossary, "jellyfish", None)
    assert glossary.correct("Vrix", gloss(names=["Verix"])) == ("Vrix", 0)


def test_new_indel_does_not_replace_dictionary_words(external_dictionary):
    assert glossary.correct("Example Example’s", gloss(names=["Exampkle"])) == ("Example Example’s", 0)


def test_correct_fixes_an_exact_mishear_inside_a_hyphenated_token():
    # #396: only the curated exact map reaches the parts of a joined token; no fuzzy guess.
    g = glossary.load_dict({"names": ["Divya"], "hard_fixes": {"divied": "Divya"}})
    assert glossary.correct("Divied-san, wait.", g) == ("Divya-san, wait.", 1)
    assert glossary.correct("Divyo-san, wait.", g)[0] == "Divyo-san, wait."
