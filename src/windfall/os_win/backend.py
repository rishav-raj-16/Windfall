"""OSBackend abstraction, DryRunBackend, and live WindowsOSBackend."""

from __future__ import annotations

import os
import sys
import time
from typing import Callable, Protocol, runtime_checkable

from ..core.commands import GUIDE_ALLOWED_VERBS, ActionCommand, describe_command
from ..core.types import ElementNode, ExecResult, Mode, WindowInfo
from ..safety.killswitch import KillSwitch
from .input_win import Win32InputExecutor
from .uia import UIAInspector
from .winlist import _is_shell_chrome, find_app_window, focus_window, list_windows

_WINDOWS_APP_ALIASES: dict[str, str] = {
    "calculator": "calc",
    "calc": "calc",
    "notepad": "notepad",
    "file explorer": "explorer",
    "explorer": "explorer",
    "paint": "mspaint",
    "mspaint": "mspaint",
    "settings": "ms-settings:",
    "terminal": "wt",
    "windows terminal": "wt",
    "command prompt": "cmd",
    "cmd": "cmd",
    "powershell": "powershell",
    "task manager": "taskmgr",
    "edge": "msedge",
    "microsoft edge": "msedge",
    "chrome": "chrome",
    "google chrome": "chrome",
}


_APP_PROCESS_HINTS: dict[str, tuple[str, ...]] = {
    "calc": ("calculatorapp", "calc"),
    "notepad": ("notepad",),
    "explorer": ("explorer",),
    "mspaint": ("mspaint",),
    "ms-settings:": ("systemsettings",),
    "wt": ("windowsterminal",),
    "cmd": ("cmd", "windowsterminal"),
    "powershell": ("powershell", "pwsh", "windowsterminal"),
    "taskmgr": ("taskmgr",),
    "msedge": ("msedge",),
    "chrome": ("chrome",),
}


def resolve_windows_app(name: str) -> str:
    """Resolve friendly Windows app names (e.g. 'Calculator') to launch commands."""
    cleaned = name.strip()
    return _WINDOWS_APP_ALIASES.get(cleaned.lower(), cleaned)


@runtime_checkable
class OSBackend(Protocol):
    """Execution backend interface shared by DryRun, Fake, and live Windows backends."""

    def execute(self, cmd: ActionCommand, *, mode: Mode) -> ExecResult: ...

    def release_all(self) -> tuple[str, ...]: ...


class DryRunBackend:
    """Validates and logs planned commands without injecting any OS input."""

    def __init__(self) -> None:
        self.executed: list[ActionCommand] = []

    def execute(self, cmd: ActionCommand, *, mode: Mode) -> ExecResult:
        if mode == "guide" and cmd.verb not in GUIDE_ALLOWED_VERBS:
            return ExecResult(ok=False, via="dry-run", error=f"Guide mode forbids {cmd.verb!r}")
        self.executed.append(cmd)
        return ExecResult(ok=True, via="dry-run", detail=f"Planned: {describe_command(cmd)}")

    def release_all(self) -> tuple[str, ...]:
        return ()


