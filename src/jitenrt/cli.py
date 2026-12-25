from __future__ import annotations

import argparse
import json
import os
import platform
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from . import APP_ID, APP_NAME, APP_SLUG, __version__
from .capture import CaptureUnavailable, capture_backend_name, display_session
from .config import Config, config_home, data_home, service_log_path
from .dictionaries import DictionaryDatabase, ImportProgress, archive_language, inspect_archive
from .language import (
    CHINESE,
    JAPANESE,
    LANGUAGE_ALIASES,
    language_code,
    language_name,
    selected_language,
)
from .live import REGION_DELAY_LIMIT, REGION_DELAY_SECONDS
from .trigger import DEFAULT_TRIGGER_KEY, TRIGGER_KEYS, key_label, trigger_key_problem


# Starts a bare service; `start` then asks it for live mode like any later call.
SERVICE_ARGUMENT = "--service"
# Commands that import Gtk; the forwarded ones do so through application.py.
FORWARDED_COMMANDS = frozenset({"start", "stop", "live-region", "change-monitor"})
GTK_COMMANDS = FORWARDED_COMMANDS | {"install", "doctor", "dict-import-all"}

HOVER_BACKDROP_OPTIONS = {
    "off": "use the original gold hover tint",
    "translucent": "darken the original pixels without replacing the glyphs",
    "binarized": "show extracted white glyphs on an opaque black tile",
}

# The engines each language can read with; Japanese ones map to a stored ocr.backend.
OCR_BACKEND_OPTIONS = {
    "meiki": "MeikiOCR, trained on game text: much faster, weaker on stylised names [Recommended]",
    "default": "PaddleOCR detection with MangaOCR recognition",
}
OCR_BACKEND_VALUES = {"default": "auto", "meiki": "meiki"}
CHINESE_OCR_OPTIONS = {"paddle": "PaddleOCR with its simplified-Chinese model"}
OCR_ENGINE_NAMES = {"meiki": "MeikiOCR", "default": "PaddleOCR with MangaOCR", "paddle": "PaddleOCR"}
# The files pponnxcr reads for simplified Chinese.
CHINESE_PADDLE_FILES = ("ch_PP-OCRv3_det_infer.onnx", "ch_PP-OCRv3_rec_infer.onnx", "ppocr_keys_v1.txt")


def ocr_options(language: str) -> dict[str, str]:
    return CHINESE_OCR_OPTIONS if language == CHINESE else OCR_BACKEND_OPTIONS


def current_ocr(config: Config, language: str) -> str:
    if language == CHINESE:
        return "paddle"
    return "meiki" if str(config.get("ocr.backend", "meiki")) == "meiki" else "default"


def dictionaries_for(config: Config | None = None) -> DictionaryDatabase:
    """The selected language's dictionaries."""

    return DictionaryDatabase(language=selected_language(config or Config()))
from .models import DiagnosticItem
from .ocr import backend_diagnostics


def diagnostics() -> tuple[DiagnosticItem, ...]:
    items: list[DiagnosticItem] = []
    items.append(DiagnosticItem("Python", sys.version_info >= (3, 11), platform.python_version()))
    language = selected_language(Config())
    items.append(DiagnosticItem("Language", True, f"{language_name(language)}; {APP_SLUG} language"))
    session = display_session()
    items.append(
        DiagnosticItem(
            "Display session",
            session in ("wayland", "x11"),
            session,
        )
    )
    from .display_check import check_display

    # Before importing Gtk, which connects to the display.
    display = check_display()
    try:
        if not display.usable:
            raise RuntimeError("not loaded, see GTK display")
        import gi
        import cairo

        gi.require_foreign("cairo")
        gi.require_version("Gtk", "4.0")
        from gi.repository import Gtk

        items.append(
            DiagnosticItem(
                "GTK4 + Cairo",
                True,
                f"GTK {Gtk.get_major_version()}.{Gtk.get_minor_version()}, Cairo bridge found",
            )
        )
    except Exception as exc:
        items.append(DiagnosticItem("GTK4 + Cairo", False, str(exc)))
    items.append(DiagnosticItem("GTK display", display.usable, display.detail))
    try:
        selected_capture = capture_backend_name(Config())
        items.append(DiagnosticItem("Capture backend", True, selected_capture))
    except Exception as exc:
        selected_capture = "unavailable"
        items.append(DiagnosticItem("Capture backend", False, str(exc)))
    if selected_capture == "portal":
        try:
            import gi

            gi.require_version("Gst", "1.0")
            from gi.repository import Gst

            Gst.init(None)
            available = Gst.ElementFactory.find("pipewiresrc") is not None
            items.append(DiagnosticItem("GStreamer PipeWire", available, "pipewiresrc found" if available else "pipewiresrc missing"))
        except Exception as exc:
            items.append(DiagnosticItem("GStreamer PipeWire", False, str(exc)))
        pipewire_module_dir = os.environ.get("PIPEWIRE_MODULE_DIR")
        pipewire_config_dir = os.environ.get("PIPEWIRE_CONFIG_DIR")
        if pipewire_module_dir or pipewire_config_dir:
            protocol_module = Path(pipewire_module_dir or "") / "libpipewire-module-protocol-native.so"
            client_config = Path(pipewire_config_dir or "") / "client.conf"
            runtime_ok = protocol_module.is_file() and client_config.is_file()
            missing = []
            if not protocol_module.is_file():
                missing.append("protocol-native module")
            if not client_config.is_file():
                missing.append("client.conf")
            items.append(
                DiagnosticItem(
                    "Bundled PipeWire runtime",
                    runtime_ok,
                    "modules and client configuration found"
                    if runtime_ok
                    else "missing " + ", ".join(missing),
                )
            )
    elif selected_capture == "x11":
        try:
            from PIL import features

            xcb = features.check_feature("xcb")
            detail = "Pillow XCB capture found" if xcb else "Pillow XCB capture missing"
            items.append(DiagnosticItem("X11 capture", bool(xcb), detail))
        except Exception as exc:
            items.append(DiagnosticItem("X11 capture", False, str(exc)))
    details = backend_diagnostics()
    onnx_ok = not details["onnxruntime"].startswith("unavailable")
    model_ok = not details["paddle_models"].startswith("unavailable")
    items.append(DiagnosticItem("ONNX Runtime", onnx_ok, details["onnxruntime"]))
    if language == CHINESE:
        missing = [
            name for name in CHINESE_PADDLE_FILES
            if not model_ok or not (Path(details["paddle_models"]) / name).is_file()
        ]
        detail = f"missing {', '.join(missing)}" if missing else details["paddle_models"]
        items.append(DiagnosticItem("Chinese PaddleOCR models", not missing, detail))
    else:
        items.append(DiagnosticItem("Japanese PaddleOCR models", model_ok, details["paddle_models"]))
    # Dictionaries imported without conjugation classes break deinflection.
    try:
        from .dictionaries import _IMPORT_FORMAT_VERSION

        installed = dictionaries_for().list_dictionaries()
    except Exception as exc:
        items.append(DiagnosticItem("Dictionaries", False, str(exc)))
    else:
        stale = [
            dictionary
            for dictionary in installed
            if dictionary.enabled
            and dictionary.format_version < _IMPORT_FORMAT_VERSION
        ]
        if not installed:
            items.append(
                DiagnosticItem(
                    "Dictionaries",
                    True,
                    f"no {language_name(language)} dictionaries installed; "
                    f"run '{command_name()} dict-import-all'",
                )
            )
        elif stale:
            names = ", ".join(dictionary.title for dictionary in stale)
            items.append(
                DiagnosticItem(
                    "Dictionaries",
                    False,
                    f"{names} were imported by an older version, so inflected "
                    "words may only resolve to single Kanji and entries may "
                    "list forms, examples and sources as definitions. Re-import "
                    f"each original ZIP with '{command_name()} dict-import FILE.zip'",
                )
            )
        else:
            items.append(
                DiagnosticItem(
                    "Dictionaries",
                    True,
                    f"{len(installed)} installed, all carrying conjugation data",
                )
            )

    # Both read Japanese only.
    if language == JAPANESE:
        items.extend(_japanese_engine_diagnostics())
    if selected_capture == "portal":
        portal_candidates = tuple(
            Path(candidate)
            for candidate in (
                shutil.which("xdg-desktop-portal"),
                "/usr/libexec/xdg-desktop-portal",
                "/usr/lib/xdg-desktop-portal",
            )
            if candidate
        )
        portal = next((candidate for candidate in portal_candidates if candidate.is_file()), None)
        items.append(DiagnosticItem("XDG desktop portal", portal is not None, str(portal or "not found")))
    items.append(DiagnosticItem("Live mode trigger", *live_trigger_diagnostic(Config())))
    items.append(DiagnosticItem("Anki", *anki_diagnostic(Config())))
    return tuple(items)


