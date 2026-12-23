"""The agent's own browser, driven with Playwright.

A separate browser window with its own profile (``~/.localcua/browser``): the agent
reads each page's controls and acts on them directly, instead of looking for pixels.
For small models like Holo4 and Inkling that is faster and far more reliable.

Every action returns a fresh *snapshot*: the page title and URL, a numbered list of
the controls on it, and the start of its visible text::

    Page: Example Domain - https://example.com/
    [1] link "More information..."
    [2] textbox "Search" = ""
    [3] button "Sign in"

The numbers change after every action, so the model always acts on the latest list.

Playwright's sync API must stay on the thread that started it, so one worker thread
owns the browser and every call is handed to it.
"""

from __future__ import annotations

import importlib.util
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

MAX_ITEMS = 60
SNAPSHOT_TEXT = 800
READ_TEXT = 8000

# Tags each visible control with data-lcua-ref and describes it. Controls in view come
# first, then the rest in page order.
SNAPSHOT_JS = r"""
(maxItems) => {
  const SEL = 'a[href], button, input:not([type=hidden]), select, textarea, summary, ' +
    '[role=button], [role=link], [role=checkbox], [role=radio], [role=tab], [role=menuitem], ' +
    '[role=option], [role=switch], [role=combobox], [role=searchbox], [role=textbox], ' +
    '[contenteditable=""], [contenteditable=true]';
  document.querySelectorAll('[data-lcua-ref]').forEach((e) => e.removeAttribute('data-lcua-ref'));
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const inputRole = (t) => ({checkbox: 'checkbox', radio: 'radio', submit: 'button', button: 'button',
    reset: 'button', image: 'button', search: 'searchbox', range: 'slider', file: 'file'}[t] || 'textbox');
  const nameOf = (el) => {
    const labelled = el.getAttribute('aria-labelledby');
    if (labelled) {
      const t = labelled.split(/\s+/).map((id) => document.getElementById(id)).filter(Boolean)
        .map((n) => n.innerText).join(' ');
      if (clean(t)) return clean(t);
    }
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    if (el.labels && el.labels.length) {
      let t = Array.from(el.labels).map((l) => l.innerText).join(' ');
      if (el.tagName === 'SELECT') t = t.replace(el.innerText, ' ');  // the label wraps the options
      if (clean(t)) return clean(t);
    }
    for (const a of ['placeholder', 'alt', 'title', 'name']) if (el.getAttribute(a)) return clean(el.getAttribute(a));
    if (el.tagName === 'INPUT' && ['submit', 'button', 'reset'].includes(el.type)) return clean(el.value);
    const img = el.querySelector && el.querySelector('img[alt]');
    return clean(el.innerText || el.textContent || (img && img.alt) || '');
  };
  const seen = new Set();
  const found = [];
  for (const el of document.querySelectorAll(SEL)) {
    if (seen.has(el)) continue;
    seen.add(el);
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) continue;
    const st = getComputedStyle(el);
    if (st.visibility === 'hidden' || st.display === 'none' || Number(st.opacity) === 0) continue;
    const tag = el.tagName;
    const role = el.getAttribute('role') || {A: 'link', BUTTON: 'button', SELECT: 'combobox',
      TEXTAREA: 'textbox', SUMMARY: 'button'}[tag] || (tag === 'INPUT' ? inputRole(el.type) : 'textbox');
    const item = {role, name: nameOf(el).slice(0, 80),
      inView: r.bottom > 0 && r.top < innerHeight && r.right > 0 && r.left < innerWidth};
    if (el.disabled || el.getAttribute('aria-disabled') === 'true') item.disabled = true;
    if (tag === 'INPUT' && (el.type === 'checkbox' || el.type === 'radio')) item.checked = el.checked;
    else if (el.getAttribute('aria-checked')) item.checked = el.getAttribute('aria-checked') === 'true';
    if (tag === 'SELECT') {
      item.value = clean(el.selectedOptions[0] ? el.selectedOptions[0].text : '');
      item.options = Array.from(el.options).slice(0, 10).map((o) => clean(o.text).slice(0, 40));
      item.moreOptions = Math.max(0, el.options.length - 10);
    } else if (tag === 'TEXTAREA' || (tag === 'INPUT' && !['checkbox', 'radio', 'submit', 'button',
        'reset', 'image', 'file'].includes(el.type))) {
      item.value = el.type === 'password' ? (el.value ? '(hidden)' : '') : String(el.value || '').slice(0, 80);
      if (el.required) item.required = true;
    }
    if (tag === 'A' && el.getAttribute('href')) item.href = el.getAttribute('href').slice(0, 100);
    found.push([el, item]);
  }
  found.sort((a, b) => (b[1].inView ? 1 : 0) - (a[1].inView ? 1 : 0));
  const items = [];
  for (const [el, item] of found.slice(0, maxItems)) {
    item.ref = items.length + 1;
    el.setAttribute('data-lcua-ref', String(item.ref));
    items.push(item);
  }
  const doc = document.documentElement;
  return {title: document.title, url: location.href, items, total: found.length,
    text: clean(document.body ? document.body.innerText : ''),
    scrolled: Math.round(100 * scrollY / Math.max(1, doc.scrollHeight - innerHeight)),
    more: scrollY + innerHeight < doc.scrollHeight - 4};
}
"""

