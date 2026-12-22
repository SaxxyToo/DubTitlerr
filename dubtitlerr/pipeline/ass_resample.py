#!/usr/bin/env python3
"""Resample an ASS/SSA script from one script resolution to another.

A signs/songs track and a dialogue track rarely agree on ``PlayResX/PlayResY``. The merge
reads each track in the space that track declares, so a sign authored at 1920x1080 and
merged into a base that declares 1280x720 lands at coordinates that are 1.5x too large --
``\\pos(960,930)`` on a 720-high canvas is off the bottom of the picture -- and its ``\\fs80``
renders 1.5x larger than the typesetter intended. This module puts every track into one
space first, so coordinates from different tracks can then be compared at all (dedupe by
position, collision against the dialogue band).

Ported from Subtitle Edit (SubtitleEdit/subtitleedit, MIT), whose resampler is the tested
reference for this transform:

  * ``src/libse/Common/AssaResampler.cs`` -- the override-tag passes: ``\\fs \\blur \\shad``
    scaled by height, ``\\pos \\org \\move \\clip \\iclip`` by their axes, and the ``\\p``
    drawing / vector-clip coordinate pairs.
  * ``src/ui/Features/Assa/AssaResolutionResampler/AssaResamplerHelper.cs`` -- the file-level
    pass (style scalars, PlayRes rewrite, ``ScaleDefaultFontSizes``), which Subtitle Edit
    keeps out of the tag code.
  * ``tests/libse/SubtitleFormats/Assa/ResamplerTest.cs`` -- 17 cases, mirrored one for one
    in ``tests/test_ass_resample.py``.

Deliberate differences from Subtitle Edit, each covered by a test:

  * ``\\bord`` and ``\\fsp`` are scaled too (height and width). Subtitle Edit scales the
    *style's* outline and spacing but not their inline tags; fansub signs carry ``\\bord``
    inline, and a resize that skips it leaves the sign with the wrong outline weight.
  * ``LayoutResX/LayoutResY`` are dropped when a script is resampled. They describe the
    space the styles were authored in, independent of PlayRes; keeping a stale value after
    the styles move would make libass apply the old space to the new numbers.

Known gaps, shared with Subtitle Edit and pinned by tests so a later fix has to say so:

  * the body of a ``\\t(...)`` transform is not walked, so an animated ``\\fs``/``\\blur``
    inside one keeps its authored value (tags inside ``\\t`` end at ``)``, not ``}``);
  * legacy ``\\be`` (blur edges) is not numeric-scaled.

Nothing here reads a file or touches the pipeline: it takes a ``pysubs2.SSAFile`` (or a
string) and returns it changed. Stdlib plus pysubs2, no ffmpeg.
"""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal

import pysubs2

# ASS's built-in script resolution: what a file declares when it declares nothing.
DEFAULT_WIDTH, DEFAULT_HEIGHT = 384, 288

# Subtitle Edit's threshold: a size at or below this in a header that declares no PlayRes is
# the built-in default (authored against 288 high), not a size anyone picked.
MAX_DEFAULT_FONT_SIZE = 25

_ONE_DECIMAL = Decimal("0.1")
_INTEGER = Decimal(1)

# Subtitle Edit's number class, kept as-is: it accepts a trailing '+' or '.'.
_NUMBER = r"[-+]?\d+(?:[.\d+]*)"

# Commands a drawing path can carry; every coordinate pair follows one of them.
_DRAW_CODES = frozenset("mnlbspc")


def playres(subs: pysubs2.SSAFile) -> tuple[int, int]:
    """The script's declared resolution, or ASS's 384x288 when the header declares none.

    Real files write ``PlayResX: 1920.0`` or pad it with spaces, so both are read as numbers.
    """

    def one(key: str, default: int) -> int:
        try:
            value = int(float(str(subs.info.get(key, default)).strip()))
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    return one("PlayResX", DEFAULT_WIDTH), one("PlayResY", DEFAULT_HEIGHT)


def _scale(source: Decimal, target: Decimal, value, places: int = 1) -> Decimal:
    """One value resampled, rounded the way .NET rounds (away from zero).

    One decimal place is Subtitle Edit's choice and keeps coordinates parity-clean. The
    border and spacing tags ask for three: a ``\\bord0.375`` rounded to one place loses a
    third of itself on a 720p resample and drifts again coming back.
    """
    if source == target:
        return Decimal(str(value))
    step = _ONE_DECIMAL if places == 1 else Decimal(1).scaleb(-places)
    return (Decimal(str(value)) * target / source).quantize(step, rounding=ROUND_HALF_UP)


