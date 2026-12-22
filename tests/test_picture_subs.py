"""core/picture_subs.py: picture-based (PGS) subtitles read as text (#454)."""

import json
import struct
from types import SimpleNamespace

import pytest

from dubtitlerr.core import artifact_store, common, picture_subs, reftracks

W, H = 40, 10
SCREEN = 1000


def _segment(kind, ms, body):
    return b"PG" + struct.pack(">IIBH", ms * 90, 0, kind, len(body)) + body


def _composition(ms, placed, state=0x80, palette=0):
    body = struct.pack(">HHBHBBBB", 1920, SCREEN, 0x10, 0, state, 0, palette, len(placed))
    return _segment(0x16, ms, body + b"".join(struct.pack(">HBBHH", obj, 0, 0, 5, y) for obj, y in placed))


def _palette(ms, alpha=255, palette=0):
    return _segment(0x14, ms, bytes([palette, 0]) + bytes([1, 235, 128, 128, alpha]))


def _picture(ms, obj=0, ink_rows=range(H), height=H):
    """A picture whose ``ink_rows`` are solid text color; the others are transparent."""
    coded = b"".join(
        (bytes([0, 0x80 | W, 1]) if n in ink_rows else bytes([0, W])) + b"\0\0"  # one run, then end of line
        for n in range(height)
    )
    size = (len(coded) + 4).to_bytes(3, "big")
    return _segment(0x15, ms, struct.pack(">HBB", obj, 0, 0xC0) + size + struct.pack(">HH", W, height) + coded)


def _show(ms, y=800, **picture):
    return _composition(ms, [(0, y)]) + _palette(ms) + _picture(ms, **picture) + _segment(0x80, ms, b"")


def _hide(ms):
    return _composition(ms, [], state=0) + _segment(0x80, ms, b"")


@pytest.fixture
def ocr(monkeypatch):
    """Tesseract's stand-in: answers from a list, in order, and counts its calls."""
    calls, answers = [], []

    def fake(image):
        calls.append(image)
        return answers[len(calls) - 1] if len(calls) <= len(answers) else "text"

    monkeypatch.setattr(picture_subs, "_ocr", fake)
    monkeypatch.setattr(picture_subs, "WORKERS", 1)
    return SimpleNamespace(calls=calls, answers=answers)


def test_decode_gives_dark_text_on_white_with_its_times():
    (picture,) = picture_subs.decode(_show(1000, ink_rows=[2]) + _hide(3000))
    assert (picture.start, picture.end, picture.y, picture.width) == (1000, 3000, 800, W)
    assert set(picture.rows[2]) == {20} and set(picture.rows[3]) == {255}


def test_a_fade_is_one_showing_and_keeps_its_clearest_picture():
    first = _composition(1000, [(0, 800)]) + _palette(1000, alpha=40) + _picture(1000) + _segment(0x80, 1000, b"")
    clear = _composition(1200, [(0, 800)], state=0) + _palette(1200, alpha=255) + _segment(0x80, 1200, b"")
    faint = _composition(2800, [(0, 800)], state=0) + _palette(2800, alpha=30) + _segment(0x80, 2800, b"")
    (picture,) = picture_subs.decode(first + clear + faint + _hide(3000))
    assert (picture.start, picture.end) == (1000, 3000)
    assert set(picture.rows[0]) == {20}


def test_truncated_data_does_not_raise():
    data = _show(1000) + _hide(3000)
    for cut in range(len(data)):
        picture_subs.decode(data[:cut])


def test_a_sign_and_the_dialogue_in_one_picture_are_two_lines(ocr):
    ocr.answers[:] = ["NORTH GATE", "Let's go."]
    data = _show(1000, y=50, ink_rows=[0, 1, 700, 701, 702], height=703) + _hide(3000)
    assert picture_subs.read_sup(data) == ((1000, 3000, True, "NORTH GATE"), (1000, 3000, False, "Let's go."))


def test_a_repeated_picture_is_read_once_and_joined(ocr):
    data = _show(1000) + _show(2000) + _hide(3000) + _show(60000) + _hide(61000)
    assert picture_subs.read_sup(data) == ((1000, 3000, False, "text"), (60000, 61000, False, "text"))
    assert len(ocr.calls) == 1


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        ("| think so.", "I think so."),
        ("|'m here", "I'm here"),
        ("So do |", "So do I"),
        ("a|b", "a|b"),
        ("~ |", "~ I"),
        ("--\n", ""),
    ],
)
def test_clean(raw, text):
    assert picture_subs.clean(raw) == text


# --- choosing and storing -------------------------------------------------------


def _stream(index, title="", codec=picture_subs.CODEC, forced=0, lang="eng"):
    return {
        "index": index,
        "codec_name": codec,
        "tags": {"language": lang, "title": title},
        "disposition": {"forced": forced},
    }


@pytest.fixture
def video(tmp_path, monkeypatch):
    path = tmp_path / "Show - S01E01.mkv"
    path.write_bytes(b"x")
    monkeypatch.setenv("ARTIFACT_STORE", str(tmp_path / "artifacts.db"))
    streams, reads = [], []

    def run(cmd, **kwargs):
        assert cmd[0] == "ffprobe", cmd
        return SimpleNamespace(stdout=json.dumps({"streams": streams}), returncode=0)

    def read_all(_video, indices):
        reads.append(list(indices))
        return {i: tuple((1000 * n, 1000 * n + 900, i == 9, f"Track {i} line {n}") for n in range(60)) for i in indices}

    monkeypatch.setattr(picture_subs.subprocess, "run", run)
    monkeypatch.setattr(picture_subs, "_read_all", read_all)
    monkeypatch.setattr(picture_subs.shutil, "which", lambda name: "/usr/bin/" + name)
    return SimpleNamespace(path=str(path), file=path, streams=streams, reads=reads)


