"""Production engine tests: coordinates, UWP windows, hybrid fallback, named targets, events & voice."""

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

from windfall.brain.events import AgentEvent, AgentEventBus  # noqa: E402
from windfall.brain.loop import BrainConfig, BrainLoop  # noqa: E402
from windfall.brain.prompt import build_system_prompt, build_turn_prompt, format_element_table  # noqa: E402
from windfall.capture.capturer import ScreenCapturer  # noqa: E402
from windfall.core.commands import parse_command  # noqa: E402
from windfall.core.config import (  # noqa: E402
    WindfallConfig,
    check_base_url,
    load_config,
    save_config,
)
from windfall.core.coords import CoordinateTransform  # noqa: E402
from windfall.core.types import DisplayGeometry, ElementNode, ExecResult, Frame, WindowInfo  # noqa: E402
from windfall.decide.base import step_done_question  # noqa: E402
from windfall.decide.heuristic import HeuristicDecider  # noqa: E402
from windfall.os_win.backend import DryRunBackend, WindowsOSBackend  # noqa: E402
from windfall.os_win.winlist import _is_shell_chrome, find_app_window  # noqa: E402
from windfall.providers.base import Message, StreamTiming  # noqa: E402
from windfall.providers.discovery import probe_provider_endpoint  # noqa: E402
from windfall.providers.fake import FakeProvider  # noqa: E402
from windfall.providers.openai_compat import OpenAICompatProvider  # noqa: E402
from windfall.safety.gate import SafetyGate  # noqa: E402
from windfall.safety.killswitch import KillSwitch  # noqa: E402
from windfall.ui.overlay import CompanionOverlay, visual_for_command  # noqa: E402
from windfall.ui.popover import CommandPopover  # noqa: E402
from windfall.ui.settings import SettingsDialog  # noqa: E402
from windfall.ui.voice_worker import VoiceCaptureWorker, is_noise_hallucination  # noqa: E402
from windfall.voice.stt import FakeSTT  # noqa: E402


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])  # type: ignore[return-value]


def test_coordinate_transform_1080p_and_secondary_monitor() -> None:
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

    sec = CoordinateTransform(
        frame_width=1280,
        frame_height=720,
        display_x=-2560,
        display_y=0,
        source_width=2560,
        source_height=1440,
    )
    assert sec.frame_to_screen(640, 360) == (-1280, 720)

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


