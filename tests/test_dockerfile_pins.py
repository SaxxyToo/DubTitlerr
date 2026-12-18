"""The image's pip pins must be the versions uv.lock resolves for the image's interpreter.

The Dockerfile installs pysubs2 and jellyfish by hand rather than installing this project, so an
unpinned line silently forks the image away from the lockfile: the OSV scan and `dependency review`
then describe packages the image never runs. The base image is pinned in the same file, so the
comparison is deterministic -- resolve ``FROM python:X.Y``, then read uv.lock for that interpreter.
"""

import re
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = (ROOT / "Dockerfile").read_text(encoding="utf-8")


def _image_python_minor() -> str:
    match = re.search(r"^FROM python:(\d+)\.(\d+)", DOCKERFILE, re.MULTILINE)
    assert match, "the Dockerfile no longer has a `FROM python:X.Y` base image"
    return f"{match.group(1)}.{int(match.group(2))}"


def _dockerfile_pins() -> dict:
    """The name==version pairs on the image's ``pip install`` line."""
    for line in DOCKERFILE.splitlines():
        if line.startswith("RUN pip install"):
            return dict(re.findall(r"\b([A-Za-z0-9_.-]+)==([0-9][A-Za-z0-9_.!+-]*)", line))
    return {}


def _lock_version(name, python_version):
    """The version uv.lock resolves for ``name`` on this interpreter, or None.

    A package with a `resolution-markers` list is resolved per interpreter (pysubs2 pins 1.8.1
    below 3.12 and 1.9.x above it), so the marker that applies to this interpreter decides.
    """
    data = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    fallback = None
    for package in data.get("package", []):
        if package.get("name") != name:
            continue
        markers = package.get("resolution-markers") or []
        if not markers:
            fallback = package["version"]
            continue
        if any(_marker_allows(marker, python_version) for marker in markers):
            return package["version"]
    return fallback


def _marker_allows(marker: str, python_version: str) -> bool:
    """`python_full_version < '3.12'` style clauses only; unknown shapes never match."""
    match = re.fullmatch(r"\s*python_full_version\s*(<=|>=|<|>|==)\s*'(\d+\.\d+)'(?:\s*,\s*.*)?\s*", marker)
    if not match:
        return False
    op, bound = match.group(1), match.group(2)
    left, right = tuple(int(p) for p in python_version.split(".")), tuple(int(p) for p in bound.split("."))
    return {
        "<": left < right,
        "<=": left <= right,
        ">": left > right,
        ">=": left >= right,
        "==": left == right,
    }[op]


def test_the_image_python_is_the_one_the_lock_is_read_for():
    assert _image_python_minor() == "3.11", "the pins below are read for this interpreter; update both together"


def test_every_hand_installed_package_is_pinned():
    pins = _dockerfile_pins()
    assert pins, "the Dockerfile must install pysubs2 and jellyfish with explicit == versions"
    for name in ("pysubs2", "jellyfish"):
        assert name in pins, f"{name} must be pinned in the Dockerfile"


def test_each_pin_matches_uv_lock_for_the_image_interpreter():
    pins = _dockerfile_pins()
    for name, pinned in pins.items():
        locked = _lock_version(name, _image_python_minor())
        assert locked is not None, f"uv.lock has no resolution for {name}"
        assert pinned == locked, (
            f"Dockerfile pins {name}=={pinned} but uv.lock resolves {name}=={locked} for python "
            f"{_image_python_minor()}; the image and the lockfile must agree or the dependency scan "
            f"describes the wrong artifact"
        )
