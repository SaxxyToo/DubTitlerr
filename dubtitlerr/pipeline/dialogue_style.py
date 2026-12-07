#!/usr/bin/env python3
"""Dialogue style metrics and the style-only ASS rewrite.

The dialogue style used to be computed inline in ``dub_signs_merge.build``. That made
every style change a merge-stage change: `mux` skips an episode whose delivery stamp is
current, so a font-size or margin fix could only reach the library through a full
re-merge (``tools/reopen_for_signs.py``). This module is the single source of the
metrics and a byte-preserving rewriter for the one ``Style: Dubtitles`` line, so a
restyle is one in-place pass per episode and every other style, font, sign and karaoke
byte is untouched.

Stdlib only: it sits on the presentation sweep path, which must not import pysubs2.
"""

from __future__ import annotations

from dubtitlerr.core.atomic_file import MODE_KEEP, atomic_write

DEFAULT_FONT = "Arial"
LEGACY_DEFAULT_FONT = "Trebuchet MS"
STYLE_NAME = "Dubtitles"
# The behaviour stamp for the style-only pass: bump when the metrics change, so every
# delivered .ass is restyled exactly once. Independent of TEXT_VERSION/PRESENTATION_EPOCH
# because this pass changes presentation bytes, not words or card structure.
STYLE_EPOCH = 2  # 2 = 52px / 2.5 outline / 0.8 translucent shadow
STAMP_KIND = "dialogue-style"


def _num(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".") or "0"


def metrics(play_y: float | int | None) -> dict[str, str]:
    """The house dialogue metrics for a PlayRes canvas, as ASS field strings.

    At 1080p: 52 px, MarginV 60 px (5.6%), outline 2.5, shadow 0.8 at 50% opacity.
    The size is chosen so a 42-character Arial line fits inside BBC's 68% width
    budget, instead of the old /17 that pushed it to ~80%.
    """
    play_y = float(play_y or 288)
    ref = play_y / 720
    size = max(round(32 * ref), round(play_y * 52 / 1080))
    return {
        "fontname": DEFAULT_FONT,
        "fontsize": str(size),
        "bold": "-1",
        "outline": _num(max(1.5 * ref, 2.5 * play_y / 1080)),
        "shadow": "0.8",
        "backcolour": "&H80000000",
        "alignment": "2",
        "marginv": str(max(round(10 * ref), round(play_y / 18))),
    }


def _section(line: str) -> str | None:
    stripped = line.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        return stripped[1:-1].strip().lower()
    return None


def _playres_y(lines: list[str]) -> float:
    for line in lines:
        stripped = line.strip()
        if stripped.lower().startswith("playresy:"):
            try:
                return float(stripped.split(":", 1)[1].strip())
            except ValueError:
                break
    return 288.0  # libass's fallback when a script declares no canvas


def _put(values: list[str], index: dict[str, int], changed: list[str], field: str, value: str) -> None:
    if field in index and values[index[field]] != value:
        changed.append(field)
        values[index[field]] = value


def rewrite(path: str, play_y: float | None = None) -> tuple[list[str], list[str], bool]:
    """Return ``(lines, changed_fields, found)`` with only ``Style: Dubtitles`` edited.

    Values are matched through the file's own ``Format:`` line, so field order is the
    file's, not ours. A sourced fansub font is preserved; only a missing or legacy
    default font becomes Arial. Passing ``play_y`` overrides the file's PlayResY.
    ``found`` is False when the file has no Dubtitles style (a signs-only track).
    """
    with open(path, encoding="utf-8", errors="replace", newline="") as f:
        lines = f.readlines()
    if play_y is None:
        play_y = _playres_y(lines)
    wanted = metrics(play_y)

    changed: list[str] = []
    found = False
    section = ""
    fmt: list[str] | None = None
    for i, raw in enumerate(lines):
        sec = _section(raw)
        if sec is not None:
            section = sec
            fmt = None
            continue
        if section != "v4+ styles":
            continue
        body = raw.rstrip("\r\n")
        ending = raw[len(raw.rstrip("\r\n")) :]
        stripped = body.strip()
        if fmt is None and stripped.lower().startswith("format:"):
            fmt = [part.strip().lower() for part in stripped.split(":", 1)[1].split(",")]
            continue
        if fmt is None or not stripped.lower().startswith("style:"):
            continue
        head, rest = body.split(":", 1)
        lead = rest[: len(rest) - len(rest.lstrip())]
        values = [part.strip() for part in rest.split(",")]
        if not values or values[0] != STYLE_NAME:
            continue
        found = True
        if len(values) != len(fmt):
            continue  # malformed line: leave it for the merge stage to rebuild
        index = {name: j for j, name in enumerate(fmt)}
        current_font = values[index["fontname"]] if "fontname" in index else ""
        if current_font in ("", LEGACY_DEFAULT_FONT):
            _put(values, index, changed, "fontname", wanted["fontname"])
        _put(values, index, changed, "fontsize", wanted["fontsize"])
        _put(values, index, changed, "outline", wanted["outline"])
        _put(values, index, changed, "shadow", wanted["shadow"])
        _put(values, index, changed, "backcolour", wanted["backcolour"])
        _put(values, index, changed, "marginv", wanted["marginv"])
        _put(values, index, changed, "alignment", wanted["alignment"])
        _put(values, index, changed, "bold", wanted["bold"])
        if changed:
            lines[i] = head + ":" + lead + ",".join(values) + ending
        break
    return lines, changed, found


def apply(path: str, dry_run: bool = False) -> tuple[dict, bool]:
    """Rewrite one .ass in place. Returns (report, changed)."""
    lines, changed, found = rewrite(path)
    if not found:
        return {"outcome": "no-style", "changed": []}, False
    if not changed:
        return {"outcome": "no-op", "changed": []}, False
    if dry_run:
        return {"outcome": "would-restyle", "changed": changed}, False
    atomic_write(path, lambda f: f.writelines(lines), mode=MODE_KEEP, newline="")
    return {"outcome": "restyled", "changed": changed}, True