def test_save_and_load_config_purges_fake_and_guards_lan_http(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("WINDFALL_PROVIDER", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setattr("windfall.core.config.get_secret", lambda _vendor: None)

    cfg_file = tmp_path / "config.toml"
    cfg = WindfallConfig(
        mode="auto",
        provider="gemini:gemini-2.5-flash",
        stt="faster-whisper:tiny",
        confirmations=True,
        smooth_cursor=True,
        allow_lan_http=True,
        data_dir=tmp_path,
        base_urls={"lmstudio": "http://192.168.1.12:1234/v1"},
    )
    save_config(cfg, cfg_file)
    loaded = load_config(config_path=cfg_file, cwd=tmp_path)
    assert loaded.mode == "auto"
    assert loaded.provider == "gemini:gemini-4-helium"
    assert loaded.smooth_cursor is True
    assert loaded.base_url("lmstudio") == "http://192.168.1.12:1234/v1"

    # Legacy fake:demo persisted in an old config.toml is purged automatically
    legacy = tmp_path / "legacy.toml"
    legacy.write_text('provider = "fake:demo"\nmode = "auto"\n', encoding="utf-8")
    purged = load_config(config_path=legacy, cwd=tmp_path)
    assert purged.provider == ""
    assert purged.is_provider_configured() is False

    try:
        check_base_url("lmstudio", "http://8.8.8.8:1234/v1", allow_lan_http=True)
        raise AssertionError("Expected public cleartext HTTP to be rejected")
    except ValueError:
        pass


def test_named_element_targeting_and_mismatched_id_rescue() -> None:
    elements = {
        1: ElementNode(id=1, role="window", name="Calculator", patterns=("Value",)),
        11: ElementNode(id=11, role="text", name="Display is 1,200", automation_id="CalculatorResults"),
        33: ElementNode(id=33, role="button", name="Multiply by", patterns=("Invoke",)),
        36: ElementNode(id=36, role="button", name="Equals", patterns=("Invoke",)),
        38: ElementNode(id=38, role="button", name="One", patterns=("Invoke",)),
    }

    # Direct named button clicks and symbol aliases
    c_name = parse_command('click "Equals"', elements=elements)
    assert c_name is not None and c_name.verb == "el_press" and c_name.args["element_id"] == 36

    c_sym = parse_command('click "*"', elements=elements)
    assert c_sym is not None and c_sym.verb == "el_press" and c_sym.args["element_id"] == 33

    # Rescue when model guesses #1 (TitleBar) while writing label "1" -> resolves to #38 ('One')
    c_rescued = parse_command('click #1 "1"', elements=elements)
    assert c_rescued is not None and c_rescued.verb == "el_press" and c_rescued.args["element_id"] == 38

    # Window focus command when name is an application window rather than an element
    c_focus = parse_command('focus "Notepad"', elements=elements)
    assert c_focus is not None and c_focus.verb == "focus_window" and c_focus.args["window"] == "Notepad"

    # Prompt surfaces active window and Calculator readout
    calc_win = WindowInfo(
        hwnd=55,
        pid=100,
        process_name="ApplicationFrameHost.exe",
        title="Calculator",
        x=0,
        y=0,
        width=400,
        height=600,
    )
    turn_txt = build_turn_prompt(
        "Read result",
        turn=2,
        elements=list(elements.values()),
        history=[],
        frame_size=(1280, 720),
        active_window=calc_win,
        open_windows=[calc_win],
    )
    assert "Active Window: Calculator" in turn_txt
    assert "Display is 1,200" in turn_txt


def test_uwp_window_matching_and_hybrid_sendinput_fallback() -> None:
    taskbar = WindowInfo(
        hwnd=1,
        pid=1,
        process_name="explorer.exe",
        title="",
        x=0,
        y=1020,
        width=1920,
        height=60,
    )
    uwp_calc = WindowInfo(
        hwnd=3,
        pid=2,
        process_name="ApplicationFrameHost.exe",
        title="Calculator",
        x=58,
        y=0,
        width=402,
        height=667,
    )
    assert _is_shell_chrome(taskbar) is True
    assert find_app_window("Calculator", windows=[taskbar, uwp_calc]) == uwp_calc
    assert find_app_window("calc", windows=[taskbar, uwp_calc]) == uwp_calc

    # Hybrid fallback: when UIA lacks ValuePattern/InvokePattern, auto mode clicks/types via SendInput
    class _StubUIA:
        def act_on_element(self, _hwnd, _el, _action, text=None):
            return ExecResult(ok=False, via="uia", error="Lacks UIA pattern")

    clicked: list[tuple[int, int]] = []
    typed: list[str] = []

    class _StubInput:
        smooth = False

        def click(self, x: int, y: int, button: str = "left", clicks: int = 1) -> None:
            clicked.append((x, y))

        def type_text(self, text: str) -> None:
            typed.append(text)

        def release_all(self) -> tuple[str, ...]:
            return ()

    backend = WindowsOSBackend(
        KillSwitch(),
        uia=_StubUIA(),  # type: ignore[arg-type]
        input_exec=_StubInput(),  # type: ignore[arg-type]
    )
    box_el = ElementNode(id=5, role="edit", name="Editor", x=100, y=200, width=80, height=40)
    cmd_press = parse_command("click #5", elements={5: box_el})
    cmd_type = parse_command('type #5 "hello"', elements={5: box_el})
    assert cmd_press is not None and cmd_type is not None

    r1 = backend.execute(cmd_press, mode="auto")
    assert r1.ok and r1.via == "hybrid-click"
    assert clicked[-1] == (140, 220)

    r2 = backend.execute(cmd_type, mode="auto")
    assert r2.ok and r2.via == "hybrid-type"
    assert typed == ["hello"]


async def test_qwen3_local_provider_disables_thinking_tokens() -> None:
    captured_bodies: list[bytes] = []

    def _handler(req: httpx.Request) -> httpx.Response:
        captured_bodies.append(req.content)
        sse = b'data: {"choices":[{"delta":{"content":"done \\"ok\\"\\n"}}]}\n\ndata: [DONE]\n\n'
        return httpx.Response(200, content=sse, headers={"content-type": "text/event-stream"})

    prov = OpenAICompatProvider(
        "lmstudio",
        "qwen/qwen3.5-9b",
        base_url="http://127.0.0.1:1234/v1",
        transport=httpx.MockTransport(_handler),
    )
    chunks = [c async for c in prov.stream([Message("user", "hi")])]
    assert "".join(chunks).strip() == 'done "ok"'
    assert b"enable_thinking" in captured_bodies[0]


async def test_brain_loop_aborts_stale_lines_after_mid_turn_failure() -> None:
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
        config=BrainConfig(mode="auto", max_turns=2),
    )
    t0 = time.monotonic()
    task = asyncio.create_task(loop.run("slow inference"))
    await asyncio.sleep(0.05)
    ks.trigger("Instant user stop")
    task.cancel()
    res = await task
    assert (time.monotonic() - t0) < 0.6
    assert res.status == "stopped"


async def test_heuristic_decider_and_discovery_probe() -> None:
    dec = HeuristicDecider()
    bad = await dec.decide([step_done_question()], text="Failed to open target: access denied")
    good = await dec.decide([step_done_question()], text="Computed 12% of 1,233,589 = 148,030.68")
    assert bad[0].probability is not None and bad[0].probability < 0.5
    assert good[0].probability is not None and good[0].probability >= 0.8

    def _mock_models(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "qwen/qwen3.5-9b"}]})

    probe = await probe_provider_endpoint(
        "lmstudio",
        WindfallConfig(),
        transport=httpx.MockTransport(_mock_models),
    )
    assert probe.ok is True
    assert probe.models == ["qwen/qwen3.5-9b"]


