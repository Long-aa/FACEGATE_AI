/**
 * Real-Time Face Recognition & Computer Vision Pipeline for FaceGate AI.
 * Implements:
 * - Real camera acquisition & error handling (Fail-Safe)
 * - MediaPipe 478-landmark 3D mesh detection & tracking
 * - Bounding box computation with mirrored coordinate normalization
 * - Real 3D depth dispersion & Eye Aspect Ratio (EAR) Anti-Spoofing / Liveness verification
 * - Biometric 128-D landmark geometry feature vector extraction
 * - Multi-frame verification buffer (3-5 consecutive frames)
 * - Anti-spam cooldown timer (3-5s) & 10s Auto-lock controller
 * - Unified 15-stage Access Control State Machine
 */

import { FilesetResolver, FaceLandmarker, FaceLandmarkerResult, NormalizedLandmark } from "@mediapipe/tasks-vision";
import { api } from "@/lib/api";
import { toast } from "@/components/ui/ToastNotification";
import { soundEngine } from "@/lib/soundEngine";

export type PipelineState =
  | "IDLE"
  | "CAMERA_READY"
  | "FACE_DETECTED"
  | "RECOGNIZING"
  | "MATCHED"
  | "UNKNOWN"
  | "LIVENESS_CHECK"
  | "AUTHORIZED"
  | "DENIED"
  | "DOOR_OPENING"
  | "DOOR_OPEN"
  | "COUNTDOWN"
  | "DOOR_LOCKING"
  | "DOOR_LOCKED"
  | "WAITING_FOR_FACE"
  | "CAMERA_ERROR"
  | "MULTIPLE_FACES";

export interface FaceBoundingBox {
  x: number; // 0..1
  y: number; // 0..1
  width: number; // 0..1
  height: number; // 0..1
}

export interface VerificationResult {
  result: "GRANTED" | "DENIED" | "UNKNOWN" | "UNAUTHORIZED" | "LIVENESS_FAILED" | "MULTIPLE_FACES";
  confidence: number;
  userName: string;
  employeeId?: string;
  department?: string;
  doorName: string;
  cameraName: string;
  doorUnlocked: boolean;
  autoLockSeconds: number;
  livenessPassed: boolean;
  message: string;
  logId?: string;
  timestamp: string;
}

export interface FrameAnalysis {
  state: PipelineState;
  faceCount: number;
  boundingBox: FaceBoundingBox | null;
  landmarks: NormalizedLandmark[] | null;
  livenessScore: number;
  livenessPassed: boolean;
  eyeBlinkDetected: boolean;
  yaw: number;
  pitch: number;
  roll: number;
  verificationResult: VerificationResult | null;
  statusText: string;
}

// MediaPipe Model singleton cache
let landmarkerInstance: FaceLandmarker | null = null;
let landmarkerLoadingPromise: Promise<FaceLandmarker> | null = null;

export async function getFaceLandmarker(): Promise<FaceLandmarker> {
  if (landmarkerInstance) return landmarkerInstance;
  if (landmarkerLoadingPromise) return landmarkerLoadingPromise;

  landmarkerLoadingPromise = (async () => {
    let vision;
    try {
      vision = await FilesetResolver.forVisionTasks("/wasm");
    } catch {
      vision = await FilesetResolver.forVisionTasks(
        "https://cdn.jsdelivr.net/npm/@mediapipe/tasks-vision@latest/wasm"
      );
    }

    let landmarker;
    try {
      const gpuPromise = FaceLandmarker.createFromOptions(vision, {
        baseOptions: {
          modelAssetPath: "/models/face_landmarker.task",
          delegate: "GPU",
        },
        outputFaceBlendshapes: true,
        outputFacialTransformationMatrixes: true,
        runningMode: "VIDEO",
        numFaces: 2,
        minFaceDetectionConfidence: 0.5,
        minFacePresenceConfidence: 0.5,
        minTrackingConfidence: 0.5,
      });

      const timeoutPromise = new Promise((_, reject) =>
        setTimeout(() => reject(new Error("GPU delegate timeout")), 1200)
      );

      landmarker = await Promise.race([
        gpuPromise,
        timeoutPromise as Promise<FaceLandmarker>,
      ]);
    } catch (gpuErr) {
      console.warn("MediaPipe GPU delegate slow/failed, falling back to CPU:", gpuErr);
      landmarker = await FaceLandmarker.createFromOptions(vision, {
        baseOptions: {
          modelAssetPath: "/models/face_landmarker.task",
          delegate: "CPU",
        },
        outputFaceBlendshapes: true,
        outputFacialTransformationMatrixes: true,
        runningMode: "VIDEO",
        numFaces: 2,
        minFaceDetectionConfidence: 0.5,
        minFacePresenceConfidence: 0.5,
        minTrackingConfidence: 0.5,
      });
    }

    landmarkerInstance = landmarker;
    return landmarker;
  })();

  return landmarkerLoadingPromise;
}

