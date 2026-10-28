"""The tools Holo can call, as OpenAI function schemas.

Screen tools follow the conventions in H Company's Holo docs: a ``click`` with
an ``element`` description and integer ``x``/``y`` in [0, 1000], and an
``answer`` tool that ends the task.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from localcua.permissions import Capability, Permissions, Policy

COORD = {"type": "integer", "description": "Coordinate as integer in [0, 1000]"}
X = {"type": "integer", "description": "X coordinate as integer in [0, 1000]"}
Y = {"type": "integer", "description": "Y coordinate as integer in [0, 1000]"}
ELEMENT = {"type": "string", "description": "Detailed description of the target UI element"}
STRING = {"type": "string"}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params: dict
    required: tuple[str, ...]
    capability: Optional[Capability] = None
    needs_skills: bool = False

    def schema(self) -> dict:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": {
                    "type": "object",
                    "properties": self.params,
                    "required": list(self.required),
                },
            },
        }


S = Capability.SCREEN
TOOLS: tuple[ToolSpec, ...] = (
    ToolSpec("click", "Click at (x, y) coordinates",
             {"element": ELEMENT, "x": X, "y": Y}, ("element", "x", "y"), S),
    ToolSpec("double_click", "Double-click at (x, y) coordinates, e.g. to open a file or select a word",
             {"element": ELEMENT, "x": X, "y": Y}, ("element", "x", "y"), S),
    ToolSpec("right_click", "Right-click at (x, y) coordinates to open a context menu",
             {"element": ELEMENT, "x": X, "y": Y}, ("element", "x", "y"), S),
    ToolSpec("hover", "Move the mouse to (x, y) without clicking, e.g. to reveal a menu or tooltip",
             {"element": ELEMENT, "x": X, "y": Y}, ("element", "x", "y"), S),
    ToolSpec("drag", "Press the mouse at (x1, y1), drag to (x2, y2) and release",
             {"element": ELEMENT, "x1": COORD, "y1": COORD, "x2": COORD, "y2": COORD},
             ("element", "x1", "y1", "x2", "y2"), S),
    ToolSpec("type", "Type text into the focused element, optionally pressing Enter",
             {"text": STRING, "press_enter": {"type": "boolean"}}, ("text",), S),
    ToolSpec("press_keys",
             "Press a key or keyboard shortcut, e.g. 'enter', 'escape', 'tab', 'down', 'cmd+c', "
             "'cmd+shift+t'. macOS shortcuts use cmd, not ctrl.",
             {"keys": STRING}, ("keys",), S),
    ToolSpec("scroll", "Scroll the content under (x, y) in a direction",
             {"direction": {"type": "string", "enum": ["up", "down", "left", "right"]},
              "x": X, "y": Y,
              "amount": {"type": "integer", "description": "Distance in notches, 1 to 15. 5 is about half a screen."}},
             ("direction",), S),
    ToolSpec("wait", "Wait for the screen to change, e.g. while a page or app loads",
             {"seconds": {"type": "number", "description": "Seconds to wait, 1 to 10"}},
             ("seconds",)),
    ToolSpec("open_app", "Open or switch to a macOS application by name, e.g. 'Safari', 'Notes', 'System Settings'",
             {"name": STRING}, ("name",), Capability.APPS),
    ToolSpec("open_url", "Open a URL in the default web browser",
             {"url": STRING}, ("url",), Capability.APPS),
    ToolSpec("run_shell",
             "Run a zsh command on this Mac as the user and return its output. Use it for file and "
             "system work that a command does more reliably than clicking.",
             {"command": STRING}, ("command",), Capability.SHELL),
    ToolSpec("run_applescript",
             "Run an AppleScript with osascript and return its result. Use it to script apps "
             "directly (Mail, Calendar, Notes, Finder, Music...).",
             {"script": STRING}, ("script",), Capability.APPLESCRIPT),
    ToolSpec("read_file", "Read a text file",
             {"path": STRING}, ("path",), Capability.FILE_READ),
    ToolSpec("list_dir", "List the contents of a folder",
             {"path": STRING}, ("path",), Capability.FILE_READ),
    ToolSpec("write_file", "Write text to a file, creating or overwriting it",
             {"path": STRING, "content": STRING}, ("path", "content"), Capability.FILE_WRITE),
    ToolSpec("ask_user",
             "Ask the user a question and wait for the reply. Use it when you need something only "
             "they can give: a choice between options, a missing detail, signing in, or "
             "confirmation before an irreversible action such as sending, buying or deleting.",
             {"question": STRING}, ("question",)),
    ToolSpec("remember",
             "Save a durable fact to long-term memory so future tasks go faster, e.g. where a "
             "control is in an app, the URL of a site the user relies on, or a user preference. "
             "Do not save secrets.",
             {"scope": {"type": "string",
                        "description": "App name or website domain the fact applies to, or 'general'"},
              "fact": STRING},
             ("scope", "fact")),
    ToolSpec("load_skill", "Load the full instructions of one of the user's skills by name",
             {"name": STRING}, ("name",), needs_skills=True),
    ToolSpec("answer", "Provide a final answer",
             {"content": {"type": "string", "description": "The answer content"}}, ("content",)),
)

TOOL_BY_NAME = {t.name: t for t in TOOLS}
SCREEN_ACTIONS = {t.name for t in TOOLS if t.capability == Capability.SCREEN}
# Tools that never need the user's sign-off, even in supervised mode.
UNGATED = {"wait", "ask_user", "remember", "load_skill", "answer"}


def available_tools(permissions: Permissions, has_skills: bool) -> list[ToolSpec]:
    out = []
    for t in TOOLS:
        if t.capability is not None and permissions.policy(t.capability) == Policy.DENY:
            continue
        if t.needs_skills and not has_skills:
            continue
        out.append(t)
    return out


def tool_schemas(permissions: Permissions, has_skills: bool) -> list[dict]:
    return [t.schema() for t in available_tools(permissions, has_skills)]
