"""Unit tests for glossary_verify.py pure core (wiki HTTP + LLM are integration)."""

import json
import threading
import time

from dubtitlerr.glossary import glossary_verify as gv


def gl(**kw):
    base = {"show": "One Piece", "names": [], "phrases": [], "hard_fixes": {}, "initial_prompt": "P"}
    base.update(kw)
    return base


def test_constants_present():
    assert gv.TOPK >= 3
    assert 0 < gv.CAND_CUTOFF < 1
    assert gv.VERIFY_MODEL
    assert gv.VERIFY_WORKERS >= 1


# --- T2: candidates ----------------------------------------------------------


def test_candidates_topk_and_cutoff():
    titles = ["Spandam", "Enies Lobby", "Going Merry", "Monkey D. Luffy", "Roronoa Zoro"]
    c = gv.candidates("spandom", titles, k=3)
    assert "Spandam" in c
    assert len(c) <= 3
    assert gv.candidates("zzzzxxxxqq", titles) == []  # nothing similar -> empty


# --- T3: apply_results -------------------------------------------------------


def test_apply_never_deletes_the_original_term():
    """The 2026-08-21 bug: `lst[i] = canon` replaced in place, deleting 17 names and 6
    phrases from the live One Pace glossary into `verified`, which nothing reads."""
    g = gl(names=["Spandom", "Luffy"])
    res = {
        "Spandom": {"canonical": "Spandam", "confidence": "high", "dub_note": ""},
        "Luffy": {"canonical": "Luffy", "confidence": "high", "dub_note": ""},
    }
    out = gv.apply_results(g, res)
    assert "Spandom" in out["names"]  # <- the whole point
    assert set(out["verified"]) >= {"Spandom", "Luffy"}
    assert out["initial_prompt"] == "P"  # curated prompt preserved


def test_apply_adds_an_expansion_alongside_routed_by_shape():
    """`Doflamingo` -> `Donquixote Doflamingo` is the same entity written longer: additive,
    and multi-word so it belongs in `phrases` -- `names` feeds a per-TOKEN matcher."""
    g = gl(names=["Doflamingo"])
    out = gv.apply_results(g, {"Doflamingo": {"canonical": "Donquixote Doflamingo", "confidence": "high", "dub_note": ""}})
    assert out["names"] == ["Doflamingo"]
    assert out["phrases"] == ["Donquixote Doflamingo"]


def test_apply_flags_a_respelling_instead_of_applying_it():
    """The dangerous class. Measured on One Pace, every wrong high-confidence canonical was
    a respelling: Raftel->Ratel, Jabra->Jabari, Alabasta->Arabasta, Kaido->Kaidou."""
    g = gl(names=["Raftel", "Jabra"])
    out = gv.apply_results(
        g, {"Raftel": {"canonical": "Ratel", "confidence": "high"}, "Jabra": {"canonical": "Jabari", "confidence": "high"}}
    )
    assert out["names"] == ["Raftel", "Jabra"]  # neither applied
    assert "Ratel" not in out["names"] and "Jabari" not in out["names"]
    assert out["flagged"]["Raftel"] == {"reason": "respelling-needs-review", "canonical": "Ratel"}


def test_apply_is_idempotent_on_a_second_run():
    g = gl(names=["Doflamingo"])
    res = {"Doflamingo": {"canonical": "Donquixote Doflamingo", "confidence": "high"}}
    once = gv.apply_results(g, res)
    twice = gv.apply_results(once, res)
    assert twice["phrases"] == ["Donquixote Doflamingo"]  # not appended again
    assert twice["names"] == ["Doflamingo"]


def test_apply_flags_low_and_no_match_without_changing(monkeypatch):
    monkeypatch.setenv("VERIFY_QUEUE_NO_MATCH", "1")
    g = gl(names=["Krieg", "Blarg"])
    res = {
        "Krieg": {"canonical": "Don Krieg", "confidence": "low", "dub_note": ""},
        "Blarg": {"canonical": "", "confidence": "none", "dub_note": ""},
    }
    out = gv.apply_results(g, res)
    assert "Krieg" in out["names"] and "Blarg" in out["names"]
    assert "Krieg" in out["flagged"] and "Blarg" in out["flagged"]


def test_apply_routes_a_dub_form_respelling_to_review():
    """`Water Seven` -> `Water 7` is a respelling, not an expansion, so it is no longer
    auto-applied. The dub form is still the right answer -- a human confirms it, and the
    original is never lost in the meantime."""
    g = gl(phrases=["Water Seven"])
    res = {"Water Seven": {"canonical": "Water 7", "confidence": "high", "dub_note": "numeral"}}
    out = gv.apply_results(g, res)
    assert "Water Seven" in out["phrases"]
    assert out["flagged"]["Water Seven"]["canonical"] == "Water 7"


