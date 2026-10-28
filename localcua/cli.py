"""Command line entry point: ``localcua [app|setup|run|models|server|doctor]``."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import threading
import time
import webbrowser

from localcua import __version__, system
from localcua.config import Paths, effective_instructions, load_settings, read_instructions, save_settings
from localcua.models.catalog import MODELS, catalog_for, get_model
from localcua.models.download import DownloadCancelled, download_model, files_for


# -- terminal helpers -------------------------------------------------------------

def _bar(done: int, total: int, width: int = 30) -> str:
    if not total:
        return f"{done / 1e9:6.2f} GB"
    frac = min(done / total, 1.0)
    fill = int(frac * width)
    return f"[{'#' * fill}{'.' * (width - fill)}] {frac * 100:5.1f}%  {done / 1e9:.2f}/{total / 1e9:.2f} GB"


def _progress(label: str, done: int, total: int) -> None:
    sys.stdout.write(f"\r  {label:<28} {_bar(done, total)}   ")
    sys.stdout.flush()
    if total and done >= total:
        sys.stdout.write("\n")


def _ask(prompt: str, default: str = "") -> str:
    try:
        value = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default
    return value or default


def _yes(prompt: str, default: bool = False) -> bool:
    ans = _ask(f"{prompt} ({'Y/n' if default else 'y/N'})", "").lower()
    return default if not ans else ans.startswith("y")


FIT_LABEL = {"fits": "fits now", "needs_raise": "fits after raising GPU memory limit",
             "too_large": "too large for this Mac"}


# -- commands -----------------------------------------------------------------------

def cmd_models(args) -> int:
    info = system.detect()
    raisable = max(info.gpu_limit_gb, info.suggested_gpu_limit_mb / 1024)
    print(f"{info.chip} · {info.ram_gb} GB unified memory · GPU limit {info.gpu_limit_gb} GB\n")
    paths = Paths()
    for m in catalog_for(info.gpu_limit_gb, raisable):
        spec = MODELS[m["id"]]
        print(f"{m['name']}  ({m['id']}, {m['license']})\n  {m['summary']}")
        for v in m["variants"]:
            have = files_for(paths.models, spec, spec.variant(v["id"])).exist()
            flags = " ".join(x for x in ("recommended" if v["recommended"] else "",
                                          "downloaded" if have else "") if x)
            print(f"    {v['id']:<8} {v['quant']:<8} {v['size_gb']:>5.1f} GB  needs ~{v['required_gb']:.1f} GB  "
                  f"{FIT_LABEL[v['fit']]:<38} {flags}")
        print()
    return 0


def cmd_setup(args) -> int:
    paths = Paths().ensure()
    settings = load_settings(paths)
    info = system.detect(settings.server.binary)
    print(f"\nlocalcua {__version__} setup\n")
    print(f"  Mac:        {info.chip}, macOS {info.macos_version or '?'}")
    print(f"  Memory:     {info.ram_gb} GB unified, GPU can use {info.gpu_limit_gb} GB"
          + (" (raised)" if info.gpu_limit_raised else " (macOS default)"))
    print(f"  llama.cpp:  {info.llama_server or 'not installed'}\n")
    if not info.is_mac:
        print("  Note: this is not a Mac. The agent will drive a simulated screen.\n")

    if not info.llama_server and info.is_mac:
        brew = shutil.which("brew")
        if brew and _yes("Install llama.cpp with Homebrew now?", True):
            subprocess.run([brew, "install", "llama.cpp"])
            info = system.detect(settings.server.binary)
        elif not brew:
            print("  Install Homebrew (https://brew.sh), then run: brew install llama.cpp\n")

    raisable = max(info.gpu_limit_gb, info.suggested_gpu_limit_mb / 1024)
    cat = catalog_for(info.gpu_limit_gb, raisable)
    print("Which model do you want to download?\n")
    for i, m in enumerate(cat, 1):
        rec = next((v for v in m["variants"] if v["recommended"]), None)
        print(f"  {i}. {m['name']}  [{m['license']}]")
        print(f"     {m['summary']}")
        print(f"     OSWorld {m['benchmarks']['OSWorld']}%  ·  "
              + (f"recommended build {rec['quant']} ({rec['size_gb']} GB)" if rec else "no build fits"))
        print()
    choice = _ask("Model", "1")
    try:
        m = cat[int(choice) - 1]
    except (ValueError, IndexError):
        print("Not a valid choice.")
        return 1
    spec = get_model(m["id"])
    print(f"\nBuilds of {spec.name}:")
    default = ""
    for v in m["variants"]:
        mark = "  <- recommended" if v["recommended"] else ""
        if v["recommended"]:
            default = v["id"]
        print(f"  {v['id']:<8} {v['size_gb']:>5.1f} GB  quality: {v['quality']:<16} {FIT_LABEL[v['fit']]}{mark}")
    vid = _ask("Build", default or m["variants"][0]["id"])
    try:
        variant = spec.variant(vid)
    except KeyError:
        print("Not a valid build.")
        return 1
    v = next(x for x in m["variants"] if x["id"] == vid)
    if v["fit"] == "too_large" and not _yes("This build will not fit in GPU memory. Continue anyway?"):
        return 1
    if v["fit"] == "needs_raise" and info.is_mac:
        mb = info.suggested_gpu_limit_mb
        print(f"\nThis build needs ~{v['required_gb']} GB of GPU memory; macOS allows {info.gpu_limit_gb} GB "
              f"by default. Raising the limit to {mb} MB leaves "
              f"{info.ram_gb - mb / 1024:.1f} GB for macOS and your apps. It resets on restart; "
              "the app offers to raise it again.")
        if _yes("Raise it now? (asks for your password)", True):
            ok, msg = system.raise_gpu_limit(mb)
            print(f"  {msg}")

    print(f"\nDownloading {spec.name} {variant.quant} (~{variant.size_gb + spec.mmproj_size_gb:.1f} GB). "
          "Ctrl+C pauses; run setup again to resume.\n")
    try:
        download_model(paths.models, spec, variant, _progress)
    except (KeyboardInterrupt, DownloadCancelled):
        print("\nPaused. Run `localcua setup` again to resume.")
        return 1
    settings.model_id, settings.variant_id = spec.id, variant.id
    save_settings(paths, settings)
    read_instructions(paths)
    print(f"\nSaved. Model: {spec.name} {variant.quant}\n")
    if info.is_mac:
        print("macOS permissions: the app that runs localcua (Terminal, iTerm, or the localcua window)")
        print("needs Screen Recording and Accessibility. You can grant them from the Permissions tab.\n")
    print("Start the app with:  localcua        (or: localcua app --window)\n")
    return 0


class TerminalChannel:
    def __init__(self, auto_approve: bool = False, show_thinking: bool = False):
        self.auto_approve = auto_approve
        self.show_thinking = show_thinking

    def emit(self, e: dict) -> None:
        t = e.get("type")
        if t == "action":
            args = {k: v for k, v in e["args"].items() if k != "element"}
            el = e["args"].get("element")
            fast = e.get("fast")
            print(f"  [{e['step']:>2}] {e['tool']}" + (f" '{el}'" if el else "")
                  + (f" {json.dumps(args, ensure_ascii=False)[:120]}" if args else "")
                  + (f"  [fast: {fast['decider']} {fast['confidence']:.2f}, {fast['latency_ms']} ms]"
                     if fast else ""))
        elif t == "action_result" and e.get("context"):
            print(f"       -> {e['result'][:100]}  ({e['context'][:80]})")
        elif t == "note":
            print(f"       note: {e['text'][:200]}")
        elif t == "thinking" and self.show_thinking:
            sys.stdout.write(f"\033[2m{e['text']}\033[0m")
            sys.stdout.flush()
        elif t == "fast_escalated" and self.show_thinking:
            print(f"       (fast path deferred to Holo4: {e['reason']})")
        elif t == "recalled":
            print(f"       memory: {', '.join(e['items'])[:160]}")
        elif t == "learned":
            for it in e.get("items", []):
                print(f"  learned [{it['kind']}] {it['scope']}: {it['title']}")

    def approve(self, title: str, detail: str, stop: threading.Event) -> bool:
        if self.auto_approve:
            return True
        print(f"\n  Approval needed: {title}\n  {detail[:800]}")
        return _yes("  Allow?")

    def ask(self, question: str, stop: threading.Event) -> str:
        print(f"\n  Agent asks: {question}")
        return _ask("  Your reply")

    def on_run_state(self, running: bool) -> None:
        pass


def _make_runtime(args):
    from localcua.agent.model_client import ModelClient
    from localcua.computer import default_computer
    from localcua.computer.fake import FakeComputer
    from localcua.memory.skills import SkillLibrary
    from localcua.memory.store import MemoryStore
    from localcua.models.server import ModelServer

    paths = Paths().ensure()
    settings = load_settings(paths)
    server = ModelServer(paths, lambda: settings)
    computer = FakeComputer() if getattr(args, "fake", False) else default_computer(
        settings.agent.screenshot_max_width, settings.agent.detect_browser_url)
    store = MemoryStore(paths.memory_db)
    skills = SkillLibrary(paths.skills)
    skills.seed_starters()
    return paths, settings, server, computer, store, skills, ModelClient


def cmd_run(args) -> int:
    from localcua.agent.loop import AgentSession
    from localcua.memory.learner import Learner

    paths, settings, server, computer, store, skills, ModelClient = _make_runtime(args)
    if args.max_steps:
        settings.agent.max_steps = args.max_steps
    started = False
    if not server.healthy():
        if not settings.model_id and not server.external:
            print("No model set up yet. Run: localcua setup")
            return 1
        print("Starting the model server (first load can take a minute)...")
        st = server.start(wait=True)
        if st["state"] != "ready":
            print(f"Model server failed: {st['error']}\n{server.tail_log(15)}")
            return 1
        started = True
    client = ModelClient(server.base_url, server.model_name)
    channel = TerminalChannel(auto_approve=args.yes, show_thinking=args.thinking)
    from localcua.decide.router import DecisionRouter

    router = DecisionRouter(lambda: settings, store, base_url=lambda: client.base_url,
                            model=lambda: client.model, emit=channel.emit)
    session = AgentSession(settings=lambda: settings, computer=computer, client=client, store=store,
                           skills=skills, instructions=lambda: effective_instructions(paths),
                           channel=channel, chat_id="cli", screenshot_dir=paths.screenshots,
                           router=router)
    if system.IS_MAC and not args.fake:
        from localcua.computer.macos import EscKillSwitch, permission_status

        perms = permission_status()
        if not (perms["screen"] and perms["accessibility"]):
            print("Missing macOS permissions: grant Screen Recording and Accessibility to this terminal "
                  "app in System Settings > Privacy & Security, then restart the terminal.")
            return 1
        EscKillSwitch(session.stop).start()
        print("Stop anytime: press Esc twice, move the mouse to the top-left corner, or Ctrl+C.")
    try:
        result = session.send(args.task)
    except KeyboardInterrupt:
        session.stop()
        print("\nStopped.")
        return 130
    fast = f", {result.fast_steps} by fast deciders" if result.fast_steps else ""
    print(f"\n[{result.status}] {result.answer}\n({result.steps} steps{fast})\n")
    learner = Learner(store, lambda: client, channel.emit)
    if settings.learning.enabled and result.status == "answered":
        learner.record_trace(result.episode_id)
        if result.steps - result.fast_steps > 1 and settings.learning.learn_from_unrated_success:
            try:
                learner.reflect(result.episode_id)
            except Exception as exc:
                print(f"  (could not learn from this run: {exc})")
    if started and not args.keep_server:
        server.stop()
    return 0 if result.status == "answered" else 2


def cmd_server(args) -> int:
    paths = Paths().ensure()
    settings = load_settings(paths)
    from localcua.models.server import ModelServer

    server = ModelServer(paths, lambda: settings)
    if args.action == "status":
        print(f"{server.base_url}: {'up' if server.healthy() else 'down'}")
        return 0
    if args.action == "stop":
        print("The server stops when the process that started it exits (Ctrl+C there).")
        return 0
    st = server.start(wait=True)
    if st["state"] != "ready":
        print(f"Failed: {st['error']}\n{server.tail_log(20)}")
        return 1
    print(f"llama-server ready at {server.base_url} (model {server.model_name}). Ctrl+C to stop.")
    try:
        while server.proc and server.proc.poll() is None:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    server.stop()
    return 0


def cmd_doctor(args) -> int:
    paths = Paths().ensure()
    settings = load_settings(paths)
    info = system.detect(settings.server.binary)
    ok = True

    def line(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print(f"  {'OK ' if good else '!! '} {text}")

    print(f"localcua {__version__} at {paths.root}\n")
    line(info.is_mac, f"macOS: {info.macos_version or 'not a Mac'} on {info.chip}")
    line(bool(info.llama_server), f"llama-server: {info.llama_server or 'missing (brew install llama.cpp)'}")
    if settings.model_id and settings.variant_id:
        spec = get_model(settings.model_id)
        files = files_for(paths.models, spec, spec.variant(settings.variant_id))
        line(files.exist(), f"model: {spec.name} {settings.variant_id} ({'downloaded' if files.exist() else 'missing'})")
        from localcua.models.catalog import required_gb

        need = required_gb(spec, spec.variant(settings.variant_id))
        line(need <= info.gpu_limit_gb,
             f"GPU memory: needs ~{need} GB, limit {info.gpu_limit_gb} GB"
             + ("" if need <= info.gpu_limit_gb else f" (raise with: sudo sysctl iogpu.wired_limit_mb={info.suggested_gpu_limit_mb})"))
    else:
        line(False, "model: none selected (localcua setup)")
    if info.is_mac:
        from localcua.computer.macos import permission_status

        perms = permission_status()
        line(perms["screen"], "Screen Recording permission")
        line(perms["accessibility"], "Accessibility permission")
    print()
    return 0 if ok else 1


def cmd_app(args) -> int:
    import uvicorn

    from localcua.computer.fake import FakeComputer
    from localcua.web.app import AppState, create_app

    paths = Paths().ensure()
    state = AppState(paths, computer=FakeComputer.demo() if args.fake else None)
    port = args.port or state.settings.ui_port
    app = create_app(state)
    url = f"http://127.0.0.1:{port}"
    s = state.settings
    if s.server.autostart and (s.server.external_base_url or (s.model_id and s.variant_id)):
        state.start_server()
    if system.IS_MAC and not args.fake:
        try:
            from localcua.computer.macos import EscKillSwitch

            EscKillSwitch(lambda: state.session.stop() if state.session else None).start()
        except Exception:
            pass

    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    print(f"localcua is running at {url}  (Ctrl+C to quit)")

    if args.window:
        try:
            import webview  # pywebview
        except ImportError:
            print("Window mode needs pywebview: pip install 'localcua[window]'. Opening the browser instead.")
            args.window = False
    if args.window:
        threading.Thread(target=server.run, daemon=True).start()
        while not server.started:
            time.sleep(0.05)
        win = webview.create_window("localcua", url, width=1180, height=820, min_size=(760, 560))
        state.window.window = win
        webview.start()
        server.should_exit = True
        state.server.stop()
        return 0
    if not args.no_browser:
        threading.Timer(1.0, webbrowser.open, [url]).start()
    try:
        server.run()
    finally:
        state.server.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="localcua", description="Local computer-use agent for macOS on Holo4.")
    parser.add_argument("--version", action="version", version=f"localcua {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    p = sub.add_parser("app", help="open the app (default)")
    p.add_argument("--port", type=int, default=0)
    p.add_argument("--window", action="store_true", help="native window that hides while the agent works")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--fake", action="store_true", help="drive a simulated screen (for trying the UI)")
    p.set_defaults(func=cmd_app)

    p = sub.add_parser("setup", help="pick and download a model in the terminal")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("models", help="list models and which builds fit this Mac")
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("run", help="run one task from the terminal")
    p.add_argument("task")
    p.add_argument("--yes", action="store_true", help="auto-approve gated actions")
    p.add_argument("--thinking", action="store_true", help="print the model's reasoning")
    p.add_argument("--max-steps", type=int, default=0)
    p.add_argument("--fake", action="store_true")
    p.add_argument("--keep-server", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("server", help="run llama-server in the foreground")
    p.add_argument("action", choices=["start", "status", "stop"], nargs="?", default="start")
    p.set_defaults(func=cmd_server)

    p = sub.add_parser("doctor", help="check the setup")
    p.set_defaults(func=cmd_doctor)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        args = parser.parse_args(["app", *(argv or [])])
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
