"""Unit tests for mine_glossary.py's mine_text() (T19): the pure counting/tracking pass
over a block of subtitle plaintext that main() runs per-episode, before its own
COMMON-word + MIN_COUNT + already-known filtering of the accumulated results.

DIVERGENCE from the v1-polish spec (phase 4, T19: "word in the COMMON
deny-set -> ignored"): mine_text() itself does NOT consult COMMON at all -- it counts
and tracks every capitalized candidate word unconditionally. The COMMON exclusion is
applied downstream in main(): `t.lower() not in COMMON` (mine_glossary.py). The case
below documents mine_text()'s real (unfiltered) behavior for a COMMON word instead of
asserting the false claim that mine_text() ignores it.
"""

import json
import os
import subprocess
import sys
import types

import pysubs2
import pytest

from dubtitlerr.core import artifact_store, common
from dubtitlerr.glossary import mine_glossary


def test_mine_text():
    # 1. capitalized word mid-sentence -> counted + tracked in midsentence
    counter, poss, mid = {}, {}, set()
    mine_glossary.mine_text("I saw Luffy today.", counter, poss, mid)
    assert counter == {"Luffy": 1}
    assert poss == {}
    assert mid == {"Luffy"}

    # 2. capitalized word at sentence start -> counted, NOT tracked in midsentence
    counter, poss, mid = {}, {}, set()
    mine_glossary.mine_text("Zoro drew his blade.", counter, poss, mid)
    assert counter == {"Zoro": 1}
    assert mid == set()

    # 3. lowercase word -> ignored entirely (not counted, not tracked)
    counter, poss, mid = {}, {}, set()
    mine_glossary.mine_text("he saw luffy today", counter, poss, mid)
    assert counter == {}
    assert mid == set()

    # 4. word in the COMMON deny-set -> mine_text() does NOT filter it (see divergence
    #    note above); it's counted/tracked like any other capitalized candidate. The
    #    downstream `t.lower() not in COMMON` exclusion in main() is what actually drops it.
    assert "doctor" in mine_glossary.COMMON
    counter, poss, mid = {}, {}, set()
    mine_glossary.mine_text("I saw the Doctor again.", counter, poss, mid)
    assert counter == {"Doctor": 1}
    assert mid == {"Doctor"}

    # 5. word shorter than 3 chars -> ignored (the word-candidate regex itself requires
    #    >= 3 characters, before the capitalization check is even applied)
    counter, poss, mid = {}, {}, set()
    mine_glossary.mine_text("I saw Oz today", counter, poss, mid)
    assert counter == {}
    assert mid == set()


# --- V2 C8: COMMON loaded from data/common_proper_noun_deny.txt, inline fallback -------


def test_common_loads_from_data_file():
    """The real data/common_proper_noun_deny.txt (repo-relative, present in this
    checkout) reproduces the exact same set as the inline fallback."""
    loaded = mine_glossary._load_common("data/common_proper_noun_deny.txt")
    fallback = mine_glossary._load_common("data/does_not_exist.txt")
    assert loaded == fallback == set(mine_glossary._COMMON_FALLBACK)


def test_common_falls_back_when_data_file_missing():
    common = mine_glossary._load_common("data/nope_this_file_does_not_exist.txt")
    assert "doctor" in common and "luffy" not in common


def test_common_data_file_comments_and_blanks_are_skipped(tmp_path):
    f = tmp_path / "deny.txt"
    f.write_text("# a comment\n\nFoo\n  \nBAR\n")
    common = mine_glossary._load_common(str(f))
    assert common == {"foo", "bar"}


# --- context isolation: never mine our own previously-muxed dubtitle -----------
#
# mine_glossary has its OWN ffprobe subtitle selector (it does not go through
# common.eng_sub_streams), so the chokepoint fix in common.py does not reach it. Without
# the exclusion below, a regeneration would re-mine last version's spellings out of our
# own output and reinforce its mistakes into the glossary.


def _fake_subprocess(streams, monkeypatch):
    """Stub mine_glossary's subprocess: ffprobe answers with `streams`, ffmpeg writes a
    one-line .ass at the requested output path. Records every argv for assertions."""
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[0] == "ffprobe":
            return types.SimpleNamespace(stdout=json.dumps({"streams": streams}), returncode=0)
        sub = pysubs2.SSAFile()
        sub.events = [pysubs2.SSAEvent(start=0, end=1000, text="Luffy went to Alabasta.")]
        sub.save(cmd[-1])
        return types.SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(mine_glossary, "subprocess", types.SimpleNamespace(run=run, DEVNULL=-3))
    return calls


def _stream(index, title=None, lang="eng", codec="ass"):
    tags = {"language": lang}
    if title is not None:
        tags["title"] = title
    return {"index": index, "codec_name": codec, "tags": tags}


def test_eng_sub_text_ffprobe_query_requests_the_title_tag(monkeypatch):
    calls = _fake_subprocess([], monkeypatch)
    mine_glossary.eng_sub_text("fake.mkv")
    entries = calls[0][calls[0].index("-show_entries") + 1]
    assert "title" in entries.split(":")[-1]


def test_eng_sub_text_skips_our_own_dubtitles_track(monkeypatch):
    """Two English tracks: the human fansub and our old output. The fansub must win."""
    calls = _fake_subprocess([_stream(2, title=common.TRACK_NAME), _stream(3, title="English (Fansub)")], monkeypatch)
    assert "Luffy" in mine_glossary.eng_sub_text("fake.mkv")
    ffmpeg = [c for c in calls if c[0] == "ffmpeg"][0]
    assert ffmpeg[ffmpeg.index("-map") + 1] == "0:3"  # extracted the fansub, not ours


def test_eng_sub_text_mines_nothing_when_only_track_is_our_dubtitle(monkeypatch):
    """No fallback -- an episode whose only English sub is our old dubtitle contributes
    no glossary terms at all rather than re-mining itself."""
    calls = _fake_subprocess([_stream(2, title=common.TRACK_NAME)], monkeypatch)
    assert mine_glossary.eng_sub_text("fake.mkv") == ""
    assert not [c for c in calls if c[0] == "ffmpeg"]  # never even extracted it


def test_eng_sub_text_keeps_an_untitled_english_track(monkeypatch):
    _fake_subprocess([_stream(2)], monkeypatch)
    assert "Alabasta" in mine_glossary.eng_sub_text("fake.mkv")


# --- D5 (task 12): possessive folding, two admission lanes ---------------------
#
# `Brownbeard's` used to match nothing: the `^[A-Z][a-z]{3,}$` test ran against a core
# that still carried its `'s`, so the occurrence was counted as neither the possessive
# nor the base form and the evidence was discarded. Folding it back is only safe under a
# rule that lets possessive evidence REINFORCE a candidate but never ORIGINATE one --
# hence two counters and two admission lanes. No English-dictionary gate is added here:
# 13 of this show's 81 glossary names ARE dictionary words (Brook, Robin, Chopper,
# Crocodile, Buggy, Smoker, Shanks, Marco, Roger, ...), so a gate would make 16% of the
# cast permanently unmineable.


