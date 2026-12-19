"""The scored repair targeting (#280): one weight per feature, music never targeted, doubt wins."""

from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair_targets as rt

GL = glossary.load_dict({})


def card(text, probs, lp=-0.3, nsp=0.1, start=0.0, end=3.0):
    return {"start": start, "end": end, "text": text, "avg_logprob": lp, "no_speech_prob": nsp, "word_probs": probs}


def test_one_weight_per_feature():
    conf = [card("we leave at dawn", [0.9, 0.9, 0.9, 0.9])]
    assert len(rt.target_features(conf, 0, GL)) == len(rt._TARGET_WEIGHTS) == 31


def test_a_doubtful_card_is_picked_and_a_confident_one_is_not():
    conf = [
        card("we leave at dawn", [0.99, 0.99, 0.99, 0.99], lp=-0.1, start=0, end=3),
        card("we leave at drawn", [0.95, 0.9, 0.9, 0.05], lp=-0.9, start=4, end=7),
    ]
    assert rt.target_indices(conf, GL) == [1]
    assert rt.target_score(conf, 1, GL) > rt.target_score(conf, 0, GL)


def test_music_is_never_a_target():
    conf = [card("we leave at drawn", [0.95, 0.9, 0.9, 0.05], lp=-0.9, nsp=rt.NSP_MAX + 0.1)]
    assert rt.target_indices(conf, GL) == []


def test_a_card_without_word_probabilities_is_scored_not_skipped():
    conf = [{"start": 0.0, "end": 2.0, "text": "hello there", "avg_logprob": -0.2, "no_speech_prob": 0.1}]
    assert isinstance(rt.target_score(conf, 0, GL), float)
