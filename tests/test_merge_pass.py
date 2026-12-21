"""[S-7] merge_pass.sh's fail-closed exit-code capture and final COMPLETE/INCOMPLETE
messaging (v0-2-0-hardening spec, Story S-7).

The per-stem loop is a pipe into `while` (`merge_pass.sh:46-73`), which runs in a
SUBSHELL under /bin/sh -- nothing incremented inside it survives past `done`. These
tests seed `.dubtitles.stages.json` sidecars directly (no real transcode/repair/mux
involved) and drive the real script end-to-end via subprocess, stubbing only the two
binary-presence checks (`mkvmerge`, which is not installed on this dev box) so the
script reaches its own logic instead of exiting at the FATAL guard."""

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys

import store_seed

from dubtitlerr.core import artifact_store, common
from dubtitlerr.pipeline import presentation

MERGE_PASS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "merge_pass.sh")


def _fake_bin(tmp_path, name):
    """A stub executable on PATH so merge_pass.sh's `command -v` guards pass."""
    bindir = tmp_path / "fakebin"
    bindir.mkdir(exist_ok=True)
    p = bindir / name
    p.write_text("#!/bin/sh\nexit 0\n")
    p.chmod(p.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return str(bindir)


def _run(tmp_path, root, extra_env=None):
    # merge_pass.sh guards check ffmpeg (line 16), mkvmerge (line 20), and pysubs2 import (line 24).
    # We stub the binaries; pysubs2 resolves via the real sys.path in CI.
    fakebin_mkvmerge = _fake_bin(tmp_path, "mkvmerge")
    fakebin_ffmpeg = _fake_bin(tmp_path, "ffmpeg")
    env = dict(os.environ)
    env["PATH"] = fakebin_mkvmerge + os.pathsep + fakebin_ffmpeg + os.pathsep + env["PATH"]
    env["MERGE_ROOTS"] = str(root)
    env["APP_DIR"] = os.path.dirname(MERGE_PASS)
    # These tests drive stage mechanics with stub subtitles, not dubtitle quality: the publish
    # gate has its own suite (tests/test_publish_gate.py) and a dedicated merge-pass test.
    env["PUBLISH_GATE"] = "0"
    env.update(extra_env or {})
    return subprocess.run(
        ["/bin/sh", MERGE_PASS],
        env=env,
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_zero_failed_stages_prints_exactly_merge_pass_complete(tmp_path, monkeypatch):
    root = tmp_path / "library"
    root.mkdir()
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    stem = str(root / "Show" / "ep01")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    common.write_stage(stem, "repair", "ok")
    common.write_stage(stem, "signs", "ok")
    common.write_stage(stem, "mux", "ok")

    res = _run(tmp_path, root)
    assert "MERGE PASS COMPLETE" in res.stdout, res.stdout + res.stderr
    assert "MERGE PASS INCOMPLETE" not in res.stdout


def test_one_failed_stage_of_two_episodes_prints_incomplete_with_count(tmp_path, monkeypatch):
    root = tmp_path / "library"
    root.mkdir()
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    ok_stem = str(root / "Show" / "ep01")
    bad_stem = str(root / "Show" / "ep02")
    os.makedirs(os.path.dirname(ok_stem), exist_ok=True)
    common.write_stage(ok_stem, "repair", "ok")
    common.write_stage(ok_stem, "signs", "ok")
    common.write_stage(ok_stem, "mux", "ok")
    common.write_stage(bad_stem, "repair", "backend-unreachable")

    res = _run(tmp_path, root)
    assert "MERGE PASS INCOMPLETE: 1 episodes with a failed stage" in res.stdout, res.stdout + res.stderr


def test_crashed_record_written_only_when_stage_left_none(tmp_path):
    """merge_pass.sh's inline python3 -c writes a 'crashed' record for rc!=0 ONLY when the
    stage itself left no record -- a stage that already recorded its own real outcome (e.g.
    repair.py writing 'no-reference' then exiting non-zero for an unrelated reason) must not
    be clobbered with a less informative 'crashed'."""
    stem = str(tmp_path / "ep")
    common.write_stage(stem, "repair", "no-reference")
    # simulate the exact guard merge_pass.sh runs after a non-zero rc
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; from dubtitlerr.core import common; s={stem!r}; "
            "sys.exit(0 if 'repair' in common.read_stages(s) else common.write_stage(s, 'repair', 'crashed', 'rc=1') or 1)",
        ],
        cwd=os.path.dirname(MERGE_PASS),
        check=False,
    )
    assert common.read_stages(stem)["repair"]["outcome"] == "no-reference"

    stem2 = str(tmp_path / "ep2")
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; from dubtitlerr.core import common; s={stem2!r}; "
            "sys.exit(0 if 'repair' in common.read_stages(s) else common.write_stage(s, 'repair', 'crashed', 'rc=1') or 1)",
        ],
        cwd=os.path.dirname(MERGE_PASS),
        check=False,
    )
    assert common.read_stages(stem2)["repair"]["outcome"] == "crashed"


def test_apostrophe_stem_records_real_crash_fallback(tmp_path, monkeypatch):
    root = tmp_path / "library"
    root.mkdir()
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    monkeypatch.setenv("OUTPUT_ROOT", "")

    stem = str(root / "JoJo's Bizarre Adventure" / "S01E01")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    for suffix in (".eng.dubtitles.ass.work", ".mkv"):
        with open(stem + suffix, "w"):
            pass

    _fake_bin(tmp_path, "ffmpeg")
    bindir = tmp_path / "fakebin"
    wrapper = bindir / "python3"
    wrapper.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        # The English-original gate must classify the fake mkv as a dub show (its real probe
        # cannot read fake bytes), exactly as test_gate_fix_merge's stub episodes do (#307
        # fails closed: an unclassifiable episode is skipped, never muxed).
        "  *dubtitlerr.pipeline.mux*--english-original*) echo dubbed; exit 1 ;;\n"
        "  *dubtitlerr.pipeline.mux*--apply*) exit 1 ;;\nesac\n"
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    res = _run(tmp_path, root)
    stages = common.read_stages(stem)
    record = stages.get("mux", {})
    output = res.stdout + res.stderr

    assert "SyntaxError" not in output, output
    assert record.get("outcome") == "crashed", (output, stages)
    assert record.get("detail") == "rc=1", (output, stages)
    assert common.failed_stage(stem) == "mux", stages
    assert "MERGE PASS INCOMPLETE" in res.stdout, output


