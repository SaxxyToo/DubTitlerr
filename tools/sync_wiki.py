#!/usr/bin/env python3
"""Publish docs/wiki from this repository to the GitHub wiki.

`docs/wiki/` in the repository is the source of truth. The wiki is a second
rendering of the same pages, so this tool copies them to `<owner>/<repo>.wiki.git`
with the links rewritten for wiki URLs.

    python3 tools/sync_wiki.py --dry-run     # render and diff, change nothing
    python3 tools/sync_wiki.py --check       # has the published wiki fallen behind? exit 1 if so
    python3 tools/sync_wiki.py               # publish, then verify what landed
    python3 tools/sync_wiki.py --ref v0.9.0  # publish a tag instead of origin/main

What it rewrites, and why:

- `Page.md` -> `Page`. The wiki serves a page at `/wiki/Page`; a link to `Page.md`
  does not resolve there.
- `../PLAN.md`, `../research/...`, `../../README.md` and friends -> the matching
  `https://github.com/<owner>/<repo>/blob/<branch>/...` URL, because the wiki has
  no `docs/` parent to walk up into.

Absolute targets (`https://`, `#anchor`, `mailto:`) are left alone. Files whose
name starts with `_` (`_Sidebar.md`, `_Footer.md`) are published unchanged.

The first page has to exist before the wiki's git repository does: GitHub creates
`<repo>.wiki.git` only when a page is saved in the web UI, and there is no API to
create it. If the clone says "Repository not found", open
`https://github.com/<owner>/<repo>/wiki/_new`, save a page called `Home`, and run
this again.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

WIKI_DIR = "docs/wiki"
PAGE_LINK = re.compile(r"\]\(([^)\s]+)\)")
HREF = re.compile(r'href="(/[^"]*/wiki(?:/[^"]*)?)"')
ANCHOR_ID = re.compile(r'id="(?:user-content-)?([^"]+)"')


def run(cmd: list[str], cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, check=False)
    if check and proc.returncode != 0:
        raise SystemExit(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout}{proc.stderr}")
    return proc


def repo_facts() -> tuple[str, str, str]:
    """owner, repo and the branch that repo-relative links should point at."""
    url = run(["git", "remote", "get-url", "origin"]).stdout.strip()
    match = re.search(r"github\.com[:/]+([^/]+)/([^/.]+?)(?:\.git)?$", url)
    if not match:
        raise SystemExit(f"cannot read owner/repo from the origin remote: {url}")
    owner, repo = match.group(1), match.group(2)
    remote = run(["git", "symbolic-ref", "--short", "refs/remotes/origin/HEAD"], check=False)
    branch = remote.stdout.strip().split("/", 1)[1] if remote.returncode == 0 else "main"
    return owner, repo, branch


def export(ref: str, dest: Path) -> list[str]:
    """Extract `<ref>:docs/wiki/**` into dest and return the file names."""
    archive = subprocess.run(["git", "archive", ref, WIKI_DIR], capture_output=True, check=False)
    if archive.returncode != 0:
        raise SystemExit(f"git archive {ref} failed: {archive.stderr.decode(errors='replace')}")
    untar = subprocess.run(["tar", "-x", "-C", str(dest)], input=archive.stdout, capture_output=True, check=False)
    if untar.returncode != 0:
        raise SystemExit(f"tar failed: {untar.stderr.decode(errors='replace')}")
    src = dest / WIKI_DIR
    if not src.is_dir():
        raise SystemExit(f"{ref} has no {WIKI_DIR}/")
    names = sorted(path.name for path in src.glob("*.md"))
    if "Home.md" not in names:
        raise SystemExit(f"{ref}:{WIKI_DIR} has no Home.md, so the wiki would lose its landing page")
    return names


def rewrite(text: str, pages: set[str], base_url: str) -> str:
    def fix(match: re.Match[str]) -> str:
        target = match.group(1)
        if target.startswith(("http://", "https://", "#", "mailto:")):
            return match.group(0)
        path, _, fragment = target.partition("#")
        suffix = f"#{fragment}" if fragment else ""
        if path.endswith(".md") and path[:-3] in pages:
            return f"]({path[:-3]}{suffix})"
        if path.startswith(("../", "./")):
            resolved = os.path.normpath(os.path.join(WIKI_DIR, path))
            if not resolved.startswith(".."):
                return f"]({base_url}/{resolved}{suffix})"
        return match.group(0)

    return PAGE_LINK.sub(fix, text)


def fetch(url: str, attempts: int = 3, pause: float = 20.0) -> str:
    """Fetch a rendered wiki page, retrying while GitHub's render cache catches up."""
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as error:
            if error.code != 404 or attempt == attempts - 1:
                raise SystemExit(f"{url} returned {error.code}") from error
            time.sleep(pause)
    raise SystemExit(f"{url} never became available")