def _japanese_engine_diagnostics() -> list[DiagnosticItem]:
    from .mangaocr import missing_model_files, model_directory

    items = []
    absent = missing_model_files()
    if absent:
        # Only a failure when "manga" is chosen; "auto" falls back to PaddleOCR.
        required = str(Config().get("ocr.backend", "auto")).casefold() == "manga"
        items.append(
            DiagnosticItem(
                "MangaOCR model",
                not required,
                f"not found ({', '.join(absent)} missing); "
                "this build reads with PaddleOCR only",
            )
        )
    else:
        items.append(DiagnosticItem("MangaOCR model", True, str(model_directory())))
    items.append(DiagnosticItem("MeikiOCR models", *meiki_diagnostic(Config())))
    return items


def anki_diagnostic(config: Config, connect=None) -> tuple[bool, str]:
    """Whether the popup's + can add cards; Anki being closed is not a fault."""

    from .anki import NOTE_TYPE, AnkiConnect, AnkiError, AnkiUnavailable

    language = selected_language(config)
    if language != JAPANESE:
        return True, f"not available for {language_name(language)}; cards are Japanese-only for now"
    if not bool(config.get("anki.enabled", False)):
        return True, f"not set up (optional; {APP_SLUG} anki-setup)"
    deck = str(config.get("anki.deck", ""))
    try:
        client = (connect or AnkiConnect)(str(config.get("anki.url", "")))
        client.check_version()
        if deck not in client.deck_names():
            return False, f'deck "{deck}" not found; {APP_SLUG} anki-change-deck'
        if NOTE_TYPE not in client.request("modelNames"):
            return False, f"the {NOTE_TYPE} note type is gone; {APP_SLUG} anki-setup"
    except AnkiUnavailable:
        return True, f'cards go to "{deck}"; Anki is not open right now'
    except AnkiError as exc:
        return False, str(exc)
    return True, f'cards go to "{deck}" through AnkiConnect'


def meiki_diagnostic(config: Config) -> tuple[bool, str]:
    """A problem only when Meiki is chosen and its models are missing."""

    from .meiki import missing_model_files, model_directory

    chosen = str(config.get("ocr.backend", "auto")) == "meiki"
    absent = missing_model_files()
    if not absent:
        return True, f"{model_directory()}{' (in use)' if chosen else ''}"
    if chosen:
        return False, (
            f"chosen with ocr-backend, but not found ({', '.join(absent)} missing); "
            "reading falls back to the default pipeline"
        )
    return True, "not installed (optional)"


def live_trigger_diagnostic(config: Config, load_library=None) -> tuple[bool, str]:
    """Can live mode hear its trigger key, and on which X displays right now."""

    from .displays import desktop_display, watched_displays
    from .keywatch import load_library as load_like_the_watcher

    load_library = load_library or load_like_the_watcher
    missing = [name for name in ("X11", "Xi") if load_library(name) is None]
    if missing:
        return False, f"lib{' and lib'.join(missing)} not found; the trigger key cannot be heard"
    key = str(config.get("live.trigger_key", "Shift_L"))
    if bool(config.get("live.watch_gamescope", True)):
        displays = watched_displays()
    else:
        desktop = desktop_display()
        displays = (desktop,) if desktop is not None else ()
    if not displays:
        return False, "no X display to watch; games under XWayland need DISPLAY set"
    watched = ", ".join(f"{display.name} ({display.source})" for display in displays)
    return True, f"{key} on {watched}"


