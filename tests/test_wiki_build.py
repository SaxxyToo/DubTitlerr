"""#537: a glossary built from the wiki's own lists. Invented shows; no network, no video."""

import json
import os
import urllib.parse

import pytest

from dubtitlerr.core import reftracks
from dubtitlerr.glossary import glossary, wiki_api, wiki_build
from dubtitlerr.glossary.wiki_build import UNDECIDED, Episode, build, forms


@pytest.fixture(autouse=True)
def words(tmp_path, monkeypatch):
    path = tmp_path / "words"
    path.write_text("light\nking\ndemon\nstark\nthe\nwatch\ngrave\nsaid\nwent\nrunner\n")
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(path))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_ORDINARY", None)
    monkeypatch.setattr(wiki_build, "PAUSE", 0)


def page(kind, *also):
    return {"kind": kind, "also": list(also)}


def episode(*lines):
    """One cue every ten seconds."""
    return Episode([(i * 10.0, i * 10.0 + 2, t) for i, t in enumerate(lines)])


def named(entries):
    return {e["name"]: e for e in entries}


def test_an_entry_says_what_it_is_where_it_is_from_and_how_it_is_used():
    pages = {"Light Yagara": page("character", "Yagara Light", "Second Vessa"), "Brakk": page("place")}
    out = named(build(pages, [episode("I met Yagara.", "So Yagara is Second Vessa."), episode("Go, Yagara!")]))
    assert out["Light Yagara"] == {
        "name": "Light Yagara",
        "kind": "character",
        "wiki_page": "Light Yagara",
        "used": 4,
        "episodes": 2,
        "short_names": ["Yagara"],  # "Light" is not used as a name here
        "also_called": ["Second Vessa"],  # the swapped name is not another name
    }
    assert "Brakk" not in out  # on the wiki, never mentioned


def test_an_english_word_is_a_name_only_where_the_subtitles_write_it_as_one():
    pages = {"Stark": page("character"), "Demon King": page("character")}
    ordinary = [episode("Stark light.", "A stark light.", "The demon king went.")]
    assert "Stark" not in named(build(pages, ordinary))
    out = named(build(pages, [episode("I saw Stark.", "Did Stark go?", "Then Stark said so.", "The Demon King went.")]))
    assert "Stark" in out and "short_names" not in out["Demon King"]


def test_a_shared_surname_is_a_name_but_no_evidence_for_either_character():
    pages = {"Misa Amara": page("character"), "Teru Amara": page("character")}
    unsure = build(pages, [episode("Is Amara here?", "So Amara left.")])
    assert [(e["name"], e["kind"]) for e in unsure] == [("Amara", "character")]
    out = named(build(pages, [episode("Is Amara here?", "I saw Misa.")]))
    assert list(out) == ["Misa Amara"] and out["Misa Amara"]["used"] == 1


def test_two_pages_of_one_name_are_one_entry_and_lists_and_possessions_are_none():
    pages = {
        "Watara (film)": page("character", "Old Watara"),
        "Watara": page("character"),
        "Characters": page("character"),
        "Watara's watch": page("term"),
    }
    out = build(pages, [episode("I am Watara.", "Watara's watch! Watara's watch!", "The Characters, Old Watara.")])
    assert [(e["name"], e["wiki_page"], e.get("also_called")) for e in out] == [("Watara", "Watara", ["Old Watara"])]


def test_the_subtitles_decide_the_accent_and_long_vowel_marks_never_stay():
    pages = {"Tōmaru": page("character"), "Übbel": page("character"), "Führar": page("character")}
    out = named(build(pages, [episode("I saw Tomaru.", "I saw Übbel.", "I saw Fuhrar.")]))
    assert set(out) == {"Tomaru", "Übbel", "Fuhrar"} and out["Tomaru"]["wiki_page"] == "Tōmaru"


def test_a_name_the_wiki_does_not_list_is_left_for_a_person():
    pages = {"Korrin": page("character")}
    text = ["So Korrin and Gehhen.", "Is Gehhen here?", "It's Korrin-san.", "The Korrins.", "I'm HERE."]
    out = build(pages, [episode(*text, *text)])
    assert [(e["name"], e["kind"]) for e in out] == [("Korrin", "character"), ("Gehhen", UNDECIDED)]


def test_forms_lists_every_way_a_name_is_written():
    assert forms({"name": "A B", "short_names": ["A"], "also_called": ["C"]}) == ["A B", "A", "C"]