# --- stage gating: a failed repair/signs must not be muxed -------------------------------
#
# These drive the real merge_pass.sh against a stub APP_DIR whose repair/signs/mux scripts
# log every call and record the stage outcome the env asks for. The real common.py is reached
# through PYTHONPATH, so stage records, failed_stage() and clear_stage() are the real ones.

_REPO = os.path.dirname(MERGE_PASS)

_STUB = """\
import os, sys
sys.path.insert(0, {repo!r})
# This stub shadows the packaged module; the app copy of common serves stage records.
from dubtitlerr.core import common
common.OUTPUT_ROOT = ""


def _stage():
    if "--delivered" in sys.argv:  # the real predicate, from the module mux.py exposes it in
        # Load the REAL mux from the repo: purge the app-bound package modules, then re-import
        # with the repo first on sys.path (this stub currently occupies the module name).
        for _k in [_k for _k in list(sys.modules) if _k == "dubtitlerr" or _k.startswith("dubtitlerr.")]:
            del sys.modules[_k]
        from dubtitlerr.pipeline import mux as _real_mux
        sys.exit(0 if _real_mux.delivered(sys.argv[sys.argv.index("--delivered") + 1]) else 1)
    if "--adopt" in sys.argv:  # the real #429 adoption, like --delivered above
        for _k in [_k for _k in list(sys.modules) if _k == "dubtitlerr" or _k.startswith("dubtitlerr.")]:
            del sys.modules[_k]
        from dubtitlerr.pipeline import mux as _real_mux
        sys.exit(0 if _real_mux.has_work(sys.argv[sys.argv.index("--adopt") + 1]) else 1)
    if "--english-original" in sys.argv:  # the probe needs a real video; tests choose the answer
        mode = os.environ.get("STUB_ENGLISH_ORIGINAL")
        if mode == "crash":
            sys.exit(1)
        if mode == "killed":
            sys.exit(137)
        if mode == "1":
            print("english-original")
            sys.exit(0)
        if mode == "silent0":  # exit 0 with no printed verdict: not a valid answer
            sys.exit(0)
        print("dubbed")
        sys.exit(1)
    name = {name!r}
    arg = sys.argv[-1]
    stem = arg
    for suffix in (".dubtitles.conf.json", ".eng.dubtitles.srt.work", ".mkv", ".mp4"):
        if arg.endswith(suffix):
            stem = arg[: -len(suffix)]
            break
    with open(os.environ["CALLLOG"], "a") as f:
        f.write(name + " " + os.path.basename(stem) + "\\n")
    if os.environ.get("ARGLOG"):  # the path exactly as the stage received it
        with open(os.environ["ARGLOG"], "a") as f:
            f.write(arg + "\\n")
    if os.environ.get("STUB_REPLACE_ROOT_IN") == name:
        # The library root is swapped for a fresh directory at the same path while this stage
        # runs (a rename, a restore from backup, an NFS remount): the pass's working directory
        # is now a deleted inode, and only a path that starts from "/" still reaches the files.
        root = os.environ["MERGE_ROOTS"]
        os.rename(root, root + ".old")
        os.mkdir(root)
        for n in os.listdir(root + ".old"):
            os.rename(os.path.join(root + ".old", n), os.path.join(root, n))
        os.rmdir(root + ".old")
    if os.environ.get("STUB_STOP_AFTER") == name:  # the window closes while this stage runs
        open(os.environ["STOP_FLAG"], "w").close()
    mode = os.environ.get("STUB_" + name.upper(), "ok")
    late_crash = mode == "ok-then-exit3"
    if late_crash:
        mode = "ok"
    if mode == "exit3":  # dies without recording anything
        sys.exit(3)
    if mode == "silent":  # exits 0 without recording anything
        sys.exit(0)
    if mode != "ok":
        common.write_stage(stem, name, mode)
        sys.exit(0)
    common.write_stage(stem, name, "ok")
    if name == "signs":
        open(stem + ".eng.dubtitles.ass.work", "w").close()
        os.remove(stem + ".eng.dubtitles.srt.work")
    if late_crash:
        sys.exit(3)


# Only when run AS the stage. The stub is also IMPORTED: presentation.episode_path() imports
# mux for SIDECAR_SUFFIX, and a real mux.py is a library at import time, so the stub must be
# one too -- an import that logged a call, renamed the library root or exited would fabricate
# stage invocations the pass never made (P39: restoration reaches that import on every stem).
if __name__ == "__main__":
    _stage()
"""


def _stub_app(tmp_path):
    app = tmp_path / "app"
    app.mkdir()
    # The app owns a copy of the package (as the image does); overwrite the three stage
    # modules with stubs, keep everything else real (common for stage records, the gate).
    shutil.copytree(os.path.join(_REPO, "dubtitlerr"), app / "dubtitlerr")
    for name, script in (("repair", "repair.py"), ("signs", "dub_signs_merge.py"), ("mux", "mux.py")):
        (app / "dubtitlerr" / "pipeline" / script).write_text(_STUB.format(repo=_REPO, name=name))
    (app / "shell").mkdir()  # the real helpers, as in the image (/app/shell/lib.sh)
    (app / "shell" / "lib.sh").write_text(open(os.path.join(_REPO, "shell", "lib.sh")).read())
    return app


