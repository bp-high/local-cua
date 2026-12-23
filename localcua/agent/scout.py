"""Scouting: a short, read-only look around a website before the first task there.

The agent opens menus, follows links, scrolls and tries the search box, then writes
what it learned as rules for the site. The rules go into memory as one site guide,
so this task and later ones on the site start with them.

Scouting never changes anything: no signing in, submitting, buying, posting,
deleting, downloading or accepting. Clicks on controls that look like that are
refused, typing is allowed only in search fields, and it stays on the site.
"""

from __future__ import annotations

import gzip
import re
from collections import Counter
from typing import Optional
from urllib.parse import urljoin, urlparse

import httpx

from localcua.computer.keys import parse_combo
from localcua.decide.base import RISKY_RE, Element, enter_is_safe

SCOUT_TOOLS = ("click", "double_click", "hover", "scroll", "wait", "type", "press_keys",
               "open_url", "answer", "browser_open", "browser_snapshot", "browser_click", "browser_type",
               "browser_press", "browser_back", "browser_read", "browser_tabs")
GUIDE_SOURCE = "recce"
MAX_RULES = 14

# On top of RISKY_RE: things that sign you in, agree to something, or keep a change.
SCOUT_RISKY = re.compile(
    r"\b(accept|agree|allow|consent|subscribe|sign ?up|sign ?in|log ?in|register|join|upload|"
    r"share|invite|follow|like|save|apply|enable|disable|turn (?:on|off)|download|"
    r"add to (?:cart|bag|basket))\b",
    re.I,
)
NAV_KEYS = {"escape", "tab", "up", "down", "left", "right", "pageup", "pagedown", "home", "end"}
NAV_SHORTCUTS = {("command", "["), ("command", "]"), ("command", "up"), ("command", "down"),
                 ("command", "f"), ("shift", "tab")}

SCOUT_PROMPT = """\
You are {agent} on the user's Mac, scouting {domain} before doing a task there. Nothing you do \
now is the task itself: your job is to learn how this website works, so the task and later \
ones go faster and with fewer mistakes.

The task that comes next: {task}

Explore with at most {steps} actions. Start with what that task will need, then the site's \
general layout:
- where the main navigation, search, menus and account areas are, and what each leads to;
- the URLs of useful pages (for example /search?q=...), so they can be opened directly;
- pop-ups, cookie banners, sign-in walls or slow parts, and how the task can get past them;
- anything surprising: controls hidden in menus, infinite scroll, links that open a new tab.

Scouting is read-only:
- Never sign in, submit a form, buy, book, send, post, delete, download, change a setting, or \
accept or agree to anything, cookie banners included. When you find such a control, write it \
down as a rule instead of clicking it.
- Type only into search fields. Stay on {domain}.
- Hovering, opening menus, scrolling, following links and going back are all fine.
- If browser_* tools are listed, use them on the page they show: they act on its numbered controls.

When you know enough, or before your actions run out, call answer with the rules, one per line, \
each starting with "- ". Keep each rule short, specific to {domain} and about how to get things \
done there, for example:
- Search: the search box is at the top centre; results open at /search?q=<words>.
- A cookie banner covers the bottom of the page on first visit; pages work without dismissing it.
Include only what you saw yourself.

Environment: macOS, main display {screen}. Screenshots show that whole display.{note}"""


def site_of(host_or_url: str) -> str:
    """'https://www.example.com/a' -> 'example.com'."""
    s = (host_or_url or "").strip().lower()
    host = urlparse(s if "://" in s else "https://" + s).hostname or ""
    return host[4:] if host.startswith("www.") else host


def same_site(a: str, b: str) -> bool:
    a, b = site_of(a), site_of(b)
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def scout_prompt(*, agent: str, domain: str, task: str, steps: int, screen: tuple[float, float],
                 note: str = "") -> str:
    w, h = screen
    return SCOUT_PROMPT.format(agent=agent, domain=domain, task=task.strip() or "(not given)",
                               steps=steps, screen=f"{int(w)}x{int(h)} points",
                               note=f"\n\n{note.strip()}" if note.strip() else "")


def refusal(name: str, args: dict, domain: str, target: Optional[dict] = None,
            focused: Optional[dict] = None) -> Optional[str]:
    """Why a scouting action may not run, or None when it may.

    ``target`` is the control under a click, ``focused`` the control typing goes to,
    both as {"role", "label"} from the accessibility tree when it can be read.
    """
    if name in ("click", "double_click", "browser_click"):
        for text in (str(args.get("element") or ""), str((target or {}).get("label") or "")):
            if text and (RISKY_RE.search(text) or SCOUT_RISKY.search(text)):
                return (f"Refused: scouting is read-only, and {text[:80]!r} looks like it would change "
                        "something. Write it down as a rule instead of clicking it.")
    elif name in ("type", "browser_type"):
        text = str(args.get("text") or "")
        role = (focused or {}).get("role", "")
        role = "AXSearchField" if role == "searchbox" else role  # a browser search box
        el = Element("", role, focused.get("label", "")) if focused else None
        if "\n" in text or "\r" in text or not enter_is_safe(el):
            return "Refused: while scouting, type only into a search field (click one first)."
    elif name in ("press_keys", "browser_press"):
        try:
            mods, keys = parse_combo(str(args.get("keys") or args.get("key") or ""))
        except ValueError:
            return None  # the handler reports the bad key
        ok = all(k in NAV_KEYS for k in keys) if not mods else (
            len(mods) == 1 and len(keys) == 1 and (mods[0], keys[0]) in NAV_SHORTCUTS)
        if not ok:
            return ("Refused: while scouting, use only navigation keys (escape, tab, arrows, page "
                    "up/down, cmd+[ to go back, cmd+f to find).")
    elif name in ("open_url", "browser_open"):
        url = str(args.get("url") or "")
        if not same_site(url, domain):
            return f"Refused: stay on {domain} while scouting."
    return None