async def test_mid_task_followup_chaining_extends_running_goal() -> None:
    prov = FakeProvider(
        "steam-chain",
        turns=[
            ['say "Launching Steam"\n', 'done "Opened Steam"\n'],
            ['say "Opening Library and Cyberpunk"\n', 'done "Launched Cyberpunk"\n'],
        ],
    )
    display = DisplayGeometry(display_id=1, x=0, y=0, width=1280, height=720, is_primary=True)
    capturer = ScreenCapturer(
        grabber=lambda _r: Image.new("RGB", (1280, 720), (12, 18, 28)),
        display_lister=lambda: [display],
    )

    loop_ref: list[BrainLoop] = []

    def _inject_followup_on_first_step(t) -> None:
        if t.turn == 1 and t.step == 1:
            loop_ref[0].add_followup("go to Library and play Cyberpunk")

    loop = BrainLoop(
        provider=prov,
        backend=DryRunBackend(),
        safety_gate=SafetyGate(),
        killswitch=KillSwitch(),
        capturer=capturer,
        config=BrainConfig(mode="dry-run", max_turns=3),
        on_step=_inject_followup_on_first_step,
    )
    loop_ref.append(loop)
    res = await loop.run("Open Steam")
    assert res.status == "done"
    assert res.turns == 2
    assert res.summary == "Launched Cyberpunk"
    assert "go to Library and play Cyberpunk" in prov.recorded_messages[1][1].content


def test_whisper_noise_hallucination_filter() -> None:
    assert is_noise_hallucination("Thank you.") is True
    assert is_noise_hallucination("Thanks for watching!") is True
    assert is_noise_hallucination("  . ") is True
    assert is_noise_hallucination("00") is True
    assert is_noise_hallucination("1.5% 2.5% 2.5%") is True
    assert is_noise_hallucination("[NO_SPEECH]") is True
    assert is_noise_hallucination("Listen") is True
    assert is_noise_hallucination("stop") is False
    assert is_noise_hallucination("what can you do for me") is False
    assert is_noise_hallucination("open steam and play cyberpunk") is False


def test_conversational_guardrails_vad_reset_and_nvidia_provider(monkeypatch) -> None:
    from windfall.brain.prompt import build_system_prompt
    from windfall.providers import get_provider
    from windfall.voice.vad import EnergyVAD

    sys_prompt = build_system_prompt(mode="auto", max_turns=10)
    assert "CONVERSATION & QUESTIONS (ZERO ACTIONS)" in sys_prompt
    assert "NEVER TYPE REPLIES INTO ON-SCREEN APPS" in sys_prompt
    assert "UNCLEAR OR NOISY INPUT (DO NOTHING)" in sys_prompt

    vad = EnergyVAD(sample_rate=16000, rms_threshold=0.02, min_speech_s=0.3)
    loud_chunk = (b"\x00\x20" * 1600)
    evs = vad.feed(loud_chunk)
    assert any(e.kind == "start" for e in evs)
    vad.reset()
    assert vad.flush() == []

    monkeypatch.setenv("NVIDIA_API_KEY", "nvapi-test-123456")
    cfg = WindfallConfig(provider="nvidia:meta/llama-3.2-90b-vision-instruct")
    assert cfg.is_provider_configured() is True
    assert cfg.base_url("nvidia") == "https://integrate.api.nvidia.com/v1"
    prov = get_provider(cfg.provider, cfg)
    assert prov.name == "nvidia:meta/llama-3.2-90b-vision-instruct"