def test_fold_strips_an_ascii_possessive():
    assert mine_glossary._fold("Brownbeard's") == "Brownbeard"


def test_curly_apostrophe_possessive_folds_too():
    # chr(0x2019) is built, never typed: a literal curly apostrophe has been silently
    # normalised to ASCII in this repo's source before, disabling a guard while leaving
    # a test that still looked right.
    assert mine_glossary._fold("Brownbeard" + chr(0x2019) + "s") == "Brownbeard"


def test_fold_leaves_plain_and_internal_apostrophe_words_alone():
    assert mine_glossary._fold("Brownbeard") == "Brownbeard"
    assert mine_glossary._fold("Kin'emon") == "Kin'emon"
    assert mine_glossary._fold("D'Arby") == "D'Arby"
    assert mine_glossary._fold("Boss'") == "Boss'"  # bare trailing quote is not an 's fold


def test_internal_apostrophe_names_are_still_ignored_by_the_candidate_regex():
    """Unchanged from before D5: the capitalisation test rejects them, fold or no fold."""
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text("I met Kin'emon and D'Arby, and also Kin'emon's brother.", bare, poss, mid)
    assert bare == {} and poss == {} and mid == set()


def test_mine_text_splits_bare_and_possessive_lanes():
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text(
        "I saw Brownbeard once.\nI saw Brownbeard's crew.\nI saw Brownbeard" + chr(0x2019) + "s ship.", bare, poss, mid
    )
    assert bare == {"Brownbeard": 1}
    assert poss == {"Brownbeard": 2}
    assert mid == {"Brownbeard"}


def test_a_possessive_never_enters_the_midsentence_set():
    """The mid-sentence set is the capitalisation-ambiguity guard on the auto-append lane.
    Possessives stay out of it, so they cannot supply evidence the bare form lacks."""
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text("I saw Vegapunk's lab.", bare, poss, mid)
    assert bare == {} and poss == {"Vegapunk": 1} and mid == set()


def test_possessives_may_not_push_a_weak_candidate_over_the_floor():
    text = "I told the Boss to wait.\nBoss's men arrived.\nBoss's ship moved."
    added, queue = mine_glossary.mine(text, min_count=3, common=set(), existing=set())
    assert "Boss" not in added
    assert queue["Boss"] == {"reason": "possessive_floor_crossing", "bare": 1, "possessive": 2}


def test_possessives_cannot_originate_through_the_midsentence_gate():
    """Bare count clears the floor but only sentence-initially. A mid-sentence POSSESSIVE
    must not supply the mid-sentence evidence the bare form never provided."""
    text = "Boss walked.\nBoss waited.\nBoss left.\nI saw Boss's ship."
    added, queue = mine_glossary.mine(text, min_count=3, common=set(), existing=set())
    assert added == [] and queue == {}


def test_possessives_reinforce_a_term_that_already_qualifies():
    # DIVERGENCE from the brief's fixture ("Brownbeard came." etc): every sentence there
    # puts the token FIRST, so mine_text never marks it mid-sentence and main()'s
    # long-standing `t in mid` gate drops it -- the test could not pass against a correct
    # implementation. Reworded so the token is genuinely mid-sentence; assertion unchanged.
    text = "I saw Brownbeard come.\nI saw Brownbeard leave.\nI saw Brownbeard sing.\nI saw Brownbeard's crew flee."
    added, queue = mine_glossary.mine(text, min_count=3, common=set(), existing=set())
    assert "Brownbeard" in added
    assert queue == {}  # reinforcement, not a second lane entry


def test_reinforcing_possessives_are_counted_but_do_not_change_the_verdict():
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text(
        "I saw Vegapunk go.\nI saw Vegapunk again.\nI saw Vegapunk thrice.\nI saw Vegapunk's lab.\nI saw Vegapunk's crew.",
        bare,
        poss,
        mid,
    )
    assert bare == {"Vegapunk": 3} and poss == {"Vegapunk": 2}
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set()) == (["Vegapunk"], {})


def test_a_dictionary_word_name_is_still_mineable():
    """Brook, Robin and Chopper are Straw Hats AND English words. No dictionary gate.
    (Fixture reworded from the brief for the same mid-sentence reason as above.)"""
    text = "I saw Brook play.\nI saw Brook laugh.\nI saw Brook sing."
    added, _ = mine_glossary.mine(text, min_count=3, common=set(), existing=set())
    assert "Brook" in added


def test_a_folded_contraction_is_still_caught_by_the_common_deny_list():
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text("Oh, That's it. He's gone. It's over.", bare, poss, mid)
    assert bare == {} and poss == {"That": 1}  # He's/It's are too short to be candidates
    assert "that" in mine_glossary.COMMON  # ...and the fold target is denied downstream


def test_admit_skips_common_and_already_known_terms():
    bare, poss, mid = {"Doctor": 4, "Luffy": 4}, {}, {"Doctor", "Luffy"}
    assert mine_glossary.admit(bare, poss, mid, 3, {"doctor"}, {"luffy"}) == ([], {})


# --- main(): the crossing lane is persisted, never appended --------------------


def _run_main(tmp_path, text, monkeypatch, cfg=None):
    show = tmp_path / "Some Show"
    show.mkdir()
    (show / "E01.mkv").write_text("")
    gloss = tmp_path / "gloss"
    gloss.mkdir()
    gpath = gloss / "Some Show.json"
    if cfg is not None:
        gpath.write_text(json.dumps(cfg))
    monkeypatch.setattr(mine_glossary, "GLOSS_DIR", str(gloss))
    monkeypatch.setattr(mine_glossary, "MIN_COUNT", 3)
    monkeypatch.setattr(mine_glossary, "eng_sub_text", lambda p: text)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])
    mine_glossary.main()
    assert gpath.exists(), "main() wrote no glossary at all"
    return json.loads(gpath.read_text())


def test_main_queues_a_crossing_term_for_review_instead_of_appending_it(tmp_path, monkeypatch):
    out = _run_main(tmp_path, "I told the Boss to wait.\nBoss's men arrived.\nBoss's ship moved.", monkeypatch)
    assert "Boss" not in out["names"]
    assert out["flagged"]["Boss"] == {"reason": "possessive_floor_crossing", "bare": 1, "possessive": 2}


def test_main_appends_a_term_that_qualifies_on_bare_count_alone(tmp_path, monkeypatch):
    out = _run_main(
        tmp_path,
        "I saw Brownbeard come.\nI saw Brownbeard leave.\nI saw Brownbeard sing.\nI saw Brownbeard's crew flee.",
        monkeypatch,
    )
    assert not out["names"] and list(out["flagged"]) == ["Brownbeard"]
    assert out["flagged"]["Brownbeard"]["reason"] == "awaiting-approval"


