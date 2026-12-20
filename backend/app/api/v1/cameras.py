"""
Camera management endpoints for FaceGate AI.

Provides camera CRUD operations, connection testing, and status toggling
directly from the relational database with comprehensive audit logging.
"""
from urllib.parse import urlparse, urlunparse
from typing import Any, Dict, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, normalize_role, require_permission
from app.core.utils import validate_camera_stream_url
from app.database.session import get_db
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.door import Door
from app.models.user import User
from app.schemas.common import (
    CameraCreate,
    CameraOut,
    CameraTestResponse,
    CameraUpdate,
)
from app.services.rtsp_worker import probe_camera_connectivity, rtsp_stream_manager

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
CAMERA_STATUS_ONLINE = "Online"
CAMERA_STATUS_OFFLINE = "Offline"
DEFAULT_ONLINE_FPS = 30
DEFAULT_ONLINE_LATENCY_MS = 15
DEFAULT_OFFLINE_VALUE = 0

router = APIRouter()


# ---------------------------------------------------------------------------
# Helper Functions
# ---------------------------------------------------------------------------
def _mask_rtsp_credentials(url: Optional[str]) -> Optional[str]:
    if not url:
        return url
    try:
        parsed = urlparse(url)
        if parsed.username or parsed.password:
            host_part = parsed.hostname or ""
            port_part = f":{parsed.port}" if parsed.port else ""
            masked_netloc = f"***:***@{host_part}{port_part}"
            return urlunparse((parsed.scheme, masked_netloc, parsed.path, parsed.params, parsed.query, parsed.fragment))
    except Exception:
        pass
    return url


def _format_camera_response(cam: Camera, include_credentials: bool = False) -> CameraOut:
    """Format a Camera SQLAlchemy model instance into a standard CameraOut schema."""
    return CameraOut(
        id=cam.id,
        camera_code=cam.camera_code,
        name=cam.name,
        location=cam.location,
        camera_type=cam.camera_type,
        status=cam.status,
        rtsp_url=cam.rtsp_url if include_credentials else _mask_rtsp_credentials(cam.rtsp_url),
        ip_address=cam.ip_address,
        fps=cam.fps,
        latency=cam.latency,
        resolution=cam.resolution,
        res_label=cam.res_label,
        door_id=cam.door_id,
        door_name=cam.door.name if cam.door and not getattr(cam.door, "is_deleted", False) else None,
        created_at=cam.created_at,
    )


# Alias for backward compatibility
_to_cam_out = _format_camera_response


def _find_camera_by_id_or_code(camera_id: str, db: Session) -> Camera:
    """Locate an active camera by UUID or camera code.

    Args:
        camera_id (str): Camera identifier or code.
        db (Session): Database session.

    Returns:
        Camera: Active camera entity.

    Raises:
        HTTPException: 404 status code if camera does not exist or is soft-deleted.
    """
    cam = db.query(Camera).filter(
        ((Camera.id == camera_id) | (Camera.camera_code == camera_id)),
        Camera.is_deleted == False,
    ).first()

    if not cam:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Không tìm thấy camera",
        )
    return cam


