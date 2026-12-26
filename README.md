# Windfall

[![Windfall CI](https://github.com/rishav-raj-16/Windfall/actions/workflows/ci.yml/badge.svg)](https://github.com/rishav-raj-16/Windfall/actions/workflows/ci.yml)
[![Release v1.0.0](https://img.shields.io/github/v/release/rishav-raj-16/Windfall?label=Download%20WindfallSetup.exe&color=0284c7)](https://github.com/rishav-raj-16/Windfall/releases/latest)
[![Platform: Windows 10/11](https://img.shields.io/badge/Platform-Windows%2010%20%7C%2011-0078D4)](#)
[![License: MIT](https://img.shields.io/badge/License-MIT-10b981.svg)](LICENSE)

**Windfall is a Windows-native, two-way voice- and screen-controlled AI desktop companion engineered around Win32 & COM UI Automation internals.**

It floats at the top-center of your screen as a capture-invisible **Skydive Smoked-Glass Pill** with a **60 FPS audio-reactive Living Orb**, listens naturally in **Hands-Free** or **Push-to-Talk** mode, answers questions out loud via native Windows `SAPI.SpVoice` TTS, and operates real Windows 10/11 applications using a hybrid **`IUIAutomation` + `SendInput`** engine—while visualizing its intent through an ambient screen-edge glow and a **60 FPS AI Ghost Cursor**.

---

## Download & 1-Click Install (Windows 10 / 11)

1. Download **[`WindfallSetup.exe`](https://github.com/rishav-raj-16/Windfall/releases/latest)** from the latest GitHub Release.
2. Run `WindfallSetup.exe` *(per-user install into `%LOCALAPPDATA%\Programs\Windfall` with Desktop & Start Menu shortcuts and Windows Installed Apps uninstaller—no admin prompt required)*.
3. Launch **Windfall**, paste a free **Google Gemini** or **NVIDIA NIM** API key (or connect local **LM Studio** / **Ollama**), pick any live model loaded from your API, and start talking or typing (`Ctrl+D`).

---

## Highlights

- **Skydive Ambient Floating Pill & 60 FPS Living Voice Orb (`PySide6`):**
  - Frameless, draggable `590×70 px` top-center smoked-glass capsule with a multi-lobe harmonic plasma orb and 9-bar waveform reacting in real time to microphone amplitude and spoken TTS cadence (`15 FPS` idle breathing `< 0.3%` CPU; `60 FPS` active).
  - **Capture-Invisible (`WDA_EXCLUDEFROMCAPTURE`):** Both the floating pill and full-screen overlay exclude themselves from desktop screenshots via `SetWindowDisplayAffinity` so Windfall never blocks or pollutes its own vision.
  - **Inline Morphing & Mid-Task Chaining:** Click the pill center or press **`Ctrl+D`** to type commands—or queue live follow-up instructions (`+ Add`) while Windfall is already executing a task.
- **Two-Way Natural Voice Loop (Hands-Free VAD + STT + Spoken TTS):**
  - **Natural-Speech Hysteresis VAD:** 300 ms pre-roll ring buffer, dual-threshold sustain hysteresis, soft-speech-guarded noise floor, and automatic PCM16 peak gain normalization (`normalize_pcm16`) for effortless normal-speed conversational speech.
  - **Offline & Cloud STT:** Supports on-device `faster-whisper` (`int8` CPU) with automatic cloud fallback (`GeminiSTT` / OpenAI Whisper).
  - **Spoken Replies + Instant Barge-In:** Native Windows `SAPI.SpVoice` COM speech synthesis on a dedicated STA thread with `< 20 ms` interruption when you tap the Orb or press `Esc`, plus real-time microphone gating while Windfall is speaking to prevent acoustic echo loops.
- **Ambient Screen-Edge Glow & 60 FPS AI Ghost Cursor:**
  - Full-screen click-through HUD (`WS_EX_TRANSPARENT`) rendering state-tinted 4-edge peripheral bezel lighting, a 10-point comet trail Ghost Cursor, expanding click ripples, and floating action labels.
- **Unified Hybrid Windows Execution Engine (`IUIAutomation` + `SendInput`):**
  - Inspects foreground and background windows (including Windows 11 UWP `ApplicationFrameHost.exe` apps like Calculator and Settings), prioritizes cursorless COM `InvokePattern` / `ValuePattern` actuation, and automatically falls back to DPI-aware (`PER_MONITOR_AWARE_V2`) cubic-eased `SendInput` mouse/keyboard control tagged with `WINDFALL_EVENT_TAG`.
- **Dynamic Live API Model Discovery & Native Credential Vault:**
  - Paste an API key for **Google Gemini**, **NVIDIA NIM (`build.nvidia.com`)**, **OpenAI**, **Anthropic Claude**, **OpenRouter**, **Custom OpenAI-Compatible APIs**, or local **LM Studio / Ollama**—Windfall stores keys encrypted in **Windows Credential Manager (`advapi32`)** and queries the API's live `/models` catalog into a substring-searchable model picker.
- **Defense-in-Depth Safety & 9-Tool MCP Server:**
  - 4-tier `SafetyGate` (hard deny on `IsPassword` fields & destructive shell patterns, risk-scored floating 30s fail-closed `ConfirmPill`, and `<<<UNTRUSTED_UI_DATA>>>` prompt-injection fencing).
  - Global **`Ctrl+Shift+Space`** summon hotkey and **`Esc × 2`** hardware-hook emergency `KillSwitch` (`WH_KEYBOARD_LL`) that cancels in-flight HTTP streams in `< 50 ms` and releases held inputs in LIFO order.
  - Exposes 9 Model Context Protocol (`MCP`) tools (`windfall mcp`) so external coding agents (Antigravity, Claude Code, Cursor) can inspect Windows UIA trees and drive desktop apps safely.

---

## Architecture

```text
User (Skydive Floating Pill / Hands-Free Voice / Ctrl+D / Ctrl+Shift+Space) or MCP Client (Antigravity / Claude / Cursor)
        │
        ▼
┌─────────────────────────────────────────────────────────────────────────────────┐
│  Windfall Desktop Runtime (src/windfall/)                                       │
│   ├── ui/         LivingOrbWidget, Skydive CommandPopover, Ghost Cursor Overlay │
│   ├── voice/      Hysteresis EnergyVAD + PCM16 Auto-Gain + Whisper/Gemini STT   │
│   │                 + Windows SAPI.SpVoice STA TTS with Acoustic Echo Gating    │
│   ├── brain/      Streaming Observe -> Plan -> Gate -> Act Loop + Live Chaining │
│   ├── providers/  Gemini 4, NVIDIA NIM, OpenAI, Anthropic, OpenRouter,          │
│   │                 LM Studio, Ollama + Live /models Auto-Discovery             │
│   ├── os_win/     PER_MONITOR_AWARE_V2, IUIAutomation COM, SendInput, Hooks,    │
│   │                 UWP Window Matcher, WDA_EXCLUDEFROMCAPTURE                  │
│   ├── safety/     4-Tier SafetyGate, Fail-Closed ConfirmPill, Esc x2 KillSwitch │
│   ├── core/       CoordinateTransform, advapi32 Credential Vault, 6-Clock JSONL │
│   └── mcp_server/ 9-Tool FastMCP Server (stdio & loopback Bearer HTTP)          │
└─────────────────────────────────────────────────────────────────────────────────┘
```

See [docs/architecture.md](docs/architecture.md) for deep technical details, [docs/mcp-setup.md](docs/mcp-setup.md) for MCP integration, and [docs/PROJECT_LOG.md](docs/PROJECT_LOG.md) for the engineering log.

---

## Developer Setup (Run from Source)

Requirements: **Windows 10 or Windows 11**, **Python 3.12+**

```powershell
git clone https://github.com/rishav-raj-16/Windfall.git
cd Windfall
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,ui,voice]"
```

Run system diagnostics and launch the Skydive Floating Pill UI:

```powershell
windfall doctor
windfall ui
```

Compile the standalone `dist\Windfall\Windfall.exe` bundle and single-file **`dist\WindfallSetup.exe`** Windows GUI Installer:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1
```

---

## Keyboard Shortcuts & CLI Reference

| Shortcut | Action |
| :--- | :--- |
| **`Ctrl + Shift + Space`** | Summon or hide the Windfall Floating Pill from anywhere in Windows |
| **`Ctrl + D`** | Toggle inline text command / mid-task follow-up input |
| **`Ctrl + Space`** | Push-to-Talk voice / instant TTS barge-in |
| **`Esc`** | Stop spoken TTS reply and clear screen annotations |
| **`Esc × 2`** *(within 1s)* | **Emergency Stop** — cancels active task & releases all inputs in `< 50 ms` |

```powershell
windfall doctor                                    # Verify DPI, UIA, screen capture, UI & voice stack
windfall ui                                        # Launch Skydive Floating Pill & Tray Companion
windfall keys set gemini                           # Store API key in Windows Credential Manager
windfall inspect --process ApplicationFrameHost    # Dump live Windows UI Automation control tree
windfall run --text "Open Calculator and compute 125 * 125"
windfall replay                                    # Print 6-clock millisecond telemetry for latest run
windfall mcp                                       # Launch 9-tool stdio MCP server (--http for HTTP)
```

---

## License

MIT License — Copyright (c) 2026 [Rishav Raj](https://github.com/rishav-raj-16). See [LICENSE](LICENSE).
