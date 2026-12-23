"""The Holo agent loop.

Follows the conventions Holo4 was trained on (H Company, "Core concepts"):

* each step sends the current screenshot as a user message wrapped in
  ``<observation>`` tags, and keeps at most the last 3 screenshots;
* tools are OpenAI functions with ``tool_choice="required"``; coordinates are
  integers in [0, 1000] relative to the screenshot;
* thinking stays on, and is never replayed into history;
* the task ends when the model calls ``answer``. A step without a tool call is
  not a stop.

On top of that it adds what a personal agent needs: permission gates, a kill
switch, memory recall when the agent reaches an app or site it knows, and an
episode log the learner turns into playbooks.
"""

from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional, Protocol

from PIL import Image

from localcua.agent.model_client import ModelClient, ModelError, ModelReply
from localcua.agent.parsing import ToolCall
from localcua.agent.prompts import build_system_prompt, memory_note
from localcua.agent.scout import (
    FAST_OPS,
    GUIDE_SOURCE,
    SCOUT_GOAL,
    SCOUT_TOOLS,
    fetch_sitemap,
    guide_title,
    pages_line,
    parse_rules,
    refusal,
    same_site,
    scout_prompt,
    sitemap_line,
)
from localcua.agent.terminal import has_line_break, presses_enter, terminal_in_focus
from localcua.agent.tools import (
    BROWSER_TOOLS,
    OFFICE_TOOLS,
    SCREEN_ACTIONS,
    TOOL_BY_NAME,
    UNGATED,
    ToolSpec,
    available_tools,
)
from localcua.computer.base import AppContext, Computer, Screenshot, StopRequested
from localcua.config import Settings
from localcua.decide.base import DecisionRequest, Observation
from localcua.decide.router import DecisionRouter, FastPlan
from localcua.memory.skills import SkillLibrary
from localcua.memory.store import MemoryStore, format_knowledge
from localcua.models.catalog import MODELS
from localcua.office import available as office_available
from localcua.office import mentions_documents
from localcua.permissions import CAPABILITY_LABELS, Capability, Policy

if TYPE_CHECKING:
    from localcua.browser import BrowserController

PLACEHOLDER = "[screenshot evicted]"
SUMMARY_TAG = "<context_summary>"
IMAGE_TOKENS = 1300  # rough cost of one ~1280px screenshot
REASONING_EFFORTS = ("low", "medium", "xhigh")


class UserChannel(Protocol):
    """How the loop talks to the person: the web UI or the terminal."""

    def emit(self, event: dict) -> None: ...
    def approve(self, title: str, detail: str, stop: threading.Event) -> bool: ...
    def ask(self, question: str, stop: threading.Event) -> str: ...
    def on_run_state(self, running: bool) -> None: ...


@dataclass
class RunResult:
    episode_id: int
    status: str  # answered | stopped | failed | step_limit
    answer: str
    steps: int
    scopes: list[str]
    fast_steps: int = 0  # steps taken by a fast decider instead of Holo4


# -- message helpers ---------------------------------------------------------

def observation_message(shot: Screenshot) -> dict:
    b64 = base64.b64encode(shot.png).decode()
    return {"role": "user", "content": [
        {"type": "text", "text": "<observation>\n"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
        {"type": "text", "text": "\n</observation>"},
    ]}


OFFICE_RESULT_CHARS = 12_000  # ~3k tokens of a read document in the agent's context


def _office_detail(name: str, a: dict) -> str:
    """What an approval prompt shows for a document tool: the file and a glimpse of its content."""
    target = a.get("filename") or a.get("new_filename") or "(unnamed)"
    if name == "create_presentation":
        titles = [str(s.get("title", "")) for s in (a.get("slides") or []) if isinstance(s, dict)]
        return f"{target}: {a.get('title', '')}\n" + "\n".join(f"- {t}" for t in titles[:20])
    if name == "create_spreadsheet":
        sheets = [str(s.get("name", "")) for s in (a.get("sheets") or []) if isinstance(s, dict)]
        return f"{target}: sheets {', '.join(sheets)}"
    if name == "create_word_document":
        return f"{target}: {a.get('title', '')}\n\n{str(a.get('content', ''))[:800]}"
    if name.startswith("fill_"):
        return f"{target}, filled from the template {a.get('template', '')}"
    if name == "restyle_presentation":
        return f"{a.get('filename', '')} on the design of {a.get('design') or '(the default)'}"
    if name == "rewrite_presentation_text":
        return f"{a.get('filename', '')} -> {a.get('new_filename', '')} ({len(a.get('segments') or {})} pieces of text)"
    return str(a.get("filename") or a.get("template") or "")


def _history_entry(call: ToolCall, result: str) -> dict:
    """A compact record of one action, for the fast deciders' recent-actions list."""
    entry = {"action": call.name}
    for key in ("element", "text", "keys", "url", "direction"):
        if call.arguments.get(key) not in (None, ""):
            entry[key] = str(call.arguments[key])[:120]
    entry["result"] = result[:120]
    return entry


def hidden_observation(reason: str) -> dict:
    return {"role": "user", "content": [
        {"type": "text", "text": f"<observation>\n[{reason}]\n</observation>"}]}


def is_observation(msg: dict) -> bool:
    content = msg.get("content")
    if msg.get("role") != "user" or not isinstance(content, list) or not content:
        return False
    first = content[0]
    return first.get("type") == "text" and first.get("text", "").startswith("<observation>")


def trim_images(messages: list[dict], keep: int = 3, slack: int = 0) -> int:
    """Keep the newest ``keep`` screenshots; older ones become a text placeholder.

    With ``slack`` > 0, once the limit is exceeded it evicts down to
    ``keep - slack``. The prompt prefix then changes only every few steps, which
    lets llama.cpp reuse its prompt cache in between.
    """
    chunks = [(mi, ci) for mi, m in enumerate(messages)
              if m.get("role") == "user" and isinstance(m.get("content"), list)
              for ci, c in enumerate(m["content"]) if c.get("type") == "image_url"]
    if len(chunks) <= keep:
        return 0
    target = max(1, keep - max(0, slack))
    evict = chunks[: len(chunks) - target]
    for mi, ci in evict:
        messages[mi]["content"][ci] = {"type": "text", "text": PLACEHOLDER}
    return len(evict)


def estimate_tokens(messages: list[dict]) -> int:
    chars, images = 0, 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):
            for c in content:
                if c.get("type") == "image_url":
                    images += 1
                else:
                    chars += len(c.get("text", ""))
        for tc in m.get("tool_calls") or []:
            chars += len(json.dumps(tc))
    return int(chars / 3.2) + images * IMAGE_TOKENS


