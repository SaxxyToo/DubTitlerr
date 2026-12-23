"""Unit tests for hallucination.py (B1). Pure functions; plain card dicts."""

import pytest

from dubtitlerr.pipeline import hallucination as h


def card(text, lp=-0.2, nsp=0.1, start=0.0, end=2.0):
    return {"start": start, "end": end, "text": text, "avg_logprob": lp, "no_speech_prob": nsp}


# --- T1: scaffold / constants ------------------------------------------------


def test_constants_and_blocklist():
    assert h.LP_FLAG == -0.6 and h.RUN_COLLAPSE == 4
    assert h.BLOCKLIST.search("Subtitles by the community")
    assert h.BLOCKLIST.search("please subscribe to our channel")
    assert not h.BLOCKLIST.search("I subscribe to that philosophy of life")


# --- T2: is_repetition + drop_reason -----------------------------------------


def test_is_repetition_single_word_loop():
    assert h.is_repetition("go go go go go go")
    assert h.is_repetition("die die die die die die die")


def test_is_repetition_ngram_loop():
    assert h.is_repetition("I'm fine I'm fine I'm fine I'm fine")


def test_is_repetition_ignores_short_emphatic_and_normal_lines():
    assert not h.is_repetition("No no no no")  # < 6 tokens, real emphasis
    assert not h.is_repetition("Don't let your guard down")
    assert not h.is_repetition("the cat sat on the mat today")


def test_drop_reason_blocklist():
    assert h.drop_reason(card("Thanks for watching, see you next time")) == "blocklist"


def test_blocklist_watching_phrase_only_drops_the_whole_card():
    """The delivered library has a trailing dialogue cue "Thanks for watching him."
    (Demon Slayer S04E01 cue 292). As a bare substring, "thanks for watching" deleted it;
    anchored to the end of the card it does not. The boilerplate card still drops."""
    assert h.drop_reason(card("Thanks for watching him.")) is None
    assert h.drop_reason(card("Others support us silently.")) is None
    assert h.drop_reason(card("Thanks for watching!")) == "blocklist"
    assert h.drop_reason(card("Thank you for watching.")) == "blocklist"


def test_drop_reason_repetition():
    assert h.drop_reason(card("la la la la la la")) == "repetition"


def test_drop_reason_keeps_normal_line():
    assert h.drop_reason(card("Don't let your guard down")) is None


# --- T3: flag_reason ---------------------------------------------------------


def test_flag_reason_low_confidence():
    assert h.flag_reason(card("mumbled bit", lp=-0.8, nsp=0.2)) == "low_conf"


def test_flag_reason_none_for_clean_line():
    assert h.flag_reason(card("Don't let your guard down")) is None


# --- T4: collapse_runs -------------------------------------------------------


def run(text, n, t0=0.0, step=2.0):
    return [card(text, start=t0 + i * step, end=t0 + i * step + 1.5) for i in range(n)]


def test_collapse_runs_merges_four_plus_identical():
    cards = run("Help me!", 5)
    out = h.collapse_runs(cards)
    assert len(out) == 1
    assert out[0]["start"] == cards[0]["start"]
    assert out[0]["end"] == cards[-1]["end"]


def test_collapse_runs_leaves_three_or_fewer():
    cards = run("Run!", 3)
    assert len(h.collapse_runs(cards)) == 3


def test_collapse_runs_treats_case_punct_as_near_identical():
    cards = [card("Run!"), card("run"), card("RUN."), card("Run")]
    assert len(h.collapse_runs(cards)) == 1


def test_collapse_runs_only_consecutive():
    cards = [card("A line here"), card("B line there"), card("A line here")]
    assert len(h.collapse_runs(cards)) == 3  # duplicates not consecutive


def test_collapse_runs_mixed_sequence():
    cards = run("loop", 4) + [card("a distinct ending line")]
    out = h.collapse_runs(cards)
    assert len(out) == 2 and out[1]["text"] == "a distinct ending line"


