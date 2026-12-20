"use client";

import React, { useState, useEffect, useCallback } from "react";
import { toast } from "@/components/ui/ToastNotification";
import { confirmAction } from "@/components/ui/ConfirmDialog";
import {
  api,
  AttendanceDailyResponse,
  AttendanceMatrixResponse,
  AttendancePeriodResponse,
  EmployeeDailyTimelineResponse,
  HrShiftPolicy,
} from "@/lib/api";

const DARK_OPTION_STYLE: React.CSSProperties = { backgroundColor: "var(--option-bg)", color: "var(--option-text)" };

function getAttendanceBadge(status: string) {
  switch (status) {
    case "ON_TIME":
      return { bg: "rgba(0, 212, 170, 0.15)", color: "var(--accent-teal)", border: "rgba(0, 212, 170, 0.35)" };
    case "EXCUSED":
      return { bg: "rgba(16, 185, 129, 0.16)", color: "#34D399", border: "rgba(16, 185, 129, 0.4)" };
    case "LATE":
      return { bg: "rgba(245, 158, 11, 0.15)", color: "#F59E0B", border: "rgba(245, 158, 11, 0.35)" };
    case "EARLY_LEAVE":
      return { bg: "rgba(59, 130, 246, 0.15)", color: "var(--accent-blue)", border: "rgba(59, 130, 246, 0.35)" };
    case "OVERTIME":
      return { bg: "rgba(168, 85, 247, 0.15)", color: "#C084FC", border: "rgba(168, 85, 247, 0.35)" };
    case "SINGLE_PUNCH":
      return { bg: "rgba(14, 165, 233, 0.15)", color: "#38BDF8", border: "rgba(14, 165, 233, 0.35)" };
    case "ABSENT":
    case "UNPAID_LEAVE":
      return { bg: "rgba(239, 68, 68, 0.15)", color: "var(--accent-red)", border: "rgba(239, 68, 68, 0.35)" };
    case "WEEKEND":
      return { bg: "rgba(148, 163, 184, 0.1)", color: "#94A3B8", border: "rgba(148, 163, 184, 0.25)" };
    default:
      return { bg: "rgba(255, 255, 255, 0.05)", color: "var(--text-secondary)", border: "var(--border)" };
  }
}

function getMatrixCellStyle(code: string): { bg: string; color: string; border: string } {
  switch (code) {
    case "X":
      return { bg: "rgba(0, 212, 170, 0.16)", color: "#00D4AA", border: "rgba(0, 212, 170, 0.35)" };
    case "OT":
      return { bg: "rgba(168, 85, 247, 0.2)", color: "#C084FC", border: "rgba(168, 85, 247, 0.4)" };
    case "M":
      return { bg: "rgba(245, 158, 11, 0.18)", color: "#FBBF24", border: "rgba(245, 158, 11, 0.4)" };
    case "S":
      return { bg: "rgba(59, 130, 246, 0.18)", color: "#60A5FA", border: "rgba(59, 130, 246, 0.4)" };
    case "N":
    case "P/2":
      return { bg: "rgba(56, 189, 248, 0.16)", color: "#38BDF8", border: "rgba(56, 189, 248, 0.35)" };
    case "Q":
      return { bg: "rgba(249, 115, 22, 0.18)", color: "#FB923C", border: "rgba(249, 115, 22, 0.4)" };
    case "P":
      return { bg: "rgba(16, 185, 129, 0.2)", color: "#34D399", border: "rgba(16, 185, 129, 0.45)" };
    case "V":
    case "KL":
      return { bg: "rgba(239, 68, 68, 0.16)", color: "#F87171", border: "rgba(239, 68, 68, 0.35)" };
    default:
      return { bg: "rgba(255, 255, 255, 0.03)", color: "var(--text-muted)", border: "rgba(255, 255, 255, 0.06)" };
  }
}

interface HrAttendanceSectionProps {
  todayStr: string;
  monthStartStr: string;
  exporting: boolean;
  onDownloadCsv: (action: () => Promise<void>, label: string) => Promise<void>;
  onError: (msg: string | null) => void;
}

