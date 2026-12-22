"""AniList title/name source: strict resolution, honest failure, and the glossary wiring."""

import os

import pytest

from dubtitlerr.glossary import anilist_titles as at
from dubtitlerr.glossary import glossary_acquire as ga


def media(**kw):
    base = {
        "id": 1,
        "episodes": 12,
        "format": "TV",
        "title": {"romaji": "Sousou no Frieren", "english": "Frieren: Beyond Journey's End"},
        "startDate": {"year": 2023},
        "synonyms": [],
    }
    base.update(kw)
    return base


@pytest.fixture(autouse=True)
def _cache(tmp_path, monkeypatch):
    monkeypatch.setattr(at, "CACHE_DIR", str(tmp_path / "anilist"))
    monkeypatch.setattr(at, "CACHE_TTL", 3600)


def resolve(show="Frieren Beyond Journeys End (2023)", year=None, episodes=None, explicit=None):
    return at.resolve(show, year, episodes, explicit)


def test_normalise_ignores_punctuation_case_and_a_trailing_year():
    assert at.normalise("Frieren Beyond Journeys End (2023)") == at.normalise("Frieren: Beyond Journey's End")
    assert at.normalise("JUJUTSU KAISEN") == at.normalise("Jujutsu Kaisen")
    assert at.normalise("Show (2020) [tvdbid-12345]") == "show"


def test_episode_number_reads_the_streaming_episode_prefix():
    assert at.episode_number("Episode 8 - The Journey's End") == 8
    assert at.episode_number("Ep. 12: Something") == 12
    assert at.episode_number("A Title With No Number") is None


def test_explicit_id_wins_and_needs_no_search(monkeypatch):
    calls = []

    def fake(query, variables):
        calls.append(variables)
        return {"Media": media(id=42)}

    monkeypatch.setattr(at, "_graphql", fake)
    got, method = resolve(explicit=42)
    assert method == "explicit" and got["id"] == 42
    assert calls == [{"id": 42}]


def test_search_accepts_a_punctuation_and_year_difference(monkeypatch):
    monkeypatch.setattr(at, "_graphql", lambda q, v: {"Page": {"media": [media()]}})
    got, method = resolve()
    assert method == "search" and got["id"] == 1


def test_search_refuses_a_different_show(monkeypatch):
    other = media(id=9, title={"romaji": "Sousou no Frieren", "english": "Some Other Show"})
    monkeypatch.setattr(at, "_graphql", lambda q, v: {"Page": {"media": [other]}})
    got, method = resolve()
    assert got is None and method == "no-match"


def test_search_refuses_a_year_a_part(monkeypatch):
    sequel = media(id=9, startDate={"year": 2026})
    monkeypatch.setattr(at, "_graphql", lambda q, v: {"Page": {"media": [sequel]}})
    got, method = resolve(year=2023)
    assert got is None and method == "no-match"


def test_two_matches_are_ambiguous_unless_the_episode_count_breaks_the_tie(monkeypatch):
    first = media(id=1, episodes=12)
    second = media(id=2, episodes=28)
    monkeypatch.setattr(at, "_graphql", lambda q, v: {"Page": {"media": [first, second]}})
    got, method = resolve()
    assert got is None and method == "ambiguous"
    got, method = resolve(episodes=28)
    assert method == "search" and got["id"] == 2


def test_transport_failure_is_reported_not_raised(monkeypatch):
    def boom(q, v):
        raise OSError("network down")

    monkeypatch.setattr(at, "_graphql", boom)
    got, method = resolve()
    assert got is None and method.startswith("error:")


def test_cast_is_paged_capped_and_cached(monkeypatch):
    pages = []

    def fake(query, variables):
        pages.append(variables["page"])
        nodes = [{"name": {"full": "Name{}".format(variables["page"] * 10 + i)}} for i in range(10)]
        return {
            "Media": {
                "id": 1,
                "episodes": 12,
                "title": {"romaji": "T", "english": "T"},
                "characters": {"pageInfo": {"hasNextPage": variables["page"] < 3}, "nodes": nodes},
                "streamingEpisodes": [{"title": "Episode 1 - Start"}],
            }
        }

    monkeypatch.setattr(at, "_graphql", fake)
    monkeypatch.setattr(at, "CAST_CAP", 25)
    entry, _ = at.fetch_cast(1)
    assert pages == [1, 2, 3]
    assert len(entry["characters"]) == 25
    assert entry["episode_titles"] == ["Episode 1 - Start"]
    pages.clear()
    again, how = at.fetch_cast(1)
    assert pages == [] and how == "cache"
    assert again["characters"] == entry["characters"]


def test_a_corrupt_cache_only_costs_a_refetch(monkeypatch):
    os.makedirs(at.CACHE_DIR, exist_ok=True)
    with open(at._cache_path(1), "w") as fh:
        fh.write("{not json")
    monkeypatch.setattr(
        at,
        "_graphql",
        lambda q, v: {
            "Media": {
                "id": 1,
                "episodes": 1,
                "title": {"romaji": "T", "english": "T"},
                "characters": {"pageInfo": {"hasNextPage": False}, "nodes": [{"name": {"full": "A"}}]},
                "streamingEpisodes": [],
            }
        },
    )
    entry, _ = at.fetch_cast(1)
    assert list(entry["characters"]) == ["A"]


