"""mine_text's mid-sentence test must judge position in the sentence, not in the filtered list.

The old loop did ``for i, w in enumerate(words)`` where ``words`` was only the matches of the
>=3-char candidate regex, so a name whose only predecessors were short words ("My", "Oh",
"Yo") or a split abbreviation read as sentence-initial and was skipped entirely -- unmineable
however often it recurred in that pattern.
"""

from dubtitlerr.glossary import mine_glossary


def test_a_name_preceded_only_by_a_short_word_is_midsentence():
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text("My Zoro left. Oh Zoro, wait. Yo Zoro!", bare, poss, mid)
    assert bare == {"Zoro": 3}
    assert mid == {"Zoro"}


def test_a_name_at_the_start_of_a_quoted_sentence_is_still_sentence_initial():
    bare, poss, mid = {}, {}, set()
    mine_glossary.mine_text('"Zoro drew his blade."', bare, poss, mid)
    assert bare == {"Zoro": 1}
    assert mid == set()
