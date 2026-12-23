"""Unit tests for dub_signs_merge.py: which events are signs or lyrics, and what goes at the top."""

import os
from types import SimpleNamespace

import pysubs2
import pytest

from dubtitlerr.core import common
from dubtitlerr.pipeline import dub_signs_merge as dsm


def ev(text="hello", style="Default"):
    return pysubs2.SSAEvent(text=text, style=style)


# --- keep_event() matrix -----------------------------------------------------


def test_keep_event_drops_plain_dialogue():
    assert not dsm.keep_event(ev(text="Just talking.", style="Main"))


def test_keep_event_keeps_karaoke():
    # neutral style ("Text") so only the \k tag drives the keep decision
    assert dsm.keep_event(ev(text=r"{\k30}ka{\k30}ra{\k30}o{\k30}ke", style="Text"))


def test_keep_event_keeps_positioned():
    # neutral style ("Text") so only the \pos tag drives the keep decision
    assert dsm.keep_event(ev(text=r"{\pos(100,200)}Sign text", style="Text"))


def test_keep_event_keeps_drawing_p1():
    assert dsm.keep_event(ev(text=r"{\p1}m 0 0 l 100 0 100 100 0 100{\p0}", style="Text"))


def test_keep_event_keeps_drawing_clip():
    assert dsm.keep_event(ev(text=r"{\clip(0,0,100,100)}clipped sign", style="Text"))


def test_keep_event_keeps_animated_transform():
    assert dsm.keep_event(ev(text=r"{\t(0,500,\fscx120\fscy120)}growing sign", style="Text"))


def test_keep_event_keeps_animated_fade():
    assert dsm.keep_event(ev(text=r"{\fade(255,0,0,0,500,1000,1500)}fading sign", style="Text"))


def test_keep_event_keeps_the_fansub_translation_style():
    # Reversed 2026-09-02: a "Song Translation" style used to be dropped on the
    # assumption whisper's transcribed lyrics would replace it, which only holds if the
    # dub re-sings the song in English. On a Japanese-sung opening nothing replaces it, and
    # what lands instead is hallucination -- so the fansub's own translation is kept now,
    # and build() drops the whisper cards over that span instead (see _song_spans tests).
    assert dsm.keep_event(ev(text=r"{\k30}some{\k30}translated{\k30}lyrics", style="Song Translation"))


def test_keep_event_keeps_song_family_kanji_and_english_siblings():
    # Real style names from SAO's own wiki: the Romaji sibling already matched KEEP_STYLE's
    # "romaji", but Kanji/Japanese/English siblings matched nothing and fell through to
    # "assume dialogue, drop" -- half of each song's on-screen text silently missing.
    assert dsm.keep_event(ev(text="karaoke text", style="Opening-Kanji-L1"))
    assert dsm.keep_event(ev(text="karaoke text", style="ED1-Japanese"))
    assert dsm.keep_event(ev(text="karaoke text", style="ED1-English"))


def test_keep_event_song_family_beats_weak_drop_guess():
    # "ED1-Default" isn't a real observed style name, but it exercises the same precedence
    # bug WEAK_DROP_STYLE's "default" guess caused elsewhere: an unambiguous song-family
    # prefix must win over a style-name guess, the same way an unambiguous tag already does.
    assert dsm.keep_event(ev(text="plain lyric, no tags", style="ED1-Default"))


def test_keep_event_keeps_positioned_sign_even_on_a_style_named_default():
    # Real bug, MARRIAGETOXIN S01E01: the release's OWN signs/songs track uses "Default"
    # as its style name (many groups do -- it isn't reserved for dialogue). DROP_STYLE's
    # generic dialogue-name guess ("default") used to fire unconditionally and drop the
    # event before its \pos tag was ever checked -- 15 of 16 real signs in that episode
    # all silently vanished. A style-name GUESS must yield to an unambiguous tag signal.
    assert dsm.keep_event(ev(text=r"{\pos(100,200)}Sign text", style="Default"))


def test_keep_event_still_drops_untagged_plain_text_on_a_weak_drop_style():
    # The residual, ACCEPTED gap: with no tag signal at all, an ambiguous style name still
    # falls back to "assume dialogue" -- there is nothing else to disambiguate it on.
    assert not dsm.keep_event(ev(text="Just a caption, no tags.", style="Default"))


# --- [S-6] process_one() writes a matching stage record on every return path --


