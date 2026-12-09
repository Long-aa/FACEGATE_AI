"""Face detection endpoint."""
import logging
from typing import List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from app.core.image_utils import decode_image
from app.services.face_service import face_service

router = APIRouter()
logger = logging.getLogger(__name__)


class DetectRequest(BaseModel):
    image_base64: str  # base64-encoded image bytes


class FaceBox(BaseModel):
    bbox: list        # [x1, y1, x2, y2]
    kps: Optional[list] = None  # 5 keypoints
    det_score: float


class DetectResponse(BaseModel):
    face_count: int
    faces: List[FaceBox]


@router.post("/detect", response_model=DetectResponse)
def detect_faces(request: DetectRequest):
    """Detect faces in an image using SCRFD."""
    if not face_service.is_loaded:
        raise HTTPException(status_code=503, detail="Face detection models not loaded")

    img = decode_image(request.image_base64)
    faces = face_service.detect_faces(img)

    return DetectResponse(
        face_count=len(faces),
        faces=[
            FaceBox(
                bbox=f["bbox"],
                kps=f["kps"],
                det_score=f["det_score"],
            )
            for f in faces
        ],
    )
