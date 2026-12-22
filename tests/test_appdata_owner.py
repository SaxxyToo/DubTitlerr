"""Who owns what in the config folder: the show order and the glossaries are the owner's to edit, the rest is root's."""

import os
import stat

import pytest

from dubtitlerr.core import appdata, atomic_file


@pytest.fixture
def as_root(tmp_path, monkeypatch):
    """A config folder and a recorded chown, as if this process were root. Returns (config, {name: (uid, gid)})."""
    config = tmp_path / "config"
    (config / "glossaries").mkdir(parents=True)
    owned = {}

    def chown(path, uid, gid, follow_symlinks=True):
        assert follow_symlinks is False
        owned[os.path.relpath(path, config)] = (uid, gid)

    def fchown(fd, uid, gid):
        name = os.path.basename(os.readlink(f"/proc/self/fd/{fd}"))
        owned[name.rsplit(".", 2)[0]] = (uid, gid)

    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "chown", chown)
    monkeypatch.setattr(os, "fchown", fchown)
    for key in ("ANIME_ORDER", "GLOSSARY_DIR", "MEDIA_GID"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CONFIG_DIR", str(config))
    monkeypatch.setenv("MEDIA_UID", "4242")
    return config, owned


def test_a_start_hands_over_only_what_a_person_edits(as_root):
    config, owned = as_root
    for name in ("anime_order.txt", "glossaries/Show.json", "settings.json", "users.json", "apikey", "artifacts.db"):
        (config / name).write_text("x")
    appdata.adopt_all()
    assert owned == dict.fromkeys(("anime_order.txt", "glossaries", "glossaries/Show.json"), (4242, 100))


def test_a_write_keeps_the_owner_and_no_other_file_changes_hands(as_root):
    config, owned = as_root
    atomic_file.atomic_write_bytes(str(config / "anime_order.txt"), "Frieren\n")
    atomic_file.atomic_write_bytes(str(config / "glossaries" / "Show.json"), "{}")
    atomic_file.atomic_write_bytes(str(config / "users.json"), "{}", mode=0o600)
    atomic_file.atomic_write_bytes(str(config / "settings.json"), "{}")
    assert owned == dict.fromkeys(("anime_order.txt", "glossaries", "Show.json"), (4242, 100))


def test_a_planted_link_never_hands_over_a_secret(as_root):
    config, owned = as_root
    secret = config / "apikey"
    secret.write_text("k")
    secret.chmod(0o600)
    readable = config / "settings.json"
    readable.write_text("{}")
    (config / "glossaries" / "soft.json").symlink_to(secret)
    os.link(secret, config / "glossaries" / "hard.json")
    os.link(readable, config / "glossaries" / "hard2.json")
    appdata.adopt_all()
    assert set(owned) == {"glossaries"}


@pytest.mark.parametrize("folder", ["", ".."])
def test_a_glossary_folder_that_holds_the_config_folder_is_refused(as_root, monkeypatch, folder):
    config, owned = as_root
    monkeypatch.setenv("GLOSSARY_DIR", str(config / folder))
    (config / "users.json").write_text("{}")
    appdata.adopt_all()
    assert owned == {}


def test_bad_ids_or_a_refused_chown_never_fail_a_write(as_root, monkeypatch):
    config, _ = as_root
    order = config / "anime_order.txt"

    def refuse(*_a, **_k):
        raise PermissionError

    monkeypatch.setattr(os, "fchown", refuse)
    monkeypatch.setattr(os, "chown", refuse)
    assert atomic_file.atomic_write_bytes(str(order), "a\n")
    appdata.adopt_all()
    monkeypatch.setenv("MEDIA_UID", "nobody")
    assert atomic_file.atomic_write_bytes(str(order), "b\n") and order.read_text() == "b\n"


def test_the_glossary_folder_lets_the_group_add_files(as_root):
    config, _ = as_root
    (config / "glossaries").chmod(0o755)
    appdata.adopt_all()
    assert stat.S_IMODE((config / "glossaries").stat().st_mode) == 0o775
    assert atomic_file.atomic_write_bytes(str(config / "anime_order.txt"), "x\n")
    assert stat.S_IMODE((config / "anime_order.txt").stat().st_mode) == 0o664
