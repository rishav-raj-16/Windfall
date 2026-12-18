"""Windfall CLI entrypoint: doctor | inspect | run | replay | mcp | ui | keys."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from pathlib import Path
from typing import Sequence

from . import __version__
from .brain.loop import BrainConfig, BrainLoop
from .capture.capturer import ScreenCapturer
from .core.commands import ActionCommand, CommandError, describe_command, parse_command
from .core.config import load_config
from .core.secrets import KNOWN_VENDORS, delete_secret, list_stored_vendors, set_secret
from .core.telemetry import ActionTiming, format_replay_table, latest_run_file
from .core.types import VALID_MODES
from .decide import get_decider
from .decide.base import risk_question
from .mcp_server.server import WindfallRuntime, build_mcp_server
from .os_win.backend import WindowsOSBackend
from .os_win.displays import list_displays, virtual_screen_bounds
from .os_win.dpi import ensure_dpi_aware, is_process_elevated
from .os_win.hooks import GlobalInputMonitor
from .os_win.uia import UIAInspector
from .os_win.winlist import foreground_window, list_windows
from .providers import ProviderError, get_provider
from .safety.gate import SafetyGate, Verdict
from .safety.killswitch import KillSwitch
from .ui import is_ui_available, launch_ui
from .voice import VoicePipeline, get_stt, is_mic_available


def _cmd_doctor() -> int:
    cfg = load_config()
    print(f"Windfall {__version__} - Windows Diagnostics")
    print(f"Python: {sys.version.split()[0]} ({sys.platform})")

    dpi_ok = ensure_dpi_aware()
    print(f"DPI Awareness (PER_MONITOR_AWARE_V2): {'ok' if dpi_ok else 'unavailable'}")

    elevated = is_process_elevated()
    print(
        f"Elevation / UIPI: {'Administrator' if elevated else 'Standard user'} "
        "(elevated target windows require running Windfall as Administrator)"
    )

    try:
        displays = list_displays()
        vx, vy, vw, vh = virtual_screen_bounds()
        print(f"Displays ({len(displays)}, virtual {vw}x{vh} at {vx},{vy}):")
        for d in displays:
            tag = " [primary]" if d.is_primary else ""
            print(f"  - Display {d.display_id}: {d.width}x{d.height} at ({d.x}, {d.y}){tag}")
    except Exception as exc:
        print(f"Displays: ERROR ({exc})")
        return 1

    uia = UIAInspector()
    uia_ok, uia_msg = uia.check_available()
    print(f"UI Automation: {'ok' if uia_ok else 'ERROR'} ({uia_msg})")

    try:
        import mss

        with mss.MSS() as sct:
            mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
            shot = sct.grab(mon)
            print(f"Screen Capture (mss): ok ({shot.width}x{shot.height})")
    except Exception as exc:
        print(f"Screen Capture (mss): ERROR ({exc})")
        return 1

    try:
        import mcp  # noqa: F401

        print("MCP SDK: ok")
    except Exception as exc:
        print(f"MCP SDK: ERROR ({exc})")
        return 1

    ui_ok, ui_msg = is_ui_available()
    print(f"Desktop UI (PySide6): {'ok' if ui_ok else ui_msg}")

    mic_ok, mic_msg = is_mic_available()
    print(f"Voice Microphone: {'ok' if mic_ok else mic_msg}")
    try:
        import faster_whisper  # noqa: F401

        print("Local STT (faster-whisper): ok")
    except Exception:
        print("Local STT (faster-whisper): optional (pip install -e '.[voice]')")

    print(f"Default provider: {cfg.provider} | Decider: {cfg.decider}")
    print(f"Runs directory: {cfg.runs_dir}")
    sources = cfg.detected_key_sources()
    src_summary = ", ".join(
        f"{vendor}={src if src else 'not set'}" for vendor, src in sources.items()
    )
    print(f"API key sources: {src_summary}")

    fg = foreground_window()
    if fg is not None:
        print(f"Foreground window: {fg.process_name} (PID {fg.pid}) - {fg.title!r}")
    return 0 if uia_ok else 1


def _cmd_inspect(process_name: str | None, max_elements: int, as_json: bool) -> int:
    ensure_dpi_aware()
    if process_name:
        wins = list_windows(process_name=process_name)
        if not wins:
            print(f"No visible window found for process {process_name!r}", file=sys.stderr)
            return 1
        win = wins[0]
    else:
        win = foreground_window()
        if win is None:
            print("No visible foreground window found", file=sys.stderr)
            return 1

    uia = UIAInspector()
    nodes = uia.inspect_window(win.hwnd, max_elements=max_elements)
    if as_json:
        print(
            json.dumps(
                {
                    "hwnd": win.hwnd,
                    "process": win.process_name,
                    "title": win.title,
                    "elements": [n.to_summary() for n in nodes],
                },
                indent=2,
            )
        )
        return 0

    print(f"Window: {win.process_name} (PID {win.pid}, HWND {win.hwnd}) - {win.title!r}")
    print(f"Found {len(nodes)} element(s):")
    for node in nodes:
        pw_tag = " [PASSWORD REDACTED]" if node.is_password else ""
        pats = f" [{', '.join(node.patterns)}]" if node.patterns else ""
        print(
            f"  #{node.id:<3} {node.role:<12} {node.name!r:<28} "
            f"@ ({node.x},{node.y} {node.width}x{node.height}){pats}{pw_tag}"
        )
    return 0


def _cmd_run_single(mode: str, command_text: str, confirmed: bool) -> int:
    cfg = load_config()
    ks = KillSwitch()
    gate = SafetyGate(confirmations=cfg.confirmations, risk_threshold=cfg.risk_threshold)
    backend = WindowsOSBackend(ks)

    monitor = GlobalInputMonitor(ks)
    if mode != "dry-run":
        monitor.start()

    try:
        cmd = parse_command(command_text)
        if cmd is None:
            print("Empty command.", file=sys.stderr)
            return 2
        verdict = asyncio.run(gate.authorize(cmd, mode=mode, confirmed=confirmed))  # type: ignore[arg-type]
        if verdict.decision == "deny":
            print(f"DENIED ({verdict.reason})", file=sys.stderr)
            return 1
        if verdict.decision == "confirm" and mode != "dry-run":
            print(f"CONFIRMATION REQUIRED: {verdict.reason} (pass --yes to approve)", file=sys.stderr)
            return 1
        result = backend.execute(cmd, mode=mode)  # type: ignore[arg-type]
        payload = {"ok": result.ok, "via": result.via, "detail": result.detail, "error": result.error}
        print(json.dumps(payload))
        return 0 if result.ok else 1
    except CommandError as exc:
        print(f"Command error: {exc}", file=sys.stderr)
        return 2
    finally:
        monitor.stop()
        backend.release_all()


def _cmd_run_goal(args: argparse.Namespace, goal_text: str) -> int:
    cfg = load_config()
    provider_spec = args.provider or cfg.provider
    decider_spec = args.decider or cfg.decider
    max_turns = args.max_turns or cfg.max_turns
    runs_dir = Path(args.runs_dir) if args.runs_dir else cfg.runs_dir

    ks = KillSwitch()
    try:
        provider = get_provider(provider_spec, cfg)
        decider = get_decider(decider_spec, cfg)
    except (ProviderError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    confirming = False

    async def _cli_confirm(cmd: ActionCommand, verdict: Verdict) -> bool:
        nonlocal confirming
        if args.yes:
            return True
        if not sys.stdin.isatty():
            return False
        confirming = True
        try:
            prompt = f"Confirm {describe_command(cmd)} (Risk {verdict.risk}/10: {verdict.reason})? [y/N]: "
            ans = await asyncio.to_thread(input, prompt)
            return ans.strip().lower() in {"y", "yes"}
        finally:
            confirming = False
            monitor.reset_mouse_anchor()

    async def _eval_risk(cmd: ActionCommand, target) -> int:
        desc = f"{cmd.raw}" + (f" target={target.name!r}" if target else "")
        ans = await decider.decide([risk_question()], text=desc)
        if ans and ans[0].score is not None:
            return int(round(ans[0].score))
        return 1

    gate = SafetyGate(
        confirmations=cfg.confirmations,
        risk_threshold=cfg.risk_threshold,
        risk_evaluator=_eval_risk,
        confirm_callback=_cli_confirm,
    )
    uia = UIAInspector()
    backend = WindowsOSBackend(ks, uia=uia, smooth_cursor=cfg.smooth_cursor)
    capturer = ScreenCapturer(max_edge=cfg.max_edge, jpeg_quality=cfg.jpeg_quality)

    def _on_takeover(source: str) -> None:
        if (
            cfg.pause_on_user_input
            and args.mode in {"auto", "drive"}
            and not confirming
            and source in {"mouse_down", "keyboard"}
        ):
            ks.trigger(f"Paused: user took over ({source})")

    monitor = GlobalInputMonitor(
        ks,
        on_user_takeover=_on_takeover if args.mode in {"auto", "drive"} else None,
    )
    if args.mode != "dry-run":
        monitor.start()

    def _print_step(timing: ActionTiming) -> None:
        status = "ok" if timing.ok else f"ERR: {timing.error}"
        print(f"[{timing.turn}.{timing.step}] {timing.command} -> {timing.via} ({status})")

    loop = BrainLoop(
        provider=provider,
        backend=backend,
        safety_gate=gate,
        killswitch=ks,
        capturer=capturer,
        decider=decider,
        uia=uia,
        runs_dir=runs_dir,
        config=BrainConfig(
            mode=args.mode,
            max_turns=max_turns,
            max_seconds=cfg.max_seconds,
            target_process=args.target_process,
        ),
        on_step=_print_step,
    )

    try:
        result = asyncio.run(loop.run(goal_text))
    finally:
        monitor.stop()
        backend.release_all()

    print(f"Status  : {result.status} ({result.turns} turn(s))")
    print(f"Summary : {result.summary}")
    if result.error:
        print(f"Error   : {result.error}", file=sys.stderr)
    if result.run_file:
        print(f"Run log : {result.run_file}")
    return 0 if result.status == "done" else 1


def _cmd_run(args: argparse.Namespace) -> int:
    if args.mode not in VALID_MODES:
        print(f"Invalid mode {args.mode!r}", file=sys.stderr)
        return 2
    if args.command is not None:
        return _cmd_run_single(args.mode, args.command, args.yes)
    if args.voice_file is not None:
        cfg = load_config()
        wav_path = Path(args.voice_file)
        if not wav_path.is_file():
            print(f"Voice file not found: {wav_path}", file=sys.stderr)
            return 2
        try:
            stt = get_stt(args.stt or "faster-whisper:base", cfg)
            pipeline = VoicePipeline(stt)
            transcript = asyncio.run(pipeline.transcribe_wav_file(wav_path))
        except Exception as exc:
            print(f"STT error: {exc}", file=sys.stderr)
            return 1
        if not transcript:
            print("No speech transcribed from audio file.", file=sys.stderr)
            return 1
        print(f"Transcribed: {transcript!r}")
        return _cmd_run_goal(args, transcript)
    return _cmd_run_goal(args, args.text)


def _cmd_replay(run_file: str | None, runs_dir: str | None) -> int:
    cfg = load_config()
    target: Path | None
    if run_file:
        target = Path(run_file)
    else:
        search_dir = Path(runs_dir) if runs_dir else cfg.runs_dir
        assert search_dir is not None
        target = latest_run_file(search_dir)

    if target is None or not target.is_file():
        print("No recorded runs found.", file=sys.stderr)
        return 1
    print(format_replay_table(target))
    return 0


def _cmd_keys(args: argparse.Namespace) -> int:
    if args.keys_action == "list":
        stored = list_stored_vendors(KNOWN_VENDORS)
        if not stored:
            print("No Windfall API keys stored in Windows Credential Manager.")
        else:
            print("Stored vendors in Windows Credential Manager:")
            for v in stored:
                print(f"  - {v}")
        return 0
    if args.keys_action == "set":
        secret = getpass.getpass(f"Enter API key for {args.vendor}: ")
        if not secret.strip():
            print("Cancelled: empty key.", file=sys.stderr)
            return 2
        set_secret(args.vendor, secret)
        print(f"Saved key for {args.vendor!r} in Windows Credential Manager.")
        return 0
    if args.keys_action == "delete":
        removed = delete_secret(args.vendor)
        if removed:
            print(f"Deleted key for {args.vendor!r} from Windows Credential Manager.")
        else:
            print(f"No stored key found for {args.vendor!r}.")
        return 0
    return 2


def _cmd_ui() -> int:
    try:
        return launch_ui(load_config())
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _cmd_mcp(http: bool, host: str, port: int, mode: str) -> int:
    cfg = load_config()
    if mode not in VALID_MODES:
        print(f"Invalid mode {mode!r}", file=sys.stderr)
        return 2
    cfg.mode = mode  # type: ignore[assignment]
    runtime = WindfallRuntime(config=cfg)
    monitor = GlobalInputMonitor(runtime.killswitch)
    monitor.start()
    try:
        server = build_mcp_server(runtime, http=http)
        if http:
            server.run(transport="streamable-http", host=host, port=port, stateless_http=True)
        else:
            server.run(transport="stdio")
        return 0
    finally:
        monitor.stop()
        runtime.backend.release_all()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="windfall", description="Windfall Windows desktop agent")
    parser.add_argument("--version", action="version", version=f"windfall {__version__}")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    sub.add_parser("doctor", help="Check Windows DPI, displays, UIA, screen capture, UI, and API keys")
    sub.add_parser("ui", help="Launch the Windfall PySide6 system tray and overlay app")

    inspect_p = sub.add_parser("inspect", help="Inspect UI Automation elements of a window")
    inspect_p.add_argument("--process", default=None, help="Process name (default: foreground window)")
    inspect_p.add_argument("--max-elements", type=int, default=60, help="Maximum elements to return")
    inspect_p.add_argument("--json", action="store_true", help="Print JSON output")

    run_p = sub.add_parser("run", help="Run a command (--command), goal (--text), or WAV (--voice-file)")
    run_p.add_argument("--mode", default="auto", choices=sorted(VALID_MODES))
    group = run_p.add_mutually_exclusive_group(required=True)
    group.add_argument("--command", default=None, help="Single Windfall command line to execute")
    group.add_argument("--text", default=None, help="Natural-language goal for the autonomous BrainLoop")
    group.add_argument("--voice-file", default=None, help="WAV file to transcribe and execute")
    run_p.add_argument("--stt", default=None, help="STT backend (faster-whisper:base, whisper-local, fake)")
    run_p.add_argument("--yes", action="store_true", help="Confirm single-command actions requiring approval")
    run_p.add_argument(
        "--provider",
        default=None,
        help="Planner spec (e.g. fake:demo, gemini:..., lmstudio:...)",
    )
    run_p.add_argument("--decider", default=None, help="Decider spec (heuristic or structured:<provider>)")
    run_p.add_argument("--max-turns", type=int, default=None, help="Maximum planning turns")
    run_p.add_argument("--target-process", default=None, help="Bind Private mode capture to this process")
    run_p.add_argument("--runs-dir", default=None, help="Override directory for JSONL run logs")

    replay_p = sub.add_parser("replay", help="Print the 6-clock timing table of the latest or given run")
    replay_p.add_argument("run_file", nargs="?", default=None, help="Path to a recorded .jsonl run log")
    replay_p.add_argument("--runs-dir", default=None, help="Directory to search for the latest run")

    keys_p = sub.add_parser("keys", help="Manage API keys in Windows Credential Manager")
    keys_sub = keys_p.add_subparsers(dest="keys_action", required=True)
    keys_sub.add_parser("list", help="List vendors stored in Credential Manager")
    keys_set = keys_sub.add_parser("set", help="Store an API key in Credential Manager")
    keys_set.add_argument("vendor", help="Vendor name (gemini, openai, anthropic, openrouter)")
    keys_del = keys_sub.add_parser("delete", help="Remove an API key from Credential Manager")
    keys_del.add_argument("vendor", help="Vendor name to remove")

    mcp_p = sub.add_parser("mcp", help="Start the Windfall MCP server")
    mcp_p.add_argument("--http", action="store_true", help="Serve authenticated loopback streamable HTTP")
    mcp_p.add_argument("--host", default="127.0.0.1")
    mcp_p.add_argument("--port", type=int, default=8766)
    mcp_p.add_argument("--mode", default="auto", choices=sorted(VALID_MODES))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    if args.subcommand == "doctor":
        return _cmd_doctor()
    if args.subcommand == "ui":
        return _cmd_ui()
    if args.subcommand == "inspect":
        return _cmd_inspect(args.process, args.max_elements, args.json)
    if args.subcommand == "run":
        return _cmd_run(args)
    if args.subcommand == "replay":
        return _cmd_replay(args.run_file, args.runs_dir)
    if args.subcommand == "keys":
        return _cmd_keys(args)
    if args.subcommand == "mcp":
        return _cmd_mcp(args.http, args.host, args.port, args.mode)
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
