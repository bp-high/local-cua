"""Replay: fast-forward through a task the agent has done before.

When a run succeeds, its steps are saved as a trace that names each control by
its Accessibility role and label (not by pixel position), e.g. "click AXButton
'New Note'". When you ask for it again, the replay decider walks the trace. Each
step runs only if that control is on screen now, so a changed layout stops the
replay and hands control back to the model. A replayed step costs no model call.

Which requests a trace replays for:

* the identical request: always, typing exactly what was typed before;
* the same request with different values, once you rated the run 👍: the
  original request becomes a template whose slots are the text it typed, so
  "Create a note called Groceries" replays for "Create a note called Errands"
  (typing "Errands") but never for "Delete the note called Groceries";
* a very similar wording (keyword overlap >= 0.8) of a 👍 trace: typed text then
  comes from the text helper.
"""

from __future__ import annotations

import re
from typing import Optional

from localcua.decide.base import Decision, DecisionRequest, Element, Observation
from localcua.memory.store import MemoryStore

FAILED_RESULT = re.compile(r"^(Invalid arguments|Unknown or unavailable|Refused|Not allowed|"
                           r"The user declined|.* failed:)")
MAX_TRACE_STEPS = 40


def _norm_label(s: str, digits: bool = True) -> str:
    s = re.sub(r"\s+", " ", (s or "").strip().casefold())
    return re.sub(r"\d+", "#", s) if not digits else s


def _norm_task(s: str) -> str:
    return re.sub(r"\s+", " ", s.strip()).rstrip(".!?").strip()


def build_trace(steps: list[dict]) -> Optional[list[dict]]:
    """Turn an episode's step log into replayable steps, or None if it cannot be replayed."""
    trace: list[dict] = []
    for st in steps:
        tool, args, result = st["tool"], dict(st.get("args") or {}), str(st.get("result") or "")
        if FAILED_RESULT.match(result):
            continue  # it did nothing
        target = args.get("_target") or {}
        if tool == "click":
            if not (target.get("role") and target.get("label")):
                return None  # no Accessibility identity: cannot be found again reliably
            trace.append({"op": "CLICK", "role": target["role"], "label": target["label"]})
        elif tool == "type":
            if not (target.get("role") and target.get("label")):
                return None
            trace.append({"op": "TYPE_TEXT", "role": target["role"], "label": target["label"],
                          "text": str(args.get("text", "")), "press_enter": bool(args.get("press_enter"))})
        elif tool == "press_keys":
            trace.append({"op": "PRESS_KEYS", "keys": str(args.get("keys", ""))})
        elif tool == "open_app":
            trace.append({"op": "OPEN_APP", "name": str(args.get("name", ""))})
        elif tool == "open_url":
            trace.append({"op": "OPEN_URL", "url": str(args.get("url", ""))})
        elif tool == "scroll" and args.get("direction") in ("up", "down"):
            trace.append({"op": f"SCROLL_{str(args['direction']).upper()}"})
        elif tool == "wait":
            trace.append({"op": "WAIT"})
        elif tool in ("remember", "load_skill"):
            continue
        else:
            # Shell, AppleScript, files, drags, right-clicks, questions to you: never replayed.
            return None
        if len(trace) > MAX_TRACE_STEPS:
            return None
    return trace or None


def match_template(old_task: str, typed: list[str], new_task: str) -> Optional[dict[str, str]]:
    """If new_task is old_task with its typed values swapped, map old value -> new value."""
    old, new = _norm_task(old_task), _norm_task(new_task)
    slots = sorted({t for t in typed if t and t.casefold() in old.casefold()}, key=len, reverse=True)
    if not slots:
        return None
    pattern = re.escape(old)
    names: dict[str, str] = {}
    for i, slot in enumerate(slots):
        esc = re.escape(slot)
        at = pattern.lower().find(esc.lower())
        if at < 0:
            continue
        pattern = pattern[:at] + f"(?P<s{i}>.+?)" + pattern[at + len(esc):]
        names[f"s{i}"] = slot
    if not names:
        return None
    m = re.fullmatch(pattern, new, re.I)
    if not m:
        return None
    return {names[k]: v.strip() for k, v in m.groupdict().items()}


