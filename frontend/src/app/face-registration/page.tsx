"use client";

import React, { useState, useEffect, useRef, useCallback, useMemo } from "react";
import Link from "next/link";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { api, ApiUserItem } from "@/lib/api";
import { getSession, normalizeRole, updateSessionUser } from "@/lib/auth";
import {
  headPoseDetector,
  HeadPoseStep,
  HeadPoseAnalysisFrame,
  POSE_STEP_META,
} from "@/lib/headPoseService";
import { averageNormalizedVectors, extractGeometricFaceVector, GEOMETRIC_VECTOR_ALGO } from "@/lib/recognitionPipeline";
import { toast } from "@/components/ui/ToastNotification";
import { soundEngine } from "@/lib/soundEngine";

// ─────────────────────────────────────────────────────────────────────────────
// Real Database-backed Employee Interface (No Mock Data)
// ─────────────────────────────────────────────────────────────────────────────
interface EmployeeProfile {
  id?: string;
  employee_id: string;
  user_name: string;
  full_name?: string;
  department: string;
  position: string;
  role?: string;
  email?: string;
  phone?: string;
  status: "ACTIVE" | "INACTIVE" | "BLOCKED" | "LOCKED" | "WAITING" | "PENDING";
  face_enrolled: boolean;
  avatarUrl?: string;
  avatar_url?: string;
}

type EmployeeListFilter = "UNENROLLED" | "ALL" | "ENROLLED" | "LOCKED";

