"""The word and phrase lists in the repo's data/ folder (see data/README.md).

Each file is the only copy. A missing or empty one is a broken install, so it stops the program by
name: a list that quietly fell back to an old copy in the code would hide every later edit."""

from pathlib import Path

DATA_DIR = Path(__file__).resolve().parents[2] / "data"  # found from the code, not the working directory


def read_list(name: str) -> list[str]:
    """The entries of ``data/<name>``: one per line, blank lines and ``#`` comment lines skipped."""
    path = DATA_DIR / name
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as e:
        raise RuntimeError(f"{path} cannot be read ({e.strerror}): the repo and the image ship it; restore the file") from e
    entries = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("#")]
    if not entries:
        raise RuntimeError(f"{path} has no entries: the repo and the image ship a filled one; restore the file")
    return entries
