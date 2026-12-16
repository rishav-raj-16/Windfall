"""Tests for 6-clock telemetry JSONL recording and replay formatting."""

from __future__ import annotations

from pathlib import Path

from windfall.core.telemetry import (
    ActionTiming,
    RunRecorder,
    format_replay_table,
    latest_run_file,
    load_run_events,
)


def test_run_recorder_scrubs_secrets_and_formats_replay(tmp_path: Path) -> None:
    rec = RunRecorder(tmp_path, run_id="abc123")
    rec.start(goal="demo task", mode="dry-run", provider="fake:demo", decider="heuristic")
    rec.step(
        ActionTiming(
            turn=1,
            step=1,
            command='type "sk-secret1234567890abcdef"',
            decision="allow",
            ok=True,
            via="dry-run",
            observe_ms=12.5,
            transport_ms=1.0,
            infer_ms=15.0,
            dispatch_ms=0.5,
            react_ms=0.0,
            verify_ms=0.0,
            detail="Planned",
        )
    )
    rec.end(status="done", summary="Finished", turns=1)

    latest = latest_run_file(tmp_path)
    assert latest == rec.path
    events = load_run_events(rec.path)
    assert [e["event"] for e in events] == ["run_start", "step", "run_end"]
    assert "sk-secret1234567890abcdef" not in rec.path.read_text(encoding="utf-8")

    table = format_replay_table(rec.path)
    assert "1.1" in table
    assert "Finished" in table
    assert "29.0" in table
