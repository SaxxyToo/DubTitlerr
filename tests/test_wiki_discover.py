"""#508: finding a wiki the title guess misses. Every request is faked; the shows are invented."""

import gzip
import json
import os
import urllib.error
import urllib.parse

import pytest

from dubtitlerr.core import decisions
from dubtitlerr.glossary import glossary_verify as gv
from dubtitlerr.glossary import wiki_discover as wd
from dubtitlerr.review import review_auth, review_glossary
from dubtitlerr.review import review_server as rs

XML = """<?xml version="1.0" encoding="UTF-8"?><animetitles>
<anime aid="1"><title type="main" xml:lang="x-jat">Hoshi no Minato</title>
<title type="official" xml:lang="en">Star's Harbor</title><title type="short" xml:lang="en">HnM</title>
<title type="official" xml:lang="de">Sternenhafen</title></anime>
<anime aid="2"><title type="main" xml:lang="x-jat">Other</title></anime></animetitles>"""
TITLES = gzip.compress(XML.encode())


def _site(sub, name, articles):
    return {
        "query": {
            "general": {"sitename": name, "base": f"https://{sub}.fandom.com/wiki/Main_Page"},
            "statistics": {"articles": articles},
        }
    }


@pytest.fixture
def net(monkeypatch):
    """wikis: {subdomain: siteinfo}; wikidata: {id: entity}. Records every requested URL."""

    class Net:
        wikis: dict = {}
        entities: dict = {}
        asked: list = []
        downloads: list = []

    n = Net()
    n.wikis, n.entities, n.asked, n.downloads = {}, {}, [], []

    def fake(url):
        n.asked.append(url)
        host = urllib.parse.urlsplit(url).hostname
        if host == "www.wikidata.org":
            if "wbgetentities" in url:
                return {"entities": n.entities}
            if "wbsearchentities" in url:
                return {"search": [{"id": i} for i in n.entities]}
            return {"query": {"search": []}}
        sub = host.split(".")[0]
        if sub not in n.wikis:
            raise ValueError("404")
        return {"query": {"search": [{"title": "x"}]}} if "srsearch" in url else n.wikis[sub]

    def download(url, limit):
        n.downloads.append(url)
        return TITLES

    monkeypatch.setattr(gv, "_http_json", fake)
    monkeypatch.setattr(wd, "_download", download)
    wd._index.cache_clear()
    return n


def _entity(label, desc, wikis=(), aliases=()):
    return {
        "labels": {"en": {"value": label}},
        "descriptions": {"en": {"value": desc}},
        "aliases": {"en": [{"value": a} for a in aliases]},
        "claims": {wd.P_FANDOM_WIKI: [{"mainsnak": {"datavalue": {"value": w}}} for w in wikis]},
    }


def test_a_wiki_named_after_the_japanese_title_is_found_from_the_title_list(net):
    net.wikis["hoshi-no-minato"] = _site("hoshi-no-minato", "Hoshi no Minato Wiki", 300)
    # the folder title has lost its apostrophe, as file names do
    assert gv.resolve_wiki("Stars Harbor (2021) [tvdbid-1]") == "https://hoshi-no-minato.fandom.com/api.php"


def test_a_show_the_guess_resolves_asks_nothing_else(net):
    net.wikis["starsharbor"] = _site("starsharbor", "Star's Harbor Wiki", 300)
    assert gv.resolve_wiki("Stars Harbor") == "https://starsharbor.fandom.com/api.php"
    assert not net.downloads and not any("wikidata" in u for u in net.asked)


def test_wikidata_names_a_wiki_no_title_leads_to(net):
    net.wikis["star-port"] = _site("star-port", "Hoshi no Minato Wiki", 300)
    net.entities["Q1"] = _entity("Star's Harbor", "Japanese media franchise", ["de.star-port", "star-port"])
    assert gv.resolve_wiki("Stars Harbor") == "https://star-port.fandom.com/api.php"


@pytest.mark.parametrize(
    "entity",
    [
        _entity("Star's Harbor", "Japanese media franchise", ["tropes"]),  # a general wiki: its name is not the show's
        _entity("Star's Harbor", "town in Ohio", ["harbor"]),  # not a series
        _entity("Harbor", "Japanese manga series", ["harbor"]),  # another title
    ],
)
def test_a_link_to_anything_but_the_shows_own_wiki_is_refused(net, entity):
    net.wikis["tropes"] = _site("tropes", "All The Tropes", 90000)
    net.wikis["harbor"] = _site("harbor", "Harbor Wiki", 900)
    net.entities["Q1"] = entity
    assert wd.fallback("Stars Harbor") is None


def test_a_stub_is_never_picked_but_a_person_can_see_it(net):
    net.wikis["hoshi-no-minato"] = _site("hoshi-no-minato", "Hoshi no Minato Wiki", 4)
    assert wd.fallback("Stars Harbor") is None
    assert [c["articles"] for c in wd.discover("Stars Harbor")] == [4]