def test_process_one_no_video_writes_matching_stage_record(tmp_path, monkeypatch):
    common.OUTPUT_ROOT = ""
    srt = str(tmp_path / ("ep" + dsm.SUFFIX))
    open(srt, "w").close()
    stem = srt[: -len(dsm.SUFFIX)]
    monkeypatch.setattr(dsm, "find_video", lambda s: None)

    assert dsm.process_one(srt) == "no-video"
    assert common.read_stages(stem)["signs"]["outcome"] == "no-video"


# --- context isolation: the signs/songs source is never our own old dubtitle ---
#
# dub_signs_merge imports common.signs_sub_streams directly, so it inherits the TRACK_NAME
# exclusion with no code of its own. These two cases pin that inheritance end-to-end
# (real common.signs_sub_streams, ffprobe stubbed) rather than through a monkeypatched
# signs_sub_streams, which would only ever test the stub.


# --- multi-layer typeset compositions must survive dedup ----------------------
#
# Fansub typesetters build a sign out of SEVERAL events stacked on the same
# \pos: a black backing copy on the low layer supplying the stroke/drop-shadow,
# and the visible copy on the layer above (often \bord0 plus a \t() that
# animates the fill to white). They share start, end, style and — because the
# colour lives entirely in override tags — identical PLAINTEXT.
#
# The dedup key used to be (start, end, style, plaintext), which collapsed such
# a pair to its FIRST member: the black backing layer. Every One Pace credit and
# caption rendered as solid black text instead of white-with-black-stroke, and
# the counts halved (Credits-207+ 32 source events -> 16 merged).


# --- song-span drop: whisper's OP/ED hallucinations dropped, fansub lyrics kept --------
#
# Measured on SAO S01E02: whisper mangles a Japanese-sung opening into pseudo-romaji and
# then invents English outright (avg_logprob -1.7 to -4.1 against -0.3/-0.7 for ordinary
# dialogue). The fansub's own Romaji/Kanji/English lyrics are kept (KEEP_STYLE/
# SONG_FAMILY_STYLE); the whisper cards timed inside that span are dropped instead.


# --- _song_spans boundaries: what the 2s merge gap includes and excludes ------
#
# R-2 (2026-09-02 beta review). The drop deletes dialogue over a blanket interval, and the
# only production evidence for it is a single read-only SAO S01E02 run this repository
# cannot reproduce. These pin the boundary behaviour of the pure functions so that a change
# to SONG_SPAN_MERGE_GAP_MS, or to the merge itself, is visible in the suite rather than in
# a shipped track. Two of them pin a KNOWN CEILING, not desirable behaviour; each says so.


def _spans(*pairs):
    """_song_spans over song-family-styled events with the given (start, end) ms."""
    evs = [pysubs2.SSAEvent(start=s, end=e, style="Opening-Romaji-L1") for s, e in pairs]
    return dsm._song_spans(evs)


def test_song_events_closer_than_the_gap_merge_into_one_span():
    """The case the gap exists for: SAO E02's opening is 2,142 syllable events, and each
    adjacent pair must collapse into the one span that matters."""
    assert _spans((0, 1000), (1500, 2500)) == [[0, 2500]]


def test_song_events_further_apart_than_the_gap_stay_separate_spans():
    """An OP and an ED are minutes apart. Ordinary dialogue between them must not sit
    inside a merged span."""
    assert _spans((0, 1000), (90000, 95000)) == [[0, 1000], [90000, 95000]]


def test_a_slow_ballad_leaves_its_own_gaps_uncovered_known_ceiling():
    """KNOWN CEILING, pinned deliberately. A ballad whose lyric events are more than 2s
    apart yields one span per line, not one span per song, so a whisper hallucination
    sitting in the instrumental gap is NOT dropped. That is under-drop -- the shipped track
    keeps a hallucinated card -- which is strictly safer than deleting real dialogue, and
    is why widening the gap is not the automatic answer. If a measured ballad shows this
    firing, the fix is per-event avg_logprob gating (see the debt: note in build()), not a
    larger blanket interval."""
    spans = _spans((0, 1000), (4000, 5000), (8000, 9000))
    assert spans == [[0, 1000], [4000, 5000], [8000, 9000]]
    assert not dsm._overlaps_any(2000, 3000, spans), "the gap is uncovered -- by design, for now"