def test_apply_preserves_unknown_fields():
    g = gl(names=["Luffy"], hard_fixes={"ruffy": "Luffy"}, wiki="https://x.fandom.com/api.php")
    out = gv.apply_results(g, {"Luffy": {"canonical": "Luffy", "confidence": "high", "dub_note": ""}})
    assert out["hard_fixes"] == {"ruffy": "Luffy"} and out["wiki"].endswith("api.php")


# --- T4: pending_terms (incremental) -----------------------------------------


def test_pending_terms_skips_verified():
    g = gl(names=["Luffy", "Zoro"], phrases=["Grand Line"], verified=["Luffy"])
    p = gv.pending_terms(g)
    assert "Luffy" not in p and "Zoro" in p and "Grand Line" in p


# --- T5: build_adjudication_prompt -------------------------------------------


def test_prompt_has_term_candidates_and_dub_rule():
    p = gv.build_adjudication_prompt("spandom", ["Spandam", "Spandine"], "One Piece")
    assert "spandom" in p and "Spandam" in p
    assert "dub" in p.lower()
    assert "canonical" in p.lower()


# --- T6: wiki I/O pure helpers -----------------------------------------------


def test_wiki_candidates_from_messy_title():
    cands = gv.wiki_candidates("One Piece (1999) {tvdb-81797}")
    assert any("onepiece.fandom.com" in c for c in cands)
    assert all(c.endswith("/api.php") for c in cands)


def test_wiki_candidates_try_the_tail_of_a_multiword_title():
    """A long title's tail is where the fandom subdomain lives: "Demon Slayer Kimetsu no Yaiba"
    -> kimetsu-no-yaiba, "Neon Genesis Evangelion" -> evangelion, "Samurai Champloo" -> champloo
    (live 2026-12-15: all three unresolved without the tail). The longer tail is tried first so
    "kimetsu-no-yaiba" beats the single-word "yaiba"."""
    demon = gv.wiki_candidates("Demon Slayer Kimetsu no Yaiba (2019) [tvdbid-348545]")
    assert "https://kimetsu-no-yaiba.fandom.com/api.php" in demon
    assert demon.index("https://kimetsu-no-yaiba.fandom.com/api.php") < demon.index("https://yaiba.fandom.com/api.php")
    assert "https://evangelion.fandom.com/api.php" in gv.wiki_candidates("Neon Genesis Evangelion (1995) [tvdbid-70350]")
    assert "https://champloo.fandom.com/api.php" in gv.wiki_candidates("Samurai Champloo (2004) [tvdbid-79089]")


def test_wiki_candidates_strip_the_tvdbid_bracket_suffix():
    """The library names shows "Show Name (Year) [tvdbid-389597]"; the bracketed id must not
    reach the fandom subdomain. Live 2026-12-15: 17 of 28 show glossaries had no resolved
    wiki, every one with a "[tvdbid-...]" suffix ("wiki unresolved (set a 'wiki' override)")."""
    cands = gv.wiki_candidates("Solo Leveling (2024) [tvdbid-389597]")
    assert "https://solo-leveling.fandom.com/api.php" in cands
    assert not any("tvdbid" in c for c in cands)


def test_resolve_wiki_skips_a_hostname_collision(monkeypatch):
    """the.fandom.com / demon.fandom.com / neon.fandom.com answer siteinfo, so resolve_wiki
    stopped there (live 2026-12-15: The Apothecary Diaries -> the.fandom.com, Demon Slayer ->
    demon.fandom.com, Neon Genesis Evangelion -> neon.fandom.com). The wiki's own search is
    the tell: a real show wiki has a hit for the title, the collision has none."""

    def fake(url):
        if url.startswith("https://theapothecarydiaries.") or url.startswith("https://the-apothecary-diaries."):
            raise ValueError("404")
        if "siteinfo" in url:
            return {"query": {"general": {"sitename": "The Wiki"}}}
        if "srsearch" in url:
            return {"query": {"search": []}}
        raise AssertionError("unexpected " + url)

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.resolve_wiki("The Apothecary Diaries (2023) [tvdbid-431162]") is None


def test_resolve_wiki_accepts_a_wiki_that_knows_the_title(monkeypatch):
    def fake(url):
        if "siteinfo" in url:
            return {"query": {"general": {"sitename": "Solo Leveling Wiki"}}}
        if "srsearch" in url:
            return {"query": {"search": [{"title": "Solo Leveling"}]}}
        raise AssertionError("unexpected " + url)

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.resolve_wiki("Solo Leveling (2024) [tvdbid-389597]") == "https://sololeveling.fandom.com/api.php"


def test_resolve_wiki_keeps_a_candidate_when_the_search_probe_fails(monkeypatch):
    """A failed search (network) must not drop a candidate the siteinfo check accepted."""

    def fake(url):
        if "siteinfo" in url:
            return {"query": {"general": {"sitename": "Solo Leveling Wiki"}}}
        if "srsearch" in url:
            raise ValueError("timeout")
        raise AssertionError("unexpected " + url)

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.resolve_wiki("Solo Leveling (2024) [tvdbid-389597]") == "https://sololeveling.fandom.com/api.php"


