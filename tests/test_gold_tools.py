import json
import math
import sqlite3

import pytest

from tools.gold import score as g


def test_numbers_score_the_same_as_words():
    assert g.norm_words("2 people") == g.norm_words("two people") == ["two", "people"]
    assert g.norm_words("1,000 yen") == ["one", "thousand", "yen"]
    assert g.norm_words("99%") == ["ninety", "nine", "percent"]
    assert g.norm_words("the 21st and the 3rd") == ["the", "twenty", "first", "and", "the", "third"]
    assert g.norm_words("12th") == ["twelfth"]


def test_years_read_as_years():
    assert g.norm_words("1990") == ["nineteen", "ninety"]
    assert g.norm_words("2024") == ["twenty", "twenty", "four"]
    assert g.norm_words("2005") == ["two", "thousand", "five"]


def test_captions_noise_is_stripped():
    assert g.norm_words("NARRATOR: [sighs] Um, it's OK...") == ["it's", "okay"]


@pytest.mark.parametrize(
    ("text", "on_screen"),
    [
        ("RULE ONE:\nNO RUNNING", True),
        ("EPISODE 5 THE TEST", True),
        ("[MUSIC PLAYING] PLEASE KNOCK", True),
        ("NO!", False),  # one shouted word
        ("ANNA (ON PHONE): OK.", False),  # a speaker label, then one word
        ("ANNA: We should go.", False),
        ("Go to the NHK office.", False),
        ("[DOOR SLAMS]", False),  # no words left to score
        ("", False),
    ],
)
def test_on_screen_text_is_told_from_speech(text, on_screen):
    assert g.is_on_screen(text) is on_screen


def _cues(*texts):
    from dubtitlerr.core.reftracks import Event

    return [Event(i, i + 1, t) for i, t in enumerate(texts)]


def test_the_answer_key_holds_only_what_is_said():
    cues = _cues("Hello there.", "♪ la la ♪", "PLEASE KNOCK FIRST", "Who is it?", "It's me.", "Come in.")
    assert [e.text for e in g.spoken_events(cues)] == ["Hello there.", "Who is it?", "It's me.", "Come in."]


def test_a_caption_track_written_in_capitals_keeps_its_speech():
    cues = _cues("HELLO THERE.", "WHO IS IT?", "IT IS ME.", "Come in.")
    assert g.spoken_events(cues) == cues
    assert g.spoken_events([]) == []


def test_show_is_the_parent_of_the_season_folder():
    assert g.show_of("/media/Anime/Show Name (2020)/Season 1/Show - S01E01") == "Show Name (2020)"
    assert g.show_of("/library/Show/Specials/Show - S00E01") == "Show"
    assert g.show_of("/library/Film (1999)/Film (1999)") == "Film (1999)"


def test_media_paths_are_rewritten_by_prefix_only():
    maps = ["/media=/srv/media"]
    assert g.map_path("/media/Show/ep", maps) == "/srv/media/Show/ep"
    assert g.map_path("/mediaX/Show/ep", maps) == "/mediaX/Show/ep"


def test_wer_counts_errors_against_the_reference():
    Lev = pytest.importorskip("rapidfuzz.distance").Levenshtein

    c = g.wer_counts(Lev, "the cat sat".split(), "the bat sat down".split())
    assert (c["sub"], c["del"], c["ins"], c["ref"]) == (1, 1, 0, 4)
    assert g.wer(c) == 0.5


def test_cache_dir_is_stable_and_hides_the_stem(tmp_path):
    d = g.cache_dir(str(tmp_path), "/library/Show/ep")
    assert d == g.cache_dir(str(tmp_path), "/library/Show/ep")
    assert "Show" not in d


def test_clearly_worse_needs_both_count_and_share():
    from tools.gold import stats

    assert stats.clearly_worse(100, 110, 2000)  # +10 errors, +0.5 points
    assert not stats.clearly_worse(100, 109, 1000)  # +0.9 points but only 9 errors
    assert not stats.clearly_worse(100, 120, 10000)  # 20 errors but only +0.2 points
    assert not stats.clearly_worse(110, 100, 2000)  # better
    assert not stats.clearly_worse(0, 50, 0)


def test_equal_weighting_counts_each_show_once():
    from tools.gold import stats

    assert stats.equal_weighted([0.1, 0.3, float("nan")]) == pytest.approx(0.2)


