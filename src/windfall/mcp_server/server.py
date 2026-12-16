"""FastMCP server exposing Windfall desktop observation, UIA trees, and gated actions."""

from __future__ import annotations

import asyncio
import base64
import hmac
import json
import os
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ImageContent, TextContent
from starlette.responses import Response

from ..brain.loop import BrainConfig, BrainLoop
from ..capture.capturer import ScreenCapturer
from ..core.commands import CommandError, parse_command
from ..core.config import WindfallConfig, load_config
from ..core.tasks import TaskStep, TaskStore
from ..core.telemetry import ActionTiming
from ..core.types import ElementNode, Mode
from ..decide import get_decider
from ..os_win.backend import OSBackend, WindowsOSBackend
from ..os_win.displays import list_displays
from ..os_win.uia import UIAInspector
from ..os_win.winlist import active_target_window, list_windows
from ..providers import get_provider
from ..safety.gate import SafetyGate
from ..safety.killswitch import KillSwitch


class AuthenticatedHTTPMCPServer(MCPServer):
    """MCPServer streamable HTTP server guarded by mandatory bearer-token auth."""

    def streamable_http_app(self, **kwargs: Any):
        token = os.environ.get("WINDFALL_MCP_TOKEN", "")
        if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
            raise ValueError(
                "Set WINDFALL_MCP_TOKEN to a random token (32+ printable ASCII characters, no spaces)"
            )
        expected = ("Bearer " + token).encode("ascii")
        app = super().streamable_http_app(**kwargs)

        def auth_middleware(next_app):
            async def handle(scope, receive, send):
                if scope["type"] == "http":
                    auth_headers = [v for k, v in scope.get("headers", []) if k.lower() == b"authorization"]
                    if len(auth_headers) != 1 or not hmac.compare_digest(auth_headers[0], expected):
                        resp = Response(status_code=401, headers={"WWW-Authenticate": "Bearer"})
                        await resp(scope, receive, send)
                        return
                await next_app(scope, receive, send)

            return handle

        app.add_middleware(auth_middleware)
        return app