def _episode(tmp_path, with_ass=False):
    root = tmp_path / "library"
    stem = root / "Show" / "ep01"
    stem.parent.mkdir(parents=True)
    (tmp_path / "calls.log").write_text("")
    (stem.parent / "ep01.mkv").write_text("")
    (stem.parent / "ep01.eng.dubtitles.srt.work").write_text("")
    if with_ass:
        (stem.parent / "ep01.eng.dubtitles.ass.work").write_text("")
    return root, str(stem)


def _gated_run(tmp_path, root, extra_env=None, **stub_modes):
    app = _stub_app(tmp_path) if not (tmp_path / "app").exists() else tmp_path / "app"
    bindir = _fake_bin(tmp_path, "mkvmerge")
    _fake_bin(tmp_path, "ffmpeg")
    env = dict(os.environ)
    env["PATH"] = bindir + os.pathsep + env["PATH"]
    # Stub subtitles are not real dubtitles; the gate is exercised by its own suite and by
    # test_publish_gate_blocks_mux_when_the_sidecar_cannot_be_validated (which sets it to 1).
    env["PUBLISH_GATE"] = "0"
    env.update(MERGE_ROOTS=str(root), APP_DIR=str(app), PYTHONPATH=_REPO, CALLLOG=str(tmp_path / "calls.log"))
    for k, v in stub_modes.items():
        env["STUB_" + k.upper()] = v
    env.update(extra_env or {})
    res = subprocess.run(["/bin/sh", MERGE_PASS], env=env, cwd=str(root), capture_output=True, text=True, timeout=60)
    return res, (tmp_path / "calls.log").read_text().split("\n")[:-1]


def test_failed_repair_skips_signs_and_mux_and_the_stem_is_retried(tmp_path):
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, repair="backend-unreachable")
    assert calls == ["repair ep01"], (calls, res.stdout, res.stderr)
    assert "skip mux: repair failed (backend-unreachable)" in res.stdout
    assert "MERGE PASS INCOMPLETE" in res.stdout
    # the srt is still there and no .ass exists, so the next pass retries
    res2, calls2 = _gated_run(tmp_path, root, repair="backend-unreachable")
    assert calls2 == ["repair ep01", "repair ep01"], calls2


def test_a_repair_that_dies_silently_is_not_masked_by_a_stale_ok_record(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path)
    common.write_stage(stem, "repair", "ok")  # stale, from an older run
    res, calls = _gated_run(tmp_path, root, repair="exit3")
    assert calls == ["repair ep01"], (calls, res.stdout, res.stderr)
    assert common.read_stages(stem)["repair"]["outcome"] == "crashed"


def test_failed_signs_skips_mux(tmp_path):
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, signs="build-error")
    assert calls == ["repair ep01", "signs ep01"], (calls, res.stdout, res.stderr)
    assert "skip mux: signs failed (build-error)" in res.stdout
    res2, calls2 = _gated_run(tmp_path, root, signs="build-error")
    assert calls2[2:] == ["repair ep01", "signs ep01"], "the next pass must retry from repair"


def test_repair_and_signs_passing_runs_mux(tmp_path):
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root)
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)


def test_existing_ass_runs_mux_even_with_an_old_failure_record(tmp_path, monkeypatch):
    """Guard: stale records must never block mux when the assemble block did not run, or the
    episode would be stuck forever with no retry path."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path, with_ass=True)
    common.write_stage(stem, "repair", "crashed")
    common.write_stage(stem, "signs", "build-error")
    res, calls = _gated_run(tmp_path, root)
    assert calls == ["mux ep01"], (calls, res.stdout, res.stderr)


def test_mux_that_dies_silently_is_recorded_crashed_despite_a_stale_ok(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path, with_ass=True)
    common.write_stage(stem, "mux", "ok")  # stale
    res, calls = _gated_run(tmp_path, root, mux="exit3")
    assert calls == ["mux ep01"]
    rec = common.read_stages(stem)["mux"]
    assert (rec["outcome"], rec.get("detail")) == ("crashed", "rc=3"), (rec, res.stdout, res.stderr)


def test_a_failed_stage_scan_never_prints_complete(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root = tmp_path / "library"
    stem = str(root / "Show" / "ep01")
    os.makedirs(os.path.dirname(stem))
    common.write_stage(stem, "repair", "ok")
    _fake_bin(tmp_path, "ffmpeg")
    wrapper = tmp_path / "fakebin" / "python3"
    wrapper.write_text(f'#!/bin/sh\ncase "$2" in *failed_stage*) exit 1 ;;\nesac\nexec {shlex.quote(sys.executable)} "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    res = _run(tmp_path, root)
    assert "MERGE PASS COMPLETE" not in res.stdout, res.stdout + res.stderr
    assert "MERGE PASS INCOMPLETE: failed-stage scan error" in res.stdout
    assert "MERGE_PASS_DONE" in res.stdout


def test_a_crash_whose_record_cannot_be_written_still_blocks_mux(tmp_path, monkeypatch):
    """rc != 0, no record, AND the crash fallback's write fails (here the store path is a
    directory, so the sqlite handle cannot open): the gate saw 'no record' and mux must not run."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path)
    broken = tmp_path / "broken-store"
    os.mkdir(broken)
    res, calls = _gated_run(tmp_path, root, extra_env={"ARTIFACT_STORE": str(broken)}, repair="exit3")
    assert calls == ["repair ep01"], (calls, res.stdout, res.stderr)
    assert "skip mux: repair crashed (no record)" in res.stdout


def test_a_signs_crash_whose_record_cannot_be_written_still_blocks_mux(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path)
    broken = tmp_path / "broken-store"
    os.mkdir(broken)
    # repair exits 0 with no record (passes the gate: rc == 0); signs then dies without one.
    res, calls = _gated_run(tmp_path, root, extra_env={"ARTIFACT_STORE": str(broken)}, repair="silent", signs="exit3")
    assert calls[:2] == ["repair ep01", "signs ep01"] and "mux ep01" not in calls, (calls, res.stdout, res.stderr)
    assert "skip mux: signs crashed (no record)" in res.stdout


