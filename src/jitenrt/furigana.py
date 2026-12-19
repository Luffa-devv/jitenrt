"""Furigana for a card's sentence, read in context by MeCab with UniDic (fugashi).
Without fugashi or UniDic there are no readings."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass

# Iteration marks and the small ヶ of 一ヶ月 are read as part of their kanji.
_KANJI_MARKS = frozenset("々〆ヵヶ")


@dataclass(frozen=True)
class Ruby:
    """`reading` over text[start:end]."""

    start: int
    end: int
    reading: str


def is_kanji(character: str) -> bool:
    code = ord(character)
    return (
        0x4E00 <= code <= 0x9FFF
        or 0x3400 <= code <= 0x4DBF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x3134F
        or character in _KANJI_MARKS
    )


def hiragana(text: str) -> str:
    """Katakana in `text` as hiragana; everything else unchanged."""

    return "".join(
        chr(ord(character) - 0x60) if "ァ" <= character <= "ヶ" and character not in "ヵヶ" else character
        for character in text
    )


def _runs(surface: str) -> list[tuple[int, int, bool]]:
    """`surface` cut into (start, end, is kanji) runs."""

    runs: list[tuple[int, int, bool]] = []
    for index, character in enumerate(surface):
        kanji = is_kanji(character)
        if runs and runs[-1][2] == kanji:
            runs[-1] = (runs[-1][0], index + 1, kanji)
        else:
            runs.append((index, index + 1, kanji))
    return runs


def align(surface: str, reading: str) -> list[Ruby]:
    """Readings for each kanji run of one word (受け取っ → 受[う]け 取[と]っ),
    or the whole reading over the whole word when its kana don't line up."""

    runs = _runs(surface)
    if not any(kanji for _start, _end, kanji in runs):
        return []
    reading = hiragana(reading)
    pattern = "".join(
        "(.+?)" if kanji else re.escape(hiragana(surface[start:end]))
        for start, end, kanji in runs
    )
    matched = re.fullmatch(pattern, reading)
    if matched is None:
        return [Ruby(0, len(surface), reading)]
    groups = iter(matched.groups())
    return [Ruby(start, end, next(groups)) for start, end, kanji in runs if kanji]


_lock = threading.Lock()
_tagger = None
_unavailable = False


def _analyzer():
    """The MeCab tagger over UniDic, made once; None without them."""

    global _tagger, _unavailable
    if _tagger is None and not _unavailable:
        try:
            import fugashi
            import unidic_lite

            dictionary = unidic_lite.DICDIR
            _tagger = fugashi.Tagger(f'-d "{dictionary}" -r "{dictionary}/mecabrc"')
        except (ImportError, RuntimeError):
            _unavailable = True
    return _tagger


def readings(text: str) -> list[Ruby]:
    """Every kanji run in `text` with its reading in context, in order."""

    with _lock:
        tagger = _analyzer()
        if tagger is None:
            return []
        words = [(word.surface, getattr(word.feature, "kana", None)) for word in tagger(text)]
    rubies: list[Ruby] = []
    position = 0
    for surface, reading in words:
        start = text.find(surface, position)
        if start < 0:
            continue
        position = start + len(surface)
        if not reading or reading == "*":
            # Unknown to UniDic, usually a name: no guess.
            continue
        rubies.extend(Ruby(start + ruby.start, start + ruby.end, ruby.reading) for ruby in align(surface, reading))
    return rubies
