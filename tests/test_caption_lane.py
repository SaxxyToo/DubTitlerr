"""The caption lane (#360): dub-caption words, timed from the transcript.

Synthetic text only: every caption line and transcript word here is invented.
"""

from __future__ import annotations

from dubtitlerr.core import reftracks
from dubtitlerr.pipeline import caption_lane as cl
from dubtitlerr.pipeline import presentation, reflow


def ev(start, end, text):
    return reftracks.Event(start, end, text)


def asr(*items, seg=0):
    """Transcript words: (text, start, end)."""
    return [{"text": " " + t, "start": a, "end": b, "prob": 0.9, "seg": seg} for t, a, b in items]


def track(events, overlap=0.8, role=reftracks.ROLE_DUB, provenance=reftracks.PROVENANCE_NATIVE, index=3):
    return reftracks.Track(index, "subrip", "eng", "Dub", provenance, role, True, overlap, tuple(events))


# --- cleaning ------------------------------------------------------------------------


def test_clean_line_drops_sound_tags_labels_and_markup():
    assert cl.clean_line("[door creaks] We leave now.") == ("We leave now.", False)
    assert cl.clean_line("{\\i1}Quiet.{\\i0}") == ("Quiet.", False)
    assert cl.clean_line("CAPTAIN: Hold the line.") == ("Hold the line.", True)
    assert cl.clean_line("- Over here!") == ("Over here!", True)
    assert cl.clean_line("(GRUNTS)") == ("", False)
    assert cl.clean_line("[thunder rumbling]") == ("", False)


def test_speaker_labels_are_kept_as_the_captions_write_them():
    """#411: the owner keeps every label the captions show; clean_line still returns the speech alone."""
    assert cl.label_of("CAPTAIN: Hold the line.") == "CAPTAIN:"
    assert cl.label_of("- DR. ODA: Again.") == "DR. ODA:"
    assert cl.label_of("{\\i1}MAN 2: Run!{\\i0}") == "MAN 2:"
    assert cl.label_of("Hold the line.") == ""
    assert cl.label_of("- Over here!") == ""
    us = cl.units([ev(0.0, 3.0, "CAPTAIN: Hold the line.\nSOLDIER: Yes, sir!"), ev(4.0, 5.0, "Move.")])
    assert [(u.label, u.text, u.turn) for u in us] == [
        ("CAPTAIN:", "Hold the line.", False),
        ("SOLDIER:", "Yes, sir!", True),
        ("", "Move.", False),
    ]


def test_a_label_takes_its_first_words_start_at_zero_width_and_is_not_counted():
    us = cl.units([ev(0.0, 3.0, "- Who's there?\n- GUARD: Only me.")])
    words, timed = cl.timed_words(us, asr(("who's", 0.1, 0.4), ("there", 0.4, 0.8), ("only", 1.5, 1.8), ("me", 1.8, 2.0)))
    assert [w["text"] for w in words] == [" Who's", " there?", " GUARD:", " Only", " me."]
    label = words[2]
    assert label["label"] and (label["start"], label["end"]) == (1.5, 1.5)
    assert [bool(w.get("turn")) for w in words] == [False, False, True, False, False]  # the turn moves to the label
    assert timed == 4 and cl.spoken(words) == 4


def test_a_label_is_never_aligned_to_a_spoken_name():
    us = cl.units([ev(0.0, 2.0, "BOB: Bob, wait.")])
    words, timed = cl.timed_words(us, asr(("bob", 0.3, 0.6), ("wait", 0.6, 0.9)))
    assert [(w["text"], w["start"]) for w in words] == [(" BOB:", 0.3), (" Bob,", 0.3), (" wait.", 0.6)]
    assert timed == 2


def test_mixed_case_parentheses_are_speech_not_a_sound_tag():
    assert cl.clean_line("(Not again.)")[0] == "(Not again.)"


def test_units_split_a_cue_at_its_second_speaker_only():
    us = cl.units([ev(1.0, 3.0, "- Ready?\n- Always."), ev(4.0, 5.0, "Then go.")])
    assert [(u.text, u.turn) for u in us] == [("Ready?", False), ("Always.", True), ("Then go.", False)]
    assert (us[1].start, us[1].end) == (1.0, 3.0)


