"""Make one stage of a COPIED app a no-op when merge_pass.sh runs it, leaving it importable as a library.

merge_pass.sh always runs the gate and the re-passes. Tests that drive stage mechanics with fake
subtitles need those stages to say yes without reading the file; each has its own suite."""

from pathlib import Path


def pass_through(app, *modules):
    """``modules``: publish_gate, restoration, ... under dubtitlerr/pipeline of the app copy."""
    for module in modules:
        path = Path(app) / "dubtitlerr" / "pipeline" / f"{module}.py"
        body = path.read_text(encoding="utf-8")
        marker = 'if __name__ == "__main__":'
        assert body.count(marker) == 1, module
        path.write_text(body.replace(marker, f"{marker}\n    raise SystemExit(0)\n{marker}"), encoding="utf-8")
