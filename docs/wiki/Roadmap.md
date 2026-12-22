# Roadmap

What is being worked on, what comes next, and what is only an idea. There are no dates, and the
order can change. The [plan](../PLAN.md) is the source of truth for current work and has the
measurements and decisions behind it.

Last checked on 2026-12-21, after v0.7.3.

---

## Now

The aim is subtitles as good as official dub captions. Current scores and targets are in the
[plan](../PLAN.md#1-goals-and-scoreboard).

- **Prove it on real shows** ([#450](https://github.com/SaxxyToo/DubTitlerr/issues/450)). Rebuild a few
  seasons from a clean start and compare them with the old subtitles. The rest of the library follows
  only if no show gets worse.
- **Get more names right** ([#339](https://github.com/SaxxyToo/DubTitlerr/issues/339),
  [#517](https://github.com/SaxxyToo/DubTitlerr/issues/517),
  [#466](https://github.com/SaxxyToo/DubTitlerr/issues/466)). Names are the weakest score. Work covers
  names missing from a show's list and names the speech model mishears.
- **Have a person approve every name change**
  ([#524](https://github.com/SaxxyToo/DubTitlerr/pull/524)). DubTitlerr suggests; it no longer changes a
  show's names by itself. This is the last part of removing settings that changed subtitle quality.
- **Miss fewer words** ([#527](https://github.com/SaxxyToo/DubTitlerr/issues/527)). Test how the audio is
  prepared before transcription.
- **Give the same result every time** ([#511](https://github.com/SaxxyToo/DubTitlerr/issues/511)).
  Repair can word a line slightly differently from one run to the next.
- **Stop signs covering dialogue** ([#454](https://github.com/SaxxyToo/DubTitlerr/issues/454)) when the
  original typeset signs are merged.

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
- **Timing drift tool** ([#521](https://github.com/SaxxyToo/DubTitlerr/issues/521)). Shift or stretch
  subtitles that run early, late or at the wrong speed, with a preview first.

---

## Later

Ideas without a commitment.

- **Use a published subtitle file as a reference** for dubs that come without English subtitles, by
  matching lines on their words. It needs a wider test before anyone builds it.
- **Shared glossaries inside the app.** Today you
  [install them by hand](Home.md#roadmap) with `git clone`.

---

## Things to watch

- **Hosted transcription.** `openai/whisper-1` shuts down on 2027-02-26, and it is the only hosted
  model here that returns word timestamps. The default is a local whisper endpoint, so only installs
  that chose the hosted one are affected.
- **Shared glossaries.** Pulling many at once adds names nobody here has checked. Each one waits for
  approval on the Glossary page like any other; run the names audit first.
- **Model choice** is a setting. The measurements are in
  [Choosing an ASR model](Choosing-an-ASR-Model.md) and
  [Choosing a repair model](Choosing-a-repair-model.md).

---

## Deliberately not doing

- **Using dub captions as subtitle text or repair evidence.** They are for scoring only (#479).
- **Paid audio models** as the transcriber or as a second opinion (#397).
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
