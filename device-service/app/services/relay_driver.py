"""Hardware Relay & Door Contact Driver for FaceGate AI Device Service.
Supports SIMULATION, HTTP_RELAY (ESP32/controller REST), and MQTT broker modes.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from typing import Any, Dict, Optional

import httpx

from app.core.config import device_settings

logger = logging.getLogger(__name__)


class RelayDriverManager:
    """Manages physical/simulated door relay actuation and contact sensor state."""

    def __init__(self) -> None:
        self._relays: Dict[str, Dict[str, Any]] = {}
        self._relock_tasks: Dict[str, asyncio.Task] = {}
        self._mqtt_client: Any = None

    def init_mqtt(self) -> None:
        """Connect optional MQTT client when DEVICE_MODE=MQTT and broker host is set."""
        if device_settings.DEVICE_MODE.upper() != "MQTT" or not device_settings.MQTT_BROKER_HOST:
            return
        try:
            import paho.mqtt.client as mqtt

            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
            if device_settings.MQTT_USERNAME and device_settings.MQTT_PASSWORD:
                client.username_pw_set(device_settings.MQTT_USERNAME, device_settings.MQTT_PASSWORD)
            client.connect(device_settings.MQTT_BROKER_HOST, device_settings.MQTT_BROKER_PORT, keepalive=60)
            client.loop_start()
            self._mqtt_client = client
            logger.info(
                f"Device Service connected to MQTT broker {device_settings.MQTT_BROKER_HOST}:{device_settings.MQTT_BROKER_PORT}"
            )
        except Exception as exc:
            logger.warning(f"MQTT connection unavailable ({exc}); continuing in safe fallback mode.")
            self._mqtt_client = None

    def shutdown(self) -> None:
        for task in self._relock_tasks.values():
            if not task.done():
                task.cancel()
        self._relock_tasks.clear()
        if self._mqtt_client is not None:
            try:
                self._mqtt_client.loop_stop()
                self._mqtt_client.disconnect()
            except Exception:
                pass
            self._mqtt_client = None

    def _ensure_relay(
        self,
        door_id: str,
        door_name: str = "Cửa",
        relay_pin: Optional[int] = None,
        controller_ip: Optional[str] = None,
        mqtt_topic: Optional[str] = None,
    ) -> Dict[str, Any]:
        if door_id not in self._relays:
            self._relays[door_id] = {
                "door_id": door_id,
                "door_name": door_name,
                "relay_state": "LOCKED",
                "contact_sensor": "CLOSED",
                "relay_pin": relay_pin,
                "controller_ip": controller_ip,
                "mqtt_topic": mqtt_topic or f"{device_settings.MQTT_TOPIC_PREFIX}/{door_id}/cmd",
                "mode": device_settings.DEVICE_MODE.upper(),
                "last_command": "INIT",
                "last_heartbeat": datetime.now(timezone.utc).isoformat(),
            }
        else:
            rec = self._relays[door_id]
            if door_name:
                rec["door_name"] = door_name
            if relay_pin is not None:
                rec["relay_pin"] = relay_pin
            if controller_ip:
                rec["controller_ip"] = controller_ip
            if mqtt_topic:
                rec["mqtt_topic"] = mqtt_topic
        return self._relays[door_id]

    async def _dispatch_hardware_command(self, rec: Dict[str, Any], action: str, duration: int = 0) -> bool:
        """Dispatch command to MQTT or HTTP relay controller if configured."""
        mode = device_settings.DEVICE_MODE.upper()
        payload = {
            "door_id": rec["door_id"],
            "action": action,
            "relay_pin": rec.get("relay_pin"),
            "duration_seconds": duration,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

        if mode == "MQTT" and self._mqtt_client is not None:
            try:
                topic = rec.get("mqtt_topic") or f"{device_settings.MQTT_TOPIC_PREFIX}/{rec['door_id']}/cmd"
                self._mqtt_client.publish(topic, json.dumps(payload), qos=1)
                return True
            except Exception as exc:
                logger.warning(f"MQTT publish failed for {rec['door_id']}: {exc}")
                return False

        if mode == "HTTP_RELAY" and rec.get("controller_ip"):
            ctrl = str(rec["controller_ip"]).rstrip("/")
            url = ctrl if ctrl.startswith("http") else f"http://{ctrl}/relay"
            try:
                async with httpx.AsyncClient(timeout=2.0) as client:
                    resp = await client.post(url, json=payload)
                    return 200 <= resp.status_code < 300
            except Exception as exc:
                logger.warning(f"HTTP relay call failed ({url}): {exc}")
                return False

        return True  # SIMULATION mode succeeds immediately

    async def actuate_unlock(
        self,
        door_id: str,
        duration: int = 5,
        door_name: str = "Cửa",
        relay_pin: Optional[int] = None,
        controller_ip: Optional[str] = None,
        mqtt_topic: Optional[str] = None,
        auto_relock: bool = True,
    ) -> Dict[str, Any]:
        rec = self._ensure_relay(door_id, door_name, relay_pin, controller_ip, mqtt_topic)
        if door_id in self._relock_tasks and not self._relock_tasks[door_id].done():
            self._relock_tasks[door_id].cancel()

        hardware_ok = await self._dispatch_hardware_command(rec, "UNLOCK", duration=duration)
        if not hardware_ok and device_settings.FAIL_SAFE_ON_DISCONNECT:
            rec["relay_state"] = "LOCKED"
            rec["last_command"] = "UNLOCK_FAILED_FAILSAFE"
            rec["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
            return {**rec, "hardware_dispatched": False}

        rec["relay_state"] = "UNLOCKED"
        rec["last_command"] = f"UNLOCK ({duration}s)"
        rec["last_heartbeat"] = datetime.now(timezone.utc).isoformat()

        if auto_relock and duration > 0:
            async def _auto_relock() -> None:
                try:
                    await asyncio.sleep(duration)
                    await self.actuate_lock(door_id, door_name=rec["door_name"], reason="AUTO_RELOCK")
                except asyncio.CancelledError:
                    pass

            self._relock_tasks[door_id] = asyncio.create_task(_auto_relock())

        return {**rec, "hardware_dispatched": hardware_ok}

    async def actuate_lock(
        self,
        door_id: str,
        door_name: str = "Cửa",
        relay_pin: Optional[int] = None,
        controller_ip: Optional[str] = None,
        mqtt_topic: Optional[str] = None,
        reason: str = "MANUAL_LOCK",
    ) -> Dict[str, Any]:
        rec = self._ensure_relay(door_id, door_name, relay_pin, controller_ip, mqtt_topic)
        if door_id in self._relock_tasks and not self._relock_tasks[door_id].done():
            self._relock_tasks[door_id].cancel()

        hardware_ok = await self._dispatch_hardware_command(rec, "LOCK", duration=0)
        rec["relay_state"] = "LOCKED"
        rec["last_command"] = reason
        rec["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
        return {**rec, "hardware_dispatched": hardware_ok}

    def record_sensor_event(self, door_id: str, event: str) -> Dict[str, Any]:
        rec = self._ensure_relay(door_id)
        evt = event.upper().strip()
        if evt in ("DOOR_OPEN", "OPEN", "DOOR_FORCE", "FORCE", "DOOR_HELD", "HELD"):
            rec["contact_sensor"] = "OPEN"
        elif evt in ("DOOR_CLOSE", "CLOSE", "RESET_ALARM", "RESET"):
            rec["contact_sensor"] = "CLOSED"
        rec["last_command"] = f"SENSOR:{evt}"
        rec["last_heartbeat"] = datetime.now(timezone.utc).isoformat()
        return dict(rec)

    def get_all_telemetry(self) -> Dict[str, Dict[str, Any]]:
        return {k: dict(v) for k, v in self._relays.items()}

    def get_door_telemetry(self, door_id: str) -> Dict[str, Any]:
        return dict(self._ensure_relay(door_id))


relay_driver = RelayDriverManager()
