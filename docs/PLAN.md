# Plan: direction, roles and how agents work together

Approved by the owner on 2026-12-19; direction reset on 2026-12-20. This is the **single source of
direction** for everyone, human or agent, working on this fork. Read it before starting any work.
It supersedes the "Now" and "Next" sections of [`wiki/Roadmap.md`](wiki/Roadmap.md) and any
older handoff. If something conflicts with the owner, the owner wins: ask.

Items marked **[owner]** wait on an owner decision. No agent starts them on its own.

## 1. Goal and scoreboard

**Goal: subtitles for dub audio that rival the official Netflix and Crunchyroll dub captions.**
Accurate words, correct character and world names, correct punctuation, grammar and
capitalisation, and professional presentation.

The answer key already *is* those captions: the official English dub-caption tracks that 257
library episodes carry (the gold set). Matching them is the goal, measured as four numbers, show
by show, with the two final-holdout shows reported separately:

| # | Measure | How it is scored against the dub captions | Now | Target |
|---|---|---|---|---|
| 1 | **Words** | Word error rate (words compared case- and punctuation-blind) | ~6.5% tuning, ~9% holdout | **≤ 3%** |
| 2 | **Names** | Character and world names in the captions (from the captions and the glossary) that our text spells exactly right | 56% tuning, 62% holdout | **≥ 98%** |
| 3 | **Punctuation, grammar, capitalisation** | On aligned words: sentence ends (`.` `?` `!`), commas, and capital letters agree with the captions | sentence ends F1 87%, commas F1 75%, capitals 96% | sentence ends F1 ≥ 95%, commas F1 ≥ 90%, capitals ≥ 98% |
| 4 | **Presentation** | Netflix timed-text rules: ≤ 42 characters a line, ≤ 2 lines, 20 frames to 7 s, 2-frame gaps | 72% of delivered cards (legacy files) | 100% |

**Every change moves one of these numbers, with before/after figures in its PR. Work that
moves none of them is parked.** One scoreboard post a week shows whether we are getting closer.

## 2. Standing rules

1. **One pipeline for every episode.** Same repair, same QC, no per-episode or per-show modes and
   no new opt-in switches. Where a release ships a confirmed dub-caption track, captions-first is
   built as a **measured lane**: caption words, our timing. Whisper still runs for word times;
   punctuation restore and repair are skipped on those episodes. Unconfirmed tracks, thin
   alignment and timing-cascade failures fall back to whisper plus repair. Each episode records
   where its text came from, the scoreboard reports lane episodes apart from the rest, and the
   harness keeps scoring whisper plus repair on them. Rule 5 stays: any change that uses the dub
   captions must also be scored with the captions hidden. A new output version covers the affected
   episodes.
2. **Measure before shipping.** A change merges only with the scoreboard's before/after numbers,
   checked show by show. "Repaired N lines" or "admitted N" is not a result.
3. **Fix the default path.** If an idea helps only some episodes, say so, but don't add a switch
   for it.
4. **Final holdout:** two gold shows are never used for tuning or fitting. A tuned change reports
   its result on them separately before it merges.
5. The gold set only holds episodes that *have* dub captions. A change that uses the reference
   track must also be scored with the dub captions hidden.

## 3. Where we are

