"""Phase 4 production tests: coordinates, config persistence, fail-fast abort, cancellation, UI & voice."""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path
from typing import AsyncIterator, Sequence

import httpx
from PIL import Image

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from windfall.brain.loop import BrainConfig, BrainLoop  # noqa: E402
from windfall.brain.prompt import build_turn_prompt  # noqa: E402
from windfall.capture.capturer import ScreenCapturer  # noqa: E402
from windfall.core.commands import parse_command  # noqa: E402
from windfall.core.config import (  # noqa: E402
    WindfallConfig,
    check_base_url,
    load_config,
    save_config,
)
from windfall.core.coords import CoordinateTransform  # noqa: E402
from windfall.core.telemetry import RunRecorder  # noqa: E402
from windfall.core.types import DisplayGeometry, ElementNode, Frame, WindowInfo  # noqa: E402
from windfall.decide.base import step_done_question  # noqa: E402
from windfall.decide.heuristic import HeuristicDecider  # noqa: E402
from windfall.os_win.backend import DryRunBackend, WindowsOSBackend  # noqa: E402
from windfall.providers.base import Message, StreamTiming  # noqa: E402
from windfall.providers.discovery import probe_provider_endpoint  # noqa: E402
from windfall.providers.fake import FakeProvider  # noqa: E402
from windfall.safety.gate import SafetyGate  # noqa: E402
from windfall.safety.killswitch import KillSwitch  # noqa: E402
from windfall.ui.overlay import CompanionOverlay, visual_for_command  # noqa: E402
from windfall.ui.popover import CommandPopover  # noqa: E402
from windfall.ui.settings import SettingsDialog  # noqa: E402
from windfall.ui.telemetry_dialog import TelemetryDialog  # noqa: E402
from windfall.ui.voice_worker import VoiceCaptureWorker  # noqa: E402
from windfall.voice.stt import FakeSTT  # noqa: E402


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_coordinate_transform_1080p_and_secondary_monitor() -> None:
    # 1920x1080 primary display downscaled to 1280x720 vision frame (1.5x ratio)
    frame = Frame(
        jpeg=b"x",
        width=1280,
        height=720,
        timestamp=0.0,
        meta={"display_x": 0, "display_y": 0, "source_width": 1920, "source_height": 1080},
    )
    xform = CoordinateTransform.from_frame(frame)
    assert not xform.is_identity
    assert xform.frame_to_screen(640, 360) == (960, 540)
    assert xform.screen_to_frame(960, 540) == (640, 360)

    cmd = parse_command("click 640 360")
    assert cmd is not None
    scaled = xform.scale_command_to_screen(cmd)
    assert scaled.args["x"] == 960
    assert scaled.args["y"] == 540
    assert scaled.args["frame_coords"] == (640, 360)

    drag_cmd = parse_command("drag 100 100 640 360")
    assert drag_cmd is not None
    scaled_drag = xform.scale_command_to_screen(drag_cmd)
    assert (scaled_drag.args["x1"], scaled_drag.args["y1"]) == (150, 150)
    assert (scaled_drag.args["x2"], scaled_drag.args["y2"]) == (960, 540)

    # Secondary negative-offset monitor (-2560, 0, 2560x1440 -> 1280x720)
    sec = CoordinateTransform(
        frame_width=1280,
        frame_height=720,
        display_x=-2560,
        display_y=0,
        source_width=2560,
        source_height=1440,
    )
    assert sec.frame_to_screen(640, 360) == (-1280, 720)

    # Prompt UIA table scales physical element rect into frame pixel coordinates
    el = ElementNode(id=1, role="button", name="Equals", x=960, y=540, width=90, height=60)
    prompt = build_turn_prompt(
        "Click Equals",
        turn=1,
        elements=[el],
        history=[],
        frame_size=(1280, 720),
        transform=xform,
    )
    assert "rect=(640,360,60,40)" in prompt


