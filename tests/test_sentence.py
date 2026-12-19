"""Sentence assembly for Anki cards (sentence.py), on region layouts recognised
from real frames."""

from __future__ import annotations

import pytest
from real_frames import frame_path, frame_text

from jitenrt.models import Point, TextRegion
from jitenrt.sentence import block_of, sentence_at, sentence_ends


def region(text, box, ink=None):
    left, top, right, bottom = box
    return TextRegion(
        polygon=(Point(left, top), Point(right, top), Point(right, bottom), Point(left, bottom)),
        text=text,
        confidence=0.9,
        ink_bounds=ink,
    )


# A name plate 1.08 line heights above centred dialogue that wraps onto a short line.
NAME_PLATE_ABOVE = [
    region("ハルカゼ", (1200, 1089, 1359, 1123), (1200, 1092, 1359, 1122)),
    region(
        "調査関連の活動中は、警察機関もレスキュー隊も、専用の無線機器を使用しますね。"
        "ドローンのような偵察型の機材に限らず、仲間の力",
        (301, 1167, 2258, 1203), (301, 1171, 2258, 1199),
    ),
    region("を頼りにすることもあります。", (1054, 1213, 1486, 1245), (1054, 1215, 1486, 1242)),
]

# A name, a title, and a small tag just above the dialogue.
TAGS_ABOVE = [
    region("ヴァレンティ", (1154, 1088, 1395, 1125), (1154, 1088, 1395, 1125)),
    region("港湾管理局」局長", (1463, 1095, 1669, 1124), (1463, 1097, 1669, 1124)),
    region("倉庫", (867, 1164, 922, 1191), (867, 1165, 922, 1191)),
    region("「ミナミノ諸島」の『定期船」も、ちゃんと時刻表どおりに来るのか。", (779, 1202, 1780, 1237), (779, 1202, 1780, 1237)),
]

# A kana-only continuation: its ink is much shorter than the line above, its box isn't.
KANA_TAIL = [
    region("我々は各エリアの気温と風速の変化量を観測することで、リアルタイムに対応している", (654, 1265, 1906, 1302), (654, 1265, 1906, 1302)),
    region("のです。", (1214, 1313, 1323, 1341), (1214, 1316, 1323, 1341)),
]

# Wrapped lines 1.07 line heights apart with furigana between, paragraphs apart.
VN_FURIGANA = [
    region("ちゅうふく", (990, 316, 1087, 339), (990, 319, 1087, 338)),
    region("祖父の家は丘の中腹にあった。", (647, 341, 1316, 391), (647, 342, 1316, 391)),
    region("まわりは静かな田畑だけ。", (649, 503, 1212, 554), (649, 503, 1212, 554)),
    region("おさななじ", (1010, 560, 1123, 583), (1010, 562, 1123, 582)),
    region("おとなりに住む幼馴染みなんているはずもなく、駅まで通", (647, 580, 1937, 634), (647, 586, 1937, 633)),
    region("うのも、買い物に行くのも本当に大変な土地だった。", (605, 664, 1759, 715), (605, 667, 1759, 714)),
]

# Lines broken by the author, one of them two characters long.
SHORT_AUTHOR_LINE = [
    region("叱られ、責められ、笑われ続く毎日", (667, 833, 1344, 878), (667, 837, 1344, 874)),
    region("に、", (664, 899, 723, 933), (664, 902, 723, 931)),
    region("その先は見えなかった。", (667, 953, 1114, 996), (667, 956, 1114, 993)),
    region("その厳しい訓練は、あまりにも計画的に、長期に続いた。", (670, 1040, 1756, 1086), (670, 1044, 1756, 1082)),
]


def test_a_name_plate_above_centred_dialogue_is_not_part_of_it():
    assert block_of(NAME_PLATE_ABOVE, 0) == [0]
    assert block_of(NAME_PLATE_ABOVE, 1) == [1, 2]
    assert block_of(NAME_PLATE_ABOVE, 2) == [1, 2]


def test_a_sentence_wrapping_onto_the_next_line_is_read_across_it():
    # 頼 is the second character of the second line.
    found = sentence_at(NAME_PLATE_ABOVE, 2, 1)
    assert found.text == "ドローンのような偵察型の機材に限らず、仲間の力を頼りにすることもあります。"
    assert found.text[found.start] == "頼"
    first = len("調査関連の活動中は、警察機関もレスキュー隊も、専用の無線機器を使用しますね。")
    assert found.pieces == ((1, first, len(NAME_PLATE_ABOVE[1].text)), (2, 0, len(NAME_PLATE_ABOVE[2].text)))


