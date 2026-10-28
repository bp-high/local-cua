"""A pretend screen for tests and for trying the harness off a Mac."""

from __future__ import annotations

import io
from typing import Optional

from PIL import Image, ImageDraw

from localcua.computer.base import AppContext, Screenshot


class FakeComputer:
    def __init__(self, width: float = 1512, height: float = 982, max_width: int = 1280):
        self.width, self.height = width, height
        self.max_width = max_width
        self.actions: list[tuple] = []
        self.ctx = AppContext(app="Finder", bundle_id="com.apple.finder")
        # Accessibility elements for the simulated screen (None: no AX support).
        self.ax_elements: Optional[list] = None
        self.ax_text = ""

    @classmethod
    def demo(cls) -> "FakeComputer":
        """A pretend Notes window with labelled controls, for `localcua app --fake`."""
        from localcua.decide.base import Element

        comp = cls()
        comp.ctx = AppContext(app="Notes", bundle_id="com.apple.Notes", window_title="Notes")
        comp.ax_elements = [
            Element("1", "AXButton", "New Note", frame=(100, 50, 80, 30)),
            Element("2", "AXSearchField", "Search", ops=("TYPE_TEXT", "CLICK"), frame=(300, 50, 200, 30)),
            Element("3", "AXButton", "Delete", frame=(600, 50, 60, 30)),
            Element("4", "AXTextArea", "Note body", ops=("TYPE_TEXT", "CLICK"), frame=(100, 200, 800, 500),
                    focused=True),
        ]
        return comp

    def screen_size(self) -> tuple[float, float]:
        return self.width, self.height

    def screenshot(self) -> Screenshot:
        w = int(min(self.max_width, self.width))
        h = int(round(self.height * w / self.width))
        img = Image.new("RGB", (w, h), (236, 239, 244))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, w, 24], fill=(220, 220, 225))
        draw.text((12, 6), f"{self.ctx.app}  {self.ctx.url}", fill=(30, 30, 30))
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Screenshot(buf.getvalue(), w, h, 0.0, 0.0, self.width, self.height)

    def click(self, x: float, y: float, button: str = "left", count: int = 1) -> None:
        self.actions.append(("click", round(x, 1), round(y, 1), button, count))

    def move(self, x: float, y: float) -> None:
        self.actions.append(("move", round(x, 1), round(y, 1)))

    def drag(self, x1: float, y1: float, x2: float, y2: float) -> None:
        self.actions.append(("drag", round(x1, 1), round(y1, 1), round(x2, 1), round(y2, 1)))

    def scroll(self, x: Optional[float], y: Optional[float], direction: str, amount: int = 5) -> None:
        self.actions.append(("scroll", direction, amount))

    def type_text(self, text: str) -> None:
        self.actions.append(("type", text))

    def press(self, keys: str) -> None:
        self.actions.append(("press", keys))

    def context(self) -> AppContext:
        return self.ctx

    def open_app(self, name: str) -> str:
        self.actions.append(("open_app", name))
        self.ctx = AppContext(app=name)
        return f"Opened {name}."

    def open_url(self, url: str) -> str:
        if "://" not in url:
            url = "https://" + url
        self.actions.append(("open_url", url))
        self.ctx = AppContext(app="Safari", bundle_id="com.apple.Safari", url=url)
        return f"Opened {url}."

    def check_failsafe(self) -> None:
        return None

    # -- accessibility ---------------------------------------------------------
    def ax_snapshot(self, max_elements: int = 150, ctx: Optional[AppContext] = None):
        from localcua.decide.base import Observation

        if self.ax_elements is None:
            return None
        ctx = ctx or self.ctx
        return Observation(app=ctx.app, url=ctx.url, title=ctx.window_title, text=self.ax_text,
                           elements=list(self.ax_elements)[:max_elements],
                           screen=(0.0, 0.0, self.width, self.height))

    def ax_press(self, element) -> bool:
        self.actions.append(("ax_press", element.label))
        return True

    def ax_focus(self, element) -> bool:
        self.actions.append(("ax_focus", element.label))
        for e in self.ax_elements or []:
            e.focused = e is element
        return True

    def element_at(self, x: float, y: float) -> Optional[dict]:
        for e in self.ax_elements or []:
            ex, ey, ew, eh = e.frame
            if ex <= x <= ex + ew and ey <= y <= ey + eh:
                return {"role": e.role, "label": e.label}
        return None

    def focused_element(self) -> Optional[dict]:
        for e in self.ax_elements or []:
            if e.focused:
                return {"role": e.role, "label": e.label}
        return None