def test_a_crash_after_an_ok_record_does_not_block_mux(tmp_path):
    """Guard: gate on 'no record', not on rc alone, or a late failure after a good record
    would re-run the whole stage every pass."""
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, repair="ok-then-exit3")
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)


def test_gate_error_skips_mux_and_the_pass_still_finishes(tmp_path):
    root, stem = _episode(tmp_path)
    _stub_app(tmp_path)
    _fake_bin(tmp_path, "ffmpeg")
    wrapper = tmp_path / "fakebin" / "python3"
    wrapper.write_text(f'#!/bin/sh\ncase "$2" in *"only=("*) exit 1 ;;\nesac\nexec {shlex.quote(sys.executable)} "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    res, calls = _gated_run(tmp_path, root)
    assert calls == ["repair ep01"], (calls, res.stdout, res.stderr)
    assert "skip mux: repair failed (gate-error)" in res.stdout
    assert "MERGE_PASS_DONE" in res.stdout


def test_failed_counts_from_several_xargs_batches_are_summed(tmp_path, monkeypatch):
    """Guard for the awk sum: xargs prints one count line per python run."""
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root = tmp_path / "library"
    for i, outcome in enumerate(["crashed", "ok", "build-error", "crashed", "ok"]):
        stem = str(root / "Show" / f"ep{i}")
        os.makedirs(os.path.dirname(stem), exist_ok=True)
        common.write_stage(stem, "repair", outcome)
    real_xargs = subprocess.run(["sh", "-c", "command -v xargs"], capture_output=True, text=True).stdout.strip()
    _fake_bin(tmp_path, "ffmpeg")
    wrapper = tmp_path / "fakebin" / "xargs"
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(real_xargs)} -n 1 "$@"\n')
    wrapper.chmod(wrapper.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    res = _run(tmp_path, root)
    assert "MERGE PASS INCOMPLETE: 3 episodes with a failed stage" in res.stdout, res.stdout + res.stderr


# --- soft stop: the pass stops STARTING stems once STOP_FLAG exists --------------------------


def _second_episode(root):
    d = root / "Show"
    (d / "ep02.mkv").write_text("")
    (d / "ep02.eng.dubtitles.srt.work").write_text("")


def test_stop_flag_preset_processes_no_stem_but_the_pass_still_reports(tmp_path):
    root, stem = _episode(tmp_path)
    _second_episode(root)
    flag = tmp_path / "stop.flag"
    flag.write_text("")
    res, calls = _gated_run(tmp_path, root, extra_env={"STOP_FLAG": str(flag)})
    assert calls == [], (calls, res.stdout, res.stderr)
    assert "soft stop" in res.stdout
    assert "MERGE PASS STOPPED (soft stop): some stems were not processed" in res.stdout, res.stdout
    assert "MERGE PASS COMPLETE" not in res.stdout
    assert "MERGE_PASS_DONE" in res.stdout


def test_stop_flag_without_the_variable_never_stops(tmp_path):
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root)
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], calls


def test_stop_during_mux_of_the_first_stem_leaves_the_second_unstarted(tmp_path):
    root, stem = _episode(tmp_path)
    _second_episode(root)
    flag = tmp_path / "stop.flag"
    res, calls = _gated_run(tmp_path, root, extra_env={"STOP_FLAG": str(flag)}, stop_after="mux")
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout)
    assert "MERGE_PASS_DONE" in res.stdout


def test_stop_between_assemble_and_mux_skips_mux_for_that_stem(tmp_path):
    root, stem = _episode(tmp_path)
    flag = tmp_path / "stop.flag"
    res, calls = _gated_run(tmp_path, root, extra_env={"STOP_FLAG": str(flag)}, stop_after="signs")
    assert calls == ["repair ep01", "signs ep01"], (calls, res.stdout)
    assert "skip mux: soft stop" in res.stdout
    assert "MERGE_PASS_DONE" in res.stdout


def test_a_real_failure_still_wins_over_the_stopped_line(tmp_path, monkeypatch):
    # chosen: a failure count is the more useful signal; the "soft stop" lines still show the stop
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path)
    other = root / "Show" / "old01"
    common.write_stage(str(other), "repair", "backend-unreachable")
    flag = tmp_path / "stop.flag"
    flag.write_text("")
    res, calls = _gated_run(tmp_path, root, extra_env={"STOP_FLAG": str(flag)})
    assert "MERGE PASS INCOMPLETE: 1 episodes with a failed stage" in res.stdout, res.stdout
    assert "STOPPED" not in res.stdout
    assert "MERGE_PASS_DONE" in res.stdout


def test_a_stop_after_the_last_stem_still_reports_stopped(tmp_path):
    root, stem = _episode(tmp_path)
    flag = tmp_path / "stop.flag"
    res, calls = _gated_run(tmp_path, root, extra_env={"STOP_FLAG": str(flag)}, stop_after="signs")
    assert "MERGE PASS STOPPED (soft stop)" in res.stdout, res.stdout


