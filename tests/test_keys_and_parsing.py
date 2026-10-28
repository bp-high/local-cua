import pytest

from localcua.agent.parsing import parse_arguments, parse_tool_calls_from_text, split_reasoning
from localcua.computer.base import AppContext, Screenshot
from localcua.computer.keys import KEYCODES, parse_combo


@pytest.mark.parametrize("combo,mods,keys", [
    ("cmd+c", ["command"], ["c"]),
    ("Cmd+Shift+T", ["command", "shift"], ["t"]),
    ("ctrl+alt+delete", ["control", "option"], ["backspace"]),
    ("enter", [], ["return"]),
    ("Escape", [], ["escape"]),
    ("cmd space", ["command"], ["space"]),
    ("command-shift-4", ["command", "shift"], ["4"]),
    ("cmd++", ["command", "shift"], ["="]),
    ("-", [], ["-"]),
    ("shift", [], ["shift"]),
    ("down", [], ["down"]),
    ("cmd+?", ["command", "shift"], ["/"]),
    ("page_down", [], ["pagedown"]),
])
def test_parse_combo(combo, mods, keys):
    assert parse_combo(combo) == (mods, keys)
    for k in keys:
        assert k in KEYCODES


def test_parse_combo_rejects_unknown():
    with pytest.raises(ValueError):
        parse_combo("cmd+hyperdrive")


def test_screenshot_maps_normalized_coords_to_points():
    # 1512x982-point display, image downscaled to 1280 wide
    shot = Screenshot(b"", 1280, 831, 0, 0, 1512, 982)
    assert shot.to_screen(0, 0) == (0, 0)
    assert shot.to_screen(1000, 1000) == (1512, 982)
    x, y = shot.to_screen(500, 250)
    assert (x, y) == (756.0, 245.5)
    assert shot.to_screen(-5, 2000) == (0, 982)  # clamped


def test_app_context_scopes():
    ctx = AppContext(app="Google Chrome", url="https://www.github.com/python")
    assert ctx.domain == "github.com"
    assert ctx.scopes == ["Google Chrome", "github.com"]
    assert AppContext(app="Notes").scopes == ["Notes"]


def test_parse_qwen3_coder_xml_tool_call():
    text = (
        "I will click the search box.\n<tool_call>\n<function=click>\n<parameter=element>\nSearch field\n"
        "</parameter>\n<parameter=x>\n412\n</parameter>\n<parameter=y>\n88\n</parameter>\n</function>\n</tool_call>"
    )
    calls, rest = parse_tool_calls_from_text(text)
    assert len(calls) == 1
    assert calls[0].name == "click"
    assert calls[0].arguments == {"element": "Search field", "x": 412, "y": 88}
    assert rest == "I will click the search box."


def test_parse_multiline_parameter_and_json_call():
    text = ("<tool_call>\n<function=type>\n<parameter=text>\nline one\nline two\n</parameter>\n</function>\n</tool_call>"
            '<tool_call>{"name": "answer", "arguments": {"content": "done"}}</tool_call>')
    calls, _ = parse_tool_calls_from_text(text)
    assert [c.name for c in calls] == ["type", "answer"]
    assert calls[0].arguments["text"] == "line one\nline two"
    assert calls[1].arguments == {"content": "done"}


def test_parse_arguments_variants():
    assert parse_arguments('{"x": 1}') == {"x": 1}
    assert parse_arguments({"x": 1}) == {"x": 1}
    assert parse_arguments("") == {}
    assert parse_arguments("```json\n{\"a\": true}\n```") == {"a": True}
    assert parse_arguments("not json") == {"_raw": "not json"}


def test_split_reasoning():
    assert split_reasoning("<think>\nplan\n</think>\n\nanswer") == ("plan", "answer")
    assert split_reasoning("plain") == ("", "plain")
