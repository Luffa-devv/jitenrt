"""The live session: key watchers per X display, a connected screen cast, and
the trigger rules. The outside world is reached only through a `LiveHost`,
whose callbacks always arrive on the main loop."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Protocol

from . import APP_NAME
from .displays import XDisplay
from .keywatch import parse_line, watcher_command
from .trigger import DEFAULT_TRIGGER_KEY, Action, PeekTrigger


@dataclass
class OverlayEvents:
    on_active: Callable[[bool], None]
    on_released: Callable[[], None]
    on_closed: Callable[[], None]
    # Where the trigger press was heard, to name the game on a card. Never logged.
    display: str = ""


class Closable(Protocol):
    def close(self) -> None: ...


class LiveHost(Protocol):
    def now(self) -> float: ...
    def call_later(self, seconds: float, callback: Callable[[], None]) -> Callable[[], None]: ...
    def call_soon(self, callback: Callable[[], None]) -> None: ...
    def run_in_thread(self, name: str, work: Callable[[], None]) -> None: ...
    def sleep(self, seconds: float) -> None: ...  # called from worker threads
    def scan_displays(self, include_gamescope: bool) -> tuple[XDisplay, ...]: ...
    def start_watcher(
        self,
        display: XDisplay,
        key: str,
        buttons: bool,
        on_line: Callable[[str], None],
        on_exit: Callable[[int], None],
    ) -> Closable: ...
    def connect_capture(self) -> None: ...
    def disconnect_capture(self) -> None: ...
    def capture_sequence(self) -> int | None: ...
    def capture_frame(self, after_sequence: int | None) -> Any: ...
    def warm_up(self) -> None: ...  # called from a worker thread
    # Starts reading the frame at once; cancel() abandons it between lines.
    def begin_recognition(self, image: Any) -> Any: ...
    def open_overlay(
        self, image: Any, key: str, events: OverlayEvents, recognition: Any
    ) -> Closable | None: ...
    # A problem the user must see while playing; never takes focus.
    def alert(self, title: str, detail: str) -> None: ...
    def log(self, message: str) -> None: ...
    # Logged only while debugging is on (`debug.level` 1 or more).
    def trace(self, message: str) -> None: ...


@dataclass
class _Watcher:
    serial: int
    handle: Closable
    started_at: float
    source: str = "desktop"


class LiveSession:
    RESCAN_SECONDS = 2.0
    # Wait before restarting a watcher that died young; its server may be gone.
    RETRY_SECONDS = 10.0
    # Closes a peek whose release was somehow never seen.
    WATCHDOG_SECONDS = 60.0
    # How long after an overlay closes before a new frame is pulled.
    CLOSE_SETTLE_SECONDS = 0.12

    def __init__(self, host: LiveHost, config):
        self.host = host
        self.config = config
        self.armed = False
        self.trigger = PeekTrigger()
        self.key = DEFAULT_TRIGGER_KEY
        self.buttons = True
        self.include_gamescope = True
        self._watchers: dict[str, _Watcher] = {}
        self._failed_at: dict[str, float] = {}
        self._serial = 0
        self._peek = 0
        self._capturing: int | None = None
        self._frame: Any = None
        # Started as soon as the frame lands, during the solo window.
        self._recognition: Any = None
        self._open_wanted = False
        self._peek_display = ""
        # Held until the solo window passes; the press may still become typing.
        self._capture_error: str | None = None
        self._overlay: Closable | None = None
        self._close_sequence: int | None = None
        self._closed_at = float("-inf")
        self._cancel_tick: Callable[[], None] | None = None
        self._cancel_rescan: Callable[[], None] | None = None
        self._cancel_watchdog: Callable[[], None] | None = None
        # What arm() still waits for before it reports, and what went wrong.
        self._on_ready: Callable[[list[str]], None] | None = None
        self._pending: set[str] = set()
        self._problems: list[str] = []
        # One alert per kind of problem since arm().
        self._alerted: set[str] = set()

    # --- switching on and off ------------------------------------------------
    def arm(self, on_ready: Callable[[list[str]], None] | None = None) -> None:
        """Switch live mode on. `on_ready` gets the problems met once the screen,
        the X displays and OCR are ready; a screen that won't connect disarms."""

        if self.armed:
            return
        get = self.config.get
        self.key = str(get("live.trigger_key", DEFAULT_TRIGGER_KEY))
        self.buttons = bool(get("live.cancel_on_mouse_button", True))
        self.include_gamescope = bool(get("live.watch_gamescope", True))
        self.trigger = PeekTrigger(
            solo_window=float(get("live.solo_window_ms", 150)) / 1000,
            release_grace=float(get("live.release_grace_ms", 120)) / 1000,
        )
        self.armed = True
        self._close_sequence = None
        self._closed_at = float("-inf")
        self._on_ready = on_ready
        self._pending = {"capture", "displays", "ocr"}
        self._problems = []
        self._alerted = set()

        def connect() -> None:
            try:
                self.host.connect_capture()
            except Exception as exc:
                message = str(exc)
                self.host.call_soon(lambda: self._connect_failed(message))
                return
            self.host.call_soon(lambda: self._settled("capture"))

        self.host.run_in_thread("live-connect", connect)

        def warm_up() -> None:
            # Load the models now rather than on the first peek.
            try:
                self.host.warm_up()
            except Exception as exc:
                message = str(exc)
                self.host.call_soon(lambda: self._warm_up_failed(message))
                return
            self.host.call_soon(lambda: self._settled("ocr"))

        self.host.run_in_thread("live-warm-up", warm_up)
        self._rescan()
        self.host.log(f"live mode on: trigger {self.key}")

    def _settled(self, part: str, problem: str | None = None) -> None:
        if part not in self._pending:
            return
        self._pending.discard(part)
        if problem:
            self._problems.append(problem)
        if not self._pending or (part == "capture" and problem):
            self._report()

    def _report(self, problem: str | None = None) -> None:
        if problem:
            self._problems.append(problem)
        self._pending.clear()
        done, self._on_ready = self._on_ready, None
        if done is not None:
            done(list(self._problems))

    def _warm_up_failed(self, message: str) -> None:
        self.host.log(f"OCR warm-up failed: {message}")
        self._settled("ocr", f"OCR could not load: {message}")

    def disarm(self) -> None:
        if not self.armed:
            return
        self.armed = False
        # A start still waiting to report must not wait forever.
        if self._pending:
            self._report("live mode was switched off")
        for cancel in (self._cancel_tick, self._cancel_rescan, self._cancel_watchdog):
            if cancel is not None:
                cancel()
        self._cancel_tick = self._cancel_rescan = self._cancel_watchdog = None
        for watcher in self._watchers.values():
            watcher.handle.close()
        self._watchers.clear()
        self._failed_at.clear()
        self._discard_peek()
        overlay, self._overlay = self._overlay, None
        if overlay is not None:
            overlay.close()
        self.trigger.overlay_closed(self.host.now())
        self.host.disconnect_capture()
        self.host.log("live mode off")

    def _connect_failed(self, message: str) -> None:
        if not self.armed:
            return
        # Told to the `start` waiting in the terminal (see arm()).
        self.host.log(f"screen connection failed: {message}")
        self._settled("capture", f"Could not connect to the screen: {message}")
        self.disarm()

    def _alert(self, kind: str, title: str, detail: str) -> None:
        if kind in self._alerted:
            return
        self._alerted.add(kind)
        self.host.alert(title, detail)

    # --- watchers --------------------------------------------------------------
    def _rescan(self) -> None:
        if not self.armed:
            return
        include = self.include_gamescope

        def scan() -> None:
            try:
                displays = self.host.scan_displays(include)
            except Exception as exc:
                message = str(exc)
                self.host.call_soon(lambda: self._scan_failed(message))
                return
            self.host.call_soon(lambda: self._reconcile(displays))

        self.host.run_in_thread("live-displays", scan)
        self._cancel_rescan = self.host.call_later(self.RESCAN_SECONDS, self._rescan)

    def _scan_failed(self, message: str) -> None:
        self.host.log(f"display scan failed: {message}")
        self._settled("displays", f"Could not look for X displays: {message}")

    def _reconcile(self, displays: tuple[XDisplay, ...]) -> None:
        if not self.armed:
            return
        self._settled(
            "displays",
            None if displays else "No X display to watch yet; games under XWayland "
            "or gamescope are picked up as they start",
        )
        wanted = {display.name: display for display in displays}
        for name in [name for name in self._watchers if name not in wanted]:
            self._watchers.pop(name).handle.close()
            self.host.log(f"stopped watching {name}")
        now = self.host.now()
        for name, display in wanted.items():
            if name in self._watchers:
                continue
            failed = self._failed_at.get(name)
            if failed is not None and now - failed < self.RETRY_SECONDS:
                continue
            self._start_watcher(display, now)

    def _start_watcher(self, display: XDisplay, now: float) -> None:
        self._serial += 1
        serial = self._serial
        handle = self.host.start_watcher(
            display,
            self.key,
            self.buttons,
            lambda line: self._watcher_line(serial, display.name, line),
            lambda code: self._watcher_exit(serial, display.name, code),
        )
        self._watchers[display.name] = _Watcher(serial, handle, now, display.source)
        self.host.log(f"watching {display.name} ({display.source}) for {self.key}")

    def _current(self, serial: int, name: str) -> bool:
        watcher = self._watchers.get(name)
        return self.armed and watcher is not None and watcher.serial == serial

    def _watcher_line(self, serial: int, name: str, line: str) -> None:
        if not self._current(serial, name):
            return
        event = parse_line(line)
        if event is None:
            return
        now = self.host.now()
        if event.kind == "press":
            self._act(self.trigger.key_pressed(now, event.others_held), name)
        elif event.kind == "release":
            self._act(self.trigger.watcher_released(now), name)
        elif event.kind == "other":
            self._act(self.trigger.other_input(now), name)
        elif event.kind in ("gone", "error"):
            self.host.log(f"watcher on {name}: {line.strip()}")
            detail = line.strip().removeprefix("error").strip()
            # A nested server that just quit is a game ending, not a fault.
            vanished = detail.startswith("cannot open display")
            if event.kind == "error" and (
                self._watchers[name].source == "desktop" or not vanished
            ):
                self._alert(
                    "watcher",
                    f"{APP_NAME} cannot hear the trigger key",
                    f"On display {name}: {detail}",
                )

    def _watcher_exit(self, serial: int, name: str, code: int) -> None:
        if not self._current(serial, name):
            return
        watcher = self._watchers.pop(name)
        now = self.host.now()
        if now - watcher.started_at < self.RETRY_SECONDS:
            self._failed_at[name] = now
        self.host.log(f"watcher on {name} ended (code {code})")

    # --- peeks -------------------------------------------------------------------
    def _act(self, action: Action, source: str = "") -> None:
        # Captures and cancels are never logged: they would timestamp typing.
        if action in (Action.OPEN, Action.CLOSE):
            where = f" on {source}" if source else ""
            self.host.trace(f"peek {action.value}{where}: {self.trigger.reason}")
        if action in (Action.CAPTURE, Action.OPEN) and source:
            # A timer's OPEN has no source and keeps the press's display.
            self._peek_display = source
        if action is Action.CAPTURE:
            self._start_capture()
        elif action is Action.OPEN:
            self._open_wanted = True
            if self._capture_error is not None:
                self._report_capture_failure(self._capture_error)
            elif self._frame is not None:
                self._show()
            elif self._capturing != self._peek:
                # No solo window: nothing was captured at the press.
                self._start_capture(keep_open_wanted=True)
        elif action is Action.CANCEL:
            self._discard_peek()
        elif action is Action.CLOSE:
            overlay, self._overlay = self._overlay, None
            if overlay is None:
                # Released before the frame arrived: never show it.
                self._discard_peek()
            else:
                self._cancel_watchdog_timer()
                self._cancel_recognition()
                self._record_close()
                overlay.close()
        self._schedule_tick()

    def _schedule_tick(self) -> None:
        if self._cancel_tick is not None:
            self._cancel_tick()
            self._cancel_tick = None
        deadline = self.trigger.next_deadline()
        if deadline is None or not self.armed:
            return

        def tick() -> None:
            self._cancel_tick = None
            self._act(self.trigger.tick(self.host.now()))

        self._cancel_tick = self.host.call_later(max(0.0, deadline - self.host.now()), tick)

    def _start_capture(self, keep_open_wanted: bool = False) -> None:
        self._discard_peek(keep_open_wanted=keep_open_wanted)
        peek = self._peek
        self._capturing = peek
        after = self._close_sequence
        # Wait out frames that may still show the last overlay.
        settle = self.CLOSE_SETTLE_SECONDS - (self.host.now() - self._closed_at)

        def capture() -> None:
            try:
                if settle > 0:
                    self.host.sleep(settle)
                image = self.host.capture_frame(after)
            except Exception as exc:
                message = str(exc)
                self.host.call_soon(lambda: self._capture_failed(peek, message))
                return
            self.host.call_soon(lambda: self._frame_ready(peek, image))

        self.host.run_in_thread("live-capture", capture)

    def _discard_peek(self, keep_open_wanted: bool = False) -> None:
        """Forget the frame being taken or held for the current peek."""

        self._peek += 1
        self._capturing = None
        self._capture_error = None
        self._cancel_recognition()
        frame, self._frame = self._frame, None
        if frame is not None:
            frame.close()
        if not keep_open_wanted:
            self._open_wanted = False

    def _cancel_recognition(self) -> None:
        # Frees the CPU and the OCR lock for the next peek.
        recognition, self._recognition = self._recognition, None
        if recognition is not None:
            recognition.cancel()

    def _frame_ready(self, peek: int, image: Any) -> None:
        if peek != self._peek or not self.armed:
            image.close()
            return
        self._capturing = None
        self._frame = image
        self._recognition = self.host.begin_recognition(image)
        if self._open_wanted:
            self._show()

    def _capture_failed(self, peek: int, message: str) -> None:
        if peek != self._peek or not self.armed:
            return
        self._capturing = None
        if self._open_wanted:
            self._report_capture_failure(message)
        else:
            # Reporting now would mark every keystroke while capture is broken.
            self._capture_error = message

    def _report_capture_failure(self, message: str) -> None:
        self._capture_error = None
        self._open_wanted = False
        self.trigger.overlay_closed(self.host.now())
        self._schedule_tick()
        self.host.log(f"capture failed: {message}")
        self._alert("capture", f"{APP_NAME} could not capture the screen", message)

    def _show(self) -> None:
        image, self._frame = self._frame, None
        self._open_wanted = False
        peek = self._peek

        def current() -> bool:
            return self.armed and peek == self._peek

        def active(is_active: bool) -> None:
            if current():
                self._act(self.trigger.overlay_active(is_active, self.host.now()))

        def released() -> None:
            if current():
                self._act(self.trigger.overlay_released(self.host.now()))

        def closed() -> None:
            # Esc, a click, or the window going away on its own.
            if self._overlay is not handle_box[0]:
                return
            self._overlay = None
            self._record_close()
            self._cancel_watchdog_timer()
            self._cancel_recognition()
            self.trigger.overlay_closed(self.host.now())
            self._schedule_tick()

        handle_box: list[Closable | None] = [None]
        handle = self.host.open_overlay(
            image, self.key, OverlayEvents(active, released, closed, self._peek_display), self._recognition
        )
        if handle is None:
            # The live-region picker holds the screen.
            self.host.log("peek skipped: another overlay is open")
            self._cancel_recognition()
            self.trigger.overlay_closed(self.host.now())
            self._schedule_tick()
            return
        handle_box[0] = handle
        self._overlay = handle

        def watchdog() -> None:
            self._cancel_watchdog = None
            if self._overlay is handle:
                self.host.log("peek closed by watchdog: no release seen")
                self._overlay = None
                self._record_close()
                self._cancel_recognition()
                handle.close()
                self.trigger.overlay_closed(self.host.now())
                self._schedule_tick()

        self._cancel_watchdog_timer()
        self._cancel_watchdog = self.host.call_later(self.WATCHDOG_SECONDS, watchdog)

    def _record_close(self) -> None:
        # The next peek needs a frame from after this overlay, or it may show it.
        self._close_sequence = self.host.capture_sequence()
        self._closed_at = self.host.now()

    def _cancel_watchdog_timer(self) -> None:
        if self._cancel_watchdog is not None:
            self._cancel_watchdog()
            self._cancel_watchdog = None