def test_transcript_pieces_are_joined_into_words():
    doc = {"words": [{"text": " Kor", "start": 1, "end": 2}, {"text": "rin,", "start": 2, "end": 3}, {"text": " hi"}]}
    assert wiki_build.transcript_words(doc) == [(1, 3, "Korrin,")]
    assert wiki_build.transcript_words(None) == []


# --- The wiki -------------------------------------------------------------------------------------


@pytest.fixture
def wiki(monkeypatch):
    """categories: {name: [(ns, title)]}; redirects: {title: [titles]}. Two members a page."""

    class Wiki:
        categories: dict = {}
        redirects: dict = {}
        asked = 0
        down = False

    w = Wiki()

    def fake(url):
        w.asked += 1
        if w.down:
            raise OSError("down")
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        if "titles" in q:
            pages = {
                t: {"title": t, "redirects": [{"title": r} for r in w.redirects.get(t, [])]} for t in q["titles"][0].split("|")
            }
            return {"query": {"pages": pages}}
        rows = w.categories.get(q["cmtitle"][0].split(":", 1)[1], [])
        at = int(q.get("cmcontinue", ["0"])[0])
        more = {"continue": {"cmcontinue": str(at + 2)}} if at + 2 < len(rows) else {}
        return {"query": {"categorymembers": [{"ns": ns, "title": t} for ns, t in rows[at : at + 2]]}, **more}

    monkeypatch.setattr(wiki_api, "_http_json", fake)
    return w


def test_the_lists_are_read_to_the_end_with_sub_lists_and_other_names(wiki):
    wiki.categories = {
        "Characters": [(0, "Korrin"), (0, "Vessa"), (0, "Korrin/Gallery"), (14, "Category:Pirates"), (14, "Category:Images")],
        "Pirates": [(0, "Brakk"), (14, "Category:Characters")],
        "Images": [(0, "Picture")],
        "Locations": [(0, "Tessaly"), (0, "Brakk"), (0, "List of ports")],
    }
    wiki.redirects = {"Korrin": ["Captain Korrin"]}
    pages = wiki_build.wiki_pages("https://x/api.php")
    assert {t: p["kind"] for t, p in pages.items()} == {
        "Korrin": "character",
        "Vessa": "character",
        "Brakk": "character",
        "Tessaly": "place",
    }
    assert pages["Korrin"]["also"] == ["Captain Korrin"]


def test_a_wiki_that_stops_answering_never_replaces_a_complete_list(wiki, monkeypatch):
    wiki.categories = {"Characters": [(0, "Korrin")]}
    first = wiki_build.cached_pages("https://x/api.php", "Show")
    asked = wiki.asked
    assert wiki_build.cached_pages("https://x/api.php", "Show") == first and wiki.asked == asked
    monkeypatch.setattr(wiki_build, "LISTS_TTL", -1)
    wiki.down = True
    assert wiki_build.cached_pages("https://x/api.php", "Show") == first
    assert wiki_build.cached_pages("https://other/api.php", "Show") == {}


# --- terms, short names and names run together ---


def word_list(monkeypatch, tmp_path, *entries):
    path = tmp_path / "other-words"
    path.write_text("\n".join(entries))
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(path))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_ORDINARY", None)


def test_a_word_the_show_made_up_is_a_term_without_a_wiki_page():
    pages = {"Brakk": page("place")}
    out = named(build(pages, [episode("The nanoskin is torn.", "More nanoskin.")]))
    assert out["nanoskin"] == {"name": "nanoskin", "kind": "term", "used": 2, "episodes": 1}
    assert "nanoskin" not in named(build(pages, [episode("The nanoskin is torn.")])), "once can be a slip"


@pytest.mark.parametrize("word", ["watches", "runners", "lighted", "kingly", "demon-watch", "sayin"])
def test_ordinary_words_with_an_ending_are_no_terms(word, monkeypatch, tmp_path):
    word_list(monkeypatch, tmp_path, "light", "king", "demon", "watch", "runner", "saying", "the")
    lines = [f"The {word} went."] * 4
    assert word not in named(build({"Brakk": page("place")}, [episode(*lines), episode(*lines)]))


def test_a_lowercase_term_is_known_but_nothing_is_changed_to_it_by_a_guess():
    from dubtitlerr.glossary import draft

    view = draft.view({"entries": [{"name": "nanoskin", "kind": "term", "used": 6, "episodes": 2}]})
    assert view["phrases"] == ["nanoskin"] and view["names"] == []


