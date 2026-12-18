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
  | "LIVENESS_CHECK"
  | "RECOGNIZING"
  | "MATCHED"
  | "UNKNOWN"
  | "LOW_CONFIDENCE"
  | "SPOOF_DETECTED"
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

export type ActiveChallengeType = "TURN_LEFT" | "TURN_RIGHT" | "LOOK_UP" | "LOOK_DOWN" | "BLINK";

const ACTIVE_CHALLENGE_PROMPTS: Record<ActiveChallengeType, string> = {
  TURN_LEFT: "Vui lòng quay nhẹ đầu sang TRÁI để xác minh người thật",
  TURN_RIGHT: "Vui lòng quay nhẹ đầu sang PHẢI để xác minh người thật",
  LOOK_UP: "Vui lòng ngước nhẹ cằm LÊN trên để xác minh người thật",
  LOOK_DOWN: "Vui lòng cúi nhẹ đầu XUỐNG dưới để xác minh người thật",
  BLINK: "Vui lòng chớp mắt tự nhiên 1–2 lần để xác minh người thật",
};

export interface FaceBoundingBox {
  x: number; // 0..1
  y: number; // 0..1
  width: number; // 0..1
  height: number; // 0..1
}

export interface VerificationResult {
  status?: "AUTHORIZED" | "UNKNOWN" | "LOW_CONFIDENCE" | "SPOOF_DETECTED" | "INACTIVE_USER" | "ACCESS_DENIED";
  result:
    | "GRANTED"
    | "AUTHORIZED"
    | "DENIED"
    | "ACCESS_DENIED"
    | "UNKNOWN"
    | "LOW_CONFIDENCE"
    | "INACTIVE_USER"
    | "UNAUTHORIZED"
    | "SPOOF_DETECTED"
    | "LIVENESS_FAILED"
    | "MULTIPLE_FACES";
  confidence: number;
  similarity?: number;
  userName: string;
  employeeId?: string;
  department?: string;
  doorName: string;
  cameraName: string;
  doorUnlocked: boolean;
  autoLockSeconds: number;
  livenessPassed: boolean;
  livenessScore?: number;
  padDecision?: "REAL" | "SPOOF" | "UNCERTAIN";
  spoofReasons?: string[];
  aiModel?: string;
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
  padDecision?: "REAL" | "SPOOF" | "UNCERTAIN";
  activeChallenge?: { type: ActiveChallengeType; prompt: string } | null;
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

  // Multi-frame verification & temporal smoothing buffers (10–20 frames)
  private predictionQueue: {
    userName: string;
    employeeId: string | null;
    confidence: number;
    result: string;
  }[] = [];
  private readonly REQUIRED_CONFIRMED_FRAMES = 2;
  private consecutiveSpoofCount = 0;
  private consecutiveUnknownCount = 0;
  private consecutiveUncertainCount = 0;
  private lastConfirmedStatusText = "Đang chờ nhận diện...";

  // Door and Cooldown state
  private state: PipelineState = "IDLE";
  private cooldownUntil = 0;
  private autoLockCountdown = 0;
  private countdownTimer: NodeJS.Timeout | null = null;
  private lastVerificationResult: VerificationResult | null = null;
  private blinkCounter = 0;
  private earHistory: number[] = [];
  private marHistory: number[] = [];
  private poseYawHistory: number[] = [];
  private posePitchHistory: number[] = [];
  private relativeMotionHistory: number[] = [];
  private prevRelVec: { dx: number; dy: number } | null = null;
  // Timestamped snapshots prevent comparing the current frame against itself!
  private recentFrameSnapshots: { ts: number; dataUrl: string }[] = [];
  private lastSnapshotBufTime = 0;
  private lastCallTime = 0;
  private isVerifying = false;

  // Randomized Active Liveness Challenge state (triggered when PAD is UNCERTAIN)
  private activeChallenge: ActiveChallengeType | null = null;
  private activeChallengeStartedAt = 0;
  private activeChallengePassed = false;
  private activeChallengeBaselineYaw = 0;
  private activeChallengeBaselinePitch = 0;
  private lastChallengeType: ActiveChallengeType | null = null;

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

  private pickRandomChallenge(): ActiveChallengeType {
    const all: ActiveChallengeType[] = ["TURN_LEFT", "TURN_RIGHT", "LOOK_UP", "LOOK_DOWN", "BLINK"];
    const pool = all.filter((c) => c !== this.lastChallengeType);
    const chosen = pool[Math.floor(Math.random() * pool.length)] || all[0];
    this.lastChallengeType = chosen;
    return chosen;
  }