def test_paired_ci_brackets_a_consistent_change():
    from tools.gold import stats

    pairs = [(10 + i % 3, 8 + i % 3, 100) for i in range(40)]
    ch, lo, hi = stats.paired_ci(pairs)
    assert ch == pytest.approx(-2.0)
    assert lo <= ch <= hi < 0
    assert all(math.isnan(x) for x in stats.paired_ci([]))  # no episodes, no claim


def test_paired_ci_by_show_widens_when_one_show_carries_the_change():
    from tools.gold import stats

    # Four shows of ten episodes. One show improves by 4 points, the others don't move, so the
    # pooled change is real only if that one show is representative.
    pairs, groups = [], []
    for show in range(4):
        for _ in range(10):
            pairs.append((10, 6 if show == 0 else 10, 100))
            groups.append(f"show{show}")
    ch, lo_ep, hi_ep = stats.paired_ci(pairs)
    ch2, lo_sh, hi_sh = stats.paired_ci(pairs, groups=groups)
    assert ch == ch2 == pytest.approx(-1.0)
    assert hi_ep < 0  # episodes resampled: looks certain
    assert hi_sh == pytest.approx(0.0)  # shows resampled: a draw without show0 shows no change
    assert lo_sh < lo_ep


def test_paired_ci_by_show_matches_episodes_when_each_show_has_one_episode():
    from tools.gold import stats

    pairs = [(10 + i % 3, 8 + i % 5, 100) for i in range(30)]
    assert stats.paired_ci(pairs, groups=[f"s{i}" for i in range(30)]) == stats.paired_ci(pairs)
    with pytest.raises(ValueError):
        stats.paired_ci(pairs, groups=["s0"])


def _track(index, text):
    from dubtitlerr.core import reftracks as rt

    return rt.Track(
        index,
        "subrip",
        "eng",
        "",
        rt.PROVENANCE_NATIVE,
        rt.ROLE_TRANSLATION,
        True,
        None,
        [rt.Event(i, i + 1, w) for i, w in enumerate(text.split(". "))],
    )


def test_isolation_guard_refuses_the_answer_key_and_copies_of_it():
    pytest.importorskip("rapidfuzz")
    from dubtitlerr.core import reftracks as rt
    from tools.gold import e2e

    line = "We have to leave before dawn. The road is closed. Nobody will follow us there"
    gold = {"index": 3, "events": [rt.Event(i, i + 1, w) for i, w in enumerate(line.split(". "))]}
    e2e.isolation_check([_track(4, "We must go before sunrise. They shut the road. No one follows")], gold)
    with pytest.raises(RuntimeError, match="answer-key track"):
        e2e.isolation_check([_track(3, "anything")], gold)
    with pytest.raises(RuntimeError, match="near-duplicate"):
        e2e.isolation_check([_track(5, line.upper() + "!")], gold)
    with pytest.raises(RuntimeError, match="no answer-key"):
        e2e.isolation_check([], None)


def test_e2e_arm_names_are_validated_and_cleanup_stays_inside_the_workdir(tmp_path):
    from tools.gold import e2e

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    for bad in ("../outside", "a/b", "", "..", "bad name"):
        with pytest.raises(SystemExit):
            e2e.validate_arm(bad)
    with pytest.raises(SystemExit):
        e2e.parse_arms("base,../escape")
    with pytest.raises(SystemExit):
        e2e.arm_dir(str(tmp_path), "../outside")
    e2e_dir = tmp_path / "e2e"
    e2e_dir.mkdir(exist_ok=True)
    (e2e_dir / "evil").symlink_to(outside)
    with pytest.raises(SystemExit):
        e2e.prepare_arm_dir(str(tmp_path), "evil")
    assert (outside / "keep.txt").exists()

    made = e2e.prepare_arm_dir(str(tmp_path), "base")
    assert made == str((e2e_dir / "base").resolve())
    (e2e_dir / "base" / "owned.txt").write_text("x")
    e2e.prepare_arm_dir(str(tmp_path), "base")
    assert not (e2e_dir / "base" / "owned.txt").exists()
    assert (outside / "keep.txt").exists()


