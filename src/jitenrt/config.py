from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import APP_SLUG


CONFIG_VERSION = 3


# Every key is described in docs/internals.md, under "Configuration".
DEFAULT_CONFIG: dict[str, Any] = {
    "config_version": CONFIG_VERSION,
    "language": "ja",
    "capture": {
        "backend": "auto",
        "restore_token": "",
        "source_type": "monitor",
        "cursor": "hidden",
    },
    "ocr": {
        "backend": "meiki",
        "meiki_detect_threshold": 0.3,
        "meiki_confidence": 0.4,
        "manga_source_padding": 4,
        "manga_reach_strokes": True,
        "manga_max_characters": 96,
        "manga_max_aspect": 4.0,
        "manga_split_aspect": 8.0,
        "confidence": 0.48,
        "box_threshold": 0.55,
        "unclip_ratio": 1.6,
        "tile_size": 960,
        "tile_overlap": 96,
        "japanese_only": True,
        "japanese_confidence": 0.60,
        "fragment_confidence": 0.68,
        "single_kanji_confidence": 0.80,
        "minimum_japanese_characters": 2,
        "minimum_japanese_ratio": 0.5,
        "scene_text_fallback": True,
        "scene_text_secondary_threshold": 160,
        "scene_text_threshold": 180,
        "detection_cache_entries": 32,
        "recognition_cache_entries": 2048,
    },
    "debug": {
        "level": 0,
        "log_path": "",
    },
    "overlay": {
        "show_boxes": True,
        "popup_width": 440,
        "font_scale": 1.0,
        "hover_backdrop": "binarized",
        "popup_hide_delay_ms": 220,
        "alternative_readings": 5,
    },
    "live": {
        "design": "peek",
        "trigger_key": "Shift_L",
        "watch_gamescope": True,
        "solo_window_ms": 150,
        "cancel_on_mouse_button": True,
        "release_grace_ms": 120,
        "region": None,
    },
    "anki": {
        "enabled": False,
        "deck": "",
        "source": "",
        "url": "http://127.0.0.1:8765",
    },
}


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / APP_SLUG


def data_home() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / APP_SLUG


def cache_home() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / APP_SLUG


def state_home() -> Path:
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / APP_SLUG


def service_log_path() -> Path:
    """The running service's own log: what it did, never keys or text."""

    return state_home() / "service.log"


def resource_root() -> Path:
    override = os.environ.get("JITENRT_RESOURCE_ROOT")
    if override:
        return Path(override)
    appdir = os.environ.get("APPDIR")
    if appdir:
        return Path(appdir) / "usr" / "share" / APP_SLUG
    return Path(__file__).resolve().parents[2] / "data"


def _migrate(merged: dict[str, Any], version: int) -> dict[str, Any]:
    """Replace old defaults that a file written by `version` saved as if chosen."""

    ocr = merged.get("ocr")
    if isinstance(ocr, dict):
        if version < 1 and ocr.get("backend") == "paddle":
            ocr["backend"] = "auto"
        if version < 2 and ocr.get("manga_split_aspect") == 12.0:
            ocr["manga_split_aspect"] = 8.0
        if version < 3 and ocr.get("backend") == "auto":
            ocr["backend"] = "meiki"
    merged["config_version"] = CONFIG_VERSION
    return merged


def _merge(base: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    result = deepcopy(base)
    for key, value in incoming.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


class Config:
    def __init__(self, path: Path | None = None):
        self.path = path or config_home() / "config.json"
        self.values = deepcopy(DEFAULT_CONFIG)
        self.load()

    def load(self) -> None:
        if not self.path.exists():
            return
        try:
            incoming = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(incoming, dict):
                merged = _merge(DEFAULT_CONFIG, incoming)
                version = incoming.get("config_version", 0)
                if not isinstance(version, int):
                    version = 0
                if version < CONFIG_VERSION:
                    merged = _migrate(merged, version)
                self.values = merged
        except (OSError, ValueError):
            self.values = deepcopy(DEFAULT_CONFIG)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.values, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.path)

    def get(self, dotted_key: str, default: Any = None) -> Any:
        value: Any = self.values
        for part in dotted_key.split("."):
            if not isinstance(value, dict) or part not in value:
                return default
            value = value[part]
        return value

    def set(self, dotted_key: str, value: Any, save: bool = True) -> None:
        parts = dotted_key.split(".")
        target = self.values
        for part in parts[:-1]:
            target = target.setdefault(part, {})
        target[parts[-1]] = value
        if save:
            self.save()
