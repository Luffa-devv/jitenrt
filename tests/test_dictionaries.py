from __future__ import annotations

import json
import zipfile

from jitenrt.dictionaries import (
    DictionaryDatabase,
    _glossary_parts,
    _glossary_strings,
    _order_lookup_entries,
)
from jitenrt.models import DictionaryEntry, Example, WordForm


def make_dictionary(path):
    index = {"title": "Test Dictionary", "revision": "2026-07-18", "format": 3}
    bank = [
        ["食べる", "たべる", "", "v1", 10, ["to eat", {"type": "structured-content", "content": "to consume"}], 1, "common"],
        ["書く", "かく", "", "v5k", 8, ["to write"], 2, "common"],
        ["高い", "たかい", "", "adj-i", 7, ["high; expensive"], 3, "common"],
    ]
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("index.json", json.dumps(index, ensure_ascii=False))
        bundle.writestr("term_bank_1.json", json.dumps(bank, ensure_ascii=False))


def make_kanji_dictionary(path):
    index = {"title": "Test Kanji Dictionary", "revision": "2026-07-19", "format": 3}
    bank = [
        [
            "版",
            "ハン バン",
            "いた",
            "jouyou common",
            ["printing block", "edition"],
            {"strokes": "8", "grade": "5"},
        ],
        ["亜", "ア", "", "jouyou", ["Asia", "sub-"], {"strokes": "7"}],
    ]
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr("index.json", json.dumps(index, ensure_ascii=False))
        bundle.writestr("kanji_bank.json", json.dumps(bank, ensure_ascii=False))


def test_yomitan_import_lookup_and_deinflection(tmp_path):
    archive = tmp_path / "test.zip"
    make_dictionary(archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    installed = database.import_yomitan(archive)
    assert installed.title == "Test Dictionary"
    assert installed.entry_count == 3

    exact = database.lookup("今日は高いです", 3)
    assert exact.matched == "高い"
    assert exact.entries[0].reading == "たかい"

    polite = database.lookup("食べました。", 0)
    assert polite.matched == "食べる"
    assert polite.deinflected is True
    assert "to eat" in polite.entries[0].definitions

    godan = database.lookup("書きました", 0)
    assert godan.matched == "書く"


def make_name_and_word_dictionaries(directory):
    """A name bank holding 魚の (a place), and a word bank holding 魚."""

    names = directory / "names.zip"
    with zipfile.ZipFile(names, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "JMnedict", "revision": "2026-07-18", "format": 3}),
        )
        bundle.writestr(
            "term_bank_1.json",
            json.dumps(
                [["魚の", "うおの", "place", "", 1, ["Uono"], 1, "place"]],
                ensure_ascii=False,
            ),
        )
    words = directory / "words.zip"
    with zipfile.ZipFile(words, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Jitendex.org", "revision": "2026-07-09", "format": 3}),
        )
        bundle.writestr(
            "term_bank_1.json",
            json.dumps(
                [["魚", "さかな", "noun", "", 10, ["fish"], 2, "noun"]],
                ensure_ascii=False,
            ),
        )
    return names, words


def test_a_name_only_match_also_offers_the_shorter_ordinary_word(tmp_path):
    """魚の is a place; hovering 魚 in 魚のように must still reach the fish."""

    names, words = make_name_and_word_dictionaries(tmp_path)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(names)
    database.import_yomitan(words)

    result = database.lookup("魚のように、間違った場所", 0)

    # The name still wins the match, so the highlight is unchanged.
    assert result.source == "魚の"
    assert result.consumed == 2
    readings = [entry.expression for entry in result.entries]
    assert readings == ["魚の", "魚"], "the shorter word belongs under the name"
    assert "fish" in result.entries[1].definitions


def test_an_ordinary_match_is_not_padded_with_shorter_ones(tmp_path):
    """Only a name-only match looks further; everything else is untouched."""

    names, words = make_name_and_word_dictionaries(tmp_path)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(names)
    database.import_yomitan(words)

    result = database.lookup("魚を食べる", 0)

    assert result.source == "魚"
    assert [entry.expression for entry in result.entries] == ["魚"]


def test_an_ellipsis_before_the_pointer_does_not_move_the_lookup(tmp_path):
    """NFKC spells … as ..., which must not shift later positions."""

    archive = tmp_path / "words.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Jitendex.org", "revision": "2026-07-09", "format": 3}),
        )
        bundle.writestr(
            "term_bank_1.json",
            json.dumps(
                [["本当", "ほんとう", "noun", "", 10, ["truth; reality"], 1, "noun"]],
                ensure_ascii=False,
            ),
        )
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(archive)

    text = "答えは……本当にある。"
    result = database.lookup(text, text.index("本"))

    assert result.source == "本当"
    assert result.consumed == 2