def test_exact_names_come_first_then_the_larger_and_one_wiki_is_listed_once(net):
    net.wikis["starsharbor"] = net.wikis["stars-harbor"] = _site("starsharbor", "Star's Harbor Wiki", 80)
    net.wikis["hoshinominato"] = _site("hoshinominato", "Hoshi no Minato Wiki", 300)
    net.wikis["stars"] = _site("stars", "Stars Wiki", 5000)
    assert [(c["sitename"], c["match"]) for c in wd.discover("Stars Harbor")] == [
        ("Hoshi no Minato Wiki", "exact"),
        ("Star's Harbor Wiki", "exact"),
        ("Stars Wiki", "part"),
    ]


def test_an_abbreviation_matches_only_when_it_is_the_shows_own_title():
    assert wd.name_matches("HNM Wiki", ["Stars Harbor", "HnM"]) == ""
    assert wd.name_matches("86 Wiki", ["86"]) == "exact"
    assert wd.name_matches("Wiki", ["Stars Harbor"]) == ""


def test_the_title_list_is_downloaded_once_and_kept_when_a_refresh_fails(net, monkeypatch):
    assert "Hoshi no Minato" in wd.anidb_titles("Star's Harbor")
    assert "Sternenhafen" not in wd.anidb_titles("Star's Harbor")
    wd.anidb_titles("Other")
    assert len(net.downloads) == 1
    path = os.path.join(gv.CACHE_DIR, "anidb-titles.xml.gz")
    os.utime(path, (1, 1))
    os.utime(path + ".tried", (1, 1))
    calls = []
    monkeypatch.setattr(wd, "_download", lambda url, limit: calls.append(url) or b"<html>banned</html>")
    assert "Hoshi no Minato" in wd.anidb_titles("Star's Harbor")
    assert "Hoshi no Minato" in wd.anidb_titles("Star's Harbor")
    assert len(calls) == 1  # not repeated the same day


def test_no_source_answering_means_no_wiki(monkeypatch):
    monkeypatch.setattr(gv, "_http_json", lambda url: (_ for _ in ()).throw(OSError("offline")))
    assert gv.resolve_wiki("Stars Harbor") is None


# --- POST /api/glossary/wiki-find ---------------------------------------------------------------


@pytest.fixture
def show(tmp_path, monkeypatch):
    d = tmp_path / "glossaries"
    d.mkdir()
    monkeypatch.setattr(decisions, "GLOSSARY_DIR", str(d))

    def put(**extra):
        (d / "Stars Harbor.json").write_text(json.dumps({"show": "Stars Harbor", "names": [], **extra}))
        return review_glossary.wiki_find({"show": "Stars Harbor"})

    return put


def test_find_lists_the_wiki_in_use_even_when_its_name_does_not_match(net, show):
    net.wikis["harbor"] = _site("harbor", "Boats Wiki", 4000)
    net.wikis["hoshinominato"] = _site("hoshinominato", "Hoshi no Minato Wiki", 300)
    status, out = show(wiki="https://harbor.fandom.com")
    assert status == 200 and out["saved"] is True and out["in_use"] == "https://harbor.fandom.com/api.php"
    assert [(c["sitename"], c["match"]) for c in out["candidates"]] == [("Boats Wiki", ""), ("Hoshi no Minato Wiki", "exact")]


def test_find_says_which_wiki_automatic_detection_uses(net, show):
    net.wikis["hoshinominato"] = _site("hoshinominato", "Hoshi no Minato Wiki", 300)
    _status, out = show()
    assert out["saved"] is False and out["in_use"] == "https://hoshinominato.fandom.com/api.php"


def test_find_reports_a_saved_wiki_that_does_not_answer(net, show):
    _status, out = show(wiki="https://gone.fandom.com")
    assert out["in_use"] is None and out["unreachable"] == "https://gone.fandom.com/api.php" and out["candidates"] == []


@pytest.mark.parametrize(("body", "want"), [({"show": "../x"}, 400), ({"show": "Nope"}, 404), ({}, 400), (None, 400)])
def test_find_refuses_a_show_it_does_not_have(net, show, body, want):
    show()
    net.asked.clear()
    assert review_glossary.wiki_find(body)[0] == want and not net.asked


