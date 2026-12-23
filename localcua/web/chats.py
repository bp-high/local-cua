"""Saved chats: one JSON-lines file per chat in ~/.localcua/chats.

They stay on this Mac: the folder is outside the git repo and only your user can
read it. Screenshots and streamed thinking are left out; they are large, and
screenshots show whatever was on screen.
"""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from typing import Callable, Optional

SAVED_TYPES = {"user_message", "run_started", "note", "action", "action_result", "approval",
               "question", "resolved", "recalled", "learned", "run_finished",
               "scout_started", "scout_finished", "file"}
CHAT_ID = re.compile(r"[0-9a-f]{12}")


class ChatStore:
    def __init__(self, root: Path, enabled: Callable[[], bool]):
        self.root = root
        self.enabled = enabled
        self._lock = threading.Lock()

    def _file(self, chat_id: str) -> Optional[Path]:
        return self.root / f"{chat_id}.jsonl" if CHAT_ID.fullmatch(chat_id) else None

    def record(self, chat_id: str, event: dict) -> None:
        path = self._file(chat_id)
        if path is None or event.get("type") not in SAVED_TYPES or not self.enabled():
            return
        with self._lock:
            self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, ensure_ascii=False) + "\n")

    def events(self, chat_id: str) -> Optional[list[dict]]:
        path = self._file(chat_id)
        if path is None or not path.exists():
            return None
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # a line cut short when the app quit
        return out

    def summaries(self) -> list[dict]:
        chats = []
        for path in self.root.glob("*.jsonl"):
            events = self.events(path.stem)
            if events is None:
                continue
            asks = [e for e in events if e.get("type") == "user_message"]
            mtime = path.stat().st_mtime
            chats.append({
                "id": path.stem,
                "title": asks[0].get("text", "")[:80] if asks else "(no messages)",
                "messages": len(asks),
                "started": events[0].get("ts", mtime) if events else mtime,
                "updated": mtime,
            })
        return sorted(chats, key=lambda c: c["updated"], reverse=True)

    def delete(self, chat_id: str) -> bool:
        path = self._file(chat_id)
        if path is None or not path.exists():
            return False
        with self._lock:
            path.unlink()
        return True
