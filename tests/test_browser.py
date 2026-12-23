import os

import pytest

from localcua.browser import format_snapshot, normalize_keys, playwright_available
from localcua.computer.base import AppContext
from localcua.config import Settings
from localcua.memory.skills import SkillLibrary
from localcua.permissions import Policy

from conftest import call

SHOP = {
    "https://shop.test/": [("link", "Docs"), ("searchbox", "Search products"), ("button", "Buy now")],
    "https://shop.test/docs": [("link", "Home"), ("link", "API")],
}


class FakeBrowser:
    """Stands in for BrowserController: pages are lists of (role, name)."""

    def __init__(self, pages=SHOP):
        self.pages, self.calls, self.url, self.items = pages, [], "", {}

    def _snap(self, note=""):
        self.items = {i: {"role": r, "name": n} for i, (r, n) in enumerate(self.pages.get(self.url, []), 1)}
        rows = [f"[{i}] {it['role']} \"{it['name']}\"" for i, it in self.items.items()]
        return "\n".join(([note] if note else []) + [f"Page: Shop - {self.url}"] + rows)

    def describe(self, ref):
        it = self.items.get(int(ref))
        return {"role": it["role"], "label": it["name"]} if it else None

    def open(self, url, new_tab=False):
        self.calls.append(("open", url))
        self.url = url
        return self._snap()

    def click(self, ref):
        self.calls.append(("click", ref))
        if self.items.get(ref, {}).get("name") == "Docs":
            self.url = "https://shop.test/docs"
        return self._snap()

    def type(self, ref, text, submit=False):
        self.calls.append(("type", ref, text, submit))
        return self._snap()

    def snapshot(self, wait_for=""):
        self.calls.append(("snapshot", wait_for))
        return self._snap()

    def select(self, ref, option):
        self.calls.append(("select", ref, option))
        return self._snap()

    def press(self, keys):
        self.calls.append(("press", keys))
        return self._snap()

    def back(self):
        self.calls.append(("back",))
        return self._snap()

    def read(self, max_chars=8000):
        self.calls.append(("read", max_chars))
        return f"Page: Shop - {self.url}\nShoes from $40."

    def tabs(self, switch_to=None):
        self.calls.append(("tabs", switch_to))
        return "Tabs:\n1. Shop"


def names(request):
    return [t["function"]["name"] for t in request["tools"]]


def test_browser_tools_are_offered_only_with_a_browser(make_session):
    session, client, *_ = make_session([call("answer", content="ok")])
    session.send("hi")
    assert not [n for n in names(client.requests[0]) if n.startswith("browser_")]
    assert "# Your own browser" not in client.requests[0]["messages"][0]["content"]

    session, client, *_ = make_session([call("answer", content="ok")], browser=FakeBrowser())
    session.send("hi")
    offered = names(client.requests[0])
    assert {"browser_open", "browser_click", "browser_type", "browser_read"} <= set(offered)
    assert "# Your own browser" in client.requests[0]["messages"][0]["content"]

    s = Settings()
    s.permissions.browser = Policy.DENY
    session, client, *_ = make_session([call("answer", content="ok")], settings=s, browser=FakeBrowser())
    session.send("hi")
    assert not [n for n in names(client.requests[0]) if n.startswith("browser_")]


def test_the_model_drives_the_browser_by_number(make_session):
    browser = FakeBrowser()
    s = Settings()
    s.agent.scout_sites = "off"
    session, client, computer, channel = make_session([
        call("browser_open", url="https://shop.test/"),
        call("browser_type", ref=2, text="shoes", submit=True),
        call("browser_click", ref="[1]"),  # small models sometimes keep the brackets
        call("browser_select", ref=1, option="Size 42"),
        call("browser_read"),
        call("browser_click", ref="Docs"),  # not a number
        call("answer", content="Shoes from $40."),
    ], settings=s, browser=browser)
    result = session.send("find shoe prices")
    assert result.answer == "Shoes from $40."
    assert browser.calls == [("open", "https://shop.test/"), ("type", 2, "shoes", True), ("click", 1),
                             ("select", 1, "Size 42"), ("read", 8000)]
    assert computer.actions == []  # no pixels were clicked
    results = [m["content"] for m in client.requests[-1]["messages"] if m["role"] == "tool"]
    assert results[0].startswith("Page: Shop - https://shop.test/") and '[2] searchbox "Search products"' in results[0]
    assert "Invalid arguments for browser_click: ref must be the [number]" in results[5]


