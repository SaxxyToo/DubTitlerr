"""#636: which names an episode without translation subtitles is likely to say, from the show's wiki."""

import pytest

from dubtitlerr.glossary import glossary_verify, wiki_build, wiki_rank

API = "https://papermoon.fandom.com/api.php"
PAGE = "The Long Tide is the third episode. " + "Vessa rows. " * 40 + "Korrin waits. " * 60
LISTS = {
    "Ada Bram": {"kind": "character", "also": ["Ada"]},
    "Korrin": {"kind": "character", "also": []},
    "Cole": {"kind": "place", "also": []},
}


@pytest.fixture
def wiki(monkeypatch, tmp_path):
    """A small wiki; ``asked`` holds every query."""
    monkeypatch.setattr(glossary_verify, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(wiki_build, "cached_pages", lambda api, show: LISTS)
    asked = []

    def ask(api, query):
        asked.append(query)
        if "linkshere" in query:
            links = {"Ada Bram": 9, "Korrin": 2, "Cole": 5}
            return {"query": {"pages": {t: {"title": t, "linkshere": [{}] * n} for t, n in links.items()}}}
        return {"query": {"pages": {"1": {"title": "The Long Tide", "revisions": [{"slots": {"main": {"*": PAGE}}}]}}}}

    monkeypatch.setattr(wiki_build, "_ask", ask)
    return asked


@pytest.mark.parametrize(
    "name, title",
    [
        ("Paper Moon - S01E03 - 003 - The Long Tide [WEB-DL].mkv", "The Long Tide"),
        ("Paper Moon - S01E03 - The Long Tide.mkv", "The Long Tide"),
        ("Paper Moon - S01E03 - 24 Hours (1080p).mkv", "24 Hours"),
        ("Paper Moon - S01E03 - Episode 3.mkv", ""),
        ("Paper Moon - S01E03.mkv", ""),
        ("Paper.Moon.S01E03.The.Long.Tide.1080p.WEB.mkv", ""),
        ("Paper Moon 03.mkv", ""),
    ],
)
def test_the_title_comes_from_the_file_name(tmp_path, name, title):
    assert wiki_rank.episode_title(str(tmp_path / name)) == title


def test_the_nfo_title_wins(tmp_path):
    (tmp_path / "a S01E03 - Other.nfo").write_text("<episodedetails><title>The Long Tide</title></episodedetails>")
    assert wiki_rank.episode_title(str(tmp_path / "a S01E03 - Other.mkv")) == "The Long Tide"


def test_names_on_the_episode_page_come_first_then_the_most_linked(wiki):
    names = ["Cole", "Ada", "Vessa", "Korrin", "Nobody"]
    video = "Paper Moon - S01E03 - The Long Tide.mkv"
    assert wiki_rank.rank(names, "Paper Moon", API, video) == ["Korrin", "Vessa", "Ada", "Cole", "Nobody"]
    before = len(wiki)
    wiki_rank.rank(names, "Paper Moon", API, video)
    assert len(wiki) == before, "both answers are kept"


def test_a_page_about_something_else_is_not_the_episode(wiki):
    assert wiki_rank.episode_page(API, "The Long Tide") == PAGE
    assert wiki_rank.episode_page(API, "Harbor Lights") == ""


def test_the_given_order_stands_without_a_wiki_or_an_answer(wiki, monkeypatch):
    names = ["Cole", "Ada"]
    assert wiki_rank.rank(names, "Paper Moon", "", "x S01E03 - A Title.mkv") == names and not wiki

    def down(*a):
        raise OSError("down")

    monkeypatch.setattr(wiki_build, "_ask", down)
    assert wiki_rank.rank(names, "Paper Moon", API, "x S01E03 - A Title.mkv") == names


def test_a_huge_wiki_is_counted_in_part(monkeypatch):
    asked = []
    more = {"query": {"pages": {"1": {"title": "Ada", "linkshere": [{}]}}}, "continue": {"lhcontinue": "x"}}
    monkeypatch.setattr(wiki_build, "_ask", lambda api, query: asked.append(1) or more)
    assert (
        wiki_rank.link_counts(API, ["Ada"]) == {"Ada": wiki_rank.MAX_LINK_REQUESTS} and len(asked) == wiki_rank.MAX_LINK_REQUESTS
    )
