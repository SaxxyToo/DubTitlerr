"""Speaker changes from the file's own subtitles (#630). All lines here are made up."""

import dataclasses
import types

import pytest
import repair_ref_stub

from dubtitlerr.core import artifact_store, reftracks
from dubtitlerr.core.reftracks import Event
from dubtitlerr.pipeline import presentation, reflow, repair_reference, speaker_cues, translation_names


def words(*lines):
    """(start, "text") lines as words of 0.3 s each."""
    return [
        {"text": t, "start": round(s + 0.3 * k, 2), "end": round(s + 0.3 * k + 0.25, 2), "probability": 0.9, "seg": 0}
        for s, line in lines
        for k, t in enumerate(line.split())
    ]


def track(*events, dub=False):
    return types.SimpleNamespace(events=tuple(events), dub_like=dub)


NAMED = [
    Event(0, 1, "Who goes there?", "Mira"),
    Event(1, 2, "Only me.", "Tobin"),
    Event(2, 3, "Come inside.", "Mira"),
    Event(3, 4, "Shut the door.", "Oskar"),
]


def said(ws, idx):
    return [ws[i]["text"] for i in sorted(idx)]


def test_translation_names_mark_the_sentence_where_the_speaker_changes():
    ws = words((0.0, "Who is it?"), (1.05, "It's me."), (2.0, "Get in."), (3.0, "Close that door."))
    assert said(ws, speaker_cues.find(ws, [track(*NAMED)])) == ["It's", "Get", "Close"]


def test_same_speaker_is_no_change():
    ws = words((0.0, "Who is it?"), (0.95, "Speak up."), (2.0, "Get in."))
    evs = [Event(0, 1.9, "Who? Speak!", "Mira"), Event(1.95, 3, "In.", "Mira"), Event(9, 10, "a", "B"), Event(11, 12, "c", "D")]
    assert speaker_cues.find(ws, [track(*evs)]) == set()


@pytest.mark.parametrize("names", [("Mira", "Mira", "Tobin", "Tobin"), ("Sign", "OP", "Text", "Default"), ("", "", "", "Mira")])
def test_a_name_field_that_does_not_tell_who_speaks_is_ignored(names):
    evs = [Event(e.start, e.end, e.text, n) for e, n in zip(NAMED, names, strict=True)]
    assert all(p.speaker is None for p in speaker_cues.parts(evs))


def test_dashes_in_captions_mark_the_exact_word():
    ws = words((0.0, "Are you ready yes let us go"))
    evs = [Event(0, 2.5, "- Are you ready?\n- Yes, let us go!")]
    assert said(ws, speaker_cues.find(ws, [track(*evs, dub=True)])) == ["yes"]


def test_a_dash_on_the_second_line_only_still_means_two_people():
    assert len({p.speaker for p in speaker_cues.parts([Event(0, 2, "Are you ready?\n- Yes.")])}) == 2


def test_one_dashed_line_alone_says_nothing():
    assert speaker_cues.parts([Event(0, 2, "- Are you ready?")])[0].speaker is None


def test_labels_name_the_speaker_and_sounds_do_not():
    got = speaker_cues.parts([Event(0, 1, "MIRA: Hello."), Event(1, 2, "[Tobin] Hi."), Event(2, 3, "[sighs] Fine.")])
    assert [(p.speaker, p.text) for p in got] == [("mira", "Hello."), ("tobin", "Hi."), (None, "Fine.")]


def test_a_misheard_word_at_the_change_still_marks_it():
    ws = words((0.0, "Are you ready yeah let us go"))
    evs = [Event(0, 2.5, "- Are you ready?\n- Yes, let us go!")]
    assert said(ws, speaker_cues.find(ws, [track(*evs, dub=True)])) == ["yeah"]


def test_captions_and_translation_add_up():
    """The captions tell about their own line only; the translation knows the change after it."""
    ws = words((0.0, "Who is it?"), (1.05, "It's me."), (2.0, "Get in."))
    dub = track(Event(0, 2, "- Who is it?\n- It's me."), Event(2, 3, "Get in."), dub=True)
    assert said(ws, speaker_cues.find(ws, [track(*NAMED), dub])) == ["It's", "Get"]


def test_one_caption_line_of_one_person_overrules_the_translation():
    ws = words((0.0, "Who is it?"), (1.05, "It's me."), (2.0, "Get in."), (3.0, "Yes."))
    dub = track(Event(0, 2, "Who is it? It's me."), Event(2, 4, "- Get in.\n- Yes."), dub=True)
    assert said(ws, speaker_cues.find(ws, [track(*NAMED), dub])) == ["Get", "Yes."]


def test_words_without_times_or_no_tracks_mark_nothing():
    assert speaker_cues.find([{"text": "a", "start": None, "end": None}], [track(*NAMED)]) == set()
    assert speaker_cues.find(words((0, "a b.")), []) == set()
    assert speaker_cues.for_episode(None, words((0, "a b."))) == []