def _live_region_show() -> int:
    from .ocr import tile_settings, tiles_touching

    config = Config()
    saved = config.get("live.region")
    if not isinstance(saved, dict) or "box" not in saved or "frame" not in saved:
        print("No live region is saved; peeks read the whole frame.")
        print(f"Set one with: {APP_SLUG} live-region")
        return 0
    left, top, right, bottom = (int(value) for value in saved["box"])
    width, height = (int(value) for value in saved["frame"])
    touched, total = tiles_touching((width, height), (left, top, right, bottom), *tile_settings(config))
    print(f"Live region: x {left}-{right}, y {top}-{bottom} on a {width}x{height} frame")
    print(f"Detection runs {touched} of {total} tiles; frames of another size read in full.")
    print(
        f"Change it with: {APP_SLUG} live-region (captures after {REGION_DELAY_SECONDS:g} s)    "
        f"Clear it with: {APP_SLUG} live-region --clear"
    )
    return 0


def _doctor(as_json: bool) -> int:
    items = diagnostics()
    if as_json:
        print(json.dumps([item.__dict__ for item in items], indent=2, ensure_ascii=False))
    else:
        print(f"{APP_NAME} {__version__}")
        print(f"Config: {config_home()}")
        print(f"Data:   {data_home()}")
        for item in items:
            print(f"[{'OK' if item.ok else '!!'}] {item.name}: {item.detail}")
    return 0 if all(item.ok for item in items) else 1


def _format_import_progress(progress: ImportProgress) -> str:
    elapsed = f"{progress.elapsed:.1f}s"
    if progress.phase == "hashing":
        total = max(1, progress.bytes_total)
        percent = min(100, round(progress.bytes_processed / total * 100))
        done = progress.bytes_processed / (1024 * 1024)
        size = progress.bytes_total / (1024 * 1024)
        return f"Verifying ZIP: {done:.1f}/{size:.1f} MiB ({percent}%)  ·  {elapsed}"
    if progress.phase == "metadata":
        return f"Reading Yomitan metadata…  ·  {elapsed}"
    if progress.phase == "importing":
        rate = progress.stored_entries / max(0.001, progress.elapsed)
        return (
            f"{progress.action.title()} {progress.title}: "
            f"bank {progress.bank_index}/{progress.bank_count}  ·  "
            f"{progress.processed_entries:,} read  ·  "
            f"{progress.stored_entries:,} stored  ·  "
            f"{rate:,.0f}/s  ·  {elapsed}"
        )
    if progress.phase == "unchanged":
        return (
            f"Already current: {progress.title}  ·  "
            f"{progress.stored_entries:,} entries  ·  {elapsed}"
        )
    return (
        f"{progress.action.title()} {progress.title}: "
        f"{progress.stored_entries:,} entries  ·  {elapsed}"
    )


class _ImportReporter:
    def __init__(self) -> None:
        self.latest: ImportProgress | None = None
        self._interactive = sys.stderr.isatty()
        self._last_signature: tuple[object, ...] | None = None
        self._line_open = False

    def __call__(self, progress: ImportProgress) -> None:
        self.latest = progress
        line = _format_import_progress(progress)
        if self._interactive:
            print(f"\r{line}\033[K", end="", file=sys.stderr, flush=True)
            self._line_open = True
            return
        percent_group = (
            progress.bytes_processed * 10 // max(1, progress.bytes_total)
            if progress.phase == "hashing"
            else 0
        )
        signature = (
            progress.phase,
            progress.bank_index,
            progress.processed_entries // 10_000,
            percent_group,
        )
        if signature != self._last_signature:
            print(line, file=sys.stderr, flush=True)
            self._last_signature = signature

    def close_line(self) -> None:
        if self._line_open:
            print(file=sys.stderr, flush=True)
            self._line_open = False


def wrong_language(found: str | None, language: str) -> str | None:
    """Why a dictionary for `found` cannot go into `language`'s store, or None."""

    if found is None or found == language:
        return None
    return (
        f"looks like a {language_name(found)} dictionary, but {language_name(language)} "
        f"is selected; switch with '{APP_SLUG} language {found}' first"
    )


def _dictionary_import(path: Path, language: str | None = None, checked: bool = False) -> int:
    language = language or selected_language(Config())
    problem = None if checked else wrong_language(archive_language(path), language)
    if problem:
        print(f"Dictionary import refused: {Path(path).name} {problem}.", file=sys.stderr)
        return 1
    reporter = _ImportReporter()
    database = DictionaryDatabase(language=language)
    try:
        installed = database.import_yomitan(path, progress_callback=reporter)
    except Exception as exc:
        reporter.close_line()
        print(f"Dictionary import failed: {exc}", file=sys.stderr)
        return 1
    reporter.close_line()
    progress = reporter.latest
    if progress is None:
        print(f"Imported: {installed.title}")
        print(f"  Entries stored: {installed.entry_count:,}")
        return 0
    if progress.action == "unchanged":
        print(f"Already current: {installed.title}")
        print(f"  Existing entries: {installed.entry_count:,}")
        print(f"  ZIP hash verified in {progress.elapsed:.1f}s")
        return 0
    print(f"Dictionary {progress.action}: {installed.title}")
    print(f"  Bank files:       {progress.bank_count:,}")
    print(f"  Entries read:     {progress.processed_entries:,}")
    print(f"  Entries stored:   {progress.stored_entries:,}")
    print(f"  Entries skipped:  {progress.skipped_entries:,}")
    print(f"  Elapsed:          {progress.elapsed:.1f}s")
    print(f"  Database:         {database.path}")
    return 0


