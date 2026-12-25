"""Drive the real service through a live-mode peek with real `start`,
`live-region` and `stop` clients and XTEST keys, on a private bus and X server;
prints JSON for test_live_service.py."""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import queue
import subprocess
import sys
import threading
import time

SHIFT_L, LETTER_W = 0xFFE1, 0x0077


class Service:
    def __init__(self):
        self.lines: list[tuple[float, str]] = []
        self._queue: queue.Queue[str] = queue.Queue()
        self.started = time.monotonic()
        self.process = subprocess.Popen(
            [sys.executable, "-m", "jitenrt.cli", "--service"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.process.stderr:
            line = line.rstrip()
            self.lines.append((round(time.monotonic() - self.started, 3), line))
            self._queue.put(line)

    def wait_for(self, fragment: str, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if fragment in line:
                return True
        return False


class Keys:
    def __init__(self):
        self.xlib = ctypes.CDLL(ctypes.util.find_library("X11"))
        self.xtst = ctypes.CDLL(ctypes.util.find_library("Xtst"))
        self.xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.xlib.XOpenDisplay.restype = ctypes.c_void_p
        self.xlib.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self.xlib.XKeysymToKeycode.restype = ctypes.c_ubyte
        self.xlib.XFlush.argtypes = [ctypes.c_void_p]
        self.xtst.XTestFakeKeyEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.xtst.XTestFakeMotionEvent.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
        ]
        self.display = self.xlib.XOpenDisplay(None)

    def key(self, keysym: int, down: bool):
        code = self.xlib.XKeysymToKeycode(self.display, keysym)
        self.xtst.XTestFakeKeyEvent(self.display, code, int(down), 0)
        self.xlib.XFlush(self.display)

    def drag(self, start: tuple[int, int], end: tuple[int, int], steps: int = 12):
        self.xtst.XTestFakeMotionEvent(self.display, -1, start[0], start[1], 0)
        self.xlib.XFlush(self.display)
        time.sleep(0.1)
        self.xtst.XTestFakeButtonEvent(self.display, 1, 1, 0)
        self.xlib.XFlush(self.display)
        for step in range(1, steps + 1):
            x = start[0] + (end[0] - start[0]) * step // steps
            y = start[1] + (end[1] - start[1]) * step // steps
            self.xtst.XTestFakeMotionEvent(self.display, -1, x, y, 0)
            self.xlib.XFlush(self.display)
            time.sleep(0.02)
        self.xtst.XTestFakeButtonEvent(self.display, 1, 0, 0)
        self.xlib.XFlush(self.display)


def type_with_shift(service: Service, keys: Keys) -> tuple[bool, list[str]]:
    """Sprint (W, then Shift) and type a capital (Shift, then W); whether either
    opened a peek, and every line logged meanwhile."""

    before = len(service.lines)
    keys.key(LETTER_W, True)
    time.sleep(0.05)
    keys.key(SHIFT_L, True)
    time.sleep(0.4)
    keys.key(SHIFT_L, False)
    keys.key(LETTER_W, False)
    time.sleep(0.3)
    keys.key(SHIFT_L, True)
    time.sleep(0.03)
    keys.key(LETTER_W, True)
    keys.key(LETTER_W, False)
    time.sleep(0.05)
    keys.key(SHIFT_L, False)
    opened = service.wait_for("peek open", 1.5)
    return opened, [line for _, line in service.lines[before:]]


def cli(*arguments: str, timeout: float = 120) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "jitenrt.cli", *arguments],
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def wait_until(condition, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.1)
    return False


def main() -> int:
    results: dict[str, object] = {}
    # Debugging on, so peeks are traced for the checks below; typing must
    # stay silent all the same.
    from jitenrt.cli import service_running
    from jitenrt.config import Config, service_log_path
    from jitenrt.installation import InstallationPaths

    Config().set("debug.level", 1)
    results["start_before_install_code"] = cli("start").returncode
    InstallationPaths.current().marker.write_text("{}", encoding="utf-8")
    service = Service()
    keys = Keys()
    try:
        results["service_up"] = wait_until(service_running, 60)
        start = cli("start")
        results["start_code"], results["start_out"] = start.returncode, start.stdout
        results["watching"] = service.wait_for("watching :", 60)
        again = cli("start")
        results["start_again_code"], results["start_again_out"] = again.returncode, again.stdout
        # Let OCR preload settle before the first peek.
        time.sleep(1)

        results["typing_opened"], results["typing_log"] = type_with_shift(service, keys)

        keys.key(SHIFT_L, True)
        results["opened"] = service.wait_for("peek open", 15)
        time.sleep(0.8)
        keys.key(SHIFT_L, False)
        results["closed"] = service.wait_for("peek close", 10)

        # Captures after a peek wait for an overlay-free frame - once logged.
        time.sleep(0.5)
        results["typing_after_peek_opened"], results["typing_after_peek_log"] = (
            type_with_shift(service, keys)
        )

        # Draw a live region with the mouse, then peek inside it. A short
        # countdown, so the delayed capture path is the one exercised.
        time.sleep(0.5)
        # Waits, as in a terminal, until the region is drawn.
        region = subprocess.Popen(
            [sys.executable, "-m", "jitenrt.cli", "live-region", "--delay", "1"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        results["region_countdown"] = service.wait_for("live region: capturing in 1 s", 10)
        time.sleep(3.0)
        keys.drag((100, 100), (900, 500))
        results["region_saved"] = service.wait_for("live region saved", 10)
        region_out, _ = region.communicate(timeout=30)
        results["region_code"], results["region_out"] = region.returncode, region_out
        time.sleep(0.5)
        keys.key(SHIFT_L, True)
        results["region_peek"] = service.wait_for("(peek, region)", 15)
        keys.key(SHIFT_L, False)
        service.wait_for("peek close", 10)

        stop = cli("stop", timeout=60)
        results["stop_code"], results["stop_out"] = stop.returncode, stop.stdout
        results["service_exit"] = service.process.wait(timeout=60)
        results["stopped"] = wait_until(lambda: not service_running(), 10)

        # As installed: no service yet, so `start` launches one detached,
        # logging to service.log, and returns once live mode reports.
        Config().set("capture.restore_token", "old choice")
        detached = cli("start")
        results["detached_code"], results["detached_out"] = detached.returncode, detached.stdout
        results["detached_running"] = service_running()

        # Only this client is told it is a portal session; Xvfb has no portal.
        change = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys; from jitenrt import cli; "
                "cli.capture_backend_name = lambda config: 'portal'; "
                "sys.exit(cli.main(['change-monitor']))",
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        results["change_code"] = change.returncode
        results["change_out"] = change.stdout + change.stderr
        results["change_running"] = service_running()
        results["detached_stop_code"] = cli("stop", timeout=60).returncode
        results["detached_stopped"] = wait_until(lambda: not service_running(), 10)
        results["change_token"] = Config().get("capture.restore_token")
        log = service_log_path()
        results["detached_log"] = log.read_text(encoding="utf-8") if log.exists() else ""
    finally:
        if service.process.poll() is None:
            service.process.kill()
        if service_running():
            cli("stop", timeout=60)
    time.sleep(0.2)
    results["log"] = [line for _, line in service.lines]
    print(json.dumps(results))
    return 0


if __name__ == "__main__":
    sys.exit(main())