_REAL_REPAIR = """
import os, sys
sys.path.insert(0, {repo!r})
# The real glossary/repair modules from the repo: purge the app-bound package modules,
# then re-import with the repo first (this stub occupies the module name it loads).
for _k in [_k for _k in list(sys.modules) if _k == "dubtitlerr" or _k.startswith("dubtitlerr.")]:
    del sys.modules[_k]
from dubtitlerr.glossary import glossary
from dubtitlerr.pipeline import repair
from dubtitlerr.core.reftracks import Event, Track

with open(os.environ["CALLLOG"], "a") as f:
    f.write("repair " + os.path.basename(sys.argv[1]).split(".")[0] + "\\n")
g = glossary.load_dict({{"names": [], "hard_fixes": {{}}, "show": "T"}})
repair.glossary_for = lambda video: g
repair.reference_tracks = lambda video, conf=None, include_captions=False: [
    Track(index=1, codec="ass", lang="en", title="Full Subtitles", provenance="native",
          role="translation", role_confirmed=True, role_overlap=None,
          events=(Event(0.0, 30.0, "the official sub"),))
]


def llm(prompt, model=None):
    if os.environ.get("STOP_AFTER_FIRST_CALL"):  # SIGTERM arrives while the first target is repaired
        open(os.environ["STOP_FLAG"], "w").close()
    return "a garbled line here"


repair.llm = llm
repair.main()
"""


def test_a_stopped_repair_holds_the_stem_back_and_the_next_pass_retries_it(tmp_path):
    """The REAL repair.py over two real merge_pass.sh passes (signs and mux are the usual stubs).
    Pass 1 gets the soft stop mid-episode: repair records `stopped` and leaves the srt alone, so no
    signs and no mux. Pass 2 re-runs repair for real, then signs, then mux."""
    root, stem = _episode(tmp_path)
    app = _stub_app(tmp_path)
    (app / "dubtitlerr" / "pipeline" / "repair.py").write_text(_REAL_REPAIR.format(repo=_REPO))
    row = {"text": "garbled line here", "avg_logprob": -0.9, "no_speech_prob": 0.1}
    rows = [{**row, "start": k * 3.0, "end": k * 3.0 + 2.0} for k in range(3)]
    store_seed.conf(str(root / "Show" / "ep01.dubtitles.conf.json"), rows)
    srt = root / "Show" / "ep01.eng.dubtitles.srt.work"
    srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nSHIPPED\n\n")
    shipped = srt.read_bytes()

    flag = tmp_path / "stop.flag"
    res, calls = _gated_run(tmp_path, root, extra_env={"STOP_FLAG": str(flag), "STOP_AFTER_FIRST_CALL": "1"})
    assert calls == ["repair ep01"], (calls, res.stdout, res.stderr)
    assert "skip mux: repair failed (stopped)" in res.stdout
    assert srt.read_bytes() == shipped
    assert not (root / "Show" / "ep01.eng.dubtitles.ass.work").exists()

    flag.unlink()  # the next window: no stop flag
    res2, calls2 = _gated_run(tmp_path, root)
    assert calls2 == ["repair ep01", "repair ep01", "signs ep01", "mux ep01"], (calls2, res2.stdout, res2.stderr)
    assert "MERGE PASS COMPLETE" in res2.stdout


# --- LIBRARY_SWEEP off: only shows with a run request are merged -------------------------------------------------------


def _two_shows(tmp_path):
    root = tmp_path / "library"
    for show in ("Requested", "Second"):
        d = root / show
        d.mkdir(parents=True)
        (d / "ep01.mkv").write_text("")
        (d / "ep01.eng.dubtitles.srt.work").write_text("")
    (tmp_path / "calls.log").write_text("")
    rdir = tmp_path / "requests"
    rdir.mkdir()
    shutil.copy(
        os.path.join(_REPO, "dubtitlerr", "review", "review_requests.py"),
        _stub_app(tmp_path) / "dubtitlerr" / "review" / "review_requests.py",
    )
    return root, rdir


def _called_dirs(calls):
    return sorted({c.split()[1] for c in calls})


def test_sweep_off_merges_only_the_show_with_a_request(tmp_path):
    # Mutation caught: the pass still walks every show in MERGE_ROOTS with LIBRARY_SWEEP off.
    root, rdir = _two_shows(tmp_path)
    (rdir / "r1.json").write_text(json.dumps({"id": "r1", "show": "Requested", "status": "pending"}))
    res, calls = _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "false", "REQUESTS_DIR": str(rdir)})
    assert calls  # the requested show was processed
    assert (root / "Requested" / "ep01.eng.dubtitles.ass.work").exists()
    assert (root / "Second" / "ep01.eng.dubtitles.srt.work").exists()
    assert not (root / "Second" / "ep01.eng.dubtitles.ass.work").exists()
    assert "MERGE PASS COMPLETE" in res.stdout, res.stdout + res.stderr


def test_sweep_off_counts_a_finished_request_in_the_done_dir(tmp_path):
    root, rdir = _two_shows(tmp_path)
    (rdir / "done").mkdir()
    (rdir / "done" / "r1.json").write_text(json.dumps({"id": "r1", "show": "Requested", "status": "done"}))
    res, _ = _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "off", "REQUESTS_DIR": str(rdir)})
    assert (root / "Requested" / "ep01.eng.dubtitles.ass.work").exists()
    assert not (root / "Second" / "ep01.eng.dubtitles.ass.work").exists()


def test_sweep_off_with_no_request_touches_nothing_and_says_so(tmp_path):
    # Mutation caught: an empty show list falls back to scanning the whole library.
    root, rdir = _two_shows(tmp_path)
    res, calls = _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "0", "REQUESTS_DIR": str(rdir)})
    assert res.returncode == 0, res.stdout + res.stderr
    assert calls == []
    assert res.stdout.count("LIBRARY_SWEEP is off") == 1, res.stdout
    for show in ("Requested", "Second"):
        assert not (root / show / "ep01.eng.dubtitles.ass.work").exists()


def _two_seasons(tmp_path):
    root = tmp_path / "library"
    for season, ep in (("Season 01", "Show - S01E01"), ("Season 02", "Show - S02E01")):
        d = root / "Requested" / season
        d.mkdir(parents=True)
        (d / f"{ep}.mkv").write_text("")
        (d / f"{ep}.eng.dubtitles.srt.work").write_text("")
    (tmp_path / "calls.log").write_text("")
    rdir = tmp_path / "requests"
    rdir.mkdir()
    return root, rdir


