# Roadmap

> **The current direction, scoreboard and work order are in the [plan](../PLAN.md).** This page
> lists what the plan does not schedule: feature ideas, the status of each upstream item in this
> fork, and what the project has decided not to do.

Last checked against `main` on 2026-12-21, after v0.7.3.

---

## Ideas, not scheduled

- **Read-only Sonarr and Radarr link.** Both report each file's audio languages, which would show
  which episodes have a dub, give a coverage view, and let you set a show's wiki before its glossary
  exists. No writes. The data is only as fresh as the last scan.
- **Anime movies, including inside a mixed movies folder**
  ([#530](https://github.com/SaxxyToo/DubTitlerr/issues/530)). A movie in a mixed folder runs only when
  its IMDb or TMDB ID is on a known anime list and its original language is not English, or when a
  person approves it. Unsure ones, including anime made in English, are listed as "possible anime" for
  a one-time yes or no. Planned for after the current work order.
- **Run a show again from the Runs page.** A forced request already works. The page has no "this
  already ran, run it again?" step.
- **Season ranges in run requests.** A request takes one season or the whole show.
- **Remove a queued request** before it starts.
- **Subtitles from a published file.** Some dubs are cut from another release and carry no English
  subtitles. The idea is to match each dub line to a published subtitle file by its words. It needs a
  wider test before anyone builds it.
- **Speech isolation before transcription** ([#465](https://github.com/SaxxyToo/DubTitlerr/issues/465)).
  Being tested; no result yet.

---

## Upstream items in this fork

| Upstream item | Status here |
| --- | --- |
| **Arr API and poster library view** | Not built. See the read-only link above. |
| **Run a show again from the Runs page** | Partly: forced requests work, the page has no prompt for it. |
| **Season ranges in run requests** | Not built. |
| **Remove a queued request** | Not built. |
| **What the current run is doing** | Built: the dashboard shows live state. |
| **Reference lines from a published subtitle file** | Not built. See above. |
| **Community glossary repo** | Works today as a `git clone` into `GLOSSARY_DIR`. Not built into the app. |
| **Scryer webhook** | Built ([#435](https://github.com/SaxxyToo/DubTitlerr/pull/435)). |

Coordination with upstream is on [#199](https://github.com/SaxxyToo/DubTitlerr/issues/199).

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
- **External scripts or scheduled agents driving the pipeline.** The application owns its own work.
- **A release per PR.** Releases are deliberate batches; see
  [Cut a release](How-To-Guides.md#cut-a-release).
- **A second, mobile-only UI.** One responsive interface.
