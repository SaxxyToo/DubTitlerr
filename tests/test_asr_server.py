"""asr_server/server.py: the parts that need no GPU and no whisperx."""

import http.client
import http.server
import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer

import pytest

from dubtitlerr.pipeline import generate

_spec = importlib.util.spec_from_file_location("asr_server", pathlib.Path(__file__).parents[1] / "asr_server" / "server.py")
srv = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(srv)


def test_a_word_takes_its_least_certain_token():
    assert srv.token_words([" Kor", "rin", " went", "."], [0.9, 0.2, 0.8, 0.7]) == [("Korrin", 0.2), ("went.", 0.7)]


def test_words_that_do_not_line_up_take_the_piece_confidence():
    words = srv.attach([{"word": "one"}, {"word": "two"}], [("one two", 0.1)], 0.6)
    assert [w["probability"] for w in words] == [0.6, 0.6]


def test_a_piece_the_aligner_cannot_time_keeps_its_words():
    words = srv.spread("three small words", 10.0, 13.0)
    assert [w["word"] for w in words] == ["three", "small", "words"]
    assert (words[0]["start"], words[-1]["end"]) == (10.0, 13.0)


def test_untimed_words_fit_between_their_neighbours_and_time_never_runs_back():
    words = srv.fill_times(
        [{"word": "a", "start": 1.0, "end": 1.2}, {"word": "42"}, {"word": "b", "start": 1.4, "end": 1.6}], 0, 2
    )
    assert (words[1]["start"], words[1]["end"]) == (1.2, 1.4)
    assert all(x["end"] <= y["start"] for x, y in zip(words, words[1:], strict=False))


class _Engine:
    def __init__(self):
        self.seen = None

    def speakers(self, path):
        self.seen = pathlib.Path(path).read_bytes()
        return {"speakers": [{"start": 0.5, "end": 2.0, "voice": 0}, {"start": 2.1, "end": 3.0, "voice": 3}]}

    def transcribe(self, path, prompt):
        self.seen = (pathlib.Path(path).read_bytes(), prompt)
        if prompt == "boom":
            raise RuntimeError("out of memory")
        word = {"word": " Hello", "start": 0.1, "end": 0.4, "probability": 0.3}
        seg = {"id": 0, "start": 0.1, "end": 0.4, "text": " Hello", "avg_logprob": -1.2, "no_speech_prob": 0.0, "words": [word]}
        return {"text": " Hello", "segments": [seg]}


@pytest.fixture
def server():
    engine = _Engine()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.handler(engine))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield engine, httpd.server_address[1]
    httpd.shutdown()
    httpd.server_close()


def _post(port, prompt, audio=b"RIFFdata"):
    b = "XbX"
    body = b"".join(
        [
            f'--{b}\r\nContent-Disposition: form-data; name="prompt"\r\n\r\n{prompt}\r\n'.encode(),
            f'--{b}\r\nContent-Disposition: form-data; name="file"; filename="a.flac"\r\n\r\n'.encode(),
            audio,
            f"\r\n--{b}--\r\n".encode(),
        ]
    )
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("POST", "/v1/audio/transcriptions", body, {"Content-Type": f"multipart/form-data; boundary={b}"})
    r = c.getresponse()
    doc = json.loads(r.read())
    c.close()
    return r.status, doc


def test_the_reply_maps_onto_the_pipelines_words_with_their_own_confidence(server):
    engine, port = server
    status, doc = _post(port, "Vessa? Korrin!", b"\x00\xffbinary\r\naudio")
    assert status == 200 and engine.seen == (b"\x00\xffbinary\r\naudio", "Vessa? Korrin!")
    _segs, words = generate._map_endpoint_doc(doc["segments"], [])
    assert [(w["text"].strip(), w["prob"]) for w in words] == [("Hello", 0.3)]


def test_the_pipeline_gets_who_speaks_when_from_our_server(server, tmp_path, monkeypatch):
    engine, port = server
    wav = tmp_path / "a.wav"
    wav.write_bytes(b"whole episode")
    monkeypatch.setattr(generate.gc, "ASR_URL", f"http://127.0.0.1:{port}/v1/audio/transcriptions")
    assert [(v["start"], v["end"], v["voice"]) for v in generate.heard_voices(str(wav))] == [(0.5, 2.0, 0), (2.1, 3.0, 3)]
    assert engine.seen == b"whole episode"


@pytest.mark.parametrize("health", [{"status": "ok"}, {"speakers": "yes"}, None, ["speakers"]])
def test_a_server_that_does_not_offer_it_is_sent_no_audio(health, tmp_path, monkeypatch):
    """A hosted service must never receive a whole episode it cannot use."""
    posts = []

    class Other(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200 if health is not None else 404)
            self.end_headers()
            self.wfile.write(json.dumps(health).encode())

        def do_POST(self):
            posts.append(self.path)

        def log_message(self, *a):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Other)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(generate.gc, "ASR_URL", f"http://127.0.0.1:{httpd.server_address[1]}/v1/audio/transcriptions")
    try:
        assert generate.heard_voices(str(tmp_path / "never-read.wav")) == []
    finally:
        httpd.shutdown()
        httpd.server_close()
    assert posts == []


