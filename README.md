# Windfall

**A clean-room, Windows-native AI desktop computer-use agent with cursorless UI Automation, vision-to-display coordinate mapping, a Glass-Dark PySide6 Command Center & transparent HUD, Push-to-Talk voice control, Windows Credential Manager vault, and a 9-tool MCP server.**

Windfall is engineered specifically around Windows 10/11 internals—`PER_MONITOR_AWARE_V2` DPI scaling, `IUIAutomation` background control patterns, `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)` vision isolation, `SendInput` synthetic event tagging (`WINDFALL_EVENT_TAG`), `WH_KEYBOARD_LL` / `WH_MOUSE_LL` physical takeover & double-`Esc` emergency hooks, and `advapi32` Credential Manager storage.

---

## Key Capabilities

- **4 Execution Modes:**
  - **Preview (`dry-run`):** Validates and logs planned actions safely without touching mouse or keyboard.
  - **Background (`background`):** Launches apps and actuates Windows UI controls (`#1`, `#2`) via `IUIAutomation` **without moving your physical cursor**.
  - **Guide (`guide`):** Draws glowing click-through target reticles, UIA bounding boxes, and floating `say` captions directly on your screen.
  - **Drive (`drive`):** Full autonomous desktop control (`open`, UIA, scaled `SendInput` mouse/keyboard) with automatic user takeover pause if you grab the mouse or type.
- **Obsidian Glass-Dark Command Center (`windfall ui` / `Launch Windfall.bat`):**
  - Summon from anywhere in Windows with **`Ctrl+Shift+Space`**.
  - One-click **Model Auto-Discovery & Connection Test** for local **LM Studio**, **Ollama**, **vLLM**, or cloud **Gemini**, **OpenAI**, **Anthropic**, and **OpenRouter**.
  - **Push-to-Talk Voice (`Speak` / `Ctrl+Space`)** powered by local `faster-whisper` or OpenAI-compatible Whisper endpoints.
  - **Auto-Dock & Self-Exclusion:** Docks neatly to the screen corner while working, skips its own HWND during observation, and hides its HUD overlay from screenshots (`WDA_EXCLUDEFROMCAPTURE`) so it never blocks or pollutes AI vision.
  - **6-Clock Run Telemetry Inspector:** Inspect Observe, Transport, Infer, Dispatch, React, and Verify millisecond timings for every recorded `.jsonl` run.
- **Defense-in-Depth Safety:**
  - 4-tier `SafetyGate` (hard deny on `IsPassword` fields & destructive shell commands, floating 30s fail-closed `ConfirmPill`, `Decider` risk scoring, and untrusted `<<<UNTRUSTED_UI_DATA>>>` prompt fencing).
  - Global **`Esc`** clears screen drawings; **`Esc × 2`** (within 1s) latches the `KillSwitch`, cancels in-flight LLM HTTP streams in `< 50 ms`, and releases any held inputs in LIFO order.

---

## Architecture

```text
User (Glass-Dark UI / Push-to-Talk Voice / Ctrl+Shift+Space) or External Agent (Antigravity / Claude / Cursor)
        │  `Launch Windfall.bat`, `windfall ui`, `windfall run`, or `windfall mcp`
        ▼
┌───────────────────────────────────────────────────────────────────────────┐
│  Windfall Brain & Desktop Runtime                                         │
│   ├── Streaming Providers (`lmstudio:`, `ollama:`, `gemini:`, `openai:`,  │
│   │     `anthropic:`, `openrouter:`, `vllm:`, `fake:demo`, `fake:tour`)   │
│   ├── CoordinateTransform (1280p Vision Frame <-> Multi-Monitor Win32)    │
│   ├── Fast Decider (`heuristic` or `structured:<provider>`)               │
│   ├── 4-Tier SafetyGate + Floating ConfirmPill + Esc x2 KillSwitch        │
│   ├── Windows Credential Manager (`windfall keys`) + Config Persistence   │
│   ├── Voice Pipeline (Energy VAD + MicRecorder + faster-whisper / HTTP)   │
│   ├── 6-Clock JSONL Telemetry (`windfall replay` + UI Telemetry Dialog)   │
│   └── WindowsOSBackend (Smart App-Launch Poll + IUIAutomation + SendInput)│
└───────────────────────────────────────────────────────────────────────────┘
```

