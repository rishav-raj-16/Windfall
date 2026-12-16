"""Tests for Windfall command grammar, Windows key normalization, and password refusal."""

from __future__ import annotations

import pytest

from windfall.core.commands import CommandError, normalize_key, parse_command, parse_key_combo
from windfall.core.types import ElementNode


def _sample_elements() -> dict[int, ElementNode]:
    return {
        1: ElementNode(id=1, role="button", name="Search", x=100, y=50, width=80, height=30),
        2: ElementNode(
            id=2,
            role="edit",
            name="Password",
            x=100,
            y=100,
            width=200,
            height=30,
            is_password=True,
            value="super-secret",
        ),
    }


def test_password_element_always_scrubs_value() -> None:
    el = _sample_elements()[2]
    assert el.is_password is True
    assert el.value is None
    assert el.to_summary()["value"] is None


def test_key_normalization_maps_macos_and_windows_aliases() -> None:
    assert normalize_key("Control") == "ctrl"
    assert normalize_key("Option") == "alt"
    assert normalize_key("Cmd") == "win"
    assert normalize_key("Return") == "enter"
    assert normalize_key("ForwardDelete") == "delete"
    assert parse_key_combo("ctrl+shift+t") == ["ctrl", "shift", "t"]


def test_parse_coordinate_and_element_commands() -> None:
    elems = _sample_elements()

    c1 = parse_command("  - `click(120, 240)`")
    assert c1 is not None and c1.verb == "click"
    assert c1.args == {"x": 120, "y": 240, "button": "left", "clicks": 1}

    c2 = parse_command("press #1", elements=elems)
    assert c2 is not None and c2.verb == "el_press"
    assert c2.args["element_id"] == 1

    c3 = parse_command('type #1 "hello"', elements=elems)
    assert c3 is not None and c3.verb == "el_type"
    assert c3.args["text"] == "hello"

    c4 = parse_command("wait 999999")
    assert c4 is not None and c4.args["ms"] == 10_000

    c5 = parse_command(r'type "C:\Users\Public\Desktop"')
    assert c5 is not None and c5.args["text"] == r"C:\Users\Public\Desktop"

    c6 = parse_command(r'type "C:\\Users\\rajri\\Desktop"')
    assert c6 is not None and c6.args["text"] == r"C:\Users\rajri\Desktop"


def test_acting_on_password_element_is_rejected() -> None:
    elems = _sample_elements()
    with pytest.raises(CommandError, match="password"):
        parse_command("press #2", elements=elems)
    with pytest.raises(CommandError, match="password"):
        parse_command('type #2 "abc"', elements=elems)
    with pytest.raises(CommandError, match="password"):
        parse_command("focus #2", elements=elems)


def test_missing_element_or_table_raises() -> None:
    with pytest.raises(CommandError):
        parse_command("click #1", elements=None)
    with pytest.raises(CommandError):
        parse_command("click #99", elements=_sample_elements())
    with pytest.raises(CommandError, match="numeric ID"):
        parse_command('type #N "Calculator"', elements=_sample_elements())


def test_click_accepts_optional_trailing_label() -> None:
    cmd = parse_command('click 15 960 "Open Start"')
    assert cmd is not None
    assert cmd.verb == "click"
    assert cmd.args == {"x": 15, "y": 960, "button": "left", "clicks": 1}
