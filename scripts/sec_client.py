"""Shared rate-limited, cached SEC EDGAR HTTP client (< 10 req/s official limit)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

DEFAULT_MAX_RPS = 6.0
DEFAULT_CACHE_DIR = Path(__file__).resolve().parents[1] / ".sector-cache" / "sp500_sec"


class RateLimiter:
    """Thread-safe token-spacing limiter enforcing an aggregate requests-per-second ceiling."""

    def __init__(self, max_rps: float = DEFAULT_MAX_RPS) -> None:
        if max_rps <= 0 or max_rps >= 10.0:
            raise ValueError("max_rps must be > 0 and strictly below SEC's 10 req/s limit")
        self._min_interval = 1.0 / max_rps
        self._lock = threading.Lock()
        self._next_allowed = 0.0

    def acquire(self) -> float:
        with self._lock:
            now = time.monotonic()
            wait = max(0.0, self._next_allowed - now)
            self._next_allowed = max(now, self._next_allowed) + self._min_interval
        if wait > 0:
            time.sleep(wait)
        return wait


_GLOBAL_LIMITER = RateLimiter(DEFAULT_MAX_RPS)


def get_sec_user_agent(explicit: str = "") -> str:
    agent = (explicit or os.environ.get("SEC_USER_AGENT", "")).strip()
    if not agent or "@" not in agent:
        raise ValueError("SEC_USER_AGENT must identify the project and include a contact email.")
    return agent


def fetch_cached(
    url: str,
    *,
    user_agent: str,
    cache_dir: Path | None = DEFAULT_CACHE_DIR,
    cache_ttl_seconds: float | None = None,
    max_retries: int = 4,
    limiter: RateLimiter = _GLOBAL_LIMITER,
    stats: dict[str, int] | None = None,
) -> tuple[bytes, bool]:
    """Fetch URL with shared SEC rate limiting, exponential backoff, and optional disk cache.

    Returns (payload_bytes, from_cache).
    """
    cache_path: Path | None = None
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]
        cache_path = cache_dir / f"{digest}.bin"
        if cache_path.exists():
            age = time.time() - cache_path.stat().st_mtime
            if cache_ttl_seconds is None or age <= cache_ttl_seconds:
                if stats is not None:
                    stats["cache_hits"] = stats.get("cache_hits", 0) + 1
                return cache_path.read_bytes(), True

    last_err: Exception | None = None
    for attempt in range(max_retries):
        limiter.acquire()
        if stats is not None:
            stats["network_requests"] = stats.get("network_requests", 0) + 1
        req = Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept-Encoding": "identity",
                "Accept": "application/json, text/csv, */*",
            },
        )
        try:
            with urlopen(req, timeout=30) as resp:
                raw = resp.read()
            if cache_path is not None:
                cache_path.write_bytes(raw)
            return raw, False
        except HTTPError as exc:
            last_err = exc
            if exc.code == 429 or 500 <= exc.code < 600:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                delay = float(retry_after) if (retry_after and retry_after.isdigit()) else (2.0 ** attempt)
                time.sleep(min(delay, 30.0))
                continue
            raise
        except (URLError, TimeoutError, OSError) as exc:
            last_err = exc
            time.sleep(min(2.0 ** attempt, 15.0))
    raise RuntimeError(f"SEC fetch failed after {max_retries} attempts for {url}: {last_err}")


def fetch_json(url: str, **kwargs: Any) -> tuple[Any, bool]:
    raw, cached = fetch_cached(url, **kwargs)
    return json.loads(raw.decode("utf-8")), cached
