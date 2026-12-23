import json
import sys
import textwrap

import httpx
import pytest

from localcua.config import Settings
from localcua.decide.base import Decision, DecisionRequest, Element, Observation, choice_confidence, is_risky
from localcua.decide.jev import JevDecider, validate_choice
from localcua.decide.local import LocalChoiceDecider, TextHelper
from localcua.decide.replay import ReplayDecider, build_trace, find_element
from localcua.decide.router import DecisionRouter, risky_keys
from localcua.memory.learner import Learner

from conftest import RecordingChannel, ScriptedClient, call


def els():
    return [
        Element("1", "AXButton", "New Note", frame=(100, 50, 80, 30)),
        Element("2", "AXSearchField", "Search", ops=("TYPE_TEXT", "CLICK"), frame=(300, 50, 200, 30)),
        Element("3", "AXButton", "Delete", frame=(600, 50, 60, 30)),
        Element("4", "AXTextArea", "Note body", ops=("TYPE_TEXT", "CLICK"), frame=(100, 200, 800, 500)),
    ]


def request(elements=None, task="Create a note called Groceries", **kw):
    obs = Observation(app="Notes", title="Notes", elements=elements if elements is not None else els())
    return DecisionRequest(goal=task, task=task, observation=obs, **kw)


# -- base ------------------------------------------------------------------------

def test_choice_confidence_matches_typesafe_formula():
    assert choice_confidence(1.0, 3) == 1.0
    assert choice_confidence(1 / 3, 3) == 0.0
    assert choice_confidence(0.8, 3) == pytest.approx(0.7)
    assert choice_confidence(0.9, 1) == 1.0


def test_risk_rules():
    assert is_risky(Element("1", "AXButton", "Send"))
    assert is_risky(Element("1", "AXButton", "Move to Trash"))
    assert not is_risky(Element("1", "AXButton", "New Note"))
    assert not is_risky(None)
    assert risky_keys("cmd+return") and risky_keys("cmd+delete") and risky_keys("cmd+q")
    assert not risky_keys("cmd+n") and not risky_keys("return")


# -- jev -----------------------------------------------------------------------

def jev_answers(op="CLICK", op_conf=0.9, target="1", target_conf=0.8, ops=None, targets=None):
    ops = ops or ["CLICK", "TYPE_TEXT", "PRESS_ENTER", "SCROLL_DOWN", "SCROLL_UP", "WAIT", "DONE", "ESCALATE"]
    probs = {o: (0.93 if o == op else 0.07 / (len(ops) - 1)) for o in ops}
    answers = {"operation": {"type": "choice", "choice": op, "confidence": op_conf, "probabilities": probs}}
    if targets:
        tp = {t: (0.9 if t == target else 0.1 / (len(targets) - 1)) for t in targets}
        answers[op.lower() + "_target"] = {"type": "choice", "choice": target, "confidence": target_conf,
                                           "probabilities": tp}
    return {"model": "jev-1.13", "answers": answers, "usage": {"input_tokens": 900, "output_tokens": 12}}


def test_jev_request_and_decision():
    seen = {}

    def handler(request: httpx.Request):
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=jev_answers(targets=["1", "2", "3", "4"]))

    jev = JevDecider(api_key="ts_test", transport=httpx.MockTransport(handler))
    d = jev.decide(request(history=[{"action": "open_app", "name": "Notes"}], hints="1. cmd+n"))
    assert seen["url"] == "https://api.typesafe.ai/v1/systemone"
    assert seen["auth"] == "Bearer ts_test"
    body = seen["body"]
    assert body["model"] == "jev-latest"
    assert set(body["questions"]) == {"operation", "click_target", "type_text_target"}
    assert set(body["questions"]["click_target"]["criteria"]) == {"1", "2", "3", "4"}
    assert set(body["questions"]["type_text_target"]["criteria"]) == {"2", "4"}
    assert body["questions"]["operation"]["type"] == "choice"
    assert body["state"]["elements"][0] == {"index": "1", "role": "Button", "label": "New Note",
                                            "operations": ["CLICK"]}
    assert body["state"]["known_procedure"] == "1. cmd+n"
    assert (d.op, d.target, d.decider) == ("CLICK", "1", "jev")
    assert d.confidence == 0.8  # min(operation, target)
    assert d.usage["input_tokens"] == 900


