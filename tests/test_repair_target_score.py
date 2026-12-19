from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair_targets as RT


def card(text, probs, start=0.0, end=2.0, lp=-0.2, **kw):
    return {"text": text, "word_probs": probs, "start": start, "end": end, "avg_logprob": lp, "no_speech_prob": 0.0, **kw}


GL = glossary.load_dict({"names": ["Frieren"]})


def test_feature_vector_matches_the_weights():
    conf = [card("we go now", [0.9, 0.9, 0.9])]
    assert len(RT.target_features(conf, 0, GL)) == len(RT._TARGET_WEIGHTS)
    assert len(RT.target_features(conf, 0, GL, None, (True, "we go now"))) == len(RT._TARGET_WEIGHTS)


def test_reference_features_measure_agreement_and_refuse_to_guess():
    assert RT.reference_features("hello there", "", False) == [0.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]

    same = RT.reference_features("We go now.", "we go now", True)
    assert same[:4] == [1.0, 1.0, 1.0, 1.0]
    assert same[8] == 1.0 and same[9] == 1.0 and same[4] == 0.0

    diff = RT.reference_features("we go now", "completely unrelated words here", True)
    assert diff[2] == 0.0 and diff[3] == 0.0 and diff[4] == 1.0  # sim<0.3 bin

    assert RT.reference_features("we go now", "we go now", False)[1] == 0.0  # translation role


def test_reference_agreement_sets_the_score_order_between_identical_cards(monkeypatch):
    monkeypatch.setenv("REPAIR_TARGET_SCORE", "1")
    c = card("we should go now", [0.9, 0.9, 0.9, 0.9], lp=-0.4)
    conf = [c, {**c, "start": 2.5, "end": 4.5}]
    refs = [(True, "we should go now"), (True, "totally different line here")]
    agree_score = RT.target_score(conf, 0, GL, None, refs[0])
    disagree_score = RT.target_score(conf, 1, GL, None, refs[1])
    assert disagree_score > agree_score
    assert RT.target_indices(conf, GL, refs) == [1]


def test_no_reference_supplied_falls_back_to_the_no_reference_features(monkeypatch):
    monkeypatch.setenv("REPAIR_TARGET_SCORE", "1")
    conf = [card("the sward of the hero", [0.9, 0.08, 0.6, 0.9, 0.3], lp=-0.7)]
    assert RT.target_indices(conf, GL) == RT.target_indices(conf, GL, [None])


def test_a_confident_line_is_left_alone_and_a_shaky_one_is_picked(monkeypatch):
    monkeypatch.setenv("REPAIR_TARGET_SCORE", "1")
    conf = [
        card("we should go now", [0.99, 0.98, 0.99, 0.99], lp=-0.05, start=0, end=2),
        card("the sward of the hero", [0.9, 0.08, 0.6, 0.9, 0.3], lp=-0.7, start=2.5, end=4.5),
    ]
    refs = [(True, "we should go now"), (True, "the sword of the hero")]
    assert RT.target_indices(conf, GL, refs) == [1]


def test_score_off_falls_back_to_the_confidence_rule(monkeypatch):
    monkeypatch.setenv("REPAIR_TARGET_SCORE", "0")
    conf = [card("we should go now", [0.99, 0.98, 0.99, 0.99], lp=-0.9)]
    assert RT.target_indices(conf, GL) == [0]


def test_a_card_with_a_second_opinion_keeps_the_disagreement_rule(monkeypatch):
    monkeypatch.setenv("REPAIR_TARGET_SCORE", "1")
    conf = [card("the sward of the hero", [0.9, 0.08, 0.6, 0.9, 0.3], lp=-0.7, asr_disagree=False)]
    assert RT.target_indices(conf, GL) == [0]  # a word under 0.4 -> target by that rule
    conf = [card("we should go now", [0.99, 0.98, 0.99, 0.99], lp=-0.05, asr_disagree=True)]
    assert RT.target_indices(conf, GL) == [0]


def test_missing_word_probs_do_not_crash():
    conf = [{"text": "hi", "start": 0.0, "end": 0.5}]
    assert isinstance(RT.target_score(conf, 0, GL), float)
