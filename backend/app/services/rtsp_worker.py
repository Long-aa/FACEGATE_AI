"""
Server-side RTSP Camera Stream Ingestion & Connectivity Probe for FaceGate AI (Phase 3).
Allows 24/7 headless AI face recognition directly from IP/RTSP cameras without requiring
a browser tab to remain open, plus real TCP/RTSP health probing.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import logging
import socket
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import cv2

from app.database.session import SessionLocal
from app.integrations.ai_service_client import ai_client
from app.models.camera import Camera

logger = logging.getLogger(__name__)


def probe_camera_connectivity(
    rtsp_url: Optional[str] = None,
    ip_address: Optional[str] = None,
    port: int = 554,
    timeout: float = 1.5,
) -> Tuple[bool, int, str]:
    """
    Probe real network/stream reachability of a camera via TCP socket (and optional RTSP host).

    Returns:
        Tuple[bool, int, str]: (is_reachable, latency_ms, detail_message)
    """
    target_host = ip_address
    target_port = port or 554

    if rtsp_url and (rtsp_url.startswith("rtsp://") or rtsp_url.startswith("http://") or rtsp_url.startswith("https://")):
        parsed = urlparse(rtsp_url)
        if parsed.hostname:
            target_host = parsed.hostname
        if parsed.port:
            target_port = parsed.port
        elif parsed.scheme == "http":
            target_port = 80
        elif parsed.scheme == "https":
            target_port = 443

    if not target_host:
        return False, 0, "Camera chưa cấu hình địa chỉ IP hoặc RTSP URL."

    start = time.monotonic()
    try:
        with socket.create_connection((target_host, int(target_port)), timeout=timeout):
            latency_ms = max(1, int((time.monotonic() - start) * 1000))
            return True, latency_ms, f"Kết nối TCP tới {target_host}:{target_port} thành công ({latency_ms}ms)."
    except Exception as exc:
        return False, 0, f"Không thể kết nối tới {target_host}:{target_port}: {exc}"


class RTSPStreamManager:
    """Manages background OpenCV RTSP capture tasks for server-side recognition."""

    def __init__(self) -> None:
        self._tasks: Dict[str, asyncio.Task] = {}
        self._stats: Dict[str, Dict[str, Any]] = {}

    def get_statuses(self) -> Dict[str, Dict[str, Any]]:
        """Return runtime status for all active or recently started RTSP streams."""
        out: Dict[str, Dict[str, Any]] = {}
        for cam_id, info in self._stats.items():
            task = self._tasks.get(cam_id)
            out[cam_id] = {
                **info,
                "running": bool(task and not task.done()),
            }
        return out

    def is_running(self, camera_id: str) -> bool:
        task = self._tasks.get(camera_id)
        return bool(task and not task.done())

    async def start_stream(
        self,
        camera_id: str,
        rtsp_url: str,
        camera_name: str = "Camera",
        door_id: Optional[str] = None,
        target_fps: float = 2.0,
    ) -> Dict[str, Any]:
        """Start background RTSP ingestion worker for a camera."""
        if self.is_running(camera_id):
            return self.get_statuses()[camera_id]

        self._stats[camera_id] = {
            "camera_id": camera_id,
            "camera_name": camera_name,
            "rtsp_url": rtsp_url,
            "door_id": door_id,
            "target_fps": target_fps,
            "frames_processed": 0,
            "faces_detected_count": 0,
            "reconnects": 0,
            "last_error": None,
            "last_frame_at": None,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "running": True,
        }
        task = asyncio.create_task(
            self._stream_loop(camera_id, rtsp_url, door_id, max(0.5, min(10.0, target_fps)))
        )
        self._tasks[camera_id] = task
        return self.get_statuses()[camera_id]

    async def stop_stream(self, camera_id: str) -> bool:
        """Stop an active RTSP stream worker."""
        task = self._tasks.get(camera_id)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._tasks.pop(camera_id, None)
        if camera_id in self._stats:
            self._stats[camera_id]["running"] = False
        return True

    async def stop_all(self) -> None:
        for cam_id in list(self._tasks.keys()):
            await self.stop_stream(cam_id)

    def _read_frame_from_capture(
        self,
        cap_holder: Dict[str, Any],
        rtsp_url: str,
    ) -> Optional[str]:
        """Blocking helper maintaining a persistent VideoCapture and reading one JPEG frame."""
        cap = cap_holder.get("cap")
        if cap is None or not cap.isOpened():
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            cap = cv2.VideoCapture(rtsp_url)
            cap_holder["cap"] = cap
            if not cap.isOpened():
                cap.release()
                cap_holder["cap"] = None
                return None

        ok, frame = cap.read()
        if not ok or frame is None or frame.size == 0:
            cap.release()
            cap_holder["cap"] = None
            return None

        ok_enc, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if not ok_enc:
            return None
        return "data:image/jpeg;base64," + base64.b64encode(buf.tobytes()).decode("utf-8")

    async def _process_frame(self, camera_id: str, door_id: Optional[str], img_b64: str) -> None:
        """Send captured frame through AI pipeline and trigger backend verification if a face is present."""
        ai_res = await ai_client.run_pipeline(img_b64, check_liveness=True)
        if not ai_res or not ai_res.get("face_detected"):
            return

        self._stats[camera_id]["faces_detected_count"] += 1
        # Invoke verification pipeline directly inside backend process
        from app.api.v1.recognition import VerifyRequest, verify_recognition
        from app.models.user import User

        db = SessionLocal()
        try:
            service_user = db.query(User).filter(User.status == "ACTIVE", User.is_deleted == False).first()
            if not service_user:
                service_user = User(id="rtsp-worker", employee_id="SYS-RTSP", full_name="RTSP Worker", role="ADMIN", status="ACTIVE")

            payload = VerifyRequest(
                camera_id=camera_id,
                door_id=door_id,
                face_vector=ai_res.get("embedding") or None,
                vector_algo=ai_res.get("model") or None,
                image_base64=img_b64,
                liveness_passed=ai_res.get("liveness_passed"),
                liveness_score=ai_res.get("liveness_score"),
                quality_score=ai_res.get("quality_score"),
                quality_issues=ai_res.get("quality_issues"),
                face_count=ai_res.get("face_count", 1),
                multi_frame_count=2,
            )
            await verify_recognition(payload=payload, current_user=service_user, db=db)
        except Exception as exc:
            try:
                db.rollback()
            except Exception:
                pass
            logger.debug(f"RTSP verify error ({camera_id}): {exc}")
        finally:
            db.close()

    async def _stream_loop(self, camera_id: str, rtsp_url: str, door_id: Optional[str], target_fps: float) -> None:
        interval = 1.0 / target_fps
        cap_holder: Dict[str, Any] = {"cap": None}
        fail_streak = 0
        try:
            while True:
                loop_start = time.monotonic()
                try:
                    img_b64 = await asyncio.to_thread(self._read_frame_from_capture, cap_holder, rtsp_url)
                    if img_b64 is None:
                        fail_streak += 1
                        self._stats[camera_id]["reconnects"] += 1
                        self._stats[camera_id]["last_error"] = "Không đọc được frame RTSP"
                        await asyncio.sleep(min(15.0, float(2 ** min(4, fail_streak))))
                        continue

                    fail_streak = 0
                    self._stats[camera_id]["frames_processed"] += 1
                    self._stats[camera_id]["last_error"] = None
                    self._stats[camera_id]["last_frame_at"] = datetime.now(timezone.utc).isoformat()
                    await self._process_frame(camera_id, door_id, img_b64)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._stats[camera_id]["last_error"] = str(exc)
                    await asyncio.sleep(2.0)

                elapsed = time.monotonic() - loop_start
                if elapsed < interval:
                    await asyncio.sleep(interval - elapsed)
        finally:
            cap = cap_holder.get("cap")
            if cap is not None:
                try:
                    await asyncio.to_thread(cap.release)
                except Exception:
                    pass


rtsp_stream_manager = RTSPStreamManager()
