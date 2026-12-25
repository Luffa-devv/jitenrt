"""Opt-in diagnostic logging (`jitenrt debug LEVEL`); levels are cumulative.
Nothing here may change behaviour or raise."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from .config import Config, cache_home


LEVELS: dict[int, str] = {
    0: "off",
    1: "overlay geometry, pointer mapping, scan timing, and font warnings",
}

MAXIMUM_LOG_BYTES = 2 * 1024 * 1024


def default_log_path() -> Path:
    return cache_home() / "debug.log"


def log_path(config: Config) -> Path:
    configured = str(config.get("debug.log_path", "") or "").strip()
    return Path(configured).expanduser() if configured else default_log_path()


def configured_level(config: Config) -> int:
    try:
        return max(0, int(config.get("debug.level", 0)))
    except (TypeError, ValueError):
        return 0


class DebugLog:
    """A writer bound to one scan's settings, so a change applies from the next scan."""

    def __init__(self, level: int = 0, path: Path | None = None):
        self.level = max(0, int(level))
        self.path = path or default_log_path()

    @classmethod
    def from_config(cls, config: Config) -> "DebugLog":
        return cls(configured_level(config), log_path(config))

    def enabled(self, minimum: int = 1) -> bool:
        return self.level >= minimum

    def write(self, message: str, minimum: int = 1) -> None:
        """Append one timestamped line, and never let logging break a scan."""

        if not self.enabled(minimum):
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Rotate once, so the file is bounded but the current run is kept.
            if self.path.exists() and self.path.stat().st_size > MAXIMUM_LOG_BYTES:
                self.path.replace(self.path.with_suffix(self.path.suffix + ".1"))
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(f"{stamp} {message}\n")
        except OSError:
            pass


def describe_environment() -> str:
    """Session facts worth having beside a geometry report."""

    parts = []
    for name in ("XDG_SESSION_TYPE", "WAYLAND_DISPLAY", "DISPLAY", "XDG_CURRENT_DESKTOP"):
        value = os.environ.get(name)
        if value:
            parts.append(f"{name}={value}")
    return "  ".join(parts) or "no session variables set"
