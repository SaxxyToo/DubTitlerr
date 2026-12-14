# Branch audit — 2026-12-13

Every branch in the local clone and on `origin`, checked against `origin/test` (the only
branch that matters until release). The question per branch: **does it carry any line of
work that is not already in `test`?**

## Method

`git cherry` is not enough — the repo has been squash-merging for weeks, so a branch keeps a
commit whose patch is already upstream and `rev-list --count` reports it as "ahead". The test
used here is behavioural: for each branch, take every line its own diff adds (three-dot, so
against its merge base), and ask whether that exact line exists in `test`'s copy of the same
file. Branches that delete behaviour were additionally checked by reading `test` for the
code the branch was meant to remove.

## Result

**No branch carries work that is missing from `test`.**

| branch | added lines | absent from `test` | verdict |
|---|---|---|---|
| feat/metrics-and-track | 36 | 0 | contained |
| feat/linebreak-rules | 98 | 0 | contained |
| feat/timing-polish | 66 | 0 | contained |
| fix/continuation-punctuation | 75 | 0 | contained |
| fix/conn-holders-in-secrets-export | 16 | 0 | contained |
| build/single-image | 213 | 0 | contained |
| feat/style-epoch | 287 | 11 | superseded — `test` has a NEWER style (`STYLE_EPOCH=2`, 52 px / 2.5 outline / 0.8 shadow) than the branch's 51 px / 2.3 / 1 |
| feat/syntax-line-breaks | 119 | 13 | superseded — `test`'s `reflow.py` has the same determiner/auxiliary/pronoun sets plus later rules |
| fix/dialogue-metrics | 26 | 6 | superseded — `test` derives the font from `dialogue_style.DEFAULT_FONT` instead |
| fix/dialogue-metrics / style-epoch sizing | — | — | superseded — 42-char budget is in `test` at 52 px, the branch's 51 px is the older value |
| chore/release-0.4.32 … 0.5.4 | 1 each | version strings | superseded — `test` is at 0.5.4 |
| chore/subtitle-quality-epochs | 5 | 4 | superseded — those epochs shipped as 18–20 |
| feat/numbers-and-cps | 24 | 1 | contained (`test` has `RESTORATION_EPOCH` handling) |
| revert/restoration-epoch | 12 | 0 | contained — the "newer epoch is current on downgrade" branch is verbatim in `test:restoration.py:763-769` |
| feat/free-model-lane, backup/free-lane-pre-rebase, free-lane/fix-fallback-format | — | doc text only | superseded — #195/#197/#198 carried the same content and `test` has the newer versions |
| fix/timing-quality-silence | 138 | 4 | superseded — the 4 lines are `TEXT_VERSION = 17` and the raw-gap split fallback that `test` deliberately removed in v19 |

## Conclusion

`test` is the union, and it is ahead: it holds work that only ever existed there (the free
lane, the pacing guard, the measured-only split tier). The stale branches are snapshots from
before the squash-merges; keeping them invite a future agent to "restore" an older style or
reintroduce the raw-gap fallback.

Branches are deleted after a `git bundle` backup of every local branch is written to
`/root/backups/dubtitlerr-branches-20261213.bundle`.
