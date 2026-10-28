import json

from localcua.agent.model_client import ModelReply
from localcua.memory.learner import Learner, parse_json
from localcua.memory.skills import Skill, parse_skill, render_skill
from localcua.memory.store import format_knowledge, keywords, scope_matches


def test_scope_matching():
    assert scope_matches("Notes", ["notes"])
    assert scope_matches("google.com", ["Safari", "mail.google.com"])
    assert scope_matches("mail.google.com", ["mail.google.com"])
    assert not scope_matches("google.com", ["notgoogle.com"])
    assert not scope_matches("Mail", ["Notes", "mail.google.com"])


def test_keywords_drop_stopwords():
    assert keywords("Please open Gmail and archive the newsletters") == ["gmail", "archive", "newsletters"]


def test_add_knowledge_dedupes_and_updates(store):
    a = store.add_knowledge("fact", "Notes", "New note shortcut", "cmd+n makes a new note")
    b = store.add_knowledge("fact", "notes", "new note shortcut", "cmd+n makes a new note")
    assert a == b
    c = store.add_knowledge("playbook", "Notes", "Create a note", "1. cmd+n\n2. type")
    d = store.add_knowledge("playbook", "Notes", "Create a note", "1. open Notes\n2. cmd+n\n3. type")
    assert c == d
    assert "open Notes" in store.get_knowledge(c)["body"]


def test_recall_by_task_words_and_scope(store):
    pb = store.add_knowledge("playbook", "mail.google.com", "Archive newsletters in Gmail",
                             "1. Search category:promotions\n2. Select all\n3. Archive")
    fact = store.add_knowledge("fact", "Notes", "Notes folder", "The user's notes live in the Work folder")
    other = store.add_knowledge("fact", "Spotify", "Spotify", "Liked songs are in the sidebar")
    by_task = store.recall("archive my gmail newsletters", [])
    assert [k["id"] for k in by_task] == [pb]
    by_scope = store.recall("write something", ["Notes"])
    assert [k["id"] for k in by_scope] == [fact]
    assert other not in [k["id"] for k in store.recall("something", ["Notes"])]
    pinned = store.add_knowledge("fact", "general", "Name", "The user's name is Sam", pinned=True)
    assert pinned in [k["id"] for k in store.recall("unrelated", [])]


def test_ratings_reinforce_and_demote(store):
    kid = store.add_knowledge("playbook", "Notes", "Create a note", "cmd+n")
    for _ in range(4):
        ep = store.start_episode("make a note")
        store.mark_used(ep, [kid])
        store.rate_episode(ep, -1)
    item = store.get_knowledge(kid)
    assert item["failures"] == 4 and item["uses"] == 4
    # failures exceed successes by more than the margin -> no longer recalled
    assert store.recall("create a note", ["Notes"]) == []
    ep = store.start_episode("make a note")
    store.mark_used(ep, [kid])
    store.rate_episode(ep, 1)
    store.rate_episode(ep, 1)  # re-rating the same way does not double count
    assert store.get_knowledge(kid)["successes"] == 1
    store.rate_episode(ep, -1)  # changing your mind moves the vote
    assert store.get_knowledge(kid)["successes"] == 0
    assert store.get_knowledge(kid)["failures"] == 5


def test_thumbs_down_disables_playbook_from_that_run(store):
    ep = store.start_episode("archive mail")
    kid = store.add_knowledge("playbook", "Mail", "Archive mail", "1. ...", episode_id=ep)
    store.rate_episode(ep, -1)
    assert store.get_knowledge(kid)["disabled"] == 1
    store.rate_episode(ep, 1)
    assert store.get_knowledge(kid)["disabled"] == 0


def test_episode_log_round_trip(store):
    ep = store.start_episode("open notes", chat_id="c1", model="holo4-35b-a3b")
    store.add_step(ep, 1, "open_app", {"name": "Notes"}, "Opened Notes.", "Notes", "")
    store.finish_episode(ep, "answered", "Done", ["Notes", "Finder", "Notes"], 1)
    got = store.get_episode(ep)
    assert got["status"] == "answered"
    assert got["scopes"] == ["Finder", "Notes"]
    assert got["steps_detail"][0]["args"] == {"name": "Notes"}
    assert store.list_episodes()[0]["id"] == ep


