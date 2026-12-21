"""Streaming autonomous planner loop: Observe -> Stream -> SafetyGate -> Execute."""

from __future__ import annotations

import asyncio
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from ..capture.capturer import ScreenCapturer
from ..core.commands import MUTATING_VERBS, ActionCommand, CommandError, parse_command
from ..core.coords import CoordinateTransform
from ..core.telemetry import ActionTiming, RunRecorder
from ..core.types import ElementNode, Frame, Mode, WindowInfo
from ..decide.base import Decider, step_done_question
from ..decide.heuristic import HeuristicDecider
from ..os_win.backend import OSBackend
from ..os_win.uia import UIAInspector
from ..os_win.winlist import _is_shell_chrome, active_target_window, list_windows
from ..providers.base import Message, Provider, ProviderError
from ..safety.gate import SafetyGate
from ..safety.killswitch import KillSwitch
from .prompt import build_system_prompt, build_turn_prompt

TaskOutcome = Literal["done", "max_turns", "timeout", "stuck", "stopped", "error"]


class _StreamLineFilter:
    """Incrementally extracts complete lines while stripping <think>...</think> blocks."""

    def __init__(self) -> None:
        self._buf = ""
        self._in_think = False

    def feed(self, delta: str) -> list[str]:
        self._buf += delta
        out: list[str] = []
        while True:
            if self._in_think:
                end = self._buf.find("</think>")
                if end < 0:
                    # Keep short tail in case '</think>' spans chunks
                    if len(self._buf) > 16:
                        self._buf = self._buf[-16:]
                    break
                self._buf = self._buf[end + len("</think>") :]
                self._in_think = False
                continue

            start = self._buf.find("<think>")
            if start >= 0:
                before = self._buf[:start]
                out.extend(self._drain_lines(before))
                self._buf = self._buf[start + len("<think>") :]
                self._in_think = True
                continue

            # Hold back trailing partial '<think' prefix if present
            lt_pos = self._buf.rfind("<")
            if lt_pos >= 0 and "<think>".startswith(self._buf[lt_pos:]):
                safe = self._buf[:lt_pos]
                self._buf = self._buf[lt_pos:]
                out.extend(self._drain_lines(safe))
                break

            out.extend(self._drain_lines(self._buf, consume_trailing=False))
            break
        return out

    def _drain_lines(self, text: str, *, consume_trailing: bool = True) -> list[str]:
        lines: list[str] = []
        if consume_trailing:
            for line in text.splitlines():
                stripped = line.strip()
                if stripped and not stripped.startswith("```"):
                    lines.append(stripped)
            return lines
        while "\n" in self._buf:
            complete, self._buf = self._buf.split("\n", 1)
            stripped = complete.strip()
            if stripped and not stripped.startswith("```"):
                lines.append(stripped)
        return lines

    def flush(self) -> list[str]:
        if self._in_think:
            self._buf = ""
            return []
        stripped = self._buf.strip()
        self._buf = ""
        if stripped and not stripped.startswith("```"):
            return [stripped]
        return []


@dataclass
class BrainConfig:
    """Execution parameters for ``BrainLoop``."""

    mode: Mode = "auto"
    max_turns: int = 10
    max_seconds: float = 300.0
    max_tokens: int = 900
    react_wait_s: float = 0.12
    verify_done: bool = True
    done_threshold: float = 0.5
    stuck_repeat_limit: int = 3
    target_process: str | None = None
    allow_scripted_live: bool = False


@dataclass
class TaskResult:
    """Final result returned when ``BrainLoop.run`` completes or stops."""

    status: TaskOutcome
    summary: str
    turns: int
    steps: list[ActionTiming] = field(default_factory=list)
    run_file: Path | None = None
    error: str | None = None


