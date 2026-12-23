"""What the agent is allowed to do on this Mac.

Every tool maps to a capability. A capability is either allowed, gated behind an
approval prompt ("ask"), or denied. Denied capabilities are never offered to the
model, so it does not waste steps trying them.

TERMINAL is the exception: no tool maps to it. It gates one keypress, Enter in a
terminal, which runs whatever was typed there. Typing itself stays free.
"""

from __future__ import annotations

import os
from enum import Enum
from pathlib import Path

from pydantic import BaseModel, Field


class Policy(str, Enum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class Capability(str, Enum):
    SCREEN = "screen"  # see the screen, move the mouse, type
    APPS = "apps"  # open applications and URLs
    BROWSER = "browser"  # drive the agent's own browser with Playwright
    SHELL = "shell"  # run zsh commands as you
    TERMINAL = "terminal"  # press Enter in a terminal, running what was typed there
    APPLESCRIPT = "applescript"  # run AppleScript (can script any app)
    FILE_READ = "file_read"  # read files inside allowed folders
    FILE_WRITE = "file_write"  # write files inside allowed folders


CAPABILITY_LABELS = {
    Capability.SCREEN: "See the screen and control mouse & keyboard",
    Capability.APPS: "Open apps and URLs",
    Capability.BROWSER: "Use the agent's own browser (Playwright)",
    Capability.SHELL: "Run shell commands",
    Capability.TERMINAL: "Run commands typed into a terminal",
    Capability.APPLESCRIPT: "Run AppleScript",
    Capability.FILE_READ: "Read files in allowed folders",
    Capability.FILE_WRITE: "Write files in allowed folders",
}

# Shown under a capability on the Permissions tab when its label needs more words.
CAPABILITY_HELP = {
    Capability.BROWSER: (
        "A separate browser window with its own profile (~/.localcua/browser). The agent reads "
        "the page's controls and clicks them directly, which is faster and more reliable than "
        "clicking pixels. It never sees your normal browser's tabs, history or logins."
    ),
    Capability.TERMINAL: (
        "Typing into a terminal is always allowed. This decides what happens when the agent "
        "presses Enter there, which runs the command: in Terminal, iTerm, Warp and other "
        "terminal apps, and in the terminal panel of VS Code, Cursor and similar editors."
    ),
}


class Permissions(BaseModel):
    screen: Policy = Policy.ALLOW
    apps: Policy = Policy.ALLOW
    browser: Policy = Policy.ALLOW
    shell: Policy = Policy.ASK
    terminal: Policy = Policy.ASK
    applescript: Policy = Policy.ASK
    file_read: Policy = Policy.ALLOW
    file_write: Policy = Policy.ASK
    allowed_paths: list[str] = Field(
        default_factory=lambda: ["~/Desktop", "~/Documents", "~/Downloads"]
    )
    # Apps the agent must never see or touch. While one is frontmost the
    # screenshot is withheld from the model and screen actions are refused.
    blocked_apps: list[str] = Field(
        default_factory=lambda: ["Keychain Access", "Passwords", "1Password", "Bitwarden"]
    )
    # Supervised mode: ask before every single action, not just gated ones.
    confirm_every_action: bool = False

    def policy(self, cap: Capability) -> Policy:
        return Policy(getattr(self, cap.value))

    def is_blocked_app(self, app_name: str | None) -> bool:
        if not app_name:
            return False
        name = app_name.strip().lower()
        return any(name == b.strip().lower() for b in self.blocked_apps if b.strip())

    def resolve_allowed_path(self, raw: str) -> Path | None:
        """Return the resolved path if it sits inside an allowed folder, else None."""
        path = Path(os.path.expanduser(raw)).resolve()
        for root in self.allowed_paths:
            base = Path(os.path.expanduser(root)).resolve()
            if path == base or base in path.parents:
                return path
        return None
