"""The language JitenRT reads. See docs/internals.md, "Languages"."""

from __future__ import annotations

from typing import Any

JAPANESE = "ja"
CHINESE = "zh"
DEFAULT_LANGUAGE = JAPANESE

LANGUAGE_NAMES = {JAPANESE: "Japanese", CHINESE: "Chinese (simplified)"}
# For the overlay's hints.
SHORT_NAMES = {JAPANESE: "Japanese", CHINESE: "Chinese"}
# Accepted on the command line and in setup.
LANGUAGE_ALIASES = {
    "ja": JAPANESE,
    "jp": JAPANESE,
    "japanese": JAPANESE,
    "zh": CHINESE,
    "chinese": CHINESE,
}


def language_code(name: str) -> str | None:
    return LANGUAGE_ALIASES.get(name.strip().casefold())


def selected_language(config: Any) -> str:
    """The configured language; anything unknown reads as Japanese."""

    value = str(config.get("language", DEFAULT_LANGUAGE))
    return value if value in LANGUAGE_NAMES else DEFAULT_LANGUAGE


def language_name(code: str) -> str:
    return LANGUAGE_NAMES.get(code, code)


def short_name(code: str) -> str:
    return SHORT_NAMES.get(code, language_name(code))
