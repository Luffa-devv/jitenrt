from __future__ import annotations

import sys
import time

import pytest

from jitenrt.config import Config
from jitenrt.displays import XDisplay
from jitenrt.live import LiveSession, WatcherProcess

DESKTOP = XDisplay(":0", "/run/user/1000/.mutter-Xwaylandauth.X", "desktop")
GAMESCOPE = XDisplay(":2", "", "gamescope")


class FakeImage:
    def __init__(self, name):
        self.name = name
        self.closed = False

    def close(self):
        self.closed = True


class FakeWatcher:
    def __init__(self, display, key, buttons, on_line, on_exit):
        self.display, self.key, self.buttons = display, key, buttons
        self.on_line, self.on_exit = on_line, on_exit
        self.closed = False

    def say(self, line):
        self.on_line(line + "\n")

    def close(self):
        self.closed = True


class FakeRecognition:
    def __init__(self, image):
        self.image = image
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


class FakeOverlay:
    def __init__(self, image, key, events, recognition=None):
        self.image, self.key, self.events = image, key, events
        self.recognition = recognition
        self.closed = False

    def close(self):
        # ScanOverlay.close() runs its on_close callback synchronously.
        if not self.closed:
            self.closed = True
            self.events.on_closed()


class FakeHost:
    """Manual clock; main-loop callbacks and worker jobs run on pump()."""

    def __init__(self, displays=(DESKTOP,)):
        self.t = 100.0
        self.timers = []
        self.queue = []
        self.displays = tuple(displays)
        self.watchers = []
        self.overlays = []
        self.frames_requested = []
        self.sleeps = []
        self.alerts = []
        self.logs = []
        self.traces = []
        self.connected = 0
        self.disconnected = 0
        self.sequence = 5
        self.busy = False
        self.connect_error = None
        self.capture_error = None
        self.warm_up_error = None
        self.frame_number = 0
        self.images = []
        self.recognitions = []
        self.warmed = 0

    # clock and loop
    def now(self):
        return self.t

    def call_later(self, seconds, callback):
        timer = {"due": self.t + seconds, "callback": callback, "live": True}
        self.timers.append(timer)
        return lambda: timer.update(live=False)

    def call_soon(self, callback):
        self.queue.append(callback)

    def run_in_thread(self, name, work):
        self.queue.append(work)

    def sleep(self, seconds):
        self.sleeps.append(round(seconds, 3))

    def pump(self):
        while self.queue:
            self.queue.pop(0)()

    def advance(self, seconds):
        target = self.t + seconds
        while True:
            due = [timer for timer in self.timers if timer["live"] and timer["due"] <= target]
            if not due:
                break
            timer = min(due, key=lambda item: item["due"])
            timer["live"] = False
            self.t = max(self.t, timer["due"])
            timer["callback"]()
            self.pump()
        self.t = target
        self.pump()

    # services
    def scan_displays(self, include_gamescope):
        return tuple(d for d in self.displays if include_gamescope or d.source == "desktop")

    def start_watcher(self, display, key, buttons, on_line, on_exit):
        watcher = FakeWatcher(display, key, buttons, on_line, on_exit)
        self.watchers.append(watcher)
        return watcher

    def connect_capture(self):
        if self.connect_error:
            raise RuntimeError(self.connect_error)
        self.connected += 1

    def disconnect_capture(self):
        self.disconnected += 1

    def capture_sequence(self):
        return self.sequence

    def capture_frame(self, after_sequence):
        self.frames_requested.append(after_sequence)
        if self.capture_error:
            raise RuntimeError(self.capture_error)
        self.frame_number += 1
        image = FakeImage(f"frame{self.frame_number}")
        self.images.append(image)
        return image

    def warm_up(self):
        if self.warm_up_error:
            raise RuntimeError(self.warm_up_error)
        self.warmed += 1

    def begin_recognition(self, image):
        recognition = FakeRecognition(image)
        self.recognitions.append(recognition)
        return recognition

    def open_overlay(self, image, key, events, recognition):
        if self.busy:
            image.close()
            return None
        overlay = FakeOverlay(image, key, events, recognition)
        self.overlays.append(overlay)
        return overlay

    def alert(self, title, detail):
        self.alerts.append(title)

    def log(self, message):
        self.logs.append(message)

    def trace(self, message):
        self.traces.append(message)

    # helpers
    def watcher(self, name):
        return next(w for w in reversed(self.watchers) if w.display.name == name and not w.closed)