# --- BLOCKLIST, from data/hallucination_blocklist.txt ----


@pytest.mark.parametrize(
    "text",
    [
        "Please subscribe to our channel!",
        "Thanks for watching!",
        "www.example.com",
        "Visit www.example.com",
        "We'll be right back.",
        "To be continued...",
        "Transcribed by someone",
        "This video is a derivative work of the Touhou Project.",
        "Original Script: Kitsune-HentaiBot [...]",
        "I'm sorry for the poor quality.",
    ],
)
def test_the_blocklist_catches_invented_boilerplate(text):
    assert h.BLOCKLIST.search(text)


@pytest.mark.parametrize(
    "text",
    [
        "Awww.",
        "Awwww... he's so cute!",
        "I subscribe to that philosophy.",
        "Thanks for watching him.",
        "This fight is to be continued tomorrow.",
        "Is this the original script: the one he burned?",
        "I'm sorry for the poor quality of my cooking.",
    ],
)
def test_the_blocklist_never_matches_dialogue(text):
    """#538: `www.` without a word boundary dropped every card with a drawn-out "Awww."."""
    assert not h.BLOCKLIST.search(text)


def test_a_blocked_phrase_split_over_two_lines_is_still_caught():
    assert h.drop_reason(card("This video is a derivative\nwork of the Touhou Project.")) == "blocklist"
    assert h.drop_reason(card("Thanks for\nwatching him.")) is None


# --- liveness counters (2026-08-22) -------------------------------------------------


def test_drop_reason_records_evaluated_and_activated():
    """A rule that never fires must be distinguishable from a rule never reached: a
    successful episode with zero drops looks identical to one where the rule is dead.
    This instrument is what proved `music` could never fire, which is why ADR 0002 deleted
    it rather than tuning it -- so the counters must keep working for what remains."""
    from dubtitlerr.pipeline import qc

    rec = qc.Recorder()
    speech = {"text": "Hello there.", "no_speech_prob": 0.1, "avg_logprob": -0.2}
    assert h.drop_reason(speech, rec=rec) is None
    assert rec.counters["rule_blocklist_evaluated"] == 1
    assert rec.counters["rule_blocklist_activated"] == 0
    assert rec.counters["rule_repetition_evaluated"] == 1
    assert rec.counters["rule_repetition_activated"] == 0

    assert h.drop_reason({"text": "To be continued...", "no_speech_prob": 0.1, "avg_logprob": -0.2}, rec=rec) == "blocklist"
    assert rec.counters["rule_blocklist_activated"] == 1
    # short-circuit: later rules are NOT evaluated once one fires
    assert rec.counters["rule_repetition_evaluated"] == 1


def test_flag_reason_records_liveness():
    from dubtitlerr.pipeline import qc

    rec = qc.Recorder()
    h.flag_reason({"avg_logprob": -0.2, "no_speech_prob": 0.1}, rec=rec)
    assert rec.counters["rule_low_conf_evaluated"] == 1
    assert rec.counters["rule_low_conf_activated"] == 0
    h.flag_reason({"avg_logprob": -9.0, "no_speech_prob": 0.1}, rec=rec)
    assert rec.counters["rule_low_conf_activated"] == 1


def test_rec_is_optional_and_behaviour_is_unchanged():
    """tools/ and existing callers invoke these bare; the signature must stay compatible."""
    assert h.drop_reason({"text": "To be continued...", "no_speech_prob": 0.1, "avg_logprob": -0.2}) == "blocklist"
    assert h.flag_reason({"avg_logprob": -9.0, "no_speech_prob": 0.1}) == "low_conf"


# --- implausible source window (VAD design S6; spec v5, S-6) -------------------


def _card(text, ss=None, se=None, start=0.0, end=1.0):
    c = {"text": text, "start": start, "end": end}
    if ss is not None:
        c["source_start"] = ss
    if se is not None:
        c["source_end"] = se
    return c


