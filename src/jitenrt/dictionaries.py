from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata
import zipfile
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .config import data_home
from .deinflect import Candidate, deinflect, entry_conditions
from .language import CHINESE, JAPANESE
from .pinyin import looks_like_pinyin, marked
from .models import (
    AlternativeReading,
    DictionaryEntry,
    Example,
    LookupResult,
    Sense,
    WordForm,
)


_TERM_BANK_RE = re.compile(r"^term_bank(?:_(\d+))?\.json$")
_KANJI_BANK_RE = re.compile(r"^kanji_bank(?:_(\d+))?\.json$")
# Mixed into the source digest: raising it makes re-importing an unchanged ZIP
# rebuild it. History in docs/internals.md, "Dictionaries".
_IMPORT_FORMAT_VERSION = 7
_BLOCK_TAGS = {"article", "div", "li", "ol", "p", "section", "table", "tr", "ul"}
_INSERT_TERM = (
    "INSERT INTO terms(dictionary_id, expression, reading, definitions_json, "
    "tags, score, sequence, rules, sections_json) VALUES(?,?,?,?,?,?,?,?,?)"
)
_GENERAL_DICTIONARY_MARKERS = ("jitendex", "jmdict", "edict", "bilingual")
# How far past the hovered character a swapped misread may sit.
_ALTERNATIVE_REACH = 8
_NAME_DICTIONARY_MARKERS = ("jmnedict", "enamdict", "proper name", "names dictionary")
_NAME_TAGS = {
    "given",
    "surname",
    "person",
    "place",
    "organization",
    "company",
    "product",
    "work",
    "station",
    "masc",
    "fem",
    "unclass",
}


def _natural_bank_key(name: str) -> tuple[int, int]:
    term_match = _TERM_BANK_RE.match(name)
    if term_match:
        return 0, int(term_match.group(1) or 0)
    kanji_match = _KANJI_BANK_RE.match(name)
    if kanji_match:
        return 1, int(kanji_match.group(1) or 0)
    return 2, 10**9


def _is_structured_tag(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    data = value.get("data")
    return isinstance(data, dict) and str(data.get("class", "")).casefold() == "tag"


def _structured_text(value: Any, *, include_tags: bool = False) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return _join_structured(
            _structured_text(item, include_tags=include_tags) for item in value
        )
    if not isinstance(value, dict):
        return str(value) if value is not None else ""
    if _is_structured_tag(value) and not include_tags:
        return ""
    tag = str(value.get("tag", "")).lower()
    if tag in {"img", "rt"}:
        return ""
    if tag == "br":
        return "\n"
    if "text" in value and isinstance(value["text"], str):
        text = value["text"]
        return f"\n{text}\n" if tag in _BLOCK_TAGS else text
    content = value.get("content")
    if content is not None:
        text = _structured_text(content, include_tags=include_tags)
        return f"\n{text}\n" if tag in _BLOCK_TAGS else text
    data = value.get("data")
    if isinstance(data, dict):
        return _structured_text(data, include_tags=include_tags)
    return ""


def _structured_tags(value: Any) -> tuple[str, ...]:
    tags: list[str] = []

    def visit(item: Any) -> None:
        if isinstance(item, list):
            for child in item:
                visit(child)
            return
        if not isinstance(item, dict):
            return
        if _is_structured_tag(item):
            text = _structured_text(item, include_tags=True)
            normalized = unicodedata.normalize("NFKC", text)
            normalized = re.sub(r"\s+", " ", normalized).strip()
            if normalized and normalized not in tags:
                tags.append(normalized)
            return
        if "content" in item:
            visit(item["content"])

    visit(value)
    return tuple(tags)


def _join_structured(values: Iterable[str]) -> str:
    """Join structured-content fragments without adding spaces inside Japanese."""

    output = ""
    for value in values:
        if not value:
            continue
        if not output:
            output = value
            continue
        left = output[-1]
        right = value[0]
        needs_space = (
            not left.isspace()
            and not right.isspace()
            and left.isalnum()
            and right.isalnum()
            and not (_is_japanese(left) and _is_japanese(right))
        )
        output += (" " if needs_space else "") + value
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in output.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def _is_japanese(character: str) -> bool:
    codepoint = ord(character)
    return (
        0x3040 <= codepoint <= 0x30FF
        or 0x3400 <= codepoint <= 0x4DBF
        or 0x4E00 <= codepoint <= 0x9FFF
        or 0xF900 <= codepoint <= 0xFAFF
    )


def _source_digest(
    archive: Path,
    progress: Callable[[int, int], None] | None = None,
) -> str:
    digest = hashlib.sha256(f"jitenrt-import-v{_IMPORT_FORMAT_VERSION}\0".encode())
    total = archive.stat().st_size
    processed = 0
    if progress:
        progress(processed, total)
    with archive.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
            processed += len(chunk)
            if progress:
                progress(processed, total)
    return digest.hexdigest()


def _glossary_parts(glossary: Any) -> tuple[tuple[str, ...], tuple[str, ...]]:
    if not isinstance(glossary, list):
        glossary = [glossary]
    values: list[str] = []
    tags: list[str] = []
    for item in glossary:
        for tag in _structured_tags(item):
            if tag not in tags:
                tags.append(tag)
        text = _structured_text(item)
        if text and text not in values:
            values.append(text)
    return tuple(values), tuple(tags)


def _glossary_strings(glossary: Any) -> tuple[str, ...]:
    return _glossary_parts(glossary)[0]


# Forms-table cell classes that set a form apart; any other class leaves it plain.
_FORM_NOTES = {
    "form-irr": "irregular",
    "form-rare": "rare",
    "form-out": "outdated",
    "form-old": "old",
}


def _split_tag_field(value: Any) -> tuple[str, ...]:
    """Split a Yomitan tag field on spaces, keeping multi-word tags such as
    "irregular form" whole: their words join with NBSP."""

    return tuple(
        cleaned
        for part in re.split(r"[ \t\r\n]+", str(value or ""))
        if (cleaned := part.replace("\u00a0", " ").strip())
    )


# A cross-reference-only entry: an arrow and the headword it defers to.
_REDIRECT_RE = re.compile(r"^\s*[⟶→➔]\s*(\S+)\s*$")


def _redirect_target(entry: DictionaryEntry) -> str:
    """The headword this entry defers to, or "" if it defines anything itself."""

    if len(entry.definitions) != 1:
        return ""
    match = _REDIRECT_RE.match(entry.definitions[0])
    return "" if match is None else match.group(1)


def _row_value(row: Any, column: str) -> str:
    """Read a column that older databases predate, without a schema check."""

    try:
        value = row[column]
    except (IndexError, KeyError):
        return ""
    return str(value or "")


def _section_of(node: Any) -> str:
    """Return the Yomitan structured-content section label carried by a node."""

    if not isinstance(node, dict):
        return ""
    data = node.get("data")
    if not isinstance(data, dict):
        return ""
    return str(data.get("content", ""))


def _clean_text(value: Any) -> str:
    text = _structured_text(value, include_tags=True)
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).strip()


