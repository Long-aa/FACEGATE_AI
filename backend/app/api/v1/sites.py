"""
Enterprise Multi-Site & Security Zone hierarchy endpoints for FaceGate AI (Phase 4).
Supports managing Sites (branches/buildings), Security Zones (floors/vaults/server rooms),
assigning Doors to Zones, and viewing site-wide security summaries.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.security import get_current_active_admin, get_current_user, require_permission
from app.database.session import get_db
from app.models.alert import Alert
from app.models.audit import AuditLog
from app.models.camera import Camera
from app.models.door import Door
from app.models.site import Site, Zone
from app.models.user import User

router = APIRouter()

VALID_SECURITY_LEVELS = {"PUBLIC", "STANDARD", "RESTRICTED", "HIGH_SECURITY", "VAULT"}


class SiteCreate(BaseModel):
    code: str = Field(..., min_length=2, max_length=50)
    name: str = Field(..., min_length=2, max_length=150)
    address: Optional[str] = None
    timezone: str = "Asia/Ho_Chi_Minh"
    status: str = "ACTIVE"


class SiteUpdate(BaseModel):
    name: Optional[str] = None
    address: Optional[str] = None
    timezone: Optional[str] = None
    status: Optional[str] = None


class ZoneCreate(BaseModel):
    site_id: str
    code: str = Field(..., min_length=2, max_length=50)
    name: str = Field(..., min_length=2, max_length=150)
    security_level: str = "STANDARD"
    floor_label: Optional[str] = None
    description: Optional[str] = None


class ZoneUpdate(BaseModel):
    name: Optional[str] = None
    security_level: Optional[str] = None
    floor_label: Optional[str] = None
    description: Optional[str] = None


def _serialize_zone(zone: Zone, db: Session) -> Dict[str, Any]:
    door_count = db.query(Door).filter(Door.zone_id == zone.id, Door.is_deleted == False).count()
    return {
        "id": zone.id,
        "site_id": zone.site_id,
        "code": zone.code,
        "name": zone.name,
        "security_level": zone.security_level,
        "floor_label": zone.floor_label,
        "description": zone.description,
        "door_count": door_count,
        "created_at": zone.created_at,
    }


def _serialize_site(site: Site, db: Session) -> Dict[str, Any]:
    zones = db.query(Zone).filter(Zone.site_id == site.id, Zone.is_deleted == False).order_by(Zone.code.asc()).all()
    zone_ids = [z.id for z in zones]
    door_count = db.query(Door).filter(Door.zone_id.in_(zone_ids), Door.is_deleted == False).count() if zone_ids else 0
    return {
        "id": site.id,
        "code": site.code,
        "name": site.name,
        "address": site.address,
        "timezone": site.timezone,
        "status": site.status,
        "zone_count": len(zones),
        "door_count": door_count,
        "zones": [_serialize_zone(z, db) for z in zones],
        "created_at": site.created_at,
    }


@router.get("", response_model=List[Dict[str, Any]])
def list_sites(
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    """List all active sites along with their security zones."""
    sites = db.query(Site).filter(Site.is_deleted == False).order_by(Site.code.asc()).all()
    return [_serialize_site(s, db) for s in sites]


@router.post("", response_model=Dict[str, Any], status_code=status.HTTP_201_CREATED)
def create_site(
    payload: SiteCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    """Create a new enterprise site/branch."""
    code = payload.code.strip().upper()
    existing = db.query(Site).filter(Site.code == code, Site.is_deleted == False).first()
    if existing:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Mã Site '{code}' đã tồn tại.")

    site = Site(
        code=code,
        name=payload.name.strip(),
        address=payload.address,
        timezone=payload.timezone,
        status=payload.status,
    )
    db.add(site)
    db.flush()
    db.add(
        AuditLog(
            action="SITE_CREATE",
            user_id=current_user.id,
            user_name=current_user.full_name,
            entity_type="site",
            entity_id=site.id,
            details={"code": site.code, "name": site.name},
        )
    )
    db.commit()
    db.refresh(site)
    return _serialize_site(site, db)


@router.put("/{site_id}", response_model=Dict[str, Any])
def update_site(
    site_id: str,
    payload: SiteUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    site = db.query(Site).filter(Site.id == site_id, Site.is_deleted == False).first()
    if not site:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Site")

    if payload.name is not None:
        site.name = payload.name.strip()
    if payload.address is not None:
        site.address = payload.address
    if payload.timezone is not None:
        site.timezone = payload.timezone
    if payload.status is not None:
        site.status = payload.status
    db.commit()
    db.refresh(site)
    return _serialize_site(site, db)


@router.delete("/{site_id}")
def delete_site(
    site_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    site = db.query(Site).filter(Site.id == site_id, Site.is_deleted == False).first()
    if not site:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Site")
    site.is_deleted = True
    db.commit()
    return {"success": True, "message": f"Đã xóa Site {site.name}"}


@router.get("/zones", response_model=List[Dict[str, Any]])
def list_zones(
    site_id: Optional[str] = None,
    current_user: User = Depends(require_permission("doors:view")),
    db: Session = Depends(get_db),
) -> Any:
    query = db.query(Zone).filter(Zone.is_deleted == False)
    if site_id:
        query = query.filter(Zone.site_id == site_id)
    zones = query.order_by(Zone.code.asc()).all()
    return [_serialize_zone(z, db) for z in zones]


@router.post("/zones", response_model=Dict[str, Any], status_code=status.HTTP_201_CREATED)
def create_zone(
    payload: ZoneCreate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    site = db.query(Site).filter(Site.id == payload.site_id, Site.is_deleted == False).first()
    if not site:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Site")

    code = payload.code.strip().upper()
    if db.query(Zone).filter(Zone.code == code, Zone.is_deleted == False).first():
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Mã Zone '{code}' đã tồn tại.")

    sec_level = payload.security_level.strip().upper()
    if sec_level not in VALID_SECURITY_LEVELS:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"security_level không hợp lệ: {sec_level}")

    zone = Zone(
        site_id=site.id,
        code=code,
        name=payload.name.strip(),
        security_level=sec_level,
        floor_label=payload.floor_label,
        description=payload.description,
    )
    db.add(zone)
    db.flush()
    db.add(
        AuditLog(
            action="ZONE_CREATE",
            user_id=current_user.id,
            user_name=current_user.full_name,
            entity_type="zone",
            entity_id=zone.id,
            details={"site_id": site.id, "code": zone.code, "security_level": sec_level},
        )
    )
    db.commit()
    db.refresh(zone)
    return _serialize_zone(zone, db)


@router.put("/zones/{zone_id}", response_model=Dict[str, Any])
def update_zone(
    zone_id: str,
    payload: ZoneUpdate,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    zone = db.query(Zone).filter(Zone.id == zone_id, Zone.is_deleted == False).first()
    if not zone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Zone")

    if payload.name is not None:
        zone.name = payload.name.strip()
    if payload.security_level is not None:
        sec_level = payload.security_level.strip().upper()
        if sec_level not in VALID_SECURITY_LEVELS:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"security_level không hợp lệ: {sec_level}")
        zone.security_level = sec_level
    if payload.floor_label is not None:
        zone.floor_label = payload.floor_label
    if payload.description is not None:
        zone.description = payload.description

    db.commit()
    db.refresh(zone)
    return _serialize_zone(zone, db)


@router.delete("/zones/{zone_id}")
def delete_zone(
    zone_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    zone = db.query(Zone).filter(Zone.id == zone_id, Zone.is_deleted == False).first()
    if not zone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Zone")
    db.query(Door).filter(Door.zone_id == zone.id).update({Door.zone_id: None}, synchronize_session=False)
    zone.is_deleted = True
    db.commit()
    return {"success": True, "message": f"Đã xóa Zone {zone.name}"}


@router.post("/zones/{zone_id}/assign-door/{door_id}", response_model=Dict[str, Any])
def assign_door_to_zone(
    zone_id: str,
    door_id: str,
    current_user: User = Depends(get_current_active_admin),
    db: Session = Depends(get_db),
) -> Any:
    zone = db.query(Zone).filter(Zone.id == zone_id, Zone.is_deleted == False).first()
    if not zone:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Zone")
    door = db.query(Door).filter(((Door.id == door_id) | (Door.door_code == door_id)), Door.is_deleted == False).first()
    if not door:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy cửa")

    door.zone_id = zone.id
    db.add(
        AuditLog(
            action="DOOR_ASSIGN_ZONE",
            user_id=current_user.id,
            user_name=current_user.full_name,
            entity_type="door",
            entity_id=door.id,
            details={"zone_id": zone.id, "zone_code": zone.code, "security_level": zone.security_level},
        )
    )
    db.commit()
    return {"success": True, "door_id": door.id, "zone_id": zone.id, "security_level": zone.security_level}


@router.get("/{site_id}/summary", response_model=Dict[str, Any])
def get_site_summary(
    site_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    site = db.query(Site).filter(Site.id == site_id, Site.is_deleted == False).first()
    if not site:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy Site")

    zones = db.query(Zone).filter(Zone.site_id == site.id, Zone.is_deleted == False).all()
    zone_ids = [z.id for z in zones]
    doors = db.query(Door).filter(Door.zone_id.in_(zone_ids), Door.is_deleted == False).all() if zone_ids else []
    door_ids = [d.id for d in doors]
    cameras = db.query(Camera).filter(Camera.door_id.in_(door_ids), Camera.is_deleted == False).all() if door_ids else []
    open_alerts = (
        db.query(Alert)
        .filter(Alert.door_id.in_(door_ids), Alert.status.notin_(["RESOLVED", "FALSE_POSITIVE"]))
        .count()
        if door_ids
        else 0
    )

    return {
        "site_id": site.id,
        "site_code": site.code,
        "site_name": site.name,
        "zone_count": len(zones),
        "door_count": len(doors),
        "camera_count": len(cameras),
        "open_alerts": open_alerts,
    }