def test_main_never_clobbers_a_stronger_flagged_entry(tmp_path, monkeypatch):
    """The crossing lane is the weakest evidence in the file; it must not displace a
    reason glossary_verify/glossary_acquire already put in front of a human."""
    cfg = {"show": "Some Show", "names": [], "flagged": {"Boss": {"reason": "share-too-close"}}}
    out = _run_main(tmp_path, "I told the Boss to wait.\nBoss's men arrived.\nBoss's ship moved.", monkeypatch, cfg=cfg)
    assert out["flagged"]["Boss"] == {"reason": "share-too-close"}
    assert "Boss" not in out["names"]


def test_mine_text_optionally_reports_the_surface_spellings(monkeypatch):
    """D3a: a consumer needs the forms behind a folded key, not just the count -- a review
    queue entry stripped of the evidence it escalated on cannot be reviewed."""
    bare, poss, mid, forms = {}, {}, set(), {}
    mine_glossary.mine_text(
        "We fought Brownbeard here. The Brownbeard" + chr(0x2019) + "s crew fled. I know Brownbeard's ship.",
        bare,
        poss,
        mid,
        forms,
    )
    assert forms["Brownbeard"] == {"Brownbeard": 1, "Brownbeard" + chr(0x2019) + "s": 1, "Brownbeard's": 1}
    assert bare["Brownbeard"] == 1 and poss["Brownbeard"] == 2  # lanes unaffected by `forms`


def test_mine_text_forms_is_optional_and_changes_nothing():
    a = ({}, {}, set())
    b = ({}, {}, set())
    text = "We fought Brownbeard here. Brownbeard's crew fled."
    mine_glossary.mine_text(text, *a)
    mine_glossary.mine_text(text, *b, None)
    assert a == b


def test_eng_sub_text_passes_ffprobe_no_option_ffprobe_rejects(monkeypatch):
    """ffprobe has no -nostdin, and it consumed the VIDEO PATH as that option's value.

    ffprobe then exited 1 with empty stdout, json.loads("") raised, and
    `except Exception: return ""` swallowed it -- so eng_sub_text returned "" for every file
    on every show, and the miner's summary ("0 new ep(s), no new terms") read exactly like a
    normal no-op. Measured 2026-08-28 on Sword Art Online: two English fansub tracks on every
    episode, nothing mined, no glossary written. And with no glossary decisions.show_for
    returns "", so the show has no decision store and the review page refuses every verdict.

    Every other -nostdin in this repo is on ffmpeg, where it is valid. What actually keeps
    the child off the terminal is stdin=DEVNULL, which this call already passes.

    The tests above could not catch this: they fake subprocess.run and return well-formed
    JSON whatever argv they are handed, so the argument list itself was never the subject."""
    calls = _fake_subprocess([_stream(2, title="English (Fansub)")], monkeypatch)

    mine_glossary.eng_sub_text("fake.mkv")

    probe = calls[0]
    assert probe[0] == "ffprobe"
    assert "-nostdin" not in probe, "ffprobe takes the NEXT argument as its value -- the video path"
    assert probe[-1] == "fake.mkv", "the path must be the argument, never an option's value"


def test_eng_sub_text_reports_a_broken_probe_instead_of_looking_empty(monkeypatch, capsys):
    """Returning "" is right -- a release with no fansub track mines nothing, which is
    normal. What is not acceptable is that a BROKEN probe looks identical to it. That is
    what let a wrong argument list run unnoticed against every show in the library."""

    def boom(cmd, **kw):
        raise OSError("ffprobe not found")

    monkeypatch.setattr(mine_glossary, "subprocess", types.SimpleNamespace(run=boom, DEVNULL=-3))

    assert mine_glossary.eng_sub_text("fake.mkv") == ""
    assert "fake.mkv" in capsys.readouterr().out, "the failure must name the file it could not read"


def test_eng_sub_text_skips_an_episode_whose_extraction_times_out(monkeypatch, capsys):
    """One slow episode must not cost the whole show's mining.

    Only the ffprobe half was inside a try. The ffmpeg extraction was not, so a
    TimeoutExpired propagated out of eng_sub_text, out of main(), and killed the run --
    discarding every term mined from the episodes before it. Measured 2026-08-28 on Sword
    Art Online: the run died on E11 and the ten episodes already mined were lost with it.

    A per-episode failure is a per-episode loss. It is REPORTED, because a show that mines
    nothing and a show that could not be read must not look the same -- the lesson from the
    -nostdin bug two commits ago."""
    calls = _fake_subprocess([_stream(2, title="English (Fansub)")], monkeypatch)

    def run(cmd, **kw):
        if cmd[0] == "ffprobe":
            return types.SimpleNamespace(stdout=json.dumps({"streams": [_stream(2, title="Fansub")]}), returncode=0)
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout", 0))

    monkeypatch.setattr(
        mine_glossary, "subprocess", types.SimpleNamespace(run=run, DEVNULL=-3, TimeoutExpired=subprocess.TimeoutExpired)
    )

    assert mine_glossary.eng_sub_text("slow.mkv") == "", "the episode is skipped, not fatal"
    assert "slow.mkv" in capsys.readouterr().out, "and named, so a systematic failure is visible"
    assert calls is not None


def test_the_extraction_timeout_is_generous_and_configurable(monkeypatch):
    """120s was not enough. Extracting one 352MB episode's subtitle measured 0.8s warm but
    51.7s on the `-c:s copy` path, and the miner walks 25 files back to back over a network
    mount, so a cold or contended run is far slower than any single warm measurement
    suggests. The timeout is a backstop against a wedged ffmpeg, not a budget."""
    assert mine_glossary.EXTRACT_TIMEOUT >= 300, "a per-episode backstop, not a stopwatch"
    monkeypatch.setenv("MINE_EXTRACT_TIMEOUT", "42")
    assert mine_glossary._extract_timeout() == 42.0, "tunable without a code change, like MINE_MIN_COUNT"


def test_eng_sub_text_prefers_dialogue_over_a_signs_and_songs_track(monkeypatch):
    """The FIRST English track is not necessarily the one with dialogue in it.

    Measured 2026-08-28 on Sword Art Online E01: track 2 is titled "S&S English" and holds
    3,233 events of which 2,142 are Opening-Romaji karaoke, 780 Opening-Kanji, plus signs,
    UI text and "Next Episode" preview cards -- and almost no dialogue. Track 3 (Coalgirls)
    is the real script. Taking cand[0] mined the karaoke track and admitted 418 "names",
    among them Above, Again, Address, Advice and Episode (from "Next Episode"), which then
    went into the Whisper initial_prompt as words to spell correctly.

    common.SIGNS_TITLE already encodes this -- it is what mux uses to find signs tracks, and
    it matches both "S&S" and "Forced". Reused rather than re-derived, so the miner and the
    muxer cannot disagree about what a signs track is."""
    calls = _fake_subprocess(
        [_stream(2, title="S&S English"), _stream(3, title="Coalgirls Subs English"), _stream(4, title="Dialog ENG Forced")],
        monkeypatch,
    )

    mine_glossary.eng_sub_text("fake.mkv")

    extract = [c for c in calls if c[0] == "ffmpeg"][0]
    assert "0:3" in extract, f"must extract the dialogue track, not the signs/songs one: {extract}"