def _dictionary_import_all(
    archives: list[Path] | None = None,
    assume_yes: bool = False,
    *,
    chooser: Callable[[], tuple[Path, ...]] | None = None,
    input_func: Callable[[str], str] | None = None,
    language: str | None = None,
) -> int:
    """Select several Yomitan ZIPs, check them, then import the usable ones."""

    from dataclasses import replace

    from .installation import ask_yes_no, select_dictionary_archives

    language = language or selected_language(Config())
    if archives:
        selected: tuple[Path, ...] = tuple(Path(item) for item in archives)
    else:
        pick = chooser or select_dictionary_archives
        try:
            selected = pick()
        except Exception as exc:
            print(f"Dictionary chooser failed: {exc}", file=sys.stderr)
            return 1
        if not selected:
            print("No dictionary archives were selected.")
            return 0

    # A file picked twice is imported once.
    summaries = [inspect_archive(path) for path in dict.fromkeys(selected)]
    summaries = [
        replace(summary, valid=False, problem=problem)
        if summary.valid and (problem := wrong_language(summary.language, language))
        else summary
        for summary in summaries
    ]
    usable = [summary for summary in summaries if summary.valid]
    rejected = [summary for summary in summaries if not summary.valid]

    print(f"Selected {len(summaries)} file{'s' if len(summaries) != 1 else ''}:")
    if usable:
        print("\n  Importable:")
        width = max(len(summary.path.name) for summary in usable)
        for summary in usable:
            revision = f" [{summary.revision}]" if summary.revision else ""
            print(
                f"    {summary.path.name:<{width}}  {summary.title}{revision}"
                f"  ({summary.bank_count:,} banks)"
            )
    if rejected:
        print("\n  Not importable:")
        width = max(len(summary.path.name) for summary in rejected)
        for summary in rejected:
            print(f"    {summary.path.name:<{width}}  {summary.problem}")
    print("")

    if not usable:
        print(
            f"None of the selected files is a {language_name(language)} Yomitan dictionary.",
            file=sys.stderr,
        )
        return 1

    if not assume_yes:
        count = len(usable)
        try:
            proceed = ask_yes_no(
                f"Import {count} dictionar{'ies' if count != 1 else 'y'}?",
                default=True,
                input_func=input_func,
            )
        except Exception:
            proceed = False
        if not proceed:
            print("Nothing was imported.")
            return 0

    failures = 0
    for summary in usable:
        print("")
        print(f"Importing {summary.path.name}")
        if _dictionary_import(summary.path, language, checked=True) != 0:
            failures += 1

    print("")
    print("Import summary:")
    print(f"  Imported: {len(usable) - failures} of {len(usable)}")
    if failures:
        print(f"  Failed:   {failures}", file=sys.stderr)
    return 1 if failures else 0


def _print_dictionaries(language: str) -> None:
    dictionaries = DictionaryDatabase(language=language).list_dictionaries()
    name = language_name(language)
    if not dictionaries:
        print(f"No {name} dictionaries imported. Import with: {command_name()} dict-import-all")
        return
    print(f"{name} dictionaries:")
    for dictionary in dictionaries:
        status = "enabled" if dictionary.enabled else "disabled"
        print(f"{dictionary.id}\t{status}\t{dictionary.entry_count}\t{dictionary.title}")


def _dictionary_list(as_json: bool) -> int:
    language = selected_language(Config())
    if as_json:
        dictionaries = DictionaryDatabase(language=language).list_dictionaries()
        print(json.dumps([dictionary.__dict__ for dictionary in dictionaries], ensure_ascii=False, indent=2))
    else:
        _print_dictionaries(language)
    return 0


def _dictionary_remove(dictionary_id: int) -> int:
    database = dictionaries_for()
    try:
        removed = database.remove_dictionary(dictionary_id)
    except KeyError:
        print(f"Dictionary ID {dictionary_id} was not found.", file=sys.stderr)
        print(f"Run '{APP_SLUG} dict-list' to see installed dictionary IDs.", file=sys.stderr)
        return 1
    print(f"Removed dictionary {removed.id}: {removed.title}")
    print(f"  Entries deleted: {removed.entry_count:,}")
    print(f"  Database:        {database.path}")
    return 0


def _ocr_file(path: Path, as_json: bool) -> int:
    from PIL import Image

    from .ocr import OcrEngine

    with Image.open(path) as image:
        regions = OcrEngine(Config()).recognize(image)
    if as_json:
        payload = [
            {
                "text": region.text,
                "confidence": region.confidence,
                "vertical": region.vertical,
                "polygon": [[point.x, point.y] for point in region.polygon],
            }
            for region in regions
        ]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for region in regions:
            print(region.text)
    return 0


def _print_choice_setting(
    label: str,
    current: str,
    command: str,
    choices: dict[str, str],
    config_path: Path,
) -> None:
    print(f"{label}: {current}")
    print("Available options:")
    width = max(len(choice) for choice in choices)
    for choice, description in choices.items():
        marker = "*" if choice == current else " "
        print(f"  {marker} {choice:<{width}}  {description}")
    joined = "|".join(choices)
    print(f"Set with: {command} <{joined}>")
    print(f"Saved in: {config_path}")


def _hover_backdrop(mode: str | None) -> int:
    config = Config()
    if mode is not None:
        config.set("overlay.hover_backdrop", mode)
    current = str(config.get("overlay.hover_backdrop", "binarized"))
    _print_choice_setting(
        "Hover backdrop",
        current,
        f"{APP_SLUG} hover-backdrop",
        HOVER_BACKDROP_OPTIONS,
        config.path,
    )
    if mode is not None:
        _restart_hint()
    return 0


def _ocr_backend(choice: str | None) -> int:
    config = Config()
    language = selected_language(config)
    options = ocr_options(language)
    if choice is not None and choice not in options:
        print(
            f"{OCR_ENGINE_NAMES[choice]} does not read {language_name(language)}. "
            f"Change the language with: {APP_SLUG} language",
            file=sys.stderr,
        )
        return 1
    changed = choice is not None and choice != current_ocr(config, language)
    if changed:
        config.set("ocr.backend", OCR_BACKEND_VALUES[choice])
    _print_choice_setting(
        f"OCR backend for {language_name(language)}",
        current_ocr(config, language),
        f"{APP_SLUG} ocr-backend",
        options,
        config.path,
    )
    if choice == "meiki":
        ok, detail = meiki_diagnostic(config)
        if not ok:
            print(f"Note: MeikiOCR models {detail}.")
    if changed:
        _restart_hint()
    return 0


def _print_engines(config: Config, language: str) -> None:
    current = current_ocr(config, language)
    options = ocr_options(language)
    width = max(len(choice) for choice in options)
    for choice, description in options.items():
        marker = "*" if choice == current else " "
        print(f"  {marker} {choice:<{width}}  {description}")


def _language(requested: str | None) -> int:
    config = Config()
    previous = selected_language(config)
    if requested is not None:
        config.set("language", language_code(requested))
    language = selected_language(config)
    name = language_name(language)
    if requested is None:
        print(f"Language: {name}")
    else:
        print(f"{name} selected.")
        if language == CHINESE and previous != CHINESE:
            japanese_engine = OCR_ENGINE_NAMES[current_ocr(config, JAPANESE)]
            print(
                f"{japanese_engine}, your OCR engine for Japanese, does not read Chinese, "
                "so Chinese reads with PaddleOCR. Choosing Japanese again restores it."
            )
    print(f"OCR engines available for {name}:")
    _print_engines(config, language)
    _print_dictionaries(language)
    aliases = "|".join(LANGUAGE_ALIASES)
    print(f"Set with: {APP_SLUG} language <{aliases}>")
    print(f"Saved in: {config.path}")
    if language != previous:
        _restart_hint()
    return 0


