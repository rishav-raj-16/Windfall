"""Four-tier code-enforced safety gate for Windows desktop automation."""

from __future__ import annotations

import asyncio
import inspect
import re
import unicodedata
from dataclasses import dataclass
from typing import Awaitable, Callable, Literal

from ..core.commands import GUIDE_ALLOWED_VERBS, MUTATING_VERBS, ActionCommand, describe_command
from ..core.types import ElementNode, Mode

Decision = Literal["allow", "confirm", "deny"]
RiskEvaluator = Callable[[ActionCommand, ElementNode | None], Awaitable[int] | int]
ConfirmCallback = Callable[[ActionCommand, "Verdict"], Awaitable[bool] | bool]

_LINE_BREAKS = frozenset("\n\r\x03\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")

_SAFE_NAV_KEYS: frozenset[str] = frozenset(
    {"up", "down", "left", "right", "tab", "escape", "pageup", "pagedown", "home", "end"}
)

_ALWAYS_CONFIRM_COMBOS: tuple[frozenset[str], ...] = (
    frozenset({"shift", "delete"}),
    frozenset({"ctrl", "enter"}),
    frozenset({"alt", "s"}),
    frozenset({"ctrl", "shift", "delete"}),
)

_POSIX_DENY_RE = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"curl[^|]*\|\s*(?:ba|z)?sh|wget[^|]*\|\s*(?:ba|z)?sh)",
    re.I,
)

_WINDOWS_DENY_RE = re.compile(
    r"""(?:^|[;&|({'\r\n"]|\b(?:cmd|powershell|pwsh)(?:\.exe)?\s+(?:[/-]\w+\s+)*)\s*
        @?(?:(?:[a-z]:)?[\\/\w.-]*[\\/])?
        (?:
            (?:del|erase|rd|rmdir|deltree|diskpart|shutdown|taskkill|bcdedit|cipher\s+/w|
               remove-item|clear-disk|initialize-disk|format-volume|remove-partition|
               remove-volume|stop-computer|restart-computer|stop-process|invoke-expression|iex)
               (?:\.exe)?(?=[\s/;"']|$)
          | format(?:\.com|\.exe)?\s+(?:[a-z]:|/)
          | sc(?:\.exe)?\s+delete\b
          | reg(?:\.exe)?\s+(?:delete|import|restore)\b
          | vssadmin(?:\.exe)?\s+delete\b
          | (?:powershell|pwsh)(?:\.exe)?\s+(?:-\w+\s+)*-e(?:nc(?:odedcommand)?)?\s
        )""",
    re.I | re.X,
)

_RISKY_WORD_RE = re.compile(
    r"\b(?:send|delete|remove|trash|erase|pay|purchase|buy|checkout|transfer|submit|wire|"
    r"password|authorize|confirm\s+order)\b",
    re.I,
)
_BACKOUT_WORD_RE = re.compile(r"\b(?:cancel|close|back|dismiss|no|keep)\b", re.I)


@dataclass(frozen=True)
class Verdict:
    """Result of evaluating an ActionCommand through the 4-tier safety gate."""

    decision: Decision
    risk: int
    reason: str


def normalize_shell_text(text: str) -> str:
    """Undo common shell obfuscations (carets, backslashes, $IFS) for deny matching only."""
    out = re.sub(r"\$\{IFS\}|\$IFS", " ", text)
    out = re.sub(r"\^(?=[A-Za-z0-9_.-])", "", out)
    out = re.sub(r"\\(?=[A-Za-z0-9])", "", out)
    return out


def _unside_key(key: str) -> str:
    if key.startswith("r") and key in {"rctrl", "ralt", "rshift", "rwin"}:
        return key[1:]
    return key


def _has_line_break_or_control_submit(text: str) -> bool:
    if any(ch in _LINE_BREAKS for ch in text):
        return True
    for idx, ch in enumerate(text):
        if ch not in _LINE_BREAKS and unicodedata.category(ch) == "Cc":
            tail = text[idx + 1 :]
            if " " in tail or any(t in _LINE_BREAKS for t in tail):
                return True
    return False


