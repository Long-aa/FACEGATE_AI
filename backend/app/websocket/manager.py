"""
Real-time WebSocket event broadcaster for FaceGate AI.
Synchronizes recognition events, door statuses, security alerts, and KPI metrics.
Supports Redis Pub/Sub fan-out across workers with automatic in-memory fallback.
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from fastapi import WebSocket
import redis.asyncio as aioredis

from app.core.config import settings

logger = logging.getLogger(__name__)

WS_REDIS_CHANNEL = "facegate:ws:events"
_PRIVILEGED_WS_EVENTS = frozenset({
    "ALERT_NEW",
    "ALERT_UPDATED",
    "ALERT_ESCALATED",
    "ALERT_ACKNOWLEDGED_ALL",
    "DOOR_UPDATE",
    "VIRTUAL_DOOR_STATE_CHANGE",
    "RECOGNITION_EVENT",
    "USER_CREATED",
    "USER_UPDATED",
    "USER_DELETED",
    "KPI_UPDATE",
})


class ConnectionManager:
    """Manages active WebSocket client connections and broadcasts live system events."""

    def __init__(self, redis_url: Optional[str] = None) -> None:
        self.active_connections: List[WebSocket] = []
        self._conn_meta: Dict[int, Dict[str, Optional[str]]] = {}
        self._redis_url = redis_url or settings.REDIS_URL
        self._redis_pub: Optional[aioredis.Redis] = None
        self._subscriber_task: Optional[asyncio.Task] = None
        self._redis_ready: bool = False

    async def start(self) -> None:
        """Start optional Redis Pub/Sub listener for multi-worker event fan-out."""
        if self._subscriber_task and not self._subscriber_task.done():
            return
        try:
            client = aioredis.from_url(
                self._redis_url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=5.0,
            )
            await client.ping()
            self._redis_pub = client
            self._subscriber_task = asyncio.create_task(self._listen_redis())
            self._redis_ready = True
            logger.info("WebSocket ConnectionManager connected to Redis Pub/Sub.")
        except Exception as exc:
            self._redis_ready = False
            self._redis_pub = None
            logger.info(f"Redis Pub/Sub unavailable ({exc}); using local WebSocket broadcast.")

    async def stop(self) -> None:
        """Cleanly stop Redis Pub/Sub background listener."""
        self._redis_ready = False
        if self._subscriber_task and not self._subscriber_task.done():
            self._subscriber_task.cancel()
            try:
                await self._subscriber_task
            except asyncio.CancelledError:
                pass
        self._subscriber_task = None
        if self._redis_pub is not None:
            try:
                await self._redis_pub.aclose()
            except Exception:
                pass
            self._redis_pub = None

    async def _listen_redis(self) -> None:
        """Subscribe to Redis Pub/Sub channel with reconnect backoff and forward events."""
        backoff = 1.0
        while True:
            sub_client: Optional[aioredis.Redis] = None
            pubsub = None
            try:
                sub_client = aioredis.from_url(self._redis_url, decode_responses=True)
                pubsub = sub_client.pubsub()
                await pubsub.subscribe(WS_REDIS_CHANNEL)
                self._redis_ready = True
                backoff = 1.0
                async for raw_msg in pubsub.listen():
                    if raw_msg.get("type") != "message":
                        continue
                    data_str = raw_msg.get("data")
                    if not isinstance(data_str, str):
                        continue
                    try:
                        payload = json.loads(data_str)
                        await self._broadcast_local(payload)
                    except Exception as exc:
                        logger.debug(f"Failed to parse Redis WS payload: {exc}")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"Redis Pub/Sub listener error ({exc}); retrying in {backoff:.0f}s.")
                self._redis_ready = False
                await asyncio.sleep(backoff)
                backoff = min(30.0, backoff * 2.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(WS_REDIS_CHANNEL)
                        await pubsub.aclose()
                    except Exception:
                        pass
                if sub_client is not None:
                    try:
                        await sub_client.aclose()
                    except Exception:
                        pass

    async def connect(
        self,
        websocket: WebSocket,
        role: Optional[str] = None,
        user_id: Optional[str] = None,
    ) -> None:
        await websocket.accept()
        self.active_connections.append(websocket)
        if role is not None or user_id is not None:
            self._conn_meta[id(websocket)] = {
                "role": (role or "STAFF").strip().upper(),
                "user_id": user_id,
            }
        logger.info(f"WebSocket client connected. Total active: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket) -> None:
        self._conn_meta.pop(id(websocket), None)
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
            logger.info(f"WebSocket client disconnected. Total active: {len(self.active_connections)}")

    def _should_deliver(self, connection: WebSocket, message: Dict[str, Any]) -> bool:
        meta = self._conn_meta.get(id(connection))
        if meta is None:
            return True
        role = meta.get("role") or "STAFF"
        if role in ("ADMIN", "SECURITY"):
            return True
        event_type = str(message.get("type") or "").strip().upper()
        if event_type in _PRIVILEGED_WS_EVENTS:
            return False
        data = message.get("data")
        target_uid = data.get("target_user_id") if isinstance(data, dict) else None
        if target_uid and meta.get("user_id") != target_uid:
            return False
        return True

    async def _send_with_timeout(self, connection: WebSocket, message: Dict[str, Any]) -> Optional[WebSocket]:
        try:
            await asyncio.wait_for(connection.send_json(message), timeout=2.0)
            return None
        except Exception as exc:
            logger.warning(f"Failed to send to client: {exc}")
            return connection

    async def _broadcast_local(self, message: Dict[str, Any]) -> None:
        """Send JSON payload concurrently with bounded timeouts to authorized local clients."""
        snapshot = [conn for conn in list(self.active_connections) if self._should_deliver(conn, message)]
        if not snapshot:
            return
        results = await asyncio.gather(
            *(self._send_with_timeout(conn, message) for conn in snapshot),
            return_exceptions=False,
        )
        for dead in results:
            if dead is not None:
                self.disconnect(dead)

    async def broadcast(self, message: Dict[str, Any]) -> None:
        """Broadcast a message payload to all active clients (via Redis Pub/Sub if active, else locally)."""
        if self._redis_ready and self._redis_pub is not None:
            try:
                await self._redis_pub.publish(WS_REDIS_CHANNEL, json.dumps(message, default=str))
                return
            except Exception as exc:
                logger.warning(f"Redis publish failed ({exc}); falling back to local broadcast.")
                self._redis_ready = False

        await self._broadcast_local(message)


# Global singleton instance
ws_manager = ConnectionManager()