export function HrAttendanceSection({
  todayStr,
  monthStartStr,
  exporting,
  onDownloadCsv,
  onError,
}: HrAttendanceSectionProps) {
  const currentMonth = todayStr.slice(0, 7);

  const [mode, setMode] = useState<"daily" | "summary" | "matrix">("daily");
  const [date, setDate] = useState<string>(todayStr);
  const [startDate, setStartDate] = useState<string>(monthStartStr);
  const [endDate, setEndDate] = useState<string>(todayStr);
  const [matrixMonth, setMatrixMonth] = useState<string>(currentMonth);
  const [deptInput, setDeptInput] = useState<string>("");
  const [dept, setDept] = useState<string>("");
  const [searchInput, setSearchInput] = useState<string>("");
  const [search, setSearch] = useState<string>("");
  const [statusFilter, setStatusFilter] = useState<string>("ALL");

  const [loading, setLoading] = useState<boolean>(false);
  const [dailyData, setDailyData] = useState<AttendanceDailyResponse | null>(null);
  const [summaryData, setSummaryData] = useState<AttendancePeriodResponse | null>(null);
  const [matrixData, setMatrixData] = useState<AttendanceMatrixResponse | null>(null);

  // Shift policy modal state
  const [policyOpen, setPolicyOpen] = useState<boolean>(false);
  const [policyDraft, setPolicyDraft] = useState<HrShiftPolicy | null>(null);
  const [savingPolicy, setSavingPolicy] = useState<boolean>(false);

  // Employee Timeline & Adjustment drawer state
  const [drawerOpen, setDrawerOpen] = useState<boolean>(false);
  const [drawerLoading, setDrawerLoading] = useState<boolean>(false);
  const [timelineData, setTimelineData] = useState<EmployeeDailyTimelineResponse | null>(null);
  const [adjType, setAdjType] = useState<string>("FORGOT_PUNCH");
  const [adjCheckIn, setAdjCheckIn] = useState<string>("");
  const [adjCheckOut, setAdjCheckOut] = useState<string>("");
  const [adjCredit, setAdjCredit] = useState<string>("1.0");
  const [adjReason, setAdjReason] = useState<string>("");
  const [savingAdj, setSavingAdj] = useState<boolean>(false);

  useEffect(() => {
    const t = setTimeout(() => setDept(deptInput.trim()), 300);
    return () => clearTimeout(t);
  }, [deptInput]);

  useEffect(() => {
    const t = setTimeout(() => setSearch(searchInput.trim()), 300);
    return () => clearTimeout(t);
  }, [searchInput]);

  const fetchAttendance = useCallback(async () => {
    setLoading(true);
    onError(null);
    try {
      if (mode === "daily") {
        const res = await api.reports.getAttendance(date, dept, statusFilter, search);
        setDailyData(res);
      } else if (mode === "summary") {
        const s = startDate <= endDate ? startDate : endDate;
        const e = startDate <= endDate ? endDate : startDate;
        const res = await api.reports.getAttendanceSummary(s, e, dept);
        setSummaryData(res);
      } else {
        const res = await api.reports.getAttendanceMatrix(matrixMonth, dept);
        setMatrixData(res);
      }
    } catch (err: unknown) {
      onError(err instanceof Error ? err.message : "Không thể tải dữ liệu chấm công HR.");
    } finally {
      setLoading(false);
    }
  }, [mode, date, startDate, endDate, matrixMonth, dept, statusFilter, search, onError]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void fetchAttendance();
    }, 0);
    return () => clearTimeout(timer);
  }, [fetchAttendance]);

  const openPolicyModal = async () => {
    try {
      const current = await api.reports.getAttendancePolicy();
      setPolicyDraft(current);
      setPolicyOpen(true);
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể tải chính sách ca làm việc.", "LỖI TẢI CẤU HÌNH");
    }
  };

  const handleSavePolicy = async () => {
    if (!policyDraft) return;
    setSavingPolicy(true);
    try {
      await api.reports.updateAttendancePolicy(policyDraft);
      toast.success("Đã lưu cấu hình ca làm việc & tự động tính lại bảng công!", "CẬP NHẬT CHÍNH SÁCH HR");
      setPolicyOpen(false);
      void fetchAttendance();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Chỉ Quản trị viên / Quản lý được sửa chính sách.", "LƯU THẤT BẠI");
    } finally {
      setSavingPolicy(false);
    }
  };

  const openEmployeeDrawer = async (employeeId: string, targetDate: string) => {
    setDrawerOpen(true);
    setDrawerLoading(true);
    try {
      const res = await api.reports.getEmployeeAttendanceTimeline(employeeId, targetDate);
      setTimelineData(res);
      if (res.adjustment) {
        setAdjType(res.adjustment.adjustment_type);
        setAdjCheckIn(res.adjustment.custom_check_in || "");
        setAdjCheckOut(res.adjustment.custom_check_out || "");
        setAdjCredit(
          res.adjustment.work_credit_override !== null && res.adjustment.work_credit_override !== undefined
            ? String(res.adjustment.work_credit_override)
            : "1.0"
        );
        setAdjReason(res.adjustment.reason || "");
      } else {
        setAdjType(
          res.evaluation.status === "ABSENT"
            ? "LEAVE_PAID"
            : res.evaluation.status === "LATE"
            ? "EXCUSED_LATE"
            : "FORGOT_PUNCH"
        );
        setAdjCheckIn("");
        setAdjCheckOut(res.evaluation.status === "SINGLE_PUNCH" ? (res.policy.work_end || "17:30") : "");
        setAdjCredit("1.0");
        setAdjReason("");
      }
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể tải lịch sử quét Face ID.", "LỖI DỮ LIỆU");
      setDrawerOpen(false);
    } finally {
      setDrawerLoading(false);
    }
  };

  const handleSaveAdjustment = async () => {
    if (!timelineData) return;
    setSavingAdj(true);
    try {
      const creditNum = parseFloat(adjCredit);
      await api.reports.saveAttendanceAdjustment({
        employee_id: timelineData.employee.employee_id,
        work_date: timelineData.date,
        adjustment_type: adjType,
        work_credit_override: Number.isNaN(creditNum) ? null : creditNum,
        custom_check_in: adjCheckIn.trim() || null,
        custom_check_out: adjCheckOut.trim() || null,
        reason: adjReason.trim(),
      });
      toast.success(`Đã cập nhật giải trình công cho ${timelineData.employee.name} (${timelineData.date}).`, "DUYỆT CÔNG THÀNH CÔNG");
      await openEmployeeDrawer(timelineData.employee.employee_id, timelineData.date);
      void fetchAttendance();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Không thể lưu phiếu giải trình công.", "LỖI LƯU");
    } finally {
      setSavingAdj(false);
    }
  };

  const handleDeleteAdjustment = async () => {
    if (!timelineData?.adjustment) return;
    const ok = await confirmAction({
      title: "HỦY PHIẾU ĐIỀU CHỈNH CÔNG",
      message: `Bạn có chắc muốn xóa phiếu giải trình công ngày ${timelineData.date} của ${timelineData.employee.name}?`,
      detail: "Hệ thống sẽ tính lại giờ làm & công quy đổi dựa trên log nhận diện gốc.",
      tone: "warning",
      confirmText: "Xóa phiếu giải trình",
      cancelText: "Giữ lại",
    });
    if (!ok) return;
    setSavingAdj(true);
    try {
      await api.reports.deleteAttendanceAdjustment(timelineData.adjustment.id);
      toast.info("Đã khôi phục dữ liệu chấm công gốc từ FaceGate.", "ĐÃ HỦY ĐIỀU CHỈNH");
      await openEmployeeDrawer(timelineData.employee.employee_id, timelineData.date);
      void fetchAttendance();
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Lỗi khi xóa điều chỉnh công.", "THẤT BẠI");
    } finally {
      setSavingAdj(false);
    }
  };

  const attSummary = dailyData?.summary || {
    total_employees: 0,
    present_count: 0,
    on_time_count: 0,
    late_count: 0,
    absent_count: 0,
    leave_or_excused_count: 0,
    single_punch_count: 0,
    total_work_credits: 0,
    avg_working_hours: 0,
    punctuality_rate: 0,
    shift_name: "Ca Hành chính chuẩn",
    work_start: "08:30",
    work_end: "17:30",
    grace_minutes: 0,
  };

  return (
    <>
      {/* Toolbar */}
      <div
        className="no-print"
        style={{
          background: "var(--bg-card)",
          border: "1px solid var(--border)",
          borderRadius: 14,
          padding: "14px 18px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          flexWrap: "wrap",
          gap: 12,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 9, padding: 3, gap: 2 }}>
            {(
              [
                { id: "daily", label: "📅 Chấm công Ngày", color: "var(--accent-blue)", bg: "rgba(59,130,246,0.22)" },
                { id: "summary", label: "📆 Tổng hợp Kỳ & Phòng ban", color: "var(--accent-teal)", bg: "rgba(0,212,170,0.18)" },
                { id: "matrix", label: "🗓️ Bảng công Ma trận D1–D31", color: "#C084FC", bg: "rgba(168,85,247,0.2)" },
              ] as const
            ).map((m) => (
              <button
                key={m.id}
                onClick={() => setMode(m.id)}
                style={{
                  padding: "7px 12px",
                  border: "none",
                  borderRadius: 7,
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: "pointer",
                  background: mode === m.id ? m.bg : "transparent",
                  color: mode === m.id ? m.color : "var(--text-secondary)",
                }}
              >
                {m.label}
              </button>
            ))}
          </div>

          {mode === "daily" && (
            <>
              <input
                type="date"
                value={date}
                onChange={(e) => setDate(e.target.value)}
                style={{ padding: "7px 10px", background: "var(--bg-input)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5 }}
              />
              <select
                value={statusFilter}
                onChange={(e) => setStatusFilter(e.target.value)}
                style={{ padding: "7px 10px", background: "var(--bg-input)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5 }}
              >
                <option value="ALL" style={DARK_OPTION_STYLE}>Tất cả trạng thái</option>
                <option value="ON_TIME" style={DARK_OPTION_STYLE}>Đúng giờ</option>
                <option value="LATE" style={DARK_OPTION_STYLE}>Đi muộn</option>
                <option value="SINGLE_PUNCH" style={DARK_OPTION_STYLE}>Thiếu Check-Out</option>
                <option value="EARLY_LEAVE" style={DARK_OPTION_STYLE}>Về sớm</option>
                <option value="OVERTIME" style={DARK_OPTION_STYLE}>Làm thêm (OT)</option>
                <option value="EXCUSED" style={DARK_OPTION_STYLE}>Nghỉ phép / Giải trình</option>
                <option value="ABSENT" style={DARK_OPTION_STYLE}>Vắng mặt</option>
              </select>
              <input
                type="text"
                placeholder="Tìm tên hoặc Mã NV..."
                value={searchInput}
                onChange={(e) => setSearchInput(e.target.value)}
                style={{ padding: "7px 10px", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5, width: 155 }}
              />
            </>
          )}

          {mode === "summary" && (
            <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
              <input type="date" value={startDate} onChange={(e) => setStartDate(e.target.value)} style={{ padding: "7px 10px", background: "var(--bg-input)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5 }} />
              <span style={{ color: "var(--text-muted)" }}>→</span>
              <input type="date" value={endDate} onChange={(e) => setEndDate(e.target.value)} style={{ padding: "7px 10px", background: "var(--bg-input)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5 }} />
            </div>
          )}

          {mode === "matrix" && (
            <input
              type="month"
              value={matrixMonth}
              onChange={(e) => setMatrixMonth(e.target.value)}
              style={{ padding: "7px 10px", background: "var(--bg-input)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5 }}
            />
          )}

          <input
            type="text"
            placeholder="Lọc phòng ban..."
            value={deptInput}
            onChange={(e) => setDeptInput(e.target.value)}
            style={{ padding: "7px 10px", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 8, color: "var(--text-primary)", fontSize: 12.5, width: 135 }}
          />
        </div>

        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <button
            onClick={() => void openPolicyModal()}
            style={{ padding: "8px 12px", background: "rgba(168,85,247,0.12)", border: "1px solid rgba(168,85,247,0.35)", borderRadius: 9, color: "#D8B4FE", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
          >
            ⚙️ Cấu hình Ca &amp; Công
          </button>
          <button
            onClick={() => void fetchAttendance()}
            style={{ padding: "8px 12px", background: "rgba(59,130,246,0.12)", border: "1px solid rgba(59,130,246,0.3)", borderRadius: 9, color: "var(--accent-blue)", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
          >
            🔄 Tải lại
          </button>
          <button
            disabled={exporting}
            onClick={() =>
              void onDownloadCsv(
                () =>
                  mode === "daily"
                    ? api.reports.downloadAttendanceCsv(date, dept, statusFilter, search)
                    : mode === "summary"
                    ? api.reports.downloadAttendanceSummaryCsv(startDate, endDate, dept)
                    : api.reports.downloadAttendanceMatrixCsv(matrixMonth, dept),
                mode === "daily"
                  ? "Bảng Chấm Công Ngày CSV"
                  : mode === "summary"
                  ? "Bảng Tổng Hợp Công Lương CSV"
                  : "Bảng Ma Trận Công Tháng CSV"
              )
            }
            style={{ padding: "8px 14px", background: "linear-gradient(135deg, #00D4AA, #3B82F6)", border: "none", borderRadius: 9, color: "white", fontSize: 12, fontWeight: 700, cursor: exporting ? "wait" : "pointer" }}
          >
            ⬇ {exporting ? "Đang xuất..." : "Xuất Excel CSV"}
          </button>
        </div>
      </div>

      {/* Active Shift Policy Banner */}
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 10, padding: "9px 14px", borderRadius: 10, background: "rgba(59,130,246,0.07)", border: "1px solid rgba(59,130,246,0.22)", fontSize: 12, color: "var(--text-secondary)" }}>
        <span>
          🕒 <strong style={{ color: "var(--text-primary)" }}>{attSummary.shift_name}</strong>: Giờ làm{" "}
          <strong style={{ color: "#38BDF8" }}>{attSummary.work_start} – {attSummary.work_end}</strong> · Nghỉ trưa{" "}
          <strong>{dailyData?.policy?.lunch_start || "12:00"}–{dailyData?.policy?.lunch_end || "13:00"}</strong> ({dailyData?.policy?.lunch_deduct_minutes ?? 60}p) · Miễn phạt muộn:{" "}
          <strong>{attSummary.grace_minutes ?? 0} phút</strong> · Đủ 1.0 công ≥ <strong>{dailyData?.policy?.full_day_min_hours ?? 7}h</strong> thực làm
        </span>
        <span style={{ color: "#00D4AA", fontWeight: 600 }}>💡 Bấm vào từng nhân viên để xem timeline quét Face ID &amp; Giải trình công</span>
      </div>

      {/* ────────── MODE 1: DAILY ROLL-CALL ────────── */}
      {mode === "daily" && (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(5, minmax(0, 1fr))", gap: 12 }}>
            {[
              { label: "QUÂN SỐ ACTIVE", value: attSummary.total_employees, sub: dailyData?.is_weekend ? "Ngày nghỉ chuẩn" : "Ngày làm việc", color: "var(--text-primary)" },
              { label: "CÓ MẶT / PHÉP", value: attSummary.present_count, sub: `Vắng ${attSummary.absent_count ?? 0} · Phép/GT ${attSummary.leave_or_excused_count ?? 0}`, color: "#00D4AA" },
              { label: "TỶ LỆ ĐÚNG GIỜ", value: `${attSummary.punctuality_rate ?? 0}%`, sub: `Đúng giờ ${attSummary.on_time_count} · Muộn ${attSummary.late_count}`, color: attSummary.late_count > 0 ? "#F59E0B" : "#22C55E" },
              { label: "CÔNG QUY ĐỔI", value: (attSummary.total_work_credits ?? 0).toFixed(1), sub: `Thiếu check-out: ${attSummary.single_punch_count ?? 0}`, color: "#C084FC" },
              { label: "GIỜ THỰC LÀM TB", value: `${attSummary.avg_working_hours.toFixed(1)}h`, sub: "Đã trừ nghỉ trưa", color: "var(--accent-blue)" },
            ].map((card) => (
              <div key={card.label} style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "15px 16px" }}>
                <div style={{ fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.08em" }}>{card.label}</div>
                <div style={{ fontSize: 26, fontWeight: 800, color: card.color, marginTop: 6 }}>{card.value}</div>
                <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>{card.sub}</div>
              </div>
            ))}
          </div>

          <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, overflow: "hidden" }}>
            {loading ? (
              <div style={{ padding: 36, textAlign: "center", color: "var(--text-muted)" }}>Đang tải dữ liệu chấm công...</div>
            ) : (dailyData?.records || []).length === 0 ? (
              <div style={{ padding: 36, textAlign: "center", color: "var(--text-muted)" }}>Không có bản ghi chấm công khớp bộ lọc.</div>
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                  <thead>
                    <tr style={{ borderBottom: "1px solid var(--border)", color: "var(--text-muted)", textAlign: "left" }}>
                      <th style={{ padding: "11px 12px" }}>MÃ NV</th>
                      <th style={{ padding: "11px 12px" }}>NHÂN VIÊN</th>
                      <th style={{ padding: "11px 12px" }}>PHÒNG BAN</th>
                      <th style={{ padding: "11px 12px" }}>CHECK-IN</th>
                      <th style={{ padding: "11px 12px" }}>CHECK-OUT</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>LƯỢT QUÉT</th>
                      <th style={{ padding: "11px 12px", textAlign: "right" }}>THỰC LÀM</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>CÔNG</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>TRẠNG THÁI</th>
                      <th className="no-print" style={{ padding: "11px 12px", textAlign: "right" }}>THAO TÁC</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(dailyData?.records || []).map((r) => {
                      const badge = getAttendanceBadge(r.status);
                      return (
                        <tr
                          key={r.employee_id}
                          onClick={() => void openEmployeeDrawer(r.employee_id, r.date)}
                          style={{ borderBottom: "1px solid rgba(255,255,255,0.04)", cursor: "pointer" }}
                        >
                          <td style={{ padding: "11px 12px", fontFamily: "monospace", color: "#00D4AA", fontWeight: 700 }}>{r.employee_id}</td>
                          <td style={{ padding: "11px 12px" }}>
                            <div style={{ color: "var(--text-primary)", fontWeight: 600 }}>{r.name}</div>
                            <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{r.position || "Nhân viên"}</div>
                          </td>
                          <td style={{ padding: "11px 12px", color: "var(--text-secondary)" }}>{r.department}</td>
                          <td style={{ padding: "11px 12px" }}>
                            <div style={{ color: r.check_in ? "var(--text-primary)" : "var(--text-muted)", fontWeight: 600 }}>{r.check_in || "--:--"}</div>
                            {r.first_door && <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{r.first_door}</div>}
                          </td>
                          <td style={{ padding: "11px 12px" }}>
                            <div style={{ color: r.check_out ? "var(--text-primary)" : "var(--text-muted)", fontWeight: 600 }}>{r.check_out || "--:--"}</div>
                            {r.last_door && <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>{r.last_door}</div>}
                          </td>
                          <td style={{ padding: "11px 12px", textAlign: "center", color: "var(--text-secondary)" }}>
                            {r.punch_count ?? 0}
                            {r.avg_confidence ? <span style={{ display: "block", fontSize: 10, color: "#38BDF8" }}>{r.avg_confidence}% AI</span> : null}
                          </td>
                          <td style={{ padding: "11px 12px", textAlign: "right" }}>
                            <div style={{ color: "var(--text-primary)", fontWeight: 700 }}>
                              {(r.net_working_hours ?? r.working_hours) > 0 ? `${(r.net_working_hours ?? r.working_hours).toFixed(2)}h` : "--"}
                            </div>
                            {r.working_hours > (r.net_working_hours ?? r.working_hours) && (
                              <div style={{ fontSize: 10, color: "var(--text-muted)" }}>Tổng {r.working_hours.toFixed(1)}h</div>
                            )}
                          </td>
                          <td style={{ padding: "11px 12px", textAlign: "center", fontWeight: 800, color: (r.work_credit ?? 0) >= 1 ? "#00D4AA" : (r.work_credit ?? 0) > 0 ? "#38BDF8" : "var(--text-muted)" }}>
                            {(r.work_credit ?? 0).toFixed(1)}
                          </td>
                          <td style={{ padding: "11px 12px", textAlign: "center" }}>
                            <span style={{ display: "inline-block", padding: "4px 9px", borderRadius: 6, fontSize: 11, fontWeight: 600, background: badge.bg, color: badge.color, border: `1px solid ${badge.border}` }}>
                              {r.status_label}
                            </span>
                            {r.adjustment_label && (
                              <div style={{ fontSize: 10, color: "#34D399", marginTop: 3 }}>✓ {r.adjustment_label}</div>
                            )}
                          </td>
                          <td className="no-print" style={{ padding: "11px 12px", textAlign: "right" }}>
                            <button
                              onClick={(e) => {
                                e.stopPropagation();
                                void openEmployeeDrawer(r.employee_id, r.date);
                              }}
                              style={{ padding: "5px 10px", borderRadius: 7, border: "1px solid rgba(59,130,246,0.35)", background: "rgba(59,130,246,0.12)", color: "#93C5FD", fontSize: 11.5, fontWeight: 600, cursor: "pointer" }}
                            >
                              Chi tiết / Giải trình
                            </button>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {/* ────────── MODE 2: PERIOD PAYROLL SUMMARY & DEPARTMENT KPIs ────────── */}
      {mode === "summary" && (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(5, minmax(0, 1fr))", gap: 12 }}>
            {[
              { label: "NGÀY CÔNG CHUẨN", value: summaryData?.standard_work_days ?? 0, sub: `${startDate} → ${endDate}`, color: "var(--text-primary)" },
              { label: "TỔNG CÔNG QUY ĐỔI", value: (summaryData?.summary?.total_work_credits ?? 0).toFixed(1), sub: `${summaryData?.summary?.total_present_days ?? 0} lượt đi làm`, color: "#00D4AA" },
              { label: "TỶ LỆ CHUYÊN CẦN", value: `${summaryData?.summary?.overall_attendance_rate ?? 0}%`, sub: `Đúng giờ: ${summaryData?.summary?.overall_punctuality_rate ?? 0}%`, color: "var(--accent-blue)" },
              { label: "ĐI MUỘN / QUÊN RA", value: `${summaryData?.summary?.total_late_days ?? 0} / ${summaryData?.summary?.total_single_punch_days ?? 0}`, sub: `Phép/GT: ${summaryData?.summary?.total_leave_days ?? 0} ngày`, color: "#F59E0B" },
              { label: "TỔNG GIỜ THỰC & OT", value: `${summaryData?.summary?.total_net_working_hours ?? summaryData?.summary?.total_working_hours ?? 0}h`, sub: `OT: +${summaryData?.summary?.total_overtime_hours ?? 0}h`, color: "#C084FC" },
            ].map((card) => (
              <div key={card.label} style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "15px 16px" }}>
                <div style={{ fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.08em" }}>{card.label}</div>
                <div style={{ fontSize: 25, fontWeight: 800, color: card.color, marginTop: 6 }}>{card.value}</div>
                <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>{card.sub}</div>
              </div>
            ))}
          </div>

          <div style={{ display: "grid", gridTemplateColumns: "1.4fr 1fr", gap: 16 }}>
            {/* Department Attendance Leaderboard */}
            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
              <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>🏢 Xếp hạng Chuyên cần Theo Phòng Ban</div>
              {(summaryData?.department_breakdown || []).length === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>Chưa có dữ liệu phòng ban.</div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {(summaryData?.department_breakdown || []).map((dp) => (
                    <div key={dp.department} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "8px 12px", borderRadius: 9, background: "rgba(255,255,255,0.025)", border: "1px solid rgba(255,255,255,0.05)", fontSize: 12.5 }}>
                      <div>
                        <span style={{ fontWeight: 700, color: "var(--text-primary)" }}>{dp.department}</span>
                        <span style={{ marginLeft: 8, fontSize: 11, color: "var(--text-muted)" }}>({dp.employees} NV · {dp.work_credits} công)</span>
                      </div>
                      <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                        <span style={{ fontSize: 11.5, color: "#38BDF8" }}>Đúng giờ {dp.punctuality_rate}%</span>
                        <span style={{ fontWeight: 800, color: dp.attendance_rate >= 85 ? "#00D4AA" : "#F59E0B" }}>{dp.attendance_rate}%</span>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* HR Attention Watchlist */}
            <div style={{ background: "var(--bg-card)", border: "1px solid rgba(245,158,11,0.28)", borderRadius: 14, padding: "16px 18px" }}>
              <div style={{ fontSize: 14.5, fontWeight: 700, color: "#FBBF24", marginBottom: 10 }}>⚠️ Nhân sự Cần Chú Ý (Muộn / Quên Check-out)</div>
              {(summaryData?.attention_watchlist || []).length === 0 ? (
                <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>Không có nhân sự vi phạm kỷ luật đi muộn/quên chấm công trong kỳ.</div>
              ) : (
                <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                  {(summaryData?.attention_watchlist || []).map((w) => (
                    <div key={w.employee_id} style={{ display: "flex", alignItems: "center", justifyContent: "space-between", padding: "8px 10px", borderRadius: 8, background: "rgba(245,158,11,0.08)", fontSize: 12 }}>
                      <div>
                        <strong style={{ color: "var(--text-primary)" }}>{w.name}</strong>{" "}
                        <span style={{ color: "var(--text-muted)" }}>({w.department})</span>
                      </div>
                      <span style={{ color: "#FBBF24", fontWeight: 700 }}>
                        {w.late_days} muộn ({w.total_late_minutes}p) · {w.single_punch_days} thiếu ra
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>

          <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, overflow: "hidden" }}>
            {loading ? (
              <div style={{ padding: 36, textAlign: "center", color: "var(--text-muted)" }}>Đang tổng hợp bảng công kỳ...</div>
            ) : (summaryData?.records || []).length === 0 ? (
              <div style={{ padding: 36, textAlign: "center", color: "var(--text-muted)" }}>Chưa có dữ liệu tổng hợp công trong kỳ này.</div>
            ) : (
              <div style={{ overflowX: "auto" }}>
                <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
                  <thead>
                    <tr style={{ borderBottom: "1px solid var(--border)", color: "var(--text-muted)", textAlign: "left" }}>
                      <th style={{ padding: "11px 12px" }}>MÃ NV</th>
                      <th style={{ padding: "11px 12px" }}>HỌ VÀ TÊN</th>
                      <th style={{ padding: "11px 12px" }}>PHÒNG BAN</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>CÔNG / CHUẨN</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>ĐÚNG GIỜ</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>MUỘN (PHÚT)</th>
                      <th style={{ padding: "11px 12px", textAlign: "center" }}>PHÉP / VẮNG</th>
                      <th style={{ padding: "11px 12px", textAlign: "right" }}>THỰC LÀM / OT</th>
                      <th style={{ padding: "11px 12px", textAlign: "right" }}>CHUYÊN CẦN</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(summaryData?.records || []).map((r) => (
                      <tr key={r.employee_id} style={{ borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
                        <td style={{ padding: "11px 12px", fontFamily: "monospace", color: "#00D4AA", fontWeight: 700 }}>{r.employee_id}</td>
                        <td style={{ padding: "11px 12px" }}>
                          <div style={{ color: "var(--text-primary)", fontWeight: 600 }}>{r.name}</div>
                          <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{r.position || "Nhân viên"}</div>
                        </td>
                        <td style={{ padding: "11px 12px", color: "var(--text-secondary)" }}>{r.department}</td>
                        <td style={{ padding: "11px 12px", textAlign: "center", fontWeight: 800, color: "#00D4AA" }}>
                          {(r.total_work_credits ?? r.present_days).toFixed(1)} <span style={{ color: "var(--text-muted)", fontWeight: 500 }}>/ {r.standard_work_days}</span>
                        </td>
                        <td style={{ padding: "11px 12px", textAlign: "center", color: "#22C55E", fontWeight: 600 }}>
                          {r.on_time_days} ({r.punctuality_rate ?? 0}%)
                        </td>
                        <td style={{ padding: "11px 12px", textAlign: "center", color: r.late_days > 0 ? "#F59E0B" : "var(--text-muted)" }}>
                          {r.late_days} buổi ({r.total_late_minutes}p)
                        </td>
                        <td style={{ padding: "11px 12px", textAlign: "center" }}>
                          <span style={{ color: "#34D399", fontWeight: 600 }}>{r.leave_days ?? 0}</span>
                          <span style={{ color: "var(--text-muted)" }}> / </span>
                          <span style={{ color: r.absent_days > 0 ? "#EF4444" : "var(--text-muted)", fontWeight: 600 }}>{r.absent_days}</span>
                        </td>
                        <td style={{ padding: "11px 12px", textAlign: "right", color: "var(--text-primary)", fontWeight: 600 }}>
                          {(r.net_working_hours ?? r.total_working_hours).toFixed(1)}h{" "}
                          {r.overtime_hours > 0 ? <span style={{ color: "#C084FC" }}>(+{r.overtime_hours}h)</span> : null}
                        </td>
                        <td style={{ padding: "11px 12px", textAlign: "right", fontWeight: 800, color: r.attendance_rate >= 85 ? "#00D4AA" : "#F59E0B" }}>{r.attendance_rate}%</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        </>
      )}

      {/* ────────── MODE 3: EXCEL-STYLE MONTHLY MATRIX (D1..D31) ────────── */}
      {mode === "matrix" && (
        <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px", display: "flex", flexDirection: "column", gap: 12 }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
            <div>
              <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
                Bảng Chấm Công Ma Trận Tháng {matrixData?.month || matrixMonth} (Công chuẩn: {matrixData?.standard_work_days ?? "--"} ngày)
              </div>
              <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 3 }}>
                Bấm trực tiếp vào bất kỳ ô ngày nào để xem log quét Face ID và giải trình / bổ sung công.
              </div>
            </div>
            <div style={{ display: "flex", gap: 6, flexWrap: "wrap", fontSize: 11 }}>
              {[
                { c: "X", lbl: "Đủ công" },
                { c: "OT", lbl: "Tăng ca" },
                { c: "M", lbl: "Đi muộn" },
                { c: "Q", lbl: "Thiếu Out" },
                { c: "P", lbl: "Phép/GT" },
                { c: "V", lbl: "Vắng" },
              ].map((leg) => {
                const st = getMatrixCellStyle(leg.c);
                return (
                  <span key={leg.c} style={{ padding: "3px 7px", borderRadius: 5, background: st.bg, color: st.color, border: `1px solid ${st.border}`, fontWeight: 700 }}>
                    {leg.c}: {leg.lbl}
                  </span>
                );
              })}
            </div>
          </div>

          {loading ? (
            <div style={{ padding: 36, textAlign: "center", color: "var(--text-muted)" }}>Đang lập bảng ma trận công D1–D31...</div>
          ) : (matrixData?.rows || []).length === 0 ? (
            <div style={{ padding: 36, textAlign: "center", color: "var(--text-muted)" }}>Chưa có nhân viên phù hợp bộ lọc.</div>
          ) : (
            <div style={{ overflowX: "auto", border: "1px solid var(--border)", borderRadius: 10 }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 11.5 }}>
                <thead>
                  <tr style={{ background: "rgba(255,255,255,0.03)", borderBottom: "1px solid var(--border)", color: "var(--text-muted)" }}>
                    <th style={{ padding: "8px 10px", textAlign: "left", minWidth: 165, position: "sticky", left: 0, background: "var(--bg-secondary)", zIndex: 2 }}>NHÂN VIÊN</th>
                    <th style={{ padding: "8px 8px", textAlign: "center", minWidth: 64 }}>CÔNG</th>
                    {(matrixData?.day_headers || []).map((dh) => (
                      <th
                        key={dh.day}
                        style={{
                          padding: "6px 4px",
                          textAlign: "center",
                          minWidth: 32,
                          color: dh.is_weekend ? "#94A3B8" : "var(--text-primary)",
                          background: dh.is_weekend ? "rgba(148,163,184,0.08)" : "transparent",
                        }}
                      >
                        <div>{dh.day}</div>
                        <div style={{ fontSize: 9.5, opacity: 0.75 }}>{dh.weekday}</div>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(matrixData?.rows || []).map((row) => (
                    <tr key={row.employee_id} style={{ borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
                      <td style={{ padding: "8px 10px", position: "sticky", left: 0, background: "var(--bg-card)", zIndex: 1, borderRight: "1px solid var(--border)" }}>
                        <div style={{ fontWeight: 700, color: "var(--text-primary)", whiteSpace: "nowrap" }}>{row.name}</div>
                        <div style={{ fontSize: 10, color: "var(--text-muted)" }}>{row.employee_id} · {row.department}</div>
                      </td>
                      <td style={{ padding: "8px", textAlign: "center", fontWeight: 800, color: "#00D4AA", borderRight: "1px solid var(--border)" }}>
                        {row.total_work_credits.toFixed(1)}
                      </td>
                      {row.cells.map((cell) => {
                        const cs = getMatrixCellStyle(cell.code);
                        return (
                          <td key={cell.day} style={{ padding: 3, textAlign: "center" }}>
                            <button
                              type="button"
                              title={`${row.name} (${cell.iso_date})\n${cell.note || "Chưa có dữ liệu"}${cell.check_in ? `\nVào: ${cell.check_in}` : ""}${cell.check_out ? ` · Ra: ${cell.check_out}` : ""}`}
                              onClick={() => void openEmployeeDrawer(row.employee_id, cell.iso_date)}
                              style={{
                                width: 28,
                                height: 26,
                                borderRadius: 5,
                                background: cs.bg,
                                color: cs.color,
                                border: `1px solid ${cs.border}`,
                                fontSize: 10.5,
                                fontWeight: 700,
                                cursor: "pointer",
                              }}
                            >
                              {cell.code || "·"}
                            </button>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* ────────── EMPLOYEE TIMELINE & ADJUSTMENT SLIDE-OVER DRAWER ────────── */}
      {drawerOpen && (
        <div
          onClick={() => setDrawerOpen(false)}
          style={{ position: "fixed", inset: 0, zIndex: 9990, background: "var(--scrim-bg)", backdropFilter: "blur(6px)", display: "flex", justifyContent: "flex-end" }}
        >
          <div
            className="modal-container"
            onClick={(e) => e.stopPropagation()}
            style={{ width: "min(520px, 100vw)", height: "100%", background: "var(--bg-modal)", borderLeft: "1px solid var(--border)", padding: "22px 24px", overflowY: "auto", display: "flex", flexDirection: "column", gap: 16 }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12 }}>
              <div>
                <div style={{ fontSize: 11, fontWeight: 700, color: "#00D4AA", letterSpacing: "0.08em" }}>HỒ SƠ CHẤM CÔNG &amp; GIẢI TRÌNH HR</div>
                <h2 style={{ fontSize: 18, fontWeight: 800, color: "var(--text-primary)", marginTop: 4 }}>
                  {timelineData?.employee.name || "Đang tải..."}
                </h2>
                <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
                  {timelineData?.employee.employee_id} · {timelineData?.employee.department} · Ngày {timelineData?.date}
                </div>
              </div>
              <button
                onClick={() => setDrawerOpen(false)}
                style={{ padding: "6px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "rgba(255,255,255,0.04)", color: "var(--text-secondary)", cursor: "pointer", fontWeight: 700 }}
              >
                ✕
              </button>
            </div>

            {drawerLoading || !timelineData ? (
              <div style={{ padding: 40, textAlign: "center", color: "var(--text-muted)" }}>Đang tải lịch sử Face ID...</div>
            ) : (
              <>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(3, 1fr)", gap: 10 }}>
                  <div style={{ padding: "10px 12px", borderRadius: 10, background: "rgba(255,255,255,0.03)", border: "1px solid var(--border)" }}>
                    <div style={{ fontSize: 10, color: "var(--text-muted)", fontWeight: 700 }}>VÀO / RA</div>
                    <div style={{ fontSize: 14, fontWeight: 700, color: "var(--text-primary)", marginTop: 4 }}>
                      {timelineData.evaluation.check_in?.slice(0, 5) || "--:--"} → {timelineData.evaluation.check_out?.slice(0, 5) || "--:--"}
                    </div>
                  </div>
                  <div style={{ padding: "10px 12px", borderRadius: 10, background: "rgba(255,255,255,0.03)", border: "1px solid var(--border)" }}>
                    <div style={{ fontSize: 10, color: "var(--text-muted)", fontWeight: 700 }}>THỰC LÀM</div>
                    <div style={{ fontSize: 14, fontWeight: 700, color: "#38BDF8", marginTop: 4 }}>
                      {timelineData.evaluation.net_hours.toFixed(2)}h
                    </div>
                  </div>
                  <div style={{ padding: "10px 12px", borderRadius: 10, background: "rgba(0,212,170,0.08)", border: "1px solid rgba(0,212,170,0.28)" }}>
                    <div style={{ fontSize: 10, color: "#00D4AA", fontWeight: 700 }}>CÔNG QUY ĐỔI</div>
                    <div style={{ fontSize: 14, fontWeight: 800, color: "#00D4AA", marginTop: 4 }}>
                      {timelineData.evaluation.work_credit.toFixed(1)} công
                    </div>
                  </div>
                </div>

                {/* Punch Timeline */}
                <div style={{ background: "rgba(255,255,255,0.02)", border: "1px solid var(--border)", borderRadius: 12, padding: "14px" }}>
                  <div style={{ fontSize: 13, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>
                    📸 Lịch sử Quét FaceGate trong ngày ({timelineData.punches.length} lượt)
                  </div>
                  {timelineData.punches.length === 0 ? (
                    <div style={{ fontSize: 12, color: "var(--text-muted)" }}>Không ghi nhận lượt nhận diện khuôn mặt nào trong ngày này.</div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 200, overflowY: "auto" }}>
                      {timelineData.punches.map((p) => (
                        <div key={p.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 10px", borderRadius: 8, background: "rgba(255,255,255,0.03)", fontSize: 12 }}>
                          <div>
                            <strong style={{ fontFamily: "monospace", color: "#00D4AA" }}>{p.time}</strong>
                            <span style={{ marginLeft: 8, color: "var(--text-primary)", fontWeight: 600 }}>{p.door_name}</span>
                            <div style={{ fontSize: 10.5, color: "var(--text-muted)" }}>Cam: {p.camera_name} · Tin cậy AI: {p.confidence}%</div>
                          </div>
                          <span style={{ padding: "2px 8px", borderRadius: 6, fontSize: 10.5, fontWeight: 700, background: p.result === "GRANTED" ? "rgba(0,212,170,0.16)" : "rgba(239,68,68,0.16)", color: p.result === "GRANTED" ? "#00D4AA" : "#F87171" }}>
                            {p.result}
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                {/* HR Adjustment / Leave / Missed Punch Form */}
                <div style={{ background: "rgba(59,130,246,0.06)", border: "1px solid rgba(59,130,246,0.25)", borderRadius: 12, padding: "16px", display: "flex", flexDirection: "column", gap: 12 }}>
                  <div style={{ fontSize: 13.5, fontWeight: 700, color: "var(--accent-blue)" }}>
                    ✍️ Điều chỉnh &amp; Giải trình Công (HR Approval)
                  </div>

                  <div>
                    <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Loại giải trình / Nghỉ phép</label>
                    <select
                      value={adjType}
                      onChange={(e) => {
                        const val = e.target.value;
                        setAdjType(val);
                        if (val === "HALF_DAY_LEAVE") setAdjCredit("0.5");
                        else if (val === "UNPAID_LEAVE") setAdjCredit("0.0");
                        else setAdjCredit("1.0");
                      }}
                      style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 12.5 }}
                    >
                      <option value="FORGOT_PUNCH" style={DARK_OPTION_STYLE}>Bổ sung giờ chấm công (Quên Check-In/Out)</option>
                      <option value="EXCUSED_LATE" style={DARK_OPTION_STYLE}>Miễn phạt đi muộn (Có lý do hợp lệ)</option>
                      <option value="LEAVE_PAID" style={DARK_OPTION_STYLE}>Nghỉ phép có lương (1.0 công)</option>
                      <option value="HALF_DAY_LEAVE" style={DARK_OPTION_STYLE}>Nghỉ phép nửa ngày (0.5 công)</option>
                      <option value="BUSINESS_TRIP" style={DARK_OPTION_STYLE}>Đi công tác ngoài (1.0 công)</option>
                      <option value="WFH" style={DARK_OPTION_STYLE}>Làm việc từ xa / WFH (1.0 công)</option>
                      <option value="UNPAID_LEAVE" style={DARK_OPTION_STYLE}>Nghỉ không lương (0.0 công)</option>
                    </select>
                  </div>

                  <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr 1fr", gap: 10 }}>
                    <div>
                      <label style={{ display: "block", fontSize: 11, color: "var(--text-secondary)", marginBottom: 4 }}>Bổ sung Giờ Vào</label>
                      <input type="time" value={adjCheckIn} onChange={(e) => setAdjCheckIn(e.target.value)} style={{ width: "100%", padding: "7px 8px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 12.5 }} />
                    </div>
                    <div>
                      <label style={{ display: "block", fontSize: 11, color: "var(--text-secondary)", marginBottom: 4 }}>Bổ sung Giờ Ra</label>
                      <input type="time" value={adjCheckOut} onChange={(e) => setAdjCheckOut(e.target.value)} style={{ width: "100%", padding: "7px 8px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 12.5 }} />
                    </div>
                    <div>
                      <label style={{ display: "block", fontSize: 11, color: "var(--text-secondary)", marginBottom: 4 }}>Công quy đổi</label>
                      <select value={adjCredit} onChange={(e) => setAdjCredit(e.target.value)} style={{ width: "100%", padding: "7px 8px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 12.5 }}>
                        <option value="1.0" style={DARK_OPTION_STYLE}>1.0 công</option>
                        <option value="0.5" style={DARK_OPTION_STYLE}>0.5 công</option>
                        <option value="0.0" style={DARK_OPTION_STYLE}>0.0 công</option>
                      </select>
                    </div>
                  </div>

                  <div>
                    <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Lý do / Ghi chú duyệt công</label>
                    <textarea
                      rows={2}
                      value={adjReason}
                      onChange={(e) => setAdjReason(e.target.value)}
                      placeholder="VD: Quên chấm công ra lúc về, đã xác nhận với trưởng phòng..."
                      style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 12.5, resize: "vertical" }}
                    />
                  </div>

                  <div style={{ display: "flex", justifyContent: "space-between", gap: 10 }}>
                    {timelineData.adjustment ? (
                      <button
                        type="button"
                        disabled={savingAdj}
                        onClick={() => void handleDeleteAdjustment()}
                        style={{ padding: "8px 12px", borderRadius: 8, border: "1px solid rgba(239,68,68,0.4)", background: "rgba(239,68,68,0.14)", color: "var(--accent-danger-text)", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
                      >
                        🗑️ Xóa phiếu điều chỉnh
                      </button>
                    ) : (
                      <span />
                    )}
                    <button
                      type="button"
                      disabled={savingAdj}
                      onClick={() => void handleSaveAdjustment()}
                      style={{ padding: "8px 16px", borderRadius: 8, border: "none", background: "linear-gradient(135deg, #00D4AA, #3B82F6)", color: "#FFF", fontSize: 12.5, fontWeight: 700, cursor: savingAdj ? "wait" : "pointer" }}
                    >
                      {savingAdj ? "Đang lưu..." : "✓ Duyệt & Cập nhật công"}
                    </button>
                  </div>
                </div>
              </>
            )}
          </div>
        </div>
      )}

      {/* ────────── HR SHIFT POLICY MODAL ────────── */}
      {policyOpen && policyDraft && (
        <div
          onClick={() => setPolicyOpen(false)}
          style={{ position: "fixed", inset: 0, zIndex: 9995, background: "var(--scrim-bg)", backdropFilter: "blur(6px)", display: "flex", alignItems: "center", justifyContent: "center", padding: 16 }}
        >
          <div
            className="modal-container"
            onClick={(e) => e.stopPropagation()}
            style={{ width: "min(540px, 100%)", background: "var(--bg-modal)", border: "1px solid var(--border)", borderRadius: 16, padding: "22px 24px", display: "flex", flexDirection: "column", gap: 14, boxShadow: "var(--shadow-modal)" }}
          >
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center" }}>
              <h3 style={{ fontSize: 17, fontWeight: 800, color: "var(--text-primary)" }}>⚙️ Cấu hình Ca làm việc &amp; Quy tắc Tính công</h3>
              <button onClick={() => setPolicyOpen(false)} style={{ background: "transparent", border: "none", color: "var(--text-muted)", fontSize: 16, cursor: "pointer" }}>✕</button>
            </div>

            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 12 }}>
              <div style={{ gridColumn: "1 / -1" }}>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Tên ca làm việc chuẩn</label>
                <input
                  type="text"
                  value={policyDraft.shift_name}
                  onChange={(e) => setPolicyDraft({ ...policyDraft, shift_name: e.target.value })}
                  style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 13 }}
                />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Giờ bắt đầu ca (Check-In)</label>
                <input type="time" value={policyDraft.work_start} onChange={(e) => setPolicyDraft({ ...policyDraft, work_start: e.target.value })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Giờ kết thúc ca (Check-Out)</label>
                <input type="time" value={policyDraft.work_end} onChange={(e) => setPolicyDraft({ ...policyDraft, work_end: e.target.value })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Nghỉ trưa từ</label>
                <input type="time" value={policyDraft.lunch_start} onChange={(e) => setPolicyDraft({ ...policyDraft, lunch_start: e.target.value })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Nghỉ trưa đến</label>
                <input type="time" value={policyDraft.lunch_end} onChange={(e) => setPolicyDraft({ ...policyDraft, lunch_end: e.target.value })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Ân hạn đi muộn (Phút)</label>
                <input type="number" min={0} max={120} value={policyDraft.grace_minutes} onChange={(e) => setPolicyDraft({ ...policyDraft, grace_minutes: Number(e.target.value) })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Trừ nghỉ trưa tối đa (Phút)</label>
                <input type="number" min={0} max={180} value={policyDraft.lunch_deduct_minutes} onChange={(e) => setPolicyDraft({ ...policyDraft, lunch_deduct_minutes: Number(e.target.value) })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Giờ tối thiểu đạt 1.0 công</label>
                <input type="number" step="0.5" min={4} max={12} value={policyDraft.full_day_min_hours} onChange={(e) => setPolicyDraft({ ...policyDraft, full_day_min_hours: Number(e.target.value) })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
              <div>
                <label style={{ display: "block", fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 4 }}>Giờ tối thiểu đạt 0.5 công</label>
                <input type="number" step="0.5" min={1} max={6} value={policyDraft.half_day_min_hours} onChange={(e) => setPolicyDraft({ ...policyDraft, half_day_min_hours: Number(e.target.value) })} style={{ width: "100%", padding: "8px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)" }} />
              </div>
            </div>

            <div>
              <div style={{ fontSize: 11.5, color: "var(--text-secondary)", marginBottom: 6 }}>Ngày làm việc chuẩn trong tuần</div>
              <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                {[
                  { d: 1, lbl: "T2" },
                  { d: 2, lbl: "T3" },
                  { d: 3, lbl: "T4" },
                  { d: 4, lbl: "T5" },
                  { d: 5, lbl: "T6" },
                  { d: 6, lbl: "T7" },
                  { d: 7, lbl: "CN" },
                ].map((wd) => {
                  const active = policyDraft.work_days.includes(wd.d);
                  return (
                    <button
                      key={wd.d}
                      type="button"
                      onClick={() => {
                        const next = active ? policyDraft.work_days.filter((x) => x !== wd.d) : [...policyDraft.work_days, wd.d].sort();
                        if (next.length > 0) setPolicyDraft({ ...policyDraft, work_days: next });
                      }}
                      style={{
                        padding: "6px 12px",
                        borderRadius: 7,
                        border: active ? "1px solid rgba(0,212,170,0.5)" : "1px solid var(--border)",
                        background: active ? "rgba(0,212,170,0.18)" : "rgba(255,255,255,0.03)",
                        color: active ? "#00D4AA" : "var(--text-muted)",
                        fontSize: 12,
                        fontWeight: 700,
                        cursor: "pointer",
                      }}
                    >
                      {wd.lbl}
                    </button>
                  );
                })}
              </div>
            </div>

            <div style={{ display: "flex", justifyContent: "flex-end", gap: 10, marginTop: 6 }}>
              <button onClick={() => setPolicyOpen(false)} style={{ padding: "8px 14px", borderRadius: 8, border: "1px solid var(--border)", background: "transparent", color: "var(--text-secondary)", cursor: "pointer" }}>
                Hủy
              </button>
              <button
                disabled={savingPolicy}
                onClick={() => void handleSavePolicy()}
                style={{ padding: "8px 18px", borderRadius: 8, border: "none", background: "linear-gradient(135deg, #00D4AA, #3B82F6)", color: "#FFF", fontWeight: 700, cursor: savingPolicy ? "wait" : "pointer" }}
              >
                {savingPolicy ? "Đang lưu..." : "Lưu chính sách ca"}
              </button>
            </div>
          </div>
        </div>
      )}
    </>
  );
}
