"""How fast does the loaded build run this agent? Measure it on your own Mac.

Runs a few steps shaped exactly like real agent steps: the real system prompt and
tools, a fresh 1280-pixel-wide screenshot each step (rendered here, different
every time so nothing is served from cache), thinking on, and the conversation
growing step by step. Step 1 is "cold" (everything is processed); later steps
show what you get once the prompt cache is warm.

Compare a GGUF and an MLX build of the same model by benchmarking each; results
are kept in ``~/.localcua/bench.json``.
"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Callable, Optional

from PIL import Image, ImageDraw

from localcua.agent.loop import observation_message, trim_images
from localcua.agent.model_client import ModelClient, ModelError
from localcua.agent.prompts import build_system_prompt
from localcua.agent.tools import available_tools
from localcua.computer.base import Screenshot
from localcua.models.catalog import MODELS
from localcua.permissions import Permissions

TASK = "Open the Notes app and create a note titled Groceries with eggs and milk."
SCREEN = (1512.0, 982.0)  # a 14-inch MacBook Pro display in points
WIDTH, HEIGHT = 1280, 831
HISTORY_LIMIT = 50


def screenshot(variant: int) -> Screenshot:
    """A busy, desktop-like screenshot, different for every ``variant``."""
    img = Image.new("RGB", (WIDTH, HEIGHT), (246, 246, 244))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, WIDTH, 22], fill=(232, 232, 230))
    for i, item in enumerate(["Finder", "File", "Edit", "View", "Go", "Window", "Help"]):
        d.text((14 + i * 62, 5), item, fill=(20, 20, 20))
    d.text((WIDTH - 150, 5), f"Tue 9:{10 + variant:02d} AM", fill=(20, 20, 20))
    x0, y0 = 90 + variant * 7, 60 + variant * 5
    d.rectangle([x0, y0, x0 + 1050, y0 + 690], fill=(255, 255, 255), outline=(200, 200, 200))
    d.rectangle([x0, y0, x0 + 230, y0 + 690], fill=(240, 240, 238))
    for i in range(14):
        d.text((x0 + 16, y0 + 48 + i * 34), f"Folder {i + variant} · {(i * 7 + variant) % 31} items", fill=(40, 40, 40))
    for i in range(16):
        y = y0 + 48 + i * 38
        d.rectangle([x0 + 250, y, x0 + 1030, y + 30], outline=(225, 225, 225))
        d.text((x0 + 262, y + 9), f"Document {i}-{variant}.pdf   {12 + i * 3} KB   Modified {i + 1} days ago",
               fill=(50, 50, 50))
    for i, label in enumerate(["New Note", "Search", "Share", "Delete"]):
        d.rounded_rectangle([x0 + 600 + i * 108, y0 + 8, x0 + 698 + i * 108, y0 + 34], radius=6,
                            fill=(228, 233, 250), outline=(170, 180, 220))
        d.text((x0 + 614 + i * 108, y0 + 14), label, fill=(30, 40, 90))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return Screenshot(buf.getvalue(), WIDTH, HEIGHT, 0.0, 0.0, *SCREEN)


def run_benchmark(
    client: ModelClient,
    model_id: Optional[str],
    steps: int = 3,
    max_tokens: int = 384,
    thinking: bool = True,
    on_step: Optional[Callable[[dict], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> dict:
    spec = MODELS.get(model_id or "")
    tools = available_tools(Permissions(), has_skills=False)
    schemas = [t.schema() for t in tools]
    system = build_system_prompt(
        agent_name=spec.agent_name if spec else "Holo, a computer-use agent", screen_size=SCREEN,
        tools=tools, instructions="", knowledge=[], inject_skills=[], index_skills=[], blocked_apps=[],
        model_note=spec.prompt_note if spec else "")
    sampling = dict(spec.sampling) if spec else {"temperature": 0.8}
    template_kwargs = {"reasoning_effort": "medium"} if spec and spec.reasoning_effort_supported and thinking else {}
    if spec and spec.no_thinking_effort and not thinking:
        template_kwargs = {"reasoning_effort": spec.no_thinking_effort}
    messages: list[dict] = [{"role": "system", "content": system}, {"role": "user", "content": TASK}]
    tool_choice = "required"
    results: list[dict] = []
    while len(results) < max(1, steps):
        i = len(results)
        if should_stop and should_stop():
            break
        messages.append(observation_message(screenshot(i)))
        trim_images(messages, keep=3)
        first: list[Optional[float]] = [None]

        def mark(_piece: str) -> None:
            if first[0] is None:
                first[0] = time.perf_counter()

        t0 = time.perf_counter()
        try:
            reply = client.chat(messages, tools=schemas, tool_choice=tool_choice,
                                temperature=sampling.get("temperature", 0.8), thinking=thinking,
                                template_kwargs=template_kwargs, sampling=sampling, max_tokens=max_tokens,
                                stream=True, on_reasoning=mark, on_content=mark,
                                extra={"stream_options": {"include_usage": True}})
        except ModelError as exc:
            if exc.status == 400 and tool_choice == "required" and "tool_choice" in str(exc).lower():
                tool_choice = "auto"
                messages.pop()
                continue
            raise
        t1 = time.perf_counter()
        ttft = (first[0] or t1) - t0
        usage, timings = reply.usage or {}, reply.timings or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        gen_time = max(t1 - (first[0] or t1), 1e-6)
        row = {
            "step": i + 1,
            "seconds": round(t1 - t0, 2),
            "first_token_s": round(ttft, 2),
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "generate_tps": round(completion_tokens / gen_time, 1) if completion_tokens else None,
            # What the server says it processed (llama.cpp excludes cached tokens here).
            "server_prompt_tps": _num(timings.get("prompt_per_second")),
            "server_generate_tps": _num(timings.get("predicted_per_second")),
            "action": reply.tool_calls[0].name if reply.tool_calls else None,
        }
        results.append(row)
        if on_step:
            on_step(row)
        if reply.tool_calls:
            messages.append({"role": "assistant", "content": reply.content,
                             "tool_calls": [c.to_message() for c in reply.tool_calls]})
            for c in reply.tool_calls:
                messages.append({"role": "tool", "tool_call_id": c.id, "content": "Done."})
        else:
            messages.append({"role": "assistant", "content": reply.content or "(no action)"})
    later = results[1:]
    gen = [r["generate_tps"] for r in results if r["generate_tps"]]
    warm = sum(r["seconds"] for r in later) / len(later) if later else None
    return {
        "steps": results,
        "cold_step_s": results[0]["seconds"] if results else None,
        "warm_step_s": round(warm, 2) if warm is not None else None,
        "first_token_s": round(sum(r["first_token_s"] for r in later) / len(later), 2) if later else
        (results[0]["first_token_s"] if results else None),
        "generate_tps": round(sum(gen) / len(gen), 1) if gen else None,
        "steps_per_minute": round(60 / warm, 1) if warm else None,
        "max_tokens": max_tokens,
        "thinking": thinking,
    }


def _num(v) -> Optional[float]:
    try:
        return round(float(v), 1) if v is not None else None
    except (TypeError, ValueError):
        return None


def load_history(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_result(path: Path, result: dict) -> list[dict]:
    history = [result] + load_history(path)
    history = history[:HISTORY_LIMIT]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(history, indent=2))
    return history
