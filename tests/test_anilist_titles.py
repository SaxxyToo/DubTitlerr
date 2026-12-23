"""AniList title/name source: strict resolution, honest failure, and the glossary wiring."""

import json
import os

import pytest

from dubtitlerr.glossary import anilist_titles as at
from dubtitlerr.glossary import glossary_acquire as ga
from dubtitlerr.glossary import glossary_verify as gv

REAL_GRAPHQL = at._graphql  # before conftest closes the network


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
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path / "anilist"))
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
    os.makedirs(gv.CACHE_DIR, exist_ok=True)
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


def test_another_title_of_the_show_finds_it_when_the_folder_name_does_not(monkeypatch):
    asked = []

    def fake(q, v):
        asked.append(v["search"])
        found = [media(title={"romaji": "Jigoku", "english": "Hell’s Garden: Part One"})] if v["search"] == "Jigoku" else []
        return {"Page": {"media": found}}

    monkeypatch.setattr(at, "_graphql", fake)
    assert at.resolve("Hells Garden")[1] == "no-match"
    got, method = at.resolve("Hells Garden", aliases=["Jigoku"])
    assert method == "search" and got["id"] == 1 and asked[-1] == "Jigoku"


def test_a_search_that_finds_only_other_shows_goes_on_to_the_next_title(monkeypatch):
    other = media(id=9, title={"romaji": "X", "english": "Other"})
    monkeypatch.setattr(
        at, "_graphql", lambda q, v: {"Page": {"media": [media() if v["search"] == "Sousou no Frieren" else other]}}
    )
    assert at.resolve("Frieren Again", aliases=["Sousou no Frieren"])[0]["id"] == 1


# --- acquire: the wiki when there is one, AniList when there is not ------------------------------


@pytest.fixture
def acquire(tmp_path, monkeypatch):
    """Run acquire on a show whose transcript says Korin (five times); no wiki unless ``wiki`` is given."""
    words = "I saw Korin there. " * 5
    monkeypatch.setattr(ga, "_iter_episode_texts", lambda d: [("s1", words)])
    monkeypatch.setattr(ga, "context_lines", lambda *a, **k: {})
    monkeypatch.setattr(ga, "escalate", lambda proposals, *a, **k: proposals)
    monkeypatch.setattr(ga, "unmatched", lambda *a, **k: [])
    monkeypatch.setattr(ga, "source_gate", lambda proposals: proposals)
    monkeypatch.setattr(ga, "find_video", lambda s: None)
    monkeypatch.setattr(ga.glossary_verify, "acquire_problem", lambda *a, **k: "")
    monkeypatch.setattr(ga.wiki_discover, "anidb_titles", lambda title: ["Alias"])
    fix = {"variant": "Korin", "canonical": "Korrin", "verdict": "apply", "variant_count": 5, "canonical_count": 0}
    fix.update({"score": 0.9, "bound": 0.0, "reason": "test"})
    seen = {}

    def propose(counts, mid, titles, *a, **k):
        seen["titles"] = titles
        return [dict(fix)]

    monkeypatch.setattr(ga, "propose", propose)
    path = tmp_path / "Lantern Bay (2021).json"

    def run(wiki=None, anilist=(set(), {"method": "no-match"}), **cfg):
        path.write_text(json.dumps({"show": "Lantern Bay (2021)", "names": [], **cfg}))
        monkeypatch.setattr(ga.glossary_verify, "resolve_wiki", lambda *a, **k: wiki)
        monkeypatch.setattr(ga.glossary_verify, "fetch_titles", lambda *a, **k: ["Korrin", "Wiki Page"])

        def universe(show, **k):
            seen["asked"] = (show, k)
            return anilist

        monkeypatch.setattr(ga.anilist_titles, "universe", universe)
        seen.pop("asked", None)
        return ga._acquire(str(path), str(tmp_path), apply=True), json.loads(path.read_text()), seen

    return run


