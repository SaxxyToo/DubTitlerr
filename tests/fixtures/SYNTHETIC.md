# Subtitle fixtures are synthetic

The `.ass`, `.srt` and `*words.json` files here began as captures from real episodes. Their
dialogue has been replaced word for word, so they hold no real subtitle text. Everything the
tests measure is kept:

- timing, styles, override tags and line breaks;
- word lengths, capitalisation and punctuation;
- repetition (one source word always became the same replacement, across an episode's
  `.ass` and its words list);
- screams such as `AHHHH`, and romaji lyric lines (rewritten as made-up romaji).

Kept as written: words of one or two letters, common function words, glossary names, and the
words a test asserts on. Credit headers and project-file paths are blanked.

Do not add real captures. A new fixture is either written by hand or converted the same way
before it is committed. Short quotes inside a test are fine; whole episodes are not.
`plot_of_naruto.wikitext` is fan-wiki text under CC BY-SA, not subtitle text.
