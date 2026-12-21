# Windfall — Living Engineering & Progress Log

> **Purpose:** Persistent project memory so any contributor or AI session can immediately see what has been built, how Windows-specific problems were solved, what tests pass, and what remains.

- **Repository Location:** `C:\Users\rajri\My Stuff\Windfall`
- **License:** MIT (100% original clean-room codebase)
- **Target Platform:** Windows 10/11 (Python 3.12+)
- **Architecture:** All-Python 3.12 (`ctypes` Win32/DWM, `comtypes` `IUIAutomation`, `mss`, `httpx` async SSE, `mcp` v2 `MCPServer`, and `PySide6` in Phase 3)

---

## Phase 1 — Native Windows OS Engine, Safety Gate & MCP Server (Completed)

### Modules Implemented
- **Core (`src/windfall/core/`):**
  - `types.py` — `DisplayGeometry`, `WindowInfo`, `ElementNode` (enforces `value=None` whenever `is_password=True`), `Frame`, `ExecResult`.
  - `config.py` — Typed TOML + env config loader with `UNTRUSTED_CWD_KEYS` guard preventing cloned repos from weakening safety or hijacking endpoints.
  - `commands.py` — Line-oriented command parser (`click`, `double`, `drag`, `scroll`, `type`, `press`, `hold`, `release`, `wait`, `open`, `say`, `done`, `point`, and `#N` UIA element verbs), Windows key alias normalization, and refusal of acting commands on `is_password` elements.
- **Safety (`src/windfall/safety/`):**
  - `killswitch.py` — Thread-safe `KillSwitch` triggered by double-`Esc` within `1.0s`.
  - `gate.py` — 4-tier `SafetyGate`: (1) hard deny on password targets and dangerous Windows/POSIX shell commands (never bypassed by `confirmations=False`), (2) always-confirm shortcuts (`shift+delete`, `ctrl+enter`, `alt+s`) & line breaks, (3) async risk evaluation with heuristic fallback, (4) target element-name floor (`Send`, `Delete`, `Pay`, etc., exempting `Cancel`/`Close`/`Back`).
- **Windows OS Layer (`src/windfall/os_win/`):**
  - `dpi.py` — `PER_MONITOR_AWARE_V2` initialization (`SetProcessDpiAwarenessContext`), `WINDFALL_EVENT_TAG` (`0x57494E44`), and UAC elevation check.
  - `displays.py` — `EnumDisplayMonitors`, `virtual_screen_bounds`, `GetCursorPos`.
  - `winlist.py` — `OpenProcess` + `GetProcessTimes` + `QueryFullProcessImageNameW` + `DwmGetWindowAttribute` (`DWMWA_CLOAKED`, `DWMWA_EXTENDED_FRAME_BOUNDS`).
  - `uia.py` — Lazy `comtypes` `IUIAutomation` client with `ControlViewWalker`, `IsPassword` exclusion, and background pattern dispatch (`Invoke`, `Toggle`, `SelectionItem`, `ExpandCollapse`, `Value.SetValue`, `SetFocus`).
  - `input_win.py` — `SendInput` with `MOUSEEVENTF_VIRTUALDESK`, `KEYEVENTF_UNICODE`, `VkKeyScanExW`, `WINDFALL_EVENT_TAG`, user modifier guard, and `HeldState` LIFO release.
  - `hooks.py` — Listen-only `WH_KEYBOARD_LL` + `WH_MOUSE_LL` background thread feeding physical double-`Esc` into `KillSwitch`.
  - `backend.py` — `OSBackend` protocol, `DryRunBackend`, and `WindowsOSBackend`.
- **Capture (`src/windfall/capture/`):**
  - `gate.py` (`ChangeGate`, `encode_jpeg`), `privacy_guard.py` (`mask_to_rects`, `lit_outside_rects`), `capturer.py` (`ScreenCapturer` via `mss.MSS`, `FrameRing`, fail-closed Private-mode `(pid, creation_time)` binding).
- **MCP & CLI (`src/windfall/mcp_server/`, `src/windfall/cli.py`):**
  - `MCPServer` (`mcp>=2.0.0`) over stdio or Bearer-authenticated loopback HTTP (`WINDFALL_MCP_TOKEN`).
  - Phase 1 tools: `windfall_status`, `windfall_observe`, `windfall_uia_tree`, `windfall_act`, `windfall_emergency_stop`, `windfall_reset_killswitch`.
  - CLI commands: `doctor`, `inspect`, `run`, `mcp`.

