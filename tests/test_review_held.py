"""#450: the review page lists every episode the final check held back, with a one-line reason."""

import pytest

from dubtitlerr.core import artifact_store, common
from dubtitlerr.review import review_held


@pytest.fixture
def lib(tmp_path, monkeypatch):
    root = tmp_path / "Anime"
    season = root / "Neon Harbor" / "Season 01"
    season.mkdir(parents=True)
    return root, season


def _park(stem, summary, at, fails=2):
    artifact_store.put_json(
        stem,
        review_held.PARK_KIND,
        {"parked": True, "at": at, "outcome": "gave-up", "summary": summary, "fails": ["f"] * fails},
    )


def test_the_park_kind_matches_gate_fix():
    from dubtitlerr.pipeline import gate_fix

    assert review_held.PARK_KIND == gate_fix.PARK_KIND


def test_parked_and_refused_episodes_are_listed_newest_first(lib):
    root, season = lib
    a, b, c = (str(season / f"Neon Harbor - S01E0{i}") for i in (1, 2, 3))
    _park(a, "card #4 cannot be normalized:\n  too long for its duration", 100.0)
    common.write_stage(b, "mux", "refused", "publish-gate")
    common.write_stage(c, "mux", "ok")  # delivered: not held
    out = review_held.held(roots=[str(root)])
    assert out["total"] == 2
    first, second = out["held"]
    assert first["episode"] == "Neon Harbor - S01E02" and first["kind"] == "refused"
    assert first["show"] == "Neon Harbor" and first["reason"] == "the final check refused it"
    assert second["kind"] == "parked" and second["faults"] == 2
    assert second["reason"] == "card #4 cannot be normalized: too long for its duration"  # one line


def test_a_parked_episode_is_listed_once_even_with_a_refused_stage(lib):
    root, season = lib
    a = str(season / "Neon Harbor - S01E01")
    _park(a, "gave up", 50.0)
    common.write_stage(a, "mux", "refused", "publish-gate")
    out = review_held.held(roots=[str(root)])
    assert out["total"] == 1 and out["held"][0]["kind"] == "parked"


def test_a_cleared_park_and_a_long_reason(lib):
    root, season = lib
    a, b = str(season / "Neon Harbor - S01E01"), str(season / "Neon Harbor - S01E02")
    artifact_store.put_json(a, review_held.PARK_KIND, {"parked": False, "at": 1.0})
    _park(b, "x" * 500, 2.0)
    out = review_held.held(roots=[str(root)])
    assert out["total"] == 1
    assert len(out["held"][0]["reason"]) == review_held.REASON_MAX and out["held"][0]["reason"].endswith("…")


def test_the_limit_keeps_the_newest_and_reports_the_total(lib):
    root, season = lib
    for i in range(5):
        _park(str(season / f"Neon Harbor - S01E{i:02d}"), "gave up", float(i))
    out = review_held.held(roots=[str(root)], limit=2)
    assert out["total"] == 5 and [r["episode"] for r in out["held"]] == ["Neon Harbor - S01E04", "Neon Harbor - S01E03"]


def test_outside_every_root_the_show_is_the_folder_above_the_season(lib, tmp_path):
    other = tmp_path / "Elsewhere" / "Paper Moon" / "Season 02"
    other.mkdir(parents=True)
    _park(str(other / "Paper Moon - S02E01"), "gave up", 1.0)
    row = review_held.held(roots=[str(lib[0])])["held"][0]
    assert row["show"] == "Paper Moon"


def test_the_route_is_registered_for_a_reviewer_and_served(lib, monkeypatch):
    from dubtitlerr.review import review_auth
    from dubtitlerr.review import review_server as rs

    assert review_auth.ROUTE_ROLES[("GET", "/api/held")] == "user"
    root, season = lib
    _park(str(season / "Neon Harbor - S01E01"), "gave up", 1.0)
    monkeypatch.setenv("REVIEW_AUTH", "off")
    monkeypatch.setattr(rs, "ROOTS", [str(root)])
    status, payload = rs.route("GET", "/api/held", {}, None)
    assert status == 200 and payload["total"] == 1 and payload["held"][0]["show"] == "Neon Harbor"