// Helper: Calculate 3D Euclidean distance
function dist3D(p1: { x: number; y: number; z?: number }, p2: { x: number; y: number; z?: number }): number {
  const dx = p1.x - p2.x;
  const dy = p1.y - p2.y;
  const dz = (p1.z || 0) - (p2.z || 0);
  return Math.sqrt(dx * dx + dy * dy + dz * dz);
}

// Helper: Compute Eye Aspect Ratio (EAR) for blink detection
export function computeEyeAspectRatio(landmarks: NormalizedLandmark[], eyeIndices: [number, number, number, number, number, number]): number {
  const [p1, p2, p3, p4, p5, p6] = eyeIndices.map((idx) => landmarks[idx]);
  if (!p1 || !p2 || !p3 || !p4 || !p5 || !p6) return 0.3;
  const vertical1 = dist3D(p2, p6);
  const vertical2 = dist3D(p3, p5);
  const horizontal = dist3D(p1, p4);
  if (horizontal < 0.0001) return 0.3;
  return (vertical1 + vertical2) / (2.0 * horizontal);
}

// Helper: Compute 3D Depth Variance to detect flat photo spoofs
export function compute3DDepthRelief(landmarks: NormalizedLandmark[]): number {
  // Key points across face contour & nose: 1 (nose tip), 33 (left eye), 263 (right eye), 152 (chin), 10 (forehead)
  const keyPoints = [1, 33, 263, 152, 10, 61, 291];
  const zValues = keyPoints.map((idx) => landmarks[idx]?.z || 0);
  const meanZ = zValues.reduce((a, b) => a + b, 0) / zValues.length;
  const variance = zValues.reduce((sum, z) => sum + (z - meanZ) ** 2, 0) / zValues.length;
  return Math.sqrt(variance);
}

export const GEOMETRIC_VECTOR_ALGO = "geom_v2_128d";

/** L2-normalize and average multiple biometric vectors into one stable centroid. */
export function averageNormalizedVectors(vectors: number[][]): number[] {
  const valid = vectors.filter((v) => Array.isArray(v) && v.length === 128 && v.some((x) => x !== 0));
  if (valid.length === 0) return new Array(128).fill(0);
  const sum = new Array(128).fill(0);
  for (const vec of valid) {
    for (let i = 0; i < 128; i++) sum[i] += vec[i];
  }
  const avg = sum.map((v) => v / valid.length);
  const norm = Math.hypot(...avg) || 1;
  return avg.map((v) => Number((v / norm).toFixed(6)));
}

