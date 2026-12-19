"""Simplified-Chinese reading: language setting, separate dictionaries, pinyin, OCR."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from jitenrt import cli
from jitenrt.cli import main
from jitenrt.config import Config
from jitenrt.dictionaries import DictionaryDatabase, archive_language, database_path
from jitenrt.pinyin import marked
from jitenrt.sentence import sentence_ends

CEDICT_ROWS = [
    ["你好", "ni3 hao3", "", "", 0, ["hello"], 1, ""],
    ["你", "ni3", "", "", 0, ["you"], 2, ""],
    ["我们", "wo3 men5", "", "", 0, ["we"], 3, ""],
    ["说", "shuo1", "", "", 0, ["to speak"], 4, ""],
    ["女人", "nu:3 ren2", "", "", 0, ["woman"], 5, ""],
    ["东西", "dong1 xi5", "", "", 0, ["thing"], 6, ""],
    ["学生", "xue2 sheng5", "", "", 0, ["student"], 7, ""],
    ["门口", "men2 kou3", "", "", 0, ["doorway"], 8, ""],
    ["明白", "ming2 bai5", "", "", 0, ["to understand"], 9, ""],
    ["等", "deng3", "", "", 0, ["to wait"], 10, ""],
    ["吃了", "chi1 le5", "", "", 0, ["ate"], 11, ""],
]
JMDICT_ROWS = [
    [word, reading, "", "", 0, [meaning], index, ""]
    for index, (word, reading, meaning) in enumerate(
        [
            ("学生", "がくせい", "student"), ("先生", "せんせい", "teacher"),
            ("食べる", "たべる", "to eat"), ("犬", "いぬ", "dog"), ("猫", "ねこ", "cat"),
            ("水", "みず", "water"), ("山", "やま", "mountain"), ("川", "かわ", "river"),
            ("花", "はな", "flower"), ("空", "そら", "sky"),
        ]
    )
]


def make_dictionary(path: Path, title: str, rows: list, index: dict | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr(
            "index.json", json.dumps({"title": title, "revision": "1", "format": 3, **(index or {})})
        )
        bundle.writestr("term_bank_1.json", json.dumps(rows, ensure_ascii=False))
    return path


@pytest.fixture(autouse=True)
def _own_data(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(cli, "service_running", lambda: False)


def test_tone_numbers_become_tone_marks():
    assert marked("ni3 hao3") == "nǐ hǎo"
    assert marked("nu:3 ren2") == "nǚ rén"
    assert marked("nv3") == "nǚ"
    assert marked("Bei3 jing1") == "Běi jīng"
    assert marked("gou3 liu2 dui4") == "gǒu liú duì"
    assert marked("xie4 xie5") == "xiè xie"
    # Already marked, or no vowel to mark, stays as it is.
    assert marked("nǐ hǎo") == "nǐ hǎo"
    assert marked("m2") == "m2"


def test_a_dictionary_tells_its_language_by_declaration_or_readings(tmp_path):
    chinese = make_dictionary(tmp_path / "cedict.zip", "Test CEDICT", CEDICT_ROWS)
    japanese = make_dictionary(tmp_path / "jmdict.zip", "Test JMdict", JMDICT_ROWS)
    declared = make_dictionary(tmp_path / "small.zip", "Small", CEDICT_ROWS[:2], {"sourceLanguage": "zh"})
    unknown = make_dictionary(tmp_path / "tiny.zip", "Tiny", CEDICT_ROWS[:2])

    assert archive_language(chinese) == "zh"
    assert archive_language(japanese) == "ja"
    assert archive_language(declared) == "zh"
    assert archive_language(unknown) is None


def test_each_language_keeps_its_own_dictionaries(tmp_path):
    assert database_path("ja").name == "dictionaries.sqlite3"
    assert database_path("zh").name == "dictionaries-zh.sqlite3"
    japanese = DictionaryDatabase(language="ja")
    chinese = DictionaryDatabase(language="zh")
    japanese.import_yomitan(make_dictionary(tmp_path / "jmdict.zip", "Test JMdict", JMDICT_ROWS))
    chinese.import_yomitan(make_dictionary(tmp_path / "cedict.zip", "Test CEDICT", CEDICT_ROWS))

    assert [entry.reading for entry in japanese.lookup("学生").entries] == ["がくせい"]
    assert [entry.reading for entry in chinese.lookup("学生").entries] == ["xué sheng"]


def test_chinese_lookup_takes_the_longest_word_without_japanese_inflection(tmp_path):
    chinese = DictionaryDatabase(language="zh")
    chinese.import_yomitan(make_dictionary(tmp_path / "cedict.zip", "Test CEDICT", CEDICT_ROWS))

    result = chinese.lookup("你好吗", 0)
    assert (result.source, result.entries[0].reading) == ("你好", "nǐ hǎo")
    assert not result.deinflected
    # Pinyin is never matched as if it were the text.
    assert chinese.lookup("ni", 0).entries == ()


def _chinese():
    assert main(["language", "zh"]) == 0


def test_choosing_chinese_explains_the_engine_and_lists_its_dictionaries(capsys):
    _chinese()
    output = capsys.readouterr().out

    assert "Chinese (simplified) selected." in output
    assert "MeikiOCR, your OCR engine for Japanese, does not read Chinese" in output
    assert "* paddle" in output
    assert "No Chinese (simplified) dictionaries imported." in output
    assert Config().get("language") == "zh"
    # The Japanese choice is kept for when Japanese is chosen again.
    assert Config().get("ocr.backend") == "meiki"


def test_choosing_japanese_again_restores_its_engines(capsys):
    _chinese()
    capsys.readouterr()
    assert main(["language", "jp"]) == 0
    output = capsys.readouterr().out

    assert "Japanese selected." in output
    assert "* meiki" in output and "[Recommended]" in output
    assert "No Japanese dictionaries imported." in output


def test_the_language_command_alone_shows_the_selection(capsys):
    assert main(["language"]) == 0
    output = capsys.readouterr().out
    assert "Language: Japanese" in output
    assert "OCR engines available for Japanese:" in output


def test_japanese_engines_are_refused_while_chinese_is_selected(capsys):
    _chinese()
    capsys.readouterr()

    assert main(["ocr-backend", "meiki"]) == 1
    assert "MeikiOCR does not read Chinese (simplified)" in capsys.readouterr().err
    assert main(["ocr-backend"]) == 0
    assert "* paddle" in capsys.readouterr().out


def test_a_dictionary_for_the_other_language_is_refused(tmp_path, capsys):
    cedict = make_dictionary(tmp_path / "cedict.zip", "Test CEDICT", CEDICT_ROWS)

    assert main(["dict-import", str(cedict)]) == 1
    assert "looks like a Chinese (simplified) dictionary, but Japanese is selected" in capsys.readouterr().err
    assert main(["dict-import-all", "--yes", str(cedict)]) == 1
    assert "language zh" in capsys.readouterr().out

    _chinese()
    assert main(["dict-import", str(cedict)]) == 0
    capsys.readouterr()
    assert main(["dict-list"]) == 0
    assert "Test CEDICT" in capsys.readouterr().out
    assert main(["language", "ja"]) == 0
    assert "Test CEDICT" not in capsys.readouterr().out


def test_anki_is_refused_for_chinese(capsys):
    _chinese()
    capsys.readouterr()

    assert main(["anki-setup"]) == 1
    assert "Anki cards are Japanese-only for now" in capsys.readouterr().err
    ok, detail = cli.anki_diagnostic(Config())
    assert ok and "not available for Chinese" in detail


def test_chinese_lines_are_kept_by_their_hanzi():
    from jitenrt.ocr import PaddleOcrBackend

    backend = PaddleOcrBackend.__new__(PaddleOcrBackend)
    backend.language = "zh"
    backend._confidence = 0.48
    backend._japanese_only = True
    backend._minimum_japanese_ratio = 0.5
    backend._minimum_japanese_characters = 2
    backend._japanese_confidence = 0.6
    backend._single_kanji_confidence = 0.8
    boxes = [
        [[0, 0], [300, 0], [300, 40], [0, 40]],
        [[0, 100], [300, 100], [300, 140], [0, 140]],
    ]
    import numpy as np

    regions = backend._regions(
        [np.asarray(box, dtype=np.float32) for box in boxes],
        [("我们这里说的东西", 0.9, False), ("HP 100/100", 0.9, False)],
    )
    assert [region.text for region in regions] == ["我们这里说的东西"]


def test_chinese_sentences_also_end_at_small_form_stops():
    assert sentence_ends("你好﹗我们走吧。", "zh") == [3, 8]
    assert sentence_ends("你好﹗我们走吧。", "ja") == [8]


def test_the_chinese_model_reads_rendered_simplified_text(tmp_path):
    pytest.importorskip("pponnxcr")
    from PIL import Image, ImageDraw, ImageFont

    from jitenrt.ocr import OcrEngine

    fonts = [
        Path(path)
        for path in (
            "/usr/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
            "/usr/local/share/fonts/google-noto-sans-cjk-fonts/NotoSansCJK-Regular.ttc",
        )
        if Path(path).is_file()
    ]
    if not fonts:
        pytest.skip("no Noto Sans CJK font to render with")
    # Index 2 of the collection is the simplified-Chinese face.
    font = ImageFont.truetype(str(fonts[0]), 40, index=2)
    image = Image.new("RGB", (1280, 200), (20, 20, 30))
    ImageDraw.Draw(image).text((60, 70), "我们这里说的东西，你真的明白吗？", font=font, fill=(240, 240, 240))
    config = Config(tmp_path / "config.json")
    config.set("language", "zh", save=False)

    regions = OcrEngine(config).recognize(image)
    assert [region.text for region in regions] == ["我们这里说的东西，你真的明白吗？"]