def test_a_two_word_card_spanning_more_than_max_dur_is_a_bad_window():
    """VAD design S6: whisper emits an implausible word timestamp on music-masked audio.
    'disobeys' and 'it' each came back with a 7.0s span for ONE word."""
    from dubtitlerr.pipeline import hallucination as h
    from dubtitlerr.pipeline import reflow

    assert h.bad_source_window(_card("it", ss=0.0, se=reflow.MAX_DUR + 0.5))


def test_a_card_with_three_words_is_left_alone():
    """The guard is scoped to 1-2 word cards on purpose: a long span across several words
    is ordinary dialogue, and widening this silently would start discarding real evidence."""
    from dubtitlerr.pipeline import hallucination as h
    from dubtitlerr.pipeline import reflow

    assert not h.bad_source_window(_card("it was him", ss=0.0, se=reflow.MAX_DUR + 0.5))


def test_a_short_span_is_not_a_bad_window():
    from dubtitlerr.pipeline import hallucination as h

    assert not h.bad_source_window(_card("it", ss=1.0, se=2.0))


def test_a_card_with_no_source_fields_is_never_a_bad_window():
    """The VAD design records TWO of its own measurements invalidated by a .get() default
    silently answering the question asked. The guard must not fabricate a window."""
    from dubtitlerr.pipeline import hallucination as h

    assert not h.bad_source_window(_card("it"))
    assert not h.bad_source_window(_card("it", ss=0.0))
    assert not h.bad_source_window(_card("it", se=9.0))


def test_the_guard_records_liveness_like_every_other_rule():
    """evaluated>0 with activated==0 is the dead-rule signal; the counters ARE the value
    of this guard -- it is observability, not recovery."""
    from dubtitlerr.pipeline import hallucination as h
    from dubtitlerr.pipeline import qc, reflow

    rec = qc.Recorder()
    h.bad_source_window(_card("it", ss=1.0, se=2.0), rec=rec)
    assert rec.counters["rule_source_window_evaluated"] == 1
    assert rec.counters["rule_source_window_activated"] == 0

    h.bad_source_window(_card("it", ss=0.0, se=reflow.MAX_DUR + 0.5), rec=rec)
    assert rec.counters["rule_source_window_evaluated"] == 2
    assert rec.counters["rule_source_window_activated"] == 1


def test_a_card_with_no_source_fields_records_no_activation():
    from dubtitlerr.pipeline import hallucination as h
    from dubtitlerr.pipeline import qc

    rec = qc.Recorder()
    h.bad_source_window(_card("it"), rec=rec)
    assert rec.counters["rule_source_window_activated"] == 0


# --- the nsp-gated rules are gone (ADR 0002) ----------------------------------


def test_the_nsp_gated_rules_are_not_reintroduced():
    """`music` and `maybe_silence` were deleted 2026-08-24, not tuned. Measured: `music`
    caught 0 of 353,879 cards, and it stays at 0 even on large-v3, whose nsp IS live --
    none of its 6 segments over nsp 0.95 also has avg_logprob < -2.0. The conjunction does
    not occur in this material, so no model change revives it, and every reachable
    relaxation destroys more real dialogue than it saves (precision peaks near 20%).

    If this test fails, someone re-added a rule on the intuition that an unreachable
    threshold is a bug. Read docs/wiki/Design-decisions.md before changing it: the precision ceiling
    is the thing to beat, not the threshold."""
    from dubtitlerr.pipeline import hallucination as h

    assert not hasattr(h, "NSP_DROP"), "the music rule was re-added; see docs/wiki/Design-decisions.md"
    assert not hasattr(h, "LP_DROP"), "the music rule was re-added; see docs/wiki/Design-decisions.md"
    assert not hasattr(h, "NSP_FLAG"), "maybe_silence was re-added; see docs/wiki/Design-decisions.md"


