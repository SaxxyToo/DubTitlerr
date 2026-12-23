"""#537: a glossary built from the wiki's own lists. Invented shows; no network, no video."""

import json
import os
import urllib.parse

import pytest

from dubtitlerr.core import artifact_store, reftracks
from dubtitlerr.glossary import glossary, wiki_build
from dubtitlerr.glossary import wiki_api as gv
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


def episode(*lines, heard=()):
    """One cue every ten seconds; ``heard`` puts (cue number, word) into the transcript at that cue."""
    cues = [(i * 10.0, i * 10.0 + 2, t) for i, t in enumerate(lines)]
    return Episode(cues, [(i * 10.0 + 1, i * 10.0 + 1.5, w) for i, w in heard])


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


def test_a_shared_surname_is_no_evidence_for_either_character():
    pages = {"Misa Amara": page("character"), "Teru Amara": page("character")}
    unsure = build(pages, [episode("Is Amara here?", "So Amara left.")])
    assert [(e["name"], e["kind"]) for e in unsure] == [("Amara", UNDECIDED)]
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


def test_a_mishearing_needs_the_subtitle_to_have_the_name_at_that_moment():
    pages = {"Korrin": page("character"), "Korran": page("character")}
    lines = ["I saw Korrin.", "Is Korrin here?", "Nobody.", "Nothing."]
    row = {"heard": "Koren", "means": "Korrin", "times": 2, "confirmed": 2}
    assert named(build(pages, [episode(*lines, heard=[(0, "Koren"), (1, "Koren.")])]))["Korrin"]["misheard_as"] == [row]
    for heard in ([(0, "Koren")], [(2, "Koren"), (3, "Koren")]):  # once; and never beside the name
        assert "misheard_as" not in named(build(pages, [episode(*lines, heard=heard)]))["Korrin"]


@pytest.mark.parametrize(
    ("word", "extra"),
    [
        ("Korran", ()),  # another character of the wiki, even one never mentioned
        ("Koren", ("My friend Koren.",)),  # the subtitles use the word: it may be somebody else
        ("koren", ()),  # not said as a name
    ],
)
def test_a_word_that_may_be_somebody_else_is_never_a_mishearing(word, extra):
    pages = {"Korrin": page("character"), "Korran": page("character")}
    ep = episode("I saw Korrin.", "Is Korrin here?", *extra, heard=[(0, word), (1, word)])
    assert not any(e.get("misheard_as") for e in build(pages, [ep]))


def test_an_english_word_is_never_a_mishearing(monkeypatch):
    monkeypatch.setattr(glossary, "_WORDS", {"dammit"})
    monkeypatch.setattr(glossary, "_ORDINARY", {"dammit"})
    ep = episode("I saw Damit.", "Is Damit here?", heard=[(0, "Dammit"), (1, "Dammit")])
    assert not any(e.get("misheard_as") for e in build({"Damit": page("character")}, [ep]))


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

    monkeypatch.setattr(gv, "_http_json", fake)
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


# --- Reading the show and writing the draft -------------------------------------------------------


@pytest.fixture
def show(tmp_path, monkeypatch):
    media = tmp_path / "media" / "Lantern Bay" / "Season 01"
    media.mkdir(parents=True)
    for n in (1, 2):
        (media / f"E0{n}.mkv").write_bytes(b"x" * n)
    read = []

    def references(video, sample_text=None, **_k):
        read.append((os.path.basename(video), sample_text))
        if video.endswith("E02.mkv"):
            return []
        cue = [reftracks.Event(0.0, 2.0, "I saw Korrin."), reftracks.Event(10.0, 12.0, "Is Korrin here?")]
        return [
            reftracks.Track(0, "ass", "eng", "", reftracks.PROVENANCE_NATIVE, reftracks.ROLE_TRANSLATION, True, 0.1, tuple(cue))
        ]

    monkeypatch.setattr(reftracks, "references", references)
    monkeypatch.setattr(gv, "resolve_wiki", lambda *a, **k: "https://x/api.php")
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: {"Korrin": page("character")})
    gloss = tmp_path / "glossaries" / "Lantern Bay.json"
    gloss.parent.mkdir()
    gloss.write_text(json.dumps({"show": "Lantern Bay", "names": ["Old"]}))
    return str(gloss), str(media.parent), read, str(media)


