"""#299: the scoreboard reads only our Dubtitles dialogue from a delivered file; songs and signs stay out."""

import pysubs2

from tools.gold import score as g


def _ass(path, events, with_dub_style=True):
    subs = pysubs2.SSAFile()
    if with_dub_style:
        subs.styles["Dubtitles"] = pysubs2.SSAStyle()
    subs.styles["OP Romaji"] = pysubs2.SSAStyle()
    subs.styles["Sign"] = pysubs2.SSAStyle()
    for start, end, style, text in events:
        subs.events.append(pysubs2.SSAEvent(start=start, end=end, style=style, text=text))
    subs.save(str(path))


EVENTS = [
    (1000, 2000, "Dubtitles", "We should go."),
    (1000, 1040, "OP Romaji", "{\\k4}la"),
    (1040, 1080, "OP Romaji", "{\\k4}la"),
    (3000, 4000, "Sign", "{\\pos(10,10)}Tokyo"),
    (5000, 6000, "Dubtitles", "Right behind you."),
]


def test_only_dubtitles_events_are_scored(tmp_path):
    video = tmp_path / "ep.mkv"
    _ass(tmp_path / "ep.eng.dubtitles.ass", EVENTS)
    ext, evs = g.shipped_events(str(video), pysubs2)
    assert ext == ".ass"
    assert [t for _s, _e, t in evs] == ["We should go.", "Right behind you."]


def test_a_legacy_sidecar_counts_only_its_dubtitles_events(tmp_path):
    video = tmp_path / "ep.mkv"
    _ass(tmp_path / "ep.dub.en.ass", EVENTS)
    _ext, evs = g.shipped_events(str(video), pysubs2)
    assert len(evs) == 2


def test_a_sourced_sidecar_without_our_style_is_not_read_as_ours(tmp_path):
    # read as ours it would score every caption word as deleted
    video = tmp_path / "ep.mkv"
    _ass(tmp_path / "ep.dub.en.ass", [(1000, 2000, "Default", "Someone else's line.")], with_dub_style=False)
    assert g.shipped_events(str(video), pysubs2) == (None, None)
