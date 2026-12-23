"""Resumable Hugging Face downloads with progress reporting."""

from __future__ import annotations

import json
import os
import posixpath
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

import httpx

from localcua.models.catalog import Build

CHUNK = 1024 * 1024
ProgressCb = Callable[[str, int, int], None]  # (label, bytes_done, bytes_total)


class DownloadCancelled(Exception):
    pass


def hf_url(repo: str, filename: str, revision: str = "main") -> str:
    return f"https://huggingface.co/{repo}/resolve/{revision}/{quote(filename)}"


def local_path(models_dir: Path, repo: str, filename: str) -> Path:
    return models_dir / repo.replace("/", "__") / filename


def _headers() -> dict:
    token = os.environ.get("HF_TOKEN") or os.environ.get("HUGGING_FACE_HUB_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def remote_size(client: httpx.Client, url: str) -> Optional[int]:
    resp = client.head(url, headers=_headers(), follow_redirects=True)
    resp.raise_for_status()
    for key in ("x-linked-size", "content-length"):
        if key in resp.headers:
            try:
                return int(resp.headers[key])
            except ValueError:
                pass
    return None


def download_file(
    repo: str,
    filename: str,
    dest: Path,
    label: str = "",
    progress: Optional[ProgressCb] = None,
    cancel: Optional[threading.Event] = None,
    client: Optional[httpx.Client] = None,
    retries: int = 6,
) -> Path:
    """Download ``repo/filename`` to ``dest``, resuming a previous partial download."""
    label = label or filename
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part")
    url = hf_url(repo, filename)
    own_client = client is None
    client = client or httpx.Client(timeout=httpx.Timeout(30.0, read=120.0))
    try:
        total = remote_size(client, url)
        if dest.exists() and (total is None or dest.stat().st_size == total):
            if progress:
                progress(label, dest.stat().st_size, dest.stat().st_size)
            return dest

        attempt = 0
        while True:
            offset = part.stat().st_size if part.exists() else 0
            if total is not None and offset > total:
                part.unlink()
                offset = 0
            if total is not None and offset == total:
                break
            headers = _headers()
            if offset:
                headers["Range"] = f"bytes={offset}-"
            try:
                with client.stream("GET", url, headers=headers, follow_redirects=True) as resp:
                    if resp.status_code == 416:  # already complete
                        break
                    resp.raise_for_status()
                    mode = "ab"
                    if offset and resp.status_code != 206:
                        offset, mode = 0, "wb"  # server ignored Range
                    if total is None:
                        length = resp.headers.get("content-length")
                        total = offset + int(length) if length else None
                    done = offset
                    last = 0.0
                    # Unbuffered iteration: everything received is on disk before
                    # a dropped connection, so the resume offset is exact.
                    with open(part, mode, buffering=CHUNK) as fh:
                        for chunk in resp.iter_bytes():
                            if cancel is not None and cancel.is_set():
                                raise DownloadCancelled(label)
                            fh.write(chunk)
                            done += len(chunk)
                            now = time.monotonic()
                            if progress and now - last > 0.25:
                                progress(label, done, total or 0)
                                last = now
                break
            except DownloadCancelled:
                raise
            except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (401, 403, 404):
                    raise
                attempt += 1
                if attempt > retries:
                    raise
                time.sleep(min(2**attempt, 30))

        if total is not None and part.stat().st_size != total:
            raise IOError(f"{label}: expected {total} bytes, got {part.stat().st_size}")
        part.replace(dest)
        if progress:
            size = dest.stat().st_size
            progress(label, size, size)
        return dest
    finally:
        if own_client:
            client.close()


# -- files you already have elsewhere ---------------------------------------------------

# Folders where you may already keep model files. A file there with the same name and
# exact size is linked into place instead of being downloaded again.
LOCAL_COPY_DIRS = ("~/models", "~/.cache/huggingface/hub")


def find_local_copy(filename: str, size: int, roots: Optional[tuple[str, ...]] = None) -> Optional[Path]:
    name = posixpath.basename(filename)
    if not name or size <= 0:
        return None
    for root in LOCAL_COPY_DIRS if roots is None else roots:
        base = Path(root).expanduser()
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            if name not in filenames:
                continue
            path = Path(dirpath, name).resolve()  # the Hugging Face cache links to blobs
            try:
                if path.is_file() and path.stat().st_size == size:
                    return path
            except OSError:
                continue
    return None


def link_local_copy(dest: Path, filename: str, size: int,
                    roots: Optional[tuple[str, ...]] = None) -> Optional[Path]:
    """Put an identical file you already have at ``dest``: a hard link, which takes no
    extra disk space, or a symlink across volumes. Returns the file it used."""
    if dest.exists() or dest.is_symlink():
        return None
    src = find_local_copy(filename, size, roots)
    if src is None:
        return None
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.link(src, dest)
    except OSError:
        dest.symlink_to(src)
    return src


# -- builds: what to fetch, where it lives, what is on disk --------------------------

REGISTRY = "downloads.json"


@dataclass
class BuildFiles:
    weights: list[Path]  # gguf shards, or every file of an MLX model folder
    mmproj: Optional[Path]  # gguf vision encoder
    primary: Path  # what the server loads: first gguf shard, or the MLX folder

    def all(self) -> list[Path]:
        return self.weights + ([self.mmproj] if self.mmproj else [])

    def exist(self) -> bool:
        return all(p.exists() for p in self.all())


def build_files(models_dir: Path, build: Build) -> BuildFiles:
    weights = [local_path(models_dir, build.repo, f["path"]) for f in build.files]
    mmproj = (local_path(models_dir, build.mmproj_repo, build.mmproj_file)
              if build.backend == "gguf" and build.mmproj_file else None)
    if build.backend == "mlx":
        primary = local_path(models_dir, build.repo, build.subdir) if build.subdir \
            else models_dir / build.repo.replace("/", "__")
    else:
        primary = weights[0]
    return BuildFiles(weights=weights, mmproj=mmproj, primary=primary)


def _registry_path(models_dir: Path) -> Path:
    return models_dir / REGISTRY


def read_registry(models_dir: Path) -> dict[str, dict]:
    path = _registry_path(models_dir)
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _write_registry(models_dir: Path, reg: dict) -> None:
    models_dir.mkdir(parents=True, exist_ok=True)
    tmp = _registry_path(models_dir).with_suffix(".tmp")
    tmp.write_text(json.dumps(reg, indent=2))
    tmp.replace(_registry_path(models_dir))


_registry_lock = threading.Lock()


def _register(models_dir: Path, build: Build, complete: bool) -> None:
    with _registry_lock:
        reg = read_registry(models_dir)
        entry = reg.get(build.id, {})
        entry.update(build=build.to_dict(), complete=complete,
                     updated_at=time.time(), started_at=entry.get("started_at", time.time()))
        reg[build.id] = entry
        _write_registry(models_dir, reg)


def _on_disk(path: Path) -> int:
    part = path.with_name(path.name + ".part")
    return (path.stat().st_size if path.exists() else 0) + (part.stat().st_size if part.exists() else 0)


def list_downloads(models_dir: Path) -> list[dict]:
    """Every build you have downloaded or started downloading, with its size on disk."""
    out = []
    for build_id, entry in read_registry(models_dir).items():
        build = Build.from_dict(entry["build"])
        files = build_files(models_dir, build)
        complete = files.exist()
        out.append({
            "build": build.to_dict(),
            "complete": complete,
            "partial": not complete and any(_on_disk(p) for p in files.all()),
            "disk_gb": round(sum(_on_disk(p) for p in files.weights) / 1e9, 2),
            "updated_at": entry.get("updated_at"),
        })
    out.sort(key=lambda d: d["updated_at"] or 0, reverse=True)
    return out


def delete_build(models_dir: Path, build: Build) -> float:
    """Remove a build's files (and its vision encoder unless another build uses it).
    Returns the gigabytes freed."""
    files = build_files(models_dir, build)
    freed = 0
    with _registry_lock:
        reg = read_registry(models_dir)
        reg.pop(build.id, None)
        shared = set()
        for entry in reg.values():
            other = build_files(models_dir, Build.from_dict(entry["build"]))
            shared.update(str(p) for p in other.all())
        targets = list(files.weights)
        if files.mmproj and str(files.mmproj) not in shared:
            targets.append(files.mmproj)
        for p in targets:
            for q in (p, p.with_name(p.name + ".part")):
                if (q.exists() or q.is_symlink()) and str(q) not in shared:
                    # A link to a file you keep elsewhere frees nothing; that file stays.
                    if not q.is_symlink() and q.stat().st_nlink <= 1:
                        freed += q.stat().st_size
                    q.unlink()
        # tidy empty folders up to the models directory
        for p in targets:
            parent = p.parent
            while parent != models_dir and parent.is_dir() and models_dir in parent.parents:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        _write_registry(models_dir, reg)
    return round(freed / 1e9, 2)


def download_build(
    models_dir: Path,
    build: Build,
    progress: Optional[ProgressCb] = None,
    cancel: Optional[threading.Event] = None,
    client: Optional[httpx.Client] = None,
) -> BuildFiles:
    """Download every file of a build (and its vision encoder), resuming partial files.
    ``progress`` reports bytes across the whole build."""
    files = build_files(models_dir, build)
    jobs: list[tuple[str, str, Path, int]] = []
    if files.mmproj is not None:
        jobs.append((build.mmproj_repo, build.mmproj_file, files.mmproj, build.mmproj_size))
    big_last = sorted(zip(build.files, files.weights), key=lambda fp: fp[0]["size"])
    jobs += [(build.repo, f["path"], p, f["size"]) for f, p in big_last]
    total = sum(j[3] for j in jobs)
    _register(models_dir, build, complete=False)
    done_before = 0
    label = f"{build.quant} ({build.source})"
    for i, (repo, name, dest, size) in enumerate(jobs, 1):
        def report(_label, done, _total, base=done_before):
            if progress:
                progress(f"{label}: file {i} of {len(jobs)}", base + done, max(total, base + done))
        link_local_copy(dest, name, size)
        download_file(repo, name, dest, label=label, progress=report, cancel=cancel, client=client)
        done_before += dest.stat().st_size
    _register(models_dir, build, complete=True)
    if progress:
        progress(label, done_before, done_before)
    return files
