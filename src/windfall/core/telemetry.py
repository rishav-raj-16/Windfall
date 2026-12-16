"""Six-clock JSONL telemetry recorder and replay table formatter."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .redact import redact


@dataclass(frozen=True)
class ActionTiming:
    """Six-clock timing record (ms) for a single executed or planned command."""

    turn: int
    step: int
    command: str
    decision: str
    ok: bool
    via: str
    observe_ms: float = 0.0
    transport_ms: float = 0.0
    infer_ms: float = 0.0
    dispatch_ms: float = 0.0
    react_ms: float = 0.0
    verify_ms: float = 0.0
    detail: str = ""
    error: str | None = None

    @property
    def total_ms(self) -> float:
        return round(
            self.observe_ms
            + self.transport_ms
            + self.infer_ms
            + self.dispatch_ms
            + self.react_ms
            + self.verify_ms,
            2,
        )


class RunRecorder:
    """Appends redacted JSONL events for one BrainLoop run."""

    def __init__(self, runs_dir: Path, run_id: str | None = None) -> None:
        self.runs_dir = Path(runs_dir)
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        short_id = run_id or uuid.uuid4().hex[:8]
        self.path = self.runs_dir / f"{stamp}-{short_id}.jsonl"

    def _write(self, record: dict[str, Any]) -> None:
        payload = json.dumps(record, ensure_ascii=False)
        safe_line = redact(payload)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(safe_line + "\n")

    def start(self, *, goal: str, mode: str, provider: str, decider: str) -> None:
        self._write(
            {
                "event": "run_start",
                "ts": datetime.now(timezone.utc).isoformat(),
                "goal": goal,
                "mode": mode,
                "provider": provider,
                "decider": decider,
            }
        )

    def step(self, timing: ActionTiming) -> None:
        data = asdict(timing)
        data["total_ms"] = timing.total_ms
        self._write({"event": "step", "ts": datetime.now(timezone.utc).isoformat(), **data})

    def end(self, *, status: str, summary: str, turns: int, error: str | None = None) -> None:
        self._write(
            {
                "event": "run_end",
                "ts": datetime.now(timezone.utc).isoformat(),
                "status": status,
                "summary": summary,
                "turns": turns,
                "error": error,
            }
        )


def latest_run_file(runs_dir: Path) -> Path | None:
    """Return the most recently modified *.jsonl file inside ``runs_dir``."""
    root = Path(runs_dir)
    if not root.is_dir():
        return None
    files = sorted(root.glob("*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def load_run_events(path: Path) -> list[dict[str, Any]]:
    """Load parsed JSONL events from a recorded run file."""
    events: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as fh:
        for line in fh:
            stripped = line.strip()
            if stripped:
                events.append(json.loads(stripped))
    return events


def format_replay_table(path: Path) -> str:
    """Format a run's six-clock timings into a readable terminal table."""
    events = load_run_events(path)
    start_ev = next((e for e in events if e.get("event") == "run_start"), {})
    end_ev = next((e for e in events if e.get("event") == "run_end"), {})
    steps = [e for e in events if e.get("event") == "step"]

    lines = [
        f"Run file : {path}",
        f"Goal     : {start_ev.get('goal', '(unknown)')}",
        f"Mode     : {start_ev.get('mode', '?')} | Provider: {start_ev.get('provider', '?')}",
        "",
        (
            f"{'T/S':<5} {'Cmd':<28} {'Via':<10} {'Obs':>6} {'Net':>6} "
            f"{'Inf':>6} {'Act':>6} {'Rct':>6} {'Vrf':>6} {'Tot':>7} {'OK':<3}"
        ),
        "-" * 102,
    ]
    for st in steps:
        ts_label = f"{st.get('turn', 0)}.{st.get('step', 0)}"
        cmd = str(st.get("command", ""))[:27]
        via = str(st.get("via", ""))[:9]
        ok = "yes" if st.get("ok") else "no"
        lines.append(
            f"{ts_label:<5} {cmd:<28} {via:<10} "
            f"{float(st.get('observe_ms', 0)):>6.1f} "
            f"{float(st.get('transport_ms', 0)):>6.1f} "
            f"{float(st.get('infer_ms', 0)):>6.1f} "
            f"{float(st.get('dispatch_ms', 0)):>6.1f} "
            f"{float(st.get('react_ms', 0)):>6.1f} "
            f"{float(st.get('verify_ms', 0)):>6.1f} "
            f"{float(st.get('total_ms', 0)):>7.1f} {ok:<3}"
        )

    if end_ev:
        lines.extend(
            [
                "-" * 102,
                f"Status   : {end_ev.get('status')} ({end_ev.get('turns', 0)} turn(s))",
                f"Summary  : {end_ev.get('summary', '')}",
            ]
        )
        if end_ev.get("error"):
            lines.append(f"Error    : {end_ev['error']}")
    return "\n".join(lines)