def _find_section(node: Any, section: str) -> Any | None:
    if isinstance(node, list):
        for child in node:
            found = _find_section(child, section)
            if found is not None:
                return found
        return None
    if not isinstance(node, dict):
        return None
    if _section_of(node) == section:
        return node
    return _find_section(node.get("content"), section)


def _section_text(node: Any, section: str) -> str:
    found = _find_section(node, section)
    return _clean_text(found) if found is not None else ""


def _child_tags(node: Any, tag: str) -> list[Any]:
    """Return the immediate children of `node` carrying the given HTML tag."""

    content = node.get("content") if isinstance(node, dict) else node
    if isinstance(content, dict):
        content = [content]
    if not isinstance(content, list):
        return []
    return [
        child
        for child in content
        if isinstance(child, dict) and str(child.get("tag", "")).lower() == tag
    ]


def _descendant_tags(node: Any, tag: str) -> list[Any]:
    found: list[Any] = []

    def visit(item: Any) -> None:
        if isinstance(item, list):
            for child in item:
                visit(child)
            return
        if not isinstance(item, dict):
            return
        if str(item.get("tag", "")).lower() == tag:
            found.append(item)
            return
        visit(item.get("content"))

    visit(node.get("content") if isinstance(node, dict) else node)
    return found


def _cell_class(cell: Any) -> str:
    data = cell.get("data") if isinstance(cell, dict) else None
    return str(data.get("class", "")) if isinstance(data, dict) else ""


def _note_for_classes(classes: Iterable[str]) -> str:
    """Annotate a form only if it is set apart in every pairing of its row or column."""

    notes = [_FORM_NOTES.get(name, "") for name in classes]
    if not notes or any(note == "" for note in notes):
        return ""
    return next(note for note in notes if note)


def _strip_footnotes(text: str) -> str:
    """Remove "[1]"-style footnote markers."""

    return re.sub(r"\s*\[\d+\]", "", text).strip()


def _attribution_text(node: Any) -> str:
    """Name the sources behind an entry, as a single readable line."""

    text = _strip_footnotes(_clean_text(node))
    text = re.sub(r"\s*[|·]\s*", " · ", text)
    return re.sub(r"\s+", " ", text).strip(" ·")


def _parse_forms(node: Any) -> tuple[WordForm, ...]:
    """Read Jitendex's forms table (a column per spelling, a row per reading)
    into a flat list of both."""

    table = _descendant_tags(node, "table")
    if not table:
        # A single reading comes as a plain list of spellings.
        return tuple(
            WordForm(text, _FORM_NOTES.get(_cell_class(item), ""))
            for item in _descendant_tags(node, "li")
            if (text := _clean_text(item))
        )
    rows = _descendant_tags(table[0], "tr")
    written: list[str] = []
    readings: list[tuple[str, list[str]]] = []
    columns: list[list[str]] = []
    for row in rows:
        headers = _child_tags(row, "th")
        cells = _child_tags(row, "td")
        if not cells:
            # The header row names the written forms.
            written = [text for header in headers if (text := _clean_text(header))]
            continue
        reading = _clean_text(headers[0]) if headers else ""
        classes = [_cell_class(cell) for cell in cells]
        if reading:
            readings.append((reading, classes))
        for index, name in enumerate(classes):
            while len(columns) <= index:
                columns.append([])
            columns[index].append(name)

    forms: list[WordForm] = []
    for index, text in enumerate(written):
        note = _note_for_classes(columns[index]) if index < len(columns) else ""
        forms.append(WordForm(text, note))
    for reading, classes in readings:
        forms.append(WordForm(reading, _note_for_classes(classes)))
    return tuple(forms)


