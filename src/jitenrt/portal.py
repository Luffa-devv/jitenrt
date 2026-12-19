from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass


PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"


class PortalError(RuntimeError):
    pass


def _gi():
    import gi

    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib

    return Gio, GLib


def _token(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def _request_path(connection, token: str) -> str:
    sender = connection.get_unique_name().lstrip(":").replace(".", "_")
    return f"/org/freedesktop/portal/desktop/request/{sender}/{token}"


class PortalClient:
    def __init__(self):
        Gio, _ = _gi()
        self.Gio = Gio
        self.connection = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def request(self, interface: str, method: str, parameters, token: str, timeout: float = 300.0):
        Gio, GLib = _gi()
        expected_path = _request_path(self.connection, token)
        context = GLib.MainContext.new()
        loop = GLib.MainLoop.new(context, False)
        result: dict[str, object] = {}

        def response_callback(_connection, _sender, _path, _interface, _signal, values, _data):
            response, payload = values.unpack()
            result["response"] = int(response)
            result["payload"] = payload
            loop.quit()

        context.push_thread_default()
        subscription = self.connection.signal_subscribe(
            PORTAL_BUS,
            "org.freedesktop.portal.Request",
            "Response",
            expected_path,
            None,
            Gio.DBusSignalFlags.NONE,
            response_callback,
            None,
        )
        try:
            returned = self.connection.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                interface,
                method,
                parameters,
                GLib.VariantType.new("(o)"),
                Gio.DBusCallFlags.NONE,
                int(timeout * 1000),
                None,
            )
            actual_path = returned.unpack()[0]
            if actual_path != expected_path:
                self.connection.signal_unsubscribe(subscription)
                subscription = self.connection.signal_subscribe(
                    PORTAL_BUS,
                    "org.freedesktop.portal.Request",
                    "Response",
                    actual_path,
                    None,
                    Gio.DBusSignalFlags.NONE,
                    response_callback,
                    None,
                )
            timer = threading.Timer(timeout, loop.quit)
            timer.start()
            loop.run()
            timer.cancel()
        finally:
            self.connection.signal_unsubscribe(subscription)
            context.pop_thread_default()
        if "response" not in result:
            raise PortalError(f"{method} timed out")
        if result["response"] != 0:
            raise PortalError(f"{method} was cancelled or denied (portal response {result['response']})")
        return result.get("payload", {})


# org.freedesktop.portal.ScreenCast cursor_mode bits.
CURSOR_HIDDEN = 1
CURSOR_EMBEDDED = 2
CURSOR_METADATA = 4


def choose_cursor_mode(requested: str, available: int | None) -> int:
    """The cursor_mode to ask for: `requested` if offered, else embedded.
    `available` is None when the portal does not say."""

    wanted = CURSOR_HIDDEN if requested == "hidden" else CURSOR_EMBEDDED
    if available is None:
        return CURSOR_EMBEDDED
    if available & wanted:
        return wanted
    if available & CURSOR_EMBEDDED:
        return CURSOR_EMBEDDED
    return CURSOR_HIDDEN if available & CURSOR_HIDDEN else CURSOR_EMBEDDED


@dataclass(frozen=True)
class ScreenCastInfo:
    session_handle: str
    node_id: int
    pipewire_fd: int
    restore_token: str
    width: int = 0
    height: int = 0


class ScreenCastPortal:
    INTERFACE = "org.freedesktop.portal.ScreenCast"

    def __init__(self):
        self.client = PortalClient()

    def available_cursor_modes(self) -> int | None:
        Gio, GLib = _gi()
        try:
            reply = self.client.connection.call_sync(
                PORTAL_BUS,
                PORTAL_PATH,
                "org.freedesktop.DBus.Properties",
                "Get",
                GLib.Variant("(ss)", (self.INTERFACE, "AvailableCursorModes")),
                GLib.VariantType.new("(v)"),
                Gio.DBusCallFlags.NONE,
                5000,
                None,
            )
        except Exception:
            return None
        value = reply.unpack()[0]
        return int(value) if isinstance(value, int) else None

    def start(self, restore_token: str = "", cursor: str = "hidden") -> ScreenCastInfo:
        Gio, GLib = _gi()
        create_token = _token("create")
        session_token = _token("session")
        create_options = {
            "handle_token": GLib.Variant("s", create_token),
            "session_handle_token": GLib.Variant("s", session_token),
        }
        created = self.client.request(
            self.INTERFACE,
            "CreateSession",
            GLib.Variant("(a{sv})", (create_options,)),
            create_token,
        )
        session_handle = str(created["session_handle"])

        select_token = _token("select")
        select_options = {
            "handle_token": GLib.Variant("s", select_token),
            "types": GLib.Variant("u", 1),  # monitor
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant(
                "u", choose_cursor_mode(cursor, self.available_cursor_modes())
            ),
            "persist_mode": GLib.Variant("u", 2),
        }
        if restore_token:
            select_options["restore_token"] = GLib.Variant("s", restore_token)
        self.client.request(
            self.INTERFACE,
            "SelectSources",
            GLib.Variant("(oa{sv})", (session_handle, select_options)),
            select_token,
        )

        start_token = _token("start")
        start_options = {"handle_token": GLib.Variant("s", start_token)}
        started = self.client.request(
            self.INTERFACE,
            "Start",
            GLib.Variant("(osa{sv})", (session_handle, "", start_options)),
            start_token,
        )
        streams = started.get("streams", [])
        if not streams:
            raise PortalError("The screen-cast portal returned no streams")
        node_id, properties = streams[0]
        size = properties.get("size", (0, 0)) if isinstance(properties, dict) else (0, 0)

        reply, fd_list = self.client.connection.call_with_unix_fd_list_sync(
            PORTAL_BUS,
            PORTAL_PATH,
            self.INTERFACE,
            "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (session_handle, {})),
            GLib.VariantType.new("(h)"),
            Gio.DBusCallFlags.NONE,
            -1,
            None,
            None,
        )
        fd_index = reply.unpack()[0]
        pipewire_fd = fd_list.get(fd_index)
        return ScreenCastInfo(
            session_handle=session_handle,
            node_id=int(node_id),
            pipewire_fd=int(pipewire_fd),
            restore_token=str(started.get("restore_token", "")),
            width=int(size[0]) if size else 0,
            height=int(size[1]) if size else 0,
        )

    def close(self, session_handle: str) -> None:
        Gio, GLib = _gi()
        self.client.connection.call_sync(
            PORTAL_BUS,
            session_handle,
            "org.freedesktop.portal.Session",
            "Close",
            None,
            None,
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