def _short(value, limit: int = 120) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def compact(messages: list[dict], keep_groups: int = 6) -> bool:
    """Condense everything before the last ``keep_groups`` steps into one text note."""
    obs = [i for i, m in enumerate(messages) if is_observation(m)]
    if len(obs) <= keep_groups:
        return False
    start = obs[-keep_groups]
    lines: list[str] = []
    for m in messages[1:start]:
        role, content = m.get("role"), m.get("content")
        if role == "user" and isinstance(content, str):
            if content.startswith(SUMMARY_TAG):
                inner = content[len(SUMMARY_TAG):].replace("</context_summary>", "").strip()
                lines.extend(inner.splitlines()[1:])
            else:
                lines.append(f"User: {_short(content, 400)}")
        elif role == "assistant":
            if isinstance(content, str) and content.strip():
                lines.append(f"Note: {_short(content, 300)}")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function", {})
                lines.append(f"- {fn.get('name')}({_short(fn.get('arguments', ''), 140)})")
        elif role == "tool":
            lines.append(f"  -> {_short(content, 140)}")
    summary = (f"{SUMMARY_TAG}\nEarlier in this session (older steps condensed):\n"
               + "\n".join(lines[-160:]) + "\n</context_summary>")
    messages[1:start] = [{"role": "user", "content": summary}]
    return True


def _thumbnail(png: bytes, width: int = 560) -> str:
    img = Image.open(io.BytesIO(png)).convert("RGB")
    if img.width > width:
        img = img.resize((width, int(img.height * width / img.width)))
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=70)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


class ToolArgError(ValueError):
    pass


def _num(value) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip().strip("[]()"))
    except ValueError:
        raise ToolArgError(f"expected a number, got {value!r}") from None


def _truncate(text: str, limit: int = 4000) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return text[:half] + f"\n…[{len(text) - limit} characters cut]…\n" + text[-half:]


# -- the session ---------------------------------------------------------------