def test_the_sentence_before_on_the_same_line_is_left_out():
    found = sentence_at(NAME_PLATE_ABOVE, 1, 0)
    assert found.text == "調査関連の活動中は、警察機関もレスキュー隊も、専用の無線機器を使用しますね。"
    assert found.pieces == ((1, 0, len(found.text)),)


def test_names_titles_and_tags_stay_out_of_the_dialogue():
    assert block_of(TAGS_ABOVE, 3) == [3]
    for index in range(3):
        assert block_of(TAGS_ABOVE, index) == [index]


def test_a_continuation_of_kana_alone_still_joins():
    assert block_of(KANA_TAIL, 1) == [0, 1]
    assert sentence_at(KANA_TAIL, 1, 0).text.endswith("対応しているのです。")


def test_furigana_and_other_paragraphs_stay_out():
    assert block_of(VN_FURIGANA, 4) == [4, 5]
    assert block_of(VN_FURIGANA, 0) == [0]
    assert block_of(VN_FURIGANA, 3) == [3]
    found = sentence_at(VN_FURIGANA, 5, 4)
    assert found.text == "おとなりに住む幼馴染みなんているはずもなく、駅まで通うのも、買い物に行くのも本当に大変な土地だった。"


def test_a_line_ending_a_sentence_ends_the_block():
    # まわりは静かな田畑だけ。 sits right above the next paragraph's first
    # line on some frames; its 。 is what keeps them apart.
    assert block_of(VN_FURIGANA, 2) == [2]


def test_author_broken_lines_rejoin_through_a_two_character_line():
    assert block_of(SHORT_AUTHOR_LINE, 1) == [0, 1, 2]
    assert sentence_at(SHORT_AUTHOR_LINE, 2, 0).text == "叱られ、責められ、笑われ続く毎日に、その先は見えなかった。"


def test_pieces_of_one_line_join_left_to_right():
    left = region("「ミナミノ諸島」の", (779, 1202, 1000, 1237))
    right = region("「定期船」も、ちゃんと時刻表どおりに来るのか。", (1010, 1202, 1780, 1237))
    assert block_of([right, left], 0) == [1, 0]
    assert sentence_at([right, left], 0, 1).text == "「ミナミノ諸島」の「定期船」も、ちゃんと時刻表どおりに来るのか。"


@pytest.mark.parametrize(
    "text, ends",
    [
        ("ハナミズキさん!うぁ~じゃなくて", [8]),
        ("「いいのかい?」お母さんが", [8]),
        ("本当に!?ええ。", [5, 8]),
        ("あの喫茶店はね…予約が", []),
    ],
)
def test_sentence_ends_take_their_closing_brackets_and_skip_ellipses(text, ends):
    assert sentence_ends(text) == ends


def test_out_of_range_is_nothing():
    assert sentence_at(NAME_PLATE_ABOVE, 5, 0) is None
    assert sentence_at(NAME_PLATE_ABOVE, 0, 99) is None


def test_a_real_frame_gives_the_sentence_around_the_word(tmp_path_factory):
    """The whole chain on a real frame: Meiki, the overlay's tightening, then
    the sentence under a word."""

    from jitenrt.config import Config
    from jitenrt.ink import drop_clipped, drop_redundant, tighten
    from jitenrt.meiki import missing_model_files
    from jitenrt.ocr import OcrEngine

    if missing_model_files():
        pytest.skip("MeikiOCR models are not on this machine")
    name = "game_long_line_1.png"
    path = frame_path(name)
    from PIL import Image

    config = Config(tmp_path_factory.mktemp("config") / "config.json")
    config.set("ocr.backend", "meiki", save=False)
    engine = OcrEngine(config)
    with Image.open(path) as image:
        frame = image.convert("RGB")
    regions = drop_clipped(frame, drop_redundant(tighten(frame, engine.recognize(frame))))
    word = frame_text(name, "word")
    index = next(i for i, item in enumerate(regions) if word in item.text)
    found = sentence_at(regions, index, regions[index].text.index(word))
    assert found.text == frame_text(name, "sentence")
    assert found.text[found.start : found.start + len(word)] == word
    # And the next sentence, which wraps onto the following line.
    tail = next(i for i, item in enumerate(regions) if item.text.startswith(frame_text(name, "wrapped_start")))
    assert sentence_at(regions, tail, 0).text == frame_text(name, "wrapped_sentence")
