"""Anki cards through the AnkiConnect add-on, on this machine only.
See docs/internals.md, "Anki cards"."""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Sequence
from urllib.parse import urlsplit

from .furigana import Ruby, readings
from .models import DictionaryEntry
from .sentence import Sentence

DEFAULT_URL = "http://127.0.0.1:8765"
API_VERSION = 6
NOTE_TYPE = "JitenRT"
# "Different From" is for the user to fill in; JitenRT leaves it empty.
FIELDS = ("Word", "Reading", "Meaning", "Different From", "Sentence", "Source")
# Removed only by `anki-update-cards`, since that deletes their contents.
RETIRED_FIELDS = ("Glossary", "Picture")
NEW_DECK = "JitenRT"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})

CARD_CSS = """\
.card { font-family: sans-serif; font-size: 22px; text-align: center; color: #1f2937; background: #fafafc; }
.word { font-size: 2.2em; }
.reading { font-size: 1.1em; color: #4f46e5; }
.meaning { margin: 0.4em 0; }
.different-from { margin: 0.4em 0; font-size: 0.9em; color: #6b7280; }
.different-from .label { font-size: 0.8em; }
.sentence { margin: 0.6em 0; }
.sentence b { color: #4f46e5; font-weight: normal; }
.sentence rt { color: #6b7280; }
.source { font-size: 0.6em; color: #9ca3af; }
.nightMode .reading, .night_mode .reading,
.nightMode .sentence b, .night_mode .sentence b { color: #a5b4fc; }
.nightMode .sentence rt, .night_mode .sentence rt,
.nightMode .different-from, .night_mode .different-from { color: #9ca3af; }
"""
# Styling earlier versions installed; only an exact match is replaced.
OLDER_CARD_CSS = (
    # 1.3.4
    ".card { font-family: sans-serif; font-size: 22px; text-align: center; color: #1f2937; background: #fafafc; }\n"
    ".word { font-size: 2.2em; }\n"
    ".reading { font-size: 1.1em; color: #4f46e5; }\n"
    ".meaning { margin: 0.4em 0; }\n"
    ".sentence { margin: 0.6em 0; }\n"
    ".sentence b { color: #4f46e5; font-weight: normal; }\n"
    ".sentence rt { color: #6b7280; }\n"
    ".source { font-size: 0.6em; color: #9ca3af; }\n"
    ".nightMode .reading, .night_mode .reading,\n"
    ".nightMode .sentence b, .night_mode .sentence b { color: #a5b4fc; }\n"
    ".nightMode .sentence rt, .night_mode .sentence rt { color: #9ca3af; }\n",
    # 1.3.1
    ".card { font-family: sans-serif; font-size: 22px; text-align: center; color: #1f2937; background: #fafafc; }\n"
    ".word { font-size: 2.2em; }\n"
    ".reading { font-size: 1.1em; color: #4f46e5; }\n"
    ".meaning { margin: 0.4em 0; }\n"
    ".sentence { margin: 0.6em 0; }\n"
    ".sentence b { color: #4f46e5; font-weight: normal; }\n"
    ".source { font-size: 0.6em; color: #9ca3af; }\n"
    ".nightMode .reading, .night_mode .reading,\n"
    ".nightMode .sentence b, .night_mode .sentence b { color: #a5b4fc; }\n",
    # 1.3.0
    ".card { font-family: sans-serif; font-size: 22px; text-align: center; color: #1f2937; background: #fafafc; }\n"
    ".word { font-size: 2.2em; }\n"
    ".reading { font-size: 1.1em; color: #4f46e5; }\n"
    ".sentence { margin: 0.6em 0; }\n"
    ".sentence b { color: #4f46e5; }\n"
    ".picture img { max-width: 100%; margin-top: 0.6em; }\n"
    ".source { font-size: 0.6em; color: #9ca3af; }\n",
    # 1.3.0, with Meaning added by anki-update-cards
    ".card { font-family: sans-serif; font-size: 22px; text-align: center; color: #1f2937; background: #fafafc; }\n"
    ".word { font-size: 2.2em; }\n"
    ".reading { font-size: 1.1em; color: #4f46e5; }\n"
    ".meaning { margin: 0.4em 0; }\n"
    ".sentence { margin: 0.6em 0; }\n"
    ".sentence b { color: #4f46e5; }\n"
    ".picture img { max-width: 100%; margin-top: 0.6em; }\n"
    ".source { font-size: 0.6em; color: #9ca3af; }\n",
    # 1.3.0, with the night-mode colour
    ".card { font-family: sans-serif; font-size: 22px; text-align: center; color: #1f2937; background: #fafafc; }\n"
    ".word { font-size: 2.2em; }\n"
    ".reading { font-size: 1.1em; color: #4f46e5; }\n"
    ".meaning { margin: 0.4em 0; }\n"
    ".sentence { margin: 0.6em 0; }\n"
    ".sentence b { color: #4f46e5; }\n"
    ".picture img { max-width: 100%; margin-top: 0.6em; }\n"
    ".source { font-size: 0.6em; color: #9ca3af; }\n"
    ".nightMode .reading, .night_mode .reading,\n"
    ".nightMode .sentence b, .night_mode .sentence b { color: #a5b4fc; }\n",
)
FRONT = '<div class="word">{{Word}}</div>\n<div class="sentence">{{furigana:Sentence}}</div>'
# Replaced even under the user's own styling, or readings would show as brackets.
OLDER_FRONTS = ('<div class="word">{{Word}}</div>\n<div class="sentence">{{Sentence}}</div>',)
BACK = (
    "{{FrontSide}}\n<hr id=answer>\n"
    '<div class="reading">{{Reading}}</div>\n'
    '<div class="meaning">{{Meaning}}</div>\n'
    "{{#Different From}}"
    '<div class="different-from"><span class="label">Not to be confused with</span><br>{{Different From}}</div>'
    "{{/Different From}}\n"
    '<div class="source">{{Source}}</div>'
)


