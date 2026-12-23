"""One advisory lock per glossary file (<glossary>.lock, flock): overlapping stages skip with a log line instead of losing each
other's updates. Real threads and a real second process; no network."""

import json
import os
import subprocess
import sys
import threading

import pytest

from dubtitlerr.glossary import glossary_lock


def write(path, **extra):
    doc = {"show": "S", "names": ["Zoro"], "phrases": [], "wiki": "https://x.fandom.com/api.php", **extra}
    path.write_text(json.dumps(doc))
    return str(path)


@pytest.fixture(autouse=True)
def short_wait(monkeypatch):
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0.2")
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT_INTERACTIVE", "0.2")


class Holder:
    """Holds a glossary's lock from another thread until released."""

    def __init__(self, path):
        self.path, self.held, self.release = path, threading.Event(), threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        with glossary_lock.locked(self.path, "holder") as ok:
            assert ok
            self.held.set()
            self.release.wait(10)

    def __enter__(self):
        self.thread.start()
        assert self.held.wait(5)
        return self

    def __exit__(self, *a):
        self.release.set()
        self.thread.join(5)


# ---- the lock itself ----------------------------------------------- ----


def test_a_second_holder_in_the_same_process_is_refused_and_says_so(tmp_path, capsys):
    path = write(tmp_path / "S.json")
    with Holder(path):
        with glossary_lock.locked(path, "verify") as ok:
            assert ok is False
    assert "glossary busy: verify skipped" in capsys.readouterr().out


def test_a_second_process_is_refused_and_the_lock_is_free_again_afterwards(tmp_path):
    path = write(tmp_path / "S.json")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        f"import sys, time; sys.path.insert(0, {root!r}); from dubtitlerr.glossary import glossary_lock\n"
        f"with glossary_lock.locked({path!r}, 'other') as ok:\n"
        "    print('held' if ok else 'busy', flush=True); time.sleep(3)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "held"
        with glossary_lock.locked(path, "verify") as ok:
            assert ok is False
    finally:
        proc.kill()
        proc.wait()
    with glossary_lock.locked(path, "verify") as ok:  # the OS released it with the process
        assert ok is True


def test_the_lock_is_released_on_exit_even_after_an_exception(tmp_path):
    path = write(tmp_path / "S.json")
    with pytest.raises(RuntimeError):
        with glossary_lock.locked(path, "t"):
            raise RuntimeError("boom")
    with glossary_lock.locked(path, "t") as ok:
        assert ok is True


def test_a_short_wait_lets_a_just_finishing_holder_hand_over(tmp_path, monkeypatch):
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "3")
    path = write(tmp_path / "S.json")
    holder = Holder(path)
    holder.__enter__()
    threading.Timer(0.3, holder.release.set).start()
    with glossary_lock.locked(path, "verify") as ok:
        assert ok is True
    holder.thread.join(5)


def test_an_unlockable_location_does_not_block_the_stage(tmp_path):
    with glossary_lock.locked(str(tmp_path / "missing-dir" / "S.json"), "t") as ok:
        assert ok is True  # it could not write there either; the stage's own error handling applies


def test_the_wait_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv("GLOSSARY_LOCK_WAIT", raising=False)
    assert glossary_lock.wait_seconds() == 5.0
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "0")
    assert glossary_lock.wait_seconds() == 0.0
    monkeypatch.setenv("GLOSSARY_LOCK_WAIT", "soon")
    assert glossary_lock.wait_seconds() == 5.0
