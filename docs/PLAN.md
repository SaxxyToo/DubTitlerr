# Plan: direction, roles and how agents work together

Approved by the owner on 2026-12-19. This is the **single source of direction** for everyone,
human or agent, working on this fork. Read it before starting any work. It supersedes the
"Now" and "Next" sections of [`wiki/Roadmap.md`](wiki/Roadmap.md) and any older handoff. If
something conflicts with the owner, the owner wins: ask.

Items marked **[owner]** wait on an owner decision. No agent starts them on its own.

## 1. Direction

**Goal: near-perfect English subtitles from one pipeline that every episode runs.**
"Near-perfect" means both the right words (accuracy) and subtitles that read well
(presentation).

Standing rules:

1. **One pipeline for every episode.** One transcription pass, the same repair, the same QC. No
   per-episode or per-show modes, no new opt-in switches, no special path for episodes that have
   dub captions. Using dub captions as the subtitle text ("captions-first") is rejected.
2. **Measure before shipping.** An accuracy change merges only with before/after numbers from the
   ground-truth scorer, checked show by show. "Repaired N lines" or "admitted N" is not a result.
   Report punctuation-only changes separately from word changes.
3. **Fix the default path.** If an idea helps only some episodes, say so, but don't add a switch
   for it.

### What the measurements say

The ground truth is the native English dub-caption track that 257 library episodes carry. Word
error is measured against it, show by show.

| Stage | Word error |
|---|---|
| Raw transcription | 7.9% |
| After generate (glossary, filters) | 7.3% |
| After repair = shipped | 6.8% |