def live_region(config, frame_size: tuple[int, int]) -> tuple[int, int, int, int] | None:
    """The saved live.region if it was drawn on a frame of `frame_size`, else None."""

    saved = config.get("live.region")
    if not isinstance(saved, dict):
        return None
    box, frame = saved.get("box"), saved.get("frame")
    try:
        left, top, right, bottom = (int(value) for value in box)
        width, height = (int(value) for value in frame)
    except (TypeError, ValueError):
        return None
    if (width, height) != tuple(frame_size) or right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def region_setting(box: tuple[int, int, int, int], frame_size: tuple[int, int]) -> dict:
    return {"box": [int(value) for value in box], "frame": [int(value) for value in frame_size]}


# Time to switch from the terminal to the game before the capture.
REGION_DELAY_SECONDS = 5.0
REGION_DELAY_LIMIT = 60.0


def region_delay(arguments: list[str]) -> float:
    """Seconds before `live-region` captures, from `--delay N` or `--delay=N`."""

    value: str | None = None
    for index, argument in enumerate(arguments):
        if argument == "--delay" and index + 1 < len(arguments):
            value = arguments[index + 1]
        elif argument.startswith("--delay="):
            value = argument.split("=", 1)[1]
    if value is None:
        return REGION_DELAY_SECONDS
    try:
        seconds = float(value)
    except ValueError:
        return REGION_DELAY_SECONDS
    return max(0.0, min(REGION_DELAY_LIMIT, seconds))


