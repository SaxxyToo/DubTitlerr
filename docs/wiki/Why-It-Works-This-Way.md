# Why it works this way

Understanding-oriented. Nothing here is a step to follow; it is the reasoning behind
choices that otherwise look arbitrary, or look like bugs.

If you want to _do_ something, see [How-to guides](How-To-Guides.md). If you want a value
looked up, see [Reference](Reference.md).

---

## What a dubtitle is, and why it cannot be a fansub

A dubtitle is a subtitle that carries **what the English dub audio actually says**.

That sounds obvious until you hold it next to the alternative. Most anime releases already
ship an English subtitle track: a translation of the _Japanese_ audio, written by a fansub
group or a licensor. It is usually excellent prose. It is also a **different translation of
the same scene** — different word choices, different sentence breaks, often a different
register, and sometimes a different meaning where the dub script was rewritten for lip
flap.

So a dubtitle cannot be produced by taking the existing subtitle track and re-timing it.
That produces a subtitle that reads beautifully and is wrong against the sound. This is the
worst failure mode available here, because it does not look like an error. A viewer reading
along has no way to notice.

Everything downstream follows from that single constraint. The transcript comes from the
dub audio and nothing else. The existing subtitle track, where one exists, is used only as
a _reference_ — never as a source.

### Dub captions are not used, even when they exist