### Key Windows Gotchas Solved in Phase 1
1. **`comtypes` `CachedBoundingRectangle` returns `ctypes.wintypes.RECT`**, not a 4-tuple — `_rect_from_uia_bounds` handles both `RECT` attributes (`left`/`top`/`right`/`bottom`) and 4-element sequences.
2. **`comtypes` returns non-`None` NULL COM pointers (`ptr=0x0`)** where `ptr is not None` is `True` but `bool(ptr)` is `False` — all COM pointer checks (`GetCachedPattern`, `GetFirstChildElementBuildCache`, `GetNextSiblingElementBuildCache`) must use truthiness (`if ptr:`) rather than `is not None`.
3. **MCP SDK v2 (`mcp-2.3.0`)** renamed `FastMCP` to `from mcp.server.mcpserver import MCPServer` and moved `host`/`port`/`stateless_http` to `run(transport="streamable-http", ...)` and `streamable_http_app(...)`.
4. **Windows path backslashes in commands**: `_unquote_string` avoids `ast.literal_eval` (which crashes on `\Users` as `\U`) and preserves unknown `\X` sequences literally.
5. **`mss.MSS()`** replaces deprecated `mss.mss()`.

### Phase 1 Baseline Verification
- `pytest -v`: **28 passed**
- `ruff check src tests`: **0 errors**
- Live `windfall doctor`: `PER_MONITOR_AWARE_V2: ok`, `Display 1: 1920x1080`, `IUIAutomation ready`, `Screen Capture (mss): ok`
- Live `windfall inspect --process explorer --max-elements 15`: returned 15 real Taskbar elements with `[Toggle]`/`[Invoke]` patterns.

---

## Phase 2 — Standalone Streaming AI Brain & Telemetry (Completed)

- [x] `core/redact.py` — API key scrubbing & `ProviderError` redaction (`register_secret`, `redact`)
- [x] `core/config.py` — `split_spec`, HTTPS URL validation (`check_base_url`), provider/decider/runs config
- [x] `core/telemetry.py` — 6-clock JSONL `RunRecorder` (`ActionTiming`) & `format_replay_table`
- [x] `core/tasks.py` — Async `TaskStore` for background multi-step tasks
- [x] `providers/` — Async streaming `httpx` adapters (`GeminiProvider`, `OpenAIProvider`, `AnthropicProvider`, `OpenAICompatProvider` for OpenRouter/Ollama/LM Studio/vLLM, `FakeProvider` `fake:demo`)
- [x] `decide/` — `HeuristicDecider` & `StructuredDecider` (`structured:<provider>`)
- [x] `brain/` — Windows-native `prompt.py` (with `<<<UNTRUSTED_UI_DATA>>>` fencing) & streaming `BrainLoop`
- [x] `mcp_server/` & `cli.py` — `windfall_run_task`, `windfall_task_status`, `windfall_cancel_task` (9 MCP tools total), `windfall run --text`, `windfall replay`, upgraded `windfall doctor`
- [x] Full verification: `pytest -v` (**43 passed**), `ruff check src tests` (**0 errors**), live `windfall doctor`, live `windfall run --provider fake:demo --text "show me a dry run"`, and live `windfall replay`

---

## Phase 3 — Desktop UI, Voice, Credential Vault & Packaging (Completed)

- [x] `core/secrets.py` & `core/config.py` — Native Windows Credential Manager (`CredWriteW` / `CredReadW` / `CredDeleteW` / `CredFree` via `advapi32`) + `WindfallConfig.api_key` fallback + `windfall keys {list,set,delete}` CLI
- [x] `voice/` — Pure-Python `EnergyVAD`, `FasterWhisperSTT`, loopback-guarded `OpenAICompatSTT`, `FakeSTT`, `MicRecorder`, `VoicePipeline`, and `windfall run --voice-file`
- [x] `ui/` — `PySide6` `WindfallTrayApp` (`QSystemTrayIcon`), `CommandPopover` (Drive-mode safety checkbox), `ConfirmPill` (30s fail-closed countdown), click-through `CompanionOverlay` (`WindowTransparentForInput`), `SettingsDialog`, `BrainTaskWorker` (`QThread` + `threading.Event` confirmation handshake), and `windfall ui` CLI
- [x] CI, Docs & Packaging — `.github/workflows/ci.yml` (`windows-latest`), `docs/architecture.md`, `docs/mcp-setup.md`, `scripts/build_exe.ps1`, and updated `README.md`
- [x] Full verification: `ruff check src tests` (**0 errors**), `pytest -v` under `QT_QPA_PLATFORM=offscreen` (**52 passed, 1 sandbox-skipped** across 15 test files), live Windows Credential Manager `tests/test_secrets.py` (**3 passed**), live `windfall doctor` (`PySide6: ok`), and `windfall keys list`

