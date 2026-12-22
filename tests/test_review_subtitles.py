"""#479 subtitle-sources panel: embedded tracks marked used / not used, Bazarr read-only."""

import io
import json
import urllib.error

from dubtitlerr.core import reftracks
from dubtitlerr.review import review_subtitles as rs


def _track(index, title, role, provenance=reftracks.PROVENANCE_NATIVE, overlap=None):
    return reftracks.Track(
        index=index,
        codec="ass",
        lang="eng",
        title=title,
        provenance=provenance,
        role=role,
        role_confirmed=True,
        role_overlap=overlap,
        events=(reftracks.Event(1.0, 2.0, "x"),) * 3,
    )


TRACKS = [
    _track(2, "English", reftracks.ROLE_TRANSLATION, overlap=0.21),
    _track(3, "English (Dub)", reftracks.ROLE_DUB, overlap=0.81),
    _track(4, "SDH", reftracks.ROLE_TRANSLATION, overlap=0.40),  # sound tags pull it under the cutoff
    _track(5, "Signs & Songs", reftracks.ROLE_SIGNS),
    _track(6, "Dubtitles", reftracks.ROLE_DUB, provenance=reftracks.PROVENANCE_OURS),
]


def _rows(monkeypatch, english_original=False):
    from dubtitlerr.pipeline import repair_reference

    monkeypatch.setattr(reftracks, "classify", lambda video, sample_text=None, read_pictures=True: list(TRACKS))
    monkeypatch.setattr(repair_reference, "captions_allowed", lambda video: english_original)
    monkeypatch.setattr(rs, "_sample_text", lambda stem: None)
    return {r["index"]: r for r in rs.embedded("/m/Show/Season 1/ep.mkv", "/m/Show/Season 1/ep")}


def test_used_matches_what_references_would_return(monkeypatch):
    rows = _rows(monkeypatch)
    assert rows[2]["status"] == rs.USED
    assert rows[3]["status"] == rs.NOT_USED and "#479" in rows[3]["why"]
    assert rows[4]["status"] == rs.NOT_USED, "an SDH-titled track is dub-like even when it measures low"
    assert rows[5]["status"] == rs.SIGNS
    assert rows[6]["status"] == rs.NOT_USED and rows[6]["why"] == rs.WHY_OURS
    used = {t.index for t in TRACKS if t.is_reference and not t.dub_like}
    assert {i for i, r in rows.items() if r["status"] == rs.USED} == used
    assert all("text" not in r for r in rows.values()), "no subtitle text in the panel"


def test_english_original_captions_are_used(monkeypatch):
    rows = _rows(monkeypatch, english_original=True)
    assert rows[3]["status"] == rs.USED and rows[3]["why"] == rs.WHY_ENGLISH_ORIGINAL


def test_show_folder_skips_a_season_folder():
    assert rs._show_dir_name("/media/Anime/Show (2020)/Season 01/ep.mkv") == "Show (2020)"
    assert rs._show_dir_name("/media/Anime/Movie (2020)/movie.mkv") == "Movie (2020)"


def test_bazarr_not_configured_makes_no_request(monkeypatch):
    monkeypatch.setattr(rs.safe_http, "open_same_host", lambda *a, **k: (_ for _ in ()).throw(AssertionError("called")))
    assert rs.bazarr("/m/Show/Season 1/ep.mkv", environ={}) == {"configured": False}
    assert rs.bazarr("/m/Show/Season 1/ep.mkv", environ={"BAZARR_URL": "http://b"}) == {"configured": False}


ENV = {"BAZARR_URL": "http://bazarr.example:6767/", "BAZARR_API_KEY": "sekrit-key"}


def _fake_bazarr(monkeypatch, series, episodes, seen):
    def urlopen(req, timeout=None):
        seen.append((req.full_url, req.get_header("X-api-key")))
        if "/api/series" in req.full_url:
            return io.BytesIO(json.dumps({"data": series}).encode())
        return io.BytesIO(json.dumps({"data": episodes}).encode())

    monkeypatch.setattr(rs.safe_http, "open_same_host", urlopen)


