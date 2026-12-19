"""Style-only ASS pass: one style line changes, every other byte survives."""

import os

from dubtitlerr.pipeline import dialogue_style, presentation

STYLE_FIELDS = (
    "Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
    "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, "
    "Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding"
)
ASS_FORMAT = "[V4+ Styles]\nFormat: " + STYLE_FIELDS + "\n"

ASS = (
    """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080

"""
    + ASS_FORMAT
    + """Style: Dubtitles,Trebuchet MS,63,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,-1,0,0,0,100,100,0,0,1,2.9,1,2,10,10,49,1
Style: Sign,Arial,40,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,8,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
Dialogue: 0,0:00:01.00,0:00:02.00,Dubtitles,,0,0,0,,Hello there.
Dialogue: 0,0:00:02.00,0:00:03.00,Sign,,0,0,0,,{\\pos(10,10)}Sign
"""
)


def _write(tmp_path, text=ASS):
    p = tmp_path / "ep.ass"
    p.write_text(text, encoding="utf-8")
    return p


def _style_line(path, name="Dubtitles"):
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("Style: " + name + ","):
            return line
    raise AssertionError("style not found")


def _fields(line):
    return dict(zip(STYLE_FIELDS.split(", "), [v.strip() for v in line.split(":", 1)[1].split(",")]))


def test_style_rewrite_changes_only_the_dubtitles_line(tmp_path):
    p = _write(tmp_path)
    before = p.read_text(encoding="utf-8").splitlines()
    lines, changed, found = dialogue_style.rewrite(str(p), play_y=1080)
    assert found is True
    assert changed
    after = "".join(lines).splitlines()

    assert _fields(_style_line(p))["Fontsize"] == "63"
    dub = _fields([x for x in after if x.startswith("Style: Dubtitles,")][0])
    assert dub["Fontname"] == "Arial"
    assert dub["Fontsize"] == "52"
    assert dub["MarginV"] == "60"
    assert dub["Outline"] == "2.5"
    assert dub["Shadow"] == "0.8"
    assert dub["Alignment"] == "2"
    assert dub["Bold"] == "-1"

    sign_before = [x for x in before if x.startswith("Style: Sign,")][0]
    sign_after = [x for x in after if x.startswith("Style: Sign,")][0]
    assert sign_after == sign_before
    assert [x for x in after if not x.startswith("Style: Dubtitles,")] == [
        x for x in before if not x.startswith("Style: Dubtitles,")
    ]


def test_style_rewrite_preserves_a_sourced_font(tmp_path):
    text = ASS.replace("Style: Dubtitles,Trebuchet MS,63", "Style: Dubtitles,WildWords,63")
    p = _write(tmp_path, text)
    lines, _changed, found = dialogue_style.rewrite(str(p), play_y=1080)
    assert found is True
    dub = _fields([x for x in lines if x.startswith("Style: Dubtitles,")][0])
    assert dub["Fontname"] == "WildWords"
    assert dub["Fontsize"] == "52"


def test_style_rewrite_is_a_no_op_when_already_current(tmp_path):
    p = _write(tmp_path)
    lines, _changed, _found = dialogue_style.rewrite(str(p), play_y=1080)
    p.write_text("".join(lines), encoding="utf-8")
    _lines, changed, found = dialogue_style.rewrite(str(p), play_y=1080)
    assert found is True
    assert changed == []


def test_a_signs_only_script_has_no_style_to_change(tmp_path):
    text = ASS.replace("Style: Dubtitles,Trebuchet MS,63", "Style: Dialogue,Trebuchet MS,63")
    p = _write(tmp_path, text)
    lines, changed, found = dialogue_style.rewrite(str(p), play_y=1080)
    assert found is False
    assert changed == []
    assert "".join(lines) == p.read_text(encoding="utf-8")


def test_apply_style_stamps_once_per_epoch(tmp_path, monkeypatch):
    stem = str(tmp_path / "Show" / "ep01")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    path = stem + ".eng.dubtitles.ass"
    with open(path, "w", encoding="utf-8") as f:
        f.write(ASS)

    first = presentation.apply_style(stem)
    assert first["outcome"] == "restyled", first
    assert presentation.style_is_stale(stem) is False

    second = presentation.apply_style(stem)
    assert second["outcome"] == "no-op"
    assert second.get("stamp_current") is True

    monkeypatch.setattr(dialogue_style, "STYLE_EPOCH", dialogue_style.STYLE_EPOCH + 1)
    assert presentation.style_is_stale(stem) is True
    third = presentation.apply_style(stem)
    assert third["outcome"] == "no-op"  # already at the wanted metrics
    assert presentation.style_is_stale(stem) is False


def test_apply_style_skips_an_srt(tmp_path):
    stem = str(tmp_path / "Show" / "ep02")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    with open(stem + ".eng.dubtitles.srt", "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:02,000\nHello\n\n")
    assert presentation.apply_style(stem)["outcome"] == "srt"
