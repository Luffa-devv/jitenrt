from __future__ import annotations

import gc
import sys
import threading
import time

from . import APP_ID, APP_NAME
from .capture import CaptureManager
from .cli import SERVICE_ARGUMENT
from .config import Config, resource_root
from .debugging import DebugLog
from .dictionaries import DictionaryDatabase
from .displays import desktop_display, watched_displays
from .language import JAPANESE, selected_language
from .live import (
    LiveSession,
    OverlayEvents,
    WatcherProcess,
    live_region,
    region_delay,
    region_setting,
)
from .ocr import OcrEngine, tile_settings, tiles_touching
from .overlay import ScanOverlay
from .trigger import DEFAULT_TRIGGER_KEY, key_label


def _gtk():
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import Gdk, Gio, GLib, Gtk

    return Gdk, Gio, GLib, Gtk


def create_application_class():
    """Create the GTK-backed service, which has no window of its own."""

    Gdk, Gio, GLib, Gtk = _gtk()

    class GLibLiveHost:
        """The live session's view of the service: GLib timers, the shared
        capture manager, keywatch child processes and the peek overlay."""

        def __init__(self, application):
            self.application = application

        def now(self) -> float:
            return time.monotonic()

        def call_later(self, seconds, callback):
            pending = {"source": 0}

            def fire() -> bool:
                pending["source"] = 0
                callback()
                return False

            pending["source"] = GLib.timeout_add(max(0, int(seconds * 1000)), fire)

            def cancel() -> None:
                if pending["source"]:
                    GLib.source_remove(pending["source"])
                    pending["source"] = 0

            return cancel

        def call_soon(self, callback) -> None:
            def run() -> bool:
                callback()
                return False

            GLib.idle_add(run)

        def run_in_thread(self, name, work) -> None:
            threading.Thread(target=work, name=name, daemon=True).start()

        def sleep(self, seconds) -> None:
            time.sleep(seconds)

        def scan_displays(self, include_gamescope):
            if include_gamescope:
                return watched_displays()
            desktop = desktop_display()
            return (desktop,) if desktop is not None else ()

        def start_watcher(self, display, key, buttons, on_line, on_exit):
            return WatcherProcess(display, key, buttons, on_line, on_exit, self.call_soon)

        def connect_capture(self) -> None:
            self.application.capture.connect()

        def disconnect_capture(self) -> None:
            self.application.capture.disconnect()

        def capture_sequence(self):
            return self.application.capture.sequence

        def capture_frame(self, after_sequence):
            return self.application.capture.capture(after_sequence=after_sequence)

        def warm_up(self) -> None:
            self.application.ocr.warm_up()

        def begin_recognition(self, image):
            return PeekRecognition(self.application, image)

        def open_overlay(self, image, key, events: OverlayEvents, recognition):
            return self.application.open_peek_overlay(image, key, events, recognition)

        def alert(self, title, detail) -> None:
            self.application.alert(title, detail)

        def log(self, message) -> None:
            self.application._log(message)

        def trace(self, message) -> None:
            self.application._trace(message)

    class PeekRecognition:
        """One peek's OCR, on its own thread from the key press. Nothing is logged
        unless its overlay opens: a cancelled press was the user typing."""

        def __init__(self, application, image):
            self.application = application
            self.image = image.convert("RGB")
            self.cancelled = False
            # In captured-image coordinates; the OCR thread reads its line first.
            self.pointer: tuple[float, float] | None = None
            self.overlay: ScanOverlay | None = None
            self._latest = None
            self._final = False
            self._error: str | None = None
            self._first_ms: float | None = None
            self._final_ms: float | None = None
            self._first_logged = False
            self._final_logged = False
            self._started = time.perf_counter()
            self.region = live_region(application.config, self.image.size)
            threading.Thread(target=self._run, name="peek-recognition", daemon=True).start()

        def _run(self) -> None:
            try:
                regions = self.application.ocr.recognize_progressively(
                    self.image,
                    priority=lambda: self.pointer,
                    on_progress=lambda partial: GLib.idle_add(self._deliver, partial, False),
                    cancelled=lambda: self.cancelled,
                    region=self.region,
                )
            except Exception as exc:
                GLib.idle_add(self._failed, str(exc))
                return
            finally:
                self.image.close()
            if regions is None:
                return
            GLib.idle_add(self._deliver, regions, True)

        def _elapsed(self) -> float:
            return (time.perf_counter() - self._started) * 1000

        def _deliver(self, regions, final: bool) -> bool:
            if self.cancelled:
                return False
            if regions and self._first_ms is None:
                self._first_ms = self._elapsed()
            if final:
                self._final_ms = self._elapsed()
            self._latest, self._final = regions, final
            if self.overlay is not None:
                self._trace_times()
                self.overlay.update_regions(regions, final=final)
            return False

        def _trace_times(self) -> None:
            # Only called once the overlay has opened.
            if self._first_ms is not None and not self._first_logged:
                self._first_logged = True
                self.application._trace(f"first line ready in {self._first_ms:.0f} ms")
            if self._final_ms is not None and not self._final_logged:
                self._final_logged = True
                scope = "peek, region" if self.region else "peek"
                self.application._trace(
                    f"recognised {len(self._latest)} regions in {self._final_ms:.0f} ms ({scope})"
                )

        def _failed(self, message: str) -> bool:
            # Held until an overlay shows it; the press may yet be cancelled.
            self._error = message
            if not self.cancelled and self.overlay is not None:
                self._show_error()
            return False

        def _show_error(self) -> None:
            self.application._log(f"OCR failed: {self._error}")
            self.overlay.show_error("OCR failed: " + self._error)

        def attach(self, overlay: ScanOverlay) -> None:
            """Called when the overlay is ready for regions; catches it up."""

            self.overlay = overlay
            if self._error is not None:
                self._show_error()
            elif self._latest is not None:
                self._trace_times()
                overlay.update_regions(self._latest, final=self._final)

        def point_at(self, x: float, y: float) -> None:
            self.pointer = (x, y)

        def cancel(self) -> None:
            self.cancelled = True

    class JitenRtApplication(Gtk.Application):
        def __init__(self, launcher: bool = False):
            flags = Gio.ApplicationFlags.HANDLES_COMMAND_LINE
            if launcher:
                # Fail without a running service rather than become one.
                flags |= Gio.ApplicationFlags.IS_LAUNCHER
            super().__init__(application_id=APP_ID, flags=flags)
            self.config = Config()
            self.dictionaries = DictionaryDatabase(language=selected_language(self.config))
            self.ocr = OcrEngine(self.config)
            self.capture = CaptureManager(self.config, self._capture_status_changed)
            self.overlay: ScanOverlay | None = None
            self._held = False
            self.live = LiveSession(GLibLiveHost(self), self.config)
            # The live-region countdown (GLib source id or 0) and its waiting command line.
            self._region_timer = 0
            self._region_line = None

        def do_startup(self) -> None:
            Gtk.Application.do_startup(self)
            self._load_css()

        def do_activate(self) -> None:
            # No window: everything is managed from the CLI.
            self._hold_background()
            self.preload_ocr()

        def do_command_line(self, command_line) -> int:
            arguments = list(command_line.get_arguments())[1:]
            command = arguments[0] if arguments else ""
            status = 0
            if command == SERVICE_ARGUMENT:
                self._hold_background()
                self.preload_ocr()
            elif command == "start":
                self._hold_background()
                self.preload_ocr()
                self.config.load()
                self._start_live(command_line)
            elif command == "live-region":
                self._hold_background()
                self.config.load()
                if "--clear" in arguments[1:]:
                    self.config.set("live.region", None)
                    self._log("live region cleared")
                    self._answer(command_line, "Live region cleared; peeks read the whole frame again.")
                else:
                    self.schedule_live_region(region_delay(arguments[1:]), command_line)
            elif command == "stop":
                self.quit_cleanly()
            else:
                self._answer(command_line, f"Unknown command: {command}")
                status = 2
            command_line.set_exit_status(status)
            return status

        def _hold_background(self) -> None:
            if not self._held:
                self.hold()
                self._held = True

        def _start_live(self, command_line) -> None:
            """Switch live mode on; the asking `start` waits until it reports,
            after the screen connects."""

            if self.live.armed:
                self._answer(
                    command_line,
                    f"{APP_NAME} is already running. "
                    f"Hold {key_label(self.live.key)} over a game to read it.",
                )
                return
            held = [command_line]

            def ready(problems: list[str]) -> None:
                line = held.pop()
                label = key_label(self.live.key)
                if not self.live.armed:
                    details = "".join(f"\n  {problem}" for problem in problems)
                    self._answer(line, f"{APP_NAME} could not start:{details}", 1)
                    GLib.idle_add(self._quit_idle)
                elif problems:
                    details = "".join(f"\n  {problem}" for problem in problems)
                    self._answer(
                        line,
                        f"{APP_NAME} is running, but:{details}\n"
                        f"Hold {label} over a game to read it.",
                        1,
                    )
                else:
                    self._answer(line, f"{APP_NAME} is running. Hold {label} over a game to read it.")

            key = str(self.config.get("live.trigger_key", DEFAULT_TRIGGER_KEY))
            self._answer(
                command_line,
                f"Starting {APP_NAME} with {key_label(key)} as the trigger key…",
            )
            self.live.arm(on_ready=ready)

        def _answer(self, command_line, text: str, status: int | None = None) -> None:
            command_line.print_literal(text + "\n")
            if status is not None:
                command_line.set_exit_status(status)

        def _quit_idle(self) -> bool:
            self.quit_cleanly()
            return False

        def _load_css(self) -> None:
            css_path = resource_root() / "style.css"
            if not css_path.exists():
                return
            provider = Gtk.CssProvider()
            provider.load_from_path(str(css_path))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )

        def _capture_status_changed(self, status: str) -> None:
            self._log(status)

        def _log(self, message: str) -> None:
            print(f"{APP_NAME}: {message}", file=sys.stderr, flush=True)

        def _trace(self, message: str) -> None:
            if DebugLog.from_config(self.config).enabled():
                self._log(message)

        def alert(self, title: str, detail: str) -> None:
            """A critical desktop notification, which takes no focus from the game.
            Sent over D-Bus: GNotification would need an installed .desktop file."""

            self._log(f"{title}: {detail}")
            try:
                bus = self.get_dbus_connection() or Gio.bus_get_sync(Gio.BusType.SESSION, None)
                bus.call(
                    "org.freedesktop.Notifications",
                    "/org/freedesktop/Notifications",
                    "org.freedesktop.Notifications",
                    "Notify",
                    GLib.Variant(
                        "(susssasa{sv}i)",
                        (APP_NAME, 0, "dialog-warning", title, detail, [],
                         {"urgency": GLib.Variant("y", 2)}, -1),
                    ),
                    None,
                    Gio.DBusCallFlags.NONE,
                    -1,
                    None,
                    None,
                )
            except Exception as exc:
                self._log(f"could not show the alert: {exc}")

        def preload_ocr(self) -> None:
            if self.ocr.backend is not None:
                return

            def worker():
                try:
                    self.ocr.load()
                except Exception as exc:
                    self._log(f"OCR preload failed: {exc}")

            threading.Thread(target=worker, name="ocr-preload", daemon=True).start()

        def schedule_live_region(self, delay: float, command_line=None) -> None:
            """Capture for the region picker after `delay` seconds, time to switch
            from the terminal to the game."""

            if self._region_timer:
                GLib.source_remove(self._region_timer)
                self._region_timer = 0
            self._finish_region("A newer live-region request replaced this one.", 1)
            self._region_line = command_line
            if delay <= 0:
                GLib.idle_add(self.request_live_region)
                return
            self._log(f"live region: capturing in {delay:g} s")
            if command_line is not None:
                command_line.print_literal(
                    f"Switch to the game: the screen is captured in {delay:g} s.\n"
                    "Then drag around the text peeks should read, such as the "
                    "dialogue box. Esc cancels.\n"
                )

            def fire() -> bool:
                self._region_timer = 0
                self.request_live_region()
                return False

            self._region_timer = GLib.timeout_add(int(delay * 1000), fire)

        def _finish_region(self, text: str, status: int = 0) -> None:
            line, self._region_line = self._region_line, None
            if line is not None:
                self._answer(line, text, status)

        def request_live_region(self) -> bool:
            """Capture the monitor and let the user drag live mode's region."""

            if self.overlay is not None:
                self._finish_region("Close the open peek first, then try again.", 1)
                return False

            def capture_worker():
                try:
                    image = self.capture.capture()
                except Exception as exc:
                    message = f"Could not capture the screen: {exc}"
                    GLib.idle_add(lambda: self._finish_region(message, 1))
                    return
                GLib.idle_add(self._show_region_picker, image, self.capture.target)

            threading.Thread(target=capture_worker, name="live-region-capture", daemon=True).start()
            return False

        def _show_region_picker(self, image, capture_target) -> bool:
            if self.overlay is not None:
                image.close()
                return False
            frame_size = image.size

            def chosen(overlay, selection) -> None:
                self.config.set("live.region", region_setting(selection.box, frame_size))
                tile_size, overlap = tile_settings(self.config)
                touched, total = tiles_touching(frame_size, selection.box, tile_size, overlap)
                self._log(
                    f"live region saved: {selection.box} on {frame_size[0]}x{frame_size[1]}, "
                    f"detection runs {touched} of {total} tiles"
                )
                self._finish_region(
                    f"Live region saved: peeks read only this box, "
                    f"so detection runs {touched} of {total} tiles."
                )
                overlay.close()

            def closed(overlay) -> None:
                self._overlay_closed(overlay)
                self._finish_region("No live region was drawn; nothing changed.", 1)

            self.overlay = self._create_overlay(
                image,
                "region",
                capture_target,
                closed,
                on_selection=chosen,
                instructions="Drag around the text live mode should read - the dialogue box   ·   Esc cancels",
            )
            self.overlay.show()
            return False

        def _create_overlay(
            self,
            image,
            mode: str,
            capture_target,
            on_close,
            on_selection,
            on_pointer=None,
            instructions=None,
            game_display="",
        ) -> ScanOverlay:
            anki = self._anki_settings()
            if anki is not None:
                anki["display"] = game_display
            return ScanOverlay(
                self,
                image,
                self.dictionaries,
                on_selection=on_selection,
                on_close=on_close,
                on_pointer=on_pointer,
                instructions=instructions,
                selection_mode=mode,
                capture_target=capture_target,
                hover_backdrop=str(
                    self.config.get("overlay.hover_backdrop", "binarized")
                ),
                popup_hide_delay_ms=int(
                    self.config.get("overlay.popup_hide_delay_ms", 220)
                ),
                alternative_readings=int(
                    self.config.get("overlay.alternative_readings", 5)
                ),
                debug=DebugLog.from_config(self.config),
                anki=anki,
            )

        def _anki_settings(self) -> dict | None:
            """The Anki settings, read afresh for every overlay."""

            try:
                config = Config(self.config.path)
            except Exception:
                return None
            # Cards are Japanese-only for now.
            if not bool(config.get("anki.enabled", False)) or selected_language(config) != JAPANESE:
                return None
            return {
                "deck": str(config.get("anki.deck", "")),
                "url": str(config.get("anki.url", "")),
                "source": str(config.get("anki.source", "")),
            }

        def open_peek_overlay(self, image, key: str, events: OverlayEvents, recognition):
            """Show a live-mode peek over `recognition`, already running; None if
            the live-region picker is open. GTK reports the real key release."""

            if self.overlay is not None:
                image.close()
                return None

            def closed(overlay) -> None:
                self._overlay_closed(overlay)
                events.on_closed()

            def released(_controller, keyval, _keycode, _state) -> None:
                if Gdk.keyval_name(keyval) == key:
                    events.on_released()

            overlay = self._create_overlay(
                image,
                "peek",
                self.capture.target,
                closed,
                on_selection=lambda overlay, _selection: recognition.attach(overlay),
                on_pointer=recognition.point_at,
                game_display=events.display,
            )
            overlay.window.connect(
                "notify::is-active",
                lambda window, _spec: events.on_active(bool(window.props.is_active)),
            )
            keys = Gtk.EventControllerKey()
            keys.connect("key-released", released)
            overlay.window.add_controller(keys)
            self.overlay = overlay
            overlay.show()
            return overlay

        def _overlay_closed(self, overlay: ScanOverlay) -> None:
            if self.overlay is overlay:
                self.overlay = None
            # Cached entries can hold large glossaries.
            self.dictionaries.clear_lookup_cache()
            GLib.idle_add(self._collect_released_scan)

        def _collect_released_scan(self) -> bool:
            # Idle, so GTK has destroyed the window and its controllers first.
            gc.collect()
            return False

        def quit_cleanly(self) -> None:
            # Also stops the key watchers.
            self.live.disarm()
            if self._region_timer:
                GLib.source_remove(self._region_timer)
                self._region_timer = 0
            self._finish_region(f"{APP_NAME} was stopped.", 1)
            if self.overlay:
                overlay = self.overlay
                self.overlay = None
                overlay.close()
            self.capture.disconnect()
            if self._held:
                self.release()
                self._held = False
            self.quit()

    return JitenRtApplication


JitenRtApplication = create_application_class()


def run_service(arguments: list[str] | None = None, launcher: bool = False) -> int:
    app = JitenRtApplication(launcher=launcher)
    return int(app.run(arguments or sys.argv))
