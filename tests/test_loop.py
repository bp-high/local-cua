from localcua.agent.loop import PLACEHOLDER, compact, estimate_tokens, is_observation, trim_images
from localcua.agent.model_client import ModelError, ModelReply
from localcua.agent.parsing import ToolCall
from localcua.agent.terminal import presses_enter, terminal_in_focus
from localcua.config import Settings
from localcua.computer.base import AppContext, StopRequested
from localcua.decide.base import Element
from localcua.permissions import Policy

from conftest import RecordingChannel, call

TERMINAL = AppContext(app="Terminal", bundle_id="com.apple.Terminal")
VSCODE = AppContext(app="Code", bundle_id="com.microsoft.VSCode")


def tool_results(client):
    return [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]


def obs(i):
    return {"role": "user", "content": [
        {"type": "text", "text": "<observation>\n"},
        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{i}"}},
        {"type": "text", "text": "\n</observation>"}]}


def images(messages):
    return [c["image_url"]["url"][-1] for m in messages if isinstance(m.get("content"), list)
            for c in m["content"] if c.get("type") == "image_url"]


def test_trim_keeps_last_n_and_placeholder():
    msgs = [{"role": "system", "content": "s"}] + [obs(i) for i in range(5)]
    assert trim_images(msgs, keep=3) == 2
    assert images(msgs) == ["2", "3", "4"]
    assert msgs[1]["content"][1] == {"type": "text", "text": PLACEHOLDER}
    assert is_observation(msgs[1])  # the <observation> wrapper stays


def test_cache_friendly_trim_evicts_in_pairs():
    msgs = [{"role": "system", "content": "s"}]
    counts = []
    for i in range(8):
        msgs.append(obs(i))
        trim_images(msgs, keep=3, slack=1)
        counts.append(len(images(msgs)))
    assert counts == [1, 2, 3, 2, 3, 2, 3, 2]
    assert max(counts) <= 3


def test_compact_condenses_old_steps():
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "Do the thing"}]
    for i in range(10):
        msgs.append(obs(i))
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "click", "arguments": '{"element": "btn"}'}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": f"Clicked {i}."})
    before = estimate_tokens(msgs)
    assert compact(msgs, keep_groups=3)
    assert msgs[1]["content"].startswith("<context_summary>")
    assert "User: Do the thing" in msgs[1]["content"]
    assert "-> Clicked 0." in msgs[1]["content"]
    assert is_observation(msgs[2])
    assert sum(is_observation(m) for m in msgs) == 3
    assert estimate_tokens(msgs) < before
    # a second compaction folds the earlier summary in
    for i in range(10, 14):
        msgs.append(obs(i))
    assert compact(msgs, keep_groups=2)
    assert "User: Do the thing" in msgs[1]["content"]
    assert msgs[1]["content"].count("<context_summary>") == 1


def test_click_maps_to_screen_points_and_answer_ends(make_session, store):
    session, client, computer, channel = make_session([
        call("click", element="Apple menu", x=500, y=250),
        call("answer", content="Clicked it."),
    ])
    result = session.send("click the middle")
    assert result.status == "answered" and result.answer == "Clicked it."
    # FakeComputer is 1512x982 points
    assert computer.actions[0] == ("click", 756.0, 245.5, "left", 1)
    req = client.requests[0]
    assert req["tool_choice"] == "required"
    assert req["thinking"] is True and req["temperature"] == 0.8
    msgs = req["messages"]
    assert msgs[0]["role"] == "system" and msgs[1] == {"role": "user", "content": "click the middle"}
    assert is_observation(msgs[2])
    names = [t["function"]["name"] for t in req["tools"]]
    assert "click" in names and "answer" in names and "run_shell" in names
    # history sent on step 2 has the tool result but no reasoning
    step2 = client.requests[1]["messages"]
    assert step2[3]["role"] == "assistant" and "reasoning_content" not in step2[3]
    assert step2[4]["role"] == "tool" and step2[4]["content"].startswith("Clicked.")
    ep = store.get_episode(result.episode_id)
    assert ep["status"] == "answered" and ep["steps_detail"][0]["tool"] == "click"
    assert "thinking" in channel.types() and channel.types()[-1] == "run_finished"


def test_denied_capability_is_not_offered(make_session):
    s = Settings()
    s.permissions.shell = Policy.DENY
    s.permissions.applescript = Policy.DENY
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("hi")
    names = [t["function"]["name"] for t in client.requests[0]["tools"]]
    assert "run_shell" not in names and "run_applescript" not in names


