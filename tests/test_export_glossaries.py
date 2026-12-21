"""Tests for the public glossary export (#359).

The exporter copies the deployment's live glossaries into ``glossaries/`` with only the
public fields and runs the accuracy gates. One test walks the committed folder so a bad
entry cannot be merged.
"""

from __future__ import annotations

import json
import pathlib

from tools import export_glossaries as eg

ROOT = pathlib.Path(__file__).resolve().parent.parent

# Repo-only glossaries that predate the verified/wiki gate: their names were curated by hand
# and carry no `verified` list, and they are not in the live deployment (nothing to export).
# Listed for review here, not dropped: they stay in the tree until curated against a wiki.
LEGACY_REPO_ONLY = {
    "Cowboy Bebop (1998) {tvdb-76885}.json",
    "Darker Than Black (2007) {tvdb-80042}.json",
    "Delicious in Dungeon (2024) {tvdb-423257}.json",
    "Fire Force (2019) {tvdb-355480}.json",
    "My Hero Academia {tvdb-305074}.json",
    "My Hero Academia Vigilantes (2025) {tvdb-458058}.json",
    "One Pace.json",
    "Reborn as a Vending Machine, I Now Wander the Dungeon (2023) {tvdb-423121}.json",
    "Serial Experiments Lain (1998) {tvdb-78814}.json",
    "SPY x FAMILY (2022) {tvdb-405920}.json",
    "TRIGUN STAMPEDE (2023) {tvdb-421378}.json",
    "Trigun (1998) {tvdb-77680}.json",
}


def _doc(**kw):
    base = {
        "show": "Show (2020) [tvdbid-1]",
        "wiki": "https://show.fandom.com/api.php",
        "names": ["Akemi", "Verified"],
        "phrases": [],
        "hard_fixes": {"Lighto": "Light"},
        "verified": ["Akemi", "Verified"],
        "known": [],
        "initial_prompt": "Spell: Akemi, Verified.",
        "flagged": {"Crash": {"reason": "english-word"}},
        "acquired": {"Lighto": {"canonical": "Light"}},
        "review_rulings": [],
    }
    base.update(kw)
    return base


def test_public_view_keeps_only_the_public_fields():
    view = eg.public_view(_doc())
    assert set(view) == set(eg.PUBLIC_FIELDS)
    assert "flagged" not in view and "acquired" not in view and "review_rulings" not in view
    assert view["names"] == ["Akemi", "Verified"]


def test_public_view_prunes_verified_terms_not_in_service():
    view = eg.public_view(_doc(verified=["Akemi", "Verified", "Academy"]))
    assert view["verified"] == ["Akemi", "Verified"]


def test_target_name_converts_the_tvdbid_token(tmp_path):
    assert eg.target_name({"show": "Some Show (2020) [tvdbid-42]"}, str(tmp_path)) == "Some Show (2020) {tvdb-42}.json"


def test_target_name_keeps_the_name_already_in_the_folder(tmp_path):
    (tmp_path / "Frieren Beyond Journey's End (2023) {tvdb-424536}.json").write_text("{}", encoding="utf-8")
    doc = {"show": "Frieren Beyond Journeys End (2023) [tvdbid-424536]"}
    assert eg.target_name(doc, str(tmp_path)) == "Frieren Beyond Journey's End (2023) {tvdb-424536}.json"


def test_target_name_without_a_tvdb_id_uses_the_show_name():
    assert eg.target_name({"show": "One Pace"}, "/nonexistent") == "One Pace.json"


def test_hard_fix_guard_flags_inflections_and_english_words():
    doc = {"hard_fixes": {"Homunculi": "Homunculus", "Better": "Bethel", "Lighto": "Light"}}
    problems = eg.hard_fix_problems(doc)
    assert any("Homunculi" in p and "inflection" in p for p in problems)
    assert any("Better" in p and "english-word" in p for p in problems)
    assert not any("Lighto" in p for p in problems)


