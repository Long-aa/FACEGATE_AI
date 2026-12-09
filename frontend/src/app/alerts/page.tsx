"use client";

import React, { useState, useEffect, useCallback, useRef, useSyncExternalStore } from "react";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { api, ApiAlertItem } from "@/lib/api";
import { getSession, normalizeRole } from "@/lib/auth";
import { toast } from "@/components/ui/ToastNotification";
import { confirmAction } from "@/components/ui/ConfirmDialog";
import { useRealtimeEvents, RealtimeEventPayload } from "@/lib/useRealtimeEvents";
import { soundEngine } from "@/lib/soundEngine";

const emptySubscribe = () => () => {};

type Severity = "CRITICAL" | "WARNING" | "INFO";
type Priority = "P1" | "P2" | "P3" | "P4";
type AlertStatus = "UNRESOLVED" | "INVESTIGATING" | "ESCALATED" | "PENDING" | "RESOLVED" | "FALSE_POSITIVE";

interface TimelineEntry {
  id: string;
  event_type: string;
  actor_name?: string | null;
  message: string;
  created_at?: string | null;
}

interface Alert {
  id: string;
  type: string;
  description: string;
  location: string;
  camera: string;
  doorId?: string | null;
  doorName: string;
  time: string;
  timestampIso?: string;
  severity: Severity;
  priority: Priority;
  category: string;
  status: AlertStatus;
  occurrenceCount: number;
  snapshotUrl?: string | null;
  assignedToId?: string | null;
  assignedTo?: string | null;
  acknowledgedBy?: string | null;
  acknowledgedAt?: string | null;
  resolvedAt?: string | null;
  ackDueAt?: string | null;
  resolveDueAt?: string | null;
  escalationLevel: number;
  resolutionCode?: string | null;
  resolutionNote?: string | null;
  mttaSeconds?: number | null;
  mttrSeconds?: number | null;
  playbookSteps: string[];
}

interface SlaPolicy {
  priority: string;
  name: string;
  ack_sla_seconds: number;
  resolve_sla_seconds: number;
  channels: string[];
  playbook_steps: string[];
}

interface OperatorOption {
  id: string;
  full_name: string;
  role: string;
  employee_id?: string;
}

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function resolveMediaUrl(url?: string | null): string | null {
  if (!url) return null;
  if (url.startsWith("http://") || url.startsWith("https://") || url.startsWith("data:")) {
    return url;
  }
  return `${API_BASE_URL}${url.startsWith("/") ? "" : "/"}${url}`;
}

const priorityConfig: Record<Priority, { label: string; color: string; bg: string; border: string; slaHint: string }> = {
  P1: {
    label: "P1 • KHẨN CẤP",
    color: "#EF4444",
    bg: "rgba(239,68,68,0.14)",
    border: "rgba(239,68,68,0.4)",
    slaHint: "Phản hồi ≤ 30s • Xử lý ≤ 5m",
  },
  P2: {
    label: "P2 • NGUY CƠ CAO",
    color: "#F97316",
    bg: "rgba(249,115,22,0.14)",
    border: "rgba(249,115,22,0.4)",
    slaHint: "Phản hồi ≤ 2m • Xử lý ≤ 15m",
  },
  P3: {
    label: "P3 • VẬN HÀNH",
    color: "#EAB308",
    bg: "rgba(234,179,8,0.12)",
    border: "rgba(234,179,8,0.35)",
    slaHint: "Phản hồi ≤ 5m • Xử lý ≤ 30m",
  },
  P4: {
    label: "P4 • THÔNG TIN",
    color: "#3B82F6",
    bg: "rgba(59,130,246,0.12)",
    border: "rgba(59,130,246,0.35)",
    slaHint: "Phản hồi ≤ 15m • Xử lý ≤ 24h",
  },
};

const statusConfig: Record<AlertStatus, { label: string; color: string; bg: string; border: string }> = {
  UNRESOLVED: { label: "UNRESOLVED", color: "#EF4444", bg: "rgba(239,68,68,0.12)", border: "rgba(239,68,68,0.3)" },
  ESCALATED: { label: "LEO THANG (ESCALATED)", color: "#F43F5E", bg: "rgba(244,63,94,0.18)", border: "rgba(244,63,94,0.45)" },
  INVESTIGATING: { label: "ĐANG XỬ LÝ", color: "#F97316", bg: "rgba(249,115,22,0.12)", border: "rgba(249,115,22,0.3)" },
  PENDING: { label: "CHỜ XỬ LÝ", color: "var(--text-muted)", bg: "rgba(255,255,255,0.06)", border: "rgba(255,255,255,0.1)" },
  RESOLVED: { label: "ĐÃ GIẢI QUYẾT", color: "#22C55E", bg: "rgba(34,197,94,0.12)", border: "rgba(34,197,94,0.3)" },
  FALSE_POSITIVE: { label: "BÁO ĐỘNG GIẢ", color: "#94A3B8", bg: "rgba(148,163,184,0.12)", border: "rgba(148,163,184,0.3)" },
};