def _is_safe_navigation_press(cmd: ActionCommand) -> bool:
    if cmd.verb != "press":
        return False
    keys = {_unside_key(k) for k in cmd.args["keys"]}
    if keys <= _SAFE_NAV_KEYS:
        return True
    # Pure modifier+navigation chords (e.g., ctrl+tab, shift+left) are low risk
    non_mod = keys - {"ctrl", "alt", "shift", "win"}
    if non_mod and non_mod <= _SAFE_NAV_KEYS:
        return True
    return False


def _element_risk_word(target: ElementNode | None) -> str | None:
    if target is None:
        return None
    fields = [target.name, target.automation_id, target.ancestor_name]
    combined = " ".join(part for part in fields if part).strip()
    if not combined:
        return None
    if _BACKOUT_WORD_RE.search(combined) and not re.search(r"\bdelete\b|\bpay\b", combined, re.I):
        return None
    match = _RISKY_WORD_RE.search(combined)
    return match.group(0).lower() if match else None


def heuristic_risk(cmd: ActionCommand, target: ElementNode | None = None) -> tuple[int, str]:
    """Offline risk heuristic returning (score 0..10, reason)."""
    if cmd.verb not in MUTATING_VERBS:
        return 0, "non-mutating command"
    if _is_safe_navigation_press(cmd):
        return 0, "safe navigation key"

    word = _element_risk_word(target)
    if word is not None:
        return 8, f"target element indicates high-risk action ({word})"

    if cmd.verb == "press":
        keys = {_unside_key(k) for k in cmd.args["keys"]}
        if "enter" in keys or "space" in keys:
            return 2, "activates focused control"
        return 1, "keyboard shortcut"

    if cmd.verb in {"el_type", "type"}:
        return 1, "ordinary text input"

    return 1, f"standard desktop action ({cmd.verb})"


