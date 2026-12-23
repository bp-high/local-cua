"""The localcua app: a local web UI + JSON API around the agent."""

from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from localcua import __version__, system
from localcua.agent.loop import AgentSession
from localcua.agent.model_client import ModelClient
from localcua.computer import Computer, default_computer
from localcua.config import (
    Paths,
    Settings,
    effective_instructions,
    load_settings,
    read_instructions,
    save_settings,
)
from localcua.decide.router import DecisionRouter
from localcua.memory.learner import Learner
from localcua.memory.skills import Skill, SkillLibrary
from localcua.memory.store import KINDS, MemoryStore
from localcua.models.catalog import MODELS, Build, fit, recommend
from localcua.models.download import (
    DownloadCancelled,
    build_files,
    delete_build,
    download_build,
    list_downloads,
    read_registry,
)
from localcua.models.bench import load_history, run_benchmark, save_result
from localcua.models.hub import HubIndex
from localcua.models.server import ModelServer, mlx_available
from localcua.permissions import CAPABILITY_HELP, CAPABILITY_LABELS
from localcua.browser import browser_for, playwright_available
from localcua.office import available as office_available
from localcua.web.chats import ChatStore
from localcua.web.events import EventBus, WebChannel, WindowController

STATIC = Path(__file__).parent / "static"


MASK = "••••"


def public_settings(settings: Settings) -> dict:
    """Settings for the UI, with secrets reduced to a hint."""
    data = settings.model_dump()
    key = data["decisions"]["jev_api_key"]
    data["decisions"]["jev_api_key"] = (MASK + key[-4:]) if key else ""
    return data


