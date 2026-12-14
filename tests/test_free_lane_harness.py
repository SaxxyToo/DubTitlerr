"""The free-lane harness measures the thing the shipped features were justified by.

`docs/free-lane/*` quotes rows from `tools/free_lane/` as evidence for batching, reference
scoping and the fallback chain. A defect in the harness is therefore a defect in the record,
and these tests pin the three that mattered:

1. `parse_reply` called `len()` on the last `re.Match`, so any model that answered with a
   numbered list instead of a JSON array killed the whole sweep with a `TypeError`.
2. `parse_reply` mapped a JSON array positionally, ignoring the ``i`` each row carries. A
   reordered reply was scored against the wrong originals -- and production
   (`repair_batch.parse`) rejects that reply and falls back to per-line requests, so the tool
   was scoring a contract production does not accept.
3. Both sweeps called `accept_repair` without `prev_text`/`next_text`, silently disabling the
   two cue-flow continuation guards, so every admitted rate was an upper bound.

No network and no credentials: every test calls a pure function or a monkeypatched gate.
"""

import json

import pytest

import tools.free_lane.batch_sweep as bs
import tools.free_lane.free_sweep as fs
import tools.free_lane.report as rp

# --- parse_reply: placement by index, not by position ------------------------


def test_json_reply_is_placed_by_its_own_index_not_by_position():
    """A reordered array must land on the right originals: the old code took it as given."""
    reply = json.dumps(
        [
            {"i": 3, "line": "third line."},
            {"i": 1, "line": "first line."},
            {"i": 2, "line": "second line."},
        ]
    )
    assert bs.parse_reply(reply, 3) == ["first line.", "second line.", "third line."]


def test_json_reply_missing_an_index_is_a_parse_failure():
    """Production refuses the whole group and asks again per line; the bench must agree."""
    assert bs.parse_reply(json.dumps([{"i": 1, "line": "only one"}]), 2) is None


def test_json_reply_with_a_duplicate_index_is_a_parse_failure():
    reply = json.dumps([{"i": 1, "line": "a"}, {"i": 1, "line": "b"}])
    assert bs.parse_reply(reply, 2) is None


def test_json_reply_with_an_out_of_range_index_is_a_parse_failure():
    reply = json.dumps([{"i": 0, "line": "a"}, {"i": 1, "line": "b"}])
    assert bs.parse_reply(reply, 2) is None


def test_json_reply_of_bare_strings_is_a_parse_failure():
    """Production requires objects carrying ``i``; a bare string array would be discarded."""
    assert bs.parse_reply(json.dumps(["first.", "second."]), 2) is None


def test_a_leading_line_number_echoed_by_the_model_is_stripped():
    reply = json.dumps([{"i": 1, "line": "1 | Look out, Denji."}])
    assert bs.parse_reply(reply, 1) == ["Look out, Denji."]


def test_a_fenced_reply_is_accepted():
    reply = '```json\n[{"i": 1, "line": "Look out, Denji."}]\n```'
    assert bs.parse_reply(reply, 1) == ["Look out, Denji."]


# --- parse_reply: the numbered-list fallback --------------------------------


def test_numbered_plain_text_reply_no_longer_crashes_the_sweep():
    """Regression: `range(len(m))` on a re.Match raised TypeError and killed the run."""
    reply = "1. He died.\n2. I don't know.\n3. Run!"
    assert bs.parse_reply(reply, 3) == ["He died.", "I don't know.", "Run!"]


def test_numbered_plain_text_reply_missing_a_line_is_a_parse_failure():
    """A partial group has no honest answer for the gaps, so it cannot be scored per line."""
    assert bs.parse_reply("1. He died.\n3. Run!", 3) is None


def test_a_reply_with_no_numbers_at_all_is_a_parse_failure():
    assert bs.parse_reply("He died.\nRun!", 2) is None


def test_an_empty_reply_is_a_parse_failure():
    assert bs.parse_reply("", 2) is None


# --- the gate mirror --------------------------------------------------------


@pytest.mark.parametrize("mod", [bs, fs], ids=["batch_sweep", "free_sweep"])
def test_the_sweeps_hand_the_gate_the_cue_context_production_gives_it(mod, monkeypatch):
    """Without prev/next the two continuation guards can never fire (see the gate docstring)."""
    seen = {}

    def fake_accept(orig, new, ref, dur, gloss, prev_text=None, ref_role=None, next_text=None):
        seen.update(orig=orig, new=new, ref=ref, dur=dur, prev=prev_text, nxt=next_text)
        return True

    monkeypatch.setattr(mod.bf.repair, "accept_repair", fake_accept)
    assert mod.gate("raw line", "Raw line.", "ref line", 2.0, {"names": []}, "before", "after") is True
    assert seen == {
        "orig": "raw line",
        "new": "Raw line.",
        "ref": "ref line",
        "dur": 2.0,
        "prev": "before",
        "nxt": "after",
    }


# --- report.py denominators -------------------------------------------------

ROW = {"model": "test/model", "ep": "S01E01", "idx": 1, "orig": "He died", "out": "He died.", "latency_s": 1.0}


def _row(**over):
    r = dict(ROW, **over)
    return r


def test_ship_rate_excludes_rows_the_gate_never_judged(tmp_path, capsys):
    """A row without ``admitted`` (unknown card duration) is not a "did not ship" vote.

    Counting it as one halved the reported ship rate here and, in the real tables, made the
    single-line and batched runs incomparable.
    """
    rows = [
        _row(idx=1, admitted=True, inert=False),
        _row(idx=2),  # no duration -> free_sweep never ran the gate on it
    ]
    path = tmp_path / "rows.jsonl"
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    rp.main(str(path))
    out = capsys.readouterr().out
    assert "100.0%" in out, out  # 1 of 1 judged rows shipped, not 1 of 2
    assert " 1 " in out  # the gate column says one row was judged
