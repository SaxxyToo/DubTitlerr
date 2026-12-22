"""Unit tests for ass_resample.py: the ASS resolution resampler.

The first seventeen cases are Subtitle Edit's own resampler tests
(tests/libse/SubtitleFormats/Assa/ResamplerTest.cs, MIT), re-expressed against our
API so the port can be checked case for case. The rest are ours: the file-level
pass Subtitle Edit puts in a separate class (AssaResamplerHelper), the tags we
add on purpose, and the round trip that matters for a merge.
"""

import os
import re

import pysubs2
import pytest

from dubtitlerr.pipeline import ass_resample as r

X2 = ((100, 100), (200, 200))  # every axis doubles

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "artifacts")
_NUMBERS = re.compile(r"-?\d+(?:\.\d+)?")


# --- Subtitle Edit parity: font-scaled tags ----------------------------------


def test_font_tag_single():
    assert r.resample_font_tags(r"{\fs10}Hallo!", *X2) == r"{\fs20}Hallo!"


def test_font_tag_two_blocks():
    assert r.resample_font_tags(r"{\fs10}Hallo! {\fs20}Hallo!", *X2) == r"{\fs20}Hallo! {\fs40}Hallo!"


def test_font_tag_three_in_one_block():
    assert r.resample_font_tags(r"{\fs10\fs20\fs30}Hallo!", *X2) == r"{\fs20\fs40\fs60}Hallo!"


def test_blur_tag_rounds_to_one_decimal():
    assert r.resample_font_tags(r"{\blur1.111}Hallo!", *X2) == r"{\blur2.2}Hallo!"


def test_blur_tag_half_scale_rounds_away_from_zero():
    assert r.resample_font_tags(r"{\blur0.667}Hallo!", (1280, 720), (1920, 1080)) == r"{\blur1}Hallo!"


def test_scale_tags_are_not_numbers_and_stay_put():
    text = r"{\fscx110\fscy138}Hallo!"
    assert r.resample_font_tags(text, *X2) == text


# --- Subtitle Edit parity: positions ----------------------------------------


def test_pos_single():
    assert r.resample_position_tags(r"{\pos(10,20)}Hallo!", *X2) == r"{\pos(20,40)}Hallo!"


def test_pos_twice():
    assert r.resample_position_tags(r"{\pos(10,20)\pos(20,30)}Hallo!", *X2) == r"{\pos(20,40)\pos(40,60)}Hallo!"


def test_pos_negative():
    assert r.resample_position_tags(r"{\pos(-10,20)\pos(20,-30)}Hallo!", *X2) == r"{\pos(-20,40)\pos(40,-60)}Hallo!"


def test_pos_decimals_round_to_one_place():
    assert (
        r.resample_position_tags(r"{\pos(10.111,20.222)\pos(20.333,30.444)}Hallo!", *X2)
        == r"{\pos(20.2,40.4)\pos(40.7,60.9)}Hallo!"
    )


# --- Subtitle Edit parity: drawings and vector clips -----------------------


def test_vector_clip_drawing():
    assert r.resample_drawing_tags(r"{\iclip(m 0 0 l 100 0 100 100 0 100)}", *X2) == r"{\iclip(m 0 0 l 200 0 200 200 0 200)}"


def test_drawing_p1():
    assert r.resample_drawing_tags(r"{\p1}m 0 0 l 100 0 100 100 0 100{\p0}", *X2) == r"{\p1}m 0 0 l 200 0 200 200 0 200{\p0}"


def test_drawing_p2():
    assert r.resample_drawing_tags(r"{\p2}m 0 0 l 100 0 100 100 0 100{\p0}", *X2) == r"{\p2}m 0 0 l 200 0 200 200 0 200{\p0}"


def test_drawing_decimals():
    assert (
        r.resample_drawing_tags(r"{\p1}m 0 0 l 100.1 0.2 100 100 0 100{\p0}", *X2) == r"{\p1}m 0 0 l 200.2 0.4 200 200 0 200{\p0}"
    )


