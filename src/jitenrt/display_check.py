"""Use XWayland when GTK would crash on this Wayland compositor.
See docs/internals.md, "Wayland compositor check"."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable

from . import APP_NAME
from .capture import display_session

# Opens GTK's Wayland connection and handles the compositor's first events.
# prctl(PR_SET_DUMPABLE, 0): a crash here is an answer, not one for the desktop to report.
PROBE = """\
import ctypes
ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)
import gi
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk
Gtk.init()
display = Gdk.Display.get_default()
if display is None:
    raise SystemExit(3)
display.sync()
context = GLib.MainContext.default()
while context.iteration(False):
    pass
display.sync()
"""
PROBE_TIMEOUT = 15.0
# Marks a GDK_BACKEND this check chose, so processes started from here keep the reason.
FALLBACK_MARK = "JITENRT_GDK_FALLBACK"
XWAYLAND_DETAIL = "XWayland, because GTK crashes on this Wayland compositor"


@dataclass(frozen=True)
class DisplayCheck:
    backend: str
    usable: bool
    detail: str


Runner = Callable[..., subprocess.CompletedProcess]

_checked: DisplayCheck | None = None


def gtk_crashes_on_wayland(run: Runner = subprocess.run, source: str = PROBE) -> bool | None:
    """Whether a child opening GTK's Wayland connection dies of a signal; None if it hangs."""

    environment = dict(os.environ, GDK_BACKEND="wayland")
    try:
        result = run(
            [sys.executable, "-c", source],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=PROBE_TIMEOUT,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return None
    return result.returncode < 0


def check_display(run: Runner = subprocess.run, source: str = PROBE) -> DisplayCheck:
    """Pick GTK's backend once per process; may set GDK_BACKEND=x11."""

    global _checked
    if _checked is not None:
        return _checked
    chosen = os.environ.get("GDK_BACKEND")
    if chosen and os.environ.get(FALLBACK_MARK) == chosen:
        _checked = DisplayCheck(chosen, True, XWAYLAND_DETAIL)
    elif chosen:
        _checked = DisplayCheck(chosen, True, f"GDK_BACKEND={chosen} was set before {APP_NAME} started")
    elif display_session() != "wayland":
        _checked = DisplayCheck("default", True, "not a Wayland session")
    elif not gtk_crashes_on_wayland(run, source):
        _checked = DisplayCheck("wayland", True, "Wayland")
    elif os.environ.get("DISPLAY"):
        os.environ["GDK_BACKEND"] = "x11"
        os.environ[FALLBACK_MARK] = "x11"
        _checked = DisplayCheck("x11", True, XWAYLAND_DETAIL)
    else:
        _checked = DisplayCheck(
            "wayland",
            False,
            "GTK crashes on this Wayland compositor, and there is no XWayland "
            "(DISPLAY is unset) to use instead",
        )
    return _checked