def test_resolve_wiki_skips_a_stub_wiki_and_takes_the_next_candidate(monkeypatch):
    """violet.fandom.com (4 articles) was stored for Violet Evergarden; violet-evergarden has 187."""

    def fake(url):
        if url.startswith("https://violetevergarden."):
            raise ValueError("404")
        if "siteinfo" in url:
            n = 187 if url.startswith("https://violet-evergarden.") else 4
            return {"query": {"general": {"sitename": "Wiki"}, "statistics": {"articles": n}}}
        if "srsearch" in url:
            return {"query": {"search": [{"title": "Violet Evergarden"}]}}
        raise AssertionError("unexpected " + url)

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.resolve_wiki("Violet Evergarden (2018)") == "https://violet-evergarden.fandom.com/api.php"


def test_resolve_wiki_refuses_every_stub(monkeypatch):
    def fake(url):
        if "siteinfo" in url:
            return {"query": {"general": {"sitename": "Wiki"}, "statistics": {"articles": 3}}}
        return {"query": {"search": [{"title": "x"}]}}

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.resolve_wiki("Violet Evergarden (2018)") is None


def test_resolve_wiki_takes_an_override_whatever_its_size(monkeypatch):
    monkeypatch.setattr(gv, "_http_json", lambda url: (_ for _ in ()).throw(AssertionError("no probe for an override")))
    assert gv.resolve_wiki("Violet Evergarden (2018)", "https://violet.fandom.com") == "https://violet.fandom.com/api.php"


def test_normalize_api_handles_bases_and_paths():
    assert gv.normalize_api("https://onepiece.fandom.com") == "https://onepiece.fandom.com/api.php"
    assert gv.normalize_api("https://onepiece.fandom.com/api.php").endswith("/api.php")
    assert gv.normalize_api("https://onepiece.fandom.com/wiki/Spandam").endswith("fandom.com/api.php")


def test_normalize_api_keeps_an_explicit_api_path():
    """A plain MediaWiki may serve the api under a path (Wikipedia/Bulbapedia: /w/api.php). Collapsing that to the host
    root would turn a valid explicit wiki into a 404."""
    assert gv.normalize_api("https://en.wikipedia.org/w/api.php") == "https://en.wikipedia.org/w/api.php"
    assert gv.normalize_api("https://bulbapedia.bulbagarden.net/w/api.php") == "https://bulbapedia.bulbagarden.net/w/api.php"
    assert gv.normalize_api("https://en.wikipedia.org/wiki/Frieren") == "https://en.wikipedia.org/api.php"
    assert gv.normalize_api("https://en.wikipedia.org/wiki/Frieren#Cast") == "https://en.wikipedia.org/api.php"


def test_wiki_probing_stays_fandom_only():
    """The DEFAULT suggestion is unchanged: probing still builds fandom.com candidates, never a generic host."""
    cands = gv.wiki_candidates("Frieren Beyond Journey's End (2023) {tvdbid-424536}")
    assert cands and all(c.startswith("https://") and c.endswith(".fandom.com/api.php") for c in cands)


def test_allpages_url_and_parse():
    u = gv.allpages_url("https://x.fandom.com/api.php")
    assert "list=allpages" in u and "apnamespace=0" in u
    titles, cont = gv.parse_allpages(
        {"query": {"allpages": [{"title": "Spandam"}, {"title": "Enies Lobby"}]}, "continue": {"apcontinue": "Foo"}}
    )
    assert titles == ["Spandam", "Enies Lobby"] and cont == "Foo"
    t2, c2 = gv.parse_allpages({"query": {"allpages": [{"title": "A"}]}})
    assert t2 == ["A"] and c2 is None


# --- T7: LLM reply parsing ---------------------------------------------------


def test_parse_adjudication_clean_json():
    d = gv.parse_adjudication_checked('{"canonical": "Spandam", "confidence": "high", "dub_note": ""}')[0]
    assert d["canonical"] == "Spandam" and d["confidence"] == "high"


def test_parse_adjudication_json_with_prose():
    d = gv.parse_adjudication_checked('Sure!\n{"canonical":"Water 7","confidence":"high","dub_note":"numeral"}\nDone')[0]
    assert d["canonical"] == "Water 7" and d["dub_note"] == "numeral"


def test_parse_adjudication_garbage_is_none():
    assert gv.parse_adjudication_checked("no json here")[0]["confidence"] == "none"


def test_parse_adjudication_bad_confidence_defaults_low():
    d = gv.parse_adjudication_checked('{"canonical":"X","confidence":"pretty sure"}')[0]
    assert d["confidence"] == "low"


# --- V2 C2: verify() parallelizes adjudicate() with ThreadPoolExecutor -----------------