KEY_NAMES = {
    "cmd": "Meta", "command": "Meta", "meta": "Meta", "ctrl": "Control", "control": "Control",
    "alt": "Alt", "option": "Alt", "opt": "Alt", "shift": "Shift", "enter": "Enter", "return": "Enter",
    "esc": "Escape", "escape": "Escape", "tab": "Tab", "space": "Space", "backspace": "Backspace",
    "delete": "Delete", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
    "pageup": "PageUp", "pagedown": "PageDown", "page_up": "PageUp", "page_down": "PageDown",
    "home": "Home", "end": "End",
}


class BrowserError(Exception):
    pass


def playwright_available() -> bool:
    return importlib.util.find_spec("playwright") is not None


def normalize_keys(keys: str) -> str:
    """'cmd+a' -> 'Meta+a', 'pagedown' -> 'PageDown'. Playwright names pass through."""
    parts = [p.strip() for p in keys.replace(" + ", "+").split("+") if p.strip()]
    return "+".join(KEY_NAMES.get(p.lower(), p) for p in parts)


def short_url(url: str, n: int = 150) -> str:
    return url[:n] + ("..." if len(url) > n else "")


def format_snapshot(data: dict, text_chars: int = SNAPSHOT_TEXT) -> str:
    lines = [f"Page: {data.get('title') or '(untitled)'} - {short_url(data.get('url', ''))}"]
    where = f"scrolled {data.get('scrolled', 0)}%" + (", more below" if data.get("more") else "")
    lines.append(f"({where})")
    items = data.get("items") or []
    if not items:
        lines.append("No controls on this part of the page.")
    for it in items:
        s = f"[{it['ref']}] {it['role']} \"{it.get('name', '')}\""
        if "value" in it:
            s += f" = \"{it['value']}\""
        if it.get("options"):
            s += " (options: " + ", ".join(it["options"]) + (f", +{it['moreOptions']} more" if it.get("moreOptions") else "") + ")"
        if "checked" in it:
            s += " [x]" if it["checked"] else " [ ]"
        if it.get("required"):
            s += " required"
        if it.get("disabled"):
            s += " (disabled)"
        if not it.get("inView"):
            s += " (below the fold)"
        lines.append(s)
    hidden = (data.get("total") or 0) - len(items)
    if hidden > 0:
        lines.append(f"... {hidden} more controls not listed; scroll with browser_press PageDown or use browser_read.")
    text = data.get("text") or ""
    if text and text_chars:
        lines.append("Text: " + text[:text_chars] + ("..." if len(text) > text_chars else ""))
    return "\n".join(lines)


