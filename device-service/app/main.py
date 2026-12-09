"""FaceGate AI Device Service — Hardware Relay, MQTT & Door Sensor Gateway."""
from contextlib import asynccontextmanager
import hmac
import logging
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, Header, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
import httpx
from pydantic import BaseModel, Field

from app.core.config import device_settings
from app.services.relay_driver import relay_driver

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    relay_driver.init_mqtt()
    try:
        yield
    finally:
        relay_driver.shutdown()


app = FastAPI(
    title="FaceGate AI Device Service",
    version="1.0.0",
    description="Hardware relay, MQTT/HTTP controller bridge, and door contact sensor service",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=device_settings.ALLOWED_ORIGINS,
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-Internal-Service-Key"],
)


class RelayCommandRequest(BaseModel):
    door_name: str = "Cửa"
    duration: int = Field(5, ge=0, le=3600)
    relay_pin: Optional[int] = None
    controller_ip: Optional[str] = None
    mqtt_topic: Optional[str] = None
    auto_relock: bool = True


class EmergencyBatchRequest(BaseModel):
    door_ids: List[str] = []


class SensorEventRequest(BaseModel):
    door_id: str
    event: str = Field(..., description="OPEN, CLOSE, HELD, FORCE, RESET_ALARM")


def _verify_internal_key(x_internal_service_key: Optional[str]) -> None:
    expected = device_settings.INTERNAL_SERVICE_KEY or ""
    if (
        not x_internal_service_key
        or not expected
        or not hmac.compare_digest(x_internal_service_key.encode("utf-8"), expected.encode("utf-8"))
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Invalid or missing internal service key")


@app.get("/health")
async def health_check() -> Dict[str, Any]:
    return {
        "status": "healthy",
        "service": device_settings.SERVICE_NAME,
        "mode": device_settings.DEVICE_MODE.upper(),
        "fail_safe": device_settings.FAIL_SAFE_ON_DISCONNECT,
        "managed_doors": len(relay_driver.get_all_telemetry()),
    }


@app.post("/doors/{door_id}/unlock")
async def unlock_door_relay(
    door_id: str,
    payload: RelayCommandRequest,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    res = await relay_driver.actuate_unlock(
        door_id=door_id,
        duration=payload.duration,
        door_name=payload.door_name,
        relay_pin=payload.relay_pin,
        controller_ip=payload.controller_ip,
        mqtt_topic=payload.mqtt_topic,
        auto_relock=payload.auto_relock,
    )
    return {"success": res.get("hardware_dispatched", True), "telemetry": res}


@app.post("/doors/{door_id}/lock")
async def lock_door_relay(
    door_id: str,
    payload: RelayCommandRequest,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    res = await relay_driver.actuate_lock(
        door_id=door_id,
        door_name=payload.door_name,
        relay_pin=payload.relay_pin,
        controller_ip=payload.controller_ip,
        mqtt_topic=payload.mqtt_topic,
    )
    return {"success": True, "telemetry": res}


@app.post("/doors/emergency/evacuate")
async def emergency_evacuate_relays(
    payload: EmergencyBatchRequest,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    results = []
    for did in payload.door_ids:
        results.append(await relay_driver.actuate_unlock(did, duration=0, auto_relock=False))
    return {"success": True, "action": "EMERGENCY_EVACUATE", "affected_doors": len(results)}


@app.post("/doors/emergency/lockdown")
async def emergency_lockdown_relays(
    payload: EmergencyBatchRequest,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    results = []
    for did in payload.door_ids:
        results.append(await relay_driver.actuate_lock(did, reason="EMERGENCY_LOCKDOWN"))
    return {"success": True, "action": "EMERGENCY_LOCKDOWN", "affected_doors": len(results)}


@app.post("/doors/emergency/reset")
async def emergency_reset_relays(
    payload: EmergencyBatchRequest,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    results = []
    for did in payload.door_ids:
        results.append(await relay_driver.actuate_lock(did, reason="EMERGENCY_RESET"))
    return {"success": True, "action": "EMERGENCY_RESET", "affected_doors": len(results)}


@app.get("/doors/telemetry")
async def get_all_telemetry(
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    return {"mode": device_settings.DEVICE_MODE.upper(), "doors": relay_driver.get_all_telemetry()}


@app.get("/doors/{door_id}/telemetry")
async def get_single_telemetry(
    door_id: str,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    _verify_internal_key(x_internal_service_key)
    return relay_driver.get_door_telemetry(door_id)


@app.post("/sensors/event")
async def ingest_hardware_sensor_event(
    payload: SensorEventRequest,
    x_internal_service_key: Optional[str] = Header(default=None),
) -> Dict[str, Any]:
    """Receive hardware door-contact/tamper event and forward to Backend API."""
    _verify_internal_key(x_internal_service_key)
    telemetry = relay_driver.record_sensor_event(payload.door_id, payload.event)
    forwarded = False
    backend_url = device_settings.BACKEND_URL.rstrip("/")
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.post(
                f"{backend_url}/api/v1/doors/{payload.door_id}/hardware-event",
                json={"event": payload.event},
                headers={"X-Internal-Service-Key": device_settings.INTERNAL_SERVICE_KEY},
            )
            forwarded = 200 <= resp.status_code < 300
    except Exception as exc:
        logger.warning(f"Failed forwarding hardware sensor event to backend: {exc}")

    return {"success": True, "forwarded_to_backend": forwarded, "telemetry": telemetry}
