"""Properties of the systemd units under deploy/.

The nightly window units (`dubtitlerr-window-open`/`-close` and their timers) were
removed in the 1.0 cleanup: the window is now scheduled in the web UI's Runs page,
not on the host. What remains in `deploy/` is the subtitle-publish job, and this
file checks its units.

Plain pytest functions, no extra dependencies.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DEPLOY = REPO_ROOT / "deploy"

PUBLISH_SERVICE = DEPLOY / "dubtitlerr-publish.service"
PUBLISH_TIMER = DEPLOY / "dubtitlerr-publish.timer"


def parse_unit(path):
    """Read a systemd unit file.

    Returns ``{"exec_start": [...], "keys": {...}}`` where each ExecStart entry
    is ``{"prefix": "", "-" or "@", "value": <rest>}`` (the documented prefix
    flag is stripped from ``value`` and remembered) and ``keys`` maps every
    other ``Key=Value`` line to its raw value. Comments and section headers are
    ignored.
    """
    path = Path(path)
    exec_start = []
    keys = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("["):
            continue
        if "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if key == "ExecStart":
            prefix = ""
            if value[:1] in ("-", "@"):
                prefix, value = value[0], value[1:]
            exec_start.append({"prefix": prefix, "value": value})
        else:
            keys[key] = value
    return {"exec_start": exec_start, "keys": keys}


def test_publish_units_have_no_bare_percent_in_exec_start():
    # In a unit file '%' starts a specifier (%n, %i, ...); a literal percent MUST be '%%'
    # (systemd.unit(5)). A bare '%' (even one that looks harmless, like the shell's
    # ${f%.ext}) is an unknown specifier: kept or the whole line rejected, by version.
    for unit_path in (PUBLISH_SERVICE, PUBLISH_TIMER):
        for entry in parse_unit(unit_path)["exec_start"]:
            rest = entry["value"].replace("%%", "")
            assert "%" not in rest, f"{unit_path.name}: bare % in ExecStart (write %%): {entry['value']!r}"


def _exec_block(text):
    """ExecStart and its backslash continuations, joined into one string."""
    out, capture = [], False
    for line in text.splitlines():
        if line.startswith("ExecStart="):
            capture, line = True, line[len("ExecStart=") :]
        if capture:
            out.append(line[:-1] if line.endswith("\\") else line)
            capture = line.endswith("\\")
    return " ".join(part.strip() for part in out)


def test_the_publish_unit_carries_no_host_specific_paths():
    """The unit ships in a public repository, so it must not pin one machine's layout: every
    mount source and the image come from variables the deployment writes into
    /etc/default/dubtitlerr-publish. A literal /home/... or /mnt/... is both a leak of the
    author's host layout and useless to anyone else installing the timer."""
    text = PUBLISH_SERVICE.read_text()
    block = _exec_block(text)
    for expected in (
        "${APP_DIR}:/app",
        "${MEDIA_ROOT}:/media/Anime Library",
        "${CONFIG_DIR}:/config",
        "${SUBS_REPO}:/subs",
        "${DUBTITLERR_IMAGE}",
    ):
        assert expected in block, f"the unit must mount/reference {expected}, not a literal path"
    for literal in ("/home/", "/Users/", "/mnt/"):
        assert literal not in block, f"the unit hard-codes {literal!r}; pass it through the env file"
    assert "EnvironmentFile=-/etc/default/dubtitlerr-publish" in text
    assert 'MEDIA_ROOT=/media/Anime Library"' in block, "the container still needs its own path"
