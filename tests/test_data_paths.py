"""data/ holds the only copy of each list, found from the code and never from the working directory."""

import re
from pathlib import Path

import pytest

from dubtitlerr.core import common, data_lists


def test_the_lists_are_found_from_the_code_and_documented():
    assert data_lists.DATA_DIR.is_absolute()
    files = {p.name for p in data_lists.DATA_DIR.glob("*.txt")}
    readme = (data_lists.DATA_DIR / "README.md").read_text(encoding="utf-8")
    assert files == set(re.findall(r"^\| `(\S+\.txt)`", readme, flags=re.M)), "every list has its row in data/README.md"
    for name in files:
        assert data_lists.read_list(name)


@pytest.mark.parametrize("content", [None, "", "# only a comment\n\n"])
def test_a_missing_or_empty_list_stops_with_its_name(monkeypatch, tmp_path, content):
    if content is not None:
        (tmp_path / "extras.txt").write_text(content)
    monkeypatch.setattr(data_lists, "DATA_DIR", tmp_path)
    with pytest.raises(RuntimeError, match="extras.txt"):
        data_lists.read_list("extras.txt")


def test_comments_and_blank_lines_are_not_entries(monkeypatch, tmp_path):
    (tmp_path / "x.txt").write_text("# a comment\n\nFoo bar\n  \n  Baz\n")
    monkeypatch.setattr(data_lists, "DATA_DIR", tmp_path)
    assert data_lists.read_list("x.txt") == ["Foo bar", "Baz"]


def test_the_shell_reads_the_same_extras_as_python():
    import subprocess

    root = Path(data_lists.DATA_DIR).parent
    out = subprocess.run(
        ["sh", "-c", '. "$1/shell/lib.sh"; extras_grep_pattern "$1/data/extras.txt"', "sh", str(root)],
        capture_output=True, text=True, check=True,
    ).stdout  # fmt: skip
    assert {x.lower() for x in out.strip("()").split("|")} == common.EXTRA_DIRS
