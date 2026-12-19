"""When a held trigger key opens and closes a peek: pure logic with the clock
passed in. The rules are described in docs/internals.md, "Live mode"."""

from __future__ import annotations

from enum import Enum
from typing import Callable


# Keys that type nothing on their own, offered as the trigger by X keysym name.
TRIGGER_KEYS = {
    "Shift_L": "Left Shift",
    "Shift_R": "Right Shift",
    "Control_L": "Left Ctrl",
    "Control_R": "Right Ctrl",
    "Alt_L": "Left Alt",
    "Alt_R": "Right Alt",
}
DEFAULT_TRIGGER_KEY = "Shift_L"


def key_label(key: str) -> str:
    return TRIGGER_KEYS.get(key, key)


def trigger_key_problem(key: str, text_of: Callable[[str], str | None]) -> str | None:
    """Why `key` cannot be the trigger, or None if it can. `text_of` returns what
    the keysym types: None for an unknown name, "" for nothing."""

    if key in TRIGGER_KEYS:
        return None
    if key in ("Super_L", "Super_R"):
        return f"{key} pressed alone is taken by many desktops (an overview or launcher)"
    typed = text_of(key)
    if typed is None:
        return f"{key!r} is not an X keysym name, such as Shift_L or Control_R"
    if typed:
        # The watcher would then report part of the user's typing.
        return f"{key} types text, so it would trigger while you type"
    return None


class Action(Enum):
    NONE = "none"
    # Take the frame now; the peek may still be cancelled.
    CAPTURE = "capture"
    # The solo window passed: show the overlay for the captured frame.
    OPEN = "open"
    # Drop the captured frame; nothing was shown.
    CANCEL = "cancel"
    # Close the overlay.
    CLOSE = "close"


class PeekTrigger:
    IDLE = "idle"
    PENDING = "pending"
    OPEN = "open"

    def __init__(self, solo_window: float = 0.15, release_grace: float = 0.12):
        self.solo_window = max(0.0, float(solo_window))
        self.release_grace = max(0.0, float(release_grace))
        self.state = self.IDLE
        self.reason = ""
        self._pressed_at = 0.0
        self._overlay_active = False
        self._release_deadline: float | None = None

    def key_pressed(self, now: float, others_held: bool = False) -> Action:
        if self.state != self.IDLE:
            # Another display's watcher, or gamescope re-pressing a held key.
            return self._result(Action.NONE, "press while a peek is in progress")
        if others_held:
            return self._result(Action.NONE, "pressed with another key or button held")
        self.state = self.PENDING
        self._pressed_at = now
        self._overlay_active = False
        self._release_deadline = None
        if self.solo_window == 0:
            self.state = self.OPEN
            return self._result(Action.OPEN, "pressed alone, no solo window")
        return self._result(Action.CAPTURE, "pressed alone")

    def other_input(self, now: float) -> Action:
        del now
        if self.state == self.PENDING:
            return self._cancel("another key or button inside the solo window")
        return self._result(Action.NONE, "")

    def watcher_released(self, now: float) -> Action:
        if self.state == self.PENDING:
            return self._cancel("released inside the solo window")
        if self.state != self.OPEN:
            return self._result(Action.NONE, "")
        if self._overlay_active:
            return self._result(Action.NONE, "watcher release ignored: overlay has focus")
        if self._release_deadline is None:
            self._release_deadline = now + self.release_grace
        return self._result(Action.NONE, "watcher release held for the grace period")

    def overlay_active(self, active: bool, now: float) -> Action:
        del now
        self._overlay_active = bool(active)
        if self._overlay_active and self._release_deadline is not None:
            # The release arrived before focus did: it was the synthetic one.
            self._release_deadline = None
            return self._result(Action.NONE, "watcher release discarded: overlay took focus")
        return self._result(Action.NONE, "")

    def overlay_released(self, now: float) -> Action:
        del now
        if self.state != self.OPEN:
            return self._result(Action.NONE, "")
        return self._close("released over the overlay")

    def overlay_closed(self, now: float) -> Action:
        """The overlay went away on its own (Esc, click, watchdog, failure)."""

        del now
        self._reset()
        return self._result(Action.NONE, "overlay closed")

    def tick(self, now: float) -> Action:
        # Same expression as next_deadline(), so a timer fired at it sees it reached.
        if self.state == self.PENDING and now >= self._pressed_at + self.solo_window:
            self.state = self.OPEN
            return self._result(Action.OPEN, "held alone through the solo window")
        if (
            self.state == self.OPEN
            and self._release_deadline is not None
            and now >= self._release_deadline
            and not self._overlay_active
        ):
            return self._close("watcher release, overlay never took focus")
        return self._result(Action.NONE, "")

    def next_deadline(self) -> float | None:
        """When `tick` next has something to decide, or None."""

        if self.state == self.PENDING:
            return self._pressed_at + self.solo_window
        if self.state == self.OPEN:
            return self._release_deadline
        return None

    def _cancel(self, reason: str) -> Action:
        self._reset()
        return self._result(Action.CANCEL, reason)

    def _close(self, reason: str) -> Action:
        self._reset()
        return self._result(Action.CLOSE, reason)

    def _reset(self) -> None:
        self.state = self.IDLE
        self._overlay_active = False
        self._release_deadline = None

    def _result(self, action: Action, reason: str) -> Action:
        self.reason = reason
        return action


__all__ = ["Action", "PeekTrigger"]
