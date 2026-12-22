"""Put the repo root and tools/ on sys.path so tests can import the pipeline package
(`from dubtitlerr.pipeline import reflow`), the tools by bare name (`import bakeoff`),
etc., regardless of pytest's import mode / invocation directory."""

import os
import sys

sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "tools"))


import pytest


@pytest.fixture(autouse=True)
def _fresh_word_list_cache(monkeypatch):
    """The common-word guard is on by default, so many tests reach glossary.ordinary_words(), which caches the list and whether
    the configured file was readable. Start every test with that cache empty so one test's status never leaks into the next."""
    from dubtitlerr.glossary import glossary

    monkeypatch.setattr(glossary, "_ORDINARY", None)
    monkeypatch.setattr(glossary, "_ORDINARY_STATUS", None)


@pytest.fixture(autouse=True)
def _host_git_settings_do_not_apply(monkeypatch):
    """The publishing tests make real commits. On a machine that signs commits or runs a commit hook, six of them failed
    before reaching the code under test (#541). Set through git's environment, which wins over every config file; the rest
    of the host's git config stays, because a checkout may need its safe.directory entry."""
    settings = {"commit.gpgsign": "false", "tag.gpgsign": "false", "core.hooksPath": os.devnull}
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(len(settings)))
    for n, (key, value) in enumerate(settings.items()):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{n}", key)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{n}", value)


@pytest.fixture(autouse=True)
def _isolated_wiki_cache(monkeypatch, tmp_path):
    """glossary_verify keeps its adjudication journal and wiki title cache under CACHE_DIR; no test may touch a real one."""
    from dubtitlerr.glossary import glossary_verify

    monkeypatch.setattr(glossary_verify, "CACHE_DIR", str(tmp_path / "wiki_cache"))


@pytest.fixture(autouse=True)
def _isolated_artifact_store(monkeypatch, tmp_path):
    """Every test gets its own internal-artifact store (P39). Without this, stamps and stage
    records written by one test would be visible to the next -- and the suite would write into
    a real CONFIG_DIR. `reset_connections()` drops the cached sqlite handle between cases."""
    from dubtitlerr.core import artifact_store

    monkeypatch.setenv("ARTIFACT_STORE", str(tmp_path / "artifacts.db"))
    artifact_store.reset_connections()
    yield
    artifact_store.reset_connections()


@pytest.fixture(autouse=True)
def _accounts_are_installed_by_default(request, monkeypatch, tmp_path_factory):
    """Suites that predate accounts assert 401 for a missing token, which is the behaviour of an instance that has accounts.
    First run (409 setup required) is exercised only by files marked real_accounts, which get the real functions."""
    if request.node.get_closest_marker("real_accounts"):
        return
    from dubtitlerr.review import review_auth

    monkeypatch.setattr(review_auth, "setup_required", lambda: False)
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path_factory.mktemp("auth_config")))  # even when the shell or CI already set one


@pytest.fixture(autouse=True)
def _deterministic_word_list(monkeypatch, tmp_path_factory):
    """The word guards must not consult the HOST's /usr/share/dict.

    CI's runner has no wamerican, so glossary.is_ordinary_word()/is_english() run on the
    bundled 228-word list. A dev box usually has a real list, and that silently changes
    behaviour: 'government' and 'burn' become ordinary words, which blocks expansions and
    skips LLM pairs. On this machine that alone turned 31 tests red. Pin an empty list so
    every host runs the bundled baseline CI runs. test_common_word_guard sets its own.
    """
    from dubtitlerr.glossary import glossary

    empty = tmp_path_factory.mktemp("wordlist") / "empty.txt"
    empty.write_text("")
    # Both, deliberately: the attribute covers modules already imported in this process,
    # and the environment covers the subprocess tests (a child imports glossary fresh and
    # reads WORDLIST_PATH from its environment).
    monkeypatch.setenv("WORDLIST_PATH", str(empty))
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(empty))
    monkeypatch.setattr(glossary, "_WORDS", None)  # is_english's own cache


@pytest.fixture(autouse=True)
def _plenty_of_free_disk(monkeypatch):
    """mux skips an episode when the disk has less than MIN_FREE_GB spare, and tests must not depend on how full the
    HOST's temp disk is: under 5 GB free turned 65 unrelated tests red. A test about a full disk sets its own value."""
    from dubtitlerr.pipeline import mux

    monkeypatch.setattr(mux, "_free_bytes", lambda _path: float("inf"))


@pytest.fixture(autouse=True)
def _no_wiki_discovery_network(monkeypatch):
    """A show with no wiki is looked up on AniDB, Wikidata and AniList. No test may do that for real; the modules'
    own tests bring their fakes."""
    from dubtitlerr.glossary import anilist_titles, wiki_discover

    def refuse(*args):
        raise OSError("no network in tests")

    monkeypatch.setattr(wiki_discover, "_download", refuse)
    monkeypatch.setattr(anilist_titles, "_graphql", refuse)