def test_browser_page_counts_as_the_website_for_memory_and_skills(make_session, store, skills):
    store.add_knowledge("fact", "shop.test", "Sizes", "Shoe sizes are in EU numbers.")
    browser = FakeBrowser()
    session, client, *_ = make_session([
        call("browser_open", url="https://shop.test/"),
        call("answer", content="ok"),
    ], browser=browser)
    session.send("buy shoes")
    tool = [m for m in client.requests[1]["messages"] if m["role"] == "tool"][0]["content"]
    assert "Memory for shop.test" in tool and "Shoe sizes are in EU numbers." in tool


def test_fast_path_sits_out_while_the_agent_uses_its_browser(make_session, store):
    from localcua.decide.base import Decision, Element
    from test_decide import Fixed, RouterUnderTest

    browser = FakeBrowser()
    session, client, computer, _ = make_session([
        call("browser_open", url="https://shop.test/"),
        call("answer", content="ok"),
    ], browser=browser)
    computer.ax_elements = [Element("1", "AXButton", "Some other app's button", frame=(0, 0, 50, 20))]
    fixed = Fixed(Decision("CLICK", target="1", confidence=0.99), Decision("ESCALATE", confidence=0.9),
                  Decision("CLICK", target="1", confidence=0.99))
    session.router = RouterUnderTest(store, [fixed])
    store.add_knowledge("fact", "shop.test", "x", "known site")  # no scouting
    session.send("look at the shop")
    # step 1 was fast (in the frontmost app); after browser_open the fast path stays off
    assert computer.actions.count(("ax_press", "Some other app's button")) == 1
    assert len(fixed.decisions) == 1  # never even asked again


def test_scouting_through_the_browser_is_read_only(make_session, store):
    s = Settings()
    s.agent.scout_sites = "auto"
    browser = FakeBrowser()
    session, client, computer, channel = make_session([
        call("browser_open", url="https://shop.test/"),  # the task arrives on a new site
        call("browser_click", ref="[3]"),  # scouting: "Buy now" is refused, brackets or not
        call("browser_click", ref=1),  # scouting: Docs is fine
        call("browser_open", url="https://elsewhere.org/"),  # scouting: refused
        call("answer", content="- Docs: the Docs link opens /docs.\n- Buying starts from the Buy now button."),
        call("answer", content="Done."),  # the task
    ], settings=s, browser=browser)
    session.send("check the shop docs")
    assert ("click", 3) not in browser.calls and ("click", 1) in browser.calls
    assert ("open", "https://elsewhere.org/") not in browser.calls
    assert browser.calls[-1] == ("open", "https://shop.test/")  # back where the task was
    scout_results = [m["content"] for m in client.requests[4]["messages"] if m["role"] == "tool"]
    assert scout_results[0].startswith("Refused: scouting is read-only, and 'Buy now'")
    assert scout_results[2].startswith("Refused: stay on shop.test")
    assert "Docs: the Docs link opens /docs." in store.site_guide("shop.test")["body"]
    assert computer.actions == []  # scouting through the browser never typed cmd+L on the screen


