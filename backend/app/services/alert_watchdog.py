"""
Background Watchdog for FaceGate AI Phase 2 + Phase 3:
1. Periodically runs SLA breach escalation checks (`process_sla_escalations`).
2. Monitors AI Service health and creates a deduplicated P2 SYSTEM_AI alert.
3. Monitors RTSP Camera reachability and creates a P2 CAMERA_OFFLINE alert.
4. Monitors Device Service relay gateway health when active.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import logging
from typing import Dict, Optional

from app.core.config import settings
from app.database.session import SessionLocal
from app.integrations.ai_service_client import ai_client
from app.integrations.device_service_client import device_client
from app.models.camera import Camera
from app.services.alert_engine import create_or_correlate_incident, process_sla_escalations
from app.services.retention_service import purge_expired_snapshots
from app.services.rtsp_worker import probe_camera_connectivity

logger = logging.getLogger(__name__)


class AlertWatchdog:
    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._ai_fail_streak: int = 0
        self._cam_fail_streak: Dict[str, int] = {}
        self._device_seen_healthy: bool = False
        self._device_fail_streak: int = 0
        self._last_retention_run: Optional[datetime] = None

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._task = asyncio.create_task(self._run_loop())
        logger.info("AlertWatchdog started.")

    async def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None

    async def _check_cameras_health(self, db) -> None:
        """Probe active RTSP/IP cameras and create P2 CAMERA_OFFLINE after 2 failed checks."""
        cameras = (
            db.query(Camera)
            .filter(Camera.is_deleted == False, Camera.status == "Online")
            .all()
        )
        for cam in cameras:
            rtsp = (cam.rtsp_url or "").strip()
            if not (rtsp.startswith("rtsp://") or rtsp.startswith("http://") or rtsp.startswith("https://")):
                continue
            ok, latency_ms, detail = await asyncio.to_thread(
                probe_camera_connectivity, rtsp, cam.ip_address, cam.port, 1.5
            )
            if ok:
                self._cam_fail_streak[cam.id] = 0
                cam.latency = latency_ms
            else:
                streak = self._cam_fail_streak.get(cam.id, 0) + 1
                self._cam_fail_streak[cam.id] = streak
                if streak >= 2:
                    cam.status = "Offline"
                    cam.latency = 0
                    create_or_correlate_incident(
                        db,
                        event_code="CAMERA_OFFLINE",
                        alert_type=f"Mất kết nối Camera ({cam.camera_code})",
                        description=f"Camera {cam.name} ({cam.location}) mất tín hiệu liên tiếp {streak} lần: {detail}",
                        location=cam.location,
                        door_id=cam.door_id,
                        camera_id=cam.id,
                        camera_name=cam.name,
                        dedup_window_seconds=300,
                        commit=True,
                    )
        db.commit()

    async def run_once(self) -> None:
        """Execute a single watchdog tick (SLA escalations + AI/Camera/Device health)."""
        db = SessionLocal()
        try:
            process_sla_escalations(db)

            # 1. AI Service health
            health = await ai_client.check_health()
            if health.get("status") == "healthy":
                self._ai_fail_streak = 0
            else:
                self._ai_fail_streak += 1
                if self._ai_fail_streak >= 2:
                    create_or_correlate_incident(
                        db,
                        event_code="AI_SERVICE_DOWN",
                        alert_type="Mất kết nối AI Service",
                        description=f"AI Microservice không phản hồi ({health.get('status')}). Hệ thống giữ chế độ khóa an toàn.",
                        location="Hệ thống AI Core",
                        dedup_window_seconds=300,
                        commit=True,
                    )

            # 2. RTSP Cameras health
            await self._check_cameras_health(db)

            # 3. Device Service health (if previously seen online)
            dev_health = await device_client.check_health()
            if dev_health.get("status") == "healthy":
                self._device_seen_healthy = True
                self._device_fail_streak = 0
            elif self._device_seen_healthy:
                self._device_fail_streak += 1
                if self._device_fail_streak >= 2:
                    create_or_correlate_incident(
                        db,
                        event_code="DEVICE_OFFLINE",
                        alert_type="Mất kết nối Device Service",
                        description="Dịch vụ điều khiển Relay/Cảm biến (Port 8002) không phản hồi. Cửa giữ trạng thái Fail-Safe.",
                        location="Cổng điều khiển thiết bị",
                        dedup_window_seconds=300,
                        commit=True,
                    )

            # 4. Hourly GDPR / Privacy Snapshot Retention Cleanup
            now_utc = datetime.now(timezone.utc)
            if self._last_retention_run is None or (now_utc - self._last_retention_run) >= timedelta(hours=1):
                purge_expired_snapshots(db, now=now_utc)
                self._last_retention_run = now_utc
        except Exception as exc:
            logger.debug(f"AlertWatchdog tick error: {exc}")
        finally:
            db.close()

    async def _run_loop(self) -> None:
        interval = max(5, int(getattr(settings, "WATCHDOG_INTERVAL_SECONDS", 15)))
        while True:
            await asyncio.sleep(interval)
            await self.run_once()


alert_watchdog = AlertWatchdog()