def test_e2e_lineage_requires_complete_summaries_and_matching_reference_identity():
    from tools.gold import e2e

    arms = ["base", "candidate"]
    subset = ["s1", "s2"]
    good = {a: {s: {"refs_fp": "abc" if s == "s1" else "def"} for s in subset} for a in arms}
    e2e.validate_lineage(good, arms, subset)
    incomplete = {"base": good["base"], "candidate": {"s1": {"refs_fp": "abc"}}}
    with pytest.raises(SystemExit, match="incomplete summary"):
        e2e.validate_lineage(incomplete, arms, subset)
    with pytest.raises(SystemExit, match="missing summary"):
        e2e.validate_lineage({"base": good["base"]}, arms, subset)
    mismatch = {a: {s: {"refs_fp": "abc"} for s in subset} for a in arms}
    mismatch["candidate"]["s2"]["refs_fp"] = "different"
    with pytest.raises(SystemExit, match="reference identity differs"):
        e2e.validate_lineage(mismatch, arms, subset)
    no_fp = {a: {s: {} for s in subset} for a in arms}
    with pytest.raises(SystemExit, match="missing reference identity"):
        e2e.validate_lineage(no_fp, arms, subset)


def test_show_check_counts_shows_and_flags_clearly_worse():
    from tools.gold import e2e

    def ep(show, before, after, ref=1000):
        w = lambda n: {"sub": n, "del": 0, "ins": 0, "ref": ref}  # noqa: E731
        return {"stem": f"/library/{show}/Season 1/ep", "W": {"before": w(before), "arm": w(after)}}

    eps = [ep("Show A (2020)", 50, 40), ep("Show B (2021)", 50, 70), ep("Show C (2022)", 50, 52)]
    better, worse, flagged = e2e.show_check(eps, "before", "arm")
    assert (better, worse) == (1, 2)
    assert flagged == ["Show B (2021)"]


def test_reference_offsets_are_loaded_at_full_precision(tmp_path):
    from tools.gold import e2e

    f = tmp_path / "scores.json"
    f.write_text(json.dumps([{"stem": "s", "gold_offset_s": 1.23456789}]))
    assert e2e.load_offsets(str(f))["s"] == 1.23456789


def test_run_lineage_record_names_the_stage_pair_and_the_code_text_version():
    from dubtitlerr.core.common import TEXT_VERSION
    from tools.gold import e2e

    rec = e2e.lineage_record("gold-20261219T000000Z-abc123", "/library/Show/Season 1/ep", at=1234.5)
    assert rec == {
        "run_id": "gold-20261219T000000Z-abc123",
        "episode": "/library/Show/Season 1/ep",
        "stage": "repair",
        "parent_stage": "conf",
        "text_version": TEXT_VERSION,
        "at": 1234.5,
    }


def _lin(v, stem):
    return {"run_id": "gold-1", "episode": stem, "stage": "repair", "parent_stage": "conf", "text_version": v, "at": 1.0}


def test_e2e_run_lineage_refuses_mixed_or_missing_versions_and_labels_allow_mixed(capsys):
    from tools.gold import e2e

    arms, subset = ["base", "cand"], ["s1", "s2"]
    same = {a: {s: {"lineage": _lin(21, s)} for s in subset} for a in arms}
    assert e2e.validate_run_lineage(same, arms, subset) is True
    mixed = {a: {s: {"lineage": _lin(21, s)} for s in subset} for a in arms}
    mixed["cand"]["s2"]["lineage"] = _lin(18, "s2")
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_run_lineage(mixed, arms, subset)
    missing = {a: {s: {"lineage": _lin(21, s)} if s == "s1" else {"refs_fp": "x"} for s in subset} for a in arms}
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_run_lineage(missing, arms, subset)
    assert e2e.validate_run_lineage(mixed, arms, subset, allow_mixed=True) is False
    assert "UNVERIFIED LINEAGE" in capsys.readouterr().out


def _artifacts_db():
    import sqlite3

    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE artifacts (stem TEXT NOT NULL, kind TEXT NOT NULL, payload BLOB NOT NULL,"
        " meta TEXT NOT NULL DEFAULT '{}', updated_at REAL NOT NULL, PRIMARY KEY (stem, kind))"
    )
    return db


def _put(db, stem, kind, doc):
    db.execute("INSERT INTO artifacts VALUES (?,?,?,?,?)", (stem, kind, json.dumps(doc), "{}", 0.0))


