"""
AI Service HTTP Client integration for FaceGate AI.
Provides a pooled async HTTP connection to the external AI Service with
X-Internal-Service-Key authentication.
"""
import logging
import time
from typing import Any, Dict, List, Optional, Tuple
import httpx

from app.core.config import settings

logger = logging.getLogger(__name__)


class AIServiceClient:
    """Async HTTP Client for calling AI Service endpoints."""

    def __init__(self, base_url: Optional[str] = None, timeout: float = 12.0):
        self.base_url = (base_url or settings.AI_SERVICE_URL).rstrip("/")
        self.timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None
        self._health_cache_ts: float = 0.0
        self._cached_models_ready: bool = False
        self._cached_engine: str = "none"

    def _headers(self) -> Dict[str, str]:
        return {"X-Internal-Service-Key": getattr(settings, "INTERNAL_SERVICE_KEY", "")}

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout,
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
            )
        return self._client

    async def is_model_ready(self, cache_ttl: float = 15.0) -> Tuple[bool, str]:
        """Fast cached check so live recognition never blocks on dead/unloaded AI service."""
        now = time.monotonic()
        if (now - self._health_cache_ts) < cache_ttl:
            return self._cached_models_ready, self._cached_engine
        try:
            res = await self._get_client().get(f"{self.base_url}/health", timeout=1.5)
            if res.status_code == 200:
                data = res.json()
                self._cached_models_ready = bool(data.get("models_loaded"))
                self._cached_engine = str(data.get("engine") or ("arcface_512d" if self._cached_models_ready else "none"))
                self._health_cache_ts = now
                return self._cached_models_ready, self._cached_engine
        except Exception:
            pass
        self._cached_models_ready = False
        self._cached_engine = "none"
        self._health_cache_ts = now
        return False, "none"

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
            self._client = None

    async def check_health(self) -> Dict[str, Any]:
        """Check AI Service health status."""
        try:
            res = await self._get_client().get(f"{self.base_url}/health")
            if res.status_code == 200:
                return res.json()
            return {"status": "unhealthy", "code": res.status_code}
        except Exception as e:
            logger.debug(f"AI Service health check failed: {e}")
            return {"status": "unreachable", "error": str(e)}

    async def detect_faces(self, image_base64: str) -> Optional[List[Dict[str, Any]]]:
        """Detect faces in base64 image."""
        try:
            res = await self._get_client().post(
                f"{self.base_url}/detection/detect",
                json={"image_base64": image_base64},
                headers=self._headers(),
            )
            if res.status_code == 200:
                data = res.json()
                return data.get("faces", [])
            logger.warning(f"AI Service detect failed: {res.status_code} {res.text}")
            return None
        except Exception as e:
            logger.warning(f"AI Service detect request error: {e}")
            return None

    async def extract_embedding(
        self,
        image_base64: str,
        check_liveness: bool = False,
        bbox: Optional[list] = None,
    ) -> Optional[Dict[str, Any]]:
        """Extract 512D ArcFace embedding."""
        try:
            res = await self._get_client().post(
                f"{self.base_url}/embedding/extract",
                json={
                    "image_base64": image_base64,
                    "check_liveness": check_liveness,
                    "bbox": bbox,
                },
                headers=self._headers(),
            )
            if res.status_code == 200:
                return res.json()
            logger.warning(f"AI Service extract failed: {res.status_code} {res.text}")
            return None
        except Exception as e:
            logger.warning(f"AI Service extract request error: {e}")
            return None

    async def run_pipeline(
        self,
        image_base64: str,
        check_liveness: bool = True,
        min_det_score: float = 0.55,
        request_timeout: Optional[float] = None,
        frames_base64: Optional[List[str]] = None,
        motion_metrics: Optional[Dict[str, Any]] = None,
        active_liveness_verified: Optional[bool] = None,
    ) -> Optional[Dict[str, Any]]:
        """Full recognition pipeline: face detection -> quality -> 3-state PAD -> deep embedding."""
        payload: Dict[str, Any] = {
            "image_base64": image_base64,
            "check_liveness": check_liveness,
            "min_det_score": min_det_score,
        }
        if frames_base64:
            payload["frames_base64"] = frames_base64[:10]
        if motion_metrics:
            payload["motion_metrics"] = motion_metrics
        if active_liveness_verified is not None:
            payload["active_liveness_verified"] = active_liveness_verified
        try:
            res = await self._get_client().post(
                f"{self.base_url}/recognition/pipeline",
                json=payload,
                headers=self._headers(),
                timeout=request_timeout or self.timeout,
            )
            if res.status_code == 200:
                return res.json()
            logger.warning(f"AI Service pipeline failed: {res.status_code} {res.text}")
            return None
        except Exception as e:
            logger.warning(f"AI Service pipeline request error: {e}")
            return None


ai_client = AIServiceClient()