def test_save_and_load_config_roundtrip_and_lan_http_guard(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.toml"
    cfg = WindfallConfig(
        mode="background",
        provider="lmstudio:qwen/qwen3.5-9b",
        decider="heuristic",
        stt="faster-whisper:tiny",
        confirmations=False,
        risk_threshold=5,
        auto_run_voice=False,
        auto_dock_on_run=True,
        allow_lan_http=True,
        data_dir=tmp_path,
        base_urls={"lmstudio": "http://192.168.1.12:1234/v1"},
    )
    written = save_config(cfg, cfg_file)
    assert written == cfg_file
    raw_toml = cfg_file.read_text(encoding="utf-8")
    assert "api_key" not in raw_toml.lower()
    assert "192.168.1.12" in raw_toml

    loaded = load_config(config_path=cfg_file, cwd=tmp_path)
    assert loaded.mode == "background"
    assert loaded.provider == "lmstudio:qwen/qwen3.5-9b"
    assert loaded.stt == "faster-whisper:tiny"
    assert loaded.confirmations is False
    assert loaded.auto_run_voice is False
    assert loaded.allow_lan_http is True
    assert loaded.base_url("lmstudio") == "http://192.168.1.12:1234/v1"

    # Public Internet HTTP is still strictly blocked even when allow_lan_http=True
    try:
        check_base_url("lmstudio", "http://8.8.8.8:1234/v1", allow_lan_http=True)
        raise AssertionError("Expected public cleartext HTTP to be rejected")
    except ValueError:
        pass


async def test_brain_loop_aborts_stale_lines_after_mid_turn_failure() -> None:
    # Step 1.1 references non-existent #99 -> must NOT execute 1.2 click or 1.3 done!
    prov = FakeProvider(
        "fail-fast",
        turns=[
            ["press #99\n", "click 100 100\n", 'done "Prematurely done"\n'],
            ['open "Calculator"\n', 'done "Recovered on turn 2"\n'],
        ],
    )
    display = DisplayGeometry(display_id=1, x=0, y=0, width=1920, height=1080, is_primary=True)
    capturer = ScreenCapturer(
        grabber=lambda _r: Image.new("RGB", (1920, 1080), (15, 25, 35)),
        display_lister=lambda: [display],
    )
    backend = DryRunBackend()
    loop = BrainLoop(
        provider=prov,
        backend=backend,
        safety_gate=SafetyGate(),
        killswitch=KillSwitch(),
        capturer=capturer,
        config=BrainConfig(mode="dry-run", max_turns=3),
    )
    res = await loop.run("Open Calculator safely")
    assert res.status == "done"
    assert res.turns == 2
    assert res.summary == "Recovered on turn 2"
    assert [c.verb for c in backend.executed] == ["open", "done"]


class _HangingProvider:
    name = "hanging:local"
    supports_images = True
    is_scripted = False

    def __init__(self) -> None:
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: Sequence[Message],
        *,
        images: Sequence[Frame] = (),
        max_tokens: int = 600,
    ) -> AsyncIterator[str]:
        await asyncio.sleep(30.0)
        yield 'done "unreachable"\n'


async def test_brain_loop_cancels_instantly_during_slow_inference() -> None:
    display = DisplayGeometry(display_id=1, x=0, y=0, width=640, height=480, is_primary=True)
    capturer = ScreenCapturer(
        grabber=lambda _r: Image.new("RGB", (640, 480), (10, 10, 10)),
        display_lister=lambda: [display],
    )
    ks = KillSwitch()
    loop = BrainLoop(
        provider=_HangingProvider(),
        backend=DryRunBackend(),
        safety_gate=SafetyGate(),
        killswitch=ks,
        capturer=capturer,
        config=BrainConfig(mode="dry-run", max_turns=2),
    )
    t0 = time.monotonic()
    task = asyncio.create_task(loop.run("slow inference"))
    await asyncio.sleep(0.05)
    ks.trigger("Instant user stop")
    task.cancel()
    res = await task
    elapsed = time.monotonic() - t0
    assert elapsed < 0.6
    assert res.status == "stopped"
    assert "Instant user stop" in res.summary


def test_open_allowed_in_background_mode_with_window_readiness_poll() -> None:
    launched: list[str] = []
    windows: list[WindowInfo] = []

    def _fake_launch(app_cmd: str) -> None:
        launched.append(app_cmd)
        windows.append(
            WindowInfo(
                hwnd=777,
                pid=4321,
                process_name="CalculatorApp.exe",
                title="Calculator",
                x=100,
                y=100,
                width=400,
                height=500,
            )
        )

    backend = WindowsOSBackend(
        KillSwitch(),
        app_launcher=_fake_launch,
        launch_wait_s=0.5,
        window_lister=lambda: list(windows),
    )
    open_cmd = parse_command('open "Calculator"')
    assert open_cmd is not None
    res_open = backend.execute(open_cmd, mode="background")
    assert res_open.ok is True
    assert res_open.via == "open"
    assert launched == ["calc"]
    assert "Calculator" in res_open.detail

    # Raw coordinate clicks are still blocked in background mode
    click_cmd = parse_command("click 200 200")
    assert click_cmd is not None
    res_click = backend.execute(click_cmd, mode="background")
    assert res_click.ok is False


