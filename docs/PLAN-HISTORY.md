# Plan history: decisions before the 2026-12-20 overhaul

This is the decisions log of [`PLAN.md`](PLAN.md) as it stood before the owner's plan interview
on 2026-12-20 (#388). It is kept for reference only. Where it conflicts with `PLAN.md`, `PLAN.md`
wins. Several rows are superseded; the current log says which.

| Date | Decision |
|---|---|
| 2026-12-20 | **Captions-first reconsidered (#360), superseding the 2026-12-19 rejection.** When the release carries a measured dub-caption track, the cards use the captions' words, timed from our transcript, then the normal reflow and presentation; repair is skipped. Automatic, not a setting; anything uncertain falls back to the transcript. Scorers and the harness leave these episodes out. |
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
| 2026-12-19 | Captions-first is rejected. (Superseded 2026-12-20, #360.) |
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
