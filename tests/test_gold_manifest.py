"""tools/gold/manifest.py: the committed gold set holds keys, counts and fingerprints, never text."""

import json
import os
import sqlite3

import pytest

from tools.gold import manifest as m
from tools.gold import score as g

STEM = "/media/anime-tv/Some Show (2020) [tvdbid-1]/Season 01/Some Show (2020) - S01E02 - Title"
DUB = "Hello there, my friend. We should go home now. It is getting late."
TRANSLATION = "Greetings, comrade. Time to head back. Night is falling."


def _srt(path, lines):
    with open(path, "w", encoding="utf-8") as f:
        for i, t in enumerate(lines, 1):
            f.write(f"{i}\n00:00:{i:02d},000 --> 00:00:{i:02d},900\n{t}\n\n")


def _setup(tmp_path):
    cache = tmp_path / "cache"
    d = g.cache_dir(str(cache), STEM)
    import os

    os.makedirs(d)
    _srt(os.path.join(d, "s3.srt"), [TRANSLATION] * 6)
    _srt(os.path.join(d, "s4.srt"), [DUB] * 6)
    meta = {
        "stem": STEM,
        "video": "/x.mkv",
        "tracks": [
            {"index": 3, "codec": "subrip", "title": "English", "file": "s3.srt", "ok": True},
            {"index": 4, "codec": "subrip", "title": "English (CC)", "file": "s4.srt", "ok": True},
        ],
    }
    with open(os.path.join(d, "meta.json"), "w") as f:
        json.dump(meta, f)
    dbp = tmp_path / "a.db"
    db = sqlite3.connect(dbp)
    db.execute("CREATE TABLE artifacts (stem TEXT, kind TEXT, payload BLOB, meta TEXT, updated_at REAL)")
    words = {"words": [{"text": " " + w} for w in (DUB.split() * 6)]}
    for kind, doc in (("conf", []), ("words", words)):
        db.execute("INSERT INTO artifacts VALUES (?,?,?,?,?)", (STEM, kind, json.dumps(doc), "{}", 0.0))
    db.commit()
    cands = tmp_path / "candidates.json"
    cands.write_text(json.dumps([{"stem": STEM, "video": "/x.mkv", "english_original": "False"}]))
    return str(cache), str(dbp), str(cands)


def test_the_key_hides_the_show_and_keeps_the_episode_code():
    key = m.key_of(STEM)
    assert key.endswith("/S01E02") and "Some Show" not in key
    assert m.episode_code("no code here") is None


def test_build_records_the_answer_key_track_and_no_text(tmp_path):
    cache, db, cands = _setup(tmp_path)
    out = tmp_path / "gold_set.json"
    key = str(tmp_path / "manifest.key")
    assert m.main(["build", "--key", key, "--candidates", cands, "--cache", cache, "--db", db, "--out", str(out)]) == 0
    text = out.read_text()
    assert "Some Show" not in text and "media" not in text and "friend" not in text and "Greetings" not in text
    (ep,) = json.loads(text)["episodes"]
    assert ep["gold_index"] == 4
    assert {t["index"] for t in ep["tracks"]} == {3, 4} and all(len(t["fingerprint"]) == 64 for t in ep["tracks"])
    assert "sha256" not in ep["tracks"][0]
    assert oct(os.stat(key).st_mode & 0o777) == "0o600"


def test_verify_matches_the_cache_and_catches_a_changed_track(tmp_path, capsys):
    cache, db, cands = _setup(tmp_path)
    out = tmp_path / "gold_set.json"
    key = str(tmp_path / "manifest.key")
    m.main(["build", "--key", key, "--candidates", cands, "--cache", cache, "--db", db, "--out", str(out)])
    assert m.main(["verify", "--key", key, "--manifest", str(out), "--candidates", cands, "--cache", cache]) == 0
    assert "match 1" in capsys.readouterr().out
    import os

    _srt(os.path.join(g.cache_dir(cache, STEM), "s4.srt"), [DUB + " Changed."] * 6)
    assert m.main(["verify", "--key", key, "--manifest", str(out), "--candidates", cands, "--cache", cache]) == 1


