"""
Virtual Door State Machine Service for FaceGate AI.
Provides complete software-only access control simulation without requiring physical relays or sensors:
- Multi-state door state machine (LOCKED, UNLOCKING, OPEN, HELD_OPEN_WARNING, FORCED_OPEN_ALARM, EMERGENCY_UNLOCKED, EMERGENCY_LOCKED)
- Sensor event simulation (DOOR_OPEN, DOOR_CLOSE, DOOR_HELD, DOOR_FORCE, RESET_ALARM)
- Auto-relock timers and held-open duration tracking
- Real-time WebSocket broadcasting and automatic DB Alert generation on breach
"""
import asyncio
from datetime import datetime, timezone
from enum import Enum
import json
import logging
import time
from typing import Any, Dict, Optional

import redis

from app.core.config import settings
from app.integrations.device_service_client import device_client
from app.websocket.manager import ws_manager

logger = logging.getLogger(__name__)

DEFAULT_HELD_OPEN_THRESHOLD_SECONDS: int = 15
VIRTUAL_DOORS_REDIS_HASH = "facegate:virtual_doors:state"
VIRTUAL_DOORS_GEN_PREFIX = "facegate:virtual_doors:gen:"


class VirtualDoorState(str, Enum):
    LOCKED = "LOCKED"
    UNLOCKING = "UNLOCKING"
    OPEN = "OPEN"
    HELD_OPEN_WARNING = "HELD_OPEN_WARNING"
    FORCED_OPEN_ALARM = "FORCED_OPEN_ALARM"
    EMERGENCY_UNLOCKED = "EMERGENCY_UNLOCKED"
    EMERGENCY_LOCKED = "EMERGENCY_LOCKED"


