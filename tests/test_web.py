import time

import httpx
import pytest
from fastapi.testclient import TestClient

from localcua.agent.model_client import ModelReply
from localcua.computer.fake import FakeComputer
from localcua.web.app import AppState, create_app

from conftest import ScriptedClient, call

H = {"X-Localcua": "1"}


def fake_hf(request: httpx.Request):
    """Every file on the fake Hugging Face is 64 bytes."""
    blob = b"x" * 64
    if request.method == "HEAD":
        return httpx.Response(200, headers={"content-length": str(len(blob))})
    return httpx.Response(200, content=blob, headers={"content-length": str(len(blob))})


@pytest.fixture
def app_state(paths):
    scripted = ScriptedClient([
        call("open_app", name="Notes"),
        call("answer", content="Opened Notes."),
    ])
    state = AppState(paths, computer=FakeComputer(), client_factory=lambda: scripted,
                     http_client=httpx.Client(transport=httpx.MockTransport(fake_hf)), refresh_catalog=False)
    state.settings.agent.settle_seconds = 0
    state.settings.agent.stream = False
    state.scripted = scripted
    return state


@pytest.fixture
def client(app_state):
    with TestClient(create_app(app_state), base_url="http://127.0.0.1:8765") as c:
        yield c


def wait_idle(state, timeout=10):
    end = time.time() + timeout
    while state.running and time.time() < end:
        time.sleep(0.02)
    assert not state.running


def test_state(client):
    st = client.get("/api/state").json()
    assert [m["id"] for m in st["catalog"]] == ["holo4-35b-a3b", "holo4-27b", "qwen3.8-27b", "inkling-2-mini"]
    qwen = st["catalog"][2]
    assert {b["backend"] for b in qwen["builds"]} == {"gguf", "mlx"}
    assert all({"fit", "required_gb", "download_gb", "downloaded", "recommended"} <= set(b) for b in qwen["builds"])
    assert st["downloads"] == [] and "mlx_available" in st
    assert st["settings"]["permissions"]["shell"] == "ask"
    assert st["settings"]["permissions"]["terminal"] == "ask"
    assert "terminal" in st["capabilities"] and "Enter" in st["capability_help"]["terminal"]
    assert st["simulated_screen"] is True
    assert st["skills"] >= 2  # starter skills


def test_guard_rejects_foreign_hosts_and_missing_header(app_state):
    with TestClient(create_app(app_state), base_url="http://evil.example") as c:
        assert c.get("/api/state").status_code == 403
    with TestClient(create_app(app_state), base_url="http://localhost:8765") as c:
        assert c.get("/api/state").status_code == 200
        assert c.post("/api/chat", json={"text": "hi"}).status_code == 403


def test_index_served(client):
    r = client.get("/")
    assert r.status_code == 200 and "localcua" in r.text
    assert client.get("/static/app.js").status_code == 200


def test_chat_run_feedback_and_learning(client, app_state):
    app_state.settings.learning.learn_from_unrated_success = False
    r = client.post("/api/chat", json={"text": "open notes"}, headers=H)
    assert r.status_code == 200
    wait_idle(app_state)
    history = app_state.bus.history()
    types = [e["type"] for e in history]
    assert types[0] == "user_message"
    assert "run_started" in types and "screenshot" in types and "run_finished" in types
    finished = next(e for e in history if e["type"] == "run_finished")
    assert finished["status"] == "answered" and finished["answer"] == "Opened Notes."
    # the run's steps were saved for replay
    learned = [e for e in history if e["type"] == "learned"]
    assert learned and learned[-1]["items"][0]["kind"] == "replay"
    assert client.get("/api/decisions").json()["traces"][0]["steps"] == [{"op": "OPEN_APP", "name": "Notes"}]
    eps = client.get("/api/episodes").json()
    assert eps[0]["task"] == "open notes" and eps[0]["status"] == "answered"

    # 👍 triggers reflection into a playbook
    app_state.scripted.replies.append(ModelReply(
        content='{"success": true, "playbook": {"scope": "Notes", "title": "Open Notes", '
                '"steps": "1. open_app Notes"}, "facts": [], "lessons": []}'))
    r = client.post(f"/api/episodes/{eps[0]['id']}/feedback", json={"rating": 1}, headers=H)
    assert r.status_code == 200
    end = time.time() + 5
    while time.time() < end and not client.get("/api/memory?kind=playbook").json()["items"]:
        time.sleep(0.05)
    items = client.get("/api/memory?kind=playbook").json()["items"]
    assert items and items[0]["title"] == "Open Notes"

    # a correction becomes a lesson verbatim
    client.post(f"/api/episodes/{eps[0]['id']}/feedback",
                json={"rating": -1, "correction": "Use Spotlight instead"}, headers=H)
    lessons = client.get("/api/memory?kind=lesson").json()["items"]
    assert any(i["body"] == "Use Spotlight instead" for i in lessons)


