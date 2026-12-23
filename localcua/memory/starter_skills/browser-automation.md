---
name: browser-automation
description: Use for any task on a website: opening pages, clicking links and buttons, searching, reading, filling in forms.
apps: Google Chrome for Testing, Chromium
sites: 
always: true
enabled: true
tools: browser_open, browser_click, browser_type
---

Work on websites in your own browser with the browser_* tools. Each tool answers with a list like:
  [3] searchbox "Search products" = ""
  [4] button "Go"
Act by number: browser_click ref=4, or browser_type ref=3 text="red shoes" submit=true.

Every step:
1. Look at the newest list. Find the control by its role and name, not by where it was before.
2. Do one action with its [number].
3. Read the list that comes back and check the page changed the way you expected: a new title or URL, the value you typed, a [x] on a checkbox. If it did not, try another way. Never repeat the same failing action more than twice.

Getting around:
- When you know the address, browser_open it, e.g. https://www.google.com/search?q=your+words. It is faster than clicking through menus.
- A control marked (below the fold) is further down the page, and browser_click still works on it. If what you need is not in the list at all, browser_press PageDown, then look again.
- To find facts, prices or an article's text, use browser_read instead of scrolling.
- If a link opened a new tab, you are already on it. browser_tabs lists the tabs; switch_to=1 goes back to the first.
- If the page is still loading, call browser_snapshot with wait_for set to text you expect to see.
- Cookie banner or pop-up: click its close, "reject" or "necessary only" button, then carry on. Do not accept on the user's behalf.

When the list cannot do it (a drawing canvas, drag and drop, a system file dialog), use the screen tools on the screenshot instead.

Stop and use ask_user when the site asks for a login, password, one-time code or payment details, when a captcha appears, or when the next click would buy, book, send, post or delete something the user did not clearly ask for.