def test_a_fingerprint_cannot_be_matched_without_the_key(tmp_path):
    """The point of the key: a plain hash of a release's track is matchable by anyone holding the
    same release. The committed value must not equal it."""
    import hashlib

    track = tmp_path / "t.srt"
    track.write_bytes(b"same bytes in every copy of this release")
    k1, k2 = tmp_path / "k1", tmp_path / "k2"
    fp1 = m.fingerprint(str(track), m.load_key(str(k1), create=True))
    assert fp1 != hashlib.sha256(track.read_bytes()).hexdigest()
    assert fp1 != m.fingerprint(str(track), m.load_key(str(k2), create=True))


def test_verify_refuses_without_the_key(tmp_path):
    cache, db, cands = _setup(tmp_path)
    out = tmp_path / "gold_set.json"
    m.main(["build", "--key", str(tmp_path / "k"), "--candidates", cands, "--cache", cache, "--db", db, "--out", str(out)])
    with pytest.raises(SystemExit):
        m.main(["verify", "--key", str(tmp_path / "missing"), "--manifest", str(out), "--candidates", cands, "--cache", cache])


def test_a_duplicate_episode_key_is_reported_not_overwritten(tmp_path, capsys):
    cache, db, cands = _setup(tmp_path)
    rows = json.loads(open(cands).read())
    open(cands, "w").write(json.dumps(rows + rows))
    out = tmp_path / "gold_set.json"
    m.main(["build", "--key", str(tmp_path / "k"), "--candidates", cands, "--cache", cache, "--db", db, "--out", str(out)])
    assert len(json.loads(out.read_text())["episodes"]) == 1
    assert "1 duplicate episode key" in capsys.readouterr().out


@pytest.mark.parametrize("problem", ["empty", "duplicate", "missing", "uncached", "no_reference"])
def test_verify_requires_complete_unambiguous_coverage(tmp_path, problem):
    cache, db, cands = _setup(tmp_path)
    out = tmp_path / "gold_set.json"
    key = str(tmp_path / "manifest.key")
    args = ["--key", key, "--candidates", cands, "--cache", cache]
    m.main(["build", *args, "--db", db, "--out", str(out)])
    if problem == "empty":
        (tmp_path / "candidates.json").write_text("[]")
    elif problem == "duplicate":
        (tmp_path / "candidates.json").write_text(json.dumps([{"stem": STEM}] * 2))
    elif problem == "missing":
        doc = json.loads(out.read_text())
        doc["episodes"].append({**doc["episodes"][0], "key": "other"})
        out.write_text(json.dumps(doc))
    elif problem == "uncached":
        (tmp_path / "cache" / os.path.basename(g.cache_dir(cache, STEM)) / "s4.srt").unlink()
    else:
        doc = json.loads(out.read_text())
        doc["episodes"][0]["gold_index"] = None
        out.write_text(json.dumps(doc))
    assert m.main(["verify", *args, "--manifest", str(out)]) == 1


@pytest.mark.parametrize("flag", ["False", False, True, "True"])
def test_rebuilt_candidates_reach_the_correct_subset(tmp_path, flag):
    from tools.gold import e2e

    cache, db, cands = _setup(tmp_path)
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE artifacts SET payload=? WHERE kind='conf'", (json.dumps([{"text": DUB}]),))
    (tmp_path / "candidates.json").write_text(json.dumps([{"stem": STEM, "english_original": flag}]))
    out = tmp_path / "subset.json"
    assert e2e.main(["subset", "--db", db, "--cache", cache, "--candidates", cands, "--out", str(out)]) == 0
    assert json.loads(out.read_text()) == ([] if str(flag) == "True" else [STEM])