def test_stage_lineage_marks_same_version_pairs_verified_and_mixed_pairs_not():
    from tools.gold import score as g

    db = _artifacts_db()
    _put(db, "a", "text-build", {"text_version": 21, "at": 1.0})
    _put(db, "a", "done", {"text_version": 21, "version": 21})
    assert g.stage_lineage(db, "a") == {"text_build": 21, "delivered": 21, "verified": True}
    _put(db, "b", "text-build", {"text_version": 21, "at": 1.0})
    _put(db, "b", "done", {"text_version": 18, "version": 18})
    mixed = g.stage_lineage(db, "b")
    assert mixed == {"text_build": 21, "delivered": 18, "verified": False}
    assert g.stage_lineage(db, "never-stamped") == {"text_build": None, "delivered": None, "verified": False}
    _put(db, "c", "text-build", {"text_version": 16, "at": 1.0})
    assert g.stage_lineage(db, "c")["verified"] is False  # delivered stamp missing
    _put(db, "d", "text-build", {"text_version": 18, "at": 1.0})
    _put(db, "d", "done", {"version": 18})  # legacy single-version stamp reads as delivered
    assert g.stage_lineage(db, "d") == {"text_build": 18, "delivered": 18, "verified": True}
    # the shipped column rides on the lineage verdict, and --allow-mixed delivers it anyway
    assert g.deliverable(g.stage_lineage(db, "a")) is True
    assert g.deliverable(mixed) is False
    assert g.deliverable(mixed, allow_mixed=True) is True


def test_report_counts_unverified_lineage_and_breaks_delivered_out_by_text_version(capsys):
    from tools.gold import score as g

    def cnt(err, ref=100):
        return {"sub": err, "del": 0, "ins": 0, "ref": ref, "hyp": ref, "names": 5, "name_err": 1}

    def row(stem, build, delivered, d_err):
        lin = {"text_build": build, "delivered": delivered, "verified": build == delivered}
        return {
            "stem": stem,
            "status": "ok",
            "model": "m",
            "anchor_mode": "anchored",
            "english_original": False,
            "gold_title_kind": "dub-title",
            "gold_overlap": 0.9,
            "gold_words": 100,
            "gold_cues": 10,
            "gold_offset_s": 0.0,
            "asr_words_total": 100,
            "asr_words_in_coverage": 100,
            "repair_rows": 1,
            "repair_applied": 1,
            "repair_unmatched": 0,
            "shipped_ext": ".ass",
            "A": cnt(20),
            "B": cnt(10),
            "C": cnt(5),
            "D": cnt(d_err) if g.deliverable(lin) else None,
            "lineage": lin,
            "timing": {"start": [], "end": []},
            "lines": {
                "rows": 10,
                "rows_wrong": 2,
                "rows_target": 1,
                "rows_wrong_target": 1,
                "rows_right_target": 0,
                "word_err": 4,
                "word_err_in_targets": 3,
                "target_wrong_left": 0,
                "repaired": 1,
                "rep_helped": 1,
                "rep_hurt": 0,
                "rep_same": 0,
                "rep_fixed_fully": 1,
                "rep_broke_correct": 0,
                "rep_words_gained": 2,
                "words_damaged": 0,
            },
            "repairs": [],
            "row_features": [],
        }

    rows = [
        row("/library/Verified Show/Season 1/ep01", 21, 21, 7),
        row("/library/Mixed Show/Season 1/ep02", 21, 18, 3),
        row("/library/Mixed Show/Season 1/ep03", 21, 16, 2),
    ]
    g.report(rows)
    out = capsys.readouterr().out
    assert "unverified lineage: 2 of 3 episodes (shipped column withheld)" in out
    v21 = next(line for line in out.splitlines() if "delivered text version 21:" in line)
    assert "7.00%" in v21  # the same-version episode keeps its shipped column
    for v in (18, 16):
        line = next(line for line in out.splitlines() if f"delivered text version {v}:" in line)
        assert "7.00%" not in line and "(1 with no shipped column)" in line


def test_lineage_one_run_per_arm():
    from tools.gold import e2e

    arms, subset = ["base", "candidate"], ["s1", "s2"]
    summaries = {arm: {stem: {"lineage": e2e.lineage_record(arm, stem)} for stem in subset} for arm in arms}
    assert e2e.validate_run_lineage(summaries, arms, subset)
    summaries["candidate"]["s2"]["lineage"]["run_id"] = "previous"
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_run_lineage(summaries, arms, subset)


@pytest.mark.parametrize(
    "field", ["run_id", "episode", "stage", "parent_stage", "text_version", "refs_fp", "stem", "times", "conf"]
)
def test_score_rejects_swapped_or_truncated_output(field):
    from tools.gold import e2e

    summary = {"arm": "base", "refs_fp": "same", "lineage": _lin(21, "s"), "gold_index": 1, "conf_fp": "source"}
    output = dict(summary, lineage=summary["lineage"].copy(), stem="s", texts=["sample"], times=[[0, 1]])
    if field in output["lineage"]:
        output["lineage"][field] = 17 if field == "text_version" else "other"
    elif field == "conf":
        output["conf_fp"] = summary["conf_fp"] = "stale"
    else:
        output[field] = [] if field == "times" else "other"
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_output("base", "s", summary, output, "source")


