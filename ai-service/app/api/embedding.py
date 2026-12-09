"""Face embedding extraction endpoint."""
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
    check_liveness: bool = False
    bbox: Optional[list] = None  # [x1,y1,x2,y2] optional face crop hint


class EmbedResponse(BaseModel):
    embedding: List[float]
    embedding_dim: int = 0
    model: str = "none"
    face_detected: bool
    liveness_passed: Optional[bool] = None
    liveness_score: Optional[float] = None
    det_score: Optional[float] = None


@router.post("/extract", response_model=EmbedResponse)
def extract_embedding(request: EmbedRequest):
    """Extract ArcFace 512D embedding from an image."""
    if not face_service.is_loaded:
        raise HTTPException(status_code=503, detail="Face detection models not loaded")

    img = decode_image(request.image_base64)
    faces = face_service.detect_faces(img)

    if not faces:
        return EmbedResponse(
            embedding=[],
            embedding_dim=face_service.embedding_dim,
            model=face_service.engine_name,
            face_detected=False,
            liveness_passed=None,
            liveness_score=None,
            det_score=None,
        )

    # Pick highest-confidence face
    best = max(faces, key=lambda f: f["det_score"])
    emb = best["embedding"]

    liveness_passed = None
    liveness_score = None

    if request.check_liveness and liveness_service.is_loaded:
        bbox = best["bbox"] if request.bbox is None else request.bbox
        liveness_passed, liveness_score = liveness_service.check_liveness(img, bbox)

    emb_list = emb.tolist() if isinstance(emb, np.ndarray) else list(emb)
    return EmbedResponse(
        embedding=emb_list,
        embedding_dim=len(emb_list),
        model=face_service.engine_name,
        face_detected=True,
        liveness_passed=liveness_passed,
        liveness_score=liveness_score,
        det_score=best["det_score"],
    )
