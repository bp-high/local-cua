"""The frontmost app's controls via the macOS Accessibility API.

Gives fast deciders a numbered table of what is on screen (role, label, value,
position), and lets the agent press or focus a control directly. Needs the
Accessibility permission the agent already uses for input. Chrome and Electron
apps only expose their web content after AXManualAccessibility is set, which
``snapshot`` does once per app.
"""

from __future__ import annotations

import time
from collections import deque
from typing import Optional

from ApplicationServices import (  # type: ignore
    AXUIElementCopyAttributeValue,
    AXUIElementCopyElementAtPosition,
    AXUIElementCreateApplication,
    AXUIElementCreateSystemWide,
    AXUIElementPerformAction,
    AXUIElementSetAttributeValue,
    AXUIElementSetMessagingTimeout,
    AXValueGetValue,
    kAXValueCGPointType,
    kAXValueCGSizeType,
)

from localcua.decide.base import Element, Observation

CLICK_ROLES = {
    "AXButton", "AXLink", "AXMenuItem", "AXMenuButton", "AXPopUpButton", "AXCheckBox",
    "AXRadioButton", "AXDisclosureTriangle", "AXCell", "AXRow", "AXTab",
}
TEXT_ROLES = {"AXTextField", "AXTextArea", "AXComboBox", "AXSearchField", "AXSecureTextField"}
LABEL_ATTRS = ("AXTitle", "AXDescription", "AXPlaceholderValue", "AXHelp")
_manual_ax_enabled: set[int] = set()


def _attr(el, name: str):
    try:
        err, value = AXUIElementCopyAttributeValue(el, name, None)
    except Exception:
        return None
    return value if err == 0 else None


def _str(value) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _frame(el) -> Optional[tuple[float, float, float, float]]:
    pos, size = _attr(el, "AXPosition"), _attr(el, "AXSize")
    if pos is None or size is None:
        return None
    try:
        ok1, p = AXValueGetValue(pos, kAXValueCGPointType, None)
        ok2, s = AXValueGetValue(size, kAXValueCGSizeType, None)
    except Exception:
        return None
    if not (ok1 and ok2):
        return None
    return float(p.x), float(p.y), float(s.width), float(s.height)


def role_of(el) -> str:
    role = _str(_attr(el, "AXRole"))
    sub = _str(_attr(el, "AXSubrole"))
    if role == "AXTextField" and sub == "AXSearchField":
        return "AXSearchField"
    if role == "AXTextField" and sub == "AXSecureTextField":
        return "AXSecureTextField"
    if role == "AXRadioButton" and sub == "AXTabButton":
        return "AXTab"
    return role


def _child_text(el, depth: int = 3, limit: int = 80) -> str:
    parts: list[str] = []
    queue = deque([(el, 0)])
    while queue and sum(len(p) for p in parts) < limit:
        node, d = queue.popleft()
        if d > 0 and _str(_attr(node, "AXRole")) == "AXStaticText":
            text = _str(_attr(node, "AXValue")) or _str(_attr(node, "AXTitle"))
            if text:
                parts.append(text)
        if d < depth:
            for child in (_attr(node, "AXChildren") or [])[:12]:
                queue.append((child, d + 1))
    return " ".join(parts)[:limit]


def label_of(el, role: str) -> str:
    for name in LABEL_ATTRS:
        text = _str(_attr(el, name))
        if text:
            return text[:120]
    if role in CLICK_ROLES:
        return _child_text(el)
    if role in TEXT_ROLES:
        title_el = _attr(el, "AXTitleUIElement")
        if title_el is not None:
            return (_str(_attr(title_el, "AXValue")) or _str(_attr(title_el, "AXTitle")))[:120]
    return ""


def _visible(frame, screen) -> bool:
    if frame is None:
        return False
    x, y, w, h = frame
    sx, sy, sw, sh = screen
    cx, cy = x + w / 2, y + h / 2
    return w > 1 and h > 1 and sx <= cx <= sx + sw and sy <= cy <= sy + sh


