"""The container imports from /app, the test suite imports from the repo root, and CI builds
the image on every PR -- so a module a shell loop runs can pass the whole suite and
ImportError on container start. qc.py did exactly that across 33 commits and four review
rounds. This closes the gap between the tested artifact and the shipped one.

The Dockerfile names each folder it ships, and `.dockerignore` can still take a part of one away, so both are
asserted here.
"""

import ast
import fnmatch
import os
import re
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# modules gen_loop.sh / container_run.sh actually run inside the container (as `python3 -m ...`)
ENTRYPOINTS = [
    "dubtitlerr.pipeline.generate",
    "dubtitlerr.pipeline.repair",
    "dubtitlerr.pipeline.mux",
    "dubtitlerr.glossary.mine_glossary",
    "dubtitlerr.glossary.glossary_verify",
    "dubtitlerr.glossary.glossary_acquire",
    "dubtitlerr.pipeline.recreate_srt",
    "dubtitlerr.pipeline.dub_signs_merge",
    "dubtitlerr.pipeline.plex_refresh",
    "dubtitlerr.pipeline.watch_queue",
    # [S-8/later] merge_pass.sh runs the publish gate before mux, so
    # the gate is an entrypoint the image must carry -- the shell checks it exists, but this
    # list is what proves its imports arrived too (the qc.py failure shape).
    "dubtitlerr.pipeline.publish_gate",
    # [S-8]: the review server is a third container loop, so everything it imports has to
    # be in the image. qc.py passed 987 tests and ImportError'd on container start for
    # exactly this reason.
    "dubtitlerr.review.review_server",
    "dubtitlerr.review.review_users",
    # The shell loops and the container entrypoint run these directly: the settings exporter (imports the registry and the
    # store) and the request helper (writes the effective-env reports).
    "dubtitlerr.review.review_settings_write",
    "dubtitlerr.review.review_requests",
    # The heartbeat writer both shell loops call at every sweep/pass boundary. It writes the
    # document /healthz, /api/v1/health and loop.state read; a shipped image without it would
    # leave every health surface at 503/"unknown", which is exactly what v0.4.0 did.
    "dubtitlerr.core.heartbeat",
]


def _entry_path(module):
    """'dubtitlerr.pipeline.generate' -> repo-relative 'dubtitlerr/pipeline/generate.py'."""
    return os.path.join(*module.split(".")) + ".py"


def _dockerfile():
    with open(os.path.join(ROOT, "Dockerfile")) as f:
        return f.read().replace("\\\n", " ")


def _dockerignore():
    with open(os.path.join(ROOT, ".dockerignore")) as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]


def _excluded(rel):
    """Whether .dockerignore drops ``rel`` from the build context (last match wins, so a
    later ``!``-negation re-includes a file)."""
    rel = rel.replace(os.sep, "/")
    if rel.startswith("./"):
        rel = rel[2:]
    parts = rel.split("/")
    excluded = False
    for pattern in _dockerignore():
        negate = pattern.startswith("!")
        p = pattern.lstrip("!").rstrip("/")
        if p.startswith("./"):
            p = p[2:]
        if p.startswith("**/"):
            hit = p[3:] in parts or any(fnmatch.fnmatch(seg, p[3:]) for seg in parts)
        else:
            hit = rel == p or rel.startswith(p + "/") or fnmatch.fnmatch(rel, p)
        if hit:
            excluded = not negate
    return excluded


def _copied():
    """Repo-relative .py paths the image carries, expanded from its COPY lines."""
    names = set()
    for line in _dockerfile().splitlines():
        if not line.startswith("COPY ") or "--from=" in line:
            continue
        src = line.split()[1]
        if src == ".":
            for base, dirs, files in os.walk(ROOT):
                dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv")]
                for fn in files:
                    if not fn.endswith(".py"):
                        continue
                    rel = os.path.relpath(os.path.join(base, fn), ROOT)
                    if not _excluded(rel):
                        names.add(rel)
        elif src.endswith("/"):
            for base, _dirs, files in os.walk(os.path.join(ROOT, src)):
                for fn in files:
                    rel = os.path.relpath(os.path.join(base, fn), ROOT)
                    if fn.endswith(".py") and not _excluded(rel):
                        names.add(rel)
        elif src.endswith(".py"):
            names.add(src)
    return {n.replace(os.sep, "/") for n in names}


