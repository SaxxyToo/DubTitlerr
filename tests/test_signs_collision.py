"""Tests for tools/signs_collision.py: the box arithmetic and what counts as a sign.

The tool decides whether the collision pass is worth writing, so its two failure modes are
pinned here: a substring test for a drawing that also matches ``\\pos`` (which made the first
version count zero signs), and box arithmetic that does not match what the renderer does.
"""

import os
import sys

import pysubs2

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from tools import signs_collision as sc


def subs(sign_text=r"{\an2\pos(960,930)\fs80}sign", sign_style="Signs", card_text="Dub line"):
    s = pysubs2.SSAFile()
    s.info["PlayResX"], s.info["PlayResY"] = "1920", "1080"
    s.styles["Dubtitles"] = pysubs2.SSAStyle(fontsize=52, marginv=60, alignment=2)
    s.styles["Signs"] = pysubs2.SSAStyle()
    s.append(pysubs2.SSAEvent(start=0, end=1000, style=sign_style, text=sign_text))
    s.append(pysubs2.SSAEvent(start=0, end=1000, style="Dubtitles", text=card_text))
    return s


def test_drawing_test_does_not_match_pos():
    assert sc._DRAWING.search(r"{\p1}m 0 0 l 10 0 10 10}")
    assert not sc._DRAWING.search(r"{\pos(960,930)\fs80}sign")


def test_box_for_a_bottom_anchored_sign():
    s = subs()
    sign = s.events[0]
    top, bottom = sc.box(s, sign, 1080)
    assert bottom == 930  # \an2 anchors the box's bottom on the \pos y
    assert top == 930 - 80 * 1.2


def test_box_for_a_two_line_card():
    s = subs(card_text=r"one\Ntwo")
    card = s.events[1]
    top, bottom = sc.box(s, card, 1080)
    assert bottom == 1080 - 60
    assert top == bottom - 52 * 1.2 * 2


def test_a_bottom_sign_on_a_two_line_card_is_a_collision():
    # A two-line card reaches up into the sign's box; a one-line card sits below it.
    assert sc.collision_count(subs(card_text=r"one\Ntwo"))["collisions"] == 1
    assert sc.collision_count(subs())["collisions"] == 0


def test_a_top_sign_is_not():
    assert sc.collision_count(subs(sign_text=r"{\an8\pos(960,90)\fs80}sign"))["collisions"] == 0


def test_a_drawing_is_not_a_sign():
    drawing = subs(sign_text=r"{\p1\pos(960,930)}m 0 0 l 10 0 10 10")
    assert sc.collision_count(drawing)["signs"] == 0


def test_a_sign_at_another_time_is_not():
    s = subs()
    s.events[0].start, s.events[0].end = 5000, 6000
    assert sc.collision_count(s)["collisions"] == 0