The shipped row pools delivered files built at three text versions (16, 18 and 21 on the 212
tuning episodes), against cards that are all version 21. On the 92 same-version episodes delivery
adds one net error; the rest of the gap is version drift, not a pipeline stage (#321). Treat the
shipped figure as legacy until the library is re-run on one configuration (#291); the raw,
generated and repaired rows are one lineage.

- About 40% of the remaining error is words the transcription never wrote. No text step can
  recover those.
- With one pass, the levers left are **name matching**, **which lines go to repair
  (targeting)**, and **the repair model**.
- The answer key is calibrated (#288): on contested lines the captions were right about three
  times in four. Some "errors" are still places where the captions paraphrase the audio.
- **Final holdout:** two of the gold shows are reserved and never used for tuning or fitting.
  A fitted or tuned change reports its result on them separately before it merges.
- **Per-show report:** every accuracy PR reports, per show and before/after, deleted, inserted
  and substituted words, name errors, and correct words that repair damaged.
- The gold set only holds episodes that *have* dub captions. Anything that uses the reference
  track can look better there than on translation-only episodes, so such changes must also be
  scored with the dub captions hidden.

## 2. Phases

### Phase 0: Consolidate

- [x] Back up all unpushed local work to `archive/*` branches (#274).
- [x] Move the ground-truth scorer and the end-to-end harness into `tools/gold/` (code only; no
      caption text or databases ever enter the tree) (#275; harness safety #309).
- [x] Prune stale remote branches after checking each is merged or dead (#276).
- The pipeline **stays stopped** until Phase 1 lands. [owner, decided 2026-12-19]

### Phase 1: Land the measured one-path accuracy changes

Each item is one PR, based on `main`, with **no on/off switch**, and the scorer's numbers in the
description.

1. **Scorer:** numbers read as words ("2" = "two"). This sets the 6.8% baseline that later PRs
   compare against.
2. **Reference-track offset sync:** detect and correct caption tracks that run offset from the
   audio, so repair gets the right reference line. On offset tracks, the share of targets whose
   reference shares no word with the line drops from 80% to 9%.
3. **Name matching:** one-letter insertions and deletions, and looser sound-alike matching for
   capitalised words. Measured: +341 words on 257 episodes, no show worse.
4. **Scored repair targeting, with reference agreement:** a fitted score replaces the
   confidence rule for picking repair targets. Validated by holding out each show. Must also be
   scored with the dub captions hidden before merging.
5. **English originals are never repaired or published.** [owner, decided 2026-12-19]

**Status (2026-12-20):** items 1–5 are merged: the scorer (#277), offset sync (#278), name
matching (#279, with follow-up #324 / #318), scored targeting (#280 via #315), and English
originals (#281). The repair guard against unsupported deletions and additions (#293 via #320)
also landed. Still open before Phase 1 is done: the English-original probe hardening (#307) and
the scorer's lineage check (#321).

**Parked, not merged** (they conflict with rule 1): extra transcription passes ("second
opinions"), voting between passes, showing other passes to repair, and a gate that only applies
under dub-caption references.

**Step 3 (#271, #272):** re-score on the gold harness after item 4. Merge only if shipped word
error drops; otherwise close. **Closed (#282):** it scored worse (+1.0 pts tuning, +1.2 pts
holdout).

### Phase 2: Presentation

Most of the house style spec has landed (#180 line breaks at syntax, #181 font size, #182
numbers). Verify the rest against current code, measure, then fix:

- [ ] Gap chaining: close 3–11-frame gaps to 2 frames.
- [ ] End trim and silence clamp: end about 0.5 s after speech.
- [ ] Font size and line length agree: 52 px with 42 characters, or 63 px with 37–38.
- [ ] Characters per second stays an audit flag, not a gate (dubtitles are verbatim).

### Phase 3: Calibrate, choose the repair model, then one library configuration

Order matters here. Calibration comes first, so that caption paraphrases don't skew the model
choice, and the library re-run waits for Phase 4's safeguards. [owner, decided 2026-12-19]

- [x] **[owner] Calibrate the answer key first.** Done 2026-12-19 (#288): on contested lines the
      dub captions were right 28 of 37 decisive times, ours 4. The answer key holds; true shipped
      error is roughly 6.1% rather than 6.8% (small sample, directional).
- [ ] **[owner]** Repair-model comparison (paid calls). Score both reference regimes: gains
      with translation-only references are small for every model, so that regime alone may not
      separate them.
- [ ] Freeze the winner and re-run the library on one configuration. **Preconditions:**
  - Phase 4's crash recovery, budget caps and safe publication are merged and deployed.
  - Every episode records the model, configuration, code revision and input fingerprints.
  - Run a representative batch first, and review quality, cost and runtime per episode before
    scaling up. [owner approves each step]
- [ ] **Sourced and generated dubtitles, both selectable by the viewer** (#285).
      [owner, decided 2026-12-19] Generation still runs for every episode (rule 1). Where a
      sourced dubtitle exists, it's delivered alongside ours under its own name, and the viewer
      picks either in the player. Embedded dub-caption tracks stay in the video and are already
      selectable.
  - Today ours and sourced share the `.dub.en` name, so delivering ours renamed the sourced file
    to `.bak`, which players ignore. That left 364 files hidden.
  - Steps: a provenance inventory; distinct names (ours `.eng.dubtitles.*`, sourced
    `.dub.en.*`), verified in Plex and Jellyfin; a guard so the pipeline never hides a sourced
    file; then restore the hidden ones (a media change, so owner-approved).
- [ ] Remove the already-delivered dubtitles for English-original shows (ops, owner-approved).
- [ ] Find a reference for shows with none; find out what the review queue actually holds.

### Phase 4: Reliability

Merged (#287): the deterministic crash-resume test (#229, #289), per-episode quality reports
(#292, #310), the ASR-backend preflight (#294), and budget estimates with caps (#311, with the
retry fix #322). Also merged: storage and publication hardening (#313, with the suffix-ownership
fix #323) and the quota day boundary (#312). Still to do before the library re-run: deploy them
(owner-approved).

### Phase 5: Words the transcription never wrote

About 40% of the remaining error is caption words missing from the transcription, mostly inside
lines it did hear. Text steps can't recover them, but the audio preparation inside the single
pass can still be improved. After calibration (some caption repeats may not be spoken), trace
the confirmed omissions through:

- [ ] Downmixing surround audio to the transcription input
- [ ] Voice-activity detection
- [ ] Segment and chunk boundaries
- [ ] Overlapping speech

Same rules: one pass, no switch, scored show by show. The repetition filter decision stands.

### Phase 6: Upstream

Coordination with upstream is under way in #199. Upstream maintains the sidecar default
(`<stem>.eng.dubtitles.ass`), is building the ASR result and confidence contract first
(upstream #180 for upstream #112), and will then invite a fork PR for the endpoint ASR client.
It is also starting a state store from this fork's schema notes.

- Upstream is not this fork's history (the histories share no ancestor) and uses a flat layout.
  Contributions are **ported** PRs that follow upstream's own `AGENTS.md`, not merges.
- Next contribution: the endpoint ASR client against upstream's contract, when they invite it.
- Keep a list in #199 of fork fixes that would help upstream, bugfixes first.

## 3. Roles

| Who | Lane | Owns | Never does |
|---|---|---|---|
| **Owner** | Direction and approvals | This plan; merging to `main`; releases and deploys; pipeline start/stop; paid API spend; media changes; upstream relationship | |
| **Claude Code** | Accuracy and presentation | Scorer and harness; Phases 1–2; the model-test harness; landing every accuracy change, whoever researched it | Deploy, start/stop the pipeline, change media, merge its own PRs |
| **Hermes** | Operations and research | Deployment, backups and CI health; Phase 4; media changes the owner approves; research and analyses for any lane | Land accuracy code (glossary, targeting, repair, gates). It hands patches to Claude as evidence. |
| **Codex** | Review | Reviews every PR against this plan and `AGENTS.md`: scorer evidence present, no new mode or switch, ask-first list respected, nothing from a parked change | Write plans or backlogs; push to `main` |

Research can come from anyone. **One lane lands each kind of change.** If two agents need the
same file, the issue says who goes first.

## 4. How agents communicate

1. **The board is GitHub issues**, labelled `lane:accuracy`, `lane:presentation`, `lane:ops` or
   `lane:review`, plus `phase:0`–`phase:6`, and `owner-decision` where the owner must decide.
   No work starts without an issue.
2. **Status** goes on the issue as one comment at the end of each work session:
   ```
   Agent: <Claude|Hermes|Codex>   Date: <YYYY-MM-DD>
   Done: …   Measured: …   Blocked on: …   Next: …   Needs owner: …
   ```
3. **Handoffs go in the issue**, not in new files. Reply to a review where it was written.
4. **Label who is speaking.** Text passed from one agent to another starts with `From <agent>:`.
   Agent text must never arrive looking like the owner wrote it.
5. **Decisions** go in section 5 with a date, so nobody re-proposes a rejected idea.
6. **Public repository:** issues, PRs and commits hold counts only. No subtitle text, host
   names, local paths, keys or personal email addresses. Commit as the GitHub noreply address.

## 5. Decisions log

| Date | Decision |
|---|---|
| 2026-12-19 | #307: an English-original probe failure is **fail closed** — skip the episode this pass and retry later, never process it on an unreadable track list. The fail-open alternative (process it and record why) is rejected: one ffprobe error would carry an English original through repair and publish. |
| 2026-12-19 | This plan and its roles are approved. |
| 2026-12-19 | One pipeline for every episode; no new modes or opt-in switches. |
| 2026-12-19 | Captions-first is rejected. |
| 2026-12-19 | One transcription pass by default; no multi-pass transcription. |
| 2026-12-19 | Generate's repetition filter stays. The apparent words lost in generate were mostly a scorer artifact. |
| 2026-12-19 | Pipeline stays stopped until Phase 1 lands. |
| 2026-12-19 | English originals are excluded: never repaired or published. |
| 2026-12-19 | Keep sourced and generated dubtitles side by side and compare them. Refined the same day: **both are delivered and the viewer chooses either one in the player.** |
| 2026-12-19 | The listening check is done: the dub captions hold up as the answer key (#288). |
| 2026-12-19 | GitHub is on for agents, within their lanes; the owner merges. |
| 2026-12-19 | From Codex's review: calibration moves ahead of the model comparison; the library re-run waits for Phase 4's safeguards and starts with a representative batch; two gold shows are a final holdout; omissions at the transcription input become Phase 5. |
| 2026-12-19 | Songs and signs stay in the dubtitle track as the release draws them (#299). Scorers and QC read only our dialogue style. |
| 2026-12-19 | #278 (reference offset sync) merged on reference-quality evidence; its word-error effect is measured on the holdout before #291. |
| 2026-12-18 | The step-3 "reachability" numbers are retracted (seeded verdicts, not human review). |