def test_ask_policy_requests_approval_and_respects_denial(make_session):
    channel = RecordingChannel(approve=False)
    session, client, computer, _ = make_session([
        call("run_shell", command="rm -rf ~/Downloads/old"),
        call("answer", content="Could not."),
    ], channel=channel)
    session.send("clean downloads")
    assert channel.approvals and "rm -rf" in channel.approvals[0][1]
    tool_msg = client.requests[1]["messages"][-2]
    assert tool_msg["role"] == "tool" and "declined" in tool_msg["content"]


def test_supervised_mode_asks_before_screen_actions(make_session):
    s = Settings()
    s.permissions.confirm_every_action = True
    channel = RecordingChannel(approve=True)
    session, client, computer, _ = make_session([
        call("type", text="hello", press_enter=True),
        call("wait", seconds=0.5),
        call("answer", content="done"),
    ], settings=s, channel=channel)
    session.send("type hello")
    assert len(channel.approvals) == 1  # wait is never gated
    assert computer.actions[:2] == [("type", "hello"), ("press", "return")]


def test_typing_in_a_terminal_is_free_but_enter_needs_approval(make_session):
    channel = RecordingChannel(approve=False)
    session, client, computer, _ = make_session([
        call("type", text="python hello.py", press_enter=True),
        call("press_keys", keys="enter"),
        call("answer", content="Left it on the command line."),
    ], channel=channel)
    computer.ctx = TERMINAL
    session.send("run hello.py")
    assert computer.actions == [("type", "python hello.py")]  # typed, never submitted
    assert [title for title, _ in channel.approvals] == ["pressing Enter in Terminal (runs the command)"] * 2
    assert channel.approvals[0][1] == "python hello.py"
    assert channel.approvals[1][1].startswith("python hello.py\n\n(the last text typed")
    first, second = tool_results(client)
    assert first.startswith("Typed the text but did not press Enter. The user declined")
    assert second.startswith("Did not press enter. The user declined")


def test_approved_or_allowed_terminal_enter_runs(make_session):
    channel = RecordingChannel(approve=True)
    session, _, computer, _ = make_session([call("type", text="ls", press_enter=True),
                                            call("answer", content="ok")], channel=channel)
    computer.ctx = TERMINAL
    session.send("list")
    assert computer.actions == [("type", "ls"), ("press", "return")] and len(channel.approvals) == 1

    s = Settings()
    s.permissions.terminal = Policy.ALLOW
    channel = RecordingChannel(approve=False)
    session, _, computer, _ = make_session([call("type", text="ls", press_enter=True),
                                            call("answer", content="ok")], settings=s, channel=channel)
    computer.ctx = TERMINAL
    session.send("list")
    assert computer.actions == [("type", "ls"), ("press", "return")] and channel.approvals == []


def test_denied_terminal_types_but_never_submits(make_session):
    s = Settings()
    s.permissions.terminal = Policy.DENY
    channel = RecordingChannel(approve=True)
    session, client, computer, _ = make_session([
        call("type", text="rm -rf build", press_enter=True),
        call("type", text="echo one\necho two"),  # a line break would run the first line
        call("press_keys", keys="ctrl+m"),
        call("answer", content="Left it for you."),
    ], settings=s, channel=channel)
    computer.ctx = TERMINAL
    session.send("clean up")
    assert computer.actions == [("type", "rm -rf build")]
    assert channel.approvals == []  # deny never prompts
    names = [t["function"]["name"] for t in client.requests[0]["tools"]]
    assert "type" in names and "press_keys" in names  # typing stays available
    typed, multiline, ctrl_m = tool_results(client)
    assert typed.startswith("Typed the text but did not press Enter. Not allowed")
    assert multiline.startswith("Did not type the text: its line breaks would run it.")
    assert ctrl_m.startswith("Did not press ctrl+m. Not allowed")


def test_vscode_terminal_panel_is_gated_but_its_editor_is_not(make_session):
    channel = RecordingChannel(approve=False)
    session, _, computer, _ = make_session([call("type", text="print('hi')", press_enter=True),
                                            call("answer", content="ok")], channel=channel)
    computer.ctx = VSCODE
    computer.ax_elements = [Element("1", "AXTextArea", "Editor content", ops=("TYPE_TEXT",), focused=True)]
    session.send("write code")
    assert computer.actions == [("type", "print('hi')"), ("press", "return")] and channel.approvals == []

    session, _, computer, _ = make_session([call("type", text="python hello.py", press_enter=True),
                                            call("answer", content="ok")], channel=channel)
    computer.ctx = VSCODE
    computer.ax_elements = [Element("1", "AXTextField", "Terminal 1, Python Run the command: Toggle "
                                    "Screen Reader Accessibility Mode", ops=("TYPE_TEXT",), focused=True)]
    session.send("run it")
    assert computer.actions == [("type", "python hello.py")]
    assert channel.approvals == [("pressing Enter in the terminal in Code (runs the command)",
                                  "python hello.py")]