def _season_request(rdir, season):
    from dubtitlerr.review import review_requests

    gen_re = review_requests.derive_generate_only_re("Requested", season, None)
    doc = {"id": "r1", "show": "Requested", "season": season, "generate_only_re": gen_re, "status": "pending"}
    (rdir / "r1.json").write_text(json.dumps(doc))


def test_sweep_off_merges_only_the_requested_season(tmp_path):
    # #401. Mutation caught: the merge pass rebuilds every season of a show whose request named one.
    root, rdir = _two_seasons(tmp_path)
    _season_request(rdir, 1)
    res, calls = _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "false", "REQUESTS_DIR": str(rdir)})
    assert (root / "Requested" / "Season 01" / "Show - S01E01.eng.dubtitles.ass.work").exists(), res.stdout + res.stderr
    assert not (root / "Requested" / "Season 02" / "Show - S02E01.eng.dubtitles.ass.work").exists()
    assert calls and not any("S02E01" in c for c in calls), calls
    assert "MERGE PASS COMPLETE" in res.stdout, res.stdout + res.stderr


def test_sweep_off_a_whole_show_request_still_merges_every_season(tmp_path):
    # Guard: a request without a season or episodes keeps meaning the whole show.
    root, rdir = _two_seasons(tmp_path)
    (rdir / "r1.json").write_text(json.dumps({"id": "r1", "show": "Requested", "status": "pending"}))
    res, _ = _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "false", "REQUESTS_DIR": str(rdir)})
    assert (root / "Requested" / "Season 01" / "Show - S01E01.eng.dubtitles.ass.work").exists(), res.stdout + res.stderr
    assert (root / "Requested" / "Season 02" / "Show - S02E01.eng.dubtitles.ass.work").exists()


def test_sweep_on_ignores_a_season_request(tmp_path):
    # Guard: with the library sweep on, the pass is not narrowed by requests.
    root, rdir = _two_seasons(tmp_path)
    _season_request(rdir, 1)
    _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "true", "REQUESTS_DIR": str(rdir)})
    assert (root / "Requested" / "Season 02" / "Show - S02E01.eng.dubtitles.ass.work").exists()


def test_sweep_on_still_merges_every_show(tmp_path):
    # Guard: today's behaviour. Passes before the change too.
    root, rdir = _two_shows(tmp_path)
    res, calls = _gated_run(tmp_path, root, extra_env={"LIBRARY_SWEEP": "true", "REQUESTS_DIR": str(rdir)})
    assert (root / "Requested" / "ep01.eng.dubtitles.ass.work").exists()
    assert (root / "Second" / "ep01.eng.dubtitles.ass.work").exists()


# --- adopting another pipeline's .dub.en sidecar (ADOPT_DUB_EN) --------------------------


def test_a_dub_en_sidecar_is_never_adopted(tmp_path):
    """The sourced .dub.en lane is left alone: the old ADOPT bridge is gone, so no env
    value renames a sourced file into our artifact name."""
    root = tmp_path / "library"
    show = root / "Show"
    show.mkdir(parents=True)
    (tmp_path / "calls.log").write_text("")
    (show / "ep01.mkv").write_text("")
    dub = show / "ep01.dub.en.srt"
    dub.write_text("1\n00:00:01,000 --> 00:00:02,000\nHi\n")

    res, calls = _gated_run(tmp_path, root)
    assert calls == [], (calls, res.stdout, res.stderr)
    assert dub.exists()

    res2, calls2 = _gated_run(tmp_path, root, extra_env={"ADOPT_DUB_EN": "1"})
    assert calls2 == [], (calls2, res2.stdout, res2.stderr)
    assert dub.exists(), "a sourced sidecar is never renamed"
    assert not (show / "ep01.eng.dubtitles.ass.work").exists()


def test_publish_gate_blocks_mux_when_the_sidecar_cannot_be_validated(tmp_path):
    """The gate is wired before mux: a sidecar with no readable cues must not be published,
    and mux must not be called. (publish_gate has its own threshold suite; this asserts the
    wiring, which is the part a refactor silently drops.)"""
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, extra_env={"PUBLISH_GATE": "1"})
    output = res.stdout + res.stderr
    assert "publish gate failed" in output, output
    assert not any(c.startswith("mux ") for c in calls), calls
    # the refusal must be visible to the census, or it prints COMPLETE over a skipped stem
    assert common.read_stages(stem).get("mux", {}).get("outcome") == "refused", common.read_stages(stem)


def test_a_missing_publish_gate_stops_the_pass_before_the_loop(tmp_path):
    """1.1: with the gate enabled, an APP_DIR without publish_gate.py is a configuration error.
    The check used to live inside the per-stem loop -- a pipe into `while`, so a subshell --
    where its `exit 1` ended only that subshell: the pass printed "MERGE PASS COMPLETE" having
    delivered nothing (the misbuilt standalone image)."""
    root, _ = _episode(tmp_path)
    app = _stub_app(tmp_path)
    (app / "dubtitlerr" / "pipeline" / "publish_gate.py").unlink()

    res, calls = _gated_run(tmp_path, root, extra_env={"PUBLISH_GATE": "1"})
    output = res.stdout + res.stderr

    assert res.returncode != 0, output
    assert "publish_gate.py" in output, output
    assert "MERGE PASS COMPLETE" not in res.stdout, output
    assert calls == [], "the pass must stop before touching any stem"


def test_the_missing_publish_gate_is_tolerated_when_the_gate_is_off(tmp_path):
    """Guard for the conditional: with PUBLISH_GATE=0 the pass must not demand a file it will
    never run."""
    root, _ = _episode(tmp_path)
    app = _stub_app(tmp_path)
    (app / "dubtitlerr" / "pipeline" / "publish_gate.py").unlink()

    res, calls = _gated_run(tmp_path, root, extra_env={"PUBLISH_GATE": "0"})

    assert res.returncode == 0, res.stdout + res.stderr
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)


