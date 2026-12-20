"""
Distributed alert throttling service for FaceGate AI.
Uses Redis atomic SET NX EX when available so throttling is shared across workers,
and falls back cleanly to a thread-safe in-memory dictionary when Redis is offline.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Dict, Optional

import redis
import redis.asyncio as aioredis

from app.core.config import settings

logger = logging.getLogger(__name__)


class AlertThrottler:
    """
    Rate-limits repeated alert generation per event key to avoid alert storms.
    """

    def __init__(self, redis_url: Optional[str] = None, key_prefix: str = "facegate:alert:throttle:") -> None:
        self._redis_url = redis_url or settings.REDIS_URL
        self._key_prefix = key_prefix
        self._history: Dict[str, float] = {}
        self._lock = threading.Lock()
        self._redis_client: Optional[redis.Redis] = None
        self._redis_retry_after: float = 0.0
        self._async_redis_client: Optional[aioredis.Redis] = None
        self._async_redis_retry_after: float = 0.0

    def _get_redis(self) -> Optional[redis.Redis]:
        """Return a lazy Redis client if Redis is reachable, with brief backoff on failure."""
        now = time.monotonic()
        if now < self._redis_retry_after:
            return None

        if self._redis_client is None:
            try:
                self._redis_client = redis.Redis.from_url(
                    self._redis_url,
                    decode_responses=True,
                    socket_connect_timeout=0.4,
                    socket_timeout=0.4,
                )
            except Exception:
                self._redis_retry_after = now + 15.0
                return None
        return self._redis_client

    def should_trigger(self, key: str, min_interval_seconds: float) -> bool:
        """
        Check whether an alert event key may fire now.

        Args:
            key (str): Context key (e.g., 'unknown_<door_id>').
            min_interval_seconds (float): Cooldown period in seconds.

        Returns:
            bool: True if allowed to trigger, False if throttled.
        """
        if min_interval_seconds <= 0:
            return True

        client = self._get_redis()
        if client is not None:
            try:
                ttl_ms = max(1, int(min_interval_seconds * 1000))
                acquired = client.set(f"{self._key_prefix}{key}", "1", px=ttl_ms, nx=True)
                return bool(acquired)
            except Exception as exc:
                logger.debug(f"Redis throttler fallback to memory: {exc}")
                self._redis_client = None
                self._redis_retry_after = time.monotonic() + 15.0

        now_ts = time.monotonic()
        with self._lock:
            last_entry = self._history.get(key)
            if isinstance(last_entry, tuple):
                last_ts, _ = last_entry
            else:
                last_ts = last_entry

            if len(self._history) > 1000:
                expired_keys = [
                    k for k, v in self._history.items()
                    if (now_ts - (v[0] if isinstance(v, tuple) else v)) > (v[1] if isinstance(v, tuple) else 3600.0)
                ]
                for ek in expired_keys:
                    self._history.pop(ek, None)
                if len(self._history) > 2000:
                    self._history.clear()

            if last_ts is None or (now_ts - last_ts) >= min_interval_seconds:
                self._history[key] = (now_ts, min_interval_seconds)  # type: ignore[assignment]
                return True
            return False

    async def _get_async_redis(self) -> Optional[aioredis.Redis]:
        now = time.monotonic()
        if now < self._async_redis_retry_after:
            return None
        if self._async_redis_client is None:
            try:
                self._async_redis_client = aioredis.from_url(
                    self._redis_url,
                    decode_responses=True,
                    socket_connect_timeout=0.4,
                    socket_timeout=0.4,
                )
            except Exception:
                self._async_redis_retry_after = now + 15.0
                return None
        return self._async_redis_client

    async def async_should_trigger(self, key: str, min_interval_seconds: float) -> bool:
        """Non-blocking async variant for FastAPI async handlers using redis.asyncio."""
        if min_interval_seconds <= 0:
            return True

        client = await self._get_async_redis()
        if client is not None:
            try:
                ttl_ms = max(1, int(min_interval_seconds * 1000))
                acquired = await client.set(f"{self._key_prefix}{key}", "1", px=ttl_ms, nx=True)
                return bool(acquired)
            except Exception as exc:
                logger.debug(f"Async Redis throttler fallback to memory: {exc}")
                self._async_redis_client = None
                self._async_redis_retry_after = time.monotonic() + 15.0

        now_ts = time.monotonic()
        with self._lock:
            last_entry = self._history.get(key)
            last_ts = last_entry[0] if isinstance(last_entry, tuple) else last_entry
            if last_ts is None or (now_ts - last_ts) >= min_interval_seconds:
                self._history[key] = (now_ts, min_interval_seconds)  # type: ignore[assignment]
                return True
            return False

    def reset(self) -> None:
        """Clear in-memory throttling state (primarily for tests)."""
        with self._lock:
            self._history.clear()


alert_throttler = AlertThrottler()
