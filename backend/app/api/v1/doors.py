"""
Door access control endpoints for FaceGate AI.
Provides real door management, lock/unlock control with database state persistence,
virtual door simulation, emergency state transitions, and audit logging.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import (
    get_current_active_admin,
    get_current_user,
    get_current_user_or_service,
    require_permission,
)
from app.database.session import get_db
from app.integrations.device_service_client import device_client
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.door import Door
from app.models.user import User
from app.schemas.common import (
    DoorActionResponse,
    DoorCreate,
    DoorOut,
    DoorUpdate,
)
from app.services.virtual_door_service import virtual_door_manager

router = APIRouter()

# ─────────────────────────────────────────────────────────────────────────────
# CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────

DEFAULT_UNLOCK_DURATION_SECONDS: int = 10
DEFAULT_DOOR_STATUS: str = "Online"
DEFAULT_LOCK_STATUS: str = "Locked"


# ─────────────────────────────────────────────────────────────────────────────
# SERIALIZATION HELPER
# ─────────────────────────────────────────────────────────────────────────────

def _format_door_response(door: Door) -> DoorOut:
    """
    Format a Door ORM instance into the DoorOut response schema.

    Args:
        door (Door): Database door entity.

    Returns:
        DoorOut: Formatted Pydantic model.
    """
    return DoorOut(
        id=door.id,
        door_code=door.door_code,
        name=door.name,
        location=door.location,
        door_type=door.door_type,
        status=door.status,
        lock_status=door.lock_status,
        unlock_duration=door.unlock_duration,
        last_activity=door.last_activity,
        last_user_name=door.last_user_name,
        created_at=door.created_at,
    )


_to_door_out = _format_door_response


# ─────────────────────────────────────────────────────────────────────────────
# REQUEST SCHEMAS
# ─────────────────────────────────────────────────────────────────────────────

class SimulateDoorRequest(BaseModel):
    """Payload for simulating hardware door sensor events."""
    event: str = Field(..., description="Sensor event: OPEN, CLOSE, HELD, FORCE, RESET_ALARM")


# ─────────────────────────────────────────────────────────────────────────────
# DOOR CRUD & CONTROL ROUTES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("", response_model=List[DoorOut])
def list_doors(
    q: Optional[str] = Query(None, description="Search keyword in door name or code"),
    status: Optional[str] = Query(None, description="Filter doors by status (Online, Offline)"),
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve all doors from the database with current lock and connectivity status.

    Args:
        q (Optional[str]): Keyword query.
        status (Optional[str]): Online/Offline status filter.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        List[DoorOut]: List of active doors.
    """
    query = db.query(Door).filter(Door.is_deleted == False)

    if q and q.strip():
        search_pattern = f"%{q.strip()}%"
        query = query.filter((Door.name.ilike(search_pattern)) | (Door.door_code.ilike(search_pattern)))

    if status and status.strip():
        query = query.filter(Door.status == status.strip())

    doors = query.order_by(Door.door_code.asc()).all()
    return [_format_door_response(d) for d in doors]


