"""
Async HTTP Client bridging FaceGate Backend to the Hardware Device Service (:8002).
Falls back gracefully when Device Service is unreachable so virtual simulation stays intact.
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class DeviceServiceClient:
    """Async HTTP Client for communicating with the Device Service."""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 0.8) -> None:
        self.base_url = (base_url or getattr(settings, "DEVICE_SERVICE_URL", "http://localhost:8002")).rstrip("/")
        self.timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None

    def _headers(self) -> Dict[str, str]:
        return {"X-Internal-Service-Key": getattr(settings, "INTERNAL_SERVICE_KEY", "")}

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def check_health(self) -> Dict[str, Any]:
        try:
            resp = await self._get_client().get(f"{self.base_url}/health")
            if resp.status_code == 200:
                return resp.json()
            return {"status": "unhealthy", "code": resp.status_code}
        except Exception as exc:
            return {"status": "unreachable", "error": str(exc)}

    async def unlock_door(
        self,
        door_id: str,
        duration: int = 5,
        door_name: str = "Cửa",
        relay_pin: Optional[int] = None,
        controller_ip: Optional[str] = None,
        mqtt_topic: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            resp = await self._get_client().post(
                f"{self.base_url}/doors/{door_id}/unlock",
                json={
                    "door_name": door_name,
                    "duration": duration,
                    "relay_pin": relay_pin,
                    "controller_ip": controller_ip,
                    "mqtt_topic": mqtt_topic,
                    "auto_relock": True,
                },
                headers=self._headers(),
            )
            if resp.status_code == 200:
                return resp.json()
        except Exception as exc:
            logger.debug(f"Device Service unlock skipped ({door_id}): {exc}")
        return None

    async def lock_door(
        self,
        door_id: str,
        door_name: str = "Cửa",
        relay_pin: Optional[int] = None,
        controller_ip: Optional[str] = None,
        mqtt_topic: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        try:
            resp = await self._get_client().post(
                f"{self.base_url}/doors/{door_id}/lock",
                json={
                    "door_name": door_name,
                    "duration": 0,
                    "relay_pin": relay_pin,
                    "controller_ip": controller_ip,
                    "mqtt_topic": mqtt_topic,
                    "auto_relock": False,
                },
                headers=self._headers(),
            )
            if resp.status_code == 200:
                return resp.json()
        except Exception as exc:
            logger.debug(f"Device Service lock skipped ({door_id}): {exc}")
        return None

    async def emergency_action(self, action: str, door_ids: List[str]) -> Optional[Dict[str, Any]]:
        """Dispatch batch emergency action ('evacuate', 'lockdown', 'reset')."""
        try:
            resp = await self._get_client().post(
                f"{self.base_url}/doors/emergency/{action}",
                json={"door_ids": door_ids},
                headers=self._headers(),
            )
            if resp.status_code == 200:
                return resp.json()
        except Exception as exc:
            logger.debug(f"Device Service emergency/{action} skipped: {exc}")
        return None


device_client = DeviceServiceClient()