def test_marks_survive_a_word_moving_a_little():
    ws = words((0.0, "Ready? Yes."))
    found = speaker_cues.cues(ws, {1})
    moved = [ws[0], {**ws[1], "start": ws[1]["start"] + 0.2}]
    assert [w.get("turn") for w in speaker_cues.mark(moved, found)] == [None, True]
    assert "turn" not in moved[1]
    assert speaker_cues.mark(moved, [{"start": 9.0, "text": "Yes."}]) == moved


def test_both_people_end_up_in_one_card_with_a_dash_each(tmp_path, monkeypatch):
    monkeypatch.setenv("ARTIFACT_STORE", str(tmp_path / "a.db"))
    seen = {}

    def tracks(video, cards, include_captions):
        seen["captions"] = include_captions
        return [track(Event(0, 1.5, "- Ready?\n- Yes."), dub=True)]

    monkeypatch.setattr(repair_reference, "reference_tracks", tracks)
    ws = words((0.0, "Ready? Yes."))
    found = speaker_cues.for_episode("ep.mkv", ws)
    assert seen["captions"] is True
    artifact_store.put_json("ep", speaker_cues.KIND, found)
    run = speaker_cues.mark(ws, artifact_store.get_json("ep", speaker_cues.KIND))
    assert presentation.detect_turn("Ready? Yes.", run) == "- Ready?\n- Yes."
    cards = reflow.reflow(run, [{"start": 0.0, "end": 0.6, "text": "Ready? Yes."}])
    assert " ".join(c["text"].replace("\n", " ") for c in cards).split() == ["Ready?", "Yes."]


def test_shifting_a_track_keeps_who_speaks():
    t = repair_ref_stub.track([(0.0, 1.0, "Who goes there?")], role="translation", title="", index=0)
    t = dataclasses.replace(t, events=(NAMED[0],))
    assert reftracks.shift_track(t, 2.0).events[0].speaker == "Mira"


def test_names_are_taken_from_dub_captions_but_not_from_signs():
    ev = (Event(0, 1, "Where is Zorvane now?"),)
    for role, want in ((reftracks.ROLE_DUB, 1), (reftracks.ROLE_TRANSLATION, 1), (reftracks.ROLE_SIGNS, 0)):
        cards = [{"start": 0, "end": 1, "text": "Where is Zorvayne now?"}]
        assert translation_names.apply(cards, [types.SimpleNamespace(role=role, events=ev)], (), {"where", "is", "now"}) == want


def test_each_dash_starts_its_own_line_next_to_an_ellipsis():
    """The ellipsis clean-up rewrote the card as one line and left the second dash in the middle of it."""
    ws = words((0.0, "I thought... No."))
    ws[2]["turn"] = True
    card = [{"start": 0.0, "end": 1.4, "text": "I thought... No."}]
    out, _ = presentation.restructure(card, ws)
    assert [c["text"] for c in out] == ["- I thought\u2026\n- No."]
    again, _ = presentation.restructure(out, ws)
    assert [c["text"] for c in again] == ["- I thought\u2026\n- No."]


@pytest.mark.parametrize("line", ["-Again. Thank you!", "—Again. —Thank you!", "Again. -Thank you!"])
def test_a_line_that_already_has_a_dash_gets_no_second_one(line):
    ws = words((0.0, line))
    ws[1]["turn"] = True
    assert presentation.detect_turn(line, ws) == "- Again.\n- Thank you!"


def test_a_card_of_one_person_keeps_its_own_long_dash():
    """Somebody cuts in or carries on: that dash is no speaker mark."""
    line = "—but I never said that."
    out, _ = presentation.restructure([{"start": 0.0, "end": 1.6, "text": line}], words((0.0, line)))
    assert [c["text"] for c in out] == [line]


def voice(*turns):
    return [{"start": a, "end": b, "voice": v} for a, b, v in turns]


SPOKEN = words((0.0, "Who is it?"), (1.05, "It's me."), (2.0, "Get in."))


def test_voices_tell_where_no_subtitle_does():
    heard = voice((0.0, 0.9, 1), (1.0, 1.7, 4), (1.9, 2.6, 4))
    assert said(SPOKEN, speaker_cues.find(SPOKEN, [], heard)) == ["It's"]


def test_a_sentence_with_two_voices_in_it_tells_nothing():
    heard = voice((0.0, 0.5, 1), (0.5, 0.9, 2), (1.0, 1.7, 4))
    assert speaker_cues.find(SPOKEN[:5], [], heard) == set()


def test_a_subtitle_that_names_one_speaker_overrules_the_voices():
    evs = [Event(0, 1.9, "Who? Me.", "Mira"), Event(9, 10, "a", "Tobin"), Event(11, 12, "b", "Oskar")]
    heard = voice((0.0, 0.9, 1), (1.0, 1.7, 2), (1.9, 2.6, 3))
    assert said(SPOKEN, speaker_cues.find(SPOKEN, [track(*evs)], heard)) == ["Get"]
