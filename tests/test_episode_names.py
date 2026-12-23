"""#645: which of a show's names one episode uses. An invented show; no network, no video."""

import json
import os
from types import SimpleNamespace

import pytest

from dubtitlerr.core import artifact_store
from dubtitlerr.glossary import episode_names, glossary, wiki_api, wiki_build

API = "https://papermoon.fandom.com/api.php"
PAGE = (
    "The Long Tide is the third episode. [[Vessa Tarn|Vessa]] rows to Iron Harbor. "
    + "Vessa waits. " * 60
    + "\n== Voice cast ==\nBrakk by Somebody. Brakk. Brakk.\n== Plot ==\nKorrin hides.<ref>Rook said so</ref>"
)
ENTRIES = [
    {"name": "Korrin Vale", "kind": "character", "wiki_page": "Korrin Vale", "cast": 1, "main": True, "short_names": ["Korrin"]},
    {"name": "Vessa Tarn", "kind": "character", "wiki_page": "Vessa Tarn", "cast": 2, "short_names": ["Vessa", "Tarn"]},
    {"name": "Brakk", "kind": "character", "wiki_page": "Brakk"},
    {"name": "Rook", "kind": "character", "wiki_page": "Rook"},
    {"name": "Iron Harbor", "kind": "place", "wiki_page": "Iron Harbor"},
]
DATA = {"show": "Paper Moon", "version": 2, "built_from": API, "entries": ENTRIES}


@pytest.fixture
def wiki(monkeypatch, tmp_path):
    """A small wiki; ``asked`` holds every query."""
    monkeypatch.setattr(wiki_api, "CACHE_DIR", str(tmp_path / "cache"))
    asked = []

    def ask(api, query):
        asked.append(query)
        return {"query": {"pages": {"1": {"title": "The Long Tide", "revisions": [{"slots": {"main": {"*": PAGE}}}]}}}}

    monkeypatch.setattr(wiki_build, "_ask", ask)
    return asked


def names(chosen):
    return [e["name"] for e in chosen["entries"]]


def track(*lines, dub_like=False):
    return SimpleNamespace(dub_like=dub_like, events=[SimpleNamespace(start=i, end=i + 1, text=t) for i, t in enumerate(lines)])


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
    assert episode_names.episode_title(str(tmp_path / name)) == title


def test_the_nfo_gives_the_title_and_a_summary(tmp_path):
    (tmp_path / "a S01E03 - Other.nfo").write_text("<title>The Long Tide</title><plot>Rook &amp; Vessa meet.</plot>")
    video = str(tmp_path / "a S01E03 - Other.mkv")
    assert episode_names.episode_title(video) == "The Long Tide"
    assert episode_names.summary(video) == "The Long Tide Rook & Vessa meet."


def test_a_page_about_something_else_is_not_the_episode(wiki):
    assert episode_names.episode_page(API, "The Long Tide") == PAGE
    assert episode_names.episode_page(API, "Harbor Lights") == ""


def test_the_web_gives_who_the_episodes_page_mentions_and_the_main_characters(wiki, tmp_path):
    video = str(tmp_path / "Paper Moon - S01E03 - The Long Tide.mkv")
    chosen = episode_names.pick(DATA, video, [])
    assert names(chosen) == ["Korrin Vale", "Vessa Tarn", "Iron Harbor"], "not the voice cast, not a footnote"
    assert chosen["prompt"] == ["Vessa", "Korrin", "Vale", "Iron Harbor", "Tarn"]
    episode_names.pick(DATA, video, [])
    assert len(wiki) == 1, "the page is kept"