def test_dialogue_inside_a_bridged_gap_is_dropped_known_ceiling():
    """KNOWN CEILING, pinned deliberately, and the sharpest edge of the whole feature: the
    merge extends a span ACROSS the gap between two song events, so a dub card that
    overlaps NEITHER event is still dropped. Two events 1.5s apart bridge into [0, 3500],
    and a card at [1800, 2200] -- entirely between the two lyrics -- is deleted.

    This is over-drop: it removes text, and the removal is silent apart from the count in
    the log line. It is bounded to the sub-2s window between two song-styled events, which
    no measured release has put dialogue into. Revisit with the same avg_logprob gate the
    build() debt: note names."""
    spans = _spans((0, 1000), (2500, 3500))
    assert spans == [[0, 3500]], "the 1.5s gap is under the 2s merge threshold"
    assert dsm._overlaps_any(1800, 2200, spans), "a card in the bridged gap is dropped"


# --- mixed dialogue+signs track: a bare \an / \fad is not sign evidence on a dialogue style ---
#
# Measured 2026-11-16 over the first episode of 27 shows. Fansub DIALOGUE carries a bare {\an8} (moved up, clear of a sign)
# or a bare {\fad}: Berserk (1997) and JUJUTSU KAISEN, both read as ONE mixed track, leaked
# ten such lines into the output as "signs" -- the fansub's translation of the Japanese script
# at the top of the screen, over the dub. The very same bare \fad is the ONLY thing that keeps
# 239 English song-translation lines on styles like "OP English" / "ED_Eng", so the rule is
# scoped to dialogue-named styles in a mixed track and nothing else.


@pytest.mark.parametrize(
    "style,text",
    [
        ("Default", r"{\an8}Check this out!"),  # JUJUTSU KAISEN S01E01
        ("Default", r"{\i1\an8}Hello, Sugisawa Hospital."),  # JUJUTSU KAISEN S01E01
        ("Default", r"{\fade(0,300)}It didn't feel like I was, though."),  # JUJUTSU KAISEN S01E01
        ("main", r"{\an8}They're back again..."),  # Berserk (1997) S01E01
        ("Default", r"{\an8\fad(150,150)}Long time no see."),
    ],
)
def test_mixed_track_drops_dialogue_carrying_only_a_bare_alignment_or_fade(style, text):
    assert not dsm.keep_event(ev(text=text, style=style), mixed_track=True)


@pytest.mark.parametrize(
    "style,text",
    [
        ("Default", r"{\pos(100,200)}a sign on the dialogue style"),
        ("Default", r"{\an8\move(0,0,10,10)}a moving sign"),
        ("Default", r"{\an8\k30}ka{\k30}ra"),
        ("Default", r"{\an7\p1}m 0 0 l 10 0 10 10{\p0}"),
        ("Default", r"{\an8\clip(0,0,10,10)}clipped"),
        ("Default", r"{\an8\t(0,500,\fscx120)}growing"),
    ],
)
def test_mixed_track_keeps_a_dialogue_styled_event_with_hard_sign_evidence(style, text):
    assert dsm.keep_event(ev(text=text, style=style), mixed_track=True)


@pytest.mark.parametrize(
    "style,text",
    [
        ("OP English", r"{\be1\fad(250,0)}Day after day, I awake in a daze,"),  # Angel Beats!
        ("ED_Eng", r"{\bord0\blur0.6\fad(250,250)}Your dreams are where your heart is"),  # Attack on Titan
        ("op", r"{\fad(100,100)\fax-0.21}Feel no shame about shape."),  # Berserk (1997), a MIXED track
        ("OP1", r"{\fade(220,250)\be2}Without a personality, my memories are all I have"),  # JJK, MIXED
        ("Crybaby - TS", r"{\an7}KODA MOYURU"),  # Devilman Crybaby typeset
        ("Sign", r"{\an8}SHOP"),
    ],
)
def test_mixed_track_still_keeps_bare_tagged_events_on_non_dialogue_styles(style, text):
    assert dsm.keep_event(ev(text=text, style=style), mixed_track=True)


def test_outside_a_mixed_track_a_bare_alignment_on_a_dialogue_style_is_still_kept():
    # A title-identified signs track is the release's own curated list, and groups reuse
    # "Default" for it (MARRIAGETOXIN S01E01). Nothing measured says a bare \an8 there is
    # dialogue, so that behaviour is deliberately unchanged.
    assert dsm.keep_event(ev(text=r"{\an8}Top sign", style="Default"))
    assert dsm.keep_event(ev(text=r"{\an8}Top sign", style="Default"), mixed_track=False)


