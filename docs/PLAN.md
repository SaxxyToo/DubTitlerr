# Plan: direction, roles and how agents work together

> **Historical record · 23 December 2026.** Development of 0.9.x is frozen. The [transition notice](../README.md#project-status) supersedes every work order, priority and rollout instruction below.

Approved by the owner on 2026-12-19. Rewritten on 2026-12-20 from a full interview with the owner
(#388), where every earlier decision and rejection was looked at again. This is the **single source
of direction** for everyone, human or agent, working on this fork. Read it before starting any
work. It supersedes any
older handoff and the earlier decisions, now kept in [`PLAN-HISTORY.md`](PLAN-HISTORY.md). If
something conflicts with the owner, the owner wins: ask.

Items marked **[owner]** wait on an owner decision. No agent starts them on its own.

## 1. Goals and scoreboard

**Who we build for.** Every user is assumed to have only two things: the English dub audio, and
English subtitles translated from the Japanese audio. Some releases also carry English dub
captions, but the pipeline assumes nobody does, so every user and host gets the same behaviour
(#479). **Dub captions are the hidden answer key for scoring. The words we show never come from them;** the spelling of
names and who is speaking may, from any subtitle in the file (#630).

**The goal.** Subtitles for the dub audio that rival the official Netflix and Crunchyroll dub
captions, built from the audio and the translation track alone: accurate words, correct names,
correct punctuation, grammar and capitalisation, and professional presentation.

**Dub captions in the pipeline** (#479 interview, 2026-12-21):

- For the wording, a track is skipped if anything marks it as dub captions: a `Dub`, `Dubbed`, `Dubtitle`, `SDH` or
  `CC` title, or at least 84% of its words said in the same order in our transcript. A real
  translation with such a title is skipped too.
- Names and changes of speaker are read from every English subtitle track, dub captions included (#630). Scores are
  taken on copies without the captions, or those two would be checked against their own source.
- `.dub.en.*` files beside a video are never read and never touched.
- With no translation track, an episode still goes through whisper and repair, unanchored, and is
  published.
- **The one exception:** an English-original show's English captions may be a repair reference.
- Songs: the translation track's song lines where the release styles them; whisper lines inside
  songs are dropped.

### Headline score

The answer key is the official dub captions on the gold set (the library episodes that carry them).
The headline score copies what most viewers have: **the whisper path runs with the dub captions
hidden and only the translation track visible**, and its output is scored against the hidden
captions. Every number is reported show by show.

| # | Measure | How it is scored against the hidden dub captions | Now | Next milestone | Target |
|---|---|---|---|---|---|
| 1 | **Words** | Word error rate (case- and punctuation-blind) | 5.3% | **4.5%** | ≤ 3% |
| 2 | **Names** | Character and world names in the captions that our text spells exactly right | 91% | **94%** | ≥ 98% |
| 3 | **Punctuation, grammar, capitalisation** | On aligned words: sentence ends (`.` `?` `!`), commas, capital letters | ends F1 94%, commas F1 81%, capitals 98% | ends 92% and capitals 97%, reached; commas 82% | ends ≥ 95%, commas ≥ 90%, capitals ≥ 98% |
| 4 | **Presentation** | Netflix timed-text rules: ≤ 42 characters a line, ≤ 2 lines, 20 frames to 7 s, 2-frame gaps | 99.4% of cards | **99%**, reached | 100% |
| 5 | **Speaker cues** | Where the captions mark a change of speaker inside one card, and we have both sides' words: the share we show apart, as two cards or with a dash for each speaker | 63% | **80%**, with at most 1 in 10 of our dashes wrong | ≥ 95% |

"Now" for measures 1–3 is the headline run of 2026-12-22 ([#610](https://github.com/SaxxyToo/DubTitlerr/issues/610#issuecomment-7979143152)): v0.9.0 on 60 dubbed
episodes from 11 shows, after repair, with approved glossaries and the dub captions removed from the files. 5.3%
counts every dialogue word shown; counting only while the captions have speech, as earlier figures did, it is 5.1%.
Measure 4 is from v0.9.1 (#450). That run, on copies that still held the captions, scored 5.0% and 91.3% of names.

**Do not compare with figures from before 2026-12-22**, such as 6.9% and 77%. Since then the scorer leaves out
on-screen text and accepts one name in two spellings (#609, #621). With today's scorer, v0.9.1 lowers word error from
6.08% to 5.02% against the whisper.cpp setup before it, and lifts names from 86.3% to 91.3% (#450).

**Measure 5** is new (2026-12-23, #630), from the v0.9.1 run: 137 of the 217 such changes are shown apart. In others
we do not have the words of both sides, which measure 1 already counts. About a third of the dashes that v0.9.1
adds itself split one speaker in two (69 of 202), because it guesses them from pauses. Those guesses are gone (#641);
dashes now come from the speakers the file's subtitles name or mark. No
character names: a wrong name is worse than none.

The milestones for sentence ends, capitals and presentation are reached. New ones are an **[owner]** decision.

### Other rows

- **No subtitles:** the same score with the translation track hidden too, for releases that have
  none. On 2026-12-21: 7.27% word error and 67.3% of names on the same 44 episodes (#479).
- **English originals:** scored as their own row, never mixed into the headline.
- **Non-gold signals:** on episodes without captions there is no answer key, so we watch signals
  that need none: ASR confidence, agreement with the translation track, measure 4, and fallback
  and failure rates. They catch a change that only fits the gold set.

**Every accuracy change moves one of these numbers, with before/after figures in its PR.** One
scoreboard post a week shows whether we are getting closer.

## 2. Standing rules

1. **One pipeline; automatic branches only.** Every episode goes through the same pipeline. It
   may branch automatically on a *measured* property of the episode, provided every branch is
   scored and falls back safely when the measurement is uncertain. No per-show modes, user-facing settings or
   opt-in switches.
2. **Measure before shipping.** An accuracy change merges only with the scoreboard's before/after
   numbers. "Repaired N lines" or "admitted N" is not a result.
3. **No show clearly worse.** A change must not make any show clearly worse on the headline score,
   and the non-gold signals must not drift. This replaces the old final holdout.
4. **The words never come from dub captions.** No product code uses them as text, timing or evidence for the wording
   (#479); English originals are the one exception. Names and changes of speaker may come from any subtitle (#630).
5. **Fix the default path.** If an idea helps only some episodes, say so, and branch only under
   rule 1.
6. **Upkeep is allowed.** Maintenance, safety, reliability and clean-up work needs no scoreboard
   number, only its own evidence (tests, a reproduced failure, a measurement).
7. **Ask first [owner]:** deploys, pipeline start/stop, library re-runs, media changes, paid API
   runs, raising the repair price ceiling (under $0.10 per million input tokens), and timing
   changes that alter how subtitles feel (lead-in, hold, linger). Small timing fixes that raise
   measure 4 merge normally.

## 3. Where we are

- **Caption lane removed** (#479: #480, #481, #482). Episodes already built from captions keep
  their files until the #450 clean re-run.
- **Words.** 5.3% after repair on the headline score. More than half of the remaining error is missing
  words. Transcribing the front-centre channel of surround dubs helps (#344).
- **Disagreement with the captions** sits where whisper is unsure: its confidence on disputed
  words is 29–51%, against 78–90% overall, and a second whisper model sides with the captions on
  17–42% of disputed caption words. This is the case for a second opinion.
- **Names:** 91% in the headline run, still 7 points from the target. The translation track supplies spellings
  (#398, #436), and stub wikis are skipped (#349).
- **WhisperX is the built-in transcriber since v0.9.0** (#527, #587, #613). Told the show's names, it takes
  names from 80.9% to 86.1% and word error from 6.67% to 5.58% after repair, on 55 episodes measured with an
  earlier build. It replaces the names pass (#488), which transcribed every episode a second time.
- **Punctuation:** on raw transcripts, the restore pass lifts sentence ends from 88.2% to 92.2% F1
  (22 episodes, #351). Loudness, speaker changes, prompt changes and translation-track line ends
  were all tried and did not help.
- **Presentation:** 98% of cards pass on current `main` (#343, #348). Reading speed is reported and
  no longer refuses a repair (#418). A line too fast to read takes free time around it: lines
  over 20 characters a second went from 10.8% to 7.5% on 60 pilot episodes (upstream v0.4.6: 8.1%).
- **Signs and songs:** lyrics and translated on-screen text show at the top as plain text (#497,
  #501). The full typeset merge is gone (#614).
- **Glossary:** names from the show's own wiki are used without approval; suspected mishearings and words
  nobody could identify wait for a person (#645, replaces #464, #471, #524).
- **Library files** were built by several text versions; they are legacy until the clean re-run
  (#450).
- **The library sweep is off** until the clean pilot passes (#450).

## 4. Work order

In this order. Each step names the number it moves. Every trial ships only if it wins on the
headline score under rule 3.

1. **Headline score. Done** (#390: #391, #393, #394; no-subtitles row #494). Still open: agreement
   with the translation track as a non-gold signal.
2. **Library pilot, now the clean re-run [owner]** (#450; Hermes, with Claude scoring). The issues
   filed from the first pilot (#396) are closed. The clean re-run starts again with wiped
   history and approved glossaries:
   1. back up, then reset the pilot seasons (`reset_state`, #455);
   2. the owner approves each pilot show's glossary;
   3. re-transcribe, rebuild, and compare old against new (`tools/gold/compare_runs.py`);
   4. go library-wide if every pilot show is no worse on words and names, and under 2% of episodes
      are held.
3. **ASR model comparison. Done** (#397). Local whisper-large-v3-turbo stays. Large-v3 tied with it
   on words and was worse on punctuation; the paid audio models were worse on words.
4. **WhisperX. Done** (measures 1–2, #527): adopted, and built into both images in v0.9.0. After repair,
   `large-v3` is not measurably better than turbo (−0.13 points, interval −0.32 to +0.04), so turbo stays.
   Swapping the engine under it gains nothing either: whisper.cpp, faster-whisper and openai/whisper are
   within 0.3 points when given the same chunks and names (12 episodes). When to re-transcribe the library is
   an **[owner]** decision, after the #450 pilot. Not scored yet: voting word by word between two passes, and
   showing a second pass to repair on low-confidence lines. Paid audio models are ruled out as a second opinion.
5. **Repair inputs** (measures 1–3). Done: translation-track names (#398, #436), and reading speed is
   no longer a gate (#418). Tried without a gain: neighbouring lines and doubtful words in the
   prompt (#498). Open: batching lines that have no reference, for speed and cost only.
6. **Names** (measure 2). Done: names from the translation track, stub wikis (#349), episodes with no
   subtitles (#407), and the show's names in the transcription prompt, which works with WhisperX (#527) but
   raised word errors by about 1.5 points on whisper.cpp (#450). Open (#339): names whisper heard as another word or dropped,
   and names no glossary lists. The owner reviews each show's names through glossary approval.
7. **Punctuation** (measure 3; #351). Done: the translation's text as context for the restore pass
   gave no gain (sentence ends 92.7% against 92.6%), so nothing changed. The second
   model call, on finished cards, is gone (#650): it helped on whisper.cpp transcripts (#512), but not on
   WhisperX ones.
8. **Presentation and delivery** (measure 4). Done: lyrics and on-screen text at the top (#497,
   #501). Open: translation-track cue timing as a check on our card timing.
9. **English originals. Published** through the same pipeline (#417) and scored as their own row.

**Tried, not in the order:** removing music before transcription (#465). Rejected: on 65 episodes, word
error rose from 7.18% to 7.59%.

**After this order:** the [roadmap](wiki/Roadmap.md#next) lists what comes next.

Generate's repetition filter stays, and is included in the next measured audit of generate's
filters on the headline score.

## 5. Done so far

- **Consolidation:** local work archived (#274), the scorer and harness in `tools/gold/` (#275,
  safety #309/#327, lineage #321/#328), stale branches pruned (#276).
- **Accuracy:** numbers read as words (#277), reference offset sync (#278), name matching (#279,
  #324, #341, #345), scored repair targeting (#280 via #315), English-original probe (#281,
  #307/#329), repair guard (#320), front-centre channel (#344), repair model chosen (#284).
- **Answer key** calibrated by listening (#288) and dub-caption origins checked (#360). The caption
  lane (#381, #384) was built and then removed (#479).
- **Presentation:** 20-frame minimum, short gaps closed, cleaned onsets, stretched-onset trim
  (#332, #343, #348); Dubtitles-only scoring (#350); run comparison tool (#355).
- **Reliability:** crash resume, quality reports, ASR preflight, budget caps, storage and
  publication hardening, quota day boundary (#287 and follow-ups); one swap to publish (#432), exact
  publish check (#490, #491), worker locks and recovery of interrupted deliveries (#484, #489).
- **Clean re-run tools:** history reset (#455), glossary approval (#464, #471), held episodes on the
  review page (#477).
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
| 2026-12-20 | *(Superseded by #479.)* **Two goals:** whisper episodes rival the dub captions (main goal); caption-lane episodes keep the captions' words exactly with our timing. |
| 2026-12-20 | **Headline score** = whisper path with the dub captions hidden and only the translation track visible, because most viewers have only dub audio and Japanese-audio English subtitles. |
| 2026-12-20 | **Targets kept, near-term milestones added:** words 5%, names 80%, sentence ends 92%, commas 82%, capitals 97%, presentation 99%. |
| 2026-12-20 | **Final holdout dropped.** Replaced by a show-by-show no-worse check and answer-key-free signals on non-gold episodes. |
| 2026-12-20 | **Reopened for measured trials** (previously rejected): a wider ASR model comparison, voting between transcription passes, a second pass shown to repair, short name prompts, and the glossary's `known`/`verified` terms with filtering. Large-v3 alone, the earlier gap-filling second pass and the full name-list prompt stay rejected as measured. |
| 2026-12-20 | **Repair:** model and price ceiling kept (Qwen4 35B-A3B, under $0.10 per million input tokens); inputs to be redesigned. Reading speed becomes an audit flag only. |
| 2026-12-20 | **Translation track** is used for names, repair hints, sentence ends and timing checks; on whisper episodes its signs and song lyrics are carried into the dubtitle track. |
| 2026-12-20 | **One pipeline, automatic branches allowed** on a measured property with a safe fallback; no switches. Gates that only apply under dub-caption references are no longer a rule of their own: rule 1 covers them. |
| 2026-12-20 | *(Superseded by #479.)* **Caption lane:** any measured dub-caption track qualifies, official or fan-edited. On lane episodes one generated track is delivered instead of sourced and generated side by side. |
| 2026-12-20 | *(Superseded by #479.)* **Caption lane reviewed:** overlap threshold 0.55, fallback limits (100 words, 85% lined up, timing) and our word timing kept; caption words stay untouched; sound tags stripped but speaker labels kept; speaker-turn dashes even past reading speed; signs and songs from the translation track; checked by a scoreboard row plus an owner listening check after timing changes. |
| 2026-12-20 | **English originals are published** through the same pipeline and scored as their own row. The probe stays fail-closed (#307). |
| 2026-12-20 | **Timing changes:** only those that alter how subtitles feel need the owner; small fixes that raise measure 4 merge normally. |
| 2026-12-20 | **Upkeep** (maintenance, safety, reliability) is no longer parked. |
| 2026-12-20 | **Hermes may land code** in any area; accuracy changes carry the same scoreboard evidence. |
| 2026-12-20 | **Library:** pilot now on current `main`, then show by show with owner approval; the pipeline restarts for new episodes once the pilot passes. |
| 2026-12-20 | Generate's repetition filter stays and is rechecked in the next audit of generate's filters. |
| 2026-12-21 | **Dub captions are scoring-only (#479).** Every user is assumed to have only the dub audio and the Japanese-audio English subtitles. The caption lane, dub-caption repair references and the dub-caption lyrics are removed; goal B is gone. Supersedes the 2026-12-20 rows on two goals and the caption lane. |
| 2026-12-21 | **Skip rule:** a track is skipped if a Dub/Dubbed/Dubtitle/SDH/CC title or a measured overlap ≥ 0.55 marks it as dub captions. `.dub.en.*` files are left untouched and never read. No translation track: whisper and repair unanchored, still published. |
| 2026-12-21 | **English originals:** their English captions may be a repair reference (the one exception). |
| 2026-12-21 | **Scoring:** headline score plus a no-subtitles row; caption-lane rows dropped. Lane episodes already in the library are rebuilt by the #450 clean re-run. |
| 2026-12-21 | **Pipeline order reviewed and kept (#512).** Rebuilding cards before repair looked better on transcripts without the punctuation pass, but made no difference on the full chain (22 episodes). Fixing names on whole sentences instead of lines gains 0.007 points: fold it in if the card builder is ever rewritten, not before. |
| 2026-12-21 | **Bazarr panel** lists every subtitle, with dub captions marked "not used". |
| 2026-12-22 | **Skip rule, measured by word order.** A track without a dub title is dub captions when at least 84% of its words are in our transcript in the same order. This replaces the word-pair overlap of 0.55, which skipped the real translation on 8 of 61 pilot episodes. |
| 2026-12-23 | **Names and speakers may come from any subtitle, dub captions included (#630).** This narrows #479: the words still come from the audio alone, and scores are still taken without the captions. |
| 2026-12-23 | **New milestones:** words 4.5%, names 94%, and speaker cues as a fifth measure (80% of marked speaker changes shown apart). |
| 2026-12-22 | **The full typeset merge is removed; song lyrics stay (#614).** It was off by default. Dropping lyrics too would not have turned any of 66 test episodes back into an `.srt`. |
| 2026-12-20 | *(The full merge was removed by #614.)* **Signs and songs are not a requirement.** The full merge is optional and off by default (#425). With it off, lyrics and translated on-screen text show at the top as plain text (#497, #501). |
| 2026-12-20 | **Local whisper stays the speech model.** No paid audio model, as transcriber or as a second opinion (#397). |
| 2026-12-21 | **Clean re-run (#450):** wipe derived outputs and glossary history, and re-transcribe the pilot seasons. The glossary is the source of truth, spelled as the wiki does, and the owner approves each show's once. Only held episodes and name decisions reach the owner. A failed final check keeps the previous subtitle. |
| 2026-12-21 | **Local models:** in this project's own tests and deployment, the GPU runs whisper, and music removal ahead of it, but no language model. Every language-model stage uses a hosted endpoint. Other installs may still use local models. |
| 2026-12-22 | **Speech-to-text is built in (#580, #613).** Two images: one for a processor, one for an NVIDIA card, both with WhisperX and turbo. A server elsewhere still works by address. Replaces the endpoint-only image. |
| 2026-12-22 | **WhisperX comes after the #450 pilot** for this project's own library: the pilot runs on the earlier transcription. |
| 2026-12-23 | **No guessed speaker dashes (#630).** A card gets speaker dashes only when something marks the change, and nothing does yet. The guess from pauses was wrong 60 times and right 6 on 60 pilot episodes. |
| 2026-12-22 | **Hold for reading:** a card over 20 characters a second stays up until it can be read, at most 0.8 s after its last word and never into the next card. *(Its sooner start was replaced by #650.)* Existing files get it when their text is next rebuilt; no re-pass of the library for it. |
| 2026-12-23 | **Line breaks and start times follow the official dub captions (#650).** A card goes on two lines from 33 characters where it breaks well. Every line appears up to 0.1 s sooner, into free time only; this replaces the sooner start for very fast lines. On 60 episodes, starts within 0.25 s of the captions' went from 69.5% to 74.4%, and two-line cards from 31% to 46% (captions: 48%). Existing files get it when their text is next rebuilt. |
| 2026-12-23 | **Subtitles are timed once, after repair (#650).** The first step (`reflow`) only decides which words share a card; `presentation` sets every start, end and line break. On 65 episodes 223 of 23,210 cards changed and no word did. An episode is no longer parked because its first draft could not be timed. |
| 2026-12-23 | **Punctuation is restored by a model once, before the cards exist (#650).** The second model pass, over finished cards, is gone; its fixed rules (spacing, house style, a missing period or capital) stay. On 60 episodes, where the second pass left a different mark it matched the captions 13 times and the text without it 72 times. #512 had kept it, measured on whisper.cpp transcripts; WhisperX punctuates better. |
| 2026-12-23 | **Two filters are gone (#650).** The credits filter with its own templates (the blocklist already caught those cards) and the cutting of long speech at silences. Switched off on 60 episodes the timing scores stay the same on three speech engines. The other filters were tested the same way and stay. |
| 2026-12-23 | **[owner] Where a subtitle ends is learned from official dub captions (#650).** Weights fitted on what they did replace the hand-made rules that joined and split cards. On 60 episodes, each show laid out with weights from the other ten, break places right went from 83.6 to 86.5 and one-word cards from 9.3% to 6.4% (captions 6.6%). It is a blend of styles: Netflix joins sentences more than Crunchyroll and the discs do. |
| 2026-12-20 | **Carried forward:** the dub captions hold up as the answer key (#288); songs and signs stay as the release draws them and scorers read only our dialogue style (#299); fixtures are synthetic (#336); Jellyfin is the only player in the deployment; the owner merges. |