def choose_deck(
    decks: list[str],
    current: str = "",
    *,
    input_func: Callable[[str], str] | None = None,
    output=None,
    error=None,
) -> str | None:
    """Ask which deck new cards go into: one of `decks`, or a new deck named
    JitenRT when there is none. None when the question is abandoned."""

    from .anki import NEW_DECK

    stream = sys.stdout if output is None else output
    error_stream = sys.stderr if error is None else error
    reader = input if input_func is None else input_func
    choices = list(decks)
    labels = list(decks)
    if NEW_DECK not in choices:
        choices.append(NEW_DECK)
        labels.append(f'A new deck named "{NEW_DECK}"')
    preferred = current if current in choices else NEW_DECK
    default = choices.index(preferred) + 1
    print("Which deck should new cards go into?", file=stream)
    for number, label in enumerate(labels, 1):
        suffix = "  (current)" if choices[number - 1] == current else ""
        print(f"  {number}. {label}{suffix}", file=stream)
    while True:
        try:
            answer = reader(f"Deck [1-{len(choices)}, default {default}]: ").strip()
        except (EOFError, KeyboardInterrupt):
            print(file=stream)
            return None
        if not answer:
            return choices[default - 1]
        if answer.isdigit() and 1 <= int(answer) <= len(choices):
            return choices[int(answer) - 1]
        print(f"Enter a number from 1 to {len(choices)}.", file=error_stream)


def _anki_client(config: Config):
    from .anki import AnkiConnect

    return AnkiConnect(str(config.get("anki.url", "")))


def _anki_deck_named(client, name: str) -> str | None:
    """`name` if Anki has that deck; otherwise says so, listing the decks."""

    decks = client.deck_names()
    if name in decks:
        return name
    print(f'Anki has no deck named "{name}". Its decks are:', file=sys.stderr)
    for deck in decks:
        print(f"  {deck}", file=sys.stderr)
    return None


def _anki_setup(deck: str | None, connect=None, input_func=None) -> int:
    from .anki import NEW_DECK, NOTE_TYPE, AnkiError

    config = Config()
    try:
        client = connect(config) if connect else _anki_client(config)
        client.check_version()
        if deck is not None:
            chosen = _anki_deck_named(client, deck)
            if chosen is None:
                return 1
        else:
            chosen = choose_deck(client.deck_names(), str(config.get("anki.deck", "")), input_func=input_func)
            if chosen is None:
                print("Anki setup cancelled; nothing was changed.")
                return 1
        if chosen == NEW_DECK and NEW_DECK not in client.deck_names():
            client.create_deck(NEW_DECK)
            print(f'Created the deck "{NEW_DECK}".')
        _report_note_type(client.ensure_note_type())
    except AnkiError as exc:
        print(f"Anki setup failed: {exc}", file=sys.stderr)
        return 1
    config.set("anki.deck", chosen, save=False)
    config.set("anki.enabled", True)
    print(f'Cards go into "{chosen}". In a peek, click + beside an entry to add it.')
    print(f"Change the deck with: {APP_SLUG} anki-change-deck")
    return 0


def _report_note_type(change: str) -> None:
    from .anki import NOTE_TYPE

    if change == "created":
        print(f'Created the "{NOTE_TYPE}" note type.')
    elif change == "updated":
        print(f'Brought the "{NOTE_TYPE}" note type up to date with this version.')


def _anki_update_cards(connect=None, dictionaries=None) -> int:
    """Bring existing JitenRT cards up to date: the note type gains its new
    fields and loses retired ones, each card's sentence gets furigana, and
    each card without a Meaning gets one from the dictionaries."""

    import html as markup

    from .anki import AnkiError, matching_entry, meaning_html, with_furigana

    config = Config()
    if not bool(config.get("anki.enabled", False)):
        print(f"Anki is not set up yet; run: {APP_SLUG} anki-setup", file=sys.stderr)
        return 1
    database = dictionaries or DictionaryDatabase()
    filled, unknown, read = 0, [], 0
    try:
        client = connect(config) if connect else _anki_client(config)
        client.check_version()
        _report_note_type(client.ensure_note_type())
        for name in client.retire_fields():
            print(f'Removed the "{name}" field, which this version no longer uses.')
            if name == "Picture":
                print("  Its images stay in Anki's media folder until Tools > Check Media deletes them.")
        for note in client.notes():
            fields = {name: value["value"] for name, value in note["fields"].items()}
            sentence = with_furigana(fields.get("Sentence", ""))
            if sentence is not None:
                client.set_field(note["noteId"], "Sentence", sentence)
                read += 1
            if fields.get("Meaning", "").strip():
                continue
            word = markup.unescape(fields.get("Word", "")).strip()
            reading = markup.unescape(fields.get("Reading", "")).strip()
            entry = matching_entry(database, word, reading) if word else None
            if entry is None:
                unknown.append(word or f"note {note['noteId']}")
                continue
            client.set_field(note["noteId"], "Meaning", meaning_html(entry))
            filled += 1
    except AnkiError as exc:
        print(f"Cannot update the cards: {exc}", file=sys.stderr)
        return 1
    print(f"Filled in the meaning of {filled} card{'s' if filled != 1 else ''}.")
    print(f"Added furigana to the sentence of {read} card{'s' if read != 1 else ''}.")
    if unknown:
        print(f"No dictionary entry for: {', '.join(unknown)}")
    return 0


def _anki_source(name: str | None, clear: bool) -> int:
    """Show or set what a card's Source field names instead of the game."""

    config = Config()
    if clear:
        config.set("anki.source", "")
    elif name is not None:
        if not name.strip():
            print("Give a name, or --clear to name cards after the game again.", file=sys.stderr)
            return 2
        config.set("anki.source", " ".join(name.split()))
    current = str(config.get("anki.source", ""))
    if current:
        print(f'Cards name "{current}" as their source.')
        print(f"Name them after the game being played again with: {APP_SLUG} anki-source --clear")
    else:
        print("Cards name the game being played as their source: Steam's name for it, else its window title.")
        print(f'Name something else with: {APP_SLUG} anki-source "Name"')
    if name is not None or clear:
        print("This applies from the next peek.")
    return 0


