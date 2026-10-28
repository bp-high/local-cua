"""Resumable Hugging Face downloads with progress reporting."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

import httpx

from localcua.models.catalog import ModelSpec, Variant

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


@dataclass
class ModelFiles:
    model: Path
    mmproj: Path

    def exist(self) -> bool:
        return self.model.exists() and self.mmproj.exists()


def files_for(models_dir: Path, model: ModelSpec, variant: Variant) -> ModelFiles:
    return ModelFiles(
        model=local_path(models_dir, variant.repo, variant.filename),
        mmproj=local_path(models_dir, model.mmproj_repo, model.mmproj_file),
    )


def download_model(
    models_dir: Path,
    model: ModelSpec,
    variant: Variant,
    progress: Optional[ProgressCb] = None,
    cancel: Optional[threading.Event] = None,
    client: Optional[httpx.Client] = None,
) -> ModelFiles:
    files = files_for(models_dir, model, variant)
    download_file(model.mmproj_repo, model.mmproj_file, files.mmproj,
                  label="vision encoder", progress=progress, cancel=cancel, client=client)
    download_file(variant.repo, variant.filename, files.model,
                  label=f"{model.name} {variant.quant}", progress=progress, cancel=cancel,
                  client=client)
    return files
