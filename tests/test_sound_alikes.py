"""#574: what repair asks about a line, and the lines it sends for it."""

import pytest

from dubtitlerr.core import artifact_store
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair, repair_batch, sound_alikes


@pytest.fixture(autouse=True)
def words(tmp_path, monkeypatch):
    path = tmp_path / "words"
    path.write_text("light\nking\nwent\nbridge\nbrown\nverbal\n")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(path))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_ORDINARY", None)


@pytest.mark.parametrize(
    ("text", "ref", "pairs"),
    [
        ("we crossed the brige", "They went over the bridge", [("brige", "bridge")]),
        ("Conan is here", "Kounen has come", [("Conan", "Kounen")]),
        ("he walked home", "He walks home", []),  # another form of the word
        ("the bridge fell", "The bridge collapsed", []),  # nothing sounds alike
        ("brige bridg brigde bridje", "bridge ridge fridge badge", []),  # too many: another wording
        ("we crossed", "", []),
    ],
)
def test_pairs(text, ref, pairs):
    assert sound_alikes.pairs(text, ref) == pairs


def test_absent_names_are_the_shows_own_and_written_with_a_capital():
    known = sound_alikes.name_words({"names": ["Kira"], "phrases": ["Light Yagami", "nanoskin"]})
    assert known == {"kira", "yagami"}, "Light is an ordinary word, nanoskin is no name"
    assert sound_alikes.absent_names("He went.", "Kira's here, Yagami. Tokyo!", known) == ["Kira", "Yagami"]
    assert sound_alikes.absent_names("kira went", "Kira went", known) == []


def test_a_name_on_the_next_card_is_not_absent():
    conf = [{"start": float(i), "end": i + 1.0, "text": t} for i, t in enumerate(["He went.", "Kira did.", "So.", "Then."])]
    _asked, absent = sound_alikes.questions(
        conf, ["track"], {"names": ["Kira"]}, select=lambda *_a: ("track", "Kira went."), skip=lambda c: c["text"] == "So."
    )
    assert absent == {3: ["Kira"]}


def test_the_prompt_explains_only_what_it_asks():
    plain = [{"text": "he went", "ref": "He left"}]
    assert "? line" not in repair_batch.prompt(plain, "Kira") and "N line" not in repair_batch.prompt(plain, "Kira")
    text = repair_batch.prompt([{**plain[0], "pairs": [("brige", "bridge")], "absent": ["Kira"]}], "Kira")
    assert '1?| "brige" / "bridge"' in text and "1N| Kira" in text
    assert "Never add it." in text


def _episode(tmp_path, monkeypatch, batching):
    import repair_ref_stub
    from test_repair import _write_conf, gl

    stem = str(tmp_path / "ep")
    line = {"start": 0.0, "end": 3.0, "text": "We crossed the brige today.", "avg_logprob": -0.01, "no_speech_prob": 0.0}
    _write_conf(
        stem + repair.CONF_SUFFIX, stem + repair.SRT_SUFFIX, [line, {**line, "start": 3.0, "end": 6.0, "text": "Then we went."}]
    )
    monkeypatch.setattr(repair, "target_indices", lambda conf, gloss: [1])  # the confidence rule passes the first line over
    monkeypatch.setattr(repair, "find_video", lambda s: str(tmp_path / "ep.mkv"))
    monkeypatch.setattr(repair, "glossary_for", lambda video: gl())
    monkeypatch.setattr(
        repair, "reference_tracks", repair_ref_stub.stub([(0.0, 3.0, "They went over the bridge"), (3.0, 6.0, "And left")])
    )
    monkeypatch.setattr(repair.rbt, "enabled", lambda: batching)
    seen = []
    monkeypatch.setattr(repair.rbt, "propose", lambda items, names: seen.extend(items) or {0: "We crossed the bridge today."})
    monkeypatch.setattr(repair, "llm", lambda prompt, model=None: "")
    repair.process(stem + repair.CONF_SUFFIX)
    return stem, seen


def test_a_line_nobody_doubted_is_sent_for_its_sound_alike(tmp_path, monkeypatch):
    stem, seen = _episode(tmp_path, monkeypatch, batching=True)
    assert seen[0]["pairs"] == [("brige", "bridge")]
    assert "crossed the bridge" in open(stem + repair.SRT_SUFFIX).read()
    assert artifact_store.get_json(stem, "repair-summary")["asked_sent"] == 1


def test_without_the_ten_line_prompt_nothing_more_is_sent(tmp_path, monkeypatch):
    stem, seen = _episode(tmp_path, monkeypatch, batching=False)
    assert not seen and artifact_store.get_json(stem, "repair-summary")["asked_sent"] == 0