def test_the_glossary_is_built_into_the_shows_own_file(show):
    gloss, media, _read, season = show
    heard = [{"text": " Koren", "start": 1.0, "end": 1.5}, {"text": " Koren", "start": 11.0, "end": 11.5}]
    artifact_store.put_json(os.path.join(season, "E01"), "words", {"words": heard})
    rep = wiki_build.run(gloss, media)
    assert rep["character"] == 1 and rep["misheard"] == 1 and rep["episodes"] == 1
    draft = json.load(open(gloss))
    assert draft["entries"][0]["name"] == "Korrin" and draft["built_from"] == "https://x/api.php"
    assert sorted(os.listdir(os.path.dirname(gloss))) == ["Lantern Bay.json", "Lantern Bay.json.lock", "replaced"]


def test_a_sweep_joins_the_two_files_even_when_nothing_is_built(show):
    gloss, media, _read, _season = show
    second = os.path.join(os.path.dirname(gloss), "drafts", "Lantern Bay.json")
    os.makedirs(os.path.dirname(second))
    with open(second, "w", encoding="utf-8") as f:
        json.dump({"version": 1, "wiki": "https://x/api.php", "episodes": 50, "entries": [{"name": "Zed", "kind": "term"}]}, f)
    assert wiki_build.run(gloss, media)["note"].startswith("kept")
    now = json.load(open(gloss))
    assert now["built_from"] == "https://x/api.php" and now["entries"][0]["name"] == "Zed" and not os.path.exists(second)


def test_a_video_is_read_once_and_again_when_its_transcript_arrives(show):
    gloss, media, read, season = show
    wiki_build.run(gloss, media)
    assert [r[0] for r in read] == ["E01.mkv", "E02.mkv"]
    read.clear()
    wiki_build.run(gloss, media)
    assert [r[0] for r in read] == ["E02.mkv"]  # no subtitles looks like a failed read, so it is asked again
    artifact_store.put_json(os.path.join(season, "E01"), "words", {"words": [{"text": " Hello", "start": 1.0, "end": 2.0}]})
    read.clear()
    wiki_build.run(gloss, media)
    assert ("E01.mkv", "Hello") in read  # dub captions can now be told by their words


def test_nothing_is_drafted_without_a_wiki_or_subtitles(show, monkeypatch):
    gloss, media, _read, _season = show
    monkeypatch.setattr(reftracks, "references", lambda *a, **k: [])
    assert wiki_build.run(gloss, media)["note"] == "no translation subtitles and no transcript"
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: {})
    assert wiki_build.run(gloss, media)["note"] == "no wiki lists"
    assert "entries" not in json.load(open(gloss))


def test_a_wiki_that_does_not_know_the_show_is_reported_with_a_better_one(show, monkeypatch):
    gloss, media, _read, _season = show
    found = [
        {"api": a, "articles": n}
        for a, n in (("https://x/api.php", 900), ("https://stub/api.php", 3), ("https://y/api.php", 800))
    ]
    monkeypatch.setattr(wiki_build.wiki_discover, "discover", lambda show: found)
    assert "better_wiki" not in wiki_build.run(gloss, media)  # the wiki has Korrin: nothing to doubt
    monkeypatch.setattr(wiki_build, "cached_pages", lambda *a: {"Someone Else": page("character")})
    open(gloss, "w").write(json.dumps({"show": "Lantern Bay"}))
    assert wiki_build.run(gloss, media)["better_wiki"] == "https://y/api.php"
    draft = json.load(open(gloss))
    assert draft["better_wiki"] == "https://y/api.php" and draft["built_from"] == "https://x/api.php"
    monkeypatch.setattr(wiki_build.wiki_discover, "discover", lambda show: found[:2])
    assert wiki_build.run(gloss, media)["better_wiki"] is None


# --- terms, short names and names run together ---