def _local_imports(path):
    """Repo-relative paths of every dubtitlerr module this file imports (any depth)."""
    tree = ast.parse(open(path).read())
    out = set()
    for node in ast.walk(tree):
        mods = []
        if isinstance(node, ast.Import):
            mods = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods = [node.module]
            if node.module.startswith("dubtitlerr"):
                mods += [node.module + "." + a.name for a in node.names]
        for m in mods:
            if not m.startswith("dubtitlerr"):
                continue
            rel = os.path.join(*m.split(".")) + ".py"
            if os.path.exists(os.path.join(ROOT, rel)):
                out.add(rel)
    return out


def test_dockerignore_excludes_only_build_noise():
    excluded = [
        "tests/test_dockerfile_copy.py",
        "docs/wiki/Home.md",
        ".git/config",
        ".venv/bin/python",
        "web/node_modules/left-pad/index.js",
        "web/dist/index.html",
        "dubtitlerr/__pycache__/generate.cpython-311.pyc",
        ".pytest_cache/v/cache/nodeids",
        ".env",
        "glossaries/one-piece.json",
        "tools/gold/gold_set.json",
    ]
    kept = [
        "dubtitlerr/pipeline/generate.py",
        "tools/vad.py",
        "data/extras.txt",
        "shell/lib.sh",
        "container_run.sh",
        "gen_loop.sh",
        "merge_pass.sh",
        "pyproject.toml",
        "web/src/App.svelte",
        ".env.example",
    ]
    wrong = [p for p in excluded if not _excluded(p)]
    dropped = [p for p in kept if _excluded(p)]
    assert not wrong, f".dockerignore no longer excludes build noise: {wrong}"
    assert not dropped, f".dockerignore excludes files the image needs at runtime: {dropped}"


def test_every_module_an_entrypoint_imports_is_copied_into_the_image():
    copied = _copied()
    missing = {}
    for ep in ENTRYPOINTS:
        p = os.path.join(ROOT, _entry_path(ep))
        if not os.path.exists(p):
            continue
        for dep in _local_imports(p):
            if dep not in copied:
                missing.setdefault(dep, []).append(ep)
    assert not missing, f"not in the image but imported at runtime: {missing}"


def test_every_entrypoint_is_itself_copied_into_the_image():
    """The gap the import check leaves. It walks what each entrypoint IMPORTS and never asks
    whether the entrypoint itself is in the image -- so a new entrypoint could be added to
    ENTRYPOINTS, have all its dependencies satisfied, pass, and not exist in the container.

    That is the qc.py failure exactly -- 987 tests green, ImportError on container start."""
    copied = _copied()
    absent = [ep for ep in ENTRYPOINTS if os.path.exists(os.path.join(ROOT, _entry_path(ep))) and _entry_path(ep) not in copied]

    assert not absent, f"entrypoints missing from the image: {absent}"


def test_every_module_reachable_from_an_entrypoint_is_copied_into_the_image():
    """One hop deeper than the check above: a helper that a helper imports is just as absent from the image."""
    copied = _copied()
    seen, missing = set(), {}
    queue = [rel for rel in (_entry_path(ep) for ep in ENTRYPOINTS) if os.path.exists(os.path.join(ROOT, rel))]
    while queue:
        rel = queue.pop()
        if rel in seen:
            continue
        seen.add(rel)
        for imported in _local_imports(os.path.join(ROOT, rel)):
            if imported not in copied:
                missing.setdefault(imported, []).append(rel)
            queue.append(imported)
    assert not missing, f"not in the image but reachable from an entrypoint: {missing}"


def _container_run():
    return open(os.path.join(ROOT, "container_run.sh")).read()