# --- a track that names itself as the signs track is kept whole ---------------------------
#
# Measured 2026-11-16 on the first episode of 27 shows, 19 of which have a title-identified
# signs/songs track. The per-event classifier dropped 57 live events from three of them, and
# every one was a real sign or song line that the dub does not cover:
#   Chainsaw Man      35  opening translation on style "OP", untagged or only \alpha/\blur
#   Steins;Gate       13  opening translation on "op trans"; 5 phone-screen signs on "CellphoneL"
#   Devilman Crybaby   4  typeset name cards on "Crybaby - TS"
# The classifier exists to pick signs OUT of a dialogue track. A track the release itself
# curated as signs/songs has no dialogue to pick around, so nothing is guessed there.


@pytest.mark.parametrize(
    "style,text",
    [
        ("CellphoneL", r"{\blur3}Mayuri \NRe: Upa..."),  # Steins;Gate S01E01
        ("Crybaby - TS", "KODA MOYURU TEAMMATE MURDERED"),  # Devilman Crybaby S01E01
        ("Default", "an untagged line on the style a group reused for signs"),
    ],
)
def test_named_signs_track_keeps_events_the_classifier_would_drop(style, text):
    e = ev(text=text, style=style)
    assert not dsm.keep_event(e), "precondition: the per-event classifier drops this"
    assert dsm.keep_event(e, named_signs_track=True)


def test_named_signs_track_still_drops_comments_empties_and_player_warnings():
    assert not dsm.keep_event(pysubs2.SSAEvent(text="template line", style="OP", type="Comment"), named_signs_track=True)
    assert not dsm.keep_event(ev(text=r"{\i1}{\i0}", style="OP"), named_signs_track=True)
    assert not dsm.keep_event(ev(text="Your player does not support ASS.", style="Warning"), named_signs_track=True)


# --- 2.2 an episode with no kept signs must stay an .srt, not become an .ass --------------
#
# A track that LOADS but keeps nothing is the ordinary no-signs episode: a mixed JA+EN
# dialogue track carries the spoken lines, keep_event() rejects every one of them, and only
# the dub dialogue is left. build() returned "no-signs" only when no stream loaded at all, so
# this case ran on and wrote an .ass holding nothing but the Dubtitles. In sidecar mode that
# is an external .ass with nothing positioned in it, which forces a burn-in transcode on
# clients that would direct-play the .srt for free.


# --- song detection: OP/ED by token, and dialogue over a song survives ------------------------
#
# Measured 2026-11-18 on the first episode of 27 shows: the old pattern (an "Opening-"/"ED<N>-"
# prefix) recognised song styles in ONE release, Parasyte. "OP", "ED", "OP-E", "ED_ENG",
# "OP - English", "op trans", "EDTL", "Death Note OP" ... got no song span, so whisper's sung
# hallucinations shipped over the fansub's lyrics. With OP/ED matched as a token, 137 more dub
# cards fall inside a song -- and some are real dialogue: Angel Beats! and Frieren S01E28 both
# play the ending over closing lines. On 30 regenerated episodes, 493 cards fell inside a song;
# the release's own fansub had dialogue under 5 of them (four real farewell lines over Frieren's
# ending), lyrics only under the other 488. That is the gate.


@pytest.mark.parametrize(
    "style",
    [
        "OP",
        "ED",
        "op",
        "OP1",
        "OP-E",
        "OP-R-S",
        "ED-R",
        "ED1-Rom",
        "OP_ENG1",
        "OP_ROM3",
        "ED_ENG",
        "EDTL",
        "Op TL",
        "op trans",
        "OP - English",
        "ED - Romaji",
        "ED Kanji",
        "OP Karaoke Fuu v2",
        "Death Note OP",
        "Opening-Romaji-L1",
        "ED1-Japanese",
        "ED Title Cards",
    ],
)
def test_song_family_styles_seen_in_the_library_are_recognised(style):
    assert dsm.SONG_FAMILY_STYLE.search(style), style


@pytest.mark.parametrize(
    "style",
    [
        "Default",
        "Default - Overlap",
        "Editor",
        "Edo",
        "Pop",
        "Open",
        "OPEN",
        "Episode Title",
        "Signs",
        "Insert English",
        "English Lyrics",
        "Crybaby Songs",
        "Ending Card",
    ],
)
def test_words_that_merely_contain_op_or_ed_are_not_songs(style):
    # Insert songs are kept as signs (KEEP_STYLE) but deliberately do not open a song span: they
    # play inside scenes, under dialogue. An "Ending Card" is the end-card illustration, which a
    # next-episode preview is often spoken over.
    assert not dsm.SONG_FAMILY_STYLE.search(style), style