def test_terminal_detection_and_enter_keys():
    term = {"role": "AXTextField", "label": "Terminal 1, zsh"}
    assert terminal_in_focus(AppContext(app="iTerm2", bundle_id="com.googlecode.iterm2"), None) == "iTerm2"
    assert terminal_in_focus(AppContext(app="Ghostty"), None) == "Ghostty"
    assert terminal_in_focus(VSCODE, term) == "the terminal in Code"
    assert terminal_in_focus(VSCODE, {"role": "AXTextArea", "label": "Editor content"}) is None
    assert terminal_in_focus(VSCODE, None) == "Code (its terminal may have focus)"  # fail closed
    pycharm = AppContext(app="PyCharm", bundle_id="com.jetbrains.pycharm")
    assert terminal_in_focus(pycharm, {"role": "AXTextArea", "label": "Python Console"})
    assert terminal_in_focus(AppContext(app="Notes", bundle_id="com.apple.Notes"), None) is None
    assert terminal_in_focus(AppContext(app="Safari"), {"role": "AXTextField", "label": "Search console"}) is None
    assert terminal_in_focus(AppContext(app="Safari"), {"role": "AXTextArea", "label": "Terminal input"})
    for keys in ("enter", "return", "Enter", "cmd+enter", "keypad_enter", "ctrl+m", "ctrl+j", "enter enter"):
        assert presses_enter(keys), keys
    for keys in ("escape", "tab", "m", "cmd+m", "ctrl+c", "not a key"):
        assert not presses_enter(keys), keys


def test_blocked_app_hides_screen_and_refuses_actions(make_session):
    session, client, computer, channel = make_session([
        call("click", element="password", x=10, y=10),
        call("answer", content="blocked"),
    ])
    computer.ctx.app = "1Password"
    session.send("copy my password")
    first = client.requests[0]["messages"][-1]
    assert first["content"][0]["text"].startswith("<observation>\n[Screen hidden: 1Password")
    assert computer.actions == []
    assert "Refused" in client.requests[1]["messages"][-2]["content"]


def test_ask_user_and_remember(make_session, store):
    channel = RecordingChannel(reply="the blue one")
    session, client, computer, _ = make_session([
        call("ask_user", question="Which folder?"),
        call("remember", scope="Notes", fact="The user keeps recipes in the blue folder"),
        call("answer", content="ok"),
    ], channel=channel)
    session.send("file this recipe")
    assert channel.questions == ["Which folder?"]
    assert "The user replied: the blue one" in client.requests[1]["messages"][-2]["content"]
    facts = store.list_knowledge("fact")
    assert facts and facts[0]["scope"] == "Notes" and facts[0]["source"] == "agent"


def test_memory_is_recalled_in_prompt_and_on_arrival(make_session, store):
    store.add_knowledge("playbook", "Notes", "Create a note in Notes", "1. cmd+n\n2. type the title")
    store.add_knowledge("fact", "github.com", "PRs", "The user's PRs are at github.com/pulls")
    session, client, computer, channel = make_session([
        call("open_url", url="github.com/pulls"),
        call("answer", content="here"),
    ])
    session.send("Create a note in Notes")
    system = client.requests[0]["messages"][0]["content"]
    assert "Playbook: Create a note in Notes" in system
    assert "github.com/pulls" not in system
    tool_result = client.requests[1]["messages"][-2]["content"]
    assert "Memory for github.com" in tool_result and "github.com/pulls" in tool_result
    assert "recalled" in channel.types()
    ep = store.get_episode(1)
    assert len(ep["knowledge_used"]) == 2


def test_instructions_and_skills_in_system_prompt(make_session, skills):
    from localcua.memory.skills import Skill

    skills.save(Skill(name="email-style", description="Use when writing emails.", body="Sign off with 'Best, Sam'.",
                      always=True))
    skills.save(Skill(name="jira", description="Use when filing a Jira ticket.", body="Use the OPS project."))
    session, client, *_ = make_session([call("answer", content="ok")],
                                       instructions="Prefer Google Chrome.")
    session.send("hello")
    system = client.requests[0]["messages"][0]["content"]
    assert "Prefer Google Chrome." in system
    assert "Sign off with 'Best, Sam'." in system
    assert "- jira: Use when filing a Jira ticket." in system
    assert "load_skill" in [t["function"]["name"] for t in client.requests[0]["tools"]]


def test_follow_up_message_continues_the_chat(make_session):
    session, client, *_ = make_session([call("answer", content="first"), call("answer", content="second")])
    session.send("one")
    session.send("two")
    msgs = client.requests[1]["messages"]
    assert sum(1 for m in msgs if m["role"] == "system") == 1
    roles = [m["role"] for m in msgs]
    assert roles[:5] == ["system", "user", "user", "assistant", "tool"]
    assert msgs[5] == {"role": "user", "content": "two"}


