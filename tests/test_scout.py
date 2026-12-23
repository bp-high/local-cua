import gzip

import httpx

from localcua.agent.scout import fetch_sitemap, parse_rules, refusal, same_site, sitemap_line
from localcua.computer.base import AppContext
from localcua.config import Settings
from localcua.decide.base import Decision, Element

from conftest import RecordingChannel, call


def site(url="https://example.com/", title="Example"):
    return AppContext(app="Safari", bundle_id="com.apple.Safari", url=url, window_title=title)


def auto():
    s = Settings()
    s.agent.scout_sites = "auto"
    return s


def tool_results(request):
    return [m["content"] for m in request["messages"] if m["role"] == "tool"]


def test_scouting_writes_a_site_guide_then_does_the_task(make_session, store):
    session, client, computer, channel = make_session([
        call("click", element="Docs link in the top menu", x=300, y=40),  # scouting
        call("answer", content="Rules:\n- Docs: the top menu's Docs link opens /docs.\n- Search is top right."),
        call("answer", content="Done."),  # the task
    ], settings=auto())
    computer.ctx = site()
    result = session.send("find the pricing page")
    assert result.status == "answered" and result.answer == "Done."

    guide = store.site_guide("example.com")
    assert guide["source"] == "recce" and guide["kind"] == "fact"
    assert guide["body"].splitlines()[:2] == ["- Docs: the top menu's Docs link opens /docs.",
                                              "- Search is top right."]
    assert "Pages opened while scouting: / (Example)" in guide["body"]
    # the task starts with the rules, and none of scouting's own messages
    task_msgs = client.requests[2]["messages"]
    assert "Memory for example.com (just scouted)" in task_msgs[1]["content"]
    assert "    - Docs: the top menu's Docs link opens /docs." in task_msgs[1]["content"]
    assert not any("Scout example.com now" in str(m.get("content")) for m in task_msgs)
    # scouting offers only the read-only tools
    names = {t["function"]["name"] for t in client.requests[0]["tools"]}
    assert "click" in names and not names & {"run_shell", "write_file", "open_app", "ask_user"}
    types = channel.types()
    assert types.index("scout_started") < types.index("scout_finished") < types.index("run_finished")
    assert [e["tool"] for e in channel.events if e["type"] == "action" and e.get("scout")] == ["click"]

    client.replies[:] = [call("answer", content="Again.")]
    session.send("and the blog?")
    assert channel.types().count("scout_started") == 1  # once per site


def test_scouting_is_read_only(make_session):
    session, client, computer, _ = make_session([
        call("click", element="Buy now button", x=500, y=500),
        call("click", element="Accept all cookies", x=500, y=900),
        call("type", text="hello"),  # the focus is not a search field
        call("open_url", url="https://other.example.net/"),
        call("press_keys", keys="enter"),
        call("run_shell", command="ls"),
        call("answer", content="- Buying needs an account."),
        call("answer", content="ok"),
    ], settings=auto())
    computer.ctx = site()
    session.send("check the prices")
    assert computer.actions == []  # nothing reached the screen
    buy, cookies, typed, away, enter, shell = tool_results(client.requests[6])
    assert buy.startswith("Refused: scouting is read-only, and 'Buy now button'")
    assert cookies.startswith("Refused: scouting is read-only")
    assert typed.startswith("Refused: while scouting, type only into a search field")
    assert away.startswith("Refused: stay on example.com")
    assert enter.startswith("Refused: while scouting, use only navigation keys")
    assert shell.startswith("Unknown or unavailable tool 'run_shell'")


def test_scouting_may_search(make_session):
    session, _, computer, _ = make_session([
        call("type", text="shoes", press_enter=True),
        call("answer", content="- Search results open at /search?q=<words>."),
        call("answer", content="ok"),
    ], settings=auto())
    computer.ctx = site()
    computer.ax_elements = [Element("1", "AXSearchField", "Search", ops=("TYPE_TEXT", "CLICK"), focused=True)]
    session.send("find shoes")
    assert computer.actions == [("type", "shoes"), ("press", "return")]


def test_scouting_asks_first_and_skips_sites_memory_knows(make_session, store):
    channel = RecordingChannel(approve=False)
    session, client, computer, _ = make_session([call("answer", content="ok")], channel=channel)
    computer.ctx = site()
    session.send("hi")  # default "ask": declined, so straight to the task
    assert len(channel.approvals) == 1 and channel.approvals[0][0].startswith("scouting example.com first")
    assert "scout_started" not in [e["type"] for e in channel.events] and store.site_guide("example.com") is None

    store.add_knowledge("fact", "known.org", "Login", "Sign in is top right.")
    channel = RecordingChannel(approve=True)
    session, client, computer, _ = make_session([call("answer", content="ok")], channel=channel)
    computer.ctx = site("https://www.known.org/a")
    session.send("hi")
    assert channel.approvals == []  # not new: memory already knows known.org

    s = Settings()
    s.agent.scout_sites = "off"
    session, client, computer, channel = make_session([call("answer", content="ok")], settings=s)
    computer.ctx = site("https://fresh.dev/")
    session.send("hi")
    assert "scout_started" not in channel.types()


