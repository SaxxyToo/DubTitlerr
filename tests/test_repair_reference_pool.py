"""#577: the classic reference pool never holds dub captions, titled or not (#479)."""

from dubtitlerr.core import common, reftracks
from dubtitlerr.pipeline import repair_reference


def _track(index, words):
    events = tuple(reftracks.Event(float(i), i + 0.9, w) for i, w in enumerate(words))
    return index, events


def test_an_untitled_dub_caption_track_stays_out_of_the_classic_pool(monkeypatch):
    said = [f"alpha{n} bravo{n} charlie{n}" for n in range(60)]
    other = [f"delta{n} echo{n} foxtrot{n}" for n in range(60)]
    subs = {2: said, 3: other}
    monkeypatch.setattr(
        reftracks, "_probe", lambda v: [{"index": i, "codec_name": "ass", "tags": {"language": "eng"}} for i in subs]
    )
    monkeypatch.setattr(reftracks, "_load_subs", lambda v, i, c: i)
    monkeypatch.setattr(reftracks, "_dialogue_events", lambda i: _track(i, subs[i])[1])
    read = []
    monkeypatch.setattr(common, "dialogue_intervals", lambda video, indices: read.extend(indices) or [])
    repair_reference.legacy_pool("v.mkv", [{"text": t} for t in said])
    assert read == [3]
