from __future__ import annotations

import pytest

from jitenrt.trigger import TRIGGER_KEYS, Action, PeekTrigger, key_label, trigger_key_problem


def test_offered_trigger_keys_need_no_lookup():
    def lookup(_key):
        raise AssertionError("looked up")

    for key in TRIGGER_KEYS:
        assert trigger_key_problem(key, lookup) is None
    assert key_label("Shift_L") == "Left Shift"
    assert key_label("F13") == "F13"


def test_trigger_key_problems():
    texts = {"w": "w", "F13": ""}
    problem = lambda key: trigger_key_problem(key, texts.get)  # noqa: E731

    assert problem("F13") is None
    assert "types text" in problem("w")
    assert "not an X keysym" in problem("Nope")
    assert "desktops" in problem("Super_L")


def opened(trigger: PeekTrigger, at: float = 0.0) -> PeekTrigger:
    assert trigger.key_pressed(at) is Action.CAPTURE
    assert trigger.tick(at + trigger.solo_window) is Action.OPEN
    return trigger


def test_key_held_alone_through_the_window_opens():
    trigger = PeekTrigger(solo_window=0.15)

    assert trigger.key_pressed(10.0) is Action.CAPTURE
    assert trigger.next_deadline() == pytest.approx(10.15)
    assert trigger.tick(10.10) is Action.NONE
    assert trigger.tick(10.15) is Action.OPEN
    assert trigger.state == PeekTrigger.OPEN


def test_sprint_with_w_already_held_is_ignored():
    """Hold W to walk, then add Shift to sprint: never a peek."""

    trigger = PeekTrigger()

    assert trigger.key_pressed(1.0, others_held=True) is Action.NONE
    assert trigger.state == PeekTrigger.IDLE
    assert trigger.tick(5.0) is Action.NONE
    assert trigger.watcher_released(5.0) is Action.NONE


def test_another_key_inside_the_window_cancels():
    """Shift first, then W: the frame taken at the press is dropped."""

    trigger = PeekTrigger(solo_window=0.15)
    trigger.key_pressed(1.0)

    assert trigger.other_input(1.08) is Action.CANCEL
    assert trigger.state == PeekTrigger.IDLE
    assert trigger.tick(1.20) is Action.NONE


def test_a_tap_inside_the_window_cancels():
    trigger = PeekTrigger(solo_window=0.15)
    trigger.key_pressed(1.0)

    assert trigger.watcher_released(1.05) is Action.CANCEL
    assert trigger.tick(1.20) is Action.NONE


def test_other_input_after_the_overlay_opened_does_not_close_it():
    trigger = opened(PeekTrigger())

    assert trigger.other_input(1.0) is Action.NONE
    assert trigger.state == PeekTrigger.OPEN


def test_release_over_the_focused_overlay_closes():
    trigger = opened(PeekTrigger())
    trigger.overlay_active(True, 0.2)

    assert trigger.overlay_released(0.9) is Action.CLOSE
    assert trigger.state == PeekTrigger.IDLE


def test_watcher_release_is_ignored_once_the_overlay_has_focus():
    """Gamescope's synthetic release when the overlay takes focus."""

    trigger = opened(PeekTrigger())
    trigger.overlay_active(True, 0.165)

    assert trigger.watcher_released(0.165) is Action.NONE
    assert trigger.next_deadline() is None
    assert trigger.state == PeekTrigger.OPEN
    assert trigger.overlay_released(1.2) is Action.CLOSE


def test_synthetic_release_racing_ahead_of_focus_is_discarded():
    """The release can reach us before GTK reports the overlay active."""

    trigger = opened(PeekTrigger(release_grace=0.12))

    assert trigger.watcher_released(0.16) is Action.NONE
    assert trigger.next_deadline() == pytest.approx(0.28)
    trigger.overlay_active(True, 0.17)
    assert trigger.next_deadline() is None
    assert trigger.tick(0.30) is Action.NONE
    assert trigger.state == PeekTrigger.OPEN
    assert trigger.overlay_released(1.0) is Action.CLOSE


def test_watcher_release_closes_when_the_overlay_never_gets_focus():
    trigger = opened(PeekTrigger(release_grace=0.12))

    assert trigger.watcher_released(0.5) is Action.NONE
    assert trigger.tick(0.6) is Action.NONE
    assert trigger.tick(0.62) is Action.CLOSE
    assert trigger.state == PeekTrigger.IDLE


def test_presses_during_a_peek_are_ignored():
    """A second display, or gamescope re-pressing the held key on refocus."""

    trigger = opened(PeekTrigger())

    assert trigger.key_pressed(0.3) is Action.NONE
    trigger.key_pressed(0.05)
    assert trigger.state == PeekTrigger.OPEN


def test_overlay_closed_elsewhere_returns_to_idle():
    trigger = opened(PeekTrigger())
    trigger.overlay_active(True, 0.2)

    trigger.overlay_closed(0.4)

    assert trigger.state == PeekTrigger.IDLE
    assert trigger.overlay_released(0.5) is Action.NONE
    assert trigger.key_pressed(1.0) is Action.CAPTURE


def test_focus_state_does_not_leak_into_the_next_peek():
    trigger = opened(PeekTrigger(release_grace=0.12))
    trigger.overlay_active(True, 0.2)
    trigger.overlay_released(0.5)

    opened(trigger, at=1.0)
    trigger.watcher_released(1.3)
    assert trigger.tick(1.43) is Action.CLOSE


def test_zero_solo_window_opens_on_the_press():
    trigger = PeekTrigger(solo_window=0)

    assert trigger.key_pressed(1.0) is Action.OPEN
    assert trigger.other_input(1.01) is Action.NONE
    assert trigger.state == PeekTrigger.OPEN


def test_every_decision_carries_a_reason():
    trigger = PeekTrigger()

    trigger.key_pressed(1.0, others_held=True)
    assert "another key" in trigger.reason
    trigger.key_pressed(2.0)
    trigger.other_input(2.01)
    assert "solo window" in trigger.reason