class AgentSession:
    """One chat with the agent. Each ``send`` runs a task to completion."""

    def __init__(
        self,
        *,
        settings: Callable[[], Settings],
        computer: Computer,
        client: ModelClient,
        store: MemoryStore,
        skills: SkillLibrary,
        instructions: Callable[[], str],
        channel: UserChannel,
        chat_id: str = "",
        screenshot_dir: Optional[Path] = None,
        router: Optional[DecisionRouter] = None,
        browser: Optional["BrowserController"] = None,
    ):
        self.settings = settings
        self.computer = computer
        self.client = client
        self.store = store
        self.skills = skills
        self.instructions = instructions
        self.channel = channel
        self.chat_id = chat_id
        self.screenshot_dir = screenshot_dir
        self.router = router
        self.browser = browser  # the agent's own Playwright browser, when installed
        self.messages: list[dict] = []
        self.task = ""
        self.goal = ""
        self.hints = ""
        self.past_tasks: list[str] = []
        self.recent: list[dict] = []  # compact action log for fast deciders
        self.fast_steps = 0
        self.stop_event = threading.Event()
        self.tool_choice = settings().agent.tool_choice
        self.injected_ids: set[int] = set()
        self.injected_skills: set[str] = set()
        self.seen_scopes: set[str] = set()
        self.tools: list[ToolSpec] = []
        self.episode_id = 0
        self.step = 0
        self._think_buf: list[str] = []
        self._think_last = 0.0
        self._last_typed = ""  # shown when a bare Enter asks to run what is on the command line
        self._scouting = ""  # the website being scouted right now, if any
        self._scout_step = 0
        self._scout_considered: set[str] = set()  # sites this chat already scouted or skipped
        self._scout_web = False  # scouting through the agent browser rather than the screen
        self._web_mode = False  # the last action used the agent browser
        self._office_on = False  # this chat is about documents: keep the office tools

    # -- control ------------------------------------------------------------
    def stop(self) -> None:
        self.stop_event.set()

    def _check_stop(self) -> None:
        if self.stop_event.is_set():
            raise StopRequested("Stopped by user.")

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self._check_stop()
            time.sleep(min(0.1, max(0.0, end - time.monotonic())))

    # -- setup --------------------------------------------------------------
    def _context(self) -> AppContext:
        try:
            return self.computer.context()
        except Exception:
            return AppContext()

    def _start(self, task: str, ctx: AppContext) -> str:
        """Build the system prompt on the first task; recall memory for follow-ups."""
        s = self.settings()
        has_skills = bool(self.skills.enabled())
        if s.office.enabled and office_available() and (
                s.office.offer == "always" or mentions_documents(" ".join([task, *self.past_tasks[-3:]]))):
            self._office_on = True
        self.tools = available_tools(s.permissions, has_skills,
                                     has_browser=self.browser is not None and s.browser.enabled,
                                     has_office=self._office_on and s.office.enabled and office_available())
        recall_on = s.learning.enabled
        knowledge = self.store.recall(task, ctx.scopes, s.learning.max_memory_chars,
                                      exclude=self.injected_ids) if recall_on else []
        inject, index = self.skills.select(task, ctx.scopes, exclude=self.injected_skills,
                                           tools={t.name for t in self.tools})
        self.injected_ids.update(k["id"] for k in knowledge)
        self.injected_skills.update(sk.name for sk in inject)
        self.seen_scopes.update(sc.lower() for sc in ctx.scopes)
        # What fast deciders get as "a procedure that worked before".
        procedures = [k for k in knowledge if k["kind"] in ("playbook", "lesson")]
        self.hints = "\n\n".join(x for x in [format_knowledge(procedures)]
                                 + [f"Skill {sk.name}:\n{sk.body}" for sk in inject] if x)[:3000]
        if not self.messages:
            spec = MODELS.get(s.model_id or "")
            system = build_system_prompt(
                agent_name=spec.agent_name if spec else "Holo, a computer-use agent",
                screen_size=self.computer.screen_size(),
                tools=self.tools,
                instructions=self.instructions(),
                knowledge=knowledge,
                inject_skills=inject,
                index_skills=index,
                blocked_apps=s.permissions.blocked_apps,
                model_note=spec.prompt_note if spec else "",
            )
            self.messages = [{"role": "system", "content": system}]
            return task
        note = memory_note("this task", knowledge, inject)
        return f"{task}\n\n{note}" if note else task

    # -- model --------------------------------------------------------------
    def _on_reasoning(self, piece: str) -> None:
        self._think_buf.append(piece)
        now = time.monotonic()
        if now - self._think_last > 0.25:
            self._flush_thinking()
            self._think_last = now

    def _flush_thinking(self) -> None:
        if self._think_buf:
            self.channel.emit({"type": "thinking", **self._step_tag(),
                               "text": "".join(self._think_buf)})
            self._think_buf = []

    def _call_model(self) -> ModelReply:
        s = self.settings()
        kwargs = {}
        spec = MODELS.get(s.model_id or "")
        if (spec and spec.reasoning_effort_supported and s.agent.thinking
                and s.agent.reasoning_effort in REASONING_EFFORTS):
            kwargs["reasoning_effort"] = s.agent.reasoning_effort
        elif spec and spec.no_thinking_effort and not s.agent.thinking:
            kwargs["reasoning_effort"] = spec.no_thinking_effort  # its template ignores enable_thinking
        sampling = dict(spec.sampling) if spec else {"temperature": 0.8}
        if s.agent.temperature is not None:
            sampling["temperature"] = s.agent.temperature
        retries, squeezed = 0, False
        schemas = [t.schema() for t in self.tools]
        while True:
            self._check_stop()
            try:
                reply = self.client.chat(
                    self.messages, tools=schemas, tool_choice=self.tool_choice,
                    temperature=sampling.get("temperature", 0.8), thinking=s.agent.thinking,
                    template_kwargs=kwargs, sampling=sampling, stream=s.agent.stream,
                    on_reasoning=self._on_reasoning, should_stop=self.stop_event.is_set)
                self._flush_thinking()
                return reply
            except ModelError as exc:
                text = str(exc).lower()
                if exc.status == 400 and self.tool_choice == "required" and "tool_choice" in text:
                    self.tool_choice = "auto"
                    continue
                if exc.status == 400 and not squeezed and any(
                        w in text for w in ("context", "exceed", "too long", "n_ctx")):
                    compact(self.messages, keep_groups=2)
                    trim_images(self.messages, keep=1)
                    squeezed = True
                    continue
                if exc.status in (0, 500, 502, 503, 504) and retries < 2:
                    retries += 1
                    self._sleep(2.0 * retries)
                    continue
                raise

    # -- observation --------------------------------------------------------
    def _observe(self) -> tuple[Optional[Screenshot], AppContext]:
        s = self.settings()
        ctx = self._context()
        if s.permissions.is_blocked_app(ctx.app):
            self.messages.append(hidden_observation(
                f"Screen hidden: {ctx.app} is on the user's blocked list. Switch to another app "
                "with open_app."))
            return None, ctx
        shot = self.computer.screenshot()
        self.messages.append(observation_message(shot))
        self.channel.emit({"type": "screenshot", "image": _thumbnail(shot.png), **self._step_tag()})
        if s.agent.save_screenshots and self.screenshot_dir:
            folder = self.screenshot_dir / str(self.episode_id)
            folder.mkdir(parents=True, exist_ok=True)
            suffix = f"-scout{self._scout_step:02d}" if self._scouting else ""
            (folder / f"{self.step:03d}{suffix}.png").write_bytes(shot.png)
        return shot, ctx

    def _step_tag(self) -> dict:
        """The step an event belongs to: the task's, or the scouting run's while one is on."""
        if self._scouting:
            return {"step": self._scout_step, "scout": self._scouting}
        return {"step": self.step}

    def _fit_context(self) -> None:
        s = self.settings()
        trim_images(self.messages, keep=max(1, s.agent.max_images),
                    slack=1 if s.agent.cache_friendly_trim and s.agent.max_images > 1 else 0)
        budget = int(s.server.ctx_size * 0.7)
        if estimate_tokens(self.messages) > budget:
            compact(self.messages, keep_groups=6)
            if estimate_tokens(self.messages) > budget:
                compact(self.messages, keep_groups=3)

    # -- actions ------------------------------------------------------------
    def _point(self, args: dict, shot: Optional[Screenshot], kx: str = "x", ky: str = "y"):
        if shot is None:
            raise ToolArgError("no screenshot available")
        x, y = args.get(kx), args.get(ky)
        coord = args.get("coordinate") or args.get("point")
        if (x is None or y is None) and isinstance(coord, (list, tuple)) and len(coord) == 2:
            x, y = coord
        if x is None or y is None:
            raise ToolArgError(f"missing {kx}/{ky}")
        return shot.to_screen(_num(x), _num(y))

    def _approval_text(self, call: ToolCall) -> tuple[str, str]:
        a = call.arguments
        detail = {
            "run_shell": a.get("command", ""),
            "run_applescript": a.get("script", ""),
            "write_file": f"{a.get('path', '')}\n\n{str(a.get('content', ''))[:1500]}",
            "read_file": a.get("path", ""),
            "list_dir": a.get("path", ""),
            "open_url": a.get("url", ""),
            "open_app": a.get("name", ""),
            "type": a.get("text", ""),
            "press_keys": a.get("keys", ""),
            "browser_open": a.get("url", ""),
            "browser_type": f"{a.get('text', '')}{' (then Enter)' if a.get('submit') else ''}",
            "browser_click": self._browser_label(a.get("ref")),
            "browser_select": f"{a.get('option', '')} in {self._browser_label(a.get('ref'))}",
            "browser_press": a.get("keys", ""),
            **({call.name: _office_detail(call.name, a)} if call.name in OFFICE_TOOLS else {}),
        }.get(call.name, a.get("element", "") or json.dumps(a, ensure_ascii=False))
        spec = TOOL_BY_NAME.get(call.name)
        label = CAPABILITY_LABELS.get(spec.capability, call.name) if spec and spec.capability else call.name
        return f"{call.name}: {label}", str(detail)

    def _execute(self, call: ToolCall, shot: Optional[Screenshot], ctx: AppContext) -> str:
        s = self.settings()
        perms = s.permissions
        spec = TOOL_BY_NAME.get(call.name)
        if spec is None or spec not in self.tools:
            names = ", ".join(t.name for t in self.tools)
            return f"Unknown or unavailable tool '{call.name}'. Available tools: {names}."
        policy = perms.policy(spec.capability) if spec.capability else Policy.ALLOW
        if policy == Policy.DENY:
            return "Not allowed: the user has not granted this permission."
        if call.name in SCREEN_ACTIONS and (shot is None or perms.is_blocked_app(ctx.app)):
            return (f"Refused: {ctx.app or 'this app'} is on the user's blocked list. Use open_app "
                    "to switch to another app.")
        if policy == Policy.ASK or (perms.confirm_every_action and call.name not in UNGATED):
            title, detail = self._approval_text(call)
            if not self.channel.approve(title, detail, self.stop_event):
                self._check_stop()
                return ("The user declined this action. Do not retry it; choose another approach "
                        "or use ask_user.")
        if call.name in SCREEN_ACTIONS:
            self.computer.check_failsafe()
        handler = getattr(self, f"_do_{call.name}", None)
        if handler is None and call.name in OFFICE_TOOLS:
            def handler(a, _shot, name=call.name):
                return self._do_office(name, a)
        try:
            return handler(call.arguments, shot)
        except ToolArgError as exc:
            return f"Invalid arguments for {call.name}: {exc}"
        except StopRequested:
            raise
        except Exception as exc:  # report tool failures to the model, keep going
            return f"{call.name} failed: {type(exc).__name__}: {exc}"

    def _do_click(self, a, shot):
        x, y = self._point(a, shot)
        self.computer.click(x, y)
        return "Clicked."

    def _do_double_click(self, a, shot):
        x, y = self._point(a, shot)
        self.computer.click(x, y, count=2)
        return "Double-clicked."

    def _do_right_click(self, a, shot):
        x, y = self._point(a, shot)
        self.computer.click(x, y, button="right")
        return "Right-clicked."

    def _do_hover(self, a, shot):
        x, y = self._point(a, shot)
        self.computer.move(x, y)
        return "Moved the mouse."

    def _do_drag(self, a, shot):
        x1, y1 = self._point(a, shot, "x1", "y1")
        x2, y2 = self._point(a, shot, "x2", "y2")
        self.computer.drag(x1, y1, x2, y2)
        return "Dragged."

    def _focused(self) -> Optional[dict]:
        try:
            return self.computer.focused_element() if hasattr(self.computer, "focused_element") else None
        except Exception:
            return None

    def _terminal_gate(self, command: str) -> Optional[str]:
        """None if Enter may run ``command`` where the focus is now; otherwise why it may not.

        Typing into a terminal needs no permission. Enter runs what was typed, so it
        needs the terminal permission, the same way run_shell needs the shell one.
        """
        policy = self.settings().permissions.policy(Capability.TERMINAL)
        if policy == Policy.ALLOW:
            return None
        where = terminal_in_focus(self._context(), self._focused())
        if where is None:
            return None
        if policy == Policy.DENY:
            return ("Not allowed: the user has not granted permission to run commands in a "
                    "terminal. Typing there is fine, but leave running it to the user or use ask_user.")
        if self.channel.approve(f"pressing Enter in {where} (runs the command)", command,
                                self.stop_event):
            return None
        self._check_stop()
        return ("The user declined running this in the terminal. Do not retry it; choose another "
                "approach or use ask_user.")

    def _do_type(self, a, shot):
        text = a.get("text")
        if text is None:
            raise ToolArgError("missing text")
        text = str(text)
        enter = a.get("press_enter")
        enter = enter is True or str(enter).lower() == "true"
        # A line break types as Enter, so text with one is checked before any of it is typed.
        breaks = has_line_break(text)
        if breaks and (refused := self._terminal_gate(text)):
            return f"Did not type the text: its line breaks would run it. {refused}"
        self.computer.type_text(text)
        if not enter:
            self._last_typed = text
            return "Typed the text."
        if not breaks and (refused := self._terminal_gate(text)):
            self._last_typed = text
            return f"Typed the text but did not press Enter. {refused}"
        self.computer.press("return")
        self._last_typed = ""
        return "Typed the text and pressed Enter."

    def _do_press_keys(self, a, shot):
        keys = str(a.get("keys") or a.get("key") or "").strip()
        if not keys:
            raise ToolArgError("missing keys")
        enter = presses_enter(keys)
        if enter:
            line = (f"{self._last_typed}\n\n(the last text typed; Enter runs whatever is on the "
                    "command line)") if self._last_typed else "(whatever is on the command line)"
            if refused := self._terminal_gate(line):
                return f"Did not press {keys}. {refused}"
        self.computer.press(keys)
        if enter:
            self._last_typed = ""
        return f"Pressed {keys}."

    def _do_scroll(self, a, shot):
        direction = str(a.get("direction", "down")).lower()
        if direction not in ("up", "down", "left", "right"):
            raise ToolArgError("direction must be up, down, left or right")
        x = y = None
        if a.get("x") is not None and a.get("y") is not None:
            x, y = self._point(a, shot)
        amount = int(min(max(_num(a.get("amount", 5)), 1), 15))
        self.computer.scroll(x, y, direction, amount)
        return f"Scrolled {direction}."

    def _do_wait(self, a, shot):
        seconds = min(max(_num(a.get("seconds", 2)), 0.5), 10.0)
        self._sleep(seconds)
        return f"Waited {seconds:g} seconds."

    def _do_open_app(self, a, shot):
        name = str(a.get("name", "")).strip()
        if not name:
            raise ToolArgError("missing name")
        if self.settings().permissions.is_blocked_app(name):
            return f"Refused: {name} is on the user's blocked list."
        result = self.computer.open_app(name)
        self._sleep(1.0)
        return result

    def _do_open_url(self, a, shot):
        url = str(a.get("url", "")).strip()
        if not url:
            raise ToolArgError("missing url")
        result = self.computer.open_url(url)
        self._sleep(1.5)
        return result

    # -- the agent's own browser (Playwright) ------------------------------------------
    def _web(self) -> "BrowserController":
        if self.browser is None:
            raise ToolArgError("the agent browser is not available (pip install 'localcua[browser]')")
        return self.browser

    def _browser_label(self, ref) -> str:
        it = self.browser.describe(ref) if self.browser is not None else None
        return f"[{ref}] {it['role']} \"{it['label']}\"" if it else f"[{ref}]"

    @staticmethod
    def _ref(a: dict):
        ref = a.get("ref", a.get("index"))
        if ref is None or not str(ref).strip().lstrip("[").rstrip("]").isdigit():
            raise ToolArgError("ref must be the [number] of a control in the latest browser list")
        return int(str(ref).strip().lstrip("[").rstrip("]"))

    @staticmethod
    def _flag(value) -> bool:
        return value is True or str(value).lower() == "true"

    def _do_browser_open(self, a, shot):
        url = str(a.get("url", "")).strip()
        if not url:
            raise ToolArgError("missing url")
        return self._web().open(url, new_tab=self._flag(a.get("new_tab")))

    def _do_browser_snapshot(self, a, shot):
        return self._web().snapshot(str(a.get("wait_for") or ""))

    def _do_browser_click(self, a, shot):
        return self._web().click(self._ref(a))

    def _do_browser_type(self, a, shot):
        if a.get("text") is None:
            raise ToolArgError("missing text")
        return self._web().type(self._ref(a), str(a["text"]), submit=self._flag(a.get("submit")))

    def _do_browser_select(self, a, shot):
        if not str(a.get("option", "")).strip():
            raise ToolArgError("missing option")
        return self._web().select(self._ref(a), str(a["option"]))

    def _do_browser_press(self, a, shot):
        keys = str(a.get("keys") or a.get("key") or "").strip()
        if not keys:
            raise ToolArgError("missing keys")
        return self._web().press(keys)

    def _do_browser_back(self, a, shot):
        return self._web().back()

    def _do_browser_read(self, a, shot):
        return self._web().read(int(_num(a.get("max_chars") or 8000)))

    def _do_browser_tabs(self, a, shot):
        switch = a.get("switch_to")
        return self._web().tabs(int(_num(switch)) if switch not in (None, "") else None)

    # -- Word, PowerPoint and Excel (the office add-on) ----------------------------------
    def _office_ws(self):
        from localcua.office.documents import Workspace

        s = self.settings()
        perms = s.permissions
        folder = perms.resolve_allowed_path(s.office.folder)
        if folder is None:
            raise ToolArgError(f"the documents folder {s.office.folder} is outside your allowed folders; "
                               "ask the user to add it in Permissions or change it in Settings")
        search = tuple(p for p in (perms.resolve_allowed_path(r) for r in perms.allowed_paths) if p is not None)
        return Workspace(folder, search=search, resolve=perms.resolve_allowed_path)

    def _do_office(self, name: str, a: dict) -> str:
        from localcua.office.documents import run_tool

        try:
            ws = self._office_ws()
        except ToolArgError as exc:
            return f"Not done: {exc}."
        r = run_tool(ws, name, dict(a))
        text = str(r.get("summary") or "")
        if r.get("ok") and r.get("file"):
            path = ws.outputs / r["file"]
            text += f"\nSaved to {path}"
            self.channel.emit({"type": "file", "path": str(path), "name": r["file"], **self._step_tag()})
        if len(text) > OFFICE_RESULT_CHARS:  # a long document: what fits beside the screenshots
            text = (text[:OFFICE_RESULT_CHARS] + f"\n[... {len(text) - OFFICE_RESULT_CHARS} more characters not "
                    "shown. Ask for a specific part, or open the file to read the rest.]")
        return text

    def _after_context(self, tool: str) -> AppContext:
        """The context after an action; after a browser tool, the agent browser's page counts
        as the website the agent is on (for memory, scouting and skills)."""
        ctx = self._context()
        if tool in BROWSER_TOOLS and self.browser is not None and self.browser.url.startswith("http"):
            ctx = replace(ctx, url=self.browser.url)
        return ctx

    def _do_run_shell(self, a, shot):
        command = str(a.get("command", ""))
        if not command.strip():
            raise ToolArgError("missing command")
        shell = "/bin/zsh" if os.path.exists("/bin/zsh") else "/bin/sh"
        try:
            proc = subprocess.run([shell, "-lc", command], capture_output=True, text=True,
                                  timeout=120, cwd=str(Path.home()))
        except subprocess.TimeoutExpired:
            return "Command timed out after 120 seconds."
        out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
        return _truncate(f"exit code {proc.returncode}\n{out.strip()}")

    def _do_run_applescript(self, a, shot):
        script = str(a.get("script", ""))
        if not script.strip():
            raise ToolArgError("missing script")
        try:
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True,
                                  timeout=60)
        except subprocess.TimeoutExpired:
            return "AppleScript timed out after 60 seconds."
        if proc.returncode != 0:
            return _truncate(f"AppleScript error: {proc.stderr.strip()}")
        return _truncate(proc.stdout.strip() or "(no result)")

    def _allowed_path(self, raw: str) -> Path:
        path = self.settings().permissions.resolve_allowed_path(raw)
        if path is None:
            folders = ", ".join(self.settings().permissions.allowed_paths)
            raise ToolArgError(f"{raw} is outside the folders the user allowed ({folders})")
        return path

    def _do_read_file(self, a, shot):
        path = self._allowed_path(str(a.get("path", "")))
        if not path.is_file():
            return f"No file at {path}."
        data = path.read_bytes()
        if b"\x00" in data[:4096]:
            return f"{path} is a binary file ({len(data)} bytes)."
        return _truncate(data.decode(errors="replace"), 20000)

    def _do_list_dir(self, a, shot):
        path = self._allowed_path(str(a.get("path", "")))
        if not path.is_dir():
            return f"No folder at {path}."
        entries = sorted(path.iterdir(), key=lambda p: p.name.lower())[:300]
        lines = [f"{'[dir] ' if p.is_dir() else ''}{p.name}" for p in entries]
        return f"{path}:\n" + "\n".join(lines) if lines else f"{path} is empty."

    def _do_write_file(self, a, shot):
        path = self._allowed_path(str(a.get("path", "")))
        content = a.get("content")
        if content is None:
            raise ToolArgError("missing content")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(content))
        return f"Wrote {len(str(content))} characters to {path}."

    def _do_ask_user(self, a, shot):
        question = str(a.get("question", "")).strip() or "Can you help me continue?"
        reply = self.channel.ask(question, self.stop_event)
        self._check_stop()
        return f"The user replied: {reply}"

    def _do_remember(self, a, shot):
        fact = str(a.get("fact", "")).strip()
        if not fact:
            raise ToolArgError("missing fact")
        scope = str(a.get("scope", "general")).strip() or "general"
        if not self.settings().learning.enabled:
            return "Memory is turned off by the user; nothing was saved."
        kid = self.store.add_knowledge("fact", scope, fact[:80], fact, source="agent",
                                       episode_id=self.episode_id)
        self.injected_ids.add(kid)
        self.channel.emit({"type": "learned", "items": [{"kind": "fact", "scope": scope,
                                                         "title": fact[:80]}]})
        return "Saved to memory."

    def _do_load_skill(self, a, shot):
        skill = self.skills.get(str(a.get("name", "")))
        if skill is None or not skill.enabled:
            names = ", ".join(sk.name for sk in self.skills.enabled())
            return f"No skill with that name. Skills: {names or 'none'}."
        self.injected_skills.add(skill.name)
        return skill.body

    # -- arriving somewhere the agent has memories of --------------------------
    def _memory_for_new_scopes(self, ctx: AppContext) -> str:
        new = [sc for sc in ctx.scopes if sc.lower() not in self.seen_scopes]
        if not new:
            return ""
        self.seen_scopes.update(sc.lower() for sc in new)
        if not self.settings().learning.enabled:
            items = []
        else:
            items = self.store.for_scopes(new, exclude=self.injected_ids, limit=5)
        sk = [k for k in self.skills.enabled()
              if k.name not in self.injected_skills and SkillLibrary.matches_context(k, new)][:2]
        if not items and not sk:
            return ""
        self.injected_ids.update(i["id"] for i in items)
        self.injected_skills.update(k.name for k in sk)
        self.store.mark_used(self.episode_id, [i["id"] for i in items])
        label = ", ".join(dict.fromkeys(i["scope"] for i in items)) or ", ".join(new)
        self.channel.emit({"type": "recalled", "scopes": [label],
                           "items": [i["title"] for i in items] + [f"skill: {k.name}" for k in sk]})
        return memory_note(label, items, sk)

    # -- scouting a website new to the agent -------------------------------------------
    def _maybe_scout(self, ctx: AppContext, via_browser: bool = False) -> str:
        """Scout the website in ``ctx`` on this chat's first visit, unless memory already has
        a guide for it. Returns a note with the guide for the task's conversation, or ""."""
        s = self.settings()
        domain = ctx.domain
        if (s.agent.scout_sites == "off" or self._scouting or not domain or not s.learning.enabled
                or domain in self._scout_considered or s.permissions.is_blocked_app(ctx.app)
                or s.permissions.policy(Capability.SCREEN) == Policy.DENY):
            return ""
        self._scout_considered.add(domain)
        if self.store.site_guide(domain) is not None or self.store.for_scopes([domain], limit=1):
            return ""  # not new: memory already knows this site
        steps = max(1, s.agent.scout_steps)
        if s.agent.scout_sites == "ask" and not self.channel.approve(
                f"scouting {domain} first (up to {steps} read-only steps)",
                f"{domain} is new to the agent. Before the task it would look around the site "
                "(menus, links, search) without signing in, submitting, buying or accepting "
                f"anything, save what it learns as rules for {domain} in memory, then come back "
                f"to\n{ctx.url}\nand do the task.", self.stop_event):
            self._check_stop()
            return ""
        rules, sitemap, pages = self._scout(ctx, domain, steps, via_browser)
        maps = [x for x in (sitemap_line(sitemap), pages_line(pages)) if x]
        self.channel.emit({"type": "scout_finished", "domain": domain, "rules": rules,
                           "sections": len(sitemap.get("sections") or []), "pages": len(pages)})
        if not rules:
            return ""  # nothing learned; a later chat may try again
        kid = self.store.add_knowledge("fact", domain, guide_title(domain),
                                       "\n".join(f"- {x}" for x in rules + maps),
                                       source=GUIDE_SOURCE, episode_id=self.episode_id)
        self.injected_ids.add(kid)
        item = self.store.get_knowledge(kid)
        return memory_note(f"{domain} (just scouted)", [item] if item else [], [])

    def _scout(self, ctx: AppContext, domain: str, steps: int,
               via_browser: bool = False) -> tuple[list[str], dict, dict[str, str]]:
        """Look around ``domain`` read-only for up to ``steps`` actions, then go back to where
        the task was. Returns the rules, the site's sitemap summary and the pages opened.

        When Jev (or the local decider) is in the decider chain it picks where to look next,
        so Holo4 is only called when it is unsure, every few fast steps, and to write the rules.
        """
        s = self.settings()
        spec = MODELS.get(s.model_id or "")
        sitemap: dict = {}
        if s.agent.scout_sitemap:
            try:
                sitemap = fetch_sitemap(domain)
            except Exception:
                sitemap = {}
        pages: dict[str, str] = {ctx.url: ctx.window_title}
        history: list[dict] = []
        saved_messages, saved_tools = self.messages, self.tools
        saved_fast = self.router.fast_in_row if self.router is not None else 0
        intro = "\n".join(x for x in (f"Scout {domain} now. You are at {ctx.url}.", sitemap_line(sitemap)) if x)
        self.messages = [
            {"role": "system", "content": scout_prompt(
                agent=spec.agent_name if spec else "Holo, a computer-use agent", domain=domain,
                task=self.task, steps=steps, screen=self.computer.screen_size(),
                note=spec.prompt_note if spec else "")},
            {"role": "user", "content": intro},
        ]
        self.tools = [t for t in saved_tools if t.name in SCOUT_TOOLS]
        self._scouting, self._scout_step, self._scout_web = domain, 0, via_browser
        if self.router is not None:
            self.router.fast_in_row = 0
        self.channel.emit({"type": "scout_started", "domain": domain, "url": ctx.url, "steps": steps,
                           "sitemap_pages": sitemap.get("pages", 0)})
        rules: list[str] = []
        answered = False
        try:
            for self._scout_step in range(1, steps + 1):
                self._check_stop()
                if not via_browser and self._scout_fast_step(domain, ctx.url, history, pages):
                    continue
                shot, now = self._observe()
                self._fit_context()
                reply = self._call_model()
                if self.router is not None:
                    self.router.model_step()
                self.messages.append({"role": "assistant", "content": reply.content,
                                      **({"tool_calls": [c.to_message() for c in reply.tool_calls]}
                                         if reply.tool_calls else {})})
                if reply.content:
                    self.channel.emit({"type": "note", **self._step_tag(), "text": reply.content})
                for call in reply.tool_calls:
                    self._check_stop()
                    if call.name == "answer":
                        rules = parse_rules(str(call.arguments.get("content") or reply.content or ""))
                        answered = True
                        break
                    self.channel.emit({"type": "action", **self._step_tag(), "tool": call.name,
                                       "args": call.arguments})
                    result = self._scout_refusal(call, shot, domain) or self._execute(call, shot, now)
                    result, after = self._scout_after(call.name, result, domain, ctx.url, pages)
                    self.messages.append({"role": "tool", "tool_call_id": call.id,
                                          "content": f"{result} {after.describe()}".strip()})
                    history.append(_history_entry(call, result))
                    self.channel.emit({"type": "action_result", **self._step_tag(), "tool": call.name,
                                       "result": result, "context": after.describe()})
                if answered:
                    break
            if not answered:
                maps = "\n".join(x for x in (sitemap_line(sitemap), pages_line(pages)) if x)
                self.messages.append({"role": "user", "content": (
                    'Scouting time is up. Call answer now with the rules you learned, one per line '
                    'starting with "- ".' + (f"\n\nWhat scouting saw:\n{maps}" if maps else ""))})
                self.tools = [TOOL_BY_NAME["answer"]]
                reply = self._call_model()
                text = next((str(c.arguments.get("content") or "") for c in reply.tool_calls
                             if c.name == "answer"), "")
                rules = parse_rules(text or reply.content)
        finally:
            self.messages, self.tools = saved_messages, saved_tools
            if self.router is not None:
                self.router.fast_in_row = saved_fast
            self._scouting = ""
        if via_browser and self.browser is not None:
            if self.browser.url.rstrip("/") != ctx.url.rstrip("/"):
                self.browser.open(ctx.url)
        else:
            now = self._context()
            if now.app == ctx.app and now.url.rstrip("/") != ctx.url.rstrip("/"):
                self._go_to(ctx.url)
        self._scout_web = False
        return rules, sitemap, pages

    def _scout_fast_step(self, domain: str, start_url: str, history: list[dict],
                         pages: dict[str, str]) -> bool:
        """One scouting step picked by a fast decider (Jev or local; never replay, which
        follows the task's own recordings). False means Holo4 takes the step."""
        s = self.settings()
        perms = s.permissions
        if (self.router is None or not s.decisions.enabled or not s.decisions.chain
                or not hasattr(self.computer, "ax_snapshot") or perms.confirm_every_action
                or perms.policy(Capability.SCREEN) != Policy.ALLOW):
            return False
        ctx = self._context()
        if perms.is_blocked_app(ctx.app):
            return False
        try:
            obs = self.computer.ax_snapshot(s.decisions.ax_max_elements, ctx)
        except Exception:
            return False
        if obs is None or not obs.elements:
            return False
        req = DecisionRequest(goal=SCOUT_GOAL.format(domain=domain, task=self.task or "(not given)"),
                              task=f"Scout {domain}", observation=obs, history=history[-10:],
                              scopes=ctx.scopes)
        plan = self.router.propose(req, skip=("replay",))
        if plan is None:
            return False
        d, el = plan.decision, plan.element
        ident = {"role": el.role, "label": el.label} if el is not None else None
        name = {"CLICK": "click", "TYPE_TEXT": "type"}.get(d.op, "")
        if d.op not in FAST_OPS or (name and refusal(
                name, {"element": el.label if el else "", "text": plan.text or ""}, domain,
                target=ident, focused=ident)):
            self.router.executed(plan, False)
            return False
        try:
            call, result, _extra = self._run_plan(plan, obs)
        except StopRequested:
            raise
        except Exception as exc:
            self.router.executed(plan, False)
            self.channel.emit({"type": "log", "level": "warning", "text": f"Fast scouting step failed: {exc}"})
            return False
        self.router.executed(plan, True)
        self.channel.emit({"type": "action", **self._step_tag(), "tool": call.name, "args": call.arguments,
                           "fast": {"decider": d.decider, "confidence": round(d.confidence, 3),
                                    "latency_ms": d.latency_ms, "note": d.note}})
        result, after = self._scout_after(call.name, result, domain, start_url, pages)
        tag = f"[fast path: {d.decider} {d.confidence:.2f}]"
        self.messages.append({"role": "assistant", "content": "", "tool_calls": [call.to_message()]})
        self.messages.append({"role": "tool", "tool_call_id": call.id,
                              "content": " ".join(x for x in (result, tag, after.describe()) if x)})
        history.append(_history_entry(call, result))
        self.channel.emit({"type": "action_result", **self._step_tag(), "tool": call.name,
                           "result": result, "context": after.describe()})
        return True

    def _scout_refusal(self, call: ToolCall, shot: Optional[Screenshot], domain: str) -> Optional[str]:
        target = None
        if call.name in ("click", "double_click") and hasattr(self.computer, "element_at"):
            try:
                target = self.computer.element_at(*self._point(call.arguments, shot))
            except Exception:
                target = None
        focused = self._focused() if call.name == "type" else None
        if call.name in ("browser_click", "browser_type") and self.browser is not None:
            try:
                ref = self._ref(call.arguments)  # "[3]" and "3" alike, as the handler reads it
            except ToolArgError:
                return None  # the handler reports the bad ref
            target = focused = self.browser.describe(ref)
        return refusal(call.name, call.arguments, domain, target, focused)

    def _scout_after(self, name: str, result: str, domain: str, start_url: str,
                     pages: dict[str, str]) -> tuple[str, AppContext]:
        """Settle, bring scouting back if it left the site, and note the page it is on."""
        settle = self.settings().agent.settle_seconds
        if name != "wait" and settle > 0:
            self._sleep(settle)
        after = self._after_context(name)
        if after.domain and not same_site(after.domain, domain):
            self._go_to(start_url)
            result = f"{result} That left {domain}, so scouting went back to {start_url}."
            after = self._after_context(name)
        if after.url and same_site(after.url, domain) and after.url not in pages:
            pages[after.url] = after.window_title
        return result, after

    def _go_to(self, url: str) -> None:
        """Open ``url`` in the frontmost browser tab (cmd+L, the address, Enter), or in the
        agent browser when scouting through it."""
        if not url:
            return
        if self._scout_web and self.browser is not None:
            self.browser.open(url)
            return
        self.computer.press("cmd+l")
        self.computer.type_text(url)
        self.computer.press("return")
        self._sleep(1.5)

    def _close_dangling_calls(self) -> None:
        for i in range(len(self.messages) - 1, -1, -1):
            msg = self.messages[i]
            if msg.get("role") != "assistant":
                continue
            answered = {m.get("tool_call_id") for m in self.messages[i + 1:] if m.get("role") == "tool"}
            for tc in msg.get("tool_calls") or []:
                if tc["id"] not in answered:
                    self.messages.append({"role": "tool", "tool_call_id": tc["id"],
                                          "content": "Not executed: the run was interrupted."})
            return

    # -- fast decisions -----------------------------------------------------------
    def _remember_action(self, name: str, args: dict, result: str, fast: str = "") -> None:
        entry = {"action": name}
        for key in ("element", "text", "keys", "url", "name", "direction"):
            if args.get(key) not in (None, ""):
                entry[key] = str(args[key])[:120]
        entry["result"] = result[:120]
        if fast:
            entry["fast"] = fast
        self.recent = (self.recent + [entry])[-20:]

    def _target_identity(self, call: ToolCall, shot: Optional[Screenshot]) -> Optional[dict]:
        """Which control a Holo4 click or type hit, so the step can be replayed later."""
        try:
            if call.name == "click" and hasattr(self.computer, "element_at"):
                x, y = self._point(call.arguments, shot)
                return self.computer.element_at(x, y)
            if call.name == "type" and hasattr(self.computer, "focused_element"):
                return self.computer.focused_element()
        except Exception:
            return None
        return None

    def _normalized(self, obs: Observation, x: float, y: float) -> tuple[int, int]:
        sx, sy, sw, sh = obs.screen
        return (int(round(min(max((x - sx) / sw, 0), 1) * 1000)),
                int(round(min(max((y - sy) / sh, 0), 1) * 1000)))

    def _run_plan(self, plan: FastPlan, obs: Observation) -> tuple[ToolCall, str, dict]:
        """Carry out a fast decision. Returns the equivalent Holo tool call, its result, and
        the arguments to log."""
        d, el, c = plan.decision, plan.element, self.computer
        self.computer.check_failsafe()
        if d.op == "CLICK":
            nx, ny = self._normalized(obs, *el.center)
            if not (hasattr(c, "ax_press") and c.ax_press(el)):
                c.click(*el.center)
            return (ToolCall("click", {"element": el.label, "x": nx, "y": ny}), "Clicked.",
                    {"_target": {"role": el.role, "label": el.label}})
        if d.op == "TYPE_TEXT":
            if not (hasattr(c, "ax_focus") and c.ax_focus(el)):
                c.click(*el.center)
            c.press("cmd+a")
            c.type_text(plan.text or "")
            enter = bool(d.payload.get("press_enter"))
            if enter:
                c.press("return")
            return (ToolCall("type", {"text": plan.text, "press_enter": enter}),
                    f"Typed into {el.label!r}" + (" and pressed Enter." if enter else "."),
                    {"_target": {"role": el.role, "label": el.label}})
        if d.op in ("PRESS_ENTER", "PRESS_KEYS"):
            keys = "return" if d.op == "PRESS_ENTER" else d.payload["keys"]
            c.press(keys)
            return ToolCall("press_keys", {"keys": keys}), f"Pressed {keys}.", {}
        if d.op in ("SCROLL_DOWN", "SCROLL_UP"):
            direction = d.op.split("_")[1].lower()
            sx, sy, sw, sh = obs.screen
            c.scroll(sx + sw / 2, sy + sh / 2, direction, 5)
            return ToolCall("scroll", {"direction": direction}), f"Scrolled {direction}.", {}
        if d.op == "WAIT":
            self._sleep(1.0)
            return ToolCall("wait", {"seconds": 1}), "Waited 1 second.", {}
        if d.op == "OPEN_APP":
            result = c.open_app(d.payload["name"])
            self._sleep(1.0)
            return ToolCall("open_app", {"name": d.payload["name"]}), result, {}
        if d.op == "OPEN_URL":
            result = c.open_url(d.payload["url"])
            self._sleep(1.5)
            return ToolCall("open_url", {"url": d.payload["url"]}), result, {}
        raise ValueError(f"cannot run fast operation {d.op}")

    def _fast_step(self) -> bool:
        """Try one step with the fast deciders. False means Holo4 takes this step."""
        s = self.settings()
        if self.router is None or not s.decisions.enabled or not s.decisions.chain \
                or not hasattr(self.computer, "ax_snapshot"):
            return False
        perms = s.permissions
        # Anything you asked to approve goes through Holo4 and the approval prompt.
        if perms.confirm_every_action or perms.policy(Capability.SCREEN) != Policy.ALLOW:
            return False
        if self._web_mode:
            return False  # it reads the frontmost app, not the agent's own browser
        ctx = self._context()
        if perms.is_blocked_app(ctx.app):
            return False
        try:
            obs = self.computer.ax_snapshot(s.decisions.ax_max_elements, ctx)
        except Exception:
            return False
        if obs is None or not obs.elements:
            return False
        req = DecisionRequest(goal=self.goal, task=self.task, observation=obs,
                              history=self.recent[-10:], hints=self.hints, scopes=ctx.scopes)
        plan = self.router.propose(req)
        if plan is None:
            return False
        d = plan.decision
        if d.op in ("OPEN_APP", "OPEN_URL") and (
                perms.policy(Capability.APPS) != Policy.ALLOW
                or (d.op == "OPEN_APP" and perms.is_blocked_app(d.payload.get("name")))):
            self.router.executed(plan, False)
            return False
        enters = (d.op == "PRESS_ENTER"
                  or (d.op == "PRESS_KEYS" and presses_enter(str(d.payload.get("keys", ""))))
                  or (d.op == "TYPE_TEXT" and (bool(d.payload.get("press_enter"))
                                               or has_line_break(plan.text or ""))))
        if enters and perms.policy(Capability.TERMINAL) != Policy.ALLOW:
            el = plan.element
            focus = {"role": el.role, "label": el.label} if el is not None else self._focused()
            if terminal_in_focus(ctx, focus):
                # Enter in a terminal runs a command: Holo4 takes it, behind your approval.
                self.router.executed(plan, False)
                return False
        try:
            call, result, extra = self._run_plan(plan, obs)
        except StopRequested:
            raise
        except Exception as exc:
            self.router.executed(plan, False)
            self.channel.emit({"type": "log", "level": "warning", "text": f"Fast step failed: {exc}"})
            return False
        self.router.executed(plan, True)
        self.fast_steps += 1
        tag = f"[fast path: {d.decider} {d.confidence:.2f}]"
        self.channel.emit({"type": "action", "step": self.step, "tool": call.name, "args": call.arguments,
                           "fast": {"decider": d.decider, "confidence": round(d.confidence, 3),
                                    "latency_ms": d.latency_ms, "note": d.note}})
        if s.agent.settle_seconds > 0:
            self._sleep(s.agent.settle_seconds)
        after = self._context()
        note = self._memory_for_new_scopes(after)
        desc = after.describe()
        full = " ".join(x for x in (result, tag, desc) if x) + (f"\n\n{note}" if note else "")
        self.messages.append({"role": "assistant", "content": "", "tool_calls": [call.to_message()]})
        self.messages.append({"role": "tool", "tool_call_id": call.id, "content": full})
        self.store.add_step(self.episode_id, self.step, call.name,
                            {**call.arguments, **extra, "_fast": d.decider}, result, after.app, after.url)
        self._remember_action(call.name, call.arguments, result, fast=d.decider)
        self.channel.emit({"type": "action_result", "step": self.step, "tool": call.name,
                           "result": result, "context": desc})
        return True

    # -- the loop -------------------------------------------------------------
    def send(self, task: str) -> RunResult:
        self.stop_event.clear()
        s = self.settings()
        ctx0 = self._context()
        user_text = self._start(task, ctx0)
        self.messages.append({"role": "user", "content": user_text})
        self.episode_id = self.store.start_episode(task, self.chat_id, s.model_id or "")
        self.store.mark_used(self.episode_id, self.injected_ids)
        self.task = task
        self.goal = task + (f"\n(Earlier in this chat: {'; '.join(self.past_tasks[-3:])})"
                            if self.past_tasks else "")
        self.past_tasks.append(task)
        self.fast_steps = 0
        if self.router is not None:
            self.router.start_task(task, self.episode_id)
        scopes: set[str] = set(ctx0.scopes)
        status, answer, last_note = "step_limit", "", ""
        no_tool_streak = 0
        self.step = 0
        self.channel.emit({"type": "run_started", "episode_id": self.episode_id, "task": task})
        self.channel.on_run_state(True)
        try:
            scouted = self._maybe_scout(ctx0)  # a website new to the agent: look around first
            if scouted:
                self.messages[-1]["content"] = f"{self.messages[-1]['content']}\n\n{scouted}"
            for self.step in range(1, max(1, s.agent.max_steps) + 1):
                self._check_stop()
                if self._fast_step():
                    continue
                shot, ctx = self._observe()
                scopes.update(ctx.scopes)
                self._fit_context()
                reply = self._call_model()
                if self.router is not None:
                    self.router.model_step()
                self.messages.append({
                    "role": "assistant",
                    "content": reply.content,
                    **({"tool_calls": [c.to_message() for c in reply.tool_calls]}
                       if reply.tool_calls else {}),
                })
                if reply.content:
                    last_note = reply.content
                    self.channel.emit({"type": "note", "step": self.step, "text": reply.content})
                if not reply.tool_calls:
                    no_tool_streak += 1
                    if no_tool_streak >= 3 and reply.content:
                        status, answer = "answered", reply.content
                        break
                    continue
                no_tool_streak = 0
                finished = False
                for call in reply.tool_calls:
                    self._check_stop()
                    if call.name == "answer":
                        answer = str(call.arguments.get("content") or call.arguments.get("_raw")
                                     or reply.content or "Done.")
                        self.messages.append({"role": "tool", "tool_call_id": call.id,
                                              "content": "Answer delivered to the user."})
                        status, finished = "answered", True
                        break
                    self.channel.emit({"type": "action", "step": self.step, "tool": call.name,
                                       "args": call.arguments})
                    log_args = call.arguments
                    if call.name in ("click", "type"):
                        target = self._target_identity(call, shot)
                        if target:
                            log_args = {**call.arguments, "_target": target}
                    result = self._execute(call, shot, ctx)
                    if call.name not in UNGATED:
                        settle = s.agent.settle_seconds
                        if settle > 0:
                            self._sleep(settle)
                    self._web_mode = call.name in BROWSER_TOOLS
                    after = self._after_context(call.name)
                    # arrived on a website new to the agent
                    scouted = self._maybe_scout(after, via_browser=self._web_mode)
                    if scouted:
                        after = self._after_context(call.name)
                    scopes.update(after.scopes)
                    note = "\n\n".join(x for x in (scouted, self._memory_for_new_scopes(after)) if x)
                    full = result
                    if call.name in SCREEN_ACTIONS or call.name in ("open_app", "open_url"):
                        desc = after.describe()
                        full = f"{result} {desc}".strip() if desc else result
                    if note:
                        full = f"{full}\n\n{note}"
                    self.messages.append({"role": "tool", "tool_call_id": call.id, "content": full})
                    self.store.add_step(self.episode_id, self.step, call.name, log_args,
                                        result, after.app, after.url)
                    self._remember_action(call.name, call.arguments, result)
                    self.channel.emit({"type": "action_result", "step": self.step,
                                       "tool": call.name, "result": result,
                                       "context": after.describe()})
                if finished:
                    break
            else:
                answer = (f"I reached the step limit ({s.agent.max_steps}) before finishing."
                          + (f" Last progress: {last_note}" if last_note else ""))
        except StopRequested as exc:
            status, answer = "stopped", str(exc) or "Stopped."
            self._close_dangling_calls()
        except ModelError as exc:
            status, answer = "failed", f"Model error: {exc}"
            self._close_dangling_calls()
        except Exception as exc:
            status, answer = "failed", f"{type(exc).__name__}: {exc}"
            self._close_dangling_calls()
        finally:
            self.channel.on_run_state(False)
        steps = self.step
        self.store.finish_episode(self.episode_id, status, answer, sorted(scopes), steps)
        result = RunResult(self.episode_id, status, answer, steps, sorted(scopes), self.fast_steps)
        self.channel.emit({"type": "run_finished", "episode_id": self.episode_id,
                           "status": status, "answer": answer, "steps": steps,
                           "fast_steps": self.fast_steps})
        return result