def test_a_show_with_no_wiki_is_checked_against_anilist_and_a_person_decides(acquire):
    _rep, cfg, seen = acquire(anilist=({"Korrin", "Start"}, {"method": "search"}), anilist_id=7)
    assert seen["titles"] == ["Korrin", "Start"]
    assert seen["asked"] == ("Lantern Bay (2021)", {"year": 2021, "explicit_id": 7, "aliases": ["Alias"]})
    assert not cfg.get("hard_fixes")  # AniList's spelling need not be the dub's
    assert cfg["flagged"]["Korin"]["reason"] == "awaiting-approval" and cfg["flagged"]["Korin"]["canonical"] == "Korrin"


def test_a_show_with_a_wiki_never_asks_anilist(acquire):
    _rep, cfg, seen = acquire(wiki="https://x.fandom.com/api.php", anilist_id=7)
    assert "asked" not in seen and seen["titles"] == ["Korrin", "Wiki Page"]
    assert cfg["flagged"]["Korin"]["canonical"] == "Korrin" and not cfg.get("hard_fixes")  # a person's call either way (#450)


def test_neither_a_wiki_nor_anilist_changes_nothing_and_says_why(acquire):
    rep, cfg, _seen = acquire()
    assert rep["note"] == "wiki unresolved" and rep["anilist"] == {"method": "no-match"}
    assert cfg == {"show": "Lantern Bay (2021)", "names": []}


def test_wiki_page_patterns_are_ignored_without_a_wiki(acquire, monkeypatch):
    monkeypatch.setattr(ga, "episode_admission_titles", lambda *a, **k: pytest.fail("patterns name wiki pages"))
    acquire(anilist=({"Korrin"}, {"method": "search"}), episode_page_pattern_relative="Episode {e}")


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
    assert REAL_GRAPHQL(at.ONE_MEDIA_QUERY, {"id": 7})["Media"]["id"] == 7
    assert len(calls) == 2


def test_a_second_rate_limit_is_reported_not_retried_forever(monkeypatch):
    import io
    import urllib.error

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(at.ANILIST_URL, 429, "slow down", {}, io.BytesIO(b""))

    monkeypatch.setattr(at.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(at, "RETRY_PAUSE", 0)
    with pytest.raises(urllib.error.HTTPError):
        REAL_GRAPHQL(at.ONE_MEDIA_QUERY, {"id": 7})


@pytest.mark.parametrize(
    "text, line",
    [
        ("A rower from the harbor. She is loud.", "A rower from the harbor."),
        ("__Height:__ 171 cm\n\n[Vessa](https://x/1)'s sister.", "Vessa's sister."),
        ("Dr. Vale runs the harbor. More.", "Dr. Vale runs the harbor."),
        ("~!She dies.!~ A rower.", "A rower."),
        ("A rower. ~!Who is never closed", "A rower."),
        ("~!Only a spoiler!~", ""),
        (None, ""),
    ],
)
def test_who_is_the_first_sentence_without_spoilers_links_or_facts(text, line):
    assert at.who(text) == line


def test_a_long_line_is_cut_between_words():
    line = at.who("word " * 100)
    assert len(line) <= at.WHO_MAX + 1 and line.endswith("word…")


def test_people_have_their_other_names_as_a_subtitle_writes_them(monkeypatch):
    node = {
        "name": {"full": "Korrin Vale", "alternative": ["Rook (\u30eb)", "\u30b3\u30ea\u30f3", "Al"]},
        "gender": "Female",
        "description": "A rower.",
    }
    chars = {
        "pageInfo": {"hasNextPage": False},
        "edges": [{"role": "MAIN", "node": node}, {"role": "BACKGROUND", "node": {"name": {}}}],
    }
    monkeypatch.setattr(at, "_graphql", lambda query, variables: {"Media": {"characters": chars}})
    assert at.people(7) == [{"name": "Korrin Vale", "also": ["Rook"], "role": "main", "gender": "female", "who": "A rower."}]
    monkeypatch.setattr(at, "_graphql", lambda *a: (_ for _ in ()).throw(OSError("down")))
    assert at.people(7) == [] == at.people(0)