def _structured_sections(
    glossary: Any,
) -> tuple[tuple[Sense, ...], tuple[WordForm, ...], str, tuple[str, ...]]:
    """Split Yomitan structured content by its `data.content` labels into senses,
    forms, attribution and headword tags. Unknown sections are dropped."""

    senses: list[dict[str, list[Any]]] = []
    forms: tuple[WordForm, ...] = ()
    entry_tags: list[str] = []
    attribution = ""

    def open_sense(group_tags: list[str]) -> dict[str, list[Any]]:
        sense: dict[str, list[Any]] = {
            "glosses": [],
            "tags": list(group_tags),
            "examples": [],
            "notes": [],
            "references": [],
        }
        senses.append(sense)
        return sense

    def labelled(node: Any, section: str) -> str:
        label = _section_text(node, f"{section}-label")
        body = _section_text(node, f"{section}-content")
        if not body:
            return ""
        return f"{label}: {body}" if label else body

    def walk(
        node: Any, sense: dict[str, list[Any]] | None, group_tags: list[str]
    ) -> None:
        nonlocal forms, attribution
        if isinstance(node, list):
            for child in node:
                walk(child, sense, group_tags)
            return
        if not isinstance(node, dict):
            return
        section = _section_of(node)

        if _is_structured_tag(node):
            # The forms table's own heading is not a headword tag.
            if section != "forms-label":
                text = _clean_text(node)
                if text and text not in group_tags:
                    group_tags.append(text)
                if text and text not in entry_tags:
                    entry_tags.append(text)
            return

        if section == "sense-group":
            walk(node.get("content"), None, [])
            return
        if section == "sense":
            walk(node.get("content"), open_sense(group_tags), group_tags)
            return
        if section in {"glossary", "redirect-glossary"}:
            target = sense if sense is not None else open_sense(group_tags)
            items = _descendant_tags(node, "li") or [node]
            for item in items:
                text = _clean_text(item)
                if text and text not in target["glosses"]:
                    target["glosses"].append(text)
            return
        if section == "example-sentence":
            japanese = _strip_footnotes(_section_text(node, "example-sentence-a"))
            english = _strip_footnotes(_section_text(node, "example-sentence-b"))
            keyword = _section_text(node, "example-keyword")
            if japanese:
                target = sense if sense is not None else open_sense(group_tags)
                target["examples"].append([japanese, english, keyword])
            return
        if section in {"sense-note", "info-gloss", "lang-source"}:
            text = labelled(node, section)
            if text:
                target = sense if sense is not None else open_sense(group_tags)
                if text not in target["notes"]:
                    target["notes"].append(text)
            return
        if section in {"xref", "antonym"}:
            head = _section_text(node, f"{section}-content")
            gloss = _section_text(node, f"{section}-glossary")
            text = f"{head} — {gloss}" if head and gloss else head or gloss
            if text:
                target = sense if sense is not None else open_sense(group_tags)
                if text not in target["references"]:
                    target["references"].append(text)
            return
        if section == "forms":
            forms = _parse_forms(node) or forms
            return
        if section == "attribution":
            attribution = _attribution_text(node) or attribution
            return
        if section in {"attribution-footnote", "graphic", "graphic-attribution"}:
            return
        walk(node.get("content"), sense, group_tags)

    items = glossary if isinstance(glossary, list) else [glossary]
    for item in items:
        if isinstance(item, dict) and item.get("type") == "structured-content":
            walk(item.get("content"), None, [])

    built = tuple(
        Sense(
            glosses=tuple(sense["glosses"]),
            tags=tuple(sense["tags"]),
            examples=tuple(
                Example(japanese, english, keyword)
                for japanese, english, keyword in sense["examples"]
            ),
            notes=tuple(sense["notes"]),
            references=tuple(sense["references"]),
        )
        for sense in senses
        if sense["glosses"] or sense["examples"] or sense["notes"] or sense["references"]
    )
    return built, forms, attribution, tuple(entry_tags)


