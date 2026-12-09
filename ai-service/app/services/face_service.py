"""
FaceService: Dual-engine Deep Face Detection & Recognition.
Priority 1: InsightFace (SCRFD + ArcFace 512D) when insightface is installed.
Priority 2: OpenCV Zoo Native ONNX (YuNet + SFace 128D) via cv2.FaceDetectorYN / cv2.FaceRecognizerSF.
Singleton pattern — loaded once at startup and thread-safe for sync threadpool execution.
"""
import logging
import os
import threading
from typing import Any, Dict, List, Optional

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class FaceService:
    def __init__(self):
        self._app = None
        self._yunet = None
        self._sface = None
        self._loaded = False
        self._engine_name = "none"
        self._embedding_dim = 0
        self._cv_lock = threading.Lock()

    def load_models(self, models_dir: str = "models"):
        """Load InsightFace models if available, else OpenCV YuNet + SFace ONNX models."""
        os.makedirs(models_dir, exist_ok=True)

        # 1. Try InsightFace buffalo_l (512D ArcFace)
        try:
            from insightface.app import FaceAnalysis

            self._app = FaceAnalysis(
                name="buffalo_l",
                root=models_dir,
                providers=["CPUExecutionProvider"],
            )
            self._app.prepare(ctx_id=-1, det_size=(640, 640))
            self._loaded = True
            self._engine_name = "arcface_512d"
            self._embedding_dim = 512
            logger.info("InsightFace buffalo_l models loaded successfully (arcface_512d)")
            return
        except Exception as e:
            logger.info(f"InsightFace unavailable ({e}); trying native OpenCV YuNet + SFace...")

        # 2. Try OpenCV Native YuNet + SFace (128D deep CNN embedding)
        yunet_path = os.path.join(models_dir, "opencv_face", "face_detection_yunet_2023mar.onnx")
        sface_path = os.path.join(models_dir, "opencv_face", "face_recognition_sface_2021dec.onnx")
        if os.path.exists(yunet_path) and os.path.exists(sface_path):
            try:
                self._yunet = cv2.FaceDetectorYN.create(yunet_path, "", (320, 320), 0.55, 0.3, 5000)
                self._sface = cv2.FaceRecognizerSF.create(sface_path, "")
                self._loaded = True
                self._engine_name = "sface_128d"
                self._embedding_dim = 128
                logger.info("OpenCV YuNet + SFace ONNX models loaded successfully (sface_128d)")
                return
            except Exception as cv_err:
                logger.warning(f"OpenCV YuNet/SFace load failed: {cv_err}")

        self._loaded = False
        self._engine_name = "none"
        self._embedding_dim = 0
        logger.warning("No Deep CNN face model available; AI service running in fallback mode.")

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def engine_name(self) -> str:
        return self._engine_name

    @property
    def embedding_dim(self) -> int:
        return self._embedding_dim

    def detect_faces(self, image: np.ndarray) -> List[Dict[str, Any]]:
        """
        Detect faces in an image and extract normalized deep embeddings.
        Returns list of dicts with keys: bbox, kps, det_score, embedding.
        """
        if not self._loaded:
            raise RuntimeError("Face recognition models not loaded")

        if self._engine_name == "arcface_512d" and self._app is not None:
            faces = self._app.get(image)
            result = []
            for face in faces:
                emb = face.embedding
                if emb is not None:
                    norm = np.linalg.norm(emb)
                    if norm > 0:
                        emb = emb / norm
                result.append({
                    "bbox": face.bbox.tolist(),
                    "kps": face.kps.tolist() if face.kps is not None else None,
                    "det_score": float(face.det_score) if face.det_score is not None else 0.0,
                    "embedding": emb,
                })
            return result

        if self._yunet is None or self._sface is None:
            raise RuntimeError("OpenCV YuNet/SFace models not initialized")

        h, w = image.shape[:2]
        if h <= 0 or w <= 0:
            return []

        # Downscale oversized frames so detection stays < 50ms while preserving aspect ratio
        max_dim = 640
        scale = min(1.0, max_dim / float(max(h, w)))
        det_img = cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale)))) if scale < 1.0 else image
        dh, dw = det_img.shape[:2]

        with self._cv_lock:
            self._yunet.setInputSize((dw, dh))
            _, raw_faces = self._yunet.detect(det_img)

        if raw_faces is None or len(raw_faces) == 0:
            return []

        result: List[Dict[str, Any]] = []
        inv_scale = 1.0 / scale
        for row in raw_faces:
            # Rescale detected bbox + 5 keypoints back to original image space for high-res alignCrop
            scaled_row = row.copy()
            if scale < 1.0:
                scaled_row[0:4] = row[0:4] * inv_scale
                scaled_row[4:14] = row[4:14] * inv_scale

            with self._cv_lock:
                aligned = self._sface.alignCrop(image, scaled_row)
                feat = self._sface.feature(aligned)

            emb = feat.flatten().astype(np.float32)
            norm = float(np.linalg.norm(emb))
            if norm > 0:
                emb = emb / norm

            x1, y1, bw, bh = [float(v) for v in scaled_row[0:4]]
            kps = [
                [float(scaled_row[4]), float(scaled_row[5])],
                [float(scaled_row[6]), float(scaled_row[7])],
                [float(scaled_row[8]), float(scaled_row[9])],
                [float(scaled_row[10]), float(scaled_row[11])],
                [float(scaled_row[12]), float(scaled_row[13])],
            ]
            result.append({
                "bbox": [x1, y1, x1 + bw, y1 + bh],
                "kps": kps,
                "det_score": float(scaled_row[14]),
                "embedding": emb,
            })

        return result

    def extract_embedding(self, image: np.ndarray) -> Optional[np.ndarray]:
        """Extract normalized deep embedding from the highest-confidence face in image."""
        faces = self.detect_faces(image)
        if not faces:
            return None
        best = max(faces, key=lambda f: f["det_score"])
        return best["embedding"]

    def get_face_count(self, image: np.ndarray) -> int:
        """Return number of faces detected in image."""
        faces = self.detect_faces(image)
        return len(faces)


# Singleton instance
face_service = FaceService()

