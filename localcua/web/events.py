"""Fan events out from worker threads to every open browser tab (SSE)."""

from __future__ import annotations

import asyncio
import itertools
import threading
import time
import uuid
from collections import deque
from typing import Callable, Optional

from localcua import system


class EventBus:
    def __init__(self, history: int = 400):
        self._subs: set[asyncio.Queue] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._history: deque = deque(maxlen=history)
        self._ids = itertools.count(1)
        self._lock = threading.Lock()
        self._listeners: list[Callable[[dict], None]] = []

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def add_listener(self, fn: Callable[[dict], None]) -> None:
        """Call ``fn`` with every event, in order (it runs under the bus lock, so keep it quick)."""
        self._listeners.append(fn)

    def publish(self, event: dict) -> None:
        with self._lock:
            event = {"id": next(self._ids), "ts": time.time(), **event}
            # Thumbnails are large; keep only the newest one in history.
            if event.get("type") == "screenshot":
                self._history = deque((e for e in self._history if e.get("type") != "screenshot"),
                                      maxlen=self._history.maxlen)
            self._history.append(event)
            for fn in self._listeners:
                try:
                    fn(event)
                except Exception:
                    pass  # a listener (e.g. saving the chat) must never break the run
        if self._loop is None:
            return
        for q in list(self._subs):
            self._loop.call_soon_threadsafe(q.put_nowait, event)

    def history(self, after: int = 0) -> list[dict]:
        with self._lock:
            return [e for e in self._history if e["id"] > after]

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self._subs.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._subs.discard(q)


class Pending:
    def __init__(self, kind: str, payload: dict):
        self.id = uuid.uuid4().hex[:10]
        self.kind = kind
        self.payload = payload
        self.done = threading.Event()
        self.value = None


class WebChannel:
    """The agent's line to the person, through the browser UI."""

    def __init__(self, bus: EventBus, notify: Callable[[], bool],
                 window: Optional["WindowController"] = None):
        self.bus = bus
        self.notify = notify
        self.window = window
        self.pending: dict[str, Pending] = {}

    def emit(self, event: dict) -> None:
        self.bus.publish(event)

    def _wait(self, item: Pending, stop: threading.Event):
        self.pending[item.id] = item
        if self.window:
            self.window.show()
        try:
            while not item.done.wait(0.2):
                if stop.is_set():
                    return None
            return item.value
        finally:
            self.pending.pop(item.id, None)
            self.bus.publish({"type": "resolved", "request_id": item.id})
            if self.window and not stop.is_set():
                self.window.hide()

    def approve(self, title: str, detail: str, stop: threading.Event) -> bool:
        item = Pending("approval", {"title": title, "detail": detail})
        self.bus.publish({"type": "approval", "request_id": item.id, "title": title,
                          "detail": detail})
        if self.notify():
            system.notify("localcua needs your approval", title)
        return bool(self._wait(item, stop))

    def ask(self, question: str, stop: threading.Event) -> str:
        item = Pending("question", {"question": question})
        self.bus.publish({"type": "question", "request_id": item.id, "question": question})
        if self.notify():
            system.notify("localcua has a question", question)
        value = self._wait(item, stop)
        return str(value) if value is not None else ""

    def resolve(self, request_id: str, value) -> bool:
        item = self.pending.get(request_id)
        if not item:
            return False
        item.value = value
        item.done.set()
        return True

    def on_run_state(self, running: bool) -> None:
        if self.window is None:
            return
        if running:
            self.window.hide()
            time.sleep(0.7)  # let the window get out of the screenshot
        else:
            self.window.show()


class WindowController:
    """Hides the native localcua window while the agent drives the screen."""

    def __init__(self, enabled: Callable[[], bool]):
        self.enabled = enabled
        self.window = None

    def hide(self) -> None:
        if self.window is not None and self.enabled():
            try:
                self.window.hide()
            except Exception:
                pass

    def show(self) -> None:
        if self.window is not None:
            try:
                self.window.show()
            except Exception:
                pass
