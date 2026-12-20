import json
import math

import pytest

from tools.gold import score as g


def test_numbers_score_the_same_as_words():
    assert g.norm_words("2 people") == g.norm_words("two people") == ["two", "people"]
    assert g.norm_words("1,000 yen") == ["one", "thousand", "yen"]
    assert g.norm_words("99%") == ["ninety", "nine", "percent"]
    assert g.norm_words("the 21st and the 3rd") == ["the", "twenty", "first", "and", "the", "third"]
    assert g.norm_words("12th") == ["twelfth"]


def test_years_read_as_years():
    assert g.norm_words("1990") == ["nineteen", "ninety"]
    assert g.norm_words("2024") == ["twenty", "twenty", "four"]
    assert g.norm_words("2005") == ["two", "thousand", "five"]


def test_captions_noise_is_stripped():
    assert g.norm_words("NARRATOR: [sighs] Um, it's OK...") == ["it's", "okay"]


def test_show_is_the_parent_of_the_season_folder():
    assert g.show_of("/media/Anime/Show Name (2020)/Season 1/Show - S01E01") == "Show Name (2020)"
    assert g.show_of("/library/Show/Specials/Show - S00E01") == "Show"
    assert g.show_of("/library/Film (1999)/Film (1999)") == "Film (1999)"


def test_media_paths_are_rewritten_by_prefix_only():
    maps = ["/media=/srv/media"]
    assert g.map_path("/media/Show/ep", maps) == "/srv/media/Show/ep"
    assert g.map_path("/mediaX/Show/ep", maps) == "/mediaX/Show/ep"


def test_wer_counts_errors_against_the_reference():
    Lev = pytest.importorskip("rapidfuzz.distance").Levenshtein

    c = g.wer_counts(Lev, "the cat sat".split(), "the bat sat down".split())
    assert (c["sub"], c["del"], c["ins"], c["ref"]) == (1, 1, 0, 4)
    assert g.wer(c) == 0.5


def test_cache_dir_is_stable_and_hides_the_stem(tmp_path):
    d = g.cache_dir(str(tmp_path), "/library/Show/ep")
    assert d == g.cache_dir(str(tmp_path), "/library/Show/ep")
    assert "Show" not in d


def test_holdout_rule_is_deterministic_and_blind(tmp_path):
    from tools.gold import stats

    shows = ["A", "B", "C", "D"]
    picked = stats.pick_holdout(shows, 2)
    assert picked == stats.pick_holdout(list(reversed(shows)), 2) == sorted(stats.show_key(s) for s in shows)[:2]
    f = tmp_path / "h.json"
    f.write_text(json.dumps({"shows": picked}))
    keys = stats.holdout_keys(str(f))
    assert sum(stats.is_holdout(s, keys) for s in shows) == 2
    assert stats.holdout_keys(str(tmp_path / "missing.json")) == set()


def test_equal_weighting_counts_each_show_once():
    from tools.gold import stats

    assert stats.equal_weighted([0.1, 0.3, float("nan")]) == pytest.approx(0.2)


def test_paired_ci_brackets_a_consistent_change():
    from tools.gold import stats

    pairs = [(10 + i % 3, 8 + i % 3, 100) for i in range(40)]
    ch, lo, hi = stats.paired_ci(pairs)
    assert ch == pytest.approx(-2.0)
    assert lo <= ch <= hi < 0
    assert all(math.isnan(x) for x in stats.paired_ci([]))  # no episodes, no claim


def _track(index, text):
    from dubtitlerr.core import reftracks as rt

    return rt.Track(
        index,
        "subrip",
        "eng",
        "",
        rt.PROVENANCE_NATIVE,
        rt.ROLE_TRANSLATION,
        True,
        None,
        [rt.Event(i, i + 1, w) for i, w in enumerate(text.split(". "))],
    )


