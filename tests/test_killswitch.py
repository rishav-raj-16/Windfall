"""Tests for the thread-safe double-Esc KillSwitch."""

from __future__ import annotations

from windfall.safety.killswitch import KillSwitch


def test_double_escape_within_window_triggers_and_notifies() -> None:
    ks = KillSwitch(window_s=1.0)
    reasons: list[str] = []
    ks.add_listener(reasons.append)

    assert ks.on_escape(10.0) is False
    assert ks.stopped is False

    assert ks.on_escape(10.4) is True
    assert ks.stopped is True
    assert ks.reason == "Esc pressed twice"
    assert reasons == ["Esc pressed twice"]


def test_escape_outside_window_does_not_trigger() -> None:
    ks = KillSwitch(window_s=1.0)
    assert ks.on_escape(1.0) is False
    assert ks.on_escape(2.5) is False
    assert ks.stopped is False


def test_trigger_and_reset() -> None:
    ks = KillSwitch()
    ks.trigger("Hook loop failed")
    assert ks.stopped is True
    assert ks.reason == "Hook loop failed"

    ks.reset()
    assert ks.stopped is False
    assert ks.reason is None
