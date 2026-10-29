"""What builds exist right now: each source repo's file list from Hugging Face.

File lists are cached in ``~/.localcua/models/hub_cache.json`` for a day, so the
model picker opens instantly and works offline (falling back to the built-in
list for repos never fetched).
"""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Optional

import httpx

from localcua.models.catalog import MODELS, Build, ModelSpec, builds_from_tree
from localcua.models.download import _headers

TTL_S = 24 * 3600
API = "https://huggingface.co/api/models/{repo}/tree/main?recursive=true"


class HubIndex:
    def __init__(self, cache_path: Path, client: Optional[httpx.Client] = None):
        self.cache_path = cache_path
        self._client = client
        self._lock = threading.Lock()
        self._cache: dict[str, dict] = {}
        self.refreshing = False
        self.last_error = ""
        if cache_path.exists():
            try:
                self._cache = json.loads(cache_path.read_text())
            except (OSError, ValueError):
                self._cache = {}

    # -- fetching ---------------------------------------------------------------
    def _fetch(self, client: httpx.Client, repo: str) -> Optional[list]:
        resp = client.get(API.format(repo=repo), headers=_headers(), follow_redirects=True)
        if resp.status_code == 404:
            return []
        resp.raise_for_status()
        return [{"path": x["path"], "type": x.get("type", "file"),
                 "size": x.get("size") or (x.get("lfs") or {}).get("size") or 0}
                for x in resp.json()]

    def repos(self) -> list[str]:
        return [s.repo for m in MODELS.values() for s in m.sources]

    def stale(self, repo: str) -> bool:
        entry = self._cache.get(repo)
        return entry is None or time.time() - entry.get("fetched_at", 0) > TTL_S

    def refresh(self, force: bool = False) -> dict:
        """Fetch every source repo's file list (only stale ones unless forced)."""
        todo = [r for r in self.repos() if force or self.stale(r)]
        if not todo:
            return {"fetched": 0, "errors": []}
        self.refreshing = True
        errors: list[str] = []
        own = self._client is None
        client = self._client or httpx.Client(timeout=httpx.Timeout(20.0))
        try:
            def one(repo: str):
                try:
                    return repo, self._fetch(client, repo), None
                except Exception as exc:  # network, rate limit...
                    return repo, None, f"{repo}: {exc}"

            with ThreadPoolExecutor(max_workers=6) as pool:
                results = list(pool.map(one, todo))
            with self._lock:
                for repo, tree, err in results:
                    if err:
                        errors.append(err)
                    elif tree is not None:
                        self._cache[repo] = {"fetched_at": time.time(), "tree": tree}
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.cache_path.with_suffix(".tmp")
                tmp.write_text(json.dumps(self._cache))
                tmp.replace(self.cache_path)
        finally:
            self.refreshing = False
            if own:
                client.close()
        self.last_error = "; ".join(errors[:3])
        return {"fetched": len(todo) - len(errors), "errors": errors}

    def refresh_async(self, force: bool = False, done=None) -> None:
        if self.refreshing:
            return

        def job():
            result = self.refresh(force)
            if done:
                done(result)

        threading.Thread(target=job, name="hub-refresh", daemon=True).start()

    # -- reading ------------------------------------------------------------------
    def fetched_at(self) -> Optional[float]:
        times = [e.get("fetched_at", 0) for e in self._cache.values()]
        return min(times) if times else None

    def builds(self, model: ModelSpec) -> list[Build]:
        out: list[Build] = []
        with self._lock:
            cache = dict(self._cache)
        for source in model.sources:
            entry = cache.get(source.repo)
            if entry is None:
                out.extend(b for b in model.fallback if b.repo == source.repo)
            else:
                out.extend(builds_from_tree(model, source, entry["tree"]))
        out.sort(key=lambda b: (b.backend != "gguf", b.size_gb))
        return out

    def find(self, build_id: str) -> Optional[Build]:
        for model in MODELS.values():
            for b in self.builds(model):
                if b.id == build_id:
                    return b
        return None