def test_a_lyric_line_is_not_reference_dialogue():
    # is_dialogue_event picks repair references and the gate below; an OP/ED lyric is neither.
    assert not common.is_dialogue_event(ev(text="Light it up, baby.", style="OP - English"))
    assert not common.is_dialogue_event(ev(text="Your dreams are where your heart is", style="ED_Eng"))
    assert common.is_dialogue_event(ev(text="A tearful goodbye wouldn't suit us.", style="Default"))


@pytest.mark.parametrize(
    "style,text",
    [
        ("OP", r"{\alpha&HDE&\blur0.6}An empty laundromat signals my lucky day"),  # Chainsaw Man S01E01
        ("op trans", "Even the number of several billion heartbeats"),  # Steins;Gate S01E01
    ],
)
def test_opening_lyrics_on_plain_op_styles_are_kept_by_the_classifier_itself(style, text):
    # Dropped by the per-event classifier until OP/ED became a token match; only the
    # named-signs-track rule rescued them. A mixed track now keeps them too.
    assert dsm.keep_event(ev(text=text, style=style), mixed_track=True)


# --- #479: whisper's lines inside songs go even with signs off --------------------------


def _lyric(start, end, text, style="OP - English"):
    return pysubs2.SSAEvent(start=start, end=end, text=text, style=style)


def test_plain_lyrics_shows_each_line_once():
    layers = [_lyric(0, 3000, "{\\bord3}One line here"), _lyric(0, 3000, "{\\clip(0,0,9,9)}One line here")]
    again = [_lyric(60000, 63000, "One line here")]  # the chorus comes round again
    frames = [_lyric(5000 + 40 * i, 5040 + 40 * i, "Frame by frame") for i in range(50)]
    assert dsm.plain_lyrics(layers + again + frames) == [
        (0, 3000, "One line here"),
        (5000, 7000, "Frame by frame"),
        (60000, 63000, "One line here"),
    ]


def test_plain_lyrics_keeps_only_english_text():
    assert dsm.plain_lyrics([_lyric(0, 3000, "Sora wo miageru", "OP - Romaji"), _lyric(0, 3000, "\u7a7a", "OP - English")]) == []
    assert dsm.plain_lyrics([_lyric(0, 3000, "{\\p1}m 0 0 l 9 9{\\p0}")]) == []


def _sign(start, end, text, style="Signs", y=None):
    place = f"{{\\pos(400,{y})}}" if y is not None else ""
    return pysubs2.SSAEvent(start=start, end=end, text=place + text, style=style)


def test_plain_signs_joins_the_pieces_of_one_card_top_to_bottom():
    card = [
        _sign(1000, 6000, "The first wall is far away,\\Nand the second is close.", y=300),
        _sign(1000, 6000, "Public Information", y=100),
        _sign(1100, 6000, "bbbbbbbbbbbb", y=200),
        _sign(1000, 6000, "About the Walls", y=200),
        _sign(1000, 6000, "Public Information", y=101),  # a second layer
    ]
    assert dsm.plain_signs(card, []) == [
        (1000, 6000, "Public Information\\NAbout the Walls\\NThe first wall is far away, and the second is close.")
    ]


def test_plain_signs_never_stacks_more_than_two_blocks():
    signs = [_sign(1000 * i, 20000, f"Sign number {i}") for i in range(5)]
    assert [a for a, _b, _t in dsm.plain_signs(signs, [])] == [0, 1000]


def test_a_signs_track_that_is_really_dialogue_gives_nothing():
    lines = [_sign(4000 * i, 4000 * i + 2000, f"Spoken line {i}") for i in range(10)]
    cards = [pysubs2.SSAEvent(start=4000 * i, end=4000 * i + 2000, text="x") for i in range(10)]
    assert dsm.plain_signs(lines, cards) == []
    assert len(dsm.plain_signs(lines[:2], cards)) == 2


def test_plain_lyrics_drops_words_animated_one_by_one():
    words = [_lyric(300 * i, 300 * i + 900, w, "ED_ENG") for i, w in enumerate(["Look", "at", "that", "sky"])]
    assert dsm.plain_lyrics(words) == []
    assert dsm.plain_lyrics([*words, _lyric(0, 3000, "Look at that sky", "ED_ENG")]) == [(0, 3000, "Look at that sky")]