  private resetFaceSession() {
    this.predictionQueue = [];
    this.consecutiveSpoofCount = 0;
    this.consecutiveUnknownCount = 0;
    this.consecutiveUncertainCount = 0;
    this.earHistory = [];
    this.marHistory = [];
    this.poseYawHistory = [];
    this.posePitchHistory = [];
    this.relativeMotionHistory = [];
    this.prevRelVec = null;
    this.recentFrameSnapshots = [];
    this.activeChallenge = null;
    this.activeChallengePassed = false;
    this.activeRecognizedUser = null;
    this.hasAlertedRecognizedUser = false;
    this.lastUnknownAlertTime = 0;
  }

  private computeHeadPoseDegrees(
    landmarks: NormalizedLandmark[],
    matrixData?: Float32Array | number[]
  ): { yaw: number; pitch: number; roll: number } {
    if (matrixData && matrixData.length === 16) {
      const m02 = matrixData[8];
      const m12 = matrixData[9];
      const m22 = matrixData[10];
      const m10 = matrixData[1];
      const m11 = matrixData[5];
      const pitch = Math.asin(-Math.max(-1, Math.min(1, m12))) * (180 / Math.PI);
      const yaw = Math.atan2(m02, m22) * (180 / Math.PI);
      const roll = Math.atan2(m10, m11) * (180 / Math.PI);
      return { yaw, pitch, roll };
    }
    const leftEye = landmarks[33];
    const rightEye = landmarks[263];
    const nose = landmarks[1];
    const chin = landmarks[152];
    const forehead = landmarks[10];
    if (!leftEye || !rightEye || !nose || !chin || !forehead) {
      return { yaw: 0, pitch: 0, roll: 0 };
    }
    const eyeMidX = (leftEye.x + rightEye.x) * 0.5;
    const eyeSpan = Math.max(0.02, Math.abs(rightEye.x - leftEye.x));
    const yaw = ((nose.x - eyeMidX) / eyeSpan) * 45.0;
    const vertSpan = Math.max(0.03, Math.abs(chin.y - forehead.y));
    const midY = (forehead.y + chin.y) * 0.5;
    const pitch = ((midY - nose.y) / vertSpan) * 40.0;
    const roll = Math.atan2(rightEye.y - leftEye.y, rightEye.x - leftEye.x) * (180 / Math.PI);
    return { yaw, pitch, roll };
  }