@pytest.fixture
def host():
    return FakeHost()


@pytest.fixture
def session(host, tmp_path):
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm()
    host.pump()
    return live


def press(host, name=":0", others=0):
    host.watcher(name).say(f"press others={others}")
    host.pump()


def peek_open(host, name=":0"):
    press(host, name)
    host.advance(0.15)
    return host.overlays[-1]


# --- switching on and off -------------------------------------------------------


def test_arming_connects_capture_and_watches_the_desktop(host, session):
    assert session.armed
    assert host.connected == 1
    assert [w.display.name for w in host.watchers] == [":0"]
    assert host.watchers[0].key == "Shift_L" and host.watchers[0].buttons
    # `start` reports in the terminal; a working start puts nothing on screen.
    assert host.alerts == []


def test_start_hears_once_capture_displays_and_ocr_are_ready(host, tmp_path):
    reports = []
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm(on_ready=reports.append)
    assert reports == []
    host.pump()

    assert reports == [[]]
    assert live.armed


@pytest.mark.parametrize(
    "setup, expected",
    [
        (lambda host: setattr(host, "displays", ()), "No X display to watch yet"),
        (lambda host: setattr(host, "warm_up_error", "no model"), "OCR could not load: no model"),
    ],
)
def test_start_hears_what_went_wrong_and_stays_on(host, tmp_path, setup, expected):
    setup(host)
    reports = []
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm(on_ready=reports.append)
    host.pump()

    assert len(reports) == 1 and len(reports[0]) == 1
    assert reports[0][0].startswith(expected)
    assert live.armed


def test_a_screen_that_cannot_connect_reports_and_switches_off(host, tmp_path):
    host.connect_error = "portal dialog dismissed"
    reports = []
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm(on_ready=reports.append)
    host.pump()

    assert reports == [["Could not connect to the screen: portal dialog dismissed"]]
    assert not live.armed


def test_switching_off_before_ready_still_answers_the_start(host, tmp_path):
    reports = []
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm(on_ready=reports.append)
    live.disarm()
    host.pump()

    assert reports == [["live mode was switched off"]]


def test_switching_off_cleans_up(host, session):
    session.disarm()

    assert not session.armed
    assert all(w.closed for w in host.watchers)
    assert host.disconnected == 1
    assert host.logs[-1] == "live mode off"
    host.advance(10)
    assert len(host.watchers) == 1, "no rescans after switching off"


def test_settings_are_read_when_switched_on(host, tmp_path):
    config = Config(tmp_path / "config.json")
    config.set("live.trigger_key", "Control_R")
    config.set("live.cancel_on_mouse_button", False)
    live = LiveSession(host, config)
    live.arm()
    host.pump()

    assert host.watchers[0].key == "Control_R"
    assert not host.watchers[0].buttons


def test_a_failed_connection_switches_live_mode_back_off(host, tmp_path):
    host.connect_error = "portal cancelled"
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm()
    host.pump()

    assert not live.armed
    assert "screen connection failed: portal cancelled" in host.logs


# --- watchers --------------------------------------------------------------------


DEAF = "JitenRT cannot hear the trigger key"


def test_a_watcher_error_on_the_desktop_alerts_once_per_start(host, session):
    host.watcher(":0").say("error XInput2 is not available")
    host.watcher(":0").say("error XInput2 is not available")
    host.pump()

    assert host.alerts == [DEAF]
    session.disarm()
    session.arm()
    host.pump()
    host.watcher(":0").say("error cannot open display ':0'")
    host.pump()
    assert host.alerts == [DEAF, DEAF]


def test_a_gamescope_server_that_just_quit_is_not_an_alert(tmp_path):
    host = FakeHost(displays=(DESKTOP, GAMESCOPE))
    live = LiveSession(host, Config(tmp_path / "config.json"))
    live.arm()
    host.pump()

    host.watcher(":2").say("error cannot open display ':2'")
    host.watcher(":2").say("gone")
    host.pump()
    assert host.alerts == []
    host.watcher(":2").say("error libX11 or libXi is not available")
    host.pump()
    assert host.alerts == [DEAF]


