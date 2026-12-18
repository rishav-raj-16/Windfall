"""Windows UI Automation (IUIAutomation) tree inspection and background pattern invocation."""

from __future__ import annotations

import ctypes
import sys
from collections import deque
from typing import Any, Literal, Sequence

from ..core.types import ElementNode, ExecResult
from .dpi import ensure_dpi_aware

# UIA ControlType IDs (UIAutomationClient.h)
_CONTROL_ROLES: dict[int, str] = {
    50000: "button",
    50001: "calendar",
    50002: "checkbox",
    50003: "combobox",
    50004: "edit",
    50005: "hyperlink",
    50006: "image",
    50007: "listitem",
    50008: "list",
    50009: "menu",
    50010: "menubar",
    50011: "menuitem",
    50012: "progressbar",
    50013: "radiobutton",
    50014: "scrollbar",
    50015: "slider",
    50016: "spinner",
    50017: "statusbar",
    50018: "tab",
    50019: "tabitem",
    50020: "text",
    50021: "toolbar",
    50022: "tooltip",
    50023: "tree",
    50024: "treeitem",
    50025: "custom",
    50026: "group",
    50027: "thumb",
    50028: "datagrid",
    50029: "dataitem",
    50030: "document",
    50031: "splitbutton",
    50032: "window",
    50033: "pane",
    50034: "header",
    50035: "headeritem",
    50036: "table",
    50037: "titlebar",
    50038: "separator",
}

# UIA Property IDs
_UIA_NAME_PROP = 30005
_UIA_CONTROL_TYPE_PROP = 30003
_UIA_AUTOMATION_ID_PROP = 30011
_UIA_CLASS_NAME_PROP = 30012
_UIA_BOUNDING_RECT_PROP = 30001
_UIA_IS_ENABLED_PROP = 30010
_UIA_IS_OFFSCREEN_PROP = 30022
_UIA_IS_PASSWORD_PROP = 30019
_UIA_HAS_FOCUS_PROP = 30008

# UIA Pattern IDs
_UIA_INVOKE_PATTERN = 10000
_UIA_SELECTION_ITEM_PATTERN = 10010
_UIA_EXPAND_COLLAPSE_PATTERN = 10005
_UIA_TOGGLE_PATTERN = 10015
_UIA_VALUE_PATTERN = 10002

_INTERACTIVE_ROLES: frozenset[str] = frozenset(
    {
        "button",
        "checkbox",
        "combobox",
        "edit",
        "hyperlink",
        "listitem",
        "menuitem",
        "radiobutton",
        "slider",
        "spinner",
        "splitbutton",
        "tabitem",
        "treeitem",
        "document",
    }
)


def should_skip_element(is_offscreen: bool, rect: tuple[int, int, int, int]) -> bool:
    """Return True if an element is offscreen or has non-positive bounding size."""
    if is_offscreen:
        return True
    _, _, w, h = rect
    return w <= 0 or h <= 0


def build_element_nodes(raw_items: Sequence[dict[str, Any]], max_elements: int = 120) -> list[ElementNode]:
    """Convert raw UIA metadata dicts into numbered ElementNodes, scrubbing password values."""
    nodes: list[ElementNode] = []
    for item in raw_items:
        if len(nodes) >= max_elements:
            break
        rect = tuple(int(v) for v in item.get("rect", (0, 0, 0, 0)))
        if len(rect) != 4:
            continue
        is_offscreen = bool(item.get("is_offscreen", False))
        if should_skip_element(is_offscreen, rect):
            continue
        is_password = bool(item.get("is_password", False))
        role = str(item.get("role") or "element")
        name = str(item.get("name") or "").strip()
        auto_id = str(item.get("automation_id") or "").strip()
        if not name and not auto_id and role not in _INTERACTIVE_ROLES:
            continue

        x, y, w, h = rect
        nodes.append(
            ElementNode(
                id=len(nodes) + 1,
                role=role,
                name=name,
                automation_id=auto_id,
                class_name=str(item.get("class_name") or "").strip(),
                ancestor_name=str(item.get("ancestor_name") or "").strip(),
                hwnd=int(item.get("hwnd", 0)),
                x=x,
                y=y,
                width=w,
                height=h,
                is_enabled=bool(item.get("is_enabled", True)),
                is_offscreen=False,
                is_password=is_password,
                has_focus=bool(item.get("has_focus", False)),
                value=None if is_password else item.get("value"),
                patterns=tuple(item.get("patterns") or ()),
                runtime_id=tuple(int(r) for r in (item.get("runtime_id") or ())),
            )
        )
    return nodes


