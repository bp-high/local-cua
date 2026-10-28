import copy
import threading

import pytest

from localcua.agent.model_client import ModelReply
from localcua.agent.parsing import ToolCall
from localcua.computer.fake import FakeComputer
from localcua.config import Paths, Settings
from localcua.memory.skills import SkillLibrary
from localcua.memory.store import MemoryStore


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALCUA_HOME", str(tmp_path / "home"))
    return Paths(tmp_path / "home").ensure()


@pytest.fixture
def store(tmp_path):
    return MemoryStore(tmp_path / "memory.db")


@pytest.fixture
def skills(tmp_path):
    return SkillLibrary(tmp_path / "skills")


class ScriptedClient:
    """Stands in for ModelClient: returns queued replies, records requests."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.requests = []
        self.base_url = "http://fake/v1"
        self.model = "holo4-35b-a3b"

    def chat(self, messages, tools=None, **kwargs):
        self.requests.append({"messages": copy.deepcopy(messages), "tools": tools, **kwargs})
        if kwargs.get("on_reasoning"):
            kwargs["on_reasoning"]("thinking about it")
        if not self.replies:
            return ModelReply(tool_calls=[ToolCall("answer", {"content": "out of script"})])
        item = self.replies.pop(0)
        if callable(item):
            return item(messages)
        return item


def call(tool, /, **args):
    return ModelReply(tool_calls=[ToolCall(tool, args)])


class RecordingChannel:
    def __init__(self, approve=True, reply="yes"):
        self.events = []
        self.approvals = []
        self.questions = []
        self._approve = approve
        self._reply = reply

    def emit(self, event):
        self.events.append(event)

    def approve(self, title, detail, stop: threading.Event):
        self.approvals.append((title, detail))
        return self._approve

    def ask(self, question, stop):
        self.questions.append(question)
        return self._reply

    def on_run_state(self, running):
        pass

    def types(self):
        return [e["type"] for e in self.events]


@pytest.fixture
def make_session(store, skills, tmp_path):
    from localcua.agent.loop import AgentSession

    def factory(replies, settings=None, computer=None, channel=None, instructions=""):
        settings = settings or Settings()
        settings.agent.settle_seconds = 0
        settings.agent.stream = False
        client = ScriptedClient(replies)
        computer = computer or FakeComputer()
        channel = channel or RecordingChannel()
        session = AgentSession(settings=lambda: settings, computer=computer, client=client,
                               store=store, skills=skills, instructions=lambda: instructions,
                               channel=channel, chat_id="test")
        return session, client, computer, channel

    return factory
