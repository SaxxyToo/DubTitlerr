"""Second-opinion ASR: card disagreement, the target rule it switches on, and generate's second pass."""

from dubtitlerr.core import artifact_store
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import asr_agreement as aa
from dubtitlerr.pipeline import generate
from dubtitlerr.pipeline import generate_config as gc
from dubtitlerr.pipeline import repair_targets as rt

CARDS = ["Hey, wait for me!", "We're gonna be late, okay?", "The gate closes at noon.", "Run!"]
SAME = "hey wait for me we are going to be late ok the gate closes at noon run".split()


def test_tokens_fold_punctuation_fillers_and_spellings():
    assert aa.tokens("Uh, OK -- we're gonna go...") == ["okay", "we're", "going", "to", "go"]
    assert aa.tokens("[door slams] (laughs) Fine.") == ["fine"]


def test_identical_transcripts_never_disagree():
    other = "hey wait for me we're gonna be late okay the gate closes at noon run".split()
    assert aa.card_disagreements(CARDS, other) == [False, False, False, False]


def test_only_the_differing_card_is_flagged():
    other = "hey wait for me we're gonna be late okay the gate closes at nine run".split()
    assert aa.card_disagreements(CARDS, other) == [False, False, True, False]


def test_extra_and_missing_words_do_not_shift_later_cards():
    other = "hey wait for me hello there we're gonna be late okay the gate closes at noon run".split()
    flags = aa.card_disagreements(CARDS, other)
    assert flags[2:] == [False, False] and flags.count(True) == 1
    other_missing = "hey wait for me the gate closes at noon run".split()
    assert aa.card_disagreements(CARDS, other_missing) == [False, True, False, False]


def test_punctuation_only_card_never_disagrees():
    assert aa.card_disagreements(["...", "Run!"], ["run"]) == [False, False]


def test_any_disagreement_ors_models():
    a = "hey wait for me we're gonna be late okay the gate closes at nine run".split()
    b = "hey wait for you we're gonna be late okay the gate closes at noon run".split()
    assert aa.any_disagreement(CARDS, [a, b]) == [True, False, True, False]


def _card(**kw):
    c = {"text": "Luffy is here", "avg_logprob": -0.1, "no_speech_prob": 0.01, "word_probs": [0.95, 0.9, 0.97]}
    c.update(kw)
    return c


def _gl():
    return glossary.load_dict({"names": ["Luffy"]})


def test_target_rule_uses_disagreement_when_present():
    assert rt.is_target(_card(asr_disagree=True), _gl())
    assert not rt.is_target(_card(asr_disagree=False), _gl())
    assert rt.is_target(_card(asr_disagree=False, word_probs=[0.95, 0.35]), _gl())
    assert rt.is_target(_card(asr_disagree=False, avg_logprob=-0.6), _gl())
    assert not rt.is_target(_card(asr_disagree=True, no_speech_prob=0.9), _gl())


def test_target_rule_unchanged_without_second_opinion(monkeypatch):
    plain = _card(word_probs=[0.95, 0.3])  # 0.3 is above the classic 0.25 floor
    assert rt.is_target(plain, _gl()) == (rt.glossary.name_suspect(plain["text"], _gl()))
    monkeypatch.setenv("REPAIR_TARGET_DISAGREE", "0")
    assert rt.is_target(_card(asr_disagree=True), _gl()) == rt.is_target(_card(), _gl())


def test_second_opinions_store_words_and_restore_primary(monkeypatch):
    calls = []

    def fake(wav, *a, **k):
        calls.append(gc.ASR_MODEL)
        if gc.ASR_MODEL == "broken":
            raise RuntimeError("down")
        return [], [{"text": gc.ASR_MODEL, "start": 0.0, "end": 1.0, "prob": 0.9, "seg": 0}]

    monkeypatch.setattr(generate, "endpoint_transcribe", fake)
    monkeypatch.setattr(gc, "ASR_MODEL", "primary-model")
    monkeypatch.setattr(gc, "ASR_SECOND_MODELS", ["alt-a", "broken", "alt-b"])
    generate.second_opinions("/media/x/ep", "a.wav")
    assert calls == ["alt-a", "broken", "alt-b"] and gc.ASR_MODEL == "primary-model"
    doc = artifact_store.get_json("/media/x/ep", "words-alt")
    assert doc["primary"] == "primary-model" and sorted(doc["models"]) == ["alt-a", "alt-b"]
    assert generate.second_opinion_words("/media/x/ep") == [["alt-a"], ["alt-b"]]


def test_second_opinions_off_by_default(monkeypatch):
    monkeypatch.setattr(gc, "ASR_SECOND_MODELS", [])
    monkeypatch.setattr(generate, "endpoint_transcribe", lambda wav: (_ for _ in ()).throw(AssertionError("called")))
    generate.second_opinions("/media/x/ep2", "a.wav")
    assert artifact_store.get_json("/media/x/ep2", "words-alt") is None
    assert generate.second_opinion_words("/media/x/ep2") == []
