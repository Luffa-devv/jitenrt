"""Common prose inflections through the whole path: deinflection, the stored
conjugation class, and lookup()'s validation."""

from __future__ import annotations

import json
import zipfile

import pytest

from jitenrt.dictionaries import DictionaryDatabase


# (expression, reading, class) - the class is Yomitan term-bank index 3.
ENTRIES = [
    ("食べる", "たべる", "v1"),
    ("読む", "よむ", "v5"),
    ("行く", "いく", "v5"),
    ("来る", "くる", "vk"),
    ("する", "する", "vs"),
    ("感じる", "かんじる", "v1"),
    ("走る", "はしる", "v5"),
    ("言う", "いう", "v5"),
    ("見る", "みる", "v1"),
    ("高い", "たかい", "adj-i"),
    ("嫌う", "きらう", "v5"),
    ("静か", "しずか", ""),
    ("牢獄", "ろうごく", ""),
    ("様々", "さまざま", ""),
]

# (surface, expected dictionary form)
COVERAGE = [
    ("食べさせられたくなかった", "食べる"),
    ("読ませて", "読む"),
    ("行かなければ", "行く"),
    ("来た", "来る"),
    ("来なかった", "来る"),
    ("してしまった", "する"),
    ("感じずに", "感じる"),
    ("食べちゃった", "食べる"),
    ("走ってる", "走る"),
    ("言わせておく", "言う"),
    ("見られたい", "見る"),
    ("高くなかった", "高い"),
    ("嫌われたくない", "嫌う"),
]


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    root = tmp_path_factory.mktemp("coverage")
    archive = root / "dictionary.zip"
    bank = [
        [expression, reading, "", rules, 0, [f"gloss for {expression}"], index, ""]
        for index, (expression, reading, rules) in enumerate(ENTRIES)
    ]
    with zipfile.ZipFile(archive, "w") as bundle:
        bundle.writestr(
            "index.json",
            json.dumps({"title": "Coverage", "revision": "1", "format": 3}),
        )
        bundle.writestr("term_bank_1.json", json.dumps(bank, ensure_ascii=False))
    database = DictionaryDatabase(root / "dictionaries.sqlite3")
    database.import_yomitan(archive)
    return database


@pytest.mark.parametrize("surface,expected", COVERAGE)
def test_prose_inflections_resolve(database, surface, expected):
    assert database.lookup(surface, 0).matched == expected


def test_words_that_do_not_conjugate_still_resolve(database):
    """Undeinflected candidates need no class, or nouns would stop resolving."""

    for word in ("静か", "牢獄", "様々"):
        result = database.lookup(word, 0)
        assert result.matched == word
        assert result.found
        assert result.deinflected is False


def test_a_deinflection_cannot_land_on_an_unclassed_entry(database):
    """静か has no class, so no transformation may produce it."""

    from jitenrt.deinflect import deinflect
    from jitenrt.dictionaries import _entries_permitting
    from jitenrt.models import DictionaryEntry

    unclassed = (DictionaryEntry("静か", "しずか", ("quiet",), "Coverage"),)
    inflected = next(
        candidate for candidate in deinflect("読ませて") if candidate.reasons
    )
    assert _entries_permitting(inflected, unclassed) == ()


def test_the_stored_class_survives_a_round_trip(database):
    entries = database._entries_for("読む")
    assert entries
    assert entries[0].rules == "v5"