def test_approval_round_trip(client, app_state):
    app_state.scripted.replies[:] = [call("run_shell", command="echo hi"), call("answer", content="done")]
    client.post("/api/chat", json={"text": "say hi"}, headers=H)
    end = time.time() + 5
    req = None
    while time.time() < end and req is None:
        req = next((e for e in app_state.bus.history() if e["type"] == "approval"), None)
        time.sleep(0.02)
    assert req and req["detail"] == "echo hi"
    assert client.post(f"/api/requests/{req['request_id']}", json={"approved": True}, headers=H).status_code == 200
    wait_idle(app_state)
    tool_msg = app_state.session.messages[-4]
    assert tool_msg["role"] == "tool" and "exit code 0" in tool_msg["content"]


def test_stop_and_new_chat(client, app_state):
    app_state.scripted.replies[:] = [call("ask_user", question="which?")]
    client.post("/api/chat", json={"text": "do it"}, headers=H)
    end = time.time() + 5
    while time.time() < end and not any(e["type"] == "question" for e in app_state.bus.history()):
        time.sleep(0.02)
    assert client.post("/api/chat/new", headers=H).status_code == 409
    client.post("/api/chat/stop", headers=H)
    wait_idle(app_state)
    assert app_state.bus.history()[-1]["status"] == "stopped"
    r = client.post("/api/chat/new", headers=H)
    assert r.status_code == 200 and app_state.session is None


def test_chats_are_saved_listed_and_deleted(client, app_state, paths):
    app_state.settings.learning.learn_from_unrated_success = False
    client.post("/api/chat", json={"text": "open notes"}, headers=H)
    wait_idle(app_state)
    first = app_state.chat_id
    client.post("/api/chat/new", headers=H)
    app_state.scripted.replies[:] = [call("answer", content="Hi.")]
    client.post("/api/chat", json={"text": "say hi"}, headers=H)
    wait_idle(app_state)

    chats = client.get("/api/chats").json()
    assert [c["title"] for c in chats] == ["say hi", "open notes"]
    assert chats[1]["id"] == first and chats[1]["messages"] == 1
    types = [e["type"] for e in client.get(f"/api/chats/{first}").json()["events"]]
    assert types[0] == "user_message" and "run_finished" in types
    assert "screenshot" not in types and "chat_reset" not in types
    assert paths.chats.stat().st_mode & 0o777 == 0o700

    assert client.delete(f"/api/chats/{first}", headers=H).status_code == 200
    assert [c["title"] for c in client.get("/api/chats").json()] == ["say hi"]
    assert client.get(f"/api/chats/{first}").status_code == 404
    assert client.get("/api/chats/not-a-chat-id").status_code == 404


def test_chats_not_saved_when_turned_off(client, app_state, paths):
    app_state.settings.learning.learn_from_unrated_success = False
    app_state.settings.agent.save_chats = False
    client.post("/api/chat", json={"text": "open notes"}, headers=H)
    wait_idle(app_state)
    assert client.get("/api/chats").json() == [] and not paths.chats.exists()