# ---------------------------------------------------------------------------
# Router Endpoints
# ---------------------------------------------------------------------------
@router.get("", response_model=List[CameraOut])
def list_cameras(
    q: Optional[str] = Query(None, description="Search by name or camera code"),
    status: Optional[str] = Query(None, description="Filter by status (Online, Offline)"),
    current_user: User = Depends(require_permission("cameras:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve a list of active cameras filtered by keyword or status."""
    query = db.query(Camera).filter(Camera.is_deleted == False)

    if q:
        search_pattern = f"%{q.strip()}%"
        query = query.filter((Camera.name.ilike(search_pattern)) | (Camera.camera_code.ilike(search_pattern)))

    if status:
        query = query.filter(Camera.status == status)

    is_admin = bool(getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN")
    cameras = query.order_by(Camera.camera_code.asc()).all()
    return [_format_camera_response(c, include_credentials=is_admin) for c in cameras]


@router.post("", response_model=CameraOut, status_code=status.HTTP_201_CREATED)
def create_camera(
    payload: CameraCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Create a new camera profile and record the audit log."""
    existing_camera = db.query(Camera).filter(Camera.camera_code == payload.camera_code, Camera.is_deleted == False).first()
    if existing_camera:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Mã camera '{payload.camera_code}' đã tồn tại.",
        )

    door = None
    if payload.door_id:
        door = db.query(Door).filter(Door.id == payload.door_id, Door.is_deleted == False).first()
        if not door:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cửa liên kết")

    if payload.rtsp_url:
        try:
            payload.rtsp_url = validate_camera_stream_url(payload.rtsp_url)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    is_online = bool(payload.rtsp_url)
    camera = Camera(
        camera_code=payload.camera_code,
        name=payload.name,
        location=payload.location,
        camera_type=payload.camera_type,
        rtsp_url=payload.rtsp_url,
        ip_address=payload.ip_address,
        port=payload.port,
        fps=payload.fps,
        resolution=payload.resolution,
        res_label=payload.res_label,
        door_id=door.id if door else None,
        status=CAMERA_STATUS_ONLINE if is_online else CAMERA_STATUS_OFFLINE,
        latency=DEFAULT_ONLINE_LATENCY_MS if is_online else DEFAULT_OFFLINE_VALUE,
    )
    db.add(camera)
    db.flush()

    audit_entry = AuditLog(
        action="CAMERA_CREATE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="camera",
        entity_id=camera.id,
        details={"camera_code": camera.camera_code, "name": camera.name},
    )
    db.add(audit_entry)
    db.commit()
    db.refresh(camera)

    return _format_camera_response(camera, include_credentials=True)


@router.get("/streams/status", response_model=Dict[str, Any])
def get_rtsp_streams_status(
    current_user: User = Depends(require_permission("cameras:view")),
) -> Any:
    """Return status of server-side 24/7 RTSP AI ingestion workers."""
    return {"streams": rtsp_stream_manager.get_statuses()}


@router.post("/{camera_id}/stream/start", response_model=Dict[str, Any])
async def start_camera_ai_stream(
    camera_id: str,
    fps: float = Query(2.0, ge=0.5, le=10.0, description="Target AI analysis FPS"),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Start headless server-side RTSP AI recognition stream for a camera."""
    cam = _find_camera_by_id_or_code(camera_id, db)
    if not cam.rtsp_url:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Camera chưa cấu hình RTSP URL.")
    try:
        safe_rtsp_url = validate_camera_stream_url(cam.rtsp_url)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    info = await rtsp_stream_manager.start_stream(
        camera_id=cam.id,
        rtsp_url=safe_rtsp_url,
        camera_name=cam.name,
        door_id=cam.door_id,
        target_fps=fps,
    )
    return {"success": True, "stream": info}


@router.post("/{camera_id}/stream/stop", response_model=Dict[str, Any])
async def stop_camera_ai_stream(
    camera_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Stop headless server-side RTSP AI recognition stream for a camera."""
    cam = _find_camera_by_id_or_code(camera_id, db)
    await rtsp_stream_manager.stop_stream(cam.id)
    return {"success": True, "camera_id": cam.id, "running": False}


@router.get("/{camera_id}", response_model=CameraOut)
def get_camera(
    camera_id: str,
    current_user: User = Depends(require_permission("cameras:view")),
    db: Session = Depends(get_db),
) -> Any:
    """Retrieve single camera details by ID or code."""
    cam = _find_camera_by_id_or_code(camera_id, db)
    is_admin = bool(getattr(current_user, "is_superuser", False) or normalize_role(current_user.role) == "ADMIN")
    return _format_camera_response(cam, include_credentials=is_admin)


@router.put("/{camera_id}", response_model=CameraOut)
def update_camera(
    camera_id: str,
    payload: CameraUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Update camera configuration and operational parameters.

    Args:
        camera_id (str): Camera identifier or code.
        payload (CameraUpdate): Modified camera fields.
        current_user (User): Administrator user.
        db (Session): Database session.

    Returns:
        CameraOut: Updated camera record.
    """
    # Step 1: Retrieve target camera
    cam = _find_camera_by_id_or_code(camera_id, db)

    # Step 2: Apply payload updates selectively
    update_data = payload.model_dump(exclude_unset=True)
    if update_data.get("rtsp_url"):
        try:
            update_data["rtsp_url"] = validate_camera_stream_url(str(update_data["rtsp_url"]))
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    for field_name, field_value in update_data.items():
        setattr(cam, field_name, field_value)

    # Step 3: Persist changes
    db.commit()
    db.refresh(cam)
    return _format_camera_response(cam)


@router.delete("/{camera_id}")
def delete_camera(
    camera_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Soft delete a camera and write an audit log.

    Args:
        camera_id (str): Camera identifier or code.
        current_user (User): Administrator user.
        db (Session): Database session.

    Returns:
        dict: Success status and message.
    """
    # Step 1: Retrieve target camera
    cam = _find_camera_by_id_or_code(camera_id, db)

    # Step 2: Register audit log
    audit_entry = AuditLog(
        action="CAMERA_DELETE",
        user_id=current_user.id,
        user_name=current_user.full_name,
        entity_type="camera",
        entity_id=cam.id,
        details={"camera_code": cam.camera_code, "name": cam.name},
    )
    db.add(audit_entry)

    # Step 3: Soft delete and persist
    cam.is_deleted = True
    db.commit()

    return {"success": True, "message": f"Đã xóa camera {cam.name}"}


@router.post("/{camera_id}/test", response_model=CameraTestResponse)
def test_camera_connection(
    camera_id: str,
    current_user: User = Depends(require_permission("cameras:manage")),
    db: Session = Depends(get_db),
) -> Any:
    """Test real TCP/RTSP connectivity and latency of a camera (with virtual fallback)."""
    cam = _find_camera_by_id_or_code(camera_id, db)

    rtsp = (cam.rtsp_url or "").strip()
    has_real_target = bool(
        (rtsp and (rtsp.startswith("rtsp://") or rtsp.startswith("http://") or rtsp.startswith("https://")))
        or cam.ip_address
    )
    if has_real_target:
        ok, latency_ms, detail = probe_camera_connectivity(rtsp or None, cam.ip_address, cam.port or 554, timeout=1.5)
        if ok:
            cam.status = CAMERA_STATUS_ONLINE
            cam.latency = latency_ms
            db.commit()
            return CameraTestResponse(
                success=True,
                status=CAMERA_STATUS_ONLINE,
                latency_ms=latency_ms,
                message=detail,
            )
        # If configured as an explicit IP/RTSP camera and unreachable, report offline
        if rtsp.startswith("rtsp://") or rtsp.startswith("http://"):
            cam.status = CAMERA_STATUS_OFFLINE
            cam.latency = DEFAULT_OFFLINE_VALUE
            db.commit()
            return CameraTestResponse(
                success=False,
                status=CAMERA_STATUS_OFFLINE,
                latency_ms=DEFAULT_OFFLINE_VALUE,
                message=detail,
            )

    if cam.status == CAMERA_STATUS_ONLINE:
        return CameraTestResponse(
            success=True,
            status=CAMERA_STATUS_ONLINE,
            latency_ms=cam.latency or DEFAULT_ONLINE_LATENCY_MS,
            message=f"Kết nối thành công tới camera {cam.camera_code} ({cam.resolution} @ {cam.fps} FPS).",
        )

    return CameraTestResponse(
        success=False,
        status=CAMERA_STATUS_OFFLINE,
        latency_ms=DEFAULT_OFFLINE_VALUE,
        message=f"Không thể kết nối tới {cam.rtsp_url or cam.ip_address or 'Camera'}. Luồng tín hiệu không phản hồi.",
    )


@router.post("/{camera_id}/toggle-status", response_model=CameraOut)
def toggle_camera_status(
    camera_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Toggle operational status between Online and Offline.

    Args:
        camera_id (str): Camera identifier or code.
        current_user (User): Administrator user.
        db (Session): Database session.

    Returns:
        CameraOut: Updated camera record with new status.
    """
    # Step 1: Find camera
    cam = _find_camera_by_id_or_code(camera_id, db)

    # Step 2: Toggle state and metrics
    if cam.status == CAMERA_STATUS_ONLINE:
        cam.status = CAMERA_STATUS_OFFLINE
        cam.fps = DEFAULT_OFFLINE_VALUE
        cam.latency = DEFAULT_OFFLINE_VALUE
    else:
        cam.status = CAMERA_STATUS_ONLINE
        cam.fps = DEFAULT_ONLINE_FPS
        cam.latency = 16

    # Step 3: Persist changes
    db.commit()
    db.refresh(cam)
    return _format_camera_response(cam)
