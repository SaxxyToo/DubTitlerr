"""#339: near-miss names respelled from the translation track (deterministic, no model)."""

from dubtitlerr.core import reftracks
from dubtitlerr.pipeline import translation_names as tn

ORDINARY = {"the", "she", "said", "near", "light", "is", "here", "and", "met", "at", "station", "was", "with"}


def _track(*events, role=reftracks.ROLE_TRANSLATION):
    return reftracks.Track(
        index=3,
        codec="ass",
        lang="eng",
        title="English",
        provenance=reftracks.PROVENANCE_NATIVE,
        role=role,
        role_confirmed=True,
        role_overlap=0.3,
        events=tuple(reftracks.Event(s, e, t) for s, e, t in events),
    )


def _cards(*rows):
    return [{"start": s, "end": e, "text": t} for s, e, t in rows]


def test_a_near_miss_takes_the_translations_spelling():
    cards = _cards((10.0, 12.0, "Amani's here."))
    n = tn.apply(cards, [_track((11.0, 13.0, "I met Amane at the station."))], [], ORDINARY)
    assert n == 1 and cards[0]["text"] == "Amane's here."


def test_dictionary_words_and_far_away_names_never_change():
    cards = _cards((10.0, 12.0, "She is near the light."), (40.0, 42.0, "Amani said."))
    tr = _track((11.0, 13.0, "And then Near met Light at the station."))
    assert tn.apply(cards, [tr], [], ORDINARY) == 0
    assert cards[0]["text"] == "She is near the light." and cards[1]["text"] == "Amani said."


def test_a_long_vowel_spelling_keeps_the_dubs_romanisation():
    cards = _cards((10.0, 12.0, "Ryuzaki was here."))
    assert tn.apply(cards, [_track((10.0, 12.0, "And Ryuuzaki was with him."))], [], ORDINARY) == 0
    assert cards[0]["text"] == "Ryuzaki was here."


def test_a_glossary_name_is_left_alone():
    cards = _cards((10.0, 12.0, "Matsuda was here."))
    assert tn.apply(cards, [_track((10.0, 12.0, "And Matsui was with him."))], ["Matsuda"], ORDINARY) == 0


def test_a_lowercase_name_gets_its_capital():
    cards = _cards((10.0, 12.0, "kira was here."))
    assert tn.apply(cards, [_track((10.0, 12.0, "They call him Kira now."))], [], ORDINARY) == 1
    assert cards[0]["text"] == "Kira was here."


def test_any_dialogue_track_is_read_but_signs_are_not():
    """The owner's rule (2026-12-23): names may come from any subtitle, dub captions included."""
    for role, changed in ((reftracks.ROLE_DUB, 1), (reftracks.ROLE_SIGNS, 0)):
        cards = _cards((10.0, 12.0, "Amani's here."))
        assert tn.apply(cards, [_track((11.0, 13.0, "I met Amane."), role=role)], [], ORDINARY) == changed


def test_between_two_equally_close_names_the_nearest_line_wins():
    """The choice came from a set, so it changed from run to run (#511)."""
    far, near = (4.0, 5.0, "Then came Amano again."), (11.0, 13.0, "I met Amane at the station.")
    for events in ((far, near), (near, far)):
        cards = _cards((10.0, 12.0, "Amani's here."))
        assert tn.apply(cards, [_track(*events)], [], ORDINARY) == 1
        assert cards[0]["text"] == "Amane's here."


def test_the_choice_follows_the_order_given():
    assert tn.snap_text("Amani left.", ["Amano", "Amane"], ORDINARY, set())[0] == "Amano left."
    assert tn.snap_text("Amani left.", ["Amane", "Amano"], ORDINARY, set())[0] == "Amane left."


def test_a_contraction_is_never_taken_for_a_name():
    """Shipped in 0.8.0 and 0.9.0: "I'm" is in no word list, so it took the spelling of a nearby "I'd"."""
    tr = _track((10.0, 12.0, "Well, I'd say so."), (13.0, 14.0, "And I'll be there, but we've time."))
    cards = _cards((10.0, 12.0, "Damn, I'm popular."), (12.0, 13.0, "We'll see. It’ll do."), (13.0, 14.0, "I'd love to."))
    before = [c["text"] for c in cards]
    assert tn.apply(cards, [tr], [], ORDINARY) == 0
    assert [c["text"] for c in cards] == before


def test_a_name_with_an_apostrophe_inside_is_still_a_name():
    cards = _cards((10.0, 12.0, "Zen'im was here."))
    assert tn.apply(cards, [_track((10.0, 12.0, "And Zen'in was with him."))], [], ORDINARY) == 1
    assert cards[0]["text"] == "Zen'in was here."


def test_a_cut_off_name_and_a_plural_change_nothing():
    cards = _cards((10.0, 12.0, "Edward was here."), (20.0, 22.0, "Changs and Harris."))
    tr = _track((10.0, 12.0, "Wait, Edwa--"), (20.0, 22.0, "The Chang and Harri--"))
    assert tn.apply(cards, [tr], [], ORDINARY) == 0
    assert cards[0]["text"] == "Edward was here."