def test_find_is_admin_only(tmp_path, monkeypatch, net):
    assert ("POST", "/api/glossary/wiki-find") in rs._JSON_REQUIRED
    monkeypatch.setenv("CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(review_auth, "SCRYPT_N", 2**4)
    review_auth.create_user("alice", "user", "user-password-10ch")
    headers = {"Cookie": f"dubtitlerr_session={review_auth.sessions().create('alice', False)}", "X-DubTitlerr-Request": "1"}
    status, payload, _ = rs.route_full("POST", "/api/glossary/wiki-find", {"show": "x"}, None, headers=headers)
    assert (status, payload) == (403, {"error": "admin only"}) and not net.asked


# --- the cast proves the wiki (#646) ------------------------------------------------------------

CAST = ("Mira Tolle", "Oren Vash", "Pell Dane", "Suri Kaan")


def _http(code):
    return urllib.error.HTTPError("https://x", code, "no", {}, None)


@pytest.fixture
def cast(monkeypatch, tmp_path):
    """Fandom with ``wikis``: {subdomain: (articles, [page titles]) or an error}, and AniList knowing the cast."""
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(wd, "ADDRESS_PAUSE", 0)
    monkeypatch.setattr(wd, "_known", lambda title: (CAST, ("Hoshi no Minato",)))
    monkeypatch.setattr(wd, "anidb_titles", lambda title: [])
    monkeypatch.setattr(wd, "wikidata", lambda title, known=(): ([], []))

    class Net:
        wikis: dict = {}
        asked: list = []

    n = Net()
    n.wikis, n.asked = {}, []

    def fake(url):
        sub = urllib.parse.urlsplit(url).hostname.split(".")[0]
        n.asked.append(sub)
        found = n.wikis.get(sub, _http(404))
        if isinstance(found, Exception):
            raise found
        articles, pages = found
        asked = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["titles"][0].split("|")
        return {
            "query": {
                "general": {"sitename": sub, "base": f"https://{sub}.fandom.com/wiki/Main"},
                "statistics": {"articles": articles},
                "pages": {str(i): {"title": t} if t in pages else {"title": t, "missing": ""} for i, t in enumerate(asked)},
            }
        }

    monkeypatch.setattr(gv, "_http_json", fake)
    return n


def test_a_large_wiki_with_the_right_name_and_none_of_the_cast_is_refused(cast):
    cast.wikis["starsharbor"] = (9000, ["Harbor", "Star"])
    cast.wikis["hoshi-no-minato"] = (300, ["Mira Tolle", "Vash Oren"])  # one name the other way round
    assert gv.resolve_wiki("Stars Harbor") == "https://hoshi-no-minato.fandom.com/api.php"


def test_one_character_is_no_proof(cast):
    cast.wikis["starsharbor"] = (9000, ["Mira Tolle"])
    assert gv.resolve_wiki("Stars Harbor") is None


def test_a_nearly_empty_second_wiki_loses_to_the_full_one(cast):
    cast.wikis["starsharbor"] = (60, list(CAST))
    cast.wikis["hoshi-no-minato"] = (900, list(CAST))
    assert gv.resolve_wiki("Stars Harbor") == "https://hoshi-no-minato.fandom.com/api.php"


def test_a_full_wiki_ends_the_search(cast):
    cast.wikis["starsharbor"] = (900, list(CAST))
    gv.resolve_wiki("Stars Harbor")
    assert cast.asked == ["starsharbor"]


def test_a_show_without_a_wiki_is_not_looked_up_again_for_a_week(cast, monkeypatch):
    assert gv.resolve_wiki("Stars Harbor") is None and cast.asked
    cast.asked.clear()
    assert gv.resolve_wiki("Stars Harbor") is None and not cast.asked
    now = wd.time.time()
    monkeypatch.setattr(wd.time, "time", lambda: now + wd.NONE_TTL + 1)
    gv.resolve_wiki("Stars Harbor")
    assert cast.asked


@pytest.mark.parametrize("error", [_http(429), _http(503), TimeoutError()])
def test_a_busy_host_is_left_alone_and_is_not_no_wiki(cast, error):
    cast.wikis["starsharbor"] = error
    assert gv.resolve_wiki("Stars Harbor") is None
    assert cast.asked == ["starsharbor"], "no further request"
    cast.wikis["starsharbor"] = (900, list(CAST))
    assert gv.resolve_wiki("Stars Harbor") == "https://starsharbor.fandom.com/api.php"


def test_a_saved_wiki_is_never_replaced(cast):
    cast.wikis["stars"] = (900, [])
    assert gv.resolve_wiki("Stars Harbor", "https://stars.fandom.com") == "https://stars.fandom.com/api.php" and not cast.asked
    assert wd.has_cast("https://stars.fandom.com/api.php", CAST) is False


def test_without_the_cast_one_word_of_the_title_is_not_enough(net):
    net.wikis["harbor"] = _site("harbor", "Harbor Wiki", 900)
    assert gv.resolve_wiki("Stars Harbor") is None


def test_a_busy_host_leaves_the_search_open_and_a_real_none_ends_it(cast):
    cast.wikis["starsharbor"] = _http(429)
    gv.resolve_wiki("Stars Harbor")
    assert wd.unsettled("Stars Harbor")
    del cast.wikis["starsharbor"]
    gv.resolve_wiki("Stars Harbor")
    assert not wd.unsettled("Stars Harbor")
