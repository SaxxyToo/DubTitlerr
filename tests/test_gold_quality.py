import difflib
from types import SimpleNamespace

from tools.gold import quality as q
from tools.gold import score as g


class Lev:
    """The slice of rapidfuzz's Levenshtein the measures use, on difflib (no extra test dependency)."""

    @staticmethod
    def opcodes(a, b):
        sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
        return [
            SimpleNamespace(tag=t, src_start=i1, src_end=i2, dest_start=j1, dest_end=j2) for t, i1, i2, j1, j2 in sm.get_opcodes()
        ]


def test_rich_words_are_exactly_the_scored_words():
    for text in (
        "Hello, Lena. Are you there?",
        "NARRATOR: [sighs] Um, it's OK...",
        "The 2nd one! Mr. Smith-Jones\\Nwent home.",
        "We were-- I mean... well.",
        "It costs 1,000 yen, 99%!",
    ):
        assert [w for w, _, _ in q.rich_words(text)] == g.norm_words(text)


def test_capitals_and_punctuation_attach_to_the_right_words():
    assert q.rich_words("Hello, Lena. Are you there?") == [
        ("hello", True, ","),
        ("lena", True, "."),
        ("are", True, ""),
        ("you", False, ""),
        ("there", False, "?"),
    ]


def test_an_abbreviation_full_stop_ends_no_sentence():
    assert [p for _, _, p in q.rich_words("Mr. Smith left.")] == ["", "", "."]


def test_a_number_token_carries_its_punctuation_on_its_last_word():
    assert q.rich_words("Wait 21!") == [("wait", True, ""), ("twenty", False, ""), ("one", False, "!")]


def test_matching_text_scores_perfect():
    ref = q.rich_words("Hello, Lena. Are you there?")
    c = q.quality_counts(Lev, ref, ref, {"lena"})
    sm = q.summary(c)
    assert sm == {"names": 1.0, "end_f1": 1.0, "q_f1": 1.0, "comma_f1": 1.0, "caps": 1.0}


def test_missing_punctuation_and_capitals_are_counted_on_aligned_words_only():
    ref = q.rich_words("Hello, Lena. Are you there?")
    hyp = q.rich_words("hello lena are you there")
    c = q.quality_counts(Lev, hyp, ref, {"lena"})
    assert c["end_fn"] == 2 and c["end_tp"] == 0
    assert c["q_fn"] == 1 and c["comma_fn"] == 1
    assert c["cap_missing"] == 3
    assert c["names_ok"] == 1  # the name is spelled right; its capital is the capitals measure


def test_a_misspelled_name_is_a_name_error():
    ref = q.rich_words("Thank you, Lena.")
    hyp = q.rich_words("Thank you, Lina.")
    c = q.quality_counts(Lev, hyp, ref, {"lena"})
    assert (c["names"], c["names_ok"]) == (1, 0)


def test_all_caps_captions_carry_no_case_information():
    ref = q.rich_words("WHERE ARE YOU GOING? STOP RIGHT THERE.")
    hyp = q.rich_words("Where are you going? Stop right there.")
    c = q.quality_counts(Lev, hyp, ref, set())
    assert c.get("cap_n", 0) == 0
    assert c["end_tp"] == 2


def test_caption_names_come_from_mid_sentence_capitals_outside_the_dictionary():
    words = {"we", "met", "in", "the", "town", "of", "and", "said", "hello", "to"}
    ref = q.rich_words("We met in the town of Liebel. And said hello to Ryuji.")
    assert q.caption_names(ref, (), words) == {"liebel", "ryuji"}
    # sentence-initial capitals are not names; glossary names are always added
    assert q.caption_names(q.rich_words("Zeke. hello."), ["Lena"], words) == {"lena"}


def test_presentation_counts_follow_the_timed_text_rules():
    ev = [
        (0.0, 2.0, "A short line"),
        (2.0 + 2 * q.FRAME, 4.0, "x" * 43),  # over 42 characters
        (4.2, 4.5, "Too short"),  # 0.3 s, and the 0.2 s gap before it should be chained
        (6.0, 14.0, "Too long"),
    ]
    c = q.presentation_counts(ev)
    assert c["cards"] == 4
    assert c["over_line"] == 1 and c["too_short"] == 1 and c["too_long"] == 1
    assert c["gap_fault"] == 1
    assert c["cards_ok"] == 1


def test_name_changes_counts_fixed_broken_missed_and_kept():
    ref = q.rich_words("Lena met Arno and Vito near Corda.")
    before = q.rich_words("Lena met Arnold and Vito near the quarter.")
    after = q.rich_words("Lena met Arno and Veto near the quarter.")
    names = {"lena", "arno", "vito", "corda"}
    c = q.name_changes(Lev, before, after, ref, names)
    assert (c["fixed"], c["broken"], c["missed"], c["unchanged_correct"]) == (1, 1, 1, 1)
    assert c["inserted"] == 0 and c["net"] == 0


def test_name_changes_counts_a_name_put_where_the_captions_have_none():
    ref = q.rich_words("We go to the market now.")
    before = q.rich_words("We go to the market now.")
    after = q.rich_words("We go to Corda market now.")
    c = q.name_changes(Lev, before, after, ref, {"corda"})
    assert c["inserted"] == 1 and c["net"] == -1
    assert q.name_changes(Lev, after, after, ref, {"corda"})["inserted"] == 0


def test_overlapping_dialogue_fails_the_gap_rule():
    counts = q.presentation_counts([(0, 2, "First"), (1.9, 4, "Second")])
    assert counts["gap_fault"] == 1
    assert counts["cards_ok"] == 1


def test_the_glossarys_spelling_of_a_caption_name_is_not_a_mistake():
    ref = q.rich_words("Ask Ren'in now. Is Ren'in's sword at Kotchi, Sora?")
    listed = ["Renin Maki", "Kocchi", "Sora"]
    same = q.same_names(ref, listed, {"ask", "now", "sword"})
    assert same == {"renin": "ren'in", "renin's": "ren'in's", "kocchi": "kotchi"}
    names = {"ren'in", "ren'in's", "kotchi", "sora"}
    ours = q.rich_words("Ask Renin now. Is Renin's sword at Kocchi, Sola?")
    c = q.quality_counts(Lev, q.respell(ours, same), ref, names)
    assert (c["names"], c["names_ok"]) == (4, 3), "a real mistake still counts"


def test_two_names_that_sound_alike_are_never_taken_for_one():
    ref = q.rich_words("I saw Touya and Toya. Yukko met Renin.")
    assert q.same_names(ref, ["Touya"], set()) == {}, "the captions use both spellings"
    assert q.same_names(q.rich_words("I saw Toya."), ["Touya", "Tooya"], set()) == {}, "two glossary names"
    assert q.same_names(q.rich_words("I saw the Coop."), ["Copo", "Cop"], {"coop"}) == {}, "an ordinary word"
