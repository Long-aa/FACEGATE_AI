"""
Standardized AI Recognition Pipeline endpoint:
1. Decode image(s)
2. Face Detection (YuNet / SCRFD)
3. Face Quality & Alignment check
4. Multi-Signal 3-State Anti-Spoofing / PAD (MiniFASNetV2/V1SE Ensemble + Calibrated Passive + Temporal + Motion)
   STRICTLY BEFORE embedding extraction
5. Extract L2-normalized Face Embedding ONLY when pad_decision == "REAL" (or liveness explicitly disabled)
"""
import logging
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException
import numpy as np
from pydantic import BaseModel

from app.core.image_utils import decode_image
from app.services.face_service import face_service
from app.services.liveness_service import liveness_service

router = APIRouter()
logger = logging.getLogger(__name__)


class PipelineRequest(BaseModel):
    image_base64: str
    frames_base64: Optional[List[str]] = None
    check_liveness: bool = True
    min_det_score: float = 0.55
    motion_metrics: Optional[Dict[str, Any]] = None
    active_liveness_verified: Optional[bool] = None


class PipelineResponse(BaseModel):
    face_detected: bool
    face_count: int
    embedding: List[float]       # 512D ArcFace or 128D SFace L2-normalized unit vector
    embedding_dim: int = 0
    det_score: float
    bbox: Optional[List[float]] = None
    liveness_passed: bool
    liveness_score: float
    pad_decision: str = "UNCERTAIN"  # REAL | SPOOF | UNCERTAIN
    cnn_liveness_score: Optional[float] = None
    temporal_score: Optional[float] = None
    spoof_reasons: List[str] = []
    quality_score: float = 1.0
    quality_issues: List[str] = []
    liveness_mode: str = "passive_pad_v3"
    model: str
    model_version: str = "none"


@router.post("/pipeline", response_model=PipelineResponse)
def recognition_pipeline(request: PipelineRequest):
    """
    Standardized AI pipeline:
    Face Detection -> Quality & Alignment -> 3-State Anti-Spoofing (PAD) -> L2-Normalized Face Embedding.
    Never extracts/returns an identity embedding when pad_decision != REAL.
    """
    if not face_service.is_loaded:
        raise HTTPException(status_code=503, detail="AI models not loaded")

    img = decode_image(request.image_base64)

    # Step 2: Face Detection (without embedding extraction yet)
    faces = face_service.detect_faces_only(img)
    faces = [f for f in faces if f["det_score"] >= request.min_det_score]

    if not faces:
        return PipelineResponse(
            face_detected=False,
            face_count=0,
            embedding=[],
            embedding_dim=face_service.embedding_dim,
            det_score=0.0,
            bbox=None,
            liveness_passed=False,
            liveness_score=0.0,
            pad_decision="UNCERTAIN",
            cnn_liveness_score=None,
            temporal_score=None,
            spoof_reasons=[],
            quality_score=0.0,
            quality_issues=["NO_FACE_DETECTED"],
            liveness_mode="passive_pad_v3" if liveness_service.using_fallback else "minifasnet_ensemble+passive_pad_v3",
            model=face_service.engine_name,
            model_version=face_service.model_version,
        )

    face_count = len(faces)
    best = max(
        faces,
        key=lambda f: (
            max(1.0, (f["bbox"][2] - f["bbox"][0]) * (f["bbox"][3] - f["bbox"][1])) * float(f["det_score"])
        ),
    )

    # Step 3: Face Quality & Alignment check
    quality_score, quality_issues = liveness_service.check_face_quality(img, best["bbox"], best.get("kps"))

    # Step 4: Anti-Spoofing (PAD) STRICTLY BEFORE Face Embedding extraction
    extra_imgs: List[np.ndarray] = []
    if request.frames_base64:
        for b64_f in request.frames_base64[:10]:
            if not b64_f:
                continue
            try:
                extra_imgs.append(decode_image(b64_f))
            except Exception:
                continue

    liveness_passed = True
    liveness_score = 1.0
    pad_decision = "REAL"
    cnn_liveness_score: Optional[float] = None
    temporal_score: Optional[float] = None
    spoof_reasons: List[str] = []
    liveness_mode = "disabled"

    if request.check_liveness:
        pad_res = liveness_service.check_liveness_detailed(
            img,
            bbox=best["bbox"],
            extra_frames=extra_imgs if extra_imgs else None,
            motion_metrics=request.motion_metrics,
            active_liveness_verified=request.active_liveness_verified,
        )
        pad_decision = str(pad_res.get("decision") or ("REAL" if pad_res["is_real"] else "SPOOF"))
        liveness_passed = pad_decision == "REAL"
        liveness_score = float(pad_res["score"])
        cnn_liveness_score = pad_res.get("cnn_score")
        temporal_score = pad_res.get("temporal_score")
        spoof_reasons = list(pad_res.get("reasons") or [])
        liveness_mode = str(pad_res.get("mode") or "passive_pad_v3")

        if not liveness_passed:
            # Strict Fail-Closed gate: Do NOT extract/return face embedding unless PAD == REAL
            return PipelineResponse(
                face_detected=True,
                face_count=face_count,
                embedding=[],
                embedding_dim=0,
                det_score=float(best["det_score"]),
                bbox=[round(float(v), 2) for v in best["bbox"]],
                liveness_passed=False,
                liveness_score=liveness_score,
                pad_decision=pad_decision,
                cnn_liveness_score=cnn_liveness_score,
                temporal_score=temporal_score,
                spoof_reasons=spoof_reasons,
                quality_score=quality_score,
                quality_issues=quality_issues,
                liveness_mode=liveness_mode,
                model=face_service.engine_name,
                model_version=face_service.model_version,
            )

    # Step 5: Face Alignment & L2-Normalized Embedding Extraction
    emb = face_service.extract_embedding_for_face(img, best)
    emb_list = emb.tolist() if isinstance(emb, np.ndarray) else []

    return PipelineResponse(
        face_detected=True,
        face_count=face_count,
        embedding=emb_list,
        embedding_dim=len(emb_list),
        det_score=float(best["det_score"]),
        bbox=[round(float(v), 2) for v in best["bbox"]],
        liveness_passed=liveness_passed,
        liveness_score=liveness_score,
        pad_decision=pad_decision,
        cnn_liveness_score=cnn_liveness_score,
        temporal_score=temporal_score,
        spoof_reasons=spoof_reasons,
        quality_score=quality_score,
        quality_issues=quality_issues,
        liveness_mode=liveness_mode,
        model=face_service.engine_name,
        model_version=face_service.model_version,
    )