def test_handsfree_voice_never_freezes_on_recognizing_and_vad_caps_max_duration(monkeypatch) -> None:
    from windfall.ui.app import WindfallTrayApp
    from windfall.ui.voice_worker import ContinuousVoiceWorker
    from windfall.voice.stt import FakeSTT
    from windfall.voice.vad import EnergyVAD

    # 1. EnergyVAD forces an 'end' flush at max_speech_s even if continuous room noise never pauses
    vad = EnergyVAD(sample_rate=16000, rms_threshold=0.02, min_speech_s=0.3, max_speech_s=1.5)
    loud_100ms = b"\x00\x20" * 1600  # 0.1s at 16 kHz
    all_events = []
    for _ in range(18):
        all_events.extend(vad.feed(loud_100ms))
    assert any(ev.kind == "end" for ev in all_events)

    # 2. ContinuousVoiceWorker emits utterance_discarded on [NO_SPEECH] / noise so UI recovers
    cfg = WindfallConfig(provider="gemini:gemini-4-helium")
    worker = ContinuousVoiceWorker(cfg, stt_factory=lambda _s, _c: FakeSTT(["00"]))
    discarded: list[bool] = []
    worker.utterance_discarded.connect(lambda: discarded.append(True))
    worker._handle_utterance(loud_100ms * 5, 16000)
    assert discarded == [True]

    # 3. WindfallTrayApp exits 'Recognizing...' back to 'Listening' when an utterance is discarded
    app = _qapp()
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaSyTestHandsfreeKey")
    tray = WindfallTrayApp(app, cfg)
    try:
        tray.popover.live_mic_btn.blockSignals(True)
        tray.popover.live_mic_btn.setChecked(True)
        tray.popover.live_mic_btn.blockSignals(False)
        tray._on_cont_speech_state(False)
        assert tray.popover.status_label.text() == "Recognizing..."
        tray._on_cont_utterance_discarded()
        assert tray.popover.status_label.text().startswith("Listening")
        assert tray.popover._state == "Listening"
    finally:
        tray.shutdown()


def test_vad_catches_fast_quiet_speech_with_consonant_dips_and_auto_gain() -> None:
    from array import array

    from windfall.voice.vad import EnergyVAD, normalize_pcm16, pcm16_rms

    def _make_chunk(amp_norm: float, n: int = 1600) -> bytes:
        val = int(32767 * amp_norm)
        # Alternating +/- square wave gives exact deterministic RMS == amp_norm
        arr = array("h", (val if (i % 2 == 0) else -val for i in range(n)))
        return arr.tobytes()

    vad = EnergyVAD(sample_rate=16000, rms_threshold=0.011, silence_end_s=0.5, min_speech_s=0.22)
    ambient = _make_chunk(0.003)
    soft_subthreshold = _make_chunk(0.010)  # Used to poison _noise_floor and deafen VAD!
    normal_vowel = _make_chunk(0.014)       # Normal quiet mic vowel (was rejected by old 0.026!)
    consonant_dip = _make_chunk(0.007)      # Intra-word consonant dip

    # 1. Feed ambient noise + soft sub-threshold frames: must NOT poison onset above 0.014
    for _ in range(15):
        assert vad.feed(ambient) == []
    for _ in range(10):
        assert vad.feed(soft_subthreshold) == []

    # 2. Fast 300ms command: vowel (100ms) -> consonant dip (100ms) -> vowel (100ms) -> 500ms silence
    captured_end = []
    for chunk in (normal_vowel, consonant_dip, normal_vowel, *([ambient] * 6)):
        for ev in vad.feed(chunk):
            if ev.kind == "end":
                captured_end.append(ev)

    assert len(captured_end) == 1
    # Pre-roll (3 chunks = 300ms) + 3 speech chunks + 5 silence chunks = 11 chunks preserved!
    assert len(captured_end[0].pcm) >= 1600 * 2 * 9

    # 3. Auto-gain boosts quiet 0.014 RMS speech cleanly toward studio level
    boosted = normalize_pcm16(captured_end[0].pcm, target_peak=0.72, max_gain=10.0)
    assert pcm16_rms(boosted) > pcm16_rms(captured_end[0].pcm) * 5.0