# --- more signs and songs from the release's own tracks (#454) ---


def test_plain_lyrics_takes_an_unlabelled_song_only_when_it_reads_as_english():
    english = ["The night is falling on the town", "And I will wait for you", "Nothing can hold me now"]
    romaji = ["Yoru ga kuru made", "Kimi to aruku michi", "Sora wa takaku hikaru"]
    rows = lambda lines, style: [_lyric(5000 * i, 5000 * i + 3000, t, style) for i, t in enumerate(lines)]  # noqa: E731
    assert [t for _a, _b, t in dsm.plain_lyrics(rows(english, "Death Note OP"))] == english
    assert dsm.plain_lyrics(rows(romaji, "Death Note OP")) == []
    assert dsm.plain_lyrics(rows(english, "OP Romaji")) == [], "a label beats the guess"
    assert dsm.plain_lyrics(rows(english[:2], "ED")) == [], "too little to tell a language from"


def test_a_font_name_is_not_a_romaji_song():
    assert dsm._song_lang_hint("sign_TimesNewRoman") is None
    assert dsm._song_lang_hint("OP Roma") == "romaji"


@pytest.mark.parametrize(
    ("text", "style", "sign"),
    [
        ("NORTH GATE", "Default", True),  # capitals the dub does not say
        ("GO HOME NOW", "Default", False),  # the dub says it
        ("LOOK OUT!", "Default", False),  # a shout
        ("{\\an8}A quiet caption", "Default", False),  # lifted, but the dub is speaking
        ("{\\move(1,1,2,2)}Something else", "Default", False),  # an effect on a spoken line
        ("{\\pos(5,5)}Placed text", "Default", True),
        ("{\\pos(5,5)}Go home now", "Default", False),
        ("{\\pos(5,5)}Go home now", "Signs", True),  # a sign the dub reads aloud is still a sign
        ("Plain words", "Default", False),
    ],
)
def test_dialogue_track_signs(text, style, sign):
    spoken = [(1000, 3000, {"go", "home", "now"})]
    assert dsm._dialogue_track_sign(pysubs2.SSAEvent(start=1000, end=3000, text=text, style=style), spoken) is sign


def test_a_lifted_line_counts_when_the_dub_is_silent():
    ev = pysubs2.SSAEvent(start=9000, end=11000, text="{\\an8}A quiet caption", style="Default")
    assert dsm._dialogue_track_sign(ev, [(1000, 3000, {"go"})])


def test_extra_signs_never_repeat_or_crowd_a_shown_one():
    shown = [(10000, 12000, "Station")]
    extra = [(11000, 13000, "Other"), (13000, 14000, "Station"), (40000, 42000, "Station"), (20000, 21000, "New")]
    assert dsm._add_signs(shown, extra) == [shown[0], (20000, 21000, "New"), (40000, 42000, "Station")]


def test_song_lines_are_judged_without_untitled_dub_captions(monkeypatch):
    from dubtitlerr.core import reftracks

    asked = []
    monkeypatch.setattr(reftracks, "references", lambda video, sample_text=None, **k: asked.append(sample_text) or [])
    dsm._reference_dialogue_ms("v.mkv", [pysubs2.SSAEvent(text="{\\i1}We went"), pysubs2.SSAEvent(text="home.")])
    assert asked == ["We went home."], "the dub's words are what tells its captions from a translation (#479)"


# --- process_one: songs and on-screen text at the top (#479) ---------------------------


def _signs_setup(tmp_path, monkeypatch):
    """One episode with its working .srt; its video has no subtitle track unless the test gives it one."""
    stem = str(tmp_path / "ep")
    srt, ass = stem + dsm.SUFFIX, stem + dsm.names.WORK_ASS
    with open(srt, "w", encoding="utf-8") as f:
        f.write("1\n00:00:01,000 --> 00:00:02,000\nHello.\n")
    monkeypatch.setattr(dsm, "find_video", lambda s: stem + ".mkv")
    return srt, stem, ass