def test_a_gamescope_display_is_picked_up_and_dropped(host, session):
    host.displays = (DESKTOP, GAMESCOPE)
    host.advance(2.0)
    assert host.watcher(":2").display == GAMESCOPE

    gamescope_watcher = host.watcher(":2")
    host.displays = (DESKTOP,)
    host.advance(2.0)
    assert gamescope_watcher.closed


def test_watch_gamescope_off_ignores_gamescope(host, tmp_path):
    host.displays = (DESKTOP, GAMESCOPE)
    config = Config(tmp_path / "config.json")
    config.set("live.watch_gamescope", False)
    LiveSession(host, config).arm()
    host.pump()

    assert [w.display.name for w in host.watchers] == [":0"]


def test_a_watcher_that_dies_at_once_is_not_restarted_in_a_tight_loop(host, session):
    host.displays = (DESKTOP, GAMESCOPE)
    host.advance(2.0)
    first = host.watcher(":2")
    first.on_exit(1)

    host.advance(2.0)
    assert len([w for w in host.watchers if w.display.name == ":2"]) == 1
    host.advance(LiveSession.RETRY_SECONDS)
    assert len([w for w in host.watchers if w.display.name == ":2"]) == 2


def test_lines_from_a_replaced_watcher_are_ignored(host, session):
    host.displays = (DESKTOP, GAMESCOPE)
    host.advance(2.0)
    old = host.watcher(":2")
    old.on_exit(1)
    host.advance(LiveSession.RETRY_SECONDS + 2.0)

    old.say("press others=0")
    host.pump()
    assert host.frames_requested == []


# --- peeks -----------------------------------------------------------------------


def test_held_alone_captures_at_the_press_and_opens_after_the_window(host, session):
    press(host)
    assert host.frames_requested == [None]
    assert host.overlays == []

    host.advance(0.149)
    assert host.overlays == []
    host.advance(0.001)
    overlay = host.overlays[-1]
    assert overlay.image.name == "frame1"
    assert overlay.key == "Shift_L"


def test_the_overlay_is_told_which_display_the_press_came_from(host, session):
    # The open comes from the solo window's timer, which carries no display;
    # the press's is kept for it - the game is there, for an Anki card's name.
    assert peek_open(host).events.display == ":0"
    host.overlays[-1].events.on_active(True)
    host.overlays[-1].events.on_released()
    host.pump()
    host.advance(1.0)
    host.displays = (DESKTOP, GAMESCOPE)
    host.advance(2.0)
    assert peek_open(host, ":2").events.display == ":2"


def test_the_press_display_is_never_logged(host, session):
    peek_open(host)
    assert not any(":0" in line for line in host.logs if "watching" not in line)


def test_release_over_the_focused_overlay_closes_it(host, session):
    overlay = peek_open(host)
    overlay.events.on_active(True)
    host.watcher(":0").say("release")  # gamescope's synthetic one
    host.pump()
    assert not overlay.closed

    overlay.events.on_released()
    host.pump()
    assert overlay.closed


def test_the_next_peek_waits_for_a_frame_without_the_overlay(host, session):
    overlay = peek_open(host)
    overlay.events.on_active(True)
    host.sequence = 42
    overlay.events.on_released()
    host.pump()

    host.advance(0.05)
    press(host)
    assert host.frames_requested == [None, 42]
    assert host.sleeps == [0.07], "pulled only once the closed overlay has left the screen"

    host.advance(5.0)
    overlay = peek_open(host)
    overlay.events.on_released()
    host.advance(1.0)
    press(host)
    assert host.sleeps == [0.07], "no wait long after the close"


def test_shift_with_w_held_never_captures(host, session):
    press(host, others=1)
    host.advance(1.0)

    assert host.frames_requested == []
    assert host.overlays == []


def test_w_inside_the_window_drops_the_captured_frame(host, session):
    host.watcher(":0").say("press others=0")
    host.watcher(":0").say("other")
    host.pump()
    host.advance(1.0)

    assert host.overlays == []
    assert host.frames_requested == [None]