def _rect_from_uia_bounds(bounds: Any) -> tuple[int, int, int, int]:
    if bounds is None:
        return (0, 0, 0, 0)
    if hasattr(bounds, "left") and hasattr(bounds, "right"):
        left = int(bounds.left)
        top = int(bounds.top)
        width = int(bounds.right) - left
        height = int(bounds.bottom) - top
    elif isinstance(bounds, (tuple, list)) and len(bounds) == 4:
        left = int(round(float(bounds[0])))
        top = int(round(float(bounds[1])))
        width = int(round(float(bounds[2])))
        height = int(round(float(bounds[3])))
    else:
        return (0, 0, 0, 0)
    if width <= 0 or height <= 0:
        return (0, 0, 0, 0)
    return (left, top, width, height)


class UIAInspector:
    """Lazy-initialized Windows UI Automation client via comtypes."""

    def __init__(self) -> None:
        self._uia: Any = None
        self._mod: Any = None

    def _ensure_uia(self) -> tuple[Any, Any]:
        if sys.platform != "win32":
            raise RuntimeError("UIAInspector is only available on Windows")
        ensure_dpi_aware()
        if self._uia is not None and self._mod is not None:
            return self._uia, self._mod

        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        mod = comtypes.client.GetModule("UIAutomationCore.dll")
        uia = comtypes.client.CreateObject(
            "{ff48dba4-60ef-4201-aa87-54103eef594e}",
            interface=mod.IUIAutomation,
        )
        self._uia = uia
        self._mod = mod
        return uia, mod

    def check_available(self) -> tuple[bool, str]:
        """Verify UIAutomationCore COM initialization succeeds."""
        try:
            self._ensure_uia()
            return True, "IUIAutomation ready"
        except Exception as exc:
            return False, f"UIA unavailable: {exc}"

    def _build_cache_request(self, uia: Any, mod: Any) -> Any:
        req = uia.CreateCacheRequest()
        for prop_id in (
            _UIA_NAME_PROP,
            _UIA_CONTROL_TYPE_PROP,
            _UIA_AUTOMATION_ID_PROP,
            _UIA_CLASS_NAME_PROP,
            _UIA_BOUNDING_RECT_PROP,
            _UIA_IS_ENABLED_PROP,
            _UIA_IS_OFFSCREEN_PROP,
            _UIA_IS_PASSWORD_PROP,
            _UIA_HAS_FOCUS_PROP,
        ):
            req.AddProperty(prop_id)
        # Never cache ValuePattern.Value so password secrets never cross COM in bulk.
        for pat_id in (
            _UIA_INVOKE_PATTERN,
            _UIA_SELECTION_ITEM_PATTERN,
            _UIA_EXPAND_COLLAPSE_PATTERN,
            _UIA_TOGGLE_PATTERN,
            _UIA_VALUE_PATTERN,
        ):
            req.AddPattern(pat_id)
        req.TreeScope = mod.TreeScope_Element
        return req

    def _read_cached_meta(self, el: Any, hwnd: int, ancestor_name: str) -> dict[str, Any]:
        ctrl_id = int(el.CachedControlType or 0)
        role = _CONTROL_ROLES.get(ctrl_id, f"control_{ctrl_id}")
        is_password = bool(el.CachedIsPassword)
        rect = _rect_from_uia_bounds(el.CachedBoundingRectangle)

        patterns: list[str] = []
        for pat_id, label in (
            (_UIA_INVOKE_PATTERN, "Invoke"),
            (_UIA_TOGGLE_PATTERN, "Toggle"),
            (_UIA_SELECTION_ITEM_PATTERN, "SelectionItem"),
            (_UIA_EXPAND_COLLAPSE_PATTERN, "ExpandCollapse"),
            (_UIA_VALUE_PATTERN, "Value"),
        ):
            try:
                if el.GetCachedPattern(pat_id):
                    patterns.append(label)
            except Exception:
                pass

        value: str | None = None
        if not is_password and "Value" in patterns:
            try:
                val_pat = el.GetCachedPattern(_UIA_VALUE_PATTERN)
                if val_pat:
                    raw_val = getattr(val_pat, "CurrentValue", None)
                    if isinstance(raw_val, str):
                        value = raw_val[:200]
            except Exception:
                value = None

        runtime_id: tuple[int, ...] = ()
        try:
            rt = el.GetRuntimeId()
            if rt:
                runtime_id = tuple(int(x) for x in rt)
        except Exception:
            runtime_id = ()

        return {
            "role": role,
            "name": str(el.CachedName or ""),
            "automation_id": str(el.CachedAutomationId or ""),
            "class_name": str(el.CachedClassName or ""),
            "ancestor_name": ancestor_name,
            "hwnd": hwnd,
            "rect": rect,
            "is_enabled": bool(el.CachedIsEnabled),
            "is_offscreen": bool(el.CachedIsOffscreen),
            "is_password": is_password,
            "has_focus": bool(el.CachedHasKeyboardFocus),
            "value": None if is_password else value,
            "patterns": tuple(patterns),
            "runtime_id": runtime_id,
        }

    def inspect_window(
        self,
        hwnd: int,
        *,
        max_elements: int = 120,
        max_depth: int = 14,
    ) -> list[ElementNode]:
        """Walk visible ControlView UIA elements inside ``hwnd`` safely."""
        uia, mod = self._ensure_uia()
        cache_req = self._build_cache_request(uia, mod)
        walker = uia.ControlViewWalker
        root = uia.ElementFromHandleBuildCache(ctypes.c_void_p(hwnd), cache_req)
        if not root:
            return []

        raw_items: list[dict[str, Any]] = []
        queue: deque[tuple[Any, int, str]] = deque([(root, 0, "")])
        visited = 0
        visit_cap = max(max_elements * 12, 800)

        while queue and len(raw_items) < max_elements * 4 and visited < visit_cap:
            el, depth, ancestor = queue.popleft()
            visited += 1
            try:
                meta = self._read_cached_meta(el, hwnd, ancestor)
            except Exception:
                continue

            if depth > 0:
                raw_items.append(meta)

            # Never descend into password containers
            if meta["is_password"] or depth >= max_depth:
                continue

            next_ancestor = meta["name"].strip() or ancestor
            try:
                child = walker.GetFirstChildElementBuildCache(el, cache_req)
            except Exception:
                child = None

            while child and len(queue) < visit_cap:
                queue.append((child, depth + 1, next_ancestor))
                try:
                    child = walker.GetNextSiblingElementBuildCache(child, cache_req)
                except Exception:
                    break

        return build_element_nodes(raw_items, max_elements=max_elements)

    def _find_matching_element(self, hwnd: int, target: ElementNode) -> Any | None:
        uia, mod = self._ensure_uia()
        cache_req = self._build_cache_request(uia, mod)
        root = uia.ElementFromHandleBuildCache(ctypes.c_void_p(hwnd), cache_req)
        if not root:
            return None

        if target.runtime_id:
            try:
                cond = uia.CreatePropertyCondition(30000, list(target.runtime_id))
                found = root.FindFirst(mod.TreeScope_Subtree, cond)
                if found:
                    return found
            except Exception:
                pass

        walker = uia.ControlViewWalker
        queue: deque[Any] = deque([root])
        steps = 0
        while queue and steps < 800:
            el = queue.popleft()
            steps += 1
            try:
                name = str(el.CachedName or "").strip()
                auto_id = str(el.CachedAutomationId or "").strip()
                ctrl_id = int(el.CachedControlType or 0)
                role = _CONTROL_ROLES.get(ctrl_id, "")
                rect = _rect_from_uia_bounds(el.CachedBoundingRectangle)
                is_pw = bool(el.CachedIsPassword)
            except Exception:
                continue

            if is_pw and rect == target.rect:
                return el

            name_match = (not target.name) or (name == target.name)
            id_match = (not target.automation_id) or (auto_id == target.automation_id)
            role_match = (not target.role) or (role == target.role)
            if name_match and id_match and role_match and rect == target.rect:
                return el

            if is_pw:
                continue
            try:
                child = walker.GetFirstChildElementBuildCache(el, cache_req)
            except Exception:
                child = None
            while child:
                queue.append(child)
                try:
                    child = walker.GetNextSiblingElementBuildCache(child, cache_req)
                except Exception:
                    break
        return None

    def act_on_element(
        self,
        hwnd: int,
        target: ElementNode,
        action: Literal["press", "type", "focus"],
        text: str | None = None,
    ) -> ExecResult:
        """Execute a background UIA pattern action without moving the cursor."""
        if target.is_password:
            return ExecResult(ok=False, via="uia", error="Refused to act on password element")
        try:
            _, mod = self._ensure_uia()
            el = self._find_matching_element(hwnd, target)
            if not el:
                return ExecResult(ok=False, via="uia", error=f"Element #{target.id} is no longer present")
            if bool(el.CurrentIsPassword):
                return ExecResult(ok=False, via="uia", error="Refused: target resolved to a password field")
            if not bool(el.CurrentIsEnabled):
                return ExecResult(ok=False, via="uia", error=f"Element #{target.id} is disabled")

            if action == "focus":
                el.SetFocus()
                return ExecResult(ok=True, via="uia-focus", detail=f"Focused #{target.id}")

            if action == "type":
                val_raw = el.GetCurrentPattern(_UIA_VALUE_PATTERN)
                if val_raw:
                    val_pat = val_raw.QueryInterface(mod.IUIAutomationValuePattern)
                    val_pat.SetValue(text or "")
                    return ExecResult(ok=True, via="uia-value", detail=f"Set value on #{target.id}")
                return ExecResult(ok=False, via="uia", error=f"Element #{target.id} lacks ValuePattern")

            # action == "press"
            for pat_id, iface_name, method_name, via in (
                (_UIA_INVOKE_PATTERN, "IUIAutomationInvokePattern", "Invoke", "uia-invoke"),
                (_UIA_TOGGLE_PATTERN, "IUIAutomationTogglePattern", "Toggle", "uia-toggle"),
                (_UIA_SELECTION_ITEM_PATTERN, "IUIAutomationSelectionItemPattern", "Select", "uia-select"),
            ):
                raw = el.GetCurrentPattern(pat_id)
                if raw:
                    pat = raw.QueryInterface(getattr(mod, iface_name))
                    getattr(pat, method_name)()
                    return ExecResult(ok=True, via=via, detail=f"Activated #{target.id} via {via}")

            exp_raw = el.GetCurrentPattern(_UIA_EXPAND_COLLAPSE_PATTERN)
            if exp_raw:
                exp_pat = exp_raw.QueryInterface(mod.IUIAutomationExpandCollapsePattern)
                state = int(exp_pat.CurrentExpandCollapseState)
                if state == 0:
                    exp_pat.Expand()
                else:
                    exp_pat.Collapse()
                return ExecResult(ok=True, via="uia-expand", detail=f"Toggled expand on #{target.id}")

            el.SetFocus()
            return ExecResult(
                ok=False,
                via="uia",
                error=(
                    f"#{target.id} ({target.role} {target.name!r}) is not clickable. "
                    "Element IDs are NOT digits on screen: find the row whose name matches "
                    "(e.g. name='Seven') and use its #ID with an [Invoke] pattern."
                ),
            )
        except Exception as exc:
            return ExecResult(ok=False, via="uia", error=str(exc))
