"""Face embedding extraction endpoint with quality & 3-state anti-spoofing gate."""
import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException
import numpy as np
from pydantic import BaseModel

from app.core.image_utils import decode_image
from app.services.face_service import face_service
from app.services.liveness_service import liveness_service

router = APIRouter()
logger = logging.getLogger(__name__)


class EmbedRequest(BaseModel):
    image_base64: str
    check_liveness: bool = True
    bbox: Optional[list] = None  # [x1,y1,x2,y2] optional face crop hint


class EmbedResponse(BaseModel):
    embedding: List[float]
    embedding_dim: int = 0
    model: str = "none"
    model_version: str = "none"
    face_detected: bool
    face_count: int = 0
    liveness_passed: Optional[bool] = None
    liveness_score: Optional[float] = None
    pad_decision: Optional[str] = None
    spoof_reasons: List[str] = []
    quality_score: Optional[float] = None
    quality_issues: List[str] = []
    det_score: Optional[float] = None


@router.post("/extract", response_model=EmbedResponse)
def extract_embedding(request: EmbedRequest):
    """Extract L2-normalized deep face embedding after quality & 3-state PAD verification."""
    if not face_service.is_loaded:
        raise HTTPException(status_code=503, detail="Face detection models not loaded")

    img = decode_image(request.image_base64)
    faces = face_service.detect_faces_only(img)

    if not faces:
        return EmbedResponse(
            embedding=[],
            embedding_dim=face_service.embedding_dim,
            model=face_service.engine_name,
            model_version=face_service.model_version,
            face_detected=False,
            face_count=0,
            liveness_passed=None,
            liveness_score=None,
            pad_decision="UNCERTAIN",
            spoof_reasons=[],
            quality_score=0.0,
            quality_issues=["NO_FACE_DETECTED"],
            det_score=None,
        )

    best = max(faces, key=lambda f: f["det_score"])
    bbox = best["bbox"] if request.bbox is None else request.bbox
    quality_score, quality_issues = liveness_service.check_face_quality(img, bbox, best.get("kps"))

    liveness_passed = None
    liveness_score = None
    pad_decision: Optional[str] = None
    spoof_reasons: List[str] = []

    if request.check_liveness:
        pad_res = liveness_service.check_liveness_detailed(img, bbox=bbox)
        pad_decision = str(pad_res.get("decision") or ("REAL" if pad_res["is_real"] else "SPOOF"))
        liveness_passed = pad_decision == "REAL"
        liveness_score = float(pad_res["score"])
        spoof_reasons = list(pad_res.get("reasons") or [])
        if not liveness_passed:
            return EmbedResponse(
                embedding=[],
                embedding_dim=0,
                model=face_service.engine_name,
                model_version=face_service.model_version,
                face_detected=True,
                face_count=len(faces),
                liveness_passed=False,
                liveness_score=liveness_score,
                pad_decision=pad_decision,
                spoof_reasons=spoof_reasons,
                quality_score=quality_score,
                quality_issues=quality_issues,
                det_score=best["det_score"],
            )

    emb = face_service.extract_embedding_for_face(img, best)
    emb_list = emb.tolist() if isinstance(emb, np.ndarray) else []
    return EmbedResponse(
        embedding=emb_list,
        embedding_dim=len(emb_list),
        model=face_service.engine_name,
        model_version=face_service.model_version,
        face_detected=True,
        face_count=len(faces),
        liveness_passed=liveness_passed,
        liveness_score=liveness_score,
        pad_decision=pad_decision or "REAL",
        spoof_reasons=spoof_reasons,
        quality_score=quality_score,
        quality_issues=quality_issues,
        det_score=best["det_score"],
    )
