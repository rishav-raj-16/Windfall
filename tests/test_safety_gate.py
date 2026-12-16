"""Tests for the 4-tier SafetyGate."""

from __future__ import annotations

import asyncio

from windfall.core.commands import parse_command
from windfall.core.types import ElementNode
from windfall.safety.gate import SafetyGate, normalize_shell_text


def test_shell_obfuscation_normalization() -> None:
    assert "sudo" in normalize_shell_text(r"s\udo rm -rf /")
    assert "Remove-Item" in normalize_shell_text("Re^move-Item C:\\temp")


def test_tier1_hard_deny_cannot_be_bypassed_by_confirmations_false() -> None:
    gate = SafetyGate(confirmations=False)
    for dangerous in (
        'type "Remove-Item -Recurse C:\\Users"',
        'type "diskpart"',
        'type "reg delete HKLM\\Software\\Test"',
        'type "powershell -enc SQBFAFgA"',
        'type "s\\udo rm -rf /"',
    ):
        cmd = parse_command(dangerous)
        assert cmd is not None
        verdict = gate.evaluate(cmd, mode="drive")
        assert verdict.decision == "deny", f"Expected deny for {dangerous}"


def test_ordinary_prose_with_format_is_allowed() -> None:
    gate = SafetyGate()
    cmd = parse_command('type "please format the weekly report nicely"')
    assert cmd is not None
    verdict = gate.evaluate(cmd, mode="drive")
    assert verdict.decision == "allow"


def test_tier2_always_confirm_combos_and_line_breaks() -> None:
    gate = SafetyGate(confirmations=True)
    for line in (
        "press shift+delete",
        "press ctrl+enter",
        "press alt+s",
        'type "hello\\n"',
    ):
        cmd = parse_command(line)
        assert cmd is not None
        verdict = gate.evaluate(cmd, mode="drive")
        assert verdict.decision == "confirm", f"Expected confirm for {line}"


def test_tier4_element_floor_and_backout_exemption() -> None:
    gate = SafetyGate(confirmations=True, risk_threshold=5)
    send_btn = ElementNode(id=1, role="button", name="Send Email", x=10, y=10, width=50, height=25)
    cancel_btn = ElementNode(id=2, role="button", name="Cancel", x=70, y=10, width=50, height=25)
    elems = {1: send_btn, 2: cancel_btn}

    v_send = gate.evaluate(parse_command("press #1", elements=elems), mode="background")  # type: ignore[arg-type]
    assert v_send.decision == "confirm"
    assert v_send.risk >= 8

    v_cancel = gate.evaluate(parse_command("press #2", elements=elems), mode="background")  # type: ignore[arg-type]
    assert v_cancel.decision == "allow"


def test_guide_mode_forbids_mutating_commands() -> None:
    gate = SafetyGate()
    v_click = gate.evaluate(parse_command("click 100 100"), mode="guide")  # type: ignore[arg-type]
    assert v_click.decision == "deny"

    v_point = gate.evaluate(parse_command('point 100 100 "Look here"'), mode="guide")  # type: ignore[arg-type]
    assert v_point.decision == "allow"


def test_async_risk_evaluator_timeout_falls_back_to_heuristic() -> None:
    async def slow_eval(_cmd, _target):
        await asyncio.sleep(0.5)
        return 0

    gate = SafetyGate(risk_timeout_s=0.05, risk_evaluator=slow_eval)
    send_btn = ElementNode(id=1, role="button", name="Pay Now", x=0, y=0, width=10, height=10)
    cmd = parse_command("press #1", elements={1: send_btn})
    assert cmd is not None
    verdict = asyncio.run(gate.evaluate_async(cmd, mode="background"))
    assert verdict.decision == "confirm"