def test_scouting_goes_back_when_a_click_leaves_the_site(make_session):
    session, client, computer, _ = make_session([
        call("click", element="Partner banner", x=500, y=500),
        call("answer", content="- The partner banner leaves the site."),
        call("answer", content="ok"),
    ], settings=auto())
    computer.ctx = site()
    session._sleep = lambda seconds: None

    def click_away(x, y, button="left", count=1):
        computer.actions.append(("click", round(x, 1), round(y, 1), button, count))
        computer.ctx = site("https://other.org/landing")

    computer.click = click_away
    session.send("look around")
    assert computer.actions[1:4] == [("press", "cmd+l"), ("type", "https://example.com/"), ("press", "return")]
    assert "That left example.com, so scouting went back to https://example.com/" in tool_results(client.requests[1])[0]


def test_jev_picks_where_to_scout_and_holo4_writes_the_rules(make_session, store):
    from test_decide import Fixed, RouterUnderTest

    s = auto()
    session, client, computer, channel = make_session([
        call("answer", content="- Docs live under /docs."),  # Holo4, once Jev escalates
        call("answer", content="Task done."),
    ], settings=s)
    computer.ctx = site()
    computer.ax_elements = [Element("1", "AXLink", "Docs", frame=(100, 50, 60, 20)),
                            Element("2", "AXButton", "Pricing", frame=(300, 50, 80, 20))]
    replay = Fixed(Decision("CLICK", target="2", confidence=0.99), name="replay")
    jev = Fixed(Decision("CLICK", target="1", confidence=0.95), Decision("ESCALATE", confidence=0.9),
                name="jev")
    session.router = RouterUnderTest(store, [replay, jev], settings=s)
    session.send("read the docs")
    scout_fast = [e for e in channel.events if e["type"] == "action" and e.get("scout") and e.get("fast")]
    assert [(e["fast"]["decider"], e["args"]["element"]) for e in scout_fast] == [("jev", "Docs")]
    assert computer.actions[0] == ("ax_press", "Docs")
    assert "replay" not in [e["fast"]["decider"] for e in scout_fast]  # replay sits scouting out
    assert len(client.requests) == 2  # Holo4 only wrote the rules, then did the task
    assert "Docs live under /docs." in store.site_guide("example.com")["body"]


def test_sitemap_sections_from_robots_and_an_index():
    urls = [f"https://example.com/products/{i}" for i in range(5)] + ["https://example.com/blog/a",
                                                                       "https://cdn.other.net/x"]
    files = {
        "/robots.txt": b"User-agent: *\nSitemap: https://example.com/sitemap_index.xml\n",
        "/sitemap_index.xml": (b"<sitemapindex><sitemap><loc>https://example.com/s1.xml.gz</loc></sitemap>"
                               b"<sitemap><loc>https://example.com/s2.xml</loc></sitemap></sitemapindex>"),
        "/s1.xml.gz": gzip.compress("".join(f"<url><loc>{u}</loc></url>" for u in urls[:5]).encode()),
        "/s2.xml": "".join(f"<url><loc>{u}</loc></url>" for u in urls[5:]).encode(),
    }
    seen = []

    def handler(request):
        seen.append(request)
        body = files.get(request.url.path)
        return httpx.Response(200, content=body) if body is not None else httpx.Response(404)

    sm = fetch_sitemap("example.com", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert sm == {"pages": 6, "sections": [("/products", 5, "/products/0"), ("/blog", 1, "/blog/a")]}
    assert sitemap_line(sm).startswith("Sections listed in its sitemap (6 pages): /products (5 pages")
    assert all("cookie" not in r.headers for r in seen)
    assert fetch_sitemap("none.test", client=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(404)))) == {"pages": 0, "sections": []}


def test_rules_and_refusals():
    assert parse_rules("Here:\n- One rule.\n* Two\n3. Third rule\nnot a rule\n- One rule.") == [
        "One rule.", "Third rule"]  # 'Two' is too short to be a rule
    assert same_site("https://www.example.com/a", "example.com") and same_site("docs.example.com", "example.com")
    assert not same_site("example.com.evil.net", "example.com")
    assert refusal("click", {"element": "Open the Docs menu"}, "example.com") is None
    assert refusal("click", {"element": "a link"}, "example.com", target={"role": "AXButton", "label": "Sign in"})
    assert refusal("press_keys", {"keys": "cmd+["}, "example.com") is None  # back is fine
    assert refusal("press_keys", {"keys": "space"}, "example.com")  # space presses a focused button
    assert refusal("open_url", {"url": "https://example.com/pricing"}, "example.com") is None