def test_verify_adjudicates_terms_concurrently(monkeypatch, tmp_path):
    """4 pending terms with VERIFY_WORKERS=4 (default) must all be IN FLIGHT
    simultaneously -- a threading.Barrier(4) only releases once all 4 callers have
    reached it, which is impossible under the old serial dict-comprehension."""
    gloss_path = tmp_path / "g.json"
    gloss_path.write_text(json.dumps(gl(names=["A", "B", "C", "D"])))
    monkeypatch.setattr(gv, "resolve_wiki", lambda show, override=None: "https://x.fandom.com/api.php")
    monkeypatch.setattr(gv, "fetch_titles", lambda api, show: ["A", "B", "C", "D"])
    monkeypatch.setattr(gv, "candidates", lambda term, titles, k=gv.TOPK: [term])

    barrier = threading.Barrier(4, timeout=5)
    seen = []
    lock = threading.Lock()

    def fake_adjudicate(term, cands, show):
        barrier.wait()  # deadlocks (-> BrokenBarrierError) unless all 4 run concurrently
        with lock:
            seen.append(term)
        return {"canonical": term, "confidence": "low", "dub_note": ""}

    monkeypatch.setattr(gv, "adjudicate", fake_adjudicate)
    rep = gv.verify(str(gloss_path))
    assert rep["checked"] == 4
    assert set(seen) == {"A", "B", "C", "D"}


def test_verify_preserves_term_result_pairing_despite_completion_order(monkeypatch, tmp_path):
    """Results must map back to the TERM that produced them, not the order threads
    happen to finish in. One term's adjudicate() call sleeps (finishes last); the
    resulting glossary edit must still land on the correct original name."""
    gloss_path = tmp_path / "g.json"
    gloss_path.write_text(json.dumps(gl(names=["Spandom", "Ruffy"])))
    monkeypatch.setattr(gv, "resolve_wiki", lambda show, override=None: "https://x.fandom.com/api.php")
    monkeypatch.setattr(gv, "fetch_titles", lambda api, show: ["Spandam", "Luffy"])
    canon = {"Spandom": "Spandam", "Ruffy": "Luffy"}
    monkeypatch.setattr(gv, "candidates", lambda term, titles, k=gv.TOPK: [canon[term]])

    def fake_adjudicate(term, cands, show):
        if term == "Spandom":  # submitted first, finishes LAST
            time.sleep(0.05)
        return {"canonical": cands[0], "confidence": "high", "dub_note": ""}

    monkeypatch.setattr(gv, "adjudicate", fake_adjudicate)
    rep = gv.verify(str(gloss_path))
    # Both are RESPELLINGS, so both escalate rather than apply -- and that tests the
    # pairing harder than the old assertion did: a swapped result would put Luffy under
    # Spandom, which the canonical check below catches directly.
    assert rep["applied"] == 0 and rep["escalated"] == 2
    new = json.load(open(gloss_path))
    assert "Spandom" in new["names"] and "Ruffy" in new["names"]
    assert new["flagged"]["Spandom"]["canonical"] == "Spandam"
    assert new["flagged"]["Ruffy"]["canonical"] == "Luffy"


def test_arc_categories_are_discovered_by_search(monkeypatch):
    """[S-2] Arc category naming is NOT uniform: measured 2026-08-26, `Category:Dressrosa
    Arc` does not exist, while `Dressrosa Residents`, `Dressrosa Locations` and `Dressrosa
    Saga Antagonists` do. So the categories are discovered by search, never guessed."""
    calls = []

    def fake(url):
        calls.append(url)
        return {
            "query": {
                "search": [
                    {"title": "Category:Dressrosa Residents"},
                    {"title": "Category:Dressrosa Locations"},
                    {"title": "Category:Non-Canon Dressrosa Residents"},
                ]
            }
        }

    monkeypatch.setattr(gv, "_http_json", fake)
    cats = gv.arc_categories_checked("https://x/api.php", "Dressrosa")[0]
    assert "Category:Dressrosa Residents" in cats
    assert "Category:Dressrosa Locations" in cats
    # non-canon material must not become canonical spellings
    assert not any("Non-Canon" in c for c in cats)
    assert "srnamespace=14" in calls[0]


def test_arc_titles_unions_the_categories_and_follows_continuation(monkeypatch):
    """Members come back paged. A truncated union would silently under-tag an arc."""
    pages = {
        "one": {"query": {"categorymembers": [{"title": "Rebecca"}, {"title": "Kyros"}]}, "continue": {"cmcontinue": "MORE"}},
        "two": {"query": {"categorymembers": [{"title": "Pica"}]}},
    }
    seen = []

    def fake(url):
        seen.append(url)
        return pages["two"] if "MORE" in url else pages["one"]

    monkeypatch.setattr(gv, "_http_json", fake)
    monkeypatch.setattr(gv, "arc_categories_checked", lambda a, b: (["Category:Dressrosa Residents"], True))
    titles = gv.fetch_arc_titles_checked("https://x/api.php", "Dressrosa")[0]
    assert titles == {"Kyros", "Pica", "Rebecca"}