def test_drop_reason_no_longer_reads_no_speech_prob():
    """The production decoder returns nsp of exactly 0.0, so a gate that consults it is
    deciding on a field nothing populates."""
    from dubtitlerr.pipeline import hallucination as h

    assert h.drop_reason({"text": "a real line", "no_speech_prob": 0.99, "avg_logprob": -9.0}) is None


def test_the_surviving_rules_still_fire():
    """Deleting the dead ones must not disturb the live ones."""
    from dubtitlerr.pipeline import hallucination as h

    assert h.drop_reason({"text": "To be continued...", "avg_logprob": -0.2}) == "blocklist"
    assert h.flag_reason({"avg_logprob": -0.9}) == "low_conf"
    assert h.flag_reason({"avg_logprob": -0.1}) is None


def test_a_high_nsp_card_is_no_longer_flagged():
    from dubtitlerr.pipeline import hallucination as h

    assert h.flag_reason({"avg_logprob": -0.1, "no_speech_prob": 0.99}) is None


# --- CJK in an English dub -------------------------------------------------------------


def test_japanese_script_in_an_english_dub_is_dropped():
    """R-song-drop. The dub track is English BY CONSTRUCTION, so a card carrying Japanese
    script is not a low-confidence English line -- it is whisper falling back to the
    Japanese it heard under a song it could not transcribe. Measured on MARRIAGETOXIN
    S01E02, whose release captions no song lyrics at all and therefore cannot be helped by
    the signs-track song-span drop."""
    for text in (
        "Run, run, run, 背中合わせ, run!",
        "欲しいの Toxic ずっとここにいるよ不思議なほど",
        "Tock of, 抱えたままで.",
        "そこにいるよ君はどうする?",
        "Stemina, 僕らを振れ!",
    ):
        assert h.drop_reason({"text": text}) == "cjk_in_english_dub", text


def test_ordinary_english_dialogue_is_untouched_by_the_cjk_rule():
    """The whole risk of this rule is deleting real dialogue. It has no threshold, so the
    only way it can misfire is on a genuinely English line -- including one naming Japanese
    people and places, which a dub says in romaji, never in kana."""
    for text in (
        "I saw Spandam at the gate.",
        "Hikaru Gero. Here comes the real treat.",
        "We're heading to Osaka, then Kyoto.",
        "Let's get one thing straight: you and I are not friends.",
        "No mama, lots of time.",
    ):
        assert h.drop_reason({"text": text}) != "cjk_in_english_dub", text


def test_the_cjk_rule_is_counted_like_every_other_gate():
    """It has to show up in the run's counters, or a rule that starts deleting the wrong
    thing does it invisibly."""

    class Rec:
        def __init__(self):
            self.n = {}

        def count(self, k, v=1):
            self.n[k] = self.n.get(k, 0) + v

    rec = Rec()
    h.drop_reason({"text": "君はどうする?"}, rec=rec)
    assert any("cjk" in k for k in rec.n), rec.n


# --- repeat-loop: a run of cards that are nothing but one token (Digimon S01E38 'Xanamon!') ----

# The real final cards of S01E38 from 4:16 to 4:43 (start, end, text), not a synthetic shape.
E38 = [
    (256.840, 258.781, "We'll talk about this later, Joe."),
    (259.280, 263.600, "There's one of them now! Let's go! Xanamon! Xanamon!"),
    (266.760, 267.590, "Xanamon!"),
    (268.200, 269.030, "Xanamon!"),
    (269.113, 269.943, "Xanamon!"),
    (270.026, 270.856, "Xanamon! Xanamon!"),
    (270.939, 276.450, "Xanamon!"),
    (277.020, 278.100, "Xanamon! Xanamon!"),
    (280.380, 281.210, "Xanamon!"),
    (281.480, 282.740, "Good work, you guys."),
    (283.120, 284.340, "Mom, wake up."),
]


def _e38():
    return [card(t, start=s, end=e) for s, e, t in E38]


