"""Tell when a keypress would run a command in a terminal.

Typing into a terminal is harmless. Pressing Enter there runs whatever is on the
command line, which is the same as run_shell, so it sits behind the "terminal"
permission. A newline inside typed text counts as Enter too.
"""

from __future__ import annotations

import re
from typing import Optional

from localcua.computer.base import AppContext
from localcua.computer.keys import parse_combo

# Apps whose window is a terminal.
TERMINAL_BUNDLES = {
    "com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable", "dev.warp.Warp",
    "dev.warp.Warp-Preview", "net.kovidgoyal.kitty", "org.alacritty", "io.alacritty",
    "com.github.wez.wezterm", "com.mitchellh.ghostty", "co.zeit.hyper", "org.tabby",
    "com.raphaelamorim.rio",
}
TERMINAL_APPS = {"terminal", "iterm", "iterm2", "warp", "kitty", "alacritty", "wezterm",
                 "ghostty", "hyper", "tabby", "rio"}

# Editors with a terminal panel: Enter runs a command only while that panel has focus.
EDITOR_BUNDLES = {
    "com.microsoft.VSCode", "com.microsoft.VSCodeInsiders", "com.vscodium",
    "com.todesktop.230313mzl4w4u92",  # Cursor
    "com.exafunction.windsurf", "dev.zed.Zed", "com.panic.Nova", "com.google.android.studio",
}
EDITOR_BUNDLE_PREFIXES = ("com.jetbrains.",)
EDITOR_APPS = {"code", "code - insiders", "visual studio code", "vscodium", "cursor", "windsurf",
               "zed", "nova", "android studio", "pycharm", "intellij idea", "webstorm", "goland",
               "rider", "clion", "phpstorm", "rubymine", "rustrover"}

# What the focused control is called when it is a terminal. VS Code's reads
# "Terminal 1, zsh ...". Editors also have consoles that run code (Debug Console,
# Python Console); elsewhere "console" is too common a word to count.
TERMINAL_LABEL = re.compile(r"\bterminal\b", re.I)
EDITOR_TERMINAL_LABEL = re.compile(r"\b(terminal|console)\b", re.I)

ENTER_KEYS = {"return", "keypad_enter"}


def _is_editor(app: str, bundle: str) -> bool:
    return (bundle in EDITOR_BUNDLES or bundle.startswith(EDITOR_BUNDLE_PREFIXES)
            or app.lower() in EDITOR_APPS)


def terminal_in_focus(ctx: AppContext, focused: Optional[dict]) -> Optional[str]:
    """Where Enter would run a command right now, or None if it would not.

    When an editor's focus can't be read, count it as its terminal: one extra
    approval prompt is better than a command run without one.
    """
    app = (ctx.app or "").strip()
    bundle = ctx.bundle_id or ""
    if bundle in TERMINAL_BUNDLES or app.lower() in TERMINAL_APPS:
        return app or "a terminal"
    editor = _is_editor(app, bundle)
    label = str((focused or {}).get("label") or "")
    if (EDITOR_TERMINAL_LABEL if editor else TERMINAL_LABEL).search(label):
        return f"the terminal in {app}" if app else "a terminal"
    if editor and not focused:
        return f"{app} (its terminal may have focus)"
    return None


def presses_enter(keys: str) -> bool:
    """True when a key or shortcut would submit a command line: Enter, ctrl+m or ctrl+j."""
    try:
        mods, names = parse_combo(keys)
    except ValueError:
        return False
    if any(n in ENTER_KEYS for n in names):
        return True
    return "control" in mods and any(n in ("m", "j") for n in names)


def has_line_break(text: str) -> bool:
    return "\n" in text or "\r" in text
