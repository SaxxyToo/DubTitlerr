"""``build_machine_prompt`` / ``rebuild_machine_prompt``, tested at the level they are used.

Two properties matter and neither is cosmetic:

1. The prompt is the ONLY route a glossary reaches the decoder (`glossary.prompt_for`), and the
   prompt STRING is what `stale_tier` compares. So a rebuild is how a glossary change reaches
   whisper at all.
2. Before this, a rebuild happened only while `prompt_rev < PROMPT_REV`. Once a file reached rev 2
   its prompt was frozen: names mined later never reached whisper, and names removed later kept
   biasing it. Measured on the 127 glossaries on hand: 79 list terms the glossary no longer has,
   72 hold in-service names the prompt never mentions.
"""

from __future__ import annotations

from dubtitlerr.glossary import glossary, mine_glossary
from tools import glossary_doctor


def test_the_prompt_carries_no_instruction_an_acoustic_decoder_cannot_act_on():
    out = mine_glossary.build_machine_prompt("One Piece", ["Zoro", "Nami"])
    assert "Spell names correctly" not in out
    assert "One Piece" in out
    assert "Zoro" in out and "Nami" in out


def test_multiword_terms_lead_because_they_are_what_the_decoder_gets_wrong():
    out = mine_glossary.build_machine_prompt(
        "Neon Genesis Evangelion", ["Shinji", "Asuka"], phrases=["Asuka Langley Soryu", "AT Field"]
    )
    order = out.index("Asuka Langley Soryu") < out.index("AT Field") < out.index("Shinji")
    assert order


def test_a_term_too_long_for_the_budget_is_excluded_whole_and_the_next_terms_still_fit():
    phrases = ["A" * 800]
    out = mine_glossary.build_machine_prompt("Show", ["Zoro"], phrases=phrases)
    assert phrases[0] not in out  # excluded whole, never truncated
    assert "Zoro" in out  # a skipped term must not end the list
    assert len(out) <= mine_glossary.MAX_PROMPT_CHARS


def test_the_same_string_is_not_offered_twice():
    out = mine_glossary.build_machine_prompt("Show", ["Grand Line"], phrases=["Grand Line"])
    assert out.count("Grand Line") == 1


def test_a_show_with_no_terms_gets_the_neutral_sentence():
    out = mine_glossary.build_machine_prompt("Show", [])
    assert out == "This is Show, a Japanese anime (English dub)."


def test_the_machine_shape_still_matches_so_a_rebuild_is_recognised():
    out = mine_glossary.build_machine_prompt("Show", ["Zoro"])
    assert mine_glossary._MACHINE_PROMPT.match(out)


# --- the drift fix -------------------------------------------------------------------------


def test_a_new_name_rebuilds_the_prompt_even_at_the_current_revision():
    cfg = {"names": ["Zoro", "Nami"], "prompt_rev": mine_glossary.PROMPT_REV}
    cfg["initial_prompt"] = mine_glossary.build_machine_prompt("One Piece", ["Zoro", "Nami"])
    assert mine_glossary.rebuild_machine_prompt(cfg, "One Piece") is False  # nothing changed

    cfg["names"].append("Franky")
    assert mine_glossary.rebuild_machine_prompt(cfg, "One Piece") is True
    assert "Franky" in cfg["initial_prompt"]


def test_a_dropped_name_leaves_the_prompt():
    cfg = {"names": ["Zoro", "Nami"], "prompt_rev": mine_glossary.PROMPT_REV}
    cfg["initial_prompt"] = mine_glossary.build_machine_prompt("One Piece", ["Zoro", "Nami"])
    cfg["names"] = ["Zoro"]
    assert mine_glossary.rebuild_machine_prompt(cfg, "One Piece") is True
    assert "Nami" not in cfg["initial_prompt"]


def test_a_term_promoted_to_phrases_stays_in_the_prompt_without_a_rebuild():
    """The list does not change when a term moves list, so neither does the prompt -- and no
    episode is re-queued for a GPU pass that would produce the same string."""
    cfg = {"names": ["Pen Pen", "Asuka"], "phrases": [], "prompt_rev": mine_glossary.PROMPT_REV}
    cfg["initial_prompt"] = mine_glossary.build_machine_prompt("NGE", ["Pen Pen", "Asuka"])
    cfg["phrases"] = ["Pen Pen"]
    cfg["names"] = ["Asuka"]
    assert mine_glossary.rebuild_machine_prompt(cfg, "NGE") is False
    assert "Pen Pen" in cfg["initial_prompt"]


def test_a_curated_prompt_is_never_touched():
    cfg = {"names": ["Zoro", "Nami"], "prompt_rev": mine_glossary.PROMPT_REV, "initial_prompt": "My own words here."}
    assert mine_glossary.rebuild_machine_prompt(cfg, "One Piece") is False
    assert cfg["initial_prompt"] == "My own words here."


def test_the_first_glossary_still_gets_a_prompt():
    cfg = {"names": ["Zoro"], "hard_fixes": {}}
    assert mine_glossary.rebuild_machine_prompt(cfg, "One Piece") is True
    assert cfg["prompt_rev"] == mine_glossary.PROMPT_REV


def test_the_prompt_and_the_glossary_agree_so_stale_tier_is_quiet():
    """generate transcribes with `prompt_for`; stale_tier compares the same string. A fresh rebuild
    must leave both equal, or every episode re-queues on the next pass."""
    cfg = {"show": "One Piece", "names": ["Zoro"]}
    mine_glossary.rebuild_machine_prompt(cfg, "One Piece")
    g = glossary.load_dict(cfg)
    assert glossary.stale_tier(glossary.prompt_for(g, "One Piece"), g, "One Piece") is None


def test_a_term_dropped_from_the_glossary_marks_the_episode_stale():
    cfg = {"show": "One Piece", "names": ["Zoro", "Nami"], "prompt_rev": mine_glossary.PROMPT_REV}
    cfg["initial_prompt"] = mine_glossary.build_machine_prompt("One Piece", ["Zoro", "Nami"])
    stored = cfg["initial_prompt"]
    cfg["names"] = ["Zoro"]
    mine_glossary.rebuild_machine_prompt(cfg, "One Piece")
    assert glossary.stale_tier(stored, glossary.load_dict(cfg), "One Piece") == "transcribe"


# --- the doctor parses both prompt shapes --------------------------------------------------


def test_drop_prompt_terms_reads_the_new_shape():
    cfg = {
        "names": ["Zoro"],
        "phrases": ["Vivre Card"],
        "initial_prompt": mine_glossary.build_machine_prompt("One Piece", ["Zoro"], phrases=["Vivre Card"]),
    }
    out, dropped = glossary_doctor.drop_prompt_terms(cfg, ["Vivre Card"], "not a term")
    assert dropped == ["Vivre Card"]
    assert "Vivre Card" not in out["initial_prompt"]
    assert "One Piece" in out["initial_prompt"]
    assert out["phrases"] == []


def test_drop_prompt_terms_still_reads_the_old_shape():
    cfg = {
        "phrases": [],
        "initial_prompt": "This is One Piece, a Japanese anime (English dub). Spell names correctly: Zoro, Nami.",
    }
    out, dropped = glossary_doctor.drop_prompt_terms(cfg, ["Nami"], "not a term")
    assert dropped == ["Nami"]
    assert "Zoro" in out["initial_prompt"]
    assert "Nami" not in out["initial_prompt"]