def test_eng_sub_text_mines_nothing_when_every_english_track_is_signs(monkeypatch):
    """No fallback, for the same reason our own dubtitle track has none: mining a karaoke
    track is worse than mining nothing. Junk in the glossary becomes junk in the Whisper
    prompt and junk in glossary.correct's name list, applied to every future episode."""
    _fake_subprocess([_stream(2, title="Signs & Songs"), _stream(3, title="English Forced")], monkeypatch)

    assert mine_glossary.eng_sub_text("fake.mkv") == ""


def _fake_styled(streams, events, monkeypatch):
    """ffprobe answers with `streams`; the extraction writes `events` as (style, text)."""

    def run(cmd, **kw):
        if cmd[0] == "ffprobe":
            return types.SimpleNamespace(stdout=json.dumps({"streams": streams}), returncode=0)
        sub = pysubs2.SSAFile()
        sub.events = [pysubs2.SSAEvent(start=i * 1000, end=i * 1000 + 900, text=t, style=st) for i, (st, t) in enumerate(events)]
        sub.save(cmd[-1])
        return types.SimpleNamespace(stdout="", returncode=0)

    monkeypatch.setattr(
        mine_glossary, "subprocess", types.SimpleNamespace(run=run, DEVNULL=-3, TimeoutExpired=subprocess.TimeoutExpired)
    )


def test_eng_sub_text_reads_dialogue_styles_and_skips_the_furniture(monkeypatch):
    """A dialogue TRACK still carries signs, previews, UI and song lyrics.

    Measured 2026-08-28 on Sword Art Online E01 track 3 -- the Coalgirls script, the right
    track -- 655 events of which only 322 are dialogue:

        SAO1 321 · Prev2 129 · Prev1 31 · msg 81 · Signs 68 · SAO-rom 13 · SAO-eng 11 · SAO2 1

    Mining all of it admitted 607 terms. `Incident` came from a Signs headline ("Online Game
    Incident Claims Numerous Victims") and `Remaining` from a song lyric ("Remaining
    ignorant, I cowered in fear") -- title-cased furniture, read as a cast list, and then
    written into the Whisper prompt as words to spell correctly.

    Style names are a fansub convention, not a standard, so this is a heuristic and named as
    one. It is deliberately conservative: an unrecognised style is treated as dialogue,
    because losing real dialogue costs names the glossary exists to hold."""
    _fake_styled(
        [_stream(2, title="Fansub English")],
        [
            ("SAO1", "Kirito went to Aincrad."),
            ("Signs", "Online Game Incident Claims Numerous Victims"),
            ("Prev2", "Next Episode: The Sleeping Knights"),
            ("msg", "Remaining Time"),
            ("SAO-rom", "Yume wa Owaranai"),
            ("char-menu", "Programmer Kayaba Akihiko"),
        ],
        monkeypatch,
    )

    text = mine_glossary.eng_sub_text("fake.mkv")

    assert "Kirito went to Aincrad." in text, "dialogue is what this is for"
    for junk in ("Incident", "Sleeping Knights", "Remaining", "Owaranai", "Programmer"):
        assert junk not in text, f"{junk!r} came from furniture, not from anyone's mouth"


def test_an_unrecognised_style_is_treated_as_dialogue(monkeypatch):
    """The conservative direction. Fansub groups name styles whatever they like, and a miss
    here costs a real name; a false positive only costs some noise the count floor may
    catch anyway."""
    _fake_styled([_stream(2, title="Fansub English")], [("WeirdCustomName", "Asuna drew her rapier.")], monkeypatch)

    assert "Asuna" in mine_glossary.eng_sub_text("fake.mkv")


# --- lowercase-share gate: ordinary words show up lowercase in the same text -----------


def _mined(text):
    bare, poss, mid, lower = {}, {}, set(), {}
    mine_glossary.mine_text(text, bare, poss, mid, lower=lower)
    return bare, poss, mid, lower


def _cap(word, n=3):
    return "\n".join(f"I saw {word} there." for _ in range(n))


def test_mine_text_counts_all_lowercase_tokens_only_when_asked():
    bare, poss, mid, lower = _mined("I like it. Like that. We like Zoro's hat.")
    assert lower["like"] == 2
    assert "zoro" not in lower, "a capitalised word is never a lowercase sighting"
    assert bare == {"Like": 1}, "lowercase never leaks into the capitalised lane"


def test_mine_text_without_lower_behaves_as_before():
    a, b = ({}, {}, set()), ({}, {}, set())
    text = "I like Zoro. Zoro's hat, I like it."
    mine_glossary.mine_text(text, *a)
    mine_glossary.mine_text(text, *b, None, None)
    assert a == b


def test_admit_without_lower_is_unchanged():
    bare, poss, mid, _ = _mined(_cap("Charm") + "\n" + "a charm here\n" * 20)
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set())[0] == ["Charm"]


def test_junk_word_with_high_lowercase_share_is_dropped():
    bare, poss, mid, lower = _mined(_cap("Charm") + "\n" + "a charm here\n" * 12)
    dropped = []
    new, queue = mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower, dropped=dropped)
    assert new == [] and queue == {}
    assert dropped == ["Charm"]


def test_name_with_no_lowercase_form_is_kept():
    bare, poss, mid, lower = _mined(_cap("Zeppeli") + "\nthe charm of it\n" * 5)
    dropped = []
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower, dropped=dropped)[0] == ["Zeppeli"]
    assert dropped == []


def test_dictionary_word_name_never_seen_lowercase_is_kept():
    bare, poss, mid, lower = _mined(_cap("Brook"))
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower)[0] == ["Brook"]


def _gate(b, lo, p=0, min_count=1, word="Merry"):
    """admit() over hand-built counts, so each boundary is exact."""
    return mine_glossary.admit({word: b}, {word: p} if p else {}, {word}, min_count, set(), set(), lower={word.lower(): lo})


def test_evidence_guard_bites_when_share_is_over_threshold():
    assert _gate(b=1, lo=2)[0] == [("Merry")], "share 0.67 but only 2 lowercase sightings: kept"
    assert _gate(b=1, lo=3)[0] == [], "exactly 3 sightings at share 0.75: dropped"
    assert _gate(b=1, lo=0)[0] == ["Merry"]


def test_share_boundary_is_inclusive_at_the_threshold():
    assert _gate(b=2, lo=3)[0] == [], "share exactly 0.6 with 3 sightings: dropped"
    assert _gate(b=3, lo=4)[0] == ["Merry"], "share 0.57: kept"


def test_possessives_count_in_the_share_denominator():
    # bare 1, possessive 8, lowercase 3 -> 3/12 = 0.25: a name people possess, kept
    assert mine_glossary.admit({"Heaven": 1}, {"Heaven": 8}, {"Heaven"}, 3, set(), set(), lower={"heaven": 3})[1] != {}
    assert mine_glossary.admit({"Boss": 1}, {"Boss": 10}, {"Boss"}, 3, set(), set(), lower={"boss": 3})[1] != {}
    dropped = []
    mine_glossary.admit({"Boss": 1}, {"Boss": 10}, {"Boss"}, 3, set(), set(), lower={"boss": 3}, dropped=dropped)
    assert dropped == []


