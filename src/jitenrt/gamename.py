"""The name of the active game on an X display, for an Anki card's Source.
The X read runs in a child process (`python -m jitenrt.gamename`), so a dead
or hung server cannot take the caller down. See docs/internals.md, "Anki cards"."""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from .keywatch import load_library

READ_SECONDS = 2.0
# Native Steam, its symlinks, and the Flatpak.
STEAM_ROOTS = (
    "~/.local/share/Steam",
    "~/.steam/steam",
    "~/.steam/root",
    "~/.var/app/com.valvesoftware.Steam/.local/share/Steam",
    "~/.var/app/com.valvesoftware.Steam/data/Steam",
)
_STEAM_CLASS = re.compile(r"^steam_app_(\d+)$")
_VDF_VALUE = r'"{key}"\s+"((?:[^"\\]|\\.)*)"'


def read_window(display: str, timeout: float = READ_SECONDS) -> dict:
    """The active window's properties on `display`; {} if not read in time."""

    try:
        completed = subprocess.run(
            [sys.executable, "-m", "jitenrt.gamename", display],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        found = json.loads(completed.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def steam_app_id(window: dict) -> int | None:
    for value in (window.get("steam_game"), window.get("gamescope_app")):
        if isinstance(value, int) and value > 0:
            return value
    for name in window.get("class") or ():
        match = _STEAM_CLASS.match(name)
        if match:
            return int(match.group(1))
    return None


def _vdf_values(text: str, key: str) -> list[str]:
    return [
        value.replace('\\"', '"').replace("\\\\", "\\")
        for value in re.findall(_VDF_VALUE.format(key=re.escape(key)), text)
    ]


def steam_libraries(roots=STEAM_ROOTS) -> list[Path]:
    """Every Steam library folder Steam knows of, its own roots included."""

    found: list[Path] = []
    for root in roots:
        base = Path(os.path.expanduser(root))
        for folder in [base] + [
            Path(path)
            for path in _vdf_values(_read(base / "steamapps" / "libraryfolders.vdf"), "path")
        ]:
            if (folder / "steamapps").is_dir() and folder.resolve() not in {item.resolve() for item in found}:
                found.append(folder)
    return found


def steam_name(app_id: int, roots=STEAM_ROOTS) -> str:
    """The game's name from Steam's own manifest for `app_id`, or ""."""

    for library in steam_libraries(roots):
        names = _vdf_values(_read(library / "steamapps" / f"appmanifest_{app_id}.acf"), "name")
        if names and names[0].strip():
            return names[0].strip()
    return ""


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def name_of(window: dict, roots=STEAM_ROOTS) -> str:
    """Steam's name for the window's game, else its title, else ""."""

    app_id = steam_app_id(window)
    if app_id is not None:
        name = steam_name(app_id, roots)
        if name:
            return name
    return " ".join(str(window.get("title") or "").split())


def game_name(display: str, roots=STEAM_ROOTS) -> str:
    """The name of the game active on X display `display`, or ""."""

    if not display:
        return ""
    return name_of(read_window(display), roots)


# --- the child process ---------------------------------------------------------

_ERROR_HANDLER = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)


def _property(xlib, display, window: int, name: str, kind: str):
    """One property of `window`: bytes (8-bit), a list of ints (32-bit), or None."""

    atom = xlib.XInternAtom(display, name.encode(), True)
    if not atom:
        return None
    actual_type, actual_format = ctypes.c_ulong(), ctypes.c_int()
    items, after = ctypes.c_ulong(), ctypes.c_ulong()
    data = ctypes.POINTER(ctypes.c_ubyte)()
    status = xlib.XGetWindowProperty(
        display, window, atom, 0, 4096, False, 0,
        ctypes.byref(actual_type), ctypes.byref(actual_format),
        ctypes.byref(items), ctypes.byref(after), ctypes.byref(data),
    )
    if status != 0 or not data:
        return None
    try:
        if actual_format.value == 8:
            return ctypes.string_at(data, items.value)
        if actual_format.value == 32 and kind == "cardinal":
            # Xlib hands 32-bit items back as C longs.
            longs = ctypes.cast(data, ctypes.POINTER(ctypes.c_ulong))
            return [longs[index] for index in range(items.value)]
        return None
    finally:
        xlib.XFree(data)


def _describe(display_name: str) -> dict:
    xlib = load_library("X11")
    if xlib is None:
        return {}
    pointer, ulong = ctypes.c_void_p, ctypes.c_ulong
    xlib.XOpenDisplay.argtypes, xlib.XOpenDisplay.restype = [ctypes.c_char_p], pointer
    xlib.XDefaultRootWindow.argtypes, xlib.XDefaultRootWindow.restype = [pointer], ulong
    xlib.XInternAtom.argtypes, xlib.XInternAtom.restype = [pointer, ctypes.c_char_p, ctypes.c_int], ulong
    xlib.XGetWindowProperty.argtypes = [
        pointer, ulong, ulong, ctypes.c_long, ctypes.c_long, ctypes.c_int, ulong,
        ctypes.POINTER(ulong), ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ulong),
        ctypes.POINTER(ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ubyte)),
    ]
    xlib.XGetWindowProperty.restype = ctypes.c_int
    xlib.XFree.argtypes = [pointer]
    xlib.XSetErrorHandler.argtypes = [_ERROR_HANDLER]
    xlib.XSetErrorHandler.restype = pointer
    display = xlib.XOpenDisplay(display_name.encode())
    if not display:
        return {}
    # Xlib's default handler would exit on BadWindow when a window closes mid-read.
    handler = _ERROR_HANDLER(lambda _display, _event: 0)
    xlib.XSetErrorHandler(handler)
    root = xlib.XDefaultRootWindow(display)
    found: dict = {}
    focused = _property(xlib, display, root, "GAMESCOPE_FOCUSED_APP", "cardinal")
    if focused:
        found["gamescope_app"] = int(focused[0])
    active = _property(xlib, display, root, "_NET_ACTIVE_WINDOW", "cardinal")
    window = int(active[0]) if active else 0
    if window:
        title = _property(xlib, display, window, "_NET_WM_NAME", "text") or _property(
            xlib, display, window, "WM_NAME", "text"
        )
        if title:
            found["title"] = title.decode("utf-8", errors="replace")
        classes = _property(xlib, display, window, "WM_CLASS", "text")
        if classes:
            found["class"] = [part.decode("utf-8", errors="replace") for part in classes.split(b"\0") if part]
        steam = _property(xlib, display, window, "STEAM_GAME", "cardinal")
        if steam:
            found["steam_game"] = int(steam[0])
    return found


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print("usage: python -m jitenrt.gamename DISPLAY", file=sys.stderr)
        return 2
    print(json.dumps(_describe(arguments[0]), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
