"""deploy/unraid/dubtitlerr.xml must agree with the code: Unraid users get these values, not compose.yaml's."""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from dubtitlerr.core import common
from dubtitlerr.settings import settings_registry as reg

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ET.parse(ROOT / "deploy" / "unraid" / "dubtitlerr.xml").getroot()
CONFIGS = {c.get("Target"): c for c in TEMPLATE.iter("Config")}


def test_the_template_has_what_unraid_and_community_applications_need():
    for tag in ("Name", "Repository", "Overview", "Support", "Project", "Icon", "TemplateURL", "WebUI"):
        assert (TEMPLATE.findtext(tag) or "").strip(), tag
    assert TEMPLATE.findtext("Privileged") == "false"
    for config in CONFIGS.values():
        assert config.text == config.get("Default"), config.get("Name")


def test_every_variable_is_a_setting_with_the_same_default():
    variables = {t: c for t, c in CONFIGS.items() if c.get("Type") == "Variable"}
    assert "ASR_URL" in variables
    for key, config in variables.items():
        assert config.get("Default") == str(reg.REGISTRY[key]["default"]), key


def test_the_folders_match_compose():
    compose = (ROOT / "compose.yaml").read_text(encoding="utf-8")
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    anime = reg.REGISTRY["ANIME_ROOT"]["default"]
    assert CONFIGS[anime].text == re.search(r"(?m)^ANIME_FOLDER=(.+)$", env).group(1)
    assert CONFIGS["/config"].text == re.search(r"(?m)^CONFIG_ROOT=(.+)$", env).group(1)
    assert re.search(r"(?m)^ +- \$\{ANIME_FOLDER:\?[^}]+\}:\$\{ANIME_ROOT:-" + re.escape(anime) + r"\}$", compose)


def test_the_anime_folder_is_the_only_media_the_container_gets():
    assert [t for t, c in CONFIGS.items() if c.get("Type") == "Path"] == [reg.REGISTRY["ANIME_ROOT"]["default"], "/config"]


@pytest.mark.parametrize(
    "anime, expected",
    [("", "/data/media"), ("/data/media/anime-tv", "/data/media"), ("/media/Anime Library", "/media"), ("/media", "/media")],
)
def test_the_media_root_follows_an_install_that_kept_the_old_mount(monkeypatch, anime, expected):
    monkeypatch.setenv("ANIME_ROOT", anime)
    assert common.default_media_root() == expected
