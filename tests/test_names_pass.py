"""#466 names pass: the second transcription only lends name spellings to the main one."""

import json

from dubtitlerr.pipeline import generate, generate_config, names_pass


def _w(*texts, t0=0.0):
    out, t = [], t0
    for x in texts:
        out.append({"text": " " + x, "start": t, "end": t + 0.4, "prob": 0.9, "seg": 0})
        t += 0.5
    return out


def _texts(words):
    return [w["text"].strip() for w in words]


def test_a_misheard_name_takes_the_names_pass_spelling_and_keeps_its_punctuation_and_time():
    main = _w("Where", "is", "Corin,", "anyway?", "I", "saw", "him", "yesterday.")
    other = _w("Where", "is", "Korrin,", "anyway?", "I", "saw", "him", "yesterday.")
    n = names_pass.respell(main, other, ["Korrin", "Vessa"])
    assert n == 1
    assert _texts(main)[2] == "Korrin,"
    assert main[2]["start"] == 1.0 and main[2]["text"].startswith(" ")


def test_two_main_words_heard_as_one_name_merge_into_it():
    main = _w("Tell", "Ves", "sa", "to", "wait", "for", "us", "there.")
    other = _w("Tell", "Vessa", "to", "wait", "for", "us", "there.")
    assert names_pass.respell(main, other, ["Vessa"]) == 1
    assert _texts(main) == ["Tell", "Vessa", "to", "wait", "for", "us", "there."]
    assert main[1]["end"] == 1.4  # spans both merged words


def test_ordinary_words_and_other_names_are_never_changed():
    main = _w("We", "need", "the", "map", "Vessa", "said", "so", "too.")
    other = _w("We", "need", "the", "mop", "Korrin", "said", "so", "too.")
    # "mop" is no glossary name; "Vessa" is already a glossary name, so the second pass's other name loses
    assert names_pass.respell(main, other, ["Korrin", "Vessa"]) == 0
    assert _texts(main) == ["We", "need", "the", "map", "Vessa", "said", "so", "too."]


def test_a_possessive_name_keeps_its_ending_and_is_never_swapped():
    names = ["Korrin", "Vessa"]
    cases = [
        ("Korrin's", "Korrin", 0, "Korrin's"),  # already the name: untouched
        ("Korrin's", "Vessa", 0, "Korrin's"),  # already a name: never another one
        ("Corin's", "Korrin's", 1, "Korrin's"),
        ("Corin's", "Korrin", 1, "Korrin's"),
        ("Corins", "Korrin's", 1, "Korrin's"),
        ("Corin", "Korrin's", 1, "Korrin"),  # only the spelling is borrowed
    ]
    for heard, prompted, count, want in cases:
        main = _w("We", "all", "went", "to", heard, "house", "last", "night.")
        other = _w("We", "all", "went", "to", prompted, "house", "last", "night.")
        assert names_pass.respell(main, other, names) == count, (heard, prompted)
        assert _texts(main)[4] == want, (heard, prompted)


def test_nothing_happens_without_names_or_a_second_transcript():
    main = _w("Corin", "went", "home.")
    assert names_pass.respell(main, [], ["Korrin"]) == 0
    assert names_pass.respell(main, _w("Korrin", "went", "home."), []) == 0
    assert _texts(main) == ["Corin", "went", "home."]


def test_fillers_do_not_throw_the_alignment_off():
    main = _w("Uh,", "Corin,", "come", "here", "right", "now.")
    other = _w("Korrin,", "come", "here", "right", "now.")
    assert names_pass.respell(main, other, ["Korrin"]) == 1
    assert _texts(main)[1] == "Korrin,"


def test_names_said_in_the_translation_come_first_then_glossary_order():
    ranked = names_pass.rank_names(["Ada", "Bram", "Cole"], ["Cole! Cole, wait.", "Bram is here."])
    assert ranked == ["Cole", "Bram", "Ada"]