def test_browser_skills_need_the_browser_tools(tmp_path):
    lib = SkillLibrary(tmp_path / "skills")
    lib.seed_starters()
    with_browser = {"browser_open", "browser_click", "browser_type", "browser_read", "browser_select", "click"}
    inject, index = lib.select("find the price of shoes", ["Google Chrome for Testing"], tools=with_browser)
    assert "browser-automation" in [s.name for s in inject]  # always on when the tools are there
    inject, index = lib.select("find the price of shoes", [], tools={"click", "type"})
    assert not {"browser-automation", "web-forms", "web-research"} & {s.name for s in inject + index}
    research = [s.name for s in lib.select("research and compare laptop prices", [], tools=with_browser)[0]]
    assert "web-research" in research


def test_new_starter_skills_reach_old_installs_but_deleted_ones_stay_gone(tmp_path):
    d = tmp_path / "skills"
    d.mkdir()
    (d / ".seeded").write_text("starter skills copied; delete files you do not want\n")  # old marker
    (d / "finder-and-files.md").write_text("---\nname: finder-and-files\ndescription: mine\n---\nmine\n")
    lib = SkillLibrary(d)
    lib.seed_starters()
    have = {p.name for p in d.glob("*.md")}
    assert {"browser-automation.md", "web-forms.md", "web-research.md"} <= have
    assert "web-browsing.md" not in have  # the old version copied it and you deleted it
    assert (d / "finder-and-files.md").read_text().endswith("mine\n")  # your edits are kept
    (d / "web-forms.md").unlink()
    lib.seed_starters()
    assert not (d / "web-forms.md").exists()


def test_snapshot_format_and_keys():
    text = format_snapshot({
        "title": "Shop", "url": "https://shop.test/" + "x" * 300, "scrolled": 0, "more": True, "total": 63,
        "items": [
            {"ref": 1, "role": "searchbox", "name": "Search", "value": "", "inView": True},
            {"ref": 2, "role": "combobox", "name": "Size", "value": "42", "options": ["41", "42"],
             "moreOptions": 3, "inView": True},
            {"ref": 3, "role": "checkbox", "name": "Gift wrap", "checked": True, "inView": True},
            {"ref": 4, "role": "textbox", "name": "Email", "value": "", "required": True, "inView": False},
            {"ref": 5, "role": "button", "name": "Pay", "disabled": True, "inView": True},
        ],
        "text": "Shoes " * 400,
    })
    lines = text.splitlines()
    assert lines[0].startswith("Page: Shop - https://shop.test/") and lines[0].endswith("...")
    assert lines[1] == "(scrolled 0%, more below)"
    assert lines[2:7] == ['[1] searchbox "Search" = ""',
                          '[2] combobox "Size" = "42" (options: 41, 42, +3 more)',
                          '[3] checkbox "Gift wrap" [x]',
                          '[4] textbox "Email" = "" required (below the fold)',
                          '[5] button "Pay" (disabled)']
    assert lines[7].startswith("... 58 more controls not listed")
    assert lines[8].startswith("Text: Shoes") and len(lines[8]) < 820
    assert normalize_keys("cmd+a") == "Meta+a" and normalize_keys("pagedown") == "PageDown"
    assert normalize_keys("Shift+Tab") == "Shift+Tab" and normalize_keys("enter") == "Enter"


@pytest.mark.skipif(not (playwright_available() and os.environ.get("LOCALCUA_BROWSER_TESTS")),
                    reason="set LOCALCUA_BROWSER_TESTS=1 to drive a real headless browser")
def test_real_browser_round_trip(tmp_path):
    from types import SimpleNamespace
    from urllib.parse import quote

    from localcua.browser import BrowserController

    html = ('<title>T</title><input type=search placeholder="Search" id=q>'
            '<button onclick="document.title=\'Searched \'+q.value">Go</button>')
    b = BrowserController(tmp_path / "profile", lambda: SimpleNamespace(headless=True, channel="chromium"))
    try:
        b.open("data:text/html," + quote(html))
        search = next(r for r, it in b.items.items() if it["role"] == "searchbox")
        go = next(r for r, it in b.items.items() if it["name"] == "Go")
        b.type(search, "shoes")
        assert b.click(go).startswith("Page: Searched shoes")
    finally:
        b.close()
