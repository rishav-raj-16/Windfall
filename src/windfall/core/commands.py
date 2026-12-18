"""Line-oriented desktop command grammar, Windows key normalization, and parser."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .types import ElementNode

MAX_WAIT_MS = 10_000
MAX_TYPE_CHARS = 2_000
MAX_LABEL_CHARS = 120

ELEMENT_VERBS: frozenset[str] = frozenset({"el_press", "el_type", "el_focus"})
MUTATING_VERBS: frozenset[str] = (
    frozenset({"click", "double", "drag", "scroll", "type", "press", "hold", "open", "focus_window"})
    | ELEMENT_VERBS
)
GUIDE_ALLOWED_VERBS: frozenset[str] = frozenset({"say", "done", "wait", "point", "el_point"})

MODIFIER_KEYS: frozenset[str] = frozenset({"ctrl", "alt", "shift", "win"})

_KEY_ALIASES: dict[str, str] = {
    "control": "ctrl",
    "ctrl": "ctrl",
    "lctrl": "ctrl",
    "rctrl": "rctrl",
    "rightctrl": "rctrl",
    "rightcontrol": "rctrl",
    "option": "alt",
    "alt": "alt",
    "lalt": "alt",
    "ralt": "ralt",
    "rightalt": "ralt",
    "rightoption": "ralt",
    "cmd": "win",
    "command": "win",
    "super": "win",
    "meta": "win",
    "win": "win",
    "windows": "win",
    "lwin": "win",
    "rwin": "rwin",
    "rightwin": "rwin",
    "shift": "shift",
    "lshift": "shift",
    "rshift": "rshift",
    "rightshift": "rshift",
    "return": "enter",
    "enter": "enter",
    "esc": "escape",
    "escape": "escape",
    "del": "delete",
    "delete": "delete",
    "forwarddelete": "delete",
    "bs": "backspace",
    "bksp": "backspace",
    "backspace": "backspace",
    "pgup": "pageup",
    "pageup": "pageup",
    "pgdn": "pagedown",
    "pagedown": "pagedown",
    "spacebar": "space",
    "space": "space",
    "tab": "tab",
    "home": "home",
    "end": "end",
    "left": "left",
    "right": "right",
    "up": "up",
    "down": "down",
    "capslock": "capslock",
    "insert": "insert",
    "ins": "insert",
    "printscreen": "printscreen",
    "prtsc": "printscreen",
    "apps": "apps",
    "menu": "apps",
}

_VALID_SINGLE_KEYS: frozenset[str] = (
    frozenset("abcdefghijklmnopqrstuvwxyz0123456789`-=[]\\;',./")
    | frozenset(f"f{i}" for i in range(1, 25))
    | frozenset(_KEY_ALIASES.values())
    | frozenset({"volumeup", "volumedown", "mute"})
)

_VERB_ALIASES: dict[str, str] = {
    "doubleclick": "double",
    "double_click": "double",
    "dblclick": "double",
    "rightclick": "click_right",
    "right_click": "click_right",
    "mouse_move": "move",
    "hover": "move",
    "key": "press",
    "hotkey": "press",
    "keypress": "press",
    "sleep": "wait",
    "finish": "done",
    "write": "type",
}

_VALID_BUTTONS = frozenset({"left", "right", "middle"})

_LEADING_NOISE_RE = re.compile(r"^\s*(?:[-*•]+|\d+[.)])\s+")
_ELEMENT_REF_RE = re.compile(r"^#(\d{1,6})(?:\s+(.*))?$", re.S)
_REPEAT_RE = re.compile(r"^x(\d+)$", re.I)


class CommandError(ValueError):
    """Raised when a command line is malformed or references an invalid/blocked target."""


@dataclass(frozen=True)
class ActionCommand:
    """Parsed desktop command ready for safety evaluation and OS execution."""

    verb: str
    args: dict[str, Any]
    raw: str


def normalize_key(key: str) -> str:
    """Normalize a key token to Windfall's canonical Windows key name."""
    cleaned = key.strip().lower().replace("-", "").replace("_", "")
    if len(key.strip()) == 1 and key.strip().lower() in _VALID_SINGLE_KEYS:
        return key.strip().lower()
    mapped = _KEY_ALIASES.get(cleaned, cleaned)
    if mapped not in _VALID_SINGLE_KEYS:
        raise CommandError(f"Unknown key name: {key!r}")
    return mapped


