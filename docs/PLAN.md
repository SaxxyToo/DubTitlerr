# Plan: direction, roles and how agents work together

Approved by the owner on 2026-12-19. Rewritten on 2026-12-20 from a full interview with the owner
(#388), where every earlier decision and rejection was looked at again. This is the **single source
of direction** for everyone, human or agent, working on this fork. Read it before starting any
work. It supersedes the "Now" and "Next" sections of [`wiki/Roadmap.md`](wiki/Roadmap.md), any
older handoff and the earlier decisions, now kept in [`PLAN-HISTORY.md`](PLAN-HISTORY.md). If
something conflicts with the owner, the owner wins: ask.

Items marked **[owner]** wait on an owner decision. No agent starts them on its own.

## 1. Goals and scoreboard

**Who we build for.** Most viewers have only two things: the English dub audio, and English
subtitles translated from the Japanese audio. Only some releases also carry the official English
dub captions. The plan is judged on what the first group gets.

There are two goals, one per kind of episode:

- **A. Whisper episodes** (the release has no qualifying dub-caption track). Subtitles for the dub
  audio that rival the official Netflix and Crunchyroll dub captions, built from the audio and the
  translation track alone: accurate words, correct names, correct punctuation, grammar and
  capitalisation, and professional presentation. **This is the main goal.**
- **B. Caption-lane episodes** (the release carries a measured dub-caption track). The captions'
  words kept exactly, with our timing and presentation, and a safe fallback to goal A whenever the
  track is uncertain. Correcting the captions toward the audio is not a goal.

**How the caption lane works** (confirmed in the interview):

- A track qualifies only by measurement: word-pair overlap with our transcript at least 0.55
  (`reftracks.OVERLAP_MIN`), official or fan-edited alike. Dub tracks measured 0.65–0.90,
  translation tracks 0.11–0.43.
- It falls back to goal A if the track has under 100 words, under 85% of its words line up with
  our recognition, or its cards cannot be timed.
- The captions' words are never changed: no repair, no glossary.
- Sound tags are stripped. Speaker labels stay exactly where the captions put them.
- Each word takes its time from our recognition. Words we did not hear are spread inside their
  caption's own window. The normal presentation pass then runs.
- A speaker change inside one caption becomes a new card or a `- ` dash, even past the reading
  speed limit.
- Signs and song lyrics come from the translation track, as on whisper episodes, plus any the
  caption track draws itself.

### Headline score (goal A)

The answer key is the official dub captions on the gold set (the library episodes that carry them).
The headline score copies what most viewers have: **the whisper path runs with the dub captions
hidden and only the translation track visible**, and its output is scored against the hidden
captions. Every number is reported show by show.

| # | Measure | How it is scored against the hidden dub captions | Now | Next milestone | Target |
|---|---|---|---|---|---|
| 1 | **Words** | Word error rate (case- and punctuation-blind) | 7.2% | **5%** | ≤ 3% |
| 2 | **Names** | Character and world names in the captions that our text spells exactly right | 70% | **80%** | ≥ 98% |
| 3 | **Punctuation, grammar, capitalisation** | On aligned words: sentence ends (`.` `?` `!`), commas, capital letters | ends F1 88%, commas F1 77%, capitals 96% | ends 92%, commas 82%, capitals 97% | ends ≥ 95%, commas ≥ 90%, capitals ≥ 98% |
| 4 | **Presentation** | Netflix timed-text rules: ≤ 42 characters a line, ≤ 2 lines, 20 frames to 7 s, 2-frame gaps | 98% of cards (current `main`, not yet in the library) | **99%** | 100% |

"Now" for measures 1–3 is the headline baseline of 2026-12-20 (#391): current `main` on 44
episodes from 11 shows, after repair. Repair lowers word error by 0.39 points there and lifts names
from 62% to 70%; with no translation track it changes nothing. The milestones stand against this
baseline.

### Other rows

- **Caption lane (goal B):** share of caption episodes that use the lane, why the rest fell back,
  caption words kept (must stay 100%), and measure 4. There is no answer key for lane timing, so a
  small owner listening check **[owner]** follows each timing change.
- **English originals:** scored as their own row, never mixed into the headline.
- **Non-gold signals:** on episodes without captions there is no answer key, so we watch signals
  that need none: ASR confidence, agreement with the translation track, measure 4, and fallback
  and failure rates. They catch a change that only fits the gold set.

**Every accuracy change moves one of these numbers, with before/after figures in its PR.** One
scoreboard post a week shows whether we are getting closer.

## 2. Standing rules

1. **One pipeline; automatic branches only.** Every episode goes through the same pipeline. It
   may branch automatically on a *measured* property of the episode (the caption lane branches on
   a caption track's measured overlap with our transcript), provided every branch is scored and
   falls back safely when the measurement is uncertain. No per-show modes, user-facing settings or
   opt-in switches.
2. **Measure before shipping.** An accuracy change merges only with the scoreboard's before/after
   numbers. "Repaired N lines" or "admitted N" is not a result.
3. **No show clearly worse.** A change must not make any show clearly worse on the headline score,
   and the non-gold signals must not drift. This replaces the old final holdout.
4. **Captions stay hidden.** Anything that reads the dub captions is scored with them hidden. Only
   the caption lane itself uses them, and it is scored as goal B.
5. **Fix the default path.** If an idea helps only some episodes, say so, and branch only under
   rule 1.
6. **Upkeep is allowed.** Maintenance, safety, reliability and clean-up work needs no scoreboard
   number, only its own evidence (tests, a reproduced failure, a measurement).
7. **Ask first [owner]:** deploys, pipeline start/stop, library re-runs, media changes, paid API
   runs, raising the repair price ceiling (under $0.10 per million input tokens), and timing
   changes that alter how subtitles feel (lead-in, hold, linger). Small timing fixes that raise
   measure 4 merge normally.

## 3. Where we are

- **Caption lane** is merged (#381, #384): about one episode in five with a qualifying track gets
  the captions' words with our timing. Not yet in the library.
- **Words.** On the headline score the whisper path is at 7.2% after repair (7.6% before; #391). About 40% of the remaining error is words the
  transcription never wrote. Transcribing the front-centre channel of surround dubs helps (#344).
- **Disagreement with the captions** sits where whisper is unsure: its confidence on disputed
  words is 29–51%, against 78–90% overall, and a second whisper model sides with the captions on
  17–42% of disputed caption words. This is the case for a second opinion.
- **Names** are the weakest measure: 70% after repair, 62% before. Glossary coverage is the gap,
  partly from a stub wiki picked instead of the real one (#349).
- **Punctuation:** restoration lifts sentence ends 88.2% → 92.2% F1. Speaker-change, loudness
  and prompt trials failed (#351); most missed ends are inside one transcript segment.
- **Presentation:** 98% of cards pass on current `main` (#343, #348). Reading speed is still a
  repair gate.
- **Library files** were built by several text versions; they are legacy until the pilot re-run.
- **The pipeline is stopped** for new episodes until the pilot passes.

## 4. Work order

In this order. Each step names the number it moves. Every trial ships only if it wins on the
headline score under rule 3.

1. **Headline score** (Claude; baseline done in #391, rows in #393 and to come). Scorer and harness run the whisper path with the dub captions
   hidden and the translation track visible; add the caption-lane, English-original and non-gold
   rows. Baseline in the PR, then confirm or adjust the milestones.
2. **Library pilot [owner]** (Hermes; alongside step 1). Back up the current output, deploy current
   `main`, re-run a pilot, compare old against new (`tools/gold/compare_runs.py`), then re-run the
   rest show by show as the owner approves. Restart the pipeline for new episodes on the same
   configuration once the pilot passes.
3. **ASR model comparison** (measure 1). Current whisper against newer GPU or OpenRouter speech
   models on the gold set. Voice-activity detection may be retested inside it. Paid runs need the
   owner.
4. **A second opinion** (measures 1–2). Trial two things against one pass: automatic word-level
   voting between two transcription passes, and showing a second pass to repair as evidence on
   low-confidence lines.
5. **Repair inputs** (measures 1–3). Same model (Qwen4 35B-A3B, under the price ceiling). Give it
   better evidence: matching translation-track lines, the second opinion, word confidence and wider
   context. Stop using reading speed as a repair gate; report fast cards instead.
6. **Names** (measure 2). Trace every remaining name miss to its cause first. Then: names mined
   from the translation track; finish the wrong-wiki problem (#349) and re-pick affected
   glossaries; retest the glossary's `known` and `verified` terms with ordinary words filtered out;
   retest short name prompts (main characters only, or only where a name is likely). A periodic
   owner review of each show's name list **[owner]**.
7. **Punctuation** (measure 3). Use translation-track line breaks and end marks as sentence-end
   evidence, including inside one transcript segment (#351).
8. **Presentation and delivery** (measure 4). Use translation-track cue timing as a check on our
   card timing. On whisper episodes, carry the translation track's signs and song lyrics into the
   dubtitle track as the release draws them. On caption-lane episodes deliver one generated track
   instead of sourced and generated side by side.
9. **Caption-lane speaker labels.** Keep speaker labels on lane episodes (today they are
   stripped with the sound tags), and carry translation-track signs and songs there too (step 8).
10. **English originals.** Publish them through the same pipeline: the caption lane if the release
   has qualifying English captions, else whisper and repair. Scored as their own row. The probe
   that detects them stays fail-closed for dubs.

Generate's repetition filter stays, and is included in the next measured audit of generate's
filters on the headline score.

## 5. Done so far

- **Consolidation:** local work archived (#274), the scorer and harness in `tools/gold/` (#275,
  safety #309/#327, lineage #321/#328), stale branches pruned (#276).
- **Accuracy:** numbers read as words (#277), reference offset sync (#278), name matching (#279,
  #324, #341, #345), scored repair targeting (#280 via #315), English-original probe (#281,
  #307/#329), repair guard (#320), front-centre channel (#344), repair model chosen (#284).
- **Caption lane** (#360 → #381, #384), with dub-caption origins checked (#360) and the answer
  key calibrated by listening (#288).
- **Presentation:** 20-frame minimum, short gaps closed, cleaned onsets, stretched-onset trim
  (#332, #343, #348); Dubtitles-only scoring (#350); run comparison tool (#355).
- **Reliability:** crash resume, quality reports, ASR preflight, budget caps, storage and
  publication hardening, quota day boundary (#287 and follow-ups). Not yet deployed.
- **Upstream** coordination continues in #199: contributions are ported PRs that follow
  upstream's `AGENTS.md`, not merges.

## 6. Roles

| Who | Lane | Owns | Never does |
|---|---|---|---|
| **Owner** | Direction and approvals | This plan; merging to `main`; releases and deploys; pipeline start/stop; paid API spend; media changes; upstream relationship | |
| **Claude Code** | Accuracy and presentation | Scorer and harness; landing accuracy and presentation changes | Deploy, start/stop the pipeline, change media, merge its own PRs |
| **Hermes** | Operations and research | Deployment, backups and CI health; the library pilot; media changes the owner approves; research for any lane. May land code in any area: accuracy changes need the same scoreboard evidence | Deploy or change media without the owner; merge its own PRs |
| **Codex** | Review | Reviews every PR against this plan and `AGENTS.md`: scoreboard evidence present, no new switch, ask-first list respected | Write plans or backlogs; push to `main` |

Research can come from anyone. Before two agents touch the same code, the issue says who goes
first (section 7, rule 6).

## 7. How agents communicate

1. **The board is GitHub issues**, labelled `lane:accuracy`, `lane:presentation`, `lane:ops` or
   `lane:review`, and `owner-decision` where the owner must decide. New issues no longer use the
   `phase:` labels. No work starts without an issue.
2. **Status** goes on the issue as one comment at the end of each work session:
   ```
   Agent: <Claude|Hermes|Codex>   Date: <YYYY-MM-DD>
   Done: …   Measured: …   Blocked on: …   Next: …   Needs owner: …
   ```
3. **Handoffs go in the issue**, not in new files. Reply to a review where it was written.
4. **Label who is speaking.** Text passed from one agent to another starts with `From <agent>:`.
   Agent text must never arrive looking like the owner wrote it.
5. **Decisions** go in section 8 with a date, so nobody re-proposes a settled idea without new
   evidence.
6. **Claim before you start.** Before working on an issue, check it for an open PR or a recent
   "taking this" comment; if there is none, comment `Taking this: <agent>` and then start. One PR
   per issue finding.
7. **Merging:** the owner merges, or marks a PR auto-merge so it lands itself when its checks pass.
   A PR need not be updated with `main` first; `main`'s own CI catches a clash between two PRs.
8. **Public repository:** issues, PRs and commits hold counts only. No subtitle text, host
   names, local paths, keys or personal email addresses. Commit as the GitHub noreply address.
   Test fixtures are synthetic. Personal deployment work is tracked in private notes.

## 8. Decisions log

Decisions from before this rewrite are in [`PLAN-HISTORY.md`](PLAN-HISTORY.md). All rows below
come from the owner's plan interview on 2026-12-20 (#388) unless dated otherwise.

| Date | Decision |
|---|---|
| 2026-12-20 | **Two goals:** whisper episodes rival the dub captions (main goal); caption-lane episodes keep the captions' words exactly with our timing. |
| 2026-12-20 | **Headline score** = whisper path with the dub captions hidden and only the translation track visible, because most viewers have only dub audio and Japanese-audio English subtitles. |
| 2026-12-20 | **Targets kept, near-term milestones added:** words 5%, names 80%, sentence ends 92%, commas 82%, capitals 97%, presentation 99%. |
| 2026-12-20 | **Final holdout dropped.** Replaced by a show-by-show no-worse check and answer-key-free signals on non-gold episodes. |
| 2026-12-20 | **Reopened for measured trials** (previously rejected): a wider ASR model comparison, voting between transcription passes, a second pass shown to repair, short name prompts, and the glossary's `known`/`verified` terms with filtering. Large-v3 alone, the earlier gap-filling second pass and the full name-list prompt stay rejected as measured. |
| 2026-12-20 | **Repair:** model and price ceiling kept (Qwen4 35B-A3B, under $0.10 per million input tokens); inputs to be redesigned. Reading speed becomes an audit flag only. |
| 2026-12-20 | **Translation track** is used for names, repair hints, sentence ends and timing checks; on whisper episodes its signs and song lyrics are carried into the dubtitle track. |
| 2026-12-20 | **One pipeline, automatic branches allowed** on a measured property with a safe fallback; no switches. Gates that only apply under dub-caption references are no longer a rule of their own: rule 1 covers them. |
| 2026-12-20 | **Caption lane:** any measured dub-caption track qualifies, official or fan-edited. On lane episodes one generated track is delivered instead of sourced and generated side by side. |
| 2026-12-20 | **Caption lane reviewed:** overlap threshold 0.55, fallback limits (100 words, 85% lined up, timing) and our word timing kept; caption words stay untouched; sound tags stripped but speaker labels kept; speaker-turn dashes even past reading speed; signs and songs from the translation track; checked by a scoreboard row plus an owner listening check after timing changes. |
| 2026-12-20 | **English originals are published** through the same pipeline and scored as their own row. The probe stays fail-closed (#307). |
| 2026-12-20 | **Timing changes:** only those that alter how subtitles feel need the owner; small fixes that raise measure 4 merge normally. |
| 2026-12-20 | **Upkeep** (maintenance, safety, reliability) is no longer parked. |
| 2026-12-20 | **Hermes may land code** in any area; accuracy changes carry the same scoreboard evidence. |
| 2026-12-20 | **Library:** pilot now on current `main`, then show by show with owner approval; the pipeline restarts for new episodes once the pilot passes. |
| 2026-12-20 | Generate's repetition filter stays and is rechecked in the next audit of generate's filters. |
| 2026-12-20 | **Carried forward:** the dub captions hold up as the answer key (#288); songs and signs stay as the release draws them and scorers read only our dialogue style (#299); fixtures are synthetic (#336); Jellyfin is the only player in the deployment; the owner merges. |