def test_drawing_keeps_other_tags_in_the_block():
    assert (
        r.resample_drawing_tags(r"{\p1\an7}m 0 0 l 100.1 0.2 100 100 0 100{\p0}", *X2)
        == r"{\p1\an7}m 0 0 l 200.2 0.4 200 200 0 200{\p0}"
    )


def test_drawing_unclosed_block_scales_to_the_end():
    assert (
        r.resample_drawing_tags(r"{\p1\an7}m 0 0 l 100.1 0.2 100 100 0 100", *X2) == r"{\p1\an7}m 0 0 l 200.2 0.4 200 200 0 200"
    )


def test_drawing_and_clip_in_one_line():
    text = "{\\an7\\p1}m 0 0 l 100 0 100 100 0 100{\\p0}\n{\\iclip(m 0 0 l 100 0 100 100 0 100)}"
    want = "{\\an7\\p1}m 0 0 l 200 0 200 200 0 200{\\p0}\n{\\iclip(m 0 0 l 200 0 200 200 0 200)}"
    assert r.resample_drawing_tags(text, *X2) == want


# --- ours: the rest of the tag vocabulary ----------------------------------


def test_move_four_parameters():
    assert r.resample_position_tags(r"{\move(10,11,20,21)}x", *X2) == r"{\move(20,22,40,42)}x"


def test_move_six_parameters_keeps_the_times():
    assert r.resample_position_tags(r"{\move(10,11,20,21,0,500)}x", *X2) == r"{\move(20,22,40,42,0,500)}x"


def test_org_and_rect_clip():
    assert r.resample_position_tags(r"{\org(5,6)\clip(0,0,100,100)}x", *X2) == r"{\org(10,12)\clip(0,0,200,200)}x"


def test_spaces_inside_tag_parameters():
    assert r.resample_position_tags(r"{\pos (10, 20)}x", *X2) == r"{\pos(20,40)}x"


def test_border_and_spacing_scale_with_the_font():
    # Not in Subtitle Edit's resampler: inline \bord and \fsp are how fansub signs
    # carry their outline and letter-spacing, so a resize that skips them leaves a
    # sign with the wrong weight. Ours, on purpose; see the module docstring.
    assert r.resample_text(r"{\bord2\fsp3}x", *X2) == r"{\bord4\fsp6}x"


def test_t_transform_body_is_left_alone():
    # Subtitle Edit does not walk into \t(...) either; pinned here as known debt so a
    # later change that does walk it has to say so.
    text = r"{\t(0,500,\fs120)}x"
    assert r.resample_text(text, *X2) == text


def test_legacy_be_blur_is_left_alone():
    # \be is the old blur-edges code; Subtitle Edit leaves it, so a test pins that here.
    text = r"{\be1}x"
    assert r.resample_text(text, *X2) == text


def test_resample_text_runs_every_family():
    text = r"{\fs10\pos(1,2)\clip(0,0,10,10)}x"
    assert r.resample_text(text, *X2) == r"{\fs20\pos(2,4)\clip(0,0,20,20)}x"


# --- ours: the file-level pass ----------------------------------------------


def subs(playres=(1920, 1080), fontsize=52.0, marginv=60, outline=2.5, shadow=0.8, spacing=0.0):
    s = pysubs2.SSAFile()
    s.info["PlayResX"] = str(playres[0])
    s.info["PlayResY"] = str(playres[1])
    s.styles["Dubtitles"] = pysubs2.SSAStyle(
        fontsize=fontsize, marginl=10, marginr=10, marginv=marginv, outline=outline, shadow=shadow, spacing=spacing
    )
    return s


def test_playres_reads_padded_and_decimal_headers():
    s = pysubs2.SSAFile()
    s.info["PlayResX"] = " 1920.0 "
    s.info["PlayResY"] = "1080.0"
    assert r.playres(s) == (1920, 1080)


def test_playres_reads_the_header():
    assert r.playres(subs((1280, 720))) == (1280, 720)


def test_playres_defaults_to_ass_384x288_when_absent():
    s = pysubs2.SSAFile()
    assert r.playres(s) == (384, 288)