def test_arc_titles_is_empty_when_discovery_finds_nothing(monkeypatch):
    """[S-7] A season.nfo title that is not an arc -- `Gaimon` is a character -- must yield
    NOTHING rather than some other page's cast. Emptiness is the fallback trigger."""
    monkeypatch.setattr(gv, "arc_categories_checked", lambda a, b: ([], True))
    assert gv.fetch_arc_titles_checked("https://x/api.php", "Gaimon")[0] == set()


def test_arc_titles_survives_an_unreachable_wiki(monkeypatch):
    """The wiki must never stall or fail a sweep."""

    def boom(url):
        raise OSError("network down")

    monkeypatch.setattr(gv, "_http_json", boom)
    assert gv.fetch_arc_titles_checked("https://x/api.php", "Dressrosa")[0] == set()


def test_arc_categories_exclude_episode_and_chapter_listings(monkeypatch):
    """Measured against the live wiki 2026-08-26: searching `Dressrosa` in namespace 14
    returns `Dressrosa Arc Episodes` and `Dressrosa Arc Chapters` alongside the cast
    categories. Those hold episode and chapter PAGES, not names -- including them took the
    union from 96 to 294 entries of mostly `Episode 629`-shaped noise."""
    monkeypatch.setattr(
        gv,
        "_http_json",
        lambda url: {
            "query": {
                "search": [
                    {"title": "Category:Dressrosa Residents"},
                    {"title": "Category:Dressrosa Arc Episodes"},
                    {"title": "Category:Dressrosa Arc Chapters"},
                    {"title": "Category:Dressrosa Saga Antagonists"},
                ]
            }
        },
    )
    cats = gv.arc_categories_checked("https://x/api.php", "Dressrosa")[0]
    assert "Category:Dressrosa Residents" in cats
    assert "Category:Dressrosa Saga Antagonists" in cats
    assert not any("Episodes" in c or "Chapters" in c for c in cats)


def test_plot_section_links_extracts_only_the_plot_section():
    wt = (
        "{{Infobox|junk=[[Navbox Junk]]}}\n"
        "== Plot ==\n"
        "[[Kirito]] and [[Asuna]] fight. <ref>[[Reference Junk]]</ref>\n"
        "== Trivia ==\n"
        "[[Should Not Appear]] is mentioned here.\n"
    )
    links = gv.plot_section_links(wt)
    assert {"Kirito", "Asuna"} <= links
    assert "Should Not Appear" not in links
    assert "Reference Junk" not in links
    assert "Navbox Junk" not in links


def test_plot_section_links_filters_file_and_image_links():
    wt = "== Plot ==\n[[Kirito]] draws [[File:Sword.png]] and [[Image:Map.png]].\n"
    links = gv.plot_section_links(wt)
    assert links == {"Kirito"}


def test_plot_section_links_is_empty_with_no_plot_heading():
    assert gv.plot_section_links("No headings here, just [[Kirito]].") == set()


def test_plot_section_links_is_case_insensitive_on_the_heading():
    wt = "==PLOT==\n[[Kirito]] appears.\n"
    assert gv.plot_section_links(wt) == {"Kirito"}


def test_plot_section_links_matches_short_summary_heading():
    # One Piece Fandom's episode pages use "Short Summary", not "Plot" -- discovered
    # 2026-09-01 testing per-episode-acquire against its own primary target show, where
    # a Plot-only regex left admission scoping permanently inert.
    wt = "==Short Summary==\n[[Monkey D. Luffy|Luffy]] fights [[Doflamingo]].\n==Long Summary==\n{{Empty section}}\n"
    assert gv.plot_section_links(wt) == {"Monkey D. Luffy", "Doflamingo"}


def test_plot_section_links_skips_an_empty_long_summary_section():
    wt = "==Short Summary==\n[[Zoro]] trains.\n==Long Summary==\n{{Empty section}}\n"
    links = gv.plot_section_links(wt)
    assert links == {"Zoro"}


def test_plot_section_links_matches_plot_details_heading():
    # Jujutsu Kaisen's wiki: "Plot Details", not bare "Plot" -- a naive substring/prefix
    # match on "Plot" alone must not treat this as a false match for a bare "Plot" heading
    # while still recognising the distinct "Plot Details" heading in its own right.
    wt = "==Summary==\n[[Yuji Itadori]] enrolls.\n==Plot Details==\n[[Satoru Gojo]] appears.\n"
    assert gv.plot_section_links(wt) == {"Yuji Itadori", "Satoru Gojo"}


def test_plot_section_links_matches_synopsis_and_summary_with_no_plot_heading():
    # Spy x Family's wiki has neither "Plot" nor "Plot Details" -- only "Synopsis" and
    # "Summary", both populated on the same page.
    wt = "==Synopsis==\n[[Loid Forger]] adopts [[Anya Forger]].\n==Summary==\n[[Yor Forger]] is a spy.\n"
    assert gv.plot_section_links(wt) == {"Loid Forger", "Anya Forger", "Yor Forger"}


