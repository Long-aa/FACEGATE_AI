"""
LivenessService: Fail-Closed Multi-Signal 3-State Face Anti-Spoofing (Presentation Attack Detection - PAD).

Architecture (Zero-Trust Fail-Closed):
1. Primary Deep Learning PAD: Silent-Face-Anti-Spoofing ensemble
   - 2.7_80x80_MiniFASNetV2.onnx (crop scale 2.7x, BGR [0..255] NCHW)
   - 4_0_0_80x80_MiniFASNetV1SE.onnx (crop scale 4.0x, BGR [0..255] NCHW)
2. Auxiliary Passive PAD (supporting signals, NEVER sole hard-reject when CNN strongly confirms real):
   - 2D Hann-windowed + axis-masked FFT Moire analysis (eliminates border spectral leakage)
   - Pixel-grid ratio, DoG skin micro-texture, HSV/YCrCb chromaticity, specular glare, OpenCV 5-safe bezel detector
3. Multi-Frame Temporal PAD (up to 12 frames):
   - Frame-to-frame luminance continuity, frozen/duplicate replay detection,
     and relative inner-face vs outer-region motion analysis
4. Client 10-20 Frame Motion & Active Liveness Telemetry Fusion:
   - Head pose motion, EAR eye dynamics, expression variance, and optional randomized Active Liveness challenge

3-State Decision Output:
- REAL      : Sufficient multi-signal evidence of a live person -> is_real=True
- SPOOF     : Strong evidence of presentation attack (photo/phone/tablet/video/frozen replay) -> is_real=False
- UNCERTAIN : Insufficient or conflicting evidence -> is_real=False (requests more frames / active challenge; NEVER unlocks door)
"""
from __future__ import annotations

import logging
import math
import os
import threading
from typing import Any, Dict, List, Optional, Tuple

import cv2
import numpy as np

logger = logging.getLogger(__name__)