def parse_rules(text: str) -> list[str]:
    rules = []
    for line in (text or "").splitlines():
        m = re.match(r"\s*(?:[-*•]|\d+[.)])\s+(.*\S)", line)
        if m and len(m.group(1)) > 3:
            rules.append(m.group(1)[:300])
    return list(dict.fromkeys(rules))[:MAX_RULES]


def guide_title(domain: str) -> str:
    return f"How {domain} works (scouted)"


# What a fast decider (Jev, local) is asked to do on each scouting step.
SCOUT_GOAL = (
    "Scout {domain} without changing anything: open a part of the site that the recent actions "
    "have not visited yet, such as a main menu section, a tab or the search page, so its layout "
    "can be learned before this task: {task}. Never sign in, submit, buy, book, accept, download "
    "or change anything. Choose DONE once the main sections have been opened."
)
FAST_OPS = ("CLICK", "TYPE_TEXT", "PRESS_ENTER", "SCROLL_DOWN", "SCROLL_UP", "WAIT")


# -- the site's own map: robots.txt -> sitemap.xml ---------------------------------------

SITEMAP_BYTES = 3_000_000
LOC = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.I)


def _get(client: httpx.Client, url: str) -> str:
    try:
        r = client.get(url, follow_redirects=True)
    except httpx.HTTPError:
        return ""
    if r.status_code != 200:
        return ""
    body = r.content[:SITEMAP_BYTES]
    if url.lower().endswith(".gz") or body[:2] == b"\x1f\x8b":
        try:
            body = gzip.decompress(body)[:SITEMAP_BYTES]
        except (OSError, EOFError):
            return ""
    return body.decode("utf-8", errors="replace")


def fetch_sitemap(domain: str, client: Optional[httpx.Client] = None, max_files: int = 4) -> dict:
    """The sections a website lists in its sitemap: {"pages", "sections": [(path, count, example)]}.

    Reads robots.txt for Sitemap: lines (else /sitemap.xml), follows a sitemap index
    a few files deep, and counts same-site URLs by their first path segment. Only
    public files are fetched, without cookies, so nothing about you is sent.
    """
    own = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(6.0), headers={"User-Agent": "localcua-scout"})
    root = f"https://{domain}"
    try:
        robots = _get(client, root + "/robots.txt")
        queue = [m.strip() for m in re.findall(r"(?im)^\s*sitemap:\s*(\S+)", robots)] or [root + "/sitemap.xml"]
        seen, urls = set(), []
        while queue and len(seen) < max_files:
            url = urljoin(root + "/", queue.pop(0))
            if url in seen or not same_site(url, domain):
                continue
            seen.add(url)
            text = _get(client, url)
            locs = LOC.findall(text)
            if "<sitemapindex" in text[:2000].lower():
                queue.extend(locs)
            else:
                urls.extend(u for u in locs if same_site(u, domain))
    finally:
        if own:
            client.close()
    counts: Counter = Counter()
    examples: dict[str, str] = {}
    for u in urls:
        path = urlparse(u).path or "/"
        first = "/" + path.strip("/").split("/")[0] if path.strip("/") else "/"
        counts[first] += 1
        examples.setdefault(first, path)
    return {"pages": len(urls),
            "sections": [(p, n, examples[p]) for p, n in counts.most_common(12)]}


def sitemap_line(sitemap: dict) -> str:
    if not sitemap or not sitemap.get("sections"):
        return ""
    parts = [f"{p} ({n} page{'s' if n != 1 else ''}, e.g. {ex})" if ex != p else f"{p} ({n})"
             for p, n, ex in sitemap["sections"]]
    return f"Sections listed in its sitemap ({sitemap['pages']} pages): " + "; ".join(parts)


def pages_line(pages: dict[str, str]) -> str:
    """The pages scouting opened, as path: title."""
    if not pages:
        return ""
    items = []
    for url, title in list(pages.items())[:12]:
        p = urlparse(url)
        path = (p.path or "/") + (f"?{p.query}" if p.query else "")
        items.append(f"{path[:80]}" + (f" ({title[:60]})" if title else ""))
    return "Pages opened while scouting: " + "; ".join(items)