def test_song_lyrics_are_no_terms():
    pages, spoken = {"Brakk": page("place")}, ["The nanoskin is torn."] * 2
    romaji = [f"sekai no hikari kimi to {w}" for w in ("mata", "ima", "koko")]
    out = named(build(pages, [episode(*romaji, "Sing the banzoo song", *spoken) for _ in range(6)]))
    assert "sekai" not in out and "hikari" not in out, "romaji"
    assert "banzoo" not in out, "the same line in every episode"


# --- questions nobody needs to answer ---


@pytest.mark.parametrize(
    ("word", "asked"),
    [
        ("Kyoujurou", False),  # the wiki's Kyojuro with its long vowels written out
        ("Kyojuro-san", False),
        ("K-Kyojuro", False),
        ("K-King", False),  # an ordinary word, stuttered
        ("King-sama", False),
        ("GIYUsTOMIOKA", False),
        ("IbaraKi", False),
        ("JOoY", False),
        ("BooTuber", True),
        ("BDs", True),
        ("Mechamaru", True),
        ("Kin-chan", True),
    ],
)
def test_what_a_person_is_asked_about(word, asked):
    lines = ["I saw Kyojuro.", f"I saw {word} there.", f"Then {word} went."]
    out = named(build({"Kyojuro": page("character")}, [episode(*lines)]))
    assert (word in out) is asked


# --- names several pages have ---


@pytest.fixture
def lucy(monkeypatch, tmp_path):
    word_list(monkeypatch, tmp_path, "Lucy", "Rebecca", "saw", "went")
    return episode("I saw Lucy.", "Is Lucy here?", "Then Lucy went.", "Rebecca!", "Rebecca?", "Go to Rebecca.")


def test_the_page_the_wiki_sends_a_name_to_owns_it(lucy):
    pages = {"Lucyna Kushi": page("character", "Lucy"), "Lucy Thack": page("character")}
    out = named(build(pages, [lucy]))
    assert out["Lucyna Kushi"]["also_called"] == ["Lucy"] and out["Lucyna Kushi"]["used"] == 3
    assert "Lucy Thack" not in out


def test_a_name_nobody_owns_is_still_a_name(lucy):
    pages = {"Lucy Thack": page("character"), "Lucy Kushi": page("character")}
    assert named(build(pages, [lucy]))["Lucy"]["kind"] == "character"


def test_a_character_page_of_exactly_that_name_needs_less_proof(lucy):
    assert "Rebecca" in named(build({"Rebecca": page("character")}, [lucy]))
    assert "Rebecca" not in named(build({"Rebecca": page("place")}, [lucy]))
    lower = episode("Such a rebecca.")
    assert "Rebecca" not in named(build({"Rebecca": page("character")}, [lucy, lower]))


def test_a_page_that_lists_characters_is_not_one():
    assert "Minor Characters" not in named(build({"Minor Characters": page("character")}, [episode("The Minor Characters.")]))


@pytest.mark.parametrize("junk", ["ltadori", "itis", "ohohoh", "ing", "youl"])
def test_misread_text_is_no_term(junk):
    lines = ["I saw Itadori."] + [f"The {junk} went."] * 4
    assert junk not in named(build({"Itadori": page("character")}, [episode(*lines), episode(*lines)]))


def test_a_short_lyric_is_no_term():
    out = named(
        build(
            {"Brakk": page("place")},
            [episode("nanimo kangaenaoshitemo", "nanimo", "cyberpsycho", "cyberpsycho") for _ in range(6)],
        )
    )
    assert not {"nanimo", "kangaenaoshitemo"} & set(out) and "cyberpsycho" in out


def test_a_term_is_written_as_the_subtitles_write_it():
    pages = {"Automail": page("term"), "Watch": page("term")}
    lines = ["Automail!", "My automail broke.", "Fix the automail.", "This automail is new.", "My watch went.", "The watch."]
    out = named(build(pages, [episode(*lines)]))
    assert "watch" not in out, "an ordinary word is no term, wiki page or not"
    assert out["automail"]["used"] == 4 and out["automail"]["wiki_page"] == "Automail" and "Automail" not in out


# --- a show without subtitles (#558) ---


def heard(*sentences):
    """One transcript: a word a second."""
    return [(float(i), i + 0.5, w) for i, w in enumerate(" ".join(sentences).split())]


def test_a_contraction_is_no_unknown_name():
    out = named(wiki_build.build_heard({"Brakk": page("place")}, wiki_build.spoken([heard(*["So I'll go."] * 6)])))
    assert out == {}