@router.post("", response_model=DoorOut, status_code=status.HTTP_201_CREATED)
def create_door(
    payload: DoorCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Register a new physical access control door point.

    Args:
        payload (DoorCreate): Configuration details for the new door.
        current_user (User): Admin executing door creation.
        db (Session): Database session.

    Returns:
        DoorOut: Created door entity.

    Raises:
        HTTPException: If door code already exists.
    """
    clean_code = payload.door_code.strip().upper()
    if db.query(Door).filter(Door.door_code == clean_code, Door.is_deleted == False).first():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Mã cửa '{clean_code}' đã tồn tại trong hệ thống.",
        )

    door = Door(
        door_code=clean_code,
        name=payload.name.strip(),
        location=payload.location.strip(),
        door_type=payload.door_type,
        unlock_duration=payload.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS,
        relay_pin=payload.relay_pin,
        controller_ip=payload.controller_ip.strip() if payload.controller_ip else None,
        status=DEFAULT_DOOR_STATUS,
        lock_status=DEFAULT_LOCK_STATUS,
    )
    db.add(door)
    db.flush()

    audit = AuditLog(
        action="DOOR_CREATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="door",
        entity_id=door.id,
        details={"door_code": door.door_code, "name": door.name},
    )
    db.add(audit)
    db.commit()
    db.refresh(door)

    return _format_door_response(door)


# ─────────────────────────────────────────────────────────────────────────────
# VIRTUAL DOOR SIMULATION & EMERGENCY ENDPOINTS
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/hardware-health", response_model=Dict[str, Any])
async def get_hardware_bridge_health(
    current_user: User = Depends(require_permission("doors:view")),
) -> Any:
    """Return live connectivity and mode of the Hardware Device Service (:8002)."""
    health = await device_client.check_health()
    return {
        "device_service_url": device_client.base_url,
        "connected": health.get("status") == "healthy",
        "mode": health.get("mode", "VIRTUAL_FALLBACK"),
        "fail_safe": health.get("fail_safe", True),
        "managed_doors": health.get("managed_doors", 0),
        "raw": health,
    }


@router.post("/{door_id}/hardware-event", response_model=Dict[str, Any])
async def ingest_hardware_door_event(
    door_id: str,
    payload: SimulateDoorRequest,
    current_user: User = Depends(get_current_user_or_service),
    db: Session = Depends(get_db),
) -> Any:
    """Ingest real physical contact-sensor/tamper events forwarded from Device Service."""
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()
    if not door:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cửa")

    return await virtual_door_manager.simulate_event(
        door_id=door.id,
        event=payload.event,
        door_name=door.name,
        user_name=current_user.full_name or "Hardware Sensor",
    )


@router.get("/virtual-states", response_model=Dict[str, Any])
def get_all_virtual_door_states(
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve live virtual finite state machine status for all registered doors.

    Args:
        current_user (User): Authenticated operator.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Map of door IDs to their state machine representations.
    """
    doors = db.query(Door).filter(Door.is_deleted == False).all()
    for d in doors:
        virtual_door_manager._ensure_door_init(d.id, d.name, d.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS)
    return virtual_door_manager.get_all_states()


@router.post("/emergency/evacuate", response_model=Dict[str, Any])
async def trigger_emergency_evacuate(
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Trigger emergency evacuation mode to instantly release all access doors.

    Args:
        current_user (User): Admin executing emergency evacuation.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Outcome confirmation with affected doors list.
    """
    doors = db.query(Door).filter(Door.is_deleted == False).all()
    for d in doors:
        virtual_door_manager._ensure_door_init(d.id, d.name, d.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS)

    return await virtual_door_manager.emergency_evacuate(user_name=current_user.full_name)


@router.post("/emergency/lockdown", response_model=Dict[str, Any])
async def trigger_emergency_lockdown(
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Trigger emergency lockdown to rigidly secure and lock all doors across the facility.

    Args:
        current_user (User): Admin executing emergency lockdown.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Lockdown outcome details.
    """
    doors = db.query(Door).filter(Door.is_deleted == False).all()
    for d in doors:
        virtual_door_manager._ensure_door_init(d.id, d.name, d.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS)

    return await virtual_door_manager.emergency_lockdown(user_name=current_user.full_name)


@router.post("/emergency/reset", response_model=Dict[str, Any])
async def reset_emergency_mode(
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Reset emergency mode and restore all doors to normal operational status.

    Args:
        current_user (User): Admin resetting emergency state.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: State restoration report.
    """
    doors = db.query(Door).filter(Door.is_deleted == False).all()
    for d in doors:
        virtual_door_manager._ensure_door_init(d.id, d.name, d.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS)

    return await virtual_door_manager.emergency_reset(user_name=current_user.full_name)


# ─────────────────────────────────────────────────────────────────────────────
# SINGLE DOOR DETAIL & MANIPULATION
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/{door_id}", response_model=DoorOut)
def get_door(
    door_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve single door details by ID or Door Code.

    Args:
        door_id (str): Door UUID or code.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        DoorOut: Door details.

    Raises:
        HTTPException: If door not found.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cửa",
        )
    return _format_door_response(door)


@router.put("/{door_id}", response_model=DoorOut)
def update_door(
    door_id: str,
    payload: DoorUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Update door attributes, location, and relay settings.

    Args:
        door_id (str): Door identifier to update.
        payload (DoorUpdate): Updated fields.
        current_user (User): Admin performing update.
        db (Session): Database session.

    Returns:
        DoorOut: Updated door entity.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cửa",
        )

    if payload.name is not None:
        door.name = payload.name
    if payload.location is not None:
        door.location = payload.location
    if payload.door_type is not None:
        door.door_type = payload.door_type
    if payload.status is not None:
        door.status = payload.status
    if payload.unlock_duration is not None:
        door.unlock_duration = payload.unlock_duration
    if payload.relay_pin is not None:
        door.relay_pin = payload.relay_pin
    if payload.controller_ip is not None:
        door.controller_ip = payload.controller_ip

    db.commit()
    db.refresh(door)
    return _format_door_response(door)


@router.delete("/{door_id}")
def delete_door(
    door_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """
    Soft-delete a door point and unlink referencing cameras.

    Args:
        door_id (str): Door identifier to delete.
        current_user (User): Admin performing deletion.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Confirmation message.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cửa",
        )

    db.query(Camera).filter(Camera.door_id == door.id).update({Camera.door_id: None}, synchronize_session=False)

    audit = AuditLog(
        action="DOOR_DELETE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="door",
        entity_id=door.id,
        details={"door_code": door.door_code, "name": door.name},
    )
    db.add(audit)
    door.is_deleted = True
    db.commit()

    return {"success": True, "message": f"Đã xóa cửa {door.name}"}


@router.post("/{door_id}/unlock", response_model=DoorActionResponse)
async def unlock_door(
    door_id: str,
    current_user: Optional[User] = Depends(require_permission("doors:control")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Remotely actuate unlocking of a physical door with automated countdown relock.

    Args:
        door_id (str): Door identifier to unlock.
        current_user (Optional[User]): Operator requesting unlock.
        db (Session): Database session.

    Returns:
        DoorActionResponse: Action outcome and lock status.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cửa",
        )

    now = datetime.now(timezone.utc)
    user_name = current_user.full_name if current_user else "Admin"

    door.lock_status = "Unlocked"
    door.last_activity = now
    door.last_user_name = user_name

    audit = AuditLog(
        action="DOOR_UNLOCK_MANUAL",
        user_id=current_user.id if current_user else None,
        user_name=user_name,
        entity_type="door",
        entity_id=door.id,
        details={"door_code": door.door_code, "action": "UNLOCK", "duration": door.unlock_duration},
    )
    db.add(audit)
    db.commit()

    # Trigger Virtual Door State Machine countdown
    await virtual_door_manager.unlock(
        door_id=door.id,
        door_name=door.name,
        duration=door.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS,
        user_name=user_name,
    )

    return DoorActionResponse(
        success=True,
        door_id=door.id,
        lock_status="Unlocked",
        message=f"Đã kích hoạt mở cửa '{door.name}' thành công (Tự khóa lại sau {door.unlock_duration}s).",
    )


@router.post("/{door_id}/lock", response_model=DoorActionResponse)
async def lock_door(
    door_id: str,
    current_user: Optional[User] = Depends(require_permission("doors:control")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Remotely lock a door immediately.

    Args:
        door_id (str): Door identifier to lock.
        current_user (Optional[User]): Operator requesting lock.
        db (Session): Database session.

    Returns:
        DoorActionResponse: Action confirmation.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy cửa",
        )

    now = datetime.now(timezone.utc)
    user_name = current_user.full_name if current_user else "Admin"

    door.lock_status = "Locked"
    door.last_activity = now

    audit = AuditLog(
        action="DOOR_LOCK_MANUAL",
        user_id=current_user.id if current_user else None,
        user_name=user_name,
        entity_type="door",
        entity_id=door.id,
        details={"door_code": door.door_code, "action": "LOCK"},
    )
    db.add(audit)
    db.commit()

    await virtual_door_manager.lock(
        door_id=door.id,
        door_name=door.name,
        user_name=user_name,
    )

    return DoorActionResponse(
        success=True,
        door_id=door.id,
        lock_status="Locked",
        message=f"Đã khóa cửa '{door.name}'.",
    )


@router.get("/{door_id}/virtual-state", response_model=Dict[str, Any])
def get_virtual_door_state(
    door_id: str,
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Retrieve live state machine telemetry for a specific virtual door.

    Args:
        door_id (str): Door identifier.
        current_user (User): Current user session.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Door state machine attributes.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cửa")

    return virtual_door_manager.get_state(door.id, door.name, door.unlock_duration or DEFAULT_UNLOCK_DURATION_SECONDS)


@router.post("/{door_id}/simulate", response_model=Dict[str, Any])
async def simulate_door_event(
    door_id: str,
    payload: SimulateDoorRequest,
    current_user: User = Depends(require_permission("doors:control")),
    db: Session = Depends(get_db),
) -> Any:
    """
    Simulate hardware sensor and door contact state transitions.

    Args:
        door_id (str): Door identifier to simulate event on.
        payload (SimulateDoorRequest): Event type (OPEN, CLOSE, HELD, FORCE, RESET_ALARM).
        current_user (User): Current operator session.
        db (Session): Database session.

    Returns:
        Dict[str, Any]: Simulated event outcome report.
    """
    door = db.query(Door).filter(
        ((Door.id == door_id) | (Door.door_code == door_id)),
        Door.is_deleted == False,
    ).first()

    if not door:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cửa")

    return await virtual_door_manager.simulate_event(
        door_id=door.id,
        event=payload.event,
        door_name=door.name,
        user_name=current_user.full_name,
    )
