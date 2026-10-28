# localcua

A computer-use agent that runs entirely on your Mac, powered by H Company's
[Holo4](https://hcompany.ai/newsroom/holo4) models. You chat with it; it sees your
screen, clicks and types with the permissions you grant, and gets better at *your*
apps and websites the more you use it.

* **Two models, one download.** Pick [Holo4 35B-A3B](https://huggingface.co/Hcompany/Holo4-35B-A3B)
  (fast MoE, Apache 2.0) or [Holo4 27B](https://huggingface.co/Hcompany/Holo4-27B) (stronger, slower,
  non-commercial). The app picks the largest build that fits your Mac's memory and serves it with
  llama.cpp on Metal.
* **Learns as you go.** Every run is logged per app and site. Successful runs become playbooks and
  facts; your 👍/👎 decide which memories keep being used; your corrections become lessons; and the
  agent recalls what it knows the moment it lands in an app or site.
* **Fast decisions.** Cheap "System 1" deciders (replay, a local text-only choice, TypeSafe's Jev, or
  your own plugin) take routine steps without a screenshot or a Holo4 call. Holo4 handles anything
  uncertain or consequential.
* **Your rules.** Always-on instructions, skills you write in Markdown, per-capability permissions
  (allow / ask / deny), blocked apps, and three ways to stop it instantly.

## Quick start

```bash
git clone https://github.com/bp-high/local-cua.git && cd local-cua
./scripts/install.sh          # Homebrew llama.cpp + a Python venv
source .venv/bin/activate
localcua app --window         # or just `localcua` to open it in the browser
```

In the app:

1. **Model** — choose Holo4 35B-A3B or Holo4 27B and a build. Downloads resume if interrupted.
   (`localcua setup` does the same in the terminal.)
2. **Permissions** — grant *Screen Recording* and *Accessibility* to the app that runs localcua
   (Terminal, iTerm, or the localcua window), then restart it. Optional: *Automation* (lets it read the
   browser URL so it learns per site) and *Input Monitoring* (the Esc-Esc kill switch).
3. **Chat** — ask for something: *"Open Notes and make a note called Groceries with eggs and milk."*

Stop the agent at any time: press **Esc twice**, slam the mouse into the **top-left corner**, or press
**Stop**.

## Which model on a 24 GB MacBook Pro (M5 Pro)

macOS lets the GPU wire about two thirds of unified memory by default (~16 GB on a 24 GB Mac). The app
can raise that until the next restart (`sysctl iogpu.wired_limit_mb`, it asks for your password),
leaving ~5 GB for macOS and your apps. The sizes below include the vision encoder and ~1.5 GB of
runtime overhead at a 32k context:

| Model | Build | File | Needs | On a 24 GB Mac |
| --- | --- | ---: | ---: | --- |
| Holo4 35B-A3B | IQ3_XXS | 13.6 GB | ~16.0 GB | fits with the default limit |
| Holo4 35B-A3B | **IQ3_M** | 15.4 GB | ~17.8 GB | **recommended**, after raising the limit |
| Holo4 35B-A3B | Q4_K_M (official) | 21.3 GB | ~23.7 GB | too large (needs 32 GB+) |
| Holo4 27B | IQ3_M | 12.6 GB | ~15.0 GB | fits with the default limit |
| Holo4 27B | **IQ4_XS** | 15.1 GB | ~17.5 GB | **recommended**, after raising the limit |
| Holo4 27B | Q4_K_M (official) | 16.9 GB | ~19.3 GB | too tight |

The IQ builds are imatrix quantizations by [mradermacher](https://huggingface.co/mradermacher); the
Q4_K_M builds and the vision encoders are H Company's own GGUFs. 35B-A3B activates only 3B parameters
per token, so each step is much faster than on the dense 27B; start there. Holo4 27B is licensed
CC BY-NC 4.0 (non-commercial use only).

## How the agent works

The loop follows the conventions Holo4 was trained on
([H Company: core concepts](https://hub.hcompany.ai/models-api/build-an-agent/core-concepts.md)):

* one screenshot per step, sent as a user message wrapped in `<observation>` tags, with at most the
  last 3 screenshots in context (evicted two at a time so llama.cpp can reuse its prompt cache);
* OpenAI-style tools with `tool_choice="required"`; coordinates are integers in `[0, 1000]` mapped back
  to screen points (Retina-safe);
* thinking on (`reasoning_effort: medium` on 27B), reasoning streamed to the UI but never replayed into
  history;
* the task ends when the model calls `answer`.

Tools: `click`, `double_click`, `right_click`, `hover`, `drag`, `type`, `press_keys`, `scroll`, `wait`,
`open_app`, `open_url`, `run_shell`, `run_applescript`, `read_file`, `list_dir`, `write_file`,
`ask_user`, `remember`, `load_skill`, `answer`. Tools for capabilities you deny are never offered to
the model.

## Learning

Everything lives in `~/.localcua/memory.db` and is editable on the **Memory** tab.

| What | Where it comes from | When it is used |
| --- | --- | --- |
| **Playbooks** | After a successful run, Holo4 reviews a text transcript and writes the general procedure | Recalled for similar tasks, and on arriving in the app/site |
| **Facts** | The agent's `remember` tool, reflection, or you | Same |
| **Lessons** | Your 👎 correction (stored verbatim), or reflection on mistakes | Same; lessons rank first |
| **Replays** | The exact steps of a successful run, by control | Fast-forwarding a repeat request (below) |

Recall happens twice: in the system prompt at the start of a task (pinned items, keyword search over
the task, the current app/site), and **on arrival**: when the agent switches to an app or website it
has memories of, they are added to that step's tool result. A 👍 credits every memory the run used;
👎 blames them. Memories that keep failing stop being recalled, and a playbook distilled from a run
you rejected is disabled.

## Skills and instructions

* `~/.localcua/instructions.md` — always-on rules ("Prefer Chrome", "Never send without showing me the
  draft").
* `~/.localcua/skills/*.md` — procedures with a trigger:

```markdown
---
name: expense-report
description: Use when the task is filing an expense report in Concur.
apps: Google Chrome, Safari
sites: concur.com
always: false
---
1. Open https://www.concursolutions.com and choose Expenses > New Report.
2. ...
```

A skill loads automatically when its `apps`/`sites` match the screen or its name/description match the
task; the rest are listed so the model can call `load_skill`. Edit both on the **Skills** tab.

## Fast decisions (System 1 → Holo4)

Most steps are small decisions: which button next, which field to type into. Asking a 35B vision model
with a screenshot and a reasoning trace is an expensive way to make them. localcua reads the frontmost
app's controls through the macOS Accessibility API (role, label, value, position, as a numbered table)
and asks a chain of cheap deciders first:

| Decider | Cost per step | What it does |
| --- | --- | --- |
| `replay` (on by default) | no model call | Fast-forwards through a run that worked before, finding each control by role and label. A missing or ambiguous control stops the replay. |
| `local` | one short text-only call | The local model (Holo4 itself, or a smaller model on another port) picks an operation and a listed control under a JSON schema; confidence comes from token logprobs. |
| `jev` | one hosted call | [TypeSafe Jev](https://docs.typesafe.ai/introduction), a "System One" decision model, answers an operation question plus speculative target questions in one request (the pattern from browser-use's [jev-ultrafast](https://github.com/browser-use/jev-ultrafast)), with calibrated confidence. |
| `plugin:pkg.mod:Class` | yours | Anything you write (see below). |

The first decision that clears its threshold runs without a screenshot or a Holo4 call. Holo4 takes the
step instead when: no decider is confident; one says `DONE` or `ESCALATE`; the target is consequential
(Send, Delete, Buy, Confirm, Post, ...); Enter would be pressed outside a search or address field (it
sends messages in chat apps); there is no text for a field; you require approvals for screen actions;
or several fast steps have run in a row (Holo4 then checks in with a screenshot). Fast steps appear in
Holo4's history as normal tool calls marked `[fast path: ...]`, so it picks up seamlessly. The chat
shows a ⚡ badge on each, and **Settings → Fast decisions** shows how often each decider acted.

**Replays** generalize carefully. An unrated replay runs only for the identical request. Once you rate
a run 👍, the request becomes a template whose slots are the text it typed. *"Create a note called
Groceries"* then replays for *"Create a note called Errands"* (typing *Errands*), but never for
*"Delete the note called Groceries"*. Shell commands, AppleScript, file writes, drags and questions to
you are never replayed.

**Jev is hosted.** With `jev` in the chain, control labels and (optionally) visible text from the
frontmost app are sent to TypeSafe. Blocked apps are never sent. Add your key in Settings or as
`TYPESAFE_API_KEY`.

### Writing a decider plugin

```python
# my_deciders.py, importable from where you run localcua
from localcua.decide.base import Decision, DecisionRequest


class WorldModelScorer:
    def __init__(self, config: dict):
        self.name = config.get("name", "world-model")
        self.url = config.get("url", "http://127.0.0.1:9000/score")

    def decide(self, req: DecisionRequest) -> Decision | None:
        # req.goal, req.observation.elements (index, role, label, value, ops, frame),
        # req.observation.text, req.history, req.hints
        best = ...  # your model: pick an element, estimate confidence
        if best is None:
            return None  # no opinion: the next decider (or Holo4) decides
        return Decision("CLICK", target=best.index, confidence=0.9)
```

Add `plugin:my_deciders:WorldModelScorer` to the chain on the Settings tab. Per-plugin config goes in
`settings.json` under `decisions.plugins["plugin:my_deciders:WorldModelScorer"]`. Operations are
`CLICK`, `TYPE_TEXT`, `PRESS_ENTER`, `SCROLL_DOWN`, `SCROLL_UP`, `WAIT`, `DONE` and `ESCALATE`. A
decider only proposes; the router applies the safety rules and the agent executes. This is the slot
for whatever comes next, such as a newer Jev, a small grounding model, or a GUI world model that
scores candidate actions (e.g. [CUWM](https://arxiv.org/abs/2602.17365)).

## Permissions and privacy

| Capability | Default |
| --- | --- |
| See the screen, mouse & keyboard | allow |
| Open apps and URLs | allow |
| Run shell commands | ask |
| Run AppleScript | ask |
| Read files in allowed folders (`~/Desktop`, `~/Documents`, `~/Downloads`) | allow |
| Write files in allowed folders | ask |

*Ask* pauses the agent and shows Allow / Deny in the chat, with a notification. **Supervised mode**
asks before every action. **Blocked apps** (Keychain Access, Passwords, 1Password, Bitwarden by
default): while one is frontmost the screenshot is withheld from the model and screen actions are
refused.

Nothing leaves your Mac unless you add Jev to the decider chain or point the app at a remote model
server. The UI server listens on 127.0.0.1 only, rejects foreign `Host` headers (DNS rebinding), and
requires a custom header on every state-changing request, so web pages you visit cannot drive the
agent. Screenshots are not saved to disk unless you turn that on.

## Command line

```
localcua [app]          open the app (--window: native window that hides while the agent works;
                        --fake: simulated screen to try the UI anywhere)
localcua setup          choose and download a model in the terminal
localcua models         which builds fit this Mac
localcua run "task"     run one task in the terminal (--yes auto-approves, --thinking shows reasoning)
localcua server         run llama-server in the foreground
localcua doctor         check llama.cpp, model files, memory limit and macOS permissions
```

Files: `~/.localcua/` holds `settings.json`, `instructions.md`, `skills/`, `memory.db`, `models/`
and `logs/llama-server.log`. Set `LOCALCUA_HOME` to move it. To use LM Studio, vLLM or a server on
another machine instead of llama.cpp, set *External server base URL* in Settings.

## Development

```bash
pip install -e ".[dev]"
pytest                    # offline; macOS input and llama.cpp are replaced by fakes
localcua app --fake       # the full UI against a simulated Notes window
```

`localcua/agent` is the loop, prompts, tools and model client. `localcua/computer` holds the macOS
driver (Quartz events, screencapture, Accessibility) and the simulated screen. `localcua/memory` is the
store, skills and learner. `localcua/decide` holds the fast deciders and the router.
`localcua/models` covers the catalog, downloads and llama-server. `localcua/web` is the app and UI.