class WindfallRuntime:
    """Shared runtime state across MCP tool calls."""

    def __init__(
        self,
        *,
        config: WindfallConfig | None = None,
        killswitch: KillSwitch | None = None,
        safety_gate: SafetyGate | None = None,
        backend: OSBackend | None = None,
        capturer: ScreenCapturer | None = None,
        uia: UIAInspector | None = None,
    ) -> None:
        self.config = config or load_config()
        self.killswitch = killswitch or KillSwitch()
        self.safety_gate = safety_gate or SafetyGate(
            confirmations=self.config.confirmations,
            risk_threshold=self.config.risk_threshold,
        )
        self.uia = uia or UIAInspector()
        self.backend = backend or WindowsOSBackend(self.killswitch, uia=self.uia)
        self.capturer = capturer or ScreenCapturer(
            max_edge=self.config.max_edge,
            jpeg_quality=self.config.jpeg_quality,
        )
        self.elements: dict[int, ElementNode] = {}
        self.active_mode: Mode = self.config.mode
        self.tasks = TaskStore()

    def status(self) -> dict[str, Any]:
        held_keys: list[str] = []
        held_buttons: list[str] = []
        if hasattr(self.backend, "input_exec"):
            keys, btns = self.backend.input_exec.held.snapshot()  # type: ignore[attr-defined]
            held_keys = list(keys)
            held_buttons = list(btns)
        displays = [
            {
                "id": d.display_id,
                "rect": list(d.rect),
                "is_primary": d.is_primary,
                "device_name": d.device_name,
            }
            for d in list_displays()
        ]
        return {
            "mode": self.active_mode,
            "killswitch_stopped": self.killswitch.stopped,
            "killswitch_reason": self.killswitch.reason,
            "confirmations": self.safety_gate.confirmations,
            "cached_elements": len(self.elements),
            "held_keys": held_keys,
            "held_buttons": held_buttons,
            "displays": displays,
        }

    def observe(
        self,
        *,
        display_id: int | None = None,
        target_process: str | None = None,
    ) -> tuple[dict[str, Any], bytes]:
        frame = self.capturer.capture_once(
            display_id=display_id,
            target_process=target_process,
            force=True,
        )
        if frame is None:
            raise RuntimeError("No frame captured")
        meta = {
            "seq": frame.seq,
            "width": frame.width,
            "height": frame.height,
            "display_id": frame.display_id,
            "target_pid": frame.target_pid,
            "changed": frame.changed,
            "diff_score": frame.diff_score,
            "mode": self.active_mode,
        }
        return meta, frame.jpeg

    def uia_tree(
        self,
        *,
        process_name: str | None = None,
        hwnd: int | None = None,
        max_elements: int = 80,
    ) -> dict[str, Any]:
        target_win = None
        if hwnd is not None:
            for win in list_windows():
                if win.hwnd == hwnd:
                    target_win = win
                    break
            target_hwnd = hwnd
        elif process_name:
            wins = list_windows(process_name=process_name)
            if not wins:
                return {"ok": False, "error": f"No visible window found for {process_name!r}", "elements": []}
            target_win = wins[0]
            target_hwnd = target_win.hwnd
        else:
            target_win = active_target_window(exclude_self=True)
            if target_win is None:
                return {"ok": False, "error": "No visible foreground window found", "elements": []}
            target_hwnd = target_win.hwnd

        nodes = self.uia.inspect_window(target_hwnd, max_elements=max(1, min(250, int(max_elements))))
        self.elements = {node.id: node for node in nodes}
        return {
            "ok": True,
            "window": {
                "hwnd": target_hwnd,
                "title": target_win.title if target_win else "",
                "process_name": target_win.process_name if target_win else "",
                "pid": target_win.pid if target_win else 0,
                "rect": list(target_win.rect) if target_win else None,
            },
            "count": len(nodes),
            "elements": [node.to_summary() for node in nodes],
        }

    async def act(
        self,
        command: str,
        *,
        mode: Mode | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        effective_mode: Mode = mode or self.active_mode
        if self.killswitch.stopped:
            released = self.backend.release_all()
            return {
                "ok": False,
                "decision": "deny",
                "reason": self.killswitch.reason or "Kill switch active",
                "released": list(released),
            }

        try:
            cmd = parse_command(command, elements=self.elements)
        except CommandError as exc:
            return {"ok": False, "decision": "deny", "reason": str(exc)}

        if cmd is None:
            return {"ok": False, "decision": "deny", "reason": "Empty or comment command"}

        target = cmd.args.get("element") if isinstance(cmd.args.get("element"), ElementNode) else None
        verdict = await self.safety_gate.authorize(
            cmd,
            mode=effective_mode,
            target=target,
            confirmed=confirmed,
        )

        if verdict.decision == "deny":
            return {
                "ok": False,
                "decision": "deny",
                "risk": verdict.risk,
                "reason": verdict.reason,
            }

        if verdict.decision == "confirm" and effective_mode != "dry-run":
            return {
                "ok": False,
                "decision": "confirm",
                "risk": verdict.risk,
                "reason": verdict.reason,
                "command": cmd.raw,
                "hint": "Re-call windfall_act with confirmed=True only after explicit user approval.",
            }

        result = self.backend.execute(cmd, mode=effective_mode)
        return {
            "ok": result.ok,
            "decision": verdict.decision,
            "risk": verdict.risk,
            "reason": verdict.reason,
            "mode": effective_mode,
            "via": result.via,
            "detail": result.detail,
            "error": result.error,
            "released": list(result.released),
        }

    def emergency_stop(self, reason: str = "MCP emergency stop") -> dict[str, Any]:
        self.killswitch.trigger(reason)
        released = self.backend.release_all()
        return {
            "stopped": True,
            "reason": self.killswitch.reason,
            "released": list(released),
        }

    def reset_killswitch(self) -> dict[str, Any]:
        self.killswitch.reset()
        return {"stopped": self.killswitch.stopped, "reason": self.killswitch.reason}

    async def run_task(
        self,
        goal: str,
        *,
        mode: Mode | None = None,
        provider: str | None = None,
        decider: str | None = None,
        target_process: str | None = None,
        max_turns: int | None = None,
    ) -> dict[str, Any]:
        effective_mode: Mode = mode or self.active_mode
        prov_spec = provider or self.config.provider
        dec_spec = decider or self.config.decider
        turns = max_turns or self.config.max_turns

        rec = self.tasks.create(
            goal=goal,
            mode=effective_mode,
            provider=prov_spec,
            decider=dec_spec,
        )

        try:
            prov_obj = get_provider(prov_spec, self.config)
            dec_obj = get_decider(dec_spec, self.config)
        except Exception as exc:
            self.tasks.update_status(rec.task_id, "error", summary="Provider/decider error", error=str(exc))
            return rec.to_dict()

        gate = SafetyGate(
            confirmations=self.safety_gate.confirmations,
            risk_threshold=self.safety_gate.risk_threshold,
            risk_evaluator=lambda cmd, target: self._score_with_decider(dec_obj, cmd, target),
        )

        def _record_step(timing: ActionTiming) -> None:
            self.tasks.add_step(
                rec.task_id,
                TaskStep(
                    turn=timing.turn,
                    step=timing.step,
                    command=timing.command,
                    ok=timing.ok,
                    via=timing.via,
                    detail=timing.detail,
                    error=timing.error,
                ),
            )

        loop = BrainLoop(
            provider=prov_obj,
            backend=self.backend,
            safety_gate=gate,
            killswitch=self.killswitch,
            capturer=self.capturer,
            decider=dec_obj,
            uia=self.uia,
            runs_dir=self.config.runs_dir,
            config=BrainConfig(
                mode=effective_mode,
                max_turns=turns,
                max_seconds=self.config.max_seconds,
                target_process=target_process,
            ),
            on_step=_record_step,
        )

        async def _runner() -> None:
            self.tasks.update_status(rec.task_id, "running")
            try:
                res = await loop.run(goal)
                final_status = "done" if res.status == "done" else (
                    "stopped" if res.status in {"stopped", "stuck", "timeout", "max_turns"} else "error"
                )
                self.tasks.update_status(
                    rec.task_id,
                    final_status,  # type: ignore[arg-type]
                    summary=res.summary,
                    error=res.error,
                    turns=res.turns,
                    run_file=str(res.run_file) if res.run_file else None,
                )
            except asyncio.CancelledError:
                self.backend.release_all()
                self.tasks.update_status(rec.task_id, "stopped", summary="Task cancelled")
            except Exception as exc:
                self.backend.release_all()
                self.tasks.update_status(rec.task_id, "error", summary="Task failed", error=str(exc))

        handle = asyncio.create_task(_runner())
        self.tasks.attach_asyncio_task(rec.task_id, handle)
        return rec.to_dict()

    @staticmethod
    async def _score_with_decider(dec_obj: Any, cmd: Any, target: Any) -> int:
        from ..decide.base import risk_question

        desc = f"{cmd.raw}" + (f" target={target.name!r}" if target else "")
        ans = await dec_obj.decide([risk_question()], text=desc)
        if ans and ans[0].score is not None:
            return int(round(ans[0].score))
        return 1

    def task_status(self, task_id: str) -> dict[str, Any]:
        rec = self.tasks.get(task_id)
        if rec is None:
            return {"found": False, "error": f"Unknown task_id {task_id!r}"}
        return {"found": True, **rec.to_dict()}

    def cancel_task(self, task_id: str) -> dict[str, Any]:
        cancelled = self.tasks.cancel(task_id, reason="Cancelled via MCP")
        self.backend.release_all()
        rec = self.tasks.get(task_id)
        if rec is None:
            return {"cancelled": False, "error": f"Unknown task_id {task_id!r}"}
        return {"cancelled": cancelled, **rec.to_dict()}


def build_mcp_server(
    runtime: WindfallRuntime | None = None,
    *,
    http: bool = False,
) -> MCPServer:
    """Create and register all Windfall Phase 1 tools on an MCPServer instance."""
    rt = runtime or WindfallRuntime()
    cls = AuthenticatedHTTPMCPServer if http else MCPServer
    server = cls("windfall")

    @server.tool()
    async def windfall_status() -> dict[str, Any]:
        """Return Windfall mode, killswitch status, display geometry, and held inputs."""
        return rt.status()

    @server.tool()
    async def windfall_observe(
        display_id: int | None = None,
        target_process: str | None = None,
    ) -> list[TextContent | ImageContent]:
        """Capture a DPI-aware JPEG screenshot (optionally masked to target_process in Private mode)."""
        meta, jpeg = rt.observe(display_id=display_id, target_process=target_process)
        b64 = base64.b64encode(jpeg).decode("ascii")
        return [
            TextContent(type="text", text=json.dumps(meta)),
            ImageContent(type="image", data=b64, mimeType="image/jpeg"),
        ]

    @server.tool()
    async def windfall_uia_tree(
        process_name: str | None = None,
        hwnd: int | None = None,
        max_elements: int = 80,
    ) -> dict[str, Any]:
        """Inspect UI Automation controls (#id) for a target or foreground window (passwords scrubbed)."""
        return rt.uia_tree(process_name=process_name, hwnd=hwnd, max_elements=max_elements)

    @server.tool()
    async def windfall_act(
        command: str,
        mode: Mode | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Parse, safety-check, and execute one Windfall command (dry-run by default)."""
        return await rt.act(command, mode=mode, confirmed=confirmed)

    @server.tool()
    async def windfall_emergency_stop(reason: str = "MCP stop") -> dict[str, Any]:
        """Latch the kill switch and immediately release any held keys or mouse buttons."""
        return rt.emergency_stop(reason)

    @server.tool()
    async def windfall_reset_killswitch() -> dict[str, Any]:
        """Reset the kill switch after an emergency stop."""
        return rt.reset_killswitch()

    @server.tool()
    async def windfall_run_task(
        goal: str,
        mode: Mode | None = None,
        provider: str | None = None,
        decider: str | None = None,
        target_process: str | None = None,
        max_turns: int | None = None,
    ) -> dict[str, Any]:
        """Start an autonomous multi-step Windfall task; poll status with windfall_task_status."""
        return await rt.run_task(
            goal,
            mode=mode,
            provider=provider,
            decider=decider,
            target_process=target_process,
            max_turns=max_turns,
        )

    @server.tool()
    async def windfall_task_status(task_id: str) -> dict[str, Any]:
        """Return status, steps, and summary for a task started by windfall_run_task."""
        return rt.task_status(task_id)

    @server.tool()
    async def windfall_cancel_task(task_id: str) -> dict[str, Any]:
        """Cancel a running task and release any held inputs."""
        return rt.cancel_task(task_id)

    return server
