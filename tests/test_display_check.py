from __future__ import annotations

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from jitenrt import display_check
from jitenrt.display_check import check_display, gtk_crashes_on_wayland

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.setattr(display_check, "_checked", None)
    # Set first, so what the fallback sets is undone after the test.
    for name in ("GDK_BACKEND", display_check.FALLBACK_MARK):
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    monkeypatch.setenv("DISPLAY", ":7")


def _child(returncode=0, calls=None):
    def run(command, **options):
        if calls is not None:
            calls.append(options["env"])
        return subprocess.CompletedProcess(command, returncode)

    return run


def test_a_working_compositor_keeps_native_wayland():
    calls = []
    result = check_display(_child(0, calls))
    assert (result.backend, result.usable) == ("wayland", True)
    assert "GDK_BACKEND" not in os.environ
    assert calls[0]["GDK_BACKEND"] == "wayland"


def test_a_crashing_compositor_switches_gtk_to_xwayland():
    result = check_display(_child(-signal.SIGSEGV))
    assert (result.backend, result.usable) == ("x11", True)
    assert os.environ["GDK_BACKEND"] == "x11"


def test_without_xwayland_a_crash_is_reported_not_hidden(monkeypatch):
    monkeypatch.delenv("DISPLAY")
    result = check_display(_child(-signal.SIGSEGV))
    assert not result.usable
    assert "DISPLAY is unset" in result.detail
    assert "GDK_BACKEND" not in os.environ


def test_a_child_that_fails_without_a_signal_is_not_a_crash():
    assert check_display(_child(3)).backend == "wayland"


def test_a_hanging_child_keeps_wayland():
    def run(command, **options):
        raise subprocess.TimeoutExpired(command, options["timeout"])

    assert gtk_crashes_on_wayland(run) is None
    assert check_display(run).backend == "wayland"


def test_a_chosen_backend_or_an_x11_session_skips_the_child(monkeypatch):
    calls = []
    monkeypatch.setenv("GDK_BACKEND", "wayland")
    assert check_display(_child(-signal.SIGSEGV, calls)).backend == "wayland"
    monkeypatch.setattr(display_check, "_checked", None)
    monkeypatch.delenv("GDK_BACKEND")
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    assert check_display(_child(-signal.SIGSEGV, calls)).backend == "default"
    assert calls == []


def test_a_process_started_after_the_fallback_keeps_its_reason(monkeypatch):
    check_display(_child(-signal.SIGSEGV))
    monkeypatch.setattr(display_check, "_checked", None)
    calls = []
    result = check_display(_child(0, calls))
    assert (result.backend, result.detail) == ("x11", display_check.XWAYLAND_DETAIL)
    assert calls == []


def test_the_result_is_kept_for_the_process():
    calls = []
    check_display(_child(-signal.SIGSEGV, calls))
    assert check_display(_child(0, calls)).backend == "x11"
    assert len(calls) == 1


def _real_run(command, **options):
    options["env"]["PYTHONPATH"] = SRC
    return subprocess.run(command, **options)


def test_the_real_probe_without_a_compositor_is_not_a_crash(monkeypatch, tmp_path):
    pytest.importorskip("gi")
    monkeypatch.setenv("WAYLAND_DISPLAY", "jitenrt-test-missing")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    assert gtk_crashes_on_wayland(_real_run) is False


def test_a_real_child_killed_by_a_signal_is_a_crash():
    crashing = "import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)\n"
    assert gtk_crashes_on_wayland(_real_run, crashing) is True


def test_the_probe_turns_off_crash_reports_before_gtk_loads():
    setup, _gtk = display_check.PROBE.split("import gi\n", 1)
    get_dumpable = "print(ctypes.CDLL(None).prctl(3, 0, 0, 0, 0))"
    result = subprocess.run([sys.executable, "-c", setup + get_dumpable], capture_output=True, text=True)
    assert result.stdout.strip() == "0", result.stderr


# Importing Gtk connects to the display, so the fallback must already be set then.
FIRST_GTK_IMPORT = """\
import os, sys
from jitenrt import display_check
display_check.gtk_crashes_on_wayland = lambda *args, **options: True
seen = []

class Watch:
    def find_spec(self, name, path=None, target=None):
        if name == "gi.repository.Gtk":
            seen.append(os.environ.get("GDK_BACKEND"))
            raise ImportError("stopped at the Gtk import")
        return None

sys.meta_path.insert(0, Watch())
from jitenrt import cli, installation
try:
    {call}
except BaseException:
    pass
print(seen[0] if seen else "no Gtk import")
"""


@pytest.mark.parametrize(
    "call",
    [
        "cli.main([cli.SERVICE_ARGUMENT])",
        "cli.main(['doctor'])",
        "installation.select_dictionary_archives()",
    ],
)
def test_gtk_is_first_imported_after_the_fallback(call, tmp_path):
    pytest.importorskip("gi")
    env = dict(os.environ, PYTHONPATH=SRC, XDG_RUNTIME_DIR=str(tmp_path))
    env["WAYLAND_DISPLAY"] = "jitenrt-test-missing"
    result = subprocess.run(
        [sys.executable, "-c", FIRST_GTK_IMPORT.format(call=call)],
        env=env, capture_output=True, text=True, timeout=120,
    )
    assert result.stdout.strip().splitlines()[-1] == "x11", result.stderr
