"""A REAL SIGKILL (sent by the parent, no cleanup of any kind) in the middle of glossary_acquire: tier C pairs and tier B picks.

The earlier kill test exits from inside the fake backend; this one kills the whole process from outside while it is working, at
a point chosen by how many results are already durable. Resumed output must equal an uninterrupted run's, for a dry run and for
--apply, and only the unfinished calls may be asked again.

The kill point is a test-owned barrier, not a race. The fake backend signals READY on entry to call ``wanted + 1`` -- which
only happens AFTER call ``wanted`` has returned and its result has been journaled -- and then blocks until the test releases
it. The parent can be descheduled for minutes between observing durability and sending SIGKILL and the kill still lands at the
same logical point (#229: on a loaded CI runner the old poll-then-kill let the child finish all remaining calls first, so
``left == TOTAL`` and the assertion failed).
"""

import json
import os
import random
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from test_resumable_acquire import PAIRS, build_show, last_json

from dubtitlerr.glossary import glossary_acquire as ga

ROOT = Path(__file__).resolve().parents[1]
TIER_B = ["Kasumi", "Tsunari"]
EXTRA = [f"I saw {t} {w}." for t in TIER_B for w in ("walk", "again", "thrice")] * 3
TOTAL = len(PAIRS) + len(TIER_B)  # five tier-C pairs, then two tier-B picks

RUNNER = r"""
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from dubtitlerr.glossary import glossary_acquire as ga, glossary_verify as gv
gloss, show_dir, apply, delay = sys.argv[2], sys.argv[3], sys.argv[4] == "apply", float(sys.argv[5])
pause_at, ready_path = int(sys.argv[6]), sys.argv[7]
TITLES = __TITLES__
gv.VERIFY_BACKEND = "llamacpp"; gv.BACKEND_PROBLEM = ""
gv.backend_problem = lambda backend=None: ""
gv.resolve_wiki = lambda *a, **k: "https://x/api.php"
gv.fetch_titles = lambda *a, **k: TITLES
gv.candidates = lambda term, titles, k=6: ["Misty"]
n = {"calls": 0}
def answer(reply):
    def llm(prompt, **kw):
        n["calls"] += 1
        if n["calls"] == pause_at:
            # Call ``pause_at - 1`` has already returned and its journal line is durable:
            # every prior result is on disk, and nothing after this point can be written
            # until the parent kills us. Signal entry, then block on the test's barrier.
            with open(ready_path + ".tmp", "w") as f:
                json.dump({"pid": os.getpid(), "calls": n["calls"]}, f)
            os.replace(ready_path + ".tmp", ready_path)
            deadline = time.time() + 120
            while time.time() < deadline and not os.path.exists(ready_path + ".go"):
                time.sleep(0.05)
            if not os.path.exists(ready_path + ".go"):
                sys.exit(97)  # a broken barrier must fail the test, not hang it
        time.sleep(delay)  # work in flight: this is where the parent's SIGKILL lands
        return json.dumps(reply)
    return llm
ga.llm_chat = answer({"same_entity": True, "confidence": "high"})          # tier C: the pair merge
gv.llm_chat = answer({"canonical": "Misty", "confidence": "high"})          # tier B: the per-term pick
rep = ga.acquire(gloss, show_dir, apply=apply)
print(json.dumps({"report": rep, "calls": n["calls"]}, sort_keys=True, default=str))
""".replace("__TITLES__", repr([c for _, c in PAIRS] + ["Misty"]))