def test_plot_section_links_matches_summary_only_heading():
    # My Hero Academia's wiki has only "Summary" -- no "Plot", no "Synopsis".
    wt = "==Summary==\n[[Izuku Midoriya]] meets [[All Might]].\n"
    assert gv.plot_section_links(wt) == {"Izuku Midoriya", "All Might"}


def test_plot_section_links_unions_multiple_populated_sections_on_the_same_page():
    # Cowboy Bebop's wiki populates BOTH "Plot" and "Synopsis" on the same episode page --
    # both are real content, neither should be dropped in favour of the other.
    wt = "==Synopsis==\n[[Spike Spiegel]] hunts a bounty.\n==Plot==\n[[Jet Black]] pilots the [[Bebop]].\n"
    assert gv.plot_section_links(wt) == {"Spike Spiegel", "Jet Black", "Bebop"}


def test_arc_page_links_supply_the_names_categories_miss(monkeypatch):
    """Categories alone are not sufficient and this is measured, not theoretical: neither
    `Rebecca` nor `Kyros` -- the arc's two most-mentioned characters -- appears in ANY
    `Dressrosa *` category. Rebecca is filed under `Riku Family` and `Former Princesses`.
    The arc PAGE's prose links carry them, so they are the primary source and categories
    are the supplement."""
    wikitext = (
        "{{Infobox|junk=[[Navbox Junk]]}}\n"
        "The [[Straw Hat Pirates]] arrive. [[Rebecca]] fights, and [[Kyros]] watches.\n"
        "<ref>[[Reference Junk]]</ref>\n"
    )
    monkeypatch.setattr(gv, "_http_json", lambda url: {"parse": {"wikitext": {"*": wikitext}}})
    names = gv.arc_page_links_checked("https://x/api.php", "Dressrosa")[0]
    assert {"Rebecca", "Kyros", "Straw Hat Pirates"} <= names
    # templates and refs are stripped: navbox pollution made prop=links unusable
    assert "Navbox Junk" not in names
    assert "Reference Junk" not in names


def test_arc_page_links_is_empty_when_the_page_is_missing(monkeypatch):
    def boom(url):
        raise OSError("no such page")

    monkeypatch.setattr(gv, "_http_json", boom)
    assert gv.arc_page_links_checked("https://x/api.php", "Nonesuch")[0] == set()


def test_resolve_redirects_follows_an_input_redirect_to_its_target(monkeypatch):
    def fake(url):
        return {
            "query": {
                "redirects": [{"from": "Kirito", "to": "Kirigaya Kazuto"}],
                "pages": {"1": {"title": "Kirigaya Kazuto", "redirects": []}},
            }
        }

    monkeypatch.setattr(gv, "_http_json", fake)
    out = gv.resolve_redirects("https://x/api.php", {"Kirito"})
    assert "Kirigaya Kazuto" in out


def test_resolve_redirects_pulls_in_incoming_redirects_of_a_direct_link(monkeypatch):
    def fake(url):
        return {
            "query": {
                "pages": {
                    "1": {
                        "title": "Kirigaya Kazuto",
                        "redirects": [{"title": "Kirito"}],
                    }
                }
            }
        }

    monkeypatch.setattr(gv, "_http_json", fake)
    out = gv.resolve_redirects("https://x/api.php", {"Kirigaya Kazuto"})
    assert {"Kirigaya Kazuto", "Kirito"} <= out


def test_resolve_redirects_fails_open_to_the_input_set(monkeypatch):
    def boom(url):
        raise OSError("network down")

    monkeypatch.setattr(gv, "_http_json", boom)
    assert gv.resolve_redirects("https://x/api.php", {"Kirito", "Asuna"}) == {"Kirito", "Asuna"}


def test_resolve_redirects_chunks_over_fifty_titles(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        return {"query": {"pages": {}}}

    monkeypatch.setattr(gv, "_http_json", fake)
    gv.resolve_redirects("https://x/api.php", {f"T{i}" for i in range(120)})
    assert len(calls) == 3  # ceil(120 / 50)


def test_fetch_episode_titles_caches_a_positive_result(monkeypatch, tmp_path):
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path))
    calls = []

    def fake(url):
        calls.append(url)
        return {"parse": {"wikitext": {"*": "== Plot ==\n[[Kirito]]\n"}}}

    monkeypatch.setattr(gv, "_http_json", fake)
    first = gv.fetch_episode_titles("https://x/api.php", "SAO", "Episode 05")
    second = gv.fetch_episode_titles("https://x/api.php", "SAO", "Episode 05")
    assert first == second == ["Kirito"]
    # 2 calls for the first fetch (wikitext + resolve_redirects' own call),
    # 0 more for the second -- the cache hit skips both, not just one.
    assert len(calls) == 2