def test_score_cli_checks_source_cards_against_the_run(tmp_path, monkeypatch, capsys):
    import sqlite3

    pytest.importorskip("rapidfuzz.distance")
    from dubtitlerr.core.reftracks import Event
    from tools.gold import e2e

    stem = "Show/Season 1/fixture"
    work = tmp_path / "e2e"
    folder = work / "base" / e2e._h(stem)
    folder.mkdir(parents=True)
    subset = tmp_path / "subset.json"
    subset.write_text(json.dumps([stem]))
    scores = tmp_path / "scores.json"
    scores.write_text("[]")
    db = tmp_path / "fixture.db"
    conf = [{"start": 0, "end": 1, "text": "sample"}]
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE artifacts (stem, kind, payload)")
        conn.execute("INSERT INTO artifacts VALUES (?, 'conf', ?)", (stem, json.dumps(conf)))
    summary = {
        "arm": "base",
        "refs_fp": "same",
        "lineage": _lin(21, stem),
        "gold_index": 1,
        "conf_fp": e2e.conf_fingerprint(conf),
        "replay_fp": e2e.replay_fingerprint(
            {"index": 1, "events": [Event(0, 1, "sample")]}, {"times": [[0, 1]], "texts": ["sample"]}
        ),
    }
    (work / "base_summary.json").write_text(json.dumps({stem: summary}))
    output = dict(summary, stem=stem, texts=["sample"], times=[[0, 1]])
    (folder / "out.json").write_text(json.dumps(output))
    monkeypatch.setattr(e2e, "_gold_for", lambda *args: {"index": 1, "events": [Event(0, 1, "sample")]})
    args = [
        "score",
        "--arms",
        "base",
        "--db",
        str(db),
        "--scores",
        str(scores),
        "--subset",
        str(subset),
        "--workdir",
        str(tmp_path),
        "--cache",
        str(tmp_path),
    ]
    assert e2e.main(args) == 0
    report = capsys.readouterr().out
    assert "episodes scored: 1" in report
    assert "missing words 0" in report and "Show" in report
    output["texts"] = ["Replacement"]
    (folder / "out.json").write_text(json.dumps(output))
    with pytest.raises(SystemExit, match="saved output changed"):
        e2e.main(args)
    output["texts"] = ["sample"]
    (folder / "out.json").write_text(json.dumps(output))
    conf[0]["end"] = 2
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE artifacts SET payload=?", (json.dumps(conf),))
    with pytest.raises(SystemExit, match="changed source cards"):
        e2e.main(args + ["--allow-mixed"])


def test_output_identity_allows_resegmentation_and_rejects_swapped_arms():
    from tools.gold import e2e

    summary = {"refs_fp": "fp", "gold_index": 0, "lineage": _lin(21, "s"), "conf_fp": "source", "arm": "base"}
    output = dict(summary, stem="s", texts=["a", "b"], times=[[0, 1], [1, 2]], before=["a b"])
    e2e.validate_output("base", "s", summary, output, "source")
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_output("other", "s", summary, output, "source", allow_mixed=True)


def test_legacy_source_is_only_for_explicit_exploration(capsys):
    from tools.gold import e2e

    summary = {"refs_fp": "fp", "gold_index": 0}
    output = dict(summary, stem="s", texts=["a"], times=[[0, 1]])
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_output("base", "s", summary, output, "source")
    e2e.validate_output("base", "s", summary, output, "source", allow_mixed=True)
    assert "UNVERIFIED LINEAGE" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="unverified lineage"):
        e2e.validate_output("base", "s", summary, dict(output, refs_fp="other"), "source", allow_mixed=True)


def test_conf_fingerprint_tracks_timing_and_confidence_but_ignores_key_order():
    from tools.gold import e2e

    card = {"text": "a", "start": 0, "end": 1, "word_probs": [0.5]}
    identity = e2e.conf_fingerprint([card])
    assert identity == e2e.conf_fingerprint([dict(reversed(card.items()))])
    for changes in ({"text": "b"}, {"end": 2}, {"word_probs": [0.8]}):
        assert identity != e2e.conf_fingerprint([dict(card, **changes)])


def test_no_delivery_never_substitutes_repair():
    assert g._shipped({"C": {"ref": 10}, "D": None, "lineage": {"verified": True}}) is None