See [docs/architecture.md](file:///docs/architecture.md) for deep technical details and [docs/mcp-setup.md](file:///docs/mcp-setup.md) for IDE MCP integration.

---

## Quickstart

Requirements: **Windows 10/11**, **Python 3.12+**

```powershell
git clone <your-repo-url> Windfall
cd Windfall
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,ui,voice]"
```

Run diagnostics and launch the desktop Command Center (or double-click **`Launch Windfall.bat`**):

```powershell
windfall doctor
windfall ui
```

Build a standalone **`dist\Windfall\Windfall.exe`** bundle or a single-file **`dist\WindfallSetup.exe`** Windows GUI Installer (with Start Menu/Desktop shortcuts and Windows *Installed Apps* uninstaller):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
```

---

## 2-Minute Live Pitch & Demo Playbook

1. **Zero-Key Visual Overlay Showcase (15s):**
   - Launch Windfall (`Launch Windfall.bat` or `Ctrl+Shift+Space`) and click the **`Visual Tour`** Quick-Pitch chip.
   - Watch glowing cyan reticles and floating captions animate directly on your desktop; press **`Esc`** once to clear them cleanly.
2. **1-Click Local / Cloud Model Connection (15s):**
   - Click **`Connect in 1 Click`** on the auto-detected LM Studio / Ollama banner (or open **Settings → Detect Models & Test**) to bind a live vision-language model (`lmstudio:qwen/qwen3.5-9b`, `gemini:gemini-2.5-flash`, etc.). Settings persist to `%LOCALAPPDATA%\Windfall\config.toml` while API keys stay strictly inside **Windows Credential Manager**.
3. **Cursorless Background Automation vs. Live Drive (60s):**
   - Select **Background**, click **`Calc: 25 x 48`**, and press **Run**—Windfall launches Windows Calculator, waits for its window to initialize, and presses buttons via `IUIAutomation` **without moving your mouse cursor** while flashing emerald target boxes on each button.
   - Switch to **Drive** (check *Allow Drive mode*), press **`Ctrl+Space`** to speak *"Open Notepad and write Windfall Live Demo"*, and demonstrate instant **`Esc × 2`** emergency stop or physical mouse takeover.
4. **Engineering Deep-Dive (30s):**
   - Click **`Inspect 6-Clock Telemetry`** to display the millisecond breakdown across Observe, Transport, Infer, Dispatch, React, and Verify—or invoke Windfall directly from **Antigravity / Claude Code** via its 9 MCP tools (`windfall mcp --mode background`).

---

## CLI Reference

```powershell
windfall doctor                                              # Full Windows DPI, UIA, capture, UI & voice health check
windfall ui                                                  # Launch Glass-Dark Tray & Overlay Command Center
windfall keys set gemini                                     # Save API key in Windows Credential Manager
windfall inspect --process CalculatorApp                     # Inspect live UIA control tree (#1, #2, ...)
windfall run --mode background --provider lmstudio:qwen/qwen3.5-9b --text "Open Calculator"
windfall run --voice-file clip.wav --stt faster-whisper:base # Transcribe WAV and execute goal
windfall replay                                              # Print 6-clock telemetry table for latest run
windfall mcp --mode background                               # Start stdio MCP server (--http for Bearer HTTP)
```

See [docs/PROJECT_LOG.md](file:///docs/PROJECT_LOG.md) for the complete engineering changelog and test verification log.

## License

MIT — see [LICENSE](file:///LICENSE).