def test_fetch_episode_titles_does_not_cache_a_negative_result(monkeypatch, tmp_path):
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path))
    calls = []

    def fake(url):
        calls.append(url)
        return {"parse": {"wikitext": {"*": "no plot section here"}}}

    monkeypatch.setattr(gv, "_http_json", fake)
    gv.fetch_episode_titles("https://x/api.php", "SAO", "Episode 99")
    gv.fetch_episode_titles("https://x/api.php", "SAO", "Episode 99")
    assert len(calls) == 2  # retried, not cached-empty


def test_fetch_episode_titles_expires_past_the_ttl(monkeypatch, tmp_path):
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(gv, "WIKI_TTL", 0)  # expire immediately
    calls = []

    def fake(url):
        calls.append(url)
        return {"parse": {"wikitext": {"*": "== Plot ==\n[[Kirito]]\n"}}}

    monkeypatch.setattr(gv, "_http_json", fake)
    gv.fetch_episode_titles("https://x/api.php", "SAO", "Episode 05")
    gv.fetch_episode_titles("https://x/api.php", "SAO", "Episode 05")
    # 2 calls per genuine fetch (wikitext + resolve_redirects); TTL=0 means
    # neither fetch is a cache hit, so both pay the full cost.
    assert len(calls) == 4


def test_a_failed_allpages_page_is_not_cached_as_the_title_list(monkeypatch, tmp_path):
    """F8: a page error mid-listing cached the half list for WIKI_TTL (30 days).
    fetch_titles returns what it read, but caches only a complete listing."""
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path))
    pages = [
        {"query": {"allpages": [{"title": "A"}, {"title": "B"}]}, "continue": {"apcontinue": "B"}},
        OSError("transient 502"),
    ]
    calls = []

    def fake(url):
        calls.append(url)
        p = pages[len(calls) - 1]
        if isinstance(p, Exception):
            raise p
        return p

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.fetch_titles("https://x.fandom.com/api.php", "Show") == ["A", "B"]
    assert len(calls) == 2
    assert list(tmp_path.iterdir()) == []  # nothing cached from an aborted read

    calls.clear()
    monkeypatch.setattr(gv, "_http_json", lambda url: (calls.append(url), {"query": {"allpages": [{"title": "A"}]}})[1])
    assert gv.fetch_titles("https://x.fandom.com/api.php", "Show") == ["A"]
    assert len(calls) == 1
    assert gv.fetch_titles("https://x.fandom.com/api.php", "Show") == ["A"]
    assert len(calls) == 1  # the complete listing is cached and reused


def test_episode_page_titles_splits_resolved_and_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(gv, "CACHE_DIR", str(tmp_path))

    def fake(url):
        if "Episode+629" in url or "Episode%20629" in url:
            return {"parse": {"wikitext": {"*": "no plot section"}}}
        return {"parse": {"wikitext": {"*": "== Plot ==\n[[Rebecca]]\n"}}}

    monkeypatch.setattr(gv, "_http_json", fake)
    union, resolved, failed = gv.episode_page_titles("https://x/api.php", "One Pace", ["Episode 628", "Episode 629"])
    assert union == {"Rebecca"}
    assert resolved == ["Episode 628"]
    assert failed == ["Episode 629"]


def test_resolve_redirects_parses_a_real_captured_mediawiki_response(monkeypatch):
    """Not a synthetic mock: tests/fixtures/mediawiki_redirects_sample.json is a live
    response captured 2026-09-01 from swordartonline.fandom.com for the Kirito/
    Kirigaya Kazuto pair (Luna review F5 -- a hand-tailored mock can pass while the
    real API returns a different field combination)."""
    fixture = json.load(open("tests/fixtures/mediawiki_redirects_sample.json"))
    monkeypatch.setattr(gv, "_http_json", lambda url: fixture)
    out = gv.resolve_redirects("https://swordartonline.fandom.com/api.php", {"Kirito"})
    assert {"Kirigaya Kazuto", "Kirito", "Kazuto", "Black Swordsman"} <= out


def test_a_character_named_season_resolves_to_nothing(monkeypatch):
    """[S-7], measured: `Gaimon` is a One Pace season.nfo title AND a character page. An
    earlier cut fell back to the bare title when `<arc> Arc` was missing, resolved the
    character page, and harvested 48 entities from it -- a wrong-but-resolved page passing
    as a cast. Only `<arc> Arc` counts; anything else is no resolution."""
    seen = []

    def fake(url):
        seen.append(url)
        if "Gaimon%20Arc" in url or "Gaimon+Arc" in url:
            raise OSError("no such page")
        raise AssertionError("must not fall back to the bare title")

    monkeypatch.setattr(gv, "_http_json", fake)
    assert gv.arc_page_links_checked("https://x/api.php", "Gaimon")[0] == set()
    assert len(seen) == 1


# --- bounded flag storage (P24): guard verdicts are counts, not entries ---------