function formatDurationSeconds(sec: number): string {
  const abs = Math.abs(Math.floor(sec));
  const hrs = Math.floor(abs / 3600);
  const mins = Math.floor((abs % 3600) / 60);
  const secs = abs % 60;
  if (hrs > 0) {
    return `${hrs}h ${String(mins).padStart(2, "0")}m`;
  }
  return `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
}

function getSlaCountdown(alert: Alert, nowMs: number): { label: string; breached: boolean; urgent: boolean; targetLabel: string } {
  if (alert.status === "RESOLVED" || alert.status === "FALSE_POSITIVE") {
    const mttr = alert.mttrSeconds !== null && alert.mttrSeconds !== undefined ? formatDurationSeconds(alert.mttrSeconds) : "Đã đóng";
    return { label: `MTTR: ${mttr}`, breached: false, urgent: false, targetLabel: "Hoàn tất" };
  }
  const targetIso = !alert.acknowledgedAt && alert.ackDueAt ? alert.ackDueAt : alert.resolveDueAt;
  const targetLabel = !alert.acknowledgedAt && alert.ackDueAt ? "SLA Nhận việc" : "SLA Hoàn tất";
  if (!targetIso) {
    return { label: "Không giới hạn", breached: false, urgent: false, targetLabel };
  }
  const diffSec = Math.floor((new Date(targetIso).getTime() - nowMs) / 1000);
  if (diffSec <= 0) {
    return { label: `QUÁ HẠN +${formatDurationSeconds(diffSec)}`, breached: true, urgent: true, targetLabel };
  }
  return {
    label: `Còn ${formatDurationSeconds(diffSec)}`,
    breached: false,
    urgent: diffSec <= 30,
    targetLabel,
  };
}

export default function AlertsPage() {
  const [alerts, setAlerts] = useState<Alert[]>([]);
  const [loading, setLoading] = useState(true);
  const [hovered, setHovered] = useState<string | null>(null);
  const [selectedAlert, setSelectedAlert] = useState<Alert | null>(null);
  const [timelines, setTimelines] = useState<TimelineEntry[]>([]);
  const [operators, setOperators] = useState<OperatorOption[]>([]);
  const [policies, setPolicies] = useState<SlaPolicy[]>([]);
  const [showPolicyModal, setShowPolicyModal] = useState(false);
  const isClient = useSyncExternalStore(emptySubscribe, () => true, () => false);
  const isAdmin = isClient && normalizeRole(getSession()?.user?.role) === "ADMIN";
  const [isSirenPlaying, setIsSirenPlaying] = useState(false);
  const selectedAlertIdRef = useRef<string | null>(null);

  useEffect(() => {
    return soundEngine.subscribe((st) => setIsSirenPlaying(st.isSirenPlaying));
  }, []);

  const [priorityFilter, setPriorityFilter] = useState<"ALL" | Priority>("ALL");
  const [statusFilter, setStatusFilter] = useState<"ALL" | AlertStatus>("ALL");
  const [timeRange, setTimeRange] = useState<"24h" | "7d" | "30d" | "all">("all");

  const [resolutionCode, setResolutionCode] = useState<string>("CONFIRMED_THREAT");
  const [resolutionNote, setResolutionNote] = useState("");
  const [newTimelineNote, setNewTimelineNote] = useState("");
  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const [dbCounts, setDbCounts] = useState({
    total: 0,
    p1: 0,
    p2: 0,
    p3: 0,
    p4: 0,
    escalated: 0,
    slaBreached: 0,
    unresolved: 0,
  });
  const [slaMetrics, setSlaMetrics] = useState<{
    avg_mtta_seconds: number | null;
    avg_mttr_seconds: number | null;
    sla_compliance_rate: number;
  }>({ avg_mtta_seconds: null, avg_mttr_seconds: null, sla_compliance_rate: 100 });

  useEffect(() => {
    const timer = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    selectedAlertIdRef.current = selectedAlert?.id ?? null;
  }, [selectedAlert?.id]);

  const mapAlertDto = useCallback((a: ApiAlertItem): Alert => {
    const sev: Severity = a.severity === "CRITICAL" ? "CRITICAL" : a.severity === "WARNING" ? "WARNING" : "INFO";
    const prio: Priority =
      a.priority === "P1" || a.priority === "P2" || a.priority === "P3" || a.priority === "P4"
        ? a.priority
        : sev === "CRITICAL"
        ? "P1"
        : sev === "WARNING"
        ? "P3"
        : "P4";
    const validStatuses: AlertStatus[] = ["UNRESOLVED", "INVESTIGATING", "ESCALATED", "PENDING", "RESOLVED", "FALSE_POSITIVE"];
    const stat: AlertStatus = a.status && validStatuses.includes(a.status as AlertStatus) ? (a.status as AlertStatus) : "UNRESOLVED";
    const ts = a.timestamp || a.created_at;
    return {
      id: a.id,
      type: a.alert_type || "Cảnh báo an ninh",
      description: a.description || "Phát hiện sự kiện bất thường",
      location: a.location || "Cổng chính",
      camera: a.camera_name || "CAM-01",
      doorId: a.door_id || null,
      doorName: a.door_name || a.location || "Cửa chính",
      time: ts ? new Date(ts).toLocaleTimeString("vi-VN") : "--:--:--",
      timestampIso: ts,
      severity: sev,
      priority: prio,
      category: a.category || "ACCESS_VIOLATION",
      status: stat,
      occurrenceCount: a.occurrence_count || 1,
      snapshotUrl: a.snapshot_url || null,
      assignedToId: a.assigned_to_id || null,
      assignedTo: a.assigned_to || null,
      acknowledgedBy: a.acknowledged_by || null,
      acknowledgedAt: a.acknowledged_at || null,
      resolvedAt: a.resolved_at || null,
      ackDueAt: a.ack_due_at || null,
      resolveDueAt: a.resolve_due_at || null,
      escalationLevel: a.escalation_level || 0,
      resolutionCode: a.resolution_code || null,
      resolutionNote: a.resolution_note || null,
      mttaSeconds: a.mtta_seconds ?? null,
      mttrSeconds: a.mttr_seconds ?? null,
      playbookSteps: Array.isArray(a.playbook_steps) ? a.playbook_steps : [],
    };
  }, []);

  const loadAlerts = useCallback(async () => {
    setLoading(true);
    try {
      const [data, metricsRes] = await Promise.all([
        api.alerts.list({
          priority: priorityFilter !== "ALL" ? priorityFilter : undefined,
          status: statusFilter !== "ALL" ? statusFilter : undefined,
          time_range: timeRange !== "all" ? timeRange : undefined,
        }),
        api.alerts.getSlaMetrics(timeRange).catch(() => null),
      ]);

      if (data && data.total !== undefined) {
        setDbCounts({
          total: data.total ?? 0,
          p1: data.p1_count ?? 0,
          p2: data.p2_count ?? 0,
          p3: data.p3_count ?? 0,
          p4: data.p4_count ?? 0,
          escalated: data.escalated_count ?? 0,
          slaBreached: data.sla_breached_count ?? 0,
          unresolved: data.unresolved_count ?? 0,
        });
      }
      if (metricsRes) {
        setSlaMetrics({
          avg_mtta_seconds: metricsRes.avg_mtta_seconds ?? null,
          avg_mttr_seconds: metricsRes.avg_mttr_seconds ?? null,
          sla_compliance_rate: metricsRes.sla_compliance_rate ?? 100,
        });
      }

      const alertItems = Array.isArray(data) ? data : Array.isArray(data?.items) ? data.items : [];
      const mapped: Alert[] = alertItems.map(mapAlertDto);
      setAlerts(mapped);
      setSelectedAlert((prev) => {
        if (prev) {
          const match = mapped.find((m) => m.id === prev.id);
          if (match) return match;
        }
        return mapped.length > 0 ? mapped[0] : null;
      });
    } catch (err) {
      console.error("Failed to load alerts from DB:", err);
    } finally {
      setLoading(false);
    }
  }, [priorityFilter, statusFilter, timeRange, mapAlertDto]);

  const loadAlertDetail = useCallback(async (alertId: string) => {
    try {
      const detail = await api.alerts.get(alertId);
      setTimelines(Array.isArray(detail?.timelines) ? detail.timelines : []);
    } catch {
      setTimelines([]);
    }
  }, []);

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => {
      if (active) void loadAlerts();
    });
    return () => {
      active = false;
    };
  }, [loadAlerts]);

  useEffect(() => {
    api.alerts.getOperators().then((ops) => setOperators(Array.isArray(ops) ? ops : [])).catch(() => {});
    api.alerts.getPolicies().then((pols) => setPolicies(Array.isArray(pols) ? pols : [])).catch(() => {});
  }, []);

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => {
      if (!active) return;
      if (selectedAlert?.id) {
        void loadAlertDetail(selectedAlert.id);
      } else {
        setTimelines([]);
      }
    });
    return () => {
      active = false;
    };
  }, [selectedAlert?.id, selectedAlert?.status, selectedAlert?.occurrenceCount, loadAlertDetail]);

  useRealtimeEvents(
    useCallback(
      (event: RealtimeEventPayload) => {
        if (
          event.type === "ALERT_NEW" ||
          event.type === "ALERT_UPDATED" ||
          event.type === "ALERT_ESCALATED" ||
          event.type === "ALERT_ACKNOWLEDGED_ALL"
        ) {
          void loadAlerts();
          const currentSelectedId = selectedAlertIdRef.current;
          if (currentSelectedId && event.data?.id === currentSelectedId) {
            void loadAlertDetail(currentSelectedId);
          }
        }
      },
      [loadAlerts, loadAlertDetail]
    )
  );

  const handleAcknowledge = async (id: string) => {
    try {
      await api.alerts.acknowledge(id);
      const target = alerts.find((a) => a.id === id);
      if (target?.doorId) {
        soundEngine.stopSource(`door:${target.doorId}`);
      } else {
        soundEngine.stop();
      }
      soundEngine.play("P4");
      toast.info("Đã tiếp nhận xử lý sự cố (MTTA đã ghi nhận).", "TIẾP NHẬN SOC");
      await loadAlerts();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Lỗi khi tiếp nhận cảnh báo.", "THAO TẤT THẤT BẠI");
    }
  };

  const handleAssign = async (id: string, assignedToId: string) => {
    if (!assignedToId) return;
    try {
      await api.alerts.assign(id, assignedToId);
      toast.success("Đã phân công trực ca xử lý sự cố.", "PHÂN CÔNG SOC");
      await loadAlerts();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể phân công người xử lý.", "LỖI");
    }
  };

  const handleAddNote = async (id: string) => {
    if (!newTimelineNote.trim()) return;
    try {
      await api.alerts.addNote(id, newTimelineNote.trim());
      setNewTimelineNote("");
      await loadAlertDetail(id);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể thêm ghi chú.", "LỖI");
    }
  };

  const handleAckAll = async () => {
    try {
      const res = await api.alerts.acknowledgeAll();
      const acked = res?.acknowledged_count ?? 0;
      const skipped = res?.skipped_high_priority_count ?? 0;
      if (skipped > 0) {
        toast.warning(
          `Đã xác nhận ${acked} cảnh báo P3/P4. Bỏ qua ${skipped} sự cố P1/P2 (bắt buộc xử lý riêng).`,
          "XÁC NHẬN HÀNG LOẠT"
        );
      } else {
        toast.success(`Đã xác nhận ${acked} cảnh báo P3/P4.`, "XÁC NHẬN CẢNH BÁO");
      }
      await loadAlerts();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Lỗi khi xác nhận cảnh báo trong CSDL.", "THAO TÁC THẤT BẠI");
    }
  };

  const handleResolve = async (alertObj: Alert, customNote?: string, code?: string) => {
    const noteText = (customNote ?? resolutionNote).trim();
    if ((alertObj.priority === "P1" || alertObj.priority === "P2") && noteText.length < 3) {
      setSelectedAlert(alertObj);
      toast.warning(`Sự cố ${alertObj.priority} bắt buộc nhập biên bản xử lý (tối thiểu 3 ký tự) ở bảng bên phải!`, "THIẾU BIÊN BẢN SLA");
      return;
    }
    try {
      const finalNote = noteText || "Đã kiểm tra & xác nhận an toàn bởi Quản trị viên";
      await api.alerts.resolve(alertObj.id, finalNote, code || resolutionCode);
      setResolutionNote("");
      if (alertObj.doorId) {
        soundEngine.stopSource(`door:${alertObj.doorId}`);
      } else {
        soundEngine.stop();
      }
      soundEngine.play("GRANTED");
      toast.success("Đã đóng sự cố và ghi nhận MTTR thành công!", "HOÀN TẤT XỬ LÝ");
      await loadAlerts();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Lỗi khi cập nhật trạng thái cảnh báo.", "THAO TÁC THẤT BẠI");
    }
  };

  const handleQuickDoorAction = async (doorId: string, action: "lock" | "unlock") => {
    try {
      if (action === "lock") {
        await api.doors.lock(doorId);
        soundEngine.play("P1");
        toast.success("Đã gửi lệnh KHÓA CỬA khẩn cấp.", "ĐIỀU KHIỂN CỬA");
      } else {
        const confirmed = await confirmAction({
          title: "Xác nhận Mở Cửa Thủ Công",
          message: "Bạn đang gửi lệnh mở khóa rơ-le từ Trung tâm Cảnh báo SOC.",
          detail: "Thao tác này sẽ được ghi nhận vào Nhật ký Kiểm toán (Audit Log) kèm tên người thực hiện.",
          tone: "warning",
          icon: "🔓",
          confirmText: "Mở cửa ngay",
          cancelText: "Hủy bỏ",
        });
        if (!confirmed) return;
        await api.doors.unlock(doorId);
        soundEngine.play("GRANTED");
        toast.warning("Đã gửi lệnh MỞ CỬA THỦ CÔNG (có ghi Audit Log).", "ĐIỀU KHIỂN CỬA");
      }
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể điều khiển cửa.", "LỖI THIẾT BỊ");
    }
  };

  const handleSavePolicy = async (pol: SlaPolicy) => {
    try {
      await api.alerts.updatePolicy(pol.priority, {
        ack_sla_seconds: pol.ack_sla_seconds,
        resolve_sla_seconds: pol.resolve_sla_seconds,
      });
      toast.success(`Đã cập nhật SLA cho mức ${pol.priority}.`, "CHÍNH SÁCH SLA");
      const refreshed = await api.alerts.getPolicies();
      setPolicies(Array.isArray(refreshed) ? refreshed : []);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể cập nhật chính sách SLA.", "LỖI");
    }
  };

  return (
    <div style={{ display: "flex", height: "100vh", background: "var(--bg-primary)", overflow: "hidden" }}>
      <Sidebar />
      <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <TopBar />
        <main style={{ flex: 1, overflowY: "auto", padding: "24px", display: "flex", flexDirection: "column", gap: 18 }}>
          {/* Header */}
          <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
            <div>
              <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--text-primary)" }}>
                Trung tâm Điều phối Sự cố An ninh (SOC Alert Console)
              </h1>
              <p style={{ color: "var(--text-muted)", marginTop: 4, fontSize: 13 }}>
                Phân tầng P1–P4 theo chuẩn PACS thực tế, đếm ngược SLA theo thời gian thực & tự động leo thang khi quá hạn.
              </p>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <select
                value={timeRange}
                onChange={(e) => setTimeRange(e.target.value as "24h" | "7d" | "30d" | "all")}
                style={{ padding: "8px 12px", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 10, color: "var(--text-secondary)", fontSize: 12, cursor: "pointer", outline: "none" }}
              >
                <option value="all">Toàn bộ thời gian</option>
                <option value="24h">24 giờ qua</option>
                <option value="7d">7 ngày qua</option>
                <option value="30d">30 ngày qua</option>
              </select>
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value as "ALL" | AlertStatus)}
                style={{ padding: "8px 12px", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 10, color: "var(--text-secondary)", fontSize: 12, cursor: "pointer", outline: "none" }}
              >
                <option value="ALL">Tất cả trạng thái</option>
                <option value="UNRESOLVED">Chưa xử lý (UNRESOLVED)</option>
                <option value="ESCALATED">Quá hạn / Leo thang (ESCALATED)</option>
                <option value="INVESTIGATING">Đang điều tra (INVESTIGATING)</option>
                <option value="RESOLVED">Đã giải quyết (RESOLVED)</option>
                <option value="FALSE_POSITIVE">Báo động giả (FALSE_POSITIVE)</option>
              </select>
              <select
                value={priorityFilter}
                onChange={(e) => setPriorityFilter(e.target.value as "ALL" | Priority)}
                style={{ padding: "8px 12px", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 10, color: "var(--text-secondary)", fontSize: 12, cursor: "pointer", outline: "none" }}
              >
                <option value="ALL">Tất cả cấp độ (P1–P4)</option>
                <option value="P1">P1 — Khẩn cấp (≤ 30s)</option>
                <option value="P2">P2 — Nguy cơ cao (≤ 2m)</option>
                <option value="P3">P3 — Vận hành (≤ 5m)</option>
                <option value="P4">P4 — Thông tin (≤ 15m)</option>
              </select>
              {isSirenPlaying && (
                <button
                  onClick={() => soundEngine.stop()}
                  style={{ padding: "8px 14px", background: "#EF4444", border: "1px solid #FCA5A5", borderRadius: 10, color: "#FFFFFF", fontSize: 12, fontWeight: 700, cursor: "pointer", boxShadow: "0 0 12px rgba(239,68,68,0.5)" }}
                >
                  ⏹ Tắt còi khẩn cấp
                </button>
              )}
              {isAdmin && (
                <button
                  onClick={() => setShowPolicyModal(true)}
                  style={{ padding: "8px 12px", background: "rgba(59,130,246,0.12)", border: "1px solid rgba(59,130,246,0.3)", borderRadius: 10, color: "var(--accent-blue)", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
                >
                  ⚙ Chính sách SLA
                </button>
              )}
              <button
                onClick={handleAckAll}
                title="Chỉ xác nhận hàng loạt cho P3/P4; P1/P2 phải xử lý riêng"
                style={{ display: "flex", alignItems: "center", gap: 6, padding: "8px 14px", background: "rgba(239,68,68,0.1)", border: "1px solid rgba(239,68,68,0.25)", borderRadius: 10, color: "var(--accent-red)", fontSize: 12, fontWeight: 500, cursor: "pointer" }}
              >
                Xác nhận nhanh P3/P4
              </button>
            </div>
          </div>

          {/* SOC KPI Strip */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(5, minmax(0, 1fr))", gap: 12 }}>
            {[
              { label: "P1 KHẨN CẤP (≤ 30S)", value: dbCounts.p1, sub: "Phá khóa / Giả mạo", color: "#EF4444", border: "rgba(239,68,68,0.35)", bg: "rgba(239,68,68,0.08)" },
              { label: "P2 NGUY CƠ CAO (≤ 2M)", value: dbCounts.p2, sub: "Thiết bị / Lặp lại", color: "#F97316", border: "rgba(249,115,22,0.35)", bg: "rgba(249,115,22,0.08)" },
              { label: "LEO THANG / QUÁ HẠN SLA", value: dbCounts.slaBreached || dbCounts.escalated, sub: `${dbCounts.escalated} đã leo thang`, color: "#F43F5E", border: "rgba(244,63,94,0.35)", bg: "rgba(244,63,94,0.08)" },
              { label: "P3 & P4 VẬN HÀNH", value: dbCounts.p3 + dbCounts.p4, sub: `Tổng ${dbCounts.total} sự cố`, color: "#3B82F6", border: "rgba(59,130,246,0.3)", bg: "rgba(59,130,246,0.06)" },
              {
                label: "ĐẠT CHUẨN SLA",
                value: `${slaMetrics.sla_compliance_rate}%`,
                sub: `MTTA ${slaMetrics.avg_mtta_seconds !== null ? `${slaMetrics.avg_mtta_seconds}s` : "--"} • MTTR ${slaMetrics.avg_mttr_seconds !== null ? `${slaMetrics.avg_mttr_seconds}s` : "--"}`,
                color: "#22C55E",
                border: "rgba(34,197,94,0.3)",
                bg: "rgba(34,197,94,0.06)",
              },
            ].map((stat) => (
              <div key={stat.label} style={{ background: stat.bg, border: `1px solid ${stat.border}`, borderRadius: 14, padding: "14px 16px" }}>
                <div style={{ fontSize: 10, fontWeight: 700, color: stat.color, letterSpacing: "0.08em", marginBottom: 6 }}>{stat.label}</div>
                <div style={{ fontSize: 28, fontWeight: 800, color: stat.color, lineHeight: 1.1 }}>{stat.value}</div>
                <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 6 }}>{stat.sub}</div>
              </div>
            ))}
          </div>

          {/* Main SOC Split Layout */}
          <div style={{ display: "flex", gap: 18, flex: 1, minHeight: 0 }}>
            {/* Alerts Table */}
            <div style={{ flex: 1, background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, overflow: "hidden", display: "flex", flexDirection: "column" }}>
              <div style={{ padding: "14px 18px", borderBottom: "1px solid var(--border)", display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>Hàng đợi Sự cố An ninh</div>
                <span style={{ fontSize: 11.5, color: "var(--text-muted)" }}>{alerts.length} bản ghi đang hiển thị</span>
              </div>
              <div style={{ overflowY: "auto", flex: 1 }}>
                <table style={{ width: "100%", borderCollapse: "collapse" }}>
                  <thead>
                    <tr style={{ borderBottom: "1px solid var(--border)" }}>
                      {["MỨC ĐỘ", "SỰ CỐ & VỊ TRÍ", "SLA ĐẾM NGƯỢC", "TRẠNG THÁI", "PHÂN CÔNG", "HÀNH ĐỘNG"].map((h) => (
                        <th key={h} style={{ padding: "10px 12px", textAlign: "left", fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.08em", whiteSpace: "nowrap" }}>{h}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {loading ? (
                      <tr>
                        <td colSpan={6} style={{ padding: "30px", textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>
                          Đang tải danh sách sự cố từ CSDL...
                        </td>
                      </tr>
                    ) : alerts.length === 0 ? (
                      <tr>
                        <td colSpan={6} style={{ padding: "30px", textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>
                          Không có cảnh báo phù hợp với bộ lọc hiện tại.
                        </td>
                      </tr>
                    ) : (
                      alerts.map((alert) => {
                        const prio = priorityConfig[alert.priority];
                        const stat = statusConfig[alert.status];
                        const sla = getSlaCountdown(alert, nowMs);
                        const isSelected = selectedAlert?.id === alert.id;
                        return (
                          <tr
                            key={alert.id}
                            onClick={() => setSelectedAlert(alert)}
                            onMouseEnter={() => setHovered(alert.id)}
                            onMouseLeave={() => setHovered(null)}
                            style={{
                              borderBottom: "1px solid var(--border)",
                              background: isSelected ? "rgba(0,212,170,0.07)" : hovered === alert.id ? "rgba(255,255,255,0.025)" : "transparent",
                              transition: "background 0.15s",
                              cursor: "pointer",
                            }}
                          >
                            <td style={{ padding: "12px" }}>
                              <div style={{ display: "inline-flex", alignItems: "center", gap: 6, padding: "4px 9px", borderRadius: 7, background: prio.bg, border: `1px solid ${prio.border}`, color: prio.color, fontSize: 11, fontWeight: 800, whiteSpace: "nowrap" }}>
                                {alert.priority}
                                {alert.escalationLevel > 0 && <span style={{ fontSize: 10 }}>• L{alert.escalationLevel}</span>}
                              </div>
                            </td>
                            <td style={{ padding: "12px" }}>
                              <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                                <span style={{ fontSize: 13, fontWeight: 600, color: prio.color }}>{alert.type}</span>
                                {alert.occurrenceCount > 1 && (
                                  <span style={{ fontSize: 10.5, fontWeight: 800, padding: "1px 6px", borderRadius: 99, background: "rgba(249,115,22,0.18)", color: "#F97316" }}>
                                    ×{alert.occurrenceCount}
                                  </span>
                                )}
                              </div>
                              <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>
                                {alert.doorName} ({alert.camera}) • {alert.time}
                              </div>
                            </td>
                            <td style={{ padding: "12px", whiteSpace: "nowrap" }}>
                              <div style={{ fontSize: 11.5, fontWeight: 700, color: sla.breached ? "#EF4444" : sla.urgent ? "#F97316" : "var(--text-secondary)" }}>
                                {sla.label}
                              </div>
                              <div style={{ fontSize: 10, color: "var(--text-muted)" }}>{sla.targetLabel}</div>
                            </td>
                            <td style={{ padding: "12px" }}>
                              <span style={{ fontSize: 10.5, fontWeight: 700, padding: "4px 8px", borderRadius: 6, background: stat.bg, color: stat.color, border: `1px solid ${stat.border}`, whiteSpace: "nowrap" }}>
                                {stat.label}
                              </span>
                            </td>
                            <td style={{ padding: "12px", fontSize: 12, color: "var(--text-secondary)" }}>
                              {alert.assignedTo || alert.acknowledgedBy || <span style={{ color: "var(--text-muted)" }}>Chưa phân công</span>}
                            </td>
                            <td style={{ padding: "12px" }}>
                              {alert.status === "UNRESOLVED" || alert.status === "ESCALATED" ? (
                                <div style={{ display: "flex", gap: 6 }}>
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handleAcknowledge(alert.id); }}
                                    style={{ padding: "5px 9px", background: "rgba(249,115,22,0.12)", border: "1px solid rgba(249,115,22,0.3)", borderRadius: 6, color: "#F97316", fontSize: 11, fontWeight: 600, cursor: "pointer", whiteSpace: "nowrap" }}
                                  >
                                    Nhận việc
                                  </button>
                                  <button
                                    onClick={(e) => { e.stopPropagation(); handleResolve(alert); }}
                                    style={{ padding: "5px 9px", background: "rgba(59,130,246,0.12)", border: "1px solid rgba(59,130,246,0.28)", borderRadius: 6, color: "var(--accent-blue)", fontSize: 11, fontWeight: 600, cursor: "pointer", whiteSpace: "nowrap" }}
                                  >
                                    Đóng
                                  </button>
                                </div>
                              ) : alert.status === "INVESTIGATING" || alert.status === "PENDING" ? (
                                <button
                                  onClick={(e) => { e.stopPropagation(); handleResolve(alert); }}
                                  style={{ padding: "5px 10px", background: "rgba(59,130,246,0.12)", border: "1px solid rgba(59,130,246,0.28)", borderRadius: 6, color: "var(--accent-blue)", fontSize: 11, fontWeight: 600, cursor: "pointer", whiteSpace: "nowrap" }}
                                >
                                  Hoàn tất
                                </button>
                              ) : (
                                <span style={{ fontSize: 11, color: "#22C55E", fontWeight: 600 }}>✓ {alert.resolutionCode || "RESOLVED"}</span>
                              )}
                            </td>
                          </tr>
                        );
                      })
                    )}
                  </tbody>
                </table>
              </div>
            </div>

            {/* Right Panel: Evidence, Playbook, Assign & Audit Timeline */}
            <div style={{ width: 370, background: "var(--bg-card)", border: "1px solid rgba(239,68,68,0.25)", borderRadius: 14, overflowY: "auto", flexShrink: 0, display: "flex", flexDirection: "column" }}>
              <div style={{ padding: "10px 14px", borderBottom: "1px solid var(--border)", display: "flex", alignItems: "center", justifyContent: "space-between", background: "rgba(239,68,68,0.05)" }}>
                <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                  <div style={{ width: 7, height: 7, borderRadius: "50%", background: "var(--accent-red)", animation: "blink 1s infinite" }} />
                  <span style={{ fontSize: 11, fontWeight: 800, color: "var(--accent-red)", letterSpacing: "0.08em" }}>
                    HỒ SƠ SỰ CỐ {selectedAlert ? `[${selectedAlert.priority}]` : ""}
                  </span>
                </div>
                <span style={{ fontSize: 11, color: "var(--text-muted)", fontWeight: 600 }}>{selectedAlert?.camera || "CAM-01"}</span>
              </div>

              {/* Evidence Footage */}
              <div style={{ position: "relative", background: "#050d18", height: 165, overflow: "hidden", flexShrink: 0 }}>
                {resolveMediaUrl(selectedAlert?.snapshotUrl) ? (
                  <img
                    src={resolveMediaUrl(selectedAlert?.snapshotUrl)!}
                    alt="Alert Snapshot Evidence"
                    style={{ width: "100%", height: "100%", objectFit: "cover", display: "block" }}
                  />
                ) : (
                  <>
                    <div style={{ position: "absolute", inset: 0, background: "radial-gradient(ellipse at 60% 40%, #0d1a2c, #050d18)" }} />
                    <div style={{ position: "absolute", inset: 0, backgroundImage: "linear-gradient(rgba(239,68,68,0.03) 1px, transparent 1px), linear-gradient(90deg, rgba(239,68,68,0.03) 1px, transparent 1px)", backgroundSize: "30px 30px" }} />
                    <div style={{ position: "absolute", left: "40%", top: "20%", width: 70, height: 90, border: "1px solid rgba(239,68,68,0.7)", boxShadow: "0 0 12px rgba(239,68,68,0.3)", display: "flex", alignItems: "center", justifyContent: "center", color: "#EF4444", fontSize: 24, fontWeight: 800 }}>
                      ?
                    </div>
                  </>
                )}
                <div style={{ position: "absolute", bottom: 8, left: 10, display: "flex", alignItems: "center", gap: 4, background: "rgba(5,13,24,0.75)", padding: "3px 8px", borderRadius: 6 }}>
                  <div style={{ width: 6, height: 6, borderRadius: "50%", background: "var(--accent-red)" }} />
                  <span style={{ fontSize: 10, fontWeight: 700, color: "var(--accent-red)" }}>
                    {selectedAlert?.snapshotUrl ? "SNAPSHOT" : "REC"}
                  </span>
                  <span style={{ fontSize: 10, color: "var(--text-muted)" }}>• {selectedAlert?.time || "--:--:--"}</span>
                </div>
              </div>

              {selectedAlert ? (
                <div style={{ padding: 14, display: "flex", flexDirection: "column", gap: 12 }}>
                  {/* Title & SLA */}
                  <div>
                    <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8 }}>
                      <span style={{ fontSize: 14, fontWeight: 700, color: "var(--text-primary)" }}>{selectedAlert.type}</span>
                      <span style={{ fontSize: 10.5, fontWeight: 700, color: priorityConfig[selectedAlert.priority].color }}>
                        {priorityConfig[selectedAlert.priority].slaHint}
                      </span>
                    </div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 4, lineHeight: 1.5 }}>
                      {selectedAlert.description}
                    </div>
                    <div style={{ fontSize: 11, color: "var(--accent-teal)", marginTop: 4 }}>
                      Vị trí: {selectedAlert.doorName} • Lặp: {selectedAlert.occurrenceCount} lần
                    </div>
                  </div>

                  {/* Quick Door Interlock Controls */}
                  {selectedAlert.doorId && (
                    <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
                      <button
                        onClick={() => handleQuickDoorAction(selectedAlert.doorId!, "lock")}
                        style={{ padding: "7px", borderRadius: 8, background: "rgba(239,68,68,0.12)", border: "1px solid rgba(239,68,68,0.3)", color: "#EF4444", fontSize: 11.5, fontWeight: 700, cursor: "pointer" }}
                      >
                        🔒 Khóa cửa ngay
                      </button>
                      <button
                        onClick={() => handleQuickDoorAction(selectedAlert.doorId!, "unlock")}
                        style={{ padding: "7px", borderRadius: 8, background: "rgba(245,158,11,0.12)", border: "1px solid rgba(245,158,11,0.3)", color: "#F59E0B", fontSize: 11.5, fontWeight: 700, cursor: "pointer" }}
                      >
                        🔓 Mở cửa thủ công
                      </button>
                    </div>
                  )}

                  {/* Assign Operator */}
                  <div>
                    <div style={{ fontSize: 10.5, fontWeight: 700, color: "var(--text-muted)", marginBottom: 4 }}>PHÂN CÔNG TRỰC CA</div>
                    <select
                      value={selectedAlert.assignedToId || ""}
                      onChange={(e) => handleAssign(selectedAlert.id, e.target.value)}
                      style={{ width: "100%", padding: "7px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "rgba(255,255,255,0.03)", color: "var(--text-primary)", fontSize: 12 }}
                    >
                      <option value="">-- Chọn nhân sự tiếp nhận --</option>
                      {operators.map((op) => (
                        <option key={op.id} value={op.id}>
                          {op.full_name} ({op.role})
                        </option>
                      ))}
                    </select>
                  </div>

                  {/* SOC Playbook Steps */}
                  {selectedAlert.playbookSteps.length > 0 && (
                    <div style={{ background: "rgba(255,255,255,0.025)", border: "1px solid var(--border)", borderRadius: 10, padding: "10px 12px" }}>
                      <div style={{ fontSize: 10.5, fontWeight: 800, color: "var(--accent-teal)", marginBottom: 6, letterSpacing: "0.06em" }}>
                        PLAYBOOK XỬ LÝ CHUẨN ({selectedAlert.priority})
                      </div>
                      <ol style={{ margin: 0, paddingLeft: 16, display: "flex", flexDirection: "column", gap: 4, fontSize: 11.5, color: "var(--text-secondary)", lineHeight: 1.45 }}>
                        {selectedAlert.playbookSteps.map((step, idx) => (
                          <li key={idx}>{step}</li>
                        ))}
                      </ol>
                    </div>
                  )}

                  {/* Resolve Form */}
                  {selectedAlert.status !== "RESOLVED" && selectedAlert.status !== "FALSE_POSITIVE" ? (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, paddingTop: 4, borderTop: "1px solid var(--border)" }}>
                      <div style={{ fontSize: 10.5, fontWeight: 700, color: "var(--text-muted)" }}>
                        BIÊN BẢN ĐÓNG SỰ CỐ {(selectedAlert.priority === "P1" || selectedAlert.priority === "P2") && <span style={{ color: "#EF4444" }}>(Bắt buộc với {selectedAlert.priority})</span>}
                      </div>
                      <select
                        value={resolutionCode}
                        onChange={(e) => setResolutionCode(e.target.value)}
                        style={{ width: "100%", padding: "7px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "rgba(255,255,255,0.03)", color: "var(--text-primary)", fontSize: 12 }}
                      >
                        <option value="CONFIRMED_THREAT">Xác nhận mối đe dọa / Đã xử lý hiện trường</option>
                        <option value="AUTHORIZED_OVERRIDE">Khách / Nhân viên hợp lệ (Đã xác minh)</option>
                        <option value="HARDWARE_FAULT">Lỗi cảm biến / Thiết bị / Mạng</option>
                        <option value="FALSE_POSITIVE">Báo động giả (False Positive)</option>
                      </select>
                      <textarea
                        rows={2}
                        value={resolutionNote}
                        onChange={(e) => setResolutionNote(e.target.value)}
                        placeholder="Nhập chi tiết kết quả kiểm tra hiện trường..."
                        style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "rgba(255,255,255,0.03)", color: "var(--text-primary)", fontSize: 12, resize: "vertical", outline: "none" }}
                      />
                      <div style={{ display: "flex", gap: 8 }}>
                        {(selectedAlert.status === "UNRESOLVED" || selectedAlert.status === "ESCALATED") && (
                          <button
                            onClick={() => handleAcknowledge(selectedAlert.id)}
                            style={{ padding: "9px 10px", background: "rgba(249,115,22,0.15)", border: "1px solid rgba(249,115,22,0.35)", borderRadius: 8, color: "#F97316", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
                          >
                            Nhận việc
                          </button>
                        )}
                        <button
                          onClick={() => handleResolve(selectedAlert, resolutionNote, resolutionCode)}
                          style={{ flex: 1, padding: "9px", background: "linear-gradient(135deg,#00D4AA,#3B82F6)", border: "none", borderRadius: 8, color: "white", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
                        >
                          Xác nhận đóng sự cố
                        </button>
                      </div>
                    </div>
                  ) : (
                    <div style={{ padding: "10px", background: "rgba(34,197,94,0.1)", border: "1px solid rgba(34,197,94,0.3)", borderRadius: 8, color: "#22C55E", fontSize: 12 }}>
                      <div style={{ fontWeight: 700 }}>✓ Đã đóng [{selectedAlert.resolutionCode || "RESOLVED"}]</div>
                      {selectedAlert.resolutionNote && <div style={{ color: "var(--text-secondary)", marginTop: 4 }}>{selectedAlert.resolutionNote}</div>}
                    </div>
                  )}

                  {/* Audit Timeline & Investigation Notes */}
                  <div style={{ borderTop: "1px solid var(--border)", paddingTop: 10 }}>
                    <div style={{ fontSize: 10.5, fontWeight: 700, color: "var(--text-muted)", marginBottom: 8 }}>NHẬT KÝ TIẾN TRÌNH (TIMELINE)</div>
                    <div style={{ display: "flex", gap: 6, marginBottom: 8 }}>
                      <input
                        type="text"
                        value={newTimelineNote}
                        onChange={(e) => setNewTimelineNote(e.target.value)}
                        onKeyDown={(e) => { if (e.key === "Enter") handleAddNote(selectedAlert.id); }}
                        placeholder="Thêm ghi chú điều tra..."
                        style={{ flex: 1, padding: "6px 9px", borderRadius: 7, border: "1px solid var(--border)", background: "rgba(255,255,255,0.03)", color: "var(--text-primary)", fontSize: 11.5 }}
                      />
                      <button
                        onClick={() => handleAddNote(selectedAlert.id)}
                        style={{ padding: "6px 10px", borderRadius: 7, background: "rgba(0,212,170,0.15)", border: "1px solid rgba(0,212,170,0.3)", color: "var(--accent-teal)", fontSize: 11.5, fontWeight: 600, cursor: "pointer" }}
                      >
                        Ghi
                      </button>
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: 6, maxHeight: 160, overflowY: "auto" }}>
                      {timelines.length === 0 ? (
                        <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Chưa có dữ liệu timeline.</div>
                      ) : (
                        timelines.map((t) => (
                          <div key={t.id} style={{ padding: "6px 8px", borderRadius: 7, background: "rgba(255,255,255,0.02)", borderLeft: "2px solid var(--accent-teal)", fontSize: 11 }}>
                            <div style={{ display: "flex", justifyContent: "space-between", color: "var(--text-muted)", fontSize: 10 }}>
                              <span style={{ fontWeight: 700, color: "var(--text-secondary)" }}>{t.event_type} • {t.actor_name || "SOC"}</span>
                              <span>{t.created_at ? new Date(t.created_at).toLocaleTimeString("vi-VN") : ""}</span>
                            </div>
                            <div style={{ color: "var(--text-primary)", marginTop: 2 }}>{t.message}</div>
                          </div>
                        ))
                      )}
                    </div>
                  </div>
                </div>
              ) : (
                <div style={{ padding: 20, fontSize: 12, color: "var(--text-muted)", textAlign: "center" }}>
                  Chọn một sự cố từ danh sách để xem Playbook và Timeline xử lý.
                </div>
              )}
            </div>
          </div>
        </main>
      </div>

      {/* Admin SLA Policy Modal */}
      {showPolicyModal && (
        <div
          onClick={() => setShowPolicyModal(false)}
          style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.65)", display: "flex", alignItems: "center", justifyContent: "center", zIndex: 500, padding: 20 }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{ width: "100%", maxWidth: 620, background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 16, padding: 20, display: "flex", flexDirection: "column", gap: 14 }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h2 style={{ fontSize: 16, fontWeight: 700, color: "var(--text-primary)" }}>Cấu hình SLA & Leo thang theo mức độ (P1–P4)</h2>
              <button onClick={() => setShowPolicyModal(false)} style={{ background: "none", border: "none", color: "var(--text-muted)", fontSize: 16, cursor: "pointer" }}>✕</button>
            </div>
            <div style={{ display: "flex", flexDirection: "column", gap: 10, maxHeight: "65vh", overflowY: "auto" }}>
              {policies.map((pol, idx) => (
                <div key={pol.priority} style={{ padding: 12, borderRadius: 10, border: "1px solid var(--border)", background: "rgba(255,255,255,0.02)", display: "grid", gridTemplateColumns: "1fr 130px 130px auto", gap: 10, alignItems: "center" }}>
                  <div>
                    <div style={{ fontSize: 13, fontWeight: 700, color: priorityConfig[pol.priority as Priority]?.color || "var(--text-primary)" }}>{pol.priority} — {pol.name}</div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>Kênh: {pol.channels.join(", ")}</div>
                  </div>
                  <div>
                    <div style={{ fontSize: 10, color: "var(--text-muted)" }}>SLA Nhận việc (s)</div>
                    <input
                      type="number"
                      min={5}
                      value={pol.ack_sla_seconds}
                      onChange={(e) => {
                        const val = Number(e.target.value) || 30;
                        setPolicies((prev) => prev.map((p, i) => (i === idx ? { ...p, ack_sla_seconds: val } : p)));
                      }}
                      style={{ width: "100%", padding: "5px 8px", borderRadius: 6, border: "1px solid var(--border)", background: "var(--bg-primary)", color: "var(--text-primary)", fontSize: 12 }}
                    />
                  </div>
                  <div>
                    <div style={{ fontSize: 10, color: "var(--text-muted)" }}>SLA Đóng (s)</div>
                    <input
                      type="number"
                      min={15}
                      value={pol.resolve_sla_seconds}
                      onChange={(e) => {
                        const val = Number(e.target.value) || 300;
                        setPolicies((prev) => prev.map((p, i) => (i === idx ? { ...p, resolve_sla_seconds: val } : p)));
                      }}
                      style={{ width: "100%", padding: "5px 8px", borderRadius: 6, border: "1px solid var(--border)", background: "var(--bg-primary)", color: "var(--text-primary)", fontSize: 12 }}
                    />
                  </div>
                  <button
                    onClick={() => handleSavePolicy(pol)}
                    style={{ padding: "7px 12px", borderRadius: 8, background: "rgba(0,212,170,0.16)", border: "1px solid rgba(0,212,170,0.35)", color: "var(--accent-teal)", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
                  >
                    Lưu
                  </button>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
