"""Small cache facade: Redis when configured, otherwise a bounded in-process TTL cache. Keys embed the metadata identity."""

from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any

from otflens.config import get_settings
from otflens.observability import CACHE_EVENTS


class _MemoryCache:
    def __init__(self, max_items: int = 512):
        self.data: dict[str, tuple[float, str]] = {}
        self.max = max_items
        self.lock = threading.Lock()

    def get(self, key: str) -> str | None:
        with self.lock:
            item = self.data.get(key)
            if not item:
                return None
            if item[0] < time.time():
                self.data.pop(key, None)
                return None
            return item[1]

    def set(self, key: str, value: str, ttl: int) -> None:
        with self.lock:
            if len(self.data) >= self.max:
                oldest = min(self.data, key=lambda k: self.data[k][0])
                self.data.pop(oldest, None)
            self.data[key] = (time.time() + ttl, value)

    def delete_prefix(self, prefix: str) -> int:
        with self.lock:
            keys = [k for k in self.data if k.startswith(prefix)]
            for k in keys:
                del self.data[k]
            return len(keys)


_memory = _MemoryCache()
_redis = None
_redis_checked = False


def _client():
    global _redis, _redis_checked
    if _redis_checked:
        return _redis
    _redis_checked = True
    url = get_settings().redis_url
    if url:
        try:
            import redis

            r = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2, decode_responses=True)
            r.ping()
            _redis = r
        except Exception:  # noqa: BLE001 - falls back to memory; readiness reports redis state separately
            _redis = None
    return _redis


def reset_cache_clients() -> None:
    global _redis, _redis_checked
    _redis, _redis_checked = None, False
    _memory.data.clear()


def redis_status() -> dict[str, Any]:
    if not get_settings().redis_url:
        return {"configured": False, "ok": True, "mode": "memory"}
    c = _client()
    if c is None:
        return {"configured": True, "ok": False, "mode": "memory-fallback"}
    try:
        c.ping()
        return {"configured": True, "ok": True, "mode": "redis"}
    except Exception:  # noqa: BLE001
        return {"configured": True, "ok": False, "mode": "memory-fallback"}


def make_key(kind: str, metadata_location: str, **params: Any) -> str:
    ph = hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()[:16]
    mh = hashlib.sha256(metadata_location.encode()).hexdigest()[:24]
    return f"otflens:{kind}:{mh}:{ph}"


def get_json(key: str, kind: str = "generic") -> Any | None:
    raw = None
    c = _client()
    try:
        raw = c.get(key) if c else _memory.get(key)
    except Exception:  # noqa: BLE001
        raw = _memory.get(key)
    CACHE_EVENTS.labels(kind, "hit" if raw else "miss").inc()
    return json.loads(raw) if raw else None


def set_json(key: str, value: Any, ttl: int | None = None) -> None:
    ttl = ttl or get_settings().cache_ttl_seconds
    raw = json.dumps(value, default=str)
    c = _client()
    try:
        if c:
            c.set(key, raw, ex=ttl)
            return
    except Exception:  # noqa: BLE001
        pass
    _memory.set(key, raw, ttl)


def invalidate_metadata(metadata_location: str) -> int:
    mh = hashlib.sha256(metadata_location.encode()).hexdigest()[:24]
    n = _memory.delete_prefix("otflens:")  # in-memory entries are cheap to drop wholesale
    c = _client()
    if c:
        try:
            for k in c.scan_iter(match=f"otflens:*:{mh}:*", count=500):
                c.delete(k)
                n += 1
        except Exception:  # noqa: BLE001
            pass
    return n
