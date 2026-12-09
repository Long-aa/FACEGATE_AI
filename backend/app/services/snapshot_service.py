"""
Snapshot evidence storage helper for FaceGate AI security alerts.
Decodes base64 camera frames, resizes/compresses them safely to JPEG,
and stores them under uploads/snapshots/YYYY-MM-DD/<uuid>.jpg.
"""
from __future__ import annotations

import base64
import io
import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from PIL import Image

logger = logging.getLogger(__name__)

# Base uploads directory inside backend/
BACKEND_ROOT = Path(__file__).resolve().parent.parent.parent
UPLOADS_DIR = BACKEND_ROOT / "uploads"
SNAPSHOTS_DIR = UPLOADS_DIR / "snapshots"
MAX_SNAPSHOT_WIDTH = 640
JPEG_QUALITY = 80


def ensure_upload_dirs() -> None:
    """Ensure local upload directories exist."""
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)


def save_alert_snapshot(image_base64: Optional[str]) -> Optional[str]:
    """
    Decode a base64 image frame and persist a compressed JPEG snapshot for alert evidence.

    Args:
        image_base64 (Optional[str]): Raw base64 or data URI image string.

    Returns:
        Optional[str]: Relative URL path (e.g. '/uploads/snapshots/2026-12-01/<id>.jpg'),
            or None if input is empty or invalid.
    """
    if not image_base64 or not isinstance(image_base64, str):
        return None

    raw = image_base64.strip()
    if not raw:
        return None

    try:
        if "," in raw and raw.startswith("data:"):
            raw = raw.split(",", 1)[1]

        if len(raw) > 8_000_000:
            return None

        img_bytes = base64.b64decode(raw, validate=False)
        if not img_bytes or len(img_bytes) < 32 or len(img_bytes) > 6_000_000:
            return None

        with Image.open(io.BytesIO(img_bytes)) as img:
            if img.width * img.height > 16_000_000:
                return None
            rgb_img = img.convert("RGB")
            if rgb_img.width > MAX_SNAPSHOT_WIDTH:
                ratio = MAX_SNAPSHOT_WIDTH / float(rgb_img.width)
                new_height = max(1, int(rgb_img.height * ratio))
                rgb_img = rgb_img.resize((MAX_SNAPSHOT_WIDTH, new_height), Image.Resampling.LANCZOS)

            date_folder = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            target_dir = SNAPSHOTS_DIR / date_folder
            target_dir.mkdir(parents=True, exist_ok=True)

            filename = f"{uuid.uuid4().hex}.jpg"
            target_path = target_dir / filename
            rgb_img.save(target_path, format="JPEG", quality=JPEG_QUALITY, optimize=True)

        return f"/uploads/snapshots/{date_folder}/{filename}"
    except Exception as exc:
        logger.debug(f"Could not save alert snapshot: {exc}")
        return None
