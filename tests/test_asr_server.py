"""asr_server/server.py: the parts that need no GPU and no whisperx."""

import http.client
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