def test_report_keeps_shipped_versions_separate_and_excludes_withheld_timing(capsys):
    def row(v, error):
        counts = {"ref": 100, "sub": 1, "ins": 0, "del": 0}
        return dict(
            stem=f"show/Season 1/ep{v}",
            status="ok",
            model="fixture",
            gold_words=100,
            gold_title_kind="dub",
            A=counts,
            B=counts,
            C=counts,
            D=dict(counts, sub=error) if error else None,
            lineage={"verified": bool(error), "delivered": v, "text_build": v if error else 21},
            timing={"start": [99] if not error else [0], "end": []},
        )

    g.report([row(18, 4), row(21, 8), row(16, None)])
    out = capsys.readouterr().out
    out = " ".join(out.split())
    assert "D 6.00%" not in out
    assert "99.00s" not in out
    assert "nan%" not in out
    assert "D 4.00%" in out and "D 8.00%" in out


def test_repair_artifacts_must_be_current_and_complete():
    db = _artifacts_db()
    for kind in ("conf", "repair.csv", "repair-summary"):
        _put(db, "s", kind, {})
    assert g.repair_problem(db, "s") is None
    db.execute("UPDATE artifacts SET updated_at=2 WHERE kind='conf'")
    assert g.repair_problem(db, "s") == "stale"
    db.execute("UPDATE artifacts SET updated_at=3 WHERE kind='repair.csv'")
    assert g.repair_problem(db, "s") == "stale"
    db.execute("DELETE FROM artifacts WHERE kind='repair-summary'")
    assert g.repair_problem(db, "s") == "incomplete"


def test_failed_repair_cannot_reuse_previous_success():
    db = _artifacts_db()
    for kind in ("conf", "repair.csv", "repair-summary"):
        _put(db, "s", kind, {})
    _put(db, "s", "stages", {"repair": {"outcome": "backend-unreachable"}})
    assert g.repair_problem(db, "s") == "backend-unreachable"


def test_caption_lane_episodes_are_recognised_so_the_scorer_can_leave_them_out():
    """#360: a lane episode's cards are its answer key; scoring them would read as perfect."""
    from tools.gold import score as g

    db = _artifacts_db()
    _put(db, "lane", "text-source", {"source": "dub-captions", "track_index": 3})
    _put(db, "asr", "text-source", {"source": "asr", "lane": "no confirmed dub-caption track"})
    assert g.caption_lane(db, "lane") is True
    assert g.caption_lane(db, "asr") is False
    assert g.caption_lane(db, "built-before-the-lane") is False


def test_transcript_conf_reads_asr_conf_on_a_caption_lane_episode():
    """#382: the harness measures transcript + repair on the cards the transcript would ship."""
    from tools.gold import score as g

    db = _artifacts_db()
    _put(db, "plain", "conf", [{"text": "from the transcript"}])
    _put(db, "lane", "text-source", {"source": "dub-captions"})
    _put(db, "lane", "conf", [{"text": "from the captions"}])
    _put(db, "lane", "asr-conf", [{"text": "from the transcript"}])
    _put(db, "old-lane", "text-source", {"source": "dub-captions"})
    _put(db, "old-lane", "conf", [{"text": "from the captions"}])
    assert g.transcript_conf(db, "plain") == [{"text": "from the transcript"}]
    assert g.transcript_conf(db, "lane") == [{"text": "from the transcript"}]
    assert g.transcript_conf(db, "old-lane") is None


def _signals_db(path, eps):
    """A tiny artifact store: ``eps`` maps stem -> {kind: payload}."""
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE artifacts (stem, kind, payload)")
        for stem, kinds in eps.items():
            for kind, payload in kinds.items():
                conn.execute("INSERT INTO artifacts VALUES (?, ?, ?)", (stem, kind, json.dumps(payload)))
    return str(path)


def _signal_ep(probs, audio_s=60, cards=10, targets=2, no_ref=1, source=None):
    ep = {
        "words": {"audio_duration": audio_s, "words": [{"text": "w", "prob": p} for p in probs]},
        "conf": [{"start": i, "end": i + 1, "text": "w"} for i in range(cards)],
        "repair-summary": {"targets": targets, "skipped_no_ref": no_ref},
    }
    if source:
        ep["text-source"] = {"source": source}
    return ep


