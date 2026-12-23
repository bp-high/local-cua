"""Drive a real Mac: screenshots via screencapture, input via Quartz CGEvents.

Coordinates are global display points (not Retina pixels). Screenshots are
downscaled to at most ``max_width`` points wide before they go to the model, and
the Screenshot object remembers which screen rectangle it covers, so Holo's
[0, 1000] coordinates map back exactly.

Needs two macOS permissions for the app that runs Python (Terminal, iTerm, or
the localcua window): Screen Recording and Accessibility.
"""

from __future__ import annotations

import ctypes
import io
import os
import re
import subprocess
import tempfile
import threading
import time
from typing import Callable, Optional

import Quartz  # type: ignore
from AppKit import (  # type: ignore
    NSPasteboard,
    NSPasteboardTypeString,
    NSRunningApplication,
    NSWorkspace,
)
from PIL import Image

from localcua.computer.base import AppContext, Screenshot, StopRequested
from localcua.computer.keys import KEYCODES, parse_combo

try:  # HIServices accessibility checks
    from ApplicationServices import (  # type: ignore
        AXIsProcessTrusted,
        AXIsProcessTrustedWithOptions,
        kAXTrustedCheckOptionPrompt,
    )
except Exception:  # pragma: no cover
    AXIsProcessTrusted = None
    AXIsProcessTrustedWithOptions = None
    kAXTrustedCheckOptionPrompt = None

FLAGS = {
    "command": Quartz.kCGEventFlagMaskCommand,
    "shift": Quartz.kCGEventFlagMaskShift,
    "option": Quartz.kCGEventFlagMaskAlternate,
    "control": Quartz.kCGEventFlagMaskControl,
    "fn": Quartz.kCGEventFlagMaskSecondaryFn,
}

CHROMIUM_BROWSERS = {
    "Google Chrome", "Google Chrome Canary", "Chromium", "Brave Browser", "Microsoft Edge",
    "Arc", "Vivaldi", "Opera", "Dia", "Comet",
}
SAFARI_BROWSERS = {"Safari", "Safari Technology Preview", "Orion"}

SETTINGS_PANES = {
    "screen": "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
    "accessibility": "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility",
    "automation": "x-apple.systempreferences:com.apple.preference.security?Privacy_Automation",
    "input": "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent",
}


# Automation (Apple Events) permission. PyObjC doesn't wrap this call, so go through ctypes.
class _AEDesc(ctypes.Structure):
    _fields_ = [("descriptorType", ctypes.c_uint32), ("dataHandle", ctypes.c_void_p)]


def _fourcc(code: str) -> int:
    return int.from_bytes(code.encode(), "big")


_AE = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
_AE.AECreateDesc.argtypes = [ctypes.c_uint32, ctypes.c_void_p, ctypes.c_long, ctypes.POINTER(_AEDesc)]
_AE.AECreateDesc.restype = ctypes.c_int16
_AE.AEDisposeDesc.argtypes = [ctypes.POINTER(_AEDesc)]
_AE.AEDisposeDesc.restype = ctypes.c_int16
_AE.AEDeterminePermissionToAutomateTarget.argtypes = [
    ctypes.POINTER(_AEDesc), ctypes.c_uint32, ctypes.c_uint32, ctypes.c_ubyte]
_AE.AEDeterminePermissionToAutomateTarget.restype = ctypes.c_int32


def automation_permission(bundle_id: str, ask: bool = False) -> int:
    """0 if we may script the running app, -1743 denied, -1744 not asked yet, -600 not running.

    With ``ask``, macOS shows its "wants access to control" prompt if it hasn't asked
    before, and this blocks until the user answers.
    """
    raw = bundle_id.encode()
    target = _AEDesc()
    if _AE.AECreateDesc(_fourcc("bund"), raw, len(raw), ctypes.byref(target)) != 0:
        return -1
    try:  # ask about "get data", the event that reading a URL sends
        return _AE.AEDeterminePermissionToAutomateTarget(
            ctypes.byref(target), _fourcc("core"), _fourcc("getd"), int(ask))
    finally:
        _AE.AEDisposeDesc(ctypes.byref(target))


def _running_browsers() -> dict[str, str]:
    """Running browsers we can read the URL from, as {name: bundle id}."""
    found = {}
    for app in NSWorkspace.sharedWorkspace().runningApplications():
        name, bundle_id = app.localizedName() or "", app.bundleIdentifier()
        if bundle_id and (name in CHROMIUM_BROWSERS or name in SAFARI_BROWSERS):
            found[name] = bundle_id
    return found