def make_misread_dictionary(directory):
    archive = directory / "words.zip"
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Jitendex.org", "revision": "2026-07-09", "format": 3}),
        )
        bundle.writestr(
            "term_bank_1.json",
            json.dumps(
                [
                    ["迂遠", "うえん", "adj-na", "", 5, ["roundabout"], 1, "adj-na"],
                    ["暗喩", "あんゆ", "noun", "", 5, ["metaphor"], 2, "noun"],
                    ["暗号", "あんごう", "noun", "", 5, ["code; cipher"], 3, "noun"],
                ],
                ensure_ascii=False,
            ),
        )
    database = DictionaryDatabase(directory / "dictionary.sqlite3")
    database.import_yomitan(archive)
    return database


def runner_ups(text, **positions):
    slots = [()] * len(text)
    for index, candidates in positions.items():
        slots[int(index.lstrip("p"))] = tuple(candidates)
    return tuple(slots)


def test_a_misread_first_kanji_offers_the_word_it_should_have_been(tmp_path):
    database = make_misread_dictionary(tmp_path)
    text = "辻遠な表現"
    primary = database.lookup(text, 0)

    offered = database.alternative_readings(
        text, 0, runner_ups(text, p0=[("迂", 0.30)]), primary, 5
    )

    assert [reading.source for reading in offered] == ["迂遠"]
    assert offered[0].entry.reading == "うえん"
    assert offered[0].probability == 0.30


def test_a_misread_second_kanji_is_reached_from_the_first(tmp_path):
    """暗縮: hovering 暗 must still offer 暗喩, though the swap is at 縮."""

    database = make_misread_dictionary(tmp_path)
    text = "暗縮かと"
    primary = database.lookup(text, 0)

    offered = database.alternative_readings(
        text, 0, runner_ups(text, p1=[("喩", 0.25), ("号", 0.04)]), primary, 5
    )

    assert [reading.source for reading in offered] == ["暗喩", "暗号"], "most likely first"


def test_the_limit_caps_the_alternatives_offered(tmp_path):
    database = make_misread_dictionary(tmp_path)
    text = "暗縮かと"
    alternatives = runner_ups(text, p1=[("喩", 0.25), ("号", 0.04)])
    primary = database.lookup(text, 0)

    assert len(database.alternative_readings(text, 0, alternatives, primary, 1)) == 1
    assert database.alternative_readings(text, 0, alternatives, primary, 0) == ()


def test_a_swap_that_spells_nothing_is_not_offered(tmp_path):
    database = make_misread_dictionary(tmp_path)
    text = "辻遠な"
    primary = database.lookup(text, 0)

    offered = database.alternative_readings(
        text, 0, runner_ups(text, p0=[("近", 0.30)]), primary, 5
    )

    assert offered == ()


