"""
Biometric Evidence Retention & Privacy Cleanup Service for FaceGate AI (Phase 4).
Enforces configurable retention TTL (GDPR / Decree 13/2023/ND-CP compliance)
on stored alert snapshot images and clears stale snapshot references from closed alerts.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.alert import Alert
from app.models.audit import AuditLog
from app.models.setting import SystemSetting
from app.services.snapshot_service import SNAPSHOTS_DIR

logger = logging.getLogger(__name__)


def get_configured_retention_days(db: Optional[Session] = None) -> int:
    """Resolve snapshot retention days from SystemSetting or app config."""
    default_days = max(1, int(getattr(settings, "SNAPSHOT_RETENTION_DAYS", 30)))
    if db is None:
        return default_days
    try:
        row = db.query(SystemSetting).filter(SystemSetting.key == "privacy.snapshot_retention_days").first()
        if row and row.value is not None:
            val = row.value.get("value", row.value) if isinstance(row.value, dict) else row.value
            return max(1, int(val))
    except Exception:
        pass
    return default_days


def get_snapshot_storage_stats(snapshots_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Compute file count and disk usage of stored alert snapshots."""
    root = snapshots_dir or SNAPSHOTS_DIR
    if not root.exists():
        return {"file_count": 0, "total_bytes": 0, "total_mb": 0.0}

    count = 0
    total_bytes = 0
    for fpath in root.rglob("*"):
        if fpath.is_file():
            count += 1
            try:
                total_bytes += fpath.stat().st_size
            except OSError:
                pass
    return {
        "file_count": count,
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024.0 * 1024.0), 3),
    }


def purge_expired_snapshots(
    db: Session,
    retention_days: Optional[int] = None,
    now: Optional[datetime] = None,
    snapshots_dir: Optional[Path] = None,
    actor_name: str = "Hệ thống Retention",
) -> Dict[str, Any]:
    """
    Delete snapshot files older than `retention_days` and null out `snapshot_url`
    on closed alerts older than the cutoff timestamp.
    """
    ts = now or datetime.now(timezone.utc)
    ttl_days = max(1, int(retention_days if retention_days is not None else get_configured_retention_days(db)))
    cutoff = ts - timedelta(days=ttl_days)
    root = snapshots_dir or SNAPSHOTS_DIR

    deleted_files = 0
    freed_bytes = 0

    if root.exists():
        for fpath in list(root.rglob("*")):
            if not fpath.is_file():
                continue
            try:
                mtime = datetime.fromtimestamp(fpath.stat().st_mtime, tz=timezone.utc)
                # Also honor YYYY-MM-DD parent folder date if older than cutoff
                folder_dt = None
                try:
                    folder_dt = datetime.strptime(fpath.parent.name, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                except ValueError:
                    folder_dt = None

                is_expired = (mtime < cutoff) or (folder_dt is not None and folder_dt < cutoff.replace(hour=0, minute=0, second=0, microsecond=0))
                if is_expired:
                    size = fpath.stat().st_size
                    fpath.unlink()
                    deleted_files += 1
                    freed_bytes += size
            except Exception as exc:
                logger.debug(f"Could not purge snapshot {fpath}: {exc}")

        # Remove empty date directories
        for dpath in sorted(root.glob("*"), reverse=True):
            if dpath.is_dir():
                try:
                    if not any(dpath.iterdir()):
                        dpath.rmdir()
                except Exception:
                    pass

    # Scrub snapshot_url on closed alerts past retention
    cleared_alerts = (
        db.query(Alert)
        .filter(
            Alert.status.in_(["RESOLVED", "FALSE_POSITIVE"]),
            Alert.timestamp < cutoff,
            Alert.snapshot_url.isnot(None),
        )
        .update({Alert.snapshot_url: None}, synchronize_session=False)
    )

    db.add(
        AuditLog(
            action="PRIVACY_RETENTION_PURGE",
            user_name=actor_name,
            entity_type="privacy",
            details={
                "retention_days": ttl_days,
                "deleted_files": deleted_files,
                "freed_bytes": freed_bytes,
                "cleared_alert_records": cleared_alerts,
            },
        )
    )
    db.commit()

    return {
        "retention_days": ttl_days,
        "cutoff": cutoff.isoformat(),
        "deleted_files": deleted_files,
        "freed_bytes": freed_bytes,
        "cleared_alert_records": cleared_alerts,
    }