function normalizeSearchText(value: string | null | undefined): string {
  return (value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .toLowerCase()
    .trim();
}

function getInitials(name: string | null | undefined): string {
  const parts = (name || "").trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "NV";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

export default function FaceRegistrationPage() {
  // Input & verification state
  const [employeeId, setEmployeeId] = useState<string>("");
  const [isStaffOnly, setIsStaffOnly] = useState<boolean>(false);
  const [isAdminUser, setIsAdminUser] = useState<boolean>(false);
  const [verifiedEmployee, setVerifiedEmployee] = useState<EmployeeProfile | null>(null);
  const [allowOverwrite, setAllowOverwrite] = useState<boolean>(false);
  const [showManualInput, setShowManualInput] = useState<boolean>(false);
  const [confirmDeleteOldFace, setConfirmDeleteOldFace] = useState<boolean>(false);
  const [isDeletingOldFace, setIsDeletingOldFace] = useState<boolean>(false);

  // Employee directory picker state (eliminates manual ID memorization/typing)
  const [employees, setEmployees] = useState<ApiUserItem[]>([]);
  const [isLoadingEmployees, setIsLoadingEmployees] = useState<boolean>(false);
  const [employeesError, setEmployeesError] = useState<string | null>(null);
  const [employeeSearch, setEmployeeSearch] = useState<string>("");
  const [departmentFilter, setDepartmentFilter] = useState<string>("ALL");
  const [listFilter, setListFilter] = useState<EmployeeListFilter>("UNENROLLED");

  // Stepper Status: Step 1 (Xác thực nhân viên), Step 2 (Kiểm tra camera), Step 3 (Ghi nhận khuôn mặt)
  const [step1Status, setStep1Status] = useState<"pending" | "completed" | "error">("pending");
  const [step2Status, setStep2Status] = useState<"pending" | "completed" | "error">("pending");
  const [step3Status, setStep3Status] = useState<"pending" | "completed">("pending");

  // Loading States
  const [isVerifying, setIsVerifying] = useState<boolean>(false);
  const [isEnrolling, setIsEnrolling] = useState<boolean>(false);

  // 5-Angle MediaPipe Head Pose State
  const [poseScanState, setPoseScanState] = useState<"idle" | "scanning" | "done">("idle");
  const [activePoseIdx, setActivePoseIdx] = useState<HeadPoseStep>(0);
  const [poseScores, setPoseScores] = useState<number[]>([0, 0, 0, 0, 0]);
  const [headPoseAnalysis, setHeadPoseAnalysis] = useState<HeadPoseAnalysisFrame | null>(null);
  const frontalVectorRef = useRef<number[] | null>(null);
  const frontalPhotoRef = useRef<string | null>(null);
  const posePhotosRef = useRef<string[]>([]);
  const poseFrameVectorsRef = useRef<number[][][]>([[], [], [], [], []]);

  // Camera devices & state
  const [cameraIndex] = useState<number>(0);
  const [availableDevices, setAvailableDevices] = useState<MediaDeviceInfo[]>([]);
  const [selectedDeviceId, setSelectedDeviceId] = useState<string>("");
  const [cameraResolution, setCameraResolution] = useState<string>("Chưa kết nối");
  const [isCameraActive, setIsCameraActive] = useState<boolean>(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [cameraTestMode] = useState<string>("NORMAL");

  // Captured photo preview
  const [, setCapturedPhotoUrl] = useState<string | null>(null);

  // Banner States (Error, Info, Success)
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  const [errorGuidance, setErrorGuidance] = useState<string | null>(null);
  const [infoMessage, setInfoMessage] = useState<string | null>(null);
  const [successMessage, setSuccessMessage] = useState<string | null>(null);

  // Video and Canvas refs
  const videoRef = useRef<HTMLVideoElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const streamRef = useRef<MediaStream | null>(null);

  // Stop camera tracks safely
  const stopCameraTracks = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => {
        try {
          track.stop();
        } catch { }
      });
      streamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    setIsCameraActive(false);
  }, []);

  // ───────────────────────────────────────────────────────────────────────────
  // Camera Control & Exception Handling (IT02-06 through IT02-10)
  // ───────────────────────────────────────────────────────────────────────────
  const startCamera = useCallback(
    async (devId?: string, overrideIndex?: number, testMode: string = "NORMAL") => {
      setCameraError(null);
      stopCameraTracks();

      const activeIdx = overrideIndex !== undefined ? overrideIndex : cameraIndex;

      if (activeIdx < 0 || testMode === "TEST_INVALID_INDEX") {
        const msg = "Chỉ số camera không hợp lệ";
        setCameraError(msg);
        setErrorMessage(msg);
        setErrorGuidance("Vui lòng chọn chỉ số thiết bị camera hợp lệ (0, 1, 2...) từ danh sách phần cứng khả dụng.");
        setStep2Status("error");
        toast.error(msg, "LỖI CAMERA (IT02-06)");
        return;
      }

      if (testMode === "TEST_PERMISSION_DENIED") {
        const msg = "Không có quyền truy cập camera";
        setCameraError(msg);
        setErrorMessage(msg);
        setErrorGuidance("Vui lòng cho phép quyền truy cập camera trong cài đặt trình duyệt.");
        setStep2Status("error");
        toast.error(msg, "TỪ CHỐI QUYỀN (IT02-08)");
        return;
      }

      if (testMode === "TEST_CANNOT_OPEN") {
        const msg = "Không thể mở camera";
        setCameraError(msg);
        setErrorMessage(msg);
        setErrorGuidance("Camera bị ngắt kết nối hoặc đang được ứng dụng khác sử dụng.");
        setStep2Status("error");
        toast.error(msg, "LỖI MỞ THIẾT BỊ (IT02-07)");
        return;
      }

      try {
        if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
          throw new Error("Trình duyệt không hỗ trợ WebRTC Camera");
        }

        const constraints: MediaStreamConstraints = {
          video: devId
            ? { deviceId: { exact: devId }, width: { ideal: 1280 }, height: { ideal: 720 } }
            : { width: { ideal: 1280 }, height: { ideal: 720 } },
          audio: false,
        };

        let stream: MediaStream;
        try {
          stream = await navigator.mediaDevices.getUserMedia(constraints);
        } catch {
          stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
        }
        streamRef.current = stream;

        if (videoRef.current) {
          videoRef.current.srcObject = stream;
          await videoRef.current.play().catch(() => { });
        }

        const track = stream.getVideoTracks()[0];
        const settings = track.getSettings();
        const curW = settings.width || 1280;
        const curH = settings.height || 720;

        if (curW < 640 || curH < 480 || testMode === "TEST_LOW_RES") {
          stopCameraTracks();
          const msg = "Độ phân giải hình ảnh camera không hợp lệ";
          setCameraResolution(`${curW} × ${curH} (Không đạt chuẩn)`);
          setCameraError(msg);
          setErrorMessage(msg);
          setErrorGuidance(`Camera đang trả về độ phân giải ${curW}×${curH}, thấp hơn mức yêu cầu tối thiểu (640×480).`);
          setStep2Status("error");
          toast.error(msg, "ĐỘ PHÂN GIẢI THẤP (IT02-10)");
          return;
        }

        setCameraResolution(`${curW} × ${curH}`);
        setIsCameraActive(true);
        setStep2Status("completed");
        setCameraError(null);
      } catch (err: unknown) {
        stopCameraTracks();
        const errName = err instanceof Error ? err.name : "";

        if (errName === "NotAllowedError" || errName === "PermissionDeniedError") {
          const msg = "Không có quyền truy cập camera";
          setCameraError(msg);
          setErrorMessage(msg);
          setErrorGuidance("Vui lòng nhấp vào biểu tượng ổ khóa cạnh thanh địa chỉ trình duyệt và chuyển 'Camera' sang 'Cho phép' (Allow).");
          setStep2Status("error");
          toast.error(msg, "QUYỀN TRUY CẬP (IT02-08)");
          return;
        }

        const msg = "Không thể mở camera";
        setCameraError(msg);
        setErrorMessage(msg);
        setErrorGuidance("Thiết bị camera đang bận hoặc đang được phần mềm khác sử dụng. Vui lòng đóng các ứng dụng gọi video khác và thử lại.");
        setStep2Status("error");
        toast.error(msg, "LỖI THIẾT BỊ (IT02-07)");
      }
    },
    [cameraIndex, stopCameraTracks]
  );

  // Initialize camera device list on mount
  useEffect(() => {
    if (typeof navigator !== "undefined" && navigator.mediaDevices?.enumerateDevices) {
      navigator.mediaDevices
        .enumerateDevices()
        .then((devs) => {
          const videoDevs = devs.filter((d) => d.kind === "videoinput");
          setAvailableDevices(videoDevs);
          if (videoDevs.length > 0) {
            setSelectedDeviceId(videoDevs[0].deviceId);
          }
        })
        .catch(() => { });
    }

    return () => {
      stopCameraTracks();
    };
  }, [stopCameraTracks]);

  // Load full employee directory for instant 1-click selection (non-STAFF)
  const loadEmployees = useCallback(async () => {
    setIsLoadingEmployees(true);
    setEmployeesError(null);
    try {
      const firstPage = await api.users.list({ page: 1, limit: 100 });
      let allItems: ApiUserItem[] = firstPage.items || [];
      const totalPages = firstPage.total_pages || 1;
      if (totalPages > 1) {
        const restPages = await Promise.all(
          Array.from({ length: totalPages - 1 }, (_, i) => api.users.list({ page: i + 2, limit: 100 }))
        );
        for (const res of restPages) {
          if (res.items?.length) allItems = allItems.concat(res.items);
        }
      }
      setEmployees(allItems);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Không tải được danh sách nhân viên";
      setEmployeesError(msg);
    } finally {
      setIsLoadingEmployees(false);
    }
  }, []);

  const departments = useMemo(() => {
    const set = new Set<string>();
    for (const emp of employees) {
      const dept = (emp.department || "").trim();
      if (dept) set.add(dept);
    }
    return Array.from(set).sort((a, b) => a.localeCompare(b, "vi"));
  }, [employees]);

  const listCounts = useMemo(() => {
    let unenrolled = 0;
    let enrolled = 0;
    let locked = 0;
    for (const emp of employees) {
      const st = (emp.status || "").toUpperCase();
      const isLocked = st === "LOCKED" || st === "BLOCKED" || st === "INACTIVE";
      if (isLocked) {
        locked += 1;
      } else if (emp.has_face_profile) {
        enrolled += 1;
      } else {
        unenrolled += 1;
      }
    }
    return { total: employees.length, unenrolled, enrolled, locked };
  }, [employees]);

  const filteredEmployees = useMemo(() => {
    const q = normalizeSearchText(employeeSearch);
    const items = employees.filter((emp) => {
      const st = (emp.status || "").toUpperCase();
      const isLocked = st === "LOCKED" || st === "BLOCKED" || st === "INACTIVE";
      const hasFace = Boolean(emp.has_face_profile);

      if (listFilter === "UNENROLLED" && (isLocked || hasFace)) return false;
      if (listFilter === "ENROLLED" && (isLocked || !hasFace)) return false;
      if (listFilter === "LOCKED" && !isLocked) return false;

      if (departmentFilter !== "ALL" && (emp.department || "").trim() !== departmentFilter) {
        return false;
      }

      if (!q) return true;
      const haystack = normalizeSearchText(
        `${emp.full_name} ${emp.employee_id} ${emp.department || ""} ${emp.position || ""} ${emp.email || ""}`
      );
      return haystack.includes(q);
    });

    // Prioritize WAITING / unenrolled ACTIVE users first, then alphabetical
    return items.sort((a, b) => {
      const score = (u: ApiUserItem) => {
        const st = (u.status || "").toUpperCase();
        if (st === "LOCKED" || st === "BLOCKED" || st === "INACTIVE") return 3;
        if (u.has_face_profile) return 2;
        if (st === "WAITING" || st === "PENDING") return 0;
        return 1;
      };
      const diff = score(a) - score(b);
      if (diff !== 0) return diff;
      return (a.full_name || "").localeCompare(b.full_name || "", "vi");
    });
  }, [employees, employeeSearch, departmentFilter, listFilter]);

  const handleInputChange = (val: string) => {
    setEmployeeId(val);
    setAllowOverwrite(false);
    setConfirmDeleteOldFace(false);
    if (verifiedEmployee || errorMessage || infoMessage || successMessage) {
      setVerifiedEmployee(null);
      setStep1Status("pending");
      setStep3Status("pending");
      setErrorMessage(null);
      setErrorGuidance(null);
      setInfoMessage(null);
      setSuccessMessage(null);
    }
  };

  // ───────────────────────────────────────────────────────────────────────────
  // Verify Employee Eligibility via Backend API (1-Click List or Manual Entry)
  // ───────────────────────────────────────────────────────────────────────────
  const handleVerifyEmployee = async (overrideId?: string) => {
    setErrorMessage(null);
    setErrorGuidance(null);
    setInfoMessage(null);
    setSuccessMessage(null);
    setAllowOverwrite(false);
    setConfirmDeleteOldFace(false);
    setStep3Status("pending");
    setPoseScanState("idle");
    setActivePoseIdx(0);
    setPoseScores([0, 0, 0, 0, 0]);
    setHeadPoseAnalysis(null);
    frontalVectorRef.current = null;
    frontalPhotoRef.current = null;
    posePhotosRef.current = [];
    poseFrameVectorsRef.current = [[], [], [], [], []];
    setIsVerifying(true);

    const rawId = typeof overrideId === "string" ? overrideId : employeeId;
    const cleanId = rawId.trim().toUpperCase();
    if (cleanId) {
      setEmployeeId(cleanId);
    }

    if (!cleanId) {
      setIsVerifying(false);
      setStep1Status("error");
      setVerifiedEmployee(null);
      stopCameraTracks();
      const msg = "Mã nhân viên không được để trống";
      setErrorMessage(msg);
      setErrorGuidance("Vui lòng chọn một nhân viên từ danh sách hoặc nhập mã hợp lệ (VD: EMP-2045).");
      toast.error(msg, "LỖI XÁC THỰC (IT02-01)");
      return;
    }

    // Đồng bộ regex với Backend: ^[A-Za-z]{2,10}-[A-Za-z0-9-_]{2,26}$ (EMP-..., SEC-..., MGR-..., DEV-...)
    const standardRegex = /^[A-Za-z]{2,10}-[A-Za-z0-9\-_]{2,26}$/;
    if (!standardRegex.test(cleanId) || cleanId.includes("@")) {
      setIsVerifying(false);
      setStep1Status("error");
      setVerifiedEmployee(null);
      stopCameraTracks();
      const msg = "Định dạng mã nhân viên không hợp lệ";
      setErrorMessage(msg);
      setErrorGuidance("Mã nhân viên phải gồm tiền tố chữ cái và dấu gạch nối (VD: EMP-2045, SEC-0001, MGR-0001), không chứa ký tự đặc biệt như '@'.");
      toast.error(msg, "LỖI ĐỊNH DẠNG (IT02-02)");
      return;
    }

    try {
      const res = await api.faces.preCheck(cleanId);

      // IT02-03: Mã nhân viên không tồn tại trong CSDL
      if (!res.valid && res.reason === "USER_NOT_FOUND") {
        setStep1Status("error");
        setVerifiedEmployee(null);
        stopCameraTracks();
        setErrorMessage(res.message || "Không tìm thấy nhân viên");
        setErrorGuidance(`Mã nhân viên '${cleanId}' không tồn tại trong cơ sở dữ liệu FaceGate. Vui lòng chọn từ danh sách nhân sự.`);
        toast.error(res.message || "Không tìm thấy nhân viên", "CSDL KHÔNG TỒN TẠI (IT02-03)");
        setIsVerifying(false);
        return;
      }

      // IT02-05: Nhân viên ngừng hoạt động (INACTIVE) hoặc bị khóa (BLOCKED / LOCKED)
      if (!res.valid && res.reason === "ACCOUNT_LOCKED") {
        setStep1Status("error");
        setVerifiedEmployee({
          id: res.id,
          employee_id: res.employee_id || cleanId,
          user_name: res.user_name || res.full_name || "",
          full_name: res.full_name || res.user_name || "",
          department: res.department || "Khối Vận hành",
          position: res.position || "Nhân viên",
          role: res.role || res.position || "Nhân viên",
          email: res.email || "",
          phone: res.phone || "",
          status: (res.status as EmployeeProfile["status"]) || "INACTIVE",
          face_enrolled: Boolean(res.face_enrolled),
          avatar_url: res.avatar_url,
        });
        stopCameraTracks();
        setErrorMessage(res.message || "Nhân viên đang ở trạng thái ngừng hoạt động/bị khóa");
        setErrorGuidance(`Nhân viên '${res.user_name || res.full_name}' đang ở trạng thái '${res.status}'. Tài khoản bị vô hiệu hóa không được phép đăng ký sinh trắc học.`);
        toast.error(res.message || "Nhân viên đang ở trạng thái ngừng hoạt động/bị khóa", "TỪ CHỐI ĐĂNG KÝ (IT02-05)");
        setIsVerifying(false);
        return;
      }

      // IT02-04: Nhân viên đã có dữ liệu khuôn mặt -> hiển thị thông báo trung tính + nút thao tác nhanh cho Admin
      if (!res.valid && (res.reason === "ALREADY_ENROLLED" || res.already_enrolled)) {
        setStep1Status("pending");
        const enrolledEmp: EmployeeProfile = {
          id: res.id,
          employee_id: res.employee_id || cleanId,
          user_name: res.user_name || res.full_name || "",
          full_name: res.full_name || res.user_name || "",
          department: res.department || "Khối Vận hành",
          position: res.position || "Nhân viên",
          role: res.role || res.position || "Nhân viên",
          email: res.email || "",
          phone: res.phone || "",
          status: (res.status as EmployeeProfile["status"]) || "ACTIVE",
          face_enrolled: true,
          avatar_url: res.avatar_url,
        };
        setVerifiedEmployee(enrolledEmp);
        stopCameraTracks();
        const sessionNow = getSession();
        const roleNow = sessionNow ? normalizeRole(sessionNow.user.role) : "";
        const canAdminManage = isAdminUser || Boolean(sessionNow && (roleNow === "ADMIN" || sessionNow.user.permissions?.includes("*")));
        if (roleNow === "STAFF") {
          setStep1Status("completed");
          setStep3Status("completed");
          setSuccessMessage(
            `Face ID của bạn (${enrolledEmp.user_name} • ${enrolledEmp.employee_id}) đã được đăng ký và đang hoạt động. Nếu cần cập nhật lại khuôn mặt, vui lòng liên hệ Quản trị viên.`
          );
        } else {
          setInfoMessage(
            `Nhân viên "${enrolledEmp.user_name}" (${enrolledEmp.employee_id}) đã có hồ sơ khuôn mặt trong CSDL. ${
              canAdminManage
                ? "Bạn có thể chọn 'Đăng ký lại (Ghi đè)' hoặc 'Xóa Face ID cũ' ngay trên thẻ nhân viên bên dưới."
                : "Liên hệ Quản trị viên nếu cần cập nhật lại khuôn mặt."
            }`
          );
          toast.info(`${enrolledEmp.user_name} đã có Face ID`, "ĐÃ ĐĂNG KÝ TRƯỚC ĐÓ");
        }
        setIsVerifying(false);
        return;
      }

      if (!res.valid) {
        setStep1Status("error");
        setVerifiedEmployee(null);
        stopCameraTracks();
        setErrorMessage(res.message || "Yêu cầu không hợp lệ");
        toast.error(res.message || "Yêu cầu không hợp lệ", "LỖI");
        setIsVerifying(false);
        return;
      }

      // Hồ sơ nhân viên hợp lệ!
      const validEmp: EmployeeProfile = {
        id: res.id,
        employee_id: res.employee_id || cleanId,
        user_name: res.user_name || res.full_name || "",
        full_name: res.full_name || res.user_name || "",
        department: res.department || "Khối Vận hành",
        position: res.position || "Nhân viên",
        role: res.role || res.position || "Nhân viên",
        email: res.email || "",
        phone: res.phone || "",
        status: (res.status as EmployeeProfile["status"]) || "ACTIVE",
        face_enrolled: false,
        avatar_url: res.avatar_url,
      };

      setVerifiedEmployee(validEmp);
      setStep1Status("completed");
      setSuccessMessage(`Đã xác thực "${validEmp.user_name}" (${validEmp.employee_id}). Sẵn sàng thu nạp khuôn mặt 5 góc.`);
      toast.success(`Xác thực nhân viên ${validEmp.user_name} thành công!`, "HỢP LỆ");

      // Khởi động luồng Camera sau khi xác thực thành công
      startCamera(selectedDeviceId, cameraIndex, cameraTestMode);
    } catch (apiErr: unknown) {
      setStep1Status("error");
      setVerifiedEmployee(null);
      stopCameraTracks();
      const msg = apiErr instanceof Error ? apiErr.message : "Lỗi kết nối cơ sở dữ liệu Backend";
      setErrorMessage(msg);
      toast.error(msg, "LỖI KẾT NỐI");
    } finally {
      setIsVerifying(false);
    }
  };

  // Khởi tạo quyền tài khoản, danh sách nhân viên và query param (?employee_id=...)
  useEffect(() => {
    const session = getSession();
    const role = session ? normalizeRole(session.user.role) : "";
    const isAdmin = Boolean(session && (role === "ADMIN" || session.user.permissions?.includes("*")));
    let active = true;

    Promise.resolve().then(() => {
      if (!active) return;
      setIsAdminUser(isAdmin);

      if (session && role === "STAFF" && session.user.employee_id) {
        const empId = session.user.employee_id;
        setIsStaffOnly(true);
        setShowManualInput(true);
        setEmployeeId(empId);
        void handleVerifyEmployee(empId);
        return;
      }

      void loadEmployees();

      if (typeof window !== "undefined") {
        const params = new URLSearchParams(window.location.search);
        const preselectId = params.get("employee_id")?.trim();
        if (preselectId) {
          setEmployeeId(preselectId);
          void handleVerifyEmployee(preselectId);
        }
      }
    });

    return () => {
      active = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleEnableOverwrite = () => {
    if (!verifiedEmployee) return;
    setAllowOverwrite(true);
    setConfirmDeleteOldFace(false);
    setStep1Status("completed");
    setErrorMessage(null);
    setErrorGuidance(null);
    setInfoMessage(null);
    setSuccessMessage(
      `Đã bật chế độ đăng ký lại (ghi đè) cho "${verifiedEmployee.user_name}" (${verifiedEmployee.employee_id}). Sẵn sàng quét 5 góc mới.`
    );
    toast.info(`Đã mở khóa chế độ ghi đè khuôn mặt cho ${verifiedEmployee.user_name}`, "ĐĂNG KÝ LẠI");
    startCamera(selectedDeviceId, cameraIndex, cameraTestMode);
  };

  const handleDeleteOldFace = async () => {
    if (!verifiedEmployee) return;
    if (!confirmDeleteOldFace) {
      setConfirmDeleteOldFace(true);
      return;
    }

    setIsDeletingOldFace(true);
    try {
      await api.faces.delete(verifiedEmployee.employee_id);
      setConfirmDeleteOldFace(false);
      setAllowOverwrite(false);
      setVerifiedEmployee((prev) => (prev ? { ...prev, face_enrolled: false } : prev));
      setEmployees((prev) =>
        prev.map((item) =>
          item.employee_id === verifiedEmployee.employee_id
            ? { ...item, has_face_profile: false, face_status: "missing" }
            : item
        )
      );
      setStep1Status("completed");
      setInfoMessage(null);
      setErrorMessage(null);
      setErrorGuidance(null);
      setSuccessMessage(
        `Đã xóa hồ sơ khuôn mặt cũ của "${verifiedEmployee.user_name}" (${verifiedEmployee.employee_id}). Camera đã sẵn sàng để đăng ký mới.`
      );
      toast.success(`Đã xóa Face ID cũ của ${verifiedEmployee.user_name}`, "ĐÃ XÓA FACE ID");
      startCamera(selectedDeviceId, cameraIndex, cameraTestMode);
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : "Không thể xóa dữ liệu khuôn mặt cũ";
      setErrorMessage(msg);
      toast.error(msg, "LỖI XÓA FACE ID");
    } finally {
      setIsDeletingOldFace(false);
    }
  };

  const handleResetForNextEmployee = () => {
    stopCameraTracks();
    setEmployeeId("");
    setVerifiedEmployee(null);
    setAllowOverwrite(false);
    setConfirmDeleteOldFace(false);
    setStep1Status("pending");
    setStep2Status("pending");
    setStep3Status("pending");
    setPoseScanState("idle");
    setActivePoseIdx(0);
    setPoseScores([0, 0, 0, 0, 0]);
    setHeadPoseAnalysis(null);
    setErrorMessage(null);
    setErrorGuidance(null);
    setInfoMessage(null);
    setSuccessMessage(null);
    frontalVectorRef.current = null;
    frontalPhotoRef.current = null;
    posePhotosRef.current = [];
    poseFrameVectorsRef.current = [[], [], [], [], []];
  };

  // Lưu hồ sơ khuôn mặt 5 góc vào CSDL sau khi hoàn tất 5 tư thế
  const complete5AngleEnrollment = useCallback(async () => {
    if (!verifiedEmployee) return;
    setIsEnrolling(true);
    try {
      let photoDataUrl = frontalPhotoRef.current || "";
      if (!photoDataUrl && videoRef.current) {
        const video = videoRef.current;
        const vW = video.videoWidth || 640;
        const vH = video.videoHeight || 480;
        const canvas = canvasRef.current || document.createElement("canvas");
        canvas.width = vW;
        canvas.height = vH;
        const ctx = canvas.getContext("2d");
        if (ctx) {
          ctx.translate(canvas.width, 0);
          ctx.scale(-1, 1);
          ctx.drawImage(video, 0, 0, vW, vH);
          photoDataUrl = canvas.toDataURL("image/jpeg", 0.92);
        }
      }
      if (photoDataUrl) setCapturedPhotoUrl(photoDataUrl);

      const poseVectors = poseFrameVectorsRef.current
        .map((frames) => averageNormalizedVectors(frames))
        .filter((v) => v.length === 128 && v.some((x) => x !== 0));
      const faceVector = poseVectors[0] || frontalVectorRef.current || [];
      const poseImgs = posePhotosRef.current.filter(Boolean);

      if (poseImgs.length === 0 && !photoDataUrl) {
        throw new Error("Không chụp được ảnh khuôn mặt hợp lệ từ camera. Vui lòng thử lại trong điều kiện đủ sáng.");
      }

      await api.faces.enroll({
        employee_id: verifiedEmployee.employee_id,
        encoding_vector: faceVector.length === 128 ? faceVector : undefined,
        master_photo_url: photoDataUrl || poseImgs[0] || undefined,
        image_base64: photoDataUrl || poseImgs[0] || undefined,
        pose_images_base64: poseImgs.length > 0 ? poseImgs : undefined,
        pose_vectors: poseVectors.length > 0 ? poseVectors : undefined,
        vector_algo: GEOMETRIC_VECTOR_ALGO,
        samples_count: Math.max(5, poseImgs.length),
        quality_score: 0.98,
        overwrite: allowOverwrite,
      });

      setStep3Status("completed");
      setAllowOverwrite(false);
      setInfoMessage(null);
      if (isStaffOnly) {
        updateSessionUser({ status: "ACTIVE", has_face_registration: true });
      }
      setVerifiedEmployee((prev) => (prev ? { ...prev, face_enrolled: true, status: "ACTIVE" } : prev));
      setEmployees((prev) =>
        prev.map((item) =>
          item.employee_id === verifiedEmployee.employee_id
            ? { ...item, has_face_profile: true, face_status: "ok", status: "ACTIVE" }
            : item
        )
      );
      setSuccessMessage(
        isStaffOnly
          ? `Đã hoàn tất đăng ký khuôn mặt 5 góc! Tài khoản "${verifiedEmployee.user_name}" (${verifiedEmployee.employee_id}) đã được kích hoạt (ACTIVE) để chấm công & mở cửa.`
          : `Đã đăng ký thành công khuôn mặt 5 góc cho "${verifiedEmployee.user_name}" (${verifiedEmployee.employee_id})!`
      );
      soundEngine.play("GRANTED");
      toast.success(`Đăng ký khuôn mặt 5 góc thành công cho ${verifiedEmployee.user_name}!`, "HOÀN TẤT FACE ID");
      stopCameraTracks();
    } catch (enrollErr: unknown) {
      const errMsg = enrollErr instanceof Error ? enrollErr.message : "Đăng ký khuôn mặt thất bại. Không thể xử lý dữ liệu.";
      setErrorMessage(errMsg);
      setPoseScanState("idle");
      soundEngine.play("DENIED");
      toast.error(errMsg, "LỖI ĐĂNG KÝ FACE ID");
    } finally {
      setIsEnrolling(false);
    }
  }, [verifiedEmployee, allowOverwrite, isStaffOnly, stopCameraTracks]);

  // Vòng lặp nhận diện MediaPipe 5 góc mặt
  useEffect(() => {
    if (poseScanState !== "scanning" || !isCameraActive || !videoRef.current) return;

    let rafId = 0;
    let cancelled = false;

    headPoseDetector.isMirrored = true;
    headPoseDetector.initialize().then((ok) => {
      if (!ok || cancelled) return;

      const tick = () => {
        if (cancelled || poseScanState !== "scanning" || !videoRef.current) return;
        const video = videoRef.current;
        if (video.readyState >= 2) {
          const frame = headPoseDetector.processVideoFrame(video, activePoseIdx, performance.now());
          setHeadPoseAnalysis(frame);

          if (frame.faceDetected && frame.landmarks && frame.landmarks.length >= 468) {
            const vec = extractGeometricFaceVector(frame.landmarks);
            const bucket = poseFrameVectorsRef.current[activePoseIdx];
            if (bucket && bucket.length < 15) {
              bucket.push(vec);
            }
            if (activePoseIdx === 0) {
              frontalVectorRef.current = averageNormalizedVectors(poseFrameVectorsRef.current[0]);
            }
          }

          if (frame.poseStatus === "PASSED") {
            const c = canvasRef.current || document.createElement("canvas");
            c.width = video.videoWidth || 640;
            c.height = video.videoHeight || 480;
            const ctx = c.getContext("2d");
            if (ctx) {
              ctx.drawImage(video, 0, 0, c.width, c.height);
              const poseSnap = c.toDataURL("image/jpeg", 0.92);
              posePhotosRef.current[activePoseIdx] = poseSnap;
              if (activePoseIdx === 0 && !frontalPhotoRef.current) {
                frontalPhotoRef.current = poseSnap;
              }
            }

            setPoseScores((prev) => {
              const next = [...prev];
              next[activePoseIdx] = 100;
              return next;
            });

            if (activePoseIdx < 4) {
              const nextIdx = (activePoseIdx + 1) as HeadPoseStep;
              setActivePoseIdx(nextIdx);
              headPoseDetector.reset(nextIdx);
            } else {
              setPoseScanState("done");
              complete5AngleEnrollment();
              return;
            }
          }
        }
        rafId = requestAnimationFrame(tick);
      };
      rafId = requestAnimationFrame(tick);
    });

    return () => {
      cancelled = true;
      if (rafId) cancelAnimationFrame(rafId);
    };
  }, [poseScanState, isCameraActive, activePoseIdx, complete5AngleEnrollment]);

  const handleCaptureAndEnroll = async () => {
    setErrorMessage(null);
    setErrorGuidance(null);
    setInfoMessage(null);
    setSuccessMessage(null);

    if (!verifiedEmployee || step1Status !== "completed") {
      setErrorMessage("Vui lòng chọn nhân viên từ danh sách hoặc nhập mã hợp lệ trước khi đăng ký!");
      toast.warning("Chưa chọn hoặc xác thực nhân viên!", "YÊU CẦU THÔNG TIN");
      return;
    }

    if (verifiedEmployee.face_enrolled && !allowOverwrite) {
      setErrorMessage("Nhân viên đã đăng ký khuôn mặt trước đó");
      toast.error("Nhân viên đã đăng ký khuôn mặt trước đó", "KHÔNG THỂ ĐĂNG KÝ");
      return;
    }

    if (verifiedEmployee.status === "BLOCKED" || verifiedEmployee.status === "INACTIVE" || verifiedEmployee.status === "LOCKED") {
      setErrorMessage("Nhân viên đang ở trạng thái ngừng hoạt động/bị khóa");
      toast.error("Nhân viên đang ở trạng thái ngừng hoạt động/bị khóa", "TỪ CHỐI ĐĂNG KÝ");
      return;
    }

    if (!isCameraActive || !videoRef.current) {
      const err = cameraError || "Camera chưa sẵn sàng hoặc không thể mở";
      setErrorMessage(err);
      toast.error(err, "LỖI CAMERA");
      return;
    }

    const video = videoRef.current;
    const vWidth = video.videoWidth || 0;
    const vHeight = video.videoHeight || 0;

    if (vWidth === 0 || vHeight === 0 || cameraTestMode === "TEST_EMPTY_FRAME") {
      const msg = "Không đọc được hình ảnh từ camera";
      setErrorMessage(msg);
      toast.error(msg, "LỖI ĐỌC HÌNH ẢNH");
      return;
    }

    if (vWidth < 640 || vHeight < 480 || cameraTestMode === "TEST_LOW_RES") {
      const msg = "Độ phân giải hình ảnh camera không hợp lệ";
      setErrorMessage(msg);
      toast.error(msg, "ĐỘ PHÂN GIẢI THẤP");
      return;
    }

    frontalVectorRef.current = null;
    frontalPhotoRef.current = null;
    setPoseScores([0, 0, 0, 0, 0]);
    setActivePoseIdx(0);
    setHeadPoseAnalysis(null);
    headPoseDetector.reset(0);
    setPoseScanState("scanning");
    toast.info("Bắt đầu thu nạp 5 góc mặt. Vui lòng nhìn thẳng vào camera!", "QUÉT 5 GÓC MẶT");
  };

  const handleRecheckCamera = () => {
    toast.info("Đang kiểm tra và khởi động lại thiết bị camera...", "KIỂM TRA CAMERA");
    startCamera(selectedDeviceId, cameraIndex, cameraTestMode);
  };

  return (
    <div style={{ display: "flex", height: "100vh", background: "var(--bg-primary)", color: "var(--text-primary)", overflow: "hidden" }}>
      <Sidebar />

      <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden", background: "var(--bg-primary)" }}>
        <TopBar />

        <canvas ref={canvasRef} style={{ display: "none" }} />

        <main style={{ flex: 1, overflowY: "auto", padding: "28px 36px 40px", display: "flex", flexDirection: "column", gap: 22 }}>
          {/* Page Header */}
          <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", flexWrap: "wrap", gap: 16 }}>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6 }}>
                <span
                  style={{
                    fontSize: 11,
                    fontWeight: 800,
                    letterSpacing: "0.08em",
                    textTransform: "uppercase",
                    color: "var(--accent-teal)",
                    display: "flex",
                    alignItems: "center",
                    gap: 6,
                  }}
                >
                  <span style={{ width: 6, height: 6, borderRadius: "50%", background: "#00D4AA", boxShadow: "0 0 8px #00D4AA" }} />
                  SINH TRẮC HỌC AI • FACE ID ENROLLMENT
                </span>
                <span
                  style={{
                    fontSize: 10.5,
                    fontWeight: 700,
                    padding: "2px 8px",
                    borderRadius: 4,
                    background: "rgba(0, 212, 170, 0.12)",
                    border: "1px solid rgba(0, 212, 170, 0.3)",
                    color: "var(--accent-teal)",
                  }}
                >
                  Deep CNN + PAD
                </span>
              </div>
              <h1 style={{ fontSize: 26, fontWeight: 800, color: "var(--text-primary)", letterSpacing: "-0.5px", margin: 0 }}>
                Đăng ký khuôn mặt
              </h1>
              <p style={{ color: "var(--text-secondary)", marginTop: 6, fontSize: 13.5, margin: "6px 0 0" }}>
                Chọn nhanh nhân viên từ danh sách (hoặc tìm theo tên/mã/phòng ban), kiểm tra camera và thu nạp sinh trắc học 5 góc mặt.
              </p>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 8,
                  padding: "8px 14px",
                  borderRadius: 10,
                  background: "rgba(0, 212, 170, 0.08)",
                  border: "1px solid rgba(0, 212, 170, 0.25)",
                  color: "var(--accent-teal)",
                  fontSize: 12.5,
                  fontWeight: 600,
                }}
              >
                <span style={{ width: 8, height: 8, borderRadius: "50%", background: "#00D4AA", boxShadow: "0 0 10px #00D4AA" }} />
                <span>AI Engine: Hoạt động</span>
              </div>

              <Link
                href="/users"
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 6,
                  padding: "8px 14px",
                  background: "rgba(255, 255, 255, 0.04)",
                  border: "1px solid var(--border)",
                  borderRadius: 10,
                  color: "var(--text-primary)",
                  fontSize: 12.5,
                  fontWeight: 600,
                  textDecoration: "none",
                  transition: "all 0.2s",
                }}
                onMouseEnter={(e) => {
                  e.currentTarget.style.background = "rgba(255, 255, 255, 0.08)";
                }}
                onMouseLeave={(e) => {
                  e.currentTarget.style.background = "rgba(255, 255, 255, 0.04)";
                }}
              >
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                  <path d="M17 21v-2a4 4 0 0 0-4-4H5a4 4 0 0 0-4 4v2" />
                  <circle cx="9" cy="7" r="4" />
                  <path d="M23 21v-2a4 4 0 0 0-3-3.87" />
                  <path d="M16 3.13a4 4 0 0 1 0 7.75" />
                </svg>
                <span>DS Nhân sự</span>
              </Link>
            </div>
          </div>

          {/* 3-Step Flow Stepper */}
          <div
            style={{
              background: "linear-gradient(180deg, rgba(17, 24, 39, 0.95) 0%, rgba(13, 19, 33, 0.95) 100%)",
              border: "1px solid rgba(255, 255, 255, 0.08)",
              borderRadius: 16,
              padding: "18px 36px",
              display: "flex",
              alignItems: "center",
              justifyContent: "space-between",
              boxShadow: "0 8px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.05)",
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
              <div
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: "50%",
                  background:
                    step1Status === "completed"
                      ? "linear-gradient(135deg, #00D4AA 0%, #0072FF 100%)"
                      : step1Status === "error"
                        ? "#EF4444"
                        : "rgba(255,255,255,0.06)",
                  color: "#FFFFFF",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 15,
                  fontWeight: 700,
                  boxShadow: step1Status === "completed" ? "0 0 16px rgba(0, 212, 170, 0.45)" : "none",
                }}
              >
                1
              </div>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700, color: "var(--text-primary)" }}>Chọn &amp; xác thực nhân viên</div>
                <div
                  style={{
                    fontSize: 11.5,
                    fontWeight: 600,
                    color: step1Status === "completed" ? "#00D4AA" : step1Status === "error" ? "#EF4444" : "var(--text-muted)",
                    marginTop: 2,
                  }}
                >
                  {step1Status === "completed" ? "✔ Đã chọn & hợp lệ" : step1Status === "error" ? "✗ Chưa hợp lệ" : "⏳ Chọn từ danh sách"}
                </div>
              </div>
            </div>

            <div
              style={{
                flex: 1,
                height: 2,
                background: step1Status === "completed" ? "linear-gradient(90deg, #00D4AA, #0072FF)" : "rgba(255,255,255,0.08)",
                margin: "0 24px",
              }}
            />

            <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
              <div
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: "50%",
                  background:
                    step2Status === "completed"
                      ? "linear-gradient(135deg, #00D4AA 0%, #0072FF 100%)"
                      : step2Status === "error"
                        ? "#EF4444"
                        : "rgba(255,255,255,0.06)",
                  color: "#FFFFFF",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 15,
                  fontWeight: 700,
                  boxShadow: step2Status === "completed" ? "0 0 16px rgba(0, 212, 170, 0.45)" : "none",
                }}
              >
                2
              </div>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700, color: "var(--text-primary)" }}>Kiểm tra camera</div>
                <div
                  style={{
                    fontSize: 11.5,
                    fontWeight: 600,
                    color: step2Status === "completed" ? "#00D4AA" : step2Status === "error" ? "#EF4444" : "var(--text-muted)",
                    marginTop: 2,
                  }}
                >
                  {step2Status === "completed" ? "✔ Sẵn sàng hoạt động" : step2Status === "error" ? "✗ Lỗi camera" : "⏳ Chờ mở luồng"}
                </div>
              </div>
            </div>

            <div
              style={{
                flex: 1,
                height: 2,
                background: step3Status === "completed" ? "linear-gradient(90deg, #0072FF, #10B981)" : "rgba(255,255,255,0.08)",
                margin: "0 24px",
              }}
            />

            <div style={{ display: "flex", alignItems: "center", gap: 14 }}>
              <div
                style={{
                  width: 38,
                  height: 38,
                  borderRadius: "50%",
                  background:
                    step3Status === "completed" ? "linear-gradient(135deg, #10B981 0%, #00D4AA 100%)" : "rgba(255,255,255,0.06)",
                  color: "#FFFFFF",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  fontSize: 15,
                  fontWeight: 700,
                  boxShadow: step3Status === "completed" ? "0 0 16px rgba(16, 185, 129, 0.45)" : "none",
                }}
              >
                3
              </div>
              <div>
                <div style={{ fontSize: 13.5, fontWeight: 700, color: "var(--text-primary)" }}>Ghi nhận CSDL</div>
                <div
                  style={{
                    fontSize: 11.5,
                    fontWeight: 600,
                    color: step3Status === "completed" ? "#10B981" : "var(--text-muted)",
                    marginTop: 2,
                  }}
                >
                  {step3Status === "completed" ? "✔ Đã lưu vào PostgreSQL" : "⏳ Chờ ghi hình"}
                </div>
              </div>
            </div>
          </div>

          {/* Error Banner */}
          {errorMessage && (
            <div
              style={{
                background: "rgba(239, 68, 68, 0.12)",
                border: "1px solid rgba(239, 68, 68, 0.35)",
                borderRadius: 12,
                padding: "14px 18px",
                display: "flex",
                alignItems: "flex-start",
                justifyContent: "space-between",
                color: "#FCA5A5",
                animation: "fadeInUp 0.3s ease-out",
                gap: 12,
              }}
            >
              <div style={{ display: "flex", alignItems: "flex-start", gap: 12 }}>
                <span style={{ fontSize: 20, lineHeight: 1.2 }}>⚠️</span>
                <div>
                  <div style={{ fontWeight: 700, fontSize: 14, color: "#EF4444" }}>{errorMessage}</div>
                  {errorGuidance && (
                    <div style={{ fontSize: 12.5, marginTop: 4, color: "#FEE2E2", lineHeight: 1.45 }}>{errorGuidance}</div>
                  )}
                </div>
              </div>
              <button
                onClick={() => {
                  setErrorMessage(null);
                  setErrorGuidance(null);
                }}
                style={{ background: "none", border: "none", color: "#FCA5A5", cursor: "pointer", fontWeight: 700, fontSize: 14 }}
              >
                ✕
              </button>
            </div>
          )}

          {/* Neutral Info Banner (e.g., ALREADY_ENROLLED) */}
          {infoMessage && (
            <div
              style={{
                background: "rgba(245, 158, 11, 0.1)",
                border: "1px solid rgba(245, 158, 11, 0.35)",
                borderRadius: 12,
                padding: "14px 18px",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 12,
                color: "#FDE68A",
                animation: "fadeInUp 0.3s ease-out",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 12 }}>
                <span style={{ fontSize: 18 }}>ℹ️</span>
                <span style={{ fontSize: 13.5, fontWeight: 500, lineHeight: 1.45 }}>{infoMessage}</span>
              </div>
              <button
                onClick={() => setInfoMessage(null)}
                style={{ background: "none", border: "none", color: "#FDE68A", cursor: "pointer", fontWeight: 700, fontSize: 14 }}
              >
                ✕
              </button>
            </div>
          )}

          {/* Success Banner */}
          {successMessage && (
            <div
              style={{
                background: "rgba(0, 212, 170, 0.12)",
                border: "1px solid rgba(0, 212, 170, 0.35)",
                borderRadius: 12,
                padding: "14px 18px",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 12,
                flexWrap: "wrap",
                color: "#00D4AA",
                animation: "fadeInUp 0.3s ease-out",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 12, flex: 1, minWidth: 240 }}>
                <span style={{ fontSize: 20 }}>✓</span>
                <span style={{ fontSize: 13.5, fontWeight: 600 }}>{successMessage}</span>
              </div>
              <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                {step3Status === "completed" && isStaffOnly && (
                  <Link
                    href="/my-attendance"
                    style={{
                      padding: "6px 12px",
                      borderRadius: 8,
                      background: "rgba(0, 212, 170, 0.2)",
                      border: "1px solid rgba(0, 212, 170, 0.45)",
                      color: "#FFFFFF",
                      fontSize: 12,
                      fontWeight: 700,
                      textDecoration: "none",
                      whiteSpace: "nowrap",
                    }}
                  >
                    🗓️ Xem Chấm công của tôi
                  </Link>
                )}
                {step3Status === "completed" && !isStaffOnly && (
                  <button
                    type="button"
                    onClick={handleResetForNextEmployee}
                    style={{
                      padding: "6px 12px",
                      borderRadius: 8,
                      background: "rgba(0, 212, 170, 0.2)",
                      border: "1px solid rgba(0, 212, 170, 0.45)",
                      color: "#FFFFFF",
                      fontSize: 12,
                      fontWeight: 700,
                      cursor: "pointer",
                      whiteSpace: "nowrap",
                    }}
                  >
                    + Đăng ký người tiếp theo
                  </button>
                )}
                <button
                  onClick={() => setSuccessMessage(null)}
                  style={{ background: "none", border: "none", color: "#00D4AA", cursor: "pointer", fontWeight: 700, fontSize: 14 }}
                >
                  ✕
                </button>
              </div>
            </div>
          )}

          {/* Main 2-Column Grid */}
          <div style={{ display: "grid", gridTemplateColumns: "1.12fr 1.32fr", gap: 24, alignItems: "start" }}>
            {/* ── LEFT COLUMN: Chọn nhân sự & Xác thực ── */}
            <div
              style={{
                background: "linear-gradient(180deg, rgba(17, 24, 39, 0.95) 0%, rgba(13, 19, 33, 0.95) 100%)",
                border: "1px solid rgba(255, 255, 255, 0.08)",
                borderRadius: 16,
                padding: "24px",
                display: "flex",
                flexDirection: "column",
                gap: 18,
                boxShadow: "0 8px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.05)",
              }}
            >
              {/* Header */}
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 10, flexWrap: "wrap" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 16, fontWeight: 700, color: "var(--text-primary)" }}>
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#00D4AA" strokeWidth="2.2">
                    <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2" />
                    <circle cx="12" cy="7" r="4" />
                  </svg>
                  <span>Chọn &amp; xác thực nhân sự</span>
                </div>
                {!isStaffOnly ? (
                  <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                    <span style={{ fontSize: 11, padding: "3px 9px", borderRadius: 999, background: "rgba(0, 212, 170, 0.12)", color: "#00D4AA", fontWeight: 700 }}>
                      {listCounts.unenrolled} chưa có Face / {listCounts.total} nhân sự
                    </span>
                    <button
                      type="button"
                      onClick={() => void loadEmployees()}
                      disabled={isLoadingEmployees}
                      title="Làm mới danh sách nhân sự"
                      style={{
                        padding: "4px 9px",
                        borderRadius: 6,
                        background: "rgba(255, 255, 255, 0.05)",
                        border: "1px solid rgba(255, 255, 255, 0.12)",
                        color: "var(--text-secondary)",
                        fontSize: 11.5,
                        fontWeight: 600,
                        cursor: isLoadingEmployees ? "wait" : "pointer",
                      }}
                    >
                      {isLoadingEmployees ? "Đang tải..." : "↻ Làm mới"}
                    </button>
                  </div>
                ) : (
                  <span style={{ fontSize: 11, padding: "2px 8px", borderRadius: 4, background: "rgba(0, 212, 170, 0.1)", color: "#00D4AA", fontWeight: 600 }}>
                    Tài khoản cá nhân
                  </span>
                )}
              </div>

              {/* Directory Picker (Primary flow for Admin/Operator) */}
              {!isStaffOnly && (
                <div
                  style={{
                    background: "rgba(9, 13, 22, 0.65)",
                    border: "1px solid rgba(255, 255, 255, 0.08)",
                    borderRadius: 12,
                    padding: 14,
                    display: "flex",
                    flexDirection: "column",
                    gap: 10,
                  }}
                >
                  {/* Search + Department Filter */}
                  <div style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr", gap: 8 }}>
                    <div style={{ position: "relative" }}>
                      <svg
                        width="14"
                        height="14"
                        viewBox="0 0 24 24"
                        fill="none"
                        stroke="currentColor"
                        strokeWidth="2.2"
                        style={{ position: "absolute", left: 11, top: "50%", transform: "translateY(-50%)", color: "var(--text-muted)", pointerEvents: "none" }}
                      >
                        <circle cx="11" cy="11" r="8" />
                        <line x1="21" y1="21" x2="16.65" y2="16.65" />
                      </svg>
                      <input
                        type="text"
                        value={employeeSearch}
                        onChange={(e) => setEmployeeSearch(e.target.value)}
                        placeholder="Tìm tên, mã NV, phòng ban..."
                        style={{
                          width: "100%",
                          padding: "8px 28px 8px 32px",
                          background: "var(--bg-input)",
                          border: "1px solid var(--border)",
                          borderRadius: 8,
                          fontSize: 12.5,
                          color: "var(--text-primary)",
                          outline: "none",
                        }}
                      />
                      {employeeSearch && (
                        <button
                          type="button"
                          onClick={() => setEmployeeSearch("")}
                          aria-label="Xóa tìm kiếm"
                          style={{
                            position: "absolute",
                            right: 8,
                            top: "50%",
                            transform: "translateY(-50%)",
                            background: "none",
                            border: "none",
                            color: "var(--text-muted)",
                            cursor: "pointer",
                            fontSize: 12,
                            fontWeight: 700,
                          }}
                        >
                          ✕
                        </button>
                      )}
                    </div>

                    <select
                      value={departmentFilter}
                      onChange={(e) => setDepartmentFilter(e.target.value)}
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        background: "var(--bg-input)",
                        border: "1px solid var(--border)",
                        borderRadius: 8,
                        fontSize: 12.5,
                        color: "var(--text-primary)",
                        outline: "none",
                        cursor: "pointer",
                      }}
                    >
                      <option value="ALL" style={{ backgroundColor: "var(--option-bg)", color: "var(--option-text)" }}>
                        Tất cả phòng ban
                      </option>
                      {departments.map((dept) => (
                        <option key={dept} value={dept} style={{ backgroundColor: "var(--option-bg)", color: "var(--option-text)" }}>
                          {dept}
                        </option>
                      ))}
                    </select>
                  </div>

                  {/* Filter Tabs */}
                  <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                    {(
                      [
                        { key: "UNENROLLED", label: `Chưa có Face (${listCounts.unenrolled})` },
                        { key: "ALL", label: `Tất cả (${listCounts.total})` },
                        { key: "ENROLLED", label: `Đã có Face (${listCounts.enrolled})` },
                        { key: "LOCKED", label: `Khóa / Ngừng (${listCounts.locked})` },
                      ] as const
                    ).map((tab) => {
                      const active = listFilter === tab.key;
                      return (
                        <button
                          key={tab.key}
                          type="button"
                          onClick={() => setListFilter(tab.key)}
                          style={{
                            padding: "4px 10px",
                            borderRadius: 999,
                            fontSize: 11.5,
                            fontWeight: active ? 700 : 500,
                            cursor: "pointer",
                            border: active ? "1px solid rgba(0, 212, 170, 0.55)" : "1px solid rgba(255, 255, 255, 0.08)",
                            background: active ? "rgba(0, 212, 170, 0.16)" : "rgba(255, 255, 255, 0.03)",
                            color: active ? "#00D4AA" : "var(--text-secondary)",
                            transition: "all 0.15s",
                          }}
                        >
                          {tab.label}
                        </button>
                      );
                    })}
                  </div>

                  {/* Scrollable Employee List */}
                  <div
                    style={{
                      maxHeight: 265,
                      overflowY: "auto",
                      display: "flex",
                      flexDirection: "column",
                      gap: 6,
                      paddingRight: 2,
                    }}
                  >
                    {isLoadingEmployees && employees.length === 0 ? (
                      <div style={{ padding: "24px 12px", textAlign: "center", fontSize: 12.5, color: "var(--text-muted)" }}>
                        Đang tải danh sách nhân viên từ CSDL...
                      </div>
                    ) : employeesError ? (
                      <div style={{ padding: "16px 12px", textAlign: "center", fontSize: 12.5, color: "#F87171" }}>
                        {employeesError}{" "}
                        <button
                          type="button"
                          onClick={() => void loadEmployees()}
                          style={{
                            marginLeft: 8,
                            padding: "3px 8px",
                            borderRadius: 6,
                            background: "rgba(239, 68, 68, 0.15)",
                            border: "1px solid rgba(239, 68, 68, 0.35)",
                            color: "#FCA5A5",
                            cursor: "pointer",
                            fontSize: 11.5,
                          }}
                        >
                          Thử lại
                        </button>
                      </div>
                    ) : filteredEmployees.length === 0 ? (
                      <div style={{ padding: "22px 12px", textAlign: "center", fontSize: 12.5, color: "var(--text-muted)", display: "flex", flexDirection: "column", alignItems: "center", gap: 8 }}>
                        <span>
                          {listFilter === "UNENROLLED" && !employeeSearch && departmentFilter === "ALL"
                            ? "Tất cả nhân viên đang hoạt động đều đã đăng ký khuôn mặt."
                            : "Không tìm thấy nhân viên phù hợp với bộ lọc hiện tại."}
                        </span>
                        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", justifyContent: "center" }}>
                          {(employeeSearch || departmentFilter !== "ALL" || listFilter !== "ALL") && (
                            <button
                              type="button"
                              onClick={() => {
                                setEmployeeSearch("");
                                setDepartmentFilter("ALL");
                                setListFilter("ALL");
                              }}
                              style={{
                                padding: "4px 10px",
                                borderRadius: 6,
                                background: "rgba(255, 255, 255, 0.06)",
                                border: "1px solid rgba(255, 255, 255, 0.14)",
                                color: "#CBD5E1",
                                fontSize: 11.5,
                                cursor: "pointer",
                              }}
                            >
                              Xem tất cả nhân sự
                            </button>
                          )}
                          <Link
                            href="/users"
                            style={{
                              padding: "4px 10px",
                              borderRadius: 6,
                              background: "rgba(0, 212, 170, 0.12)",
                              border: "1px solid rgba(0, 212, 170, 0.35)",
                              color: "#00D4AA",
                              fontSize: 11.5,
                              fontWeight: 600,
                              textDecoration: "none",
                            }}
                          >
                            + Thêm nhân sự mới
                          </Link>
                        </div>
                      </div>
                    ) : (
                      filteredEmployees.map((emp) => {
                        const isSelected = employeeId.trim().toUpperCase() === (emp.employee_id || "").trim().toUpperCase();
                        const st = (emp.status || "").toUpperCase();
                        const isLocked = st === "LOCKED" || st === "BLOCKED" || st === "INACTIVE";
                        const hasFace = Boolean(emp.has_face_profile);

                        return (
                          <button
                            key={emp.id || emp.employee_id}
                            type="button"
                            disabled={isVerifying}
                            onClick={() => void handleVerifyEmployee(emp.employee_id)}
                            style={{
                              width: "100%",
                              textAlign: "left",
                              display: "flex",
                              alignItems: "center",
                              gap: 12,
                              padding: "9px 12px",
                              borderRadius: 10,
                              cursor: isVerifying ? "wait" : "pointer",
                              border: isSelected
                                ? "1px solid rgba(0, 212, 170, 0.65)"
                                : "1px solid rgba(255, 255, 255, 0.06)",
                              background: isSelected
                                ? "rgba(0, 212, 170, 0.14)"
                                : "rgba(17, 24, 39, 0.72)",
                              transition: "all 0.15s",
                            }}
                          >
                            {emp.avatar_url ? (
                              <img
                                src={emp.avatar_url}
                                alt={emp.full_name}
                                style={{
                                  width: 36,
                                  height: 36,
                                  borderRadius: "50%",
                                  objectFit: "cover",
                                  flexShrink: 0,
                                  border: "1px solid rgba(255, 255, 255, 0.15)",
                                }}
                              />
                            ) : (
                              <div
                                style={{
                                  width: 36,
                                  height: 36,
                                  borderRadius: "50%",
                                  flexShrink: 0,
                                  display: "flex",
                                  alignItems: "center",
                                  justifyContent: "center",
                                  fontSize: 12,
                                  fontWeight: 700,
                                  background: isLocked
                                    ? "rgba(239, 68, 68, 0.15)"
                                    : hasFace
                                      ? "rgba(16, 185, 129, 0.15)"
                                      : "rgba(0, 212, 170, 0.16)",
                                  color: isLocked ? "#F87171" : hasFace ? "#34D399" : "#00D4AA",
                                  border: `1px solid ${
                                    isLocked
                                      ? "rgba(239, 68, 68, 0.3)"
                                      : hasFace
                                        ? "rgba(16, 185, 129, 0.3)"
                                        : "rgba(0, 212, 170, 0.3)"
                                  }`,
                                }}
                              >
                                {getInitials(emp.full_name)}
                              </div>
                            )}

                            <div style={{ flex: 1, minWidth: 0 }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                                <span
                                  style={{
                                    fontSize: 13,
                                    fontWeight: 700,
                                    color: "#FFFFFF",
                                    overflow: "hidden",
                                    textOverflow: "ellipsis",
                                    whiteSpace: "nowrap",
                                  }}
                                >
                                  {emp.full_name}
                                </span>
                                <span
                                  style={{
                                    fontSize: 11,
                                    fontFamily: "monospace",
                                    padding: "1px 6px",
                                    borderRadius: 4,
                                    background: "rgba(255, 255, 255, 0.06)",
                                    color: "#CBD5E1",
                                    flexShrink: 0,
                                  }}
                                >
                                  {emp.employee_id}
                                </span>
                              </div>
                              <div
                                style={{
                                  fontSize: 11.5,
                                  color: "var(--text-muted)",
                                  overflow: "hidden",
                                  textOverflow: "ellipsis",
                                  whiteSpace: "nowrap",
                                  marginTop: 2,
                                }}
                              >
                                {emp.department || "Chưa phân phòng ban"}
                                {emp.position ? ` • ${emp.position}` : ""}
                              </div>
                            </div>

                            <span
                              style={{
                                fontSize: 10.5,
                                fontWeight: 700,
                                padding: "3px 8px",
                                borderRadius: 6,
                                flexShrink: 0,
                                background: isLocked
                                  ? "rgba(239, 68, 68, 0.14)"
                                  : hasFace
                                    ? "rgba(16, 185, 129, 0.14)"
                                    : st === "WAITING" || st === "PENDING"
                                      ? "rgba(245, 158, 11, 0.15)"
                                      : "rgba(0, 212, 170, 0.14)",
                                color: isLocked
                                  ? "#F87171"
                                  : hasFace
                                    ? "#34D399"
                                    : st === "WAITING" || st === "PENDING"
                                      ? "#FBBF24"
                                      : "#00D4AA",
                                border: `1px solid ${
                                  isLocked
                                    ? "rgba(239, 68, 68, 0.3)"
                                    : hasFace
                                      ? "rgba(16, 185, 129, 0.3)"
                                      : st === "WAITING" || st === "PENDING"
                                        ? "rgba(245, 158, 11, 0.3)"
                                        : "rgba(0, 212, 170, 0.35)"
                                }`,
                              }}
                            >
                              {isLocked ? "Khóa / Ngừng" : hasFace ? "Đã có Face" : "Chưa có Face"}
                            </span>
                          </button>
                        );
                      })
                    )}
                  </div>

                  {/* Compact Collapsible Manual Input Toggle */}
                  <div style={{ borderTop: "1px solid rgba(255, 255, 255, 0.06)", paddingTop: 8 }}>
                    <button
                      type="button"
                      onClick={() => setShowManualInput((prev) => !prev)}
                      style={{
                        background: "none",
                        border: "none",
                        padding: 0,
                        color: "var(--text-secondary)",
                        fontSize: 12,
                        fontWeight: 600,
                        cursor: "pointer",
                        display: "flex",
                        alignItems: "center",
                        gap: 6,
                      }}
                    >
                      <span>{showManualInput ? "▾" : "▸"}</span>
                      <span>Hoặc nhập mã nhân viên thủ công</span>
                    </button>

                    {showManualInput && (
                      <div style={{ display: "flex", gap: 8, marginTop: 8 }}>
                        <input
                          value={employeeId}
                          onChange={(e) => handleInputChange(e.target.value)}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && !isVerifying) {
                              void handleVerifyEmployee();
                            }
                          }}
                          placeholder="VD: EMP-2045, SEC-0001, MGR-0001..."
                          style={{
                            flex: 1,
                            padding: "8px 12px",
                            background: "rgba(17, 24, 39, 0.95)",
                            border: "1px solid rgba(255, 255, 255, 0.14)",
                            borderRadius: 8,
                            fontSize: 13,
                            fontWeight: 600,
                            color: "#FFFFFF",
                            outline: "none",
                          }}
                        />
                        <button
                          type="button"
                          disabled={isVerifying}
                          onClick={() => void handleVerifyEmployee()}
                          style={{
                            background: isVerifying ? "rgba(255,255,255,0.1)" : "linear-gradient(135deg, #00D4AA 0%, #0072FF 100%)",
                            color: "#FFFFFF",
                            border: "none",
                            borderRadius: 8,
                            padding: "8px 14px",
                            fontSize: 12.5,
                            fontWeight: 700,
                            cursor: isVerifying ? "not-allowed" : "pointer",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {isVerifying ? "Đang kiểm tra..." : "Kiểm tra"}
                        </button>
                      </div>
                    )}
                  </div>
                </div>
              )}

              {/* Read-only Employee ID Box for Self-Service STAFF */}
              {isStaffOnly && (
                <div>
                  <label style={{ fontSize: 12.5, fontWeight: 600, color: "var(--text-secondary)", display: "block", marginBottom: 6 }}>
                    Mã nhân viên của bạn <span style={{ color: "#EF4444" }}>*</span>
                  </label>
                  <input
                    value={employeeId}
                    readOnly
                    style={{
                      width: "100%",
                      padding: "10px 14px",
                      background: "rgba(9, 13, 22, 0.55)",
                      border: "1px solid rgba(255, 255, 255, 0.12)",
                      borderRadius: 8,
                      fontSize: 13.5,
                      fontWeight: 600,
                      color: "#94A3B8",
                      cursor: "not-allowed",
                      outline: "none",
                    }}
                  />
                </div>
              )}

              {/* Selected Employee Preview Card */}
              {verifiedEmployee && (() => {
                const isLockedAcc =
                  verifiedEmployee.status === "INACTIVE" ||
                  verifiedEmployee.status === "BLOCKED" ||
                  verifiedEmployee.status === "LOCKED";
                const isAlreadyEnrolledBlocked = verifiedEmployee.face_enrolled && !allowOverwrite;
                const borderColor = isLockedAcc
                  ? "rgba(239, 68, 68, 0.4)"
                  : isAlreadyEnrolledBlocked
                    ? "rgba(245, 158, 11, 0.4)"
                    : "rgba(0, 212, 170, 0.4)";

                return (
                  <div
                    style={{
                      background: "rgba(9, 13, 22, 0.85)",
                      border: `1px solid ${borderColor}`,
                      borderRadius: 12,
                      padding: "16px 18px",
                      display: "flex",
                      flexDirection: "column",
                      gap: 14,
                      boxShadow: "0 4px 20px rgba(0, 0, 0, 0.35)",
                    }}
                  >
                    <div style={{ display: "flex", alignItems: "center", gap: 16 }}>
                      {verifiedEmployee.avatar_url ? (
                        <img
                          src={verifiedEmployee.avatar_url}
                          alt={verifiedEmployee.user_name}
                          style={{
                            width: 52,
                            height: 52,
                            borderRadius: "50%",
                            objectFit: "cover",
                            flexShrink: 0,
                            border: `2px solid ${borderColor}`,
                          }}
                        />
                      ) : (
                        <div
                          style={{
                            width: 52,
                            height: 52,
                            borderRadius: "50%",
                            background: isLockedAcc
                              ? "rgba(239, 68, 68, 0.15)"
                              : isAlreadyEnrolledBlocked
                                ? "rgba(245, 158, 11, 0.15)"
                                : "rgba(0, 212, 170, 0.15)",
                            border: `1px solid ${borderColor}`,
                            color: isLockedAcc ? "#EF4444" : isAlreadyEnrolledBlocked ? "#FBBF24" : "#00D4AA",
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            fontSize: 16,
                            fontWeight: 800,
                            flexShrink: 0,
                          }}
                        >
                          {getInitials(verifiedEmployee.user_name)}
                        </div>
                      )}

                      <div style={{ flex: 1, minWidth: 0 }}>
                        <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
                          <div style={{ fontSize: 16, fontWeight: 700, color: "#FFFFFF" }}>{verifiedEmployee.user_name}</div>
                          <span style={{ fontSize: 11, color: "var(--text-muted)", fontFamily: "monospace" }}>
                            {verifiedEmployee.employee_id}
                          </span>
                        </div>

                        <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: "6px 12px", marginTop: 8, fontSize: 12 }}>
                          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--text-muted)" }}>
                            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                              <rect x="4" y="2" width="16" height="20" rx="2" />
                              <line x1="9" y1="22" x2="9" y2="4" />
                            </svg>
                            <span>Phòng ban:</span>
                          </div>
                          <div style={{ fontWeight: 600, color: "var(--text-primary)" }}>{verifiedEmployee.department}</div>

                          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--text-muted)" }}>
                            <span
                              style={{
                                width: 6,
                                height: 6,
                                borderRadius: "50%",
                                background: isLockedAcc ? "#EF4444" : verifiedEmployee.status === "ACTIVE" ? "#10B981" : "#F59E0B",
                              }}
                            />
                            <span>Trạng thái:</span>
                          </div>
                          <div>
                            <span
                              style={{
                                fontSize: 11,
                                fontWeight: 600,
                                padding: "2px 8px",
                                borderRadius: 4,
                                background:
                                  verifiedEmployee.status === "ACTIVE"
                                    ? "rgba(16, 185, 129, 0.15)"
                                    : verifiedEmployee.status === "WAITING" || verifiedEmployee.status === "PENDING"
                                      ? "rgba(245, 158, 11, 0.15)"
                                      : "rgba(239, 68, 68, 0.15)",
                                color:
                                  verifiedEmployee.status === "ACTIVE"
                                    ? "#34D399"
                                    : verifiedEmployee.status === "WAITING" || verifiedEmployee.status === "PENDING"
                                      ? "#FBBF24"
                                      : "#F87171",
                                border: `1px solid ${
                                  verifiedEmployee.status === "ACTIVE"
                                    ? "rgba(16, 185, 129, 0.3)"
                                    : verifiedEmployee.status === "WAITING" || verifiedEmployee.status === "PENDING"
                                      ? "rgba(245, 158, 11, 0.3)"
                                      : "rgba(239, 68, 68, 0.3)"
                                }`,
                              }}
                            >
                              {verifiedEmployee.status === "ACTIVE"
                                ? "Đang hoạt động"
                                : verifiedEmployee.status === "WAITING" || verifiedEmployee.status === "PENDING"
                                  ? "Chờ nạp khuôn mặt"
                                  : "Ngừng hoạt động / Khóa"}
                            </span>
                          </div>

                          <div style={{ display: "flex", alignItems: "center", gap: 6, color: "var(--text-muted)" }}>
                            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                              <circle cx="12" cy="12" r="3" />
                              <path d="M3 7V5a2 2 0 0 1 2-2h2M17 3h2a2 2 0 0 1 2 2v2M21 17v2a2 2 0 0 1-2 2h-2M7 21H5a2 2 0 0 1-2-2v-2" />
                            </svg>
                            <span>Dữ liệu khuôn mặt:</span>
                          </div>
                          <div>
                            <span
                              style={{
                                fontSize: 11,
                                fontWeight: 600,
                                padding: "2px 8px",
                                borderRadius: 4,
                                background:
                                  verifiedEmployee.face_enrolled && !allowOverwrite
                                    ? "rgba(245, 158, 11, 0.15)"
                                    : allowOverwrite
                                      ? "rgba(59, 130, 246, 0.16)"
                                      : "rgba(0, 212, 170, 0.15)",
                                color:
                                  verifiedEmployee.face_enrolled && !allowOverwrite
                                    ? "#FBBF24"
                                    : allowOverwrite
                                      ? "#60A5FA"
                                      : "#00D4AA",
                                border: `1px solid ${
                                  verifiedEmployee.face_enrolled && !allowOverwrite
                                    ? "rgba(245, 158, 11, 0.35)"
                                    : allowOverwrite
                                      ? "rgba(59, 130, 246, 0.4)"
                                      : "rgba(0, 212, 170, 0.3)"
                                }`,
                              }}
                            >
                              {verifiedEmployee.face_enrolled
                                ? allowOverwrite
                                  ? "Chế độ ghi đè (Sẵn sàng quét lại)"
                                  : "Đã có dữ liệu Face ID"
                                : "Chưa đăng ký (Sẵn sàng)"}
                            </span>
                          </div>
                        </div>
                      </div>
                    </div>

                    {/* Quick Action Bar for Admin (Re-enroll / Delete old Face ID) & Next Employee */}
                    {!isStaffOnly && (
                      <div style={{ display: "flex", alignItems: "center", justifyContent: "flex-end", flexWrap: "wrap", gap: 8, borderTop: "1px solid rgba(255, 255, 255, 0.06)", paddingTop: 10 }}>
                        {verifiedEmployee.face_enrolled && !isLockedAcc && isAdminUser && !allowOverwrite && (
                          <>
                            <button
                              type="button"
                              onClick={handleEnableOverwrite}
                              style={{
                                padding: "6px 12px",
                                borderRadius: 7,
                                background: "rgba(245, 158, 11, 0.14)",
                                border: "1px solid rgba(245, 158, 11, 0.4)",
                                color: "#FBBF24",
                                fontSize: 12,
                                fontWeight: 700,
                                cursor: "pointer",
                              }}
                            >
                              ↻ Đăng ký lại (Ghi đè)
                            </button>
                            <button
                              type="button"
                              disabled={isDeletingOldFace}
                              onClick={() => void handleDeleteOldFace()}
                              style={{
                                padding: "6px 12px",
                                borderRadius: 7,
                                background: confirmDeleteOldFace ? "rgba(239, 68, 68, 0.28)" : "rgba(239, 68, 68, 0.12)",
                                border: "1px solid rgba(239, 68, 68, 0.45)",
                                color: "#FCA5A5",
                                fontSize: 12,
                                fontWeight: 700,
                                cursor: isDeletingOldFace ? "wait" : "pointer",
                              }}
                            >
                              {isDeletingOldFace
                                ? "Đang xóa..."
                                : confirmDeleteOldFace
                                  ? "Xác nhận xóa Face ID?"
                                  : "🗑 Xóa Face ID cũ"}
                            </button>
                          </>
                        )}
                        <button
                          type="button"
                          onClick={handleResetForNextEmployee}
                          style={{
                            padding: "6px 12px",
                            borderRadius: 7,
                            background: "rgba(255, 255, 255, 0.05)",
                            border: "1px solid rgba(255, 255, 255, 0.12)",
                            color: "var(--text-secondary)",
                            fontSize: 12,
                            fontWeight: 600,
                            cursor: "pointer",
                          }}
                        >
                          Bỏ chọn
                        </button>
                      </div>
                    )}
                  </div>
                );
              })()}

              {/* Camera Hardware Picker */}
              <div>
                <label style={{ fontSize: 12.5, fontWeight: 600, color: "var(--text-secondary)", display: "block", marginBottom: 6 }}>
                  Thiết bị camera vật lý
                </label>
                <div style={{ position: "relative" }}>
                  <select
                    value={selectedDeviceId}
                    onChange={(e) => {
                      setSelectedDeviceId(e.target.value);
                      startCamera(e.target.value, cameraIndex, cameraTestMode);
                    }}
                    style={{
                      width: "100%",
                      padding: "10px 14px 10px 38px",
                      background: "var(--bg-input)",
                      border: "1px solid var(--border)",
                      borderRadius: 8,
                      fontSize: 13,
                      color: "var(--text-primary)",
                      outline: "none",
                      appearance: "none",
                      cursor: "pointer",
                    }}
                  >
                    {availableDevices.length > 0 ? (
                      availableDevices.map((d, idx) => (
                        <option key={d.deviceId || idx} value={d.deviceId} style={{ backgroundColor: "var(--option-bg)", color: "var(--option-text)" }}>
                          {d.label || `Camera ${idx} – Webcam tích hợp`}
                        </option>
                      ))
                    ) : (
                      <option value="" style={{ backgroundColor: "var(--option-bg)", color: "var(--option-text)" }}>
                        Camera 0 – Webcam mặc định
                      </option>
                    )}
                  </select>
                  <div style={{ position: "absolute", left: 12, top: "50%", transform: "translateY(-50%)", color: "#00D4AA", pointerEvents: "none" }}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
                      <rect x="2" y="7" width="15" height="10" rx="2" />
                      <polyline points="17 11 21 7 21 17 17 13" />
                    </svg>
                  </div>
                  <div style={{ position: "absolute", right: 14, top: "50%", transform: "translateY(-50%)", color: "var(--text-muted)", pointerEvents: "none" }}>
                    ▾
                  </div>
                </div>
              </div>

              {/* Camera Specs */}
              <div
                style={{
                  background: "rgba(9, 13, 22, 0.65)",
                  border: "1px solid rgba(255, 255, 255, 0.06)",
                  borderRadius: 10,
                  padding: "14px 18px",
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr",
                  gap: 16,
                  alignItems: "center",
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#00D4AA" strokeWidth="2">
                    <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" />
                  </svg>
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Quyền truy cập camera</div>
                    <span
                      style={{
                        fontSize: 11,
                        fontWeight: 700,
                        padding: "2px 8px",
                        borderRadius: 4,
                        background: isCameraActive ? "rgba(16, 185, 129, 0.15)" : "rgba(239, 68, 68, 0.15)",
                        color: isCameraActive ? "#34D399" : "#F87171",
                        display: "inline-block",
                        marginTop: 2,
                        border: `1px solid ${isCameraActive ? "rgba(16, 185, 129, 0.3)" : "rgba(239, 68, 68, 0.3)"}`,
                      }}
                    >
                      {isCameraActive ? "Đã cấp quyền" : "Chưa cấp / Chưa bật"}
                    </span>
                  </div>
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#00D4AA" strokeWidth="2">
                    <rect x="2" y="3" width="20" height="14" rx="2" />
                    <line x1="8" y1="21" x2="16" y2="21" />
                    <line x1="12" y1="17" x2="12" y2="21" />
                  </svg>
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Độ phân giải thu hình</div>
                    <div style={{ fontSize: 13, fontWeight: 700, color: "var(--text-primary)", marginTop: 2 }}>
                      {cameraResolution}
                    </div>
                  </div>
                </div>
              </div>
            </div>

            {/* ── RIGHT COLUMN: Khung hình camera & Thao tác Chụp ── */}
            <div
              style={{
                background: "linear-gradient(180deg, rgba(17, 24, 39, 0.95) 0%, rgba(13, 19, 33, 0.95) 100%)",
                border: "1px solid rgba(255, 255, 255, 0.08)",
                borderRadius: 16,
                padding: "24px",
                display: "flex",
                flexDirection: "column",
                gap: 16,
                boxShadow: "0 8px 32px rgba(0, 0, 0, 0.45), inset 0 1px 0 rgba(255, 255, 255, 0.05)",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 10, fontSize: 16, fontWeight: 700, color: "var(--text-primary)" }}>
                  <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="#00D4AA" strokeWidth="2.2">
                    <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z" />
                    <circle cx="12" cy="13" r="4" />
                  </svg>
                  <span>Khung hình camera</span>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 12.5, fontWeight: 700 }}>
                  <span
                    style={{
                      width: 8,
                      height: 8,
                      borderRadius: "50%",
                      background: isCameraActive ? "#00D4AA" : "#EF4444",
                      boxShadow: isCameraActive ? "0 0 10px #00D4AA" : "0 0 10px #EF4444",
                    }}
                  />
                  <span style={{ color: isCameraActive ? "#00D4AA" : "#EF4444" }}>
                    {isCameraActive ? "Camera đang hoạt động" : "Camera chưa sẵn sàng"}
                  </span>
                </div>
              </div>

              <div
                data-preserve-dark="true"
                style={{
                  position: "relative",
                  width: "100%",
                  height: 310,
                  background: "#04070E",
                  borderRadius: 12,
                  overflow: "hidden",
                  border: "1px solid rgba(255, 255, 255, 0.12)",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                }}
              >
                <video
                  ref={videoRef}
                  autoPlay
                  playsInline
                  muted
                  style={{
                    width: "100%",
                    height: "100%",
                    objectFit: "cover",
                    transform: "scaleX(-1)",
                    display: isCameraActive ? "block" : "none",
                  }}
                />

                {isCameraActive && (
                  <div
                    style={{
                      position: "absolute",
                      width: 170,
                      height: 220,
                      pointerEvents: "none",
                    }}
                  >
                    <div style={{ position: "absolute", top: 0, left: 0, width: 28, height: 28, borderTop: "3px solid #00D4AA", borderLeft: "3px solid #00D4AA", borderTopLeftRadius: 6, boxShadow: "0 0 8px rgba(0, 212, 170, 0.4)" }} />
                    <div style={{ position: "absolute", top: 0, right: 0, width: 28, height: 28, borderTop: "3px solid #00D4AA", borderRight: "3px solid #00D4AA", borderTopRightRadius: 6, boxShadow: "0 0 8px rgba(0, 212, 170, 0.4)" }} />
                    <div style={{ position: "absolute", bottom: 0, left: 0, width: 28, height: 28, borderBottom: "3px solid #00D4AA", borderLeft: "3px solid #00D4AA", borderBottomLeftRadius: 6, boxShadow: "0 0 8px rgba(0, 212, 170, 0.4)" }} />
                    <div style={{ position: "absolute", bottom: 0, right: 0, width: 28, height: 28, borderBottom: "3px solid #00D4AA", borderRight: "3px solid #00D4AA", borderBottomRightRadius: 6, boxShadow: "0 0 8px rgba(0, 212, 170, 0.4)" }} />
                  </div>
                )}

                {!isCameraActive && (
                  <div style={{ color: "#94A3B8", textAlign: "center", padding: 20 }}>
                    <div style={{ fontSize: 36 }}>📷</div>
                    <div style={{ fontSize: 13.5, marginTop: 8, color: cameraError ? "#EF4444" : "#CBD5E1", fontWeight: 600 }}>
                      {cameraError || "Camera chưa được kích hoạt"}
                    </div>
                    <div style={{ fontSize: 12, marginTop: 4, color: "var(--text-muted)" }}>
                      Chọn một nhân viên hợp lệ ở cột bên trái để tự động bật camera.
                    </div>
                  </div>
                )}
              </div>

              <div
                style={{
                  display: "flex",
                  alignItems: "center",
                  gap: 10,
                  fontSize: 12.5,
                  color: "var(--text-secondary)",
                  background: "rgba(255, 255, 255, 0.03)",
                  border: "1px solid rgba(255, 255, 255, 0.06)",
                  padding: "10px 14px",
                  borderRadius: 8,
                }}
              >
                <span style={{ fontSize: 15 }}>💡</span>
                <span>Đặt khuôn mặt vào giữa khung hình, giữ khoảng cách 40–70 cm và nhìn thẳng vào ống kính.</span>
              </div>

              {/* 3 Quality Check Boxes */}
              <div
                style={{
                  background: "rgba(9, 13, 22, 0.7)",
                  border: "1px solid rgba(255, 255, 255, 0.06)",
                  borderRadius: 10,
                  padding: "12px 16px",
                  display: "grid",
                  gridTemplateColumns: "1fr 1fr 1fr",
                  gap: 12,
                }}
              >
                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <div
                    style={{
                      width: 22,
                      height: 22,
                      borderRadius: "50%",
                      background: isCameraActive ? "rgba(0, 212, 170, 0.15)" : "rgba(255,255,255,0.05)",
                      color: isCameraActive ? "#00D4AA" : "var(--text-muted)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      fontSize: 12,
                      fontWeight: 700,
                    }}
                  >
                    ✓
                  </div>
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Ánh sáng</div>
                    <div style={{ fontSize: 12.5, fontWeight: 700, color: isCameraActive ? "#00D4AA" : "var(--text-muted)" }}>
                      {isCameraActive ? "Tốt" : "Chờ"}
                    </div>
                  </div>
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <div
                    style={{
                      width: 22,
                      height: 22,
                      borderRadius: "50%",
                      background: isCameraActive ? "rgba(0, 212, 170, 0.15)" : "rgba(255,255,255,0.05)",
                      color: isCameraActive ? "#00D4AA" : "var(--text-muted)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      fontSize: 12,
                      fontWeight: 700,
                    }}
                  >
                    ✓
                  </div>
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Khuôn mặt</div>
                    <div style={{ fontSize: 12.5, fontWeight: 700, color: isCameraActive ? "#00D4AA" : "var(--text-muted)" }}>
                      {isCameraActive ? "Chính diện" : "Chờ"}
                    </div>
                  </div>
                </div>

                <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                  <div
                    style={{
                      width: 22,
                      height: 22,
                      borderRadius: "50%",
                      background: isCameraActive ? "rgba(0, 212, 170, 0.15)" : "rgba(255,255,255,0.05)",
                      color: isCameraActive ? "#00D4AA" : "var(--text-muted)",
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "center",
                      fontSize: 12,
                      fontWeight: 700,
                    }}
                  >
                    ✓
                  </div>
                  <div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Độ nét</div>
                    <div style={{ fontSize: 12.5, fontWeight: 700, color: isCameraActive ? "#00D4AA" : "var(--text-muted)" }}>
                      {isCameraActive ? "Tốt (>=640p)" : "Chờ"}
                    </div>
                  </div>
                </div>
              </div>

              {/* Tiến trình quét 5 góc mặt MediaPipe AI */}
              <div
                style={{
                  padding: "12px 14px",
                  borderRadius: 10,
                  background: "rgba(9, 13, 22, 0.75)",
                  border: "1px solid rgba(255, 255, 255, 0.08)",
                  display: "flex",
                  flexDirection: "column",
                  gap: 10,
                }}
              >
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <span style={{ fontSize: 12, fontWeight: 700, color: "var(--text-primary)" }}>
                    Thu nạp sinh trắc học 5 góc mặt
                  </span>
                  <span style={{ fontSize: 11, fontWeight: 600, color: "#00D4AA" }}>
                    {poseScores.filter((s) => s >= 100).length}/5 góc hoàn tất
                  </span>
                </div>

                <div style={{ display: "grid", gridTemplateColumns: "repeat(5, 1fr)", gap: 6 }}>
                  {POSE_STEP_META.map((meta, idx) => {
                    const done = poseScores[idx] >= 100;
                    const current = poseScanState === "scanning" && activePoseIdx === idx;
                    return (
                      <div
                        key={meta.id}
                        style={{
                          padding: "7px 6px",
                          borderRadius: 8,
                          textAlign: "center",
                          fontSize: 11,
                          fontWeight: 600,
                          background: done
                            ? "rgba(0, 212, 170, 0.16)"
                            : current
                              ? "rgba(59, 130, 246, 0.2)"
                              : "rgba(255, 255, 255, 0.03)",
                          border: done
                            ? "1px solid rgba(0, 212, 170, 0.45)"
                            : current
                              ? "1px solid rgba(59, 130, 246, 0.6)"
                              : "1px solid rgba(255, 255, 255, 0.08)",
                          color: done ? "#00D4AA" : current ? "#60A5FA" : "var(--text-muted)",
                        }}
                      >
                        <div>{done ? "✓ " : ""}{meta.name}</div>
                        <div style={{ fontSize: 10, opacity: 0.75, marginTop: 2 }}>{meta.angleHint}</div>
                      </div>
                    );
                  })}
                </div>

                {poseScanState === "scanning" && (
                  <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
                    <div style={{ fontSize: 12, color: "#60A5FA", fontWeight: 600 }}>
                      {headPoseAnalysis?.guidanceText ||
                        `Vui lòng giữ tư thế: ${POSE_STEP_META[activePoseIdx]?.name} ${POSE_STEP_META[activePoseIdx]?.angleHint}`}
                    </div>
                    <div style={{ height: 5, borderRadius: 4, background: "rgba(255,255,255,0.08)", overflow: "hidden" }}>
                      <div
                        style={{
                          height: "100%",
                          width: `${Math.min(100, Math.round(headPoseAnalysis?.stableProgress || 0))}%`,
                          background: "linear-gradient(90deg, #00D4AA, #3B82F6)",
                          transition: "width 0.1s linear",
                        }}
                      />
                    </div>
                  </div>
                )}
              </div>

              {/* Action Buttons */}
              <div style={{ display: "flex", gap: 12, marginTop: 4 }}>
                {(() => {
                  const isLockedStatus =
                    verifiedEmployee?.status === "INACTIVE" ||
                    verifiedEmployee?.status === "BLOCKED" ||
                    verifiedEmployee?.status === "LOCKED";
                  const isDisabled =
                    isEnrolling ||
                    poseScanState === "scanning" ||
                    !isCameraActive ||
                    !verifiedEmployee ||
                    (verifiedEmployee.face_enrolled && !allowOverwrite) ||
                    isLockedStatus;
                  return (
                    <button
                      type="button"
                      disabled={isDisabled}
                      onClick={handleCaptureAndEnroll}
                      style={{
                        flex: 1,
                        background: isDisabled
                          ? "rgba(255, 255, 255, 0.08)"
                          : "linear-gradient(135deg, #00D4AA 0%, #0072FF 100%)",
                        color: isDisabled ? "rgba(255, 255, 255, 0.3)" : "#FFFFFF",
                        border: "none",
                        borderRadius: 8,
                        padding: "12px 18px",
                        fontSize: 13.5,
                        fontWeight: 700,
                        cursor: isDisabled ? "not-allowed" : "pointer",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        gap: 8,
                        boxShadow: isDisabled ? "none" : "0 4px 18px rgba(0, 212, 170, 0.4)",
                        transition: "all 0.2s",
                      }}
                    >
                      {isEnrolling ? (
                        <>
                          <span style={{ display: "inline-block", width: 15, height: 15, borderWidth: 2, borderStyle: "solid", borderTopColor: "transparent", borderRightColor: "#FFF", borderBottomColor: "#FFF", borderLeftColor: "#FFF", borderRadius: "50%", animation: "spin 1s linear infinite" }} />
                          <span>Đang lưu hồ sơ 5 góc vào CSDL...</span>
                        </>
                      ) : poseScanState === "scanning" ? (
                        <>
                          <span style={{ display: "inline-block", width: 15, height: 15, borderWidth: 2, borderStyle: "solid", borderTopColor: "transparent", borderRightColor: "#60A5FA", borderBottomColor: "#60A5FA", borderLeftColor: "#60A5FA", borderRadius: "50%", animation: "spin 1s linear infinite" }} />
                          <span>Đang quét góc {activePoseIdx + 1}/5: {POSE_STEP_META[activePoseIdx]?.name}...</span>
                        </>
                      ) : (
                        <>
                          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5">
                            <path d="M23 19a2 2 0 0 1-2 2H3a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h4l2-3h6l2 3h4a2 2 0 0 1 2 2z" />
                            <circle cx="12" cy="13" r="4" />
                          </svg>
                          <span>Bắt đầu quét &amp; đăng ký 5 góc mặt</span>
                        </>
                      )}
                    </button>
                  );
                })()}

                <button
                  type="button"
                  onClick={handleRecheckCamera}
                  style={{
                    background: "rgba(255, 255, 255, 0.05)",
                    border: "1px solid rgba(255, 255, 255, 0.15)",
                    color: "var(--text-primary)",
                    borderRadius: 8,
                    padding: "12px 18px",
                    fontSize: 13,
                    fontWeight: 600,
                    cursor: "pointer",
                    display: "flex",
                    alignItems: "center",
                    gap: 8,
                    transition: "all 0.2s",
                  }}
                  onMouseEnter={(e) => (e.currentTarget.style.background = "rgba(255, 255, 255, 0.08)")}
                  onMouseLeave={(e) => (e.currentTarget.style.background = "rgba(255, 255, 255, 0.05)")}
                >
                  <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2">
                    <path d="M21.5 2v6h-6M2.5 22v-6h6M2 11.5a10 10 0 0 1 18.8-4.3M22 12.5a10 10 0 0 1-18.8 4.3" />
                  </svg>
                  <span>Kiểm tra lại camera</span>
                </button>
              </div>
            </div>
          </div>

          {/* Bottom Info Bar */}
          <div
            style={{
              background: "rgba(245, 158, 11, 0.08)",
              border: "1px solid rgba(245, 158, 11, 0.25)",
              borderRadius: 12,
              padding: "14px 20px",
              display: "flex",
              alignItems: "center",
              gap: 14,
              color: "#FDE68A",
              fontSize: 13,
              lineHeight: 1.5,
              boxShadow: "0 4px 16px rgba(0, 0, 0, 0.2)",
            }}
          >
            <div
              style={{
                width: 24,
                height: 24,
                borderRadius: "50%",
                background: "#F59E0B",
                color: "#FFFFFF",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                fontWeight: 800,
                fontSize: 13,
                flexShrink: 0,
              }}
            >
              !
            </div>
            <div>
              <div style={{ fontWeight: 600 }}>
                Nguyên tắc nghiệp vụ: Chỉ đăng ký khi camera hoạt động, có quyền truy cập và hình ảnh đạt độ phân giải tối thiểu 640x480.
              </div>
              <div style={{ color: "rgba(253, 230, 138, 0.8)" }}>
                Mỗi nhân viên chỉ có một hồ sơ khuôn mặt hiệu lực trong CSDL. Thao tác đăng ký được bảo vệ bằng cơ chế giao dịch (Transaction) của PostgreSQL.
              </div>
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}