def test_style_scalars_follow_their_axis():
    s = subs(playres=(1920, 1080), fontsize=52.0)
    r.resample_subs(s, (960, 540))
    st = s.styles["Dubtitles"]
    assert st.fontsize == 26.0  # height
    assert st.marginv == 30  # height
    assert st.marginl == 5  # width
    assert st.outline == pytest.approx(1.3)  # height, 1-decimal rounding as Subtitle Edit does
    assert st.shadow == pytest.approx(0.4)  # height


def test_playres_header_is_rewritten():
    s = subs()
    r.resample_subs(s, (1280, 720))
    assert (s.info["PlayResX"], s.info["PlayResY"]) == ("1280", "720")


def test_event_text_is_resampled():
    s = subs()
    s.events.append(pysubs2.SSAEvent(start=0, end=1000, style="Dubtitles", text=r"{\pos(960,930)\fs80}Sign"))
    r.resample_subs(s, (1280, 720))
    assert s.events[0].text == r"{\pos(640,620)\fs53.3}Sign"


def test_same_size_is_a_no_op():
    s = subs()
    s.events.append(pysubs2.SSAEvent(start=0, end=1000, style="Dubtitles", text=r"{\pos(960,930)}Sign"))
    before = (s.styles["Dubtitles"].fontsize, s.events[0].text)
    stats = r.resample_subs(s, (1920, 1080))
    assert (s.styles["Dubtitles"].fontsize, s.events[0].text) == before
    assert stats["resampled"] is False


def test_round_trip_returns_to_the_original_coordinates():
    s = subs()
    text = r"{\pos(960,930)\fs80\bord2}Sign"
    s.events.append(pysubs2.SSAEvent(start=0, end=1000, style="Dubtitles", text=text))
    r.resample_subs(s, (1280, 720))
    r.resample_subs(s, (1920, 1080))
    assert s.events[0].text == text


def test_scale_default_font_sizes_lifts_only_default_sizes():
    # A header with no PlayRes was authored against ASS's 288-high default, so a 20pt
    # font is 7% of the picture; Subtitle Edit lifts sizes <= 25 and touches nothing else.
    s = subs(playres=(384, 288), fontsize=20.0, marginv=10)
    del s.info["PlayResX"], s.info["PlayResY"]
    r.scale_default_font_sizes(s, 1080)
    assert s.styles["Dubtitles"].fontsize == 75.0
    assert s.styles["Dubtitles"].marginv == 10  # untouched, by design


def test_scale_default_font_sizes_leaves_a_chosen_size():
    s = subs(playres=(384, 288), fontsize=52.0, marginv=10)
    del s.info["PlayResX"], s.info["PlayResY"]
    r.scale_default_font_sizes(s, 1080)
    assert s.styles["Dubtitles"].fontsize == 52.0


# --- a real delivered file ----------------------------------------------------


def test_real_file_survives_a_round_trip():
    """505 events of real fansub signs: a 1920x1080 -> 1280x720 -> 1920x1080 trip must not
    change the shape of any line, and must not move a number by more than 1%.

    This is the check the merge depends on: a sign resampled into the video's space and then
    back should be the sign the typesetter wrote, not an approximation of it.
    """
    subs = pysubs2.load(os.path.join(FIXTURES, "toradora_s01e24_presentation.ass"))
    source = r.playres(subs)
    before = [event.text for event in subs.events]

    r.resample_subs(subs, (1280, 720))
    r.resample_subs(subs, source)
    after = [event.text for event in subs.events]

    assert len(after) == len(before) == 505
    shapes = [(a, b) for a, b in zip(before, after) if _NUMBERS.sub("#", a) != _NUMBERS.sub("#", b)]
    assert not shapes, f"tag structure changed: {shapes[:2]}"

    for old, new in zip(before, after):
        first = [float(n) for n in _NUMBERS.findall(old)]
        second = [float(n) for n in _NUMBERS.findall(new)]
        assert len(first) == len(second)
        for was, now in zip(first, second):
            assert abs(now - was) <= max(0.01 * abs(was), 0.01), (old, new)


def test_a_malformed_number_is_left_alone_and_the_rest_still_scales():
    text = r"{\fs12..3\blur1+2\fs20}hi"
    assert r.resample_font_tags(text, (640, 360), (1920, 1080)) == r"{\fs12..3\blur1+2\fs60}hi"