def test_typing_with_the_trigger_key_logs_and_traces_nothing(host, session):
    logs, traces, notes = list(host.logs), list(host.traces), list(host.alerts)
    press(host, others=1)  # Shift with W held: sprinting
    host.watcher(":0").say("release")
    host.watcher(":0").say("press others=0")  # Shift, then W: a capital
    host.watcher(":0").say("other")
    host.watcher(":0").say("release")
    host.pump()
    host.advance(1.0)

    assert host.logs == logs
    assert host.traces == traces
    assert host.alerts == notes


def test_a_peek_is_traced_but_never_logged(host, session):
    logs = list(host.logs)
    overlay = peek_open(host)
    overlay.events.on_active(True)
    overlay.events.on_released()
    host.pump()

    assert host.logs == logs
    assert [line.split(":")[0] for line in host.traces] == ["peek open", "peek close"]


def test_a_frame_that_arrives_after_a_cancel_is_closed_not_shown(host, session):
    host.watcher(":0").say("press others=0")
    host.watcher(":0").say("other")
    host.pump()

    assert host.overlays == []
    # The capture job ran after the cancel; its frame must not leak.
    assert host.frames_requested == [None]
    assert [image.closed for image in host.images] == [True]


def test_release_before_the_frame_arrives_never_shows_the_overlay(host, session):
    host.watcher(":0").say("press others=0")
    host.queue.clear()  # the capture job has not finished yet
    host.advance(0.15)  # window passes: OPEN wanted, no frame
    host.watcher(":0").say("release")
    host.advance(0.2)  # grace expires with no overlay: CLOSE

    host.queue.append(lambda: session._frame_ready(session._peek - 1, FakeImage("late")))
    host.pump()
    assert host.overlays == []


def test_synthetic_release_before_focus_is_discarded(host, session):
    overlay = peek_open(host)
    host.watcher(":0").say("release")
    host.pump()
    overlay.events.on_active(True)
    host.advance(0.5)

    assert not overlay.closed
    overlay.events.on_released()
    assert overlay.closed


def test_overlay_that_never_gets_focus_closes_on_the_watcher_release(host, session):
    overlay = peek_open(host)
    host.watcher(":0").say("release")
    host.pump()
    host.advance(0.119)
    assert not overlay.closed
    host.advance(0.001)
    assert overlay.closed


def test_escape_closes_and_the_next_press_works(host, session):
    overlay = peek_open(host)
    overlay.close()  # Esc or a click inside ScanOverlay
    host.pump()

    second = peek_open(host)
    assert second is not overlay


def test_watchdog_closes_a_peek_whose_release_was_lost(host, session):
    overlay = peek_open(host)
    overlay.events.on_active(True)
    host.advance(LiveSession.WATCHDOG_SECONDS)

    assert overlay.closed
    assert any("watchdog" in line for line in host.logs)
    peek_open(host)


def test_closing_by_release_cancels_the_watchdog(host, session):
    overlay = peek_open(host)
    overlay.events.on_active(True)
    overlay.events.on_released()
    host.pump()

    assert not [t for t in host.timers if t["live"] and t["due"] - host.t > 30]


def test_a_one_off_scan_on_screen_blocks_peeks_without_wedging_them(host, session):
    host.busy = True
    press(host)
    host.advance(0.2)
    assert host.overlays == []

    host.busy = False
    peek_open(host)
    assert len(host.overlays) == 1


CAPTURE = "JitenRT could not capture the screen"


def test_a_capture_failure_is_reported_and_the_trigger_recovers(host, session):
    host.capture_error = "no frame"
    press(host)
    # Held through the solo window: the press could still become Shift+W.
    assert CAPTURE not in host.alerts
    host.advance(0.15)
    assert host.alerts == [CAPTURE]

    host.capture_error = None
    host.watcher(":0").say("release")
    host.advance(1.0)
    peek_open(host)
    assert len(host.overlays) == 1


def test_a_capture_failure_alerts_once_however_often_it_recurs(host, session):
    host.capture_error = "no frame"
    for _ in range(3):
        press(host)
        host.advance(0.15)
        host.watcher(":0").say("release")
        host.advance(1.0)

    assert host.alerts == [CAPTURE]
    assert host.logs.count("capture failed: no frame") == 3