async def test_heuristic_decider_rejects_failed_step_done_and_discovery_probe() -> None:
    dec = HeuristicDecider()
    bad = await dec.decide([step_done_question()], text="Failed to open target: access denied")
    good = await dec.decide([step_done_question()], text="Computed 25 x 48 = 1200 in Calculator")
    assert bad[0].probability is not None and bad[0].probability < 0.5
    assert good[0].probability is not None and good[0].probability >= 0.8

    def _mock_models(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "qwen/qwen3.5-9b"}]})

    probe = await probe_provider_endpoint(
        "lmstudio",
        WindfallConfig(),
        transport=httpx.MockTransport(_mock_models),
    )
    assert probe.ok is True
    assert probe.models == ["qwen/qwen3.5-9b"]


def test_single_escape_clears_overlay_while_double_escape_latches_killswitch() -> None:
    _qapp()
    ks = KillSwitch(window_s=1.0)
    overlay = CompanionOverlay()
    ks.add_single_escape_listener(overlay.clear_annotations)

    point_cmd = parse_command('point 500 300 "Click Start"')
    say_cmd = parse_command('say "Guiding user"')
    assert point_cmd is not None and say_cmd is not None

    ann, _ = visual_for_command(point_cmd, None, "guide")
    _, cap = visual_for_command(say_cmd, None, "guide")
    assert ann is not None and cap == "Guiding user"
    overlay.add_annotation(ann)
    overlay.show_caption(cap)
    assert len(overlay.annotations) == 1
    assert overlay.caption == "Guiding user"

    # First Esc clears annotations & caption without tripping emergency stop
    assert ks.on_escape(10.0) is False
    assert ks.stopped is False
    assert overlay.annotations == []
    assert overlay.caption == ""

    # Second Esc within 1.0s latches emergency stop
    assert ks.on_escape(10.35) is True
    assert ks.stopped is True


def test_redesigned_ui_onboarding_telemetry_settings_and_voice_worker(tmp_path: Path) -> None:
    _qapp()
    pop_live = CommandPopover(initial_mode="background", provider_name="lmstudio:qwen/qwen3.5-9b")
    assert pop_live.current_mode() == "background"
    pop = CommandPopover(initial_mode="dry-run", provider_name="fake:demo")
    connected: list[str] = []
    tours: list[bool] = []
    pop.connect_detected_requested.connect(connected.append)
    pop.tour_requested.connect(lambda: tours.append(True))

    pop.show_detected_model("lmstudio:qwen/qwen3.5-9b", "LM Studio · qwen/qwen3.5-9b")
    assert not pop.onboarding_banner.isHidden()
    pop.connect_detected_btn.click()
    assert connected == ["lmstudio:qwen/qwen3.5-9b"]

    pop.tour_chip.click()
    assert tours == [True]
    assert pop.current_mode() == "guide"

    # Settings persistence via save_config_fn
    cfg = WindfallConfig(data_dir=tmp_path)
    cfg_path = tmp_path / "config.toml"
    dlg = SettingsDialog(
        cfg,
        set_secret_fn=lambda _v, _s: None,
        delete_secret_fn=lambda _v: False,
        list_vendors_fn=lambda _c=None: [],
        save_config_fn=lambda c: save_config(c, cfg_path),
    )
    dlg.provider_edit.setText("lmstudio:qwen/qwen3.5-9b")
    dlg.lan_http_cb.setChecked(True)
    dlg.base_url_edit.setText("http://192.168.1.12:1234/v1")
    dlg._on_apply()
    assert cfg_path.is_file()
    reloaded = load_config(config_path=cfg_path, cwd=tmp_path)
    assert reloaded.provider == "lmstudio:qwen/qwen3.5-9b"
    assert reloaded.base_url("lmstudio") == "http://192.168.1.12:1234/v1"

    # 6-Clock Telemetry Dialog loads recorded JSONL
    rec = RunRecorder(tmp_path)
    rec.start(goal="Demo telemetry", mode="dry-run", provider="fake:demo", decider="heuristic")
    rec.end(status="done", summary="All clocks recorded", turns=1)
    assert rec.path is not None
    tel_dlg = TelemetryDialog(rec.path)
    assert tel_dlg.table.columnCount() == 10

    # VoiceCaptureWorker offline test with fake recorder + FakeSTT
    class _FakeRecorder:
        sample_rate = 16000

        def start(self, _loop) -> None:
            pass

        def stop(self) -> None:
            pass

        async def chunks(self):
            loud = (b"\x00\x10") * 1600
            quiet = (b"\x00\x00") * 1600
            yield loud, 16000
            yield quiet, 16000

    transcripts: list[str] = []
    vw = VoiceCaptureWorker(
        cfg,
        recorder_factory=_FakeRecorder,  # type: ignore[arg-type]
        stt_factory=lambda _spec, _cfg: FakeSTT(("open calculator",)),
        auto_stop_silence_s=0.0,
    )
    vw.transcript_ready.connect(transcripts.append)
    vw.run()
    assert transcripts == ["open calculator"]
