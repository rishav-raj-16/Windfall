# Windfall Architecture

Windfall separates **Windows OS mechanics**, **safety enforcement**, **LLM streaming**, and **desktop UI** into clean, independently testable Python packages.

## System Overview

```mermaid
flowchart LR
    U["User / Tray UI / Voice"] --> B["BrainLoop (Streaming Planner)"]
    M["External Agents (MCP)"] --> R["WindfallRuntime"]
    B --> G["4-Tier SafetyGate"]
    R --> G
    B --> D["Decider (Heuristic / Structured)"]
    D --> G
    G -->|"Confirm"| P["ConfirmPill (30s Fail-Closed)"]
    G -->|"Allow"| OS["WindowsOSBackend"]
    OS -->|"Background (#N)"| UIA["IUIAutomation (comtypes)"]
    OS -->|"Drive (Tagged)"| SI["Win32 SendInput"]
    K["WH_KEYBOARD_LL Double-Esc"] -.->|"Emergency Abort"| OS
```

## Key Windows Engineering Decisions

1. **Per-Monitor DPI Awareness (`PER_MONITOR_AWARE_V2`)**
   - `windfall.os_win.dpi.ensure_dpi_aware()` configures `SetProcessDpiAwarenessContext(-4)` at startup.
   - `EnumDisplayMonitors`, `GetCursorPos`, `DWMWA_EXTENDED_FRAME_BOUNDS`, `IUIAutomation` element bounding rects, `mss` capture regions, and `SendInput` `MOUSEEVENTF_VIRTUALDESK` coordinates all share the exact same physical virtual-screen pixel space—even across multi-monitor setups with negative secondary coordinates.

2. **Windows UI Automation (`IUIAutomation`) & Password Protection**
   - `windfall.os_win.uia.UIAInspector` uses `comtypes` with `IUIAutomationCacheRequest` to inspect visible controls in a single pass.
   - **Security boundary:** `IsPassword` is always checked; password fields and their descendants are never read (`ElementNode.value` is forced to `None`), never listed with values, and refused by both `parse_command` and `SafetyGate`.
   - **Background mode:** Targets `#N` controls using `InvokePattern`, `TogglePattern`, `SelectionItemPattern`, `ExpandCollapsePattern`, `ValuePattern.SetValue`, and `SetFocus` without moving the physical cursor. Custom canvases or games that lack UIA patterns require explicit **Drive mode**.

3. **Tagged `SendInput` & Global `WH_KEYBOARD_LL` Kill Switch**
   - All synthetic `SendInput` events carry `WINDFALL_EVENT_TAG` (`0x57494E44`) in `dwExtraInfo`.
   - `GlobalInputMonitor` runs a listen-only `WH_KEYBOARD_LL` + `WH_MOUSE_LL` thread (`CallNextHookEx` is always called). Two physical `Esc` presses within `1.0s` trigger `KillSwitch`, immediately halting execution and releasing every held key/button in `HeldState` LIFO order.
   - **UIPI Limitation:** Windows does not deliver keyboard hook events or `SendInput` to elevated (Administrator) windows from a standard-user process. `windfall doctor` reports elevation status explicitly.

4. **4-Tier Code-Enforced Safety Gate**
   - **Tier 1 (Hard Deny, cannot be disabled):** Password field targets and destructive Windows/POSIX shell commands (`del`, `Remove-Item`, `diskpart`, `format`, `bcdedit`, `reg delete`, `powershell -enc`, `rm -rf`, `sudo`).
   - **Tier 2 (Always Confirm):** Irreversible shortcuts (`Shift+Delete`, `Ctrl+Enter`, `Alt+S`) and typed text containing line breaks.
   - **Tier 3 (Risk Evaluation):** Mutating commands scored by `Decider` (with timeout fallback to `heuristic_risk`).
   - **Tier 4 (Element Name Floor):** Controls named `Send`, `Delete`, `Pay`, `Purchase`, `Submit`, etc., always prompt unless they are cancel/back-out actions.

5. **Qt / Asyncio Thread-Safe Confirmation Bridge**
   - `BrainTaskWorker` executes `BrainLoop` inside a dedicated `QThread` so streaming never blocks Qt painting.
   - When `SafetyGate` needs confirmation in Drive/Background mode, the worker emits a Qt signal and blocks on a `threading.Event` while `ConfirmPill` runs on the GUI thread with a 30-second fail-closed countdown.