def test_pure_kanji_bank_imports_readings_meanings_tags_and_stats(tmp_path):
    archive = tmp_path / "kanji.zip"
    make_kanji_dictionary(archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")

    installed = database.import_yomitan(archive)
    result = database.lookup("版", 0)

    assert installed.title == "Test Kanji Dictionary"
    assert installed.entry_count == 2
    assert result.found is True
    assert result.matched == "版"
    entry = result.entries[0]
    assert entry.reading == "音: ハン バン　訓: いた"
    assert entry.definitions[:2] == ("printing block", "edition")
    assert "strokes: 8" in entry.definitions[-1]
    assert "grade: 5" in entry.definitions[-1]
    assert entry.tags == ("kanji", "jouyou", "common")


def test_kanji_bank_import_reports_bank_and_entry_progress(tmp_path):
    archive = tmp_path / "kanji.zip"
    make_kanji_dictionary(archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    progress = []

    database.import_yomitan(archive, progress_callback=progress.append)

    complete = progress[-1]
    assert complete.phase == "complete"
    assert complete.bank_count == 1
    assert complete.processed_entries == 2
    assert complete.stored_entries == 2


def test_remove_dictionary_deletes_only_selected_dictionary_and_its_entries(tmp_path):
    term_archive = tmp_path / "terms.zip"
    kanji_archive = tmp_path / "kanji.zip"
    make_dictionary(term_archive)
    make_kanji_dictionary(kanji_archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    term_dictionary = database.import_yomitan(term_archive)
    kanji_dictionary = database.import_yomitan(kanji_archive)

    removed = database.remove_dictionary(kanji_dictionary.id)

    assert removed == kanji_dictionary
    assert database.list_dictionaries() == (term_dictionary,)
    assert database.lookup("版").found is False
    assert database.lookup("食べる").found is True


def test_import_reports_hash_bank_entry_and_completion_statistics(tmp_path):
    archive = tmp_path / "test.zip"
    make_dictionary(archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    progress = []

    installed = database.import_yomitan(archive, progress_callback=progress.append)

    assert installed.entry_count == 3
    assert progress[0].phase == "hashing"
    assert any(item.phase == "metadata" for item in progress)
    complete = progress[-1]
    assert complete.phase == "complete"
    assert complete.action == "imported"
    assert complete.bank_count == 1
    assert complete.processed_entries == 3
    assert complete.stored_entries == 3
    assert complete.skipped_entries == 0
    assert complete.elapsed >= 0


def test_reimport_is_idempotent(tmp_path):
    archive = tmp_path / "test.zip"
    make_dictionary(archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    first = database.import_yomitan(archive)
    progress = []
    second = database.import_yomitan(archive, progress_callback=progress.append)
    assert first.id == second.id
    assert len(database.list_dictionaries()) == 1
    assert progress[-1].phase == "unchanged"
    assert progress[-1].action == "unchanged"
    assert progress[-1].stored_entries == 3


def test_structured_glossary_flattening():
    assert _glossary_strings(
        ["plain", {"type": "structured-content", "content": ["nested", {"text": "text"}]}]
    ) == ("plain", "nested text")


def test_structured_glossary_preserves_blocks_without_inline_furigana():
    glossary = {
        "type": "structured-content",
        "content": [
            {"tag": "div", "content": "noun"},
            {
                "tag": "div",
                "content": [
                    {"tag": "ruby", "content": ["書", {"tag": "rt", "content": "しょ"}]},
                    "物を読む。",
                ],
            },
            {"tag": "div", "content": "Read a book."},
        ],
    }

    assert _glossary_strings([glossary]) == ("noun\n書物を読む。\nRead a book.",)


def test_jitendex_structured_tags_are_preserved_outside_definitions(tmp_path):
    glossary = {
        "type": "structured-content",
        "content": [
            {
                "tag": "div",
                "data": {"content": "sense-group"},
                "content": [
                    {
                        "tag": "span",
                        "data": {
                            "class": "tag",
                            "code": "n",
                            "content": "part-of-speech-info",
                        },
                        "content": "noun",
                    },
                    {
                        "tag": "span",
                        "data": {
                            "class": "tag",
                            "code": "vs",
                            "content": "part-of-speech-info",
                        },
                        "content": "suru",
                    },
                    {
                        "tag": "span",
                        "data": {
                            "class": "tag",
                            "code": "vi",
                            "content": "part-of-speech-info",
                        },
                        "content": "intransitive",
                    },
                    {
                        "tag": "span",
                        "data": {"class": "tag", "content": "misc-info"},
                        "content": "usually kana",
                    },
                    {
                        "tag": "ul",
                        "data": {"content": "glossary"},
                        "content": [
                            {"tag": "li", "content": "sympathy"},
                            {"tag": "li", "content": "empathy"},
                        ],
                    },
                ],
            }
        ],
    }
    definitions, tags = _glossary_parts([glossary])

    assert definitions == ("sympathy\nempathy",)
    assert tags == ("noun", "suru", "intransitive", "usually kana")

    archive = tmp_path / "structured.zip"
    index = {"title": "Structured Dictionary", "revision": "1", "format": 3}
    bank = [["共感", "きょうかん", "★", "", 10, [glossary], 1, ""]]
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr("index.json", json.dumps(index, ensure_ascii=False))
        bundle.writestr("term_bank_1.json", json.dumps(bank, ensure_ascii=False))

    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(archive)
    entry = database.lookup("共感").entries[0]

    assert entry.tags == ("noun", "suru", "intransitive", "usually kana", "★")
    # Structured content lists glosses individually, so they stay individual
    # rather than being fused into one newline-joined definition.
    assert entry.definitions == ("sympathy", "empathy")
    assert len(entry.senses) == 1
    assert entry.senses[0].glosses == ("sympathy", "empathy")
    assert entry.senses[0].tags == ("noun", "suru", "intransitive", "usually kana")


def test_lookup_orders_general_then_kanji_then_names_when_general_exists():
    entries = (
        DictionaryEntry("照", "しょう", ("given name",), "JMnedict", ("given",)),
        DictionaryEntry("照", "音: ショウ", ("shine",), "JPDB Kanji", ("kanji",)),
        DictionaryEntry("照", "しょう", ("to illuminate",), "Jitendex.org", ("noun",)),
    )

    ordered = _order_lookup_entries(entries)

    assert [entry.dictionary for entry in ordered] == [
        "Jitendex.org",
        "JPDB Kanji",
        "JMnedict",
    ]


def test_lookup_orders_names_before_kanji_when_no_general_entry_exists():
    entries = (
        DictionaryEntry("浴", "音: ヨク", ("bathe",), "JPDB Kanji", ("kanji",)),
        DictionaryEntry("浴", "あゆみ", ("given name",), "JMnedict", ("given",)),
    )

    ordered = _order_lookup_entries(entries)

    assert [entry.dictionary for entry in ordered] == ["JMnedict", "JPDB Kanji"]


def test_bilingual_dictionary_role_wins_even_for_a_name_tagged_entry():
    entries = (
        DictionaryEntry("明", "あきら", ("given name",), "JMnedict", ("given",)),
        DictionaryEntry("明", "あきら", ("bright",), "Jitendex.org", ("given",)),
    )

    ordered = _order_lookup_entries(entries)

    assert [entry.dictionary for entry in ordered] == ["Jitendex.org", "JMnedict"]


def test_structured_sections_survive_import_and_lookup(tmp_path):
    """The whole point of format 6: sections stay separated end to end."""

    def tag(code, text):
        return {
            "tag": "span",
            "data": {"class": "tag", "content": code},
            "content": text,
        }

    glossary = {
        "type": "structured-content",
        "content": [
            {
                "tag": "ul",
                "data": {"content": "sense-groups"},
                "content": [
                    {
                        "tag": "li",
                        "data": {"content": "sense-group"},
                        "content": [
                            tag("part-of-speech-info", "noun"),
                            {
                                "tag": "div",
                                "data": {"content": "sense"},
                                "content": [
                                    {
                                        "tag": "ul",
                                        "data": {"content": "glossary"},
                                        "content": [
                                            {"tag": "li", "content": "black and white"}
                                        ],
                                    },
                                    {
                                        "tag": "div",
                                        "data": {"content": "example-sentence"},
                                        "content": [
                                            {
                                                "tag": "div",
                                                "data": {
                                                    "content": "example-sentence-a"
                                                },
                                                "content": [
                                                    {
                                                        "tag": "span",
                                                        "data": {
                                                            "content": "example-keyword"
                                                        },
                                                        "content": "白黒",
                                                    },
                                                    "の熊。",
                                                ],
                                            },
                                            {
                                                "tag": "div",
                                                "data": {
                                                    "content": "example-sentence-b"
                                                },
                                                "content": "A black and white bear.[1]",
                                            },
                                        ],
                                    },
                                ],
                            },
                        ],
                    },
                    {
                        "tag": "li",
                        "data": {"content": "sense-group"},
                        "content": [
                            tag("part-of-speech-info", "adverb"),
                            {
                                "tag": "div",
                                "data": {"content": "sense"},
                                "content": {
                                    "tag": "ul",
                                    "data": {"content": "glossary"},
                                    "content": [
                                        {"tag": "li", "content": "good and evil"}
                                    ],
                                },
                            },
                        ],
                    },
                ],
            },
            {
                "tag": "div",
                "data": {"content": "forms"},
                "content": [
                    tag("forms-label", "forms"),
                    {
                        "tag": "table",
                        "content": [
                            {
                                "tag": "tr",
                                "data": {"content": "forms-header-row"},
                                "content": [
                                    {"tag": "th"},
                                    {"tag": "th", "content": "白黒"},
                                ],
                            },
                            {
                                "tag": "tr",
                                "content": [
                                    {"tag": "th", "content": "しろくろ"},
                                    {"tag": "td", "data": {"class": "form-valid"}},
                                ],
                            },
                            {
                                "tag": "tr",
                                "content": [
                                    {"tag": "th", "content": "しらくろ"},
                                    {"tag": "td", "data": {"class": "form-irr"}},
                                ],
                            },
                        ],
                    },
                ],
            },
            {
                "tag": "div",
                "data": {"content": "attribution"},
                "content": [
                    {"tag": "a", "content": "JMdict"},
                    " | Tatoeba ",
                    {"tag": "a", "content": "[1]"},
                ],
            },
        ],
    }

    archive = tmp_path / "sections.zip"
    bank = [["白黒", "しろくろ", "★", "", 10, [glossary], 1, ""]]
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Sections", "revision": "1", "format": 3}),
        )
        bundle.writestr("term_bank_1.json", json.dumps(bank, ensure_ascii=False))

    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(archive)
    entry = database.lookup("白黒").entries[0]

    assert entry.definitions == ("black and white", "good and evil")
    assert len(entry.senses) == 2
    assert entry.senses[0].glosses == ("black and white",)
    assert entry.senses[0].tags == ("noun",)
    # Footnote markers are links back to Tatoeba and read as noise once flat.
    assert entry.senses[0].examples == (
        Example("白黒の熊。", "A black and white bear.", "白黒"),
    )
    assert entry.senses[1].glosses == ("good and evil",)
    assert entry.senses[1].tags == ("adverb",)
    assert entry.forms == (
        WordForm("白黒", ""),
        WordForm("しろくろ", ""),
        WordForm("しらくろ", "irregular"),
    )
    assert entry.attribution == "JMdict · Tatoeba"
    # The forms table's own label is a heading, not a property of the headword.
    assert "forms" not in entry.tags


def test_multi_word_tags_joined_by_a_non_breaking_space_stay_whole(tmp_path):
    """Jitendex writes "irregular form" as one tag; splitting it made two."""

    archive = tmp_path / "tags.zip"
    bank = [["意味深", "いみぶか", "irregular form", "", 1, ["meaningful"], 1, "★"]]
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "index.json", json.dumps({"title": "Tags", "revision": "1", "format": 3})
        )
        bundle.writestr("term_bank_1.json", json.dumps(bank, ensure_ascii=False))

    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(archive)

    assert database.lookup("意味深").entries[0].tags == ("irregular form", "★")


def make_redirect_dictionary(path):
    """A dictionary with the pointer-only entries Jitendex really contains."""

    bank = [
        # The entry that actually defines the word.
        ["染み付く", "しみつく", "", "v5k", 10, ["to permeate", "to cling to"], 1, ""],
        # A rare spelling that only points at it, and stores no reading.
        ["沁みつく", "", "", "", 1, ["⟶染み付く"], 2, ""],
        # A pointer to a headword already on the card - pure noise.
        ["染み付く", "しみつく", "old kanji form", "", 1, ["⟶染み付く"], 3, ""],
        # A pointer whose own reading is worth keeping.
        ["鏡", "かがみ", "", "", 5, ["⟶鑑"], 4, ""],
        ["鑑", "かんがみ", "", "", 5, ["model", "paragon"], 5, ""],
        # A pointer at a pointer: one hop only, so this stays as it is.
        ["甲", "こう", "", "", 1, ["⟶乙"], 6, ""],
        ["乙", "おつ", "", "", 1, ["⟶丙"], 7, ""],
    ]
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Redirects", "revision": "1", "format": 3}),
        )
        bundle.writestr("term_bank_1.json", json.dumps(bank, ensure_ascii=False))


def redirect_database(tmp_path):
    archive = tmp_path / "redirects.zip"
    make_redirect_dictionary(archive)
    database = DictionaryDatabase(tmp_path / "dictionary.sqlite3")
    database.import_yomitan(archive)
    return database


def test_a_pointer_only_entry_takes_the_meaning_it_points_at(tmp_path):
    """An arrow and a headword answers nothing for a reader mid-sentence."""

    entry = redirect_database(tmp_path).lookup("沁みつく").entries[0]

    assert entry.expression == "沁みつく"
    assert entry.redirect == "染み付く"
    assert entry.definitions == ("to permeate", "to cling to")


def test_a_resolved_pointer_inherits_the_reading_it_had_none_of(tmp_path):
    """Without this the headword renders with no furigana above it."""

    entry = redirect_database(tmp_path).lookup("沁みつく").entries[0]

    assert entry.reading == "しみつく"


def test_a_resolved_pointer_keeps_a_reading_of_its_own(tmp_path):
    """かがみ is the reading that was hovered; 鑑's would be the wrong one."""

    entry = next(
        item
        for item in redirect_database(tmp_path).lookup("鏡").entries
        if item.redirect
    )

    assert entry.reading == "かがみ"
    assert entry.definitions == ("model", "paragon")


def test_a_pointer_to_an_entry_already_shown_is_dropped(tmp_path):
    """Repeating a headword that is already on the card is pure noise."""

    entries = redirect_database(tmp_path).lookup("染み付く").entries

    assert [entry.definitions for entry in entries] == [("to permeate", "to cling to")]
    assert all("⟶" not in gloss for entry in entries for gloss in entry.definitions)


def test_a_pointer_at_another_pointer_is_left_alone(tmp_path):
    """One hop only, so a chain in the data cannot spin the lookup."""

    entry = redirect_database(tmp_path).lookup("甲").entries[0]

    assert entry.redirect == ""
    assert entry.definitions == ("⟶乙",)
