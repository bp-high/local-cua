<div align="center">

# localcua

**A computer-use agent that runs entirely on your Mac.**

Tell it what you want done. It looks at your screen, clicks, types, browses and writes documents
for you, using an open model on your own hardware. It also gets better at your apps the more
you use it.

[![Latest release](https://img.shields.io/github/v/release/bp-high/local-cua?label=release)](https://github.com/bp-high/local-cua/releases/latest)
[![Tests](https://github.com/bp-high/local-cua/actions/workflows/ci.yml/badge.svg)](https://github.com/bp-high/local-cua/actions/workflows/ci.yml)
[![macOS](https://img.shields.io/badge/macOS-Apple%20silicon-black?logo=apple)](#requirements)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)](#requirements)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Runs locally](https://img.shields.io/badge/runs-100%25%20locally-6f42c1)](#privacy-and-safety)

[Quick start](#quick-start) · [Examples](#what-can-it-do) · [Screenshots](#screenshots) ·
[How it works](#how-it-works) · [Models](#choosing-a-model) · [Safety](#privacy-and-safety) · [FAQ](#faq)

![The localcua chat: a task, the steps the agent took, and its answer](docs/images/chat.png)

</div>

## Why localcua?

- **Private by default.** The model runs on your Mac with llama.cpp or MLX. Nothing leaves the
  machine unless you turn on an online helper.
- **Learns how you work.** Successful runs become playbooks, your 👍 and 👎 decide which memories
  stick, and your corrections become lessons. It even scouts a new website before working on it.
- **Fast where it can be.** Cheap "fast deciders" take routine steps without calling the big model,
  and the model handles everything uncertain or consequential.
- **You stay in charge.** Every capability is *allow*, *ask* or *deny*. Risky steps wait for your
  OK, some apps can be made off-limits, and pressing Esc twice stops the agent instantly.
- **More than mouse and keyboard.** It has its own browser that reads web pages directly, and it
  can write real Word, PowerPoint and Excel files.

## Quick start

### Requirements

- A Mac with Apple silicon (M1 or later) and macOS 13 or newer. 24 GB of memory or more is
  recommended (see [Choosing a model](#choosing-a-model)).
- [Homebrew](https://brew.sh). The installer uses it for llama.cpp and, if needed, Python.
- About 15–20 GB of free disk space for a model.

### 1. Install

**Download (easiest).** Get `localcua-<version>-macos.dmg` from the
[latest release](https://github.com/bp-high/local-cua/releases/latest), open it, and double-click
**Install localcua**. If macOS says it can't be opened, right-click it, choose **Open**, then
**Open** again.

**Or in Terminal, in one line:**

```bash
curl -fsSL https://github.com/bp-high/local-cua/releases/latest/download/install.sh | bash
```

Either way, the installer:
- installs llama.cpp with Homebrew if it is missing;
- checks the download against its published SHA-256;
- installs localcua into its own Python environment;
- adds a **localcua** app to `~/Applications` and a `localcua` command to `~/.local/bin`.

Add `--with-chromium` (after `bash -s --`) to also download a separate browser for the agent.

<details>
<summary><b>Or install from source</b></summary>

```bash
git clone https://github.com/bp-high/local-cua.git
cd local-cua
./scripts/install.sh            # llama.cpp via Homebrew, plus a Python environment in .venv
source .venv/bin/activate
```
</details>

### 2. Open the app

Open **localcua** from `~/Applications` or Spotlight, or run:

```bash
localcua app --window           # its own window; or just `localcua` for a browser tab
```

### 3. Set it up (about 5 minutes, plus the download)

1. **Model tab:** pick a model and press *Download* on the build marked **Best fit**. Downloads
   resume if they are interrupted.
2. **Permissions tab:** grant *Screen Recording* and *Accessibility* to the app that runs localcua
   (Terminal, iTerm or the localcua window), then restart it.
3. **Chat tab:** ask for something, for example *"Open Notes and make a note called Groceries with
   eggs, milk and bread."*

> [!TIP]
> To stop the agent at any time, press **Esc twice**, push the mouse into the **top-left corner**
> of the screen, or click **Stop**.

## What can it do?

Ask in plain language, the way you would ask a person at your desk. Some tasks to try:

| | Try asking |
| --- | --- |
| 📝 **Everyday apps** | *"Open Notes and make a note called Groceries with eggs, milk and bread."* |
| ⚙️ **Settings** | *"Turn on Dark Mode and make the Dock smaller."* |
| 📁 **Files** | *"Move the screenshots on my Desktop into a new folder called Screenshots."* |
| 🌐 **The web** | *"Find tomorrow's weather in Lisbon and tell me if I need an umbrella."* |
| 🔎 **Research** | *"Compare the three most popular note-taking apps by price and platforms."* |
| 📊 **Spreadsheets** | *"Make a spreadsheet budget for a weekend trip with travel, hotel and food, and a total."* |
| 🖼️ **Slides** | *"Make a 5-slide deck explaining how photosynthesis works, for a school class."* |
| 📄 **Documents** | *"Read the Wikipedia article on wind power and write a one-page Word summary."* |
| ✉️ **With a check-in** | *"Draft an email to Sam saying I'll be 10 minutes late. Show me before sending."* |

From the terminal, without opening the app:

```bash
localcua run "Turn on Dark Mode"
localcua run --thinking "Find tomorrow's weather in Lisbon"   # also shows the model's reasoning
```

**Tips for good results**
- Name the app or website if you have one in mind: *"in Safari"*, *"on wikipedia.org"*.
- Say what "done" looks like: *"…and save it as trip-budget.xlsx"*.
- Write standing preferences once in *Skills & instructions* (for example *"Prefer Safari for web
  tasks"*) instead of repeating them.
- Rate runs 👍 or 👎. That is how the agent learns which of its memories to keep using.

## Screenshots

| | |
| --- | --- |
| ![Model tab](docs/images/model.png) **Model:** every build of every model, with a badge for whether it fits your Mac. | ![Permissions tab](docs/images/permissions.png) **Permissions:** allow, ask or deny each capability. |
| ![Memory tab](docs/images/memory.png) **Memory:** what the agent learned, which you can edit, pin or forget. | ![Skills tab](docs/images/skills.png) **Skills & instructions:** teach it your own procedures. |

The screenshots come from a demo run on a simulated screen (`python scripts/readme_screenshots.py`).

## How it works

```mermaid
flowchart LR
    You([You]) -- a task --> Chat[Chat<br/>app or CLI]
    Chat --> Loop{{Agent loop}}
    Loop -- "screenshot, memory, skills" --> Model[Holo4<br/>llama.cpp or MLX]
    Model -- "the next action" --> Loop
    Loop -. routine steps .-> Fast[Fast deciders<br/>replay · local · Jev]
    Loop --> Mac[Your Mac<br/>mouse, keyboard, apps]
    Loop --> Web[Its own browser<br/>Playwright]
    Loop --> Docs[Word · PowerPoint · Excel]
    Loop <--> Mem[(Memory)]
    Loop -. risky steps .-> OK[Your approval]
```

1. Each step, the agent takes a screenshot and sends it to the model with your task, its memory of
   the app or website on screen, and any matching skills.
2. The model replies with one action, such as *click*, *type*, *open this page* or *write this
   spreadsheet*. If you set that kind of action to *ask*, the agent waits for your OK.
3. The action runs and the agent checks the next screenshot. It repeats until the model gives its
   answer.
4. After a successful run it writes down what worked, so the next similar task is faster.

The loop follows the conventions [Holo4](https://hcompany.ai/newsroom/holo4) was trained on:
- screenshots wrapped in `<observation>` tags, with the last 3 kept in context;
- function calling, with coordinates from 0 to 1000 mapped to Retina screen points;
- reasoning streamed live but never replayed into the history;
- an `answer` tool that ends the task.

## Choosing a model

| Model | Best for | License |
| --- | --- | --- |
| **Holo4 35B-A3B** ⭐ | Start here. Fast: a mixture of experts with 3B active parameters per token. OSWorld 80.8%. | Apache 2.0 |
| **Holo4 27B** | Long, multi-app tasks. Stronger (OSWorld 85.2%) but several times slower per step. | CC BY-NC 4.0 (non-commercial) |
| **Qwen3.8 27B** | The open base model of Holo4 27B. Same tool format, not tuned for this harness, and the widest choice of builds. | Apache 2.0 |
| **Inkling 2 Mini** (optional) | Experimenting. A general multimodal model (26.4B total, 3.4B active) that isn't trained for computer use. | Apache 2.0 |

The **Model** tab lists every GGUF and MLX build their publishers offer (official, Unsloth,
bartowski, mradermacher, ggml-org, LM Studio, mlx-community), with the download size, the memory
each needs, and a *fits* / *raise limit* / *too large* badge for your Mac.

### What fits in how much memory

macOS lets the GPU use about two thirds of unified memory by default. The app can raise that
until the next restart (it asks for your password), leaving about 5 GB for macOS and your apps.
These are the best builds at 3 or more bits per weight:

| Mac memory | Holo4 35B-A3B | Holo4 27B | Qwen3.8 27B |
| --- | --- | --- | --- |
| **16 GB** | too large | too large | too large |
| **24 GB** | IQ3_XXS (limit raised) | Q4_K_S (raised) or IQ3_M | IQ4_XS (raised) or UD-Q3_K_XL |
| **32 GB** | Q5_K_S or MLX 4-bit (raised), or Q3_K_L | Q6_K (raised) or Q4_K_M | Q6_K (raised) or UD-Q4_K_XL |
| **48 GB+** | Q8_0 or MLX 8-bit (raised on 48 GB), or Q6_K_L | Q8_0 or MLX 8-bit | UD-Q8_K_XL or MLX 8-bit |

On 16 GB, run the model on another machine and point localcua at it with *Settings → External
server base URL*.

**Speed.** On a 24 GB M-series Pro Mac, Holo4 35B-A3B (IQ3_XXS) generates about 80 tokens per
second and takes about 4–5 seconds of model time per step. Most of each step goes to reading the
new screenshot, not to writing the answer.

<details>
<summary><b>GGUF or MLX? Benchmarking, deleting builds, and Inkling 2 Mini setup</b></summary>

**GGUF or MLX?** On M5 chips, MLX uses the GPU's Neural Accelerators for matrix multiplication,
which mostly speeds up reading the prompt. A computer-use agent reads a new 1,000–1,500-token
screenshot every step, so MLX may be faster there. To measure it, download one build of each,
select each in turn, and press **Benchmark** on the Model tab (or run `localcua bench`). It times
real agent steps and keeps a side-by-side table. MLX needs mlx-vlm (`pip install 'localcua[mlx]'`),
which the app starts bound to 127.0.0.1.

**Deleting.** *Downloaded models* on the Model tab (or `localcua downloads --delete N`) removes a
build's files, and its vision encoder unless another build still uses it.

**Reusing files.** Model files you already keep in `~/models` or the Hugging Face cache, with the
same name and size, are hard-linked instead of downloaded again.

**Inkling 2 Mini** needs Unsloth's llama.cpp build, because its GGUFs use a looped layout that
standard llama.cpp cannot load. localcua looks for `~/models/llama-unsloth/llama.cpp/llama-server`,
then for the server binary set in Settings. Its context needs about 4.5 GB on top of the weights at
32k (Holo4's needs about 1.5 GB), so on 24 GB only the smaller UD-IQ3_XXS should fit with screenshots.
In a side-by-side screenshot test on a 24 GB Mac, Holo4 35B-A3B was about 3× faster and clicked
accurately without extra prompting.

</details>

## Privacy and safety

**What the agent may do.** Each capability has a default you can change on the Permissions tab:

| Capability | Default |
| --- | --- |
| See the screen and control the mouse and keyboard | allow |
| Open apps and URLs | allow |
| Use its own browser (Playwright) | allow |
| Run shell commands | ask |
| Run commands typed into a terminal (pressing Enter there) | ask |
| Run AppleScript | ask |
| Read files in allowed folders (`~/Desktop`, `~/Documents`, `~/Downloads`) | allow |
| Write files in allowed folders | ask |

- **Ask** pauses the agent and shows *Allow* / *Deny* in the chat, with a notification.
- **Supervised mode** asks before every single action.
- **Blocked apps** (Keychain Access, Passwords, 1Password and Bitwarden by default) are never shown
  to the model, and nothing on them is clicked.
- **Terminals:** the agent may type into one, but pressing Enter there (which runs the command)
  needs the terminal permission. That covers terminal apps, editor terminal panels, line breaks in
  typed text, and ctrl+m / ctrl+j.

**What stays on your Mac.** Everything, unless you opt in to one of these:
- **Jev** as a fast decider sends control labels, and optionally visible text, to TypeSafe. Blocked
  apps are never sent.
- **A remote model server** gets the screenshots.
- **Scouting** fetches a website's public `robots.txt` and `sitemap.xml`, without cookies. You can
  turn that off.

The app listens on 127.0.0.1 only and rejects requests from other websites. Screenshots are not
saved to disk unless you turn that on.

## Learning and memory

Everything lives in `~/.localcua/memory.db`, and you can edit it on the **Memory** tab.

| What | Where it comes from |
| --- | --- |
| **Playbooks** | After a successful run, the model reviews it and writes down the general procedure. |
| **Facts** | The agent's `remember` tool, its reviews of runs, or you. |
| **Lessons** | Your 👎 corrections, word for word. They rank first. |
| **Replays** | The exact steps of a run that worked, so a repeat request can be fast-forwarded. |
| **Site guides** | Scouting a website the first time a task reaches it (below). |

Memories are recalled at the start of a task and again the moment the agent arrives in an app or
on a site it knows. A 👍 credits every memory the run used and a 👎 blames them, and memories that
keep failing stop being recalled.

**Scouting a new website.** The first time a task reaches a site memory knows nothing about, the
agent can look around first:
1. It reads the site's sitemap.
2. It explores menus, links and search for up to 12 read-only actions.
3. It writes rules for the site, which are saved as a site guide.
4. It goes back to the page it started on and does the task.

Scouting never signs in, submits, buys, posts, downloads or accepts anything. Choose *ask* (the
default), *auto* or *off* in Settings.

## Skills and instructions

- **Instructions** (`~/.localcua/instructions.md`) apply to every task, for example *"Never send an
  email without showing me the draft."*
- **Skills** (`~/.localcua/skills/*.md`) are procedures with a trigger:

```markdown
---
name: expense-report
description: Use when the task is filing an expense report.
apps: Safari, Google Chrome
sites: expenses.example.com
---
1. Open https://expenses.example.com and choose Expenses > New Report.
2. ...
```

A skill loads by itself when its apps or sites are on screen, or when its description matches the
task. A `tools:` line limits it to when those tools are available. Starter skills cover web browsing,
forms, research, files and Office documents. Edit them on the **Skills & instructions** tab.

## Add-ons

### Its own browser (Playwright)

The agent gets a separate browser window with its own profile in `~/.localcua/browser`, so it
never sees your normal browser's tabs, history or logins. Instead of hunting for pixels, it reads
each page's controls as a numbered list and acts on them by number:

```
Page: Shop - https://shop.example/
[1] link "Docs"
[2] searchbox "Search products" = ""
[3] combobox "Size" = "42" (options: 41, 42, 43)
```

That is faster and more reliable for small models. In *Settings → Agent browser* you can hide its
window, so it can work on a site while you use the screen. The installer includes it. Optionally,
run `python -m playwright install chromium` to give it a separate browser app (otherwise it uses
your installed Chrome with its own profile).

### Word, PowerPoint and Excel

The agent writes real files with tools, rather than by typing into Office:

| | |
| --- | --- |
| **Create** | Word documents from Markdown; 16:9 decks with content, section, two-column and table slides; workbooks with formulas and number formats |
| **Templates** | Fill your own Word, PowerPoint and Excel templates (the tools check that text fits), or rebuild a deck on another design |
| **Read and edit** | Read any `.docx`, `.pptx` or `.xlsx` as text; edit or translate a deck's words while keeping its design |

New files go to `~/Documents/localcua`, and saving asks first. Each file appears in the chat with a
*Show in Finder* button. The tools are offered when a task mentions documents.

<details>
<summary><b>Fast deciders and writing your own</b></summary>

Most steps are small decisions: which button next, or which field to type into. localcua reads the
frontmost app's controls through the macOS Accessibility API and asks cheap deciders first:

| Decider | Cost per step | What it does |
| --- | --- | --- |
| `replay` (on by default) | no model call | Fast-forwards through a run that worked before, control by control. |
| `local` | one short text call | The local model picks an operation and a control, with confidence from token probabilities. |
| `jev` | one online call | [TypeSafe Jev](https://docs.typesafe.ai/introduction) returns typed choices with calibrated confidence. |
| `plugin:pkg.mod:Class` | yours | Anything you write. |

The model takes the step instead whenever:
- no decider is confident;
- the target looks consequential (Send, Delete, Buy, and so on);
- Enter would be pressed outside a search field;
- you require approvals;
- or several fast steps have run in a row, when the model checks in.

Fast steps show a ⚡ badge in the chat.

```python
# my_deciders.py
from localcua.decide.base import Decision, DecisionRequest


class MyDecider:
    def __init__(self, config: dict):
        self.name = config.get("name", "my-decider")

    def decide(self, req: DecisionRequest) -> Decision | None:
        # req.goal, req.observation.elements (index, role, label, value), req.history
        return None  # no opinion: the next decider, or the model, decides
```

Add `plugin:my_deciders:MyDecider` to the chain in Settings. Its operations are `CLICK`,
`TYPE_TEXT`, `PRESS_ENTER`, `SCROLL_DOWN`, `SCROLL_UP`, `WAIT`, `DONE` and `ESCALATE`. Deciders only
propose; the safety rules still apply.

</details>

## Command line

```
localcua [app]          open the app (--window: its own window; --fake: a simulated screen)
localcua run "task"     run one task in the terminal (--thinking shows the model's reasoning)
localcua setup          choose and download a model in the terminal
localcua models         every build of each model and whether it fits (--all, --backend mlx)
localcua downloads      downloaded builds and disk use (--delete N removes one)
localcua bench          time real agent steps on the selected build
localcua server         run the model server in the foreground
localcua doctor         check llama.cpp, the model files, memory and macOS permissions
```

Settings, memory, skills and models live in `~/.localcua/`. Set `LOCALCUA_HOME` to move them. To use
LM Studio, vLLM or a server on another machine, set *External server base URL* in Settings.

## FAQ

<details>
<summary><b>The agent clicked the wrong thing. What can I do?</b></summary>

Press Esc twice to stop it, then rate the run 👎 and say what should have happened. Your
correction becomes a lesson it reads next time. A larger build, Holo4 27B, or a skill for the app
also helps.
</details>

<details>
<summary><b>It says macOS permissions are missing.</b></summary>

Open the **Permissions** tab and use the *Grant* buttons. The permissions belong to the app that
runs localcua: Terminal, iTerm, your editor's terminal, or the localcua window. Restart that app
afterwards. `localcua doctor` shows what is missing.
</details>

<details>
<summary><b>The model doesn't fit, or it is slow.</b></summary>

Use the build marked **Best fit** on the Model tab, and press *Let the GPU use … GB* if it says
*raise limit*. Close memory-hungry apps while the agent works. See
[What fits in how much memory](#what-fits-in-how-much-memory).
</details>

<details>
<summary><b>Can it run without taking over my screen?</b></summary>

Web tasks can: hide the agent browser's window in *Settings → Agent browser*. Running tasks fully
in the background is planned; see [docs/multi-cursor.md](docs/multi-cursor.md).
</details>

<details>
<summary><b>How do I update or uninstall?</b></summary>

To update, install a newer release the same way. It replaces the old one and keeps your settings.
To uninstall:

```bash
curl -fsSL https://github.com/bp-high/local-cua/releases/latest/download/install.sh | bash -s -- --uninstall
```

That removes the app, the command and its Python environment. Your settings, memory, chats and
models stay in `~/.localcua` until you delete that folder. Models can be large, so check *Model →
Downloaded models* first.
</details>

<details>
<summary><b>Does anything leave my Mac?</b></summary>

Not by default. See [What stays on your Mac](#privacy-and-safety).
</details>

## Development

```bash
pip install -e ".[dev,browser,office]"
pytest                             # offline: macOS input and the model are replaced by fakes
localcua app --fake                # the whole app against a simulated screen
python scripts/readme_screenshots.py   # regenerate the screenshots in this README
```

| Folder | What's inside |
| --- | --- |
| `localcua/agent` | The loop, prompts, tools, scouting and the model client |
| `localcua/computer` | The macOS driver (Quartz events, screen capture, Accessibility) and the simulated screen |
| `localcua/browser.py` | The agent's Playwright browser |
| `localcua/office` | Word, PowerPoint and Excel tools |
| `localcua/memory` | Memory, skills and learning |
| `localcua/decide` | The fast deciders and their router |
| `localcua/models` | The model catalog, downloads and model servers |
| `localcua/web` | The app and its UI |

### Releasing

```bash
scripts/release.sh 0.2.0 --push       # set the version, test, commit, tag v0.2.0 and push
```

Pushing a `v*` tag starts the [Release workflow](.github/workflows/release.yml) on an
Apple-silicon runner. It checks that the tag matches `localcua/__init__.py` and runs the tests. It
builds the package, the disk image and the one-line installer (`scripts/build_release.sh`), and
installs from the disk image to check it. Then it publishes a GitHub Release with the files and
their `SHA256SUMS`. Run `scripts/build_release.sh --check` locally to try the same build, or run the
workflow by hand from the Actions tab to build and check without publishing.

Contributions are welcome: open an issue to discuss a change, keep pull requests focused, and add
tests for new behaviour.

## Acknowledgements

localcua builds on [Holo4](https://hcompany.ai/newsroom/holo4) by H Company,
[llama.cpp](https://github.com/ggml-org/llama.cpp), [mlx-vlm](https://github.com/Blaizzy/mlx-vlm),
[Playwright](https://playwright.dev), [python-docx](https://github.com/python-openxml/python-docx),
[python-pptx](https://github.com/scanny/python-pptx), [openpyxl](https://openpyxl.readthedocs.io),
and the GGUF and MLX builds published by Unsloth, bartowski, mradermacher, ggml-org, LM Studio and
the mlx-community.

## License

[MIT](LICENSE)
