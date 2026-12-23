"""#580: compose.yaml can start the WhisperX server too. Off by default, never reachable from outside, one address."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = (ROOT / "compose.yaml").read_text(encoding="utf-8")


def _service(name):
    found = re.search(rf"^  {name}:\n(.*?)(?=^  \S|^\S|\Z)", COMPOSE, re.M | re.S)
    assert found, f"compose.yaml has no service {name}"
    return found[1]


@pytest.mark.parametrize("name", ["whisperx-gpu", "whisperx-cpu"])
def test_a_transcription_server_starts_only_when_asked_and_only_for_dubtitlerr(name):
    body = _service(name)
    assert f"profiles: [{name}]" in body, "without its profile it would start for everyone"
    assert "ports:" not in body, "the server has no password"
    assert "aliases: [whisperx]" in body and "build: ./asr_server" in body and "whisperx-models:/models" in body


def test_the_two_differ_only_in_what_they_run_on():
    assert "driver: nvidia" in _service("whisperx-gpu")
    cpu = _service("whisperx-cpu")
    assert "nvidia" not in cpu and '"--device", "cpu", "--compute-type", "int8"' in cpu


def test_the_example_settings_point_at_it():
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    assert "# COMPOSE_PROFILES=whisperx-gpu\n# ASR_URL=http://whisperx:8178/v1/audio/transcriptions\n" in env