def test_lowercase_possessives_are_lowercase_sightings():
    bare, poss, mid, lower = _mined("the school's roof, the school's door, a school")
    assert lower["school"] == 3
    assert bare == {} and poss == {}


def test_mine_applies_the_lowercase_gate():
    text = "I saw Charm there.\n" * 5 + "a charm here\n" * 50
    assert mine_glossary.mine(text, min_count=3, common=set(), existing=set())[0] == []


def _verdicts(b, lo, min_count=1):
    """admit() on a single word with exact counts -> True when it survives the gate."""
    return mine_glossary.admit({"Word": b}, {}, {"Word"}, min_count, set(), set(), lower={"word": lo})[0] == ["Word"]


@pytest.fixture(autouse=True)
def _fresh_override_notice(monkeypatch):
    monkeypatch.setattr(mine_glossary, "_announced", set(), raising=False)


BAD_SHARES = ["nan", "inf", "-inf", "0", "-0.5", "1.5", "", "abc", "1e-9", "0.06", "0.29", "1e400"]


@pytest.mark.parametrize("bad", BAD_SHARES)
def test_bad_share_env_behaves_as_the_default_in_admit(monkeypatch, bad):
    monkeypatch.setenv("MINE_MAX_LOWER_SHARE", bad)
    assert _verdicts(b=3, lo=3), "share 0.5 is under the default 0.6: kept (a tiny threshold would drop it)"
    assert not _verdicts(b=2, lo=3), "share exactly 0.6 with 3 sightings: dropped"


BAD_EVIDENCE = ["0", "-1", "-2", "2.5", "nan", "", "1e400", "1" + "0" * 400]


@pytest.mark.parametrize("bad", BAD_EVIDENCE)
def test_bad_evidence_env_behaves_as_the_default_in_admit(monkeypatch, bad):
    monkeypatch.setenv("MINE_MIN_LOWER_EVIDENCE", bad)
    assert _verdicts(b=1, lo=0), "no lowercase sightings: kept"
    assert _verdicts(b=1, lo=2), "2 sightings is under the default 3: kept"
    assert not _verdicts(b=1, lo=3), "exactly 3 sightings at share 0.75: dropped"


def test_smallest_legal_values_really_reach_the_division(monkeypatch):
    monkeypatch.setenv("MINE_MIN_LOWER_EVIDENCE", "1")
    new, _ = mine_glossary.admit({}, {}, {"Ghost"}, 0, set(), set(), lower={"ghost": 1})
    assert new == [], "lo=1, b=0, p=0: share 1.0, dropped"
    assert _verdicts(b=1, lo=1), "lo=1, b=1: share 0.5, kept"


def test_a_non_default_override_is_announced_once(monkeypatch, capsys):
    monkeypatch.setenv("MINE_MAX_LOWER_SHARE", "0.7")
    _verdicts(b=3, lo=3)
    _verdicts(b=3, lo=3)
    out = capsys.readouterr().out
    assert out.count("mine: MINE_MAX_LOWER_SHARE=0.7 (default 0.6)") == 1


def test_defaults_and_rejected_values_announce_nothing(monkeypatch, capsys):
    _verdicts(b=3, lo=3)
    monkeypatch.setenv("MINE_MAX_LOWER_SHARE", "0.6")
    _verdicts(b=3, lo=3)
    monkeypatch.setenv("MINE_MAX_LOWER_SHARE", "1e-9")
    _verdicts(b=3, lo=3)
    assert capsys.readouterr().out == ""


def test_env_overrides_the_threshold(monkeypatch):
    bare, poss, mid, lower = _mined(_cap("Mayor") + "\n" + "the mayor\n" * 3)  # share 0.5
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower)[0] == ["Mayor"]
    monkeypatch.setenv("MINE_MAX_LOWER_SHARE", "0.4")
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower)[0] == []
    monkeypatch.setenv("MINE_MAX_LOWER_SHARE", "not-a-number")
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower)[0] == ["Mayor"], "bad value falls back to default"


def test_env_overrides_the_evidence_guard(monkeypatch):
    bare, poss, mid, lower = _mined(_cap("Heart") + "\nheart\nheart\nheart\nheart\nheart\nheart\n")
    monkeypatch.setenv("MINE_MIN_LOWER_EVIDENCE", "50")
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower)[0] == ["Heart"]


def test_review_queue_lane_is_gated_too():
    text = "I told the Boss to wait.\nBoss's men arrived.\nBoss's ship moved.\n" + "the boss said\n" * 10
    bare, poss, mid, lower = _mined(text)
    assert mine_glossary.admit(bare, poss, mid, 3, set(), set())[1], "ungated, the crossing lane queues it"
    dropped = []
    new, queue = mine_glossary.admit(bare, poss, mid, 3, set(), set(), lower=lower, dropped=dropped)
    assert queue == {} and dropped == ["Boss"]


def test_main_passes_lowercase_counts_through_and_reports_the_drop(tmp_path, monkeypatch, capsys):
    text = _cap("Charm") + "\n" + "a charm here\n" * 12 + _cap("Brownbeard")
    out = _run_main(tmp_path, text, monkeypatch)
    assert list(out["flagged"]) == ["Brownbeard"]
    assert "Charm" in capsys.readouterr().out, "the maintainer must be able to see what the gate removed"


# --- a wedged episode must not wedge the sweep ---------------------------------


def test_the_deadline_aborts_a_stuck_episode(monkeypatch):
    import time

    from dubtitlerr.glossary import mine_glossary

    with pytest.raises(TimeoutError):
        with mine_glossary._deadline(0.05, "mining stuck.mkv"):
            time.sleep(2)


def test_a_deadline_of_zero_disables_the_alarm():
    from dubtitlerr.glossary import mine_glossary

    with mine_glossary._deadline(0, "mining anything"):
        pass


def test_the_episode_budget_is_configurable(monkeypatch):
    from dubtitlerr.glossary import mine_glossary

    monkeypatch.delenv("MINE_EPISODE_TIMEOUT", raising=False)
    assert mine_glossary._episode_timeout() == 180.0
    monkeypatch.setenv("MINE_EPISODE_TIMEOUT", "5")
    assert mine_glossary._episode_timeout() == 5.0
    monkeypatch.setenv("MINE_EPISODE_TIMEOUT", "nonsense")
    assert mine_glossary._episode_timeout() == 180.0


# --- MINE reads only what a run is about ----------------------------------------------------
#
# Measured 2026-11-18: a one-season Frieren request mined 38 episodes to serve 28, ~37 s each.
# Two causes. A delivered episode has no .eng.dubtitles.* left (mux deletes it; sidecar mode
# renames it to .dub.en.*), so the "already mined" check read every delivered episode as new and
# re-read it on every run. And MINE walked the whole show, ignoring the request's scope.