def _encode_sections(
    senses: tuple[Sense, ...], forms: tuple[WordForm, ...], attribution: str
) -> str:
    """Serialise an entry's structure without its glosses, which are already in
    `definitions_json`; each sense stores only its gloss count. Keys are kept
    to one letter, as this is stored per row."""

    if not senses and not forms and not attribution:
        return ""
    payload: dict[str, Any] = {}
    if senses:
        payload["s"] = [
            {
                key: value
                for key, value in (
                    ("c", len(sense.glosses)),
                    ("t", list(sense.tags)),
                    (
                        "x",
                        [
                            [example.japanese, example.english, example.keyword]
                            for example in sense.examples
                        ],
                    ),
                    ("n", list(sense.notes)),
                    ("r", list(sense.references)),
                )
                if value
            }
            for sense in senses
        ]
    if forms:
        payload["f"] = [
            [form.text, form.note] if form.note else [form.text] for form in forms
        ]
    if attribution:
        payload["a"] = attribution
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _decode_sections(
    value: str, definitions: tuple[str, ...]
) -> tuple[tuple[Sense, ...], tuple[WordForm, ...], str]:
    if not value:
        return (), (), ""
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return (), (), ""
    if not isinstance(payload, dict):
        return (), (), ""

    senses: list[Sense] = []
    consumed = 0
    for raw in payload.get("s", []):
        if not isinstance(raw, dict):
            continue
        count = int(raw.get("c", 0) or 0)
        glosses = definitions[consumed : consumed + count]
        consumed += count
        senses.append(
            Sense(
                glosses=tuple(glosses),
                tags=tuple(str(tag) for tag in raw.get("t", [])),
                examples=tuple(
                    Example(
                        str(item[0]),
                        str(item[1]) if len(item) > 1 else "",
                        str(item[2]) if len(item) > 2 else "",
                    )
                    for item in raw.get("x", [])
                    if isinstance(item, list) and item
                ),
                notes=tuple(str(note) for note in raw.get("n", [])),
                references=tuple(str(item) for item in raw.get("r", [])),
            )
        )
    forms = tuple(
        WordForm(str(item[0]), str(item[1]) if len(item) > 1 else "")
        for item in payload.get("f", [])
        if isinstance(item, list) and item
    )
    return tuple(senses), forms, str(payload.get("a", ""))


def _encode_tags(tags: Iterable[str]) -> str:
    return json.dumps(tuple(dict.fromkeys(tag for tag in tags if tag)), ensure_ascii=False)


def _decode_tags(value: str) -> tuple[str, ...]:
    if value.lstrip().startswith("["):
        try:
            decoded = json.loads(value)
            if isinstance(decoded, list):
                return tuple(str(tag) for tag in decoded if str(tag))
        except (TypeError, ValueError):
            pass
    return tuple(value.split())


def _normalize_in_place(text: str) -> str:
    """NFKC per character, keeping any whose normal form is longer (… → ...),
    so positions in the hit-tested text stay valid."""

    return "".join(
        normalized if len(normalized := unicodedata.normalize("NFKC", character)) == 1 else character
        for character in text
    )


def _entry_category(entry: DictionaryEntry) -> str:
    tags = {tag.casefold() for tag in entry.tags}
    title = entry.dictionary.casefold()
    if "kanji" in tags:
        return "kanji"
    if any(marker in title for marker in _NAME_DICTIONARY_MARKERS):
        return "name"
    if any(marker in title for marker in _GENERAL_DICTIONARY_MARKERS):
        return "general"
    if tags.intersection(_NAME_TAGS):
        return "name"
    return "general"


def _order_lookup_entries(
    entries: Iterable[DictionaryEntry],
) -> tuple[DictionaryEntry, ...]:
    """General dictionaries first, names first when there is no general entry;
    the stable sort keeps the user's priority within each group."""

    ordered = tuple(entries)
    has_general = any(_entry_category(entry) == "general" for entry in ordered)
    category_order = (
        {"general": 0, "kanji": 1, "name": 2}
        if has_general
        else {"name": 0, "kanji": 1, "general": 2}
    )
    return tuple(sorted(ordered, key=lambda entry: category_order[_entry_category(entry)]))


def _term_record(
    raw: Any,
) -> tuple[str, str, tuple[str, ...], tuple[str, ...], int, int, str, str] | None:
    """Convert a Yomitan term-bank row; index 3 is the conjugation class."""

    if not isinstance(raw, list) or len(raw) < 6:
        return None
    expression = unicodedata.normalize("NFKC", str(raw[0]))
    reading = unicodedata.normalize("NFKC", str(raw[1] or raw[0]))
    senses, forms, attribution, structured_tags = _structured_sections(raw[5])
    if senses:
        definitions = tuple(
            gloss for sense in senses for gloss in sense.glosses
        )
        sections = _encode_sections(senses, forms, attribution)
    else:
        definitions, structured_tags = _glossary_parts(raw[5])
        sections = ""
    if not expression or not definitions:
        return None
    tags = tuple(
        dict.fromkeys(
            (
                *structured_tags,
                *_split_tag_field(raw[2]),
                *(_split_tag_field(raw[7]) if len(raw) > 7 else ()),
            )
        )
    )
    return (
        expression,
        reading,
        definitions,
        tags,
        int(raw[4] or 0),
        int(raw[6] or 0),
        " ".join(str(raw[3] or "").split()),
        sections,
    )


def _kanji_record(
    raw: Any,
) -> tuple[str, str, tuple[str, ...], tuple[str, ...], int, int, str, str] | None:
    """Convert a Yomitan kanji-bank row into the shared lookup representation."""

    if not isinstance(raw, list) or len(raw) < 6:
        return None
    character = unicodedata.normalize("NFKC", str(raw[0])).strip()
    if not character:
        return None

    onyomi = " ".join(unicodedata.normalize("NFKC", str(raw[1] or "")).split())
    kunyomi = " ".join(unicodedata.normalize("NFKC", str(raw[2] or "")).split())
    readings = []
    if onyomi:
        readings.append(f"音: {onyomi}")
    if kunyomi:
        readings.append(f"訓: {kunyomi}")
    reading = "　".join(readings) or character

    definitions = list(_glossary_strings(raw[4]))
    stats = raw[5]
    if isinstance(stats, dict):
        stat_values = [
            f"{str(key).replace('_', ' ')}: {value}"
            for key, value in stats.items()
            if value is not None and str(value).strip()
        ]
        if stat_values:
            definitions.append("Kanji data: " + " · ".join(stat_values))

    # Index 3 of a kanji-bank row is tags, not a conjugation class.
    tags = tuple(dict.fromkeys(("kanji", *str(raw[3]).split())))
    return character, reading, tuple(definitions), tags, 0, 0, "", ""