def word_list(monkeypatch, tmp_path, *entries):
    path = tmp_path / "other-words"
    path.write_text("\n".join(entries))
    monkeypatch.setattr(glossary, "WORDLIST_PATH", str(path))
    monkeypatch.setattr(glossary, "_WORDS", None)
    monkeypatch.setattr(glossary, "_ORDINARY", None)


def test_a_word_the_show_made_up_is_a_term_without_a_wiki_page():
    lines = ["The nanoskin is torn."] * 3
    pages = {"Brakk": page("place")}
    out = named(build(pages, [episode(*lines), episode(*lines)]))
    assert out["nanoskin"] == {"name": "nanoskin", "kind": "term", "used": 6, "episodes": 2}
    assert "nanoskin" not in named(build(pages, [episode(*lines, *lines)])), "one episode is not a habit"


@pytest.mark.parametrize("word", ["watches", "runners", "lighted", "kingly", "demon-watch", "sayin"])
def test_ordinary_words_with_an_ending_are_no_terms(word, monkeypatch, tmp_path):
    word_list(monkeypatch, tmp_path, "light", "king", "demon", "watch", "runner", "saying", "the")
    lines = [f"The {word} went."] * 4
    assert word not in named(build({"Brakk": page("place")}, [episode(*lines), episode(*lines)]))


def test_a_mishearing_of_a_term_is_found_whatever_its_case():
    lines = ["The nanoskin is torn."] * 3
    eps = [episode(*lines, heard=[(0, "manoskin"), (1, "Manoskin")]), episode(*lines)]
    assert named(build({"Brakk": page("place")}, eps))["nanoskin"]["misheard_as"] == [
        {"heard": "manoskin", "means": "nanoskin", "times": 2, "confirmed": 2}
    ]


def test_a_first_name_from_the_word_list_can_be_a_mishearing(monkeypatch, tmp_path):
    word_list(monkeypatch, tmp_path, "Conan", "king", "went")
    heard = [(0, "Conan"), (1, "Conan")]
    out = named(build({"Kounan": page("character")}, [episode("I saw Kounan.", "Then Kounan went.", heard=heard)]))
    assert [m["heard"] for m in out["Kounan"]["misheard_as"]] == ["Conan"]


@pytest.mark.parametrize(("times", "found"), [(4, False), (5, True)])
def test_a_three_letter_name_needs_more_proof(times, found):
    lines = ["I saw Zao."] * 5
    out = named(build({"Zao": page("character")}, [episode(*lines, heard=[(i, "Zau") for i in range(times)])]))
    assert ("misheard_as" in out["Zao"]) is found


def test_a_two_word_name_heard_as_one_word():
    lines = ["Then Ju Fa went."] * 2
    out = named(build({"Ju Fa": page("character")}, [episode(*lines, heard=[(0, "Jufa"), (1, "Jufa")])]))
    assert out["Ju Fa"]["misheard_as"] == [{"heard": "Jufa", "means": "Ju Fa", "times": 2, "confirmed": 2}]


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


def test_a_name_nobody_owns_is_a_question_not_a_gap(lucy):
    pages = {"Lucy Thack": page("character"), "Lucy Kushi": page("character")}
    assert named(build(pages, [lucy]))["Lucy"]["kind"] == UNDECIDED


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


def test_a_transcript_alone_gives_names_and_mishearings():
    pages = {"Friedel": page("character"), "Himmer Stark": page("character"), "Brakk": page("place")}
    lines = ["I saw Freedel today.", "Then Himmer went."] * 5
    out = named(wiki_build.build_heard(pages, wiki_build.spoken([heard(*lines)])))
    assert out["Himmer Stark"]["short_names"] == ["Himmer"]
    assert out["Friedel"]["misheard_as"] == [{"heard": "Freedel", "means": "Friedel", "times": 5, "confirmed": 0}]
    assert "Brakk" not in out, "never heard, right or wrong"


