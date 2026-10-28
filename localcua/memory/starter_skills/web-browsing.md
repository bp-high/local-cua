---
name: web-browsing
description: Use when the task involves navigating websites in a web browser.
apps: Safari, Google Chrome, Arc, Brave Browser, Microsoft Edge, Firefox
sites: 
always: false
enabled: true
---

- To go to a site, press cmd+l to focus the address bar, type the URL, then press Enter. A full URL is faster and more reliable than clicking through menus.
- To search the web without clicking a search box, open https://www.google.com/search?q=your+query directly.
- New tab: cmd+t. Close tab: cmd+w. Back: cmd+[. Forward: cmd+]. Reload: cmd+r.
- To find text on a long page, press cmd+f and type the text instead of scrolling.
- After navigation, wait for the page to finish loading before acting; if the screenshot shows a spinner or blank page, call wait.
- Dismiss cookie banners and pop-ups before interacting with the page behind them.
- Never type passwords or payment details yourself. Ask the user to sign in, then continue.
