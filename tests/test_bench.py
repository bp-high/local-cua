import copy
import io
import time

from PIL import Image

from localcua.agent.model_client import ModelError, ModelReply
from localcua.agent.parsing import ToolCall
from localcua.models.bench import load_history, run_benchmark, save_result, screenshot


class TimedClient:
    """Pretends to be a model server: records requests, reports usage and timings."""

    def __init__(self, reject_required=False):
        self.requests = []
        self.reject_required = reject_required

    def chat(self, messages, **kw):
        self.requests.append({"messages": copy.deepcopy(messages), **kw})
        if self.reject_required and kw.get("tool_choice") == "required":
            raise ModelError("tool_choice 'required' not supported", 400)
        kw["on_reasoning"]("thinking")
        time.sleep(0.01)
        return ModelReply(tool_calls=[ToolCall("click", {"element": "New Note", "x": 500, "y": 40})],
                          usage={"prompt_tokens": 2400, "completion_tokens": 50},
                          timings={"prompt_per_second": 850.5, "predicted_per_second": 31.2})


def test_screenshots_are_full_size_and_differ():
    a, b = screenshot(0), screenshot(1)
    assert (a.width, a.height) == (1280, 831)
    assert Image.open(io.BytesIO(a.png)).size == (1280, 831)
    assert a.png != b.png  # nothing can be served from an image cache


def test_benchmark_runs_real_agent_shaped_steps():
    client = TimedClient()
    seen = []
    result = run_benchmark(client, "qwen3.8-27b", steps=3, on_step=seen.append)
    assert [r["step"] for r in result["steps"]] == [1, 2, 3] and len(seen) == 3
    first = client.requests[0]
    assert first["messages"][0]["role"] == "system" and first["tool_choice"] == "required"
    assert first["thinking"] is True and first["sampling"]["top_k"] == 20  # Qwen's sampling
    assert first["template_kwargs"] == {"reasoning_effort": "medium"}
    assert first["extra"] == {"stream_options": {"include_usage": True}}
    # the conversation grows like the agent's: tool call, tool result, next screenshot
    roles = [m["role"] for m in client.requests[2]["messages"]]
    assert roles == ["system", "user", "user", "assistant", "tool", "user", "assistant", "tool", "user"]
    row = result["steps"][1]
    assert row["server_prompt_tps"] == 850.5 and row["server_generate_tps"] == 31.2
    assert row["prompt_tokens"] == 2400 and row["action"] == "click"
    assert result["warm_step_s"] is not None and result["steps_per_minute"] > 0


def test_benchmark_falls_back_when_required_tool_choice_is_rejected():
    client = TimedClient(reject_required=True)
    result = run_benchmark(client, "holo4-35b-a3b", steps=2)
    assert len(result["steps"]) == 2
    assert client.requests[-1]["tool_choice"] == "auto"
    assert client.requests[-1]["template_kwargs"] == {}  # 35B-A3B has no reasoning effort


def test_history_is_saved_newest_first(tmp_path):
    path = tmp_path / "bench.json"
    save_result(path, {"quant": "UD-Q4_K_S", "warm_step_s": 9.1})
    save_result(path, {"quant": "4bit", "warm_step_s": 6.3})
    assert [h["quant"] for h in load_history(path)] == ["4bit", "UD-Q4_K_S"]