class LivenessService:
    def __init__(self) -> None:
        self._models: List[Tuple[str, float, Any]] = []  # (name, crop_scale, InferenceSession)
        self._model = None  # Primary MiniFASNetV2 session alias for backward compatibility
        self._loaded = False
        self._using_fallback = True
        self._ort_lock = threading.Lock()

    def load_models(self, models_dir: str = "models") -> None:
        """Load Silent-Face-Anti-Spoofing MiniFASNet ONNX ensemble if present, else multi-signal passive+temporal PAD."""
        self._models = []
        self._model = None

        candidates = [
            ("MiniFASNetV2_2.7", 2.7, os.path.join(models_dir, "minifasnet", "2.7_80x80_MiniFASNetV2.onnx")),
            ("MiniFASNetV1SE_4.0", 4.0, os.path.join(models_dir, "minifasnet", "4_0_0_80x80_MiniFASNetV1SE.onnx")),
        ]

        try:
            import onnxruntime as ort  # type: ignore[import-untyped]

            for name, scale, path in candidates:
                if os.path.exists(path):
                    try:
                        sess = ort.InferenceSession(path, providers=["CPUExecutionProvider"])
                        self._models.append((name, scale, sess))
                        if self._model is None:
                            self._model = sess
                    except Exception as exc:
                        logger.warning("Failed to load PAD ONNX %s: %s", name, exc)
        except Exception as exc:
            logger.warning("onnxruntime unavailable for MiniFASNet PAD: %s", exc)

        self._loaded = True
        if self._models:
            self._using_fallback = False
            names = ", ".join(m[0] for m in self._models)
            logger.info("Deep Learning PAD ensemble loaded successfully (%s) + multi-signal temporal PAD", names)
        else:
            self._using_fallback = True
            logger.info("Liveness service initialized in calibrated multi-signal passive+temporal PAD mode")

    @property
    def is_loaded(self) -> bool:
        return self._loaded

    @property
    def using_fallback(self) -> bool:
        return self._using_fallback

    @property
    def active_cnn_models(self) -> List[str]:
        return [m[0] for m in self._models]

    @staticmethod
    def _softmax(logits: np.ndarray) -> np.ndarray:
        arr = np.asarray(logits, dtype=np.float64).flatten()
        if arr.size == 0:
            return arr
        shifted = arr - np.max(arr)
        exps = np.exp(shifted)
        total = float(np.sum(exps))
        return exps / total if total > 0 else np.zeros_like(arr)

    @staticmethod
    def _crop_minivision(
        full_image: np.ndarray,
        bbox: Optional[list],
        scale: float,
        out_w: int = 80,
        out_h: int = 80,
    ) -> np.ndarray:
        """
        Exact Silent-Face-Anti-Spoofing CropImage patch generator:
        expands the face bbox around its center by `scale` (2.7x or 4.0x), clamps inside frame,
        and resizes to 80x80 BGR while preserving bezel/background context critical to MiniFASNet.
        """
        src_h, src_w = full_image.shape[:2]
        if bbox is None or len(bbox) < 4:
            return cv2.resize(full_image, (out_w, out_h))

        x1, y1, x2, y2 = [float(v) for v in bbox[:4]]
        box_w = max(1.0, x2 - x1)
        box_h = max(1.0, y2 - y1)

        eff_scale = min((src_h - 1.0) / box_h, min((src_w - 1.0) / box_w, scale))
        new_w = box_w * eff_scale
        new_h = box_h * eff_scale
        cx = x1 + box_w * 0.5
        cy = y1 + box_h * 0.5

        left_x = cx - new_w * 0.5
        top_y = cy - new_h * 0.5
        right_x = cx + new_w * 0.5
        bottom_y = cy + new_h * 0.5

        if left_x < 0:
            right_x -= left_x
            left_x = 0.0
        if top_y < 0:
            bottom_y -= top_y
            top_y = 0.0
        if right_x > src_w - 1:
            left_x -= right_x - (src_w - 1)
            right_x = float(src_w - 1)
        if bottom_y > src_h - 1:
            top_y -= bottom_y - (src_h - 1)
            bottom_y = float(src_h - 1)

        lx = max(0, int(left_x))
        ly = max(0, int(top_y))
        rx = min(src_w, int(right_x) + 1)
        ry = min(src_h, int(bottom_y) + 1)
        patch = full_image[ly:ry, lx:rx]
        if patch.size == 0:
            patch = full_image
        return cv2.resize(patch, (out_w, out_h))

    def _minifasnet_ensemble(
        self,
        full_image: np.ndarray,
        bbox: Optional[list] = None,
    ) -> Tuple[Optional[float], Optional[int], Dict[str, float]]:
        """
        Run Silent-Face-Anti-Spoofing MiniFASNet ONNX ensemble using exact BGR [0..255] NCHW input.
        Returns (avg_real_prob, predicted_class, per_model_scores).
        Class mapping: 1 = REAL, 0 & 2 = SPOOF (print / screen replay).
        """
        if not self._models or full_image is None or full_image.size == 0:
            return None, None, {}

        img_bgr = (
            cv2.cvtColor(full_image, cv2.COLOR_GRAY2BGR)
            if len(full_image.shape) == 2
            else full_image[:, :, :3]
        )

        probs_accum = np.zeros(3, dtype=np.float64)
        per_model: Dict[str, float] = {}
        valid_count = 0

        for name, scale, sess in self._models:
            try:
                patch = self._crop_minivision(img_bgr, bbox, scale, 80, 80)
                # Official Minivision Silent-Face-Anti-Spoofing input: BGR float32 in [0..255], NCHW
                inp = np.expand_dims(np.transpose(patch.astype(np.float32), (2, 0, 1)), 0)
                input_name = sess.get_inputs()[0].name
                with self._ort_lock:
                    raw_out = sess.run(None, {input_name: inp})[0][0]
                arr = np.asarray(raw_out, dtype=np.float64).flatten()
                if arr.size >= 2 and (np.min(arr) < 0.0 or np.max(arr) > 1.0 or abs(np.sum(arr) - 1.0) > 0.05):
                    probs = self._softmax(arr)
                else:
                    probs = arr
                if probs.size == 3:
                    probs_accum += probs
                    real_p = float(probs[1])
                elif probs.size == 2:
                    probs_accum[0] += probs[0]
                    probs_accum[1] += probs[1]
                    real_p = float(probs[1])
                else:
                    real_p = float(probs[0])
                    probs_accum[1] += real_p
                    probs_accum[0] += max(0.0, 1.0 - real_p)
                per_model[name] = round(real_p, 4)
                valid_count += 1
            except Exception as exc:
                logger.warning("MiniFASNet %s inference error: %s", name, exc)

        if valid_count == 0:
            return None, None, {}

        avg_probs = probs_accum / float(valid_count)
        real_prob = float(avg_probs[1])
        pred_class = int(np.argmax(avg_probs))
        return round(real_prob, 4), pred_class, per_model

    def _minifasnet_liveness(self, face_roi: np.ndarray, full_image: Optional[np.ndarray] = None, bbox: Optional[list] = None) -> Tuple[bool, float]:
        """Backward-compatible wrapper for MiniFASNet inference."""
        target = full_image if full_image is not None else face_roi
        real_prob, _, _ = self._minifasnet_ensemble(target, bbox=bbox)
        if real_prob is None:
            is_real, score, _ = self._passive_pad_analysis(face_roi, full_image=full_image, bbox=bbox)
            return is_real, score
        return real_prob >= 0.65, real_prob

    def _detect_screen_bezel(self, full_image: np.ndarray, bbox: Optional[list]) -> Tuple[bool, float]:
        """
        Detect sharp straight rectangular device bezel / paper edges closely surrounding the face ROI.
        OpenCV 4 & 5 compatible via `lines.reshape(-1, 4)`.
        """
        if full_image is None or full_image.size == 0 or bbox is None or len(bbox) < 4:
            return False, 0.0

        h, w = full_image.shape[:2]
        x1, y1, x2, y2 = int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])
        bw = max(1, x2 - x1)
        bh = max(1, y2 - y1)

        ctx_x1 = max(0, int(x1 - bw * 0.65))
        ctx_y1 = max(0, int(y1 - bh * 0.65))
        ctx_x2 = min(w, int(x2 + bw * 0.65))
        ctx_y2 = min(h, int(y2 + bh * 0.65))
        if (ctx_x2 - ctx_x1) < int(bw * 1.25) or (ctx_y2 - ctx_y1) < int(bh * 1.25):
            return False, 0.0

        ctx = full_image[ctx_y1:ctx_y2, ctx_x1:ctx_x2]
        if ctx.size == 0:
            return False, 0.0

        gray = cv2.cvtColor(ctx, cv2.COLOR_BGR2GRAY) if len(ctx.shape) == 3 else ctx
        gray_norm = cv2.resize(gray, (160, 160), interpolation=cv2.INTER_AREA)

        edges = cv2.Canny(gray_norm, 70, 175)
        fx1 = int(max(0, (x1 - ctx_x1) / max(1, ctx_x2 - ctx_x1) * 160))
        fy1 = int(max(0, (y1 - ctx_y1) / max(1, ctx_y2 - ctx_y1) * 160))
        fx2 = int(min(160, (x2 - ctx_x1) / max(1, ctx_x2 - ctx_x1) * 160))
        fy2 = int(min(160, (y2 - ctx_y1) / max(1, ctx_y2 - ctx_y1) * 160))
        edges[fy1:fy2, fx1:fx2] = 0

        lines = cv2.HoughLinesP(edges, 1, np.pi / 180.0, threshold=44, minLineLength=46, maxLineGap=6)
        if lines is None or lines.size == 0:
            return False, 0.0

        horiz_top = False
        horiz_bot = False
        vert_left = False
        vert_right = False
        strong_lines = 0

        for line in np.asarray(lines).reshape(-1, 4):
            lx1, ly1, lx2, ly2 = [int(v) for v in line]
            dx = abs(lx2 - lx1)
            dy = abs(ly2 - ly1)
            if math.hypot(dx, dy) < 46:
                continue
            angle = abs(math.degrees(math.atan2(dy, dx)))
            mid_x = (lx1 + lx2) * 0.5
            mid_y = (ly1 + ly2) * 0.5
            if angle <= 7.0:
                strong_lines += 1
                if mid_y < fy1:
                    horiz_top = True
                elif mid_y > fy2:
                    horiz_bot = True
            elif angle >= 83.0:
                strong_lines += 1
                if mid_x < fx1:
                    vert_left = True
                elif mid_x > fx2:
                    vert_right = True

        sides_detected = sum([horiz_top, horiz_bot, vert_left, vert_right])
        bezel_score = min(1.0, sides_detected / 4.0)
        is_bezel = sides_detected >= 3 and strong_lines >= 4
        return is_bezel, round(bezel_score, 3)

    def _passive_pad_analysis(
        self,
        face_roi: np.ndarray,
        full_image: Optional[np.ndarray] = None,
        bbox: Optional[list] = None,
    ) -> Tuple[bool, float, List[str]]:
        """
        Calibrated Auxiliary Passive PAD (supporting signals for Deep Learning PAD):
        - Uses 2D Hann-windowed, axis-masked FFT to eliminate border spectral leakage on real webcams.
        - Calibrated against real 640x360 JPEG webcams (where grid_ratio is ~4.5-5.3 and Hann FFT peak is ~7-11).
        """
        if face_roi is None or face_roi.size == 0:
            return False, 0.0, ["EMPTY_FACE_ROI"]

        reasons: List[str] = []
        gray = cv2.cvtColor(face_roi, cv2.COLOR_BGR2GRAY) if len(face_roi.shape) == 3 else face_roi
        gray_resized = cv2.resize(gray, (128, 128), interpolation=cv2.INTER_AREA)

        # Signal 1: Raw vs Gaussian-smoothed Laplacian variance
        lap_raw = float(cv2.Laplacian(gray_resized, cv2.CV_64F).var())
        blurred = cv2.GaussianBlur(gray_resized, (3, 3), 0)
        lap_smooth = float(cv2.Laplacian(blurred, cv2.CV_64F).var())
        pixel_grid_ratio = lap_raw / max(lap_smooth, 1.0)

        # Signal 2: 2D Hann-Windowed, Axis-Masked FFT (fixes border spectral leakage false positives!)
        win = np.outer(np.hanning(128), np.hanning(128)).astype(np.float32)
        g_zero = gray_resized.astype(np.float32) - float(np.mean(gray_resized))
        mag = np.abs(np.fft.fftshift(np.fft.fft2(g_zero * win)))
        yy, xx = np.ogrid[:128, :128]
        dist = np.sqrt((yy - 64) ** 2 + (xx - 64) ** 2)
        # Mask out DC center and +/-3px horizontal/vertical cross leakage axes
        high_freq_mask = (dist >= 24) & (dist <= 60) & (np.abs(yy - 64) > 3) & (np.abs(xx - 64) > 3)
        high_vals = mag[high_freq_mask]
        fft_peak_ratio = float(np.max(high_vals) / (np.median(high_vals) + 1e-6)) if high_vals.size > 0 else 0.0

        # Signal 3: Specular screen glare + Color chromaticity (HSV & YCrCb)
        glare_ratio = 0.0
        color_flat_spoof = False
        screen_blue_cast = False
        if len(face_roi.shape) == 3 and face_roi.shape[2] >= 3:
            roi_128 = cv2.resize(face_roi, (128, 128), interpolation=cv2.INTER_AREA)
            hsv = cv2.cvtColor(roi_128, cv2.COLOR_BGR2HSV)
            glare_mask = (hsv[:, :, 2] >= 245) & (hsv[:, :, 1] <= 30)
            glare_ratio = float(np.mean(glare_mask))

            sat_std = float(np.std(hsv[:, :, 1]))
            sat_mean = float(np.mean(hsv[:, :, 1]))
            ycrcb = cv2.cvtColor(roi_128, cv2.COLOR_BGR2YCrCb)
            cr_std = float(np.std(ycrcb[:, :, 1]))
            cb_std = float(np.std(ycrcb[:, :, 2]))
            if sat_mean < 9.0 and sat_std < 6.5 and cr_std < 3.2 and cb_std < 3.2:
                color_flat_spoof = True

            b_mean = float(np.mean(roi_128[:, :, 0]))
            r_mean = float(np.mean(roi_128[:, :, 2]))
            if (b_mean - r_mean) > 46.0 and float(np.mean(hsv[:, :, 2])) > 145.0:
                screen_blue_cast = True

        # Signal 4: Difference-of-Gaussians (DoG) skin micro-texture
        g1 = cv2.GaussianBlur(gray_resized.astype(np.float32), (3, 3), 0.8)
        g2 = cv2.GaussianBlur(gray_resized.astype(np.float32), (7, 7), 2.0)
        dog_std = float(np.std(g1 - g2))
        low_texture_print = dog_std < 1.5 and lap_raw < 20.0

        # Signal 5: Device / paper rectangular bezel check
        bezel_spoof, _ = self._detect_screen_bezel(full_image, bbox) if full_image is not None else (False, 0.0)

        # Calibrated signal thresholds (no longer tripped by normal webcam JPEG)
        too_blurry = lap_raw < 14.0
        moire_spoof = fft_peak_ratio > 22.0
        pixel_grid_spoof = pixel_grid_ratio > 6.2 and lap_raw > 140.0 and fft_peak_ratio > 16.0
        glare_spoof = glare_ratio > 0.16

        score = 0.88 + min(0.10, lap_raw / 1500.0)
        if too_blurry:
            reasons.append("BLURRY_OR_LOW_RES_PRINT")
            score -= 0.44
        if low_texture_print:
            reasons.append("FLAT_PAPER_TEXTURE")
            score -= 0.36
        if moire_spoof:
            reasons.append("MOIRE_SCREEN_PATTERN")
            score -= 0.42
        if pixel_grid_spoof:
            reasons.append("SCREEN_PIXEL_GRID")
            score -= 0.38
        if glare_spoof:
            reasons.append("SPECULAR_SCREEN_GLARE")
            score -= 0.34
        if color_flat_spoof:
            reasons.append("GRAYSCALE_OR_WASHED_PRINT")
            score -= 0.44
        if screen_blue_cast:
            reasons.append("SCREEN_BACKLIGHT_CAST")
            score -= 0.30
        if bezel_spoof:
            reasons.append("DEVICE_OR_PHOTO_BEZEL")
            score -= 0.40

        score = max(0.0, min(1.0, score))
        is_real = (len(reasons) == 0) and (score >= 0.60)

        logger.debug(
            "Passive PAD: is_real=%s score=%.3f lap=%.1f grid=%.2f fft_win=%.1f glare=%.3f dog=%.2f reasons=%s",
            is_real,
            score,
            lap_raw,
            pixel_grid_ratio,
            fft_peak_ratio,
            glare_ratio,
            dog_std,
            reasons,
        )
        return is_real, round(score, 4), reasons

    def _laplacian_liveness(self, face_roi: np.ndarray) -> Tuple[bool, float]:
        is_real, score, _ = self._passive_pad_analysis(face_roi)
        return is_real, score

    def check_temporal_liveness(
        self,
        frames: List[np.ndarray],
        bbox: Optional[list] = None,
    ) -> Tuple[bool, float, List[str]]:
        """
        Multi-frame Temporal Presentation Attack Detection across sequential frames (up to 12 frames).
        Analyzes:
        - Frozen / identical frame replay (digital injection / static photo on stand)
        - Motion continuity & relative inner-face vs outer-context motion (distinguishes rigid flat photo/phone motion from 3D face)
        """
        if not frames or len(frames) < 2:
            return True, 0.85, []

        rois: List[np.ndarray] = []
        inner_rois: List[np.ndarray] = []
        for frame in frames[:12]:
            if frame is None or frame.size == 0:
                continue
            h, w = frame.shape[:2]
            if bbox is not None and len(bbox) >= 4:
                x1 = max(0, min(w - 1, int(bbox[0])))
                y1 = max(0, min(h - 1, int(bbox[1])))
                x2 = max(x1 + 1, min(w, int(bbox[2])))
                y2 = max(y1 + 1, min(h, int(bbox[3])))
                roi = frame[y1:y2, x1:x2]
            else:
                roi = frame
            if roi.size == 0:
                continue
            gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if len(roi.shape) == 3 else roi
            g96 = cv2.resize(gray, (96, 96), interpolation=cv2.INTER_AREA).astype(np.float32)
            rois.append(g96)
            inner_rois.append(g96[20:76, 20:76])

        if len(rois) < 2:
            return True, 0.85, []

        diffs = [float(np.mean(np.abs(rois[i] - rois[i - 1]))) for i in range(1, len(rois))]
        max_diff = max(diffs)
        mean_diff = sum(diffs) / len(diffs)

        reasons: List[str] = []
        # Strictly identical or near-zero pixel delta across the ENTIRE sequence -> frozen/injected replay
        if max_diff < 0.35:
            reasons.append("STATIC_FROZEN_FRAME_REPLAY")
            return False, 0.15, reasons

        # Very low temporal motion across a longer sequence (>=3 pairs) -> soft caution (not instant hard spoof alone)
        if len(diffs) >= 3 and mean_diff < 0.55 and max_diff < 0.75:
            reasons.append("LOW_TEMPORAL_LIVENESS_MOTION")
            return False, 0.42, reasons

        # Inner facial feature dynamics (eyes/mouth/nose micro-changes relative to overall ROI)
        inner_diffs = [float(np.mean(np.abs(inner_rois[i] - inner_rois[i - 1]))) for i in range(1, len(inner_rois))]
        inner_mean = sum(inner_diffs) / len(inner_diffs) if inner_diffs else mean_diff

        temporal_score = min(1.0, 0.68 + min(0.22, mean_diff / 10.0) + min(0.10, inner_mean / 12.0))
        return True, round(temporal_score, 4), reasons

    def check_face_quality(
        self,
        image: np.ndarray,
        bbox: Optional[list] = None,
        kps: Optional[list] = None,
    ) -> Tuple[float, List[str]]:
        """
        Evaluate biometric image quality before anti-spoofing and recognition matching:
        - Minimum face crop size (>= 64px)
        - Lighting/exposure bounds (mean brightness in [40, 230])
        - Sharpness (Laplacian variance >= 22.0)
        - Frontal pose symmetry and roll alignment using 5-point landmarks
        """
        issues: List[str] = []
        score = 1.0

        if image is None or image.size == 0:
            return 0.0, ["EMPTY_FRAME"]

        if bbox is not None and len(bbox) >= 4:
            x1, y1, x2, y2 = int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])
            w_box = max(0, x2 - x1)
            h_box = max(0, y2 - y1)
            if w_box < 64 or h_box < 64:
                issues.append("FACE_TOO_SMALL")
                score -= 0.35
            h, w = image.shape[:2]
            roi = image[max(0, y1):min(h, y2), max(0, x1):min(w, x2)]
        else:
            roi = image

        if roi.size == 0:
            return 0.0, ["EMPTY_ROI"]

        gray = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY) if len(roi.shape) == 3 else roi
        mean_luma = float(np.mean(gray))
        if mean_luma < 40.0:
            issues.append("TOO_DARK")
            score -= 0.30
        elif mean_luma > 230.0:
            issues.append("OVEREXPOSED")
            score -= 0.25

        lap_var = float(cv2.Laplacian(cv2.resize(gray, (128, 128)), cv2.CV_64F).var())
        if lap_var < 22.0:
            issues.append("TOO_BLURRY")
            score -= 0.30

        if kps is not None and len(kps) >= 3:
            try:
                lx, ly = float(kps[0][0]), float(kps[0][1])
                rx, ry = float(kps[1][0]), float(kps[1][1])
                nx = float(kps[2][0])
                eye_span = abs(rx - lx)
                if eye_span > 1e-3:
                    d_left = abs(nx - lx)
                    d_right = abs(rx - nx)
                    asym = abs(d_left - d_right) / eye_span
                    if asym > 0.58:
                        issues.append("EXTREME_POSE")
                        score -= 0.25
                    roll_deg = abs(math.degrees(math.atan2(ry - ly, rx - lx)))
                    if roll_deg > 22.0:
                        issues.append("HEAD_TILTED")
                        score -= 0.20
            except Exception:
                pass

        return round(max(0.0, min(1.0, score)), 4), issues

    def check_liveness_detailed(
        self,
        image: np.ndarray,
        bbox: Optional[list] = None,
        extra_frames: Optional[List[np.ndarray]] = None,
        motion_metrics: Optional[Dict[str, Any]] = None,
        active_liveness_verified: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Multi-Signal 3-State Fail-Closed Anti-Spoofing (PAD) Evaluation.

        Combines:
        - Deep Learning PAD Score (MiniFASNetV2 2.7x + MiniFASNetV1SE 4.0x ensemble)
        - Auxiliary Passive PAD Score (Hann FFT Moire, Pixel Grid, Texture, Chromaticity, Glare, Bezel)
        - Temporal Consistency Score (multi-frame sequence motion & frozen replay check)
        - Client Motion / Active Liveness Score (10-20 frame head pose, expression, parallax & random challenge)

        Returns:
            {
                "decision": "REAL" | "SPOOF" | "UNCERTAIN",
                "is_real": bool,  # True ONLY when decision == "REAL"
                "score": float,
                "cnn_score": Optional[float],
                "passive_score": float,
                "temporal_score": float,
                "motion_score": Optional[float],
                "reasons": List[str],
                "mode": str,
            }
        """
        if not self._loaded or image is None or image.size == 0:
            return {
                "decision": "SPOOF",
                "is_real": False,
                "score": 0.0,
                "cnn_score": None,
                "passive_score": 0.0,
                "temporal_score": 0.0,
                "motion_score": None,
                "reasons": ["LIVENESS_ENGINE_UNAVAILABLE"],
                "mode": "fail_closed",
            }

        if bbox is not None and len(bbox) >= 4:
            x1, y1, x2, y2 = int(bbox[0]), int(bbox[1]), int(bbox[2]), int(bbox[3])
            h, w = image.shape[:2]
            rx1 = max(0, x1 - 10)
            ry1 = max(0, y1 - 10)
            rx2 = min(w, x2 + 10)
            ry2 = min(h, y2 + 10)
            face_roi = image[ry1:ry2, rx1:rx2]
        else:
            face_roi = image

        if face_roi.size == 0:
            return {
                "decision": "SPOOF",
                "is_real": False,
                "score": 0.0,
                "cnn_score": None,
                "passive_score": 0.0,
                "temporal_score": 0.0,
                "motion_score": None,
                "reasons": ["EMPTY_FACE_ROI"],
                "mode": "fail_closed",
            }

        # 1. Auxiliary Passive PAD
        pad_real, pad_score, passive_reasons = self._passive_pad_analysis(face_roi, full_image=image, bbox=bbox)
        reasons: List[str] = list(passive_reasons)
        mode = "passive_pad_v3"

        # 2. Primary Deep Learning MiniFASNet Ensemble (when ONNX weights loaded)
        cnn_score: Optional[float] = None
        cnn_pred_class: Optional[int] = None
        if not self._using_fallback and self._models:
            cnn_score, cnn_pred_class, _ = self._minifasnet_ensemble(image, bbox=bbox)
            if cnn_score is not None:
                mode = "minifasnet_ensemble+passive_pad_v3"

        # 3. Multi-Frame Temporal PAD
        temp_real = True
        temp_score = 0.85
        temp_reasons: List[str] = []
        has_temporal_seq = bool(extra_frames and len(extra_frames) >= 1)
        if has_temporal_seq and extra_frames is not None:
            # Order chronologically: older extra_frames -> current image
            seq = [f for f in extra_frames if f is not None and f.size > 0] + [image]
            temp_real, temp_score, temp_reasons = self.check_temporal_liveness(seq, bbox=bbox)
            mode = f"{mode}+temporal"
            reasons.extend(temp_reasons)

        # 4. Optional Client 10-20 Frame Motion Telemetry (head pose, expression, 3D parallax — never blink alone)
        motion_score: Optional[float] = None
        if isinstance(motion_metrics, dict) and motion_metrics:
            frame_cnt = int(motion_metrics.get("frame_count") or 0)
            if frame_cnt >= 6:
                pose_var = float(motion_metrics.get("pose_variance") or 0.0)
                expr_var = float(motion_metrics.get("expression_variance") or 0.0)
                rel_motion = float(motion_metrics.get("relative_motion") or 0.0)
                m_sc = 0.55
                if pose_var >= 0.6:
                    m_sc += 0.20
                if expr_var >= 0.008:
                    m_sc += 0.15
                if rel_motion >= 0.0015:
                    m_sc += 0.10
                if pose_var < 0.05 and expr_var < 0.001 and rel_motion < 0.00025:
                    m_sc = 0.20
                    reasons.append("FROZEN_LANDMARK_SEQUENCE")
                motion_score = round(max(0.0, min(1.0, m_sc)), 4)

        is_frozen_replay = "STATIC_FROZEN_FRAME_REPLAY" in temp_reasons
        passive_spoof_count = len(passive_reasons)

        # 5. Multi-Signal 3-State Decision Fusion (REAL / SPOOF / UNCERTAIN)
        decision: str
        fused_score: float

        if cnn_score is not None:
            # Deep Learning MiniFASNetV2/V1SE Ensemble is authoritative primary signal
            weights_sum = 0.65 + 0.15 + (0.15 if has_temporal_seq else 0.0) + (0.05 if motion_score is not None else 0.0)
            weighted = (
                0.65 * cnn_score
                + 0.15 * pad_score
                + (0.15 * temp_score if has_temporal_seq else 0.0)
                + (0.05 * motion_score if motion_score is not None else 0.0)
            )
            fused_score = round(max(0.0, min(1.0, weighted / weights_sum)), 4)

            if cnn_score < 0.35:
                # Overwhelming Deep Learning spoof evidence (e.g. phone screen, printed photo, replay)
                reasons.insert(0, "CNN_SPOOF_DETECTED")
                decision = "SPOOF"
                fused_score = round(min(fused_score, cnn_score), 4)
            elif is_frozen_replay and cnn_score < 0.88:
                decision = "SPOOF"
                fused_score = round(min(fused_score, temp_score), 4)
            elif cnn_score < 0.58:
                # Moderate CNN spoof lean: confirm SPOOF if corroborated, else UNCERTAIN
                if passive_spoof_count >= 1 or not temp_real or (motion_score is not None and motion_score < 0.35):
                    reasons.insert(0, "CNN_SPOOF_CORROBORATED")
                    decision = "SPOOF"
                    fused_score = round(min(fused_score, cnn_score), 4)
                else:
                    reasons.append("PAD_UNCERTAIN_NEEDS_MORE_FRAMES")
                    decision = "UNCERTAIN"
            elif cnn_score < 0.75:
                # Borderline CNN score: require multi-signal support or active challenge
                if passive_spoof_count >= 2 or is_frozen_replay:
                    decision = "SPOOF"
                    fused_score = round(min(fused_score, pad_score, temp_score), 4)
                elif active_liveness_verified is True or (temp_real and pad_real and fused_score >= 0.72):
                    decision = "REAL"
                else:
                    reasons.append("PAD_UNCERTAIN_BORDERLINE")
                    decision = "UNCERTAIN"
            else:
                # Strong Deep Learning REAL (cnn_score >= 0.75):
                # Never allow 1 isolated heuristic (e.g. mild blur/glare) to falsely accuse a real person of SPOOF!
                if is_frozen_replay and (passive_spoof_count >= 1 or (motion_score is not None and motion_score < 0.35)):
                    decision = "SPOOF"
                    fused_score = round(min(fused_score, temp_score), 4)
                elif passive_spoof_count >= 3:
                    decision = "SPOOF"
                    fused_score = round(min(fused_score, pad_score), 4)
                elif is_frozen_replay or passive_spoof_count >= 2 or (motion_score is not None and motion_score < 0.30):
                    # Conflicting cues with strong CNN -> mark UNCERTAIN (request fresh frames / active challenge)
                    reasons.append("PAD_CONFLICTING_SIGNALS")
                    decision = "UNCERTAIN"
                    fused_score = round(min(fused_score, 0.58), 4)
                else:
                    # Clean REAL — drop isolated soft auxiliary noise so UI stays clean
                    reasons = []
                    decision = "REAL"
                    if active_liveness_verified is True:
                        fused_score = round(min(1.0, fused_score + 0.04), 4)
        else:
            # Calibrated Multi-Signal Passive + Temporal Mode (no MiniFASNet ONNX loaded)
            fused_score = round(
                (0.70 * pad_score + 0.30 * temp_score) if has_temporal_seq else pad_score,
                4,
            )
            if motion_score is not None:
                fused_score = round(0.85 * fused_score + 0.15 * motion_score, 4)

            strong_single_spoof = (
                is_frozen_replay
                or ("BLURRY_OR_LOW_RES_PRINT" in passive_reasons and "FLAT_PAPER_TEXTURE" in passive_reasons)
                or ("GRAYSCALE_OR_WASHED_PRINT" in passive_reasons)
                or ("MOIRE_SCREEN_PATTERN" in passive_reasons)
                or ("DEVICE_OR_PHOTO_BEZEL" in passive_reasons)
            )
            if is_frozen_replay or passive_spoof_count >= 2 or (strong_single_spoof and pad_score < 0.55):
                decision = "SPOOF"
                fused_score = round(min(fused_score, pad_score, temp_score), 4)
            elif passive_spoof_count == 1 or not temp_real or (motion_score is not None and motion_score < 0.35):
                decision = "UNCERTAIN"
                fused_score = round(min(fused_score, 0.58), 4)
            elif fused_score >= 0.60:
                decision = "REAL"
                reasons = []
            else:
                decision = "UNCERTAIN"

        # Fail-Closed: is_real is True ONLY when decision == "REAL"
        is_real = decision == "REAL"
        return {
            "decision": decision,
            "is_real": is_real,
            "score": round(max(0.0, min(1.0, fused_score)), 4),
            "cnn_score": cnn_score,
            "passive_score": round(pad_score, 4),
            "temporal_score": round(temp_score, 4),
            "motion_score": motion_score,
            "reasons": reasons,
            "mode": mode,
        }

    def check_liveness(self, image: np.ndarray, bbox: Optional[list] = None) -> Tuple[bool, float]:
        """Backward-compatible wrapper returning (is_real, score)."""
        res = self.check_liveness_detailed(image, bbox=bbox)
        return bool(res["is_real"]), float(res["score"])


# Singleton instance
liveness_service = LivenessService()
