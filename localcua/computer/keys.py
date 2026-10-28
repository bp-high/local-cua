"""Key names → macOS virtual key codes (US ANSI layout, from HIToolbox Events.h)."""

from __future__ import annotations

KEYCODES: dict[str, int] = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06,
    "x": 0x07, "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E,
    "r": 0x0F, "y": 0x10, "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15,
    "6": 0x16, "5": 0x17, "=": 0x18, "9": 0x19, "7": 0x1A, "-": 0x1B, "8": 0x1C,
    "0": 0x1D, "]": 0x1E, "o": 0x1F, "u": 0x20, "[": 0x21, "i": 0x22, "p": 0x23,
    "l": 0x25, "j": 0x26, "'": 0x27, "k": 0x28, ";": 0x29, "\\": 0x2A, ",": 0x2B,
    "/": 0x2C, "n": 0x2D, "m": 0x2E, ".": 0x2F, "`": 0x32,
    "return": 0x24, "tab": 0x30, "space": 0x31, "backspace": 0x33, "escape": 0x35,
    "command": 0x37, "shift": 0x38, "capslock": 0x39, "option": 0x3A, "control": 0x3B,
    "right_shift": 0x3C, "right_option": 0x3D, "right_control": 0x3E, "fn": 0x3F,
    "f17": 0x40, "volume_up": 0x48, "volume_down": 0x49, "mute": 0x4A, "f18": 0x4F,
    "f19": 0x50, "f20": 0x5A, "f5": 0x60, "f6": 0x61, "f7": 0x62, "f3": 0x63,
    "f8": 0x64, "f9": 0x65, "f11": 0x67, "f13": 0x69, "f16": 0x6A, "f14": 0x6B,
    "f10": 0x6D, "f12": 0x6F, "f15": 0x71, "help": 0x72, "home": 0x73,
    "pageup": 0x74, "forward_delete": 0x75, "f4": 0x76, "end": 0x77, "f2": 0x78,
    "pagedown": 0x79, "f1": 0x7A, "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
    "keypad_enter": 0x4C,
}

ALIASES: dict[str, str] = {
    "cmd": "command", "⌘": "command", "meta": "command", "super": "command", "win": "command",
    "ctrl": "control", "ctl": "control", "^": "control",
    "alt": "option", "opt": "option", "⌥": "option",
    "shft": "shift", "⇧": "shift",
    "enter": "return", "ret": "return", "↵": "return",
    "esc": "escape",
    "del": "backspace", "delete": "backspace", "bksp": "backspace",
    "fwd_delete": "forward_delete", "forwarddelete": "forward_delete",
    "arrowleft": "left", "arrowright": "right", "arrowup": "up", "arrowdown": "down",
    "left_arrow": "left", "right_arrow": "right", "up_arrow": "up", "down_arrow": "down",
    "page_up": "pageup", "page_down": "pagedown", "pgup": "pageup", "pgdn": "pagedown",
    "spacebar": "space", " ": "space", "plus": "=", "minus": "-", "comma": ",",
    "period": ".", "slash": "/", "backslash": "\\", "semicolon": ";", "quote": "'",
    "backtick": "`", "grave": "`", "function": "fn",
}

MODIFIERS = ("command", "shift", "option", "control", "fn")

# Characters typed with shift held, mapped to their unshifted key.
SHIFTED: dict[str, str] = {
    "!": "1", "@": "2", "#": "3", "$": "4", "%": "5", "^": "6", "&": "7", "*": "8",
    "(": "9", ")": "0", "_": "-", "+": "=", "{": "[", "}": "]", "|": "\\", ":": ";",
    '"': "'", "<": ",", ">": ".", "?": "/", "~": "`",
}


def normalize(name: str) -> str:
    key = name.strip()
    if len(key) == 1:
        return ALIASES.get(key, key.lower())
    key = key.lower().replace(" ", "_").replace("-", "_")
    return ALIASES.get(key, key)


def parse_combo(combo: str) -> tuple[list[str], list[str]]:
    """'cmd+shift+t' -> (['command', 'shift'], ['t']). Also accepts '-' or spaces."""
    s = combo.strip().replace(" + ", "+")
    if not s:
        raise ValueError("empty key combination")
    literal_plus = False
    if s == "+":
        s, literal_plus = "", True
    elif s.endswith("++"):
        s, literal_plus = s[:-2], True
    if "+" in s:
        parts = [p for chunk in s.split("+") for p in chunk.split() if p]
    elif "-" in s.strip("-") and " " not in s:
        # 'cmd-shift-t' style; only if every piece is a known key
        pieces = s.split("-")
        known = all(normalize(p) in KEYCODES or normalize(p) in MODIFIERS for p in pieces if p)
        parts = [p for p in pieces if p] if known and all(pieces) else [s]
    else:
        parts = s.split()
    if literal_plus:
        parts.append("+")
    mods: list[str] = []
    keys: list[str] = []
    for p in parts:
        name = normalize(p)
        if name in SHIFTED:
            mods.append("shift")
            name = SHIFTED[name]
        if name in MODIFIERS:
            if name not in mods:
                mods.append(name)
        else:
            if name not in KEYCODES:
                raise ValueError(f"unknown key {p!r}")
            keys.append(name)
    if not keys and mods:  # pressing a lone modifier, e.g. 'shift'
        keys.append(mods.pop())
    return mods, keys