def test_jev_rejects_malformed_answers():
    with pytest.raises(ValueError):
        validate_choice({"type": "choice", "choice": "X", "confidence": 0.9,
                         "probabilities": {"A": 0.5, "B": 0.5}}, ["A", "B"])
    with pytest.raises(ValueError):  # probabilities do not cover our options
        validate_choice({"type": "choice", "choice": "A", "confidence": 0.9,
                         "probabilities": {"A": 1.0}}, ["A", "B"])
    jev = JevDecider(api_key="k", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=jev_answers(target="99", targets=["1", "2", "3", "4"]))))
    with pytest.raises(ValueError):
        jev.decide(request())


def test_jev_without_key_is_silent(monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY", raising=False)
    assert JevDecider().decide(request()) is None


# -- local decider / text helper --------------------------------------------------

def local_response(content, logprobs=None):
    choice = {"message": {"content": content}}
    if logprobs is not None:
        choice["logprobs"] = {"content": [{"token": "x", "logprob": lp} for lp in logprobs]}
    return {"choices": [choice], "usage": {"prompt_tokens": 700}}


def test_local_decider_uses_schema_and_logprobs():
    seen = {}

    def handler(request):
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json=local_response('{"op": "CLICK", "target": "1"}', [-0.01] * 5))

    dec = LocalChoiceDecider(lambda: "http://127.0.0.1:18080/v1", lambda: "holo4-35b-a3b",
                             transport=httpx.MockTransport(handler))
    d = dec.decide(request())
    body = seen["body"]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert body["logprobs"] is True and body["temperature"] == 0.0
    schema = body["response_format"]["json_schema"]["schema"]
    assert "CLICK" in schema["properties"]["op"]["enum"]
    assert schema["properties"]["target"]["enum"] == ["1", "2", "3", "4", "none"]
    assert "[1] Button: New Note" in body["messages"][1]["content"]
    assert all(m.get("type") != "image_url" for m in body["messages"])  # text only
    assert (d.op, d.target) == ("CLICK", "1")
    assert d.confidence == pytest.approx(0.951, abs=0.001)


