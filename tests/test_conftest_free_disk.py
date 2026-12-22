import os

from dubtitlerr.pipeline import mux

REAL_FREE_BYTES = mux._free_bytes  # imported before any fixture replaces it


def test_the_suite_never_depends_on_the_hosts_free_disk(tmp_path):
    assert mux.has_room(mux._free_bytes(str(tmp_path / "ep.mkv")), 1 << 40)


def test_free_bytes_reads_the_disk_that_holds_the_file(tmp_path, monkeypatch):
    class Disk:
        f_bavail, f_frsize = 7, 4096

    asked = []
    monkeypatch.setattr(os, "statvfs", lambda path: asked.append(path) or Disk)
    assert REAL_FREE_BYTES(str(tmp_path / "ep.mkv")) == 7 * 4096
    assert asked == [str(tmp_path)]
