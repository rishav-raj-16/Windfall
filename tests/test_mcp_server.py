"""Tests for WindfallRuntime, MCP tools, and HTTP bearer authentication."""

from __future__ import annotations

import asyncio
import json

import pytest
from PIL import Image

from windfall.capture.capturer import ScreenCapturer
from windfall.core.config import WindfallConfig
from windfall.core.types import DisplayGeometry, ElementNode
from windfall.mcp_server.server import WindfallRuntime, build_mcp_server
from windfall.os_win.backend import DryRunBackend


class _FakeUIA:
    def inspect_window(self, hwnd: int, *, max_elements: int = 120, max_depth: int = 8):
        return [
            ElementNode(id=1, role="button", name="Save", hwnd=hwnd, x=10, y=10, width=60, height=30),
            ElementNode(id=2, role="button", name="Delete All", hwnd=hwnd, x=80, y=10, width=80, height=30),
        ]


def _make_runtime() -> WindfallRuntime:
    display = DisplayGeometry(display_id=1, x=0, y=0, width=200, height=150, is_primary=True)
    cap = ScreenCapturer(
        grabber=lambda _r: Image.new("RGB", (200, 150), (30, 60, 90)),
        display_lister=lambda: [display],
    )
    return WindfallRuntime(
        config=WindfallConfig(mode="dry-run"),
        backend=DryRunBackend(),
        capturer=cap,
        uia=_FakeUIA(),  # type: ignore[arg-type]
    )


def test_runtime_observe_uia_and_gated_act(monkeypatch) -> None:
    rt = _make_runtime()
    meta, jpeg = rt.observe()
    assert meta["width"] == 200 and meta["height"] == 150
    assert jpeg.startswith(b"\xff\xd8")

    monkeypatch.setattr(
        "windfall.mcp_server.server.list_windows",
        lambda **_kw: [],
    )
    tree = rt.uia_tree(hwnd=1234)
    assert tree["ok"] is True
    assert tree["count"] == 2

    # Dry-run allows planning press #1
    res1 = asyncio.run(rt.act("press #1"))
    assert res1["ok"] is True and res1["via"] == "dry-run"

    # Background mode on Delete button demands confirmation first
    res_del = asyncio.run(rt.act("press #2", mode="background"))
    assert res_del["ok"] is False and res_del["decision"] == "confirm"

    # With confirmed=True it proceeds
    res_del_ok = asyncio.run(rt.act("press #2", mode="background", confirmed=True))
    assert res_del_ok["ok"] is True

    # Emergency stop blocks further execution until reset
    stop = rt.emergency_stop("test")
    assert stop["stopped"] is True
    res_blocked = asyncio.run(rt.act("press #1"))
    assert res_blocked["ok"] is False and res_blocked["decision"] == "deny"

    rt.reset_killswitch()
    assert asyncio.run(rt.act("press #1"))["ok"] is True


def test_http_mcp_requires_valid_bearer_token(monkeypatch) -> None:
    rt = _make_runtime()
    monkeypatch.setenv("WINDFALL_MCP_TOKEN", "short")
    server = build_mcp_server(rt, http=True)
    with pytest.raises(ValueError, match="WINDFALL_MCP_TOKEN"):
        server.streamable_http_app()

    monkeypatch.setenv("WINDFALL_MCP_TOKEN", "A" * 32)
    app = server.streamable_http_app()
    assert app is not None

    # Verify stdio server builds and exposes all 9 tools
    stdio_server = build_mcp_server(rt, http=False)
    tools = asyncio.run(stdio_server.list_tools())
    names = {t.name for t in tools}
    assert {
        "windfall_status",
        "windfall_observe",
        "windfall_uia_tree",
        "windfall_act",
        "windfall_run_task",
        "windfall_task_status",
        "windfall_cancel_task",
        "windfall_emergency_stop",
        "windfall_reset_killswitch",
    } <= names
    assert json.dumps(sorted(names))


async def test_runtime_async_task_lifecycle(tmp_path) -> None:
    display = DisplayGeometry(display_id=1, x=0, y=0, width=200, height=150, is_primary=True)
    cap = ScreenCapturer(
        grabber=lambda _r: Image.new("RGB", (200, 150), (30, 60, 90)),
        display_lister=lambda: [display],
    )
    rt = WindfallRuntime(
        config=WindfallConfig(mode="dry-run", runs_dir=tmp_path),
        backend=DryRunBackend(),
        capturer=cap,
        uia=_FakeUIA(),  # type: ignore[arg-type]
    )
    started = await rt.run_task("show me a dry run", provider="fake:demo")
    tid = started["task_id"]

    # Poll until background task completes
    for _ in range(50):
        st = rt.task_status(tid)
        if st["status"] in {"done", "stopped", "error"}:
            break
        await asyncio.sleep(0.02)

    final = rt.task_status(tid)
    assert final["status"] == "done"
    assert len(final["steps"]) == 4

    # Cancelling a finished task returns cancelled=False cleanly
    cancel_res = rt.cancel_task(tid)
    assert cancel_res["cancelled"] is False
