"""Full recognition pipeline endpoint (detect + liveness + embed)."""
import logging
from typing import List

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
    check_liveness: bool = True
    min_det_score: float = 0.5


class PipelineResponse(BaseModel):
    face_detected: bool
    face_count: int
    embedding: List[float]       # 512D ArcFace or 128D SFace unit vector
    embedding_dim: int = 0
    det_score: float
    liveness_passed: bool
    liveness_score: float
    quality_score: float = 1.0
    quality_issues: List[str] = []
    liveness_mode: str = "texture+fft"
    model: str


@router.post("/pipeline", response_model=PipelineResponse)
def recognition_pipeline(request: PipelineRequest):
    """
    Full AI pipeline: SCRFD detection -> liveness check -> ArcFace embedding.
    Returns 512D embedding ready for pgvector cosine similarity search.
    """
    if not face_service.is_loaded:
        raise HTTPException(status_code=503, detail="AI models not loaded")

    img = decode_image(request.image_base64)
    faces = face_service.detect_faces(img)

    # Filter by detection threshold
    faces = [f for f in faces if f["det_score"] >= request.min_det_score]

    if not faces:
        return PipelineResponse(
            face_detected=False,
            face_count=0,
            embedding=[],
            embedding_dim=face_service.embedding_dim,
            det_score=0.0,
            liveness_passed=False,
            liveness_score=0.0,
            model=face_service.engine_name,
        )

    face_count = len(faces)
    best = max(faces, key=lambda f: f["det_score"])
    emb = best["embedding"]

    # Liveness & quality gate
    liveness_passed = True
    liveness_score = 1.0
    if request.check_liveness and liveness_service.is_loaded:
        liveness_passed, liveness_score = liveness_service.check_liveness(img, best["bbox"])

    quality_score, quality_issues = liveness_service.check_face_quality(img, best["bbox"], best.get("kps"))
    liveness_mode = "texture+fft" if liveness_service.using_fallback else "minifasnet+fft"

    if isinstance(emb, np.ndarray):
        norm = np.linalg.norm(emb)
        if norm > 0:
            emb = emb / norm
        emb_list = emb.tolist()
    else:
        emb_list = list(emb)

    return PipelineResponse(
        face_detected=True,
        face_count=face_count,
        embedding=emb_list,
        embedding_dim=len(emb_list),
        det_score=float(best["det_score"]),
        liveness_passed=liveness_passed,
        liveness_score=float(liveness_score),
        quality_score=quality_score,
        quality_issues=quality_issues,
        liveness_mode=liveness_mode,
        model=face_service.engine_name,
    )
