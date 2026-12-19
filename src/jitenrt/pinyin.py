"""Pinyin written with tone numbers (ni3 hao3), shown with tone marks (nǐ hǎo)."""

from __future__ import annotations

import re

_MARKS = {
    "a": "āáǎà",
    "e": "ēéěè",
    "i": "īíǐì",
    "o": "ōóǒò",
    "u": "ūúǔù",
    "ü": "ǖǘǚǜ",
}
_MARKS.update({vowel.upper(): marks.upper() for vowel, marks in _MARKS.items()})
_SYLLABLE = re.compile(r"\b([A-Za-zÜü:]+)([1-5])\b")


def _syllable(letters: str, tone: int) -> str:
    letters = letters.replace("u:", "ü").replace("U:", "Ü").replace("v", "ü").replace("V", "Ü")
    if tone == 5:
        return letters
    lower = letters.lower()
    # The standard rule: a or e takes the mark, then the o of "ou", else the last vowel.
    if "a" in lower:
        position = lower.index("a")
    elif "e" in lower:
        position = lower.index("e")
    elif "ou" in lower:
        position = lower.index("o")
    else:
        vowels = [index for index, character in enumerate(lower) if character in "iouü"]
        if not vowels:
            return letters + str(tone)
        position = vowels[-1]
    vowel = letters[position]
    return letters[:position] + _MARKS[vowel][tone - 1] + letters[position + 1 :]


def marked(reading: str) -> str:
    """Tone-number syllables replaced with marked ones; anything else unchanged."""

    return _SYLLABLE.sub(lambda match: _syllable(match.group(1), int(match.group(2))), reading)


def looks_like_pinyin(reading: str) -> bool:
    """Whether a reading is written in Latin letters, as pinyin is."""

    return any(
        character.isalpha() and (character.isascii() or "À" <= character <= "ɏ")
        for character in reading
    )