def test_a_server_that_cannot_be_reached_costs_only_the_dashes(tmp_path, monkeypatch):
    monkeypatch.setattr(generate.gc, "ASR_URL", "http://127.0.0.1:9/v1/audio/transcriptions")
    assert generate.heard_voices(str(tmp_path / "a.wav")) == []


def test_a_failed_transcription_answers_500_so_the_pipeline_retries(server):
    assert _post(server[1], "boom") == (500, {"error": "RuntimeError"})


def test_a_request_without_audio_is_refused(server):
    assert _post(server[1], "x", b"")[0] == 400


def test_the_server_reports_nothing_and_fetches_nothing_at_the_first_request():
    """pyannote reports each start and every file's length to its maker by default. NLTK's file used to be downloaded by
    the first request, which then took three minutes."""
    folder = pathlib.Path(__file__).parents[1] / "asr_server"
    code = (folder / "server.py").read_text(encoding="utf-8")
    assert code.index('setdefault("PYANNOTE_METRICS_ENABLED", "false")') < code.index("import whisperx")
    docker = (folder / "Dockerfile").read_text(encoding="utf-8")
    data = next(ln.split("=", 1)[1] for ln in docker.splitlines() if ln.startswith("ENV NLTK_DATA="))
    assert f"nltk.download('punkt_tab', download_dir='{data}')" in docker
    assert not data.startswith("/models"), "a volume mounted there would hide the file"


def test_a_phrase_repeated_eight_times_is_a_loop_and_seven_is_not():
    assert srv.looped("Wait. " + "Come on, now! " * 8 + "Fine.") == 24
    assert srv.looped("Come on, now! " * 7) == 0
    assert srv.looped("no " * 9) == 9
    assert srv.looped("I said that I said it, and I said it twice.") == 0


class _Decoder:
    """Stands in for WhisperX: ``replies`` by (prompt, seconds); remembers what was asked."""

    def __init__(self, replies):
        self.replies, self.asked = replies, []
        self.options = type("O", (), {"initial_prompt": None})()

    def attach(self, engine):
        self.engine, engine.asr, engine.batch = engine, self, 4
        return engine

    def transcribe(self, audio, batch_size, chunk_size):
        key = (self.options.initial_prompt, chunk_size)
        self.asked.append((*key, len(audio) / srv.RATE))
        rows = self.replies[key]
        self.engine.scored.extend([(w, 0.5) for w in text.split()] for _a, _b, text in rows)
        return {"segments": [{"start": a, "end": b, "text": text, "avg_logprob": -0.1} for a, b, text in rows]}


def _again(replies, stuck="ha ha ha ha ha ha ha ha ha"):
    dec = _Decoder(replies)
    engine = dec.attach(srv.Engine.__new__(srv.Engine))
    piece = {"start": 20.0, "end": 45.0, "text": stuck, "avg_logprob": -0.1}
    got = engine._again([0.0] * (60 * srv.RATE), "Vessa!", piece, [])
    return [(p["start"], p["end"], p["text"]) for p, _s in got], dec.asked


def test_a_stuck_piece_is_decoded_again_without_the_names_and_put_back_in_place():
    got, asked = _again({(None, 30): [(0.5, 8.0, "Where is she?"), (9.0, 17.0, "Vessa went home.")]})
    assert got == [(20.5, 28.0, "Where is she?"), (29.0, 37.0, "Vessa went home.")]
    assert asked == [(None, 30, 25.0)], "only that piece, and only once"


def test_shorter_parts_are_tried_when_it_is_still_stuck():
    got, asked = _again({(None, 30): [(0.0, 25.0, "la " * 20)], ("Vessa!", 10): [(0.0, 9.0, "Where is she?")]})
    assert [t for _a, _b, t in got] == ["Where is she?"] and [a[:2] for a in asked] == [(None, 30), ("Vessa!", 10)]


def test_the_least_stuck_result_wins_when_every_try_repeats():
    got, asked = _again(
        {("Vessa!", 10): [(0.0, 25.0, "la " * 30)], (None, 30): [(0.0, 25.0, "la " * 8)], (None, 10): [(0.0, 25.0, "la " * 12)]},
        stuck="la " * 40,
    )
    assert got[0][2] == "la " * 8 and len(asked) == 3


def test_no_text_at_all_never_replaces_a_stuck_piece():
    got, _asked = _again({("Vessa!", 10): [], (None, 30): [], (None, 10): []})
    assert got == [(20.0, 45.0, "ha ha ha ha ha ha ha ha ha")]
