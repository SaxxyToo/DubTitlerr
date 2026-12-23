"""#580: the speech-to-text server inside the images. The server here is a small stand-in; it really starts and stops."""

import os
import re
import socket
import sys
import urllib.request
from pathlib import Path

import pytest

from dubtitlerr.core import builtin_asr
from dubtitlerr.settings import settings_api
from dubtitlerr.settings import settings_migrate as mig
from dubtitlerr.settings import settings_store as store

ROOT = Path(__file__).resolve().parents[1]
STANDIN = """
import http.server, json, os, sys
open({log!r}, "a").write(json.dumps([sys.argv[1:], sorted(os.environ)]) + chr(10))
if {fails}: sys.exit(7)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Length", "0"); self.end_headers()
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), H).serve_forever()
"""


@pytest.fixture
def image(tmp_path, monkeypatch):
    """An install that carries a server, on a free port. Returns (address, make) where make(fails) writes the server."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    home = tmp_path / "whisperx"
    (home / "venv" / "bin").mkdir(parents=True)
    (home / "venv" / "bin" / "python").symlink_to(sys.executable)
    (home / "device").write_text("cpu\n")
    log = tmp_path / "starts.log"

    def make(fails=False):
        (home / "server.py").write_text(STANDIN.format(log=str(log), fails=fails))
        return log

    monkeypatch.setattr(builtin_asr, "HOME", str(home))
    monkeypatch.setattr(builtin_asr, "PORT", port)
    monkeypatch.setattr(builtin_asr, "URL", f"http://127.0.0.1:{port}/v1/audio/transcriptions")
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    yield builtin_asr.URL, make
    builtin_asr.stop()


def test_it_starts_once_and_again_only_after_it_died(image):
    url, make = image
    log = make()
    assert builtin_asr.ensure(url, builtin_asr.MODEL) == ""
    assert urllib.request.urlopen(url.replace("/v1/audio/transcriptions", "/health")).status == 200
    assert builtin_asr.ensure(url, builtin_asr.MODEL) == ""
    assert len(log.read_text().splitlines()) == 1
    builtin_asr._server.kill()
    builtin_asr._server.wait()
    assert builtin_asr.ensure(url, builtin_asr.MODEL) == ""
    assert len(log.read_text().splitlines()) == 2


def test_the_apps_keys_do_not_reach_it(image, monkeypatch):
    url, make = image
    log = make()
    monkeypatch.setenv("DT_CONN_KEY_REPAIR", "secret")
    monkeypatch.setenv("OPENROUTER_API_KEY", "secret")
    monkeypatch.setenv("NVIDIA_VISIBLE_DEVICES", "all")
    assert builtin_asr.ensure(url, builtin_asr.MODEL) == ""
    seen = log.read_text()
    assert "NVIDIA_VISIBLE_DEVICES" in seen and "_KEY" not in seen and "PYTHONPATH" not in seen


def test_a_server_elsewhere_is_never_started_here(image):
    _, make = image
    log = make()
    assert builtin_asr.ensure("http://192.168.1.20:8178/v1/audio/transcriptions", "x") == ""
    assert not log.exists()


def test_a_failed_start_and_a_missing_server_say_what_is_wrong(image):
    url, make = image
    assert "this install has none" in builtin_asr.ensure(url, builtin_asr.MODEL)
    make(fails=True)
    assert "exit 7" in builtin_asr.ensure(url, builtin_asr.MODEL)


def test_a_stop_while_it_starts_ends_it(image):
    url, make = image
    make()
    assert builtin_asr.ensure(url, builtin_asr.MODEL, stopping=lambda: True) in ("", "stopping")


@pytest.mark.parametrize(
    "model, name, batch",
    [
        ("whisperx-large-v3-turbo", "large-v3-turbo", "4"),
        ("whisperx-large-v3", "large-v3", "2"),
        ("whisperx-small.en", "small.en", "4"),
        ("whisper-large-v3-turbo", "large-v3-turbo", "4"),
    ],
)
def test_the_model_setting_names_the_model(image, model, name, batch):
    image[1]()
    cmd = builtin_asr.command(model)
    assert cmd[cmd.index("--model") + 1] == name and cmd[cmd.index("--batch") + 1] == batch


def test_the_connection_test_lists_the_built_in_models_without_a_server(image, tmp_path):
    url, make = image
    make()
    answer = settings_api.fetch_models({"endpoint": "transcription"}, {"CONFIG_DIR": str(tmp_path), "ASR_URL": url})[1]
    assert answer["ok"] and builtin_asr.MODEL in answer["models"]


def _env(tmp_path, **more):
    layout = {k: str(v) for k, v in mig.OLD_LAYOUT.items()}
    return {"CONFIG_DIR": str(tmp_path), "OUTPUT_MODE": "sidecar", **layout, **more}


def test_an_existing_install_keeps_the_server_and_model_it_never_set(tmp_path):
    (tmp_path / "artifacts.db").write_bytes(b"")
    env = _env(tmp_path, ASR_URL="http://192.168.1.20:9000/v1/audio/transcriptions", ASR_MODEL="")
    assert "ASR_MODEL" in mig.migrate(env)[0]
    assert store.load(env).values == {"ASR_MODEL": "whisper-large-v3-turbo"}


def test_a_new_install_gets_the_built_in_server_and_keeps_it_later(tmp_path):
    env = _env(tmp_path)
    assert mig.migrate(env) == []
    (tmp_path / "artifacts.db").write_bytes(b"")
    assert mig.migrate(env) == [] and store.load(env).values == {}


def test_both_images_are_built_published_and_selectable():
    docker = (ROOT / "Dockerfile").read_text()
    targets = re.findall(r"(?m)^FROM speech AS (\w+)$", docker)
    assert targets == ["gpu", "cpu"], "the last one is what a plain `docker build` makes: the one that runs anywhere"
    assert "/opt/whisperx/device\n\nFROM speech AS cpu" in docker and builtin_asr.HOME == "/opt/whisperx"
    release = (ROOT / ".github/workflows/release.yml").read_text()
    assert "for target in cpu gpu" in release and '"$tag" "$tag-gpu" "latest" "latest-gpu"' in release
    overlay = (ROOT / "compose.gpu.yaml").read_text()
    assert ":-latest}-gpu" in overlay and "target: gpu" in overlay and "driver: nvidia" in overlay
    assert "COMPOSE_FILE=compose.yaml:compose.gpu.yaml" in (ROOT / ".env.example").read_text()
    # Empty, not the new default: a value here would hide from the migration that an old install never chose one.
    assert "ASR_URL: ${ASR_URL:-}" in (ROOT / "compose.yaml").read_text()


def test_both_images_run_the_same_pytorch_and_every_package_has_a_checksum():
    def pins(name):
        text = (ROOT / "asr_server" / name).read_text()
        found = re.findall(r"(?m)^([\w.-]+)(?:==| @ )(\S+)(.*(?:\n    --hash.*)*)", text)
        assert found and all("--hash=sha256:" in rest for _, _, rest in found), name
        return {n: v.split("+")[0] for n, v, _ in found}

    cpu, gpu = pins("requirements-cpu.txt"), pins("requirements-gpu.txt")
    assert cpu == {n: v for n, v in gpu.items() if n in cpu} and "torch" in cpu
    assert not set(pins("requirements.txt")) & set(gpu)


def test_the_models_are_kept_but_not_backed_up():
    from dubtitlerr.core import config_backup

    assert builtin_asr.FOLDER in config_backup.SKIP
    assert os.sep not in builtin_asr.FOLDER