def test_isolation_guard_refuses_the_answer_key_and_copies_of_it():
    pytest.importorskip("rapidfuzz")
    from dubtitlerr.core import reftracks as rt
    from tools.gold import e2e

    line = "We have to leave before dawn. The road is closed. Nobody will follow us there"
    gold = {"index": 3, "events": [rt.Event(i, i + 1, w) for i, w in enumerate(line.split(". "))]}
    e2e.isolation_check([_track(4, "We must go before sunrise. They shut the road. No one follows")], gold)
    with pytest.raises(RuntimeError, match="answer-key track"):
        e2e.isolation_check([_track(3, "anything")], gold)
    with pytest.raises(RuntimeError, match="near-duplicate"):
        e2e.isolation_check([_track(5, line.upper() + "!")], gold)
    with pytest.raises(RuntimeError, match="no answer-key"):
        e2e.isolation_check([], None)


def test_e2e_arm_names_are_validated_and_cleanup_stays_inside_the_workdir(tmp_path):
    from tools.gold import e2e

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    for bad in ("../outside", "a/b", "", "..", "bad name"):
        with pytest.raises(SystemExit):
            e2e.validate_arm(bad)
    with pytest.raises(SystemExit):
        e2e.parse_arms("base,../escape")
    with pytest.raises(SystemExit):
        e2e.arm_dir(str(tmp_path), "../outside")
    e2e_dir = tmp_path / "e2e"
    e2e_dir.mkdir(exist_ok=True)
    (e2e_dir / "evil").symlink_to(outside)
    with pytest.raises(SystemExit):
        e2e.prepare_arm_dir(str(tmp_path), "evil")
    assert (outside / "keep.txt").exists()

    made = e2e.prepare_arm_dir(str(tmp_path), "base")
    assert made == str((e2e_dir / "base").resolve())
    (e2e_dir / "base" / "owned.txt").write_text("x")
    e2e.prepare_arm_dir(str(tmp_path), "base")
    assert not (e2e_dir / "base" / "owned.txt").exists()
    assert (outside / "keep.txt").exists()


def test_e2e_lineage_requires_complete_summaries_and_matching_reference_identity():
    from tools.gold import e2e

    arms = ["base", "candidate"]
    subset = ["s1", "s2"]
    good = {a: {s: {"refs_fp": "abc" if s == "s1" else "def"} for s in subset} for a in arms}
    e2e.validate_lineage(good, arms, subset)
    incomplete = {"base": good["base"], "candidate": {"s1": {"refs_fp": "abc"}}}
    with pytest.raises(SystemExit, match="incomplete summary"):
        e2e.validate_lineage(incomplete, arms, subset)
    with pytest.raises(SystemExit, match="missing summary"):
        e2e.validate_lineage({"base": good["base"]}, arms, subset)
    mismatch = {a: {s: {"refs_fp": "abc"} for s in subset} for a in arms}
    mismatch["candidate"]["s2"]["refs_fp"] = "different"
    with pytest.raises(SystemExit, match="reference identity differs"):
        e2e.validate_lineage(mismatch, arms, subset)
    no_fp = {a: {s: {} for s in subset} for a in arms}
    with pytest.raises(SystemExit, match="missing reference identity"):
        e2e.validate_lineage(no_fp, arms, subset)


def test_routine_scoring_withholds_holdout_episodes(monkeypatch):
    from tools.gold import e2e, stats

    held_show = "Held Show (2020)"
    free_show = "Unheld Show (2021)"
    monkeypatch.setattr(e2e.stats, "holdout_keys", lambda: {stats.show_key(held_show)})
    subset = [
        f"/library/{held_show}/Season 1/ep01",
        f"/library/{free_show}/Season 1/ep02",
    ]
    kept, withheld = e2e.filter_subset_for_scoring(subset, include_holdout=False)
    assert kept == [subset[1]] and withheld == 1
    kept_all, withheld_all = e2e.filter_subset_for_scoring(subset, include_holdout=True)
    assert kept_all == subset and withheld_all == 0


def test_reference_offsets_are_loaded_at_full_precision(tmp_path):
    from tools.gold import e2e

    f = tmp_path / "scores.json"
    f.write_text(json.dumps([{"stem": "s", "gold_offset_s": 1.23456789}]))
    assert e2e.load_offsets(str(f))["s"] == 1.23456789
