"""Async/thread-safe background task store for MCP and UI task tracking."""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from .types import Mode

TaskStatus = Literal["queued", "running", "waiting_confirm", "done", "stopped", "error"]


@dataclass
class TaskStep:
    """One recorded step within a multi-step Windfall task."""

    turn: int
    step: int
    command: str
    ok: bool
    via: str
    detail: str = ""
    error: str | None = None


@dataclass
class TaskRecord:
    """State and history of an autonomous Windfall task."""

    task_id: str
    goal: str
    mode: Mode
    provider: str
    decider: str
    status: TaskStatus = "queued"
    summary: str = ""
    error: str | None = None
    turns: int = 0
    run_file: str | None = None
    created_at: float = field(default_factory=time.time)
    ended_at: float | None = None
    steps: list[TaskStep] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "mode": self.mode,
            "provider": self.provider,
            "decider": self.decider,
            "status": self.status,
            "summary": self.summary,
            "error": self.error,
            "turns": self.turns,
            "run_file": self.run_file,
            "steps": [
                {
                    "turn": s.turn,
                    "step": s.step,
                    "command": s.command,
                    "ok": s.ok,
                    "via": s.via,
                    "detail": s.detail,
                    "error": s.error,
                }
                for s in self.steps
            ],
        }


class TaskStore:
    """Manages active and completed tasks with cancellation hooks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._records: dict[str, TaskRecord] = {}
        self._handles: dict[str, asyncio.Task[Any]] = {}

    def create(self, *, goal: str, mode: Mode, provider: str, decider: str) -> TaskRecord:
        tid = uuid.uuid4().hex[:10]
        rec = TaskRecord(task_id=tid, goal=goal, mode=mode, provider=provider, decider=decider)
        with self._lock:
            self._records[tid] = rec
        return rec

    def get(self, task_id: str) -> TaskRecord | None:
        with self._lock:
            return self._records.get(task_id)

    def list_tasks(self) -> list[TaskRecord]:
        with self._lock:
            return list(self._records.values())

    def attach_asyncio_task(self, task_id: str, handle: asyncio.Task[Any]) -> None:
        with self._lock:
            self._handles[task_id] = handle

    def update_status(
        self,
        task_id: str,
        status: TaskStatus,
        *,
        summary: str | None = None,
        error: str | None = None,
        turns: int | None = None,
        run_file: str | None = None,
    ) -> None:
        with self._lock:
            rec = self._records.get(task_id)
            if rec is None:
                return
            rec.status = status
            if summary is not None:
                rec.summary = summary
            if error is not None:
                rec.error = error
            if turns is not None:
                rec.turns = turns
            if run_file is not None:
                rec.run_file = run_file
            if status in {"done", "stopped", "error"}:
                rec.ended_at = time.time()

    def add_step(self, task_id: str, step: TaskStep) -> None:
        with self._lock:
            rec = self._records.get(task_id)
            if rec is not None:
                rec.steps.append(step)

    def cancel(self, task_id: str, reason: str = "Cancelled") -> bool:
        with self._lock:
            rec = self._records.get(task_id)
            handle = self._handles.get(task_id)
            if rec is None:
                return False
            if rec.status in {"done", "stopped", "error"}:
                return False
            rec.status = "stopped"
            rec.summary = reason
            rec.ended_at = time.time()
        if handle is not None and not handle.done():
            handle.cancel()
        return True
