"""SHOWS is a newline-separated list of show directory names, and a name may contain spaces.

The header used to say "newline- or space-separated", but the loop only split on newlines:
a space-separated value arrived as one literal show name, every export failed, and the run
exited 0 with "nothing changed" -- the timer looked clean while nothing published. Show
names like "One Pace" do contain spaces, so a space cannot be a separator: the contract is
newline-separated, and a line that names no directory must fail the run.
"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _setup(tmp_path):
    bare = tmp_path / "remote.git"
    subs = tmp_path / "subs"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(subs)], check=True)
    (subs / "README.md").write_text("seed\n")
    subprocess.run(["git", "-C", str(subs), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(subs), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed"], check=True)
    subprocess.run(["git", "-C", str(subs), "push", "-q", "-u", "origin", "HEAD"], check=True)
    media = tmp_path / "media"
    (media / "One Pace").mkdir(parents=True)
    (media / "Naruto").mkdir()
    tools = tmp_path / "tools"
    tools.mkdir()
    (tools / "export_subtitles.py").write_text(
        "import sys\nopen({!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\nprint('ok')\n".format(str(tmp_path / "calls.log"))
    )
    (tools / "render_readme_table.py").write_text("print('rendered')\n")
    return subs, media


def _run(tmp_path, subs, media, **env):
    e = {
        "PATH": os.path.dirname(sys.executable) + os.pathsep + os.environ["PATH"],
        "SUBS_REPO": str(subs),
        "MEDIA_ROOT": str(media),
        "APP_DIR": str(tmp_path),
        "HOME": str(tmp_path),
        **{k: v for k, v in os.environ.items() if k.startswith("GIT_CONFIG_")},  # conftest: no commit signing
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if p),
        **env,
    }
    return subprocess.run(["sh", str(ROOT / "tools" / "publish_subtitles.sh")], env=e, capture_output=True, text=True)


def test_newline_separated_shows_keep_names_with_spaces_whole(tmp_path):
    subs, media = _setup(tmp_path)
    r = _run(tmp_path, subs, media, SHOWS="One Pace\nNaruto")
    assert r.returncode == 0, r.stderr
    calls = (tmp_path / "calls.log").read_text()
    assert "--show One Pace" in calls
    assert "--show Naruto" in calls
    assert calls.count("--show ") == 2


def test_a_space_separated_value_fails_loudly_instead_of_reporting_nothing_changed(tmp_path):
    subs, media = _setup(tmp_path)
    r = _run(tmp_path, subs, media, SHOWS="One Pace Naruto")
    assert r.returncode != 0, "a NAME that is not a directory must not exit 0 as 'nothing changed'"
    assert "One Pace Naruto" in r.stderr and "newline-separated" in r.stderr
