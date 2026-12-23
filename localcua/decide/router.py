"""The decision router: ask cheap deciders first, fall back to Holo4.

For each step, deciders in your chain are asked in order. The first decision
that clears its confidence threshold runs, without a screenshot or a Holo4
call. Holo4 takes the step when:

* no decider is confident (or none has anything to say),
* a decider says DONE or ESCALATE (Holo4 checks the screen and answers),
* the target looks consequential (Send, Delete, Buy, Confirm, ...),
* Enter would be pressed outside a search or address field (it sends messages
  in chat apps),
* typing needs text the goal does not give,
* the fast path has taken several steps in a row (Holo4 checks in with a
  screenshot so a wrong turn cannot run on).

Plug in your own decider by adding "plugin:package.module:ClassName" to the
chain. The class is built as ``ClassName(config)`` with the dict from
``settings.decisions.plugins[<that entry>]`` and must provide ``name`` and
``decide(request) -> Decision | None``.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Callable, Optional

from localcua.decide.base import (
    STOP_OPS,
    TARGET_OPS,
    Decider,
    Decision,
    DecisionRequest,
    Element,
    enter_is_safe,
    is_risky,
)
from localcua.decide.jev import JevDecider
from localcua.decide.local import LocalChoiceDecider, TextHelper
from localcua.decide.replay import ReplayDecider
from localcua.memory.store import MemoryStore

RISKY_KEYS = ("return", "enter", "delete", "backspace", "cmd+q", "command+q")


@dataclass
class FastPlan:
    decision: Decision
    element: Optional[Element]
    text: Optional[str]


def risky_keys(keys: str) -> bool:
    k = keys.lower().replace(" ", "")
    return "+" in k and any(r in k for r in RISKY_KEYS)


def load_plugin(entry: str, config: dict) -> Decider:
    path = entry.split(":", 1)[1]
    module_name, _, cls_name = path.partition(":")
    if not cls_name:
        raise ValueError(f"plugin entry must look like plugin:package.module:ClassName, got {entry!r}")
    cls = getattr(importlib.import_module(module_name), cls_name)
    decider = cls(config)
    if not hasattr(decider, "decide") or not getattr(decider, "name", ""):
        raise TypeError(f"{path} must have a name and a decide(request) method")
    return decider


class DecisionRouter:
    def __init__(self, settings: Callable, store: MemoryStore,
                 base_url: Callable[[], str], model: Callable[[], str],
                 emit: Callable[[dict], None] = lambda e: None):
        self.settings = settings
        self.store = store
        self._holo_base_url = base_url
        self._holo_model = model
        self.emit = emit
        self.replay = ReplayDecider(store)
        self._cache: dict[str, Decider] = {}
        self._cache_key: tuple = ()
        self.fast_in_row = 0

    # -- configuration ------------------------------------------------------
    def _local_url(self) -> str:
        return self.settings().decisions.local_base_url or self._holo_base_url()

    def _local_model(self) -> str:
        return self.settings().decisions.local_model or self._holo_model()

    def chain(self) -> list[Decider]:
        cfg = self.settings().decisions
        key = (tuple(cfg.chain), cfg.jev_api_key, cfg.jev_model, cfg.jev_base_url, cfg.jev_send_text,
               repr(sorted(cfg.plugins.items())))
        if key != self._cache_key:
            self._cache, self._cache_key = {}, key
        out: list[Decider] = []
        for entry in cfg.chain:
            if entry == "replay":
                out.append(self.replay)
                continue
            if entry not in self._cache:
                try:
                    if entry == "local":
                        self._cache[entry] = LocalChoiceDecider(self._local_url, self._local_model)
                    elif entry == "jev":
                        self._cache[entry] = JevDecider(cfg.jev_api_key, cfg.jev_model, cfg.jev_base_url,
                                                        cfg.jev_send_text)
                    elif entry.startswith("plugin:"):
                        self._cache[entry] = load_plugin(entry, dict(cfg.plugins.get(entry, {})))
                    else:
                        continue
                except Exception as exc:
                    self.emit({"type": "log", "level": "warning",
                               "text": f"Could not load decider {entry}: {exc}"})
                    continue
            out.append(self._cache[entry])
        return out

    def text_helper(self) -> Optional[TextHelper]:
        if self.settings().decisions.text_helper != "local":
            return None
        if "text_helper" not in self._cache:
            self._cache["text_helper"] = TextHelper(self._local_url, self._local_model)
        return self._cache["text_helper"]  # type: ignore[return-value]

    # -- per task -------------------------------------------------------------
    def start_task(self, task: str, episode_id: int) -> None:
        self.replay.start_task(task, episode_id)
        self.fast_in_row = 0

    def model_step(self) -> None:
        """Holo4 just took a step."""
        self.fast_in_row = 0

    def _escalate(self, decider, decision: Optional[Decision], reason: str) -> None:
        if decision is not None and hasattr(decider, "on_result"):
            decider.on_result(decision, False)
        self.emit({"type": "fast_escalated", "decider": getattr(decider, "name", "?"), "reason": reason,
                   "op": decision.op if decision else None,
                   "confidence": round(decision.confidence, 3) if decision else None})

    def propose(self, req: DecisionRequest, skip: tuple[str, ...] = ()) -> Optional[FastPlan]:
        """``skip`` names deciders to leave out, e.g. replay while scouting a website."""
        cfg = self.settings().decisions
        if self.fast_in_row >= max(1, cfg.max_fast_in_row):
            self.fast_in_row = 0
            return None
        obs = req.observation
        focused = next((e for e in obs.elements if e.focused), None)
        for decider in self.chain():
            name = getattr(decider, "name", "?")
            if name in skip:
                continue
            try:
                d = decider.decide(req)
            except Exception as exc:
                self.store.log_decision(name, error=True)
                self.emit({"type": "log", "level": "warning", "text": f"{name} decider failed: {exc}"})
                continue
            if d is None:
                continue
            d.decider = d.decider or name
            tokens = int((d.usage or {}).get("input_tokens") or (d.usage or {}).get("prompt_tokens") or 0)
            if d.op in STOP_OPS:
                self.store.log_decision(name, ms=d.latency_ms, input_tokens=tokens)
                self._escalate(decider, d, "done" if d.op == "DONE" else "decider escalated")
                return None
            threshold = float(cfg.thresholds.get(name, cfg.threshold))
            if d.confidence < threshold:
                self.store.log_decision(name, ms=d.latency_ms, input_tokens=tokens)
                self._escalate(decider, d, f"confidence {d.confidence:.2f} < {threshold:.2f}")
                continue
            el = obs.element(d.target) if d.target is not None else None
            reason = None
            if d.op in TARGET_OPS and (el is None or d.op not in el.ops):
                reason = "target not on screen"
            elif is_risky(el):
                reason = f"consequential control: {el.label!r}"
            elif d.op == "PRESS_ENTER" and not enter_is_safe(focused):
                reason = "Enter outside a search field"
            elif d.op == "PRESS_KEYS" and risky_keys(d.payload.get("keys", "")):
                reason = f"consequential shortcut {d.payload.get('keys')}"
            elif d.op == "TYPE_TEXT" and d.payload.get("press_enter") and not enter_is_safe(el):
                reason = "Enter outside a search field"
            text = d.text
            if reason is None and d.op == "TYPE_TEXT" and text is None:
                helper = self.text_helper()
                try:
                    text = helper(req.goal, el, obs.text, req.history) if helper else None
                except Exception as exc:
                    self.emit({"type": "log", "level": "warning", "text": f"text helper failed: {exc}"})
                    text = None
                if text is None:
                    reason = "no text for the field"
            if reason is not None:
                self.store.log_decision(name, ms=d.latency_ms, input_tokens=tokens)
                self._escalate(decider, d, reason)
                return None
            self.store.log_decision(name, executed=True, ms=d.latency_ms, input_tokens=tokens)
            self.fast_in_row += 1
            return FastPlan(decision=d, element=el, text=text)
        return None

    def executed(self, plan: FastPlan, ok: bool) -> None:
        for decider in self.chain():
            if getattr(decider, "name", None) == plan.decision.decider and hasattr(decider, "on_result"):
                decider.on_result(plan.decision, ok)