class AnkiError(Exception):
    """Something Anki or AnkiConnect refused, said in words for the user."""


class AnkiUnavailable(AnkiError):
    """Nothing answered: Anki is closed, or AnkiConnect is not installed."""


class AnkiDuplicate(AnkiError):
    """The deck already holds this word with this reading."""


@dataclass(frozen=True)
class Card:
    """One note's fields."""

    fields: dict[str, str]


def check_local(url: str) -> str:
    """`url` if it points at this machine; AnkiError otherwise."""

    parts = urlsplit(url)
    if parts.scheme != "http" or (parts.hostname or "") not in LOOPBACK_HOSTS:
        raise AnkiError(f"{url} is not on this machine; AnkiConnect must be reached at {DEFAULT_URL}")
    return url


class AnkiConnect:
    def __init__(self, url: str = DEFAULT_URL, timeout: float = 3.0):
        self.url = check_local(url)
        self.timeout = timeout

    def request(self, action: str, **params):
        body = json.dumps({"action": action, "version": API_VERSION, "params": params}).encode()
        request = urllib.request.Request(self.url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                reply = json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, ConnectionError, TimeoutError, OSError) as exc:
            raise AnkiUnavailable(
                "Anki isn't answering - is it open, with AnkiConnect (add-on 2055492159) installed?"
            ) from exc
        except ValueError as exc:
            raise AnkiError(f"{self.url} did not answer like AnkiConnect") from exc
        if not isinstance(reply, dict) or "error" not in reply:
            raise AnkiError(f"{self.url} did not answer like AnkiConnect")
        if reply["error"]:
            raise AnkiError(str(reply["error"]))
        return reply.get("result")

    def check_version(self) -> int:
        version = int(self.request("version"))
        if version < API_VERSION:
            raise AnkiError(f"AnkiConnect is too old (API {version}, {API_VERSION} needed); update the add-on")
        return version

    def deck_names(self) -> list[str]:
        return sorted(self.request("deckNames"))

    def create_deck(self, name: str) -> None:
        self.request("createDeck", deck=name)

    def ensure_note_type(self) -> str:
        """Make the JitenRT note type current: "created", "updated", or "" if it was.
        The user's own styling is kept unless fields had to be added."""

        if NOTE_TYPE not in self.request("modelNames"):
            self.request(
                "createModel",
                modelName=NOTE_TYPE,
                inOrderFields=list(FIELDS),
                css=CARD_CSS,
                isCloze=False,
                cardTemplates=[{"Name": "Recognise", "Front": FRONT, "Back": BACK}],
            )
            return "created"
        present = self.request("modelFieldNames", modelName=NOTE_TYPE)
        missing = [name for name in FIELDS if name not in present]
        for name in missing:
            self.request("modelFieldAdd", modelName=NOTE_TYPE, fieldName=name, index=FIELDS.index(name))
        styling = (self.request("modelStyling", modelName=NOTE_TYPE) or {}).get("css")
        templates = self.request("modelTemplates", modelName=NOTE_TYPE) or {}
        template = next(iter(templates), "Recognise")
        current = templates.get(template) or {}
        restyle = bool(missing) or styling in OLDER_CARD_CSS
        if restyle:
            self.request(
                "updateModelTemplates",
                model={"name": NOTE_TYPE, "templates": {template: {"Front": FRONT, "Back": BACK}}},
            )
            self.request("updateModelStyling", model={"name": NOTE_TYPE, "css": CARD_CSS})
            return "updated"
        if current.get("Front") in OLDER_FRONTS:
            self.request(
                "updateModelTemplates",
                model={"name": NOTE_TYPE, "templates": {template: {"Front": FRONT, "Back": current.get("Back", BACK)}}},
            )
            return "updated"
        return ""

    def retire_fields(self) -> list[str]:
        """Remove RETIRED_FIELDS and their contents; the names removed."""

        present = self.request("modelFieldNames", modelName=NOTE_TYPE)
        retired = [name for name in RETIRED_FIELDS if name in present]
        for name in retired:
            self.request("modelFieldRemove", modelName=NOTE_TYPE, fieldName=name)
        return retired

    def notes(self) -> list[dict]:
        """Every JitenRT note, with its fields (AnkiConnect's notesInfo)."""

        ids = self.request("findNotes", query=f'"note:{_search_escape(NOTE_TYPE)}"')
        return list(self.request("notesInfo", notes=ids)) if ids else []

    def set_field(self, note: int, name: str, value: str) -> None:
        self.request("updateNoteFields", note={"id": note, "fields": {name: value}})

    def holds(self, deck: str, word: str, reading: str) -> bool:
        query = " ".join(
            f'"{part}"'
            for part in (
                f"note:{_search_escape(NOTE_TYPE)}",
                f"deck:{_search_escape(deck)}",
                f"Word:{_search_escape(word)}",
                f"Reading:{_search_escape(reading)}",
            )
        )
        return bool(self.request("findNotes", query=query))

    def add(self, deck: str, card: Card) -> int:
        """Add `card` to `deck`; its note id. Duplicates are by Word and Reading together."""

        if deck not in self.request("deckNames"):
            raise AnkiError(f'deck "{deck}" not found - run anki-change-deck')
        # AnkiConnect silently drops fields an older note type lacks.
        self.ensure_note_type()
        if self.holds(deck, card.fields["Word"], card.fields["Reading"]):
            raise AnkiDuplicate("already in the deck")
        note = {
            "deckName": deck,
            "modelName": NOTE_TYPE,
            "fields": dict(card.fields),
            # Checked above; Anki's own check looks at the first field alone.
            "options": {"allowDuplicate": True},
            "tags": ["jitenrt"],
        }
        return int(self.request("addNote", note=note))