def _anki_change_deck(name: str | None, connect=None, input_func=None) -> int:
    from .anki import NEW_DECK, AnkiError

    config = Config()
    if not bool(config.get("anki.enabled", False)):
        print(f"Anki is not set up yet; run: {APP_SLUG} anki-setup", file=sys.stderr)
        return 1
    current = str(config.get("anki.deck", ""))
    try:
        client = connect(config) if connect else _anki_client(config)
        if name is not None:
            chosen = _anki_deck_named(client, name)
            if chosen is None:
                return 1
        else:
            decks = client.deck_names()
            chosen = choose_deck(decks, current, input_func=input_func)
            if chosen is None:
                print("Nothing was changed.")
                return 1
            if chosen not in decks:
                client.create_deck(NEW_DECK)
                print(f'Created the deck "{NEW_DECK}".')
    except AnkiError as exc:
        print(f"Cannot change the deck: {exc}", file=sys.stderr)
        return 1
    config.set("anki.deck", chosen)
    print(f'Cards go into "{chosen}" from the next peek.')
    return 0


def _debug(level: int | None) -> int:
    from .debugging import LEVELS, DebugLog, log_path

    config = Config()
    if level is not None:
        if level not in LEVELS:
            print(
                f"Unknown debug level {level}. Available: "
                + ", ".join(str(known) for known in sorted(LEVELS)),
                file=sys.stderr,
            )
            return 2
        config.set("debug.level", level)
    current = int(config.get("debug.level", 0))
    destination = log_path(config)
    print(f"Debug level: {current}  ({LEVELS.get(current, 'unknown')})")
    print("Available levels:")
    width = max(len(str(known)) for known in LEVELS)
    for known, description in sorted(LEVELS.items()):
        marker = "*" if known == current else " "
        print(f"  {marker} {known:<{width}}  {description}")
    print(f"Set with: {APP_SLUG} debug <level>")
    print(f"Saved in: {config.path}")
    print(f"Log file: {destination}")
    if current:
        print("Peeks and lookups are unchanged; they only record what they did.")
    if level is not None:
        _restart_hint()
    return 0


def canonical_keysym(name: str) -> str | None:
    """GDK's own name for an X keysym, or None. The overlay matches the
    trigger's release by this name."""

    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk

    keyval = Gdk.keyval_from_name(name)
    if keyval in (0, Gdk.KEY_VoidSymbol):
        return None
    return Gdk.keyval_name(keyval)


def keysym_text(name: str) -> str | None:
    """What the keysym types: None if unknown, "" if it types nothing."""

    import gi

    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk

    keyval = Gdk.keyval_from_name(name)
    if keyval in (0, Gdk.KEY_VoidSymbol):
        return None
    code = Gdk.keyval_to_unicode(keyval)
    return chr(code) if code else ""


def resolve_trigger_key(text: str) -> tuple[str | None, str | None]:
    """(keysym, None) for a usable trigger, (None, why) otherwise; takes a
    keysym name (Control_R) or an offered label (Right Ctrl)."""

    text = text.strip()
    by_label = {label.casefold(): key for key, label in TRIGGER_KEYS.items()}
    key = by_label.get(text.casefold()) or canonical_keysym(text) or text
    problem = trigger_key_problem(key, keysym_text)
    return (None, problem) if problem else (key, None)


def _shortcut(requested: str | None) -> int:
    config = Config()
    if requested is not None:
        key, problem = resolve_trigger_key(requested)
        if key is None:
            print(f"Cannot use {requested}: {problem}.", file=sys.stderr)
            return 2
        config.set("live.trigger_key", key)
    current = str(config.get("live.trigger_key", DEFAULT_TRIGGER_KEY))
    print(f"Trigger key: {key_label(current)} ({current})")
    print("Hold it alone over a game to read the screen; pressed with another key")
    print("or a mouse button it does nothing, so Shift+W still sprints.")
    print("Keys to choose from:")
    width = max(len(label) for label in TRIGGER_KEYS.values())
    for key, label in TRIGGER_KEYS.items():
        marker = "*" if key == current else " "
        print(f"  {marker} {label:<{width}}  {key}")
    print(f"Set with: {APP_SLUG} shortcut <key>  (any other X keysym that types no text works too)")
    print(f"Saved in: {config.path}")
    if requested is not None:
        _restart_hint()
    return 0


def _installed() -> bool:
    from .installation import InstallationPaths

    return InstallationPaths.current().marker.is_file()


def command_name() -> str:
    """How to call this program again: the AppImage's path, or the command."""

    appimage = os.environ.get("APPIMAGE")
    return shlex.quote(appimage) if appimage else APP_SLUG


def _print_not_installed() -> None:
    print(f"{APP_NAME} is not set up yet. Run:", file=sys.stderr)
    print(f"  {command_name()} install", file=sys.stderr)


def service_running() -> bool:
    """Whether a JitenRT service owns its name on the session bus."""

    try:
        import gi

        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib

        bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        reply = bus.call_sync(
            "org.freedesktop.DBus",
            "/org/freedesktop/DBus",
            "org.freedesktop.DBus",
            "NameHasOwner",
            GLib.Variant("(s)", (APP_ID,)),
            GLib.VariantType("(b)"),
            Gio.DBusCallFlags.NONE,
            2000,
            None,
        )
    except Exception:
        return False
    return bool(reply.unpack()[0])


def _restart_hint() -> None:
    if service_running():
        print(f"{APP_NAME} is running; this applies the next time it starts:")
        print(f"  {command_name()} stop && {command_name()} start")


def _service_command() -> list[str]:
    appimage = os.environ.get("APPIMAGE")
    if appimage:
        # This process's AppImage mount goes when it exits, so mount a new one.
        return [appimage, SERVICE_ARGUMENT]
    return [sys.executable, "-m", "jitenrt.cli", SERVICE_ARGUMENT]