def permission_status() -> dict:
    screen = bool(Quartz.CGPreflightScreenCaptureAccess())
    access = bool(AXIsProcessTrusted()) if AXIsProcessTrusted else False
    status = {"screen": screen, "accessibility": access}
    browsers = _running_browsers()
    if browsers:  # macOS only answers for a browser that is running
        status["automation"] = all(automation_permission(b) == 0 for b in browsers.values())
    return status


def _request_automation() -> str:
    browsers = _running_browsers()
    if not browsers:
        return "Open Safari or Chrome first, then click Grant again."
    missing = [name for name, bundle_id in browsers.items()
               if automation_permission(bundle_id, ask=True) != 0]
    if not missing:
        return f"localcua can read the URL in {', '.join(browsers)}."
    subprocess.Popen(["open", SETTINGS_PANES["automation"]])
    return (f"In System Settings, open the app running localcua (Terminal, iTerm or "
            f"Visual Studio Code) and turn on {', '.join(missing)}.")


def request_permission(kind: str) -> str:
    """Ask macOS for a permission and return what the user should do next."""
    if kind == "automation":
        return _request_automation()
    if kind == "screen":
        Quartz.CGRequestScreenCaptureAccess()
    elif kind == "accessibility" and AXIsProcessTrustedWithOptions:
        AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True})
    pane = SETTINGS_PANES.get(kind)
    if pane:
        subprocess.Popen(["open", pane])
    return "System Settings opened. Enable the app, then restart localcua."


