"""#527: the show's title and names go with every piece of audio sent to the transcription server."""

import json
from types import SimpleNamespace

import pytest

from dubtitlerr.pipeline import generate, generate_config, names_prompt


def _doc(*words):
    ws = [{"word": " " + x, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, x in enumerate(words)]
    return json.dumps({"text": " ".join(words), "segments": [{"start": 0.0, "end": 4.0, "text": " ".join(words)}], "words": ws})


def _translation(*lines):
    return SimpleNamespace(role=generate.reftracks.ROLE_TRANSLATION, events=[SimpleNamespace(text=t) for t in lines])


@pytest.fixture
def show(monkeypatch):
    monkeypatch.setattr(generate_config, "GLOSS", {"names": ["Korrin", "Vessa"], "initial_prompt": ""})
    monkeypatch.setenv("SHOW_NAME", "Paper Moon (2020) [tvdbid-1]")
    monkeypatch.setattr(generate.artifact_store, "get_json", lambda *a: None)
    tracks = SimpleNamespace(calls=[], found=[])
    monkeypatch.setattr(generate.reftracks, "references", lambda v, sample_text: tracks.calls.append(sample_text) or tracks.found)
    return tracks


def test_names_the_translation_says_come_last_most_said_last_of_all():
    ranked = names_prompt.rank_names(["Ada", "Bram", "Cole"], ["Cole! Cole, wait.", "Bram is here."])
    assert ranked == ["Cole", "Bram", "Ada"]
    assert names_prompt.build_prompt("Paper Moon", ranked) == "Paper Moon. Ada? Bram! Cole."


def test_the_prompt_holds_at_most_forty_names():
    assert names_prompt.build_prompt("", [f"Name{i}" for i in range(60)]).count("Name") == names_prompt.NAMES_MAX


def test_the_folder_year_and_tag_never_reach_the_prompt(show):
    assert generate._names_prompt("ep.mkv", "ep")([]) == "Paper Moon. Vessa? Korrin!"
    assert show.calls == [], "nothing was heard yet, so the subtitle tracks cannot be told apart"


def test_a_stored_transcript_ranks_the_names_from_the_first_piece(show, monkeypatch):
    show.found = [_translation("Vessa!", "Vessa, run.")]
    monkeypatch.setattr(generate.artifact_store, "get_json", lambda *a: {"words": [{"text": " hello"}]})
    prompt = generate._names_prompt("ep.mkv", "ep")
    assert prompt([]).endswith("Vessa!") and prompt([{"text": " more"}]).endswith("Vessa!")
    assert show.calls == [" hello"], "the tracks are read once per episode"


def test_unreadable_subtitles_leave_the_glossary_order(show, monkeypatch):
    def broken(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(generate.reftracks, "references", broken)
    assert generate._names_prompt("ep.mkv", "ep")([{"text": " hi"}]) == "Paper Moon. Vessa? Korrin!"


def test_a_show_without_names_sends_no_prompt(show, monkeypatch):
    monkeypatch.setattr(generate_config, "GLOSS", {"names": [], "initial_prompt": "x"})
    assert generate._names_prompt("ep.mkv", "ep")([]) == ""


def test_a_new_episode_is_sent_once_and_its_first_piece_ranks_the_names_for_the_rest(show, monkeypatch, tmp_path):
    show.found = [_translation("Vessa!", "Vessa, run.")]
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
    generate.endpoint_transcribe(str(wav), episode_id="ep", prompt=generate._names_prompt("ep.mkv", "ep"))
    assert len(sent) == pieces > 1, "no extra request"
    assert sent[0]["prompt"] == "Paper Moon. Vessa? Korrin!"
    assert {s["prompt"] for s in sent[1:]} == {"Paper Moon. Korrin? Vessa!"}
