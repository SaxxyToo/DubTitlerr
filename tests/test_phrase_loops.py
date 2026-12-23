"""A phrase the transcriber got stuck on is kept once, before cards are built (#628)."""

from dubtitlerr.pipeline import hallucination as h


def _words(text, start=0.0, step=0.3):
    return [
        {"text": f" {t}", "start": round(start + i * step, 3), "end": round(start + i * step + 0.25, 3), "prob": 0.9}
        for i, t in enumerate(text.split())
    ]


def _text(words):
    return "".join(w["text"] for w in words).strip()


def test_a_stuck_phrase_is_kept_once_with_its_own_timing():
    words = _words("They shout. " + "Open the gate! " * 32 + "Please, help me.")
    out, loops = h.collapse_phrase_loops(words)
    assert _text(out) == "They shout. Open the gate! Please, help me."
    assert out[2]["start"] == words[2]["start"] and out[-1] == words[-1]
    assert [(x["phrase"], x["repeats"]) for x in loops] == [("open the gate", 32)]


def test_case_and_punctuation_do_not_hide_a_loop():
    out, loops = h.collapse_phrase_loops(_words("Shut up! shut up, Shut UP. " * 5))
    assert _text(out) == "Shut up!" and loops[0]["repeats"] == 15


def test_a_loop_cut_off_mid_phrase_leaves_no_fragment():
    out, _ = h.collapse_phrase_loops(_words("open the gate " * 12 + "open the"))
    assert _text(out) == "open the gate"


def test_a_loop_that_starts_mid_phrase_keeps_whole_sentences():
    out, _ = h.collapse_phrase_loops(_words("Help me. " + "Save me. " * 12))
    assert _text(out) == "Help me. Save me."


def test_real_repeats_stay():
    for n in (3, 7, h.PHRASE_LOOP_REPEATS - 1):
        words = _words("Mister Bram! " * n)
        assert h.collapse_phrase_loops(words) == (words, [])


def test_one_repeated_word_is_left_to_the_other_rules():
    for text in ("no " * 40, "ha ha " * 20):
        words = _words(text)
        assert h.collapse_phrase_loops(words) == (words, [])


def test_two_loops_in_a_row_and_no_mutation():
    words = _words("go home " * 10 + "come back here " * 11)
    before = [dict(w) for w in words]
    out, loops = h.collapse_phrase_loops(words)
    assert _text(out) == "go home come back here" and len(loops) == 2
    assert words == before


def test_empty_and_wordless_entries_are_safe():
    assert h.collapse_phrase_loops([]) == ([], [])
    dots = [{"text": " ..."}] * 60
    assert h.collapse_phrase_loops(dots) == (dots, [])


def test_the_counters_say_what_was_cut():
    class Rec:
        def __init__(self):
            self.seen = {}

        def count(self, name, n=1):
            self.seen[name] = self.seen.get(name, 0) + n

    rec = Rec()
    h.collapse_phrase_loops(_words("open the gate " * 10), rec=rec)
    assert rec.seen == {"phrase_loops_collapsed": 1, "phrase_loop_words_dropped": 27}