def parse_key_combo(expr: str) -> list[str]:
    """Parse a key combo such as 'ctrl+shift+t' or 'alt+f4' into canonical key names."""
    raw_expr = expr.strip()
    if not raw_expr:
        raise CommandError("Empty key expression")
    # Support literal '+' key as 'ctrl++' or '+' alone
    if raw_expr == "+":
        return ["="]
    parts = [p for p in raw_expr.split("+") if p != ""]
    if not parts:
        raise CommandError(f"Invalid key combo: {expr!r}")
    return [normalize_key(part) for part in parts]


_ESCAPE_MAP: dict[str, str] = {
    "\\": "\\",
    '"': '"',
    "'": "'",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}


def _unquote_string(text: str) -> tuple[str, str]:
    """Parse a quoted string literal at the start of text, preserving Windows path backslashes."""
    s = text.strip()
    if not s:
        raise CommandError("Expected quoted string")
    normalized = (
        s.replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
    )
    quote_char = normalized[0]
    if quote_char not in ('"', "'"):
        return normalized, ""

    chars: list[str] = []
    idx = 1
    while idx < len(normalized):
        ch = normalized[idx]
        if ch == "\\":
            if idx + 1 >= len(normalized):
                raise CommandError("Unterminated escape in quoted string")
            nxt = normalized[idx + 1]
            if nxt in _ESCAPE_MAP:
                chars.append(_ESCAPE_MAP[nxt])
            else:
                chars.append("\\" + nxt)
            idx += 2
            continue
        if ch == quote_char:
            return "".join(chars), normalized[idx + 1 :].strip()
        chars.append(ch)
        idx += 1

    raise CommandError("Unterminated quoted string")


def _strip_formatting(line: str) -> str:
    s = line.strip()
    s = _LEADING_NOISE_RE.sub("", s).strip()
    if s.startswith("`") and s.endswith("`") and len(s) >= 2:
        s = s[1:-1].strip()
    return s


def _split_verb_and_rest(line: str) -> tuple[str, str]:
    # Support function-call style like click(100, 200)
    call_match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\((.*)\)$", line)
    if call_match:
        verb = call_match.group(1).lower()
        rest = call_match.group(2).replace(",", " ").strip()
        return verb, rest
    parts = line.split(None, 1)
    verb = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""
    return verb, rest


def _parse_ints(rest: str, expected: int, verb: str) -> list[int]:
    tokens = [tok.strip() for tok in rest.replace(",", " ").split() if tok.strip()]
    if len(tokens) < expected:
        raise CommandError(f"{verb} requires {expected} integer arguments, got {len(tokens)}")
    out: list[int] = []
    for tok in tokens[:expected]:
        try:
            out.append(int(round(float(tok))))
        except ValueError as exc:
            raise CommandError(f"{verb} expected integer argument, got {tok!r}") from exc
    return out


_CONTROL_NAME_ALIASES: dict[str, tuple[str, ...]] = {
    "0": ("zero", "0"),
    "1": ("one", "1"),
    "2": ("two", "2"),
    "3": ("three", "3"),
    "4": ("four", "4"),
    "5": ("five", "5"),
    "6": ("six", "6"),
    "7": ("seven", "7"),
    "8": ("eight", "8"),
    "9": ("nine", "9"),
    "+": ("plus", "add", "+"),
    "-": ("minus", "subtract", "-"),
    "*": ("multiply by", "multiply", "*"),
    "x": ("multiply by", "multiply"),
    "×": ("multiply by", "multiply"),
    "/": ("divide by", "divide", "/"),
    "÷": ("divide by", "divide"),
    "=": ("equals", "equal", "="),
    "%": ("percent", "%"),
    ".": ("decimal separator", "decimal", "."),
    "c": ("clear",),
    "ce": ("clear entry",),
}


