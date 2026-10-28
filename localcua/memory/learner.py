"""Turn finished runs into reusable memory.

After a run, Holo reads a text transcript of what it did (no screenshots, so it
is quick) and writes down:

* a playbook for the kind of task, if the run worked;
* durable facts about your apps, sites and setup;
* lessons from mistakes, and from your correction when you rate a run 👎.

Your ratings then decide which memories keep being recalled (see MemoryStore).
"""

from __future__ import annotations

import json
import re
from typing import Callable, Optional

from localcua.agent.model_client import ModelClient
from localcua.memory.store import MemoryStore

SCHEMA = {
    "type": "object",
    "properties": {
        "success": {"type": "boolean"},
        "playbook": {
            "anyOf": [
                {"type": "null"},
                {
                    "type": "object",
                    "properties": {
                        "scope": {"type": "string"},
                        "title": {"type": "string"},
                        "steps": {"type": "string"},
                    },
                    "required": ["scope", "title", "steps"],
                },
            ]
        },
        "facts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"scope": {"type": "string"}, "fact": {"type": "string"}},
                "required": ["scope", "fact"],
            },
        },
        "lessons": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"scope": {"type": "string"}, "lesson": {"type": "string"}},
                "required": ["scope", "lesson"],
            },
        },
    },
    "required": ["success", "playbook", "facts", "lessons"],
}

SYSTEM = (
    "You review runs of a computer-use agent on the user's Mac and distill them into memory "
    "that makes future runs faster and more reliable. Be concrete: name the UI elements, menu "
    "paths, shortcuts and URLs that worked. Never record passwords, codes, payment details or "
    "the private contents of messages and documents."
)

INSTRUCTIONS = """\
Reply with one JSON object:
- "success": true if the run accomplished the task. If the user rated it, their rating decides.
- "playbook": only if success. A reusable procedure for this kind of task, or null.
  "scope": the app name or website domain where it applies, "title": the general task pattern
  (e.g. "Create a new note in Notes", not one with today's specifics), "steps": short numbered
  steps that skip the detours and dead ends of this run.
- "facts": 0-3 durable facts about the user's apps, websites or setup learned in this run.
- "lessons": 0-2 lessons about what went wrong and how to avoid it, especially from the user's
  correction.
Each "scope" must be one of: {scopes}, or "general".
"""


def transcript(ep: dict, max_steps: int = 60) -> str:
    rating = {1: "thumbs up (worked)", -1: "thumbs down (did not work)"}.get(ep.get("rating", 0), "not rated")
    lines = [
        f"Task: {ep['task']}",
        f"Outcome: {ep['status']}. Final answer: {ep.get('answer', '')[:600]}",
        f"User rating: {rating}",
    ]
    if ep.get("correction"):
        lines.append(f"User correction: {ep['correction']}")
    lines.append("Steps:")
    for st in ep.get("steps_detail", [])[:max_steps]:
        args = dict(st.get("args") or {})
        if "text" in args:
            args["text"] = str(args["text"])[:80]
        if "content" in args:
            args["content"] = str(args["content"])[:80]
        where = " | ".join(x for x in (st.get("app"), st.get("url")) if x)
        lines.append(f"{st['idx']}. [{where}] {st['tool']} {json.dumps(args, ensure_ascii=False)}"
                     f" -> {str(st.get('result', ''))[:120]}")
    return "\n".join(lines)


def parse_json(text: str) -> Optional[dict]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else None
    except json.JSONDecodeError:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            value = json.loads(text[start:end + 1])
            return value if isinstance(value, dict) else None
        except json.JSONDecodeError:
            return None
    return None


def _clean_scope(scope: str, allowed: list[str]) -> str:
    scope = (scope or "").strip()
    for a in allowed:
        if scope.lower() == a.lower():
            return a
    return "general"


class Learner:
    def __init__(self, store: MemoryStore, client: Callable[[], ModelClient],
                 emit: Optional[Callable[[dict], None]] = None):
        self.store = store
        self.client = client
        self.emit = emit or (lambda e: None)

    def record_trace(self, episode_id: int) -> Optional[int]:
        """Save a successful run's steps for replay. No model call."""
        from localcua.decide.replay import build_trace

        ep = self.store.get_episode(episode_id)
        if not ep or ep["status"] != "answered" or ep.get("rating", 0) < 0:
            return None
        steps = build_trace(ep.get("steps_detail") or [])
        if not steps:
            return None
        tid = self.store.save_trace(ep["task"], ep.get("scopes") or [], steps, episode_id)
        self.emit({"type": "learned", "episode_id": episode_id, "items": [
            {"kind": "replay", "scope": ", ".join(ep.get("scopes") or []) or "general",
             "title": f"{len(steps)} steps for: {ep['task'][:60]}"}]})
        return tid

    def reflect(self, episode_id: int) -> list[dict]:
        ep = self.store.get_episode(episode_id)
        if not ep or not ep.get("steps_detail") and not ep.get("correction"):
            return []
        scopes = ep.get("scopes") or []
        prompt = transcript(ep) + "\n\n" + INSTRUCTIONS.format(
            scopes=", ".join(f'"{s}"' for s in scopes) or '"general"')
        reply = self.client().chat(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}],
            temperature=0.2,
            thinking=False,
            stream=False,
            max_tokens=1200,
            response_format={"type": "json_schema",
                             "json_schema": {"name": "run_memory", "schema": SCHEMA}},
        )
        data = parse_json(reply.content) or {}
        learned: list[dict] = []
        rating = ep.get("rating", 0)
        success = bool(data.get("success")) if rating == 0 else rating > 0
        pb = data.get("playbook")
        if success and isinstance(pb, dict) and pb.get("title") and pb.get("steps"):
            scope = _clean_scope(pb.get("scope", ""), scopes)
            self.store.add_knowledge("playbook", scope, pb["title"], str(pb["steps"]),
                                     source="reflection", episode_id=episode_id)
            learned.append({"kind": "playbook", "scope": scope, "title": pb["title"]})
        for f in (data.get("facts") or [])[:3]:
            if isinstance(f, dict) and str(f.get("fact", "")).strip():
                scope = _clean_scope(f.get("scope", ""), scopes)
                fact = str(f["fact"]).strip()
                self.store.add_knowledge("fact", scope, fact[:80], fact, source="reflection",
                                         episode_id=episode_id)
                learned.append({"kind": "fact", "scope": scope, "title": fact[:80]})
        for les in (data.get("lessons") or [])[:2]:
            if isinstance(les, dict) and str(les.get("lesson", "")).strip():
                scope = _clean_scope(les.get("scope", ""), scopes)
                text = str(les["lesson"]).strip()
                self.store.add_knowledge("lesson", scope, text[:80], text, source="reflection",
                                         episode_id=episode_id)
                learned.append({"kind": "lesson", "scope": scope, "title": text[:80]})
        self.store.set_learned(episode_id)
        if learned:
            self.emit({"type": "learned", "episode_id": episode_id, "items": learned})
        return learned
