"""Recover tool calls and reasoning when a server returns them as plain text.

Holo4 writes tool calls in the Qwen3-Coder XML format::

    <tool_call>
    <function=click>
    <parameter=x>
    412
    </parameter>
    </function>
    </tool_call>

llama.cpp and vLLM normally parse these into ``tool_calls``. If a server does
not, the agent loop falls back to parsing the text here.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass, field

TOOL_CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|\Z)", re.S)
FUNCTION_RE = re.compile(r"<function=([^>\s]+)>\s*(.*?)\s*(?:</function>|\Z)", re.S)
PARAM_RE = re.compile(r"<parameter=([^>\s]+)>\n?(.*?)\n?</parameter>", re.S)


@dataclass
class ToolCall:
    name: str
    arguments: dict = field(default_factory=dict)
    id: str = field(default_factory=lambda: f"call_{uuid.uuid4().hex[:12]}")

    def to_message(self) -> dict:
        return {
            "id": self.id,
            "type": "function",
            "function": {"name": self.name,
                         "arguments": json.dumps(self.arguments, ensure_ascii=False)},
        }


def coerce_value(raw: str):
    value = raw.strip()
    try:
        return json.loads(value)
    except (json.JSONDecodeError, ValueError):
        return value


def parse_arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw or not str(raw).strip():
        return {}
    text = str(raw).strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?|\n?```$", "", text).strip()
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {"value": value}
    except json.JSONDecodeError:
        pass
    params = PARAM_RE.findall(text)
    if params:
        return {k: coerce_value(v) for k, v in params}
    return {"_raw": text}


def _parse_function_block(name: str, inner: str) -> ToolCall:
    return ToolCall(name=name.strip(), arguments={k: coerce_value(v) for k, v in PARAM_RE.findall(inner)})


def parse_tool_calls_from_text(text: str) -> tuple[list[ToolCall], str]:
    """Return (tool calls, text with the calls removed)."""
    if not text:
        return [], ""
    calls: list[ToolCall] = []
    blocks = list(TOOL_CALL_RE.finditer(text))
    if blocks:
        for block in blocks:
            inner = block.group(1)
            fn = FUNCTION_RE.search(inner)
            if fn:
                calls.append(_parse_function_block(fn.group(1), fn.group(2)))
                continue
            try:
                obj = json.loads(inner)
                if isinstance(obj, dict) and obj.get("name"):
                    calls.append(ToolCall(name=obj["name"],
                                          arguments=parse_arguments(obj.get("arguments", {}))))
            except json.JSONDecodeError:
                continue
        remaining = TOOL_CALL_RE.sub("", text).strip()
        return calls, remaining
    fns = list(FUNCTION_RE.finditer(text))
    for fn in fns:
        calls.append(_parse_function_block(fn.group(1), fn.group(2)))
    remaining = FUNCTION_RE.sub("", text).strip() if fns else text
    return calls, remaining


def split_reasoning(content: str) -> tuple[str, str]:
    """Split '<think>...</think>answer' into (reasoning, answer)."""
    if "</think>" not in content:
        return "", content
    head, tail = content.split("</think>", 1)
    return head.replace("<think>", "").strip(), tail.strip()
