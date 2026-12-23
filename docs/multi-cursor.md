# Plan: multi-cursor computer use in localcua

Status: plan, nothing built yet. Written December 2026.

## What "multi-cursor" means here

Two related things, and localcua wants both:

1. **Background work.** The agent acts on an app or website *without taking over your screen*: no
   moving cursor, no stolen keyboard focus, so you keep working while it does.
2. **Several lanes at once.** More than one task runs at the same time, each on its own app, window
   or browser, instead of one after the other.

The idea comes from Cua's talk "Computer-Use 2.0: Agents Just Got Multi-Cursor" (AI Engineer, July
2026). As summarised on a third-party podcast page (not a transcript; product names there look
garbled, and none of it was checked against Cua's code), their driver:
- works on individual windows rather than the whole desktop;
- reads a window's accessibility tree plus a screenshot of it;
- acts through the accessibility tree first, and falls back to a background pixel click;
- uses undocumented macOS APIs to do this without taking over the user's display.

They report a 62% → 80% pass rate on their basic tasks, with 34% fewer tokens, after switching to
it. Their main caveat is that background control behaves differently on each OS.

## Where localcua is today

| Part | Today | Why it blocks parallel or background work |
| --- | --- | --- |
| Input | `CGEventPost` to the system: the real cursor and keyboard | One cursor and one keyboard focus for the whole Mac; you and the agent fight over them |
| Observation | A screenshot of the whole main display | Shows whatever is in front, not the window a lane works in |
| Runs | One `AgentSession.send` at a time (`AppState.run_thread`) | No scheduler |
| Model | One llama-server, `--parallel 2 --kv-unified` (Holo4 plus the fast deciders) | Slots exist, but only one agent uses them |
| Clipboard | `type_text` pastes text over 200 characters through the clipboard | A global resource, which two lanes would clobber |
| Approvals, Esc-Esc stop | One at a time, global | Fine for one lane; needs a lane label for several |

Some of the groundwork is already there:
- **The fast path's accessibility actions.** `ax_press` and `ax_focus` press and focus controls
  without moving the cursor.
- **The agent browser.** Playwright works on pages directly, in a separate profile, and with
  *headless* on it never touches the screen. That is already a true background lane for websites.
- **Per-site memory and scouting** carry over to lanes unchanged.

## The building blocks on macOS

| Need | Option | Notes |
| --- | --- | --- |
| See one window, even behind others | ScreenCaptureKit with a per-window `SCContentFilter` | Needs the Screen Recording permission localcua already asks for. Works for windows hidden behind others, not for minimised ones |
| Press, set and focus without the cursor | Accessibility actions: `AXPress`, setting `AXValue` and `AXFocused`, `AXShowMenu`, `AXIncrement` | Works well in native Cocoa apps (Notes, Mail, Finder, Calendar, System Settings). Partial in Electron and web views |
| Click or type into a background app | `CGEventPostToPid` | Sends events to one process without moving the cursor. Many apps accept clicks this way; keystrokes go to that app's key window, which may not be the field you meant |
| What Cua-style drivers reportedly add | Private SkyLight APIs (focus without raising a window, posting event records) | Undocumented and may break with any macOS update. Opt-in and experimental only |
| Websites | Playwright browser contexts | True parallelism: one context per lane, each with its own cookies, headless or off-screen |
| Full isolation | macOS VMs (Virtualization.framework through Lume or Tart) | A whole desktop per lane. Apple's licence allows two macOS VMs per Mac, and each needs 4–8 GB of RAM, so not realistic next to a 14 GB model on a 24 GB Mac |

## Design: lanes

A **lane** is one agent session bound to one place to work. It has:
- a `Computer` driver;
- an observation source;
- a tool set;
- the resources it claims.

| Lane | Drives | Sees | Claims |
| --- | --- | --- | --- |
| **ForegroundLane** | Today's screen driver | The whole display | The cursor, keyboard and clipboard (at most one such lane) |
| **BrowserLane** | A Playwright context, as a `Computer` (below) | `page.screenshot()` | Nothing global |
| **WindowLane** | One app's window: AX first, then `CGEventPostToPid` | ScreenCaptureKit capture of that window | That app (one lane per app) |
| **VMLane** (later) | A VM's screen | The VM's display | A VM |

A small **scheduler** in `AppState` runs several `AgentSession`s on threads:
- It gives each one a lane, and refuses a claim that is already held: a second foreground lane,
  or an app another lane owns.
- If a lane needs something it can't do in the background (a system dialog, an app that ignores
  accessibility actions), it **queues for the foreground lane** instead of grabbing the screen.

**A Playwright-backed `Computer`** is the cheapest real lane:
- `screenshot()` becomes `page.screenshot()`;
- `click(x, y)` becomes `page.mouse.click`;
- `type_text` becomes `page.keyboard.type`;
- `context()` returns the page's URL and title.

