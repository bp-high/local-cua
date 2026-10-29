import json

import httpx
import pytest

from localcua.agent.model_client import ModelClient, ModelError
from localcua.computer.base import StopRequested


def sse(*chunks) -> bytes:
    out = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    return out.encode()


def delta(**d):
    return {"choices": [{"index": 0, "delta": d, "finish_reason": None}]}


def make_client(handler):
    return ModelClient("http://local/v1", "holo4-35b-a3b", transport=httpx.MockTransport(handler))


def test_streaming_reasoning_and_tool_call_fragments():
    seen = {}

    def handler(request: httpx.Request):
        seen["body"] = json.loads(request.content)
        body = sse(
            delta(reasoning_content="The search box "),
            delta(reasoning_content="is at the top."),
            delta(tool_calls=[{"index": 0, "id": "call_1", "type": "function",
                               "function": {"name": "click", "arguments": ""}}]),
            delta(tool_calls=[{"index": 0, "function": {"arguments": '{"element": "Search", '}}]),
            delta(tool_calls=[{"index": 0, "function": {"arguments": '"x": 412, "y": 88}'}}]),
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls"}],
             "usage": {"prompt_tokens": 1500, "completion_tokens": 40}},
        )
        return httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})

    thoughts = []
    reply = make_client(handler).chat([{"role": "user", "content": "hi"}],
                                      tools=[{"type": "function", "function": {"name": "click"}}],
                                      tool_choice="required", on_reasoning=thoughts.append,
                                      template_kwargs={"reasoning_effort": "medium"})
    assert reply.reasoning == "The search box is at the top."
    assert "".join(thoughts) == reply.reasoning
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    assert (call.id, call.name, call.arguments) == ("call_1", "click", {"element": "Search", "x": 412, "y": 88})
    assert reply.finish_reason == "tool_calls"
    assert reply.usage["prompt_tokens"] == 1500
    body = seen["body"]
    assert body["stream"] is True and body["tool_choice"] == "required"
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "medium"}


def test_non_streaming_vllm_style_reasoning_field():
    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {
            "content": "", "reasoning": "plan",
            "tool_calls": [{"id": "c9", "type": "function",
                            "function": {"name": "answer", "arguments": '{"content": "42"}'}}]},
            "finish_reason": "tool_calls"}]})

    reply = make_client(handler).chat([{"role": "user", "content": "q"}], stream=False)
    assert reply.reasoning == "plan"
    assert reply.tool_calls[0].name == "answer"
    assert reply.tool_calls[0].arguments == {"content": "42"}


def test_falls_back_to_parsing_tool_calls_from_content():
    content = ("<think>look</think>Opening it.\n<tool_call>\n<function=open_app>\n<parameter=name>\nNotes\n"
               "</parameter>\n</function>\n</tool_call>")

    def handler(request):
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    reply = make_client(handler).chat([{"role": "user", "content": "q"}], stream=False)
    assert reply.reasoning == "look"
    assert reply.content == "Opening it."
    assert reply.tool_calls[0].name == "open_app"
    assert reply.tool_calls[0].arguments == {"name": "Notes"}


def test_http_error_carries_status():
    def handler(request):
        return httpx.Response(400, json={"error": {"message": "tool_choice 'required' not supported"}})

    with pytest.raises(ModelError) as info:
        make_client(handler).chat([{"role": "user", "content": "q"}])
    assert info.value.status == 400
    assert "tool_choice" in str(info.value)


def test_stream_can_be_stopped():
    def handler(request):
        return httpx.Response(200, content=sse(delta(content="a"), delta(content="b")))

    with pytest.raises(StopRequested):
        make_client(handler).chat([{"role": "user", "content": "q"}], should_stop=lambda: True)


def test_unreachable_server_is_model_error():
    def handler(request):
        raise httpx.ConnectError("refused")

    with pytest.raises(ModelError):
        make_client(handler).chat([{"role": "user", "content": "q"}])


def test_mlx_flavor_sends_thinking_flags_at_top_level_and_sampling():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    client = ModelClient("http://local/v1", "/models/qwen-4bit", transport=httpx.MockTransport(handler),
                         flavor="mlx")
    client.chat([{"role": "user", "content": "q"}], stream=False, thinking=True,
                template_kwargs={"reasoning_effort": "medium"},
                sampling={"temperature": 1.0, "top_p": 0.95, "top_k": 20})
    body = seen["body"]
    assert body["enable_thinking"] is True and body["reasoning_effort"] == "medium"
    assert body["chat_template_kwargs"] == {"enable_thinking": True, "reasoning_effort": "medium"}
    assert body["top_p"] == 0.95 and body["top_k"] == 20 and body["model"] == "/models/qwen-4bit"

    make_client(handler).chat([{"role": "user", "content": "q"}], stream=False)
    assert "enable_thinking" not in seen["body"]  # llama.cpp reads chat_template_kwargs