# --- 2.1 a delivered episode is re-assembled on every pass --------------------------------


def _delivered_episode(tmp_path, mode="sidecar"):
    """A stem the finder still sees (a .srt beside the video) plus a stamp current for that
    video that records how it was delivered."""
    root, stem = _episode(tmp_path)
    common.write_stamp(stem + common.STAMP_SUFFIX, str(root / "Show" / "ep01.mkv"), mode=mode)
    return root, stem


def test_a_delivered_sidecar_episode_is_not_reassembled_on_the_next_pass(tmp_path):
    """The default SIDECAR_SUFFIX gives the published file the artifact's own name, so the .srt
    stays in the library and the finder sees it every pass. Two passes over an already-stamped
    episode used to run repair -> signs -> mux twice: in production, LLM calls and a rewrite of
    a published subtitle every MERGE_INTERVAL."""
    root, _ = _delivered_episode(tmp_path)
    env = {"OUTPUT_MODE": "sidecar"}

    res1, calls1 = _gated_run(tmp_path, root, extra_env=env)
    res2, calls2 = _gated_run(tmp_path, root, extra_env=env)

    assert calls1 == [], (calls1, res1.stdout, res1.stderr)
    assert calls2 == [], (calls2, res2.stdout, res2.stderr)
    assert "skip: already delivered" in res1.stdout, res1.stdout


def test_a_stamp_for_the_other_mode_does_not_skip_the_episode(tmp_path):
    """Half the predicate: a mux-mode stamp must not stop a sidecar pass from delivering the
    external file (and the reverse), which is what lets OUTPUT_MODE be switched without an
    episode reading as done forever."""
    root, _ = _delivered_episode(tmp_path, mode="mux")

    res, calls = _gated_run(tmp_path, root, extra_env={"OUTPUT_MODE": "sidecar"})

    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)


def test_dropping_the_stamp_reassembles_the_episode_once(tmp_path):
    """The reopen paths work by dropping or invalidating the stamp: a review verdict drops it,
    tools/reapply_glossary.py removes it, tools/reopen_for_signs.py removes it last. With the
    stamp gone the episode must go back through repair -> signs -> mux."""
    root, stem = _delivered_episode(tmp_path)
    env = {"OUTPUT_MODE": "sidecar"}

    assert _gated_run(tmp_path, root, extra_env=env)[1] == []
    artifact_store.delete(stem, "done")

    res, calls = _gated_run(tmp_path, root, extra_env=env)
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)


# --- the pass hands every stage an absolute path ------------------------------------------
#
# merge_pass.sh cd's into MERGE_ROOTS and used to pass every stage a path relative to it
# ("./Show/Season 01/ep"). Measured 2026-11-17 on a live node: once that directory was replaced
# under a running pass, dub_signs_merge's write_stage died in os.replace with FileNotFoundError
# (recorded as "signs: crashed") and publish_gate's os.path.abspath() died in os.getcwd(),
# refusing every mux. A relative path is only as good as the working directory it was made
# against; an absolute one survives the directory being swapped out.


def test_every_stage_and_the_gate_receive_absolute_paths(tmp_path):
    root, stem = _episode(tmp_path)
    log = tmp_path / "args.log"
    res, calls = _gated_run(tmp_path, root, extra_env={"ARGLOG": str(log)})
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)
    args = log.read_text().split("\n")[:-1]
    assert args and all(os.path.isabs(a) for a in args), args
    assert all(a.startswith(str(root) + os.sep) for a in args), args


def test_a_library_root_replaced_mid_pass_does_not_lose_stage_records(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, extra_env={"STUB_REPLACE_ROOT_IN": "repair"})
    assert calls == ["repair ep01", "signs ep01", "mux ep01"], (calls, res.stdout, res.stderr)
    stages = common.read_stages(stem)
    assert {k: v["outcome"] for k, v in stages.items()} == {"repair": "ok", "signs": "ok", "mux": "ok"}, stages
    assert "MERGE PASS COMPLETE" in res.stdout, res.stdout


def test_a_failed_stage_is_still_counted_after_the_root_is_replaced(tmp_path, monkeypatch):
    # The census at the end of the pass is the line an operator reads. Run from a dead working
    # directory it found nothing, counted 0 failures and printed COMPLETE: it must fail closed.
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, signs="build-error", extra_env={"STUB_REPLACE_ROOT_IN": "repair"})
    assert common.read_stages(stem)["signs"]["outcome"] == "build-error", (res.stdout, res.stderr)
    assert "MERGE PASS INCOMPLETE: 1 episodes with a failed stage" in res.stdout, res.stdout


def test_an_extras_folder_is_still_skipped_when_the_root_itself_contains_an_extras_name(tmp_path):
    # Paths are absolute now, so the extras filter must look only below the root: a library
    # mounted at .../Other/Anime must not have every episode filtered out as an "Other" extra.
    root = tmp_path / "Other" / "library"
    stem = root / "Show" / "ep01"
    extra = root / "Show" / "Extras" / "clip"
    for p in (stem, extra):
        p.parent.mkdir(parents=True, exist_ok=True)
        (p.parent / (p.name + ".mkv")).write_text("")
        (p.parent / (p.name + ".eng.dubtitles.srt.work")).write_text("")
    (tmp_path / "calls.log").write_text("")
    res, calls = _gated_run(tmp_path, root)
    assert [c for c in calls if c.startswith("repair")] == ["repair ep01"], (calls, res.stdout, res.stderr)