GUARD_FLAGS = {
    "Magic": {"reason": "english-word"},
    "Northern": "below-floor",
    "Imperial": {"reason": "sentence-initial-only"},
    "Blarg": "no-match",
    "Raftel": {"reason": "respelling-needs-review", "canonical": "Ratel"},
    "Freeran": {"reason": "unseen-needs-evidence"},
}


def test_finalize_flags_archives_the_guard_classes_and_keeps_the_decisions(tmp_path):
    g = gl(flagged=dict(GUARD_FLAGS))

    rep = gv.finalize_flags(g, str(tmp_path / "g.json"), titles=["Village"])

    assert set(g["flagged"]) == {"Raftel", "Freeran"}, "only real decisions stay entry-form"
    assert g["archived_flags"]["counts"] == {"below-floor": 1, "english-word": 1, "no-match": 1, "sentence-initial-only": 1}
    assert g["archived_flags"]["total"] == 4
    assert rep["archived"] == 4
    assert rep["counts"] == {"below-floor": 1, "english-word": 1, "no-match": 1, "sentence-initial-only": 1}
    assert rep["flagged"] == 2
    assert rep["tiers"]["dismiss"]["dismissed"] == 3

    lines = (tmp_path / "g.json.archived.jsonl").read_text().splitlines()
    assert len(lines) == 4, "every archived entry keeps its evidence"
    logged = {json.loads(ln)["term"]: json.loads(ln) for ln in lines}
    assert logged["Magic"]["reason"] == "english-word"
    assert "Raftel" not in logged, "decision classes are never archived"


def test_finalize_flags_rerun_does_not_duplicate_or_grow_the_archive(tmp_path):
    """Same input twice: counts identical, jsonl unchanged, flagged unchanged."""
    path = str(tmp_path / "g.json")
    first = gv.finalize_flags(gl(flagged=dict(GUARD_FLAGS)), path, titles=["Village"])
    first_lines = (tmp_path / "g.json.archived.jsonl").read_text().splitlines()
    second = gv.finalize_flags(gl(flagged=dict(GUARD_FLAGS)), path, titles=["Village"])

    assert first["counts"] == second["counts"]
    assert (tmp_path / "g.json.archived.jsonl").read_text().splitlines() == first_lines


def test_a_run_that_archives_nothing_keeps_the_previous_counts(tmp_path):
    """VERIFY never re-adjudicates a `verified` term, so the second sweep sees no guard
    verdicts at all -- the record must survive that, or the archive vanishes on rerun."""
    g = gl(flagged={"Magic": "english-word"})
    gv.finalize_flags(g, str(tmp_path / "g.json"), titles=["Village"])
    counts = dict(g["archived_flags"]["counts"])

    gv.finalize_flags(g, str(tmp_path / "g.json"), titles=["Village"])

    assert g["archived_flags"]["counts"] == counts


def _mock_verify(monkeypatch, verdicts):
    monkeypatch.setattr(gv, "resolve_wiki", lambda show, override=None: "https://x.fandom.com/api.php")
    monkeypatch.setattr(gv, "fetch_titles", lambda api, show: ["Magic", "Spandam"])
    monkeypatch.setattr(gv, "candidates", lambda term, titles, k=gv.TOPK: [])
    monkeypatch.setattr(gv, "adjudicate", lambda term, cands, show: verdicts(term))


def test_verify_reruns_leave_flagged_flat_with_counts_archived(monkeypatch, tmp_path):
    """The 798-item pile: every run re-proposes and re-flags the guard classes. Stored as
    counts they stay flat, the evidence stays in the .archived.jsonl, and the real review
    item is the only entry left in `flagged`."""
    monkeypatch.setenv("VERIFY_QUEUE_NO_MATCH", "1")  # the legacy queue-everything behaviour
    _mock_verify(monkeypatch, lambda term: {"canonical": "", "confidence": "none", "dub_note": ""})
    gloss_path = tmp_path / "g.json"
    gloss_path.write_text(
        json.dumps(
            gl(
                names=["Magic", "Spandom", "Northern"],
                flagged={"Raftel": {"reason": "respelling-needs-review", "canonical": "Ratel"}},
            )
        )
    )

    rep1 = gv.verify(str(gloss_path), force=True)
    doc = json.load(open(gloss_path))
    assert set(doc["flagged"]) == {"Raftel"}, doc["flagged"]
    assert doc["archived_flags"]["counts"] == {"no-match": 3}
    assert rep1["flagged"] == 1
    lines = (tmp_path / "g.json.archived.jsonl").read_text().splitlines()
    assert len(lines) == 3

    gv.verify(str(gloss_path), force=True)  # a second full sweep, same verdicts
    doc2 = json.load(open(gloss_path))
    assert doc2["flagged"] == doc["flagged"], "entry count is flat across reruns"
    assert doc2["archived_flags"]["counts"] == doc["archived_flags"]["counts"]
    assert (tmp_path / "g.json.archived.jsonl").read_text().splitlines() == lines