# What packaging/AppRun sets: these outright, and its own directories first in the lists.
APPRUN_VARIABLES = (
    "APPDIR",
    "PYTHONHOME",
    "PYTHONNOUSERSITE",
    "PYTHONPATH",
    "GI_TYPELIB_PATH",
    "GSETTINGS_SCHEMA_DIR",
    "GST_PLUGIN_PATH",
    "GST_PLUGIN_SYSTEM_PATH_1_0",
    "GST_PLUGIN_SCANNER",
    "GST_REGISTRY",
    "SPA_PLUGIN_DIR",
    "PIPEWIRE_MODULE_DIR",
    "PIPEWIRE_CONFIG_DIR",
    "TESSDATA_PREFIX",
    "FONTCONFIG_PATH",
    "JITENRT_RESOURCE_ROOT",
)
APPRUN_PATH_LISTS = ("PATH", "LD_LIBRARY_PATH", "XDG_DATA_DIRS")


def _service_environment(environment: dict[str, str] | None = None) -> dict[str, str]:
    """This environment minus everything AppRun pointed into this process's own
    mount, which goes when it exits. See docs/internals.md, "Packaging"."""

    clean = dict(os.environ if environment is None else environment)
    mount = clean.get("APPDIR", "")
    for name in APPRUN_VARIABLES:
        clean.pop(name, None)
    if mount:
        for name in APPRUN_PATH_LISTS:
            kept = [
                entry for entry in clean.get(name, "").split(":")
                if entry and entry != mount and not entry.startswith(mount.rstrip("/") + "/")
            ]
            if kept:
                clean[name] = ":".join(kept)
            else:
                clean.pop(name, None)
    return clean


def _launch_service(timeout: float = 30.0) -> bool:
    """Start the service in its own session, logging to service.log."""

    log = service_log_path()
    log.parent.mkdir(parents=True, exist_ok=True)
    if log.exists():
        # One start's log, plus the one before it.
        log.replace(log.with_name(log.name + ".1"))
    command = _service_command()
    with open(log, "w", encoding="utf-8") as output:
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=output,
            start_new_session=True,
            env=_service_environment() if os.environ.get("APPIMAGE") else None,
        )
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if service_running():
            return True
        if process.poll() is not None:
            return False
        time.sleep(0.1)
    return False


def _forward(arguments: list[str]) -> int:
    """Hand a command to the running service and wait for its answer."""

    from .application import run_service

    return run_service([sys.argv[0], *arguments], launcher=True)


def _start() -> int:
    if not _installed():
        _print_not_installed()
        return 1
    if not service_running() and not _launch_service():
        print(f"{APP_NAME} could not start. Its log: {service_log_path()}", file=sys.stderr)
        return 1
    return _forward(["start"])


def _stop() -> int:
    if not service_running():
        print(f"{APP_NAME} is not running.")
        return 0
    status = _forward(["stop"])
    if status == 0:
        print(f"{APP_NAME} stopped.")
    return status


def _change_monitor(timeout: float = 10.0) -> int:
    """Forget the monitor picked in the desktop's dialog; a running service asks again."""

    if not _installed():
        _print_not_installed()
        return 1
    try:
        backend = capture_backend_name(Config())
    except CaptureUnavailable as exc:
        print(exc, file=sys.stderr)
        return 1
    if backend == "x11":
        print(
            f"Nothing to choose: in an X11 session {APP_NAME} captures the monitor "
            "the pointer is on."
        )
        return 0
    running = service_running()
    if running:
        # Stopped first: the service would save the old choice again.
        # In a child, because GLib aborts if one process contacts the service twice.
        status = subprocess.run([sys.executable, "-m", "jitenrt.cli", "stop"], check=False).returncode
        deadline = time.monotonic() + timeout
        while status == 0 and service_running():
            if time.monotonic() >= deadline:
                status = 1
            time.sleep(0.1)
        if status != 0:
            print(f"{APP_NAME} did not stop, so the monitor was not changed.", file=sys.stderr)
            return 1
    Config().set("capture.restore_token", "")
    if not running:
        print("Your desktop will ask which monitor to capture at the next start:")
        print(f"  {command_name()} start")
        return 0
    print("Your desktop will now ask which monitor to capture.", flush=True)
    return _start()


def _live_region(arguments: list[str]) -> int:
    if not service_running():
        print(f"{APP_NAME} is not running. Start it first:", file=sys.stderr)
        print(f"  {command_name()} start", file=sys.stderr)
        return 1
    return _forward(arguments)


def _install() -> int:
    from .installation import run_install

    return run_install(
        import_dictionaries=lambda language: _dictionary_import_all(language=language),
        run_doctor=lambda: _doctor(False),
        resolve_key=resolve_trigger_key,
        command=command_name(),
    )