def find_element(obs: Observation, role: str, label: str) -> Optional[Element]:
    """The on-screen control a trace step refers to, if exactly one fits."""
    want = _norm_label(label)
    want_loose = _norm_label(label, digits=False)
    for matcher in (
        lambda e: e.role == role and _norm_label(e.label) == want,
        lambda e: e.role == role and _norm_label(e.label, digits=False) == want_loose,
        lambda e: _norm_label(e.label) == want,
    ):
        hits = [e for e in obs.elements if e.enabled and matcher(e)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return None  # ambiguous: let a model look
    return None


class ReplayDecider:
    name = "replay"

    def __init__(self, store: MemoryStore, min_similarity: float = 0.8):
        self.store = store
        self.min_similarity = min_similarity
        self.reset()

    def reset(self) -> None:
        self.trace: Optional[dict] = None
        self.pos = 0
        self.mode = ""  # identical | template | similar
        self.values: dict[str, str] = {}
        self.tried_for: Optional[str] = None
        self.episode_id: Optional[int] = None

    def start_task(self, task: str, episode_id: int) -> None:
        self.reset()
        self.episode_id = episode_id

    def _choose(self, task: str) -> bool:
        for t in self.store.find_traces(task):
            typed = [s.get("text", "") for s in t["steps"] if s["op"] == "TYPE_TEXT"]
            if t["similarity"] >= 1.0:
                self.mode, self.values = "identical", {x: x for x in typed}
            elif t["trusted"] and (values := match_template(t["task"], typed, task)) is not None:
                self.mode, self.values = "template", values
            elif t["trusted"] and t["similarity"] >= self.min_similarity:
                self.mode, self.values = "similar", {}
            else:
                continue
            self.trace, self.pos = t, 0
            return True
        return False

    def _begin(self, req: DecisionRequest) -> bool:
        if self.tried_for == req.task:
            return False
        self.tried_for = req.task
        if not self._choose(req.task):
            return False
        if self.episode_id:
            self.store.link_trace(self.episode_id, self.trace["id"])
        return True

    def _stop(self, missed: bool = False) -> None:
        if missed and self.trace is not None:
            self.store.trace_missed(self.trace["id"])
        self.trace = None

    def decide(self, req: DecisionRequest) -> Optional[Decision]:
        if self.trace is None and not self._begin(req):
            return None
        steps = self.trace["steps"]
        if self.pos >= len(steps):
            self._stop()  # finished: the model checks the result and answers
            return None
        step = steps[self.pos]
        conf = 0.97 if self.trace["trusted"] else 0.9
        note = f"trace {self.trace['id']} ({self.mode}) step {self.pos + 1}/{len(steps)}"
        op = step["op"]

        def make(**kw) -> Decision:
            return Decision(op=op, confidence=conf, decider=self.name, note=note, **kw)

        if op in ("CLICK", "TYPE_TEXT"):
            el = find_element(req.observation, step["role"], step["label"])
            if el is None or op not in el.ops:
                self._stop(missed=True)
                return None
            d = make(target=el.index)
            if op == "TYPE_TEXT":
                # None asks the text helper (only in "similar" mode, or for text that was
                # not part of the original request).
                d.text = self.values.get(step.get("text", ""))
                d.payload = {"press_enter": bool(step.get("press_enter"))}
        elif op == "PRESS_KEYS":
            d = make(payload={"keys": step["keys"]})
        elif op == "OPEN_APP":
            d = make(payload={"name": step["name"]})
        elif op == "OPEN_URL":
            url = step["url"]
            changed = [old for old, new in self.values.items() if old != new and old.casefold() in url.casefold()]
            if self.mode == "similar" or changed:
                self._stop()  # the URL depends on the old request; let the model choose
                return None
            d = make(payload={"url": url})
        else:
            d = make()
        self.pos += 1
        return d

    def on_result(self, decision: Decision, executed: bool) -> None:
        if not executed:
            self._stop()  # once the model takes over, the rest of the trace is stale