def test_format_knowledge_groups_by_scope(store):
    store.add_knowledge("playbook", "Notes", "Create a note", "1. cmd+n\n2. type the title")
    store.add_knowledge("lesson", "Notes", "x", "Do not use the Share menu")
    text = format_knowledge(store.list_knowledge())
    assert text.startswith("## Notes")
    assert "Playbook: Create a note" in text and "    1. cmd+n" in text
    assert "Lesson: Do not use the Share menu" in text


def test_skill_round_trip_and_selection(skills):
    s = Skill(name="Expense Report", description="Use when filing an expense report in Concur.",
              body="1. Open concur", apps=["Google Chrome"], sites=["concur.com"])
    saved = skills.save(s)
    assert saved.name == "expense-report"
    parsed = parse_skill(render_skill(saved))
    assert parsed.sites == ["concur.com"] and parsed.apps == ["Google Chrome"]
    skills.save(Skill(name="always-on", description="General rules", body="Be careful", always=True))
    skills.save(Skill(name="disabled", description="filing expense report", body="x", enabled=False))
    inject, index = skills.select("file my expense report", [])
    assert {k.name for k in inject} == {"expense-report", "always-on"}
    inject, index = skills.select("check the dashboard", ["www.concur.com"])
    assert {k.name for k in inject} == {"expense-report", "always-on"}
    inject, index = skills.select("play music", ["Music"])
    assert [k.name for k in inject] == ["always-on"] and [k.name for k in index] == ["expense-report"]
    assert skills.delete("expense-report")
    assert skills.get("expense-report") is None


def test_starter_skills_seed_once(skills):
    skills.seed_starters()
    names = {s.name for s in skills.all()}
    assert {"web-browsing", "finder-and-files"} <= names
    skills.delete("web-browsing")
    skills.seed_starters()
    assert "web-browsing" not in {s.name for s in skills.all()}


class OneShot:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def chat(self, messages, **kw):
        self.calls.append((messages, kw))
        return ModelReply(content=json.dumps(self.payload))


def test_learner_writes_playbook_facts_and_lessons(store):
    ep = store.start_episode("Create a note called Groceries")
    store.add_step(ep, 1, "open_app", {"name": "Notes"}, "Opened Notes.", "Notes", "")
    store.add_step(ep, 2, "press_keys", {"keys": "cmd+n"}, "Pressed cmd+n.", "Notes", "")
    store.add_step(ep, 3, "type", {"text": "Groceries"}, "Typed the text.", "Notes", "")
    store.finish_episode(ep, "answered", "Created the note.", ["Notes"], 3)
    client = OneShot({
        "success": True,
        "playbook": {"scope": "Notes", "title": "Create a new note in Notes",
                     "steps": "1. open_app Notes\n2. cmd+n\n3. type the title"},
        "facts": [{"scope": "Notes", "fact": "cmd+n creates a note in the selected folder"}],
        "lessons": [{"scope": "Somewhere Else", "lesson": "Click the body before typing"}],
    })
    events = []
    learned = Learner(store, lambda: client, events.append).reflect(ep)
    assert [x["kind"] for x in learned] == ["playbook", "fact", "lesson"]
    assert learned[2]["scope"] == "general"  # scopes outside the run are not trusted
    assert store.get_episode(ep)["learned"] == 1
    assert events and events[0]["type"] == "learned"
    messages, kw = client.calls[0]
    assert kw["thinking"] is False and kw["response_format"]["type"] == "json_schema"
    assert "3. [Notes] type" in messages[1]["content"]
    assert store.recall("create a note", ["Notes"])[0]["kind"] == "playbook"


def test_learner_respects_thumbs_down(store):
    ep = store.start_episode("Archive mail")
    store.add_step(ep, 1, "click", {"element": "Archive"}, "Clicked.", "Mail", "")
    store.finish_episode(ep, "answered", "Archived", ["Mail"], 1)
    store.rate_episode(ep, -1, "It archived the wrong thread")
    client = OneShot({"success": True, "playbook": {"scope": "Mail", "title": "Archive", "steps": "1."},
                      "facts": [], "lessons": [{"scope": "Mail", "lesson": "Open the thread first"}]})
    learned = Learner(store, lambda: client).reflect(ep)
    assert [x["kind"] for x in learned] == ["lesson"]
    assert "User correction: It archived the wrong thread" in client.calls[0][0][1]["content"]


def test_parse_json_tolerates_wrapping():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Here you go: {"a": 2} hope that helps') == {"a": 2}
    assert parse_json("nope") is None