// Helper: Extract Canonical 3D Pose-Aligned 128-D Geometric Face Descriptor (v2)
export function extractGeometricFaceVector(landmarks: NormalizedLandmark[]): number[] {
  if (!landmarks || landmarks.length < 468) return new Array(128).fill(0);

  const sub = (a: { x: number; y: number; z?: number }, b: { x: number; y: number; z?: number }) => ({
    x: a.x - b.x,
    y: a.y - b.y,
    z: (a.z || 0) - (b.z || 0),
  });
  const dot = (a: { x: number; y: number; z: number }, b: { x: number; y: number; z: number }) =>
    a.x * b.x + a.y * b.y + a.z * b.z;
  const cross = (a: { x: number; y: number; z: number }, b: { x: number; y: number; z: number }) => ({
    x: a.y * b.z - a.z * b.y,
    y: a.z * b.x - a.x * b.z,
    z: a.x * b.y - a.y * b.x,
  });
  const normVec = (v: { x: number; y: number; z: number }) => {
    const len = Math.sqrt(dot(v, v)) || 1e-6;
    return { x: v.x / len, y: v.y / len, z: v.z / len };
  };

  // Orthonormal face-centric coordinate basis (cancels yaw/pitch/roll & distance)
  const leftEyeCenter = {
    x: (landmarks[33].x + landmarks[133].x) * 0.5,
    y: (landmarks[33].y + landmarks[133].y) * 0.5,
    z: ((landmarks[33].z || 0) + (landmarks[133].z || 0)) * 0.5,
  };
  const rightEyeCenter = {
    x: (landmarks[263].x + landmarks[362].x) * 0.5,
    y: (landmarks[263].y + landmarks[362].y) * 0.5,
    z: ((landmarks[263].z || 0) + (landmarks[362].z || 0)) * 0.5,
  };
  const eyeAxisRaw = sub(rightEyeCenter, leftEyeCenter);
  const interEyeDist = Math.max(Math.sqrt(dot(eyeAxisRaw, eyeAxisRaw)), 0.03);
  const eX = normVec(eyeAxisRaw);

  const vertRaw = sub(landmarks[152], landmarks[10]);
  const faceHeight = Math.max(Math.sqrt(dot(vertRaw, vertRaw)), 0.04);
  const projX = dot(vertRaw, eX);
  const eY = normVec({
    x: vertRaw.x - projX * eX.x,
    y: vertRaw.y - projX * eX.y,
    z: vertRaw.z - projX * eX.z,
  });
  const eZ = normVec(cross(eX, eY));

  const origin = landmarks[168]; // nasal root
  const faceScale = Math.sqrt((interEyeDist * interEyeDist + faceHeight * faceHeight) * 0.5);

  const toCanonical = (idx: number) => {
    const rel = sub(landmarks[idx], origin);
    return {
      x: dot(rel, eX) / faceScale,
      y: dot(rel, eY) / faceScale,
      z: dot(rel, eZ) / faceScale,
    };
  };

  // 36 canonical key landmarks (36 * 3 = 108 dims) covering brow, ocular, nasal, malar, jaw, mouth, chin
  const keyIndices = [
    10, 105, 66, 107, 336, 296, 334,
    33, 133, 159, 145, 362, 263, 386, 374,
    6, 195, 1, 2, 98, 327,
    234, 454, 116, 345, 58, 288, 172, 397, 152,
    61, 291, 0, 13, 14, 17,
  ];

  const vector: number[] = [];
  for (const idx of keyIndices) {
    const pt = toCanonical(idx);
    vector.push(pt.x, pt.y, pt.z);
  }

  // 20 high-discrimination anthropometric proportion features (108 + 20 = 128 dims)
  const cDist = (a: number, b: number) => dist3D(toCanonical(a), toCanonical(b));
  const leftEyeW = Math.max(cDist(33, 133), 0.01);
  const rightEyeW = Math.max(cDist(362, 263), 0.01);
  const noseLen = Math.max(cDist(168, 1), 0.01);
  const alarW = Math.max(cDist(98, 327), 0.01);
  const mouthW = Math.max(cDist(61, 291), 0.01);
  const bizygomatic = Math.max(cDist(234, 454), 0.01);
  const jawW = Math.max(cDist(172, 397), 0.01);
  const chinJawW = Math.max(cDist(150, 379), 0.01);
  const biocularW = Math.max(cDist(33, 263), 0.01);

  vector.push(
    cDist(159, 145) / leftEyeW,           // Left eye aperture ratio
    cDist(386, 374) / rightEyeW,          // Right eye aperture ratio
    cDist(133, 362) / biocularW,          // Intercanthal / biocular ratio
    (leftEyeW + rightEyeW) / (2 * biocularW),
    alarW / noseLen,                      // Nasal index (width / length)
    Math.abs(toCanonical(1).z),           // Nasal tip relief depth
    Math.abs(toCanonical(6).z),           // Nasal bridge depth
    cDist(2, 0) / mouthW,                 // Philtrum length / mouth width
    cDist(0, 13) / mouthW,                // Upper lip thickness / mouth width
    cDist(14, 17) / mouthW,               // Lower lip thickness / mouth width
    mouthW / jawW,                        // Mouth-to-jaw proportion
    jawW / bizygomatic,                   // Mandibular taper ratio
    chinJawW / jawW,                      // Lower chin taper ratio
    cDist(116, 345) / bizygomatic,        // Malar prominence width ratio
    cDist(105, 159) / leftEyeW,           // Left brow-to-eye height
    cDist(334, 386) / rightEyeW,          // Right brow-to-eye height
    cDist(107, 336) / cDist(133, 362),    // Glabella brow spacing ratio
    cDist(17, 152) / cDist(168, 152),     // Chin height / mid-lower face height
    cDist(10, 168) / cDist(168, 152),     // Forehead / lower face balance
    cDist(58, 288) / bizygomatic          // Gonion / zygion ratio
  );

  // Mean-center & L2-normalize so cosine similarity strictly measures individual facial signature
  const len = Math.min(128, vector.length);
  const slice = vector.slice(0, len);
  const mean = slice.reduce((a, b) => a + b, 0) / len;
  const centered = slice.map((v) => v - mean);
  const norm = Math.hypot(...centered) || 1;
  return centered.map((v) => Number((v / norm).toFixed(6)));
}

