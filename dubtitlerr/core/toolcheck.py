"""External tools the pipeline shells out to, checked once instead of per episode.

Thirty-odd call sites look a binary up on PATH at the moment they need it, so a host that is
missing one fails inside a single episode and the failure can read as ordinary work ("nothing
mined", "no streams"). Measured 2026-12-20: a host without ffprobe made mine_glossary report
`probed 12 / mineable 0 -- NOTHING MINEABLE` for two shows that do carry subtitle tracks, and
both stayed without a glossary until someone ran it by hand and read the warning.

The container image installs every tool below (Dockerfile: ffmpeg, mkvtoolnix, libarchive-tools).
A host install needs the same packages; this module only tells you which one is missing.
"""

from __future__ import annotations

import shutil
import sys

# name -> what breaks without it. Kept short: the message is read at boot, in a log.
TOOLS: dict[str, str] = {
    "ffmpeg": "audio extraction and the transcription input",
    "ffprobe": "reading a video's stream and subtitle information",
    "mkvmerge": "the merge stage (mkvtoolnix) that writes the final file",
    "bsdtar": "opening the .rar reference packs Jimaku ships (libarchive-tools)",
}


def missing_tools(tools: dict[str, str] | None = None) -> dict[str, str]:
    """The tools that are not on PATH, mapped to what breaks without them."""
    wanted = TOOLS if tools is None else tools
    return {name: why for name, why in wanted.items() if shutil.which(name) is None}


def describe(missing: dict[str, str]) -> str:
    """One line per missing tool: `ffprobe -- reading a video's stream ...`."""
    return "\n".join(f"  {name}: {why}" for name, why in sorted(missing.items()))


def require(tools: dict[str, str] | None = None) -> None:
    """Raise RuntimeError naming every missing tool. Use where a caller can abort loudly."""
    missing = missing_tools(tools)
    if missing:
        raise RuntimeError(
            "missing external tool(s):\n"
            f"{describe(missing)}\n"
            "  The container image installs these (Dockerfile: ffmpeg, mkvtoolnix, "
            "libarchive-tools). On a host install, install the same packages or put a static "
            "build on PATH."
        )


def main(argv: list[str] | None = None) -> int:
    """Exit 1 when any tool is missing, printing which. Silent when everything is present."""
    missing = missing_tools()
    if not missing:
        return 0
    print(
        "boot check: missing external tool(s):\n"
        f"{describe(missing)}\n"
        "  The image installs these; a host without them fails one episode at a time instead.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
