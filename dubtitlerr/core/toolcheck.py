"""External tools and packages the pipeline needs, checked once instead of per episode.

Thirty-odd call sites look a binary up on PATH at the moment they need it, so a host that is
missing one fails inside a single episode and the failure can read as ordinary work ("nothing
mined", "no streams"). Measured 2026-12-20: a host without ffprobe made mine_glossary report
`probed 12 / mineable 0 -- NOTHING MINEABLE` for two shows that do carry subtitles, and both
stayed without a glossary until someone ran it by hand and read the warning.

Tiers, because the requirements are not equally strict:

  REQUIRED  ffmpeg, ffprobe, mkvmerge — the binary cannot be produced or delivered without
            them, so a container missing one should not start.
  OPTIONAL  bsdtar — only opens the .rar reference packs Jimaku ships (core/refs/acquire.py
            raises a scoped JimakuError per archive and moves on). Losing it costs those
            candidates, not the library: reported, never fatal.
            tesseract — reads picture-based subtitles (core/picture_subs.py). Without it those
            episodes are treated as having no subtitles.

  the word list  (glossary.WORDLIST_PATH, apt wamerican) — the name guards tell ordinary words
            from names with it.

  REQUIRED_MODULES  jellyfish — a declared dependency (pyproject: jellyfish>=1.0, pinned in
            the Dockerfile), so its absence is a broken install rather than a choice. The
            import is guarded in glossary.py, which means a missing package silently drops
            the phonetic tier and every far mishear (Spondum -> Spandam) goes uncorrected.

The container image installs all of it (Dockerfile: ffmpeg, mkvtoolnix, libarchive-tools,
tesseract-ocr, jellyfish). A host install needs the same; this module only says which piece is missing.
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
    "tesseract": "reading picture-based subtitles (tesseract-ocr); those episodes get no signs and no repair reference",
}
TOOLS: dict[str, str] = {**REQUIRED, **OPTIONAL}

# Declared dependencies whose absence is swallowed by a guarded import somewhere in the tree.
# glossary.py wraps `import jellyfish` in try/except, so without the package the phonetic name
# tier stops running and nothing in the log says so: a name that only matches by sound is never
# corrected. It is in pyproject and pinned in the image, so a tree without it is misbuilt.
REQUIRED_MODULES: dict[str, str] = {
    "jellyfish": "phonetic name matching in the glossary tier (declared in pyproject.toml)",
}
OPTIONAL_MODULES: dict[str, str] = {}


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):  # a broken parent package must read as absent, not crash
        return False


def missing_modules(mods: dict[str, str] | None = None) -> dict[str, str]:
    """Importable packages that are not installed, mapped to what is lost.

    Defaults to the optional tier; pass REQUIRED_MODULES to ask the question that blocks boot.
    """
    wanted = OPTIONAL_MODULES if mods is None else mods
    return {name: why for name, why in wanted.items() if not _has_module(name)}


def missing_tools(tools: dict[str, str] | None = None) -> dict[str, str]:
    """The tools that are not on PATH, mapped to what breaks without them."""
    wanted = TOOLS if tools is None else tools
    return {name: why for name, why in wanted.items() if shutil.which(name) is None}


def missing_wordlist() -> dict[str, str]:
    """The English word list, when it cannot be used, mapped to what breaks without it."""
    from dubtitlerr.glossary import glossary

    try:
        glossary.ordinary_words()
    except RuntimeError as e:
        return {"word list": f"telling names from ordinary words. {e}"}
    return {}


def describe(missing: dict[str, str]) -> str:
    """One line per missing entry: `ffprobe: reading a video's stream ...`."""
    return "\n".join(f"  {name}: {why}" for name, why in sorted(missing.items()))


def require(tools: dict[str, str] | None = None) -> None:
    """Raise RuntimeError naming every missing REQUIRED tool or package."""
    missing = missing_tools(REQUIRED if tools is None else tools)
    if missing:
        raise RuntimeError(
            "missing external tool(s):\n"
            f"{describe(missing)}\n"
            "  The container image installs these (Dockerfile: ffmpeg, mkvtoolnix, "
            "libarchive-tools, tesseract-ocr). On a host install, install the same packages or put a static "
            "build on PATH."
        )
    missing_pkgs = missing_modules(REQUIRED_MODULES)
    if missing_pkgs:
        raise RuntimeError(
            "missing required package(s):\n"
            f"{describe(missing_pkgs)}\n"
            "  These are declared dependencies; `uv sync` (or the image) installs them."
        )


def main(argv: list[str] | None = None) -> int:
    """Exit 1 when a required tool or package is missing, naming it. Optional gaps only warn."""
    missing = missing_tools(REQUIRED)
    missing_pkgs = missing_modules(REQUIRED_MODULES)
    if not missing_pkgs:  # the glossary package needs them to import
        missing = {**missing, **missing_wordlist()}
    if missing or missing_pkgs:
        lines = ["boot check: missing REQUIRED component(s):"]
        if missing:
            lines.append(describe(missing))
        if missing_pkgs:
            lines.append(describe(missing_pkgs))
        lines.append("  The image installs these; a host without them fails one episode at a time instead.")
        print("\n".join(lines), file=sys.stderr)
        return 1
    lines = []
    optional = missing_tools(OPTIONAL)
    if optional:
        lines.append("optional tool(s) absent, related work will be skipped:")
        lines.append(describe(optional))
    optional_pkgs = missing_modules()
    if optional_pkgs:
        lines.append("optional capability absent, matching will be narrower:")
        lines.append(describe(optional_pkgs))
    if lines:
        print("boot check: " + "\n".join(lines), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
