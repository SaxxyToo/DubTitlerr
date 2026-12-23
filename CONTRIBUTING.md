# Contributing

Thanks for looking. DubTitlerr transcribes English-dub audio into subtitles, repairs them with a
language model, merges the signs/songs track, and writes the result into a media library. A bad
change can burn hours of GPU time or leave an episode's subtitle track worse than before, so the
bar is deliberate: small changes, real evidence, no silent behaviour changes.

This project is a fork of [XenaRathon/DubTitlerr](https://github.com/XenaRathon/DubTitlerr) and is
GPL-3.0. Keep the upstream credit.

## Setup

- **Python 3.13 or newer.** That is the image's interpreter, what CI tests, and what
  `scripts/check.sh` runs: one version, not a range. `uv` is what the checks use;
  `pip install -e ".[dev]"` works too.
  In-process ASR (`ASR_BACKEND=local`) needs the `local` extra, so a machine that runs the
  pipeline locally installs `.[dev,local]`; endpoint-only work and the test suite do not.
- **ffmpeg and mkvtoolnix** if you are exercising the pipeline (the images bake both in).
- **Docker** only if you are testing the images or the shell loops under dash.
- The repair stage calls an OpenAI-compatible chat endpoint; tests mock every model call and need
  none.

```sh
uv venv && . .venv/bin/activate
uv pip install -e ".[dev]"
```

## Before you change code

Read [`AGENTS.md`](AGENTS.md). It is the working contract: atomic writes, stage outcomes,
incremental persistence, version stamps, and the ask-first list.

**Ask the maintainer first** when a change touches card timing, transcript provenance,
output-version migration, glossary admission policy, or anything that replaces media in place.
Those decide what ships into a library.

Write the failing test first. Tests mock HTTP and model calls and use fake credentials.

## Checks

```sh
scripts/check.sh          # ruff + the full Python suite
scripts/check.sh --dash   # also the shell loops under dash (needs Docker)
scripts/install-hooks.sh  # optional: a pre-commit hook that runs check.sh --fast (ruff only)
```

Both must finish clean before a PR. CI runs the same gate on Python 3.13 -- the image's own
interpreter, with the package versions uv.lock resolves -- plus the review
UI's svelte-check, build, unit tests and Playwright suite.

If you touched the web UI:

```sh
cd web
npm ci
npm run check
npm run build
npm test
npx playwright test
```

## Where things live

| Path | What |
| --- | --- |
| `dubtitlerr/core/` | Shared leaves: atomic file, settings state, reference tracks, decisions |
| `dubtitlerr/pipeline/` | generate → repair → hallucination → reflow/punctuation → signs merge → mux/publish |
| `dubtitlerr/glossary/` | Building a show's glossary from its wiki, the answers given to it, locking |
| `dubtitlerr/review/` | Web server, API v1, glossary editor, run requests |
| `dubtitlerr/settings/` | Registry, store, connections, notifications |
| `web/` | Svelte review UI |
| `gen_loop.sh`, `merge_pass.sh`, `container_run.sh` | Supervisors; the most fragile surface |
| `docs/wiki/` | Tutorial, how-to, reference and rationale pages |

## Branches and pull requests

`main` is protected: every change lands through a pull request, required checks must be green,
and the branch is deleted on merge. There are no direct pushes, including version bumps.

- Branch from `main` and name it for the change: `feat/...`, `fix/...`, `test/...`, `docs/...`,
  `chore/...`. A worker/card branch is deleted when its PR merges; a merged branch left behind
  is how a branch list turns into sixty refs.
- One concern per PR. A version bump is its own PR.
- Conventional Commits with a scope where it fits: `fix:`, `feat:`, `docs:`, `test(web):`,
  `chore:`. The `pr-title` check enforces the shape; it does not enforce taste.
- Fill in the PR template; "tests pass" needs the command and its result.
- Do not commit secrets, config volumes, media, or the `graphify-out/` cache.
- A merge is not a release. Tags are cut deliberately from `main`; see
  [Cut a release](docs/wiki/How-To-Guides.md#cut-a-release).

## Reporting a problem

Include the release (`python3 -m dubtitlerr --version`), the stage outcome
(`<stem>.dubtitles.stages.json`), and the relevant log lines. A publish-gate or stage failure
without its detail is not reproducible.