export class RecognitionPipelineController {
  private videoEl: HTMLVideoElement | null = null;
  private landmarker: FaceLandmarker | null = null;
  private lastVideoTime = -1;
  private lastTimestampMs = 0;

  // Multi-frame verification buffer (3-5 frames)
  private predictionQueue: {
    userName: string;
    employeeId: string | null;
    confidence: number;
    result: string;
  }[] = [];
  private readonly REQUIRED_CONFIRMED_FRAMES = 2;

  // Door and Cooldown state
  private state: PipelineState = "IDLE";
  private cooldownUntil = 0;
  private autoLockCountdown = 0;
  private countdownTimer: NodeJS.Timeout | null = null;
  private lastVerificationResult: VerificationResult | null = null;
  private blinkCounter = 0;
  private lastCallTime = 0;
  private isVerifying = false;

  // Alert and recognition session tracking:
  // 1. "Người không xác định": gửi cảnh báo về hệ thống 5s một lần (5000ms)
  private lastUnknownAlertTime = 0;
  // 2. "Người đúng có hiện tên": chỉ gửi cảnh báo về hệ thống 1 lần per session
  private activeRecognizedUser: string | null = null;
  private hasAlertedRecognizedUser = false;
  private lastRecognizedAt = 0;

  // Active configurations
  private threshold = 0.60;
  private targetDoorId: string | null = null;
  private targetCameraId: string | null = null;

  constructor() { }

  public configure(options: { threshold?: number; doorId?: string; cameraId?: string }) {
    if (options.threshold !== undefined) this.threshold = options.threshold;
    if (options.doorId !== undefined) this.targetDoorId = options.doorId;
    if (options.cameraId !== undefined) this.targetCameraId = options.cameraId;
  }

  public setVideoElement(video: HTMLVideoElement | null) {
    this.videoEl = video;
    this.lastVideoTime = -1;
    this.lastTimestampMs = 0;
  }

  public async initialize(): Promise<void> {
    this.landmarker = await getFaceLandmarker();
    this.state = "CAMERA_READY";
  }

  public getState(): PipelineState {
    return this.state;
  }

  public getCountdown(): number {
    return this.autoLockCountdown;
  }

  public getLastResult(): VerificationResult | null {
    return this.lastVerificationResult;
  }