def _uninstall() -> int:
    from .installation import run_uninstall

    return run_uninstall()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=APP_SLUG,
        description=(
            "Read Japanese in games as they run: hold the trigger key to freeze "
            "the screen and hover the text for dictionary popups."
        ),
    )
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="command")
    subparsers.add_parser(
        "install",
        help="set up: choose the trigger key and import dictionaries",
    )
    subparsers.add_parser(
        "uninstall",
        help=f"remove {APP_NAME}'s settings, dictionaries, cache and log",
    )
    subparsers.add_parser(
        "start",
        help=f"start {APP_NAME} in the background; hold the trigger key over a game to read it",
    )
    subparsers.add_parser("stop", help=f"stop {APP_NAME}")
    subparsers.add_parser("change-monitor", help="choose again which monitor to capture")
    shortcut = subparsers.add_parser("shortcut", help="show or set the trigger key")
    shortcut.add_argument(
        "key",
        nargs="?",
        help="an X keysym such as Shift_L, or a label such as 'Right Ctrl'",
    )
    language = subparsers.add_parser(
        "language", help="show or set the language to read: Japanese or Chinese"
    )
    language.add_argument("language", nargs="?", choices=tuple(LANGUAGE_ALIASES))
    ocr_backend = subparsers.add_parser("ocr-backend", help="show or set which OCR reads the screen")
    ocr_backend.add_argument(
        "backend", nargs="?", choices=(*OCR_BACKEND_OPTIONS, *CHINESE_OCR_OPTIONS)
    )
    live_region_parser = subparsers.add_parser(
        "live-region",
        help="drag the box live mode reads, such as the dialogue box",
    )
    live_region_action = live_region_parser.add_mutually_exclusive_group()
    live_region_action.add_argument("--show", action="store_true", help="print the saved region")
    live_region_action.add_argument(
        "--clear", action="store_true", help="read the whole frame again"
    )
    live_region_parser.add_argument(
        "--delay",
        type=float,
        default=REGION_DELAY_SECONDS,
        metavar="SECONDS",
        help=(
            f"wait this long before capturing, to switch to the game "
            f"(default {REGION_DELAY_SECONDS:g}; 0 captures at once)"
        ),
    )
    hover_backdrop = subparsers.add_parser(
        "hover-backdrop",
        help="show or set the backdrop drawn beneath hovered text",
    )
    hover_backdrop.add_argument(
        "mode",
        nargs="?",
        choices=tuple(HOVER_BACKDROP_OPTIONS),
    )
    doctor = subparsers.add_parser("doctor", help="show runtime diagnostics")
    doctor.add_argument("--json", action="store_true")
    import_parser = subparsers.add_parser(
        "dict-import", help="import a Yomitan ZIP for the selected language"
    )
    import_parser.add_argument("archive", type=Path)
    import_all = subparsers.add_parser(
        "dict-import-all",
        help="pick several Yomitan ZIPs in a file chooser and import them",
    )
    import_all.add_argument(
        "archives",
        nargs="*",
        type=Path,
        help="skip the file chooser and use these paths instead",
    )
    import_all.add_argument(
        "--yes",
        action="store_true",
        help="import without asking for confirmation",
    )
    list_parser = subparsers.add_parser(
        "dict-list", help="list the selected language's dictionaries"
    )
    list_parser.add_argument("--json", action="store_true")
    remove_parser = subparsers.add_parser(
        "dict-remove", help="remove an installed dictionary by ID"
    )
    remove_parser.add_argument("dictionary_id", type=int)
    ocr_file = subparsers.add_parser("ocr-file", help="print the text in an image file")
    ocr_file.add_argument("image", type=Path)
    ocr_file.add_argument("--json", action="store_true")
    debug = subparsers.add_parser(
        "debug",
        help="show or set the diagnostic logging level",
    )
    debug.add_argument("level", nargs="?", type=int)
    anki_setup = subparsers.add_parser(
        "anki-setup",
        help="connect to Anki (AnkiConnect) so a popup's + adds a card",
    )
    anki_setup.add_argument("--deck", help="use this existing deck instead of choosing from a list")
    anki_change_deck = subparsers.add_parser(
        "anki-change-deck",
        help="choose the deck new cards go into",
    )
    anki_change_deck.add_argument("deck", nargs="?", help="an existing deck, such as Japanese::Mining")
    subparsers.add_parser(
        "anki-update-cards",
        help="bring cards made by an older version up to date: meanings, furigana",
    )
    anki_source = subparsers.add_parser(
        "anki-source",
        help="show or set the name cards give as their source, instead of the game's",
    )
    anki_source_action = anki_source.add_mutually_exclusive_group()
    anki_source_action.add_argument("name", nargs="?", help="such as 'Example Quest'")
    anki_source_action.add_argument(
        "--clear", action="store_true", help="name cards after the game being played again"
    )
    return parser


def _display_usable(report: bool) -> bool:
    """Pick GTK's backend before anything imports Gtk, which connects at import."""

    from .debugging import configured_level
    from .display_check import check_display
    from .font_warnings import load_fonts_quietly

    if configured_level(Config()) == 0:
        load_fonts_quietly()
    display = check_display()
    if report and (display.backend == "x11" or not display.usable):
        print(f"{APP_NAME}: GTK display: {display.detail}", file=sys.stderr, flush=True)
    elif not display.usable:
        print(f"{APP_NAME} cannot open a window: {display.detail}", file=sys.stderr)
    return display.usable


def main(arguments: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if arguments is None else arguments)
    if arguments == [SERVICE_ARGUMENT]:
        if not _display_usable(report=True):
            return 1
        from .application import run_service

        return run_service([sys.argv[0], SERVICE_ARGUMENT])
    parser = build_parser()
    parsed = parser.parse_args(arguments)
    if parsed.command in GTK_COMMANDS:
        usable = _display_usable(report=False)
        if not usable and parsed.command in FORWARDED_COMMANDS:
            return 1
    if (parsed.command or "").startswith("anki-"):
        language = selected_language(Config())
        if language != JAPANESE:
            print(
                f"Anki cards are Japanese-only for now, and {language_name(language)} is "
                f"selected. Switch with: {APP_SLUG} language japanese",
                file=sys.stderr,
            )
            return 1
    if parsed.command == "language":
        return _language(parsed.language)
    if parsed.command is None:
        if not _installed():
            _print_not_installed()
            return 1
        parser.print_help()
        return 0
    if parsed.command == "install":
        return _install()
    if parsed.command == "uninstall":
        return _uninstall()
    if parsed.command == "start":
        return _start()
    if parsed.command == "stop":
        return _stop()
    if parsed.command == "change-monitor":
        return _change_monitor()
    if parsed.command == "shortcut":
        return _shortcut(parsed.key)
    if parsed.command == "live-region":
        if parsed.show:
            return _live_region_show()
        if not 0 <= parsed.delay <= REGION_DELAY_LIMIT:
            parser.error(f"--delay must be between 0 and {REGION_DELAY_LIMIT:g} seconds")
        return _live_region(arguments)
    if parsed.command == "doctor":
        return _doctor(parsed.json)
    if parsed.command == "dict-import":
        return _dictionary_import(parsed.archive)
    if parsed.command == "dict-import-all":
        return _dictionary_import_all(parsed.archives, parsed.yes)
    if parsed.command == "dict-list":
        return _dictionary_list(parsed.json)
    if parsed.command == "dict-remove":
        return _dictionary_remove(parsed.dictionary_id)
    if parsed.command == "ocr-file":
        return _ocr_file(parsed.image, parsed.json)
    if parsed.command == "hover-backdrop":
        return _hover_backdrop(parsed.mode)
    if parsed.command == "ocr-backend":
        return _ocr_backend(parsed.backend)
    if parsed.command == "debug":
        return _debug(parsed.level)
    if parsed.command == "anki-setup":
        return _anki_setup(parsed.deck)
    if parsed.command == "anki-change-deck":
        return _anki_change_deck(parsed.deck)
    if parsed.command == "anki-update-cards":
        return _anki_update_cards()
    if parsed.command == "anki-source":
        return _anki_source(parsed.name, parsed.clear)
    parser.error(f"unknown command {parsed.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
