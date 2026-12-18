"""The Dockerfile build must run on `main`, not only on pull requests.

A squash merge creates a tree that no PR ever built, and two individually-green PRs can
combine into one that does not build. With the docker job gated on pull_request, `main`
carried an unbuildable image invisibly until release day, when `validate-tag` passed and
the `image` job failed.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _ci_text():
    return (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")


def test_ci_has_a_docker_job():
    assert "\n  docker:\n" in _ci_text()


def test_the_docker_job_is_not_gated_on_pull_request():
    text = _ci_text()
    assert "github.event_name == 'pull_request'" not in text, (
        "the docker job must also run on push to main; PR-only leaves main unbuilt until a tag"
    )