def _show_tree(tmp_path, monkeypatch):
    show = tmp_path / "Some Show"
    for season, eps in (("Season 01", 3), ("Season 02", 2)):
        (show / season).mkdir(parents=True)
        for i in range(1, eps + 1):
            (show / season / f"Some Show - S{season[-2:]}E{i:02d}.mkv").write_text("")
    gloss = tmp_path / "gloss"
    gloss.mkdir()
    monkeypatch.setattr(mine_glossary, "GLOSS_DIR", str(gloss))
    read = []
    monkeypatch.setattr(mine_glossary, "eng_sub_text", lambda p: read.append(os.path.basename(p)) or "")
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])
    return show, read


def test_a_delivered_episode_is_not_mined_again(tmp_path, monkeypatch):
    # The skip holds for a show that HAS a glossary (issue #319 made the file-presence test
    # the gate: without a file the default path bootstraps instead, see the bootstrap block).
    show, read = _show_tree(tmp_path, monkeypatch)
    (tmp_path / "gloss" / "Some Show.json").write_text(json.dumps({"show": "Some Show", "names": ["Zoro"]}))
    artifact_store.put_json(str(show / "Season 02" / "Some Show - S02E01"), "done", {})  # delivered
    monkeypatch.delenv("GENERATE_ONLY_RE", raising=False)
    mine_glossary.main()
    assert "Some Show - S02E01.mkv" not in read
    assert len(read) == 4


def test_mining_honours_the_request_scope(tmp_path, monkeypatch):
    show, read = _show_tree(tmp_path, monkeypatch)
    monkeypatch.setenv("GENERATE_ONLY_RE", r"S01E0[12]")
    mine_glossary.main()
    assert sorted(read) == ["Some Show - S01E01.mkv", "Some Show - S01E02.mkv"]


def test_an_invalid_scope_pattern_mines_nothing(tmp_path, monkeypatch):
    # generate.py refuses an invalid GENERATE_ONLY_RE (exit 2); mining the whole show instead
    # would be the out-of-scope work this exists to prevent.
    show, read = _show_tree(tmp_path, monkeypatch)
    monkeypatch.setenv("GENERATE_ONLY_RE", "S01E(")
    mine_glossary.main()
    assert read == []


# --- bootstrap: a show that shipped with no glossary -----------------------------------
#
# DAN DA DAN (2026-11-19) was generated and delivered with `glossary_version: none`. Mining is
# the only stage that creates a glossary, and it skips any episode carrying a delivery stamp or
# a .eng.dubtitles.* sibling -- so once the show is delivered the mining window is closed for
# good. `--bootstrap` re-opens it, but ONLY for a show with no glossary file: it exists to
# create the first one, never to widen the normal mining window.
#
# Issue #319 (the t-280 gap: Death Note 37 eps, Vinland Saga 29 with no glossary file): that
# skip plus the "a sweep that admits nothing writes no file" rule kept a delivered show
# fileless forever, and --bootstrap is a manual rescue nobody ran. The DEFAULT path now
# bootstraps by itself when <show>.json does not exist -- same walk, same bound, same gates --
# and keeps the delivered-skip window unchanged once the file is there. No new switch.


def _bootstrap_tree(tmp_path, monkeypatch, episodes=3, delivered=True, glossary=None):
    """A show with `episodes` episodes, optionally all delivered (stamp + sidecar)."""
    show = tmp_path / "Some Show"
    show.mkdir()
    for i in range(1, episodes + 1):
        (show / f"Some Show - S01E{i:02d}.mkv").write_text("")
        if delivered:
            artifact_store.put_json(str(show / f"Some Show - S01E{i:02d}"), "done", {})
            (show / f"Some Show - S01E{i:02d}.eng.dubtitles.ass").write_text("")
    gloss = tmp_path / "gloss"
    gloss.mkdir()
    gpath = gloss / "Some Show.json"
    if glossary is not None:
        gpath.write_text(json.dumps(glossary))
    monkeypatch.setattr(mine_glossary, "GLOSS_DIR", str(gloss))
    monkeypatch.delenv("GENERATE_ONLY_RE", raising=False)
    monkeypatch.setattr(mine_glossary, "MIN_COUNT", 3)
    read = []
    text = "I saw Brownbeard come.\nI saw Brownbeard leave.\nI saw Brownbeard sing."
    monkeypatch.setattr(mine_glossary, "eng_sub_text", lambda p: read.append(os.path.basename(p)) or text)
    return show, gpath, read


def test_a_failed_glossary_write_leaves_no_truncated_file(tmp_path, monkeypatch):
    """F10: mine_glossary wrote with open(gpath,"w") + json.dump -- a failure mid-write
    truncated the curated glossary. The write must go through the atomic helper instead."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2, delivered=False)
    real_dump = json.dump

    def boom(obj, f, *a, **kw):
        if isinstance(obj, dict) and obj.get("show") == "Some Show":
            f.write('{"show": "Some Show", "names": [')
            raise ValueError("disk full")
        return real_dump(obj, f, *a, **kw)

    monkeypatch.setattr(mine_glossary.json, "dump", boom)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])
    with pytest.raises(ValueError):
        mine_glossary.main()
    assert not gpath.exists(), "a failed write must not leave a truncated glossary behind"


def test_bootstrap_refuses_when_the_show_already_has_a_glossary(tmp_path, monkeypatch, capsys):
    """Bootstrap creates the FIRST glossary. On a show that already has one it must refuse --
    that is the gate that keeps it from becoming a way to re-mine delivered episodes."""
    cfg = {"show": "Some Show", "names": ["Luffy"], "hard_fixes": {}}
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, glossary=cfg)
    before = gpath.read_text()
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show), "--bootstrap"])

    assert mine_glossary.main() == 2, "a refusal must be a nonzero exit, not a silent no-op"
    out = capsys.readouterr().out
    assert "bootstrap refused" in out and str(gpath) in out
    assert read == [], "nothing may be read: the glossary exists, so the normal window applies"
    assert gpath.read_text() == before, "the existing glossary is untouched"


def test_bootstrap_mines_delivered_episodes_when_no_glossary_exists(tmp_path, monkeypatch):
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show), "--bootstrap"])

    assert mine_glossary.main() == 0
    assert sorted(read) == ["Some Show - S01E01.mkv", "Some Show - S01E02.mkv"], "delivered episodes are mined"
    assert list(json.loads(gpath.read_text())["flagged"]) == ["Brownbeard"]


# --- issue #319: the DEFAULT path auto-bootstraps a fileless show ------------------------
#
# (a) no glossary file + delivered episodes -> the first file, without --bootstrap;
# (b) glossary file present -> the new-episodes-only window is kept;
# (c) nothing mineable -> no file, and the probe count says so;
# plus the invariance checks: same bound and order as the explicit path, same admission
# gates, and the show directory is never written.


def test_the_default_path_creates_a_first_glossary_for_a_delivered_show(tmp_path, monkeypatch, capsys):
    """(a) The t-280 gap: every episode delivered, no <Show>.json, so the delivered-skip walk
    admitted nothing and a sweep that admits nothing writes no file -- the show stayed
    fileless forever. With no file the default path must take the bootstrap walk."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2)  # both delivered
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])  # NO --bootstrap

    assert mine_glossary.main() == 0
    assert sorted(read) == ["Some Show - S01E01.mkv", "Some Show - S01E02.mkv"], (
        "delivered episodes are mined when the show has no glossary"
    )
    assert list(json.loads(gpath.read_text())["flagged"]) == ["Brownbeard"], "the first glossary file exists"
    out = capsys.readouterr().out
    assert "probed 2 / mineable 2" in out


