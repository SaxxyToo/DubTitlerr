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