def test_container_run_starts_the_review_server_as_a_background_loop():
    """[S-8]. The generate loop is the container's payload and container_run.sh supervises it
    (soft stop: no `exec`, so PID 1 keeps its SIGTERM trap). The review server must never
    be what the supervisor waits on: a sweep killed mid-episode leaves a .dubtitles.fail
    poison marker that must be removed by hand before the episode can be retried."""
    body = _container_run()
    # Executable lines only. Matching the whole file would be satisfied by the word
    # appearing in a COMMENT -- the guard would pass while nothing started the server.
    code = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    # The server is started through run_review_server, which exports the stored server secrets and then execs the server.
    # The function body runs in a backgrounded subshell, so its exec replaces that subshell, never PID 1.
    launches = [i for i, ln in enumerate(code) if ln == "run_review_server &"]
    gen = [i for i, ln in enumerate(code) if "gen_loop.sh" in ln]

    assert launches, "the server has to actually be started, not just mentioned"
    assert "exec python3 -m dubtitlerr.review.review_server" in code, "the function ends by becoming the server"
    assert gen and code[gen[0]].endswith("&"), "the generate loop is started in the background and supervised"
    assert [ln for ln in code if ln.startswith("exec ") and not re.match(r"exec \d+[<>]", ln)] == [
        "exec python3 -m dubtitlerr.review.review_server"
    ], "exec would drop the SIGTERM trap (soft stop) anywhere but in the backgrounded server function"
    assert 'wait "$gen_pid"' in code, "the supervisor waits on the generate loop, not the review server"
    assert launches[0] < gen[0], "started BEFORE the supervisor's wait, or it never starts at all"