def _entries_permitting(
    candidate: Candidate, entries: tuple[DictionaryEntry, ...]
) -> tuple[DictionaryEntry, ...]:
    """Entries the applied transformation could have produced; an undeinflected
    candidate keeps them all. See docs/internals.md, "Dictionaries"."""

    if not candidate.reasons:
        return entries
    return tuple(
        entry
        for entry in entries
        if candidate.conditions & entry_conditions(entry.rules)
    )


@dataclass(frozen=True)
class ArchiveSummary:
    """What a Yomitan ZIP claims to be, from its index.json and file listing alone."""

    path: Path
    valid: bool
    title: str = ""
    revision: str = ""
    bank_count: int = 0
    problem: str = ""
    # "ja", "zh", or None when it cannot be told.
    language: str | None = None


def _has_kana(text: str) -> bool:
    return any(0x3040 <= ord(character) <= 0x30FF for character in text)


def _archive_language(bundle: zipfile.ZipFile, banks: list[str]) -> str | None:
    """The language a dictionary is for: as its index declares it, else as most of
    its first bank's readings are written, in kana or in pinyin."""

    try:
        index = json.loads(bundle.read("index.json"))
        declared = str(index.get("sourceLanguage") or "").casefold().split("-")[0]
    except (KeyError, ValueError, AttributeError):
        declared = ""
    if declared == "ja":
        return JAPANESE
    if declared in ("zh", "cmn"):
        return CHINESE
    try:
        rows = json.loads(bundle.read(banks[0]))
    except (KeyError, ValueError, IndexError):
        return None
    kana = pinyin = 0
    for raw in rows[:400] if isinstance(rows, list) else ():
        if not isinstance(raw, list) or len(raw) < 3:
            continue
        if _KANJI_BANK_RE.match(banks[0]):
            reading = f"{raw[1] or ''} {raw[2] or ''}"
        else:
            reading = str(raw[1] or "")
        if _has_kana(reading) or _has_kana(str(raw[0])):
            kana += 1
        elif looks_like_pinyin(reading):
            pinyin += 1
    total = kana + pinyin
    if total < 10:
        return None
    if pinyin >= 0.8 * total:
        return CHINESE
    if kana >= 0.8 * total:
        return JAPANESE
    return None


def archive_language(archive: Path) -> str | None:
    try:
        with zipfile.ZipFile(archive) as bundle:
            _title, _revision, banks = _read_archive_metadata(bundle, Path(archive))
            return _archive_language(bundle, banks)
    except (OSError, ValueError, zipfile.BadZipFile):
        return None


def _read_archive_metadata(bundle: zipfile.ZipFile, archive: Path) -> tuple[str, str, list[str]]:
    """Return title, revision and bank names, or raise ValueError; shared with
    `import_yomitan` so inspection and import agree."""

    try:
        index = json.loads(bundle.read("index.json"))
    except KeyError as exc:
        raise ValueError("This ZIP does not contain a Yomitan index.json") from exc
    except ValueError as exc:
        raise ValueError(f"index.json is not readable JSON: {exc}") from exc
    if not isinstance(index, dict):
        raise ValueError("index.json is not a Yomitan dictionary index")
    title = str(index.get("title") or archive.stem).strip()
    revision = str(index.get("revision") or "")
    banks = sorted(
        (
            name
            for name in bundle.namelist()
            if _TERM_BANK_RE.match(name) or _KANJI_BANK_RE.match(name)
        ),
        key=_natural_bank_key,
    )
    if not banks:
        raise ValueError("No term_bank*.json or kanji_bank*.json files were found")
    return title, revision, banks


def inspect_archive(archive: Path) -> ArchiveSummary:
    """Report whether a file could be imported, and what it is."""

    archive = Path(archive)
    if not archive.is_file():
        return ArchiveSummary(archive, False, problem="not a file")
    try:
        with zipfile.ZipFile(archive) as bundle:
            title, revision, banks = _read_archive_metadata(bundle, archive)
            language = _archive_language(bundle, banks)
    except zipfile.BadZipFile:
        return ArchiveSummary(archive, False, problem="not a ZIP archive")
    except ValueError as exc:
        return ArchiveSummary(archive, False, problem=str(exc))
    except OSError as exc:
        return ArchiveSummary(archive, False, problem=f"unreadable: {exc}")
    return ArchiveSummary(archive, True, title, revision, len(banks), language=language)


@dataclass(frozen=True)
class InstalledDictionary:
    id: int
    title: str
    revision: str
    entry_count: int
    enabled: bool
    priority: int
    # Below _IMPORT_FORMAT_VERSION, `doctor` asks for a re-import.
    format_version: int = 0


