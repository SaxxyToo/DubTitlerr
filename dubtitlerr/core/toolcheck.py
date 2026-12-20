"""External tools the pipeline shells out to, checked once instead of per episode.

Thirty-odd call sites look a binary up on PATH at the moment they need it, so a host that is
missing one fails inside a single episode and the failure can read as ordinary work ("nothing
mined", "no streams"). Measured 2026-12-20: a host without ffprobe made mine_glossary report
`probed 12 / mineable 0 -- NOTHING MINEABLE` for two shows that do carry subtitle tracks, and
both stayed without a glossary until someone ran it by hand and read the warning.

Two tiers, because the four tools are not equally load-bearing:

  REQUIRED  ffmpeg, ffprobe, mkvmerge -- without any of these the pipeline cannot produce or
            deliver a file at all, so a container missing one should not start.
  OPTIONAL  bsdtar -- only opens the .rar reference packs Jimaku ships (core/refs/acquire.py
            raises a scoped JimakuError per archive and moves on). Losing it costs those
            candidates, not the library, so it is reported and never blocks boot.

The container image installs all four (Dockerfile: ffmpeg, mkvtoolnix, libarchive-tools).
A host install needs the same packages; this module only says which one is missing.
"""

from __future__ import annotations

import shutil
import sys

# name -> what breaks without it. Kept short: the message is read at boot, in a log.
REQUIRED: dict[str, str] = {
    "ffmpeg": "audio extraction and the transcription input",
    "ffprobe": "reading a video's stream and subtitle information",
    "mkvmerge": "the merge stage (mkvtoolnix) that writes the final file",
}
OPTIONAL: dict[str, str] = {
    "bsdtar": "opening the .rar reference packs Jimaku ships (libarchive-tools); those candidates are skipped",
}
TOOLS: dict[str, str] = {**REQUIRED, **OPTIONAL}


def missing_tools(tools: dict[str, str] | None = None) -> dict[str, str]:
    """The tools that are not on PATH, mapped to what breaks without them."""
    wanted = TOOLS if tools is None else tools
    return {name: why for name, why in wanted.items() if shutil.which(name) is None}


def describe(missing: dict[str, str]) -> str:
    """One line per missing tool: `ffprobe: reading a video's stream ...`."""
    return "\n".join(f"  {name}: {why}" for name, why in sorted(missing.items()))


def require(tools: dict[str, str] | None = None) -> None:
    """Raise RuntimeError naming every missing REQUIRED tool. Use where a caller can abort loudly."""
    missing = missing_tools(REQUIRED if tools is None else tools)
    if missing:
        raise RuntimeError(
            "missing external tool(s):\n"
            f"{describe(missing)}\n"
            "  The container image installs these (Dockerfile: ffmpeg, mkvtoolnix, "
            "libarchive-tools). On a host install, install the same packages or put a static "
            "build on PATH."
        )


def main(argv: list[str] | None = None) -> int:
    """Exit 1 when a required tool is missing, naming it; warn about optional ones and pass."""
    missing = missing_tools(REQUIRED)
    if missing:
        print(
            "boot check: missing REQUIRED external tool(s):\n"
            f"{describe(missing)}\n"
            "  The image installs these; a host without them fails one episode at a time instead.",
            file=sys.stderr,
        )
        return 1
    optional = missing_tools(OPTIONAL)
    if optional:
        print(
            "boot check: optional tool(s) absent, related work will be skipped:\n" + describe(optional),
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