def test_a_capture_failure_on_shift_w_is_never_reported(host, session):
    host.capture_error = "no frame"
    host.watcher(":0").say("press others=0")
    host.pump()
    host.watcher(":0").say("other")
    host.pump()
    host.advance(1.0)

    assert host.alerts == []
    assert not any("capture failed" in line for line in host.logs)
    assert host.overlays == []


def test_a_capture_failure_reports_at_once_with_no_solo_window(host, tmp_path):
    config = Config(tmp_path / "config.json")
    config.set("live.solo_window_ms", 0)
    live = LiveSession(host, config)
    live.arm()
    host.pump()
    host.capture_error = "no frame"
    press(host)

    assert host.alerts == [CAPTURE]


def test_switching_off_mid_peek_closes_the_overlay(host, session):
    overlay = peek_open(host)
    session.disarm()

    assert overlay.closed
    assert not session.armed


def test_presses_on_a_gamescope_display_peek_too(host, session):
    host.displays = (DESKTOP, GAMESCOPE)
    host.advance(2.0)

    overlay = peek_open(host, ":2")
    assert overlay.image.name == "frame1"


def test_zero_solo_window_captures_and_opens_on_the_press(host, tmp_path):
    config = Config(tmp_path / "config.json")
    config.set("live.solo_window_ms", 0)
    live = LiveSession(host, config)
    live.arm()
    host.pump()

    press(host)
    assert len(host.overlays) == 1
    assert host.frames_requested == [None]


# --- recognition ---------------------------------------------------------------------


def test_switching_on_warms_the_models_up(host, session):
    assert host.warmed == 1


def test_recognition_starts_with_the_frame_before_the_overlay_opens(host, session):
    press(host)

    assert len(host.recognitions) == 1
    assert host.recognitions[0].image.name == "frame1"
    assert host.overlays == []

    host.advance(0.15)
    assert host.overlays[-1].recognition is host.recognitions[0]
    assert not host.recognitions[0].cancelled


def test_a_cancelled_peek_cancels_its_recognition(host, session):
    host.watcher(":0").say("press others=0")
    host.pump()
    host.watcher(":0").say("other")
    host.pump()

    assert [r.cancelled for r in host.recognitions] == [True]


@pytest.mark.parametrize("ending", ["release", "escape", "watchdog", "switch off"])
def test_every_way_a_peek_ends_cancels_its_recognition(host, session, ending):
    overlay = peek_open(host)
    overlay.events.on_active(True)
    if ending == "release":
        overlay.events.on_released()
    elif ending == "escape":
        overlay.close()
    elif ending == "watchdog":
        host.advance(LiveSession.WATCHDOG_SECONDS)
    else:
        session.disarm()
    host.pump()

    assert overlay.closed
    assert overlay.recognition.cancelled


def test_a_blocked_overlay_cancels_its_recognition(host, session):
    host.busy = True
    press(host)
    host.advance(0.2)

    assert [r.cancelled for r in host.recognitions] == [True]


# --- the watcher child process --------------------------------------------------------


def test_watcher_process_delivers_lines_then_the_exit_code():
    delivered = []
    script = "print('ready'); print('press others=0', flush=True); raise SystemExit(3)"
    process = WatcherProcess(
        GAMESCOPE,
        "Shift_L",
        True,
        lambda line: delivered.append(line.strip()),
        lambda code: delivered.append(code),
        lambda callback: callback(),
        command=[sys.executable, "-c", script],
    )
    process.process.wait(timeout=10)
    for _ in range(100):
        if delivered and delivered[-1] == 3:
            break
        time.sleep(0.02)
    process.close()

    assert delivered == ["ready", "press others=0", 3]


def test_watcher_process_passes_the_display_cookie(tmp_path):
    delivered = []
    script = "import os; print(os.environ.get('XAUTHORITY', '-'), flush=True)"
    display = XDisplay(":2", str(tmp_path / "cookie"), "gamescope")
    process = WatcherProcess(
        display, "Shift_L", False, delivered.append, lambda code: None, lambda callback: callback(),
        command=[sys.executable, "-c", script],
    )
    process.process.wait(timeout=10)
    for _ in range(100):
        if delivered:
            break
        time.sleep(0.02)
    process.close()

    assert delivered == [f"{tmp_path / 'cookie'}\n"]