class WatcherProcess:
    """One `python -m jitenrt.keywatch` child; `post` runs both callbacks on the main loop."""

    def __init__(
        self,
        display: XDisplay,
        key: str,
        buttons: bool,
        on_line: Callable[[str], None],
        on_exit: Callable[[int], None],
        post: Callable[[Callable[[], None]], None],
        command: list[str] | None = None,
    ):
        environment = dict(os.environ)
        if display.xauthority:
            environment["XAUTHORITY"] = display.xauthority
        source = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        # The child imports this package; make sure it finds the same tree.
        environment["PYTHONPATH"] = os.pathsep.join(
            part for part in (source, environment.get("PYTHONPATH", "")) if part
        )
        self.process = subprocess.Popen(
            command or watcher_command(sys.executable, display.name, key, buttons),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            text=True,
            env=environment,
        )
        self._closed = False
        threading.Thread(
            target=self._read,
            args=(on_line, on_exit, post),
            name=f"keywatch-{display.name}",
            daemon=True,
        ).start()

    def _read(self, on_line, on_exit, post) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            post(lambda line=line: on_line(line))
        code = self.process.wait()
        post(lambda: on_exit(code))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()


__all__ = [
    "LiveHost",
    "LiveSession",
    "OverlayEvents",
    "WatcherProcess",
    "live_region",
    "region_delay",
    "region_setting",
]