def test_skydive_orb_ghost_cursor_tts_and_icon() -> None:
    from windfall.ui.orb_widget import LivingOrbWidget, MiniWaveformWidget
    from windfall.voice.tts import VoiceSpeaker, clean_speech_text

    _qapp()
    orb = LivingOrbWidget(42)
    wave = MiniWaveformWidget()
    for st in ("Idle", "Listening", "Thinking", "Working", "Speaking"):
        orb.set_state(st)
        orb.set_audio_level(0.8)
        orb._tick()
        orb.repaint()
        wave.set_state(st)
        wave.set_audio_level(0.8)
        wave._tick()
        wave.repaint()

    overlay = CompanionOverlay()
    overlay.set_status("Working", "Clicking Library")
    overlay.move_ghost_cursor(420, 260, label="Clicking Library", ripple=True)
    overlay._tick_frame()
    overlay.repaint()
    assert overlay._cursor_xy is not None

    spoken: list[str] = []
    states: list[bool] = []
    speaker = VoiceSpeaker(
        enabled=True,
        on_speaking_changed=states.append,
        synth_backend=spoken.append,
    )
    assert clean_speech_text("**Result**: `148,030.68`") == "Result : 148,030.68"
    speaker.speak("**Result**: `148,030.68`")
    deadline = time.monotonic() + 2.0
    while not spoken and time.monotonic() < deadline:
        time.sleep(0.02)
    speaker.shutdown()
    assert spoken == ["Result : 148,030.68"]
    assert True in states

    ico = Path(__file__).resolve().parents[1] / "assets" / "windfall.ico"
    assert ico.is_file() and ico.stat().st_size > 1000


def test_agent_event_bus_overlay_and_voice_worker(tmp_path: Path) -> None:
    _qapp()
    bus = AgentEventBus()
    received: list[AgentEvent] = []
    unsub = bus.subscribe(received.append)
    bus.emit(AgentEvent(kind="mic_level", state="Listening", mic_level=0.72))
    assert len(received) == 1 and received[0].mic_level == 0.72
    unsub()
    bus.emit(AgentEvent(kind="state", state="Idle"))
    assert len(received) == 1

    # Prompt & element ordering verification
    els = [
        ElementNode(id=1, role="window", name="Calculator", patterns=("Value",), x=0, y=0, width=9, height=9),
        ElementNode(
            id=44, role="button", name="Seven", patterns=("Invoke",), x=64, y=398, width=96, height=63
        ),
    ]
    assert format_element_table(els).splitlines()[0].startswith("#44 button name='Seven'")
    assert "NOT calculator digits" in build_system_prompt(mode="auto", max_turns=10)

    # Single Esc clears overlay; double Esc stops
    ks = KillSwitch(window_s=1.0)
    overlay = CompanionOverlay()
    ks.add_single_escape_listener(overlay.clear_annotations)
    point_cmd = parse_command('point 500 300 "Target"')
    assert point_cmd is not None
    ann, _ = visual_for_command(point_cmd, None, "guide")
    assert ann is not None
    overlay.add_annotation(ann)
    assert ks.on_escape(10.0) is False and overlay.annotations == []
    assert ks.on_escape(10.3) is True and ks.stopped is True

    # Settings persistence & VoiceCaptureWorker
    cfg = WindfallConfig(data_dir=tmp_path)
    cfg_path = tmp_path / "config.toml"
    dlg = SettingsDialog(
        cfg,
        set_secret_fn=lambda _v, _s: None,
        delete_secret_fn=lambda _v: False,
        list_vendors_fn=lambda _c=None: [],
        save_config_fn=lambda c: save_config(c, cfg_path),
    )
    dlg.provider_edit.setText("gemini:gemini-2.5-flash")
    dlg._on_apply()
    assert cfg_path.is_file()

    pop_live = CommandPopover(
        initial_mode="auto",
        provider_name="gemini:gemini-2.5-flash",
        is_configured=True,
    )
    assert pop_live.setup_card.isHidden()

    class _FakeRecorder:
        sample_rate = 16000

        def start(self, _loop) -> None:
            pass

        def stop(self) -> None:
            pass

        async def chunks(self):
            yield (b"\x00\x10") * 1600, 16000
            yield (b"\x00\x00") * 1600, 16000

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