def start(d, gloss, apply, delay, pause_at=0, ready_path=""):
    script = d / "runner.py"
    script.write_text(RUNNER)
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    env.pop("ACQUIRE_NO_CACHE", None)
    return subprocess.Popen(
        [
            sys.executable,
            str(script),
            str(ROOT),
            str(gloss),
            str(d),
            "apply" if apply else "dry",
            str(delay),
            str(pause_at),
            str(ready_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        # Its own session/process group: killpg reaches any helper the child spawned and
        # can never target an unrelated process by name.
        start_new_session=True,
    )


def durable(gloss):
    p = Path(str(gloss)[:-5] + ".acquire.journal.jsonl")
    return len(p.read_text().splitlines()) if p.exists() else 0


def _kill_group(proc):
    if proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=30)


def _diagnostics(proc, ready_path):
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass
    out = err = ""
    if proc.stdout is not None:
        out = proc.stdout.read()[-2000:]
        err = proc.stderr.read()[-2000:]
    return f"ready_file={os.path.exists(ready_path)} rc={proc.returncode} stdout={out!r} stderr={err!r}"


def kill_at_barrier(proc, gloss, ready_path, wanted, timeout=60):
    """SIGKILL ``proc`` once the child reports it is blocked at the barrier entry.

    Bounded wait on the barrier marker; the child writes it from inside the (wanted + 1)-th
    fake LLM call, so ``wanted`` results are durable by construction and the remaining
    calls cannot finish. Any other outcome is a test failure with diagnostics, never a
    silent flake."""
    end = time.time() + timeout
    while time.time() < end:
        if os.path.exists(ready_path):
            break
        if proc.poll() is not None:
            raise AssertionError(f"the run exited before the barrier: {_diagnostics(proc, ready_path)}")
        time.sleep(0.01)
    else:
        _kill_group(proc)
        raise AssertionError(f"never reached the barrier: {_diagnostics(proc, ready_path)}")
    marker = json.loads(Path(ready_path).read_text())
    assert marker["pid"] == proc.pid, f"barrier belongs to another process: {marker}"
    assert proc.poll() is None, f"the worker was not alive at the barrier: {_diagnostics(proc, ready_path)}"
    left = durable(gloss)
    assert left >= wanted, f"barrier entered before {wanted} results were durable (left={left})"
    assert proc.poll() is None, "the worker died before the kill"
    os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(timeout=30)
    return left


@pytest.mark.parametrize("apply", [False, True])
def test_a_real_sigkill_in_tier_c_and_tier_b_then_a_restart_equals_an_uninterrupted_run(tmp_path, apply):
    clean = build_show(tmp_path / "clean", extra=EXTRA)
    proc = start(clean.parent, clean, apply, 0)
    out, err = proc.communicate(timeout=120)
    assert proc.returncode == 0, err
    clean_out = last_json(type("P", (), {"stdout": out}), clean.parent)
    assert clean_out["calls"] == TOTAL
    rng = random.Random(20261011)
    # one kill inside the pairs (random), one right after the last pair, one inside tier B
    for trial, wanted in enumerate([rng.randint(1, len(PAIRS) - 1), len(PAIRS), len(PAIRS) + 1]):
        d = tmp_path / f"trial{trial}"
        gloss = build_show(d, extra=EXTRA)
        ready = d / "barrier.json"
        proc = start(d, gloss, apply, 0.3, pause_at=wanted + 1, ready_path=ready)
        try:
            left = kill_at_barrier(proc, gloss, ready, wanted)
        finally:
            if proc.poll() is None:
                _kill_group(proc)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
        assert proc.returncode == -signal.SIGKILL
        assert left == wanted, f"killed with {left} of {TOTAL} results durable, wanted {wanted}"
        assert left < TOTAL
        if wanted < len(PAIRS):  # killed inside the pairs: the end-of-run pair cache was never written, only the journal has them
            assert not Path(ga.acquire_cache.path_for(str(gloss))).exists()
        resumed = start(d, gloss, apply, 0)
        out, err = resumed.communicate(timeout=120)
        assert resumed.returncode == 0, err
        got = last_json(type("P", (), {"stdout": out}), d)
        assert got["calls"] == TOTAL - left, "only the results that were not durable are asked again"
        assert got["report"] == clean_out["report"], f"trial {trial}: report differs from an uninterrupted run"
        assert gloss.read_bytes() == clean.read_bytes(), f"trial {trial}: glossary differs from an uninterrupted run"