def test_the_cast_is_spelled_as_the_subtitles_spell_it():
    """AniList writes every long vowel; taken as it stands, right names were changed to "Tanjirou"."""
    cast = [{"name": "Kyoujirou Vale", "also": ["Jirou"]}, {"name": "Nobody Heere", "also": []}]
    cues = [(0, 1, "Kyojiro Vale!"), (1, 2, "Wait, Kyojiro."), (2, 3, "Jiro?")]
    pages = wiki_build.cast_pages(cast, [wiki_build.Episode(cues)])
    assert pages["Kyojiro Vale"] == {"kind": "character", "also": ["Jiro"]} and "Nobody Heere" in pages


def test_a_transcript_alone_gives_the_names_it_has_and_the_one_it_never_has_right():
    pages = {"Friedel": page("character"), "Himmer Stark": page("character"), "Brakk": page("place")}
    lines = ["I saw Freedel today.", "Then Himmer went."] * 5
    out = named(wiki_build.build_heard(pages, wiki_build.spoken([heard(*lines)])))
    assert out["Himmer Stark"]["short_names"] == ["Himmer"] and out["Friedel"]["kind"] == "character"
    assert "Brakk" not in out, "never heard, right or wrong"


@pytest.mark.parametrize(
    ("times", "names"),
    [(4, ["Friedel"]), (5, ["Freedol", "Freedal"])],  # too rare; two names fit as well
)
def test_a_doubtful_word_is_not_matched(times, names):
    pages = {n: page("character") for n in names}
    out = named(wiki_build.build_heard(pages, wiki_build.spoken([heard(*["I saw Freedel today."] * times)])))
    assert not set(names) & set(out)
    assert out.get("Freedel", {}).get("kind") == (UNDECIDED if times == 5 else None)


# --- Building a show's glossary from the web -------------------------------------------------------

CAST = [
    {"name": "Vale Korrin", "also": ["Rook", "Light"], "main": True},
    {"name": "Tolly Marsh", "also": [], "main": False},
]


@pytest.fixture
def show(tmp_path, monkeypatch):
    """A show whose wiki has three pages. Opening a video fails the test."""
    monkeypatch.setattr(reftracks, "references", lambda *a, **k: pytest.fail("a video was opened"))
    monkeypatch.setattr(wiki_api, "resolve_wiki", lambda *a, **k: "https://x/api.php")
    lists = {"Korrin Vale": page("character", "Rook"), "Brakk": page("place"), "Tolly Marsh": page("character")}
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: lists)
    monkeypatch.setattr(wiki_build.wiki_discover, "people", lambda title, anilist_id: CAST)
    monkeypatch.setattr(wiki_build.wiki_discover, "main_cast", lambda title: ("Vale Korrin",))
    monkeypatch.setattr(wiki_build.wiki_discover, "has_cast", lambda api, cast: True)
    monkeypatch.setattr(wiki_build.wiki_discover, "unsettled", lambda title: False)
    gloss = tmp_path / "glossaries" / "Lantern Bay.json"
    gloss.parent.mkdir()
    gloss.write_text(json.dumps({"show": "Lantern Bay", "names": ["Old"]}))
    return str(gloss)


def test_every_name_of_the_wiki_is_in_and_the_cast_is_marked(show):
    report = wiki_build.run(show)
    assert report == {"show": "Lantern Bay", "wiki": "https://x/api.php", "character": 2, "place": 1, "main": 1}
    now = json.load(open(show))
    assert now["built_from"] == "https://x/api.php" and now["version"] == 2
    assert now["entries"] == [
        {
            "name": "Korrin Vale",
            "kind": "character",
            "wiki_page": "Korrin Vale",
            "cast": 1,  # AniList writes the surname first
            "main": True,
            "short_names": ["Korrin", "Vale"],
            "also_called": ["Rook"],
        },
        {"name": "Tolly Marsh", "kind": "character", "wiki_page": "Tolly Marsh", "cast": 2, "short_names": ["Tolly", "Marsh"]},
        {"name": "Brakk", "kind": "place", "wiki_page": "Brakk"},
    ]


def test_nothing_new_writes_nothing_and_asks_the_wiki_nothing_more(show, monkeypatch):
    wiki_build.run(show)
    before = os.stat(show).st_mtime_ns
    monkeypatch.setattr(wiki_build.wiki_discover, "has_cast", lambda *a: pytest.fail("asked again"))
    assert wiki_build.run(show)["note"] == "nothing new" and os.stat(show).st_mtime_ns == before