def test_bazarr_lists_external_files_as_not_used(monkeypatch):
    seen = []
    series = [{"path": "/tv/Other", "sonarrSeriesId": 1}, {"path": "/tv/Show (2020)/", "sonarrSeriesId": 7}]
    episodes = [
        {"path": "/tv/Show (2020)/Season 01/other.mkv", "subtitles": []},
        {
            "path": "/tv/Show (2020)/Season 01/ep.mkv",
            "subtitles": [
                {"name": "English", "code2": "en", "path": "/tv/Show (2020)/Season 01/ep.en.srt"},
                {"name": "English", "code2": "en", "hi": True, "path": "/tv/Show (2020)/Season 01/ep.en.hi.srt"},
                {"name": "English", "code2": "en", "path": "/tv/Show (2020)/Season 01/ep.dub.en.ass"},
                {"name": "English", "code2": "en", "path": None},
            ],
            "missing_subtitles": [{"name": "Spanish", "code2": "es"}],
        },
    ]
    _fake_bazarr(monkeypatch, series, episodes, seen)
    out = rs.bazarr("/media/Anime/Show (2020)/Season 01/ep.mkv", environ=ENV)
    assert out["found"] is True and out["missing"] == ["Spanish"]
    subs = out["subtitles"]
    assert [s["file"] for s in subs] == ["ep.en.srt", "ep.en.hi.srt", "ep.dub.en.ass", None]
    assert [s["status"] for s in subs] == [rs.NOT_USED, rs.NOT_USED, rs.NOT_USED, None]
    assert subs[0]["why"] == rs.WHY_EXTERNAL
    assert subs[1]["why"] == subs[2]["why"] == rs.WHY_EXTERNAL_DUB
    assert seen[1][0].endswith("/api/episodes?seriesid%5B%5D=7")
    assert all(h == "sekrit-key" for _, h in seen), "the key travels as a header, never in the URL"
    assert "sekrit-key" not in json.dumps(out) and "bazarr.example" not in json.dumps(out)


def test_bazarr_without_this_show_or_file(monkeypatch):
    _fake_bazarr(monkeypatch, [{"path": "/tv/Other", "sonarrSeriesId": 1}], [], [])
    assert rs.bazarr("/m/Show/Season 1/ep.mkv", environ=ENV)["found"] is False
    _fake_bazarr(monkeypatch, [{"path": "/tv/Show", "sonarrSeriesId": 1}], [{"path": "/tv/Show/x.mkv"}], [])
    assert rs.bazarr("/m/Show/Season 1/ep.mkv", environ=ENV)["found"] is False


def test_bazarr_errors_never_leak_the_address_or_key(monkeypatch):
    def refused(req, timeout=None):
        raise urllib.error.URLError("connection refused to http://bazarr.example:6767 with sekrit-key")

    monkeypatch.setattr(rs.safe_http, "open_same_host", refused)
    out = rs.bazarr("/m/Show/Season 1/ep.mkv", environ=ENV)
    assert out == {"configured": True, "error": "Bazarr unreachable (URLError)"}

    def forbidden(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, None)

    monkeypatch.setattr(rs.safe_http, "open_same_host", forbidden)
    assert rs.bazarr("/m/Show/Season 1/ep.mkv", environ=ENV)["error"] == "Bazarr answered HTTP 401"


def test_a_probe_failure_still_returns_the_bazarr_half(monkeypatch):
    def boom(video, stem):
        raise OSError("ffprobe missing")

    monkeypatch.setattr(rs, "embedded", boom)
    out = rs.sources("/m/Show/Season 1/ep", "/m/Show/Season 1/ep.mkv", environ={})
    assert out["embedded"] == [] and "OSError" in out["embedded_error"]
    assert out["bazarr"] == {"configured": False}
    assert rs.sources("/m/x", None)["error"] == "no video found for this episode"


def test_route_refuses_an_unknown_stem(monkeypatch):
    from dubtitlerr.review import review_server

    monkeypatch.setattr(review_server, "known_stems", lambda: {"/m/Show/Season 1/ep"})
    assert review_server.handle_subtitle_sources("/etc/passwd")[0] == 404
    monkeypatch.setattr(rs, "sources", lambda stem, video, environ=None: {"stem": stem})
    monkeypatch.setattr(review_server.common, "find_video", lambda stem: stem + ".mkv")
    assert review_server.handle_subtitle_sources("/m/Show/Season 1/ep") == (200, {"stem": "/m/Show/Season 1/ep"})