class WindowsOSBackend:
    """Routes commands across dry-run, guide, background (UIA), and drive (SendInput)."""

    def __init__(
        self,
        killswitch: KillSwitch,
        *,
        uia: UIAInspector | None = None,
        input_exec: Win32InputExecutor | None = None,
        smooth_cursor: bool = False,
        app_launcher: Callable[[str], None] | None = None,
        launch_wait_s: float = 3.2,
        window_lister: Callable[[], list[WindowInfo]] | None = None,
    ) -> None:
        self.killswitch = killswitch
        self.uia = uia or UIAInspector()
        self.input_exec = input_exec or Win32InputExecutor(smooth=smooth_cursor)
        self._app_launcher = app_launcher
        self._launch_wait_s = max(0.0, float(launch_wait_s))
        self._window_lister = window_lister or (lambda: list_windows(exclude_pid=os.getpid()))
        self.killswitch.add_listener(lambda _reason: self.release_all())

    def release_all(self) -> tuple[str, ...]:
        return self.input_exec.release_all()

    def _open_app(self, app_name: str, *, focus: bool) -> ExecResult:
        existing = find_app_window(app_name, windows=self._window_lister())
        if existing is not None and self._app_launcher is None:
            if focus:
                focus_window(existing.hwnd)
                time.sleep(0.06)
            return ExecResult(
                ok=True,
                via="open",
                detail=f"Focused {existing.title or app_name!r}",
                meta={"hwnd": existing.hwnd},
            )

        if sys.platform != "win32" and self._app_launcher is None:
            return ExecResult(ok=False, via="open", error="open requires Windows")
        target_app = resolve_windows_app(app_name)
        hints = _APP_PROCESS_HINTS.get(target_app.lower(), (target_app.lower().removesuffix(".exe"),))
        before_hwnds = {w.hwnd for w in self._window_lister()}
        try:
            if self._app_launcher is not None:
                self._app_launcher(target_app)
            else:
                os.startfile(target_app)  # type: ignore[attr-defined]
        except Exception as exc:
            return ExecResult(ok=False, via="open", error=str(exc))

        matched: WindowInfo | None = None
        if self._launch_wait_s > 0:
            deadline = time.monotonic() + self._launch_wait_s
            while time.monotonic() < deadline and not self.killswitch.stopped:
                current = self._window_lister()
                for win in current:
                    if win.hwnd not in before_hwnds and not _is_shell_chrome(win):
                        matched = win
                        break
                if matched is None:
                    matched = find_app_window(app_name, windows=current)
                if matched is None:
                    for win in current:
                        proc = win.process_name.lower().removesuffix(".exe")
                        if any(h and (proc == h or h in proc) for h in hints):
                            matched = win
                            break
                if matched is not None:
                    break
                time.sleep(0.12)

        if matched is not None and focus:
            focus_window(matched.hwnd)
            time.sleep(0.08)

        detail = f"Opened {app_name!r}" + (f" ({matched.title or matched.process_name})" if matched else "")
        meta = {"hwnd": matched.hwnd} if matched is not None else {}
        return ExecResult(ok=True, via="open", detail=detail, meta=meta)

    def execute(self, cmd: ActionCommand, *, mode: Mode) -> ExecResult:
        if self.killswitch.stopped:
            released = self.release_all()
            return ExecResult(
                ok=False,
                via="killswitch",
                error=self.killswitch.reason or "Kill switch active",
                released=released,
            )

        if mode == "dry-run":
            return ExecResult(ok=True, via="dry-run", detail=f"Planned: {describe_command(cmd)}")

        if mode == "guide":
            if cmd.verb not in GUIDE_ALLOWED_VERBS:
                return ExecResult(
                    ok=False,
                    via="guide",
                    error=f"Guide mode refuses mutating verb {cmd.verb!r}",
                )
            return ExecResult(ok=True, via="guide", detail=describe_command(cmd))

        v = cmd.verb
        a = cmd.args

        if v in {"say", "done", "point", "el_point"}:
            return ExecResult(ok=True, via="noop", detail=describe_command(cmd))

        if v == "wait":
            time.sleep(a["ms"] / 1000.0)
            return ExecResult(ok=True, via="wait", detail=f"Waited {a['ms']} ms")

        if v in {"el_press", "el_type", "el_focus"}:
            el: ElementNode = a["element"]
            action = {"el_press": "press", "el_type": "type", "el_focus": "focus"}[v]
            allow_hybrid = mode in {"auto", "drive"}
            if allow_hybrid and self.input_exec.smooth and el.width > 0 and el.height > 0:
                try:
                    self.input_exec.glide_to(*el.center)
                except Exception:
                    pass
            res = self.uia.act_on_element(el.hwnd, el, action, text=a.get("text"))  # type: ignore[arg-type]
            if res.ok or not allow_hybrid or el.is_password or el.width <= 0 or el.height <= 0:
                return res
            # Automatic SendInput fallback when a control lacks UIA InvokePattern / ValuePattern
            try:
                if el.hwnd:
                    focus_window(el.hwnd)
                cx, cy = el.center
                if v == "el_press":
                    self.input_exec.click(cx, cy)
                    return ExecResult(
                        ok=True,
                        via="hybrid-click",
                        detail=f"Clicked #{el.id} ({el.name or el.role})",
                    )
                if v == "el_type":
                    self.input_exec.click(cx, cy)
                    time.sleep(0.04)
                    self.input_exec.type_text(str(a.get("text") or ""))
                    return ExecResult(
                        ok=True,
                        via="hybrid-type",
                        detail=f"Typed into #{el.id} ({el.name or el.role})",
                    )
            except Exception as exc:
                released = self.release_all()
                return ExecResult(ok=False, via="hybrid", error=str(exc), released=released)
            return res

        if v == "focus_window":
            win = find_app_window(str(a["window"]), windows=self._window_lister())
            if win is None:
                return ExecResult(ok=False, via="focus", error=f"No open window matching {a['window']!r}")
            if mode != "background":
                focus_window(win.hwnd)
            return ExecResult(
                ok=True,
                via="focus",
                detail=f"Focused {win.title or win.process_name!r}",
                meta={"hwnd": win.hwnd},
            )

        if v == "open":
            return self._open_app(a["app"], focus=(mode in {"auto", "drive"}))

        if mode == "background":
            return ExecResult(
                ok=False,
                via="background",
                error=f"Background mode requires a #N UIA element target or open; {v!r} needs auto/drive",
            )

        # mode == "drive"
        try:
            if v == "move":
                self.input_exec.move(a["x"], a["y"])
            elif v in {"click", "double"}:
                self.input_exec.click(a["x"], a["y"], button=a["button"], clicks=a["clicks"])
            elif v == "drag":
                self.input_exec.drag(a["x1"], a["y1"], a["x2"], a["y2"])
            elif v == "scroll":
                self.input_exec.scroll(a["x"], a["y"], a["dx"], a["dy"])
            elif v == "type":
                self.input_exec.type_text(a["text"])
            elif v == "press":
                self.input_exec.press(a["keys"])
            elif v == "hold":
                if a["target"] == "mouse":
                    self.input_exec.hold_mouse(a["button"])
                else:
                    self.input_exec.hold_key(a["key"])
            elif v == "release":
                if a["target"] == "all":
                    released = self.release_all()
                    return ExecResult(ok=True, via="sendinput", detail="Released all", released=released)
                if a["target"] == "mouse":
                    self.input_exec.release_mouse(a["button"])
                else:
                    self.input_exec.release_key(a["key"])
            else:
                return ExecResult(ok=False, via="drive", error=f"Unsupported verb {v!r}")
            return ExecResult(ok=True, via="sendinput", detail=describe_command(cmd))
        except Exception as exc:
            released = self.release_all()
            return ExecResult(ok=False, via="sendinput", error=str(exc), released=released)
