"""Request scopes for the merge pass (#401): dubtitlerr.core.merge_scope and review_requests.request_scopes."""

import json
import os

from dubtitlerr.core import merge_scope
from dubtitlerr.review import review_requests


def _write(path, doc):
    path.write_text(json.dumps(doc))


def test_request_scopes_returns_the_season_filter_of_a_season_request(tmp_path):
    gen_re = review_requests.derive_generate_only_re("Show", 1, None)
    _write(tmp_path / "a.json", {"show": "Show", "season": 1, "generate_only_re": gen_re})
    assert review_requests.request_scopes(str(tmp_path)) == {"Show": [gen_re]}
    assert review_requests.request_shows(str(tmp_path)) == ["Show"]


def test_a_whole_show_request_wins_over_a_season_request(tmp_path):
    _write(tmp_path / "a.json", {"show": "Show", "season": 1, "generate_only_re": "S01"})
    _write(tmp_path / "b.json", {"show": "Show", "generate_only_re": ""})
    assert review_requests.request_scopes(str(tmp_path)) == {"Show": [""]}


def test_an_old_request_without_the_filter_field_derives_it(tmp_path):
    _write(tmp_path / "a.json", {"show": "Show", "season": 2})
    assert review_requests.request_scopes(str(tmp_path)) == {"Show": [review_requests.derive_generate_only_re("Show", 2, None)]}


def test_an_unusable_filter_means_the_whole_show(tmp_path):
    _write(tmp_path / "a.json", {"show": "Show", "generate_only_re": "(unclosed"})
    assert review_requests.request_scopes(str(tmp_path)) == {"Show": [""]}


def _scope_file(tmp_path, data):
    p = tmp_path / "scope.json"
    p.write_text(json.dumps(data))
    return merge_scope.load(str(p))


def test_keeps_only_the_requested_season(tmp_path):
    scope = _scope_file(tmp_path, {"Show": [review_requests.derive_generate_only_re("Show", 1, None)]})
    root = str(tmp_path / "lib")
    s1 = os.path.join(root, "Show", "Season 01", "Show - S01E03")
    s2 = os.path.join(root, "Show", "Season 02", "Show - S02E03")
    other = os.path.join(root, "Other", "Season 02", "Other - S02E01")
    assert merge_scope.filter_under([s1, s2, other], root, scope) == [s1, other]
    assert merge_scope.filter_show([s1, s2], os.path.join(root, "Show") + os.sep, scope) == [s1]


def test_an_episode_request_keeps_only_those_episodes(tmp_path):
    gen_re = review_requests.derive_generate_only_re("Show", 1, r"E0*(?:2|5)")
    scope = _scope_file(tmp_path, {"Show": [gen_re]})
    names = [f"Show - S01E0{n}" for n in range(1, 7)]
    assert merge_scope.filter_show(names, "Show", scope) == ["Show - S01E02", "Show - S01E05"]


def test_no_scope_file_keeps_everything(tmp_path, monkeypatch):
    monkeypatch.delenv(merge_scope.ENV, raising=False)
    assert merge_scope.load() is None
    assert merge_scope.filter_show(["a", "b"], "Show") == ["a", "b"]
    assert merge_scope.load(str(tmp_path / "missing.json")) is None
    (tmp_path / "bad.json").write_text("{not json")
    assert merge_scope.load(str(tmp_path / "bad.json")) is None


def test_a_bad_regex_in_the_file_keeps_the_whole_show(tmp_path):
    scope = _scope_file(tmp_path, {"Show": ["(unclosed"]})
    assert merge_scope.filter_show(["Show - S02E01"], "Show", scope) == ["Show - S02E01"]