def _song_case(tmp_path, monkeypatch, spoken, style="OP English"):
    """A 4-card .srt whose cards 2 and 3 sit inside a song at 10-20 s."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch)
    with open(srt, "w", encoding="utf-8") as f:
        f.write(
            "1\n00:00:01,000 --> 00:00:03,000\nBefore it.\n\n"
            "2\n00:00:11,000 --> 00:00:13,000\nInvented lyric.\n\n"
            "3\n00:00:15,000 --> 00:00:17,000\n- Two\n- speakers.\n\n"
            "4\n00:00:30,000 --> 00:00:32,000\n<i>After it.</i>\n\n"
        )

    def extract(video, idx, out):
        subs = pysubs2.SSAFile()
        subs.styles[style] = pysubs2.SSAStyle()
        subs.events = [pysubs2.SSAEvent(start=10000, end=20000, text="la la", style=style)]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [2])
    monkeypatch.setattr(dsm, "signs_track_dedicated", lambda video, langs: True)
    monkeypatch.setattr(dsm, "extract", extract)
    monkeypatch.setattr(dsm, "_reference_dialogue_ms", lambda video, cards: spoken)
    return srt, ass


def test_without_songs_or_signs_the_srt_is_the_product(tmp_path, monkeypatch):
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch)
    assert dsm.process_one(srt) == "ok"
    rec = common.read_stages(stem)["signs"]
    assert rec["outcome"] == "ok"
    assert os.path.exists(srt) and not os.path.exists(ass)


def test_an_earlier_signs_ass_is_removed(tmp_path, monkeypatch):
    """mux prefers an .ass: one left from an earlier run would ship the older text."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch)
    with open(ass, "w") as f:
        f.write("[Script Info]\n")
    assert dsm.process_one(srt) == "ok"
    assert os.path.exists(srt) and not os.path.exists(ass)


def test_song_cards_are_dropped_and_the_rest_is_untouched(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000), (15000, 17000)], style="OP Romaji")
    assert dsm.process_one(srt) == "ok"
    assert open(srt, encoding="utf-8").read() == (
        "1\n00:00:01,000 --> 00:00:03,000\nBefore it.\n\n"
        "2\n00:00:15,000 --> 00:00:17,000\n- Two\n- speakers.\n\n"
        "3\n00:00:30,000 --> 00:00:32,000\n<i>After it.</i>\n\n"
    )
    assert not os.path.exists(ass)
    once = open(srt, "rb").read()
    assert dsm.process_one(srt) == "ok" and open(srt, "rb").read() == once


def test_english_lyrics_show_at_the_top(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000), (15000, 17000)])
    assert dsm.process_one(srt) == "ok"
    assert os.path.exists(ass) and not os.path.exists(srt), "mux ships the .ass"
    subs = pysubs2.load(ass)
    lyric = [e for e in subs.events if e.style == "Lyrics"]
    assert [(e.start, e.end, e.plaintext) for e in lyric] == [(10000, 20000, "la la")]
    assert subs.styles["Lyrics"].alignment == pysubs2.Alignment.TOP_CENTER
    assert [e.plaintext for e in subs.events if e.style == "Dubtitles"] == ["Before it.", "- Two\n- speakers.", "After it."]
    from dubtitlerr.pipeline import episode_quality, publish_gate

    assert len(publish_gate.parse_ass(open(ass, encoding="utf-8").read(), strict=True)) == 3, "lyrics are not dialogue"
    assert episode_quality.ass_role("Lyrics", True) == "song"


def test_one_releases_signs_show_and_the_srt_goes(tmp_path, monkeypatch):
    """Two releases' versions of the same signs in one video: the fuller one shows, alone."""
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[])

    def extract(video, idx, out):
        subs = pysubs2.SSAFile()
        subs.events = [_sign(5000, 8000, {2: "Tokyo", 3: "Tokyo Station"}[idx], "Default")]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [2, 3])
    monkeypatch.setattr(dsm, "extract", extract)
    assert dsm.process_one(srt) == "ok" and not os.path.exists(srt)
    subs = pysubs2.load(ass)
    assert [e.plaintext for e in subs.events if e.style == "Signs"] == ["Tokyo Station"]
    assert sum(e.style == "Dubtitles" for e in subs.events) == 4, "no reference dialogue: every card stays"


def test_one_bad_track_does_not_hide_the_others(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[])

    def extract(video, idx, out):
        if idx == 2:
            raise OSError("bad track")
        subs = pysubs2.SSAFile()
        subs.events = [_sign(5000, 8000, "Tokyo Station", "Default")]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "signs_sub_streams", lambda video, langs: [2, 3])
    monkeypatch.setattr(dsm, "extract", extract)
    assert dsm.process_one(srt) == "ok"
    assert [e.plaintext for e in pysubs2.load(ass).events if e.style == "Signs"] == ["Tokyo Station"]