def test_local_decider_without_logprobs_is_unsure():
    dec = LocalChoiceDecider(lambda: "http://x/v1", lambda: "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=local_response('{"op": "SCROLL_DOWN", "target": "none"}'))))
    d = dec.decide(request())
    assert d.op == "SCROLL_DOWN" and d.confidence == 0.5


def test_local_decider_rejects_wrong_target_operation():
    dec = LocalChoiceDecider(lambda: "http://x/v1", lambda: "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=local_response('{"op": "TYPE_TEXT", "target": "1"}', [0.0]))))
    assert dec.decide(request()) is None  # element 1 is a button, not a field


def test_text_helper():
    helper = TextHelper(lambda: "http://x/v1", lambda: "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=local_response('{"text": "Groceries"}'))))
    assert helper("Create a note called Groceries", els()[3], "", []) == "Groceries"
    helper = TextHelper(lambda: "http://x/v1", lambda: "m", transport=httpx.MockTransport(
        lambda r: httpx.Response(200, json=local_response('{"text": null}'))))
    assert helper("Log in", els()[1], "", []) is None


# -- router -----------------------------------------------------------------------

class Fixed:
    def __init__(self, *decisions, name="fixed"):
        self.decisions = list(decisions)
        self.name = name
        self.results = []

    def decide(self, req):
        return self.decisions.pop(0) if self.decisions else None

    def on_result(self, d, executed):
        self.results.append(executed)


class RouterUnderTest(DecisionRouter):
    def __init__(self, store, deciders, settings=None, helper=None):
        self.cfg = settings or Settings()
        self.events = []
        super().__init__(lambda: self.cfg, store, lambda: "http://x/v1", lambda: "m", self.events.append)
        self._deciders = deciders
        self._helper = helper

    def chain(self):
        return self._deciders

    def text_helper(self):
        return self._helper


def test_router_confidence_threshold_and_fallthrough(store):
    unsure = Fixed(Decision("CLICK", target="1", confidence=0.4), name="first")
    sure = Fixed(Decision("CLICK", target="1", confidence=0.95), name="second")
    r = RouterUnderTest(store, [unsure, sure])
    plan = r.propose(request())
    assert plan.decision.decider == "second" and plan.element.label == "New Note"
    assert unsure.results == [False]
    stats = {s["decider"]: s for s in store.decision_stats()}
    assert stats["first"]["executed"] == 0 and stats["second"]["executed"] == 1


def test_router_escalates_risky_done_and_unsafe_enter(store):
    r = RouterUnderTest(store, [Fixed(Decision("CLICK", target="3", confidence=0.99))])
    assert r.propose(request()) is None
    assert "consequential" in r.events[-1]["reason"]
    r = RouterUnderTest(store, [Fixed(Decision("DONE", confidence=0.99)),
                           Fixed(Decision("CLICK", target="1", confidence=0.99))])
    assert r.propose(request()) is None  # DONE stops the chain: Holo4 verifies and answers
    elements = els()
    elements[3].focused = True  # Enter in a note body could be anything
    r = RouterUnderTest(store, [Fixed(Decision("PRESS_ENTER", confidence=0.99))])
    assert r.propose(request(elements)) is None
    elements = els()
    elements[1].focused = True  # ...but in a search field it submits the search
    r = RouterUnderTest(store, [Fixed(Decision("PRESS_ENTER", confidence=0.99))])
    assert r.propose(request(elements)).decision.op == "PRESS_ENTER"


def test_router_text_helper_and_check_in(store):
    s = Settings()
    s.decisions.max_fast_in_row = 2
    r = RouterUnderTest(store, [Fixed(*[Decision("TYPE_TEXT", target="4", confidence=0.95)] * 5)],
                   settings=s, helper=lambda goal, el, text, hist: "Groceries")
    assert r.propose(request()).text == "Groceries"
    assert r.propose(request()) is not None
    assert r.propose(request()) is None  # third in a row: Holo4 checks in
    assert r.propose(request()) is not None
    r = RouterUnderTest(store, [Fixed(Decision("TYPE_TEXT", target="4", confidence=0.95))],
                   helper=lambda *a: None)
    assert r.propose(request()) is None and r.events[-1]["reason"] == "no text for the field"


def test_plugin_decider_loads(store, tmp_path, monkeypatch):
    (tmp_path / "my_deciders.py").write_text(textwrap.dedent("""
        from localcua.decide.base import Decision

        class AlwaysNew:
            def __init__(self, config):
                self.name = config.get("name", "always-new")

            def decide(self, req):
                return Decision("CLICK", target="1", confidence=1.0)
    """))
    monkeypatch.syspath_prepend(str(tmp_path))
    s = Settings()
    s.decisions.chain = ["plugin:my_deciders:AlwaysNew", "plugin:nope:Missing", "bogus"]
    s.decisions.plugins = {"plugin:my_deciders:AlwaysNew": {"name": "mine"}}
    events = []
    r = DecisionRouter(lambda: s, store, lambda: "http://x/v1", lambda: "m", events.append)
    chain = r.chain()
    assert [d.name for d in chain] == ["mine"]
    assert any("Could not load decider plugin:nope:Missing" in e.get("text", "") for e in events)
    assert r.propose(request()).decision.decider == "mine"
    sys.modules.pop("my_deciders", None)


# -- replay -----------------------------------------------------------------------

STEPS = [
    {"idx": 1, "tool": "open_app", "args": {"name": "Notes"}, "result": "Opened Notes."},
    {"idx": 2, "tool": "click", "args": {"element": "New note button", "x": 93, "y": 66,
                                         "_target": {"role": "AXButton", "label": "New Note"}},
     "result": "Clicked."},
    {"idx": 3, "tool": "click", "args": {"element": "x"}, "result": "Invalid arguments for click: missing x/y"},
    {"idx": 4, "tool": "type", "args": {"text": "Groceries", "_target": {"role": "AXTextArea", "label": "Note body"}},
     "result": "Typed the text."},
    {"idx": 5, "tool": "remember", "args": {"scope": "Notes", "fact": "x"}, "result": "Saved to memory."},
]


def test_build_trace():
    trace = build_trace(STEPS)
    assert trace == [
        {"op": "OPEN_APP", "name": "Notes"},
        {"op": "CLICK", "role": "AXButton", "label": "New Note"},
        {"op": "TYPE_TEXT", "role": "AXTextArea", "label": "Note body", "text": "Groceries", "press_enter": False},
    ]
    assert build_trace(STEPS + [{"idx": 6, "tool": "run_shell", "args": {"command": "rm x"}, "result": "exit 0"}]) is None
    assert build_trace([{"idx": 1, "tool": "click", "args": {"x": 1, "y": 1}, "result": "Clicked."}]) is None


def test_match_template():
    from localcua.decide.replay import match_template

    old = "Create a note called Groceries with eggs."
    assert match_template(old, ["Groceries", "eggs"], "create a note called Errands with milk") == \
        {"Groceries": "Errands", "eggs": "milk"}
    assert match_template(old, ["Groceries"], "Delete the note called Groceries") is None
    assert match_template(old, ["not in task"], "Create a note called X with eggs") is None
    assert match_template("Search for a.b (c)", ["a.b (c)"], "search for x+y") == {"a.b (c)": "x+y"}


def test_find_element_rules():
    obs = Observation(elements=[Element("1", "AXButton", "Inbox (3)"), Element("2", "AXButton", "Save"),
                                Element("3", "AXLink", "Save")])
    assert find_element(obs, "AXButton", "inbox (12)").index == "1"  # counts may change
    assert find_element(obs, "AXButton", "Save").index == "2"
    assert find_element(obs, "AXMenuItem", "Save") is None  # ambiguous without the role


def test_replay_decider_walks_trace(store):
    ep = store.start_episode("Create a note called Groceries")
    tid = store.save_trace("Create a note called Groceries", ["Notes"], build_trace(STEPS), ep)
    rep = ReplayDecider(store)
    rep.start_task("Create a note called Groceries", 99)
    req = request()
    d1 = rep.decide(req)
    assert (d1.op, d1.payload) == ("OPEN_APP", {"name": "Notes"})
    d2 = rep.decide(req)
    assert (d2.op, d2.target) == ("CLICK", "1")
    d3 = rep.decide(req)
    assert (d3.op, d3.target, d3.text) == ("TYPE_TEXT", "4", "Groceries")
    assert rep.decide(req) is None  # finished
    # an unrated trace does not replay for a different request...
    rep.start_task("Create a note called Errands", 100)
    assert rep.decide(request(task="Create a note called Errands")) is None
    # ...until you rate the run 👍; then the typed value becomes a slot
    store.finish_episode(ep, "answered", "ok", ["Notes"], 3)
    store.rate_episode(ep, 1)
    rep.start_task("Create a note called Errands", 101)
    r = request(task="Create a note called Errands")
    rep.decide(r)
    rep.decide(r)
    assert rep.decide(r).text == "Errands"
    # a different intent never matches the template, even with most words shared
    rep.start_task("Delete the note called Groceries", 103)
    assert rep.decide(request(task="Delete the note called Groceries")) is None
    # a missing control stops the replay and counts against the trace
    rep.start_task("Create a note called Groceries", 102)
    r = request(elements=[e for e in els() if e.label != "New Note"])
    rep.decide(r)
    assert rep.decide(r) is None
    assert {t["id"]: t for t in store.list_traces()}[tid]["failures"] == 1


# -- the agent loop with fast decisions ---------------------------------------------

def test_fast_step_runs_without_holo_and_hands_back(make_session, store):
    session, client, computer, channel = make_session([call("answer", content="Made the note.")])
    computer.ax_elements = els()
    fixed = Fixed(Decision("CLICK", target="1", confidence=0.95), Decision("ESCALATE", confidence=0.9))
    session.router = RouterUnderTest(store, [fixed])
    result = session.send("make a note")
    assert result.status == "answered" and result.fast_steps == 1
    assert computer.actions[0] == ("ax_press", "New Note")
    assert len(client.requests) == 1  # Holo4 was only called once, after the fast step
    msgs = client.requests[0]["messages"]
    fast_call = msgs[2]["tool_calls"][0]["function"]
    assert fast_call["name"] == "click" and json.loads(fast_call["arguments"])["element"] == "New Note"
    assert "[fast path: fixed 0.95]" in msgs[3]["content"]
    step = store.get_episode(result.episode_id)["steps_detail"][0]
    assert step["args"]["_fast"] == "fixed" and step["args"]["_target"]["label"] == "New Note"
    action = next(e for e in channel.events if e["type"] == "action")
    assert action["fast"]["decider"] == "fixed"


def test_fast_path_is_off_when_approvals_are_required(make_session, store):
    s = Settings()
    s.permissions.confirm_every_action = True
    session, client, computer, channel = make_session([call("answer", content="ok")], settings=s,
                                                      channel=RecordingChannel())
    computer.ax_elements = els()
    fixed = Fixed(Decision("CLICK", target="1", confidence=0.99))
    session.router = RouterUnderTest(store, [fixed], settings=s)
    result = session.send("make a note")
    assert result.fast_steps == 0 and fixed.decisions  # never asked


def test_fast_path_never_presses_enter_in_a_terminal(make_session, store):
    from localcua.computer.base import AppContext

    session, client, computer, channel = make_session([call("answer", content="ok")])
    computer.ax_elements = els()
    computer.ctx = AppContext(app="Terminal", bundle_id="com.apple.Terminal")
    # a replayed bare Enter is not a "risky shortcut", but in a terminal it runs a command
    fixed = Fixed(Decision("PRESS_KEYS", payload={"keys": "return"}, confidence=0.99))
    session.router = RouterUnderTest(store, [fixed])
    result = session.send("run it")
    assert result.fast_steps == 0 and ("press", "return") not in computer.actions
    assert fixed.results == [False]  # handed to Holo4, which asks first


def test_record_then_replay_end_to_end(make_session, store):
    # Run 1: Holo4 does the task; its clicks and typing record which controls they hit.
    session, client, computer, _ = make_session([
        call("click", element="New Note button", x=93, y=66),
        call("type", text="Groceries"),
        call("answer", content="Created the note."),
    ])
    computer.ax_elements = els()
    computer.ax_elements[3].focused = True
    first = session.send("Create a note called Groceries")
    assert first.status == "answered" and first.fast_steps == 0
    tid = Learner(store, lambda: None).record_trace(first.episode_id)
    trace = {t["id"]: t for t in store.list_traces()}[tid]
    assert [s["op"] for s in trace["steps"]] == ["CLICK", "TYPE_TEXT"]

    # Run 2, same request: replay fast-forwards both steps; Holo4 only verifies and answers.
    s = Settings()
    s.decisions.chain = ["replay"]
    session2, client2, computer2, _ = make_session([call("answer", content="Done again.")], settings=s)
    computer2.ax_elements = els()
    session2.router = DecisionRouter(lambda: s, store, lambda: "http://x/v1", lambda: "m")
    second = session2.send("Create a note called Groceries")
    assert second.status == "answered" and second.fast_steps == 2
    assert len(client2.requests) == 1
    assert ("ax_press", "New Note") in computer2.actions
    assert ("type", "Groceries") in computer2.actions
    # 👍 on the replayed run makes the trace trusted for similar requests too
    store.rate_episode(second.episode_id, 1)
    assert {t["id"]: t for t in store.list_traces()}[tid]["trusted"]


def test_holo_runs_without_router(make_session):
    session, client, computer, _ = make_session([call("answer", content="ok")])
    computer.ax_elements = els()
    assert session.router is None
    assert session.send("hi").fast_steps == 0


def test_scripted_client_is_unaffected_by_fast_tools():
    # Sanity: the fake model client used across tests still returns tool calls.
    assert ScriptedClient([call("answer", content="x")]).chat([]).tool_calls[0].name == "answer"