def test_presentation_repass_stamps_a_delivered_episode_once(tmp_path, monkeypatch):
    # [P29] An already-delivered episode is skipped by the stem loop, so its card structure and
    # timing must reach the running PRESENTATION_EPOCH from the sweep that runs before that skip.
    # The fixture is a real delivered sidecar plus its words.json, so this drives the same code
    # path the library does, not a stub.
    art = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "artifacts")
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root = tmp_path / "library"
    stem = str(root / "Show" / "ep01")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    shutil.copy(os.path.join(art, "toradora_s01e24_presentation.ass"), stem + ".eng.dubtitles.ass")
    store_seed.words(
        stem + ".dubtitles.words.json",
        json.load(open(os.path.join(art, "toradora_s01e24_presentation.words.json"))),
    )
    artifact_store.put_json(stem, "done", {})
    # Restoration is off: this is the presentation stamp's test. With no reachable model a
    # restoration pass is partial and unstamped, and its next pass may settle one more card.
    # Before #429 the stem loop also restored this file (it read as work), which hid that.
    env = {"RESTORATION_REPASS": "0"}

    res = _run(tmp_path, root, extra_env=env)
    stamp = artifact_store.get_json(stem, "presentation")
    assert stamp["epoch"] == presentation.PRESENTATION_EPOCH, (stamp, res.stdout, res.stderr)
    assert stamp["outcome"] in ("rebuilt", "no-op"), (stamp, res.stdout, res.stderr)
    assert "presentation: scanned=1" in res.stdout, res.stdout

    # The stamp is what makes it exactly once: a second pass finds nothing stale and does not
    # rewrite the delivered file.
    delivered = open(stem + ".eng.dubtitles.ass", encoding="utf-8").read()
    _run(tmp_path, root, extra_env=env)
    assert open(stem + ".eng.dubtitles.ass", encoding="utf-8").read() == delivered
    assert artifact_store.get_json(stem, "presentation")["epoch"] == presentation.PRESENTATION_EPOCH


def test_presentation_repass_is_off_when_disabled(tmp_path, monkeypatch):
    art = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "artifacts")
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root = tmp_path / "library"
    stem = str(root / "Show" / "ep01")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    shutil.copy(os.path.join(art, "toradora_s01e24_presentation.ass"), stem + ".eng.dubtitles.ass")
    artifact_store.put_json(stem, "done", {})

    before = open(stem + ".eng.dubtitles.ass", encoding="utf-8").read()
    res = _run(tmp_path, root, extra_env={"PRESENTATION_REPASS": "0", "RESTORATION_REPASS": "0"})
    assert not artifact_store.exists(stem, "presentation"), res.stdout + res.stderr
    assert open(stem + ".eng.dubtitles.ass", encoding="utf-8").read() == before


def _restoration_stem(tmp_path, monkeypatch):
    art = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "artifacts")
    monkeypatch.setattr(common, "OUTPUT_ROOT", "")
    root = tmp_path / "library"
    stem = str(root / "Show" / "ep01")
    os.makedirs(os.path.dirname(stem), exist_ok=True)
    shutil.copy(os.path.join(art, "e86_s01e01_presentation.ass"), stem + ".eng.dubtitles.ass")
    store_seed.words(stem + ".dubtitles.words.json", json.load(open(os.path.join(art, "e86_s01e01_presentation.words.json"))))
    artifact_store.put_json(stem, "done", {})
    return root, stem


def test_restoration_repass_runs_on_a_delivered_episode(tmp_path, monkeypatch):
    # [P31] The sweep is the in-app re-pass: no operator step, driven by the episode's
    # own delivered bytes. A bogus backend proves the wiring without spending a model
    # call; the stage must still run and must leave the episode unstamped for a retry.
    root, stem = _restoration_stem(tmp_path, monkeypatch)
    res = _run(tmp_path, root, extra_env={"RESTORE_BACKEND": "bogus"})
    assert "restoration: scanned=1" in res.stdout, res.stdout + res.stderr
    assert not artifact_store.exists(stem, "restoration"), res.stdout


def test_restoration_repass_is_off_when_disabled(tmp_path, monkeypatch):
    root, stem = _restoration_stem(tmp_path, monkeypatch)
    res = _run(tmp_path, root, extra_env={"RESTORATION_REPASS": "0", "RESTORE_BACKEND": "bogus"})
    assert "restoration: scanned=" not in res.stdout, res.stdout + res.stderr
    assert not artifact_store.exists(stem, "restoration"), res.stdout


def test_an_english_original_episode_goes_on_to_repair(tmp_path):
    """#415: the owner publishes English originals through the same pipeline, so the verdict
    no longer skips the episode."""
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, english_original="1")
    assert calls, (res.stdout, res.stderr)
    assert "skip: english-original" not in res.stdout
    assert "MERGE PASS COMPLETE" in res.stdout


def test_an_exit_0_without_the_printed_verdict_still_stops_before_repair(tmp_path):
    root, stem = _episode(tmp_path)
    res, calls = _gated_run(tmp_path, root, english_original="silent0")
    assert calls == [], (calls, res.stdout)
    assert "MERGE PASS INCOMPLETE" in res.stdout


def test_missing_probe_verdict_stops_before_repair(tmp_path):
    root, stem = _episode(tmp_path)
    for mode in ("crash", "killed"):
        res, calls = _gated_run(tmp_path, root, english_original=mode)
        assert calls == [], (mode, calls)
        assert "MERGE PASS INCOMPLETE" in res.stdout
        assert common.read_stages(stem)["mux"]["outcome"] == "probe-failed"
    res, calls = _gated_run(tmp_path, root)
    assert calls and "MERGE PASS COMPLETE" in res.stdout


def test_busy_video_skips_merge_but_not_another_episode(tmp_path):
    import fcntl

    root, stem = _episode(tmp_path)
    _second_episode(root)
    with open(stem + ".mkv", "rb") as video:
        fcntl.flock(video, fcntl.LOCK_EX)
        result, calls = _gated_run(tmp_path, root)
    assert result.returncode == 0
    assert calls == ["repair ep02", "signs ep02", "mux ep02"]
    assert "episode busy" in result.stdout