def test_no_reference_dialogue_leaves_song_cards_alone(tmp_path, monkeypatch):
    srt, _ass = _song_case(tmp_path, monkeypatch, spoken=[])
    before = open(srt, "rb").read()
    assert dsm.process_one(srt) == "ok" and open(srt, "rb").read() == before


def test_an_unmarked_song_changes_nothing(tmp_path, monkeypatch):
    srt, _ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)], style="Default")
    before = open(srt, "rb").read()
    assert dsm.process_one(srt) == "ok" and open(srt, "rb").read() == before


def test_an_unreadable_track_does_not_hold_the_episode(tmp_path, monkeypatch):
    srt, _ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])
    before = open(srt, "rb").read()

    def boom(video, idx, out):
        raise OSError("ffmpeg")

    monkeypatch.setattr(dsm, "extract", boom)
    assert dsm.process_one(srt) == "ok" and open(srt, "rb").read() == before


def test_signs_come_from_the_dialogue_track_too(tmp_path, monkeypatch):
    from dubtitlerr.core import reftracks

    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])
    asked = {}

    def references(video, sample_text=None, **kwargs):
        asked["sample"] = sample_text
        return [SimpleNamespace(index=7)]

    monkeypatch.setattr(reftracks, "references", references)
    sign = pysubs2.SSAEvent(start=40000, end=42000, text="NORTH GATE", style="Default")
    monkeypatch.setattr(dsm, "_load_stream_events", lambda video, idx: [sign] if idx == 7 else [])
    assert dsm.process_one(srt) == "ok"
    assert [e.plaintext for e in pysubs2.load(ass).events if e.style == "Signs"] == ["NORTH GATE"]
    assert "Before it." in asked["sample"], "untitled dub captions are found by comparing words (#479)"


def test_a_picture_signs_track_gives_only_what_the_dub_does_not_say(tmp_path, monkeypatch):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])

    def extract(video, idx, out):
        subs = pysubs2.SSAFile()
        subs.events = [
            pysubs2.SSAEvent(start=1000, end=3000, text="Before it."),
            pysubs2.SSAEvent(start=40000, end=42000, text="North Gate"),
        ]
        subs.save(out)
        return True

    monkeypatch.setattr(dsm, "extract", extract)
    monkeypatch.setattr(dsm.picture_subs, "is_picture", lambda video, idx: True)
    assert dsm.process_one(srt) == "ok"
    assert [e.plaintext for e in pysubs2.load(ass).events if e.style == "Signs"] == ["North Gate"]


def test_a_chown_failure_is_logged_and_does_not_stop_the_episode(tmp_path, monkeypatch, capsys):
    srt, ass = _song_case(tmp_path, monkeypatch, spoken=[(1000, 3000)])

    def refuse(*a, **k):
        raise OSError("Operation not permitted")

    monkeypatch.setattr(dsm.os, "chown", refuse)
    assert dsm.process_one(srt) == "ok" and os.path.exists(ass)
    assert "chown failed for" in capsys.readouterr().out


def test_an_earlier_ass_that_cannot_be_removed_stops_the_merge(tmp_path, monkeypatch):
    """mux would prefer it, and ship the older text."""
    srt, stem, ass = _signs_setup(tmp_path, monkeypatch)
    open(ass, "w").close()

    def refuse(path):
        raise OSError("read-only")

    monkeypatch.setattr(dsm.os, "remove", refuse)
    assert dsm.process_one(srt) == "build-error"
    assert common.read_stages(stem)["signs"]["outcome"] == "build-error"


def test_translator_credits_and_lines_the_dialogue_shows_are_not_put_at_the_top():
    cards = [pysubs2.SSAEvent(start=10000, end=12000, text="Carry on the oath until my last scene.")]

    def keep(text, at=10000):
        return dsm._worth_showing((at, at + 2000, text), cards)

    assert not keep("Translation\\NA. Person\\NSubtitle Timing\\NB. Person\\NQuality Check", 90000)
    assert not keep("Subtitle translation by: A. Person", 90000)
    assert not keep("Carry on the oath until my last scene")
    assert keep("Carry on the oath until my last scene", 60000), "the same words much later are a sign"
    assert keep("Translation Bureau", 90000), "one such word is just a sign"
    assert keep("Medical College\\NHospital")
    assert keep("Last scene"), "two words are too few to call it doubled"