def _offscreen(frame, screen) -> bool:
    if frame is None:
        return False
    x, y, w, h = frame
    sx, sy, sw, sh = screen
    return w > 0 and h > 0 and (x > sx + sw or y > sy + sh or x + w < sx or y + h < sy)


def snapshot(pid: int, screen: tuple[float, float, float, float], app_name: str = "",
             bundle_id: str = "", max_elements: int = 150, max_nodes: int = 4000,
             budget_s: float = 1.5) -> Observation:
    app = AXUIElementCreateApplication(pid)
    try:
        AXUIElementSetMessagingTimeout(app, 0.3)
    except Exception:
        pass
    if pid not in _manual_ax_enabled:
        # Chromium and Electron build their web accessibility tree only on request.
        try:
            AXUIElementSetAttributeValue(app, "AXManualAccessibility", True)
        except Exception:
            pass
        _manual_ax_enabled.add(pid)
    window = _attr(app, "AXFocusedWindow") or next(iter(_attr(app, "AXWindows") or []), None)
    obs = Observation(app=app_name, screen=screen)
    if window is None:
        return obs
    obs.title = _str(_attr(window, "AXTitle"))
    found: list[Element] = []
    texts: list[str] = []
    queue = deque([window])
    nodes, deadline = 0, time.monotonic() + budget_s
    while queue and len(found) < max_elements and nodes < max_nodes and time.monotonic() < deadline:
        el = queue.popleft()
        nodes += 1
        role = role_of(el)
        frame = _frame(el)
        if _offscreen(frame, screen):
            continue
        if role in CLICK_ROLES or role in TEXT_ROLES:
            if _visible(frame, screen):
                label = label_of(el, role)
                is_text = role in TEXT_ROLES
                value = _str(_attr(el, "AXValue")) if is_text else ""
                if label or is_text:
                    enabled = _attr(el, "AXEnabled")
                    found.append(Element(
                        index="", role=role, label=label or "(unlabeled field)",
                        value="" if role == "AXSecureTextField" else value[:300],
                        ops=("TYPE_TEXT", "CLICK") if is_text and role != "AXSecureTextField" else ("CLICK",),
                        frame=frame, enabled=enabled is not False,
                        focused=bool(_attr(el, "AXFocused")), ref=el))
            if role in ("AXButton", "AXLink", "AXMenuItem", "AXCheckBox", "AXRadioButton", "AXTab"):
                continue  # their children are just their label
        elif role == "AXStaticText" and _visible(frame, screen) and sum(map(len, texts)) < 6000:
            text = _str(_attr(el, "AXValue"))
            if text:
                texts.append(text)
        for child in _attr(el, "AXChildren") or []:
            queue.append(child)
    found.sort(key=lambda e: (round(e.frame[1] / 8), e.frame[0]))
    for i, e in enumerate(found, 1):
        e.index = str(i)
    obs.elements = found
    obs.text = "\n".join(texts)[:6000]
    return obs


def press(el) -> bool:
    try:
        return AXUIElementPerformAction(el, "AXPress") == 0
    except Exception:
        return False


def focus(el) -> bool:
    try:
        return AXUIElementSetAttributeValue(el, "AXFocused", True) == 0
    except Exception:
        return False


def _identity(el) -> Optional[dict]:
    # Climb to the nearest control so a click on a button's label records the button.
    for _ in range(5):
        if el is None:
            return None
        role = role_of(el)
        if role in CLICK_ROLES or role in TEXT_ROLES:
            label = label_of(el, role) or ("(unlabeled field)" if role in TEXT_ROLES else "")
            return {"role": role, "label": label} if label else None
        el = _attr(el, "AXParent")
    return None


def element_at(x: float, y: float) -> Optional[dict]:
    try:
        err, el = AXUIElementCopyElementAtPosition(AXUIElementCreateSystemWide(), float(x), float(y), None)
    except Exception:
        return None
    return _identity(el) if err == 0 else None


def focused_element() -> Optional[dict]:
    return _identity(_attr(AXUIElementCreateSystemWide(), "AXFocusedUIElement"))
