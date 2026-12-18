"""The local config volume must not enter the index or the image.

compose.yaml mounts ``${CONFIG_ROOT:-./dubtitlerr-config}`` as /config, so a checkout where the
operator ran ``docker compose up -d`` holds secrets.json, users.json, apikey and artifacts.db at
that path. The README's build path is ``docker compose up -d --build`` and the Dockerfile runs
``COPY . /app/``, so without an ignore rule those files are baked into the image -- and
``git add -A`` would commit them.

An ignore rule is invisible by construction, which is exactly how one gets removed during a
cleanup. This is the tripwire.
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR_NAME = "dubtitlerr-config/"


def _rules(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip() and not line.strip().startswith("#")]


def test_the_checkout_local_config_folder_is_gitignored():
    assert CONFIG_DIR_NAME in _rules(".gitignore"), (
        "dubtitlerr-config/ holds secrets.json, users.json, apikey and artifacts.db; one `git add -A` "
        "would publish them. Keep the rule in .gitignore."
    )


def test_the_checkout_local_config_folder_is_dockerignored():
    assert CONFIG_DIR_NAME in _rules(".dockerignore"), (
        "COPY . /app/ bakes the checkout into the image; the local config volume must be excluded or "
        "`docker compose up -d --build` ships the operator's credentials inside the image."
    )


def test_the_rule_survives_in_both_files_together():
    """Guards the pair, not one file: either rule alone leaves one of the two doors open."""
    assert {CONFIG_DIR_NAME} <= set(_rules(".gitignore")) & set(_rules(".dockerignore"))