@pytest.mark.parametrize(
    ("times", "names"),
    [(4, ["Friedel"]), (5, ["Freedol", "Freedal"])],  # too rare; two names fit as well
)
def test_a_doubtful_word_is_not_matched(times, names):
    pages = {n: page("character") for n in names}
    out = named(wiki_build.build_heard(pages, wiki_build.spoken([heard(*["I saw Freedel today."] * times)])))
    assert not any("misheard_as" in e for e in out.values())
    assert out.get("Freedel", {}).get("kind") == (UNDECIDED if times == 5 else None)


def test_a_show_without_subtitles_is_drafted_from_its_transcript(show, monkeypatch):
    gloss, media = show[:2]
    monkeypatch.setattr(reftracks, "references", lambda *a, **k: [])
    seen = []
    monkeypatch.setattr(wiki_build, "transcript_words", lambda doc: heard("I saw Yagara today."))
    monkeypatch.setattr(wiki_build, "build_heard", lambda pages, eps: seen.append(len(eps)) or [])
    wiki_build.run(gloss, media)
    with open(gloss, encoding="utf-8") as f:
        assert json.load(f)["heard_only"] is True
    assert seen and seen[0] >= 1


def test_a_contraction_is_no_unknown_name():
    out = named(wiki_build.build_heard({"Brakk": page("place")}, wiki_build.spoken([heard(*["So I'll go."] * 6)])))
    assert out == {}


# --- names the dub says and the subtitles do not ---


def said(*sentences):
    return wiki_build.spoken([heard(*sentences)])


def test_a_wiki_name_only_the_dub_says_is_in_when_heard_twice():
    pages = {"Korrin": page("character"), "Yagara": page("character")}
    subs = [episode("I saw Yagara.")]
    assert "Korrin" not in named(build(pages, subs))
    assert "Korrin" not in named(build(pages, subs, said("I saw Korrin today.")))
    assert named(build(pages, subs, said("I saw Korrin today.", "Then Korrin went.")))["Korrin"]["used"] == 2


def test_a_name_heard_as_two_words_is_found():
    pages = {"Kurourushi": page("character"), "Watchking": page("character"), "Yagara": page("character")}
    out = named(build(pages, [episode("I saw Yagara.")], said(*["So Kuro Rushi went.", "The Watch King said so."] * 2)))
    assert out["Kurourushi"]["misheard_as"] == [{"heard": "Kuro Rushi", "means": "Kurourushi", "times": 2, "confirmed": 0}]
    assert [m["heard"] for m in out["Watchking"]["misheard_as"]] == ["Watch King"]


def test_two_ordinary_words_must_spell_the_name_exactly():
    pages = {"Watchkings": page("character")}
    assert named(build(pages, [episode("I went.")], said(*["The Watch King said so."] * 3))) == {}


def test_a_name_beside_another_word_is_not_a_split_name():
    out = named(build({"Kurourushi": page("character")}, [episode("I went.")], said(*["So Kurourushi A went."] * 3)))
    assert "misheard_as" not in out["Kurourushi"]


def test_a_first_name_from_the_word_list_counts_alone(monkeypatch, tmp_path):
    word_list(monkeypatch, tmp_path, "Reggie", "star", "light", "went", "saw")
    lines = ["I saw Reggie.", "Is Reggie here?", "Then Reggie went."]
    assert named(build({"Reggie Star": page("character")}, [episode(*lines)]))["Reggie Star"]["short_names"] == ["Reggie"]


def test_an_earlier_name_with_a_wiki_page_outside_the_lists_is_looked_up(monkeypatch):
    asked = []

    def ask(api, query):
        asked.append(urllib.parse.unquote(query))
        return {
            "query": {
                "redirects": [{"from": "Judge Man", "to": "Judgeman"}],
                "pages": {
                    "1": {"title": "Judgeman", "ns": 0},
                    "-1": {"title": "Zorblat", "ns": 0, "missing": ""},
                    "2": {"title": "List of Foes", "ns": 0},
                },
            }
        }

    monkeypatch.setattr(wiki_build, "_ask", ask)
    pages = {"Yagara": page("character")}
    out = wiki_build.earlier_pages("https://x", pages, {"names": ["Yagara", "Judge Man", "Zorblat", "king"], "phrases": []})
    assert set(out) == {"Yagara", "Judgeman"} and out["Judgeman"] == page("term", "Judge Man")
    assert "Yagara" not in asked[0], "already listed"


