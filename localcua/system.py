"""Facts about this Mac: chip, unified memory, GPU memory limit, llama.cpp."""

from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Optional

IS_MAC = platform.system() == "Darwin"

# Memory macOS itself and your open apps need while the model is loaded.
MACOS_RESERVE_GB = 5.0
RECOMMENDED_RAISED_LIMIT_MARGIN_GB = 5.0


def _sysctl(name: str) -> Optional[str]:
    if not IS_MAC:
        return None
    try:
        out = subprocess.run(["sysctl", "-n", name], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except Exception:
        return None


@dataclass
class SystemInfo:
    is_mac: bool
    apple_silicon: bool
    chip: str
    ram_gb: float
    gpu_limit_gb: float  # what Metal may wire right now
    gpu_limit_raised: bool  # True when iogpu.wired_limit_mb is set by the user
    suggested_gpu_limit_mb: int  # what we suggest raising it to
    llama_server: Optional[str]
    macos_version: str

    def to_dict(self) -> dict:
        return asdict(self)


def default_gpu_fraction(ram_gb: float) -> float:
    # Metal's recommendedMaxWorkingSetSize is ~2/3 of RAM on smaller machines and
    # ~3/4 on 36 GB and larger.
    return 0.75 if ram_gb >= 36 else 0.67


def find_llama_server(configured: str = "") -> Optional[str]:
    if configured and Path(configured).expanduser().exists():
        return str(Path(configured).expanduser())
    found = shutil.which("llama-server")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server"):
        if Path(candidate).exists():
            return candidate
    return None


def detect(configured_llama: str = "") -> SystemInfo:
    ram_bytes = _sysctl("hw.memsize")
    if ram_bytes:
        ram_gb = int(ram_bytes) / 1024**3
    else:
        try:
            import os

            ram_gb = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1024**3
        except (ValueError, OSError, AttributeError):
            ram_gb = 0.0

    chip = _sysctl("machdep.cpu.brand_string") or platform.processor() or platform.machine()
    wired = _sysctl("iogpu.wired_limit_mb")
    raised = bool(wired and wired.isdigit() and int(wired) > 0)
    gpu_limit_gb = int(wired) / 1024 if raised else ram_gb * default_gpu_fraction(ram_gb)
    suggested_mb = int(max(ram_gb - RECOMMENDED_RAISED_LIMIT_MARGIN_GB, ram_gb * 0.67) * 1024)
    return SystemInfo(
        is_mac=IS_MAC,
        apple_silicon=IS_MAC and platform.machine() == "arm64",
        chip=chip,
        ram_gb=round(ram_gb, 1),
        gpu_limit_gb=round(gpu_limit_gb, 1),
        gpu_limit_raised=raised,
        suggested_gpu_limit_mb=suggested_mb,
        llama_server=find_llama_server(configured_llama),
        macos_version=platform.mac_ver()[0] if IS_MAC else "",
    )


def raise_gpu_limit(mb: int) -> tuple[bool, str]:
    """Raise Metal's wired-memory limit until next reboot (asks for your password)."""
    if not IS_MAC:
        return False, "Only available on macOS."
    mb = int(mb)
    script = f'do shell script "sysctl iogpu.wired_limit_mb={mb}" with administrator privileges'
    proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    if proc.returncode != 0:
        return False, proc.stderr.strip() or "Cancelled."
    return True, f"GPU memory limit set to {mb} MB until the next restart."


def notify(title: str, message: str) -> None:
    if not IS_MAC:
        return
    def esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace('"', '\\"')[:200]
    subprocess.Popen(
        ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