def _fmt(value: Decimal) -> str:
    """Subtitle Edit prints coordinates with ``0.###``: no trailing zeros, no exponent."""
    text = format(value.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _axes(source: tuple[int, int], target: tuple[int, int]) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    return Decimal(source[0]), Decimal(target[0]), Decimal(source[1]), Decimal(target[1])


# --- the three tag families Subtitle Edit resamples ---------------------------


def _number_tag(text: str, tag: str, source_y: Decimal, target_y: Decimal, places: int = 1) -> str:
    """Scale one ``\\tagNN`` value (``\\fs``, ``\\blur``, ``\\shad``, ``\\bord``)."""

    pattern = re.compile(r"\\" + tag + r"(" + _NUMBER + r")(?=[}\\]|$)")

    def replace(match: re.Match[str]) -> str:
        if not _is_number(match.group(1)):  # "12..3": left as the release wrote it
            return match.group(0)
        return "\\" + tag + _fmt(_scale(source_y, target_y, match.group(1), places))

    return pattern.sub(replace, text)


def resample_font_tags(text: str, source: tuple[int, int], target: tuple[int, int]) -> str:
    """Scale the tags measured in script height: ``\\fs``, ``\\blur``, ``\\shad``.

    ``\\fscx``/``\\fscy`` are percentages and must not move.
    """
    _, _, source_h, target_h = _axes(source, target)
    for tag in ("fs", "blur", "shad"):
        text = _number_tag(text, tag, source_h, target_h)
    return text


def resample_border_tags(text: str, source: tuple[int, int], target: tuple[int, int]) -> str:
    """Scale ``\\bord`` by height and ``\\fsp`` by width. Not in Subtitle Edit; see the module docstring."""
    source_w, target_w, source_h, target_h = _axes(source, target)
    text = _number_tag(text, "bord", source_h, target_h, places=3)
    return _number_tag(text, "fsp", source_w, target_w, places=3)


def _coordinate_tag(text: str, tag: str, source: tuple[int, int], target: tuple[int, int]) -> str:
    """Scale a tag whose first four (or two) parameters are x,y pairs; later parameters stay.

    ``\\pos``/``\\org`` take two, ``\\clip``/``\\iclip``/``\\move`` take four, and ``\\move``
    may add two time parameters that are not coordinates (Subtitle Edit's "six parameters,
    four active" case).
    """
    source_w, target_w, source_h, target_h = _axes(source, target)
    pattern = re.compile(r"\\" + tag + r"\s*\(([^)]*)\)")
    allowed = {2} if tag in ("pos", "org") else {4, 6} if tag == "move" else {4}

    def scaled(index: int, raw: str) -> str:
        if index >= 4 or not _is_number(raw):
            return raw
        if index % 2 == 0:
            return _fmt(_scale(source_w, target_w, raw))
        return _fmt(_scale(source_h, target_h, raw))

    def rewrite(match: re.Match[str]) -> str:
        raw = [part.strip() for part in match.group(1).split(",")]
        if len(raw) not in allowed or not all(_is_number(part) for part in raw):
            return match.group(0)  # not the shape this tag is documented to take
        return "\\" + tag + "(" + ",".join(scaled(index, part) for index, part in enumerate(raw)) + ")"

    return pattern.sub(rewrite, text)


def _is_number(value: str) -> bool:
    try:
        Decimal(value)
    except (ValueError, ArithmeticError):
        return False
    return True


def resample_position_tags(text: str, source: tuple[int, int], target: tuple[int, int]) -> str:
    """Scale ``\\pos``, ``\\org``, ``\\move``, ``\\clip`` and ``\\iclip`` coordinates."""
    text = _coordinate_tag(text, "pos", source, target)
    text = _coordinate_tag(text, "org", source, target)
    text = _coordinate_tag(text, "move", source, target)
    text = _coordinate_tag(text, "clip", source, target)
    return _coordinate_tag(text, "iclip", source, target)


# --- drawings and vector clips ------------------------------------------------


def _scale_drawing(body: str, source: tuple[int, int], target: tuple[int, int]) -> str | None:
    """Rescale every x/y pair in a drawing body; ``None`` when the body is not ours to edit.

    The body is a command letter then coordinate pairs (``m 0 0 l 100 0 100 100``). A
    rect-form clip may prefix it with a comma (``1,m 0 0 ...``); anything with a different
    comma structure is left alone, as Subtitle Edit leaves it.
    """
    source_w, target_w, source_h, target_h = _axes(source, target)
    parts = body.split(",")
    prefix = ""
    if len(parts) == 1:
        tokens = parts[0].split()
    elif len(parts) == 2:
        prefix = parts[0].strip() + ","
        tokens = parts[1].split()
    else:
        return None

    out: list[str] = []
    want = "x"  # which axis the next number belongs to
    for token in tokens:
        if token in _DRAW_CODES:
            out.append(token)
            want = "x"
            continue
        if want == "x" and _is_number(token):
            out.append(_fmt(_scale(source_w, target_w, token)))
            want = "y"
        elif want == "y" and _is_number(token):
            out.append(_fmt(_scale(source_h, target_h, token)))
            want = "x"
        else:
            out.append(token)

    body_out = " ".join(out)
    return prefix + " " + body_out if prefix else body_out


def resample_drawing_tags(text: str, source: tuple[int, int], target: tuple[int, int]) -> str:
    """Scale vector-clip bodies and ``\\pN`` drawing blocks."""
    for tag in ("iclip", "clip"):
        pattern = re.compile(r"\\" + tag + r"\(")
        position = 0
        while True:
            match = pattern.search(text, position)
            if not match:
                break
            close = text.find(")", match.end())
            if close < 0:
                break
            before = text[: match.end()]
            body = text[match.end() : close]
            scaled = _scale_drawing(body, source, target)
            if scaled is None:
                position = match.end()
                continue
            text = before + scaled + text[close:]
            position = len(before) + len(scaled) + 1

    block = re.compile(r"\{[^{]*\\p[123456789][^}]*}")
    block_end = re.compile(r"\{[^{]*\\p0[^}]*}")
    position = 0
    while True:
        start = block.search(text, position)
        if not start:
            break
        close = block_end.search(text, start.end())
        end = close.start() if close else len(text)
        scaled = _scale_drawing(text[start.end() : end], source, target)
        if scaled is None:
            position = start.end()
            continue
        text = text[: start.end()] + scaled + text[end:]
        position = start.end() + len(scaled)
    return text


# --- composition -------------------------------------------------------------


def resample_text(text: str, source: tuple[int, int], target: tuple[int, int]) -> str:
    """Resample every tag in one event's text."""
    if not text or tuple(source) == tuple(target):
        return text
    text = resample_font_tags(text, source, target)
    text = resample_border_tags(text, source, target)
    text = resample_position_tags(text, source, target)
    return resample_drawing_tags(text, source, target)


def resample_style(style: pysubs2.SSAStyle, source: tuple[int, int], target: tuple[int, int]) -> None:
    """Scale a style's scalars: margins and spacing by width, font size and outline by height."""
    source_w, target_w, source_h, target_h = _axes(source, target)
    style.marginl = int(_scale(source_w, target_w, style.marginl).quantize(_INTEGER, rounding=ROUND_HALF_UP))
    style.marginr = int(_scale(source_w, target_w, style.marginr).quantize(_INTEGER, rounding=ROUND_HALF_UP))
    style.marginv = int(_scale(source_h, target_h, style.marginv).quantize(_INTEGER, rounding=ROUND_HALF_UP))
    style.fontsize = float(_scale(source_h, target_h, style.fontsize))
    style.outline = float(_scale(source_h, target_h, style.outline))
    style.shadow = float(_scale(source_h, target_h, style.shadow))
    style.spacing = float(_scale(source_w, target_w, style.spacing))


def resample_subs(subs: pysubs2.SSAFile, target: tuple[int, int]) -> dict:
    """Resample a whole script into ``target`` (PlayResX, PlayResY); returns what changed.

    The header is rewritten last, so a reader can tell a no-op from a real pass. ``LayoutResX``
    and ``LayoutResY`` are dropped: they describe the space the styles were authored in, and a
    stale value would make libass apply the old space to the new numbers.
    """
    source = playres(subs)
    target = (int(target[0]), int(target[1]))
    stats = {"source": source, "target": target, "resampled": False, "styles": 0, "events": 0}
    if source == target:
        return stats

    for style in subs.styles.values():
        resample_style(style, source, target)
        stats["styles"] += 1

    for event in subs.events:
        event.text = resample_text(event.text, source, target)
        stats["events"] += 1

    subs.info["PlayResX"] = str(target[0])
    subs.info["PlayResY"] = str(target[1])
    for key in ("LayoutResX", "LayoutResY"):
        subs.info.pop(key, None)
    stats["resampled"] = True
    return stats


def scale_default_font_sizes(subs: pysubs2.SSAFile, target_height: int) -> None:
    """Lift a header's default font sizes to the video's height (Subtitle Edit's rule).

    A script that declares no PlayRes was authored against ASS's 288-high default, where a
    20pt font is 7% of the picture -- and would shrink to 2% the moment PlayResY became 1080.
    Only sizes at or below ``MAX_DEFAULT_FONT_SIZE`` are lifted; a larger size is one someone
    chose, and margins, outline and shadow are never touched here.
    """
    if target_height <= 0:
        return
    for style in subs.styles.values():
        if 0 < style.fontsize <= MAX_DEFAULT_FONT_SIZE:
            style.fontsize = float(_scale(Decimal(DEFAULT_HEIGHT), Decimal(int(target_height)), style.fontsize))