class BrowserController:
    """Owns the agent's browser. Safe to call from any thread; starts on first use."""

    def __init__(self, profile_dir: Path, settings: Callable[[], Any],
                 emit: Callable[[dict], None] = lambda e: None):
        self.profile_dir = Path(profile_dir)
        self._settings = settings
        self.emit = emit
        self._jobs: queue.Queue = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._start_lock = threading.Lock()
        self._pw = self._ctx = self._page = None
        self.url = ""  # the active page's URL after the last call
        self.items: dict[int, dict] = {}  # the latest snapshot's controls by ref
        self.channel_used = ""

    # -- threading ----------------------------------------------------------------
    def _call(self, fn: Callable[[], Any], timeout: float = 90.0) -> Any:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._worker, name="browser", daemon=True)
                self._thread.start()
        done, box = threading.Event(), {}
        self._jobs.put((fn, done, box))
        if not done.wait(timeout):
            raise BrowserError("the browser did not answer in time")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _worker(self) -> None:
        while True:
            fn, done, box = self._jobs.get()
            try:
                if fn is None:
                    self._shutdown()
                    return
                box["value"] = fn()
            except BaseException as exc:  # handed back to the caller
                box["error"] = exc
            finally:
                done.set()

    # -- the browser (worker thread only) -------------------------------------------
    def _launch(self) -> None:
        from playwright.sync_api import sync_playwright

        if self._pw is None:
            self._pw = sync_playwright().start()
        s = self._settings()
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.profile_dir.chmod(0o700)  # cookies and logins live here
        base = {"user_data_dir": str(self.profile_dir), "headless": bool(s.headless),
                "args": ["--no-first-run", "--no-default-browser-check"]}
        base.update({"viewport": {"width": 1280, "height": 900}} if s.headless else {"no_viewport": True})
        # Playwright's own Chromium is a separate app; without it, fall back to your Chrome.
        channels = [None, "chrome"] if s.channel == "chromium" else [s.channel]
        errors = []
        for ch in channels:
            try:
                self._ctx = self._pw.chromium.launch_persistent_context(**base, **({"channel": ch} if ch else {}))
                self.channel_used = ch or "chromium"
                break
            except Exception as exc:
                errors.append(f"{ch or 'chromium'}: {str(exc).splitlines()[0][:200]}")
        if self._ctx is None:
            raise BrowserError("could not start a browser (" + "; ".join(errors) + "). Install one with: "
                               "python -m playwright install chromium")
        if s.channel == "chromium" and self.channel_used == "chrome":
            self.emit({"type": "log", "level": "info", "text": (
                "Playwright's Chromium is not installed, so the agent browser is your Google Chrome "
                "with its own profile. For a separate app, run: python -m playwright install chromium")})
        self._ctx.set_default_timeout(10_000)
        self._ctx.on("page", self._adopt)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()

    def _adopt(self, page) -> None:
        """A link opened a new tab or window: work there next."""
        self._page = page

    def _page_now(self):
        if self._ctx is not None:
            try:
                pages = self._ctx.pages
            except Exception:
                pages = None
            if pages is None:  # closed by you, or crashed
                self._ctx = self._page = None
        if self._ctx is None:
            self._launch()
        if self._page is None or self._page.is_closed():
            pages = [p for p in self._ctx.pages if not p.is_closed()]
            self._page = pages[-1] if pages else self._ctx.new_page()
        return self._page

    def _settle(self, page) -> None:
        try:
            page.wait_for_load_state("domcontentloaded", timeout=8000)
        except Exception:
            pass
        time.sleep(0.3)  # let scripts update the page

    def _snap(self, text_chars: int = SNAPSHOT_TEXT) -> str:
        page = self._page_now()
        data = page.evaluate(SNAPSHOT_JS, MAX_ITEMS)
        self.items = {it["ref"]: {"role": it["role"], "name": it.get("name", "")} for it in data["items"]}
        self.url = data.get("url", "")
        return format_snapshot(data, text_chars)

    def _locate(self, ref) -> Any:
        page = self._page_now()
        try:
            n = int(ref)
        except (TypeError, ValueError):
            raise BrowserError("ref must be the [number] of a control in the latest snapshot")
        loc = page.locator(f'[data-lcua-ref="{n}"]')
        if loc.count() == 0:
            raise BrowserError(f"no control [{n}] on the page now. The numbers change after every "
                               "action; use the latest snapshot.")
        return loc.first

    def _shutdown(self) -> None:
        for close in (lambda: self._ctx and self._ctx.close(), lambda: self._pw and self._pw.stop()):
            try:
                close()
            except Exception:
                pass
        self._pw = self._ctx = self._page = None

    # -- actions (any thread) --------------------------------------------------------
    def describe(self, ref) -> Optional[dict]:
        """The control behind a ref in the latest snapshot: {"role", "label"}."""
        try:
            it = self.items.get(int(str(ref).strip().strip("[]")))
        except (TypeError, ValueError):
            return None
        return {"role": it["role"], "label": it["name"]} if it else None

    def _act(self, what: str, fn: Callable[[Any], Optional[str]]) -> str:
        """Run ``fn(page)`` and return what happened plus the new snapshot."""
        def job():
            page = self._page_now()
            try:
                note = fn(page)
            except BrowserError as exc:
                return f"{what} failed: {exc}\n" + self._snap()
            except Exception as exc:
                first = str(exc).splitlines()[0][:200]
                return (f"{what} failed: {first}. Something may cover it or the page changed; "
                        "look at the new snapshot.\n" + self._snap())
            self._settle(self._page_now())
            return (f"{note}\n" if note else "") + self._snap()
        return self._call(job)

    def open(self, url: str, new_tab: bool = False) -> str:
        if "://" not in url and not url.startswith(("about:", "data:")):
            url = "https://" + url

        def go(page):
            if new_tab:
                page = self._ctx.new_page()
                self._page = page
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            return None
        return self._act(f"Opening {url}", go)

    def snapshot(self, wait_for: str = "") -> str:
        def look(page):
            if wait_for:
                try:
                    page.get_by_text(wait_for).first.wait_for(timeout=10_000)
                except Exception:
                    return f"{wait_for!r} did not appear within 10 seconds."
            return None
        return self._act("Snapshot", look)

    def click(self, ref) -> str:
        return self._act(f"Clicking [{ref}]", lambda page: self._locate(ref).click() or None)

    def type(self, ref, text: str, submit: bool = False) -> str:
        def fill(page):
            loc = self._locate(ref)
            try:
                loc.fill(text)
            except Exception:  # not a plain field: click it and type
                loc.click()
                page.keyboard.press("Meta+a")
                page.keyboard.type(text)
            if submit:
                loc.press("Enter")
            return None
        return self._act(f"Typing into [{ref}]", fill)

    def select(self, ref, option: str) -> str:
        def choose(page):
            loc = self._locate(ref)
            try:
                loc.select_option(label=option)
            except Exception:
                loc.select_option(value=option)
            return None
        return self._act(f"Choosing {option!r} in [{ref}]", choose)

    def press(self, keys: str) -> str:
        return self._act(f"Pressing {keys}", lambda page: page.keyboard.press(normalize_keys(keys)) or None)

    def back(self) -> str:
        def go_back(page):
            if page.go_back(wait_until="domcontentloaded") is None:
                return "There is no earlier page in this tab."
            return None
        return self._act("Going back", go_back)

    def read(self, max_chars: int = READ_TEXT) -> str:
        def job():
            page = self._page_now()
            self._settle(page)
            text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            self.url = page.url
            text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
            n = max(500, min(int(max_chars or READ_TEXT), 30_000))
            return (f"Page: {page.title()} - {short_url(page.url)}\n" + text[:n]
                    + (f"\n... ({len(text) - n} more characters)" if len(text) > n else ""))
        return self._call(job)

    def tabs(self, switch_to: Optional[int] = None) -> str:
        def job():
            self._page_now()
            pages = [p for p in self._ctx.pages if not p.is_closed()]
            if switch_to is not None:
                i = int(switch_to)
                if not 1 <= i <= len(pages):
                    return f"No tab {i}; there are {len(pages)}."
                self._page = pages[i - 1]
                self._page.bring_to_front()
                return f"Switched to tab {i}.\n" + self._snap()
            rows = [f"{i}. {p.title() or '(untitled)'} - {short_url(p.url)}" + ("  (current)" if p == self._page else "")
                    for i, p in enumerate(pages, 1)]
            return "Tabs:\n" + "\n".join(rows)
        return self._call(job)

    def close(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            try:
                self._call(None, timeout=20)  # type: ignore[arg-type]
            except Exception:
                pass


def browser_for(profile_dir: Path, settings: Callable[[], Any],
                emit: Callable[[dict], None] = lambda e: None) -> Optional[BrowserController]:
    """A controller when Playwright is installed, else None (the browser tools stay hidden)."""
    return BrowserController(profile_dir, settings, emit) if playwright_available() else None