def test_units_drop_song_cues_and_sound_only_lines_and_apply_the_offset():
    us = cl.units([ev(0.0, 2.0, "♪ la la la ♪"), ev(2.0, 3.0, "[wind howling]"), ev(3.0, 4.0, "Hello.")], offset=1.5)
    assert [(u.start, u.text) for u in us] == [(4.5, "Hello.")]


def test_a_two_line_cue_from_one_speaker_stays_one_unit():
    us = cl.units([ev(0.0, 3.0, "I told you\nnot to come.")])
    assert [(u.text, u.turn) for u in us] == [("I told you not to come.", False)]


# --- timing ----------------------------------------------------------------------------


def test_caption_words_take_the_transcript_times_they_line_up_with():
    us = cl.units([ev(0.0, 2.0, "Wait for me.")])
    words, timed = cl.timed_words(us, asr(("wait", 0.2, 0.5), ("for", 0.5, 0.7), ("me", 0.7, 1.1)))
    assert timed == 3
    assert [w["text"] for w in words] == [" Wait", " for", " me."]
    assert [(w["start"], w["end"]) for w in words] == [(0.2, 0.5), (0.5, 0.7), (0.7, 1.1)]
    assert all(w["seg"] == 0 for w in words)


def test_a_word_the_transcript_missed_is_placed_between_its_timed_neighbours():
    us = cl.units([ev(0.0, 3.0, "We really must go.")])
    words, timed = cl.timed_words(us, asr(("we", 0.2, 0.4), ("must", 1.0, 1.3), ("go", 1.3, 1.6)))
    assert timed == 3
    really = words[1]
    assert 0.4 <= really["start"] < really["end"] <= 1.0


def test_untimed_words_never_run_the_timeline_backwards():
    us = cl.units([ev(5.0, 6.0, "First."), ev(1.0, 2.0, "Second line here.")])
    words, _ = cl.timed_words(us, asr(("first", 5.1, 5.5)))
    starts = [w["start"] for w in words]
    assert starts == sorted(starts)


def test_only_the_first_word_after_a_speaker_change_carries_the_turn_flag():
    us = cl.units([ev(0.0, 3.0, "- Who's there?\n- Only me.")])
    words, _ = cl.timed_words(us, asr(("who's", 0.1, 0.4), ("there", 0.4, 0.8), ("only", 1.5, 1.8), ("me", 1.8, 2.0)))
    assert [bool(w.get("turn")) for w in words] == [False, False, True, False]
    assert [w["seg"] for w in words] == [0, 0, 1, 1]


def test_segments_span_their_own_words():
    us = cl.units([ev(0.0, 3.0, "- One.\n- Two.")])
    words, _ = cl.timed_words(us, asr(("one", 0.2, 0.6), ("two", 1.2, 1.5)))
    segs = cl.segments_for(words, len(us))
    assert [(s["start"], s["end"]) for s in segs] == [(0.2, 0.6), (1.2, 1.5)]


# --- track choice and fallbacks -----------------------------------------------------------


def test_choose_needs_a_measured_dub_track():
    good = track([], overlap=0.7, index=4)
    better = track([], overlap=0.9, index=5)
    titled_only = track([], overlap=None, index=6)
    translation = track([], overlap=0.9, role=reftracks.ROLE_TRANSLATION, index=7)
    ours = track([], overlap=0.95, provenance=reftracks.PROVENANCE_OURS, index=8)
    low = track([], overlap=reftracks.OVERLAP_MIN - 0.01, index=9)
    assert cl.choose([good, better, titled_only, translation, ours, low]).index == 5
    assert cl.choose([titled_only, translation, ours, low]) is None


