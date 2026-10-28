"""Start, stop and health-check a local llama-server (llama.cpp, Metal)."""

from __future__ import annotations

import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import httpx

from localcua.config import Paths, Settings
from localcua.models.catalog import get_model
from localcua.models.download import files_for
from localcua.system import find_llama_server

# Flags beyond the essentials. Each one is only passed when this llama-server
# build lists it in --help, so older or newer builds keep working.
OPTIONAL_FLAGS: list[tuple[str, Optional[str]]] = [
    ("--jinja", None),  # use the model's own chat template (tool calls, thinking)
    ("--reasoning-format", "deepseek"),  # thinking goes to reasoning_content
    ("--cache-type-k", "q8_0"),
    ("--cache-type-v", "q8_0"),
    ("--image-min-tokens", "1024"),  # from H's tuned Mac recipe
    ("--ctx-checkpoints", "8"),  # prompt-cache reuse for Holo4's hybrid attention
    ("--cache-ram", "1024"),  # keep host-side prompt cache small on 24 GB Macs
]


def supported_flags(binary: str) -> set[str]:
    try:
        out = subprocess.run([binary, "--help"], capture_output=True, text=True, timeout=30)
    except Exception:
        return set()
    return set(re.findall(r"(--[a-z0-9][a-z0-9-]*)", out.stdout + out.stderr))


def build_command(
    binary: str,
    model_path: Path,
    mmproj_path: Path,
    port: int,
    ctx_size: int,
    alias: str,
    supported: set[str],
    extra_args: list[str] | None = None,
) -> list[str]:
    cmd = [
        binary,
        "--model", str(model_path),
        "--mmproj", str(mmproj_path),
        "--host", "127.0.0.1",
        "--port", str(port),
        "--ctx-size", str(ctx_size),
        "--n-gpu-layers", "999",
    ]
    if "--alias" in supported:
        cmd += ["--alias", alias]
    extra_args = list(extra_args or [])
    if "--parallel" not in extra_args:
        if "--kv-unified" in supported:
            # Two slots over one shared KV buffer: Holo4 keeps its cached context in one
            # while the fast deciders' short prompts use the other, and neither halves
            # the context size.
            cmd += ["--parallel", "2", "--kv-unified"]
        else:
            cmd += ["--parallel", "1"]  # one slot: the whole context goes to the agent
    for flag, value in OPTIONAL_FLAGS:
        if flag not in supported or flag in extra_args:
            continue
        cmd += [flag] if value is None else [flag, value]
    return cmd + extra_args


class ModelServer:
    """Owns the llama-server process, or points at an external server."""

    def __init__(self, paths: Paths, settings_getter: Callable[[], Settings]):
        self.paths = paths
        self._settings = settings_getter
        self.proc: Optional[subprocess.Popen] = None
        self._log_fh = None
        self._lock = threading.Lock()
        self.state = "stopped"  # stopped | starting | ready | error
        self.error = ""

    # -- addressing -------------------------------------------------------
    @property
    def external(self) -> bool:
        return bool(self._settings().server.external_base_url.strip())

    @property
    def base_url(self) -> str:
        s = self._settings().server
        if s.external_base_url.strip():
            return s.external_base_url.rstrip("/")
        return f"http://127.0.0.1:{s.port}/v1"

    @property
    def model_name(self) -> str:
        s = self._settings()
        return s.server.external_model_name or s.model_id or "holo4"

    @property
    def log_path(self) -> Path:
        return self.paths.logs / "llama-server.log"

    # -- lifecycle --------------------------------------------------------
    def healthy(self, timeout: float = 2.0) -> bool:
        root = self.base_url[: -len("/v1")] if self.base_url.endswith("/v1") else self.base_url
        try:
            r = httpx.get(f"{root}/health", timeout=timeout)
            if r.status_code == 200:
                return True
            if r.status_code == 404:  # servers without /health
                return httpx.get(f"{self.base_url}/models", timeout=timeout).status_code == 200
        except httpx.HTTPError:
            return False
        return False

    def status(self) -> dict:
        running = self.proc is not None and self.proc.poll() is None
        if self.state == "ready" and not self.external and not running:
            self.state, self.error = "error", "llama-server exited. See the server log."
        return {
            "state": self.state,
            "error": self.error,
            "external": self.external,
            "base_url": self.base_url,
            "pid": self.proc.pid if running else None,
        }

    def start(self, wait: bool = True, timeout: float = 900.0,
              on_state: Optional[Callable[[dict], None]] = None) -> dict:
        with self._lock:
            settings = self._settings()
            if self.external:
                self.state = "ready" if self.healthy() else "error"
                self.error = "" if self.state == "ready" else f"No server answering at {self.base_url}"
                return self.status()
            if self.proc is not None and self.proc.poll() is None:
                return self.status()
            if not settings.model_id or not settings.variant_id:
                self.state, self.error = "error", "Choose and download a model first."
                return self.status()
            model = get_model(settings.model_id)
            files = files_for(self.paths.models, model, model.variant(settings.variant_id))
            if not files.exist():
                self.state, self.error = "error", "Model files are not downloaded yet."
                return self.status()
            binary = find_llama_server(settings.server.binary)
            if not binary:
                self.state = "error"
                self.error = "llama-server not found. Install it with: brew install llama.cpp"
                return self.status()
            if self.healthy(timeout=0.5):
                self.state = "error"
                self.error = (f"Port {settings.server.port} is already in use. Stop that server "
                              "or change the port in Settings.")
                return self.status()

            cmd = build_command(binary, files.model, files.mmproj, settings.server.port,
                                settings.server.ctx_size, model.id, supported_flags(binary),
                                settings.server.extra_args)
            self.paths.logs.mkdir(parents=True, exist_ok=True)
            self._log_fh = open(self.log_path, "ab")
            self._log_fh.write(("\n\n$ " + " ".join(cmd) + "\n").encode())
            self._log_fh.flush()
            self.proc = subprocess.Popen(cmd, stdout=self._log_fh, stderr=subprocess.STDOUT)
            self.state, self.error = "starting", ""
        if on_state:
            on_state(self.status())
        if wait:
            self.wait_ready(timeout)
            if on_state:
                on_state(self.status())
        return self.status()

    def wait_ready(self, timeout: float = 900.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                self.state = "error"
                self.error = f"llama-server exited (code {self.proc.returncode}). {self.tail_log(8)}"
                return False
            if self.healthy():
                self.state = "ready"
                return True
            time.sleep(1.0)
        self.state, self.error = "error", "Timed out waiting for llama-server to load the model."
        return False

    def stop(self) -> dict:
        with self._lock:
            if self.proc is not None and self.proc.poll() is None:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
            self.proc = None
            if self._log_fh:
                self._log_fh.close()
                self._log_fh = None
            self.state, self.error = "stopped", ""
            return self.status()

    def tail_log(self, lines: int = 40) -> str:
        if not self.log_path.exists():
            return ""
        with open(self.log_path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - 16384))
            text = fh.read().decode(errors="replace")
        return "\n".join(text.splitlines()[-lines:])