def deep_merge(base: dict, patch: dict) -> dict:
    out = dict(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class AppState:
    def __init__(self, paths: Paths, computer: Optional[Computer] = None,
                 client_factory: Optional[Callable[[], ModelClient]] = None,
                 http_client=None, refresh_catalog: bool = True):
        self.paths = paths.ensure()
        self.settings: Settings = load_settings(paths)
        self.bus = EventBus()
        self.window = WindowController(lambda: self.settings.agent.hide_window_while_running)
        self.channel = WebChannel(self.bus, lambda: self.settings.agent.notify, self.window)
        self.store = MemoryStore(paths.memory_db)
        self.skills = SkillLibrary(paths.skills)
        self.skills.seed_starters()
        read_instructions(paths)
        self.server = ModelServer(paths, lambda: self.settings)
        self.http_client = http_client  # tests inject a mock transport here
        self.hub = HubIndex(paths.models / "hub_cache.json", client=http_client)
        if refresh_catalog:
            self.refresh_catalog()
        self._computer = computer
        self._client_factory = client_factory
        self._client: Optional[ModelClient] = None
        self.session: Optional[AgentSession] = None
        self.chat_id = uuid.uuid4().hex[:12]
        self.chats = ChatStore(paths.chats, lambda: self.settings.agent.save_chats)
        self.bus.add_listener(lambda event: self.chats.record(self.chat_id, event))
        self.run_thread: Optional[threading.Thread] = None
        self.download: dict = {"state": "idle"}
        self.bench: dict = {"state": "idle"}
        self.download_cancel = threading.Event()
        self.learner = Learner(self.store, self.client, self.bus.publish)
        self._sysinfo: Optional[system.SystemInfo] = None
        # The agent's own Playwright browser; None when Playwright is not installed.
        self.browser = browser_for(self.paths.browser_profile, lambda: self.settings.browser, self.bus.publish)

    # -- helpers ----------------------------------------------------------
    def save(self) -> None:
        save_settings(self.paths, self.settings)

    def sysinfo(self, refresh: bool = False) -> system.SystemInfo:
        if self._sysinfo is None or refresh:
            self._sysinfo = system.detect(self.settings.server.binary)
        return self._sysinfo

    def computer(self) -> Computer:
        if self._computer is None:
            a = self.settings.agent
            self._computer = default_computer(a.screenshot_max_width, a.detect_browser_url)
        return self._computer

    def client(self) -> ModelClient:
        if self._client_factory:
            return self._client_factory()
        base, name, flavor = self.server.base_url, self.server.model_name, self.server.flavor
        c = self._client
        if c is None or c.base_url != base or c.model != name or c.flavor != flavor:
            self._client = ModelClient(base, name, flavor=flavor)
        return self._client

    @property
    def running(self) -> bool:
        return self.run_thread is not None and self.run_thread.is_alive()

    def os_permissions(self) -> Optional[dict]:
        if not system.IS_MAC:
            return None
        try:
            from localcua.computer.macos import permission_status

            return permission_status()
        except Exception:
            return None

    # -- models ---------------------------------------------------------------
    def refresh_catalog(self, force: bool = False) -> None:
        self.hub.refresh_async(force, done=lambda r: self.bus.publish({"type": "catalog", **r}))

    def limits(self) -> tuple[float, float]:
        info = self.sysinfo()
        return info.gpu_limit_gb, max(info.gpu_limit_gb, info.suggested_gpu_limit_mb / 1024)

    def catalog(self) -> list[dict]:
        limit, raisable = self.limits()
        downloaded = {d["build"]["id"]: d for d in list_downloads(self.paths.models)}
        out = []
        for spec in MODELS.values():
            builds = self.hub.builds(spec)
            rec = {be: recommend(builds, limit, raisable, be) for be in ("gguf", "mlx")}
            rows = []
            for b in builds:
                d = b.to_dict()
                dl = downloaded.get(b.id)
                d.update(fit=fit(b, limit, raisable), downloaded=bool(dl and dl["complete"]),
                         partial=bool(dl and dl["partial"]), selected=self.settings.variant_id == b.id,
                         recommended=any(r is not None and r.id == b.id for r in rec.values()))
                rows.append(d)
            out.append({
                "id": spec.id, "name": spec.name, "hf_page": spec.hf_page, "license": spec.license,
                "commercial_use": spec.commercial_use, "architecture": spec.architecture,
                "summary": spec.summary, "speed": spec.speed, "benchmarks": spec.benchmarks,
                "note": spec.note, "builds": rows,
                "recommended": {be: (r.id if r else None) for be, r in rec.items()},
            })
        return out

    def find_build(self, build_id: str) -> Build:
        b = self.hub.find(build_id)
        if b is None:
            entry = read_registry(self.paths.models).get(build_id)
            b = Build.from_dict(entry["build"]) if entry else None
        if b is None and self.settings.build and self.settings.build.get("id") == build_id:
            b = Build.from_dict(self.settings.build)
        if b is None:
            raise HTTPException(404, "Unknown build. Refresh the model list and try again.")
        return b

    def downloads(self) -> list[dict]:
        rows = list_downloads(self.paths.models)
        for r in rows:
            r["selected"] = r["build"]["id"] == self.settings.variant_id
            spec = MODELS.get(r["build"]["model_id"])
            r["model_name"] = spec.name if spec else r["build"]["model_id"]
        return rows

    def state(self) -> dict:
        info = self.sysinfo()
        return {
            "version": __version__,
            "system": info.to_dict(),
            "settings": public_settings(self.settings),
            "capabilities": {k.value: v for k, v in CAPABILITY_LABELS.items()},
            "capability_help": {k.value: v for k, v in CAPABILITY_HELP.items()},
            "browser_available": playwright_available(),
            "office_available": office_available(),
            "catalog": self.catalog(),
            "downloads": self.downloads(),
            "hub": {"fetched_at": self.hub.fetched_at(), "refreshing": self.hub.refreshing,
                    "error": self.hub.last_error},
            "mlx_available": mlx_available(),
            "download": self.download,
            "server": self.server.status(),
            "os_permissions": self.os_permissions(),
            "running": self.running,
            "chat_id": self.chat_id,
            "memory": self.store.stats(),
            "skills": len(self.skills.all()),
            "simulated_screen": type(self.computer()).__name__ == "FakeComputer",
        }

    # -- model download / server ----------------------------------------------
    def start_download(self, build_id: str) -> None:
        if self.download.get("state") == "running":
            raise HTTPException(409, "A download is already running.")
        build = self.find_build(build_id)
        self.download_cancel.clear()
        self.download = {"state": "running", "model_id": build.model_id, "build_id": build.id,
                         "quant": build.quant, "source": build.source, "backend": build.backend,
                         "label": "", "done": 0, "total": int(build.download_gb * 1e9), "error": ""}
        self.bus.publish({"type": "download", **self.download})

        def progress(label: str, done: int, total: int) -> None:
            self.download.update(label=label, done=done, total=total)
            self.bus.publish({"type": "download", **self.download})

        def job() -> None:
            try:
                download_build(self.paths.models, build, progress, self.download_cancel,
                               client=self.http_client)
                self.download["state"] = "done"
                self.bus.publish({"type": "download", **self.download})
                self.use_build(build.id)
            except DownloadCancelled:
                self.download["state"] = "cancelled"
                self.bus.publish({"type": "download", **self.download})
            except Exception as exc:
                self.download.update(state="error", error=f"{type(exc).__name__}: {exc}")
                self.bus.publish({"type": "download", **self.download})

        threading.Thread(target=job, name="download", daemon=True).start()

    def use_build(self, build_id: str) -> None:
        build = self.find_build(build_id)
        if not build_files(self.paths.models, build).exist():
            raise HTTPException(400, "That build is not downloaded yet.")
        if build.backend == "mlx" and not mlx_available() and not self._client_factory:
            raise HTTPException(400, "MLX builds need mlx-vlm on an Apple Silicon Mac. "
                                     "Install MLX support on the Model tab first.")
        changed = self.settings.variant_id != build.id
        self.settings.model_id, self.settings.variant_id = build.model_id, build.id
        self.settings.build = build.to_dict()
        self.save()
        self.bus.publish({"type": "model_selected", "model_id": build.model_id, "build_id": build.id,
                          "quant": build.quant, "backend": build.backend})
        if changed and not self.server.external:
            self.server.stop()
            self.session = None
        if self.settings.server.autostart:
            self.start_server()

    def start_server(self) -> None:
        def job() -> None:
            self.server.start(wait=True, on_state=lambda st: self.bus.publish({"type": "server", **st}))

        threading.Thread(target=job, name="server-start", daemon=True).start()

    def ensure_server(self) -> bool:
        if self._client_factory:
            return True
        if self.server.status()["state"] == "ready" and self.server.healthy():
            return True
        if self.server.external:
            st = self.server.start()
            return st["state"] == "ready"
        if not self.settings.model_id:
            return False
        self.bus.publish({"type": "server", **self.server.status(), "state": "starting"})
        st = self.server.start(wait=True,
                               on_state=lambda s: self.bus.publish({"type": "server", **s}))
        return st["state"] == "ready"

    # -- chat ---------------------------------------------------------------
    def new_router(self) -> DecisionRouter:
        return DecisionRouter(lambda: self.settings, self.store,
                              base_url=lambda: self.client().base_url,
                              model=lambda: self.client().model, emit=self.bus.publish)

    def new_session(self) -> AgentSession:
        return AgentSession(
            settings=lambda: self.settings,
            computer=self.computer(),
            client=self.client(),
            store=self.store,
            skills=self.skills,
            instructions=lambda: effective_instructions(self.paths),
            channel=self.channel,
            chat_id=self.chat_id,
            screenshot_dir=self.paths.screenshots,
            router=self.new_router(),
            browser=self.browser,
        )

    def start_bench(self, steps: int = 3) -> None:
        if self.running:
            raise HTTPException(409, "The agent is working. Benchmark when it is idle.")
        if self.bench.get("state") == "running":
            raise HTTPException(409, "A benchmark is already running.")
        build = dict(self.settings.build or {})
        self.bench = {"state": "running", "steps_done": 0, "steps": steps,
                      "quant": build.get("quant"), "backend": build.get("backend")}
        self.bus.publish({"type": "bench", **self.bench})

        def job() -> None:
            try:
                if not self.ensure_server():
                    raise RuntimeError("The model server is not ready. " + (self.server.status().get("error") or ""))

                def on_step(row: dict) -> None:
                    self.bench["steps_done"] = row["step"]
                    self.bus.publish({"type": "bench", **self.bench, "row": row})

                result = run_benchmark(self.client(), self.settings.model_id, steps, on_step=on_step)
                spec = MODELS.get(self.settings.model_id or "")
                result.update(
                    when=time.time(), model_id=self.settings.model_id,
                    model_name=spec.name if spec else (self.settings.server.external_model_name or "external"),
                    build_id=build.get("id"), quant=build.get("quant") or "external",
                    backend=build.get("backend") or self.server.flavor, source=build.get("source") or "",
                    flavor=self.server.flavor, chip=self.sysinfo().chip)
                save_result(self.paths.root / "bench.json", result)
                self.bench = {"state": "done", "result": result}
            except Exception as exc:
                self.bench = {"state": "error", "error": f"{type(exc).__name__}: {exc}"}
            self.bus.publish({"type": "bench", **self.bench})

        threading.Thread(target=job, name="bench", daemon=True).start()

    def chat(self, text: str) -> None:
        if self.running:
            raise HTTPException(409, "The agent is already working. Stop it or wait.")
        if self.bench.get("state") == "running":
            raise HTTPException(409, "A benchmark is running. Try again when it finishes.")
        perms = self.os_permissions()
        if perms is not None and not (perms["screen"] and perms["accessibility"]):
            missing = [n for n, ok in (("Screen Recording", perms["screen"]),
                                       ("Accessibility", perms["accessibility"])) if not ok]
            raise HTTPException(
                412, f"Grant {' and '.join(missing)} permission first (Permissions tab).")
        self.bus.publish({"type": "user_message", "text": text})

        def job() -> None:
            if not self.ensure_server():
                st = self.server.status()
                self.bus.publish({"type": "run_finished", "status": "failed", "episode_id": 0,
                                  "steps": 0, "answer": "The model server is not ready. "
                                  + (st.get("error") or "Open Setup to download and start a model.")})
                return
            if self.session is None:
                self.session = self.new_session()
            else:
                self.session.client = self.client()
            result = self.session.send(text)
            learn = self.settings.learning
            if learn.enabled and result.status == "answered":
                try:
                    self.learner.record_trace(result.episode_id)
                except Exception as exc:
                    self.bus.publish({"type": "log", "level": "warning", "text": f"Could not save replay: {exc}"})
            if (learn.enabled and learn.learn_from_unrated_success and result.status == "answered"
                    and result.steps - result.fast_steps > 1):
                self.reflect(result.episode_id, block=True)

        self.run_thread = threading.Thread(target=job, name="agent-run", daemon=True)
        self.run_thread.start()

    def reflect(self, episode_id: int, block: bool = False) -> None:
        def job() -> None:
            self.bus.publish({"type": "learning", "episode_id": episode_id})
            try:
                self.learner.reflect(episode_id)
            except Exception as exc:
                self.bus.publish({"type": "log", "level": "warning",
                                  "text": f"Could not learn from run {episode_id}: {exc}"})
            finally:
                self.bus.publish({"type": "learning_done", "episode_id": episode_id})

        if block:
            job()
        else:
            threading.Thread(target=job, name="learner", daemon=True).start()

    def feedback(self, episode_id: int, rating: int, correction: str) -> None:
        ep = self.store.get_episode(episode_id)
        if not ep:
            raise HTTPException(404, "No such run.")
        self.store.rate_episode(episode_id, rating, correction.strip())
        if correction.strip():
            self.store.add_knowledge("lesson", "general", f"Correction for: {ep['task'][:120]}",
                                     correction.strip(), source="user", episode_id=episode_id)
        if not self.settings.learning.enabled:
            return
        if rating > 0:
            self.learner.record_trace(episode_id)
        if (rating > 0 and not ep["learned"]) or (rating < 0 and correction.strip()):
            if not self.running:
                self.reflect(episode_id)


def create_app(state: Optional[AppState] = None, paths: Optional[Paths] = None) -> FastAPI:
    state = state or AppState(paths or Paths())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state.bus.bind(asyncio.get_running_loop())
        yield
        if state.session:
            state.session.stop()
        state.server.stop()
        if state.browser is not None:
            state.browser.close()

    app = FastAPI(title="localcua", version=__version__, lifespan=lifespan)
    app.state.localcua = state
    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.middleware("http")
    async def localhost_only(request: Request, call_next):
        # Websites you visit can send requests to localhost. Refuse other Host
        # names (DNS rebinding) and require a custom header on anything that
        # changes state, which browsers only send cross-origin after a CORS
        # preflight this server never approves.
        host = (request.headers.get("host") or "").rsplit(":", 1)[0].strip("[]")
        if host not in ("127.0.0.1", "localhost", "::1"):
            return JSONResponse({"detail": "Forbidden host."}, status_code=403)
        if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-localcua") != "1":
            return JSONResponse({"detail": "Missing X-Localcua header."}, status_code=403)
        return await call_next(request)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/state")
    def get_state():
        return state.state()

    @app.get("/api/events")
    async def events(request: Request, after: int = 0):
        last = request.headers.get("last-event-id")
        if last and last.isdigit():
            after = int(last)
        q = state.bus.subscribe()

        async def stream():
            try:
                for e in state.bus.history(after):
                    yield f"id: {e['id']}\ndata: {json.dumps(e)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        e = await asyncio.wait_for(q.get(), timeout=15)
                        yield f"id: {e['id']}\ndata: {json.dumps(e)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
            finally:
                state.bus.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache"})

    # -- models / server ----------------------------------------------------
    @app.post("/api/models/download")
    def download(body: dict = Body(...)):
        state.start_download(str(body.get("build_id", "")))
        return state.download

    @app.post("/api/models/bench")
    def bench(body: dict = Body(default={})):
        state.start_bench(max(1, min(int(body.get("steps", 3)), 8)))
        return state.bench

    @app.get("/api/models/bench")
    def bench_history():
        return {"current": state.bench, "history": load_history(state.paths.root / "bench.json")}

    @app.post("/api/models/refresh")
    def refresh_models():
        state.refresh_catalog(force=True)
        return {"ok": True}

    @app.get("/api/models/downloads")
    def downloads():
        return state.downloads()

    @app.post("/api/models/download/cancel")
    def cancel_download():
        state.download_cancel.set()
        return {"ok": True}

    @app.post("/api/models/use")
    def use_model(body: dict = Body(...)):
        state.use_build(str(body.get("build_id", "")))
        return {"ok": True}

    @app.post("/api/models/delete")
    def delete_model(body: dict = Body(...)):
        build = state.find_build(str(body.get("build_id", "")))
        if state.download.get("state") == "running" and state.download.get("build_id") == build.id:
            raise HTTPException(409, "Pause that download first.")
        if state.settings.variant_id == build.id:
            state.server.stop()
            state.session = None
            state.settings.model_id = state.settings.variant_id = None
            state.settings.build = None
            state.save()
        freed = delete_build(state.paths.models, build)
        state.bus.publish({"type": "model_deleted", "build_id": build.id, "freed_gb": freed})
        return {"ok": True, "freed_gb": freed}

    @app.post("/api/server/start")
    def server_start():
        state.start_server()
        return {"ok": True}

    @app.post("/api/server/stop")
    def server_stop():
        st = state.server.stop()
        state.bus.publish({"type": "server", **st})
        return st

    @app.get("/api/server/log")
    def server_log(lines: int = 80):
        return {"log": state.server.tail_log(lines)}

    # -- system ------------------------------------------------------------
    @app.post("/api/system/refresh")
    def refresh():
        state.sysinfo(refresh=True)
        return state.state()

    @app.post("/api/system/gpu-limit")
    def gpu_limit(body: dict = Body(...)):
        ok, message = system.raise_gpu_limit(int(body.get("mb") or state.sysinfo().suggested_gpu_limit_mb))
        state.sysinfo(refresh=True)
        if not ok:
            raise HTTPException(400, message)
        return {"ok": True, "message": message}

    @app.post("/api/system/install-llama")
    def install_llama():
        brew = shutil.which("brew") or ("/opt/homebrew/bin/brew" if Path("/opt/homebrew/bin/brew").exists() else None)
        if not brew:
            raise HTTPException(400, "Homebrew not found. Install it from https://brew.sh, then run: brew install llama.cpp")

        def job() -> None:
            state.bus.publish({"type": "install", "state": "running", "line": "$ brew install llama.cpp"})
            proc = subprocess.Popen([brew, "install", "llama.cpp"], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True)
            for line in proc.stdout:  # type: ignore[union-attr]
                state.bus.publish({"type": "install", "state": "running", "line": line.rstrip()})
            proc.wait()
            state.sysinfo(refresh=True)
            state.bus.publish({"type": "install", "state": "done" if proc.returncode == 0 else "error",
                               "line": f"exit code {proc.returncode}"})

        threading.Thread(target=job, name="brew", daemon=True).start()
        return {"ok": True}

    @app.post("/api/system/install-mlx")
    def install_mlx():
        if not (sys.platform == "darwin" and platform.machine() == "arm64"):
            raise HTTPException(400, "MLX runs on Apple Silicon Macs only.")

        def job() -> None:
            cmd = [sys.executable, "-m", "pip", "install", "mlx-vlm>=0.7.10"]
            state.bus.publish({"type": "install", "state": "running", "line": "$ " + " ".join(cmd[2:])})
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
            for line in proc.stdout:  # type: ignore[union-attr]
                state.bus.publish({"type": "install", "state": "running", "line": line.rstrip()})
            proc.wait()
            state.bus.publish({"type": "install", "state": "done" if proc.returncode == 0 else "error",
                               "line": f"exit code {proc.returncode}"})

        threading.Thread(target=job, name="pip-mlx", daemon=True).start()
        return {"ok": True}

    @app.post("/api/reveal")
    def reveal_file(body: dict = Body(...)):
        """Show a file the agent made in Finder. Only files inside your allowed folders."""
        path = state.settings.permissions.resolve_allowed_path(str(body.get("path", "")))
        if path is None or not path.is_file():
            raise HTTPException(404, "No such file in your allowed folders.")
        if system.IS_MAC:
            subprocess.run(["open", "-R", str(path)], check=False, timeout=10)
        return {"ok": True}

    @app.post("/api/os-permissions/request")
    def request_os_permission(body: dict = Body(...)):
        if not system.IS_MAC:
            raise HTTPException(400, "Only on macOS.")
        from localcua.computer.macos import request_permission

        return {"ok": True, "message": request_permission(str(body.get("kind", "")))}

    # -- settings / instructions / skills ---------------------------------------
    @app.get("/api/settings")
    def get_settings():
        return public_settings(state.settings)

    @app.put("/api/settings")
    def put_settings(patch: dict = Body(...)):
        key = (patch.get("decisions") or {}).get("jev_api_key")
        if isinstance(key, str) and key.startswith(MASK):
            patch["decisions"].pop("jev_api_key")  # unchanged masked value from the UI
        merged = deep_merge(state.settings.model_dump(), patch)
        try:
            state.settings = Settings.model_validate(merged)
        except Exception as exc:
            raise HTTPException(400, str(exc))
        state.save()
        if state._computer is not None and hasattr(state._computer, "max_width"):
            state._computer.max_width = state.settings.agent.screenshot_max_width
        if hasattr(state._computer, "detect_browser_url"):
            state._computer.detect_browser_url = state.settings.agent.detect_browser_url
        return public_settings(state.settings)

    @app.get("/api/instructions")
    def get_instructions():
        return {"text": read_instructions(state.paths)}

    @app.put("/api/instructions")
    def put_instructions(body: dict = Body(...)):
        state.paths.instructions.write_text(str(body.get("text", "")))
        return {"ok": True}

    @app.get("/api/skills")
    def list_skills():
        return [s.to_dict() for s in state.skills.all()]

    @app.put("/api/skills/{name}")
    def save_skill(name: str, body: dict = Body(...)):
        def as_list(v):
            return [x.strip() for x in v.split(",")] if isinstance(v, str) else list(v or [])

        existing = state.skills.get(name) if name != "_new" else None
        skill = Skill(
            name=str(body.get("name") or name),
            description=str(body.get("description", "")),
            body=str(body.get("body", "")),
            apps=[a for a in as_list(body.get("apps")) if a],
            sites=[s for s in as_list(body.get("sites")) if s],
            always=bool(body.get("always", False)),
            enabled=bool(body.get("enabled", True)),
            # the editor has no field for it: keep the tools a skill needs
            tools=[t for t in as_list(body["tools"]) if t] if "tools" in body
            else (existing.tools if existing else []),
        )
        if not skill.description.strip():
            raise HTTPException(400, "A skill needs a description that says when to use it.")
        old = name if name != "_new" else None
        return state.skills.save(skill, old_name=old).to_dict()

    @app.delete("/api/skills/{name}")
    def delete_skill(name: str):
        if not state.skills.delete(name):
            raise HTTPException(404, "No such skill.")
        return {"ok": True}

    # -- memory ------------------------------------------------------------
    @app.get("/api/memory")
    def list_memory(kind: str = "", q: str = ""):
        return {"items": state.store.list_knowledge(kind or None, q), "stats": state.store.stats()}

    @app.post("/api/memory")
    def add_memory(body: dict = Body(...)):
        kind = body.get("kind", "fact")
        if kind not in KINDS:
            raise HTTPException(400, f"kind must be one of {KINDS}")
        text = str(body.get("body", "")).strip()
        if not text:
            raise HTTPException(400, "Memory text is empty.")
        kid = state.store.add_knowledge(kind, str(body.get("scope") or "general"),
                                        str(body.get("title") or text[:80]), text, source="user",
                                        pinned=bool(body.get("pinned", False)))
        return state.store.get_knowledge(kid)

    @app.patch("/api/memory/{kid}")
    def patch_memory(kid: int, body: dict = Body(...)):
        if not state.store.get_knowledge(kid):
            raise HTTPException(404, "No such memory.")
        try:
            state.store.update_knowledge(kid, **body)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return state.store.get_knowledge(kid)

    @app.delete("/api/memory/{kid}")
    def delete_memory(kid: int):
        state.store.delete_knowledge(kid)
        return {"ok": True}

    @app.get("/api/decisions")
    def decisions():
        cfg = state.settings.decisions
        return {
            "stats": state.store.decision_stats(),
            "traces": state.store.list_traces(),
            "jev_key_set": bool(cfg.jev_api_key or os.environ.get("TYPESAFE_API_KEY")),
            "ax_available": hasattr(state.computer(), "ax_snapshot"),
        }

    @app.delete("/api/traces/{trace_id}")
    def delete_trace(trace_id: int):
        state.store.delete_trace(trace_id)
        return {"ok": True}

    @app.get("/api/decisions/preview")
    def preview_elements():
        """What fast deciders would see right now: the frontmost app's controls."""
        comp = state.computer()
        if not hasattr(comp, "ax_snapshot"):
            raise HTTPException(400, "This computer has no Accessibility view.")
        try:
            obs = comp.ax_snapshot(state.settings.decisions.ax_max_elements)
        except Exception as exc:
            raise HTTPException(500, f"Could not read the screen's controls: {exc}") from exc
        if obs is None:
            return {"app": "", "elements": []}
        return {"app": obs.app, "title": obs.title, "url": obs.url,
                "elements": [e.describe() for e in obs.elements], "text": obs.text[:1500]}

    @app.get("/api/episodes")
    def episodes(limit: int = 50):
        return state.store.list_episodes(limit)

    @app.get("/api/episodes/{episode_id}")
    def episode(episode_id: int):
        ep = state.store.get_episode(episode_id)
        if not ep:
            raise HTTPException(404, "No such run.")
        return ep

    @app.post("/api/episodes/{episode_id}/feedback")
    def feedback(episode_id: int, body: dict = Body(...)):
        state.feedback(episode_id, int(body.get("rating", 0)), str(body.get("correction", "")))
        return {"ok": True}

    # -- chat ----------------------------------------------------------------
    @app.post("/api/chat")
    def chat(body: dict = Body(...)):
        text = str(body.get("text", "")).strip()
        if not text:
            raise HTTPException(400, "Empty message.")
        state.chat(text)
        return {"ok": True}

    @app.post("/api/chat/stop")
    def stop():
        if state.session:
            state.session.stop()
        return {"ok": True}

    @app.post("/api/chat/new")
    def new_chat():
        if state.running:
            raise HTTPException(409, "Stop the current task first.")
        state.session = None
        state.chat_id = uuid.uuid4().hex[:12]
        state.bus.publish({"type": "chat_reset", "chat_id": state.chat_id})
        return {"chat_id": state.chat_id}

    @app.get("/api/chats")
    def list_chats():
        return state.chats.summaries()

    @app.get("/api/chats/{chat_id}")
    def get_chat(chat_id: str):
        events = state.chats.events(chat_id)
        if events is None:
            raise HTTPException(404, "No saved chat with that id.")
        return {"id": chat_id, "events": events}

    @app.delete("/api/chats/{chat_id}")
    def delete_chat(chat_id: str):
        if not state.chats.delete(chat_id):
            raise HTTPException(404, "No saved chat with that id.")
        return {"ok": True}

    @app.post("/api/requests/{request_id}")
    def resolve(request_id: str, body: dict = Body(...)):
        value = body.get("text") if "text" in body else bool(body.get("approved"))
        if not state.channel.resolve(request_id, value):
            raise HTTPException(404, "That request is no longer pending.")
        return {"ok": True}

    return app