def test_signals_split_gold_and_count_sources(tmp_path):
    from tools.gold import signals

    gold_stem = "/media/anime-tv/Show A (2020)/Season 01/ep1"
    other = "/media/anime-tv/Show B (2021)/Season 01/ep1"
    db = _signals_db(
        tmp_path / "s.db",
        {gold_stem: _signal_ep([0.9, 0.4], source="dub-captions"), other: _signal_ep([0.9, 0.8, 0.3, 0.2], source="asr")},
    )
    blocks = signals.collect(db, {gold_stem})
    g_sum = signals.summary(blocks["gold"]["Show A (2020)"])
    n_sum = signals.summary(blocks["non-gold"]["Show B (2021)"])
    assert g_sum["lane"] == 1 and n_sum["asr"] == 1
    assert n_sum["low_prob_pct"] == pytest.approx(50.0)
    assert n_sum["wpm"] == pytest.approx(4.0)
    assert n_sum["targets_per_100"] == pytest.approx(20.0) and n_sum["no_ref_pct"] == pytest.approx(50.0)
    assert n_sum["presentation_pct"] is None


def test_signals_drift_marks_only_moves_past_the_limits():
    from tools.gold import signals

    base = {"low_prob_pct": 3.0, "wpm": 90.0, "targets_per_100": 20.0, "presentation_pct": 98.0, "failed": 0}
    assert signals.drift(base, dict(base)) == []
    worse = {"low_prob_pct": 5.0, "wpm": 85.0, "targets_per_100": 23.0, "presentation_pct": 97.0, "failed": 1}
    assert signals.drift(base, worse) == ["low_prob_pct", "wpm", "targets_per_100", "presentation_pct", "failed"]
    better = {"low_prob_pct": 1.0, "wpm": 99.0, "targets_per_100": 10.0, "presentation_pct": 99.5, "failed": 0}
    assert signals.drift(base, better) == []


def test_signals_reads_delivered_dialogue_under_the_media_root(tmp_path):
    import pysubs2

    from tools.gold import signals

    stem = "/media/anime-tv/Show A (2020)/Season 01/ep1"
    base = tmp_path / "anime-tv" / "Show A (2020)" / "Season 01"
    base.mkdir(parents=True)
    subs = pysubs2.SSAFile()
    subs.styles["Dubtitles"] = pysubs2.SSAStyle()
    subs.events.append(pysubs2.SSAEvent(start=0, end=2000, text="synthetic line", style="Dubtitles"))
    subs.events.append(pysubs2.SSAEvent(start=3000, end=3100, text="sign", style="Default"))
    subs.save(str(base / ("ep1" + signals.cr.OURS[0])))
    evs = signals.delivered_events(str(tmp_path), stem, pysubs2)
    assert len(evs) == 1
    assert signals.delivered_events(str(tmp_path), stem.replace("ep1", "ep2"), pysubs2) is None


def test_compare_runs_reports_caption_lane_episodes_apart(capsys):
    from tools.gold import compare_runs as cr

    def side(err):
        return {"W": {"sub": err, "del": 0, "ins": 0, "ref": 1000}, "Q": {}, "P": {"cards": 10, "cards_ok": 9}}

    def ep(show, lane, old, new):
        return {"show": show, "lane": lane, "text_version": "21", "old": side(old), "new": side(new), "changes": {}}

    cr.report([ep("Show A (2020)", False, 80, 70), ep("Show B (2021)", True, 80, 5)], {})
    out = capsys.readouterr().out
    assert "transcript episodes" in out and "built from dub captions" in out
    assert out.index("Show A") < out.index("built from dub captions") < out.index("Show B")
    assert "WARNING" not in out
    cr.report([ep("Show A (2020)", None, 80, 70)], {})
    assert "WARNING: no --db given" in capsys.readouterr().out


def test_glossary_names_follow_the_config_snapshot(tmp_path):
    from tools.gold import compare_runs as cr

    for name in ("first", "second"):
        folder = tmp_path / name / "glossaries"
        folder.mkdir(parents=True)
        (folder / "Fixture.json").write_text('{"names":["' + name + '"]}')
        assert cr.glossary_names(str(folder.parent), "Fixture") == [name]


def test_replay_detects_replaced_text_or_reference_with_the_same_index():
    from dubtitlerr.core.reftracks import Event
    from tools.gold import e2e

    gold = {"index": 1, "events": [Event(0, 1, "Sample")]}
    out = {"texts": ["Sample"], "times": [[0, 1]]}
    fp = e2e.replay_fingerprint(gold, out)
    assert fp == e2e.replay_fingerprint(gold, dict(out, times=[(0, 1)]))
    for changed in [dict(out, texts=["Changed"]), dict(out, times=[[0, 2]])]:
        assert fp != e2e.replay_fingerprint(gold, changed)
    assert fp != e2e.replay_fingerprint(dict(gold, events=[Event(0, 1, "Different")]), out)