def test_the_default_path_keeps_the_new_episodes_only_window_once_a_glossary_exists(tmp_path, monkeypatch):
    """(b) The auto-bootstrap is gated on the file being ABSENT. With a glossary present the
    ordinary window applies: delivered episodes stay skipped (the anti-re-mine loop), new
    episodes are still mined, and the default path never refuses -- that exit is for the
    explicit --bootstrap flag only."""
    cfg = {"show": "Some Show", "names": ["Zoro"], "hard_fixes": {}}
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=3, delivered=False, glossary=cfg)
    artifact_store.put_json(str(show / "Some Show - S01E01"), "done", {})  # E01 delivered,
    (show / "Some Show - S01E01.eng.dubtitles.ass").write_text("")  # E02/E03 are new
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])

    assert mine_glossary.main() == 0, "an existing glossary is not a refusal on the default path"
    assert sorted(read) == ["Some Show - S01E02.mkv", "Some Show - S01E03.mkv"], (
        "the delivered episode is skipped; only new episodes are mined"
    )
    doc = json.loads(gpath.read_text())
    assert doc["names"] == ["Zoro"] and list(doc["flagged"]) == ["Brownbeard"], "the curated name survives; the new one waits"


def test_a_zero_mineable_default_sweep_writes_nothing_and_logs_the_probe_count(tmp_path, monkeypatch, capsys):
    """(c) The DAN DA DAN shape: the newest releases carry no English subtitle track. The walk
    probes past them (the bound counts mineable episodes, not files), but if nothing is
    mineable it must write nothing AND say so -- "0 new ep(s), no new terms" reads like a
    completed no-op and let a dead run look done."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=4)
    monkeypatch.setattr(mine_glossary, "eng_sub_text", lambda p: read.append(os.path.basename(p)) or "")
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])

    assert mine_glossary.main() == 0
    assert sorted(read) == [f"Some Show - S01E{i:02d}.mkv" for i in (1, 2, 3, 4)], "every file is probed"
    assert not gpath.exists(), "a zero-mineable sweep writes nothing"
    out = capsys.readouterr().out
    assert "probed 4 / mineable 0" in out, "the probe count makes the empty window visible"


def test_the_auto_bootstrap_is_bounded_and_newest_first(tmp_path, monkeypatch):
    """Invariance: the default path takes the SAME bounded walk as --bootstrap -- newest
    first, DEFAULT_BOOTSTRAP_LIMIT mineable episodes -- so it cannot re-read a whole show."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=15)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])  # NO --bootstrap

    assert mine_glossary.main() == 0
    assert read[0] == "Some Show - S01E15.mkv", "newest first"
    assert sorted(read) == [f"Some Show - S01E{i:02d}.mkv" for i in range(4, 16)], "12 episodes, not 15"


def test_the_auto_bootstrap_applies_the_same_admission_gates(tmp_path, monkeypatch):
    """Invariance: bootstrap widens the window, never the gates -- below-floor evidence must
    not create a first glossary on the default path."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=1)
    monkeypatch.setattr(mine_glossary, "eng_sub_text", lambda p: "I saw Brownbeard once.")  # bare count 1 < 3
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])

    assert mine_glossary.main() == 0
    assert not gpath.exists(), "MINE_MIN_COUNT applies unchanged: no file from sub-floor evidence"


def test_the_auto_bootstrap_writes_only_the_glossary_file(tmp_path, monkeypatch):
    """Invariance, media guardrail: the bootstrap walk reads the show directory and writes
    only the glossary -- the episodes it mines are delivered, so a stray write would land in
    the library."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2)
    before = {p.name for p in show.iterdir()}
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])

    assert mine_glossary.main() == 0
    assert {p.name for p in show.iterdir()} == before, "the show directory is never written"
    assert gpath.exists() and gpath.parent == tmp_path / "gloss"


def test_bootstrap_is_bounded_to_the_most_recent_episodes(tmp_path, monkeypatch):
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=15)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show), "--bootstrap"])

    assert mine_glossary.main() == 0
    assert read[0] == "Some Show - S01E15.mkv", "newest first"
    assert sorted(read) == [f"Some Show - S01E{i:02d}.mkv" for i in range(4, 16)], "12 episodes, not 15"
    assert mine_glossary.DEFAULT_BOOTSTRAP_LIMIT == 12


