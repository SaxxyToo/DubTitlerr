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

import importlib.util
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

# Python packages whose absence removes a capability instead of raising. jellyfish is imported
# inside a try/except in glossary.py: without it the phonetic name tier simply stops running,
# so a name that only matches by sound (Kraft/Kraftt, Fern/Ferne) is never corrected and nothing
# in the log says why. Same shape as a missing binary, one layer down.
OPTIONAL_MODULES: dict[str, str] = {
    "jellyfish": "phonetic name matching in the glossary tier (exact and fuzzy tiers still run)",
}


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # a broken parent package must read as absent, not crash
        return False


def missing_modules(mods: dict[str, str] | None = None) -> dict[str, str]:
    """Optional importable capabilities that are not installed, mapped to what is lost."""
    wanted = OPTIONAL_MODULES if mods is None else mods
    return {name: why for name, why in wanted.items() if not _has_module(name)}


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
    lines = []
    optional = missing_tools(OPTIONAL)
    if optional:
        lines.append("optional tool(s) absent, related work will be skipped:")
        lines.append(describe(optional))
    missing_mods = missing_modules()
    if missing_mods:
        lines.append("optional capability absent, matching will be narrower:")
        lines.append(describe(missing_mods))
    if lines:
        print("boot check: " + "\n".join(lines), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