def test_a_shared_surname_is_a_short_name_of_neither():
    out = named(wiki_build.from_web({"Korrin Vale": page("character"), "Tolly Vale": page("character")}, []))
    assert out["Korrin Vale"]["short_names"] == ["Korrin"] and out["Tolly Vale"]["short_names"] == ["Tolly"]


def test_a_sweep_joins_the_two_files_of_an_earlier_version(show, monkeypatch):
    second = os.path.join(os.path.dirname(show), "drafts", "Lantern Bay.json")
    os.makedirs(os.path.dirname(second))
    with open(second, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "wiki": "https://x/api.php", "episodes": 50, "entries": [{"name": "Zed", "kind": "term"}]}, f)
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: {})
    assert wiki_build.run(show)["note"] == "no wiki lists"
    now = json.load(open(show))
    assert now["entries"][0]["name"] == "Zed" and not os.path.exists(second)


def test_answers_to_an_earlier_versions_questions_are_kept(show):
    row = {"heard": "Koren", "means": "Korrin", "times": 3, "confirmed": 2}
    entries = [{"name": "Korrin", "kind": "character", "misheard_as": [row]}, {"name": "Yagara", "kind": "undecided"}]
    entries.append({"name": "Zed", "kind": "undecided"})
    said = {"yagara": "keep", "koren > korrin": "keep", "zed": "drop"}
    with open(show, "w", encoding="utf-8") as f:
        json.dump(
            {"show": "Lantern Bay", "version": 1, "built_from": "https://x/api.php", "entries": entries, "decisions": said}, f
        )
    wiki_build.run(show)
    now = json.load(open(show))
    assert now["added"] == [{"name": "Yagara", "kind": "term"}] and now["fixes"] == {"Koren": "Korrin"}
    assert [e["name"] for e in now["entries"]] == ["Korrin Vale", "Tolly Marsh", "Brakk", "Yagara"]


def test_a_saved_wiki_without_the_shows_cast_is_reported_not_switched(show, monkeypatch):
    """#646: Monster was saved with a wiki about monsters. The saved choice may be a person's, so it stays."""
    monkeypatch.setattr(wiki_build.wiki_discover, "has_cast", lambda api, cast: False)
    monkeypatch.setattr(wiki_build.wiki_discover, "fallback", lambda title: "https://y/api.php")
    wiki_build.run(show)
    now = json.load(open(show))
    assert now["better_wiki"] == "https://y/api.php" and now["built_from"] == "https://x/api.php"


def test_a_show_without_a_wiki_gets_its_cast(show, monkeypatch):
    monkeypatch.setattr(wiki_api, "resolve_wiki", lambda *a: None)
    wiki_build.run(show)
    now = json.load(open(show))
    first = {"name": "Vale Korrin", "kind": "character", "cast": 1, "main": True, "also_called": ["Rook"]}
    assert now["built_from"] is None and now["entries"][0] == first


def test_without_a_wiki_or_a_cast_the_file_stays_as_it_is(show, monkeypatch):
    before = open(show).read()
    monkeypatch.setattr(wiki_api, "resolve_wiki", lambda *a: None)
    monkeypatch.setattr(wiki_build.wiki_discover, "people", lambda title, anilist_id: [])
    assert "neither" in wiki_build.run(show)["note"] and open(show).read() == before


def test_a_glossary_from_the_wiki_is_not_replaced_when_the_wiki_is_gone(show, monkeypatch):
    wiki_build.run(show)
    before = open(show).read()
    monkeypatch.setattr(wiki_api, "resolve_wiki", lambda *a: None)
    assert wiki_build.run(show)["note"].startswith("kept") and open(show).read() == before


def test_while_the_wiki_is_only_busy_a_new_show_starts_with_its_cast_and_keeps_it(show, monkeypatch):
    monkeypatch.setattr(wiki_api, "resolve_wiki", lambda *a: None)
    monkeypatch.setattr(wiki_build.wiki_discover, "unsettled", lambda title: True)
    assert wiki_build.run(show)["character"] == 2, "a show never waits for its wiki"
    assert wiki_build.run(show)["note"].startswith("kept")


def test_the_wiki_found_once_is_not_looked_for_again(show, monkeypatch):
    asked = []
    monkeypatch.setattr(wiki_api, "resolve_wiki", lambda title, saved: asked.append(saved) or "https://x/api.php")
    wiki_build.run(show)
    wiki_build.run(show)
    assert asked == [None, "https://x/api.php"]