def test_episodes_with_nothing_to_mine_do_not_consume_the_bound(tmp_path, monkeypatch):
    """DAN DA DAN, measured 2026-11-19: the newest 12 files (all of season 2) carry no English
    subtitle track, so a bound counted in FILES mined nothing while looking like a finished
    run. The bound counts episodes that actually yielded text."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=6)
    silent = {f"Some Show - S01E{i:02d}.mkv" for i in (6, 5, 4, 3)}
    text = "I saw Brownbeard come.\nI saw Brownbeard leave.\nI saw Brownbeard sing."

    def fake_text(path):
        name = os.path.basename(path)
        read.append(name)
        return "" if name in silent else text

    monkeypatch.setattr(mine_glossary, "eng_sub_text", fake_text)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show), "--bootstrap", "--bootstrap-limit", "2"])

    assert mine_glossary.main() == 0
    assert read == [f"Some Show - S01E{i:02d}.mkv" for i in (6, 5, 4, 3, 2, 1)], (
        "kept walking past the 4 silent episodes to mine 2 that had text"
    )


def test_the_bootstrap_bound_is_overridable(tmp_path, monkeypatch):
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=5)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show), "--bootstrap", "--bootstrap-limit", "2"])

    assert mine_glossary.main() == 0
    assert read == ["Some Show - S01E05.mkv", "Some Show - S01E04.mkv"]


def test_a_junk_bootstrap_bound_falls_back_to_the_default():
    # An unbounded bootstrap is the one failure the bound exists to prevent.
    assert mine_glossary._bootstrap_limit(None) == mine_glossary.DEFAULT_BOOTSTRAP_LIMIT
    assert mine_glossary._bootstrap_limit(0) == mine_glossary.DEFAULT_BOOTSTRAP_LIMIT
    assert mine_glossary._bootstrap_limit(-4) == mine_glossary.DEFAULT_BOOTSTRAP_LIMIT
    assert mine_glossary._bootstrap_limit("nonsense") == mine_glossary.DEFAULT_BOOTSTRAP_LIMIT
    assert mine_glossary._bootstrap_limit(3) == 3


def test_bootstrap_never_writes_into_the_show_directory(tmp_path, monkeypatch):
    """Bootstrap reads the media tree and writes only the glossary file. Guardrail, not a
    nicety: the episodes it mines are delivered, so a stray write lands in the library."""
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2)
    before = {p.name for p in show.iterdir()}
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show), "--bootstrap"])

    assert mine_glossary.main() == 0
    assert {p.name for p in show.iterdir()} == before
    assert gpath.exists() and gpath.parent == tmp_path / "gloss"


# --- issue #166: the initial_prompt name budget -------------------------------------


def test_prompt_fits_the_full_name_list_not_the_old_top_30_cut():
    """A 40-name glossary whose 31st+ names are the minor cast: the old builder cut the
    list at 30, dropping late-alphabet characters entirely (Voll on Frieren reached
    whisper as 'full'). The budget-fitted builder keeps every name that fits."""
    names = [
        "Frieren",
        "Fern",
        "Stark",
        "Himmel",
        "Heiter",
        "Eisen",
        "Flamme",
        "Serie",
        "Sein",
        "Kraft",
        "Aura",
        "Lügner",
        "Linie",
        "Draht",
        "Granat",
        "Qual",
        "Zoltraak",
        "Äußerst",
        "Übel",
        "Land",
        "Wirbel",
        "Ehre",
        "Denken",
        "Richter",
        "Laufen",
        "Lawine",
        "Kanne",
        "Sense",
        "Edel",
        "Ewig",
        "Voll",
        "Vorig",
        "Wirt",
        "Solltrag",
        "Spiegel",
        "Tomb",
    ]
    p = mine_glossary.build_machine_prompt("Frieren Beyond Journeys End (2023) [tvdbid-424536]", names)
    assert "Voll" in p, p
    assert "Tomb" in p, p
    assert len(p) <= mine_glossary.MAX_PROMPT_CHARS
    listed = mine_glossary.prompt_terms(p)
    assert listed == names  # order preserved, nothing mangled


def test_prompt_never_splits_a_name_to_fit_the_budget():
    names = [f"Superlongcharactername{i:02d}" for i in range(40)]
    p = mine_glossary.build_machine_prompt("Show (2001) [tvdbid-1]", names)
    assert len(p) <= mine_glossary.MAX_PROMPT_CHARS
    listed = mine_glossary.prompt_terms(p)
    assert listed, "at least one name must fit"
    assert all(n in names for n in listed), listed
    assert len(listed) < len(names)  # the long ones cannot all fit, and that is fine


def test_rebuild_upgrades_an_old_machine_prompt_in_place():
    cfg = {
        "initial_prompt": (
            "This is Frieren: Beyond Journeys End, a Japanese anime (English dub). Spell names correctly: Frieren, Fern."
        ),
        "names": ["Frieren", "Fern", "Stark", "Voll"],
    }
    assert mine_glossary.rebuild_machine_prompt(cfg, "Frieren Beyond Journeys End (2023) [tvdbid-424536]") is True
    assert "Voll" in cfg["initial_prompt"] and "Stark" in cfg["initial_prompt"]
    assert cfg["prompt_rev"] == mine_glossary.PROMPT_REV
    # idempotent: a second pass changes nothing
    assert mine_glossary.rebuild_machine_prompt(cfg, "Frieren Beyond Journeys End (2023) [tvdbid-424536]") is False


def test_rebuild_preserves_a_curated_prompt():
    curated = "Hand-written: prefer the Netflix spellings for every character name."
    cfg = {"initial_prompt": curated, "names": ["A", "B"]}
    assert mine_glossary.rebuild_machine_prompt(cfg, "Show (2001) [tvdbid-1]") is False
    assert cfg["initial_prompt"] == curated


def test_rebuild_keeps_the_existing_orders_core_cast_first():
    cfg = {
        "initial_prompt": "This is X, a Japanese anime (English dub). Spell names correctly: Zed, Alpha.",
        "names": ["Alpha", "Beta", "Zed"],
    }
    mine_glossary.rebuild_machine_prompt(cfg, "X (2001) [tvdbid-1]")
    listed = mine_glossary.prompt_terms(cfg["initial_prompt"])
    assert listed[:3] == ["Zed", "Alpha", "Beta"], listed


def test_main_ends_the_run_when_ffprobe_is_missing_instead_of_reporting_nothing(monkeypatch, tmp_path, capsys):
    """A missing ffprobe is a host problem, not an empty show. Measured 2026-12-20: two shows
    reported "probed 12 / mineable 0 -- NOTHING MINEABLE" and stayed without a glossary."""
    show, gpath, _ = _bootstrap_tree(tmp_path, monkeypatch, episodes=2, delivered=False)

    def no_probe(path):
        raise mine_glossary.MissingTool("ffprobe")

    monkeypatch.setattr(mine_glossary, "eng_sub_text", no_probe)
    assert mine_glossary.main([str(show)]) == 3
    out = capsys.readouterr().out
    assert "ffprobe" in out
    assert "nothing was read or written" in out
    assert not gpath.exists(), "a missing tool must not write a glossary"


def test_eng_sub_text_raises_missing_tool_when_the_binary_vanishes(monkeypatch):
    def no_binary(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "ffprobe")

    monkeypatch.setattr(mine_glossary.subprocess, "run", no_binary)
    with pytest.raises(mine_glossary.MissingTool):
        mine_glossary.eng_sub_text("/media/Some Show/Some Show - S01E01.mkv")


def test_an_empty_starter_glossary_does_not_end_the_bootstrap(tmp_path, monkeypatch):
    """approval.ensure gives a show without subtitles an empty file. It holds nothing to protect, so a later
    release that does carry subtitles is still mined from the delivered episodes, until a person approves it."""
    cfg = {"show": "Some Show", "initial_prompt": "", "names": [], "phrases": [], "hard_fixes": {}}
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2, glossary=cfg)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])
    assert mine_glossary.main() == 0
    assert len(read) == 2 and list(json.loads(gpath.read_text())["flagged"]) == ["Brownbeard"]


WIKI_PROPOSAL = {"reason": "awaiting-approval", "canonical": "Korrin", "source": "wiki"}


@pytest.mark.parametrize(
    ("flagged", "mined"),
    [
        ({"Korrin": WIKI_PROPOSAL}, True),
        ({"Korrin": {**WIKI_PROPOSAL, "source": "transcript"}}, True),
        ({"Korrin": {"reason": "awaiting-approval", "canonical": "Korrin"}}, False),  # the miner's own: it has been here
        ({"Korrin": WIKI_PROPOSAL, "Vessa": "low-confidence"}, False),
    ],
)
def test_only_automatic_proposals_from_elsewhere_keep_the_bootstrap(tmp_path, monkeypatch, flagged, mined):
    cfg = {"show": "Some Show", "initial_prompt": "", "names": [], "phrases": [], "hard_fixes": {}, "flagged": flagged}
    show, gpath, read = _bootstrap_tree(tmp_path, monkeypatch, episodes=2, glossary=cfg)
    monkeypatch.setattr(sys, "argv", ["mine_glossary.py", str(show)])
    assert mine_glossary.main() == 0
    assert bool(read) is mined
    assert ("Brownbeard" in json.loads(gpath.read_text())["flagged"]) is mined
    assert set(flagged) <= set(json.loads(gpath.read_text())["flagged"])  # nothing that waited is lost