def verify(owner: str, repo: str, pages: set[str]) -> bool:
    """Every page renders, and every cross-page link and anchor resolves."""
    base = f"https://github.com/{owner}/{repo}/wiki"
    html = {page: fetch(f"{base}/{page}") for page in sorted(pages)}
    ids = {page: set(ANCHOR_ID.findall(text)) for page, text in html.items()}
    broken: list[str] = []
    checked = 0
    for page, text in html.items():
        body = text[text.find("gollum-markdown-content") :] or text
        for href in set(HREF.findall(body)):
            target = href.split("/wiki", 1)[1].lstrip("/")
            name, _, fragment = target.partition("#")
            name = name or "Home"
            checked += 1
            if name not in pages:
                broken.append(f"{page} -> {name} (no such page)")
            elif fragment and fragment not in ids[name]:
                broken.append(f"{page} -> {name}#{fragment} (no such anchor)")
    if broken:
        print(f"verify  FAILED, {len(broken)} broken of {checked} links")
        for line in broken:
            print(f"  {line}")
        return False
    print(f"verify  {len(html)} pages render, {checked} cross-page links resolve")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ref", default="origin/main", help="commit or tag to publish (default: origin/main)")
    parser.add_argument(
        "--check",
        action="store_true",
        help="compare the published wiki with this tree and exit 1 when they differ; writes nothing",
    )
    parser.add_argument("--dry-run", action="store_true", help="render the pages and diff, change nothing")
    parser.add_argument("--prune", action="store_true", help="delete wiki pages that no longer exist in docs/wiki")
    parser.add_argument("--message", default=None, help="commit message")
    parser.add_argument("--no-verify", action="store_true", help="skip the fetch-and-check pass")
    parser.add_argument("--workdir", default=None, help="reuse a wiki clone here instead of a temp dir")
    args = parser.parse_args()

    owner, repo, branch = repo_facts()
    base_url = f"https://github.com/{owner}/{repo}/blob/{branch}"
    print(f"source  {args.ref}:{WIKI_DIR}")
    print(f"target  https://github.com/{owner}/{repo}.wiki.git")

    work = Path(args.workdir or tempfile.mkdtemp(prefix="wiki-sync-"))
    work.mkdir(parents=True, exist_ok=True)
    export_dir = Path(tempfile.mkdtemp(prefix="wiki-export-"))
    try:
        names = export(args.ref, export_dir)
        pages = {name[:-3] for name in names if not name.startswith("_")}
        rendered = {name: rewrite((export_dir / WIKI_DIR / name).read_text(encoding="utf-8"), pages, base_url) for name in names}
        print(f"pages   {len(pages)} pages, {len(names) - len(pages)} wiki-only file(s)")

        clone = work / "wiki"
        if clone.exists():
            shutil.rmtree(clone)
        cloned = run(["git", "clone", "--quiet", f"https://github.com/{owner}/{repo}.wiki.git", str(clone)], check=False)
        if cloned.returncode != 0:
            print(cloned.stderr)
            raise SystemExit(
                "cannot clone the wiki. If that says 'Repository not found', the wiki has no pages yet: "
                f"open https://github.com/{owner}/{repo}/wiki/_new, save a page called Home, and re-run."
            )

        changed = [
            name
            for name, text in rendered.items()
            if not (clone / name).exists() or (clone / name).read_text(encoding="utf-8") != text
        ]
        stale = [
            path.name
            for path in sorted(clone.glob("*.md"))
            if path.name not in rendered and path.name not in {"_Footer.md", "_Header.md"}
        ]

        if args.check:
            behind = [name for name in changed if (clone / name).exists()]
            missing = [name for name in changed if not (clone / name).exists()]
            print(f"drift   {len(behind)} behind, {len(missing)} missing, {len(stale)} only on the wiki")
            for name in behind:
                print(f"  behind  {name}")
            for name in missing:
                print(f"  absent  {name} (the wiki does not have it)")
            for name in stale:
                print(f"  extra   {name} (no longer in {WIKI_DIR})")
            if not changed and not stale:
                print("in sync: the published wiki matches this tree")
                return 0
            print(f"the published wiki does not match {args.ref}; publish it with `python3 tools/sync_wiki.py`")
            return 1

        for name in changed:
            (clone / name).write_text(rendered[name], encoding="utf-8")
        if args.prune:
            for name in stale:
                (clone / name).unlink()

        print(f"changes {len(changed)} written, {len(stale)} stale" + ("" if args.prune else " (kept, pass --prune)"))
        for name in changed:
            print(f"  M {name}")
        for name in stale:
            print(f"  {'D' if args.prune else '?'} {name}")

        if not changed and not (stale and args.prune):
            print("already in sync, nothing to push")
            return 0
        if args.dry_run:
            print("dry run, nothing committed")
            return 0

        run(["git", "add", "-A"], cwd=clone)
        message = args.message or (
            f"wiki: sync from docs/wiki at {run(['git', 'rev-parse', '--short', args.ref]).stdout.strip()}"
        )
        run(["git", "commit", "--quiet", "-m", message], cwd=clone)
        push = run(["git", "push", "origin", "HEAD:master"], cwd=clone, check=False)
        print(f"push    {'ok' if push.returncode == 0 else 'FAILED'}")
        if push.returncode != 0:
            print(push.stderr)
            return 1
        head = run(["git", "rev-parse", "HEAD"], cwd=clone).stdout.strip()
        print(f"        {head[:12]}")

        if args.no_verify:
            return 0
        return 0 if verify(owner, repo, pages) else 1
    finally:
        shutil.rmtree(export_dir, ignore_errors=True)
        if not args.workdir:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
