from __future__ import annotations

from dubtitlerr.pipeline import presentation


def _songs(monkeypatch, indexes):
    monkeypatch.setattr(presentation.song_spans, "indexes", lambda cues: set(indexes))


def test_song_span_cards_are_marked_and_italicised(monkeypatch):
    _songs(monkeypatch, {0})
    cards = [
        {"start": 1369.2, "end": 1374.7, "text": "Mayoi nagara ite mo dokka."},
        {"start": 1380.0, "end": 1385.0, "text": "We have to go now."},
    ]
    report: dict = {}

    presentation.apply_song_style(cards, report)

    assert cards[0]["text"] == "{\\i1}♪ Mayoi nagara ite mo dokka. ♪{\\i0}"
    assert cards[1]["text"] == "We have to go now."
    assert report["song_styled"] == 1


def test_song_style_leaves_an_already_marked_lyric_alone(monkeypatch):
    _songs(monkeypatch, {0})
    cards = [{"start": 1369.2, "end": 1374.7, "text": "♪ already marked ♪"}]
    report: dict = {}

    presentation.apply_song_style(cards, report)

    assert cards[0]["text"] == "♪ already marked ♪"
    assert report["song_styled"] == 0


def test_song_style_skips_verbatim_cards(monkeypatch):
    _songs(monkeypatch, {0})
    cards = [{"start": 1369.2, "end": 1374.7, "text": "Mayoi nagara ite mo dokka.", "verbatim": True}]
    report: dict = {}

    presentation.apply_song_style(cards, report)

    assert cards[0]["text"] == "Mayoi nagara ite mo dokka."
    assert report["song_styled"] == 0