def test_e2e_no_subtitles_arm_is_labelled_and_mixed_runs_refused():
    """#479: the no-subtitles row is an arm run with --no-subtitles, scored beside a normal arm."""
    from tools.gold import e2e

    summaries = {
        "main": {"a": {"refs": 2}, "b": {"refs": 1}},
        "nosubs": {"a": {"refs": 0, "no_subtitles": True}, "b": {"refs": 0, "no_subtitles": True}},
        "mixed": {"a": {"refs": 0, "no_subtitles": True}, "b": {"refs": 1, "no_subtitles": False}},
    }
    assert e2e.arm_has_no_subtitles(summaries, "nosubs") is True
    assert e2e.arm_has_no_subtitles(summaries, "main") is False
    with pytest.raises(SystemExit, match="no-subtitles"):
        e2e.arm_has_no_subtitles(summaries, "mixed")


def test_e2e_run_parser_accepts_no_subtitles(monkeypatch, tmp_path):
    from tools.gold import e2e

    parsed = []
    monkeypatch.setattr(e2e, "cmd_run", lambda a: parsed.append(a.no_subtitles) or 0)
    args = ["run", "--workdir", str(tmp_path), "--subset", "s", "--cache", "c", "--db", "d"]
    args += ["--arm", "nosubs", "--candidates", "x", "--config", "y"]
    e2e.main([*args, "--no-subtitles"])
    e2e.main(args)
    assert parsed == [True, False]


def test_e2e_lineage_lets_a_no_subtitles_arm_differ_but_not_carry_tracks():
    from tools.gold import e2e

    main = {"s": {"refs": 1, "refs_fp": "abc"}}
    nosubs = {"s": {"refs": 0, "refs_fp": "empty", "no_subtitles": True}}
    e2e.validate_lineage({"main": main, "nosubs": nosubs}, ["main", "nosubs"], ["s"])
    bad = {"s": {"refs": 2, "refs_fp": "empty", "no_subtitles": True}}
    with pytest.raises(SystemExit, match="recorded reference tracks"):
        e2e.validate_lineage({"main": main, "bad": bad}, ["main", "bad"], ["s"])


def test_e2e_reference_stand_in_accepts_the_pipeline_call():
    """#481 added include_captions; a stand-in that rejects it made every episode unanchored."""
    import inspect

    from dubtitlerr.core import reftracks
    from tools.gold import e2e

    stand_in = e2e._fixed_references(["t"])
    kwargs = {p: None for p in inspect.signature(reftracks.references).parameters if p != "video"}
    assert stand_in("video.mkv", **kwargs) == ["t"]
    assert stand_in("video.mkv", sample_text="x", include_captions=True) == ["t"]


def test_e2e_names_the_arms_whose_card_timing_makes_word_error_incomparable():
    from tools.gold import e2e

    eps = [{"reseg": []}, {"reseg": ["rebuilt"]}, {"reseg": ["rebuilt", "x"]}]
    assert e2e.recarded_arms(eps, ["main", "rebuilt", "x"]) == ["rebuilt", "x"]
    assert e2e.recarded_arms([{"reseg": []}], ["main"]) == []


def test_e2e_never_offers_a_dub_titled_track_as_a_translation(tmp_path):
    """An SDH copy of the answer key can measure under the overlap cutoff (#481, #512)."""
    import json
    from pathlib import Path

    import pysubs2

    from dubtitlerr.core import reftracks as rt
    from tools.gold import e2e
    from tools.gold import score as g

    d = Path(g.cache_dir(str(tmp_path), "/m/Show/ep"))
    d.mkdir(parents=True)
    subs = pysubs2.SSAFile()
    subs.events = [pysubs2.SSAEvent(start=1000 * i, end=1000 * i + 900, text=f"Line number {i} here") for i in range(30)]
    tracks = []
    for i, title in enumerate(["English", "English (SDH)", "CC"]):
        subs.save(str(d / f"{i}.ass"))
        tracks.append({"ok": True, "title": title, "file": f"{i}.ass", "index": i, "codec": "ass"})
    (d / "meta.json").write_text(json.dumps({"tracks": tracks}))
    got = e2e.translation_tracks(rt, pysubs2, str(tmp_path), "/m/Show/ep", "completely different words " * 40)
    assert [t.title for t in got] == ["English"]
