"""Take the README screenshots: the real app UI, driven by a demo run.

Everything runs in a throwaway home folder with made-up memories, a drawn Notes window
instead of your screen, and a scripted model instead of Holo4, so no personal data can
appear. Needs Playwright (``pip install 'localcua[browser]'``).

    python scripts/readme_screenshots.py            # writes docs/images/*.png
"""

from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "images"
HOME = Path(tempfile.mkdtemp(prefix="localcua-demo-"))
os.environ["LOCALCUA_HOME"] = str(HOME)  # before localcua reads its paths
sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from localcua.agent.model_client import ModelReply  # noqa: E402
from localcua.agent.parsing import ToolCall  # noqa: E402
from localcua.computer.base import AppContext, Screenshot  # noqa: E402
from localcua.computer.fake import FakeComputer  # noqa: E402
from localcua.config import Paths  # noqa: E402

FONT = "/System/Library/Fonts/Helvetica.ttc"
TASK = "Open Notes and make a note called Groceries with eggs, milk and bread"


def font(size: int):
    try:
        return ImageFont.truetype(FONT, size)
    except OSError:
        return ImageFont.load_default()


class DemoComputer(FakeComputer):
    """A drawn Mac desktop whose Notes window reacts to the agent's actions."""

    def __init__(self):
        super().__init__()
        self.ctx = AppContext(app="Finder", bundle_id="com.apple.finder")
        self.note: list[str] | None = None

    def click(self, x, y, button="left", count=1):
        super().click(x, y, button, count)
        if self.ctx.app == "Notes" and self.note is None:
            self.note = [""]

    def type_text(self, text: str) -> None:
        super().type_text(text)
        if self.note is not None:
            for i, part in enumerate(text.split("\n")):
                if i:
                    self.note.append("")
                self.note[-1] += part

    def screenshot(self) -> Screenshot:
        w, h = 1280, int(round(self.height * 1280 / self.width))
        img = Image.new("RGB", (w, h), (64, 110, 158))
        d = ImageDraw.Draw(img)
        for y in range(h):  # a soft desktop gradient
            t = y / h
            d.line([(0, y), (w, y)], fill=(int(70 + 60 * t), int(120 + 50 * t), int(170 + 40 * t)))
        app = self.ctx.app or "Finder"
        d.rectangle([0, 0, w, 22], fill=(238, 238, 240))
        d.text((14, 4), f"  {app}     File     Edit     View     Window     Help", fill=(25, 25, 25), font=font(13))
        if app == "Notes":
            x0, y0, x1, y1 = 150, 70, 1130, 690
            d.rounded_rectangle([x0, y0, x1, y1], radius=12, fill=(252, 252, 252), outline=(200, 200, 205))
            for i, c in enumerate([(255, 95, 87), (254, 188, 46), (40, 200, 64)]):
                d.ellipse([x0 + 16 + 20 * i, y0 + 14, x0 + 28 + 20 * i, y0 + 26], fill=c)
            d.rectangle([x0 + 1, y0 + 40, x0 + 200, y1 - 1], fill=(244, 244, 246))
            for i, label in enumerate(["iCloud", "   Notes", "   Recipes", "   Recently Deleted"]):
                d.text((x0 + 18, y0 + 60 + 26 * i), label, fill=(60, 60, 60), font=font(14))
            notes = (["Groceries"] if self.note else []) + ["Book club picks", "Trip packing list"]
            for i, title in enumerate(notes):
                top = y0 + 50 + 58 * i
                if i == 0 and self.note:
                    d.rounded_rectangle([x0 + 210, top, x0 + 440, top + 50], radius=8, fill=(255, 214, 10))
                d.text((x0 + 222, top + 8), title, fill=(20, 20, 20), font=font(15))
                d.text((x0 + 222, top + 28), "Today" if i == 0 and self.note else "Yesterday", fill=(110, 110, 110), font=font(12))
            d.line([(x0 + 450, y0 + 40), (x0 + 450, y1)], fill=(225, 225, 228))
            lines = self.note or ["Book club picks", "", "The Remains of the Day", "Piranesi"]
            for i, line in enumerate(lines):
                d.text((x0 + 480, y0 + 60 + 30 * i), line, fill=(20, 20, 20), font=font(24 if i == 0 else 18))
        d.rounded_rectangle([w // 2 - 230, h - 70, w // 2 + 230, h - 8], radius=16, fill=(235, 235, 240))
        for i, c in enumerate([(52, 120, 246), (90, 200, 250), (255, 204, 0), (255, 59, 48), (88, 86, 214), (52, 199, 89)]):
            d.rounded_rectangle([w // 2 - 210 + 72 * i, h - 62, w // 2 - 160 + 72 * i, h - 14], radius=11, fill=c)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        return Screenshot(buf.getvalue(), w, h, 0.0, 0.0, self.width, self.height)


def reply(thought: str, say: str, tool: str, **args) -> ModelReply:
    return ModelReply(content=say, reasoning=thought, tool_calls=[ToolCall(tool, args)])


class DemoModel:
    """Stands in for Holo4: a scripted run, at a believable pace."""

    base_url, model = "http://127.0.0.1:18080/v1", "holo4-35b-a3b"

    def __init__(self):
        self.replies = [
            reply("The user wants a new note. Notes isn't open, so I'll open it first.",
                  "Opening Notes.", "open_app", name="Notes"),
            reply("Notes is open on the notes list. The New Note button is at the top of the list.",
                  "", "click", element="New Note button", x=362, y=95),
            reply("A blank note is ready. I'll type the title on the first line, then the items.",
                  "", "type", text="Groceries\n- eggs\n- milk\n- bread"),
            reply("The note shows the title and all three items, so the task is done.",
                  "", "answer", content="Done: a note called Groceries with eggs, milk and bread is in Notes."),
        ]

    def chat(self, messages, tools=None, **kwargs):
        time.sleep(0.8)
        r = self.replies.pop(0) if self.replies else reply("", "", "answer", content="Done.")
        if kwargs.get("on_reasoning") and r.reasoning:
            kwargs["on_reasoning"](r.reasoning)
        return r

    def close(self):
        pass


def seed(paths: Paths, store) -> None:
    from localcua.models.catalog import HOLO4_35B

    s = paths.settings
    build = next(b for b in HOLO4_35B.fallback if b.quant == "IQ3_XXS")
    import json

    s.write_text(json.dumps({
        "model_id": "holo4-35b-a3b", "variant_id": build.id, "build": build.to_dict(),
        "server": {"autostart": False},
        "agent": {"settle_seconds": 0.3, "stream": False, "scout_sites": "ask"},
        "learning": {"learn_from_unrated_success": False},
        "decisions": {"enabled": False},
    }))
    store.add_knowledge("playbook", "Notes", "Create a note in Notes",
                        "1. Open Notes.\n2. Click New Note at the top of the notes list.\n"
                        "3. Type the title on the first line, then the items.")
    store.add_knowledge("fact", "Notes", "New note shortcut", "cmd+n makes a new note in the selected folder.")
    store.add_knowledge("lesson", "Mail", "Drafts first", "Show the user the draft before sending any email.")
    store.add_knowledge("fact", "wikipedia.org", "How wikipedia.org works (scouted)",
                        "- Search: the box at the top; articles open at /wiki/<Title>.\n"
                        "- The contents list sits in the left column on wide windows.\n"
                        "- Languages are under the globe menu next to the title.", source="recce")
    store.add_knowledge("fact", "general", "Browser", "Prefer Safari for web tasks unless a site needs Chrome.")


def main() -> int:
    import uvicorn
    from playwright.sync_api import sync_playwright

    from localcua.web.app import AppState, create_app

    paths = Paths(HOME).ensure()
    model = DemoModel()
    from localcua.memory.store import MemoryStore

    seed(paths, MemoryStore(paths.memory_db))
    state = AppState(paths, computer=DemoComputer(), client_factory=lambda: model, refresh_catalog=False)
    ready = {"state": "ready", "error": "", "external": False, "base_url": model.base_url, "pid": 1}
    state.server.status = lambda: dict(ready)  # the model shows as loaded; nothing is served
    port = 8791
    server = uvicorn.Server(uvicorn.Config(create_app(state), host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)

    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch()
        except Exception:
            browser = pw.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 800}, device_scale_factor=2,
                                color_scheme="light")
        page.goto(f"http://127.0.0.1:{port}/")
        page.add_style_tag(content="#chat-banner { display: none !important; }")  # the demo screen notice

        def shot(name: str) -> None:
            time.sleep(0.6)
            png = page.screenshot()
            img = Image.open(io.BytesIO(png)).convert("RGB")
            img = img.resize((1600, int(img.height * 1600 / img.width)), Image.LANCZOS)
            img.save(OUT / f"{name}.png", optimize=True)
            print(f"  {name}.png  {(OUT / f'{name}.png').stat().st_size // 1024} KB")

        page.fill("#input", TASK)
        page.keyboard.press("Enter")
        page.wait_for_selector(".msg.agent", timeout=60_000)
        shot("chat")
        for view, name in (("setup", "model"), ("permissions", "permissions"), ("memory", "memory"),
                           ("skills", "skills")):
            page.click(f'button.nav[data-view="{view}"]')
            shot(name)
        browser.close()
    server.should_exit = True
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