def test_step_without_tool_call_is_not_a_stop(make_session):
    session, client, *_ = make_session([
        ModelReply(content="Let me look."),
        call("answer", content="done"),
    ])
    result = session.send("go")
    assert result.status == "answered" and result.steps == 2


def test_falls_back_to_auto_tool_choice(make_session):
    def reject(messages):
        raise ModelError("tool_choice 'required' is not supported", 400)

    session, client, *_ = make_session([reject, call("answer", content="ok")])
    result = session.send("go")
    assert result.status == "answered"
    assert client.requests[1]["tool_choice"] == "auto"


def test_stop_and_step_limit(make_session):
    s = Settings()
    s.agent.max_steps = 3
    session, client, computer, _ = make_session([call("hover", element="x", x=1, y=1)] * 5, settings=s)
    result = session.send("loop forever")
    assert result.status == "step_limit" and result.steps == 3

    def stop_now(messages):
        raise StopRequested("Stopped by user.")

    session, *_ = make_session([stop_now])
    result = session.send("go")
    assert result.status == "stopped"


def test_dangling_tool_calls_are_closed_after_stop(make_session):
    session, client, computer, channel = make_session([
        ModelReply(tool_calls=[ToolCall("hover", {"element": "a", "x": 1, "y": 1}),
                               ToolCall("hover", {"element": "b", "x": 2, "y": 2})]),
        call("answer", content="ok"),
    ])

    calls = {"n": 0}
    original = computer.move

    def move_then_stop(x, y):
        calls["n"] += 1
        original(x, y)
        session.stop()

    computer.move = move_then_stop
    result = session.send("hover twice")
    assert result.status == "stopped"
    tool_msgs = [m for m in session.messages if m["role"] == "tool"]
    assert len(tool_msgs) == 2  # the second call got an "interrupted" result
    assert tool_msgs[1]["content"] == "Not executed: the run was interrupted."
    assert calls["n"] == 1


def test_unknown_tool_and_bad_args_are_reported_to_model(make_session):
    session, client, *_ = make_session([
        call("teleport", where="mars"),
        call("click", element="x"),
        call("answer", content="ok"),
    ])
    session.send("go")
    assert "Unknown or unavailable tool 'teleport'" in client.requests[1]["messages"][-2]["content"]
    assert "Invalid arguments for click" in client.requests[2]["messages"][-2]["content"]


def test_file_tools_are_confined_to_allowed_folders(make_session, tmp_path):
    s = Settings()
    s.permissions.allowed_paths = [str(tmp_path / "ok")]
    s.permissions.file_write = Policy.ALLOW
    (tmp_path / "ok").mkdir()
    session, client, *_ = make_session([
        call("write_file", path=str(tmp_path / "ok" / "a.txt"), content="hi"),
        call("read_file", path=str(tmp_path / "ok" / ".." / "secret.txt")),
        call("answer", content="ok"),
    ], settings=s)
    session.send("write")
    assert (tmp_path / "ok" / "a.txt").read_text() == "hi"
    assert "outside the folders" in client.requests[2]["messages"][-2]["content"]


def test_sampling_follows_the_model(make_session):
    s = Settings()
    s.model_id = "qwen3.8-27b"
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("hi")
    req = client.requests[0]
    assert req["temperature"] == 1.0 and req["sampling"]["top_k"] == 20
    assert req["template_kwargs"] == {"reasoning_effort": "medium"}
    assert req["messages"][0]["content"].startswith("You are a computer-use agent running locally")

    s = Settings()
    s.model_id = "holo4-35b-a3b"
    s.agent.temperature = 0.3  # your override wins
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("hi")
    assert client.requests[0]["temperature"] == 0.3
    assert client.requests[0]["template_kwargs"] == {}  # the 35B template has no reasoning effort
    assert client.requests[0]["messages"][0]["content"].startswith("You are Holo, a computer-use agent")


def test_inkling_gets_its_coordinate_note_and_a_real_thinking_off(make_session):
    s = Settings()
    s.model_id = "inkling-2-mini"
    s.agent.thinking = False  # its template ignores enable_thinking; effort "none" turns it off
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("hi")
    req = client.requests[0]
    assert req["template_kwargs"] == {"reasoning_effort": "none"}
    assert "Never give pixel coordinates" in req["messages"][0]["content"]
    assert req["sampling"] == {"temperature": 1.0, "top_p": 1.0, "top_k": 0, "min_p": 0.0}

    s.model_id = "holo4-35b-a3b"
    session, client, *_ = make_session([call("answer", content="ok")], settings=s)
    session.send("hi")
    assert client.requests[0]["template_kwargs"] == {}
    assert "Never give pixel coordinates" not in client.requests[0]["messages"][0]["content"]
