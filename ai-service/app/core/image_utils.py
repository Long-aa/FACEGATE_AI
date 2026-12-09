"""Shared image decoding and safety validation helpers for AI Microservice."""
from __future__ import annotations

import base64
import cv2
from fastapi import HTTPException
import numpy as np

MAX_BASE64_LENGTH = 14_000_000
MAX_IMAGE_BYTES = 10_000_000
MAX_IMAGE_PIXELS = 16_000_000


def decode_image(image_base64: str) -> np.ndarray:
    """Decode base64 image with size and decompression-bomb bounds into BGR ndarray."""
    if not image_base64:
        raise HTTPException(status_code=400, detail="Missing image payload")
    if len(image_base64) > MAX_BASE64_LENGTH:
        raise HTTPException(status_code=413, detail="Image payload too large")

    payload = image_base64.split(",", 1)[1] if "," in image_base64 else image_base64
    try:
        img_bytes = base64.b64decode(payload, validate=False)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Invalid base64 encoding: {exc}") from exc

    if len(img_bytes) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="Decoded image exceeds 10MB limit")

    img_array = np.frombuffer(img_bytes, dtype=np.uint8)
    img = cv2.imdecode(img_array, cv2.IMREAD_COLOR)
    if img is None or img.size == 0:
        raise HTTPException(status_code=400, detail="Could not decode image bytes")

    height, width = img.shape[:2]
    if height * width > MAX_IMAGE_PIXELS:
        raise HTTPException(status_code=413, detail="Image resolution exceeds maximum supported pixels")
    return img