---

## Phase 4 — Production Polish, Bug Resolution & Pitch-Ready UI (Completed)

### Root-Cause Fixes & Seamless Product Engineering
- [x] **Bidirectional Display-to-Frame Coordinate Engine (`core/coords.py`, `capture/capturer.py`, `brain/prompt.py`, `brain/loop.py`):** Maps downscaled vision frames (`1280×720`) back to physical multi-monitor Win32 coordinates (`1920×1080`, 4K, negative secondary monitor offsets) before `SendInput` or overlay rendering, and scales UIA prompt `rect=(...)` hints into matching frame space.
- [x] **Self-Focus & Capture Isolation (`os_win/winlist.py`, `os_win/dpi.py`, `ui/overlay.py`, `ui/popover.py`):** `active_target_window(exclude_self=True)` skips Windfall's own PID so clicking **Run** in the UI never inspects Windfall's own buttons; `CompanionOverlay` applies Win32 `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` so HUD reticles never pollute vision screenshots; `CommandPopover` auto-docks to the bottom-right corner during live runs.
- [x] **Smart App-Launch Readiness & Background `open` (`os_win/backend.py`):** Permitted `open "AppName"` in `background` mode alongside `#N` UIA actions, and added window-appearance polling (`_open_app`) so Turn 2 waits until newly spawned Windows 11 apps (Calculator, Notepad, Explorer, Settings) are visible before observing UIA trees.
- [x] **Fail-Fast Mid-Turn Abort & Post-Action Verification (`brain/loop.py`):** Aborts remaining queued commands in a turn immediately when an earlier step fails, and captures a fresh post-action frame before `_verify_done()`.
- [x] **Atomic `config.toml` Persistence & Model Auto-Discovery (`core/config.py`, `providers/discovery.py`, `ui/settings.py`):** Persists non-secret settings to `%LOCALAPPDATA%\Windfall\config.toml` (supporting private LAN HTTP opt-in for local servers like `http://192.168.1.12:1234/v1` while keeping API keys exclusively in Windows Credential Manager) and probes `/v1/models` in one click.
- [x] **Instant Async Cancellation, Global Summon & User Takeover (`ui/app.py`, `os_win/hooks.py`, `safety/killswitch.py`, `cli.py`):** Managed asyncio task cancellation halts slow local LLM HTTP waits in `< 50 ms`; added `Ctrl+Shift+Space` global summon hotkey, single-`Esc` overlay clear, `Esc × 2` emergency stop, `80 px` jitter-filtered mouse/keyboard takeover pause in `drive` mode, and unified `Decider` + CLI `[y/N]` confirmation wiring.
- [x] **Obsidian Glass-Dark UI, Live Overlay Visuals, Push-to-Talk Voice & Standalone `.exe` (`ui/theme.py`, `ui/popover.py`, `ui/overlay.py`, `ui/telemetry_dialog.py`, `ui/voice_worker.py`, `scripts/windfall_gui_entry.py`, `scripts/build_exe.ps1`, `Launch Windfall.bat`):** Complete visual redesign with segmented mode pills, Quick-Pitch starter chips (`Visual Tour`, Calculator, Notepad, Guide), live glowing target reticles & captions, 6-Clock Telemetry Inspector, live Push-to-Talk voice (`sounddevice` + `faster-whisper`), and clean absolute-import PyInstaller `.exe` bootstrap.
- [x] **Phase 4 Final Verification:**
  - `ruff check src tests scripts`: **0 errors** (`All checks passed!`)
  - `pytest -v` (`QT_QPA_PLATFORM=offscreen`): **64 passed, 1 sandbox-skipped** (live Credential Manager verified unsandboxed)
  - `windfall doctor`: **100% `ok`** across DPI v2, Displays (`1920×1080`), `IUIAutomation`, `mss` Capture, MCP SDK, `PySide6` UI, Voice Microphone (`sounddevice`), and Local STT (`faster-whisper`)
  - Standalone `dist\Windfall\Windfall.exe`: Built via PyInstaller (`6.22.3`) and verified end-to-end with `--self-test` (`exit 0`)