def test_repeat_loop_drops_the_xanamon_run_and_trims_the_head_card():
    drops, trims = h.repeat_loops(_e38())
    assert drops == {2, 3, 4, 5, 6, 7, 8}  # the seven one-token cards, neither neighbour
    assert trims == {1: "There's one of them now! Let's go!"}  # the real words in the head card survive
    assert h.collapse_runs(_e38()) == _e38()  # the existing rules really do miss this


def test_repeat_loop_keeps_a_looped_glossary_name():
    cards = [card("Garurumon!", start=100 + i, end=100.8 + i) for i in range(8)]
    assert h.repeat_loops(cards, known=["Garurumon"]) == (set(), {})
    assert h.repeat_loops(cards)[0] == set(range(8))  # the same cards with no glossary


def test_repeat_loop_known_matches_a_token_of_a_multiword_name():
    cards = [card("Metal!", start=i, end=i + 0.5) for i in range(6)]
    assert h.repeat_loops(cards, known=["Metal Garurumon"]) == (set(), {})


def test_repeat_loop_keeps_ordinary_emphasis():
    cards = [card("No!", start=10, end=10.5), card("No!", start=11, end=11.5), card("No!", start=12, end=12.5)]
    assert h.repeat_loops(cards) == (set(), {})


def test_repeat_loop_needs_five_cards_and_six_tokens():
    four = [card("Xanamon! Xanamon!", start=i, end=i + 0.5) for i in range(4)]  # 8 tokens but 4 cards
    assert h.repeat_loops(four) == (set(), {})
    five = [card("Xanamon!", start=i, end=i + 0.5) for i in range(5)]  # 5 cards but 5 tokens
    assert h.repeat_loops(five) == (set(), {})


def test_repeat_loop_a_real_card_breaks_the_run():
    cards = [card("Xanamon!", start=i, end=i + 0.5) for i in range(4)]
    cards.append(card("Look out!", start=4, end=4.5))
    cards += [card("Xanamon!", start=5 + i, end=5.5 + i) for i in range(4)]
    assert h.repeat_loops(cards) == (set(), {})  # two runs of 4 cards each, neither reaches 5


def test_repeat_loop_does_not_trim_a_card_beside_no_run():
    cards = [card("Go Xanamon!", start=0, end=1), card("Xanamon!", start=2, end=3)]
    assert h.repeat_loops(cards) == (set(), {})


# --- T5: intra-token repetition (the CSM cackle) -----------------------------
#
# One card holding ONE token that repeats a short pattern inside itself. None of the
# three existing arms can see it: collapse_runs needs a run of identical CARDS,
# repeat_loops needs a run of single-token CARDS, is_repetition needs
# >= REPEAT_MIN_TOKENS per card. reflow._collapse_repeats covers the same shape at the
# WORD level, but only when the whole word is the repeat -- a trailing '.' or '!' after
# punctuation.restore() defeats its anchored pattern, which is how the 446-character
# cackle reached the publish gate.

CSM_CACKLE = "Ke" + "ke" * 222  # 446 chars in 1.32 s on Chainsaw Man S01E07


def test_token_run_reduces_the_csm_cackle():
    assert len(CSM_CACKLE) == 446
    cards, reductions = h.reduce_token_runs([card(CSM_CACKLE, start=1434.0, end=1435.32)])
    assert cards[0]["text"] == "Kekekekekeke…"
    assert (cards[0]["start"], cards[0]["end"]) == (1434.0, 1435.32)  # timing untouched
    assert len(reductions) == 1
    r = reductions[0]
    assert r["before"] == CSM_CACKLE and r["after"] == "Kekekekekeke…"
    assert (r["period"], r["repeats"]) == (2, 223)


def test_token_run_reduces_the_e41_scream():
    cards, reductions = h.reduce_token_runs([card("A" * 57)])
    assert cards[0]["text"] == "AAAAAA…"
    assert len(reductions) == 1


