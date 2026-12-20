"""
Server-side RTSP Camera Stream Ingestion & Connectivity Probe for FaceGate AI (Phase 3).
Allows 24/7 headless AI face recognition directly from IP/RTSP cameras without requiring
a browser tab to remain open, plus real TCP/RTSP health probing.
"""
from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
import json
import logging
import socket
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlparse

import cv2
import redis
import redis.asyncio as aioredis

from app.core.config import settings
from app.core.security import build_internal_service_principal
from app.core.utils import validate_camera_stream_url
from app.database.session import SessionLocal
from app.integrations.ai_service_client import ai_client

logger = logging.getLogger(__name__)
RTSP_REDIS_HASH = "facegate:rtsp:streams"
RTSP_CONTROL_CHANNEL = "facegate:rtsp:control"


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
    """Manages background OpenCV RTSP capture tasks with Redis HA status & cross-worker control."""

    def __init__(self) -> None:
        self._tasks: Dict[str, asyncio.Task] = {}
        self._stats: Dict[str, Dict[str, Any]] = {}
        self._redis_client: Optional[redis.Redis] = None
        self._redis_retry_after: float = 0.0
        self._control_task: Optional[asyncio.Task] = None

    def _get_redis(self) -> Optional[redis.Redis]:
        now = time.monotonic()
        if now < self._redis_retry_after:
            return None
        if self._redis_client is None:
            try:
                client = redis.Redis.from_url(
                    settings.REDIS_URL,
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

    def _sync_stream_to_redis(self, camera_id: str) -> None:
        client = self._get_redis()
        if client is None or camera_id not in self._stats:
            return
        try:
            task = self._tasks.get(camera_id)
            payload = {**self._stats[camera_id], "running": bool(task and not task.done())}
            client.hset(RTSP_REDIS_HASH, camera_id, json.dumps(payload, default=str))
        except Exception:
            self._redis_client = None
            self._redis_retry_after = time.monotonic() + 15.0

    async def start_control_listener(self) -> None:
        """Listen to Redis Pub/Sub stop commands so any HA worker can stop a stream on another worker."""
        if self._control_task and not self._control_task.done():
            return
        try:
            client = aioredis.from_url(settings.REDIS_URL, decode_responses=True, socket_connect_timeout=0.5)
            await client.ping()
            await client.aclose()
        except Exception:
            return
        self._control_task = asyncio.create_task(self._listen_control())

    async def _listen_control(self) -> None:
        while True:
            sub_client: Optional[aioredis.Redis] = None
            pubsub = None
            try:
                sub_client = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
                pubsub = sub_client.pubsub()
                await pubsub.subscribe(RTSP_CONTROL_CHANNEL)
                async for msg in pubsub.listen():
                    if msg.get("type") != "message":
                        continue
                    try:
                        cmd = json.loads(msg.get("data") or "{}")
                        if cmd.get("action") == "stop" and cmd.get("camera_id"):
                            await self._stop_local_stream(str(cmd["camera_id"]))
                    except Exception:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(3.0)
            finally:
                if pubsub is not None:
                    try:
                        await pubsub.unsubscribe(RTSP_CONTROL_CHANNEL)
                        await pubsub.aclose()
                    except Exception:
                        pass
                if sub_client is not None:
                    try:
                        await sub_client.aclose()
                    except Exception:
                        pass

    def get_statuses(self) -> Dict[str, Dict[str, Any]]:
        """Return runtime status across all HA workers for active/recent RTSP streams."""
        out: Dict[str, Dict[str, Any]] = {}
        client = self._get_redis()
        if client is not None:
            try:
                raw_all = client.hgetall(RTSP_REDIS_HASH)
                for cam_id, raw_json in raw_all.items():
                    try:
                        out[cam_id] = json.loads(raw_json)
                    except Exception:
                        pass
            except Exception:
                self._redis_client = None
                self._redis_retry_after = time.monotonic() + 15.0

        for cam_id, info in self._stats.items():
            task = self._tasks.get(cam_id)
            out[cam_id] = {
                **info,
                "running": bool(task and not task.done()),
            }
        return out

    def is_running(self, camera_id: str) -> bool:
        task = self._tasks.get(camera_id)
        if task and not task.done():
            return True
        client = self._get_redis()
        if client is not None:
            try:
                raw = client.hget(RTSP_REDIS_HASH, camera_id)
                if raw:
                    return bool(json.loads(raw).get("running"))
            except Exception:
                pass
        return False

    async def start_stream(
        self,
        camera_id: str,
        rtsp_url: str,
        camera_name: str = "Camera",
        door_id: Optional[str] = None,
        target_fps: float = 2.0,
    ) -> Dict[str, Any]:
        """Start background RTSP ingestion worker for a camera after SSRF URL validation."""
        safe_url = validate_camera_stream_url(rtsp_url)
        if self.is_running(camera_id):
            return self.get_statuses()[camera_id]

        self._stats[camera_id] = {
            "camera_id": camera_id,
            "camera_name": camera_name,
            "rtsp_url": safe_url,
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
            self._stream_loop(camera_id, safe_url, door_id, max(0.5, min(10.0, target_fps)))
        )
        self._tasks[camera_id] = task
        self._sync_stream_to_redis(camera_id)
        return self.get_statuses()[camera_id]

    async def _stop_local_stream(self, camera_id: str) -> None:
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
            self._sync_stream_to_redis(camera_id)

    async def stop_stream(self, camera_id: str) -> bool:
        """Stop an active RTSP stream worker locally and across HA workers."""
        await self._stop_local_stream(camera_id)
        client = self._get_redis()
        if client is not None:
            try:
                raw = client.hget(RTSP_REDIS_HASH, camera_id)
                if raw:
                    parsed = json.loads(raw)
                    parsed["running"] = False
                    client.hset(RTSP_REDIS_HASH, camera_id, json.dumps(parsed, default=str))
                client.publish(RTSP_CONTROL_CHANNEL, json.dumps({"action": "stop", "camera_id": camera_id}))
            except Exception:
                self._redis_client = None
                self._redis_retry_after = time.monotonic() + 15.0
        return True

    async def stop_all(self) -> None:
        if self._control_task and not self._control_task.done():
            self._control_task.cancel()
            try:
                await self._control_task
            except asyncio.CancelledError:
                pass
        self._control_task = None
        for cam_id in list(self._tasks.keys()):
            await self._stop_local_stream(cam_id)

    def _read_frame_from_capture(
        self,
        cap_holder: Dict[str, Any],
        rtsp_url: str,
    ) -> Optional[str]:
        """Blocking helper maintaining a persistent VideoCapture and reading one JPEG frame."""
        safe_url = validate_camera_stream_url(rtsp_url)
        cap = cap_holder.get("cap")
        if cap is None or not cap.isOpened():
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    pass
            cap = cv2.VideoCapture(safe_url)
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
        # Invoke verification pipeline under explicit synthetic internal service principal
        from app.api.v1.recognition import VerifyRequest, verify_recognition

        db = SessionLocal()
        try:
            service_principal = build_internal_service_principal()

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
            await verify_recognition(payload=payload, current_user=service_principal, db=db)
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
                        self._sync_stream_to_redis(camera_id)
                        await asyncio.sleep(min(15.0, float(2 ** min(4, fail_streak))))
                        continue

                    fail_streak = 0
                    self._stats[camera_id]["frames_processed"] += 1
                    self._stats[camera_id]["last_error"] = None
                    self._stats[camera_id]["last_frame_at"] = datetime.now(timezone.utc).isoformat()
                    if self._stats[camera_id]["frames_processed"] % 10 == 1:
                        self._sync_stream_to_redis(camera_id)
                    await self._process_frame(camera_id, door_id, img_b64)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self._stats[camera_id]["last_error"] = str(exc)
                    self._sync_stream_to_redis(camera_id)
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
