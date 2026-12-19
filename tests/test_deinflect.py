from __future__ import annotations

from jitenrt.deinflect import deinflect


def terms(value: str) -> set[str]:
    return {candidate.term for candidate in deinflect(value)}


def test_ichidan_polite_past():
    assert "食べる" in terms("食べました")


def test_godan_polite_past():
    assert "書く" in terms("書きました")
    assert "読む" in terms("読みました")


def test_i_adjective_past():
    assert "高い" in terms("高かった")


def test_godan_passive_recovers_the_dictionary_form():
    """蔑まれる is 蔑む, not 蔑まる."""

    assert "蔑む" in terms("蔑まれる")
    assert "読む" in terms("読まれる")
    assert "書く" in terms("書かれる")
    assert "呼ぶ" in terms("呼ばれる")


def test_godan_passive_carries_a_class_the_verb_can_satisfy():
    """The passive analysis claims a godan verb, so only a godan entry accepts it."""

    from jitenrt.deinflect import _conditions_match, entry_conditions

    passive = [
        candidate for candidate in deinflect("蔑まれる") if candidate.term == "蔑む"
    ]
    assert passive
    assert any(
        _conditions_match(candidate.conditions, entry_conditions("v5"))
        for candidate in passive
    )
    # ...and cannot be satisfied by a word that does not conjugate.
    assert not any(
        _conditions_match(candidate.conditions, entry_conditions(""))
        and candidate.conditions
        for candidate in passive
    )


def test_continuative_stems_reach_the_dictionary_form():
    """Prose chains clauses with continuative stems - they must resolve."""

    assert "貶める" in terms("貶められ")
    assert "蔑む" in terms("蔑まれ")
    assert "走る" in terms("走り")
    assert "話す" in terms("話し")
    assert "食べる" in terms("食べ")


def test_continuative_does_not_disturb_finished_forms():
    assert "軋む" in terms("軋んだ")
    assert "食べる" in terms("食べました")



def test_adverbial_and_nominalised_adjectives_resolve():
    """寒々しく and 毒々しさ previously reached only their first kanji."""

    assert "毒々しい" in terms("毒々しさ")
    assert "寒々しい" in terms("寒々しく")
    assert "美しい" in terms("美しく")
    assert "優しい" in terms("優しさ")


def test_verbs_ending_in_ku_are_not_hijacked():
    """The bare ("く", "い") rule must not outrank the word itself."""

    for verb in ("書く", "行く", "歩く"):
        assert terms(verb) and next(iter(deinflect(verb))).term == verb