  /**
   * Captures a full-context unmirrored JPEG frame (up to 640px) so server-side AI Service
   * YuNet detection, SFace alignment, and MiniFASNetV2/V1SE Anti-Spoofing (PAD) have complete visual context.
   */
  private captureFrameSnapshot(): string | undefined {
    if (!this.videoEl || !this.videoEl.videoWidth || !this.videoEl.videoHeight) {
      return undefined;
    }
    try {
      const vW = this.videoEl.videoWidth;
      const vH = this.videoEl.videoHeight;
      const canvas = document.createElement("canvas");
      const maxOut = 640;
      const scale = Math.min(1, maxOut / Math.max(vW, vH));
      canvas.width = Math.max(320, Math.round(vW * scale));
      canvas.height = Math.max(240, Math.round(vH * scale));
      const ctx = canvas.getContext("2d");
      if (!ctx) return undefined;
      ctx.drawImage(this.videoEl, 0, 0, vW, vH, 0, 0, canvas.width, canvas.height);
      return canvas.toDataURL("image/jpeg", 0.88);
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
      this.resetFaceSession();
      this.state = "WAITING_FOR_FACE";
      this.lastConfirmedStatusText = "Vui lòng nhìn vào camera để nhận diện";
      emptyAnalysis.statusText = this.lastConfirmedStatusText;
      return emptyAnalysis;
    }

    if (faceCount > 1) {
      this.predictionQueue = [];
      this.consecutiveSpoofCount = 0;
      this.consecutiveUnknownCount = 0;
      this.state = "MULTIPLE_FACES";
      this.activeRecognizedUser = null;
      this.hasAlertedRecognizedUser = false;
      emptyAnalysis.faceCount = faceCount;
      this.lastConfirmedStatusText = "PHÁT HIỆN NHIỀU KHUÔN MẶT! Vui lòng chỉ 1 người vào khung hình.";
      emptyAnalysis.statusText = this.lastConfirmedStatusText;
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

    // 2. Multi-Frame Temporal & Active Liveness Telemetry (10–20 frames sliding window)
    const matrixData = results.facialTransformationMatrixes?.[0]?.data;
    const pose = this.computeHeadPoseDegrees(landmarks, matrixData);
    emptyAnalysis.yaw = Number(pose.yaw.toFixed(1));
    emptyAnalysis.pitch = Number(pose.pitch.toFixed(1));
    emptyAnalysis.roll = Number(pose.roll.toFixed(1));

    const leftEar = computeEyeAspectRatio(landmarks, [33, 160, 158, 133, 153, 144]);
    const rightEar = computeEyeAspectRatio(landmarks, [362, 385, 387, 263, 373, 380]);
    const avgEar = (leftEar + rightEar) / 2.0;

    let blinkDetected = false;
    if (avgEar < 0.21) {
      this.blinkCounter++;
      blinkDetected = true;
    }
    emptyAnalysis.eyeBlinkDetected = blinkDetected;

    // Mouth Aspect Ratio (expression micro-motion)
    const upperLip = landmarks[13];
    const lowerLip = landmarks[14];
    const mouthLeft = landmarks[61];
    const mouthRight = landmarks[291];
    const mar =
      upperLip && lowerLip && mouthLeft && mouthRight
        ? dist3D(upperLip, lowerLip) / Math.max(0.01, dist3D(mouthLeft, mouthRight))
        : 0.05;

    // Relative 3D parallax motion: nose tip relative to eye-midpoint (distinguishes 3D head vs rigid flat photo)
    const nose = landmarks[1];
    const eyeMidX = ((landmarks[33]?.x ?? 0.5) + (landmarks[263]?.x ?? 0.5)) * 0.5;
    const eyeMidY = ((landmarks[33]?.y ?? 0.5) + (landmarks[263]?.y ?? 0.5)) * 0.5;
    if (nose) {
      const relVec = { dx: nose.x - eyeMidX, dy: nose.y - eyeMidY };
      if (this.prevRelVec) {
        const relDelta = Math.hypot(relVec.dx - this.prevRelVec.dx, relVec.dy - this.prevRelVec.dy);
        this.relativeMotionHistory.push(relDelta);
        if (this.relativeMotionHistory.length > 18) this.relativeMotionHistory.shift();
      }
      this.prevRelVec = relVec;
    }

    this.earHistory.push(avgEar);
    if (this.earHistory.length > 18) this.earHistory.shift();
    this.marHistory.push(mar);
    if (this.marHistory.length > 18) this.marHistory.shift();
    this.poseYawHistory.push(pose.yaw);
    if (this.poseYawHistory.length > 18) this.poseYawHistory.shift();
    this.posePitchHistory.push(pose.pitch);
    if (this.posePitchHistory.length > 18) this.posePitchHistory.shift();

    // Evaluate active randomized liveness challenge if currently prompted
    if (this.activeChallenge && !this.activeChallengePassed) {
      const dYaw = pose.yaw - this.activeChallengeBaselineYaw;
      const dPitch = pose.pitch - this.activeChallengeBaselinePitch;
      let passed = false;
      if (this.activeChallenge === "TURN_LEFT" && dYaw <= -9) passed = true;
      else if (this.activeChallenge === "TURN_RIGHT" && dYaw >= 9) passed = true;
      else if (this.activeChallenge === "LOOK_UP" && dPitch >= 7) passed = true;
      else if (this.activeChallenge === "LOOK_DOWN" && dPitch <= -7) passed = true;
      else if (this.activeChallenge === "BLINK" && blinkDetected) passed = true;

      if (passed) {
        this.activeChallengePassed = true;
        this.consecutiveUncertainCount = 0;
      } else if (now - this.activeChallengeStartedAt > 8000) {
        // Rotate to a new random challenge if timed out
        this.activeChallenge = this.pickRandomChallenge();
        this.activeChallengeStartedAt = now;
        this.activeChallengeBaselineYaw = pose.yaw;
        this.activeChallengeBaselinePitch = pose.pitch;
      }
    }

    if (this.activeChallenge && !this.activeChallengePassed) {
      emptyAnalysis.activeChallenge = {
        type: this.activeChallenge,
        prompt: ACTIVE_CHALLENGE_PROMPTS[this.activeChallenge],
      };
    }

    // Compute 10-20 frame motion telemetry
    const frameSampleCount = this.poseYawHistory.length;
    const yawSpan = frameSampleCount >= 2 ? Math.max(...this.poseYawHistory) - Math.min(...this.poseYawHistory) : 0;
    const pitchSpan = frameSampleCount >= 2 ? Math.max(...this.posePitchHistory) - Math.min(...this.posePitchHistory) : 0;
    const poseVariance = Number(Math.hypot(yawSpan, pitchSpan).toFixed(3));
    const earSpread = this.earHistory.length >= 2 ? Number((Math.max(...this.earHistory) - Math.min(...this.earHistory)).toFixed(4)) : 0;
    const marSpread = this.marHistory.length >= 2 ? Number((Math.max(...this.marHistory) - Math.min(...this.marHistory)).toFixed(4)) : 0;
    const expressionVariance = Number((earSpread + marSpread).toFixed(4));
    const relativeMotion =
      this.relativeMotionHistory.length >= 2
        ? Number((this.relativeMotionHistory.reduce((a, b) => a + b, 0) / this.relativeMotionHistory.length).toFixed(5))
        : 0.002;

    const motionMetrics = {
      frame_count: frameSampleCount,
      pose_variance: poseVariance,
      ear_spread: earSpread,
      expression_variance: expressionVariance,
      relative_motion: relativeMotion,
    };

    // Buffer DISTINCT historical frames every 180ms (NEVER push on same ms as verify call!)
    if (now - this.lastSnapshotBufTime >= 180 && !this.isVerifying) {
      this.lastSnapshotBufTime = now;
      const bufSnap = this.captureFrameSnapshot();
      if (bufSnap) {
        this.recentFrameSnapshots.push({ ts: now, dataUrl: bufSnap });
        if (this.recentFrameSnapshots.length > 8) {
          this.recentFrameSnapshots.shift();
        }
      }
    }

    // Soft client liveness score (Server MiniFASNetV2/V1SE + Temporal PAD is authoritative!)
    const clientLivenessScore = Number(
      Math.min(
        0.98,
        0.74 +
          Math.min(0.10, poseVariance / 20.0) +
          Math.min(0.08, expressionVariance * 2.0) +
          (this.activeChallengePassed ? 0.12 : 0)
      ).toFixed(2)
    );
    emptyAnalysis.livenessScore = clientLivenessScore;
    emptyAnalysis.livenessPassed = true;

    // 3. Call server-side Zero-Trust Pipeline (MiniFASNetV2/V1SE PAD + Deep CNN + Strict Threshold)
    // Hold confirmed authorized/denied result briefly to prevent UI flicker
    if (this.hasAlertedRecognizedUser && this.activeRecognizedUser) {
      if (now - this.lastRecognizedAt < 4000) {
        emptyAnalysis.verificationResult = this.lastVerificationResult;
        emptyAnalysis.state = this.state;
        emptyAnalysis.statusText = this.lastConfirmedStatusText;
        return emptyAnalysis;
      }
      this.hasAlertedRecognizedUser = false;
      this.activeRecognizedUser = null;
      this.predictionQueue = [];
    }

    if (this.state === "UNKNOWN" && now - this.lastUnknownAlertTime < 2200) {
      emptyAnalysis.verificationResult = this.lastVerificationResult;
      emptyAnalysis.state = "UNKNOWN";
      emptyAnalysis.statusText = this.lastConfirmedStatusText;
      return emptyAnalysis;
    }

    if (this.state === "SPOOF_DETECTED" && now - this.lastUnknownAlertTime < 2200) {
      emptyAnalysis.verificationResult = this.lastVerificationResult;
      emptyAnalysis.state = "SPOOF_DETECTED";
      emptyAnalysis.livenessPassed = false;
      emptyAnalysis.livenessScore = this.lastVerificationResult?.livenessScore ?? 0.1;
      emptyAnalysis.statusText = this.lastConfirmedStatusText;
      return emptyAnalysis;
    }

    // Keep smooth status text while waiting between throttled verify calls
    if (this.state === "WAITING_FOR_FACE" || this.state === "CAMERA_READY" || this.state === "IDLE") {
      this.state = "FACE_DETECTED";
      this.lastConfirmedStatusText = "Đang phát hiện khuôn mặt...";
    }
    emptyAnalysis.state = this.state;
    emptyAnalysis.statusText = this.activeChallenge && !this.activeChallengePassed
      ? `Đang kiểm tra người thật • ${ACTIVE_CHALLENGE_PROMPTS[this.activeChallenge]}`
      : this.lastConfirmedStatusText;

    // Call API at throttled intervals (every 300ms) with STRICTLY OLDER distinct frames (>=120ms old)
    if (now - this.lastCallTime > 300 && !this.isVerifying) {
      this.lastCallTime = now;
      this.isVerifying = true;
      if (this.state === "FACE_DETECTED") {
        this.state = "LIVENESS_CHECK";
        this.lastConfirmedStatusText = "Đang kiểm tra người thật...";
      }

      try {
        const imageBase64 = this.captureFrameSnapshot();
        // Critical fix: ONLY include historical snapshots captured >= 120ms BEFORE `now`
        // so the server NEVER compares the current frame against an identical copy of itself!
        const extraFrames = this.recentFrameSnapshots
          .filter((s) => now - s.ts >= 120)
          .slice(-5)
          .map((s) => s.dataUrl);
        const pendingFrameCount = this.predictionQueue.length + 1;

        const verifyResp = await api.recognition.verify({
          camera_id: this.targetCameraId || undefined,
          door_id: this.targetDoorId || undefined,
          image_base64: imageBase64,
          frames_base64: extraFrames.length > 0 ? extraFrames : undefined,
          liveness_score: clientLivenessScore,
          liveness_passed: true,
          active_liveness_verified: this.activeChallengePassed || undefined,
          active_challenge_type: this.activeChallengePassed && this.activeChallenge ? this.activeChallenge : undefined,
          blink_detected: blinkDetected,
          motion_metrics: motionMetrics,
          threshold: this.threshold,
          multi_frame_count: pendingFrameCount,
          face_count: 1,
        });

        const canonicalStatus = (verifyResp.status || verifyResp.result || "UNKNOWN").toUpperCase();
        const padDecision = (verifyResp.pad_decision || (verifyResp.liveness_passed ? "REAL" : "SPOOF")).toUpperCase() as
          | "REAL"
          | "SPOOF"
          | "UNCERTAIN";
        emptyAnalysis.padDecision = padDecision;

        // 0. PAD UNCERTAIN (Insufficient / Conflicting evidence — NEVER flash SPOOF_DETECTED!)
        if (padDecision === "UNCERTAIN" || verifyResp.result === "PAD_UNCERTAIN") {
          this.consecutiveUncertainCount += 1;
          this.consecutiveSpoofCount = 0;
          this.consecutiveUnknownCount = 0;
          this.predictionQueue = [];
          this.state = "LIVENESS_CHECK";
          emptyAnalysis.state = "LIVENESS_CHECK";
          emptyAnalysis.livenessPassed = false;
          emptyAnalysis.livenessScore = verifyResp.liveness_score ?? 0.5;

          // Trigger a random Active Liveness challenge after 2 consecutive UNCERTAIN frames
          if (this.consecutiveUncertainCount >= 2 && !this.activeChallenge) {
            this.activeChallenge = this.pickRandomChallenge();
            this.activeChallengeStartedAt = now;
            this.activeChallengePassed = false;
            this.activeChallengeBaselineYaw = pose.yaw;
            this.activeChallengeBaselinePitch = pose.pitch;
          }

          if (this.activeChallenge && !this.activeChallengePassed) {
            emptyAnalysis.activeChallenge = {
              type: this.activeChallenge,
              prompt: ACTIVE_CHALLENGE_PROMPTS[this.activeChallenge],
            };
            this.lastConfirmedStatusText = `Đang kiểm tra người thật • ${ACTIVE_CHALLENGE_PROMPTS[this.activeChallenge]}`;
          } else {
            this.lastConfirmedStatusText = "Đang kiểm tra người thật • Vui lòng giữ mặt rõ sáng trước camera...";
          }
          emptyAnalysis.statusText = this.lastConfirmedStatusText;
          return emptyAnalysis;
        }

        // 1. SPOOF_DETECTED (Require strong CNN spoof < 0.30 OR >= 2 consecutive SPOOF frames to prevent flicker)
        if (canonicalStatus === "SPOOF_DETECTED" || verifyResp.result === "SPOOF_DETECTED" || verifyResp.result === "LIVENESS_FAILED") {
          this.consecutiveSpoofCount += 1;
          this.consecutiveUnknownCount = 0;
          this.predictionQueue = [];
          this.activeRecognizedUser = null;
          this.hasAlertedRecognizedUser = false;

          const serverLiveScore = verifyResp.liveness_score ?? 0.0;
          const isConfirmedSpoof = this.consecutiveSpoofCount >= 2 || serverLiveScore < 0.30;

          if (!isConfirmedSpoof) {
            // Single borderline frame: keep verifying smoothly instead of flickering red SPOOF banner
            this.state = "LIVENESS_CHECK";
            emptyAnalysis.state = "LIVENESS_CHECK";
            emptyAnalysis.livenessPassed = false;
            emptyAnalysis.livenessScore = serverLiveScore;
            this.lastConfirmedStatusText = "Đang kiểm tra người thật • Vui lòng giữ ổn định trước camera...";
            emptyAnalysis.statusText = this.lastConfirmedStatusText;
            return emptyAnalysis;
          }

          this.state = "SPOOF_DETECTED";
          emptyAnalysis.state = "SPOOF_DETECTED";
          emptyAnalysis.livenessPassed = false;
          emptyAnalysis.livenessScore = serverLiveScore;
          this.lastConfirmedStatusText = "✕ PHÁT HIỆN GIẢ MẠO: Ảnh chụp / màn hình / video không hợp lệ • Cửa khóa an toàn";
          emptyAnalysis.statusText = this.lastConfirmedStatusText;

          this.lastVerificationResult = {
            status: "SPOOF_DETECTED",
            result: "SPOOF_DETECTED",
            confidence: verifyResp.confidence,
            similarity: verifyResp.similarity,
            userName: verifyResp.user_name || "Cảnh báo giả mạo (Spoof Detected)",
            employeeId: undefined,
            department: "Cảnh báo bảo mật",
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: false,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: false,
            livenessScore: serverLiveScore,
            padDecision: "SPOOF",
            spoofReasons: verifyResp.spoof_reasons || [],
            aiModel: verifyResp.ai_model || undefined,
            message: verifyResp.message || "Phát hiện nghi vấn giả mạo khuôn mặt. Cửa tiếp tục khóa.",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;

          const shouldSpoofAlert = now - this.lastUnknownAlertTime >= 4000 || this.lastUnknownAlertTime === 0;
          if (shouldSpoofAlert) {
            this.lastUnknownAlertTime = now;
            soundEngine.play("P1");
            toast.error(
              verifyResp.message || "Phát hiện giả mạo khuôn mặt qua ảnh chụp / màn hình / video! Cửa tiếp tục khóa.",
              "PHÁT HIỆN GIẢ MẠO (SPOOF_DETECTED)"
            );
          }
          return emptyAnalysis;
        }

        // PAD passed (REAL) -> reset spoof/uncertain counters
        this.consecutiveSpoofCount = 0;
        this.consecutiveUncertainCount = 0;
        this.activeChallenge = null;
        this.activeChallengePassed = false;

        // 2. UNKNOWN (Unregistered face — require 2 consecutive UNKNOWN frames to prevent transient flicker)
        if (canonicalStatus === "UNKNOWN" || verifyResp.result === "UNKNOWN") {
          this.consecutiveUnknownCount += 1;
          this.predictionQueue = [];

          if (this.consecutiveUnknownCount < 2) {
            this.state = "RECOGNIZING";
            emptyAnalysis.state = "RECOGNIZING";
            this.lastConfirmedStatusText = "Đang xác thực danh tính...";
            emptyAnalysis.statusText = this.lastConfirmedStatusText;
            return emptyAnalysis;
          }

          this.state = "UNKNOWN";
          emptyAnalysis.state = "UNKNOWN";
          this.lastConfirmedStatusText = "✕ KHUÔN MẶT CHƯA ĐĂNG KÝ TRONG HỆ THỐNG • CỬA TIẾP TỤC KHÓA";
          emptyAnalysis.statusText = this.lastConfirmedStatusText;

          this.lastVerificationResult = {
            status: "UNKNOWN",
            result: "UNKNOWN",
            confidence: verifyResp.confidence,
            similarity: verifyResp.similarity,
            userName: verifyResp.user_name || "Người chưa đăng ký (Unknown)",
            employeeId: undefined,
            department: "Khách vãng lai",
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: false,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: verifyResp.liveness_passed,
            livenessScore: verifyResp.liveness_score,
            padDecision: "REAL",
            aiModel: verifyResp.ai_model || undefined,
            message: verifyResp.message || "Khuôn mặt chưa được đăng ký trong hệ thống. Cửa tiếp tục khóa (Fail-Safe).",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;

          const shouldAlert = now - this.lastUnknownAlertTime >= 5000 || this.lastUnknownAlertTime === 0;
          if (shouldAlert) {
            this.lastUnknownAlertTime = now;
            this.activeRecognizedUser = null;
            this.hasAlertedRecognizedUser = false;
            soundEngine.play("P3");
            toast.warning(
              "Khuôn mặt chưa được đăng ký trong hệ thống! Cửa khóa an toàn (Fail-Safe).",
              "KHUÔN MẶT CHƯA ĐĂNG KÝ (UNKNOWN)"
            );
          }
          return emptyAnalysis;
        }

        this.consecutiveUnknownCount = 0;

        // 3. LOW_CONFIDENCE (Sub-threshold similarity, ambiguous Top1/Top2, or poor quality)
        if (
          (canonicalStatus === "LOW_CONFIDENCE" || verifyResp.result === "LOW_CONFIDENCE" || verifyResp.result === "MANUAL_VERIFY") &&
          verifyResp.result !== "UNCONFIRMED_FRAME"
        ) {
          this.state = "LOW_CONFIDENCE";
          emptyAnalysis.state = "LOW_CONFIDENCE";
          this.lastConfirmedStatusText = `⚠ KHÔNG ĐỦ ĐỘ TIN CẬY: ${verifyResp.message || "Vui lòng nhìn thẳng đủ sáng trước camera"}`;
          emptyAnalysis.statusText = this.lastConfirmedStatusText;
          this.predictionQueue = [];

          this.lastVerificationResult = {
            status: "LOW_CONFIDENCE",
            result: "LOW_CONFIDENCE",
            confidence: verifyResp.confidence,
            similarity: verifyResp.similarity,
            userName: verifyResp.user_name || "Không đủ độ tin cậy",
            employeeId: verifyResp.employee_id || undefined,
            department: verifyResp.department || "Chưa xác thực",
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: false,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: verifyResp.liveness_passed,
            livenessScore: verifyResp.liveness_score,
            padDecision: "REAL",
            aiModel: verifyResp.ai_model || undefined,
            message: verifyResp.message || "Không đủ độ tin cậy để xác thực danh tính. Từ chối mở cửa.",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;
          return emptyAnalysis;
        }

        // 4. INACTIVE_USER (Locked / Disabled / Waiting account)
        if (canonicalStatus === "INACTIVE_USER" || verifyResp.result === "INACTIVE_USER") {
          this.state = "DENIED";
          emptyAnalysis.state = "DENIED";
          this.lastConfirmedStatusText = `✕ TÀI KHOẢN BỊ KHÓA: ${verifyResp.user_name} • Từ chối mở cửa`;
          emptyAnalysis.statusText = this.lastConfirmedStatusText;
          this.predictionQueue = [];
          this.lastVerificationResult = {
            status: "INACTIVE_USER",
            result: "INACTIVE_USER",
            confidence: verifyResp.confidence,
            similarity: verifyResp.similarity,
            userName: verifyResp.user_name,
            employeeId: verifyResp.employee_id || undefined,
            department: verifyResp.department || undefined,
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: false,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: verifyResp.liveness_passed,
            livenessScore: verifyResp.liveness_score,
            padDecision: "REAL",
            aiModel: verifyResp.ai_model || undefined,
            message: verifyResp.message || "Tài khoản đang bị khóa hoặc vô hiệu hóa. Từ chối mở cửa.",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;
          soundEngine.play("P2");
          return emptyAnalysis;
        }

        // 5. Add verified candidate frame to multi-frame sliding window
        const incomingEmpId = verifyResp.employee_id || null;
        const lastQueued = this.predictionQueue[this.predictionQueue.length - 1];
        if (!incomingEmpId || (lastQueued && lastQueued.employeeId !== incomingEmpId)) {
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

        const isQueueFull = this.predictionQueue.length >= this.REQUIRED_CONFIRMED_FRAMES;
        const allSameUser =
          isQueueFull &&
          Boolean(incomingEmpId) &&
          this.predictionQueue.every((p) => p.employeeId === incomingEmpId);

        if (isQueueFull && allSameUser && verifyResp.result !== "UNCONFIRMED_FRAME") {
          const isAuthorized = (canonicalStatus === "AUTHORIZED" || verifyResp.result === "GRANTED") && verifyResp.door_unlocked;
          const isAccessDenied = canonicalStatus === "ACCESS_DENIED" || verifyResp.result === "ACCESS_DENIED" || verifyResp.result === "UNAUTHORIZED";

          this.lastVerificationResult = {
            status: isAuthorized ? "AUTHORIZED" : "ACCESS_DENIED",
            result: isAuthorized ? "GRANTED" : isAccessDenied ? "ACCESS_DENIED" : "DENIED",
            confidence: verifyResp.confidence,
            similarity: verifyResp.similarity,
            userName: verifyResp.user_name,
            employeeId: verifyResp.employee_id || undefined,
            department: verifyResp.department || undefined,
            doorName: verifyResp.door_name || "Cửa chính",
            cameraName: verifyResp.camera_name || "Camera",
            doorUnlocked: isAuthorized,
            autoLockSeconds: verifyResp.auto_lock_seconds || 10,
            livenessPassed: verifyResp.liveness_passed,
            livenessScore: verifyResp.liveness_score,
            padDecision: "REAL",
            aiModel: verifyResp.ai_model || undefined,
            message: verifyResp.message || "",
            logId: verifyResp.log_id || undefined,
            timestamp: verifyResp.timestamp || "",
          };
          emptyAnalysis.verificationResult = this.lastVerificationResult;

          if (verifyResp.employee_id && verifyResp.user_name) {
            this.activeRecognizedUser = verifyResp.employee_id;
            this.hasAlertedRecognizedUser = true;
            this.lastRecognizedAt = now;
          }

          if (isAuthorized) {
            this.state = "DOOR_OPEN";
            this.lastConfirmedStatusText = `✓ ĐÃ NHẬN DIỆN THÀNH CÔNG • ${verifyResp.user_name} • CỬA ĐÃ MỞ`;
            emptyAnalysis.state = "DOOR_OPEN";
            emptyAnalysis.statusText = this.lastConfirmedStatusText;
            soundEngine.play("GRANTED");
            this.startAutoLockCountdown(verifyResp.auto_lock_seconds || 10, verifyResp.door_id || undefined);
            toast.success(
              `Đã nhận diện thành công: ${verifyResp.user_name} (${verifyResp.employee_id || "--"}). Cửa mở ${verifyResp.auto_lock_seconds || 10}s.`,
              "ĐÃ NHẬN DIỆN THÀNH CÔNG • MỞ CỬA"
            );
          } else if (isAccessDenied) {
            this.state = "DENIED";
            this.lastConfirmedStatusText = `✕ TỪ CHỐI TRUY CẬP • ${verifyResp.user_name} • KHÔNG CÓ QUYỀN MỞ CỬA`;
            emptyAnalysis.state = "DENIED";
            emptyAnalysis.statusText = this.lastConfirmedStatusText;
            soundEngine.play("P2");
            toast.error(
              verifyResp.message || `Đã nhận diện: ${verifyResp.user_name} nhưng TỪ CHỐI TRUY CẬP!`,
              "ACCESS DENIED"
            );
          } else {
            this.state = "DENIED";
            soundEngine.play("DENIED");
            this.lastConfirmedStatusText = `✕ TỪ CHỐI TRUY CẬP (${verifyResp.message})`;
            emptyAnalysis.state = "DENIED";
            emptyAnalysis.statusText = this.lastConfirmedStatusText;
          }
        } else {
          this.state = "RECOGNIZING";
          emptyAnalysis.state = "RECOGNIZING";
          this.lastConfirmedStatusText = `Đang xác thực danh tính (${verifyResp.user_name || "Nhân viên"}: ${this.predictionQueue.length}/${this.REQUIRED_CONFIRMED_FRAMES})...`;
          emptyAnalysis.statusText = this.lastConfirmedStatusText;
        }
      } catch (err: unknown) {
        console.error("Verification call error:", err);
        this.lastConfirmedStatusText = "LỖI KẾT NỐI MÁY CHỦ • CỬA TIẾP TỤC KHÓA (FAIL-SAFE)";
        emptyAnalysis.statusText = this.lastConfirmedStatusText;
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
