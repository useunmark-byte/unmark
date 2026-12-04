"""In-memory sliding-window rate limiter (single server). Move to Redis if we run several servers."""
from __future__ import annotations

import os
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

_hits: dict[str, deque[float]] = defaultdict(deque)
_lock = threading.Lock()


def reset() -> None:
    with _lock:
        _hits.clear()


def client_ip(request: Request) -> str:
    """Real visitor IP. Behind Cloudflare set UNMARK_TRUST_PROXY=1 so we read CF-Connecting-IP."""
    if os.environ.get("UNMARK_TRUST_PROXY") == "1":
        ip = request.headers.get("cf-connecting-ip")
        if ip:
            return ip.strip()
    return request.client.host if request.client else "unknown"


def check(key: str, limit: int, window_seconds: int) -> None:
    """Record one hit; raise 429 if more than `limit` hits fall inside the window."""
    now = time.monotonic()
    with _lock:
        q = _hits[key]
        while q and now - q[0] > window_seconds:
            q.popleft()
        if len(q) >= limit:
            retry = max(int(window_seconds - (now - q[0])) + 1, 1)
            raise HTTPException(429, "Too many requests. Please slow down.", headers={"Retry-After": str(retry)})
        q.append(now)