class VirtualDoorManager:
    """Distributed Redis-backed + in-memory fallback state machine manager for all virtual doors."""

    def __init__(self, redis_url: Optional[str] = None):
        # door_id -> dict of state info
        self._doors: Dict[str, Dict[str, Any]] = {}
        # door_id -> running asyncio.Task
        self._tasks: Dict[str, asyncio.Task] = {}
        # door_id -> monotonic generation counter preventing stale timer races
        self._generations: Dict[str, int] = {}
        self._redis_url = redis_url or settings.REDIS_URL
        self._redis_client: Optional[redis.Redis] = None
        self._redis_retry_after: float = 0.0

    def _get_redis(self) -> Optional[redis.Redis]:
        now = time.monotonic()
        if now < self._redis_retry_after:
            return None
        if self._redis_client is None:
            try:
                client = redis.Redis.from_url(
                    self._redis_url,
                    decode_responses=True,
                    socket_connect_timeout=0.3,
                    socket_timeout=0.3,
                )
                client.ping()
                self._redis_client = client
            except Exception:
                self._redis_client = None
                self._redis_retry_after = now + 15.0
                return None
        return self._redis_client

    def _sync_door_to_redis(self, door_id: str) -> None:
        client = self._get_redis()
        if client is None or door_id not in self._doors:
            return
        try:
            client.hset(VIRTUAL_DOORS_REDIS_HASH, door_id, json.dumps(self._doors[door_id], default=str))
        except Exception:
            self._redis_client = None
            self._redis_retry_after = time.monotonic() + 15.0

    def _load_door_from_redis(self, door_id: str) -> Optional[Dict[str, Any]]:
        client = self._get_redis()
        if client is None:
            return None
        try:
            raw = client.hget(VIRTUAL_DOORS_REDIS_HASH, door_id)
            if raw:
                data = json.loads(raw)
                if isinstance(data, dict):
                    self._doors[door_id] = data
                    return data
        except Exception:
            self._redis_client = None
            self._redis_retry_after = time.monotonic() + 15.0
        return None

    def _get_generation(self, door_id: str) -> int:
        client = self._get_redis()
        if client is not None:
            try:
                raw = client.get(f"{VIRTUAL_DOORS_GEN_PREFIX}{door_id}")
                if raw is not None:
                    return int(raw)
            except Exception:
                self._redis_client = None
                self._redis_retry_after = time.monotonic() + 15.0
        return self._generations.get(door_id, 0)

    def _bump_generation(self, door_id: str) -> int:
        client = self._get_redis()
        if client is not None:
            try:
                gen = int(client.incr(f"{VIRTUAL_DOORS_GEN_PREFIX}{door_id}"))
                self._generations[door_id] = gen
                return gen
            except Exception:
                self._redis_client = None
                self._redis_retry_after = time.monotonic() + 15.0
        gen = self._generations.get(door_id, 0) + 1
        self._generations[door_id] = gen
        return gen

    def _ensure_door_init(self, door_id: str, door_name: str = "Cửa", unlock_duration: int = 5) -> Dict[str, Any]:
        if door_id not in self._doors:
            loaded = self._load_door_from_redis(door_id)
            if loaded is not None:
                return loaded
            self._doors[door_id] = {
                "door_id": door_id,
                "door_name": door_name,
                "state": VirtualDoorState.LOCKED.value,
                "contact_sensor": "CLOSED",
                "lock_bolt": "LOCKED",
                "alarm_active": False,
                "alarm_message": None,
                "countdown_seconds": 0,
                "unlock_duration": unlock_duration,
                "last_event": "INITIALIZED",
                "last_updated": datetime.now(timezone.utc).isoformat(),
            }
            self._sync_door_to_redis(door_id)
        return self._doors[door_id]

    def get_state(self, door_id: str, door_name: str = "Cửa", unlock_duration: int = 5) -> Dict[str, Any]:
        """Get the current virtual state of a door (prefers latest Redis state in HA)."""
        loaded = self._load_door_from_redis(door_id)
        d = loaded if loaded is not None else self._ensure_door_init(door_id, door_name, unlock_duration)
        return {k: v for k, v in d.items()}

    def get_all_states(self) -> Dict[str, Dict[str, Any]]:
        """Get states for all initialized doors across all HA workers."""
        client = self._get_redis()
        if client is not None:
            try:
                raw_all = client.hgetall(VIRTUAL_DOORS_REDIS_HASH)
                for did, raw_json in raw_all.items():
                    try:
                        parsed = json.loads(raw_json)
                        if isinstance(parsed, dict):
                            self._doors[did] = parsed
                    except Exception:
                        pass
            except Exception:
                self._redis_client = None
                self._redis_retry_after = time.monotonic() + 15.0
        return {k: {k2: v2 for k2, v2 in v.items()} for k, v in self._doors.items()}

    async def _broadcast_state(self, door_id: str):
        """Sync state to Redis and broadcast state update to WebSocket clients."""
        self._sync_door_to_redis(door_id)
        door_info = self._doors.get(door_id)
        if not door_info:
            return
        try:
            await ws_manager.broadcast({
                "type": "VIRTUAL_DOOR_STATE_CHANGE",
                "data": door_info,
            })
            # Also broadcast classic DOOR_UPDATE for legacy widgets
            is_unlocked = door_info["state"] in (
                VirtualDoorState.UNLOCKING.value,
                VirtualDoorState.OPEN.value,
                VirtualDoorState.HELD_OPEN_WARNING.value,
                VirtualDoorState.EMERGENCY_UNLOCKED.value,
            )
            await ws_manager.broadcast({
                "type": "DOOR_UPDATE",
                "data": {
                    "door_id": door_id,
                    "door_name": door_info["door_name"],
                    "lock_status": "Unlocked" if is_unlocked else "Locked",
                    "duration": door_info["countdown_seconds"],
                    "action": door_info["last_event"],
                    "state": door_info["state"],
                }
            })
        except Exception as e:
            logger.debug(f"Broadcast failed: {e}")

    async def unlock(
        self,
        door_id: str,
        door_name: str = "Cửa",
        duration: int = 10,
        user_name: str = "Hệ thống",
        sync_db: bool = True,
    ) -> Dict[str, Any]:
        """Trigger timed unlock sequence (e.g. from face recognition or manual unlock)."""
        d = self._ensure_door_init(door_id, door_name, duration)
        
        # Cancel previous timer if any
        if door_id in self._tasks and not self._tasks[door_id].done():
            self._tasks[door_id].cancel()
        gen = self._bump_generation(door_id)

        d["state"] = VirtualDoorState.UNLOCKING.value
        d["lock_bolt"] = "UNLOCKED"
        d["alarm_active"] = False
        d["alarm_message"] = None
        d["countdown_seconds"] = duration
        d["last_event"] = f"UNLOCK_REQUEST ({user_name})"
        d["last_updated"] = datetime.now(timezone.utc).isoformat()

        # Update database & hardware relay bridge (best-effort; skip duplicate DB lock write if caller already committed)
        if sync_db:
            await asyncio.to_thread(self._sync_db_lock_status, door_id, "Unlocked", user_name)
        await device_client.unlock_door(door_id=door_id, duration=duration, door_name=d["door_name"])
        await self._broadcast_state(door_id)

        # Start countdown background task
        async def _countdown_and_relock():
            try:
                for rem in range(duration, 0, -1):
                    if self._get_generation(door_id) != gen:
                        return
                    d["countdown_seconds"] = rem
                    self._sync_door_to_redis(door_id)
                    await asyncio.sleep(1)
                if self._get_generation(door_id) != gen:
                    return
                # If door was never opened, or finished, auto-lock
                if d["state"] == VirtualDoorState.UNLOCKING.value:
                    d["state"] = VirtualDoorState.LOCKED.value
                    d["lock_bolt"] = "LOCKED"
                    d["countdown_seconds"] = 0
                    d["last_event"] = "AUTO_RELOCK"
                    d["last_updated"] = datetime.now(timezone.utc).isoformat()
                    await asyncio.to_thread(self._sync_db_lock_status, door_id, "Locked", "Hệ thống tự động")
                    await self._broadcast_state(door_id)
            except asyncio.CancelledError:
                pass

        task = asyncio.create_task(_countdown_and_relock())
        self._tasks[door_id] = task
        return d

    async def lock(self, door_id: str, door_name: str = "Cửa", user_name: str = "Hệ thống") -> Dict[str, Any]:
        """Immediately force lock the door."""
        d = self._ensure_door_init(door_id, door_name)
        if door_id in self._tasks and not self._tasks[door_id].done():
            self._tasks[door_id].cancel()
        self._bump_generation(door_id)

        d["state"] = VirtualDoorState.LOCKED.value
        d["lock_bolt"] = "LOCKED"
        d["contact_sensor"] = "CLOSED"
        d["alarm_active"] = False
        d["alarm_message"] = None
        d["countdown_seconds"] = 0
        d["last_event"] = f"MANUAL_LOCK ({user_name})"
        d["last_updated"] = datetime.now(timezone.utc).isoformat()

        await asyncio.to_thread(self._sync_db_lock_status, door_id, "Locked", user_name)
        await device_client.lock_door(door_id=door_id, door_name=d["door_name"])
        await self._broadcast_state(door_id)
        return d

    async def _start_held_open_monitor(self, door_id: str, threshold_seconds: int = DEFAULT_HELD_OPEN_THRESHOLD_SECONDS) -> None:
        """Automatically transition OPEN -> HELD_OPEN_WARNING if door remains open past threshold."""
        if door_id in self._tasks and not self._tasks[door_id].done():
            self._tasks[door_id].cancel()
        gen = self._bump_generation(door_id)

        async def _held_open_watcher() -> None:
            try:
                await asyncio.sleep(max(1, threshold_seconds))
                if self._get_generation(door_id) != gen:
                    return
                d = self._load_door_from_redis(door_id) or self._doors.get(door_id)
                if d and d["state"] == VirtualDoorState.OPEN.value and d["contact_sensor"] == "OPEN":
                    d["state"] = VirtualDoorState.HELD_OPEN_WARNING.value
                    d["alarm_active"] = True
                    d["alarm_message"] = f"CẢNH BÁO: Cửa {d['door_name']} bị giữ mở quá {threshold_seconds}s!"
                    d["last_event"] = "SENSOR: AUTO_HELD_OPEN_WARNING"
                    d["last_updated"] = datetime.now(timezone.utc).isoformat()
                    await asyncio.to_thread(
                        self._create_security_alert,
                        door_id=door_id,
                        door_name=d["door_name"],
                        alert_type="Giữ cửa quá lâu (Door Held Open)",
                        description=d["alarm_message"],
                        severity="WARNING",
                        event_code="DOOR_HELD_OPEN",
                    )
                    await self._broadcast_state(door_id)
            except asyncio.CancelledError:
                pass

        self._tasks[door_id] = asyncio.create_task(_held_open_watcher())

    async def simulate_event(self, door_id: str, event: str, door_name: str = "Cửa", user_name: str = "Admin") -> Dict[str, Any]:
        """
        Simulate hardware sensor and tamper events:
        - DOOR_OPEN (or OPEN): Door physically opened.
        - DOOR_CLOSE (or CLOSE): Door physically closed.
        - DOOR_HELD (or HELD): Door propped/held open past threshold.
        - DOOR_FORCE (or FORCE): Physical break-in without unlock!
        - RESET_ALARM: Reset alarm and lock.
        """
        d = self._ensure_door_init(door_id, door_name)
        evt = event.upper().strip()

        if evt in ("DOOR_OPEN", "OPEN"):
            # If door was locked, this is an UNAUTHORIZED FORCED ENTRY!
            if d["lock_bolt"] == "LOCKED":
                d["state"] = VirtualDoorState.FORCED_OPEN_ALARM.value
                d["contact_sensor"] = "OPEN"
                d["alarm_active"] = True
                d["alarm_message"] = f"CẢNH BÁO: Phát hiện mở cửa trái phép khi chốt đang khóa tại {d['door_name']}!"
                d["last_event"] = "SENSOR: FORCED_ENTRY_DETECTED"
                await asyncio.to_thread(
                    self._create_security_alert,
                    door_id=door_id,
                    door_name=d["door_name"],
                    alert_type="Cạy cửa trái phép (Forced Entry)",
                    description=d["alarm_message"],
                    severity="CRITICAL",
                )
            else:
                # Authorized passage -> start automatic held-open safety watchdog
                d["state"] = VirtualDoorState.OPEN.value
                d["contact_sensor"] = "OPEN"
                d["last_event"] = "SENSOR: DOOR_OPENED"
                await self._start_held_open_monitor(door_id)

        elif evt in ("DOOR_CLOSE", "CLOSE"):
            # Door closed -> bolt locks immediately
            if door_id in self._tasks and not self._tasks[door_id].done():
                self._tasks[door_id].cancel()
            self._bump_generation(door_id)
            d["state"] = VirtualDoorState.LOCKED.value
            d["contact_sensor"] = "CLOSED"
            d["lock_bolt"] = "LOCKED"
            d["countdown_seconds"] = 0
            d["alarm_active"] = False
            d["alarm_message"] = None
            d["last_event"] = "SENSOR: DOOR_CLOSED"
            await asyncio.to_thread(self._sync_db_lock_status, door_id, "Locked", "Cảm biến tiếp điểm đóng")

        elif evt in ("DOOR_HELD", "HELD"):
            # Door held open too long
            d["state"] = VirtualDoorState.HELD_OPEN_WARNING.value
            d["contact_sensor"] = "OPEN"
            d["alarm_active"] = True
            d["alarm_message"] = f"CẢNH BÁO: Cửa {d['door_name']} bị giữ mở quá thời gian quy định!"
            d["last_event"] = "SENSOR: DOOR_HELD_OPEN_WARNING"
            await asyncio.to_thread(
                self._create_security_alert,
                door_id=door_id,
                door_name=d["door_name"],
                alert_type="Giữ cửa quá lâu (Door Held Open)",
                description=d["alarm_message"],
                severity="WARNING",
            )

        elif evt in ("DOOR_FORCE", "FORCE"):
            # Force simulated alarm
            d["state"] = VirtualDoorState.FORCED_OPEN_ALARM.value
            d["contact_sensor"] = "OPEN"
            d["alarm_active"] = True
            d["alarm_message"] = f"BÁO ĐỘNG ĐỎ: Phá khóa/Cạy cửa trái phép tại {d['door_name']}!"
            d["last_event"] = "SENSOR: TAMPER_FORCE_ALARM"
            await asyncio.to_thread(
                self._create_security_alert,
                door_id=door_id,
                door_name=d["door_name"],
                alert_type="Báo động phá khóa (Door Forced)",
                description=d["alarm_message"],
                severity="CRITICAL",
            )

        elif evt in ("RESET_ALARM", "RESET"):
            # Reset alarm
            self._bump_generation(door_id)
            d["state"] = VirtualDoorState.LOCKED.value
            d["contact_sensor"] = "CLOSED"
            d["lock_bolt"] = "LOCKED"
            d["alarm_active"] = False
            d["alarm_message"] = None
            d["countdown_seconds"] = 0
            d["last_event"] = f"ALARM_RESET ({user_name})"
            await asyncio.to_thread(self._sync_db_lock_status, door_id, "Locked", user_name)

        else:
            d["last_event"] = f"UNKNOWN_SIMULATION_EVENT ({evt})"

        d["last_updated"] = datetime.now(timezone.utc).isoformat()
        await self._broadcast_state(door_id)
        return d

    async def emergency_evacuate(self, user_name: str = "Admin") -> Dict[str, Any]:
        """Release all doors for fire / emergency evacuation."""
        all_doors = self.get_all_states()
        for door_id in all_doors.keys():
            d = self._doors[door_id]
            if door_id in self._tasks and not self._tasks[door_id].done():
                self._tasks[door_id].cancel()
            self._bump_generation(door_id)
            d["state"] = VirtualDoorState.EMERGENCY_UNLOCKED.value
            d["lock_bolt"] = "UNLOCKED"
            d["alarm_active"] = True
            d["alarm_message"] = "CHẾ ĐỘ SƠ TÁN KHẨN CẤP: Toàn bộ cửa đã mở khóa tự do!"
            d["last_event"] = f"EMERGENCY_EVACUATE ({user_name})"
            d["last_updated"] = datetime.now(timezone.utc).isoformat()
            await asyncio.to_thread(self._sync_db_lock_status, door_id, "Unlocked", user_name)
            await self._broadcast_state(door_id)

        await device_client.emergency_action("evacuate", list(self._doors.keys()))
        await asyncio.to_thread(
            self._create_security_alert,
            door_id=None,
            door_name="Toàn hệ thống",
            alert_type="Kích hoạt sơ tán khẩn cấp",
            description=f"Toàn bộ hệ thống cửa đã được mở khóa bởi {user_name} để phục vụ sơ tán.",
            severity="CRITICAL",
        )
        return {"success": True, "action": "EMERGENCY_EVACUATE", "affected_doors": len(self._doors)}

    async def emergency_lockdown(self, user_name: str = "Admin") -> Dict[str, Any]:
        """Strict security lockdown of all doors."""
        all_doors = self.get_all_states()
        for door_id in all_doors.keys():
            d = self._doors[door_id]
            if door_id in self._tasks and not self._tasks[door_id].done():
                self._tasks[door_id].cancel()
            self._bump_generation(door_id)
            d["state"] = VirtualDoorState.EMERGENCY_LOCKED.value
            d["lock_bolt"] = "LOCKED"
            d["contact_sensor"] = "CLOSED"
            d["alarm_active"] = True
            d["alarm_message"] = "CHẾ ĐỘ PHONG TỎA KHẨN CẤP: Toàn bộ cửa bị khóa cứng!"
            d["last_event"] = f"EMERGENCY_LOCKDOWN ({user_name})"
            d["last_updated"] = datetime.now(timezone.utc).isoformat()
            await asyncio.to_thread(self._sync_db_lock_status, door_id, "Locked", user_name)
            await self._broadcast_state(door_id)

        await device_client.emergency_action("lockdown", list(self._doors.keys()))
        await asyncio.to_thread(
            self._create_security_alert,
            door_id=None,
            door_name="Toàn hệ thống",
            alert_type="Kích hoạt phong tỏa khẩn cấp",
            description=f"Phong tỏa khẩn cấp toàn bộ cửa bởi {user_name}. Mọi quyền ra vào tạm thời ngưng hiệu lực.",
            severity="CRITICAL",
        )
        return {"success": True, "action": "EMERGENCY_LOCKDOWN", "affected_doors": len(self._doors)}

    async def emergency_reset(self, user_name: str = "Admin") -> Dict[str, Any]:
        """Reset emergency modes and return all doors to normal LOCKED."""
        all_doors = self.get_all_states()
        for door_id in all_doors.keys():
            d = self._doors[door_id]
            if door_id in self._tasks and not self._tasks[door_id].done():
                self._tasks[door_id].cancel()
            self._bump_generation(door_id)
            d["state"] = VirtualDoorState.LOCKED.value
            d["lock_bolt"] = "LOCKED"
            d["contact_sensor"] = "CLOSED"
            d["alarm_active"] = False
            d["alarm_message"] = None
            d["countdown_seconds"] = 0
            d["last_event"] = f"EMERGENCY_RESET ({user_name})"
            d["last_updated"] = datetime.now(timezone.utc).isoformat()
            await asyncio.to_thread(self._sync_db_lock_status, door_id, "Locked", user_name)
            await self._broadcast_state(door_id)

        await device_client.emergency_action("reset", list(self._doors.keys()))
        return {"success": True, "action": "EMERGENCY_RESET", "affected_doors": len(self._doors)}

    def _sync_db_lock_status(self, door_id: str, lock_status: str, user_name: str):
        """Update Door lock_status in PostgreSQL database."""
        try:
            from app.database.session import SessionLocal
            from app.models.door import Door
            db = SessionLocal()
            try:
                door = db.query(Door).filter((Door.id == door_id) | (Door.door_code == door_id)).first()
                if door:
                    door.lock_status = lock_status
                    door.last_activity = datetime.now(timezone.utc)
                    door.last_user_name = user_name
                    db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
        except Exception as e:
            logger.debug(f"DB sync lock_status error: {e}")

    def _create_security_alert(
        self,
        door_id: Optional[str],
        door_name: str,
        alert_type: str,
        description: str,
        severity: str,
        event_code: Optional[str] = None,
    ):
        """Record an SLA-tracked incident in PostgreSQL via Phase 2 AlertEngine and broadcast."""
        try:
            from app.database.session import SessionLocal
            from app.models.door import Door
            from app.services.alert_engine import create_or_correlate_incident

            resolved_code = event_code
            if not resolved_code:
                lower = alert_type.lower()
                if "cạy cửa" in lower or "forced" in lower or "phá khóa" in lower:
                    resolved_code = "FORCED_ENTRY"
                elif "giữ cửa" in lower or "held" in lower:
                    resolved_code = "DOOR_HELD_OPEN"
                elif "sơ tán" in lower or "evacuate" in lower:
                    resolved_code = "EMERGENCY_EVACUATE"
                elif "phong tỏa" in lower or "lockdown" in lower:
                    resolved_code = "EMERGENCY_LOCKDOWN"
                else:
                    resolved_code = "FORCED_ENTRY" if severity == "CRITICAL" else "DOOR_HELD_OPEN"

            db = SessionLocal()
            try:
                door_obj = None
                if door_id:
                    door_obj = db.query(Door).filter((Door.id == door_id) | (Door.door_code == door_id)).first()

                create_or_correlate_incident(
                    db,
                    event_code=resolved_code,
                    alert_type=alert_type,
                    description=description,
                    location=door_obj.location if door_obj else door_name,
                    door=door_obj,
                    door_id=door_id,
                    door_name=door_name,
                    dedup_window_seconds=0 if resolved_code in ("FORCED_ENTRY", "EMERGENCY_EVACUATE", "EMERGENCY_LOCKDOWN") else 60,
                    commit=True,
                )
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()
        except Exception as e:
            logger.debug(f"Failed to create alert in DB: {e}")


# Singleton instance
virtual_door_manager = VirtualDoorManager()