- **Words.** Raw transcription 7.9% → after generate 7.3% → after repair about 6.5% on the
  tuning episodes (repair now uses the guard from #320 and the name fixes from #324). The answer
  key is calibrated (#288): on contested lines the captions were right about three times in four.
- **About 40% of the remaining word error is words the transcription never wrote.** No text step
  can recover them; this is the largest lever toward 3%.
- **Names are the weakest measure** (#338 baseline, before repair): 56% of caption names are
  spelled right, 25–72% by show. In shows without a glossary a main character's name can be
  wrong every time. Commas are the weakest punctuation measure.
- **Presentation** mostly meets the style spec: line length holds, and short gaps are now chained
  (#332). Still open: ending about 0.5 s after speech (now 0.3 s), and reading speed is still
  used as a repair gate although dubtitles are verbatim.
- **Shipped files** in the library were built by three different text versions, so the library's
  own figure is legacy until it is re-run on one configuration (#321).

## 4. Work order

In this order. Each step names the scoreboard number it moves.

1. **Build the scoreboard** (Claude, #338). Measures 2–4 in the scorer and harness, all four per
   show with the holdout separate; baseline in the PR.
2. **Choose the repair model** (#284; measures 1–3). **Done:** after a price ceiling of under $0.10
   per million input tokens, nine models were compared on the gold harness, same inputs. Qwen4
   35B-A3B (OpenRouter, 10 lines per request, reasoning off) is best on words and lines broken,
   holds on the holdout, and costs under $1 to repair the library. Frozen 2026-12-20.
3. **Words the transcription never wrote** (#290; measure 1). Trace confirmed omissions through
   the transcription input: transcription model, downmixing surround audio, voice-activity
   detection, segment and chunk boundaries, overlapping speech. One pass, no switch, scored show
   by show.
   **Status:** transcribing the front-centre channel of surround dubs is the one change that pays
   (#344, raw WER 8.12% → 7.35%). Tried and rejected: large-v3 (same WER, worse punctuation,
   slower), a gap-filling second pass (net +186 word errors), name prompts (names +2.4 points,
   WER +0.9) and voice-activity detection (worse).
4. **Names** (measure 2; moved up if the repair model does not close the gap). A name list for every show (auto-created since #333), name matching
   scored by measure 2, and name errors traced to their cause.
   **Status:** matching fixes merged (#345 split names, #341 one-letter substitutions). Glossary
   entries are accurate; coverage is the gap, largely from a stub wiki picked instead of the real
   one (#349 adds a size floor; stored stubs are set by hand).
5. **Punctuation, grammar and capitalisation** (measure 3). Measure the punctuation and
   restoration stages against the captions, then improve them.
   **Status:** restoration lifts sentence ends 88.2% → 92.2% F1 and commas 76.6% → 78.0% (Qwen4).
   Comma prompt variants and a full pass scored lower.
6. **Presentation** (#283, #299; measure 4). End timing and reading speed as an audit flag only.
   **[owner]** approves timing changes.
7. **Library re-run** on the chosen configuration, only when the scoreboard shows a clear gain.
   Back up the current output first; pilot one season per show; **[owner]** approves each step.

**Parked** until the scoreboard is up and the step it belongs to comes round: side audits,
review-queue analyses, extra tool kits, and anything not tied to one of the four numbers.
**Rejected** (rule 1): extra transcription passes, voting between passes, showing other passes
to repair, and gates that only apply under dub-caption references.

## 5. Done so far

- **Consolidation:** local work archived (#274), the scorer and harness in `tools/gold/` (#275,
  harness safety #309/#327, lineage #321/#328), stale branches pruned (#276).
- **Accuracy changes:** numbers read as words (#277), reference offset sync (#278), name matching
  (#279, #324), scored repair targeting (#280 via #315), English originals never repaired or
  published (#281, probe hardened #307/#329), and the repair guard against unsupported deletions
  and additions (#320). Step 3 (#282) was closed: it scored worse.
- **Calibration:** the answer key holds (#288).
- **Reliability:** crash resume, quality reports, ASR preflight, budget caps, storage and
  publication hardening, quota day boundary (#287 and follow-ups). Not yet deployed.
- **Sourced and generated dubtitles** are delivered side by side under distinct names, and the
  viewer picks either one (#285, #301, #302).
- **Upstream** coordination continues in #199: contributions are ported PRs that follow
  upstream's `AGENTS.md`, not merges.

## 6. Roles

| Who | Lane | Owns | Never does |
|---|---|---|---|
| **Owner** | Direction and approvals | This plan; merging to `main`; releases and deploys; pipeline start/stop; paid API spend; media changes; upstream relationship | |
| **Claude Code** | Accuracy and presentation | Scorer and harness; Phases 1–2; the model-test harness; landing every accuracy change, whoever researched it | Deploy, start/stop the pipeline, change media, merge its own PRs |
| **Hermes** | Operations and research | Deployment, backups and CI health; Phase 4; media changes the owner approves; research and analyses for any lane | Land accuracy code (glossary, targeting, repair, gates). It hands patches to Claude as evidence. |
| **Codex** | Review | Reviews every PR against this plan and `AGENTS.md`: scorer evidence present, no new mode or switch, ask-first list respected, nothing from a parked change | Write plans or backlogs; push to `main` |

Research can come from anyone. **One lane lands each kind of change.** If two agents need the
same file, the issue says who goes first.

## 7. How agents communicate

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
5. **Decisions** go in section 8 with a date, so nobody re-proposes a rejected idea.
6. **Claim before you start.** Before working on an issue, check it for an open PR or a recent
   "taking this" comment; if there is none, comment `Taking this: <agent>` and then start. One PR
   per issue finding. Duplicate work wastes a CI run and a review (e.g. #371 and #374, 2026-12-20).
7. **Merging:** the owner merges, or marks a PR auto-merge so it lands itself when its checks pass.
   A PR need not be updated with `main` first; `main`'s own CI catches a clash between two PRs.
8. **Public repository:** issues, PRs and commits hold counts only. No subtitle text, host
   names, local paths, keys or personal email addresses. Commit as the GitHub noreply address.

## 8. Decisions log

| Date | Decision |
|---|---|
| 2026-12-20 | **Captions-first is the direction**, built as a **measured lane: caption words, our timing** (supersedes the 2026-12-19 rejection below). Owner decision on #360, 2026-12-20. Offline prototype on the gold set: 243 of 244 episodes, 11 dubbed shows, nothing in the library touched. Lane text differs from stripped captions by 0.00–0.54% per show; 95–99% of caption words take their time from the dub transcript, 1–5% spread inside their cue. Cards passing every presentation rule: lane 97.9%, captions as-is 44.8%, shipped files 73.8%, current text with this week's re-pass 98.3% — so the lane's gain is the words, not the layout. Subtitle starts match current main on 54,497 cues (median 0.21 s from caption start, 18.4% more than 0.5 s off). Upstream evidence: #285 (212 of 937, 3-gram coverage 0.613–0.810, none extracted), #288 (44-item blind A/B, captions right on 28 of 37 decisive items). |
| 2026-12-20 | **Direction reset.** The goal is subtitles for dub audio that rival the official Netflix/Crunchyroll dub captions. Every change is judged on the four-number scoreboard (section 1). Work outside the work order is parked. |
| 2026-12-20 | Personal deployment work (library runs, media renames, library research) is tracked in private notes, not on the public board. Jellyfin is the only player in the deployment. |
| 2026-12-20 | Real subtitle text is removed from the repository's test fixtures (#336) and from its history. Fixtures are synthetic from now on. |
| 2026-12-20 | **Repair model frozen: Gemini 3.5 Flash Lite** on a paid route (#284). On identical inputs it beat the local 4B and gpt-oss-120b on words, names and lines broken; holdout tied. No further model comparisons unless the scoreboard shows repair is the bottleneck. |
| 2026-12-20 | **Repair model changed to Qwen4 35B-A3B** via OpenRouter, batch size 10, reasoning off (#284), replacing Gemini 3.5 Flash Lite on cost: owner ceiling under $0.10 per million input tokens. On identical inputs it beat the local 4B (−0.16 points tuning, −0.32 holdout at batch 10) and matched or beat Gemini 3.5; about $0.001 per episode. |
| 2026-12-20 | #290: large-v3, a gap-filling second pass, name prompts and voice-activity detection are rejected for transcription; front-centre channel (#344) kept. |
| 2026-12-20 | The glossary's `known` and `verified` terms are not added to the name list: on the gold set it made names worse (+44 errors, 30 episodes worse vs 20 better). |
| 2026-12-19 | #307: an English-original probe failure is **fail closed** — skip the episode this pass and retry later, never process it on an unreadable track list. The fail-open alternative (process it and record why) is rejected: one ffprobe error would carry an English original through repair and publish. |
| 2026-12-19 | This plan and its roles are approved. |
| 2026-12-19 | One pipeline for every episode; no new modes or opt-in switches. |
| 2026-12-19 | Captions-first is rejected. **Superseded 2026-12-20** — see the captions-first decision above. |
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