class MacComputer:
    def __init__(self, max_width: int = 1280, detect_browser_url: bool = True,
                 include_cursor: bool = False):
        self.max_width = max_width
        self.detect_browser_url = detect_browser_url
        self.include_cursor = include_cursor
        self._last_agent_pos: Optional[tuple[float, float]] = None
        self._url_denied: set[str] = set()

    # -- screen -----------------------------------------------------------
    def _bounds(self):
        return Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())

    def screen_size(self) -> tuple[float, float]:
        b = self._bounds()
        return float(b.size.width), float(b.size.height)

    def screenshot(self) -> Screenshot:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "screen.png")
            cmd = ["screencapture", "-x", "-m", "-t", "png"]
            if self.include_cursor:
                cmd.append("-C")
            subprocess.run(cmd + [path], check=True, timeout=20, capture_output=True)
            img = Image.open(path)
            img.load()
        b = self._bounds()
        w_pt, h_pt = float(b.size.width), float(b.size.height)
        target_w = int(min(self.max_width, w_pt, img.width))
        target_h = int(round(img.height * target_w / img.width))
        img = img.convert("RGB")
        if (target_w, target_h) != img.size:
            img = img.resize((target_w, target_h), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Screenshot(buf.getvalue(), target_w, target_h,
                          float(b.origin.x), float(b.origin.y), w_pt, h_pt)

    # -- mouse ------------------------------------------------------------
    @staticmethod
    def _post(event) -> None:
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def cursor(self) -> tuple[float, float]:
        loc = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return float(loc.x), float(loc.y)

    def check_failsafe(self) -> None:
        """Slam the mouse into the top-left corner to stop the agent."""
        x, y = self.cursor()
        if x <= 2 and y <= 2 and self._last_agent_pos != (x, y):
            raise StopRequested("Mouse moved to the top-left corner (kill switch).")

    def move(self, x: float, y: float) -> None:
        self._post(Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventMouseMoved, (x, y), Quartz.kCGMouseButtonLeft))
        self._last_agent_pos = (float(x), float(y))

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        if button == "right":
            down, up, btn = (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp,
                             Quartz.kCGMouseButtonRight)
        elif button == "middle":
            down, up, btn = (Quartz.kCGEventOtherMouseDown, Quartz.kCGEventOtherMouseUp,
                             Quartz.kCGMouseButtonCenter)
        else:
            down, up, btn = (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp,
                             Quartz.kCGMouseButtonLeft)
        self.move(x, y)
        time.sleep(0.06)
        for n in range(1, max(1, count) + 1):
            for kind in (down, up):
                ev = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), btn)
                Quartz.CGEventSetIntegerValueField(ev, Quartz.kCGMouseEventClickState, n)
                self._post(ev)
                time.sleep(0.02)
            time.sleep(0.05)

    def drag(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.move(x1, y1)
        time.sleep(0.06)
        self._post(Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseDown, (x1, y1), Quartz.kCGMouseButtonLeft))
        steps = 24
        for i in range(1, steps + 1):
            px = x1 + (x2 - x1) * i / steps
            py = y1 + (y2 - y1) * i / steps
            self._post(Quartz.CGEventCreateMouseEvent(
                None, Quartz.kCGEventLeftMouseDragged, (px, py), Quartz.kCGMouseButtonLeft))
            time.sleep(0.012)
        self._post(Quartz.CGEventCreateMouseEvent(
            None, Quartz.kCGEventLeftMouseUp, (x2, y2), Quartz.kCGMouseButtonLeft))
        self._last_agent_pos = (float(x2), float(y2))

    def scroll(self, x: Optional[float], y: Optional[float], direction: str, amount: int = 5) -> None:
        if x is not None and y is not None:
            self.move(x, y)
            time.sleep(0.05)
        _, h = self.screen_size()
        notch = max(20, int(h * 0.1))  # 5 notches ~ half a screen
        dy = dx = 0
        if direction == "up":
            dy = notch
        elif direction == "down":
            dy = -notch
        elif direction == "left":
            dx = notch
        elif direction == "right":
            dx = -notch
        for _ in range(max(1, min(int(amount), 30))):
            ev = Quartz.CGEventCreateScrollWheelEvent(
                None, Quartz.kCGScrollEventUnitPixel, 2, dy, dx)
            self._post(ev)
            time.sleep(0.02)

    # -- keyboard ---------------------------------------------------------
    def _key(self, code: int, down: bool, flags: int = 0) -> None:
        ev = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(ev, flags)
        self._post(ev)

    def press(self, keys: str) -> None:
        mods, names = parse_combo(keys)
        flags = 0
        for m in mods:
            flags |= FLAGS[m]
            self._key(KEYCODES[m], True, flags)
            time.sleep(0.01)
        for name in names:
            code = KEYCODES[name]
            self._key(code, True, flags)
            time.sleep(0.02)
            self._key(code, False, flags)
            time.sleep(0.02)
        for m in reversed(mods):
            flags &= ~FLAGS[m]
            self._key(KEYCODES[m], False, flags)
            time.sleep(0.01)

    def _type_char(self, ch: str) -> None:
        length = len(ch.encode("utf-16-le")) // 2
        for down in (True, False):
            ev = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(ev, length, ch)
            Quartz.CGEventSetFlags(ev, 0)
            self._post(ev)
        time.sleep(0.008)

    def type_text(self, text: str) -> None:
        if len(text) > 200:
            self._paste(text)
            return
        for part in re.split(r"(\n|\t)", text):
            if part == "\n":
                self.press("return")
            elif part == "\t":
                self.press("tab")
            else:
                for ch in part:
                    self._type_char(ch)

    def _paste(self, text: str) -> None:
        pb = NSPasteboard.generalPasteboard()
        previous = pb.stringForType_(NSPasteboardTypeString)
        pb.clearContents()
        pb.setString_forType_(text, NSPasteboardTypeString)
        self.press("cmd+v")
        time.sleep(0.4)
        if previous is not None:
            pb.clearContents()
            pb.setString_forType_(previous, NSPasteboardTypeString)

    # -- apps -------------------------------------------------------------
    def context(self) -> AppContext:
        ctx = AppContext()
        pid = None
        try:
            front = subprocess.run(["lsappinfo", "front"], capture_output=True, text=True,
                                   timeout=3).stdout.strip()
            info = subprocess.run(["lsappinfo", "info", front], capture_output=True, text=True,
                                  timeout=3).stdout
            m = re.search(r'^"([^"]+)"', info.strip())
            ctx.app = m.group(1) if m else ""
            m = re.search(r'bundleID="([^"]+)"', info)
            ctx.bundle_id = m.group(1) if m else ""
            m = re.search(r"\bpid\s*=\s*(\d+)", info)
            pid = int(m.group(1)) if m else None
        except Exception:
            pass
        windows = Quartz.CGWindowListCopyWindowInfo(
            Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements,
            Quartz.kCGNullWindowID) or []
        for w in windows:
            if w.get("kCGWindowLayer", 1) != 0:
                continue
            if pid is not None and w.get("kCGWindowOwnerPID") != pid:
                continue
            bounds = w.get("kCGWindowBounds") or {}
            if bounds.get("Width", 0) < 80 or bounds.get("Height", 0) < 80:
                continue
            if not ctx.app:
                ctx.app = w.get("kCGWindowOwnerName", "") or ""
                pid = w.get("kCGWindowOwnerPID")
            ctx.window_title = w.get("kCGWindowName", "") or ""
            break
        if not ctx.bundle_id and pid:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            ctx.bundle_id = (app.bundleIdentifier() or "") if app else ""
        if self.detect_browser_url and ctx.app:
            ctx.url = self._browser_url(ctx.app)
        ctx.extra["pid"] = pid
        return ctx

    # -- accessibility (fast decisions) --------------------------------------
    def ax_snapshot(self, max_elements: int = 150, ctx: Optional[AppContext] = None):
        from localcua.computer import ax

        ctx = ctx or self.context()
        pid = ctx.extra.get("pid")
        if not pid:
            return None
        b = self._bounds()
        screen = (float(b.origin.x), float(b.origin.y), float(b.size.width), float(b.size.height))
        obs = ax.snapshot(pid, screen, ctx.app, ctx.bundle_id, max_elements=max_elements)
        obs.url = ctx.url
        return obs

    def ax_press(self, element) -> bool:
        from localcua.computer import ax

        return element.ref is not None and ax.press(element.ref)

    def ax_focus(self, element) -> bool:
        from localcua.computer import ax

        return element.ref is not None and ax.focus(element.ref)

    def element_at(self, x: float, y: float) -> Optional[dict]:
        from localcua.computer import ax

        return ax.element_at(x, y)

    def focused_element(self) -> Optional[dict]:
        from localcua.computer import ax

        return ax.focused_element()

    def _browser_url(self, app: str) -> str:
        if app in self._url_denied:
            return ""
        if app in CHROMIUM_BROWSERS:
            script = f'tell application "{app}" to return URL of active tab of front window'
        elif app in SAFARI_BROWSERS:
            script = f'tell application "{app}" to return URL of front document'
        else:
            return ""
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True,
                                  timeout=2.5)
        except subprocess.TimeoutExpired:
            return ""
        if proc.returncode != 0:
            if "-1743" in proc.stderr:  # Automation permission denied
                self._url_denied.add(app)
            return ""
        return proc.stdout.strip()

    def open_app(self, name: str) -> str:
        proc = subprocess.run(["open", "-a", name], capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            return f"Could not open {name!r}: {proc.stderr.strip()}"
        return f"Opened {name}."

    def open_url(self, url: str) -> str:
        if "://" not in url:
            url = "https://" + url
        proc = subprocess.run(["open", url], capture_output=True, text=True, timeout=20)
        if proc.returncode != 0:
            return f"Could not open {url}: {proc.stderr.strip()}"
        return f"Opened {url}."


class EscKillSwitch:
    """Press Esc twice quickly, anywhere, to stop the agent.

    Uses a listen-only event tap, which needs Input Monitoring (or Accessibility)
    permission. Escape presses posted by this process (the agent's own) are
    ignored.
    """

    def __init__(self, on_trigger: Callable[[], None]):
        self.on_trigger = on_trigger
        self.available = False
        self._last = 0.0
        self._loop = None
        self._tap = None

    def start(self) -> None:
        threading.Thread(target=self._run, name="esc-kill-switch", daemon=True).start()

    def _callback(self, proxy, event_type, event, refcon):
        if event_type in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            if self._tap is not None:
                Quartz.CGEventTapEnable(self._tap, True)
            return event
        if event_type == Quartz.kCGEventKeyDown:
            code = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
            src = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUnixProcessID)
            if code == KEYCODES["escape"] and src != os.getpid():
                now = time.monotonic()
                if now - self._last < 0.8:
                    self._last = 0.0
                    self.on_trigger()
                else:
                    self._last = now
        return event

    def _run(self) -> None:
        mask = Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
        self._tap = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionListenOnly, mask, self._callback, None)
        if self._tap is None:
            return
        self.available = True
        source = Quartz.CFMachPortCreateRunLoopSource(None, self._tap, 0)
        self._loop = Quartz.CFRunLoopGetCurrent()
        Quartz.CFRunLoopAddSource(self._loop, source, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(self._tap, True)
        Quartz.CFRunLoopRun()