def test_settings_skills_memory_crud(client):
    r = client.put("/api/settings", json={"agent": {"max_steps": 12}, "permissions": {"shell": "deny"}}, headers=H)
    assert r.status_code == 200
    s = client.get("/api/settings").json()
    assert s["agent"]["max_steps"] == 12 and s["permissions"]["shell"] == "deny"
    assert s["agent"]["temperature"] is None  # untouched fields survive a partial update
    assert client.put("/api/settings", json={"permissions": {"shell": "maybe"}}, headers=H).status_code == 400

    body = {"name": "Jira Ticket", "description": "Use when filing a Jira ticket", "apps": "Google Chrome",
            "sites": "acme.atlassian.net", "body": "Use project OPS", "always": False, "enabled": True}
    saved = client.put("/api/skills/_new", json=body, headers=H).json()
    assert saved["name"] == "jira-ticket" and saved["sites"] == ["acme.atlassian.net"]
    body["name"] = "jira"
    client.put("/api/skills/jira-ticket", json=body, headers=H)
    names = [s["name"] for s in client.get("/api/skills").json()]
    assert "jira" in names and "jira-ticket" not in names
    assert client.delete("/api/skills/jira", headers=H).status_code == 200

    m = client.post("/api/memory", json={"kind": "fact", "scope": "general", "body": "My name is Sam",
                                         "pinned": True}, headers=H).json()
    assert m["pinned"] == 1 and m["source"] == "user"
    client.patch(f"/api/memory/{m['id']}", json={"disabled": True}, headers=H)
    assert client.get("/api/memory").json()["items"][0]["disabled"] == 1
    client.delete(f"/api/memory/{m['id']}", headers=H)
    assert client.get("/api/memory").json()["items"] == []

    client.put("/api/instructions", json={"text": "Prefer Chrome."}, headers=H)
    assert client.get("/api/instructions").json()["text"] == "Prefer Chrome."


def test_chat_without_model_reports_setup_needed(paths):
    state = AppState(paths, computer=FakeComputer(), refresh_catalog=False)
    with TestClient(create_app(state), base_url="http://127.0.0.1") as c:
        c.post("/api/chat", json={"text": "hi"}, headers=H)
        wait_idle(state)
        last = state.bus.history()[-1]
        assert last["type"] == "run_finished" and last["status"] == "failed"
        assert "Setup" in last["answer"] or "model" in last["answer"].lower()


def test_download_use_and_delete_a_build(client, app_state):
    st = client.get("/api/state").json()
    build = next(b for b in st["catalog"][2]["builds"] if b["quant"] == "UD-Q3_K_XL")
    r = client.post("/api/models/download", json={"build_id": build["id"]}, headers=H)
    assert r.status_code == 200
    end = time.time() + 10
    while time.time() < end and app_state.download.get("state") == "running":
        time.sleep(0.02)
    assert app_state.download["state"] == "done", app_state.download
    # finishing a download selects it
    assert app_state.settings.variant_id == build["id"] and app_state.settings.build["quant"] == "UD-Q3_K_XL"
    downloads = client.get("/api/models/downloads").json()
    assert [d["build"]["id"] for d in downloads] == [build["id"]] and downloads[0]["selected"]
    row = next(b for b in client.get("/api/state").json()["catalog"][2]["builds"] if b["id"] == build["id"])
    assert row["downloaded"] and row["selected"]
    # the in-use build can be deleted; selection is cleared
    r = client.post("/api/models/delete", json={"build_id": build["id"]}, headers=H)
    assert r.status_code == 200
    assert client.get("/api/models/downloads").json() == []
    assert app_state.settings.build is None and app_state.settings.variant_id is None
    assert client.post("/api/models/use", json={"build_id": build["id"]}, headers=H).status_code == 400


def test_unknown_build_is_404(client):
    assert client.post("/api/models/download", json={"build_id": "nope:x"}, headers=H).status_code == 404


def test_benchmark_endpoint_records_history(client, app_state):
    r = client.post("/api/models/bench", json={"steps": 2}, headers=H)
    assert r.status_code == 200
    end = time.time() + 10
    while time.time() < end and app_state.bench.get("state") == "running":
        time.sleep(0.02)
    assert app_state.bench["state"] == "done", app_state.bench
    hist = client.get("/api/models/bench").json()["history"]
    assert len(hist) == 1 and len(hist[0]["steps"]) == 2 and hist[0]["flavor"] == "llamacpp"
    assert any(e["type"] == "bench" and e.get("row") for e in app_state.bus.history())


def test_reveal_shows_only_files_in_allowed_folders(client, app_state, tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr("localcua.web.app.subprocess.run", lambda cmd, **kw: calls.append(cmd))
    allowed = tmp_path / "Docs"
    allowed.mkdir()
    deck = allowed / "deck.pptx"
    deck.write_bytes(b"x")
    app_state.settings.permissions.allowed_paths = [str(allowed)]
    assert client.post("/api/reveal", json={"path": str(deck)}, headers=H).status_code == 200
    assert client.post("/api/reveal", json={"path": "/etc/hosts"}, headers=H).status_code == 404
    assert client.post("/api/reveal", json={"path": str(deck)}).status_code == 403  # needs the app's header
    from localcua import system

    assert calls == ([["open", "-R", str(deck.resolve())]] if system.IS_MAC else [])