def _search_escape(text: str) -> str:
    """`text` for inside a quoted Anki search term, matched literally."""

    escaped = []
    for character in text:
        if character in '\\"*_':
            escaped.append("\\" + character)
        else:
            escaped.append(character)
    return "".join(escaped)


def meaning_html(entry: DictionaryEntry) -> str:
    """The entry's glosses, one line per sense, numbered when there are several."""

    senses = [
        "; ".join(html.escape(gloss.strip()) for gloss in sense.glosses if gloss.strip())
        for sense in entry.senses
    ]
    senses = [sense for sense in senses if sense]
    if not senses:
        senses = ["; ".join(html.escape(item.strip()) for item in entry.definitions if item.strip())]
    if len(senses) == 1:
        return senses[0]
    return "<br>".join(f"{number}. {sense}" for number, sense in enumerate(senses, 1))


def matching_entry(dictionaries, word: str, reading: str) -> DictionaryEntry | None:
    """The first dictionary entry matching a card's Word and Reading."""

    result = dictionaries.lookup(word)
    if result.consumed != len(word):
        return None
    words = [
        entry for entry in result.entries
        if entry.expression == word and not any(tag.casefold() == "kanji" for tag in entry.tags)
    ]
    exact = [entry for entry in words if (entry.reading or entry.expression) == reading]
    chosen = exact or words
    return chosen[0] if chosen else None


