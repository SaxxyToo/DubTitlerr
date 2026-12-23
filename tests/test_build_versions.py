"""One interpreter and one set of build pins, in every place that chooses them.

The image, pyproject's floor and CI each select an interpreter, and they used to disagree: the
image ran 3.11, CI ran a 3.11 x 3.13 matrix, scripts/check.sh defaulted to 3.13, and uv.lock
carried two pysubs2 resolutions because the floor sat below 3.12 (1.8.1 below, 1.9.x above).
Nothing failed when the image drifted from the tested interpreter, and the 3.13 leg tested a
dependency pairing that shipped nowhere. These four invariants are what keep that from coming
back:

  * the interpreter is identical in the Dockerfile, pyproject, CI and scripts/check.sh
  * the lock resolves exactly one version of the runtime dependencies, for that interpreter
  * the image installs the lock's export, not a hand-typed package list beside it
  * every base image is digest-pinned, and the uv that read the lock is the uv CI ran
"""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _dockerfile() -> str:
    return (ROOT / "Dockerfile").read_text(encoding="utf-8")


def _image_python() -> str:
    match = re.search(r"^FROM python:(\d+)\.(\d+)", _dockerfile(), re.MULTILINE)
    assert match, "the Dockerfile no longer has a `FROM python:X.Y` base image"
    return f"{match.group(1)}.{int(match.group(2))}"


def _project() -> dict:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _project_floor() -> str:
    floor = _project()["project"]["requires-python"]
    match = re.fullmatch(r">=\s*(\d+)\.(\d+)", floor.strip())
    assert match, f"requires-python must be a plain `>=X.Y` floor, not {floor!r}"
    return f"{match.group(1)}.{match.group(2)}"


def _ci_pythons() -> set:
    """Every interpreter a workflow selects."""
    found = set()
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        found.update(re.findall(r"python-version:\s*[\"']?(\d+\.\d+)", workflow.read_text(encoding="utf-8")))
    return found


def _check_sh_pythons() -> set:
    body = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
    default = re.search(r"CHECK_PYTHON:-(\d+\.\d+)", body)
    assert default, "scripts/check.sh no longer defaults CHECK_PYTHON"
    return {default.group(1), *re.findall(r"python:(\d+\.\d+)-slim", body)}


def test_the_image_runs_the_project_floor():
    assert _image_python() == _project_floor(), "the image and requires-python disagree"


def test_ci_tests_the_project_floor_and_nothing_else():
    assert _ci_pythons() == {_project_floor()}, f"CI tests {sorted(_ci_pythons())}"


def test_the_check_script_uses_the_project_floor():
    assert _check_sh_pythons() == {_project_floor()}, f"check.sh uses {sorted(_check_sh_pythons())}"


def test_the_lock_is_resolved_for_the_project_floor():
    locked = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    assert locked["requires-python"] == f">={_project_floor()}", (
        "uv.lock resolves a different interpreter range than pyproject declares"
    )


def test_the_lock_resolves_one_version_of_the_runtime_dependencies():
    """A per-interpreter marker on pysubs2 is how the image and the suite ended up running
    different libraries: 1.8.1 shipped, 1.9.x was what a dev venv got."""
    packages = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    for name in ("pysubs2", "jellyfish"):
        versions = {package["version"] for package in packages if package["name"] == name}
        assert len(versions) == 1, f"the lock resolves {name} {sorted(versions)}"


def test_the_image_installs_the_lock_export():
    body = _dockerfile()
    assert re.search(r"uv export --frozen --no-dev --no-emit-project --format requirements-txt", body), (
        "the image no longer exports its packages from uv.lock"
    )
    assert "--require-hashes" in body, "the exported packages must be installed hash-verified"


def test_the_image_names_no_pip_package_version():
    """The hand-typed `pysubs2==x jellyfish==y` line was a second source of truth beside the
    lockfile, and needed a test of its own just to notice drift."""
    for line in _dockerfile().splitlines():
        if line.lstrip().startswith("#") or "pip install" not in line:
            continue
        assert re.search(r"pip install[^&|]*--require-hashes [^&|]*-r ", line), (
            f"a pip install line bypasses the lock's export: {line.strip()}"
        )


def test_every_base_image_is_digest_pinned():
    for line in _dockerfile().splitlines():
        if line.startswith("FROM ") and line.split()[1] not in ("app", "speech"):  # those are stages of this file
            assert "@sha256:" in line, f"base image is not digest-pinned: {line.strip()}"


def test_the_uv_version_is_the_one_ci_installs():
    image = re.search(r"ghcr\.io/astral-sh/uv:(\d+\.\d+\.\d+)", _dockerfile())
    assert image, "the Dockerfile no longer names a uv version for its deps stage"
    installed = set(
        re.findall(r"pip install uv==(\d+\.\d+\.\d+)", (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    )
    assert installed == {image.group(1)}, f"CI installs uv {sorted(installed)}, the image reads the lock with {image.group(1)}"


def test_files_the_build_config_points_at_exist():
    """pyproject.toml and the Dockerfile both sent readers to a test file that had been renamed."""
    for name in ("pyproject.toml", "Dockerfile"):
        for ref in re.findall(
            r"\b(?:tests|tools|scripts|dubtitlerr)/[\w/]+\.(?:py|sh)\b", (ROOT / name).read_text(encoding="utf-8")
        ):
            assert (ROOT / ref).is_file(), f"{name} mentions {ref}, which does not exist"


def test_the_vulnerability_scan_reads_every_lockfile():
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    for lock in ("uv.lock", "web/package-lock.json"):
        assert (ROOT / lock).is_file() and f"--lockfile=./{lock}" in ci, f"osv-scan does not read {lock}"
