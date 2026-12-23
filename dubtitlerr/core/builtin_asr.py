"""The speech-to-text server inside the published images (#580).

Both images carry WhisperX in an environment of its own under HOME: one for an NVIDIA card, one for the processor.
It is used when ASR_URL is the built-in address, which is the default. Any other address is somebody else's server,
and nothing is started here.

generate.py asks for it when a show has something to transcribe, and it ends with that run. So an idle app holds no
model in memory or on the graphics card, and a changed model applies at the next show like every other setting.

Stdlib only: common.py reads the defaults from here.
"""

import atexit
import contextlib
import os
import subprocess
import time
import urllib.error
import urllib.request

HOME = "/opt/whisperx"
PORT = 8178
URL = f"http://127.0.0.1:{PORT}/v1/audio/transcriptions"
MODEL = "whisperx-large-v3-turbo"
MODELS = (MODEL, "whisperx-large-v3", "whisperx-medium.en", "whisperx-small.en")
FOLDER = "speech-models"  # in the config folder, so an update does not download them again
START_LIMIT = 3600  # the first episode downloads about 2.5 GB in all

_server = None


def selected(url) -> bool:
    """True when this address is the built-in server's."""
    return (url or "").strip().rstrip("/").replace("//localhost:", "//127.0.0.1:") == URL


def installed() -> bool:
    return os.path.isfile(os.path.join(HOME, "server.py"))


def _answers() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError):
        return False


def command(model) -> list[str]:
    """How the server is started for an ASR_MODEL value. The name in front ("whisperx-") only marks the stored transcripts."""
    name = model.removeprefix("whisperx-").removeprefix("whisper-")
    with open(os.path.join(HOME, "device"), encoding="utf-8") as f:
        device = f.read().strip()
    # large-v3 with the usual four pieces at once ran out of memory on an 8 GB card.
    batch = "2" if name in ("large-v3", "large-v2", "large-v1", "large") else "4"
    cache = os.path.join(os.environ.get("CONFIG_DIR") or "/config", FOLDER)
    server = [os.path.join(HOME, "venv/bin/python"), os.path.join(HOME, "server.py")]
    # setpriv: the server goes when generate.py goes, even if that was killed.
    return ["setpriv", "--pdeathsig", "KILL", *server, "--port", str(PORT), "--device", device, "--model", name] + [
        "--batch",
        batch,
        "--cache",
        cache,
    ]


def ensure(url, model, log=print, progress=lambda: None, stopping=lambda: False) -> str:
    """Have the built-in server answering when ``url`` is its address. Returns what is wrong, or ""."""
    global _server
    if not selected(url) or _answers():
        return ""
    if not installed():
        return (
            "ASR_URL is the address of the built-in speech-to-text server, but this install has none and nothing answers "
            "there. Use a published image, or set ASR_URL to your own server"
        )
    stop()
    log(f"starting the built-in speech-to-text server ({model}); the first start downloads its models")
    # Without the app's PYTHONPATH and keys: it needs neither.
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TZ", "NLTK_DATA", "HF_ENDPOINT") if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith(("NVIDIA_", "CUDA_", "LD_LIBRARY"))})
    env["HF_HOME"] = os.path.join(os.environ.get("CONFIG_DIR") or "/config", FOLDER)
    try:
        _server = subprocess.Popen(command(model), env=env, stdin=subprocess.DEVNULL)
    except OSError as e:
        return f"the built-in speech-to-text server could not be started ({e.__class__.__name__})"
    atexit.register(stop)
    began = last = time.monotonic()
    while not _answers():
        if _server.poll() is not None:
            return (
                f"the built-in speech-to-text server stopped while starting (exit {_server.returncode}); its own message is above"
            )
        now = time.monotonic()
        if stopping() or now - began > START_LIMIT:
            stop()
            return "stopping" if stopping() else "the built-in speech-to-text server did not become ready within an hour"
        if now - last > 60:
            last = now
            progress()
        time.sleep(1)
    log(f"built-in speech-to-text server ready after {time.monotonic() - began:.0f}s")
    return ""


def stop() -> None:
    global _server
    if _server is not None and _server.poll() is None:
        _server.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            _server.wait(10)
        if _server.poll() is None:
            _server.kill()
            _server.wait()
    _server = None