def _plain(text: str) -> str:
    """`text` escaped, square brackets included, so Anki's furigana filter ignores them."""

    return html.escape(text).replace("[", "&#91;").replace("]", "&#93;")


def sentence_html(sentence: Sentence, length: int, rubies: Sequence[Ruby] = ()) -> str:
    """The sentence with the looked-up word in <b> and `rubies` over the other
    kanji in Anki's furigana form (" 報酬[ほうしゅう]")."""

    text = sentence.text
    start = sentence.start
    end = min(len(text), start + max(1, length))
    marks = sorted(
        [(ruby.start, ruby.end, ruby.reading) for ruby in rubies if ruby.end <= start or ruby.start >= end]
        + [(start, end, None)]
    )
    parts = []
    position = 0
    for mark_start, mark_end, reading in marks:
        if mark_start < position:
            continue
        parts.append(_plain(text[position:mark_start]))
        base = _plain(text[mark_start:mark_end])
        parts.append(f"<b>{base}</b>" if reading is None else f" {base}[{html.escape(reading)}]")
        position = mark_end
    parts.append(_plain(text[position:]))
    return "".join(parts)


# A Sentence field as JitenRT wrote it before furigana.
_PLAIN_SENTENCE = re.compile(r"(?P<before>[^<\[]*)<b>(?P<word>[^<\[]*)</b>(?P<after>[^<\[]*)", re.DOTALL)


def with_furigana(field: str) -> str | None:
    """An old Sentence field with furigana added; None if it is empty, already
    has them, or was edited by the user."""

    matched = _PLAIN_SENTENCE.fullmatch(field)
    if matched is None:
        return None
    before, word, after = (html.unescape(matched[name]) for name in ("before", "word", "after"))
    text = before + word + after
    updated = sentence_html(Sentence(text=text, start=len(before), pieces=()), len(word), readings(text))
    return updated if updated != field else None


def card_source(game: str, date: str) -> str:
    """The Source field: the game the word was met in, and when."""

    game = " ".join(game.split())
    return f"{game} · {date}" if game else date


def make_card(
    entry: DictionaryEntry,
    sentence: Sentence | None,
    length: int,
    source: str,
) -> Card:
    """A card for `entry`; `length` is how much of the sentence the lookup matched."""

    return Card(
        fields={
            "Word": html.escape(entry.expression),
            "Reading": html.escape(entry.reading or entry.expression),
            "Meaning": meaning_html(entry),
            "Different From": "",
            "Sentence": sentence_html(sentence, length, readings(sentence.text)) if sentence else "",
            "Source": html.escape(source),
        },
    )
