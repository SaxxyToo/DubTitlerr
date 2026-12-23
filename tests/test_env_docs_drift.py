"""Every variable the shipped examples document must be read by the code.

`ADOPT_DUB_EN` survived in README.md, compose.yaml and .env.example for weeks after
#302/#314 removed the adoption feature: the docs were the only place left that named it.
An operator setting a key nothing reads gets a silent no-op. Guard the documented env
surface against the code that consumes it so the next removal cannot leave wrappers behind.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Variables that compose itself consumes for substitution (never read by pipeline code).
COMPOSE_ONLY = {"DUBTITLERR_TAG", "CONFIG_ROOT", "ANIME_FOLDER", "COMPOSE_PROFILES", "WHISPERX_MODEL", "WHISPERX_BATCH"}

KEY_RE = re.compile(r"^\s*#?\s*([A-Z][A-Z0-9_]{2,})\s*[=:]")


def _documented_keys():
    keys = set()
    for name in (".env.example", "compose.yaml"):
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
            m = KEY_RE.match(line)
            if m:
                keys.add(m.group(1))
    return keys


def _code_text():
    paths = list((ROOT / "dubtitlerr").rglob("*.py"))
    paths += list(ROOT.glob("*.sh"))
    paths += list((ROOT / "shell").glob("*.sh"))
    return "\n".join(p.read_text(encoding="utf-8") for p in paths)


def test_every_documented_env_var_is_read_by_the_code():
    """A documented key with no reader is a silent no-op waiting for an operator."""
    code = _code_text()
    unread = sorted(k for k in _documented_keys() if k not in COMPOSE_ONLY and k not in code)
    assert not unread, f"documented environment variables no code reads: {', '.join(unread)}"


def test_the_retired_adoption_key_is_gone_from_the_shipped_docs():
    """#302/#314 removed adoption; a shipped example must not resurrect the knob.

    The regression test in tests/test_merge_pass.py deliberately sets ADOPT_DUB_EN to prove it
    is ignored -- that mention is a keeper. Only the operator-facing surfaces are checked here.
    """
    surfaces = [ROOT / "README.md", ROOT / ".env.example", ROOT / "compose.yaml"]
    surfaces += list((ROOT / "docs").rglob("*.md"))
    surfaces.append(ROOT / "dubtitlerr" / "settings" / "settings_registry.py")
    offenders = [str(p.relative_to(ROOT)) for p in surfaces if p.is_file() and "ADOPT_DUB_EN" in p.read_text(encoding="utf-8")]
    assert not offenders, f"retired ADOPT_DUB_EN still documented in: {', '.join(offenders)}"
