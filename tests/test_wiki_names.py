"""Names the subtitles and the show's wiki share, suggested for approval. Invented shows; no ffmpeg, no network."""

import json
import os

import pytest

from dubtitlerr.glossary import approval, glossary, glossary_acquire, mine_glossary, wiki_names
from dubtitlerr.glossary import glossary_verify as gv

TITLES = ["Korrin", "Korrin Vale (character)", "Port Tessaly", "The Broken Lantern", "Osk", "Marn's Oath", "Chapter 12"]
TEXT = """I saw Korrin there. Where is Korrin?
We sail to Tessaly. Then Tessaly it is.
That Lantern again. A Lantern!
Brask spoke. So Brask left."""


@pytest.fixture
def show(tmp_path, monkeypatch):
    """A show with two episodes, a glossary, a wiki and a word list. ``.text`` maps file name -> subtitles."""
    d = tmp_path / "media" / "Lantern Bay"
    d.mkdir(parents=True)
    for n in (1, 2):
        (d / f"S01E0{n}.mkv").write_bytes(b"x" * n)
    words = tmp_path / "words"
    words.write_text("lantern\nbroken\nport\noath\nchapter\n")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(words))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_ORDINARY", None)
    monkeypatch.setattr(gv, "resolve_wiki", lambda *a, **k: "https://lantern.fandom.com/api.php")
    monkeypatch.setattr(gv, "fetch_titles", lambda *a, **k: TITLES)

    class Show:
        dir = str(d)
        path = tmp_path / "Lantern Bay.json"
        text = {"S01E01.mkv": TEXT, "S01E02.mkv": ""}
        read: list = []

        def put(self, **cfg):
            self.path.write_text(json.dumps({"show": "Lantern Bay", "names": [], **cfg}))

        def load(self):
            return json.loads(self.path.read_text())

        def run(self):
            return wiki_names.run(str(self.path), self.dir)

    s = Show()
    s.text, s.read = dict(Show.text), []

    def subs(video):
        s.read.append(os.path.basename(video))
        return s.text[os.path.basename(video)]

    monkeypatch.setattr(mine_glossary, "eng_sub_text", subs)
    s.put()
    return s


def test_a_name_on_the_wiki_and_in_the_subtitles_is_suggested_not_written(show):
    rep = show.run()
    cfg = show.load()
    assert rep["suggested"] == 2 and cfg["names"] == []
    assert sorted(cfg["flagged"]) == ["Korrin", "Tessaly"]  # Lantern is an English word; Brask is not on the wiki
    assert cfg["flagged"]["Tessaly"] == {
        "reason": "awaiting-approval",
        "canonical": "Tessaly",
        "source": "wiki",
        "wiki_page": "Port Tessaly",
        "variant_count": 2,
        "episodes": 1,
    }
    assert approval.proposals(cfg) == ["Korrin", "Tessaly"]


def test_accepting_adds_the_name_and_rejecting_is_remembered(show):
    show.run()
    cfg = glossary_acquire.record_decision(show.load(), "Korrin", accept=True)
    cfg = glossary_acquire.record_decision(cfg, "Tessaly", accept=False)
    assert cfg["names"] == ["Korrin"] and not cfg.get("hard_fixes")
    show.path.write_text(json.dumps(cfg))
    assert show.run()["suggested"] == 0 and not show.load().get("flagged")


@pytest.mark.parametrize(
    "cfg",
    [
        {"names": ["Korrin", "Tessaly"]},
        {"phrases": ["Korrin of Tessaly"]},
        {"hard_fixes": {"Korrin": "x", "Tessaly": "y"}},
        {"flagged": {"korrin": "low-confidence", "Tessaly": {"reason": "no-wiki-match"}}},
    ],
)
def test_nothing_already_handled_is_suggested(show, cfg):
    show.put(**cfg)
    before = show.path.read_bytes()
    assert show.run()["suggested"] == 0 and show.path.read_bytes() == before


def test_a_name_acquire_filed_as_known_by_itself_is_still_suggested(show):
    show.put(known=["Korrin"], review_rulings={"korrin": {"by": "auto", "decision": "dismiss"}})
    assert show.run()["suggested"] == 2


def test_one_mention_or_only_sentence_starts_is_not_enough(show):
    show.text["S01E01.mkv"] = "Korrin left. Korrin came back.\nWe sail to Tessaly."
    assert show.run()["suggested"] == 0


def test_an_episode_is_read_once_and_a_changed_one_again(show):
    show.text["S01E02.mkv"] = "To Korrin!"
    assert show.run()["read"] == 2
    show.read.clear()
    assert show.run()["read"] == 0 and show.read == []
    with open(os.path.join(show.dir, "S01E02.mkv"), "ab") as f:
        f.write(b"more")
    show.run()
    assert show.read == ["S01E02.mkv"]


def test_an_episode_without_subtitles_is_asked_again(show):
    show.run()
    show.read.clear()
    show.run()
    assert show.read == ["S01E02.mkv"]  # a failed read looks the same, so it must not be remembered


def test_a_request_reads_only_its_episodes_and_a_stop_keeps_what_was_read(show, monkeypatch):
    monkeypatch.setenv("GENERATE_ONLY_RE", "S01E01")
    show.run()
    assert show.read == ["S01E01.mkv"]
    monkeypatch.delenv("GENERATE_ONLY_RE")
    monkeypatch.setattr(wiki_names, "stop_requested", lambda: True)
    show.read.clear()
    assert show.run()["episodes"] == 1 and show.read == []


def test_without_the_word_list_or_a_wiki_nothing_is_read(show, monkeypatch):
    monkeypatch.setattr(gv, "fetch_titles", lambda *a, **k: [])
    assert show.run()["note"] == "no wiki titles"
    monkeypatch.setattr(glossary, "WORDLIST_PATH", "/nonexistent")
    monkeypatch.setattr(glossary, "_WORDS", None)
    assert "word list" in show.run()["note"]
    assert show.read == [] and "flagged" not in show.load()


def test_a_busy_glossary_is_left_alone(show, monkeypatch):
    from dubtitlerr.glossary import glossary_lock

    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0")
    with glossary_lock.locked(str(show.path), "webui"):
        assert show.run()["note"] == "glossary busy"
    assert "flagged" not in show.load()


@pytest.mark.parametrize(("title", "read"), [("English (Dubtitle)", False), ("English SDH", False), ("Full Subtitles", True)])
def test_the_subtitle_reader_never_takes_dub_captions(monkeypatch, tmp_path, title, read):
    """#479: dub captions are for scoring only, so the glossary must not learn from them."""
    streams = {"streams": [{"index": 2, "codec_name": "ass", "tags": {"language": "eng", "title": title}}]}
    extracted = []

    class Done:
        stdout = json.dumps(streams)

    def fake(cmd, **k):
        if cmd[0] == "ffmpeg":
            extracted.append(cmd)
        return Done()

    monkeypatch.setattr(mine_glossary.subprocess, "run", fake)
    mine_glossary.eng_sub_text(str(tmp_path / "e.mkv"))
    assert bool(extracted) is read