Some releases also ship a track that captions **the dub itself**: streaming CC, "Dubtitle", "Dub
(SDH)". It is close to the audio, and for one day the pipeline used its words (#360, #381). That was
removed (#479). Most releases have no such track, so using it gave some episodes a different product
from the rest, and it hid how good the transcript path really was.

Now every episode goes through the same steps. Dub captions are recognised only so they can be
skipped, and the project uses them as the hidden answer key when it scores accuracy. The one
exception is a show made in English, whose captions repair may consult; see
[three kinds of anchor](#three-kinds-of-anchor-not-two).

---

## Why a sidecar is the default, and mux is a choice

Delivering the subtitle beside the video is the default because the alternative — rewriting the video
to embed a track — is the only step in the pipeline that can damage something you cannot rebuild from
your own inputs.

A remux reads and rewrites every byte of an episode. On a library seeded from a private tracker it
breaks the share, and on a hardlinked library it costs a second copy of the file. It also puts the
subtitle behind a track whitelist: `KEEP_LANGS` decides which audio and subtitle tracks survive, and a
mistagged English track can be dropped on the way through. A sidecar touches none of that. The video is
opened read-only, a bad subtitle can be replaced without a multi-gigabyte remux, and nothing the file
already carried can be lost.

The name is part of the contract: `<stem>.eng.dubtitles.<ass|srt>` matches the house (and upstream)
naming and the pipeline's own artifact names, so the builder recognises a delivered sidecar and does
not rebuild it every pass. `.dub.en` is deliberately refused as a delivery target: those files are
sourced dubtitles — someone else's work — and our output must never be able to pass for one.

Mux stays available for the cases where one file matters more than reversibility: a player that
ignores sidecars, or a library that is copied to devices as-is. It is a setting
([switch between sidecar and mux](How-To-Guides.md#switch-between-sidecar-and-mux)), not a hidden
mode, and switching does not re-transcribe anything.

---

## Why signs and songs are merged into the same track

**Off by default since #425.** `SIGNS_MERGE=0` ships the dialogue-only `.srt`. On the 0.7.2 pilot the merge did more harm than good: karaoke song tracks added 8,000–14,000 events per episode (6–14 MB sidecars), and some releases' plain-style lines sat at the bottom of the screen under the dub line. Songs and on-screen text are still handled (#479). With signs off, whisper's own lines inside a song are dropped, and the release's English lyrics and translated signs, titles and info cards show at the top as plain text, in a small `.ass`. Repeated layers join into one line, and at most two signs show at once. Signs come from the release's signs track where it has one, and the translation's dialogue track fills the gaps (#454): placed text, lines in capitals, and lines lifted to the top. A line in that track counts only when the dub is not saying it, because half of the lifted ones are dialogue moved out of the way. A song whose style names no language counts as English when its words are. Whisper's song lines stay when the release has no translation dialogue to tell a spoken line from a lyric. Set `SIGNS_MERGE=1` to merge as described below.

Most players show only one subtitle track at a time, so you get dub captions or signs, not both. Anime releases usually ship a Signs and Songs track: only on-screen text and song lyrics, carefully positioned near where they appear (an `.ass` file with placement tags), no dialogue. The dubtitle sidecar is the complement: the English dub dialogue at the bottom of the screen (a `.srt` generated by Whisper or subgen). The two share a timeline, so the pipeline extracts the signs track from the video, appends the dub dialogue under a clean bottom style, and writes one `.ass` that renders both at once. The project started as this merge step alone and has grown into the full pipeline (transcribe, repair, merge, mux) with additive per-show dictionaries.

A dedicated signs track is often tagged `zxx` ("no linguistic content") rather than `eng`. That is the correct tag: it carries no dialogue, so `SUB_LANGS` deliberately excludes it from repair references and timing. The signs merge still wants it. When no English track names itself as signs, a `zxx` track titled `Signs & Songs` is the release's curated typesetting and is read. The fallback never accepts another real language: a Spanish or German signs track is a translation for a different audience, not this release's English typesetting.

---

## Anchored and unanchored repair

Speech recognition is good at English sentences and bad at invented proper nouns. It will
hear `Doflamingo` and write `Dothamingo`. No amount of audio quality fixes this: the word
is not in any dictionary the model has.

So a repair stage takes the low-confidence and name-suspect lines and asks a small language
model to fix them. That model needs to know what it is allowed to write. The **reference** is
the native subtitle text it may consult for one line.

### Three kinds of anchor, not two

It used to be a yes-or-no question: did the episode carry an English subtitle track? The
library holds three answers, and they are not equally useful.

- **Native dub captions.** A track that transcribes the English dub itself — titles such as
  `Dub`, `Dubtitle`, `English (SDH Dubtitle)`, sometimes SubRip rather than `.ass`. This is the
  closest available record of what the audio says, which is exactly why the pipeline **never
  uses it** (#479): most users don't have one, so the app assumes nobody does and behaves the
  same on every release. These tracks are the hidden answer key for scoring. The one exception
  is an English-original show, whose English captions transcribe its own audio and may be a
  repair reference. Comparing its words, in order, with the
  episode's own transcript separates it from a translation: dub captions follow the transcript
  almost word for word, and no translation measured on 257 episodes passed 82%.
- **Native translations.** A subtitle track for the _Japanese_ audio, written by a fansub group
  or a licensor. Usually excellent prose, and a **different translation of the same scene** —
  different word choices, different sentence breaks, sometimes a different meaning where the
  dub script was rewritten for lip flap. It is a disambiguation anchor: it tells the model which
  character and which scene a garbled line belongs to, not what the line says.
- **Neither.** A dub-only release. The model gets only the show's glossary. That is
  **unanchored repair**, described below.

Repair decides which of the first two an episode has by classifying every English text track on
two independent axes: **provenance** (`native`, or `ours`) and **role** (`dub`, `translation`,
`signs`). The title is the prior and the content is the evidence: an explicit `Dub`/`Dubtitle`
title is believed; `SDH`, `CC` or a bare `English` stays provisional until its wording, checked against
the episode's own transcript, confirms or overturns it. Signs and songs are never dialogue, and
are never a reference.

Repair skips every track that looks like dub captions: a `Dub`, `Dubbed`, `Dubtitle`, `SDH` or
`CC` title, or wording that follows the transcript at the dub threshold. A real translation with such a title is
skipped too; that is the price of never letting dub captions in. Signs-track selection skips
dub-titled tracks the same way. On an English-original show the captions are allowed and rank
first, for the reasons in Design decisions §6.

### Picture-based subtitles are read when there is no text

Blu-ray releases often ship their English subtitles only as pictures (PGS). When an episode has no
usable text track, Tesseract reads them on the CPU: about 10 s an episode, plus reading the file. The
text is then used like any other translation, for repair and for the signs at the top. Dub-titled
picture tracks are skipped like dub-titled text. On three episodes with both forms, 1.2-2.7% of the
words came out wrong, so a real text track always comes first, and the glossary never learns names
directly from pictures. The text is stored as `picture-text` and read again only when the video file changes.

### Our own output is never a reference

The pipeline writes `<stem><SIDECAR_SUFFIX>.*` sidecars (default `.eng.dubtitles`) and muxes a track titled `"Dubtitles"`. Neither is ever
a reference, and neither is ever a verification oracle.

They are the artifact. Judging a line against the copy this pipeline produced last time would
make it agree with itself: a mistake would be confirmed by the file that contains the mistake,
and drift would become indistinguishable from correctness. So the classifier tags them `ours`,
`is_reference` refuses them, and the mux-side exclusion of the `"Dubtitles"` marker stays even
though none exist in the library today — the discipline is cheaper than rediscovering the bug.

The correctness oracle is the **dub audio**. Text is only ever a witness to it.

### Unanchored repair

Unanchored repair happens when there is no native track at all — a dub-only release. The model
gets only the show's glossary. This is more dangerous, and the danger is measured, not
theoretical: on an earlier model, glossary-only repair turned `Oimo` into `Zoro`. A confident,
fluent, entirely fabricated name.

### Why the default is off, and why you may still want it on

Because unanchored repair can fabricate, it is **off by default**. But leaving it off is not
free either. Measured on One Pace S31E01: 161 lines were refused for want of an anchor and 0
were repaired. That season carries 6,492 such lines. Among them was `Dothamingo`, which the
deterministic glossary matcher cannot reach either — too far from `Doflamingo` by edit
distance, and phonetically distinct under Metaphone. Nothing in the pipeline could fix it.

Re-running those 161 lines with the gate open produced 21 repairs, 18 of them acceptable,
including `Dothamingo` → `Doflamingo`.

That is one episode, of one show, on one model. Not enough to flip a default. Enough to make
the choice yours.

### Why it is declared per show, not globally

Originally this was a single environment variable. That turned out to be a trap.

The One Pace library was produced with the flag hand-set in a shell. **Nothing committed
recorded that.** A later merge pass, run from the committed scripts with no hand-set
environment, therefore skipped every line for want of an anchor — and then rebuilt the
subtitle from the raw transcript **over the top of the shipped repairs.** Reproduced on
S31E24: 144 targets, 0 repaired, 144 skipped, and a season's worth of corrections silently
reverted to raw speech recognition.

The setting now lives in the show's glossary file, which is a committed artifact. A show
that declares nothing behaves exactly as it did before. And a run that would skip _every_
line on an episode that already has repairs now refuses that episode and says so, rather
than quietly overwriting it.

The question the setting answers is one you can answer about your own library without
knowing any of the above: **does your copy of this show have English subtitles for the
Japanese audio?** If no, unanchored repair is what you want.

---

## Why repair asks about a word that sounds right

Not every line repair reads is one the confidence rule flagged. A line is also sent when it holds a
word that sounds like a word the translation track has, or when the translation names someone the line
omits. Both are cheap evidence that the transcript is close and wrong in exactly the place a reader
notices: a name spelled the way it sounds (`Rukia` for `Lucia`), or a name missing from the line
entirely.

Only the ten-line prompt asks about these; the one-line prompt does not. The repair summary counts
them as `asked_sent`, so a summary reading `targets: 144` with `asked_sent: 9` means nine of those
lines were sent for a sound-alike or a missing name rather than for low confidence.

---

## Why the repair stage rejects so much

The repair model proposes a line. A gate decides whether to write it.

The standard the gate is trying to enforce is **same referent, same sense** — not
word-for-word fidelity. Shortening `Hawkeye Dracule Mihawk` to `Mihawk` is fine: same
character, same information. Changing `factory` to `needle` is not. Changing `VIVRA card` to
`Vivi card` swaps an item for a character.

**The gate cannot tell those apart.** Its checks are mechanical — length ratio, does it fit
the card's timing, how many words were lifted from the reference, does it invent a name that
is not in the glossary. Both bad examples above pass every one of them.

This is stated plainly rather than hidden because it determines what the human review stage
is _for_. The mechanical gate removes the obviously wrong. A person removes the plausibly
wrong. There is no third thing.

### The reference-borrowing check

The most common way a repair goes wrong is not fabrication — it is the model quietly
copying the reference translation instead of correcting the transcript.

Measured across every repair the library had accumulated: one model imported reference
wording in **84.1%** of its repairs, a quarter of them importing three or more words.
`That's enough of that, idiots!` became `Hold it, you brats!` — the reference, verbatim, and
not what the dub says.

The old gate was a length band, which a same-length rewrite passes without slowing down. The
check now counts words taken from the reference.

That check assumes the reference is a **different translation**. When the reference is the dub's
own captions, the same words are the answer rather than a leak, so the rule would refuse exactly
the corrections it should accept. A proposal whose every added word appears in the dub-caption
window is therefore *vouched*: the borrowing count stops applying, and the upper length band
widens. Every other guard still runs — including the one that refuses text that does not fit the
card. The measurement behind that exception, and what it costs, is in
[Design decisions](Design-decisions.md#6-role-aware-gate-semantics-for-dub-caption-references).

### Why a repair that does not fit is rejected rather than accommodated

A card's timing comes from the spoken onset in the dub audio. It is not adjustable at repair
time. If a corrected line does not fit the card it is correcting — too many characters for
the seconds available — the repair is refused.

The alternative would be to move or extend the card, which desynchronises it from the audio
to make room for text. That trades a visible problem for an invisible one.

This has a consequence worth knowing: **some genuinely correct repairs are refused for want
of room.** Splitting a card so a longer correction fits is a known gap, deliberately out of
scope for the beta.

---

## Why the queues are smaller

Both the glossary and the repair stage hand decisions to a human. As the guards multiplied the
queues grew faster than anyone could read them, so each queue now has to carry a decision. The
changes below come from measuring the queues, not from trimming them by feel.

### The glossary queue was mostly empty questions

A rebuild of the One Pace glossary flagged 687 terms. 578 of them were `no-match`: the wiki had
no candidate, so there was nothing to accept or reject. 109 carried a decision. A term with no
candidate is now recorded as checked and counted, and the review lists the other 109.

### Two write guards, and what they cost

Verify writes an expansion such as `Momonosuke` → `Kouzuki Momonosuke` next to the short form,
and never over it, so a wrong write costs one unused phrase. Wrong writes still add up: with the
guards off, the Jev decision backend wrote 87 expansions and 45% were right. Two guards fix most of it.

- **Whole word.** `Usop` → `Usopp` is a spelling fix and `Burn` → `Coburn` is a different word, but
  a substring test passes both. The term must now be a whole word of the title.
- **Common word.** `Castle` → `Hancock Castle` expands an ordinary word into a name. A term the
  word list spells in lowercase is now flagged. The list capitalises names (`Hancock`,
  `Rayleigh`), so real names are not caught.

With both on, Jev wrote 29 expansions, 86% right, and sent 58 to the queue, of which 14 were
right. That is the price: a person reads 58 items to find 14. Not queuing
them would mean 9 correct fuller names are never offered, so they are always queued.

### The repair queue: the guards were right

A blind sample of 100 rejected repairs from the Wano episodes, judged by two models that agreed on
86%, found that about four in five rejections were correct: a wrong name, added words, a
rewording. So nothing is accepted automatically. Two things did come out of it.

- A rejection that changed more than six words was never one a person accepted. These are still
  recorded and now hidden from the default view.
- Seven of the 100 changed no word at all, only a comma or a capital, and were refused anyway. The
  check that stops a repair from making a crowded card worse treats one added period as one more
  visible character.

### Punctuation that changes meaning

`Let's eat, Grandma.` and `Let's eat Grandma.` are the same words. The gate compares words, so it
cannot tell them apart, and in a set of 60 invented pairs 33 pass it today. Refusing every removed
or changed mark would be worse: on the real Wano repairs about half the accepted ones changed a
mark, and a hand-judged sample of 40 found 30 harmless, 7 that shifted the tone and 3 that also
changed words. At least four of those seven were improvements. So there is no general guard.
A narrower guard, for a flipped `?`, a swapped `!` and `?` or an ellipsis turned into a stop, was tried
and removed: on 451 real pairs it refused 21, and most were corrections of a stray `?`.

---

## What "reviewed" claims, and what it does not

The review stage does not present you with the whole episode. It presents the lines the
pipeline was **unsure about** — low confidence, or suspected of containing a mangled name.

So when an episode is described as reviewed, the claim is precisely:

> Every line the pipeline flagged as uncertain has been read and judged by a human.

It is **not** a claim that the episode was proofread. The lines the pipeline was confident
about were never shown to anyone, and some of them are wrong.

This distinction is why verdicts are stored the way they are.

### Why verdicts are keyed on text, not position

A decision records the pair `(original text, proposed text)`, normalised — never the
episode and line number.

Position is fragile. It does not survive a re-transcription, and it means nothing in
somebody else's library where the same show is a different encode. The text survives both.

It also pays for itself: `Roger's treasure belongs to me` occurs in three consecutive
episodes with an identical mis-transcription. One verdict settles all three. In a season
with heavy catchphrase repetition this is the difference between a reviewable workload and
an unreviewable one.

The trade is that a verdict is show-wide. Judging a line in one episode judges it
everywhere in that show. That is intended — it is the same line — but it means the review
page shows you which other episodes a verdict will touch before you make it.

### Why punctuation is part of a line's identity

Verdict matching folds away case and whitespace, but **keeps punctuation**.

Restoring punctuation is most of what the repair stage does, so punctuation is signal, not
noise. `CP-0.` and `CP?` are a real transcript/proposal pair; the owner rejected that
repair. If punctuation were folded, the rejection would match — and suppress — the very text
it was rejecting in favour of.

The one exception is the apostrophe. `'` and `'` are two renderings of one character, and
English dub dialogue is mostly contractions, so this is not an edge case but the majority of
lines.

---

## Why saving a verdict does not change the video

The review page has two buttons, deliberately.

**Save verdicts** is cheap. It records your judgement and changes what the next repair run
ships for those lines.

**Apply decisions to this episode** rewrites the subtitle, drops the completion stamp, and
lets the merge loop re-mux the file. On a multi-gigabyte MKV that is not something to do
every time a reviewer scrolls halfway down a list and closes the tab.

One button for both would trigger a full re-mux on every partial pass through an episode.
So there are two, and the page says which does what.

The consequence: **an episode you have already reviewed and muxed does not update itself.**
Nothing re-opens it. If you want your verdicts in the video, press the second button.

---

## Why a failed stage does not ship, and why a stop waits

Mux ends with a completion stamp, and a valid stamp tells every later sweep the episode is
done. That is what makes re-runs safe, and it is also why a wrong result is expensive: once
the stamp is written, nothing looks at the episode again.

So mux has to be sure what it is shipping. If repair refuses to overwrite repairs that already
shipped, the `.srt` on disk is raw speech recognition. Muxing it would put that in the video
and mark the episode done. Each stage therefore records its outcome as a `stages` row in the
artifact store, and mux runs only for an episode whose earlier stages passed. A failed episode
is retried on the next pass instead.

The same reasoning shapes the stop. `generate.py` writes a `fail` poison row in the artifact
store before it starts transcribing, so that a crash does not loop forever. A process killed at
an arbitrary moment is indistinguishable from a crash, and it leaves the row behind. A stop
therefore waits for a safe point instead of interrupting: the unit in flight finishes, no new
one starts, and the exit code is 0. The cost is that `docker stop` needs a grace period as long
as your longest unit of work. [Stop the container without losing
work](How-To-Guides.md#stop-the-container-without-losing-work) says how to set it.

---

## Why repair refuses on a failure rate, and keeps going past one bad line

Repair rebuilds the whole `.srt` from its results. A run that loses its model halfway would
ship a file that mixes repaired lines with raw speech recognition, so a failing backend has to
be judged across the run, not one line at a time.

The 0.2.2 guard refused an episode only when every target had failed. That missed the ordinary
case. Ten of a hundred targets had no fansub line to anchor on, the backend went down, and the
ninety targets that did reach it all failed. Ninety is not a hundred, so the guard stayed quiet
and the `.srt` was rebuilt as raw speech recognition over repairs that had already shipped. The
count now starts from the targets that actually reached the model.

The trigger is a share of failures, because a single failure says too little. Some providers
refuse certain lines every time, for example with a content filter. A line the model rejects as a
request (HTTP 400, 404, 409, 413 or 422) therefore counts as no repair for that line, and the
transcript text stays. A bad key, a rate limit, a server error and a dead connection do count.
They say nothing about the line and a lot about the backend. If every request of an episode is
rejected as a request, the model id or the URL is wrong, and the episode is refused.

Five failures in a row count as an outage on their own. Once the backend is clearly down,
sending the other targets only costs time.

The deadlines exist because retries and slow answers add up. A throttled provider that asks for
a long wait on every line can hold one episode for hours, and the stop at the end of the
nightly window would arrive in the middle of a wait. The default of 3600 seconds per episode is
about four times the slowest of the 1,631 episodes repaired on the reference install (897
seconds; the median took 52). A separate cap on each request stops a server that sends a byte
every few seconds from outlasting the per-read timeout.

A refusal leaves the `.srt` as it was, records `backend-unreachable` (or `stopped`, for a soft
stop), and the next pass tries again. Below the 10% line the episode ships, and the few lines
that failed keep their transcript text.

---

## Why validation names three shows

The code is general. It has no special cases for any show.

But "general" and "validated" are different claims. One Pace is the show the pipeline was
built for and has been measured against, episode by episode, for months: its glossary is
complete, its failure modes are catalogued, and its output has been watched. Sword Art Online
and Digimon were added because one show hides whole classes of bug, and each found problems
One Pace could not:

- **Sword Art Online** carries real fansub tracks, so repair runs anchored there, while One
  Pace's S31 has no anchor at all. It found the audio-offset defect that shifted every cue in
  an episode. It also showed that the glossary miner had never worked: it passed `ffprobe` a
  flag `ffprobe` does not have and read nothing from any file, which One Pace's hand-curated
  glossary had hidden. Fixing that exposed an unguarded timeout that killed a whole run, and
  fixing that exposed the miner reading a signs-and-songs track as if it were dialogue.
- **Digimon** files carry the official English dub subtitles as an image track, which makes
  them an answer key. Over episodes 1 to 27, about 91% of the output's words matched it (88 to
  94% per episode, measured October 2026). Most misses were names: Etemon written as
  "Edamon", Gennai heard as "Jedi". The official track leaves out shouts and attack calls, so
  lines with no counterpart there are not counted as errors.

Other shows work. They are also where the bugs are found. Point it at your library, and expect
to file something.