def _resolve_element_by_label(
    label: str,
    elements: dict[int, ElementNode] | None,
    *,
    acting: bool = True,
) -> ElementNode | None:
    """Match a UIA control by its display name, automation_id, or calculator symbol alias."""
    if not elements or not label.strip():
        return None
    q = label.strip().lower()
    candidates = _CONTROL_NAME_ALIASES.get(q, (q,))
    pool = list(elements.values())
    # Prefer interactive controls with UIA patterns over static labels/containers
    ordered = sorted(pool, key=lambda n: (0 if n.patterns else 1, n.id))

    for cand in candidates:
        for node in ordered:
            name_low = node.name.strip().lower()
            aid_low = node.automation_id.strip().lower()
            if name_low == cand or aid_low == cand:
                if acting and node.is_password:
                    raise CommandError(f"Refused to act on password element #{node.id}")
                return node

    if len(q) >= 3:
        for node in ordered:
            name_low = node.name.strip().lower()
            if q in name_low:
                if acting and node.is_password:
                    raise CommandError(f"Refused to act on password element #{node.id}")
                return node
    return None


def _resolve_element(el_id: int, elements: dict[int, ElementNode] | None, *, acting: bool) -> ElementNode:
    if elements is None:
        raise CommandError(f"Element #{el_id} referenced, but no UIA element table is loaded")
    node = elements.get(el_id)
    if node is None:
        raise CommandError(f"Element #{el_id} was not found in the active UIA element table")
    if acting and node.is_password:
        raise CommandError(f"Refused to act on password element #{el_id}")
    return node


