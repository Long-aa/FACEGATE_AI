"use client";

import React, { useState, useEffect, useRef, useCallback } from "react";
import Link from "next/link";
import Image from "next/image";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { api } from "@/lib/api";
import { getSession, getAllowedRoutes, hasPermission } from "@/lib/auth";
import { toast } from "@/components/ui/ToastNotification";
import {
  RecognitionPipelineController,
  FrameAnalysis,
  FaceBoundingBox,
  VerificationResult,
  PipelineState,
} from "@/lib/recognitionPipeline";
import { useRealtimeEvents, RealtimeEventPayload } from "@/lib/useRealtimeEvents";
import { soundEngine } from "@/lib/soundEngine";

// ─────────────────────────────────────────────────────────────────────────────
// Types
// ─────────────────────────────────────────────────────────────────────────────
interface CameraChannel {
  id: string;
  code: string;
  name: string;
  location: string;
  rtsp: string;
  status: "ONLINE" | "OFFLINE";
  ip_address?: string;
  resolution?: string;
  fps?: number;
}

interface LogEntry {
  id: string;
  photoUrl: string;
  name: string;
  code: string;
  dept: string;
  time: string;
  location: string;
  confidence: number;
  status: "GRANTED" | "DENIED";
  isUnknown?: boolean;
}

interface LiveEvent {
  id: string;
  name: string;
  time: string;
  desc: string;
  status: "granted" | "denied";
}

// ─────────────────────────────────────────────────────────────────────────────
// Animated Counter Helper
// ─────────────────────────────────────────────────────────────────────────────
function useCounter(target: number, duration = 800) {
  const [count, setCount] = useState(0);
  useEffect(() => {
    let start = 0;
    const step = target / (duration / 16);
    const timer = setInterval(() => {
      start = Math.min(start + step, target);
      setCount(Math.floor(start));
      if (start >= target) clearInterval(timer);
    }, 16);
    return () => clearInterval(timer);
  }, [target, duration]);
  return count;
}