@pytest.mark.parametrize(
    "text",
    [
        "hahaha",
        "HAHAHAHAHAHA",
        "Bwa ha ha!",
        "Yamete yamete! Yamete yamete!",
        "AAAA",
        "A" * 20,  # < TOKEN_RUN_MIN_LEN: a scream, not a loop
        "A" * 29,  # one char below the egregious-length floor
        "abcde" * 15,  # period 5 > TOKEN_RUN_MAX_PERIOD
        "abc" * 14,  # 14 repeats < TOKEN_RUN_MIN_REPEATS
    ],
)
def test_token_run_leaves_normal_text_alone(text):
    cards, reductions = h.reduce_token_runs([card(text)])
    assert cards[0]["text"] == text
    assert reductions == []


def test_token_run_keeps_the_original_casing_of_the_prefix():
    cards, _ = h.reduce_token_runs([card("AbC" * 15)])
    assert cards[0]["text"] == "AbCAbCAbCAbCAbCAbC…"


def test_token_run_keeps_a_looped_glossary_name():
    name_run = "Aang" * 20  # 80 chars: period 4, 20 repeats -- reduced without the glossary
    cards, reductions = h.reduce_token_runs([card(name_run)], known=["Aang"])
    assert cards[0]["text"] == name_run and reductions == []
    _, without_glossary = h.reduce_token_runs([card(name_run)])
    assert len(without_glossary) == 1


def test_token_run_reduces_only_the_offending_token_and_keeps_the_layout():
    text = "Line one\nHa " + CSM_CACKLE + " no."
    cards, reductions = h.reduce_token_runs([card(text)])
    assert cards[0]["text"] == "Line one\nHa Kekekekekeke… no."
    assert len(reductions) == 1


def test_token_run_preserves_quotes_around_the_reduced_token():
    cards, _ = h.reduce_token_runs([card('"' + "A" * 57 + '"')])
    assert cards[0]["text"] == '"AAAAAA…"'


def test_a_held_scream_of_different_letters_is_shortened_and_real_long_words_are_not():
    cards, reductions = h.reduce_token_runs([card("A" * 200 + "h" * 237 + "!"), card("ah" + "A" * 9 + "hhaH" * 30)])
    assert cards[0]["text"] == "AAAhhh\u2026!"
    assert all(len(c["text"]) <= 14 for c in cards) and len(reductions) == 2
    real = "antidisestablishmentarianistically"
    assert h.reduce_token_runs([card(real), card("Nooooooooo!")])[1] == []


# --- pieces of only very unsure names (#634) ----------------------------------------------


def _piece(seg, *pairs):
    return [
        {"text": f" {t}", "start": seg + i / 10, "end": seg + i / 10 + 0.1, "prob": p, "seg": seg}
        for i, (t, p) in enumerate(pairs)
    ]


NAMES = {"yagami", "frieren"}


def test_a_piece_of_only_very_unsure_names_is_left_out():
    speech = _piece(1, ("Where", 0.9), ("is", 0.9), ("Yagami?", 0.04))
    words = _piece(0, ("Yagami.", 0.04)) + speech + _piece(2, ("Frieren...", 0.02), ("Frieren's", 0.1))
    assert h.drop_unsure_names(words, NAMES) == (speech, 2)


def test_a_name_the_model_was_sure_of_or_a_word_that_is_no_name_keeps_its_piece():
    for piece in (
        _piece(0, ("Yagami!", 0.15)),  # at the limit
        _piece(0, ("Yagami!", 0.04), ("Yagami!", 0.6)),
        _piece(0, ("Hey,", 0.04), ("Yagami!", 0.04)),
        _piece(0, ("...", 0.01)),
        [{"text": " Yagami", "start": 0, "end": 1, "seg": 0}],  # no confidence stored
        [{"text": " Yagami", "start": 0, "end": 1, "prob": 0.01}],  # no piece stored
    ):
        assert h.drop_unsure_names(piece, NAMES) == (piece, 0)