class SafetyGate:
    """Enforces deny rules, confirm combos, risk scoring, and element name floors."""

    def __init__(
        self,
        *,
        confirmations: bool = True,
        risk_threshold: int = 3,
        risk_timeout_s: float = 2.0,
        risk_evaluator: RiskEvaluator | None = None,
        confirm_callback: ConfirmCallback | None = None,
    ) -> None:
        self.confirmations = bool(confirmations)
        self.risk_threshold = int(risk_threshold)
        self.risk_timeout_s = float(risk_timeout_s)
        self._risk_evaluator = risk_evaluator
        self._confirm_callback = confirm_callback

    def _hard_deny_reason(self, cmd: ActionCommand, target: ElementNode | None) -> str | None:
        if target is not None and target.is_password:
            return "target element is a password field"
        cmd_el = cmd.args.get("element")
        if isinstance(cmd_el, ElementNode) and cmd_el.is_password:
            return "command references a password element"

        if cmd.verb in {"type", "el_type"}:
            raw_text = str(cmd.args.get("text", ""))
            normalized = normalize_shell_text(raw_text)
            for candidate in (raw_text, normalized):
                if _WINDOWS_DENY_RE.search(candidate):
                    return "blocked dangerous Windows shell command"
                if _POSIX_DENY_RE.search(candidate):
                    return "blocked dangerous shell command"
        return None

    def _always_confirm_reason(self, cmd: ActionCommand) -> str | None:
        if cmd.verb == "press":
            keys = frozenset(_unside_key(k) for k in cmd.args["keys"])
            if keys in _ALWAYS_CONFIRM_COMBOS:
                return f"irreversible or send shortcut ({'+'.join(sorted(keys))})"
        if cmd.verb in {"type", "el_type"}:
            text = str(cmd.args.get("text", ""))
            if _has_line_break_or_control_submit(text):
                return "typed text contains a line break or focus-leaving submit character"
        return None

    async def _score_risk(self, cmd: ActionCommand, target: ElementNode | None) -> tuple[int, str]:
        if cmd.verb not in MUTATING_VERBS or _is_safe_navigation_press(cmd):
            return 0, "non-mutating or safe navigation"

        if self._risk_evaluator is not None:
            try:
                res = self._risk_evaluator(cmd, target)
                if inspect.isawaitable(res):
                    score = await asyncio.wait_for(res, timeout=self.risk_timeout_s)
                else:
                    score = res
                return max(0, min(10, int(score))), "risk evaluator score"
            except Exception:
                return heuristic_risk(cmd, target)

        return heuristic_risk(cmd, target)

    def evaluate(
        self,
        cmd: ActionCommand,
        *,
        mode: Mode,
        target: ElementNode | None = None,
    ) -> Verdict:
        """Synchronously evaluate command safety (uses offline heuristic for Tier 3)."""
        effective_target = target or cmd.args.get("element")
        if not isinstance(effective_target, ElementNode):
            effective_target = None

        if mode == "guide" and cmd.verb not in GUIDE_ALLOWED_VERBS:
            return Verdict("deny", 10, f"guide mode forbids mutating verb {cmd.verb!r}")

        # Tier 1: Hard deny (never bypassed by confirmations=False)
        if deny_reason := self._hard_deny_reason(cmd, effective_target):
            return Verdict("deny", 10, deny_reason)

        # Tier 2: Always confirm rules
        if confirm_reason := self._always_confirm_reason(cmd):
            return Verdict("confirm" if self.confirmations else "allow", 8, confirm_reason)

        # Tier 3: Offline risk heuristic
        score, reason = heuristic_risk(cmd, effective_target)

        # Tier 4: Element-name floor
        floor_word = _element_risk_word(effective_target)
        if floor_word is not None:
            score = max(score, 8)
            return Verdict(
                "confirm" if self.confirmations else "allow",
                score,
                f"target element floor triggered ({floor_word})",
            )

        if score >= self.risk_threshold:
            return Verdict("confirm" if self.confirmations else "allow", score, reason)

        return Verdict("allow", score, reason)

    async def evaluate_async(
        self,
        cmd: ActionCommand,
        *,
        mode: Mode,
        target: ElementNode | None = None,
    ) -> Verdict:
        """Asynchronously evaluate command safety (supports async risk_evaluator)."""
        effective_target = target or cmd.args.get("element")
        if not isinstance(effective_target, ElementNode):
            effective_target = None

        if mode == "guide" and cmd.verb not in GUIDE_ALLOWED_VERBS:
            return Verdict("deny", 10, f"guide mode forbids mutating verb {cmd.verb!r}")

        if deny_reason := self._hard_deny_reason(cmd, effective_target):
            return Verdict("deny", 10, deny_reason)

        if confirm_reason := self._always_confirm_reason(cmd):
            return Verdict("confirm" if self.confirmations else "allow", 8, confirm_reason)

        score, reason = await self._score_risk(cmd, effective_target)

        floor_word = _element_risk_word(effective_target)
        if floor_word is not None:
            score = max(score, 8)
            return Verdict(
                "confirm" if self.confirmations else "allow",
                score,
                f"target element floor triggered ({floor_word})",
            )

        if score >= self.risk_threshold:
            return Verdict("confirm" if self.confirmations else "allow", score, reason)

        return Verdict("allow", score, reason)

    async def authorize(
        self,
        cmd: ActionCommand,
        *,
        mode: Mode,
        target: ElementNode | None = None,
        confirmed: bool = False,
    ) -> Verdict:
        """Evaluate and, if confirm is required, invoke confirm_callback or check confirmed."""
        verdict = await self.evaluate_async(cmd, mode=mode, target=target)
        if verdict.decision != "confirm":
            return verdict

        if mode == "dry-run":
            return Verdict("confirm", verdict.risk, f"dry-run would ask: {verdict.reason}")

        if confirmed:
            return Verdict("allow", verdict.risk, f"confirmed: {verdict.reason}")

        if self._confirm_callback is not None:
            res = self._confirm_callback(cmd, verdict)
            approved = await res if inspect.isawaitable(res) else res
            if approved:
                return Verdict("allow", verdict.risk, f"confirmed: {verdict.reason}")
            return Verdict("deny", verdict.risk, f"confirmation declined ({describe_command(cmd)})")

        return Verdict("confirm", verdict.risk, verdict.reason)
