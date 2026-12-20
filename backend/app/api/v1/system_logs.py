"""
System logs, health diagnostics, and privacy retention endpoints for FaceGate AI.
Aggregates operational logs, service health metrics, and snapshot GDPR retention controls.
"""
import asyncio
from datetime import datetime, timezone
import platform
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin
from app.database.session import get_db
from app.integrations.ai_service_client import ai_client
from app.integrations.device_service_client import device_client
from app.models.alert import Alert
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.user import User
from app.services.retention_service import (
    get_configured_retention_days,
    get_snapshot_storage_stats,
    purge_expired_snapshots,
)
from app.services.rtsp_worker import rtsp_stream_manager
from app.websocket.manager import ws_manager

router = APIRouter()


@router.get("", response_model=Dict[str, Any])
def get_system_logs(
    level: Optional[str] = Query(None, description="INFO, WARN, ERROR"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Get aggregated system operational logs from audit trail."""
    audit_query = db.query(AuditLog)
    if level == "ERROR":
        audit_query = audit_query.filter(AuditLog.action.ilike("%FAIL%") | AuditLog.action.ilike("%DENIED%"))
    elif level == "WARN":
        audit_query = audit_query.filter(AuditLog.action.ilike("%WARN%") | AuditLog.action.ilike("%ALERT%"))

    total = audit_query.count()
    audits = audit_query.order_by(AuditLog.created_at.desc()).offset(offset).limit(limit).all()

    entries = []
    for a in audits:
        log_level = "INFO"
        if "FAIL" in a.action or "ERROR" in a.action or "DENIED" in a.action:
            log_level = "ERROR"
        elif "WARN" in a.action or "ALERT" in a.action:
            log_level = "WARN"

        entries.append(
            {
                "id": a.id,
                "timestamp": a.created_at.isoformat() if a.created_at else None,
                "level": log_level,
                "component": a.entity_type or "SYSTEM",
                "action": a.action,
                "message": f"[{a.action}] Thao tác bởi {a.user_name or 'Hệ thống'} trên {a.entity_type or 'chung'}",
                "details": a.details,
                "ip_address": a.ip_address,
            }
        )

    return {
        "items": entries,
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/diagnostics", response_model=Dict[str, Any])
async def get_system_diagnostics(
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Get full observability diagnostics across DB, Redis/WS, AI, Device Service, RTSP & Retention."""
    total_audits = db.query(AuditLog).count()
    active_alerts = db.query(Alert).filter(Alert.status.notin_(["RESOLVED", "FALSE_POSITIVE"])).count()
    online_cameras = db.query(Camera).filter(Camera.is_deleted == False, Camera.status == "Online").count()

    ai_health = await ai_client.check_health()
    dev_health = await device_client.check_health()
    streams = rtsp_stream_manager.get_statuses()
    active_streams = sum(1 for s in streams.values() if s.get("running"))
    snapshot_stats = await asyncio.to_thread(get_snapshot_storage_stats)

    return {
        "status": "healthy",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "platform": {
            "os": platform.system(),
            "release": platform.release(),
            "architecture": platform.machine(),
            "python_version": platform.python_version(),
        },
        "services": {
            "database": "CONNECTED",
            "redis_pubsub_active": getattr(ws_manager, "_redis_ready", False),
            "websocket_active_connections": len(ws_manager.active_connections),
            "ai_service": ai_health.get("status", "unreachable"),
            "device_service": dev_health.get("status", "unreachable"),
            "device_mode": dev_health.get("mode", "VIRTUAL_FALLBACK"),
        },
        "metrics": {
            "total_audit_events": total_audits,
            "active_unresolved_alerts": active_alerts,
            "online_cameras": online_cameras,
            "active_rtsp_streams": active_streams,
            "snapshot_storage": snapshot_stats,
            "retention_days": get_configured_retention_days(db),
        },
    }


@router.get("/retention/stats", response_model=Dict[str, Any])
def get_retention_stats(
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Return snapshot storage usage and configured privacy retention TTL."""
    return {
        "retention_days": get_configured_retention_days(db),
        "storage": get_snapshot_storage_stats(),
    }


@router.post("/retention/run", response_model=Dict[str, Any])
def run_retention_cleanup(
    retention_days: Optional[int] = Query(None, ge=1, le=3650),
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Manually trigger privacy retention cleanup of expired biometric snapshots."""
    return purge_expired_snapshots(
        db,
        retention_days=retention_days,
        actor_name=current_user.full_name,
    )