def _episode(n=60, missing_every=0):
    """n one-word caption cues, and a transcript that has all of them (or misses some)."""
    events, words = [], []
    for i in range(n):
        t = float(i)
        events.append(ev(t, t + 0.8, f"Word{i}."))
        if not (missing_every and i % missing_every == 0):
            words.append({"text": f" word{i}", "start": t + 0.1, "end": t + 0.5, "prob": 0.9, "seg": i})
    return events, words


def test_build_falls_back_on_a_stub_track():
    events, words = _episode(n=20)
    lane, why = cl.build(track(events), words)
    assert lane is None and "too few caption words" in why


def test_build_falls_back_when_too_few_words_line_up():
    events, words = _episode(n=150, missing_every=4)  # 75% aligned, under MIN_TIMED_SHARE
    lane, why = cl.build(track(events), words)
    assert lane is None and "line up" in why


def test_build_returns_the_lane_and_its_provenance():
    events, words = _episode(n=150)
    lane, why = cl.build(track(events, index=4), words)
    assert why == "ok"
    assert lane.info["track_index"] == 4 and lane.info["timed_share"] == 1.0
    assert len(lane.words) == 150 and len(lane.segments) == 150


def test_prepare_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("ffprobe exploded")

    monkeypatch.setattr(reftracks, "classify", boom)
    assert cl.prepare("/x/ep.mkv", [])[0] is None
    assert cl.prepare(None, [])[0] is None


# --- the turn flag downstream ----------------------------------------------------------------


def _w(text, a, b, seg=0, turn=False):
    d = {"text": " " + text, "start": a, "end": b, "prob": 0.9, "seg": seg}
    if turn:
        d["turn"] = True
    return d


def test_reflow_starts_a_new_span_at_a_caption_turn_and_nowhere_else():
    plain = [_w("Go", 0.0, 0.2), _w("now.", 0.2, 0.4), _w("Fine.", 0.45, 0.7)]
    assert len(reflow.split_spans(plain)) == 1
    flagged = [_w("Go", 0.0, 0.2), _w("now.", 0.2, 0.4), _w("Fine.", 0.45, 0.7, seg=1, turn=True)]
    assert [len(s) for s in reflow.split_spans(flagged)] == [2, 1]


def test_turn_merge_ok_allows_one_dashable_change_only():
    a, b = [_w("Go", 0.0, 0.2)], [_w("Fine.", 0.5, 0.7, turn=True)]
    assert reflow.turn_merge_ok(a, b)
    assert reflow.turn_merge_ok([_w("Go", 0.0, 0.2)], [_w("on.", 0.3, 0.5)])  # no flag anywhere
    long_side = [_w("x" * 41, 0.0, 0.2)]
    assert not reflow.turn_merge_ok(long_side, b)
    two_turns = [_w("Go", 0.0, 0.2), _w("Now?", 0.3, 0.5, turn=True)]
    assert not reflow.turn_merge_ok(two_turns, b)


def test_presentation_dashes_a_caption_turn_without_audio_evidence():
    # No pause, same segment, no terminal mark on the left: the unflagged rule refuses all
    # three, but the captions said a second speaker starts at "Fine".
    run = [_w("Go", 0.0, 0.2), _w("on", 0.2, 0.4), _w("Fine.", 0.4, 0.6, turn=True)]
    got = presentation.detect_turn("Go on Fine.", run, 1.0)
    assert got is not None and got[0] == "- Go on\n- Fine."
    plain = [dict(w, turn=False) for w in run]
    assert presentation.detect_turn("Go on Fine.", plain, 1.0) is None


def test_the_presentation_repass_retimes_a_lane_episode_from_the_lane_words(tmp_path, monkeypatch):
    from dubtitlerr.core import artifact_store, common

    stem = str(tmp_path / "ep")
    monkeypatch.setattr(common, "read_words", lambda s: {"words": [_w("Hullo", 0.0, 0.4)], "segments": []})
    assert [w["text"] for w in presentation._load_words(stem)["words"]] == [" Hullo"]
    artifact_store.put_json(stem, cl.WORDS_KIND, {"words": [_w("Hello", 0.0, 0.4)], "segments": []})
    assert [w["text"] for w in presentation._load_words(stem)["words"]] == [" Hello"]