@dataclass(frozen=True)
class ImportProgress:
    phase: str
    elapsed: float
    title: str = ""
    action: str = ""
    bank_index: int = 0
    bank_count: int = 0
    processed_entries: int = 0
    stored_entries: int = 0
    skipped_entries: int = 0
    bytes_processed: int = 0
    bytes_total: int = 0


def database_path(language: str = JAPANESE) -> Path:
    """Each language keeps its own dictionaries; Japanese keeps the original file."""

    name = "dictionaries-zh.sqlite3" if language == CHINESE else "dictionaries.sqlite3"
    return data_home() / name


class DictionaryDatabase:
    def __init__(self, path: Path | None = None, language: str = JAPANESE):
        self.language = language
        self.path = path or database_path(language)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._local = threading.local()
        self._initialize()

    def _connection(self) -> sqlite3.Connection:
        connection = getattr(self._local, "connection", None)
        if connection is None:
            connection = sqlite3.connect(self.path, timeout=30)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys=ON")
            connection.execute("PRAGMA journal_mode=WAL")
            self._local.connection = connection
        return connection

    def _initialize(self) -> None:
        connection = self._connection()
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS dictionaries (
                id INTEGER PRIMARY KEY,
                title TEXT NOT NULL UNIQUE,
                revision TEXT NOT NULL DEFAULT '',
                source_hash TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                priority INTEGER NOT NULL DEFAULT 0,
                entry_count INTEGER NOT NULL DEFAULT 0,
                imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                format_version INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS terms (
                id INTEGER PRIMARY KEY,
                dictionary_id INTEGER NOT NULL REFERENCES dictionaries(id) ON DELETE CASCADE,
                expression TEXT NOT NULL,
                reading TEXT NOT NULL DEFAULT '',
                definitions_json TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '',
                score INTEGER NOT NULL DEFAULT 0,
                sequence INTEGER NOT NULL DEFAULT 0,
                rules TEXT NOT NULL DEFAULT '',
                sections_json TEXT NOT NULL DEFAULT ''
            );
            CREATE INDEX IF NOT EXISTS terms_expression ON terms(expression);
            CREATE INDEX IF NOT EXISTS terms_reading ON terms(reading);
            CREATE INDEX IF NOT EXISTS terms_dictionary ON terms(dictionary_id);
            """
        )
        # Columns added since a database was created; ADD COLUMN doesn't rewrite the table.
        for table, column, definition in (
            ("terms", "rules", "rules TEXT NOT NULL DEFAULT ''"),
            ("terms", "sections_json", "sections_json TEXT NOT NULL DEFAULT ''"),
            (
                "dictionaries",
                "format_version",
                "format_version INTEGER NOT NULL DEFAULT 0",
            ),
        ):
            existing = {
                row["name"] for row in connection.execute(f"PRAGMA table_info({table})")
            }
            if column not in existing:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {definition}")
        connection.commit()

    def import_yomitan(
        self,
        archive: Path,
        progress_callback: Callable[[ImportProgress], None] | None = None,
    ) -> InstalledDictionary:
        archive = Path(archive)
        started = time.monotonic()

        def emit(phase: str, **values: Any) -> None:
            if progress_callback is None:
                return
            try:
                progress_callback(
                    ImportProgress(
                        phase=phase,
                        elapsed=time.monotonic() - started,
                        **values,
                    )
                )
            except Exception:
                # Progress reporting must never fail the import.
                pass

        digest = _source_digest(
            archive,
            lambda processed, total: emit(
                "hashing",
                bytes_processed=processed,
                bytes_total=total,
            ),
        )
        emit("metadata")
        with zipfile.ZipFile(archive) as bundle:
            title, revision, banks = _read_archive_metadata(bundle, archive)

            connection = self._connection()
            with connection:
                previous = connection.execute(
                    "SELECT id, priority, enabled, source_hash FROM dictionaries WHERE title=?",
                    (title,),
                ).fetchone()
                if previous and previous["source_hash"] == digest:
                    installed = self.get_dictionary(previous["id"])
                    emit(
                        "unchanged",
                        title=installed.title,
                        action="unchanged",
                        bank_count=len(banks),
                        stored_entries=installed.entry_count,
                    )
                    return installed
                if previous:
                    action = "replaced"
                    dictionary_id = int(previous["id"])
                    connection.execute("DELETE FROM terms WHERE dictionary_id=?", (dictionary_id,))
                    connection.execute(
                        "UPDATE dictionaries SET revision=?, source_hash=?, format_version=?, imported_at=CURRENT_TIMESTAMP WHERE id=?",
                        (revision, digest, _IMPORT_FORMAT_VERSION, dictionary_id),
                    )
                else:
                    action = "imported"
                    priority = connection.execute(
                        "SELECT COALESCE(MAX(priority), -1) + 1 FROM dictionaries"
                    ).fetchone()[0]
                    cursor = connection.execute(
                        "INSERT INTO dictionaries(title, revision, source_hash, priority, format_version) VALUES(?,?,?,?,?)",
                        (title, revision, digest, priority, _IMPORT_FORMAT_VERSION),
                    )
                    dictionary_id = int(cursor.lastrowid)

                rows: list[tuple[Any, ...]] = []
                count = 0
                processed = 0
                for bank_index, bank in enumerate(banks, 1):
                    emit(
                        "importing",
                        title=title,
                        action=action,
                        bank_index=bank_index,
                        bank_count=len(banks),
                        processed_entries=processed,
                        stored_entries=count,
                        skipped_entries=processed - count,
                    )
                    payload = json.loads(bundle.read(bank))
                    if not isinstance(payload, list):
                        continue
                    for raw in payload:
                        processed += 1
                        record = (
                            _term_record(raw)
                            if _TERM_BANK_RE.match(bank)
                            else _kanji_record(raw)
                        )
                        if record is None:
                            continue
                        (
                            expression,
                            reading,
                            definitions,
                            tags,
                            score,
                            sequence,
                            rules,
                            sections,
                        ) = record
                        rows.append(
                            (
                                dictionary_id,
                                expression,
                                reading,
                                json.dumps(definitions, ensure_ascii=False),
                                _encode_tags(tags),
                                score,
                                sequence,
                                rules,
                                sections,
                            )
                        )
                        count += 1
                        if len(rows) >= 2000:
                            connection.executemany(
                                _INSERT_TERM,
                                rows,
                            )
                            rows.clear()
                            emit(
                                "importing",
                                title=title,
                                action=action,
                                bank_index=bank_index,
                                bank_count=len(banks),
                                processed_entries=processed,
                                stored_entries=count,
                                skipped_entries=processed - count,
                            )
                    emit(
                        "importing",
                        title=title,
                        action=action,
                        bank_index=bank_index,
                        bank_count=len(banks),
                        processed_entries=processed,
                        stored_entries=count,
                        skipped_entries=processed - count,
                    )
                if rows:
                    connection.executemany(
                        _INSERT_TERM,
                        rows,
                    )
                connection.execute(
                    "UPDATE dictionaries SET entry_count=? WHERE id=?",
                    (count, dictionary_id),
                )
        self.clear_lookup_cache()
        installed = self.get_dictionary(dictionary_id)
        emit(
            "complete",
            title=installed.title,
            action=action,
            bank_index=len(banks),
            bank_count=len(banks),
            processed_entries=processed,
            stored_entries=count,
            skipped_entries=processed - count,
        )
        return installed

    def get_dictionary(self, dictionary_id: int) -> InstalledDictionary:
        row = self._connection().execute(
            "SELECT * FROM dictionaries WHERE id=?", (dictionary_id,)
        ).fetchone()
        if not row:
            raise KeyError(dictionary_id)
        return InstalledDictionary(
            id=int(row["id"]),
            title=str(row["title"]),
            revision=str(row["revision"]),
            entry_count=int(row["entry_count"]),
            enabled=bool(row["enabled"]),
            priority=int(row["priority"]),
            format_version=int(row["format_version"] or 0),
        )

    def list_dictionaries(self) -> tuple[InstalledDictionary, ...]:
        rows = self._connection().execute(
            "SELECT * FROM dictionaries ORDER BY priority, title COLLATE NOCASE"
        ).fetchall()
        return tuple(
            InstalledDictionary(
                id=int(row["id"]),
                title=str(row["title"]),
                revision=str(row["revision"]),
                entry_count=int(row["entry_count"]),
                enabled=bool(row["enabled"]),
                priority=int(row["priority"]),
            format_version=int(row["format_version"] or 0),
            )
            for row in rows
        )

    def remove_dictionary(self, dictionary_id: int) -> InstalledDictionary:
        installed = self.get_dictionary(dictionary_id)
        with self._connection():
            self._connection().execute("DELETE FROM dictionaries WHERE id=?", (dictionary_id,))
        self.clear_lookup_cache()
        return installed

    def set_enabled(self, dictionary_id: int, enabled: bool) -> None:
        with self._connection():
            self._connection().execute(
                "UPDATE dictionaries SET enabled=? WHERE id=?",
                (int(enabled), dictionary_id),
            )
        self.clear_lookup_cache()

    @lru_cache(maxsize=1024)
    def _entries_for(self, term: str) -> tuple[DictionaryEntry, ...]:
        chinese = self.language == CHINESE
        # Chinese text is never written in its pinyin reading.
        match = "t.expression=?" if chinese else "(t.expression=? OR t.reading=?)"
        rows = self._connection().execute(
            f"""
            SELECT t.*, d.title AS dictionary_title, d.priority
            FROM terms t JOIN dictionaries d ON d.id=t.dictionary_id
            WHERE d.enabled=1 AND {match}
            ORDER BY d.priority, t.score DESC, length(t.expression) DESC
            LIMIT 256
            """,
            (term,) if chinese else (term, term),
        ).fetchall()
        entries = tuple(
            DictionaryEntry(
                expression=str(row["expression"]),
                reading=marked(str(row["reading"])) if chinese else str(row["reading"]),
                definitions=definitions,
                dictionary=str(row["dictionary_title"]),
                tags=_decode_tags(str(row["tags"])),
                score=int(row["score"]),
                rules=str(row["rules"] or ""),
                senses=senses,
                forms=forms,
                attribution=attribution,
            )
            for row in rows
            for definitions in (tuple(json.loads(row["definitions_json"])),)
            for senses, forms, attribution in (
                _decode_sections(_row_value(row, "sections_json"), definitions),
            )
        )
        return _order_lookup_entries(entries)[:64]

    def clear_lookup_cache(self) -> None:
        self._entries_for.cache_clear()

    def _resolve_redirects(
        self, entries: tuple[DictionaryEntry, ...]
    ) -> tuple[DictionaryEntry, ...]:
        """Give a pointer-only entry (沁みつく → 染み付く) its target's meaning, or
        drop it when the target is already shown. One hop only."""

        shown = {entry.expression for entry in entries}
        resolved: list[DictionaryEntry] = []
        for entry in entries:
            target = _redirect_target(entry)
            if not target:
                resolved.append(entry)
                continue
            # Includes a pointer back to itself.
            if target in shown:
                continue
            source = next(
                (
                    other
                    for other in self._entries_for(target)
                    if other.expression == target and not _redirect_target(other)
                ),
                None,
            )
            if source is None:
                resolved.append(entry)
                continue
            resolved.append(
                replace(
                    entry,
                    # The target's reading, unless the pointer has its own.
                    reading=(
                        entry.reading
                        if entry.reading and entry.reading != entry.expression
                        else source.reading
                    ),
                    definitions=source.definitions,
                    senses=source.senses,
                    forms=source.forms or entry.forms,
                    attribution=source.attribution or entry.attribution,
                    tags=tuple(dict.fromkeys((*entry.tags, *source.tags))),
                    redirect=target,
                )
            )
        return tuple(resolved) if resolved else entries

    def _entries_at(self, surface: str) -> tuple[tuple[DictionaryEntry, ...], Candidate | None]:
        """Entries for one surface form, with the candidate that matched it."""

        # Chinese words do not inflect.
        candidates = (Candidate(surface),) if self.language == CHINESE else deinflect(surface)
        for candidate in candidates:
            entries = _entries_permitting(candidate, self._entries_for(candidate.term))
            entries = self._resolve_redirects(entries) if entries else entries
            if entries:
                return entries, candidate
        return (), None

    def _shadowed_by_a_name(self, tail: str, length: int) -> tuple[DictionaryEntry, ...]:
        """Non-name entries for the longest prefix of `tail` shorter than `length`,
        shown when the longest match found only names (魚の in 魚のように)."""

        for end in range(length - 1, 0, -1):
            surface = tail[:end].rstrip()
            if not surface:
                continue
            entries, _ = self._entries_at(surface)
            ordinary = tuple(
                entry for entry in entries if _entry_category(entry) != "name"
            )
            if ordinary:
                return ordinary
        return ()

    def alternative_readings(
        self,
        text: str,
        start: int,
        alternatives: Sequence[Sequence[tuple[str, float]]],
        primary: LookupResult,
        limit: int,
    ) -> tuple[AlternativeReading, ...]:
        """Words the line would spell from `start` with one character swapped for a
        recogniser runner-up. See docs/internals.md, "Alternative readings"."""

        if limit <= 0 or len(alternatives) != len(text) or not 0 <= start < len(text):
            return ()
        found: dict[str, AlternativeReading] = {}
        for position in range(start, min(len(text), start + _ALTERNATIVE_REACH)):
            for character, probability in alternatives[position]:
                swapped = text[:position] + character + text[position + 1 :]
                result = self.lookup(swapped, start)
                if (
                    not result.entries
                    or result.consumed < 2
                    or start + result.consumed <= position
                    or result.source == primary.source
                ):
                    continue
                known = found.get(result.source)
                if known is not None and known.probability >= probability:
                    continue
                general = [
                    entry for entry in result.entries if _entry_category(entry) == "general"
                ]
                found[result.source] = AlternativeReading(
                    source=result.source,
                    probability=probability,
                    entry=(general or list(result.entries))[0],
                )
        ordered = sorted(found.values(), key=lambda reading: -reading.probability)
        return tuple(ordered[:limit])

    def lookup(self, text: str, start: int = 0, maximum: int = 32) -> LookupResult:
        normalized = _normalize_in_place(text)
        if start < 0 or start >= len(normalized):
            return LookupResult(normalized, "", 0)
        tail = normalized[start : start + maximum]
        tail = tail.split("\n", 1)[0]
        for end in range(len(tail), 0, -1):
            surface = tail[:end].rstrip()
            if not surface:
                continue
            entries, candidate = self._entries_at(surface)
            if entries and candidate is not None:
                if all(_entry_category(entry) == "name" for entry in entries):
                    entries = entries + self._shadowed_by_a_name(tail, len(surface))
                return LookupResult(
                    source=surface,
                    matched=candidate.term,
                    consumed=len(surface),
                    entries=entries,
                    deinflected=bool(candidate.reasons),
                    reasons=candidate.reasons,
                )
        return LookupResult(tail[:1], tail[:1], 1)


__all__ = [
    "ArchiveSummary",
    "DictionaryDatabase",
    "archive_language",
    "database_path",
    "inspect_archive",
    "ImportProgress",
    "InstalledDictionary",
    "_glossary_parts",
    "_glossary_strings",
    "_order_lookup_entries",
]