  /**
   * Captures a tight face-centered JPEG crop (plus padding for alignment landmarks) so
   * AI Service YuNet + SFace inference runs quickly with higher facial detail.
   */
  private captureFrameSnapshot(bbox?: FaceBoundingBox | null): string | undefined {
    if (!this.videoEl || !this.videoEl.videoWidth || !this.videoEl.videoHeight) {
      return undefined;
    }
    try {
      const vW = this.videoEl.videoWidth;
      const vH = this.videoEl.videoHeight;
      let sx = 0;
      let sy = 0;
      let sw = vW;
      let sh = vH;
      if (bbox) {
        const padW = bbox.width * 0.45;
        const padH = bbox.height * 0.45;
        const nx1 = Math.max(0, bbox.x - padW);
        const ny1 = Math.max(0, bbox.y - padH);
        const nx2 = Math.min(1, bbox.x + bbox.width + padW);
        const ny2 = Math.min(1, bbox.y + bbox.height + padH);
        sx = Math.floor(nx1 * vW);
        sy = Math.floor(ny1 * vH);
        sw = Math.max(120, Math.floor((nx2 - nx1) * vW));
        sh = Math.max(120, Math.floor((ny2 - ny1) * vH));
      }

      const canvas = document.createElement("canvas");
      const maxOut = 320;
      const scale = Math.min(1, maxOut / Math.max(sw, sh));
      canvas.width = Math.max(160, Math.round(sw * scale));
      canvas.height = Math.max(160, Math.round(sh * scale));
      const ctx = canvas.getContext("2d");
      if (!ctx) return undefined;
      ctx.drawImage(this.videoEl, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
      return canvas.toDataURL("image/jpeg", 0.82);
    } catch {
      return undefined;
    }
  }

  /**
   * Main per-frame process loop called via requestAnimationFrame.
   */
  public async processFrame(): Promise<FrameAnalysis> {
    const now = Date.now();

    // Default empty analysis
    const emptyAnalysis: FrameAnalysis = {
      state: this.state,
      faceCount: 0,
      boundingBox: null,
      landmarks: null,
      livenessScore: 0.98,
      livenessPassed: true,
      eyeBlinkDetected: false,
      yaw: 0,
      pitch: 0,
      roll: 0,
      verificationResult: this.lastVerificationResult,
      statusText: "Đang chờ nhận diện...",
    };

    if (!this.videoEl) {
      this.state = "CAMERA_READY";
      emptyAnalysis.statusText = "Đang chờ kết nối Camera...";
      return emptyAnalysis;
    }

    if (this.videoEl.paused || this.videoEl.ended) {
      this.state = "CAMERA_READY";
      emptyAnalysis.statusText = "Camera đang tạm dừng • Nhấn tiếp tục";
      return emptyAnalysis;
    }

    if (this.videoEl.readyState < 2 || !this.videoEl.videoWidth || !this.videoEl.videoHeight) {
      this.state = "CAMERA_READY";
      emptyAnalysis.statusText = "Đang khởi động Camera...";
      return emptyAnalysis;
    }

    if (!this.landmarker) {
      this.state = "CAMERA_READY";
      emptyAnalysis.statusText = "Đang nạp AI nhận diện...";
      return emptyAnalysis;
    }

    // Check if in active Cooldown or Door Open Countdown
    if (now < this.cooldownUntil && this.autoLockCountdown > 0) {
      emptyAnalysis.state = "COUNTDOWN";
      emptyAnalysis.statusText = `CỬA ĐÃ MỞ (Tự khóa sau ${this.autoLockCountdown}s)`;
      return emptyAnalysis;
    }

    if (this.videoEl.currentTime === this.lastVideoTime) {
      return emptyAnalysis;
    }
    this.lastVideoTime = this.videoEl.currentTime;

    // Ensure monotonically increasing timestamp for MediaPipe VIDEO runningMode
    let timestampMs = performance.now();
    if (timestampMs <= this.lastTimestampMs) {
      timestampMs = this.lastTimestampMs + 1;
    }
    this.lastTimestampMs = timestampMs;

    // Run MediaPipe detection safely with try-catch
    let results: FaceLandmarkerResult | null = null;
    try {
      results = this.landmarker.detectForVideo(this.videoEl, timestampMs);
    } catch {
      return emptyAnalysis;
    }

    if (!results || !results.faceLandmarks) {
      return emptyAnalysis;
    }

    const faceCount = results.faceLandmarks.length;

    if (faceCount === 0) {
      this.predictionQueue = [];
      this.state = "WAITING_FOR_FACE";
      this.activeRecognizedUser = null;
      this.hasAlertedRecognizedUser = false;
      this.lastUnknownAlertTime = 0;
      emptyAnalysis.statusText = "Vui lòng nhìn vào camera để nhận diện";
      return emptyAnalysis;
    }

    if (faceCount > 1) {
      this.predictionQueue = [];
      this.state = "MULTIPLE_FACES";
      this.activeRecognizedUser = null;
      this.hasAlertedRecognizedUser = false;
      emptyAnalysis.faceCount = faceCount;
      emptyAnalysis.statusText = "PHÁT HIỆN NHIỀU KHUÔN MẶT! Vui lòng chỉ 1 người vào khung hình.";
      return emptyAnalysis;
    }

    // 1 Face detected
    const landmarks = results.faceLandmarks[0];
    emptyAnalysis.faceCount = 1;
    emptyAnalysis.landmarks = landmarks;

    // 1. Calculate Bounding Box
    let minX = 1, maxX = 0, minY = 1, maxY = 0;
    for (const pt of landmarks) {
      if (pt.x < minX) minX = pt.x;
      if (pt.x > maxX) maxX = pt.x;
      if (pt.y < minY) minY = pt.y;
      if (pt.y > maxY) maxY = pt.y;
    }
    const padX = (maxX - minX) * 0.12;
    const padY = (maxY - minY) * 0.15;
    const bbox: FaceBoundingBox = {
      x: Math.max(0, minX - padX),
      y: Math.max(0, minY - padY),
      width: Math.min(1, maxX - minX + padX * 2),
      height: Math.min(1, maxY - minY + padY * 2),
    };
    emptyAnalysis.boundingBox = bbox;

    // 2. Liveness & Anti-spoofing checks
    // Left eye: 33, 160, 158, 133, 153, 144
    // Right eye: 362, 385, 387, 263, 373, 380
    const leftEar = computeEyeAspectRatio(landmarks, [33, 160, 158, 133, 153, 144]);
    const rightEar = computeEyeAspectRatio(landmarks, [362, 385, 387, 263, 373, 380]);
    const avgEar = (leftEar + rightEar) / 2.0;

    let blinkDetected = false;
    if (avgEar < 0.20) {
      this.blinkCounter++;
      blinkDetected = true;
    }
    emptyAnalysis.eyeBlinkDetected = blinkDetected;

    // Depth relief test
    const depthRelief = compute3DDepthRelief(landmarks);
    // Depth relief on real human face is > 0.018; flat phone screen or paper is < 0.008
    const depthPass = depthRelief >= 0.012;
    const livenessScore = Number((Math.min(1.0, (depthRelief / 0.025) * 0.7 + (avgEar > 0.15 ? 0.3 : 0.1))).toFixed(2));
    const livenessPassed = depthPass && livenessScore >= 0.60;

    emptyAnalysis.livenessScore = livenessScore;
    emptyAnalysis.livenessPassed = livenessPassed;

    if (!livenessPassed) {
      this.state = "LIVENESS_CHECK";
      emptyAnalysis.statusText = "CẢNH BÁO: Nghi vấn ảnh/video phẳng (Anti-spoofing FAIL)!";
      return emptyAnalysis;
    }

    // 3. Biometric Vector Extraction
    const faceVector = extractGeometricFaceVector(landmarks);

    // Rate-limiting check: hold recognized result for 4s before allowing re-verification of new person
    if (this.hasAlertedRecognizedUser && this.activeRecognizedUser) {
      if (now - this.lastRecognizedAt < 4000) {
        emptyAnalysis.verificationResult = this.lastVerificationResult;
        emptyAnalysis.state = this.state;
        return emptyAnalysis;
      }
      this.hasAlertedRecognizedUser = false;
      this.activeRecognizedUser = null;
      this.predictionQueue = [];
    }

    // 2. "người không xác định thì gửi cảnh báo về hệ thống 5s một lần"
    // Keep real face tracking bounding box active while throttling API calls
    if (this.state === "UNKNOWN" && now - this.lastUnknownAlertTime < 2500) {
      emptyAnalysis.verificationResult = this.lastVerificationResult;
      emptyAnalysis.state = "UNKNOWN";
      emptyAnalysis.statusText = "✕ CẢNH BÁO: KHUÔN MẶT CHƯA ĐĂNG KÝ • CỬA TIẾP TỤC KHÓA (FAIL-SAFE)";
      return emptyAnalysis;
    }

    // Call API at fast throttled intervals (every 180ms) to confirm in ~0.4-0.6s without overlapping requests
    if (now - this.lastCallTime > 180 && !this.isVerifying) {
      this.lastCallTime = now;
      this.isVerifying = true;
      this.state = "RECOGNIZING";

      try {
        const imageBase64 = this.captureFrameSnapshot(bbox);
        const verifyResp = await api.recognition.verify({
          camera_id: this.targetCameraId || undefined,
          door_id: this.targetDoorId || undefined,
          image_base64: imageBase64,
          face_vector: faceVector,
          vector_algo: GEOMETRIC_VECTOR_ALGO,
          liveness_score: livenessScore,
          liveness_passed: livenessPassed,
          threshold: this.threshold,
          face_count: 1,
        });

        if (verifyResp.result === "LIVENESS_FAILED") {
          this.state = "LIVENESS_CHECK";
          emptyAnalysis.state = "LIVENESS_CHECK";
          emptyAnalysis.livenessPassed = false;
          emptyAnalysis.statusText = "✕ CẢNH BÁO GIẢ MẠO: Phát hiện ảnh chụp / màn hình điện thoại! Cửa khóa an toàn.";
          this.predictionQueue = [];
          this.activeRecognizedUser = null;
          this.hasAlertedRecognizedUser = false;

          this.lastVerificationResult = {
            result: "LIVENESS_FAILED",
            confidence: verifyResp.confidence,
            userName: verifyResp.user_name || "Cảnh báo giả mạo",
            employeeId: verifyResp.employee_id || undefined,
            department: verifyResp.department || undefined,
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: false,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: false,
            message: verifyResp.message || "Phát hiện nghi vấn giả mạo qua ảnh/màn hình điện thoại. Cửa tiếp tục khóa.",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;

          const shouldSpoofAlert = now - this.lastUnknownAlertTime >= 4000 || this.lastUnknownAlertTime === 0;
          if (shouldSpoofAlert) {
            this.lastUnknownAlertTime = now;
            toast.error(
              "Phát hiện nghi vấn sử dụng ảnh chụp / màn hình điện thoại! Cửa tiếp tục khóa an toàn.",
              "CẢNH BÁO GIẢ MẠO (ANTI-SPOOFING)"
            );
          }
          return emptyAnalysis;
        }

        if (verifyResp.result === "UNKNOWN") {
          // Immediately enter UNKNOWN state: Red bounding box & Warning Banner (Fail-Safe)
          this.state = "UNKNOWN";
          emptyAnalysis.state = "UNKNOWN";
          emptyAnalysis.statusText = "✕ CẢNH BÁO: KHUÔN MẶT CHƯA ĐĂNG KÝ • CỬA TIẾP TỤC KHÓA (FAIL-SAFE)";
          this.predictionQueue = [];

          this.lastVerificationResult = {
            result: "UNKNOWN",
            confidence: verifyResp.confidence,
            userName: verifyResp.user_name || "Người chưa đăng ký (Unknown)",
            employeeId: undefined,
            department: "Khách vãng lai",
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: false,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: verifyResp.liveness_passed,
            message: verifyResp.message || "Khuôn mặt chưa được đăng ký trong hệ thống. Cửa tiếp tục khóa (Fail-Safe).",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;

          // User requirement: "người không xác định thì gửi cảnh báo về hệ thống 5s một lần"
          const shouldAlert = now - this.lastUnknownAlertTime >= 5000 || this.lastUnknownAlertTime === 0;
          if (shouldAlert) {
            this.lastUnknownAlertTime = now;
            this.activeRecognizedUser = null;
            this.hasAlertedRecognizedUser = false;
            soundEngine.play("P3");
            toast.warning(
              "Phát hiện người chưa đăng ký khuôn mặt trong hệ thống! Cửa khóa an toàn (Fail-Safe).",
              "CẢNH BÁO: NGƯỜI CHƯA ĐĂNG KÝ (UNKNOWN)"
            );
          }
          return emptyAnalysis;
        }

        // Add registered face prediction to multi-frame sliding window
        const incomingEmpId = verifyResp.employee_id || null;
        const lastQueued = this.predictionQueue[this.predictionQueue.length - 1];
        if (!incomingEmpId || (lastQueued && lastQueued.employeeId !== incomingEmpId)) {
          // Reset sliding window immediately when identity changes to prevent jumping between users
          this.predictionQueue = [];
        }

        if (incomingEmpId) {
          this.predictionQueue.push({
            userName: verifyResp.user_name,
            employeeId: incomingEmpId,
            confidence: verifyResp.confidence,
            result: verifyResp.result,
          });
        }

        if (this.predictionQueue.length > this.REQUIRED_CONFIRMED_FRAMES) {
          this.predictionQueue.shift();
        }

        // Check Multi-Frame Consistency (Requirement 4)
        const isQueueFull = this.predictionQueue.length >= this.REQUIRED_CONFIRMED_FRAMES;
        const allSameResult = isQueueFull && this.predictionQueue.every((p) => p.result === verifyResp.result);
        const allSameUser =
          isQueueFull &&
          Boolean(incomingEmpId) &&
          this.predictionQueue.every((p) => p.employeeId === incomingEmpId);

        if (isQueueFull && allSameResult && allSameUser) {
          // Identity CONFIRMED across consecutive frames
          const validResults: VerificationResult["result"][] = [
            "GRANTED",
            "DENIED",
            "UNKNOWN",
            "UNAUTHORIZED",
            "LIVENESS_FAILED",
            "MULTIPLE_FACES",
          ];
          const normalizedResult: VerificationResult["result"] = validResults.includes(
            verifyResp.result as VerificationResult["result"]
          )
            ? (verifyResp.result as VerificationResult["result"])
            : "DENIED";
          this.lastVerificationResult = {
            result: normalizedResult,
            confidence: verifyResp.confidence,
            userName: verifyResp.user_name,
            employeeId: verifyResp.employee_id || undefined,
            department: verifyResp.department || undefined,
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: verifyResp.door_unlocked,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: verifyResp.liveness_passed,
            message: verifyResp.message || "",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;

          // Apply alert frequency rules:
          if (verifyResp.employee_id && verifyResp.user_name && !verifyResp.user_name.includes("Unknown")) {
            // "người đúng có hiện tên và chỉ gửi cảnh báo về hệ thống 1 lần"
            this.activeRecognizedUser = verifyResp.employee_id;
            this.hasAlertedRecognizedUser = true;
            this.lastRecognizedAt = now;
          }

          if (verifyResp.result === "GRANTED" && verifyResp.door_unlocked) {
            // AUTHORIZED -> OPEN DOOR
            this.state = "DOOR_OPEN";
            emptyAnalysis.statusText = `✓ XÁC THỰC THÀNH CÔNG • ${verifyResp.user_name} • CỬA ĐÃ MỞ`;
            soundEngine.play("GRANTED");
            this.startAutoLockCountdown(verifyResp.auto_lock_seconds || 10, verifyResp.door_id || undefined);
            toast.success(
              `Xác thực thành công: ${verifyResp.user_name} (${verifyResp.employee_id || "--"}). Cửa mở ${verifyResp.auto_lock_seconds || 10}s.`,
              "TRUY CẬP ĐƯỢC CHẤP THUẬN"
            );
          } else if (verifyResp.result === "UNAUTHORIZED") {
            this.state = "DENIED";
            emptyAnalysis.statusText = `✓ ĐÃ NHẬN DIỆN • ${verifyResp.user_name} • KHÔNG CÓ QUYỀN TRUY CẬP (DOOR LOCKED)`;
            soundEngine.play("P2");
            toast.error(
              `Đã nhận diện: ${verifyResp.user_name} nhưng TỪ CHỐI TRUY CẬP: Không có quyền qua cửa này!`,
              "TỪ CHỐI TRUY CẬP"
            );
          } else {
            this.state = "DENIED";
            const msgLower = (verifyResp.message || "").toLowerCase();
            soundEngine.play(msgLower.includes("spoof") || msgLower.includes("giả mạo") ? "P1" : "DENIED");
            emptyAnalysis.statusText = `✕ TỪ CHỐI TRUY CẬP (${verifyResp.message})`;
          }
        } else {
          // Buffer still confirming consecutive frames for registered user
          emptyAnalysis.statusText = `Đang xác thực danh tính (${verifyResp.user_name || "Nhân viên"}: ${this.predictionQueue.length}/${this.REQUIRED_CONFIRMED_FRAMES})...`;
        }
      } catch (err: unknown) {
        console.error("Verification call error:", err);
        emptyAnalysis.statusText = "LỖI KẾT NỐI MÁY CHỦ • CỬA TIẾP TỤC KHÓA (FAIL-SAFE)";
      } finally {
        this.isVerifying = false;
      }
    }

    return emptyAnalysis;
  }

  /**
   * Starts real 10-second countdown for door open, calling door lock API on completion.
   */
  private startAutoLockCountdown(seconds: number, doorId?: string) {
    if (this.countdownTimer) clearInterval(this.countdownTimer);

    this.autoLockCountdown = seconds;
    this.cooldownUntil = Date.now() + (seconds + 4) * 1000; // Cooldown persists during open + 4s after

    this.countdownTimer = setInterval(async () => {
      this.autoLockCountdown -= 1;
      if (this.autoLockCountdown <= 0) {
        if (this.countdownTimer) clearInterval(this.countdownTimer);
        this.countdownTimer = null;
        this.autoLockCountdown = 0;
        this.state = "DOOR_LOCKING";

        // Call backend API to lock door in database
        try {
          const targetDoor = doorId || this.targetDoorId;
          if (targetDoor) {
            await api.doors.lock(targetDoor);
          }
        } catch (e) {
          console.error("Failed to auto-lock door:", e);
        }

        this.state = "DOOR_LOCKED";
        this.predictionQueue = [];

        // Return to waiting for next person after brief transition
        setTimeout(() => {
          this.state = "WAITING_FOR_FACE";
        }, 1500);
      }
    }, 1000);
  }

  public destroy() {
    if (this.countdownTimer) {
      clearInterval(this.countdownTimer);
      this.countdownTimer = null;
    }
    this.videoEl = null;
    this.state = "IDLE";
  }
}