def test_dub_titled_pictures_are_never_read(video):
    video.streams[:] = [_stream(3, "English Dub"), _stream(4, "English SDH"), _stream(5), _stream(6, lang="jpn")]
    assert [t.index for t in picture_subs.tracks(video.path)] == [5]
    assert video.reads == [[5]]


def test_the_text_is_stored_until_the_file_changes(video):
    video.streams[:] = [_stream(5)]
    first = picture_subs.tracks(video.path)
    assert picture_subs.tracks(video.path) == first and len(video.reads) == 1
    video.file.write_bytes(b"another file")
    picture_subs.tracks(video.path)
    assert len(video.reads) == 2


def test_a_caller_who_cannot_wait_starts_no_read(video):
    video.streams[:] = [_stream(5)]
    (track,) = picture_subs.tracks(video.path, read=False)
    assert track.lines is None and video.reads == []


def test_without_tesseract_the_track_stays_unread(video, monkeypatch):
    video.streams[:] = [_stream(5)]
    monkeypatch.setattr(picture_subs.shutil, "which", lambda name: None)
    assert picture_subs.tracks(video.path)[0].lines is None
    assert video.reads == []
    assert artifact_store.get(video.path[:-4], picture_subs.KIND) is None, "a later install must still read it"


def test_a_failed_read_is_not_fatal(video, monkeypatch):
    video.streams[:] = [_stream(5)]
    monkeypatch.setattr(picture_subs, "_read_all", lambda *a: (_ for _ in ()).throw(OSError("gone")))
    assert picture_subs.tracks(video.path)[0].lines is None


def test_save_writes_only_picture_tracks(video, tmp_path):
    import pysubs2

    video.streams[:] = [_stream(2, codec="subrip"), _stream(9)]
    out = str(tmp_path / "s.ass")
    assert not picture_subs.save(video.path, 2, out) and video.reads == []
    assert picture_subs.save(video.path, 9, out)
    assert pysubs2.load(out).events[0].text == "{\\an8}Track 9 line 0", "a caption at the top keeps its place"


# --- where it is used -------------------------------------------------------------


def _text_tracks(monkeypatch, video, lines):
    import pysubs2

    subs = pysubs2.SSAFile()
    subs.events = [pysubs2.SSAEvent(start=1000 * n, end=1000 * n + 900, text=f"Spoken {n}") for n in range(lines)]
    monkeypatch.setattr(reftracks, "_load_subs", lambda v, i, c: subs)


@pytest.mark.parametrize(("title", "lines", "used"), [("English", 60, [2]), ("English", 3, [2, 5]), ("English Dub", 60, [5])])
def test_pictures_are_references_only_without_usable_text(video, monkeypatch, title, lines, used):
    video.streams[:] = [_stream(2, title, codec="subrip"), _stream(5), _stream(6, forced=1)]
    _text_tracks(monkeypatch, video, lines)
    assert [t.index for t in reftracks.references(video.path)] == used
    assert bool(video.reads) == (5 in used)


def test_untitled_dub_pictures_are_found_by_their_words(video, monkeypatch):
    video.streams[:] = [_stream(5)]
    lines = [f"alpha{n} bravo{n} charlie{n}" for n in range(60)]
    monkeypatch.setattr(
        picture_subs, "_read_all", lambda v, i: {5: tuple((1000 * n, 1000 * n + 900, False, t) for n, t in enumerate(lines))}
    )
    assert reftracks.references(video.path, sample_text=" ".join(lines)) == []


@pytest.mark.parametrize("stream", [_stream(6, forced=1), _stream(6, "Signs & Songs")])
def test_the_signs_merge_reads_a_picture_signs_track(video, stream):
    video.streams[:] = [_stream(5), stream]
    assert common._signs_plan(video.path, {"eng"}) == ([6], True, True)


def test_a_text_signs_track_comes_first(video):
    video.streams[:] = [_stream(2, "Signs", codec="ass"), _stream(6, forced=1)]
    assert common._signs_plan(video.path, {"eng"}) == ([2], True, False)


def test_the_last_caption_is_kept_when_the_file_never_takes_it_down():
    pictures = picture_subs.decode(_show(1000) + _hide(3000) + _show(5000))
    assert [(p.start, p.end) for p in pictures] == [(1000, 3000), (5000, 5000 + picture_subs.LAST_MS)]


def test_a_picture_no_screen_could_hold_is_skipped_and_a_long_run_stops_at_the_edge():
    huge = _segment(0x15, 1000, struct.pack(">HBB", 0, 0, 0xC0) + b"\0\0\0" + struct.pack(">HH", 65535, 65535) + b"\1")
    assert (
        picture_subs.decode(_composition(1000, [(0, 0)]) + _palette(1000) + huge + _segment(0x80, 1000, b"") + _hide(3000)) == []
    )
    assert picture_subs._rows(b"\0\xff\xff\1" * 1000 + b"\0\0", 8, 1) == [b"\1" * 8]


def test_a_picture_sent_in_endless_pieces_is_dropped(monkeypatch):
    monkeypatch.setattr(picture_subs, "MAX_CODED", 1000)
    more = _segment(0x15, 1000, struct.pack(">HBB", 0, 0, 0) + b"\1" * 600)
    data = _composition(1000, [(0, 800)]) + _palette(1000) + _picture(1000) + more * 3 + _segment(0x80, 1000, b"") + _hide(3000)
    assert picture_subs.decode(data) == []
