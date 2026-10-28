"""Types shared by every decider."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional, Protocol

# Operations a System-1 decider may choose. Each step is one operation.
OPS: dict[str, str] = {
    "CLICK": "Click an element: a button, link, menu item, tab, checkbox or list row.",
    "TYPE_TEXT": "Enter or replace text in an editable field. A text helper writes the value from the goal.",
    "PRESS_ENTER": "Press Enter, e.g. to submit a filled search box or form field.",
    "SCROLL_DOWN": "Scroll down to reveal more of the page or list.",
    "SCROLL_UP": "Scroll up.",
    "WAIT": "Wait for content that is still loading.",
    "DONE": "Every requirement of the goal is visibly satisfied.",
    "ESCALATE": "None of these fits, or the situation needs a closer look at the screen.",
}
TARGET_OPS = ("CLICK", "TYPE_TEXT")
# Only replay may use these: they come from a recorded, user-approved trajectory.
REPLAY_OPS = ("OPEN_APP", "OPEN_URL", "PRESS_KEYS")
STOP_OPS = ("DONE", "ESCALATE", "BLOCKED")

# A fast path never presses these. They always go to Holo4 and your approval rules.
RISKY_RE = re.compile(
    r"\b(send|submit|delete|remove|erase|trash|pay|buy|purchase|order|checkout|check out|"
    r"confirm|transfer|withdraw|publish|post|tweet|reply all|sign out|log ?out|unsubscribe|"
    r"book|reserve|install|uninstall|format|reset|empty)\b",
    re.I,
)


@dataclass
class Element:
    index: str
    role: str
    label: str
    value: str = ""
    ops: tuple[str, ...] = ("CLICK",)
    frame: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # x, y, w, h in points
    enabled: bool = True
    focused: bool = False
    ref: Any = None  # platform handle (AXUIElement); never serialized

    @property
    def center(self) -> tuple[float, float]:
        x, y, w, h = self.frame
        return x + w / 2.0, y + h / 2.0

    def describe(self) -> dict:
        d = {"index": self.index, "role": self.role.removeprefix("AX"), "label": self.label,
             "operations": list(self.ops)}
        if self.value:
            d["value"] = self.value[:200]
        if self.focused:
            d["focused"] = True
        if not self.enabled:
            d["enabled"] = False
        return d

    def line(self) -> str:
        bits = [f"[{self.index}] {self.role.removeprefix('AX')}: {self.label}"]
        if self.value:
            bits.append(f"value={self.value[:80]!r}")
        if self.focused:
            bits.append("(focused)")
        return " ".join(bits)


@dataclass
class Observation:
    app: str = ""
    url: str = ""
    title: str = ""
    text: str = ""  # visible static text, for context
    elements: list[Element] = field(default_factory=list)
    screen: tuple[float, float, float, float] = (0.0, 0.0, 1512.0, 982.0)  # x, y, w, h

    def element(self, index: Optional[str]) -> Optional[Element]:
        for e in self.elements:
            if e.index == index:
                return e
        return None

    def targets(self, op: str) -> list[Element]:
        return [e for e in self.elements if op in e.ops and e.enabled]


@dataclass
class DecisionRequest:
    goal: str  # the task, plus the chat so far if this is a follow-up
    task: str  # the latest user message alone
    observation: Observation
    history: list[dict] = field(default_factory=list)  # recent actions, newest last
    hints: str = ""  # recalled playbooks and skills
    scopes: list[str] = field(default_factory=list)


@dataclass
class Decision:
    op: str
    target: Optional[str] = None  # element index for CLICK / TYPE_TEXT
    text: Optional[str] = None  # for TYPE_TEXT, if the decider already knows it
    payload: dict = field(default_factory=dict)  # replay-only ops: app name, url, keys
    confidence: float = 0.0
    probabilities: dict = field(default_factory=dict)
    decider: str = ""
    latency_ms: int = 0
    usage: dict = field(default_factory=dict)
    note: str = ""


class Decider(Protocol):
    """A plug-in decision model.

    ``decide`` returns a Decision, or None when it has nothing to say (the router
    then asks the next decider). It must never act on the computer itself.
    """

    name: str

    def decide(self, req: DecisionRequest) -> Optional[Decision]: ...


def choice_confidence(p_max: float, n: int) -> float:
    """TypeSafe's Choice confidence: 1 when all mass is on one option, 0 when uniform."""
    if n <= 1:
        return 1.0
    return max(0.0, min(1.0, (n * p_max - 1.0) / (n - 1.0)))


SEARCHY_RE = re.compile(r"\b(search|find|filter|query|address|url|location|go to|jump to)\b", re.I)


def is_risky(element: Optional[Element]) -> bool:
    return element is not None and bool(RISKY_RE.search(element.label or ""))


def enter_is_safe(focused: Optional[Element]) -> bool:
    """Enter sends messages in chat and mail apps; only press it in search-like fields."""
    if focused is None:
        return False
    return focused.role in ("AXSearchField", "AXComboBox") or bool(SEARCHY_RE.search(focused.label or ""))


def available_ops(obs: Observation) -> dict[str, str]:
    ops = {}
    for op, desc in OPS.items():
        if op in TARGET_OPS and not obs.targets(op):
            continue
        ops[op] = desc
    return ops
