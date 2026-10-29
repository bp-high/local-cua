"""Minimal OpenAI-compatible chat client for llama.cpp / vLLM / LM Studio.

Streams the reply so the UI can show Holo's thinking live, and reads reasoning
from either ``reasoning_content`` (llama.cpp) or ``reasoning`` (vLLM).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Optional

import httpx

from localcua.agent.parsing import (
    ToolCall,
    parse_arguments,
    parse_tool_calls_from_text,
    split_reasoning,
)
from localcua.computer.base import StopRequested


class ModelError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


@dataclass
class ModelReply:
    content: str = ""
    reasoning: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    finish_reason: str = ""
    usage: dict = field(default_factory=dict)
    timings: dict = field(default_factory=dict)  # server-reported speed (llama.cpp, mlx-vlm)


class ModelClient:
    """``flavor`` is the server kind: "llamacpp", "mlx" or "openai". mlx-vlm reads
    thinking switches from the top level of the request rather than from
    ``chat_template_kwargs``, so for it they are sent in both places."""

    def __init__(self, base_url: str, model: str, api_key: str = "local",
                 timeout: float = 900.0, transport: Optional[httpx.BaseTransport] = None,
                 flavor: str = "llamacpp"):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.flavor = flavor
        self.http = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=10.0),
            headers={"Authorization": f"Bearer {api_key}"},
            transport=transport,
        )

    def close(self) -> None:
        self.http.close()

    def chat(
        self,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        tool_choice: Optional[str] = None,
        temperature: float = 0.8,
        thinking: bool = True,
        template_kwargs: Optional[dict] = None,
        sampling: Optional[dict] = None,
        response_format: Optional[dict] = None,
        max_tokens: Optional[int] = None,
        extra: Optional[dict] = None,
        stream: bool = True,
        on_reasoning: Optional[Callable[[str], None]] = None,
        on_content: Optional[Callable[[str], None]] = None,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> ModelReply:
        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "chat_template_kwargs": {"enable_thinking": thinking, **(template_kwargs or {})},
        }
        for key, value in (sampling or {}).items():
            if key != "temperature" and value is not None:
                body[key] = value
        if self.flavor == "mlx":
            body["enable_thinking"] = thinking
            if (template_kwargs or {}).get("reasoning_effort"):
                body["reasoning_effort"] = template_kwargs["reasoning_effort"]
        if tools:
            body["tools"] = tools
            body["tool_choice"] = tool_choice or "auto"
        if response_format:
            body["response_format"] = response_format
        if max_tokens:
            body["max_tokens"] = max_tokens
        body.update(extra or {})
        url = f"{self.base_url}/chat/completions"
        try:
            if stream:
                body["stream"] = True
                reply = self._stream(url, body, on_reasoning, on_content, should_stop)
            else:
                resp = self.http.post(url, json=body)
                self._raise_for_status(resp)
                reply = self._from_message(resp.json())
        except httpx.TransportError as exc:
            raise ModelError(f"Cannot reach the model server at {self.base_url}: {exc}") from exc
        return self._finalize(reply)

    # ---------------------------------------------------------------------
    @staticmethod
    def _raise_for_status(resp: httpx.Response) -> None:
        if resp.status_code >= 400:
            try:
                text = resp.read().decode(errors="replace")
            except Exception:
                text = ""
            raise ModelError(f"Model server returned {resp.status_code}: {text[:800]}",
                             resp.status_code)

    @staticmethod
    def _from_message(data: dict) -> ModelReply:
        if "error" in data:
            raise ModelError(str(data["error"]))
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            calls.append(ToolCall(name=fn.get("name", ""),
                                  arguments=parse_arguments(fn.get("arguments")),
                                  id=tc.get("id") or ToolCall(name="").id))
        return ModelReply(
            content=msg.get("content") or "",
            reasoning=msg.get("reasoning_content") or msg.get("reasoning") or "",
            tool_calls=calls,
            finish_reason=choice.get("finish_reason") or "",
            usage=data.get("usage") or {},
            timings=data.get("timings") if isinstance(data.get("timings"), dict) else {},
        )

    def _stream(self, url, body, on_reasoning, on_content, should_stop) -> ModelReply:
        reply = ModelReply()
        content: list[str] = []
        reasoning: list[str] = []
        calls: dict[int, dict] = {}
        with self.http.stream("POST", url, json=body) as resp:
            self._raise_for_status(resp)
            for line in resp.iter_lines():
                if should_stop and should_stop():
                    raise StopRequested("Stopped by user.")
                if not line or not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if payload == "[DONE]":
                    break
                try:
                    chunk = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if "error" in chunk:
                    raise ModelError(str(chunk["error"]))
                if chunk.get("usage"):
                    reply.usage = chunk["usage"]
                if isinstance(chunk.get("timings"), dict):
                    reply.timings.update({k: v for k, v in chunk["timings"].items() if v is not None})
                for choice in chunk.get("choices") or []:
                    delta = choice.get("delta") or {}
                    piece = delta.get("reasoning_content") or delta.get("reasoning")
                    if piece:
                        reasoning.append(piece)
                        if on_reasoning:
                            on_reasoning(piece)
                    piece = delta.get("content")
                    if piece:
                        content.append(piece)
                        if on_content:
                            on_content(piece)
                    for tc in delta.get("tool_calls") or []:
                        acc = calls.setdefault(tc.get("index", len(calls)),
                                               {"id": "", "name": "", "arguments": ""})
                        if tc.get("id"):
                            acc["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            acc["name"] += fn["name"]
                        args = fn.get("arguments")
                        if isinstance(args, dict):
                            acc["arguments"] = json.dumps(args)
                        elif args:
                            acc["arguments"] += args
                    if choice.get("finish_reason"):
                        reply.finish_reason = choice["finish_reason"]
        reply.content = "".join(content)
        reply.reasoning = "".join(reasoning)
        for idx in sorted(calls):
            acc = calls[idx]
            if not acc["name"]:
                continue
            call = ToolCall(name=acc["name"], arguments=parse_arguments(acc["arguments"]))
            if acc["id"]:
                call.id = acc["id"]
            reply.tool_calls.append(call)
        return reply

    @staticmethod
    def _finalize(reply: ModelReply) -> ModelReply:
        if not reply.reasoning and "</think>" in reply.content:
            reply.reasoning, reply.content = split_reasoning(reply.content)
        if not reply.tool_calls and ("<tool_call>" in reply.content or "<function=" in reply.content):
            calls, rest = parse_tool_calls_from_text(reply.content)
            if calls:
                reply.tool_calls, reply.content = calls, rest
        reply.content = reply.content.strip()
        return reply