// ─────────────────────────────────────────────────────────────────────────────
// Main Recognition Page Component
// ─────────────────────────────────────────────────────────────────────────────
export default function RecognitionPage() {
  // Real-time HUD Clock
  const [hudTime, setHudTime] = useState("");
  const [fps, setFps] = useState(30.0);
  const [latency, setLatency] = useState(32);

  // Camera channels from DB
  const [channels, setChannels] = useState<CameraChannel[]>([]);
  const [activeChannel, setActiveChannel] = useState<CameraChannel | null>(null);
  const [isPaused, setIsPaused] = useState(false);
  const [isZoomed, setIsZoomed] = useState(false);
  const [isScanning, setIsScanning] = useState(false);
  const [flashActive, setFlashActive] = useState(false);
  const [snapshotModalUrl, setSnapshotModalUrl] = useState<string | null>(null);

  // Webcam live pipeline states
  const [useWebcam, setUseWebcam] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [pipelineState, setPipelineState] = useState<PipelineState>("IDLE");
  const [statusBannerText, setStatusBannerText] = useState("ĐANG CHỜ NHẬN DIỆN • Vui lòng nhìn vào camera");
  const [dynamicBbox, setDynamicBbox] = useState<FaceBoundingBox | null>(null);
  const [liveVerification, setLiveVerification] = useState<VerificationResult | null>(null);
  const [livenessScore, setLivenessScore] = useState(0.98);

  const videoRef = useRef<HTMLVideoElement>(null);
  const webcamStreamRef = useRef<MediaStream | null>(null);
  const pipelineRef = useRef<RecognitionPipelineController | null>(null);
  const animFrameIdRef = useRef<number | null>(null);

  // Settings Modal state
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [threshold, setThreshold] = useState(0.60);
  const [selectedModel, setSelectedModel] = useState("SFace 128D + MiniFASNetV2/V1SE PAD");
  const [selectedDetector, setSelectedDetector] = useState("YuNet ONNX + MediaPipe 478D");
  const [livenessCheck, setLivenessCheck] = useState(true);

  // Door relay state & doors from DB
  interface RecognitionDoorDto {
    id: string;
    name: string;
    door_code?: string;
    lock_status?: string;
  }
  const [doors, setDoors] = useState<RecognitionDoorDto[]>([]);
  const [activeDoor, setActiveDoor] = useState<RecognitionDoorDto | null>(null);
  const [doorOpen, setDoorOpen] = useState(false);
  const [doorSeconds, setDoorSeconds] = useState(0);
  const [holdOpen, setHoldOpen] = useState(false);

  // Log filtering & real logs
  const [logFilter, setLogFilter] = useState<"all" | "granted" | "denied">("all");
  const [logs, setLogs] = useState<LogEntry[]>([]);
  const [latestLog, setLatestLog] = useState<LogEntry | null>(null);

  // Stats from DB
  const [statsData, setStatsData] = useState({
    total: 0,
    granted: 0,
    denied: 0,
    avgConfidence: 0,
  });

  // Real-time events stream
  const [events, setEvents] = useState<LiveEvent[]>([]);

  // Fullscreen container ref
  const cameraCardRef = useRef<HTMLDivElement>(null);

  // 1. Clock interval
  useEffect(() => {
    const updateTime = () => {
      const now = new Date();
      const yr = now.getFullYear();
      const mo = String(now.getMonth() + 1).padStart(2, "0");
      const da = String(now.getDate()).padStart(2, "0");
      const hr = String(now.getHours()).padStart(2, "0");
      const mi = String(now.getMinutes()).padStart(2, "0");
      const se = String(now.getSeconds()).padStart(2, "0");
      const ms = String(now.getMilliseconds()).padStart(3, "0");
      setHudTime(`${yr}-${mo}-${da} ${hr}:${mi}:${se}.${ms}`);
    };
    updateTime();
    const timer = setInterval(updateTime, 40);
    return () => clearInterval(timer);
  }, []);

  // 2. Subtle telemetry jitter (FPS & Latency)
  useEffect(() => {
    const timer = setInterval(() => {
      setFps(+(29.8 + Math.random() * 0.6).toFixed(1));
      setLatency(28 + Math.floor(Math.random() * 6));
    }, 2500);
    return () => clearInterval(timer);
  }, []);

  // 3. Load DB data: Cameras, Doors, Stats, Logs, Settings
  const fetchData = useCallback(async () => {
    const session = getSession();
    if (!session || !getAllowedRoutes(session.user.role).includes("/recognition")) {
      return;
    }
    try {
      // Fetch cameras
      const camData = await api.cameras.list();
      if (Array.isArray(camData) && camData.length > 0) {
        interface RawCameraDto {
          id: string;
          camera_code?: string;
          name: string;
          location?: string;
          rtsp_url?: string;
          ip_address?: string;
          status?: string;
          resolution?: string;
          fps?: number;
        }
        const mappedCams: CameraChannel[] = (camData as RawCameraDto[]).map((c) => ({
          id: c.id,
          code: c.camera_code || c.name.toUpperCase().slice(0, 8),
          name: c.name,
          location: c.location || "Chưa xác định",
          rtsp: c.rtsp_url || c.ip_address || "RTSP: Not configured",
          status: c.status === "Online" || c.status === "ONLINE" ? "ONLINE" : "OFFLINE",
          ip_address: c.ip_address,
          resolution: c.resolution || "1920x1080",
          fps: c.fps || 30,
        }));
        setChannels(mappedCams);
        setActiveChannel((prev) => prev || mappedCams[0]);
      }

      // Fetch doors
      const doorData = await api.doors.list();
      if (Array.isArray(doorData) && doorData.length > 0) {
        const typedDoors = doorData as RecognitionDoorDto[];
        setDoors(typedDoors);
        const mainDoor = typedDoors.find((d) => d.name?.includes("chính") || d.door_code?.includes("D-001")) || typedDoors[0];
        setActiveDoor(mainDoor);
        setDoorOpen(mainDoor.lock_status === "Unlocked");
      }

      // Fetch stats (only for roles with dashboard:view permission)
      if (hasPermission("dashboard:view", session)) {
        try {
          const stats = await api.dashboard.getStats();
          if (stats) {
            const total = stats.today_access_count ?? stats.today_entries ?? 0;
            const granted = stats.granted_count ?? stats.success_recognitions ?? 0;
            const denied = stats.denied_count ?? stats.denied_access ?? 0;
            const avgConfidence = Number(stats.success_rate ?? stats.recognition_rate ?? 0);
            setStatsData({
              total,
              granted,
              denied,
              avgConfidence,
            });
          }
        } catch {}
      }

      // Fetch real recognition logs from PostgreSQL
      const logRes = await api.recognition.getLogs(15);
      if (Array.isArray(logRes) && logRes.length > 0) {
        interface RawRecognitionLogDto {
          id: string;
          photo_url?: string;
          name?: string;
          code?: string;
          dept?: string;
          time?: string;
          location?: string;
          confidence?: number;
          status?: string;
          isUnknown?: boolean;
        }
        const mappedLogs: LogEntry[] = (logRes as RawRecognitionLogDto[]).map((item) => ({
          id: item.id,
          photoUrl: item.photo_url || "",
          name: item.name || "Người không xác định (Unknown)",
          code: item.code || "--",
          dept: item.dept || "Khách",
          time: item.time || "--:--:--",
          location: item.location || "Camera • Cửa chính",
          confidence: Number(item.confidence || 0),
          status: item.status === "GRANTED" ? "GRANTED" : "DENIED",
          isUnknown: item.isUnknown,
        }));
        setLogs(mappedLogs);
        if (mappedLogs.length > 0 && !liveVerification) {
          setLatestLog(mappedLogs[0]);
          setEvents(
            mappedLogs.slice(0, 5).map((l) => ({
              id: `ev-${l.id}`,
              name: l.name,
              time: l.time,
              desc:
                l.status === "GRANTED"
                  ? `Cấp quyền mở cửa tự động • ${l.confidence.toFixed(1)}%`
                  : `Chặn truy cập & Ghi nhận vi phạm • ${l.confidence.toFixed(1)}%`,
              status: l.status === "GRANTED" ? "granted" : "denied",
            }))
          );
        }
      }

      // Fetch settings (optional, skip silently if role lacks settings permission)
      try {
        const res = await api.settings.get();
        const settings = res?.settings || {};
        if (settings) {
          const rawThresh = settings["recognition_threshold"] ?? settings["detection_threshold"];
          const parsedThresh =
            typeof rawThresh === "object" && rawThresh !== null && "value" in rawThresh
              ? Number((rawThresh as { value: unknown }).value)
              : Number(rawThresh);
          if (Number.isFinite(parsedThresh) && parsedThresh >= 0.4 && parsedThresh <= 0.99) {
            setThreshold(parsedThresh);
          }
          if (settings["ai_model"]) setSelectedModel(String(settings["ai_model"]));
        }
      } catch {}
    } catch (err) {
      console.warn("Error fetching recognition data from DB:", err);
    }
  }, [liveVerification]);

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => {
      if (active) void fetchData();
    });
    return () => {
      active = false;
    };
  }, [fetchData]);

  // 4. WebSocket real-time synchronization
  useRealtimeEvents(
    useCallback(
      (event: RealtimeEventPayload) => {
        if (event.type === "RECOGNITION_EVENT") {
          const d = event.data;
          const isGranted = d.result === "GRANTED";
          const newEntry: LogEntry = {
            id: String(d.log_id || Date.now()),
            photoUrl: "",
            name: String(d.user_name || "Người lạ"),
            code: String(d.employee_id || (d.result === "UNKNOWN" ? "UNKNOWN" : "--")),
            dept: String(d.department || "Khách"),
            time: String(d.time || "--:--:--"),
            location: `${d.camera_name || "Camera"} • ${d.door_name || "Cửa chính"}`,
            confidence: Number(d.confidence || 0),
            status: isGranted ? "GRANTED" : "DENIED",
            isUnknown: d.result === "UNKNOWN",
          };

          setLatestLog(newEntry);
          setLogs((prev) => [newEntry, ...prev.slice(0, 14)]);
          setEvents((prev) => [
            {
              id: `ev-${Date.now()}`,
              name: String(d.user_name || "Người lạ"),
              time: String(d.time || "--:--:--"),
              desc: isGranted ? `Cấp quyền mở cửa tự động • ${Number(d.confidence || 0).toFixed(1)}%` : `Từ chối truy cập: ${String(d.message || "")}`,
              status: isGranted ? "granted" : "denied",
            },
            ...prev.slice(0, 4),
          ]);

          // Update door state
          if (d.door_unlocked) {
            setDoorOpen(true);
            setDoorSeconds(Number(d.auto_lock_seconds || 10));
          } else {
            setDoorOpen(false);
            if (d.result === "UNKNOWN") {
              toast.warning(
                "Phát hiện người chưa đăng ký tại camera. Cửa tiếp tục khóa an toàn (Fail-Safe).",
                "CẢNH BÁO: NGƯỜI CHƯA ĐĂNG KÝ"
              );
            }
          }

          // Update stats count
          setStatsData((prev) => ({
            ...prev,
            total: prev.total + 1,
            granted: isGranted ? prev.granted + 1 : prev.granted,
            denied: !isGranted ? prev.denied + 1 : prev.denied,
          }));
        } else if (event.type === "DOOR_UPDATE") {
          const isUnlocked = event.data.lock_status === "Unlocked";
          setDoorOpen(isUnlocked);
          if (isUnlocked) {
            setDoorSeconds(event.data.duration || 10);
          } else {
            setDoorSeconds(0);
          }
        } else if (event.type === "ALERT_NEW") {
          const newAlert = event.data;
          if (newAlert) {
            toast.warning(
              newAlert.description || "Phát hiện khuôn mặt chưa đăng ký trong hệ thống!",
              newAlert.alert_type || newAlert.title || "CẢNH BÁO AN NINH"
            );
          }
        }
      },
      []
    )
  );

  // 5. Initialize Controller
  useEffect(() => {
    const pipeline = new RecognitionPipelineController();
    pipelineRef.current = pipeline;
    pipeline.configure({
      threshold,
      doorId: activeDoor?.id,
      cameraId: activeChannel?.id,
    });

    pipeline.initialize().catch((err) => {
      console.error("Pipeline initialization failed:", err);
    });

    return () => {
      pipeline.destroy();
    };
  }, [threshold, activeDoor, activeChannel]);

  // 6. Webcam Start & Stop with Realtime Frame Loop
  const startWebcam = async () => {
    setCameraError(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {
          width: { ideal: 1280, min: 640 },
          height: { ideal: 720, min: 480 },
          facingMode: "user",
          frameRate: { ideal: 30, min: 15 },
        },
        audio: false,
      });
      webcamStreamRef.current = stream;
      setUseWebcam(true);
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        try {
          await videoRef.current.play();
        } catch (e) {
          console.warn("Video play error:", e);
        }
        if (pipelineRef.current) {
          pipelineRef.current.setVideoElement(videoRef.current);
        }
      }
      toast.success("Đã kết nối Webcam AI thành công! Bắt đầu nhận diện thời gian thực.", "CAMERA ONLINE");
    } catch (err: unknown) {
      console.error("Cannot access webcam:", err);
      setCameraError("Không thể truy cập camera. Cửa tiếp tục khóa (Fail-Safe).");
      setPipelineState("CAMERA_ERROR");
      toast.error("Không thể truy cập Webcam của thiết bị. Vui lòng cấp quyền trong trình duyệt.", "CAMERA OFFLINE");
    }
  };

  // Ensure video element and pipeline are bound immediately when useWebcam is active
  useEffect(() => {
    if (useWebcam && videoRef.current && webcamStreamRef.current) {
      if (videoRef.current.srcObject !== webcamStreamRef.current) {
        videoRef.current.srcObject = webcamStreamRef.current;
        videoRef.current.play().catch(console.warn);
      }
      if (pipelineRef.current) {
        pipelineRef.current.setVideoElement(videoRef.current);
      }
    }
  }, [useWebcam]);

  const stopWebcam = () => {
    if (animFrameIdRef.current) {
      cancelAnimationFrame(animFrameIdRef.current);
      animFrameIdRef.current = null;
    }
    if (webcamStreamRef.current) {
      webcamStreamRef.current.getTracks().forEach((track) => track.stop());
      webcamStreamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    if (pipelineRef.current) {
      pipelineRef.current.setVideoElement(null);
    }
    setUseWebcam(false);
    setDynamicBbox(null);
    setPipelineState("IDLE");
    setStatusBannerText("ĐANG CHỜ NHẬN DIỆN • Vui lòng nhìn vào camera");
  };

  useEffect(() => {
    return () => {
      stopWebcam();
    };
  }, []);

  // 7. Realtime Video Frame Processing Loop (RequestAnimationFrame)
  useEffect(() => {
    if (!useWebcam) {
      if (animFrameIdRef.current) {
        cancelAnimationFrame(animFrameIdRef.current);
        animFrameIdRef.current = null;
      }
      return;
    }

    let isRunning = true;

    const loop = async () => {
      if (!isRunning) return;

      if (pipelineRef.current && videoRef.current && !isPaused) {
        try {
          const analysis: FrameAnalysis = await pipelineRef.current.processFrame();

          setPipelineState(analysis.state);
          setStatusBannerText(analysis.statusText);
          setDynamicBbox(analysis.boundingBox);
          setLivenessScore(analysis.livenessScore);

          const curSeconds = pipelineRef.current.getCountdown();
          if (curSeconds > 0) {
            setDoorSeconds(curSeconds);
            setDoorOpen(true);
          } else if (doorOpen && !holdOpen && curSeconds === 0) {
            setDoorOpen(false);
          }

          if (analysis.verificationResult) {
            setLiveVerification(analysis.verificationResult);
            const isGranted = analysis.verificationResult.result === "GRANTED";
            const newEntry: LogEntry = {
              id: analysis.verificationResult.logId || String(Date.now()),
              photoUrl: "",
              name: analysis.verificationResult.userName,
              code: analysis.verificationResult.employeeId || (analysis.verificationResult.result === "UNKNOWN" ? "UNKNOWN" : "--"),
              dept: analysis.verificationResult.department || "Khách vãng lai",
              time: analysis.verificationResult.timestamp,
              location: `${activeChannel?.name || "Cam"} • ${activeDoor?.name || "Cửa chính"}`,
              confidence: analysis.verificationResult.confidence,
              status: isGranted ? "GRANTED" : "DENIED",
              isUnknown: analysis.verificationResult.result === "UNKNOWN",
            };
            setLatestLog(newEntry);
          }
        } catch (err) {
          console.error("Frame loop error:", err);
        }
      }

      if (isRunning) {
        animFrameIdRef.current = requestAnimationFrame(loop);
      }
    };

    animFrameIdRef.current = requestAnimationFrame(loop);

    return () => {
      isRunning = false;
      if (animFrameIdRef.current) {
        cancelAnimationFrame(animFrameIdRef.current);
        animFrameIdRef.current = null;
      }
    };
  }, [useWebcam, isPaused, activeChannel, activeDoor, doorOpen, holdOpen]);

  // 8. Capture snapshot
  const handleSnapshot = () => {
    soundEngine.play("P4");
    setFlashActive(true);
    setTimeout(() => setFlashActive(false), 250);

    const canvas = document.createElement("canvas");
    canvas.width = 1280;
    canvas.height = 720;
    const ctx = canvas.getContext("2d");
    if (ctx) {
      if (useWebcam && videoRef.current) {
        ctx.save();
        ctx.scale(-1, 1);
        ctx.drawImage(videoRef.current, -1280, 0, 1280, 720);
        ctx.restore();
      } else {
        ctx.fillStyle = "#080E18";
        ctx.fillRect(0, 0, 1280, 720);
      }
      ctx.fillStyle = "rgba(0, 212, 170, 0.9)";
      ctx.font = "bold 22px monospace";
      ctx.fillText(`FACEGATE AI RECOGNITION - ${activeChannel?.code || "CAM"} ${activeChannel?.name || ""}`, 30, 45);
      ctx.fillStyle = "white";
      ctx.font = "16px monospace";
      ctx.fillText(
        `TIME: ${hudTime} | STATUS: ${latestLog?.status === "GRANTED" ? "ACCESS GRANTED" : "ACCESS DENIED"} | USER: ${latestLog?.name || "UNKNOWN"}`,
        30,
        75
      );
      setSnapshotModalUrl(canvas.toDataURL("image/jpeg", 0.95));
    }
  };

  // 9. Trigger AI re-scan & verify
  const handleRescanAI = async () => {
    setIsScanning(true);
    soundEngine.play("P4");
    try {
      await api.recognition.verify({
        camera_id: activeChannel?.id,
        door_id: activeDoor?.id,
        simulated_confidence: threshold * 100,
        threshold,
      });
      await fetchData();
    } catch (err) {
      console.error("Error during AI scan:", err);
    } finally {
      setTimeout(() => setIsScanning(false), 1000);
    }
  };

  // 9b. Nhận diện khuôn mặt trực tiếp từ ảnh tải lên (512D ArcFace qua AI Service)
  const handleImageUploadVerify = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    e.target.value = "";
    if (!file) return;

    setIsScanning(true);
    try {
      const dataUrl = await new Promise<string>((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Không thể đọc tệp ảnh"));
        reader.readAsDataURL(file);
      });

      const res = await api.recognition.verify({
        image_base64: dataUrl,
        camera_id: activeChannel?.id,
        door_id: activeDoor?.id,
        threshold,
        multi_frame_count: 2,
      });

      const canonicalStatus = (res.status || res.result || "UNKNOWN").toUpperCase();
      const isGranted = (canonicalStatus === "AUTHORIZED" || res.result === "GRANTED") && Boolean(res.door_unlocked);
      setLiveVerification({
        status: canonicalStatus as VerificationResult["status"],
        result: isGranted
          ? "GRANTED"
          : canonicalStatus === "SPOOF_DETECTED"
            ? "SPOOF_DETECTED"
            : canonicalStatus === "LOW_CONFIDENCE"
              ? "LOW_CONFIDENCE"
              : canonicalStatus === "INACTIVE_USER"
                ? "INACTIVE_USER"
                : canonicalStatus === "ACCESS_DENIED"
                  ? "ACCESS_DENIED"
                  : "UNKNOWN",
        userName: res.user_name || "Người lạ (Unknown)",
        employeeId: res.employee_id || "--",
        department: res.department || "Khách",
        confidence: Number(res.confidence || 0),
        similarity: res.similarity,
        livenessPassed: res.liveness_passed ?? false,
        spoofReasons: res.spoof_reasons || [],
        timestamp: new Date().toLocaleTimeString("vi-VN"),
        doorName: activeDoor?.name || "--",
        cameraName: activeChannel?.name || "--",
        doorUnlocked: isGranted,
        autoLockSeconds: res.auto_lock_seconds || 5,
        message: res.message || "",
      });

      soundEngine.playForRecognition(canonicalStatus, res.message);
      if (isGranted) {
        toast.success(`Nhận diện thành công: ${res.user_name} (${Number(res.confidence || 0).toFixed(1)}%)`, "AUTHORIZED • MỞ CỬA");
      } else if (canonicalStatus === "SPOOF_DETECTED") {
        toast.error(res.message || "Phát hiện giả mạo khuôn mặt! Từ chối mở cửa.", "SPOOF DETECTED");
      } else {
        toast.warning(res.message || `Từ chối truy cập (${canonicalStatus})`, `CẢNH BÁO: ${canonicalStatus}`);
      }
      await fetchData();
    } catch (err: unknown) {
      soundEngine.play("DENIED");
      toast.error(err instanceof Error ? err.message : "Lỗi khi nhận diện từ ảnh tải lên", "LỖI NHẬN DIỆN ẢNH");
    } finally {
      setIsScanning(false);
    }
  };

  // 10. Fullscreen toggle
  const handleFullscreen = () => {
    if (!cameraCardRef.current) return;
    if (!document.fullscreenElement) {
      cameraCardRef.current.requestFullscreen().catch(() => {});
    } else {
      document.exitFullscreen().catch(() => {});
    }
  };

  // 11. Door manual actions with DB persistence
  const handleEmergencyClose = async () => {
    try {
      if (activeDoor) {
        await api.doors.lock(activeDoor.id);
      }
      soundEngine.play("P1", true);
      setDoorOpen(false);
      setHoldOpen(false);
      setDoorSeconds(0);
      toast.success(`Đã khóa cửa khẩn cấp: ${activeDoor?.name || "Cửa chính"}`, "DOOR LOCKED");
    } catch (err) {
      console.error("Failed to lock door:", err);
    }
  };

  const handleManualOpenDoor = async () => {
    try {
      if (activeDoor) {
        await api.doors.unlock(activeDoor.id, 10);
      }
      soundEngine.play("GRANTED");
      setDoorOpen(true);
      setDoorSeconds(10);
      toast.success(`Đã mở cửa thủ công: ${activeDoor?.name || "Cửa chính"} (Tự khóa sau 10s)`, "DOOR UNLOCKED");
    } catch (err) {
      console.error("Failed to unlock door:", err);
    }
  };

  const handleHoldOpenToggle = async () => {
    const holdSource = activeDoor ? `door:${activeDoor.id}` : "rec-hold";
    try {
      if (!holdOpen) {
        if (activeDoor) {
          await api.doors.unlock(activeDoor.id, 999);
        }
        soundEngine.play("P2_LOOP", true, holdSource);
        setDoorOpen(true);
        setHoldOpen(true);
        setDoorSeconds(99);
      } else {
        if (activeDoor) {
          await api.doors.lock(activeDoor.id);
        }
        soundEngine.stopSource(holdSource);
        soundEngine.play("P4");
        setDoorOpen(false);
        setHoldOpen(false);
        setDoorSeconds(0);
      }
    } catch (err) {
      console.error("Failed to toggle door hold:", err);
    }
  };

  // 12. Save Settings to DB
  const handleSaveSettings = async () => {
    try {
      await api.settings.update({
        "detection_threshold": threshold,
        "ai_model": selectedModel,
      });
      if (pipelineRef.current) {
        pipelineRef.current.configure({ threshold });
      }
      setSettingsOpen(false);
      toast.success("Đã cập nhật cấu hình ngưỡng nhận diện!", "LƯU CSDL THÀNH CÔNG");
    } catch (err) {
      console.error("Failed to save settings:", err);
    }
  };

  // Filtered Logs
  const filteredLogs = logs.filter((log) => {
    if (logFilter === "granted") return log.status === "GRANTED";
    if (logFilter === "denied") return log.status === "DENIED";
    return true;
  });

  // Animated numbers from real DB
  const countTotal = useCounter(statsData.total);
  const countGranted = useCounter(statsData.granted);
  const countDenied = useCounter(statsData.denied);

  // Dynamic Bounding Box Color
  const getBboxColor = () => {
    if (pipelineState === "AUTHORIZED" || pipelineState === "DOOR_OPEN" || pipelineState === "COUNTDOWN") return "#22C55E";
    if (pipelineState === "SPOOF_DETECTED" || pipelineState === "UNKNOWN" || pipelineState === "DENIED") return "#EF4444";
    if (pipelineState === "MULTIPLE_FACES" || pipelineState === "LOW_CONFIDENCE" || pipelineState === "LIVENESS_CHECK") return "#F59E0B";
    return "#38BDF8";
  };
  const bboxColor = getBboxColor();

  return (
    <div style={{ display: "flex", height: "100vh", background: "var(--bg-primary)", overflow: "hidden" }}>
      <Sidebar />

      <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <TopBar />

        <main style={{ flex: 1, overflowY: "auto", padding: "20px 24px 40px", background: "var(--bg-primary)" }}>
          {/* ─────────────────────────────────────────────────────────────────── */}
          {/* 1. Page Header & Actions Bar                                        */}
          {/* ─────────────────────────────────────────────────────────────────── */}
          <div
            style={{
              display: "flex",
              alignItems: "flex-start",
              justifyContent: "space-between",
              marginBottom: 18,
              flexWrap: "wrap",
              gap: 14,
            }}
          >
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 6, marginBottom: 4 }}>
                <span style={{ width: 6, height: 6, borderRadius: "50%", background: "#38BDF8", boxShadow: "0 0 8px #38BDF8" }} />
                <span style={{ fontSize: 10.5, fontWeight: 700, color: "#38BDF8", letterSpacing: "0.08em", textTransform: "uppercase" }}>
                  REAL-TIME CORE • EDGE NODE 01
                </span>
              </div>
              <h1 style={{ fontSize: 22, fontWeight: 800, color: "#F8FAFC", letterSpacing: "-0.02em", margin: "0 0 4px" }}>
                NHẬN DIỆN KHUÔN MẶT
              </h1>
              <p style={{ fontSize: 12.5, color: "#94A3B8", margin: 0 }}>
                Giám sát và nhận diện khuôn mặt theo thời gian thực bằng OpenCV và Face Recognition kết nối CSDL thực tế.
              </p>
            </div>

            {/* Right Diagnostic & Actions */}
            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  background: "rgba(13, 20, 36, 0.8)",
                  border: "1px solid rgba(255, 255, 255, 0.1)",
                  borderRadius: 8,
                  padding: "7px 12px",
                  fontSize: 11.5,
                  fontFamily: "monospace",
                  color: "#94A3B8",
                }}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="#38BDF8" strokeWidth="2.2">
                  <polyline points="22 12 18 12 15 21 9 3 6 12 2 12" />
                </svg>
                <span>
                  RENDER: <strong style={{ color: "#38BDF8" }}>{fps} FPS</strong>
                </span>
                <span style={{ color: "rgba(255,255,255,0.2)" }}>|</span>
                <span>
                  LATENCY: <strong style={{ color: "#F59E0B" }}>{latency}ms</strong>
                </span>
              </div>

              {/* Settings Button */}
              <button
                id="btn-config-recognition"
                onClick={() => setSettingsOpen(true)}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 7,
                  padding: "8px 14px",
                  background: "rgba(255, 255, 255, 0.05)",
                  border: "1px solid rgba(255, 255, 255, 0.12)",
                  borderRadius: 8,
                  color: "#E2E8F0",
                  fontSize: 12.5,
                  fontWeight: 600,
                  cursor: "pointer",
                  transition: "all 0.15s ease",
                }}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                  <circle cx="12" cy="12" r="3" />
                  <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
                </svg>
                Cấu hình nhận diện
              </button>

              {/* Snapshot Quick Action */}
              <button
                id="btn-quick-snapshot"
                onClick={handleSnapshot}
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 7,
                  padding: "8px 16px",
                  background: "linear-gradient(135deg, #00D4AA 0%, #0284C7 100%)",
                  border: "none",
                  borderRadius: 8,
                  color: "#05131E",
                  fontSize: 12.5,
                  fontWeight: 700,
                  cursor: "pointer",
                  boxShadow: "0 4px 14px rgba(0, 212, 170, 0.35)",
                  transition: "all 0.15s ease",
                }}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z" />
                  <circle cx="12" cy="13" r="4" />
                </svg>
                Chụp ảnh
              </button>
            </div>
          </div>

          {/* ─────────────────────────────────────────────────────────────────── */}
          {/* 2. Main 2-Column Section                                            */}
          {/* ─────────────────────────────────────────────────────────────────── */}
          <div
            style={{
              display: "grid",
              gridTemplateColumns: "minmax(0, 1.8fr) minmax(360px, 1fr)",
              gap: 16,
              alignItems: "start",
            }}
          >
            {/* ═══════════════════════════════════════════════════════════════════ */}
            {/* ── LEFT COLUMN: Camera Stream, Channel Tabs, Metrics, Logs ──      */}
            {/* ═══════════════════════════════════════════════════════════════════ */}
            <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
              {/* ── Card 1: Camera Stream Viewport ── */}
              <div
                ref={cameraCardRef}
                style={{
                  background: "rgba(13, 20, 36, 0.7)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  borderRadius: 14,
                  overflow: "hidden",
                  display: "flex",
                  flexDirection: "column",
                  position: "relative",
                  boxShadow: "0 12px 40px rgba(0, 0, 0, 0.4)",
                }}
              >
                {/* Camera Top Bar */}
                <div
                  style={{
                    padding: "9px 14px",
                    background: "rgba(9, 14, 26, 0.95)",
                    borderBottom: "1px solid rgba(255, 255, 255, 0.08)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 12,
                    fontSize: 11.5,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        background: useWebcam || activeChannel?.status === "ONLINE" ? "rgba(34, 197, 94, 0.15)" : "rgba(239, 68, 68, 0.15)",
                        border: `1px solid ${useWebcam || activeChannel?.status === "ONLINE" ? "rgba(34, 197, 94, 0.3)" : "rgba(239, 68, 68, 0.3)"}`,
                        padding: "2px 7px",
                        borderRadius: 20,
                      }}
                    >
                      <span
                        style={{
                          width: 6,
                          height: 6,
                          borderRadius: "50%",
                          background: useWebcam || activeChannel?.status === "ONLINE" ? "#22C55E" : "#EF4444",
                          boxShadow: `0 0 6px ${useWebcam || activeChannel?.status === "ONLINE" ? "#22C55E" : "#EF4444"}`,
                          animation: "blink 1s infinite",
                        }}
                      />
                      <span style={{ fontSize: 9.5, fontWeight: 800, color: useWebcam || activeChannel?.status === "ONLINE" ? "#22C55E" : "#EF4444", letterSpacing: "0.06em" }}>
                        {useWebcam ? "LIVE WEBCAM" : activeChannel?.status === "ONLINE" ? "LIVE STREAM" : "OFFLINE"}
                      </span>
                    </div>

                    <span style={{ fontWeight: 700, color: "#F8FAFC" }}>{useWebcam ? "Webcam máy tính (Real-Time AI)" : activeChannel?.name || "Camera"}</span>
                    <span style={{ color: "#64748B", fontFamily: "monospace" }}>{activeChannel?.resolution || "1920 × 1080"}</span>
                    <span style={{ color: "#22C55E", fontWeight: 700, fontFamily: "monospace" }}>FPS: {fps}</span>
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                    <div style={{ display: "flex", alignItems: "center", gap: 5, color: useWebcam || activeChannel?.status === "ONLINE" ? "#22C55E" : "#EF4444", fontWeight: 700, fontSize: 10.5 }}>
                      <span style={{ width: 6, height: 6, borderRadius: "50%", background: useWebcam || activeChannel?.status === "ONLINE" ? "#22C55E" : "#EF4444" }} />
                      {useWebcam || activeChannel?.status === "ONLINE" ? "ONLINE" : "OFFLINE"}
                    </div>
                    <span style={{ color: "#64748B", fontFamily: "monospace", fontSize: 11 }}>{activeChannel?.rtsp}</span>

                    <button
                      onClick={handleFullscreen}
                      title="Toàn màn hình"
                      style={{
                        background: "none",
                        border: "none",
                        color: "#94A3B8",
                        cursor: "pointer",
                        display: "flex",
                        padding: 2,
                      }}
                    >
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                        <path d="M8 3H5a2 2 0 0 0-2 2v3m18 0V5a2 2 0 0 0-2-2h-3m0 18h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3" />
                      </svg>
                    </button>
                  </div>
                </div>

                {/* Viewport Box */}
                <div
                  data-preserve-dark="true"
                  style={{
                    position: "relative",
                    width: "100%",
                    aspectRatio: "16 / 9",
                    background: "#050A14",
                    overflow: "hidden",
                    transform: isZoomed ? "scale(1.15)" : "scale(1)",
                    transition: "transform 0.3s ease",
                  }}
                >
                  {/* Always render video element so videoRef.current is permanently attached and accessible */}
                  <video
                    ref={videoRef}
                    autoPlay
                    playsInline
                    muted
                    style={{
                      position: "absolute",
                      inset: 0,
                      width: "100%",
                      height: "100%",
                      objectFit: "cover",
                      transform: "scaleX(-1)",
                      display: useWebcam ? "block" : "none",
                      zIndex: 2,
                    }}
                  />

                  {!useWebcam && (activeChannel?.status === "ONLINE" ? (
                    <div
                      style={{
                        position: "absolute",
                        inset: 0,
                        background: "radial-gradient(ellipse at center, #0B162C 0%, #050A14 85%)",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        overflow: "hidden",
                      }}
                    >
                      <svg width="100%" height="100%" viewBox="0 0 1000 600" preserveAspectRatio="none" style={{ position: "absolute", inset: 0, opacity: 0.7 }}>
                        <line x1="500" y1="280" x2="0" y2="600" stroke="#00D4AA" strokeWidth="1.5" strokeOpacity="0.35" />
                        <line x1="500" y1="280" x2="250" y2="600" stroke="#00D4AA" strokeWidth="1" strokeOpacity="0.25" />
                        <line x1="500" y1="280" x2="500" y2="600" stroke="#00D4AA" strokeWidth="1.2" strokeOpacity="0.3" strokeDasharray="6 6" />
                        <line x1="500" y1="280" x2="750" y2="600" stroke="#00D4AA" strokeWidth="1" strokeOpacity="0.25" />
                        <line x1="500" y1="280" x2="1000" y2="600" stroke="#00D4AA" strokeWidth="1.5" strokeOpacity="0.35" />
                        <line x1="500" y1="280" x2="0" y2="0" stroke="#38BDF8" strokeWidth="1" strokeOpacity="0.2" />
                        <line x1="500" y1="280" x2="1000" y2="0" stroke="#38BDF8" strokeWidth="1" strokeOpacity="0.2" />
                        <rect x="360" y="320" width="70" height="150" fill="rgba(13, 25, 45, 0.85)" stroke="#00D4AA" strokeWidth="1.5" rx="4" />
                        <rect x="570" y="320" width="70" height="150" fill="rgba(13, 25, 45, 0.85)" stroke="#00D4AA" strokeWidth="1.5" rx="4" />
                        <circle cx="395" cy="345" r="4" fill="#00D4AA" />
                        <circle cx="605" cy="345" r="4" fill="#00D4AA" />
                      </svg>
                    </div>
                  ) : (
                    /* Offline State Viewport Notice */
                    <div
                      style={{
                        position: "absolute",
                        inset: 0,
                        background: "radial-gradient(ellipse at center, #111827 0%, #050A14 90%)",
                        display: "flex",
                        flexDirection: "column",
                        alignItems: "center",
                        justifyContent: "center",
                        gap: 14,
                        padding: 20,
                        textAlign: "center",
                      }}
                    >
                      <div
                        style={{
                          width: 56,
                          height: 56,
                          borderRadius: "50%",
                          background: "rgba(239, 68, 68, 0.12)",
                          border: "1px solid rgba(239, 68, 68, 0.3)",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          color: "#EF4444",
                        }}
                      >
                        <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                          <path d="M1 1l22 22M17 17H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3m3.5-1H20a2 2 0 0 1 2 2v11.5M9 9l9.5 9.5" />
                          <path d="M15 12a3 3 0 0 0-3-3" />
                        </svg>
                      </div>
                      <div>
                        <div style={{ fontSize: 15, fontWeight: 800, color: "#F8FAFC", marginBottom: 4 }}>
                          CAMERA CHƯA KẾT NỐI LUỒNG THỰC TẾ
                        </div>
                        <div style={{ fontSize: 12, color: "#94A3B8", maxWidth: 460, lineHeight: 1.5 }}>
                          {cameraError || `Hệ thống hoạt động theo dữ liệu thực từ CSDL. Luồng RTSP của ${activeChannel?.name || "camera này"} đang ngoại tuyến hoặc chưa cấu hình IP khả dụng.`}
                        </div>
                      </div>
                      <button
                        id="btn-turn-on-webcam"
                        onClick={startWebcam}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          gap: 8,
                          padding: "9px 18px",
                          background: "linear-gradient(135deg, #00D4AA 0%, #0284C7 100%)",
                          border: "none",
                          borderRadius: 8,
                          color: "#05131E",
                          fontSize: 12.5,
                          fontWeight: 700,
                          cursor: "pointer",
                          boxShadow: "0 4px 15px rgba(0, 212, 170, 0.35)",
                        }}
                      >
                        <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                          <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z" />
                          <circle cx="12" cy="13" r="4" />
                        </svg>
                        Bật Webcam máy tính để kiểm tra trực tiếp
                      </button>
                    </div>
                  ))}

                  {/* Dark surveillance tint & scanlines */}
                  <div style={{ position: "absolute", inset: 0, background: "radial-gradient(ellipse at center, rgba(10,20,35,0.05) 0%, rgba(5,10,20,0.65) 100%)", pointerEvents: "none" }} />
                  <div style={{ position: "absolute", inset: 0, backgroundImage: "linear-gradient(rgba(18,16,16,0) 50%, rgba(0,0,0,0.25) 50%)", backgroundSize: "100% 4px", pointerEvents: "none", opacity: 0.6 }} />

                  {/* Shutter Flash Animation */}
                  {flashActive && (
                    <div style={{ position: "absolute", inset: 0, background: "#FFFFFF", opacity: 0.9, zIndex: 40, pointerEvents: "none" }} />
                  )}

                  {/* Re-scan Laser Line Animation */}
                  {isScanning && (
                    <div
                      style={{
                        position: "absolute",
                        left: 0,
                        right: 0,
                        height: 2,
                        background: "#00D4AA",
                        boxShadow: "0 0 15px #00D4AA, 0 0 30px #00D4AA",
                        zIndex: 30,
                        animation: "scanline 1.2s ease-in-out infinite",
                      }}
                    />
                  )}

                  {/* Top-Left OSD Diagnostics Pill */}
                  <div
                    style={{
                      position: "absolute",
                      top: 10,
                      left: 12,
                      background: "rgba(5, 10, 20, 0.8)",
                      backdropFilter: "blur(6px)",
                      border: "1px solid rgba(0, 212, 170, 0.2)",
                      borderRadius: 6,
                      padding: "5px 9px",
                      fontFamily: "monospace",
                      fontSize: 9.5,
                      lineHeight: 1.5,
                      color: "rgba(226, 232, 240, 0.9)",
                      pointerEvents: "none",
                      zIndex: 10,
                    }}
                  >
                    <div><span style={{ color: "#00D4AA", fontWeight: 700 }}>DETECTOR:</span> {selectedDetector}</div>
                    <div><span style={{ color: "#00D4AA", fontWeight: 700 }}>MODEL:</span> {selectedModel}</div>
                    <div>
                      <span style={{ color: "#94A3B8" }}>TIME:</span> {hudTime}&nbsp;&nbsp;
                      <span style={{ color: "#22C55E", fontWeight: 700 }}>LATENCY: {latency}ms</span>
                    </div>
                  </div>

                  {/* Real-time State Machine HUD Banner (Requirement 29) */}
                  {useWebcam && (
                    <div
                      style={{
                        position: "absolute",
                        bottom: 12,
                        left: "50%",
                        transform: "translateX(-50%)",
                        background: "rgba(9, 14, 26, 0.92)",
                        border: `1px solid ${bboxColor}`,
                        boxShadow: `0 0 20px ${bboxColor}33`,
                        borderRadius: 20,
                        padding: "6px 16px",
                        display: "flex",
                        alignItems: "center",
                        gap: 8,
                        zIndex: 15,
                        whiteSpace: "nowrap",
                        backdropFilter: "blur(8px)",
                      }}
                    >
                      <span
                        style={{
                          width: 8,
                          height: 8,
                          borderRadius: "50%",
                          background: bboxColor,
                          boxShadow: `0 0 8px ${bboxColor}`,
                        }}
                      />
                      <span style={{ fontSize: 11.5, fontWeight: 700, color: "#F8FAFC", letterSpacing: "0.02em" }}>
                        {statusBannerText}
                      </span>
                    </div>
                  )}

                  {/* Live Dynamic Bounding Box from MediaPipe (Mirror-adjusted) */}
                  {useWebcam && dynamicBbox && (
                    <div
                      style={{
                        position: "absolute",
                        left: `${(1 - dynamicBbox.x - dynamicBbox.width) * 100}%`,
                        top: `${dynamicBbox.y * 100}%`,
                        width: `${dynamicBbox.width * 100}%`,
                        height: `${dynamicBbox.height * 100}%`,
                        border: `2px solid ${bboxColor}`,
                        boxShadow: `0 0 15px ${bboxColor}55`,
                        pointerEvents: "none",
                        zIndex: 10,
                        transition: "all 0.05s linear",
                      }}
                    >
                      {/* Corner Brackets */}
                      <span style={{ position: "absolute", top: -2, left: -2, width: 12, height: 12, borderTop: `3px solid ${bboxColor}`, borderLeft: `3px solid ${bboxColor}` }} />
                      <span style={{ position: "absolute", top: -2, right: -2, width: 12, height: 12, borderTop: `3px solid ${bboxColor}`, borderRight: `3px solid ${bboxColor}` }} />
                      <span style={{ position: "absolute", bottom: -2, left: -2, width: 12, height: 12, borderBottom: `3px solid ${bboxColor}`, borderLeft: `3px solid ${bboxColor}` }} />
                      <span style={{ position: "absolute", bottom: -2, right: -2, width: 12, height: 12, borderBottom: `3px solid ${bboxColor}`, borderRight: `3px solid ${bboxColor}` }} />

                      {/* Header Badge */}
                      <div
                        style={{
                          position: "absolute",
                          bottom: "100%",
                          left: "50%",
                          transform: "translateX(-50%)",
                          marginBottom: 6,
                          background: "rgba(10, 20, 36, 0.95)",
                          border: `1px solid ${bboxColor}`,
                          borderRadius: 6,
                          padding: "3px 8px",
                          display: "flex",
                          alignItems: "center",
                          gap: 6,
                          whiteSpace: "nowrap",
                        }}
                      >
                        <span style={{ width: 5, height: 5, borderRadius: "50%", background: bboxColor }} />
                        <span style={{ fontSize: 10.5, fontWeight: 800, color: "#F8FAFC" }}>
                          {latestLog?.name || "Đang quét..."}
                        </span>
                        <span style={{ fontSize: 10, fontWeight: 800, color: bboxColor, fontFamily: "monospace" }}>
                          {latestLog?.confidence ? `${latestLog.confidence.toFixed(1)}%` : "AI SCAN"}
                        </span>
                      </div>
                    </div>
                  )}
                </div>

                {/* ── Channel Switcher Buttons from DB ── */}
                <div
                  style={{
                    padding: "10px 14px",
                    background: "rgba(9, 14, 26, 0.95)",
                    borderTop: "1px solid rgba(255, 255, 255, 0.06)",
                    borderBottom: "1px solid rgba(255, 255, 255, 0.06)",
                    display: "grid",
                    gridTemplateColumns: `repeat(${Math.max(channels.length, 1)}, 1fr)`,
                    gap: 8,
                  }}
                >
                  {channels.map((ch) => {
                    const isActive = activeChannel?.id === ch.id && !useWebcam;
                    return (
                      <button
                        key={ch.id}
                        onClick={() => {
                          stopWebcam();
                          setActiveChannel(ch);
                        }}
                        style={{
                          padding: "7px 10px",
                          borderRadius: 8,
                          border: `1px solid ${isActive ? "rgba(0, 212, 170, 0.4)" : "rgba(255, 255, 255, 0.08)"}`,
                          background: isActive ? "linear-gradient(135deg, rgba(0, 212, 170, 0.15) 0%, rgba(2, 132, 199, 0.15) 100%)" : "rgba(255, 255, 255, 0.03)",
                          color: isActive ? "#00D4AA" : "#94A3B8",
                          fontSize: 11.5,
                          fontWeight: isActive ? 700 : 500,
                          cursor: "pointer",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          gap: 6,
                          transition: "all 0.15s ease",
                        }}
                      >
                        <span style={{ width: 6, height: 6, borderRadius: "50%", background: ch.status === "ONLINE" ? "#22C55E" : "#EF4444" }} />
                        {ch.code} - {ch.name}
                      </button>
                    );
                  })}
                </div>

                {/* ── Action Toolbar: Zoom, Chụp ảnh, Tạm dừng, Làm mới AI, Webcam toggle ── */}
                <div
                  style={{
                    padding: "9px 14px",
                    background: "rgba(7, 12, 22, 0.95)",
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: 10,
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
                    <button
                      onClick={() => setIsZoomed(!isZoomed)}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 12px",
                        background: isZoomed ? "rgba(56, 189, 248, 0.15)" : "rgba(255, 255, 255, 0.04)",
                        border: `1px solid ${isZoomed ? "rgba(56, 189, 248, 0.4)" : "rgba(255, 255, 255, 0.08)"}`,
                        borderRadius: 6,
                        color: isZoomed ? "#38BDF8" : "#94A3B8",
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      {isZoomed ? "Thu nhỏ" : "Zoom"}
                    </button>

                    <button
                      onClick={handleSnapshot}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 12px",
                        background: "rgba(0, 212, 170, 0.1)",
                        border: "1px solid rgba(0, 212, 170, 0.3)",
                        borderRadius: 6,
                        color: "#00D4AA",
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      Chụp ảnh
                    </button>

                    <button
                      onClick={() => setIsPaused(!isPaused)}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 12px",
                        background: isPaused ? "rgba(245, 158, 11, 0.15)" : "rgba(255, 255, 255, 0.04)",
                        border: `1px solid ${isPaused ? "rgba(245, 158, 11, 0.4)" : "rgba(255, 255, 255, 0.08)"}`,
                        borderRadius: 6,
                        color: isPaused ? "#F59E0B" : "#94A3B8",
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      {isPaused ? "Tiếp tục" : "Tạm dừng"}
                    </button>

                    <button
                      onClick={handleRescanAI}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 12px",
                        background: isScanning ? "rgba(0, 212, 170, 0.2)" : "rgba(255, 255, 255, 0.04)",
                        border: `1px solid ${isScanning ? "rgba(0, 212, 170, 0.4)" : "rgba(255, 255, 255, 0.08)"}`,
                        borderRadius: 6,
                        color: isScanning ? "#00D4AA" : "#94A3B8",
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      {isScanning ? "Đang quét AI..." : "Làm mới AI"}
                    </button>

                    <label
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 12px",
                        background: "rgba(59, 130, 246, 0.14)",
                        border: "1px solid rgba(59, 130, 246, 0.35)",
                        borderRadius: 6,
                        color: "#60A5FA",
                        fontSize: 11,
                        fontWeight: 600,
                        cursor: isScanning ? "not-allowed" : "pointer",
                      }}
                    >
                      <span>📷 Nhận diện Ảnh</span>
                      <input
                        type="file"
                        accept="image/*"
                        disabled={isScanning}
                        onChange={handleImageUploadVerify}
                        style={{ display: "none" }}
                      />
                    </label>

                    <button
                      onClick={useWebcam ? stopWebcam : startWebcam}
                      style={{
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                        padding: "6px 14px",
                        background: useWebcam ? "rgba(239, 68, 68, 0.15)" : "linear-gradient(135deg, rgba(0, 212, 170, 0.2), rgba(56, 189, 248, 0.2))",
                        border: `1px solid ${useWebcam ? "rgba(239, 68, 68, 0.35)" : "rgba(0, 212, 170, 0.4)"}`,
                        borderRadius: 6,
                        color: useWebcam ? "#EF4444" : "#00D4AA",
                        fontSize: 11,
                        fontWeight: 700,
                        cursor: "pointer",
                      }}
                    >
                      {useWebcam ? "Tắt Webcam" : "Dùng Webcam Test"}
                    </button>
                  </div>
                </div>
              </div>

              {/* ── 4 Stat Cards in 1 Row (Real Data from DB) ── */}
              <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12 }}>
                <div style={{ background: "rgba(13, 20, 36, 0.65)", border: "1px solid rgba(255, 255, 255, 0.08)", borderRadius: 12, padding: "12px 14px" }}>
                  <div style={{ fontSize: 10.5, color: "#64748B", fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>
                    TỔNG NHẬN DIỆN (HÔM NAY)
                  </div>
                  <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
                    <span style={{ fontSize: 24, fontWeight: 800, color: "#F8FAFC" }}>{countTotal.toLocaleString("vi-VN")}</span>
                  </div>
                </div>

                <div style={{ background: "rgba(13, 20, 36, 0.65)", border: "1px solid rgba(255, 255, 255, 0.08)", borderRadius: 12, padding: "12px 14px" }}>
                  <div style={{ fontSize: 10.5, color: "#64748B", fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>
                    HỢP LỆ (ĐƯỢC PHÉP)
                  </div>
                  <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
                    <span style={{ fontSize: 24, fontWeight: 800, color: "#38BDF8" }}>{countGranted.toLocaleString("vi-VN")}</span>
                  </div>
                </div>

                <div style={{ background: "rgba(13, 20, 36, 0.65)", border: "1px solid rgba(255, 255, 255, 0.08)", borderRadius: 12, padding: "12px 14px" }}>
                  <div style={{ fontSize: 10.5, color: "#64748B", fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>
                    TỪ CHỐI / NGƯỜI LẠ
                  </div>
                  <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
                    <span style={{ fontSize: 24, fontWeight: 800, color: "#EF4444" }}>{countDenied.toLocaleString("vi-VN")}</span>
                  </div>
                </div>

                <div style={{ background: "rgba(13, 20, 36, 0.65)", border: "1px solid rgba(255, 255, 255, 0.08)", borderRadius: 12, padding: "12px 14px" }}>
                  <div style={{ fontSize: 10.5, color: "#64748B", fontWeight: 600, textTransform: "uppercase", marginBottom: 4 }}>
                    CONFIDENCE TB
                  </div>
                  <div style={{ display: "flex", alignItems: "baseline", gap: 6 }}>
                    <span style={{ fontSize: 24, fontWeight: 800, color: "#00D4AA" }}>{statsData.avgConfidence.toFixed(1)}%</span>
                  </div>
                </div>
              </div>

              {/* ── Bảng Nhật Ký Nhận Diện Gần Đây (Real DB Logs) ── */}
              <div
                style={{
                  background: "rgba(13, 20, 36, 0.65)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  borderRadius: 14,
                  padding: "16px 18px",
                  boxShadow: "0 10px 30px rgba(0, 0, 0, 0.3)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14, flexWrap: "wrap", gap: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#38BDF8" strokeWidth="2.2">
                      <path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />
                      <polyline points="14 2 14 8 20 8" />
                      <line x1="16" y1="13" x2="8" y2="13" />
                      <line x1="16" y1="17" x2="8" y2="17" />
                      <polyline points="10 9 9 9 8 9" />
                    </svg>
                    <h2 style={{ fontSize: 13.5, fontWeight: 800, color: "#F8FAFC", margin: 0 }}>
                      Nhật Ký Nhận Diện Gần Đây (Từ CSDL)
                    </h2>
                  </div>

                  <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                    <div style={{ display: "flex", background: "rgba(255, 255, 255, 0.04)", border: "1px solid rgba(255, 255, 255, 0.08)", borderRadius: 7, padding: 2 }}>
                      {(["all", "granted", "denied"] as const).map((t) => (
                        <button
                          key={t}
                          onClick={() => setLogFilter(t)}
                          style={{
                            padding: "4px 10px",
                            borderRadius: 5,
                            border: "none",
                            fontSize: 11,
                            fontWeight: 600,
                            cursor: "pointer",
                            background: logFilter === t ? "linear-gradient(135deg, #0284C7, #00D4AA)" : "transparent",
                            color: logFilter === t ? "#05131E" : "#94A3B8",
                          }}
                        >
                          {t === "all" ? "Tất cả" : t === "granted" ? "Hợp lệ" : "Từ chối"}
                        </button>
                      ))}
                    </div>

                    <Link
                      href="/access-logs"
                      style={{ fontSize: 11, color: "#00D4AA", textDecoration: "none", fontWeight: 600 }}
                    >
                      Xem tất cả lịch sử →
                    </Link>
                  </div>
                </div>

                {/* Table */}
                <div style={{ width: "100%", overflowX: "auto" }}>
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11.5, textAlign: "left" }}>
                    <thead>
                      <tr style={{ borderBottom: "1px solid rgba(255, 255, 255, 0.06)", color: "#64748B", fontSize: 10, textTransform: "uppercase" }}>
                        <th style={{ padding: "8px 6px" }}>KHUÔN MẶT</th>
                        <th style={{ padding: "8px 6px" }}>NHÂN VIÊN / ĐỐI TƯỢNG</th>
                        <th style={{ padding: "8px 6px" }}>THỜI GIAN</th>
                        <th style={{ padding: "8px 6px" }}>VỊ TRÍ & CỬA</th>
                        <th style={{ padding: "8px 6px" }}>ĐỘ TIN CẬY</th>
                        <th style={{ padding: "8px 6px", textAlign: "right" }}>QUYẾT ĐỊNH</th>
                      </tr>
                    </thead>
                    <tbody>
                      {filteredLogs.map((log) => (
                        <tr
                          key={log.id}
                          style={{
                            borderBottom: "1px solid rgba(255, 255, 255, 0.04)",
                            transition: "background 0.15s ease",
                          }}
                        >
                          <td style={{ padding: "8px 6px" }}>
                            {log.photoUrl ? (
                              <div style={{ position: "relative", width: 32, height: 32, borderRadius: 6, overflow: "hidden", border: "1px solid rgba(0, 212, 170, 0.3)" }}>
                                <Image src={log.photoUrl} alt={log.name} fill style={{ objectFit: "cover" }} />
                              </div>
                            ) : log.isUnknown ? (
                              <div style={{ width: 32, height: 32, borderRadius: 6, background: "rgba(239, 68, 68, 0.15)", border: "1px solid rgba(239, 68, 68, 0.4)", display: "flex", alignItems: "center", justifyContent: "center", color: "#EF4444", fontSize: 13, fontWeight: 800 }}>
                                ?
                              </div>
                            ) : (
                              <div style={{ width: 32, height: 32, borderRadius: 6, background: "rgba(56, 189, 248, 0.15)", border: "1px solid rgba(56, 189, 248, 0.3)", display: "flex", alignItems: "center", justifyContent: "center", color: "#38BDF8", fontSize: 11, fontWeight: 800 }}>
                                {log.name.split(" ").map(n => n[0]).slice(-2).join("")}
                              </div>
                            )}
                          </td>

                          <td style={{ padding: "8px 6px" }}>
                            <div style={{ fontWeight: 700, color: log.isUnknown ? "#EF4444" : "#F8FAFC" }}>{log.name}</div>
                            <div style={{ fontSize: 9.5, color: "#64748B" }}>
                              ID: {log.code} {log.dept && `• ${log.dept}`}
                            </div>
                          </td>

                          <td style={{ padding: "8px 6px", fontFamily: "monospace", color: "#94A3B8" }}>
                            {log.time}
                          </td>

                          <td style={{ padding: "8px 6px", color: "#94A3B8" }}>
                            {log.location}
                          </td>

                          <td style={{ padding: "8px 6px" }}>
                            <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                              <span style={{ fontFamily: "monospace", fontWeight: 700, color: log.status === "GRANTED" ? "#38BDF8" : "#EF4444" }}>
                                {log.confidence.toFixed(1)}%
                              </span>
                              <div style={{ width: 50, height: 4, background: "rgba(255,255,255,0.08)", borderRadius: 2, overflow: "hidden" }}>
                                <div
                                  style={{
                                    height: "100%",
                                    width: `${Math.min(log.confidence, 100)}%`,
                                    background: log.status === "GRANTED" ? "linear-gradient(90deg, #3B82F6, #00D4AA)" : "#EF4444",
                                  }}
                                />
                              </div>
                            </div>
                          </td>

                          <td style={{ padding: "8px 6px", textAlign: "right" }}>
                            <span
                              style={{
                                display: "inline-flex",
                                alignItems: "center",
                                gap: 4,
                                padding: "2px 7px",
                                borderRadius: 4,
                                fontSize: 9.5,
                                fontWeight: 800,
                                background: log.status === "GRANTED" ? "rgba(34, 197, 94, 0.15)" : "rgba(239, 68, 68, 0.15)",
                                border: `1px solid ${log.status === "GRANTED" ? "rgba(34, 197, 94, 0.35)" : "rgba(239, 68, 68, 0.35)"}`,
                                color: log.status === "GRANTED" ? "#22C55E" : "#EF4444",
                                letterSpacing: "0.04em",
                              }}
                            >
                              {log.status === "GRANTED" ? "✔ GRANTED" : "✖ DENIED"}
                            </span>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>

            {/* ═══════════════════════════════════════════════════════════════════ */}
            {/* ── RIGHT COLUMN: Live Result, Door Relay, AI Engine, Events ──      */}
            {/* ═══════════════════════════════════════════════════════════════════ */}
            <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
              {/* ── Box 1: Kết Quả Nhận Diện Vừa Xử Lý (Real Result from CSDL) ── */}
              <div
                style={{
                  background: "rgba(13, 20, 36, 0.65)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  borderRadius: 14,
                  padding: "16px",
                  boxShadow: "0 10px 30px rgba(0, 0, 0, 0.3)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                    <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#38BDF8" strokeWidth="2.2">
                      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
                    </svg>
                    <h2 style={{ fontSize: 13, fontWeight: 800, color: "#F8FAFC", margin: 0 }}>
                      Kết Quả Nhận Diện Vừa Xử Lý
                    </h2>
                  </div>
                  <span
                    style={{
                      fontSize: 9.5,
                      fontWeight: 700,
                      color: "#38BDF8",
                      background: "rgba(56, 189, 248, 0.12)",
                      border: "1px solid rgba(56, 189, 248, 0.3)",
                      padding: "2px 7px",
                      borderRadius: 10,
                    }}
                  >
                    • REAL-TIME
                  </span>
                </div>

                {/* 2 Comparison Photos */}
                <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12, marginBottom: 14 }}>
                  <div>
                    <div style={{ fontSize: 10, color: "#64748B", fontWeight: 700, marginBottom: 4 }}>LIVE CAPTURE</div>
                    <div
                      style={{
                        position: "relative",
                        aspectRatio: "1/1",
                        borderRadius: 8,
                        overflow: "hidden",
                        border: `2px solid ${latestLog?.status === "DENIED" || latestLog?.isUnknown ? "rgba(239, 68, 68, 0.5)" : "rgba(0, 212, 170, 0.5)"}`,
                        background: "radial-gradient(circle at center, #0E2238 0%, #060D1A 100%)",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                    >
                      <div
                        style={{
                          width: 52,
                          height: 52,
                          borderRadius: "50%",
                          background: latestLog?.status === "DENIED" || latestLog?.isUnknown ? "linear-gradient(135deg, #EF4444, #B91C1C)" : "linear-gradient(135deg, #00D4AA, #0284C7)",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          color: "#FFFFFF",
                          fontSize: 18,
                          fontWeight: 800,
                        }}
                      >
                        {latestLog?.isUnknown ? "?" : latestLog?.name.split(" ").map(n => n[0]).slice(-2).join("") || "AI"}
                      </div>
                      <div
                        style={{
                          position: "absolute",
                          bottom: 4,
                          left: 4,
                          background: "rgba(0,0,0,0.75)",
                          padding: "1px 5px",
                          borderRadius: 3,
                          fontSize: 8.5,
                          fontFamily: "monospace",
                          color: "#38BDF8",
                        }}
                      >
                        {latestLog?.time || "14:25:00"}
                      </div>
                    </div>
                  </div>

                  <div>
                    <div style={{ fontSize: 10, color: "#64748B", fontWeight: 700, marginBottom: 4 }}>HỒ SƠ GỐC CSDL</div>
                    <div
                      style={{
                        position: "relative",
                        aspectRatio: "1/1",
                        borderRadius: 8,
                        overflow: "hidden",
                        border: `2px solid ${latestLog?.isUnknown ? "rgba(239, 68, 68, 0.3)" : "rgba(56, 189, 248, 0.4)"}`,
                        background: "radial-gradient(circle at center, #101F33 0%, #060D1A 100%)",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                    >
                      <div
                        style={{
                          width: 52,
                          height: 52,
                          borderRadius: "50%",
                          background: latestLog?.isUnknown ? "rgba(239, 68, 68, 0.2)" : "linear-gradient(135deg, #3B82F6, #1D4ED8)",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          color: latestLog?.isUnknown ? "#EF4444" : "#FFFFFF",
                          fontSize: 18,
                          fontWeight: 800,
                        }}
                      >
                        {latestLog?.isUnknown ? "?" : latestLog?.name.split(" ").map(n => n[0]).slice(-2).join("") || "ID"}
                      </div>
                      <div
                        style={{
                          position: "absolute",
                          bottom: 4,
                          right: 4,
                          background: latestLog?.isUnknown ? "rgba(239, 68, 68, 0.75)" : "rgba(2, 132, 199, 0.85)",
                          padding: "1px 5px",
                          borderRadius: 3,
                          fontSize: 8.5,
                          fontWeight: 800,
                          color: "#FFFFFF",
                        }}
                      >
                        {latestLog?.isUnknown ? "CHƯA ĐĂNG KÝ" : "MASTER ID"}
                      </div>
                    </div>
                  </div>
                </div>

                {/* Big Status Banner */}
                <div
                  style={{
                    background: latestLog?.status === "DENIED" || latestLog?.isUnknown ? "rgba(239, 68, 68, 0.12)" : "rgba(34, 197, 94, 0.12)",
                    border: `1px solid ${latestLog?.status === "DENIED" || latestLog?.isUnknown ? "rgba(239, 68, 68, 0.35)" : "rgba(34, 197, 94, 0.35)"}`,
                    borderRadius: 8,
                    padding: "10px 12px",
                    display: "flex",
                    alignItems: "center",
                    gap: 10,
                    marginBottom: 14,
                  }}
                >
                  <div
                    style={{
                      width: 28,
                      height: 28,
                      borderRadius: "50%",
                      background: latestLog?.status === "DENIED" || latestLog?.isUnknown ? "#EF4444" : "#22C55E",
                      color: "#FFFFFF",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      flexShrink: 0,
                    }}
                  >
                    {latestLog?.status === "DENIED" || latestLog?.isUnknown ? (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3">
                        <line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" />
                      </svg>
                    ) : (
                      <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3">
                        <polyline points="20 6 9 17 4 12" />
                      </svg>
                    )}
                  </div>
                  <div>
                    <div style={{ fontSize: 12, fontWeight: 800, color: latestLog?.status === "DENIED" || latestLog?.isUnknown ? "#EF4444" : "#22C55E", letterSpacing: "0.02em" }}>
                      {latestLog?.status === "DENIED" || latestLog?.isUnknown ? "TỪ CHỐI TRUY CẬP (ACCESS DENIED)" : "ĐÃ CẤP QUYỀN VÀO CỬA (GRANTED)"}
                    </div>
                    <div style={{ fontSize: 10, color: "#94A3B8" }}>
                      {latestLog?.isUnknown
                        ? "KHÔNG TÌM THẤY TRONG CSDL HOẶC CHƯA ĐĂNG KÝ"
                        : latestLog?.status === "DENIED"
                        ? "SAI QUYỀN TRUY CẬP HOẶC NGOÀI GIỜ"
                        : "XÁC THỰC THÀNH CÔNG • CSDL KHỚP"}
                    </div>
                  </div>
                </div>

                {/* Profile Details List */}
                <div style={{ display: "flex", flexDirection: "column", gap: 7, fontSize: 11.5, marginBottom: 14 }}>
                  <div style={{ display: "flex", justifyContent: "space-between", borderBottom: "1px solid rgba(255,255,255,0.04)", paddingBottom: 5 }}>
                    <span style={{ color: "#64748B" }}>Họ và tên:</span>
                    <strong style={{ color: latestLog?.isUnknown ? "#EF4444" : "#F8FAFC" }}>{latestLog?.name || "Đang chờ nhận diện"}</strong>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between", borderBottom: "1px solid rgba(255,255,255,0.04)", paddingBottom: 5 }}>
                    <span style={{ color: "#64748B" }}>Mã nhân viên:</span>
                    <span style={{ color: latestLog?.isUnknown ? "#EF4444" : "#38BDF8", fontWeight: 700, fontFamily: "monospace" }}>{latestLog?.code || "--"}</span>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between", borderBottom: "1px solid rgba(255,255,255,0.04)", paddingBottom: 5 }}>
                    <span style={{ color: "#64748B" }}>Phòng ban:</span>
                    <span style={{ color: "#E2E8F0" }}>{latestLog?.dept || "Khách"}</span>
                  </div>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <span style={{ color: "#64748B" }}>Cổng truy cập:</span>
                    <span style={{ color: "#E2E8F0" }}>{latestLog?.location || `${activeDoor?.name || "Cửa chính"}`}</span>
                  </div>
                </div>

                {/* Algorithm Accuracy Gauge */}
                <div
                  style={{
                    background: "rgba(255, 255, 255, 0.03)",
                    border: "1px solid rgba(255, 255, 255, 0.06)",
                    borderRadius: 8,
                    padding: "10px 12px",
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline", marginBottom: 4 }}>
                    <span style={{ fontSize: 10, color: "#64748B", fontWeight: 700, textTransform: "uppercase" }}>
                      ĐỘ KHỚP THUẬT TOÁN:
                    </span>
                    <span style={{ fontSize: 18, fontWeight: 800, color: latestLog?.status === "DENIED" || latestLog?.isUnknown ? "#EF4444" : "#38BDF8", fontFamily: "monospace" }}>
                      {latestLog?.confidence ? `${latestLog.confidence.toFixed(1)}%` : "--"}
                    </span>
                  </div>
                  <div style={{ fontSize: 9.5, color: "#64748B", lineHeight: 1.5, fontFamily: "monospace" }}>
                    Threshold: {threshold.toFixed(2)} | Model: {selectedModel.split(" ")[0]} | Anti-spoofing: {livenessCheck ? `Active (${livenessScore.toFixed(2)})` : "Off"}
                  </div>
                </div>
              </div>

              {/* ── Box 2: Trạng Thái Thiết Bị Cửa (Relay 01 - Real DB Doors) ── */}
              <div
                style={{
                  background: "rgba(13, 20, 36, 0.65)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  borderRadius: 14,
                  padding: "14px 16px",
                  boxShadow: "0 10px 30px rgba(0, 0, 0, 0.3)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 10 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#38BDF8" strokeWidth="2.2">
                      <path d="M3 3h6v18H3z" /><path d="M9 3h6l3 3v12l-3 3H9" /><circle cx="16" cy="12" r="1" fill="currentColor" />
                    </svg>
                    <h2 style={{ fontSize: 12.5, fontWeight: 800, color: "#F8FAFC", margin: 0 }}>
                      Trạng Thái Thiết Bị Cửa ({activeDoor?.name || "Cửa chính"})
                    </h2>
                  </div>
                  <span style={{ fontSize: 10, fontWeight: 700, color: "#38BDF8", background: "rgba(56, 189, 248, 0.12)", border: "1px solid rgba(56, 189, 248, 0.3)", padding: "1px 6px", borderRadius: 4 }}>
                    RELAY 01
                  </span>
                </div>

                {/* Status Box */}
                <div style={{ textAlign: "center", padding: "6px 0 10px" }}>
                  <div
                    style={{
                      width: 52,
                      height: 52,
                      borderRadius: "50%",
                      background: doorOpen ? "rgba(56, 189, 248, 0.15)" : "rgba(0, 212, 170, 0.1)",
                      border: `2px solid ${doorOpen ? "rgba(56, 189, 248, 0.4)" : "rgba(0, 212, 170, 0.4)"}`,
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      margin: "0 auto 8px",
                      color: doorOpen ? "#38BDF8" : "#00D4AA",
                      boxShadow: doorOpen ? "0 0 20px rgba(56, 189, 248, 0.3)" : "none",
                    }}
                  >
                    {doorOpen ? (
                      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                        <rect x="3" y="11" width="18" height="11" rx="2" /><path d="M7 11V7a5 5 0 0 1 9.9-1" />
                      </svg>
                    ) : (
                      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                        <rect x="3" y="11" width="18" height="11" rx="2" /><path d="M7 11V7a5 5 0 0 1 10 0v4" />
                      </svg>
                    )}
                  </div>
                  <div style={{ fontSize: 13, fontWeight: 800, color: doorOpen ? "#38BDF8" : "#00D4AA", letterSpacing: "0.04em", marginBottom: 2 }}>
                    {doorOpen ? "CỬA ĐÃ MỞ (UNLOCKED)" : "CỬA ĐANG KHÓA (LOCKED)"}
                  </div>
                  <div style={{ fontSize: 10.5, color: "#94A3B8", marginBottom: 4 }}>
                    {doorOpen ? (holdOpen ? "Trạng thái: Giữ mở liên tục" : `Tự động đóng lại trong: 00:0${doorSeconds}s`) : "Trạng thái: An toàn (Fail-Safe)"}
                  </div>
                  <div style={{ fontSize: 9.5, color: "#64748B" }}>
                    Điều khiển rơ-le DB: {activeDoor?.id ? `Door ID: ${activeDoor.id}` : "Chưa kết nối"}
                  </div>
                </div>

                {/* Control buttons */}
                <div style={{ display: "flex", gap: 8 }}>
                  <button
                    onClick={doorOpen ? handleHoldOpenToggle : handleManualOpenDoor}
                    style={{
                      flex: 1,
                      padding: "8px 0",
                      background: doorOpen ? "rgba(56, 189, 248, 0.2)" : "rgba(0, 212, 170, 0.15)",
                      border: `1px solid ${doorOpen ? "rgba(56, 189, 248, 0.4)" : "rgba(0, 212, 170, 0.4)"}`,
                      borderRadius: 7,
                      color: doorOpen ? "#38BDF8" : "#00D4AA",
                      fontSize: 11,
                      fontWeight: 700,
                      cursor: "pointer",
                    }}
                  >
                    {doorOpen ? "🔓 Đang mở cửa" : "🔓 Mở cửa (10s)"}
                  </button>
                  <button
                    onClick={handleEmergencyClose}
                    style={{
                      flex: 1,
                      padding: "8px 0",
                      background: "rgba(239, 68, 68, 0.85)",
                      border: "none",
                      borderRadius: 7,
                      color: "#FFFFFF",
                      fontSize: 11,
                      fontWeight: 700,
                      cursor: "pointer",
                    }}
                  >
                    🔒 Khóa cửa khẩn cấp
                  </button>
                </div>
              </div>

              {/* ── Box 3: Chu trình xử lý AI Engine ── */}
              <div
                style={{
                  background: "rgba(13, 20, 36, 0.65)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  borderRadius: 14,
                  padding: "14px 16px",
                  boxShadow: "0 10px 30px rgba(0, 0, 0, 0.3)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 12 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#00D4AA" strokeWidth="2.2">
                      <circle cx="12" cy="12" r="3" />
                      <path d="M12 2v3m0 14v3m10-10h-3M5 12H2m15.07-7.07l-2.12 2.12M7.05 16.95l-2.12 2.12m14.14 0l-2.12-2.12M7.05 7.05L4.93 4.93" />
                    </svg>
                    <h2 style={{ fontSize: 12.5, fontWeight: 800, color: "#F8FAFC", margin: 0 }}>
                      Chu trình xử lý AI Engine
                    </h2>
                  </div>
                  <span style={{ fontSize: 10, color: "#64748B", fontFamily: "monospace" }}>
                    OpenCV v4.8 • PostgreSQL Vector
                  </span>
                </div>

                <div style={{ display: "flex", flexDirection: "column", gap: 6, fontSize: 11 }}>
                  {[
                    { step: "1. Camera Stream Acquisition", val: "1080p @ 30 FPS", color: "#38BDF8" },
                    { step: "2. Face Detection & Mesh", val: "478 Landmarks", color: "#00D4AA" },
                    { step: "3. 3D Depth & Liveness Check", val: "Anti-Spoofing PASS", color: "#38BDF8" },
                    { step: "4. Multi-Frame Confirmation", val: "3-5 Frames Window", color: "#A855F7" },
                    { step: "5. Cosine Similarity vs CSDL", val: "Threshold >= 0.60", color: "#22C55E" },
                  ].map((p) => (
                    <div
                      key={p.step}
                      style={{
                        display: "flex",
                        justifyContent: "space-between",
                        padding: "6px 9px",
                        background: "rgba(255, 255, 255, 0.02)",
                        border: "1px solid rgba(255, 255, 255, 0.04)",
                        borderRadius: 6,
                      }}
                    >
                      <span style={{ color: "#94A3B8" }}>{p.step}</span>
                      <span style={{ fontWeight: 700, color: p.color, fontFamily: "monospace" }}>{p.val}</span>
                    </div>
                  ))}
                </div>
              </div>

              {/* ── Box 4: Dòng Sự Kiện Thời Gian Thực (Stream Live) ── */}
              <div
                style={{
                  background: "rgba(13, 20, 36, 0.65)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  borderRadius: 14,
                  padding: "14px 16px",
                  boxShadow: "0 10px 30px rgba(0, 0, 0, 0.3)",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 12 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 7 }}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#38BDF8" strokeWidth="2.2">
                      <polygon points="13 2 3 14 12 14 11 22 21 10 12 10 13 2" />
                    </svg>
                    <h2 style={{ fontSize: 12.5, fontWeight: 800, color: "#F8FAFC", margin: 0 }}>
                      Dòng Sự Kiện Thời Gian Thực
                    </h2>
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: 5, fontSize: 10, color: "#22C55E", fontWeight: 700 }}>
                    <span style={{ width: 5, height: 5, borderRadius: "50%", background: "#22C55E", animation: "blink 1.2s infinite" }} />
                    Stream Live
                  </div>
                </div>

                <div style={{ display: "flex", flexDirection: "column", gap: 9 }}>
                  {events.map((ev) => (
                    <div
                      key={ev.id}
                      style={{
                        display: "flex",
                        gap: 10,
                        alignItems: "flex-start",
                        paddingBottom: 8,
                        borderBottom: "1px solid rgba(255,255,255,0.04)",
                      }}
                    >
                      <span
                        style={{
                          width: 7,
                          height: 7,
                          borderRadius: "50%",
                          background: ev.status === "granted" ? "#00D4AA" : "#EF4444",
                          boxShadow: `0 0 6px ${ev.status === "granted" ? "#00D4AA" : "#EF4444"}`,
                          marginTop: 4,
                          flexShrink: 0,
                        }}
                      />
                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "baseline" }}>
                          <span style={{ fontSize: 11.5, fontWeight: 700, color: "#F8FAFC" }}>{ev.name}</span>
                          <span style={{ fontSize: 10, color: "#64748B", fontFamily: "monospace" }}>{ev.time}</span>
                        </div>
                        <div style={{ fontSize: 10.5, color: ev.status === "granted" ? "#94A3B8" : "#EF4444", marginTop: 2 }}>
                          {ev.desc}
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          </div>
        </main>
      </div>

      {/* ─────────────────────────────────────────────────────────────────── */}
      {/* 3. Modal: Cấu Hình Nhận Diện (Settings)                             */}
      {/* ─────────────────────────────────────────────────────────────────── */}
      {settingsOpen && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0, 0, 0, 0.8)",
            backdropFilter: "blur(8px)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            zIndex: 100,
            padding: 20,
          }}
        >
          <div
            style={{
              background: "#0E1729",
              border: "1px solid rgba(0, 212, 170, 0.3)",
              borderRadius: 14,
              maxWidth: 520,
              width: "100%",
              overflow: "hidden",
              boxShadow: "0 20px 50px rgba(0,0,0,0.8)",
            }}
          >
            <div
              style={{
                padding: "14px 18px",
                borderBottom: "1px solid rgba(255,255,255,0.08)",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#00D4AA" strokeWidth="2.2">
                  <circle cx="12" cy="12" r="3" />
                  <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
                </svg>
                <span style={{ fontSize: 13, fontWeight: 700, color: "#F8FAFC" }}>
                  Cấu Hình Nhận Diện AI (Lưu vào CSDL)
                </span>
              </div>
              <button
                onClick={() => setSettingsOpen(false)}
                style={{ background: "none", border: "none", color: "#94A3B8", cursor: "pointer" }}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              </button>
            </div>

            <div style={{ padding: "16px 18px", display: "flex", flexDirection: "column", gap: 14 }}>
              <div>
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 12, marginBottom: 6 }}>
                  <span style={{ color: "#E2E8F0", fontWeight: 600 }}>Ngưỡng nhận diện (Face Threshold)</span>
                  <strong style={{ color: "#00D4AA", fontFamily: "monospace" }}>{threshold.toFixed(2)}</strong>
                </div>
                <input
                  type="range"
                  min="0.40"
                  max="0.90"
                  step="0.05"
                  value={threshold}
                  onChange={(e) => setThreshold(parseFloat(e.target.value))}
                  style={{ width: "100%", accentColor: "#00D4AA" }}
                />
                <div style={{ display: "flex", justifyContent: "space-between", fontSize: 10, color: "#64748B", marginTop: 2 }}>
                  <span>0.40 (Dễ)</span>
                  <span>0.60 (Khuyên dùng)</span>
                  <span>0.90 (Nghiêm ngặt)</span>
                </div>
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, color: "#E2E8F0", fontWeight: 600, marginBottom: 6 }}>
                  Mô hình nhận diện khuôn mặt (Face Model)
                </label>
                <select
                  value={selectedModel}
                  onChange={(e) => setSelectedModel(e.target.value)}
                  style={{
                    width: "100%",
                    padding: "8px 10px",
                    background: "rgba(255, 255, 255, 0.05)",
                    border: "1px solid rgba(255, 255, 255, 0.12)",
                    borderRadius: 6,
                    color: "#F8FAFC",
                    fontSize: 12,
                    outline: "none",
                  }}
                >
                  <option value="dlib_face_recognition_resnet_v1 (512D)">dlib ResNet-34 512D (Độ chính xác 99.38%)</option>
                  <option value="facenet_128D">FaceNet 128D Vector (Tối ưu tốc độ)</option>
                  <option value="mobile_facenet">MobileFaceNet Edge (Siêu nhẹ)</option>
                </select>
              </div>

              <div>
                <label style={{ display: "block", fontSize: 12, color: "#E2E8F0", fontWeight: 600, marginBottom: 6 }}>
                  Thuật toán phát hiện khuôn mặt (Face Detector)
                </label>
                <select
                  value={selectedDetector}
                  onChange={(e) => setSelectedDetector(e.target.value)}
                  style={{
                    width: "100%",
                    padding: "8px 10px",
                    background: "rgba(255, 255, 255, 0.05)",
                    border: "1px solid rgba(255, 255, 255, 0.12)",
                    borderRadius: 6,
                    color: "#F8FAFC",
                    fontSize: 12,
                    outline: "none",
                  }}
                >
                  <option value="OpenCV dlib 68-landmarks">OpenCV dlib 68-landmarks</option>
                  <option value="CNN MMOD Detector">CNN / MMOD GPU Accelerated Detector</option>
                  <option value="MediaPipe 478 Mesh">MediaPipe 478 3D Mesh</option>
                </select>
              </div>

              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", paddingTop: 4 }}>
                <div>
                  <div style={{ fontSize: 12, fontWeight: 600, color: "#E2E8F0" }}>Chống giả mạo (Anti-spoofing / Liveness)</div>
                  <div style={{ fontSize: 10.5, color: "#64748B" }}>Phát hiện ảnh chụp từ điện thoại, video phát lại</div>
                </div>
                <button
                  onClick={() => setLivenessCheck(!livenessCheck)}
                  style={{
                    padding: "4px 10px",
                    borderRadius: 12,
                    border: `1px solid ${livenessCheck ? "rgba(0, 212, 170, 0.4)" : "rgba(255, 255, 255, 0.1)"}`,
                    background: livenessCheck ? "rgba(0, 212, 170, 0.15)" : "rgba(255, 255, 255, 0.05)",
                    color: livenessCheck ? "#00D4AA" : "#64748B",
                    fontSize: 11,
                    fontWeight: 700,
                    cursor: "pointer",
                  }}
                >
                  {livenessCheck ? "Bật (Active)" : "Tắt (Off)"}
                </button>
              </div>
            </div>

            <div style={{ padding: "12px 18px", borderTop: "1px solid rgba(255,255,255,0.08)", display: "flex", justifyContent: "flex-end", gap: 10 }}>
              <button
                onClick={() => setSettingsOpen(false)}
                style={{
                  padding: "7px 16px",
                  background: "rgba(255, 255, 255, 0.05)",
                  border: "1px solid rgba(255, 255, 255, 0.1)",
                  borderRadius: 6,
                  color: "#94A3B8",
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                Hủy bỏ
              </button>
              <button
                onClick={handleSaveSettings}
                style={{
                  padding: "7px 18px",
                  background: "linear-gradient(135deg, #00D4AA 0%, #0284C7 100%)",
                  border: "none",
                  borderRadius: 6,
                  color: "#05131E",
                  fontSize: 12,
                  fontWeight: 700,
                  cursor: "pointer",
                }}
              >
                Lưu cấu hình
              </button>
            </div>
          </div>
        </div>
      )}

      {/* ─────────────────────────────────────────────────────────────────── */}
      {/* 4. Modal: Snapshot Preview & Download                               */}
      {/* ─────────────────────────────────────────────────────────────────── */}
      {snapshotModalUrl && (
        <div
          style={{
            position: "fixed",
            inset: 0,
            background: "rgba(0, 0, 0, 0.8)",
            backdropFilter: "blur(8px)",
            display: "flex",
            alignItems: "center",
            justifyContent: "center",
            zIndex: 100,
            padding: 20,
          }}
        >
          <div
            style={{
              background: "#0E1729",
              border: "1px solid rgba(0, 212, 170, 0.3)",
              borderRadius: 14,
              maxWidth: 680,
              width: "100%",
              overflow: "hidden",
              boxShadow: "0 20px 50px rgba(0,0,0,0.8)",
            }}
          >
            <div
              style={{
                padding: "12px 16px",
                borderBottom: "1px solid rgba(255,255,255,0.08)",
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
              }}
            >
              <span style={{ fontSize: 13, fontWeight: 700, color: "#F8FAFC" }}>
                Ảnh Chụp Snapshot - {activeChannel?.code} ({activeChannel?.name})
              </span>
              <button
                onClick={() => setSnapshotModalUrl(null)}
                style={{ background: "none", border: "none", color: "#94A3B8", cursor: "pointer" }}
              >
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <line x1="18" y1="6" x2="6" y2="18" /><line x1="6" y1="6" x2="18" y2="18" />
                </svg>
              </button>
            </div>

            <div style={{ padding: 14 }}>
              <div style={{ position: "relative", width: "100%", aspectRatio: "16 / 9", borderRadius: 8, overflow: "hidden", border: "1px solid rgba(255,255,255,0.1)" }}>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={snapshotModalUrl} alt="Snapshot Preview" style={{ width: "100%", height: "100%", objectFit: "cover" }} />
              </div>
              <div style={{ fontSize: 10.5, color: "#64748B", marginTop: 8, fontFamily: "monospace" }}>
                Thời gian: {hudTime} | Định dạng: JPEG 1280x720 | Watermark: FaceGate AI Verified
              </div>
            </div>

            <div style={{ padding: "10px 16px", borderTop: "1px solid rgba(255,255,255,0.08)", display: "flex", justifyContent: "flex-end", gap: 10 }}>
              <button
                onClick={() => setSnapshotModalUrl(null)}
                style={{
                  padding: "7px 14px",
                  background: "rgba(255, 255, 255, 0.05)",
                  border: "1px solid rgba(255, 255, 255, 0.1)",
                  borderRadius: 6,
                  color: "#94A3B8",
                  fontSize: 11.5,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                Đóng
              </button>
              <a
                href={snapshotModalUrl}
                download="facegate_recognition_snapshot.jpg"
                style={{
                  padding: "7px 16px",
                  background: "linear-gradient(135deg, #00D4AA 0%, #0284C7 100%)",
                  borderRadius: 6,
                  color: "#05131E",
                  fontSize: 11.5,
                  fontWeight: 700,
                  textDecoration: "none",
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                }}
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                  <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" />
                </svg>
                Tải ảnh về máy
              </a>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