def parse_command(line: str, elements: dict[int, ElementNode] | None = None) -> ActionCommand | None:
    """Parse one line into an ActionCommand, or return None for blank/comment lines."""
    raw = line.strip()
    cleaned = _strip_formatting(raw)
    if not cleaned or cleaned.startswith("#") or cleaned.startswith("```"):
        return None

    verb, rest = _split_verb_and_rest(cleaned)
    verb = _VERB_ALIASES.get(verb, verb)

    if verb == "click_right":
        coords = _parse_ints(rest, 2, "click")
        return ActionCommand("click", {"x": coords[0], "y": coords[1], "button": "right", "clicks": 1}, raw)

    if verb in {"click", "press", "type", "focus", "point"}:
        if rest.startswith("#") and not _ELEMENT_REF_RE.match(rest):
            raise CommandError(
                "Element reference must be a numeric ID (e.g. #1), not a placeholder like #N"
            )
        el_match = _ELEMENT_REF_RE.match(rest)
        if el_match:
            el_id = int(el_match.group(1))
            tail = (el_match.group(2) or "").strip()
            if verb in {"click", "press"}:
                node = _resolve_element(el_id, elements, acting=True)
                # Rescue mismatched #ID when the model also wrote the button's exact label
                # (e.g. `click #1 "1"` where #1 is TitleBar and #38 is button 'One').
                if tail and (tail[0] in ('"', "'", "\u201c")):
                    hint, _ = _unquote_string(tail)
                    if hint and (not node.patterns or node.role in {"window", "group"}):
                        rescued = _resolve_element_by_label(hint, elements, acting=True)
                        if rescued is not None:
                            node = rescued
                            el_id = rescued.id
                return ActionCommand("el_press", {"element_id": el_id, "element": node}, raw)
            if verb == "focus":
                node = _resolve_element(el_id, elements, acting=True)
                return ActionCommand("el_focus", {"element_id": el_id, "element": node}, raw)
            if verb == "type":
                node = _resolve_element(el_id, elements, acting=True)
                text, _ = _unquote_string(tail)
                if len(text) > MAX_TYPE_CHARS:
                    raise CommandError(f"Typed text exceeds {MAX_TYPE_CHARS} characters")
                return ActionCommand("el_type", {"element_id": el_id, "element": node, "text": text}, raw)
            if verb == "point":
                node = _resolve_element(el_id, elements, acting=False)
                label = ""
                if tail:
                    label, _ = _unquote_string(tail)
                return ActionCommand(
                    "el_point",
                    {"element_id": el_id, "element": node, "label": label[:MAX_LABEL_CHARS]},
                    raw,
                )

    # Support quoted control-name targeting: click "Seven", press "Equals", focus "Calculator"
    if verb in {"click", "press", "focus"} and rest[:1] in ('"', "'", "\u201c"):
        target_name, _ = _unquote_string(rest)
        if verb == "focus":
            matched_el = _resolve_element_by_label(target_name, elements, acting=True)
            if matched_el is not None:
                return ActionCommand(
                    "el_focus",
                    {"element_id": matched_el.id, "element": matched_el},
                    raw,
                )
            if not target_name.strip():
                raise CommandError("focus requires #ID or a non-empty window name")
            return ActionCommand("focus_window", {"window": target_name.strip()}, raw)
        matched_el = _resolve_element_by_label(target_name, elements, acting=True)
        if matched_el is not None:
            return ActionCommand("el_press", {"element_id": matched_el.id, "element": matched_el}, raw)
        if verb == "click":
            raise CommandError(f"No UIA control matching {target_name!r} in the active window")

    if verb == "move":
        x, y = _parse_ints(rest, 2, "move")
        return ActionCommand("move", {"x": x, "y": y}, raw)

    if verb == "click":
        # Strip optional trailing quoted label/comment (e.g. click 15 960 "Open Start")
        click_head = re.sub(r'\s+["\u201c\'][^"\u201d\']*["\u201d\']\s*$', "", rest).strip()
        tokens = [t.strip() for t in click_head.replace(",", " ").split() if t.strip()]
        if len(tokens) < 2:
            raise CommandError("click requires X Y [left|right|middle] [xN]")
        x, y = _parse_ints(" ".join(tokens[:2]), 2, "click")
        button = "left"
        clicks = 1
        for tok in tokens[2:]:
            low = tok.lower()
            if low in _VALID_BUTTONS:
                button = low
            elif m := _REPEAT_RE.match(low):
                clicks = max(1, min(3, int(m.group(1))))
            else:
                raise CommandError(f"Unexpected click option: {tok!r}")
        return ActionCommand("click", {"x": x, "y": y, "button": button, "clicks": clicks}, raw)

    if verb == "double":
        x, y = _parse_ints(rest, 2, "double")
        return ActionCommand("double", {"x": x, "y": y, "button": "left", "clicks": 2}, raw)

    if verb == "drag":
        x1, y1, x2, y2 = _parse_ints(rest, 4, "drag")
        return ActionCommand("drag", {"x1": x1, "y1": y1, "x2": x2, "y2": y2}, raw)

    if verb == "scroll":
        x, y, dx, dy = _parse_ints(rest, 4, "scroll")
        return ActionCommand("scroll", {"x": x, "y": y, "dx": dx, "dy": dy}, raw)

    if verb == "type":
        text, _ = _unquote_string(rest)
        if len(text) > MAX_TYPE_CHARS:
            raise CommandError(f"Typed text exceeds {MAX_TYPE_CHARS} characters")
        return ActionCommand("type", {"text": text}, raw)

    if verb == "press":
        keys = parse_key_combo(rest)
        return ActionCommand("press", {"keys": keys}, raw)

    if verb == "hold":
        tokens = rest.lower().split()
        if not tokens:
            raise CommandError("hold requires KEY or 'mouse [button]'")
        if tokens[0] == "mouse":
            btn = tokens[1] if len(tokens) > 1 else "left"
            if btn not in _VALID_BUTTONS:
                raise CommandError(f"Invalid mouse button: {btn!r}")
            return ActionCommand("hold", {"target": "mouse", "button": btn}, raw)
        key = normalize_key(tokens[0])
        return ActionCommand("hold", {"target": "key", "key": key}, raw)

    if verb == "release":
        tokens = rest.lower().split()
        if not tokens:
            raise CommandError("release requires KEY, 'mouse [button]', or 'all'")
        if tokens[0] == "all":
            return ActionCommand("release", {"target": "all"}, raw)
        if tokens[0] == "mouse":
            btn = tokens[1] if len(tokens) > 1 else "left"
            if btn not in _VALID_BUTTONS:
                raise CommandError(f"Invalid mouse button: {btn!r}")
            return ActionCommand("release", {"target": "mouse", "button": btn}, raw)
        key = normalize_key(tokens[0])
        return ActionCommand("release", {"target": "key", "key": key}, raw)

    if verb == "wait":
        (ms,) = _parse_ints(rest, 1, "wait")
        ms = max(0, min(MAX_WAIT_MS, ms))
        return ActionCommand("wait", {"ms": ms}, raw)

    if verb in {"open", "say", "done"}:
        val, _ = _unquote_string(rest)
        if verb == "open" and not val.strip():
            raise CommandError("open requires a non-empty app or target name")
        key_name = "app" if verb == "open" else ("summary" if verb == "done" else "text")
        return ActionCommand(verb, {key_name: val}, raw)

    if verb == "point":
        tokens = [t.strip() for t in rest.replace(",", " ").split() if t.strip()]
        if len(tokens) < 2:
            raise CommandError("point requires X Y [\"label\"] or #N [\"label\"]")
        x, y = _parse_ints(" ".join(tokens[:2]), 2, "point")
        label = ""
        # Extract optional trailing quoted string if present
        m_coords = re.match(r"^\s*-?\d+(?:\.\d+)?(?:\s*,\s*|\s+)-?\d+(?:\.\d+)?\s*(.*)$", rest)
        if m_coords and m_coords.group(1).strip():
            label, _ = _unquote_string(m_coords.group(1).strip())
        return ActionCommand("point", {"x": x, "y": y, "label": label[:MAX_LABEL_CHARS]}, raw)

    raise CommandError(f"Unknown command verb: {verb!r}")


