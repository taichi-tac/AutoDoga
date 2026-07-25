"""Pexels API client with on-disk cache and fallback chain.

Used to fetch B-roll videos / photos keyed off section keywords. The
fallback chain is:
  1. Video search → first landscape HD candidate, length within bounds
  2. Photo search → first landscape candidate (rendered as still image)
  3. None — caller falls back to a deterministic slide-only scene
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests

PEXELS_API_BASE = "https://api.pexels.com"
DEFAULT_TIMEOUT = 12.0


@dataclass
class BrollAsset:
    """Local path to a fetched B-roll asset plus its source attribution."""

    path: Path
    kind: str  # "video" | "photo"
    pexels_id: int
    photographer: str
    photographer_url: str
    duration_seconds: float | None = None


class PexelsUnavailable(RuntimeError):
    pass


class PexelsClient:
    def __init__(
        self,
        api_key: str | None = None,
        cache_dir: Path | None = None,
        max_cache_mb: int = 1024,
    ) -> None:
        self.api_key = api_key or os.environ.get("PEXELS_API_KEY", "")
        if not self.api_key:
            raise PexelsUnavailable(
                "PEXELS_API_KEY is not set. Either export it or pass --no-broll."
            )
        self.cache_dir = cache_dir or (
            Path.home() / ".cache" / "video-style-kit" / "pexels"
        )
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_cache_mb = max_cache_mb
        self._session = requests.Session()
        self._session.headers["Authorization"] = self.api_key

    # ── Public API ────────────────────────────────────────────────────

    def fetch_for_keywords(
        self,
        queries: list[str],
        prefer: str = "video",
        min_seconds: float = 5.0,
        max_seconds: float = 20.0,
    ) -> BrollAsset | None:
        """Try each query (translated to lowercase ASCII if needed) and
        return the first successful asset. Returns None on full failure."""
        for q in queries:
            if not q.strip():
                continue
            if prefer == "video":
                hit = self._search_video(q, min_seconds, max_seconds)
                if hit:
                    return hit
                hit = self._search_photo(q)
                if hit:
                    return hit
            else:
                hit = self._search_photo(q)
                if hit:
                    return hit
                hit = self._search_video(q, min_seconds, max_seconds)
                if hit:
                    return hit
        return None

    # ── Internals ─────────────────────────────────────────────────────

    def _search_video(
        self, query: str, min_seconds: float, max_seconds: float
    ) -> BrollAsset | None:
        try:
            resp = self._session.get(
                f"{PEXELS_API_BASE}/videos/search",
                params={
                    "query": query,
                    "per_page": 10,
                    "orientation": "landscape",
                    "size": "medium",
                },
                timeout=DEFAULT_TIMEOUT,
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"[pexels] video search failed for {query!r}: {e}")
            return None
        data = resp.json()
        for v in data.get("videos", []):
            dur = float(v.get("duration", 0))
            if not (min_seconds <= dur <= max_seconds * 3):
                # We'll trim to the scene length later; still want short-ish
                continue
            files = v.get("video_files", [])
            picked = _pick_video_file(files)
            if not picked:
                continue
            url = picked["link"]
            local = self._cache_path(url, ".mp4")
            if not local.exists():
                if not self._download(url, local):
                    continue
            return BrollAsset(
                path=local,
                kind="video",
                pexels_id=v["id"],
                photographer=v.get("user", {}).get("name", "unknown"),
                photographer_url=v.get("user", {}).get("url", ""),
                duration_seconds=dur,
            )
        return None

    def _search_photo(self, query: str) -> BrollAsset | None:
        try:
            resp = self._session.get(
                f"{PEXELS_API_BASE}/v1/search",
                params={
                    "query": query,
                    "per_page": 8,
                    "orientation": "landscape",
                    "size": "large",
                },
                timeout=DEFAULT_TIMEOUT,
            )
            resp.raise_for_status()
        except requests.RequestException as e:
            print(f"[pexels] photo search failed for {query!r}: {e}")
            return None
        data = resp.json()
        for p in data.get("photos", []):
            url = p.get("src", {}).get("large2x") or p.get("src", {}).get("large")
            if not url:
                continue
            local = self._cache_path(url, ".jpg")
            if not local.exists():
                if not self._download(url, local):
                    continue
            return BrollAsset(
                path=local,
                kind="photo",
                pexels_id=p["id"],
                photographer=p.get("photographer", "unknown"),
                photographer_url=p.get("photographer_url", ""),
            )
        return None

    def _cache_path(self, url: str, suffix: str) -> Path:
        h = hashlib.sha256(url.encode("utf-8")).hexdigest()[:16]
        return self.cache_dir / f"{h}{suffix}"

    def _download(self, url: str, dst: Path) -> bool:
        try:
            with self._session.get(url, timeout=60.0, stream=True) as r:
                r.raise_for_status()
                tmp = dst.with_suffix(dst.suffix + ".tmp")
                with tmp.open("wb") as f:
                    for chunk in r.iter_content(chunk_size=64 * 1024):
                        f.write(chunk)
                tmp.rename(dst)
            self._maybe_evict()
            return True
        except Exception as e:
            print(f"[pexels] download failed: {e}")
            return False

    def _maybe_evict(self) -> None:
        files = sorted(
            self.cache_dir.glob("*"),
            key=lambda p: p.stat().st_atime,
        )
        total_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)
        while total_mb > self.max_cache_mb and files:
            victim = files.pop(0)
            try:
                victim.unlink()
            except OSError:
                pass
            total_mb = sum(f.stat().st_size for f in files) / (1024 * 1024)


def _pick_video_file(files: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer 1920x1080 H264; fall back to anything landscape."""
    preferred: list[dict[str, Any]] = []
    fallback: list[dict[str, Any]] = []
    for f in files:
        w = int(f.get("width") or 0)
        h = int(f.get("height") or 0)
        if not w or not h:
            continue
        if f.get("file_type") != "video/mp4":
            continue
        if w >= h and 720 <= h <= 1080:
            preferred.append(f)
        elif w > h:
            fallback.append(f)
    pool = preferred or fallback
    pool.sort(key=lambda f: abs(int(f["height"]) - 1080))
    return pool[0] if pool else None