def test_name_gates_flag_unverified_and_dictionary_words():
    doc = {"names": ["Akemi", "Brother", "Verified"], "verified": ["Verified"]}
    problems = eg.name_problems(doc)
    assert "name not verified: Akemi" in problems
    assert any("ordinary word" in p and "Brother" in p for p in problems)
    assert not any("Verified" in p for p in problems)


def test_wiki_titles_rescue_unverified_names():
    titles = {eg._fold("Akemi")}
    assert eg.name_problems({"names": ["Akemi", "Xylo"], "verified": []}, titles) == ["name not verified: Xylo"]


def test_wiki_gate_reports_a_stub_and_the_missing_wiki():
    assert eg.wiki_gate({"wiki": ""}, lambda _u: {})[0] == ["no wiki"]

    def get(_url):
        return {"query": {"statistics": {"articles": 4}}}

    problems, titles = eg.wiki_gate({"wiki": "https://stub.fandom.com/api.php"}, get)
    assert problems == ["wiki has only 4 articles (< 50)"]
    assert titles is None


def test_wiki_gate_returns_the_titles_of_the_unverified_names():
    def get(url):
        if "siteinfo" in url:
            return {"query": {"statistics": {"articles": 600}}}
        return {"query": {"pages": {"1": {"title": "Akemi"}}}}

    problems, titles = eg.wiki_gate(
        {"wiki": "https://show.fandom.com/api.php", "names": ["Akemi", "Ghost"], "verified": ["Ghost"]}, get
    )
    assert problems == []
    assert titles == {eg._fold("Akemi")}


def test_export_publishes_a_passing_glossary_and_holds_a_failing_one(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    (live / "Good Show (2020) [tvdbid-1].json").write_text(json.dumps(_doc(show="Good Show (2020) [tvdbid-1]")), encoding="utf-8")
    (live / "Bad Show (2020) [tvdbid-2].json").write_text(
        json.dumps(_doc(show="Bad Show (2020) [tvdbid-2]", hard_fixes={"Homunculi": "Homunculus"})), encoding="utf-8"
    )
    out = tmp_path / "glossaries"
    report = eg.export(str(live), str(out))
    assert [row["file"] for row in report["published"]] == ["Good Show (2020) {tvdb-1}.json"]
    assert [row["show"] for row in report["held"]] == ["Bad Show (2020) [tvdbid-2]"]
    assert not (out / "Bad Show (2020) {tvdb-2}.json").exists()
    text = (out / "Good Show (2020) {tvdb-1}.json").read_text(encoding="utf-8")
    assert text.endswith("\n")
    view = json.loads(text)
    assert list(view) == sorted(view), "sorted keys"
    assert "flagged" not in view


def test_export_is_deterministic(tmp_path):
    live = tmp_path / "live"
    live.mkdir()
    doc = _doc()
    (live / "Good Show (2020) [tvdbid-1].json").write_text(json.dumps(doc, sort_keys=False), encoding="utf-8")
    out = tmp_path / "g1"
    out2 = tmp_path / "g2"
    eg.export(str(live), str(out))
    eg.export(str(live), str(out2))
    assert (out / "Show (2020) {tvdb-1}.json").read_text() == (out2 / "Show (2020) {tvdb-1}.json").read_text()


def test_every_committed_glossary_parses_uses_public_fields_and_passes_the_static_gates():
    bad = {}
    for path in sorted((ROOT / "glossaries").glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        problems = eg.check(doc)
        allowed = {"_curated", "flagged"} if path.name in LEGACY_REPO_ONLY else set()
        extra = sorted(set(doc) - set(eg.PUBLIC_FIELDS) - allowed)
        if extra:
            problems.append(f"non-public fields: {extra}")
        if problems and path.name not in LEGACY_REPO_ONLY:
            bad[path.name] = problems[:5]
    assert not bad, f"glossaries failing the static gates: {bad}"
