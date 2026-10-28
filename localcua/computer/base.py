"""The interface between the agent and a screen it can see and drive."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol
from urllib.parse import urlparse


class StopRequested(Exception):
    """Raised when the user hits the kill switch."""


@dataclass
class Screenshot:
    png: bytes
    width: int  # pixels of the image sent to the model
    height: int
    # The screen area the image covers, in global display points.
    screen_x: float
    screen_y: float
    screen_w: float
    screen_h: float

    def to_screen(self, x: float, y: float) -> tuple[float, float]:
        """Map Holo's [0, 1000] coordinates on this image to screen points."""
        x = min(max(float(x), 0.0), 1000.0)
        y = min(max(float(y), 0.0), 1000.0)
        return (
            self.screen_x + x / 1000.0 * self.screen_w,
            self.screen_y + y / 1000.0 * self.screen_h,
        )


@dataclass
class AppContext:
    app: str = ""
    bundle_id: str = ""
    window_title: str = ""
    url: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def domain(self) -> str:
        if not self.url:
            return ""
        host = urlparse(self.url if "://" in self.url else "https://" + self.url).hostname or ""
        return host[4:] if host.startswith("www.") else host

    @property
    def scopes(self) -> list[str]:
        """Memory scopes this context belongs to: the app, plus the site if any."""
        return [s for s in (self.app, self.domain) if s]

    def describe(self) -> str:
        parts = []
        if self.app:
            parts.append(f"Frontmost app: {self.app}")
        if self.window_title:
            parts.append(f"window: {self.window_title[:80]}")
        if self.url:
            parts.append(f"URL: {self.url[:200]}")
        return " | ".join(parts)


class Computer(Protocol):
    def screen_size(self) -> tuple[float, float]: ...
    def screenshot(self) -> Screenshot: ...
    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None: ...
    def move(self, x: float, y: float) -> None: ...
    def drag(self, x1: float, y1: float, x2: float, y2: float) -> None: ...
    def scroll(self, x: Optional[float], y: Optional[float], direction: str, amount: int) -> None: ...
    def type_text(self, text: str) -> None: ...
    def press(self, keys: str) -> None: ...
    def context(self) -> AppContext: ...
    def open_app(self, name: str) -> str: ...
    def open_url(self, url: str) -> str: ...
    def check_failsafe(self) -> None: ...
