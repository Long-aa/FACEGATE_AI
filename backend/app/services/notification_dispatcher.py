"""
Multi-channel notification dispatcher for FaceGate AI Phase 2 Alert Engine.
Delivers P1/P2 and Escalated incidents to:
- IN_APP: PostgreSQL Notification rows for ADMIN / SECURITY operators
- TELEGRAM: Telegram Bot API when TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_ID are configured
- WEBHOOK: Generic JSON webhook (Slack, Microsoft Teams, Zalo OA gateway, SIEM)
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.alert import Alert
from app.models.notification import Notification
from app.models.user import User

logger = logging.getLogger(__name__)


def _get_field(alert: Any, key: str, default: Any = None) -> Any:
    if isinstance(alert, dict):
        return alert.get(key, default)
    return getattr(alert, key, default)


def _build_alert_summary_text(alert: Any, event_label: str) -> str:
    """Build a concise human-readable security incident message."""
    loc = _get_field(alert, "door_name") or _get_field(alert, "location") or "Hệ thống"
    occ_num = _get_field(alert, "occurrence_count") or 1
    occ = f" (×{occ_num})" if occ_num > 1 else ""
    return (
        f"[{_get_field(alert, 'priority', 'P3')} • {event_label}] {_get_field(alert, 'alert_type', 'Alert')}{occ}\n"
        f"Vị trí: {loc}\n"
        f"Chi tiết: {_get_field(alert, 'description', '')}\n"
        f"Trạng thái: {_get_field(alert, 'status', 'UNRESOLVED')} | Cấp leo thang: L{_get_field(alert, 'escalation_level', 0)}"
    )


def create_in_app_notifications(
    db: Session,
    alert: Alert,
    event_label: str = "CẢNH BÁO MỚI",
    target_roles: Optional[List[str]] = None,
) -> int:
    """
    Persist in-app Notification records for on-duty security operators and admins.
    Does not commit the session (caller controls transaction).
    """
    roles = [r.upper() for r in (target_roles or ["ADMIN", "SECURITY"])]
    operators = (
        db.query(User)
        .filter(User.is_deleted == False, User.status == "ACTIVE")
        .all()
    )

    recipients = [u for u in operators if (u.role or "").upper() in roles]
    notif_type = "CRITICAL" if alert.priority == "P1" else "WARNING" if alert.priority in ("P2", "P3") else "INFO"
    title = f"[{alert.priority}] {alert.alert_type}"
    message = f"{alert.description} — Vị trí: {alert.door_name or alert.location} ({event_label})"

    created = 0
    if not recipients:
        db.add(
            Notification(
                title=title,
                message=message,
                type=notif_type,
                user_id=None,
                is_read=False,
            )
        )
        return 1

    for op in recipients:
        db.add(
            Notification(
                title=title,
                message=message,
                type=notif_type,
                user_id=op.id,
                is_read=False,
            )
        )
        created += 1
    return created


async def dispatch_external_channels(
    alert: Any,
    channels: Optional[List[str]] = None,
    event_label: str = "INCIDENT",
) -> List[str]:
    """
    Dispatch alert notification asynchronously to configured external channels.
    Accepts either an Alert ORM model or a pre-serialized dict snapshot.
    Never raises on network failures so door security flow is never blocked.

    Returns:
        List[str]: Names of channels successfully dispatched.
    """
    active_channels = [c.upper() for c in (channels or [])]
    dispatched: List[str] = []
    text = _build_alert_summary_text(alert, event_label)

    # 1. Telegram Bot API
    if "TELEGRAM" in active_channels and settings.TELEGRAM_BOT_TOKEN and settings.TELEGRAM_CHAT_ID:
        url = f"https://api.telegram.org/bot{settings.TELEGRAM_BOT_TOKEN}/sendMessage"
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.post(
                    url,
                    json={
                        "chat_id": settings.TELEGRAM_CHAT_ID,
                        "text": text,
                    },
                )
                if resp.status_code == 200:
                    dispatched.append("TELEGRAM")
                else:
                    logger.warning(f"Telegram dispatch failed ({resp.status_code}): {resp.text}")
        except Exception as exc:
            logger.warning(f"Telegram dispatch error: {exc}")

    # 2. Generic Webhook (Slack/Teams/Zalo gateway/SIEM)
    if "WEBHOOK" in active_channels and settings.ALERT_WEBHOOK_URL:
        ts_val = _get_field(alert, "timestamp")
        ts_str = ts_val.isoformat() if hasattr(ts_val, "isoformat") else ts_val
        payload: Dict[str, Any] = {
            "event": event_label,
            "alert_id": _get_field(alert, "id"),
            "priority": _get_field(alert, "priority"),
            "severity": _get_field(alert, "severity"),
            "category": _get_field(alert, "category"),
            "alert_type": _get_field(alert, "alert_type"),
            "description": _get_field(alert, "description"),
            "location": _get_field(alert, "location"),
            "door_id": _get_field(alert, "door_id"),
            "door_name": _get_field(alert, "door_name"),
            "camera_name": _get_field(alert, "camera_name"),
            "status": _get_field(alert, "status"),
            "escalation_level": _get_field(alert, "escalation_level"),
            "occurrence_count": _get_field(alert, "occurrence_count"),
            "snapshot_url": _get_field(alert, "snapshot_url"),
            "timestamp": ts_str,
        }
        try:
            async with httpx.AsyncClient(timeout=4.0) as client:
                resp = await client.post(settings.ALERT_WEBHOOK_URL, json=payload)
                if 200 <= resp.status_code < 300:
                    dispatched.append("WEBHOOK")
                else:
                    logger.warning(f"Webhook dispatch failed ({resp.status_code}): {resp.text}")
        except Exception as exc:
            logger.warning(f"Webhook dispatch error: {exc}")

    return dispatched