def test_the_review_server_loop_cannot_end_the_container():
    """A crashed or unstartable server -- port in use, unwritable token dir -- is a logged
    annoyance, not an outage. It is wrapped in a restart loop inside a background subshell,
    so a non-zero exit is retried rather than propagating."""
    body = _container_run()
    code = [ln.strip() for ln in body.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    at = next(i for i, ln in enumerate(code) if ln == "run_review_server &")
    before, after = code[:at], code[at:]
    loop = max(i for i, ln in enumerate(before) if ln.startswith("while"))

    assert before[loop - 1] != ")" and "(" in before[:loop], "the restart loop is inside a subshell"
    assert ") &" in after, "which is backgrounded, so a hang cannot block the supervisor"
    trap_at = [i for i, ln in enumerate(before) if ln.startswith("trap ") and "TERM" in ln]
    assert not trap_at or trap_at[-1] < at, "a TERM trap must be installed before the server is forked"
    assert any(ln.startswith("sleep") for ln in after[:8]), "with a delay, or a crash-loop spins the CPU"
    assert any("||" in ln and ln.startswith("wait") for ln in after[:6]), "a non-zero exit is logged and retried"


def test_container_run_is_valid_posix_shell():
    """A syntax error here does not fail a test, it fails the container at boot. `sh -n`
    parses without executing, which is the whole check: nothing in this file may run in the
    suite -- it launches GPU sweeps."""
    import subprocess

    r = subprocess.run(["sh", "-n", os.path.join(ROOT, "container_run.sh")], capture_output=True, text=True)

    assert r.returncode == 0, r.stderr


def test_healthcheck_targets_healthz():
    """A HEALTHCHECK must exist and hit /healthz -- Task 16's own liveness endpoint,
    not some other port or path that would silently stop meaning anything the moment
    either side changed alone."""
    body = _dockerfile()
    assert re.search(r"^HEALTHCHECK\b.*CMD\b", body, re.M), "no HEALTHCHECK instruction found"
    assert "/healthz" in body, "the HEALTHCHECK must target /healthz"


def test_the_image_runs_as_root_on_purpose():
    """The image deliberately runs as root, and the reason is executable, not cosmetic:
    generate.py chowns every sidecar to MEDIA_UID:MEDIA_GID inside a bind-mounted library
    (CAP_CHOWN), and the mounts carry host ownership the image cannot know at build time.
    A `USER` line added to look hardened would silently break writes or ownership, so this
    test has to fail first and the replacement mechanism arrive with it."""
    body = _dockerfile()
    assert not re.search(r"^USER\s", body, re.M), "the image runs as a non-root USER; see the NO `USER` comment"
    assert "NO `USER` ON PURPOSE" in body, "the image lost the documented reason root is required"


# --- what the image installs -------------------------------------------------------------------
#
# The image was once built by listing what seemed needed and shipped without mkvtoolnix (found
# on the first real merge pass: "FATAL: mkvmerge not found"). Each dependency below was invisible
# until real work ran: jellyfish (glossary.py's phonetic name tier switches itself off when the
# import fails), wamerican (the word list the name guards need; the boot check stops without it), tzdata
# (MERGE_WINDOW and the schedule read local time), libarchive-tools (bsdtar for the .rar archives
# Jimaku entries ship). Pin them here so dropping one is a test failure, not a field failure.

RUNTIME_APT = {"ffmpeg", "mkvtoolnix", "libarchive-tools", "tesseract-ocr", "wamerican", "tzdata"}
# The image no longer names its Python packages: the build exports uv.lock and installs that
# file with --require-hashes (tests/test_build_versions.py asserts that shape). What still has
# to hold is that the lock carries the two packages the pipeline imports at module load -- a
# missing one is an ImportError on container start, which is the qc.py failure this file is
# about, and the export cannot add a package the lock does not have.
RUNTIME_PIP = {"pysubs2", "jellyfish"}


def _apt_packages(body):
    out = set()
    for m in re.finditer(r"apt-get install\s+(.*?)(?:&&|$)", body, re.M):
        out.update(t for t in m.group(1).split() if not t.startswith("-"))
    return out


def _locked_package_names():
    with open(os.path.join(ROOT, "uv.lock"), "rb") as handle:
        return {package["name"] for package in tomllib.load(handle)["package"]}


def test_the_image_installs_the_runtime_packages():
    body = _dockerfile()
    missing_apt = RUNTIME_APT - _apt_packages(body)
    missing_pip = RUNTIME_PIP - _locked_package_names()
    assert not missing_apt and not missing_pip, f"image lacks apt {sorted(missing_apt)} pip {sorted(missing_pip)}"


def test_the_image_carries_no_asr_stack():
    """Transcription is an endpoint call. A torch/ctranslate2/Whisper layer put back into the
    build is ~13 GB of image and a CUDA base to patch, for a backend the image cannot reach."""
    body = _dockerfile()
    instructions = [ln for ln in body.splitlines() if re.match(r"^(FROM|RUN|ENV|ARG)\s", ln)]
    for needle in ("torch", "ctranslate2", "faster_whisper", "faster-whisper", "WhisperModel", "mccloud/subgen"):
        offenders = [ln for ln in instructions if needle.lower() in ln.lower()]
        assert not offenders, f"ASR stack ({needle}) back in the image: {offenders}"


def _dockerfile_env(body):
    return " ".join(ln for ln in body.replace("\\\n", " ").splitlines() if ln.startswith("ENV "))


def test_the_image_defaults_to_the_endpoint_backend():
    """The image has no local ASR stack, so a bare `docker run` must not default to local —
    the backend it cannot run. The settings registry keeps `local` as the source-checkout
    default; the image's own ENV overrides it."""
    assert "ASR_BACKEND=endpoint" in _dockerfile_env(_dockerfile())


def test_every_documented_install_path_selects_the_endpoint_backend():
    """I.1 alignment: image default, compose.yaml, .env.example and the README docker run
    must all agree on endpoint, because the image cannot run local ASR."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    compose = open(os.path.join(root, "compose.yaml"), encoding="utf-8").read()
    env_example = open(os.path.join(root, ".env.example"), encoding="utf-8").read()
    readme = open(os.path.join(root, "docs", "wiki", "Installation.md"), encoding="utf-8").read()
    assert re.search(r"(?m)^\s*ASR_BACKEND:\s*endpoint\b", compose)
    assert re.search(r"(?m)^ASR_BACKEND=endpoint\b", env_example)
    assert "-e ASR_BACKEND=endpoint" in readme


def test_the_image_names_what_it_ships_and_leaves_nothing_needed_behind():
    """Whole folders, never single modules: a list of modules once dropped common.py for a full release. The test
    of every module an entrypoint imports would catch that too."""
    sources = [s for ln in _dockerfile().splitlines() if ln.startswith("COPY ") and "--from=" not in ln for s in ln.split()[1:-1]]
    assert "." not in sources and "./" not in sources, "COPY . bakes in whatever lies in the checkout, keys included"
    assert "/app/web/dist" in _dockerfile(), "the built review UI is copied from the review-ui stage"
    for need in ("container_run.sh", "gen_loop.sh", "merge_pass.sh", "shell/", "data/", "dubtitlerr/", "LICENSE"):
        assert need in sources
    # deploy/dubtitlerr-publish.service runs these from the image.
    for tool in ("publish_subtitles.sh", "export_subtitles.py", "render_readme_table.py"):
        assert "tools/" in sources and not _excluded(f"tools/{tool}") and os.path.exists(os.path.join(ROOT, "tools", tool))