def describe_command(cmd: ActionCommand) -> str:
    """Return a plain-English description of an ActionCommand for confirmation prompts."""
    v = cmd.verb
    a = cmd.args
    if v == "el_press":
        el: ElementNode = a["element"]
        return f"Press #{el.id} ({el.role} {el.name!r})".strip()
    if v == "el_type":
        el = a["element"]
        return f"Type into #{el.id} ({el.role} {el.name!r})"
    if v == "el_focus":
        el = a["element"]
        return f"Focus #{el.id} ({el.role} {el.name!r})"
    if v == "click":
        return f"{a['button'].title()} click x{a['clicks']} at ({a['x']}, {a['y']})"
    if v == "double":
        return f"Double click at ({a['x']}, {a['y']})"
    if v == "drag":
        return f"Drag from ({a['x1']}, {a['y1']}) to ({a['x2']}, {a['y2']})"
    if v == "scroll":
        return f"Scroll ({a['dx']}, {a['dy']}) at ({a['x']}, {a['y']})"
    if v == "type":
        preview = a["text"][:40] + ("..." if len(a["text"]) > 40 else "")
        return f"Type {preview!r}"
    if v == "press":
        return f"Press {'+'.join(a['keys'])}"
    if v == "hold":
        what = f"mouse {a['button']}" if a["target"] == "mouse" else a["key"]
        return f"Hold {what}"
    if v == "release":
        return f"Release {a['target']}"
    if v == "open":
        return f"Open {a['app']!r}"
    if v == "focus_window":
        return f"Focus window {a['window']!r}"
    if v == "point":
        lbl = f" — {a['label']}" if a.get("label") else ""
        return f"Point at ({a['x']}, {a['y']}){lbl}"
    if v == "el_point":
        el = a["element"]
        lbl = f" — {a['label']}" if a.get("label") else ""
        return f"Highlight #{el.id} ({el.role} {el.name!r}){lbl}"
    if v == "say":
        return f"Say: {a['text']}"
    if v == "wait":
        return f"Wait {a['ms']} ms"
    if v == "done":
        return f"Done: {a['summary']}"
    return cmd.raw
