"""Readings for a card's sentence (furigana.py)."""

from __future__ import annotations

import pytest

from jitenrt import furigana
from jitenrt.furigana import Ruby, align, hiragana, readings


def test_katakana_readings_become_hiragana():
    assert hiragana("ホウシュウ") == "ほうしゅう"
    assert hiragana("ヴァルキリー") == "ゔぁるきりー"


def test_kana_between_kanji_is_not_read_twice():
    assert align("受け取っ", "ウケトッ") == [Ruby(0, 1, "う"), Ruby(2, 3, "と")]
    assert align("お礼", "オレイ") == [Ruby(1, 2, "れい")]
    assert align("報酬", "ホウシュウ") == [Ruby(0, 2, "ほうしゅう")]
    assert align("その", "ソノ") == []


def test_a_reading_that_cannot_be_split_covers_the_whole_word():
    # 為る written with kana the reading does not hold.
    assert align("為れ", "スル") == [Ruby(0, 2, "する")]


def test_ka_in_ikkagetsu_belongs_to_its_kanji():
    assert align("ヶ月", "カゲツ") == [Ruby(0, 2, "かげつ")]


def test_words_are_read_as_used_in_the_sentence():
    pytest.importorskip("fugashi")
    pytest.importorskip("unidic_lite")
    text = "今日は報酬を受け取った。"
    found = [(text[ruby.start:ruby.end], ruby.reading) for ruby in readings(text)]
    assert found == [("今日", "きょう"), ("報酬", "ほうしゅう"), ("受", "う"), ("取", "と")]


def test_without_an_analyzer_there_are_no_readings(monkeypatch):
    monkeypatch.setattr(furigana, "_tagger", None)
    monkeypatch.setattr(furigana, "_unavailable", True)
    assert readings("今日は") == []