Holo4 then drives a hidden browser with its normal screen tools and the `browser_*` tools, and
nothing reaches your display. Every other part of the loop (memory, skills, scouting, approvals)
works unchanged.

### The model is the bottleneck

Every lane shares one GPU. Measured on a 24 GB M-series Pro Mac with Holo4 35B-A3B IQ3_XXS:

| | Value |
| --- | --- |
| Generation | 77–88 tok/s |
| Prompt reading | ~720 tok/s |
| Model time per step | about 4.7 s |
| Prompt per step | ~1,500 new tokens, mostly the screenshot |

Generation is limited by memory bandwidth, so a mixture-of-experts model batching two or three
sequences should give more total tokens per second, but each lane runs slower. Phase 2 measures
how much.

Context memory is shared: `--kv-unified` pools the context across slots, so two lanes at 32k each
need a 64k pool. That fits for Holo4, whose hybrid attention keeps its context cache small. It
doesn't fit for Inkling, whose context needs ~4.5 GB at 32k on its own.

The fast deciders matter more with several lanes: a replayed or Jev step costs no GPU time.

### Safety and the UI

- **Approvals** carry the lane's name ("Lane 2 · Allow pressing Enter in Terminal?") and queue one
  at a time, so you never answer the wrong one.
- **Stopping:** Esc-Esc stops every lane, and each run card gets its own Stop button.
- **Blocked apps and permissions** apply to every lane. A lane may only touch the apps it claimed.
- **Your activity:** when the user-activity tap (the Esc-Esc listener) sees you using the mouse or
  keyboard, the foreground lane pauses until you've been idle for a few seconds. Background lanes
  keep going.
- **The clipboard** belongs to the foreground lane. Other lanes type with AX `setValue` or Playwright
  instead of pasting.
- **Memory:** episodes are per lane, and knowledge, skills and site guides are shared. SQLite in
  WAL mode already handles writes from several threads.

## Phases

### Phase 1: one background browser lane

The deliverable is a task that runs entirely in a hidden Playwright browser while you keep using
the Mac.
- Add a Playwright-backed `Computer` (`localcua/computer/playwright.py`).
- Add a "browser lane" mode for `AgentSession`: screen tools act on the page, observations come
  from `page.screenshot()`, and the fast path reads the page's controls instead of the frontmost
  app's.
- In the chat, start a task "in the background browser" from a toggle next to Send.

**Accept when:** a research task (open, search, read, answer) finishes while you type in another
app, and no event is posted to the screen. Check that with a test `Computer` that fails on any
`CGEventPost`.

### Phase 2: two lanes at once

The deliverable is one foreground lane plus one browser lane, running different tasks at the same
time.
- Add the scheduler, the resource claims, per-lane run cards and the approval queue.
- Give llama-server three slots: two lanes plus the fast deciders.
- Benchmark one, two and three lanes on the 24 GB Mac: tokens per second per lane, total
  throughput, and wall-clock time against running the same tasks one after another.

**Accept when:** two tasks finish faster together than in sequence, and neither touches the
other's app.

### Phase 3: window lanes for native apps

The deliverable is the agent working in Notes, Mail, Calendar or Finder windows in the background.
- Observe one window: a ScreenCaptureKit capture plus that app's accessibility tree, as the fast
  path already reads it.
- Act with accessibility first, then `CGEventPostToPid` clicks, then hand the step to the
  foreground lane.
- Probe each app once: does `AXPress` work, does typing through `CGEventPostToPid` land in the
  right field? Store the result as a site-guide-style memory, so later lanes know what works.

**Accept when:** "file these three emails while I write in Pages" works in Mail without the cursor
moving.

### Phase 4 (optional): VM lanes

Full desktop isolation with Lume or Tart. This needs 32–64 GB of RAM, and a model server reachable
from the VM.

## Risks and open questions

- **Keyboard focus is global.** Background typing must go through AX `setValue`, Playwright or
  `CGEventPostToPid`, and each has gaps; text fields in web views often ignore `setValue`.
- **Sheets, modal dialogs and permission prompts** take focus. Route them to the foreground lane
  and pause the lane that caused them.
- **Electron and Catalyst apps** expose partial accessibility trees, so they may never work as
  window lanes.
- **Private APIs** (the SkyLight route) are what make "really background" clicks reliable in some
  apps, at the price of breaking on OS updates. Keep them behind an experimental setting.
- **GPU contention** may make two lanes barely faster than one on a 24 GB Mac. Phase 2's benchmark
  decides whether Phase 3 is worth it on this hardware.
- **People confusion:** several approval prompts and run cards at once. Label everything by lane.

## First steps in this codebase

1. `localcua/computer/playwright.py`: a `Computer` over a Playwright page, reusing
   `localcua/browser.py`'s worker thread.
2. `AgentSession(lane=...)`: the observation source and fast path come from the lane.
3. `localcua/web/lanes.py`: the scheduler, claims and approval queue; then per-lane run cards in
   `app.js`.
4. A `bench` mode that runs N copies of one task, for the Phase 2 measurements.