def test_a_failed_lookup_leaves_the_lists(monkeypatch):
    monkeypatch.setattr(wiki_build, "_ask", lambda *a: (_ for _ in ()).throw(OSError("down")))
    pages = {"Yagara": page("character")}
    assert wiki_build.earlier_pages("https://x", pages, {"names": ["Zorblat"]}) == pages


def test_a_rebuild_knows_the_pages_outside_the_lists_without_asking_again():
    pages = {"Kira": {"kind": "character", "also": []}}
    entries = [
        {"name": "Yagara", "kind": "term", "wiki_page": "Yagara Bull", "also_called": ["Bull"]},
        {"name": "Kira", "kind": "character", "wiki_page": "Kira"},
        {"name": "Zorblat", "kind": "undecided"},
    ]
    before = {"built_from": "https://x", "entries": entries}
    assert wiki_build.earlier_pages("https://x", pages, before) == {**pages, "Yagara Bull": {"kind": "term", "also": ["Bull"]}}
    assert wiki_build.earlier_pages("https://y", pages, before) == pages, "another wiki has other pages"


# --- a rebuild never loses what a fuller library gave ---


@pytest.mark.parametrize(
    ("old", "kept"),
    [
        ({"episodes": 50}, True),
        ({"episodes": 1}, False),
        ({"episodes": 50, "built_from": "https://other/api.php"}, False),  # a person chose another wiki
        ({"episodes": 50, "entries": []}, False),
    ],
)
def test_a_draft_made_from_more_episodes_stays(show, old, kept):
    gloss, media = show[:2]
    path = gloss
    before = {
        "built_from": "https://x/api.php",
        "entries": [{"name": "Zed", "kind": "character", "used": 9, "episodes": 9}],
        **old,
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(before, f)
    report = wiki_build.run(gloss, media)
    with open(path, encoding="utf-8") as f:
        after = json.load(f)
    assert (after == before) is kept
    assert report.get("note", "").startswith("kept") is kept


def test_a_draft_made_with_subtitles_is_not_replaced_by_one_without(show, monkeypatch):
    gloss, media = show[:2]
    wiki_build.run(gloss, media)
    monkeypatch.setattr(
        wiki_build, "episodes", lambda show_, folder, transcripts: transcripts.append(heard("I saw Korrin.")) or []
    )
    assert "none can be read" in wiki_build.run(gloss, media)["note"]


@pytest.mark.parametrize("word", ["Kórren", "McKorin"])
def test_a_mishearing_is_listed_as_the_transcript_writes_it(word):
    """An accent or an inner capital must survive, or the correction never finds the word again."""
    name = "Korrin" if word == "Kórren" else "McKorrin"
    subs = episode(f"I saw {name}.", f"Then {name} went.", heard=[(0, word), (1, word)])
    assert [m["heard"] for m in named(build({name: page("character")}, [subs]))[name]["misheard_as"]] == [word]
    out = named(wiki_build.build_heard({name: page("character")}, wiki_build.spoken([heard(*[f"I saw {word} today."] * 5)])))
    assert [m["heard"] for m in out[name]["misheard_as"]] == [word]


def test_a_saved_wiki_without_the_shows_cast_is_reported_not_switched(show, monkeypatch):
    """#646: Monster was saved with a wiki about monsters. The saved choice may be a person's, so it stays."""
    gloss, media, _read, _season = show
    monkeypatch.setattr(wiki_build.wiki_discover, "main_cast", lambda title: ("Korrin Vale", "Tolly Marsh"))
    monkeypatch.setattr(wiki_build.wiki_discover, "has_cast", lambda api, cast: False)
    monkeypatch.setattr(wiki_build.wiki_discover, "fallback", lambda title: "https://y/api.php")
    report = wiki_build.run(gloss, media)
    assert report["better_wiki"] == "https://y/api.php" and report["wiki"] == "https://x/api.php"
    monkeypatch.setattr(wiki_build.wiki_discover, "has_cast", lambda api, cast: True)
    assert "better_wiki" not in wiki_build.run(gloss, media)


# --- a show without a wiki (#645) ----------------------------------------------------------------


@pytest.fixture
def no_wiki(show, monkeypatch):
    """The show above with no wiki anywhere; AniList knows two of its characters."""
    monkeypatch.setattr(wiki_build.wiki_api, "resolve_wiki", lambda *a: None)
    monkeypatch.setattr(wiki_build.wiki_discover, "unsettled", lambda title: False)
    cast = [{"name": "Korrin Vale", "also": ["Rook", "Light"]}, {"name": "Nobody Here", "also": []}]
    monkeypatch.setattr(wiki_build.wiki_discover, "people", lambda title, anilist_id: cast)
    return show


def test_the_cast_and_the_subtitles_make_a_glossary_without_a_wiki(no_wiki):
    gloss, media, _read, _season = no_wiki
    report = wiki_build.run(gloss, media)
    draft = json.load(open(gloss))
    assert report["wiki"] is None and draft["built_from"] is None and draft["episodes"]
    korrin = next(e for e in draft["entries"] if e["name"] == "Korrin Vale")
    assert korrin["kind"] == "character" and "wiki_page" not in korrin
    assert "Nobody Here" not in [e["name"] for e in draft["entries"]], "nobody says it"


def test_a_show_nobody_knows_still_gets_its_words_to_decide(no_wiki, monkeypatch):
    gloss, media, _read, _season = no_wiki
    monkeypatch.setattr(wiki_build.wiki_discover, "people", lambda title, anilist_id: [])
    wiki_build.run(gloss, media)
    kinds = {e["name"]: e["kind"] for e in json.load(open(gloss))["entries"]}
    assert kinds["Korrin"] == "undecided"


def test_while_the_wiki_is_only_busy_a_new_show_starts_with_its_cast_and_an_old_one_keeps_what_it_has(no_wiki, monkeypatch):
    gloss, media, _read, _season = no_wiki
    monkeypatch.setattr(wiki_build.wiki_discover, "unsettled", lambda title: True)
    assert wiki_build.run(gloss, media)["character"] == 1, "a show never waits for its wiki"
    before = open(gloss).read()
    assert "did not end" in wiki_build.run(gloss, media)["note"]
    assert open(gloss).read() == before


def test_the_wiki_found_once_is_not_looked_for_again(show, monkeypatch):
    gloss, media, _read, _season = show
    asked = []
    monkeypatch.setattr(wiki_build.wiki_api, "resolve_wiki", lambda title, saved: asked.append(saved) or "https://x/api.php")
    wiki_build.run(gloss, media)
    wiki_build.run(gloss, media)
    assert asked[1] == "https://x/api.php"


def test_a_glossary_from_the_wiki_is_not_replaced_when_the_wiki_is_gone(show, monkeypatch):
    gloss, media, _read, _season = show
    wiki_build.run(gloss, media)
    before = open(gloss).read()
    monkeypatch.setattr(wiki_build.wiki_api, "resolve_wiki", lambda *a: None)
    monkeypatch.setattr(wiki_build.wiki_discover, "unsettled", lambda title: False)
    assert wiki_build.run(gloss, media)["note"].startswith("kept: made from the show's wiki")
    assert open(gloss).read() == before


def test_the_cast_is_spelled_as_the_subtitles_spell_it():
    """AniList writes every long vowel; taken as it stands, right names were changed to "Tanjirou"."""
    cast = [{"name": "Kyoujirou Vale", "also": ["Jirou"]}, {"name": "Nobody Heere", "also": []}]
    cues = [(0, 1, "Kyojiro Vale!"), (1, 2, "Wait, Kyojiro."), (2, 3, "Jiro?")]
    pages = wiki_build.cast_pages(cast, [wiki_build.Episode(cues)])
    assert pages["Kyojiro Vale"] == {"kind": "character", "also": ["Jiro"]} and "Nobody Heere" in pages
