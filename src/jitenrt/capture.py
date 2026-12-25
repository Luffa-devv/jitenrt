from __future__ import annotations

import ctypes
import ctypes.util
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable

from PIL import Image

from .config import Config
from .portal import PortalError, ScreenCastInfo, ScreenCastPortal


class CaptureUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class CaptureTarget:
    """The physical monitor represented by a captured image, when known."""

    name: str
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class X11Monitor:
    name: str
    x: int
    y: int
    width: int
    height: int
    primary: bool = False

    @property
    def box(self) -> tuple[int, int, int, int]:
        return self.x, self.y, self.x + self.width, self.y + self.height

    def contains(self, x: int, y: int) -> bool:
        return self.x <= x < self.x + self.width and self.y <= y < self.y + self.height


def display_session(environment: dict[str, str] | None = None) -> str:
    env = os.environ if environment is None else environment
    reported = env.get("XDG_SESSION_TYPE", "").casefold()
    if reported in ("wayland", "x11"):
        return reported
    if env.get("WAYLAND_DISPLAY"):
        return "wayland"
    if env.get("DISPLAY"):
        return "x11"
    return "unknown"


def capture_backend_name(config: Config, environment: dict[str, str] | None = None) -> str:
    requested = str(config.get("capture.backend", "auto")).casefold()
    if requested in ("portal", "pipewire"):
        return "portal"
    if requested == "x11":
        return "x11"
    if requested != "auto":
        raise CaptureUnavailable(f"Unknown capture backend: {requested}")
    session = display_session(environment)
    if session == "wayland":
        return "portal"
    if session == "x11":
        return "x11"
    raise CaptureUnavailable(
        "No Wayland or X11 display session was detected. "
        "Set XDG_SESSION_TYPE, WAYLAND_DISPLAY, or DISPLAY correctly."
    )


def parse_xrandr_monitors(output: str) -> tuple[X11Monitor, ...]:
    """Parse `xrandr --listmonitors` without depending on localized labels."""

    monitors: list[X11Monitor] = []
    pattern = re.compile(
        r"^\s*\d+:\s+([^\s]+)\s+"
        r"(\d+)(?:/\d+)?x(\d+)(?:/\d+)?\+(-?\d+)\+(-?\d+)\s+(.+?)\s*$"
    )
    for line in output.splitlines():
        match = pattern.match(line)
        if not match:
            continue
        flags, width, height, x, y, name = match.groups()
        monitors.append(
            X11Monitor(
                name=name.split()[0],
                x=int(x),
                y=int(y),
                width=int(width),
                height=int(height),
                primary="*" in flags,
            )
        )
    return tuple(monitors)


def _x11_pointer_position() -> tuple[int, int] | None:
    """Ask Xlib for the pointer's root coordinates using GTK's existing libX11."""

    library_name = ctypes.util.find_library("X11")
    if not library_name:
        return None
    display = None
    try:
        xlib = ctypes.CDLL(library_name)
        xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        xlib.XOpenDisplay.restype = ctypes.c_void_p
        xlib.XDefaultScreen.argtypes = [ctypes.c_void_p]
        xlib.XDefaultScreen.restype = ctypes.c_int
        xlib.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        xlib.XRootWindow.restype = ctypes.c_ulong
        xlib.XQueryPointer.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        xlib.XQueryPointer.restype = ctypes.c_int
        xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = xlib.XOpenDisplay(None)
        if not display:
            return None
        root = xlib.XRootWindow(display, xlib.XDefaultScreen(display))
        root_return = ctypes.c_ulong()
        child_return = ctypes.c_ulong()
        root_x = ctypes.c_int()
        root_y = ctypes.c_int()
        window_x = ctypes.c_int()
        window_y = ctypes.c_int()
        mask = ctypes.c_uint()
        if not xlib.XQueryPointer(
            display,
            root,
            ctypes.byref(root_return),
            ctypes.byref(child_return),
            ctypes.byref(root_x),
            ctypes.byref(root_y),
            ctypes.byref(window_x),
            ctypes.byref(window_y),
            ctypes.byref(mask),
        ):
            return None
        return root_x.value, root_y.value
    except (AttributeError, OSError):
        return None
    finally:
        if display:
            try:
                xlib.XCloseDisplay(display)
            except Exception:
                pass


