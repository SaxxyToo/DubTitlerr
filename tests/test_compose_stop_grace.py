"""The container must be given time to drain before Docker escalates to SIGKILL.

container_run.sh traps SIGTERM and lets the in-flight pipeline unit finish (a transcription
can run 30+ minutes), recording progress instead of leaving a `.dubtitles.fail` poison marker.
Docker's default stop grace is 10 s, so `docker compose stop`/`down` on the documented
quick-start path SIGKILLs mid-transcription. The compose file and the README `docker run`
line must both carry the grace period.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_compose_gives_the_container_a_stop_grace_period():
    text = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    lines = [line.strip() for line in text.splitlines()]
    assert any(line.startswith("stop_grace_period:") and line.split(":", 1)[1].strip() for line in lines), (
        "compose.yaml must set stop_grace_period (15m): without it Docker SIGKILLs the in-flight "
        "transcription after the 10 s default and the episode is marked failed for good"
    )


def test_documented_docker_run_gives_the_container_a_stop_timeout():
    text = (ROOT / "docs" / "wiki" / "Installation.md").read_text(encoding="utf-8")
    idx = text.index("docker run -d --name dubtitlerr")
    block = text[idx : idx + 1200]
    assert "--stop-timeout" in block, "the documented docker run example must carry --stop-timeout (900)"
