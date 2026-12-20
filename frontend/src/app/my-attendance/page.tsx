"use client";

import React, { useState, useEffect, useMemo, useCallback, useSyncExternalStore } from "react";
import Link from "next/link";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { api } from "@/lib/api";
import { getSession } from "@/lib/auth";

const emptySubscribe = () => () => {};

interface AccessLogItem {
  id: string;
  log_number?: number;
  timestamp: string;
  time: string; // HH:MM:SS
  date: string; // DD/MM/YYYY
  full_timestamp: string;
  door_name: string;
  camera_name: string;
  result: string;
  confidence: number;
  liveness_passed: boolean;
  latency_ms?: number;
  relay_status?: string;
}

interface DaySummary {
  isoDate: string;      // YYYY-MM-DD
  displayDate: string;  // DD/MM/YYYY
  dayNumber: number;
  weekdayLabel: string;
  isWeekend: boolean;
  checkIn: string | null;
  checkOut: string | null;
  durationText: string;
  doorName: string;
  totalPunches: number;
  grantedCount: number;
  deniedCount: number;
  status: "ON_TIME" | "LATE" | "WEEKEND" | "ABSENT" | "DENIED_ONLY";
  logs: AccessLogItem[];
}

const WEEKDAY_VN = ["CN", "T2", "T3", "T4", "T5", "T6", "T7"];
const LATE_THRESHOLD = "08:30:00";

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function getCurrentMonthStr(): string {
  const now = new Date();
  return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}`;
}

function getTodayIso(): string {
  const now = new Date();
  return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
}

function timeToSeconds(hhmmss: string): number {
  const [h = "0", m = "0", s = "0"] = hhmmss.split(":");
  return Number(h) * 3600 + Number(m) * 60 + Number(s);
}

function formatDuration(checkIn: string | null, checkOut: string | null): string {
  if (!checkIn || !checkOut) return "--";
  const diff = timeToSeconds(checkOut) - timeToSeconds(checkIn);
  if (diff <= 0) return "--";
  const hours = Math.floor(diff / 3600);
  const mins = Math.floor((diff % 3600) / 60);
  return `${hours}h ${pad2(mins)}m`;
}

export default function MyAttendancePage() {
  const isClient = useSyncExternalStore(emptySubscribe, () => true, () => false);
  const user = isClient ? (getSession()?.user ?? null) : null;
  const [selectedMonth, setSelectedMonth] = useState<string>(getCurrentMonthStr);
  const [selectedDateIso, setSelectedDateIso] = useState<string>(getTodayIso);
  const [filterMode, setFilterMode] = useState<"worked" | "all" | "late">("worked");
  const [logs, setLogs] = useState<AccessLogItem[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string>("");

  const fetchMonthLogs = useCallback(async (monthStr: string) => {
    setLoading(true);
    setError("");
    try {
      const [yStr, mStr] = monthStr.split("-");
      const year = Number(yStr);
      const month = Number(mStr);
      const lastDay = new Date(year, month, 0).getDate();
      const dateFrom = `${year}-${pad2(month)}-01`;
      const dateTo = `${year}-${pad2(month)}-${pad2(lastDay)}`;

      const res = await api.accessLogs.myLogs({
        date_from: dateFrom,
        date_to: dateTo,
        limit: 500,
      });
      setLogs(Array.isArray(res?.items) ? res.items : []);
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : "Không thể tải dữ liệu chấm công.");
      setLogs([]);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    let active = true;
    Promise.resolve().then(() => {
      if (active) void fetchMonthLogs(selectedMonth);
    });
    return () => {
      active = false;
    };
  }, [selectedMonth, fetchMonthLogs]);

  // Chuyển tháng trước / sau
  const shiftMonth = (delta: number) => {
    const [yStr, mStr] = selectedMonth.split("-");
    const d = new Date(Number(yStr), Number(mStr) - 1 + delta, 1);
    const nextMonth = `${d.getFullYear()}-${pad2(d.getMonth() + 1)}`;
    setSelectedMonth(nextMonth);
    setSelectedDateIso(`${nextMonth}-01`);
  };

  // Tổng hợp bảng chấm công từng ngày trong tháng
  const dailySummaries = useMemo<DaySummary[]>(() => {
    const [yStr, mStr] = selectedMonth.split("-");
    const year = Number(yStr);
    const month = Number(mStr);
    const daysInMonth = new Date(year, month, 0).getDate();

    const byDate = new Map<string, AccessLogItem[]>();
    for (const log of logs) {
      const arr = byDate.get(log.date) || [];
      arr.push(log);
      byDate.set(log.date, arr);
    }

    const todayIso = getTodayIso();
    const list: DaySummary[] = [];

    for (let day = 1; day <= daysInMonth; day++) {
      const dt = new Date(year, month - 1, day);
      const isoDate = `${year}-${pad2(month)}-${pad2(day)}`;
      const displayDate = `${pad2(day)}/${pad2(month)}/${year}`;
      const dow = dt.getDay();
      const isWeekend = dow === 0 || dow === 6;

      const dayLogs = (byDate.get(displayDate) || []).slice().sort(
        (a, b) => timeToSeconds(a.time) - timeToSeconds(b.time)
      );
      const granted = dayLogs.filter((l) => l.result === "GRANTED");
      const denied = dayLogs.filter((l) => l.result !== "GRANTED");

      const checkIn = granted.length > 0 ? granted[0].time : null;
      const checkOut = granted.length >= 2 ? granted[granted.length - 1].time : null;

      let status: DaySummary["status"] = "ABSENT";
      if (checkIn) {
        status = checkIn <= LATE_THRESHOLD ? "ON_TIME" : "LATE";
      } else if (dayLogs.length > 0) {
        status = "DENIED_ONLY";
      } else if (isWeekend) {
        status = "WEEKEND";
      } else if (isoDate > todayIso) {
        status = "WEEKEND"; // ngày tương lai không đánh vắng
      }

      list.push({
        isoDate,
        displayDate,
        dayNumber: day,
        weekdayLabel: WEEKDAY_VN[dow],
        isWeekend,
        checkIn,
        checkOut,
        durationText: formatDuration(checkIn, checkOut),
        doorName: granted[0]?.door_name || dayLogs[0]?.door_name || "--",
        totalPunches: dayLogs.length,
        grantedCount: granted.length,
        deniedCount: denied.length,
        status,
        logs: dayLogs,
      });
    }

    return list;
  }, [selectedMonth, logs]);

  // KPI tháng
  const stats = useMemo(() => {
    const workedDays = dailySummaries.filter((d) => d.checkIn !== null).length;
    const onTimeDays = dailySummaries.filter((d) => d.status === "ON_TIME").length;
    const lateDays = dailySummaries.filter((d) => d.status === "LATE").length;
    const totalGranted = logs.filter((l) => l.result === "GRANTED").length;
    const todayIso = getTodayIso();
    const todaySummary = dailySummaries.find((d) => d.isoDate === todayIso) || null;
    return { workedDays, onTimeDays, lateDays, totalGranted, todaySummary };
  }, [dailySummaries, logs]);

  // Lọc danh sách hiển thị trong bảng
  const filteredRows = useMemo(() => {
    if (filterMode === "worked") return dailySummaries.filter((d) => d.totalPunches > 0);
    if (filterMode === "late") return dailySummaries.filter((d) => d.status === "LATE");
    return dailySummaries;
  }, [dailySummaries, filterMode]);

  // Ngày đang chọn để xem chi tiết
  const selectedDay = useMemo(() => {
    return dailySummaries.find((d) => d.isoDate === selectedDateIso) || null;
  }, [dailySummaries, selectedDateIso]);

  const handleDateInputChange = (iso: string) => {
    if (!iso) return;
    setSelectedDateIso(iso);
    const m = iso.slice(0, 7);
    if (m !== selectedMonth) {
      setSelectedMonth(m);
    }
  };

  const renderStatusBadge = (s: DaySummary["status"]) => {
    switch (s) {
      case "ON_TIME":
        return (
          <span style={{ padding: "3px 9px", borderRadius: 20, fontSize: 11, fontWeight: 600, background: "rgba(0,212,170,0.14)", color: "#00D4AA", border: "1px solid rgba(0,212,170,0.3)" }}>
            Đúng giờ
          </span>
        );
      case "LATE":
        return (
          <span style={{ padding: "3px 9px", borderRadius: 20, fontSize: 11, fontWeight: 600, background: "rgba(245,158,11,0.14)", color: "#F59E0B", border: "1px solid rgba(245,158,11,0.3)" }}>
            Đi muộn
          </span>
        );
      case "DENIED_ONLY":
        return (
          <span style={{ padding: "3px 9px", borderRadius: 20, fontSize: 11, fontWeight: 600, background: "rgba(239,68,68,0.14)", color: "#EF4444", border: "1px solid rgba(239,68,68,0.3)" }}>
            Từ chối
          </span>
        );
      case "WEEKEND":
        return (
          <span style={{ padding: "3px 9px", borderRadius: 20, fontSize: 11, fontWeight: 500, background: "rgba(148,163,184,0.1)", color: "#64748B" }}>
            --
          </span>
        );
      default:
        return (
          <span style={{ padding: "3px 9px", borderRadius: 20, fontSize: 11, fontWeight: 500, background: "rgba(148,163,184,0.1)", color: "#94A3B8" }}>
            Không có dữ liệu
          </span>
        );
    }
  };

  return (
    <div style={{ display: "flex", height: "100vh", background: "var(--bg-primary)", overflow: "hidden" }}>
      <Sidebar />
      <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <TopBar />
        <main style={{ flex: 1, overflowY: "auto", padding: "24px 28px" }}>
          {user && (user.status === "WAITING" || user.has_face_registration === false) && (
            <div
              style={{
                marginBottom: 18,
                padding: "14px 18px",
                borderRadius: 12,
                background: "rgba(245, 158, 11, 0.1)",
                border: "1px solid rgba(245, 158, 11, 0.35)",
                display: "flex",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 12,
                flexWrap: "wrap",
              }}
            >
              <div style={{ display: "flex", alignItems: "center", gap: 10, color: "#FDE68A", fontSize: 13 }}>
                <span style={{ fontSize: 18 }}>🪪</span>
                <span>
                  Tài khoản của bạn đang ở trạng thái <strong>Chờ nạp Face ID</strong>. Vui lòng hoàn tất đăng ký khuôn mặt 5 góc để kích hoạt quyền chấm công và mở cửa.
                </span>
              </div>
              <Link
                href="/face-registration"
                style={{
                  padding: "7px 14px",
                  borderRadius: 8,
                  background: "linear-gradient(135deg, #00D4AA 0%, #0072FF 100%)",
                  color: "#FFFFFF",
                  fontSize: 12.5,
                  fontWeight: 700,
                  textDecoration: "none",
                  whiteSpace: "nowrap",
                }}
              >
                Đăng ký khuôn mặt ngay →
              </Link>
            </div>
          )}
          {/* Header & Bộ lọc tháng / ngày */}
          <div style={{ display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 16, marginBottom: 22 }}>
            <div>
              <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--text-primary)", margin: 0 }}>
                Bảng Chấm Công Cá Nhân
              </h1>
              <p style={{ fontSize: 13, color: "var(--text-secondary)", marginTop: 4 }}>
                {user ? `${user.name} (${user.employee_id}) • ${user.department}` : "Theo dõi giờ check-in / check-out theo tháng và từng ngày cụ thể"}
              </p>
            </div>

            <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
              {/* Chọn tháng */}
              <div style={{ display: "flex", alignItems: "center", gap: 4, background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 10, padding: "4px 8px" }}>
                <button
                  type="button"
                  onClick={() => shiftMonth(-1)}
                  title="Tháng trước"
                  style={{ background: "transparent", border: "none", color: "var(--text-secondary)", cursor: "pointer", padding: "4px 8px", borderRadius: 6, fontSize: 14 }}
                >
                  ◀
                </button>
                <input
                  type="month"
                  value={selectedMonth}
                  onChange={(e) => {
                    if (e.target.value) {
                      setSelectedMonth(e.target.value);
                      setSelectedDateIso(`${e.target.value}-01`);
                    }
                  }}
                  style={{
                    background: "transparent",
                    border: "none",
                    color: "var(--text-primary)",
                    fontSize: 13,
                    fontWeight: 600,
                    outline: "none",
                    cursor: "pointer",
                  }}
                />
                <button
                  type="button"
                  onClick={() => shiftMonth(1)}
                  title="Tháng sau"
                  style={{ background: "transparent", border: "none", color: "var(--text-secondary)", cursor: "pointer", padding: "4px 8px", borderRadius: 6, fontSize: 14 }}
                >
                  ▶
                </button>
              </div>

              {/* Chọn ngày cụ thể */}
              <div style={{ display: "flex", alignItems: "center", gap: 6, background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 10, padding: "6px 10px" }}>
                <span style={{ fontSize: 12, color: "var(--text-muted)" }}>Ngày:</span>
                <input
                  type="date"
                  value={selectedDateIso}
                  onChange={(e) => handleDateInputChange(e.target.value)}
                  style={{
                    background: "transparent",
                    border: "none",
                    color: "var(--text-primary)",
                    fontSize: 13,
                    fontWeight: 500,
                    outline: "none",
                    cursor: "pointer",
                  }}
                />
              </div>

              <button
                type="button"
                onClick={() => handleDateInputChange(getTodayIso())}
                style={{
                  padding: "8px 14px",
                  borderRadius: 10,
                  background: "rgba(0,212,170,0.12)",
                  border: "1px solid rgba(0,212,170,0.3)",
                  color: "#00D4AA",
                  fontSize: 12,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                Hôm nay
              </button>
            </div>
          </div>

          {error && (
            <div style={{ padding: "12px 16px", borderRadius: 10, background: "rgba(239,68,68,0.1)", border: "1px solid rgba(239,68,68,0.3)", color: "#F87171", fontSize: 13, marginBottom: 18 }}>
              {error}
            </div>
          )}

          {/* KPI Cards */}
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))", gap: 14, marginBottom: 22 }}>
            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 6 }}>Check-in / Check-out hôm nay</div>
              <div style={{ display: "flex", alignItems: "baseline", gap: 10 }}>
                <span style={{ fontSize: 20, fontWeight: 700, color: "#00D4AA" }}>
                  {stats.todaySummary?.checkIn || "--:--:--"}
                </span>
                <span style={{ color: "var(--text-muted)", fontSize: 13 }}>→</span>
                <span style={{ fontSize: 20, fontWeight: 700, color: "#3B82F6" }}>
                  {stats.todaySummary?.checkOut || "--:--:--"}
                </span>
              </div>
              <div style={{ fontSize: 11, color: "var(--text-secondary)", marginTop: 6 }}>
                {stats.todaySummary?.checkIn
                  ? stats.todaySummary.checkOut
                    ? `Thời gian: ${stats.todaySummary.durationText}`
                    : "Đã check-in, chưa ghi nhận check-out"
                  : "Chưa có lượt chấm công hôm nay"}
              </div>
            </div>

            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 6 }}>Số ngày đi làm (tháng {selectedMonth})</div>
              <div style={{ fontSize: 26, fontWeight: 800, color: "var(--text-primary)" }}>{stats.workedDays} <span style={{ fontSize: 13, fontWeight: 500, color: "var(--text-muted)" }}>ngày</span></div>
              <div style={{ fontSize: 11, color: "#00D4AA", marginTop: 4 }}>
                Đúng giờ: {stats.onTimeDays} ngày
              </div>
            </div>

            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 6 }}>Đi muộn (sau 08:30)</div>
              <div style={{ fontSize: 26, fontWeight: 800, color: stats.lateDays > 0 ? "#F59E0B" : "var(--text-primary)" }}>
                {stats.lateDays} <span style={{ fontSize: 13, fontWeight: 500, color: "var(--text-muted)" }}>ngày</span>
              </div>
              <div style={{ fontSize: 11, color: "var(--text-secondary)", marginTop: 4 }}>
                Tính theo lần quét hợp lệ đầu tiên
              </div>
            </div>

            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
              <div style={{ fontSize: 12, color: "var(--text-muted)", marginBottom: 6 }}>Tổng lượt nhận diện thành công</div>
              <div style={{ fontSize: 26, fontWeight: 800, color: "#3B82F6" }}>{stats.totalGranted} <span style={{ fontSize: 13, fontWeight: 500, color: "var(--text-muted)" }}>lượt</span></div>
              <div style={{ fontSize: 11, color: "var(--text-secondary)", marginTop: 4 }}>
                Tổng số log trong tháng: {logs.length}
              </div>
            </div>
          </div>

          {/* Lịch tháng mini + Chi tiết ngày được chọn */}
          <div style={{ display: "grid", gridTemplateColumns: "minmax(300px, 1fr) minmax(340px, 1.3fr)", gap: 18, marginBottom: 22 }}>
            {/* Calendar Grid */}
            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: 18 }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
                <h2 style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)", margin: 0 }}>
                  Lịch tháng {selectedMonth}
                </h2>
                <div style={{ display: "flex", gap: 10, fontSize: 11, color: "var(--text-muted)" }}>
                  <span><span style={{ color: "#00D4AA" }}>●</span> Đúng giờ</span>
                  <span><span style={{ color: "#F59E0B" }}>●</span> Muộn</span>
                </div>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(7, 1fr)", gap: 6, textAlign: "center", marginBottom: 8 }}>
                {["T2", "T3", "T4", "T5", "T6", "T7", "CN"].map((d) => (
                  <div key={d} style={{ fontSize: 11, fontWeight: 600, color: "var(--text-muted)", padding: "4px 0" }}>
                    {d}
                  </div>
                ))}
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(7, 1fr)", gap: 6 }}>
                {(() => {
                  const first = dailySummaries[0];
                  if (!first) return null;
                  const [y, m] = selectedMonth.split("-").map(Number);
                  const firstDow = new Date(y, m - 1, 1).getDay(); // 0=CN, 1=T2...
                  const offset = firstDow === 0 ? 6 : firstDow - 1;
                  const blanks = Array.from({ length: offset }, (_, i) => (
                    <div key={`blank-${i}`} style={{ height: 42 }} />
                  ));
                  const cells = dailySummaries.map((day) => {
                    const isSelected = day.isoDate === selectedDateIso;
                    const dotColor =
                      day.status === "ON_TIME" ? "#00D4AA" :
                      day.status === "LATE" ? "#F59E0B" :
                      day.status === "DENIED_ONLY" ? "#EF4444" : "transparent";

                    return (
                      <button
                        type="button"
                        key={day.isoDate}
                        onClick={() => setSelectedDateIso(day.isoDate)}
                        style={{
                          height: 42,
                          borderRadius: 8,
                          border: isSelected ? "1.5px solid #00D4AA" : "1px solid var(--border)",
                          background: isSelected
                            ? "rgba(0,212,170,0.14)"
                            : day.checkIn
                            ? "rgba(255,255,255,0.03)"
                            : "transparent",
                          color: isSelected ? "#00D4AA" : day.isWeekend ? "var(--text-muted)" : "var(--text-primary)",
                          cursor: "pointer",
                          display: "flex",
                          flexDirection: "column",
                          alignItems: "center",
                          justifyContent: "center",
                          gap: 3,
                          fontSize: 12,
                          fontWeight: isSelected || day.checkIn ? 700 : 400,
                        }}
                      >
                        <span>{day.dayNumber}</span>
                        <span style={{ width: 5, height: 5, borderRadius: "50%", background: dotColor }} />
                      </button>
                    );
                  });
                  return [...blanks, ...cells];
                })()}
              </div>
            </div>

            {/* Chi tiết check-in / check-out của ngày cụ thể */}
            <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: 18, display: "flex", flexDirection: "column" }}>
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 14 }}>
                <div>
                  <h2 style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)", margin: 0 }}>
                    Chi tiết ngày {selectedDay ? `${selectedDay.displayDate} (${selectedDay.weekdayLabel})` : selectedDateIso}
                  </h2>
                  <p style={{ fontSize: 12, color: "var(--text-secondary)", margin: "4px 0 0" }}>
                    Check-in: <strong style={{ color: "#00D4AA" }}>{selectedDay?.checkIn || "--:--:--"}</strong>
                    {" • "}
                    Check-out: <strong style={{ color: "#3B82F6" }}>{selectedDay?.checkOut || "--:--:--"}</strong>
                    {" • "}
                    Tổng giờ: <strong>{selectedDay?.durationText || "--"}</strong>
                  </p>
                </div>
                {selectedDay && renderStatusBadge(selectedDay.status)}
              </div>

              {loading ? (
                <div style={{ padding: 30, textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>
                  Đang tải dữ liệu...
                </div>
              ) : !selectedDay || selectedDay.logs.length === 0 ? (
                <div style={{ flex: 1, display: "flex", alignItems: "center", justifyContent: "center", padding: 30, color: "var(--text-muted)", fontSize: 13, border: "1px dashed var(--border)", borderRadius: 10 }}>
                  Không có lượt quét khuôn mặt nào trong ngày này.
                </div>
              ) : (
                <div style={{ overflowY: "auto", maxHeight: 270, display: "flex", flexDirection: "column", gap: 8 }}>
                  {selectedDay.logs.map((log, idx) => {
                    const isGranted = log.result === "GRANTED";
                    const tag = isGranted
                      ? idx === 0
                        ? "CHECK-IN"
                        : idx === selectedDay.logs.filter((l) => l.result === "GRANTED").length - 1
                        ? "CHECK-OUT / QUÉT"
                        : "RA / VÀO"
                      : log.result;
                    return (
                      <div
                        key={log.id}
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          padding: "10px 12px",
                          borderRadius: 10,
                          background: "rgba(255,255,255,0.025)",
                          border: "1px solid var(--border)",
                          gap: 10,
                        }}
                      >
                        <div style={{ display: "flex", alignItems: "center", gap: 10 }}>
                          <span style={{
                            fontSize: 14, fontWeight: 700, fontFamily: "monospace",
                            color: isGranted ? "#00D4AA" : "#EF4444",
                          }}>
                            {log.time}
                          </span>
                          <div>
                            <div style={{ fontSize: 13, fontWeight: 600, color: "var(--text-primary)" }}>
                              {log.door_name}
                            </div>
                            <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
                              Camera: {log.camera_name} • Tin cậy: {log.confidence?.toFixed(1)}%
                            </div>
                          </div>
                        </div>
                        <span style={{
                          padding: "3px 8px",
                          borderRadius: 6,
                          fontSize: 10,
                          fontWeight: 700,
                          background: isGranted ? "rgba(0,212,170,0.12)" : "rgba(239,68,68,0.12)",
                          color: isGranted ? "#00D4AA" : "#EF4444",
                        }}>
                          {tag}
                        </span>
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          </div>

          {/* Bảng chấm công chi tiết theo tháng */}
          <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, overflow: "hidden" }}>
            <div style={{ padding: "16px 20px", borderBottom: "1px solid var(--border)", display: "flex", flexWrap: "wrap", justifyContent: "space-between", alignItems: "center", gap: 12 }}>
              <h2 style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)", margin: 0 }}>
                Bảng Chấm Công Chi Tiết Tháng {selectedMonth}
              </h2>
              <div style={{ display: "flex", gap: 6 }}>
                {[
                  { key: "worked", label: "Ngày có chấm công" },
                  { key: "all", label: "Cả tháng" },
                  { key: "late", label: "Đi muộn" },
                ].map((tab) => (
                  <button
                    type="button"
                    key={tab.key}
                    onClick={() => setFilterMode(tab.key as "worked" | "all" | "late")}
                    style={{
                      padding: "6px 12px",
                      borderRadius: 8,
                      fontSize: 12,
                      fontWeight: 600,
                      cursor: "pointer",
                      border: filterMode === tab.key ? "1px solid rgba(0,212,170,0.4)" : "1px solid var(--border)",
                      background: filterMode === tab.key ? "rgba(0,212,170,0.14)" : "transparent",
                      color: filterMode === tab.key ? "#00D4AA" : "var(--text-secondary)",
                    }}
                  >
                    {tab.label}
                  </button>
                ))}
              </div>
            </div>

            <div style={{ overflowX: "auto" }}>
              <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                <thead>
                  <tr style={{ borderBottom: "1px solid var(--border)", color: "var(--text-muted)", fontSize: 11, textTransform: "uppercase", textAlign: "left" }}>
                    <th style={{ padding: "12px 16px" }}>Ngày</th>
                    <th style={{ padding: "12px 16px" }}>Thứ</th>
                    <th style={{ padding: "12px 16px" }}>Check-in</th>
                    <th style={{ padding: "12px 16px" }}>Check-out</th>
                    <th style={{ padding: "12px 16px" }}>Tổng giờ</th>
                    <th style={{ padding: "12px 16px" }}>Cửa chính</th>
                    <th style={{ padding: "12px 16px" }}>Số lượt quét</th>
                    <th style={{ padding: "12px 16px" }}>Trạng thái</th>
                  </tr>
                </thead>
                <tbody>
                  {loading ? (
                    <tr>
                      <td colSpan={8} style={{ padding: 28, textAlign: "center", color: "var(--text-muted)" }}>
                        Đang tải bảng chấm công...
                      </td>
                    </tr>
                  ) : filteredRows.length === 0 ? (
                    <tr>
                      <td colSpan={8} style={{ padding: 28, textAlign: "center", color: "var(--text-muted)" }}>
                        Không có dữ liệu chấm công trong bộ lọc hiện tại.
                      </td>
                    </tr>
                  ) : (
                    filteredRows.map((row) => {
                      const isSelected = row.isoDate === selectedDateIso;
                      return (
                        <tr
                          key={row.isoDate}
                          onClick={() => setSelectedDateIso(row.isoDate)}
                          style={{
                            borderBottom: "1px solid var(--border)",
                            cursor: "pointer",
                            background: isSelected ? "rgba(0,212,170,0.08)" : "transparent",
                            transition: "background 0.12s",
                          }}
                        >
                          <td style={{ padding: "12px 16px", fontWeight: 600, color: "var(--text-primary)" }}>{row.displayDate}</td>
                          <td style={{ padding: "12px 16px", color: row.isWeekend ? "#F59E0B" : "var(--text-secondary)" }}>{row.weekdayLabel}</td>
                          <td style={{ padding: "12px 16px", fontFamily: "monospace", fontWeight: 600, color: row.checkIn ? "#00D4AA" : "var(--text-muted)" }}>
                            {row.checkIn || "--:--:--"}
                          </td>
                          <td style={{ padding: "12px 16px", fontFamily: "monospace", fontWeight: 600, color: row.checkOut ? "#3B82F6" : "var(--text-muted)" }}>
                            {row.checkOut || "--:--:--"}
                          </td>
                          <td style={{ padding: "12px 16px", color: "var(--text-primary)" }}>{row.durationText}</td>
                          <td style={{ padding: "12px 16px", color: "var(--text-secondary)" }}>{row.doorName}</td>
                          <td style={{ padding: "12px 16px", color: "var(--text-secondary)" }}>
                            {row.grantedCount} hợp lệ{row.deniedCount > 0 ? ` / ${row.deniedCount} từ chối` : ""}
                          </td>
                          <td style={{ padding: "12px 16px" }}>{renderStatusBadge(row.status)}</td>
                        </tr>
                      );
                    })
                  )}
                </tbody>
              </table>
            </div>
          </div>
        </main>
      </div>
    </div>
  );
}
