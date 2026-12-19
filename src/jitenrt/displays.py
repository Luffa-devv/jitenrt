"""Find the X displays to watch for the trigger key: the desktop's Xwayland and
any other of this user's, such as gamescope's. See docs/internals.md, "Live mode"."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

# [host]:display[.screen]; only local servers are of interest.
_DISPLAY = re.compile(r"^(?P<host>[^:]*):(?P<number>\d+)(?:\.\d+)?$")


@dataclass(frozen=True)
class XDisplay:
    name: str
    # "" when no cookie file is known; servers started without -auth accept that.
    xauthority: str
    source: str  # "desktop", "gamescope" or "nested"


def display_key(name: str) -> str | None:
    """Canonical ':N' for a local display name, or None if it is not one."""

    match = _DISPLAY.match(name.strip())
    if match is None or match.group("host") not in ("", "unix"):
        return None
    return f":{int(match.group('number'))}"


def desktop_display(environment: Mapping[str, str] | None = None) -> XDisplay | None:
    environment = os.environ if environment is None else environment
    key = display_key(environment.get("DISPLAY", ""))
    if key is None:
        return None
    return XDisplay(key, environment.get("XAUTHORITY", ""), "desktop")


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None


def xwayland_display(arguments: list[str]) -> tuple[str, str] | None:
    """(':N', auth file or "") from an Xwayland command line, or None."""

    if not arguments or os.path.basename(arguments[0]) != "Xwayland":
        return None
    key = next((display_key(argument) for argument in arguments[1:] if display_key(argument)), None)
    if key is None:
        return None
    authority = ""
    if "-auth" in arguments[:-1]:
        authority = arguments[arguments.index("-auth") + 1]
    return key, authority


def gamescope_displays(
    proc_root: Path = Path("/proc"),
    uid: int | None = None,
    owner_of: Callable[[Path], int] | None = None,
    path_exists: Callable[[str], bool] = os.path.exists,
) -> tuple[XDisplay, ...]:
    """Every Xwayland server of this user, from /proc/*/cmdline: "gamescope"
    while a gamescope process runs, "nested" otherwise."""

    uid = os.getuid() if uid is None else uid
    owner_of = owner_of or (lambda path: path.stat().st_uid)
    found: dict[str, str] = {}
    gamescope_running = False
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return ()
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            if owner_of(entry) != uid:
                continue
        except OSError:
            continue
        comm = (_read(entry / "comm") or b"").decode(errors="replace").strip()
        if comm.startswith("gamescope"):
            gamescope_running = True
        data = _read(entry / "cmdline")
        if not data:
            continue
        arguments = [part.decode(errors="replace") for part in data.split(b"\0") if part]
        parsed = xwayland_display(arguments)
        if parsed is None:
            continue
        key, authority = parsed
        usable = authority if authority and path_exists(authority) else ""
        if not found.get(key):
            found[key] = usable
    source = "gamescope" if gamescope_running else "nested"
    return tuple(
        XDisplay(key, found[key], source)
        for key in sorted(found, key=lambda name: int(name[1:]))
    )


def watched_displays(
    environment: Mapping[str, str] | None = None,
    gamescope: Iterable[XDisplay] | None = None,
) -> tuple[XDisplay, ...]:
    """The desktop's display first, then each other Xwayland display once."""

    displays: list[XDisplay] = []
    desktop = desktop_display(environment)
    if desktop is not None:
        displays.append(desktop)
    seen = {display.name for display in displays}
    for display in gamescope_displays() if gamescope is None else gamescope:
        if display.name not in seen:
            seen.add(display.name)
            displays.append(display)
    return tuple(displays)


__all__ = [
    "XDisplay",
    "desktop_display",
    "display_key",
    "gamescope_displays",
    "watched_displays",
    "xwayland_display",
]