---

## Phase 5A — Production Engine Overhaul & Prototype Removal (Completed)

- [x] **Removed All Prototype Defaults & Toy UI:** Purged `fake:demo`, `fake:tour`, `Try Demo`, `Quick Pitch` chips, 4-mode barriers, and `telemetry_dialog.py` from the product UI; set runtime default to `mode = "auto"` with `is_provider_configured()` First-Run Cloud/Gemini API onboarding.
- [x] **Unified Hybrid Windows Execution Engine (`os_win/winlist.py`, `os_win/input_win.py`, `os_win/backend.py`):** Added Windows 11 UWP `ApplicationFrameHost.exe` title-aware window matching (`find_app_window`), existing-window focus reuse on `open`, cubic ease-out smooth cursor gliding (`glide_to`), and automatic `SendInput` click/type fallbacks whenever UIA `InvokePattern` / `ValuePattern` is absent.
- [x] **Smart Targeting, Window Pinning & Fast Local Fallback (`core/commands.py`, `brain/prompt.py`, `brain/loop.py`, `providers/openai_compat.py`):** Added quoted name/symbol button targeting (`click "Seven"`, `click "Equals"`, `click "*"`, plus mismatched `#ID "label"` rescue), `focus "WindowName"`, active/open window & readout (`Display is ...`) prompt injection, multi-turn `pinned_hwnd` locking, and Qwen3 `enable_thinking: False` suppression.
- [x] **UI-Agnostic `AgentEventBus` (`brain/events.py`) & Crash-Safe Windowed Logging (`scripts/windfall_gui_entry.py`):** Decoupled real-time `state`, `mic_level`, `transcript`, `cursor_target`, `step`, and `reply` events ready for the Phase 5B Skydive ambient voice-orb UI, plus redirected `None` `stdout`/`stderr` in frozen `--windowed` builds to `%LOCALAPPDATA%\Windfall\logs\windfall.log`.

---

## Phase 5B — Skydive Ambient Pill UI, Two-Way Voice, Ghost Cursor & Windows Installer (Completed)

