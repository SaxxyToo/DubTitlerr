"""#527: the show's title and names go with every piece of audio sent to the transcription server."""

import json
from types import SimpleNamespace

import pytest

from dubtitlerr.core import artifact_store
from dubtitlerr.glossary import episode_names
from dubtitlerr.pipeline import generate, generate_config, names_prompt


def _doc(*words):
    ws = [{"word": " " + x, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, x in enumerate(words)]
    return json.dumps({"text": " ".join(words), "segments": [{"start": 0.0, "end": 4.0, "text": " ".join(words)}], "words": ws})


def _track(*lines):
    return SimpleNamespace(dub_like=False, events=[SimpleNamespace(start=i, end=i + 1, text=t) for i, t in enumerate(lines)])


@pytest.fixture
def show(monkeypatch):
    monkeypatch.setattr(generate_config, "GLOSS", {"names": ["Korrin", "Vessa"], "initial_prompt": ""})
    monkeypatch.setenv("SHOW_NAME", "Paper Moon (2020) [tvdbid-1]")
    tracks = SimpleNamespace(found=[])
    monkeypatch.setattr(generate.reftracks, "references", lambda v, include_captions: tracks.found if include_captions else [])
    return tracks


def test_only_what_the_translation_says_is_sent_most_said_last():
    ranked = names_prompt.episode_terms(["Ada", "Bram", "Cole"], [], ["Cole! Cole, wait.", "Bram is here."])
    assert ranked == ["Cole", "Bram"]
    assert names_prompt.build_prompt("Paper Moon", ranked) == "Paper Moon. Bram? Cole!"


def test_terms_and_multi_word_names_are_sent_too():
    phrases = ["moonrooting", "Iron Harbor", "Vessa Korrin", "Captain", "Captain Tarn"]
    said = ["Moonrooting again?", "To Iron Harbor!", "Vessa Korrin.", "Captain Tarn. The Captain."]
    # "Vessa Korrin" adds nothing to its two words, and "Captain" alone is an ordinary word
    assert set(names_prompt.episode_terms(["Vessa", "Korrin"], phrases, said)) == {
        "moonrooting",
        "Iron Harbor",
        "Vessa",
        "Korrin",
        "Captain Tarn",
    }


def test_a_name_inside_another_word_is_not_said():
    assert names_prompt.episode_terms(["Ada"], [], ["Adamant."]) == []


def test_the_prompt_holds_at_most_forty_names():
    assert names_prompt.build_prompt("", [f"Name{i}" for i in range(60)]).count("Name") == names_prompt.NAMES_MAX


def test_the_folder_year_and_tag_never_reach_the_prompt(show):
    assert generate._names_prompt("ep.mkv") == "Paper Moon. Vessa? Korrin!"


def test_every_subtitle_track_counts_whatever_audio_it_is_for(show):
    """#636: names are the same in the translation and in the dub's captions, so nobody needs to tell them apart."""
    show.found = [_track("Vessa!", "Vessa, run."), _track("Korrin.", "Not in the glossary: Tolly.")]
    assert generate._names_prompt("ep.mkv") == "Paper Moon. Korrin? Vessa!"


def test_unreadable_subtitles_leave_the_glossary_order(show, monkeypatch):
    def broken(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(generate.reftracks, "references", broken)
    assert generate._names_prompt("ep.mkv") == "Paper Moon. Vessa? Korrin!"


def test_a_show_without_names_sends_no_prompt(show, monkeypatch):
    monkeypatch.setattr(generate_config, "GLOSS", {"names": [], "initial_prompt": "x"})
    assert generate._names_prompt("ep.mkv") == ""


def test_the_prompt_that_was_sent_is_recorded_beside_the_words(show, monkeypatch, tmp_path):
    """#667: each episode's own. The show's prompt stays too; tools/reapply_glossary.py compares it."""
    show.found = [_track("Vessa!", "Vessa, run.")]
    video = tmp_path / "ep.mkv"
    video.write_bytes(b"x")
    sent = []
    segment = {"start": 0.0, "end": 0.9, "text": " Hello.", "no_speech_prob": 0.0}

    def transcribe(wav, episode_id=None, prompt=None):
        sent.append(prompt)
        return [segment], [{"start": 0.0, "end": 0.9, "text": "Hello.", "prob": 0.95, "seg": 0}]

    monkeypatch.setattr(generate_config, "ASR_BACKEND", "endpoint")
    monkeypatch.setattr(generate, "original_state", lambda v: ("dubbed", "test"))
    monkeypatch.setattr(generate, "eng_audio_index", lambda v: 1)
    monkeypatch.setattr(generate, "extract_wav", lambda *a: True)
    monkeypatch.setattr(generate, "media_duration", lambda wav: 1.0)
    monkeypatch.setattr(generate, "endpoint_transcribe", transcribe)
    monkeypatch.setattr(generate, "text_stages", lambda *a: "ok")
    generate.process(str(video))
    doc = artifact_store.get_json(str(tmp_path / "ep"), "words")
    assert sent == [doc["sent_prompt"]] == ["Paper Moon. Vessa?"]
    assert doc["initial_prompt"] == generate_config.INITIAL_PROMPT


def test_every_piece_of_a_new_episode_gets_its_names_the_first_one_too(show, monkeypatch, tmp_path):
    show.found = [_track("Vessa!", "Vessa, run.")]
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"0" * 2048)
    sent = []

    def post(url, fields, *a):
        sent.append(dict(fields))
        return 200, _doc("Where", "is", "Vessa?")

    monkeypatch.setattr(generate, "_flac_for_upload", lambda w, out: bool(open(out, "wb").write(b"x")))
    monkeypatch.setattr(generate, "_cut_chunk", lambda w, a, b, out: bool(open(out, "wb").write(b"x")))
    monkeypatch.setattr(generate, "_post_multipart", post)
    monkeypatch.setattr(generate, "_wav_duration", lambda w: 1400.0)
    monkeypatch.setattr(generate, "_detect_silences", lambda w: [])
    monkeypatch.setattr(generate_config, "ASR_URL", "http://asr.lan:9000/v1/audio/transcriptions")
    pieces = len(generate.plan_chunks(1400.0, []))
    generate.endpoint_transcribe(str(wav), episode_id="ep", prompt=generate._names_prompt("ep.mkv"))
    assert len(sent) == pieces > 1, "no extra request"
    assert {s["prompt"] for s in sent} == {"Paper Moon. Vessa?"}


@pytest.fixture
def built(show, monkeypatch, tmp_path):
    """The show's glossary as built from the web: far more names than one episode says."""
    entries = [{"name": n, "kind": "character", "wiki_page": n} for n in ("Korrin", "Vessa", "Nobody")]
    path = tmp_path / "Paper Moon.json"
    path.write_text(json.dumps({"show": "Paper Moon", "version": 2, "built_from": "https://x/api.php", "entries": entries}))
    monkeypatch.setenv("GLOSSARY_FILE", str(path))
    return path


def test_an_episode_without_subtitles_gets_the_names_the_web_expects(built, monkeypatch, tmp_path):
    monkeypatch.setattr(
        episode_names, "_from_web", lambda data, video: {"from": "web", "entries": data["entries"][:1], "prompt": ["Korrin"]}
    )
    video = str(tmp_path / "ep.mkv")
    assert generate._names_prompt(video) == "Paper Moon. Korrin?"
    assert generate_config.GLOSS["names"] == ["Korrin"], "the later steps work with the same names"
    heard = [{"text": " " + w, "start": i, "end": i + 0.5} for i, w in enumerate("I saw Vessa there.".split())]
    generate._choose_names(video, words=heard)
    assert sorted(generate_config.GLOSS["names"]) == ["Korrin", "Vessa"], "and those the transcript has right"


def test_an_episode_with_subtitles_never_asks_the_web(show, built, monkeypatch, tmp_path):
    show.found = [_track("I saw Vessa!")]
    monkeypatch.setattr(episode_names, "_from_web", lambda *a: pytest.fail("asked the web"))
    assert generate._names_prompt(str(tmp_path / "ep.mkv")) == "Paper Moon. Vessa?"
    assert generate_config.GLOSS["names"] == ["Vessa"]


def test_a_name_only_the_translation_has_is_listened_for_but_nothing_is_corrected_to_it(show, built, tmp_path):
    show.found = [_track("I saw Yagara.", "Is Yagara here?", "Then Yagara left with Vessa.")]
    assert generate._names_prompt(str(tmp_path / "ep.mkv")) == "Paper Moon. Vessa? Yagara!"
    assert generate_config.GLOSS["names"] == ["Vessa"] and "yagara" in generate_config.GLOSS["protected"]
