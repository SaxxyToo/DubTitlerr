# Roadmap

> **Historical record · 23 December 2026.** Development of 0.9.x is frozen. The [transition notice](../../README.md#project-status) supersedes every work order, priority and rollout instruction below.

What is being worked on, what comes next, and what is only an idea. There are no dates, and the
order can change. The [plan](../PLAN.md) is the source of truth for current work and has the
measurements and decisions behind it.

Last checked on 2026-12-22, for v0.9.0.

---

## Now

The aim is subtitles as good as official dub captions. Current scores and targets are in the
[plan](../PLAN.md#1-goals-and-scoreboard).

- **Prove it on real shows** ([#450](https://github.com/SaxxyToo/DubTitlerr/issues/450)). Rebuild a few
  seasons from a clean start and compare them with the old subtitles. The rest of the library follows
  only if no show gets worse.
- **Get more names right** ([#339](https://github.com/SaxxyToo/DubTitlerr/issues/339),
  [#517](https://github.com/SaxxyToo/DubTitlerr/issues/517),
  [#466](https://github.com/SaxxyToo/DubTitlerr/issues/466)). About one in eleven is still wrong. Work covers
  names missing from a show's list and names the speech model mishears. New glossaries are built from the
  wiki's own lists ([#537](https://github.com/SaxxyToo/DubTitlerr/issues/537)).
- **Miss fewer words** ([#527](https://github.com/SaxxyToo/DubTitlerr/issues/527)). Speech-to-text is now built in and
  makes fewer mistakes. It still leaves out about 3 words in 100. The next test listens again only where
  it wrote nothing but the translated subtitles have a line.
- **Show who is speaking** ([#630](https://github.com/SaxxyToo/DubTitlerr/issues/630)). When two people talk in one
  subtitle, each gets a line with a dash. The dashes must come from the voices, not from a guess.
- **Fix what the code reviews found** ([#557](https://github.com/SaxxyToo/DubTitlerr/issues/557),
  [#577](https://github.com/SaxxyToo/DubTitlerr/issues/577),
  [#619](https://github.com/SaxxyToo/DubTitlerr/issues/619)).

---

## Next

Starts after the current work. These are not in a fixed order.

- **Anime movies** ([#530](https://github.com/SaxxyToo/DubTitlerr/issues/530)), including anime kept in an
  ordinary movies folder. In a mixed folder, a movie runs only when its IMDb or TMDB ID is on a known
  anime list and its original language is not English, or when you approve it. Unsure ones, including
  anime made in English, are listed as "possible anime" for a one-time yes or no.
- **Read-only Sonarr and Radarr link.** Show which episodes have a dub and which still need subtitles.
  Anime movies would use the same link for movie IDs and original language. Today these apps can only
  announce new downloads.
- **Subtitle editor** ([#519](https://github.com/SaxxyToo/DubTitlerr/issues/519)). Fix a line's text,
  timing or line breaks on the review page instead of running the episode again.
- **Better run queue.** Run a finished show again from the Runs page, remove a waiting request, and
  request several seasons at once.
- **See why an episode was held** ([#560](https://github.com/SaxxyToo/DubTitlerr/issues/560)). One page with an
  episode's steps, what the final check found and what was delivered.
- **Newer speech libraries** ([#617](https://github.com/SaxxyToo/DubTitlerr/issues/617)), after comparing transcripts.
- **Timing drift tool** ([#521](https://github.com/SaxxyToo/DubTitlerr/issues/521)). Shift or stretch
  subtitles that run early, late or at the wrong speed, with a preview first.

---

## Later

Ideas without a commitment.

- **Use a published subtitle file as a reference** for dubs that come without English subtitles, by
  matching lines on their words. It needs a wider test before anyone builds it.
- **Shared glossaries inside the app** ([#588](https://github.com/SaxxyToo/DubTitlerr/issues/588)), checked by people
  and spelled the way each dub says the names. Today you [install them by hand](Home.md#roadmap) with `git clone`.
- **A better answer key** ([#605](https://github.com/SaxxyToo/DubTitlerr/issues/605)): hard scenes checked by ear,
  because official captions do not always write down every word.
- **Smaller ideas** are collected in [#561](https://github.com/SaxxyToo/DubTitlerr/issues/561).

---

## Waiting for a decision

Proposals that would change something already decided. Nobody works on them until the maintainer says yes.

- **Test a hosted speech model again** ([#593](https://github.com/SaxxyToo/DubTitlerr/issues/593)). Paid audio models are
  ruled out today.
- **Test language models at home again** for the repair steps
  ([#595](https://github.com/SaxxyToo/DubTitlerr/issues/595)). You can already use one; this project's own tests do not.

---

## Things to watch

- **Hosted transcription.** `openai/whisper-1` shuts down on 2027-02-26, and it is the only hosted
  model here that returns word timestamps. The default is built in, so only installs
  that chose the hosted one are affected.
- **Shared glossaries.** Pulling many at once adds names nobody here has checked.
- **Model choice** is a setting. The measurements are in
  [Choosing an ASR model](Choosing-an-ASR-Model.md) and
  [Choosing a repair model](Choosing-a-repair-model.md).

---

## Deliberately not doing

- **Using dub captions as subtitle text or repair evidence.** The words come from the audio (#479). Only the spelling of
  names and changes of speaker are read from any subtitle, dub captions included (#630).
- **Paid audio models** as the transcriber or as a second opinion (#397).
- **Copying a release's original sign and karaoke styling.** It caused more trouble than it was worth. Signs and lyrics
  show as plain text at the top ([#614](https://github.com/SaxxyToo/DubTitlerr/issues/614)).
- **A bigger speech model by default.** After repair, `large-v3` is not measurably better than turbo
  ([#527](https://github.com/SaxxyToo/DubTitlerr/issues/527)).
- **Removing music before transcription.** Tested on 65 episodes; it made the words slightly worse
  ([#465](https://github.com/SaxxyToo/DubTitlerr/issues/465)).
- **Settings that trade one kind of subtitle quality for another.** An idea is tested, then built in or
  dropped ([#505](https://github.com/SaxxyToo/DubTitlerr/issues/505)).
- **External scripts or scheduled agents driving the pipeline.** The application owns its own work.
- **A release per PR.** Releases are deliberate batches; see
  [Cut a release](How-To-Guides.md#cut-a-release).
- **A second, mobile-only UI.** One responsive interface.

---

Coordination with the original project is on
[#199](https://github.com/SaxxyToo/DubTitlerr/issues/199).