- [x] **Spoken Voice Output (`voice/tts.py`):** Native Windows `SAPI.SpVoice` COM speech synthesizer (`VoiceSpeaker`) on a dedicated STA thread with zero extra dependencies, driving the orb's `"Speaking"` pulse state and supporting instant `< 20 ms` barge-in interruption whenever the user speaks or presses `Esc`.
- [x] **60 FPS Audio-Reactive Living Orb & Equalizer (`ui/orb_widget.py`):** Custom `QPainter` multi-lobe harmonic spline sphere (`LivingOrbWidget`) and 9-bar `MiniWaveformWidget` reacting dynamically to live microphone RMS amplitude and agent state (15 FPS gentle idle breathing `< 0.3%` CPU; 60 FPS active animation).
- [x] **Frameless Top-Center Skydive Floating Pill (`ui/popover.py`):** Replaced the rectangular dialog window with a frameless, draggable top-center smoked-glass capsule (`590×70 px` collapsed) featuring inline Voice ↔ Type morphing (`Ctrl+D`), continuous Hands-Free mic toggle, spoken TTS toggle, mid-task follow-up chaining (`+ Add`), expandable glass drawer, and `WDA_EXCLUDEFROMCAPTURE` screenshot invisibility.
- [x] **Ambient Screen-Edge Glow & 60 FPS AI Ghost Cursor (`ui/overlay.py`):** Added 4-edge peripheral bezel diffusion lighting and a dedicated on-screen AI Ghost Cursor with an 10-point comet trail, expanding click ripples, and floating action tags.
- [x] **Multi-Resolution `assets/windfall.ico` & Single-File `dist\WindfallSetup.exe` Installer (`scripts/generate_icon.py`, `scripts/installer_app.py`, `scripts/build_installer.ps1`):** Custom glowing orb icon embedded into `Windfall.exe` and a self-contained GUI Windows Installer that installs to `%LOCALAPPDATA%\Programs\Windfall`, creates Start Menu & Desktop shortcuts, and registers an uninstaller in Windows *Installed Apps*.
- [x] **Conversational Guardrails, TTS Acoustic Echo Gating & Native NVIDIA NIM Preset (`brain/prompt.py`, `voice/stt.py`, `ui/voice_worker.py`, `ui/app.py`, `ui/settings.py`):** Prevented conversational questions or noisy transcripts (`"00"`, `[NO_SPEECH]`) from triggering desktop clicks/typing, disabled unexpected auto-on Hands-Free mic at boot, muted Hands-Free mic while `VoiceSpeaker` TTS is speaking (+ 750 ms cooldown) to eliminate speaker feedback loops, and added 1-click **NVIDIA NIM (`nvidia`)** support (`https://integrate.api.nvidia.com/v1`).
- [x] **Non-Modal Topmost Settings & Direct `Hide` / `Quit` Signals (`ui/settings.py`, `ui/popover.py`, `ui/confirm_pill.py`, `ui/app.py`):** Fixed the `WindowStaysOnTopHint` + modal `dlg.exec()` deadlock where `SettingsDialog` opened behind the expanded `590×410 px` drawer while blocking clicks on `Hide` and `Quit`. Clicking `Settings` now auto-collapses the drawer to `70 px`, opens `SettingsDialog` non-modally (`show()` + `WindowStaysOnTopHint`) centered below the pill, and keeps `Hide` and `Quit` responsive at all times.
- [x] **Upgraded Default Planner to `gemini:gemini-4-hydrogen` with Thought Filtering & Fast Failover (`providers/gemini.py`, `core/config.py`, `ui/settings.py`, `ui/popover.py`):** Switched default Gemini planner to Generation-4 `gemini-4-hydrogen`, filtered out internal `thought: true` reasoning parts from SSE command streams, and added `6.5s` first-token timeout + `429`/`503` automatic turn failover across `gemini-4-hydrogen` → `gemini-4-helium` → `gemini-3.5-flash-lite` → `gemini-flash-lite-latest`.
- [x] **5x Speed Optimization (`gemini-4-helium` + `thinkingBudget: 0` + HTTP Connection Pooling) & Self-Healing Non-Blocking Hands-Free Voice Loop (`providers/gemini.py`, `voice/vad.py`, `voice/stt.py`, `ui/voice_worker.py`, `ui/app.py`, `brain/loop.py`):** Cut turn latency from `~11.5s` to `~1.2–1.5s` by switching default Gen-4 planner to `gemini-4-helium` with `thinkingBudget: 0`, persistent `httpx.AsyncClient` connection pools, `react_wait_s = 0.12s`, `75 ms` cursor glide, and `1024px` JPEG capture; permanently eliminated the Hands-Free `"Recognizing..."` freeze by decoupling STT onto a background consumer thread, gating mic audio inside the real-time capture callback during TTS, capping `EnergyVAD` with `max_speech_s` + adaptive ambient noise floor, and adding `utterance_discarded` + `8.5s` watchdog recovery.
- [x] **Per-Loop `httpx` Isolation (`Event loop is closed` Fix) & Effortless Natural-Speech Hands-Free VAD (`providers/gemini.py`, `voice/vad.py`, `voice/stt.py`, `ui/voice_worker.py`, `ui/app.py`):** Isolated pooled `httpx.AsyncClient` instances strictly per event loop (with explicit `close_loop_gemini_client()` / `close_loop_stt_client()` cleanup and persistent event-loop reuse inside `ContinuousVoiceWorker._stt_consumer_loop`) to eliminate alternating `"Event loop is closed"` failures; upgraded `EnergyVAD` with a 300 ms pre-roll ring buffer, dual-threshold sustain hysteresis (`onset = 0.011`, `sustain = 0.55x`), soft-speech-guarded ambient floor, and `normalize_pcm16()` auto-gain boost—verified live end-to-end across 4 consecutive quiet (`rms ~ 0.012`), fast-spoken Hands-Free voice turns with `4/4` first-try detection and `0` errors.
- [x] **Dynamic Live API Model Discovery & Searchable Model Pickers (`providers/discovery.py`, `ui/settings.py`, `ui/popover.py`):** Removed hardcoded per-provider predefined model strings; entering & saving any API key (NVIDIA NIM, Gemini, OpenAI, Anthropic, OpenRouter, or custom OpenAI-compatible/local server) now automatically queries the API's live `/models` endpoint, filters out non-chat models (`embed`, `rerank`, `tts`, `whisper`), removes the old 80-model cap, and populates a substring-searchable `Pick Model` dropdown so users pick directly from the live models unlocked on their API key.