class X11Stream:
    """On-demand XCB screenshots of the monitor containing the pointer."""

    def __init__(self):
        from PIL import features

        if not os.environ.get("DISPLAY"):
            raise CaptureUnavailable("DISPLAY is not set for the X11 capture backend")
        try:
            has_xcb = features.check_feature("xcb")
        except (ValueError, AttributeError):
            has_xcb = False
        if not has_xcb:
            raise CaptureUnavailable("This Pillow build does not contain XCB screen capture support")
        self._sequence = 0
        self.monitor: X11Monitor | None = None

    @property
    def sequence(self) -> int:
        return self._sequence

    def _monitors(self) -> tuple[X11Monitor, ...]:
        xrandr = shutil.which("xrandr")
        if not xrandr:
            return ()
        try:
            completed = subprocess.run(
                (xrandr, "--listmonitors"),
                check=False,
                capture_output=True,
                text=True,
                timeout=2.0,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ()
        return parse_xrandr_monitors(completed.stdout) if completed.returncode == 0 else ()

    def _select_monitor(self) -> X11Monitor | None:
        monitors = self._monitors()
        if not monitors:
            return None
        pointer = _x11_pointer_position()
        if pointer is not None:
            pointed = next((monitor for monitor in monitors if monitor.contains(*pointer)), None)
            if pointed is not None:
                return pointed
        return next((monitor for monitor in monitors if monitor.primary), monitors[0])

    def start(self) -> None:
        return None

    def frame(self, timeout: float = 10.0, after_sequence: int | None = None) -> Image.Image:
        del timeout, after_sequence
        from PIL import ImageGrab

        self.monitor = self._select_monitor()
        try:
            grabbed = ImageGrab.grab(
                bbox=self.monitor.box if self.monitor is not None else None,
                xdisplay=os.environ.get("DISPLAY", ""),
            )
            try:
                image = grabbed.convert("RGB")
            finally:
                grabbed.close()
        except Exception as exc:
            raise CaptureUnavailable(f"X11/XCB screen capture failed: {exc}") from exc
        self._sequence += 1
        return image

    def close(self) -> None:
        self.monitor = None


# GStreamer screen-cast format → Pillow raw mode that unpacks it to RGB.
_RGB_RAW_MODES = {
    "BGRx": "BGRX",
    "BGRA": "BGRX",
    "RGBx": "RGBX",
    "RGBA": "RGBX",
    "xRGB": "XRGB",
    "ARGB": "XRGB",
    "xBGR": "XBGR",
    "ABGR": "XBGR",
    "RGB": "RGB",
    "BGR": "BGR",
}


def rgb_image(data, width: int, height: int, stride: int, video_format: str) -> Image.Image:
    """Decode one mapped video frame to an RGB image, copying exactly once.
    (`frombuffer` would keep pointing into the GStreamer buffer.)"""

    raw_mode = _RGB_RAW_MODES.get(video_format)
    if raw_mode is None:
        raise CaptureUnavailable(f"Unsupported screen-cast pixel format: {video_format}")
    return Image.frombytes("RGB", (width, height), data, "raw", raw_mode, stride, 1)


def appsink_pipeline(source: str) -> str:
    """`source` followed by the on-demand sink PipeWireStream reads from."""

    formats = ",".join(_RGB_RAW_MODES)
    return (
        f"{source} ! queue max-size-buffers=1 leaky=downstream ! videoconvert ! "
        f"video/x-raw,format=(string){{{formats}}} ! appsink name=sink emit-signals=true "
        "max-buffers=1 drop=true sync=false"
    )


def pipewire_buffer_options(desktop: str | None = None) -> str:
    """pipewiresrc settings for how many frame buffers the desktop shares."""

    if desktop is None:
        desktop = os.environ.get("XDG_CURRENT_DESKTOP", "")
    if "GNOME" in desktop.upper().split(":"):
        return ""
    # KWin shares at most 4: the plugin's own minimum of 8 is refused, and holding
    # any back makes KWin skip updates. See docs/internals.md, "Screen capture".
    return "min-buffers=1 always-copy=true "


class PipeWireStream:
    """A screen cast that decodes a frame only when frame() asks for one;
    the streaming thread just counts arrivals."""

    def __init__(self, info: ScreenCastInfo):
        self.info = info
        self._build(
            f"pipewiresrc fd={info.pipewire_fd} path={info.node_id} "
            f"{pipewire_buffer_options()}do-timestamp=true"
        )

    def _build(self, source: str) -> None:
        """Separate from __init__ so tests can feed the same sink a videotestsrc."""

        import gi

        gi.require_version("Gst", "1.0")
        gi.require_version("GstApp", "1.0")
        gi.require_version("GstVideo", "1.0")
        from gi.repository import Gst, GstVideo

        self.Gst = Gst
        self.GstVideo = GstVideo
        self._frame: Image.Image | None = None
        self._sequence = 0
        self._condition = threading.Condition()
        # Two callers must not race for the one sample appsink holds.
        self._pull_lock = threading.Lock()
        Gst.init(None)
        self.pipeline = Gst.parse_launch(appsink_pipeline(source))
        self.sink = self.pipeline.get_by_name("sink")
        self.sink.connect("new-sample", self._new_sample)

    def _new_sample(self, _sink):
        # Count only; the newest sample waits in appsink until frame() pulls it.
        with self._condition:
            self._sequence += 1
            self._condition.notify_all()
        return self.Gst.FlowReturn.OK

    def _decode(self, sample) -> Image.Image:
        Gst = self.Gst
        video_info = self.GstVideo.VideoInfo.new_from_caps(sample.get_caps())
        buffer = sample.get_buffer()
        success, mapping = buffer.map(Gst.MapFlags.READ)
        if not success:
            raise CaptureUnavailable("Could not read the PipeWire frame")
        try:
            return rgb_image(
                mapping.data,
                int(video_info.width),
                int(video_info.height),
                int(video_info.stride[0]),
                video_info.finfo.name,
            )
        finally:
            buffer.unmap(mapping)

    def start(self) -> None:
        result = self.pipeline.set_state(self.Gst.State.PLAYING)
        if result == self.Gst.StateChangeReturn.FAILURE:
            raise CaptureUnavailable("GStreamer could not start the PipeWire stream")

    @property
    def sequence(self) -> int:
        with self._condition:
            return self._sequence

    def frame(self, timeout: float = 10.0, after_sequence: int | None = None) -> Image.Image:
        deadline = time.monotonic() + timeout
        with self._condition:
            while self._sequence == 0 or (
                after_sequence is not None and self._sequence <= after_sequence
            ):
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CaptureUnavailable("No frame arrived from PipeWire")
                self._condition.wait(remaining)
        with self._pull_lock:
            sample = self.sink.emit("try-pull-sample", 0)
            if sample is not None:
                self._frame = self._decode(sample)
            # No sample waiting: an earlier call pulled the newest, which is cached.
            if self._frame is None:
                raise CaptureUnavailable("No frame arrived from PipeWire")
            return self._frame.copy()

    def close(self) -> None:
        self.pipeline.set_state(self.Gst.State.NULL)


class CaptureManager:
    def __init__(self, config: Config, status_callback: Callable[[str], None] | None = None):
        self.config = config
        self.status_callback = status_callback or (lambda _status: None)
        self.portal: ScreenCastPortal | None = None
        self.info: ScreenCastInfo | None = None
        self.stream: PipeWireStream | X11Stream | None = None
        self.backend_name: str | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self.stream is not None

    @property
    def sequence(self) -> int | None:
        return self.stream.sequence if self.stream is not None else None

    @property
    def target(self) -> CaptureTarget | None:
        if not isinstance(self.stream, X11Stream) or self.stream.monitor is None:
            return None
        monitor = self.stream.monitor
        return CaptureTarget(
            monitor.name,
            monitor.x,
            monitor.y,
            monitor.width,
            monitor.height,
        )

    def connect(self, force_prompt: bool = False) -> None:
        with self._lock:
            if self.stream is not None:
                return
            self.backend_name = capture_backend_name(self.config)
            if self.backend_name == "x11":
                self.status_callback("Connecting to the X11 display…")
                self.stream = X11Stream()
                self.stream.start()
                self.status_callback("X11 display connected")
                return
            self.status_callback("Requesting monitor access…")
            self.portal = ScreenCastPortal()
            token = "" if force_prompt else str(self.config.get("capture.restore_token", ""))
            cursor = str(self.config.get("capture.cursor", "hidden"))
            try:
                self.info = self.portal.start(token, cursor=cursor)
            except PortalError:
                if token and not force_prompt:
                    self.info = self.portal.start("", cursor=cursor)
                else:
                    raise
            if self.info.restore_token:
                self.config.set("capture.restore_token", self.info.restore_token)
            self.stream = PipeWireStream(self.info)
            self.stream.start()
            self.stream.frame(timeout=15.0)
            self.backend_name = "portal"
            self.status_callback("Monitor connected")

    def capture(
        self,
        after_sequence: int | None = None,
        timeout: float = 2.0,
    ) -> Image.Image:
        if self.stream is None:
            self.connect()
            # connect() waited for a first frame; an unchanged screen may send no other.
            after_sequence = None
        assert self.stream is not None
        # No status here: a logged line would timestamp every trigger press.
        try:
            return self.stream.frame(timeout=timeout, after_sequence=after_sequence)
        except Exception as exc:
            if isinstance(exc, CaptureUnavailable):
                raise
            raise CaptureUnavailable(
                "The capture backend did not provide a usable frame."
            ) from exc

    def disconnect(self) -> None:
        with self._lock:
            # Already disconnected (live mode off, then shutdown): say nothing.
            if self.stream is None and self.portal is None:
                return
            if self.stream:
                self.stream.close()
                self.stream = None
            if self.portal and self.info:
                try:
                    self.portal.close(self.info.session_handle)
                except Exception:
                    pass
            self.info = None
            self.portal = None
            self.backend_name = None
            self.status_callback("Monitor disconnected")