def test_when_the_wiki_is_down_the_summary_and_the_cast_are_left(monkeypatch, tmp_path):
    def down(*a):
        raise OSError("down")

    monkeypatch.setattr(wiki_api, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(wiki_build, "_ask", down)
    (tmp_path / "x S01E03.nfo").write_text("<title>The Long Tide</title><plot>Rook returns.</plot>")
    chosen = episode_names.pick(DATA, str(tmp_path / "x S01E03.mkv"), [])
    assert names(chosen) == ["Rook"] and chosen["prompt"] == ["Rook", "Korrin", "Vale", "Tarn", "Vessa"]


def test_subtitles_say_exactly_which_and_the_web_is_not_asked(monkeypatch):
    monkeypatch.setattr(episode_names, "_from_web", lambda *a: pytest.fail("asked the web"))
    chosen = episode_names.pick(DATA, "x.mkv", [track("I saw Rook.", "And Yagara?", "Yes, Yagara. Yagara!")])
    assert names(chosen) == ["Rook", "Yagara"] and chosen["entries"][1]["kind"] == "undecided"


def test_the_dubs_own_captions_pick_names_but_add_no_word():
    """#630 and #479."""
    chosen = episode_names.pick(DATA, "x.mkv", [track("I saw Rook.", "Yagara. Yes, Yagara. Oh, Yagara!", dub_like=True)])
    assert names(chosen) == ["Rook"]


def test_the_transcript_adds_the_names_it_has_right():
    words = [{"text": " " + w, "start": i, "end": i + 0.5} for i, w in enumerate("I saw Brakk today.".split())]
    web = {"from": "web", "entries": ENTRIES[:1], "prompt": []}
    assert names(episode_names.with_heard(DATA, web, words)) == ["Brakk", "Korrin Vale"]
    subs = {"from": "subtitles", "entries": ENTRIES[:1]}
    assert episode_names.with_heard(DATA, subs, words) == subs


def test_without_a_wiki_the_cast_is_spelled_as_the_episode_spells_it():
    data = {**DATA, "built_from": None, "entries": [{"name": "Kyojirou", "kind": "character", "cast": 1}]}
    assert names(episode_names.pick(data, "x.mkv", [track("Kyojiro!", "Wait, Kyojiro.")])) == ["Kyojiro"]


def test_every_step_reads_the_same_names_and_a_person_has_the_last_word(tmp_path):
    path, stem = str(tmp_path / "Paper Moon.json"), str(tmp_path / "ep")
    data = {**DATA, "decisions": {"rook": "drop"}, "added": [{"name": "Tolly", "kind": "place"}], "fixes": {"Coren": "Korrin"}}
    with open(path, "w") as f:
        json.dump({**data, "entries": [*ENTRIES, *data["added"]]}, f)
    episode_names.store(stem, data, {"from": "subtitles", "entries": [ENTRIES[3], ENTRIES[2]]})
    now = glossary.load(path, stem)
    assert now["names"] == ["Brakk", "Tolly"] and now["token_fixes"] == {"coren": "Korrin"}
    assert "Korrin" in glossary.load(path)["names"], "without an episode: the whole show"


def test_an_episode_from_before_goes_by_its_transcript(tmp_path):
    path, stem = str(tmp_path / "Paper Moon.json"), str(tmp_path / "ep")
    with open(path, "w") as f:
        json.dump(DATA, f)
    assert glossary.load(path, stem)["names"] == [], "nothing is known about it yet, and nothing is stored"
    words = [{"text": " " + w, "start": i, "end": i + 0.5} for i, w in enumerate("I saw Brakk today.".split())]
    artifact_store.put_json(stem, "words", {"words": words})
    assert glossary.load(path, stem)["names"] == ["Brakk"]
    assert artifact_store.get_json(stem, episode_names.KIND)["from"] == "transcript"


def test_names_from_another_wiki_are_chosen_again(tmp_path):
    stem = os.path.join(str(tmp_path), "ep")
    episode_names.store(stem, DATA, {"from": "web", "entries": []})
    assert episode_names.stored(stem, DATA) and episode_names.stored(stem, {**DATA, "built_from": "https://y/api.php"}) is None
