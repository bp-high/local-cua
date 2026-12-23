"""Paths and persisted settings (``~/.localcua/settings.json``)."""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, Field

from localcua.permissions import Permissions


def home_dir() -> Path:
    return Path(os.environ.get("LOCALCUA_HOME", "~/.localcua")).expanduser()


class Paths:
    def __init__(self, root: Path | None = None):
        self.root = root or home_dir()
        self.settings = self.root / "settings.json"
        self.instructions = self.root / "instructions.md"
        self.skills = self.root / "skills"
        self.memory_db = self.root / "memory.db"
        self.models = self.root / "models"
        self.logs = self.root / "logs"
        self.screenshots = self.root / "screenshots"
        self.chats = self.root / "chats"
        self.browser_profile = self.root / "browser"  # the agent browser's cookies and logins

    def ensure(self) -> "Paths":
        for p in (self.root, self.skills, self.models, self.logs):
            p.mkdir(parents=True, exist_ok=True)
        return self


class ServerSettings(BaseModel):
    port: int = 18080
    ctx_size: int = 32768
    # Absolute path to llama-server; empty means look it up on PATH / Homebrew.
    binary: str = ""
    extra_args: list[str] = Field(default_factory=list)
    # Use an already-running OpenAI-compatible server (LM Studio, vLLM, ...)
    # instead of launching llama-server. Example: http://localhost:1234/v1
    external_base_url: str = ""
    external_model_name: str = ""
    autostart: bool = True


class AgentSettings(BaseModel):
    max_steps: int = 60
    # None uses the model's recommended sampling (Holo4: 0.8; Qwen3.8: 1.0, top_p 0.95, top_k 20).
    temperature: Optional[float] = None
    thinking: bool = True
    # Holo4-27B's chat template supports low / medium / xhigh. H recommends
    # "medium" for agent loops; ignored by the 35B-A3B template.
    reasoning_effort: str = "medium"
    # H's guidance: at most the last 3 screenshots in context.
    max_images: int = 3
    # Evict screenshots two at a time so llama.cpp can reuse its prompt cache
    # on every other step (the model then sees 2-3 screenshots).
    cache_friendly_trim: bool = True
    screenshot_max_width: int = 1280
    settle_seconds: float = 0.6
    tool_choice: str = "required"
    stream: bool = True
    detect_browser_url: bool = True
    save_screenshots: bool = False
    # Keep each chat as a file in ~/.localcua/chats (on this Mac only).
    save_chats: bool = True
    # Hide the localcua window while the agent drives the screen (window mode).
    hide_window_while_running: bool = True
    notify: bool = True
    # Scout a website the first time a task reaches it: look around read-only, write
    # rules for the site into memory, then do the task. "ask" asks you first each time.
    scout_sites: Literal["off", "ask", "auto"] = "ask"
    scout_steps: int = 12
    # Read the site's public robots.txt and sitemap.xml first, to know its sections.
    scout_sitemap: bool = True


class LearningSettings(BaseModel):
    enabled: bool = True
    # Reflect on every run the model reports as successful. When off, only runs
    # you rate thumbs-up are turned into playbooks.
    learn_from_unrated_success: bool = True
    max_memory_chars: int = 3000


DECIDER_NAMES = ("replay", "local", "jev")


class DecisionSettings(BaseModel):
    """Fast "System 1" decisions in front of Holo4 (see localcua/decide)."""

    enabled: bool = True
    # Asked in order; the first confident one acts. Built-ins: replay, local, jev.
    # Your own: "plugin:package.module:ClassName".
    chain: list[str] = Field(default_factory=lambda: ["replay"])
    threshold: float = 0.8
    thresholds: dict[str, float] = Field(default_factory=lambda: {"replay": 0.85, "local": 0.85, "jev": 0.8})
    # Holo4 checks in with a screenshot after this many fast steps in a row.
    max_fast_in_row: int = 8
    ax_max_elements: int = 150
    # "local": the local model writes text for TYPE_TEXT; "none": hand typing to Holo4.
    text_helper: str = "local"
    # The local decider and text helper; blank means the Holo4 server itself.
    local_base_url: str = ""
    local_model: str = ""
    # TypeSafe Jev (hosted). The key can also come from TYPESAFE_API_KEY.
    jev_api_key: str = ""
    jev_model: str = "jev-latest"
    jev_base_url: str = "https://api.typesafe.ai"
    jev_send_text: bool = True
    plugins: dict[str, dict] = Field(default_factory=dict)


class BrowserSettings(BaseModel):
    # The agent's own browser, driven with Playwright (``pip install 'localcua[browser]'``).
    enabled: bool = True
    # "chromium": Playwright's Chrome for Testing (`playwright install chromium`), a separate app
    # from your browsers. "chrome" / "msedge": your installed Chrome or Edge, with its own profile.
    channel: Literal["chromium", "chrome", "msedge"] = "chromium"
    # Hidden window: faster, and the agent can work on a site while you use the screen.
    headless: bool = False


class OfficeSettings(BaseModel):
    # Word, PowerPoint and Excel tools (pip install 'localcua[office]').
    enabled: bool = True
    # Where new documents are saved. It must be inside your allowed folders.
    folder: str = "~/Documents/localcua"
    # "auto": offer the tools when a task mentions documents; "always": on every task.
    offer: Literal["auto", "always"] = "auto"


class Settings(BaseModel):
    model_id: Optional[str] = None
    variant_id: Optional[str] = None  # the selected build's id
    build: Optional[dict] = None  # the selected build (catalog.Build), so startup needs no network
    ui_port: int = 8765
    server: ServerSettings = Field(default_factory=ServerSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)
    learning: LearningSettings = Field(default_factory=LearningSettings)
    permissions: Permissions = Field(default_factory=Permissions)
    decisions: DecisionSettings = Field(default_factory=DecisionSettings)
    browser: BrowserSettings = Field(default_factory=BrowserSettings)
    office: OfficeSettings = Field(default_factory=OfficeSettings)


_lock = threading.Lock()


def load_settings(paths: Paths) -> Settings:
    if paths.settings.exists():
        try:
            return Settings.model_validate(json.loads(paths.settings.read_text()))
        except Exception:
            backup = paths.settings.with_suffix(".invalid.json")
            paths.settings.replace(backup)
    return Settings()


def save_settings(paths: Paths, settings: Settings) -> None:
    with _lock:
        paths.root.mkdir(parents=True, exist_ok=True)
        tmp = paths.settings.with_suffix(".tmp")
        tmp.write_text(settings.model_dump_json(indent=2))
        tmp.replace(paths.settings)


DEFAULT_INSTRUCTIONS = """\
<!--
Always-on instructions for your agent.

Everything in this file outside HTML comments is added to the agent's system
prompt on every run. Write preferences, facts about your setup, and rules.
Examples:

- My default browser is Google Chrome. Prefer it for web tasks.
- My work email is on Gmail (mail.google.com), personal email is in Apple Mail.
- Never send an email or message without showing me the draft first (use ask_user).
- Save downloaded reports to ~/Documents/Reports.
-->
"""

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)


def read_instructions(paths: Paths) -> str:
    if not paths.instructions.exists():
        paths.instructions.parent.mkdir(parents=True, exist_ok=True)
        paths.instructions.write_text(DEFAULT_INSTRUCTIONS)
    return paths.instructions.read_text()


def effective_instructions(paths: Paths) -> str:
    return _COMMENT_RE.sub("", read_instructions(paths)).strip()