def test_universe_unions_cast_and_episode_titles(monkeypatch):
    monkeypatch.setattr(at, "_graphql", lambda q, v: {"Page": {"media": [media()]}})
    monkeypatch.setattr(
        at,
        "fetch_cast",
        lambda mid, ttl=None: ({"characters": ["Frieren", "Fern"], "episode_titles": ["Episode 8 - The Journey's End"]}, "cache"),
    )
    terms, detail = at.universe("Frieren Beyond Journeys End (2023)")
    assert {"Frieren", "Fern", "The Journey's End"} <= terms
    assert detail["method"] == "search" and detail["anilist_id"] == 1


def test_universe_with_no_resolution_returns_nothing_and_a_reason(monkeypatch):
    monkeypatch.setattr(at, "_graphql", lambda q, v: {"Page": {"media": []}})
    terms, detail = at.universe("Unknowable Show")
    assert terms == set() and detail["reason"] == "no-match"


def test_declaring_the_source_gives_a_glossary_a_universe_without_a_wiki(monkeypatch):
    monkeypatch.setattr(
        ga.anilist_titles, "universe", lambda show, year=None, explicit_id=None: ({"Frieren", "Fern"}, {"method": "search"})
    )
    titles, method, detail = ga.episode_admission_titles(
        "/lib/Show/Season 01/Show - S01E01.mkv",
        {ga.TITLES_SOURCE_KEY: ga.TITLES_SOURCE_ANILIST},
        "",
        "Show",
    )
    assert titles == {"Frieren", "Fern"}
    assert method == ga.METHOD_ANILIST
    assert detail["anilist"]["method"] == "search"


def test_without_the_source_nothing_changes(monkeypatch):
    def must_not_run(*a, **k):
        raise AssertionError("anilist asked for a glossary that did not declare it")

    monkeypatch.setattr(ga.anilist_titles, "universe", must_not_run)
    titles, method, _ = ga.episode_admission_titles("/lib/Show/Season 01/Show - S01E01.mkv", {}, "https://x/api.php", "Show")
    assert titles is None and method == "unscoped"


def test_without_patterns_an_empty_source_answer_stays_unscoped(monkeypatch):
    monkeypatch.setattr(ga.anilist_titles, "universe", lambda *a, **k: (set(), {"reason": "no-match"}))
    titles, method, detail = ga.episode_admission_titles(
        "/lib/Show/Season 01/Show - S01E01.mkv",
        {ga.TITLES_SOURCE_KEY: ga.TITLES_SOURCE_ANILIST},
        "https://x/api.php",
        "Show",
    )
    assert titles is None and method == "unscoped"
    assert detail["anilist"]["reason"] == "no-match"


def test_the_source_backs_a_pattern_whose_pages_do_not_exist(monkeypatch):
    """AniList answers where the hand-written page format has no page, and the method says so."""
    monkeypatch.setattr(ga.glossary_verify, "episode_page_titles", lambda api, show, pages: (set(), [], list(pages)))
    monkeypatch.setattr(ga.anilist_titles, "universe", lambda *a, **k: ({"Frieren", "Fern"}, {"method": "search"}))
    titles, method, detail = ga.episode_admission_titles(
        "/lib/Show/Season 01/Show - S01E01.mkv",
        {ga.TITLES_SOURCE_KEY: ga.TITLES_SOURCE_ANILIST, "episode_page_pattern_relative": "S{season:02d}E{e:02d}"},
        "https://x/api.php",
        "Show",
    )
    assert titles == {"Frieren", "Fern"} and method == ga.METHOD_ANILIST
    assert detail["nfo_tag_missing"] is False


def test_an_empty_source_answer_does_not_mask_the_wiki(monkeypatch):
    monkeypatch.setattr(ga.glossary_verify, "episode_page_titles", lambda api, show, pages: (set(), [], list(pages)))
    monkeypatch.setattr(ga.anilist_titles, "universe", lambda *a, **k: (set(), {"reason": "no-match"}))
    monkeypatch.setattr(ga.glossary_verify, "fetch_titles", lambda api, show: ["WikiName"])
    titles, method, _ = ga.episode_admission_titles(
        "/lib/Show/Season 01/Show - S01E01.mkv",
        {ga.TITLES_SOURCE_KEY: ga.TITLES_SOURCE_ANILIST, "episode_page_pattern_relative": "S{season:02d}E{e:02d}"},
        "https://x/api.php",
        "Show",
    )
    assert titles == {"WikiName"}
    assert method in ("fallback-allpages", "no-episode-tag")


def test_search_name_strips_the_folder_suffix_but_keeps_the_title():
    assert at.search_name("Demon Slayer: Kimetsu no Yaiba (2019) [tvdbid-348545]") == ("Demon Slayer: Kimetsu no Yaiba")
    assert at.search_name("Frieren Beyond Journeys End (2023)") == "Frieren Beyond Journeys End"
    assert at.search_name("86 Eighty Six") == "86 Eighty Six"


def test_a_rate_limit_is_waited_out_once(monkeypatch):
    import io
    import urllib.error

    calls = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return io.BytesIO(b'{"data": {"Media": {"id": 7}}}').read()

    def fake_urlopen(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(at.ANILIST_URL, 429, "slow down", {}, io.BytesIO(b""))
        return Response()

    monkeypatch.setattr(at.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(at, "RETRY_PAUSE", 0)
    assert at._graphql(at.ONE_MEDIA_QUERY, {"id": 7})["Media"]["id"] == 7
    assert len(calls) == 2


def test_a_second_rate_limit_is_reported_not_retried_forever(monkeypatch):
    import io
    import urllib.error

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(at.ANILIST_URL, 429, "slow down", {}, io.BytesIO(b""))

    monkeypatch.setattr(at.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(at, "RETRY_PAUSE", 0)
    with pytest.raises(urllib.error.HTTPError):
        at._graphql(at.ONE_MEDIA_QUERY, {"id": 7})