class BrainLoop:
    """Coordinates continuous observation, streamed planning, safety, and execution."""

    def __init__(
        self,
        *,
        provider: Provider,
        backend: OSBackend,
        safety_gate: SafetyGate,
        killswitch: KillSwitch,
        capturer: ScreenCapturer,
        decider: Decider | None = None,
        uia: UIAInspector | None = None,
        runs_dir: Path | None = None,
        config: BrainConfig | None = None,
        on_step: Callable[[ActionTiming], None] | None = None,
        on_visual: Callable[[ActionCommand, ElementNode | None, Mode], None] | None = None,
        confirm_mode_provider: Callable[[ActionCommand], bool] | None = None,
    ) -> None:
        self.provider = provider
        self.backend = backend
        self.safety_gate = safety_gate
        self.killswitch = killswitch
        self.capturer = capturer
        self.decider = decider or HeuristicDecider()
        self.uia = uia
        self.runs_dir = runs_dir
        self.config = config or BrainConfig()
        self.on_step = on_step
        self.on_visual = on_visual
        self._confirm_mode_provider = confirm_mode_provider
        self._followup_lock = threading.Lock()
        self._pending_followups: list[str] = []

    def add_followup(self, instruction: str) -> None:
        """Queue a live follow-up user instruction into the currently running task."""
        cleaned = instruction.strip()
        if cleaned:
            with self._followup_lock:
                self._pending_followups.append(cleaned)

    def _drain_followups(self) -> list[str]:
        with self._followup_lock:
            if not self._pending_followups:
                return []
            items = list(self._pending_followups)
            self._pending_followups.clear()
            return items

    def _observe(
        self,
        *,
        preferred_hwnd: int = 0,
    ) -> tuple[Frame, dict[int, ElementNode], WindowInfo | None, list[WindowInfo], float]:
        t0 = time.perf_counter()
        frame = self.capturer.capture_once(
            target_process=self.config.target_process,
            force=True,
        )
        if frame is None:
            raise RuntimeError("Screen capture returned no frame")

        all_wins = [w for w in list_windows(exclude_pid=os.getpid()) if not _is_shell_chrome(w)]
        active_win: WindowInfo | None = None
        elements: dict[int, ElementNode] = {}
        if self.uia is not None:
            hwnd = 0
            if self.config.target_process:
                wins = list_windows(process_name=self.config.target_process)
                if wins:
                    active_win = wins[0]
                    hwnd = active_win.hwnd
            else:
                if preferred_hwnd:
                    for w in all_wins:
                        if w.hwnd == preferred_hwnd:
                            active_win = w
                            hwnd = w.hwnd
                            break
                if not hwnd:
                    fg = active_target_window(exclude_self=True)
                    if fg is not None:
                        active_win = fg
                        hwnd = fg.hwnd
            if hwnd:
                try:
                    nodes = self.uia.inspect_window(hwnd, max_elements=75)
                    elements = {n.id: n for n in nodes}
                except Exception:
                    elements = {}
        elif preferred_hwnd:
            active_win = next((w for w in all_wins if w.hwnd == preferred_hwnd), None)

        observe_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return frame, elements, active_win, all_wins, observe_ms

    async def _verify_done(self, summary: str, frame: Frame) -> tuple[bool, float]:
        if self.config.mode == "dry-run" or not self.config.verify_done:
            return True, 0.0
        t0 = time.perf_counter()
        try:
            answers = await asyncio.wait_for(
                self.decider.decide([step_done_question()], text=summary, images=[frame]),
                timeout=3.0,
            )
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            if answers and answers[0].probability is not None:
                return answers[0].probability >= self.config.done_threshold, ms
            return True, ms
        except Exception:
            return True, round((time.perf_counter() - t0) * 1000.0, 2)

    async def run(self, goal: str) -> TaskResult:
        """Run the multi-turn Observe -> Stream -> Gate -> Act loop for ``goal``."""
        cfg = self.config
        if (
            self.provider.is_scripted
            and cfg.mode not in {"dry-run", "guide"}
            and not cfg.allow_scripted_live
        ):
            return TaskResult(
                status="error",
                summary="Scripted demo provider is restricted to dry-run or guide mode",
                turns=0,
                error="Switch to dry-run/guide mode or select a live model provider.",
            )

        recorder = RunRecorder(self.runs_dir) if self.runs_dir is not None else None
        if recorder is not None:
            recorder.start(
                goal=goal,
                mode=cfg.mode,
                provider=self.provider.name,
                decider=self.decider.name,
            )

        start_t = time.monotonic()
        steps: list[ActionTiming] = []
        history: list[str] = []
        last_mutating_sig: tuple[str, ...] | None = None
        repeat_count = 0
        turns_done = 0
        pinned_hwnd = 0

        def _finish(status: TaskOutcome, summary: str, error: str | None = None) -> TaskResult:
            self.backend.release_all()
            if recorder is not None:
                recorder.end(status=status, summary=summary, turns=turns_done, error=error)
            return TaskResult(
                status=status,
                summary=summary,
                turns=turns_done,
                steps=steps,
                run_file=recorder.path if recorder is not None else None,
                error=error,
            )

        active_goal = goal
        system_prompt = build_system_prompt(mode=cfg.mode, max_turns=cfg.max_turns)

        turn = 0
        max_total_turns = cfg.max_turns
        while turn < max_total_turns:
            turn += 1
            if self.killswitch.stopped:
                return _finish("stopped", self.killswitch.reason or "Kill switch active")
            if (time.monotonic() - start_t) >= cfg.max_seconds:
                return _finish("timeout", f"Exceeded {cfg.max_seconds:.0f}s budget")

            new_followups = self._drain_followups()
            if new_followups:
                for fu in new_followups:
                    active_goal = f"{active_goal}\nThen also: {fu}"
                    history.append(f"New user follow-up added: {fu}")
                # Grant extra turn headroom when the user chains new instructions mid-run
                max_total_turns = min(30, max_total_turns + 4 * len(new_followups))
                last_mutating_sig = None
                repeat_count = 0

            turns_done = turn
            try:
                frame, elements, active_win, open_wins, observe_ms = self._observe(
                    preferred_hwnd=pinned_hwnd
                )
            except Exception as exc:
                return _finish("error", "Observation failed", error=str(exc))

            transform = CoordinateTransform.from_frame(frame)
            user_prompt = build_turn_prompt(
                active_goal,
                turn=turn,
                elements=list(elements.values()),
                history=history,
                frame_size=(frame.width, frame.height),
                transform=transform,
                active_window=active_win,
                open_windows=open_wins,
            )
            messages = [Message("system", system_prompt), Message("user", user_prompt)]

            line_queue: asyncio.Queue[str | None] = asyncio.Queue()
            turn_steps: list[ActionTiming] = []
            turn_mutating: list[str] = []
            done_summary: list[str] = []
            stop_reason: list[str] = []
            turn_aborted: list[bool] = []
            turn_switched: list[bool] = []

            async def _dispatch_lines(
                turn_idx: int = turn,
                obs_ms: float = observe_ms,
                elem_map: dict[int, ElementNode] = elements,
                turn_frame: Frame = frame,
                turn_xform: CoordinateTransform = transform,
                q: asyncio.Queue[str | None] = line_queue,
                local_steps: list[ActionTiming] = turn_steps,
                local_mut: list[str] = turn_mutating,
                local_done: list[str] = done_summary,
                local_stop: list[str] = stop_reason,
                local_aborted: list[bool] = turn_aborted,
                local_switched: list[bool] = turn_switched,
            ) -> None:
                step_num = 0
                while True:
                    raw_line = await q.get()
                    if raw_line is None:
                        break
                    if self.killswitch.stopped:
                        local_stop.append(self.killswitch.reason or "Kill switch active")
                        continue
                    if local_aborted:
                        continue
                    if local_switched:
                        # After open/focus the old UIA table is stale: only a finishing
                        # `done`/`say` may run this turn; anything else waits for next turn.
                        head = raw_line.strip().lstrip("`-*• ").lower()
                        if not (head.startswith("done") or head.startswith("say")):
                            local_aborted.append(True)
                            continue

                    try:
                        cmd = parse_command(raw_line, elements=elem_map)
                    except CommandError as exc:
                        step_num += 1
                        timing = ActionTiming(
                            turn=turn_idx,
                            step=step_num,
                            command=raw_line.strip(),
                            decision="deny",
                            ok=False,
                            via="parser",
                            observe_ms=obs_ms if step_num == 1 else 0.0,
                            error=str(exc),
                        )
                        local_steps.append(timing)
                        steps.append(timing)
                        history.append(f"Rejected {raw_line.strip()!r}: {exc}")
                        if recorder is not None:
                            recorder.step(timing)
                        if self.on_step is not None:
                            self.on_step(timing)
                        local_aborted.append(True)
                        continue

                    if cmd is None:
                        continue

                    step_num += 1
                    target = elem_map.get(cmd.args["element_id"]) if "element_id" in cmd.args else None
                    exec_cmd = turn_xform.scale_command_to_screen(cmd)
                    verdict = await self.safety_gate.authorize(
                        exec_cmd,
                        mode=cfg.mode,
                        target=target,
                    )

                    t_act0 = time.perf_counter()
                    if verdict.decision == "deny":
                        timing = ActionTiming(
                            turn=turn_idx,
                            step=step_num,
                            command=cmd.raw,
                            decision="deny",
                            ok=False,
                            via="safety",
                            observe_ms=obs_ms if step_num == 1 else 0.0,
                            transport_ms=self.provider.timing.transport_ms if step_num == 1 else 0.0,
                            infer_ms=self.provider.timing.infer_ms if step_num == 1 else 0.0,
                            error=verdict.reason,
                        )
                        local_steps.append(timing)
                        steps.append(timing)
                        history.append(f"Blocked {cmd.raw!r}: {verdict.reason}")
                        if recorder is not None:
                            recorder.step(timing)
                        if self.on_step is not None:
                            self.on_step(timing)
                        local_aborted.append(True)
                        continue

                    if verdict.decision == "confirm" and cfg.mode != "dry-run":
                        timing = ActionTiming(
                            turn=turn_idx,
                            step=step_num,
                            command=cmd.raw,
                            decision="confirm",
                            ok=False,
                            via="safety",
                            observe_ms=obs_ms if step_num == 1 else 0.0,
                            transport_ms=self.provider.timing.transport_ms if step_num == 1 else 0.0,
                            infer_ms=self.provider.timing.infer_ms if step_num == 1 else 0.0,
                            error=f"Confirmation required: {verdict.reason}",
                        )
                        local_steps.append(timing)
                        steps.append(timing)
                        history.append(f"Awaiting confirmation for {cmd.raw!r}: {verdict.reason}")
                        if recorder is not None:
                            recorder.step(timing)
                        if self.on_step is not None:
                            self.on_step(timing)
                        local_aborted.append(True)
                        continue

                    res = self.backend.execute(exec_cmd, mode=cfg.mode)
                    dispatch_ms = round((time.perf_counter() - t_act0) * 1000.0, 2)
                    if res.ok and isinstance(res.meta.get("hwnd"), int) and res.meta["hwnd"]:
                        nonlocal pinned_hwnd
                        pinned_hwnd = int(res.meta["hwnd"])
                    if res.ok and self.on_visual is not None:
                        try:
                            self.on_visual(exec_cmd, target, cfg.mode)
                        except Exception:
                            pass
                    if not res.ok:
                        local_aborted.append(True)
                    elif cmd.verb in {"open", "focus_window"} and cfg.mode != "dry-run":
                        # Switching or opening an app invalidates the old window's UIA element table;
                        # allow only a trailing done/say this turn, then re-inspect next turn.
                        local_switched.append(True)
                        history.append(
                            f"{res.detail or cmd.raw}; inspecting target window controls on next turn"
                        )

                    react_ms = 0.0
                    if res.ok and cmd.verb in MUTATING_VERBS and cfg.mode != "dry-run":
                        local_mut.append(cmd.raw)
                        if cfg.react_wait_s > 0:
                            t_r0 = time.perf_counter()
                            await asyncio.sleep(cfg.react_wait_s)
                            react_ms = round((time.perf_counter() - t_r0) * 1000.0, 2)
                    elif res.ok and cmd.verb in MUTATING_VERBS:
                        local_mut.append(cmd.raw)

                    verify_ms = 0.0
                    if res.ok and cmd.verb == "done":
                        summary_txt = str(cmd.args.get("summary") or "Completed")
                        verify_frame = turn_frame
                        if local_mut and cfg.mode != "dry-run":
                            try:
                                fresh = self.capturer.capture_once(
                                    target_process=self.config.target_process,
                                    force=True,
                                )
                                if fresh is not None:
                                    verify_frame = fresh
                            except Exception:
                                pass
                        verified, verify_ms = await self._verify_done(summary_txt, verify_frame)
                        if verified:
                            local_done.append(summary_txt)

                    timing = ActionTiming(
                        turn=turn_idx,
                        step=step_num,
                        command=cmd.raw,
                        decision=verdict.decision,
                        ok=res.ok,
                        via=res.via,
                        observe_ms=obs_ms if step_num == 1 else 0.0,
                        transport_ms=self.provider.timing.transport_ms if step_num == 1 else 0.0,
                        infer_ms=self.provider.timing.infer_ms if step_num == 1 else 0.0,
                        dispatch_ms=dispatch_ms,
                        react_ms=react_ms,
                        verify_ms=verify_ms,
                        detail=res.detail,
                        error=res.error,
                    )
                    local_steps.append(timing)
                    steps.append(timing)
                    history.append(res.detail or cmd.raw if res.ok else f"Failed {cmd.raw}: {res.error}")
                    if recorder is not None:
                        recorder.step(timing)
                    if self.on_step is not None:
                        self.on_step(timing)

            dispatcher = asyncio.create_task(_dispatch_lines())
            line_filter = _StreamLineFilter()
            try:
                async for delta in self.provider.stream(
                    messages,
                    images=[frame],
                    max_tokens=cfg.max_tokens,
                ):
                    if self.killswitch.stopped or turn_aborted:
                        break
                    for line in line_filter.feed(delta):
                        await line_queue.put(line)
                if not self.killswitch.stopped and not turn_aborted:
                    for line in line_filter.flush():
                        await line_queue.put(line)
            except asyncio.CancelledError:
                dispatcher.cancel()
                await asyncio.gather(dispatcher, return_exceptions=True)
                return _finish("stopped", self.killswitch.reason or "Stopped by user")
            except ProviderError as exc:
                await line_queue.put(None)
                await asyncio.gather(dispatcher, return_exceptions=True)
                return _finish("error", "Model provider failed", error=str(exc))
            except Exception as exc:
                await line_queue.put(None)
                await asyncio.gather(dispatcher, return_exceptions=True)
                return _finish("error", "Streaming error", error=str(exc))
            finally:
                if not dispatcher.done():
                    await line_queue.put(None)
                    await asyncio.gather(dispatcher, return_exceptions=True)

            if stop_reason or self.killswitch.stopped:
                return _finish("stopped", self.killswitch.reason or stop_reason[0])

            if done_summary:
                # Check if the user typed/spoke a new follow-up while this turn was finishing!
                late_followups = self._drain_followups()
                if late_followups:
                    for fu in late_followups:
                        active_goal = f"{active_goal}\nThen also: {fu}"
                        history.append(f"Completed previous stage ({done_summary[-1]}); new follow-up: {fu}")
                    max_total_turns = min(30, max_total_turns + 4 * len(late_followups))
                    last_mutating_sig = None
                    repeat_count = 0
                    continue
                return _finish("done", done_summary[-1])

            # In dry-run (Preview) mode, simulated steps never mutate the real OS screen,
            # so if a live model emitted valid preview steps without an explicit `done`,
            # complete cleanly after Turn 1 rather than looping on an unchanged screenshot.
            if cfg.mode == "dry-run" and not self.provider.is_scripted and any(s.ok for s in turn_steps):
                return _finish(
                    "done",
                    "Preview simulated (switch mode to Background or Drive to execute live)",
                )

            if turn_mutating:
                sig = tuple(turn_mutating)
                if sig == last_mutating_sig:
                    repeat_count += 1
                else:
                    last_mutating_sig = sig
                    repeat_count = 1
                if repeat_count >= cfg.stuck_repeat_limit:
                    return _finish("stuck", "Stopped: identical actions repeated without completing goal")
            else:
                last_mutating_sig = None
                repeat_count = 0

        return _finish("max_turns", f"Stopped after {cfg.max_turns} turns without done")
