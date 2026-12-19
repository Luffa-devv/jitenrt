"""Own org.freedesktop.Notifications on a private bus, call alert(), and print
the Notify arguments as JSON (run by test_alert.py)."""

from __future__ import annotations

import json
import sys

import gi

gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib  # noqa: E402

INTERFACE = """
<node>
  <interface name="org.freedesktop.Notifications">
    <method name="Notify">
      <arg type="s" direction="in"/><arg type="u" direction="in"/>
      <arg type="s" direction="in"/><arg type="s" direction="in"/>
      <arg type="s" direction="in"/><arg type="as" direction="in"/>
      <arg type="a{sv}" direction="in"/><arg type="i" direction="in"/>
      <arg type="u" direction="out"/>
    </method>
  </interface>
</node>
"""


def main() -> int:
    received: list[object] = []
    loop = GLib.MainLoop()
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)

    def called(_connection, _sender, _path, _interface, method, parameters, invocation):
        app_name, _replaces, icon, title, body, _actions, hints, _timeout = parameters.unpack()
        received.append(
            {"app": app_name, "icon": icon, "title": title, "body": body, "urgency": hints.get("urgency")}
        )
        invocation.return_value(GLib.Variant("(u)", (1,)))
        loop.quit()

    node = Gio.DBusNodeInfo.new_for_xml(INTERFACE)
    bus.register_object("/org/freedesktop/Notifications", node.interfaces[0], called, None, None)
    Gio.bus_own_name_on_connection(bus, "org.freedesktop.Notifications", 0, None, None)

    from jitenrt.application import JitenRtApplication

    GLib.idle_add(lambda: JitenRtApplication().alert("JitenRT could not capture the screen", "no frame"))
    GLib.timeout_add_seconds(10, loop.quit)
    loop.run()
    print(json.dumps(received))
    return 0


if __name__ == "__main__":
    sys.exit(main())