def test_the_prompt_puts_the_likeliest_names_last_so_a_trimmed_prompt_keeps_them():
    p = names_pass.build_prompt("Paper Moon", ["Cole", "Bram", "Ada"])
    assert p.startswith(names_pass.FILLER)
    assert p.index("Paper Moon.") < p.index("Ada") < p.index("Bram") < p.index("Cole")
    assert p.rstrip("?!.").endswith("Cole")


# --- wired into transcription --------------------------------------------------------------


def _doc(words):
    return json.dumps(
        {
            "text": " ".join(words),
            "segments": [{"start": 0.0, "end": 4.0, "text": " ".join(words), "no_speech_prob": 0.01}],
            "words": [{"word": " " + x, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, x in enumerate(words)],
        }
    )


def _stub(monkeypatch, tmp_path, replies, posted):
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"\0" * 2048)

    def _mk(w, out):
        open(out, "wb").write(b"fake-mp3")
        return True

    def _post(url, fields, filename, payload, content_type, headers, timeout):
        posted.append({"url": url, "fields": dict(fields), "headers": dict(headers)})
        return (200, replies[len(posted) - 1])

    monkeypatch.setattr(generate, "_mp3_for_upload", _mk)
    monkeypatch.setattr(generate, "_post_multipart", _post)
    monkeypatch.setattr(generate.reftracks, "references", lambda *a, **k: [])
    monkeypatch.setattr(generate_config, "ASR_URL", "http://asr.lan:9000/v1/audio/transcriptions")
    monkeypatch.setattr(generate_config, "GLOSS", {"names": ["Korrin"], "show": "Paper Moon"})
    return str(wav)


def test_the_names_pass_is_off_unless_its_url_is_set(monkeypatch, tmp_path):
    posted = []
    wav = _stub(monkeypatch, tmp_path, [], posted)
    monkeypatch.setattr(generate_config, "ASR_NAMES_URL", "")
    words = _w("Corin", "went", "home.")
    assert generate._names_pass("ep.mkv", wav, "ep", words) == {}
    assert posted == []


def test_the_names_pass_posts_keyless_to_its_own_url_and_respells(monkeypatch, tmp_path):
    posted = []
    wav = _stub(monkeypatch, tmp_path, [_doc(["Korrin", "went", "home."])], posted)
    monkeypatch.setattr(generate_config, "ASR_NAMES_URL", "http://asr.lan:9001/v1/audio/transcriptions")
    monkeypatch.setattr(generate_config, "ASR_NAMES_MODEL", "whisper-names")
    monkeypatch.setattr(generate, "_asr_key", lambda: "secret-key")
    words = _w("Corin", "went", "home.")
    out = generate._names_pass("ep.mkv", wav, "ep", words)
    assert out == {"names_pass_run": 1, "names_pass_respelled": 1}
    assert _texts(words)[0] == "Korrin"
    (req,) = posted
    assert req["url"].endswith(":9001/v1/audio/transcriptions")
    assert req["fields"]["model"] == "whisper-names"
    assert "Authorization" not in req["headers"], "the names pass never carries the endpoint key"
    assert req["fields"]["prompt"].rstrip("?!.").endswith("Korrin")


def test_a_failed_names_pass_leaves_the_main_transcript_alone(monkeypatch, tmp_path):
    posted = []
    wav = _stub(monkeypatch, tmp_path, ['{"error": {"message": "down"}}'], posted)
    monkeypatch.setattr(generate_config, "ASR_NAMES_URL", "http://asr.lan:9001/v1/audio/transcriptions")
    words = _w("Corin", "went", "home.")
    assert generate._names_pass("ep.mkv", wav, "ep", words) == {"names_pass_failed": 1}
    assert _texts(words) == ["Corin", "went", "home."]


def test_a_show_without_glossary_names_skips_the_second_request(monkeypatch, tmp_path):
    posted = []
    wav = _stub(monkeypatch, tmp_path, [], posted)
    monkeypatch.setattr(generate_config, "ASR_NAMES_URL", "http://asr.lan:9001/v1/audio/transcriptions")
    monkeypatch.setattr(generate_config, "GLOSS", {"names": []})
    assert generate._names_pass("ep.mkv", wav, "ep", _w("hello")) == {"names_pass_no_names": 1}
    assert posted == []
