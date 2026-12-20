"use client";

import React, { useState, useEffect, useCallback } from "react";
import Link from "next/link";
import { api, SecurityRiskResponse, SiteHierarchyItem } from "@/lib/api";

const DARK_OPTION_STYLE: React.CSSProperties = { backgroundColor: "var(--option-bg)", color: "var(--option-text)" };

function PostureScoreRing({ score, grade, riskLevel }: { score: number; grade: string; riskLevel: string }) {
  const radius = 44;
  const circumference = 2 * Math.PI * radius;
  const pct = Math.max(0, Math.min(100, score));
  const strokeDashoffset = circumference - (pct / 100) * circumference;

  const color =
    riskLevel === "LOW"
      ? "#00D4AA"
      : riskLevel === "MODERATE"
      ? "#38BDF8"
      : riskLevel === "HIGH"
      ? "#F59E0B"
      : "#EF4444";

  return (
    <div style={{ position: "relative", width: 112, height: 112, flexShrink: 0 }}>
      <svg width="112" height="112" viewBox="0 0 112 112" style={{ transform: "rotate(-90deg)" }}>
        <circle cx="56" cy="56" r={radius} fill="none" stroke="var(--chart-track)" strokeWidth="10" />
        <circle
          cx="56"
          cy="56"
          r={radius}
          fill="none"
          stroke={color}
          strokeWidth="10"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={strokeDashoffset}
          style={{ transition: "stroke-dashoffset 0.6s ease" }}
        />
      </svg>
      <div style={{ position: "absolute", inset: 0, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center" }}>
        <div style={{ fontSize: 24, fontWeight: 900, color: "var(--text-primary)", lineHeight: 1 }}>{score}</div>
        <div style={{ fontSize: 10.5, fontWeight: 800, color, marginTop: 3 }}>HẠNG {grade}</div>
      </div>
    </div>
  );
}

function HourlyRiskChart({
  data,
}: {
  data: Array<{ label: string; alerts: number; denied: number; spoof: number; forced: number; total: number }>;
}) {
  const slots =
    data && data.length > 0
      ? data
      : Array.from({ length: 12 }, (_, idx) => ({
          label: `${String(idx * 2).padStart(2, "0")}:00`,
          alerts: 0,
          denied: 0,
          spoof: 0,
          forced: 0,
          total: 0,
        }));
  const maxVal = Math.max(...slots.map((s) => s.alerts + s.denied), 4);
  const W = 600;
  const H = 185;
  const PL = 36;
  const PR = 14;
  const PT = 16;
  const PB = 30;
  const cW = W - PL - PR;
  const cH = H - PT - PB;
  const step = cW / slots.length;

  return (
    <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ overflow: "visible" }}>
      {[0, Math.ceil(maxVal / 2), maxVal].map((v, i) => {
        const y = PT + cH - (v / maxVal) * cH;
        return (
          <g key={`${v}-${i}`}>
            <line x1={PL} y1={y} x2={W - PR} y2={y} stroke="var(--chart-grid)" strokeDasharray="3 3" />
            <text x={PL - 8} y={y + 4} fill="var(--text-muted)" fontSize="10" textAnchor="end">
              {v}
            </text>
          </g>
        );
      })}
      {slots.map((s, i) => {
        const bw = Math.min(26, step * 0.56);
        const x = PL + i * step + (step - bw) / 2;
        const alertH = (s.alerts / maxVal) * cH;
        const deniedH = (s.denied / maxVal) * cH;
        const yDenied = PT + cH - deniedH;
        const yAlert = yDenied - alertH;
        const total = s.alerts + s.denied;
        const isNight = i < 3 || i >= 11;

        return (
          <g key={s.label}>
            <title>{`${s.label} (UTC+7): ${s.alerts} cảnh báo · ${s.denied} từ chối · ${s.spoof} spoof`}</title>
            {isNight && <rect x={PL + i * step} y={PT} width={step} height={cH} fill="rgba(99,102,241,0.04)" />}
            {deniedH > 0 && <rect x={x} y={yDenied} width={bw} height={deniedH} rx={2} fill="#F59E0B" opacity={0.85} />}
            {alertH > 0 && <rect x={x} y={yAlert} width={bw} height={alertH} rx={2} fill="#EF4444" opacity={0.92} />}
            {total > 0 && (
              <text x={x + bw / 2} y={Math.min(yAlert, yDenied) - 4} fill="var(--accent-danger-text)" fontSize="9.5" fontWeight="700" textAnchor="middle">
                {total}
              </text>
            )}
            <text x={x + bw / 2} y={H - 8} fill="var(--text-muted)" fontSize="9.5" textAnchor="middle">
              {s.label}
            </text>
          </g>
        );
      })}
    </svg>
  );
}

interface SecurityRiskSectionProps {
  sites: SiteHierarchyItem[];
  exporting: boolean;
  onDownloadCsv: (action: () => Promise<void>, label: string) => Promise<void>;
  onError: (msg: string | null) => void;
}

export function SecurityRiskSection({ sites, exporting, onDownloadCsv, onError }: SecurityRiskSectionProps) {
  const [range, setRange] = useState<"today" | "7days" | "30days" | "all">("7days");
  const [siteId, setSiteId] = useState<string>("ALL");
  const [loading, setLoading] = useState<boolean>(false);
  const [data, setData] = useState<SecurityRiskResponse | null>(null);
  const [anomalyTab, setAnomalyTab] = useState<"after_hours" | "brute_force" | "spoof" | "hardware">("after_hours");

  const fetchSecurity = useCallback(async () => {
    setLoading(true);
    onError(null);
    try {
      const res = await api.reports.getSecurityRisk({ range_type: range, site_id: siteId });
      setData(res);
    } catch (err: unknown) {
      onError(err instanceof Error ? err.message : "Không thể tải dữ liệu phân tích rủi ro an ninh.");
    } finally {
      setLoading(false);
    }
  }, [range, siteId, onError]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void fetchSecurity();
    }, 0);
    return () => clearTimeout(timer);
  }, [fetchSecurity]);

  const posture = data?.security_posture || {
    score: 100,
    grade: "A",
    risk_level: "LOW" as const,
    status_label: "An toàn ổn định",
    deductions: [],
  };
  const s = data?.summary;
  const insights = data?.anomaly_insights;

  const postureColor =
    posture.risk_level === "LOW"
      ? "#00D4AA"
      : posture.risk_level === "MODERATE"
      ? "#38BDF8"
      : posture.risk_level === "HIGH"
      ? "#F59E0B"
      : "#EF4444";

  return (
    <>
      {/* Toolbar */}
      <div className="no-print" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
          {(["today", "7days", "30days", "all"] as const).map((r) => (
            <button
              key={r}
              onClick={() => setRange(r)}
              style={{
                padding: "7px 14px",
                borderRadius: 8,
                border: range === r ? "1px solid rgba(239,68,68,0.5)" : "1px solid var(--border)",
                background: range === r ? "rgba(239,68,68,0.16)" : "var(--surface-subtle)",
                color: range === r ? "var(--accent-danger-text)" : "var(--text-secondary)",
                fontSize: 12,
                fontWeight: 600,
                cursor: "pointer",
              }}
            >
              {r === "today" ? "Hôm nay" : r === "7days" ? "7 ngày" : r === "30days" ? "30 ngày" : "Tất cả"}
            </button>
          ))}
          <select
            value={siteId}
            onChange={(e) => setSiteId(e.target.value)}
            style={{ padding: "7px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-input)", color: "var(--text-primary)", fontSize: 12 }}
          >
            <option value="ALL" style={DARK_OPTION_STYLE}>Tất cả Cơ sở (Site)</option>
            {sites.map((st) => (
              <option key={st.id} value={st.id} style={DARK_OPTION_STYLE}>
                {st.code} - {st.name}
              </option>
            ))}
          </select>
          <button
            onClick={() => void fetchSecurity()}
            style={{ padding: "7px 12px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--surface-subtle)", color: "var(--text-secondary)", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
          >
            🔄 Quét lại
          </button>
        </div>

        <button
          disabled={exporting}
          onClick={() =>
            void onDownloadCsv(
              () => api.reports.downloadSecurityRiskCsv({ range_type: range, site_id: siteId }),
              "Báo cáo Rủi ro An ninh SOC CSV"
            )
          }
          style={{ padding: "8px 14px", borderRadius: 10, background: "rgba(239,68,68,0.12)", border: "1px solid rgba(239,68,68,0.35)", color: "var(--accent-danger-text)", fontSize: 12, fontWeight: 600, cursor: exporting ? "wait" : "pointer" }}
        >
          ⬇ {exporting ? "Đang xuất..." : "Xuất Báo cáo SOC CSV"}
        </button>
      </div>

      {/* SOC Security Posture Executive Banner */}
      <div
        style={{
          background: "linear-gradient(135deg, rgba(15, 23, 42, 0.96), rgba(30, 41, 59, 0.72))",
          border: `1px solid ${postureColor}44`,
          borderRadius: 16,
          padding: "18px 22px",
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          flexWrap: "wrap",
          gap: 18,
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: 20, flexWrap: "wrap" }}>
          <PostureScoreRing score={posture.score} grade={posture.grade} riskLevel={posture.risk_level} />
          <div>
            <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <span style={{ fontSize: 10.5, fontWeight: 800, color: "var(--text-muted)", letterSpacing: "0.08em" }}>
                CHỈ SỐ AN TOÀN AN NINH (SECURITY POSTURE INDEX)
              </span>
              <span style={{ fontSize: 11, fontWeight: 800, padding: "2px 9px", borderRadius: 999, background: `${postureColor}22`, color: postureColor, border: `1px solid ${postureColor}55` }}>
                {posture.risk_level} · {posture.status_label}
              </span>
            </div>
            <div style={{ fontSize: 13, color: "var(--text-secondary)", marginTop: 6 }}>
              Kỳ phân tích: <strong style={{ color: "var(--text-primary)" }}>{data?.start_date || "--"} → {data?.end_date || "--"}</strong> · Tỷ lệ đóng sự cố:{" "}
              <strong style={{ color: "#00D4AA" }}>{s?.resolution_rate ?? 100}%</strong> · Quá hạn SLA:{" "}
              <strong style={{ color: (s?.sla_breached_count ?? 0) > 0 ? "#EF4444" : "var(--text-primary)" }}>{s?.sla_breached_count ?? 0}</strong>
            </div>
            {posture.deductions.length > 0 && (
              <div style={{ display: "flex", flexWrap: "wrap", gap: 6, marginTop: 8 }}>
                {posture.deductions.map((d) => (
                  <span key={d.label} style={{ fontSize: 11, padding: "3px 8px", borderRadius: 6, background: "rgba(239,68,68,0.12)", border: "1px solid rgba(239,68,68,0.28)", color: "#FCA5A5" }}>
                    {d.label} ({d.count}): <strong>{d.points}đ</strong>
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* 6 Enterprise Threat KPIs */}
      <div style={{ display: "grid", gridTemplateColumns: "repeat(6, minmax(0, 1fr))", gap: 12 }}>
        {[
          { label: "SỰ CỐ AN NINH", value: s?.total_alerts ?? 0, sub: `Đang mở: ${s?.unresolved_alerts ?? 0}`, color: "var(--text-primary)" },
          { label: "KHẨN CẤP P1", value: s?.p1_count ?? 0, sub: `Mức cao P2: ${s?.p2_count ?? 0}`, color: "#EF4444" },
          { label: "CẠY / PHÁ CỬA", value: s?.forced_entries ?? 0, sub: `Giữ cửa lâu: ${s?.held_open_events ?? 0}`, color: "#F43F5E" },
          { label: "GIẢ MẠO SPOOF", value: s?.spoof_attempts ?? 0, sub: `Người lạ: ${s?.unknown_detections ?? 0}`, color: "#F97316" },
          { label: "NGOÀI GIỜ 22H–06H", value: s?.after_hours_events ?? 0, sub: `Dò quyền (>=3): ${s?.brute_force_count ?? 0}`, color: "#A855F7" },
          { label: "ĐIỂM MÙ OFFLINE", value: s?.hardware_offline_count ?? 0, sub: "Cửa / Camera mất tín hiệu", color: (s?.hardware_offline_count ?? 0) > 0 ? "#FBBF24" : "#00D4AA" },
        ].map((c) => (
          <div key={c.label} style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "14px 15px" }}>
            <div style={{ fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.07em" }}>{c.label}</div>
            <div style={{ fontSize: 25, fontWeight: 800, color: c.color, marginTop: 6 }}>{loading ? "..." : c.value}</div>
            <div style={{ fontSize: 10.5, color: "var(--text-muted)", marginTop: 4 }}>{c.sub}</div>
          </div>
        ))}
      </div>

      {/* Row 1: Threat Timing Pattern & Zone Risk Matrix */}
      <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 16 }}>
        <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
            <div>
              <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)" }}>
                ⏱️ Mật độ Mối Đe Dọa Theo Khung Giờ (UTC+7)
              </div>
              <div style={{ fontSize: 11.5, color: "var(--text-muted)", marginTop: 2 }}>
                Đỏ: Cảnh báo an ninh · Vàng: Truy cập bị từ chối · Nền tím: Khung giờ ban đêm (22h–06h)
              </div>
            </div>
          </div>
          <HourlyRiskChart data={data?.risk_trend_by_hour || []} />
        </div>

        <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
          <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>
            🛡️ Ma trận Rủi ro Theo Security Zone
          </div>
          {(data?.zone_risk_matrix || []).length === 0 ? (
            <div style={{ color: "var(--text-muted)", fontSize: 12.5 }}>Chưa cấu hình Security Zone.</div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {(data?.zone_risk_matrix || []).map((z) => {
                const isHighSec = z.security_level === "VAULT" || z.security_level === "HIGH_SECURITY";
                return (
                  <div key={z.zone_id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 12px", borderRadius: 9, background: "rgba(255,255,255,0.025)", border: "1px solid rgba(255,255,255,0.05)", fontSize: 12 }}>
                    <div>
                      <span style={{ color: "var(--text-primary)", fontWeight: 700 }}>{z.zone_name}</span>
                      <span style={{ marginLeft: 8, fontSize: 10, fontWeight: 700, padding: "2px 6px", borderRadius: 999, background: isHighSec ? "rgba(239,68,68,0.16)" : "rgba(56,189,248,0.12)", color: isHighSec ? "#FCA5A5" : "#38BDF8" }}>
                        {z.security_level}
                      </span>
                    </div>
                    <div style={{ fontWeight: 700, color: z.p1_count > 0 || z.spoof_count > 0 ? "#EF4444" : "var(--text-secondary)" }}>
                      {z.alerts_count} CB ({z.p1_count} P1) · {z.denied_count} lỗi {z.spoof_count > 0 ? `· ${z.spoof_count} spoof` : ""}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Row 2: Unresolved Critical Incidents & SOC Automated Recommendations */}
      <div style={{ display: "grid", gridTemplateColumns: "1.25fr 1fr", gap: 16 }}>
        <div style={{ background: "var(--bg-card)", border: "1px solid rgba(239,68,68,0.28)", borderRadius: 14, padding: "18px 20px" }}>
          <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 10 }}>
            <div style={{ fontSize: 14.5, fontWeight: 700, color: "#FCA5A5" }}>
              🚨 Sự cố P1/P2 Tồn Đọng Chưa Đóng ({insights?.unresolved_critical_incidents?.length ?? 0})
            </div>
            <Link href="/alerts" style={{ fontSize: 12, color: "#38BDF8", fontWeight: 600, textDecoration: "none" }}>
              Tới Trung tâm Cảnh báo →
            </Link>
          </div>
          {(insights?.unresolved_critical_incidents || []).length === 0 ? (
            <div style={{ padding: "18px 0", color: "#00D4AA", fontSize: 12.5 }}>
              ✓ Toàn bộ sự cố P1/P2 trong kỳ đã được xử lý và đóng hồ sơ!
            </div>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 8, maxHeight: 240, overflowY: "auto" }}>
              {(insights?.unresolved_critical_incidents || []).map((inc) => (
                <div key={inc.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "9px 12px", borderRadius: 9, background: "rgba(239,68,68,0.08)", border: "1px solid rgba(239,68,68,0.22)", fontSize: 12 }}>
                  <div>
                    <span style={{ padding: "2px 6px", borderRadius: 5, fontSize: 10.5, fontWeight: 800, background: inc.priority === "P1" ? "#EF4444" : "#F97316", color: "#FFF", marginRight: 8 }}>
                      {inc.priority}
                    </span>
                    <strong style={{ color: "var(--text-primary)" }}>{inc.alert_type}</strong>
                    <span style={{ color: "var(--text-muted)", marginLeft: 6 }}>@ {inc.door_name}</span>
                    <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                      Phụ trách: {inc.assigned_to} · Trạng thái: {inc.status} {inc.sla_breached ? "· ⚠️ QUÁ HẠN SLA" : ""}
                    </div>
                  </div>
                  <div style={{ textAlign: "right", fontSize: 11.5, fontWeight: 700, color: "#FCA5A5" }}>
                    {inc.age_minutes >= 60 ? `${Math.floor(inc.age_minutes / 60)}h ${inc.age_minutes % 60}p` : `${inc.age_minutes}p`}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
          <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>
            🧭 Khuyến Nghị Hành Động SOC Tự Động
          </div>
          <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
            {(data?.recommendations || []).map((rec, idx) => {
              const pColor = rec.priority === "HIGH" ? "#EF4444" : rec.priority === "MEDIUM" ? "#F59E0B" : "#00D4AA";
              return (
                <div key={idx} style={{ padding: "10px 12px", borderRadius: 9, background: "rgba(255,255,255,0.025)", borderLeft: `3px solid ${pColor}`, display: "flex", justifyContent: "space-between", alignItems: "center", gap: 10 }}>
                  <div>
                    <div style={{ fontSize: 12.5, fontWeight: 700, color: "var(--text-primary)" }}>{rec.title}</div>
                    <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 2 }}>{rec.detail}</div>
                  </div>
                  <Link href={rec.action_path} style={{ flexShrink: 0, padding: "5px 10px", borderRadius: 7, background: `${pColor}1E`, border: `1px solid ${pColor}55`, color: pColor, fontSize: 11, fontWeight: 700, textDecoration: "none" }}>
                    {rec.action_label}
                  </Link>
                </div>
              );
            })}
          </div>
        </div>
      </div>

      {/* Row 3: Anomaly Intelligence Radar */}
      <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10, marginBottom: 12 }}>
          <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
            🛰️ Radar Phát hiện Hành vi Bất thường &amp; Điểm mù Hạ tầng
          </div>
          <div style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
            {(
              [
                { id: "after_hours", label: `🌙 Ngoài giờ 22h–06h (${insights?.after_hours_events?.length ?? 0})` },
                { id: "brute_force", label: `🔁 Dò quyền lặp lại (${insights?.brute_force_suspects?.length ?? 0})` },
                { id: "spoof", label: `🎭 Giả mạo Spoof (${insights?.spoofing_events?.length ?? 0})` },
                { id: "hardware", label: `📷 Điểm mù Offline (${insights?.hardware_blind_spots?.length ?? 0})` },
              ] as const
            ).map((t) => (
              <button
                key={t.id}
                onClick={() => setAnomalyTab(t.id)}
                style={{
                  padding: "6px 11px",
                  borderRadius: 7,
                  border: anomalyTab === t.id ? "1px solid rgba(56,189,248,0.5)" : "1px solid var(--border)",
                  background: anomalyTab === t.id ? "rgba(56,189,248,0.16)" : "transparent",
                  color: anomalyTab === t.id ? "#38BDF8" : "var(--text-secondary)",
                  fontSize: 11.5,
                  fontWeight: 600,
                  cursor: "pointer",
                }}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>

        {anomalyTab === "after_hours" && (
          (insights?.after_hours_events || []).length === 0 ? (
            <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>Không phát hiện lượt truy cập bất thường khung giờ đêm (22:00–06:00).</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))", gap: 8 }}>
              {(insights?.after_hours_events || []).map((ev, i) => (
                <div key={i} style={{ padding: "9px 12px", borderRadius: 9, background: "rgba(168,85,247,0.08)", border: "1px solid rgba(168,85,247,0.24)", fontSize: 12 }}>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <strong style={{ color: "var(--text-primary)" }}>{ev.user_name}</strong>
                    <span style={{ color: "#D8B4FE", fontFamily: "monospace" }}>{ev.time}</span>
                  </div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                    {ev.door_name} ({ev.security_level}) · <strong style={{ color: ev.result === "GRANTED" ? "#00D4AA" : "#F87171" }}>{ev.result}</strong>
                  </div>
                </div>
              ))}
            </div>
          )
        )}

        {anomalyTab === "brute_force" && (
          (insights?.brute_force_suspects || []).length === 0 ? (
            <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>Không phát hiện đối tượng hoặc cửa bị từ chối truy cập liên tiếp (&ge; 3 lần).</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))", gap: 8 }}>
              {(insights?.brute_force_suspects || []).map((bf, i) => (
                <div key={i} style={{ padding: "9px 12px", borderRadius: 9, background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.28)", fontSize: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <div>
                    <strong style={{ color: "var(--text-primary)" }}>{bf.target}</strong>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{bf.kind}</div>
                  </div>
                  <span style={{ fontWeight: 800, color: "#FBBF24" }}>{bf.attempts} lần</span>
                </div>
              ))}
            </div>
          )
        )}

        {anomalyTab === "spoof" && (
          (insights?.spoofing_events || []).length === 0 ? (
            <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>Không ghi nhận tấn công giả mạo ảnh/video (Spoofing) trong kỳ lọc.</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(280px, 1fr))", gap: 8 }}>
              {(insights?.spoofing_events || []).map((sp, i) => (
                <div key={i} style={{ padding: "9px 12px", borderRadius: 9, background: "rgba(239,68,68,0.09)", border: "1px solid rgba(239,68,68,0.28)", fontSize: 12 }}>
                  <div style={{ display: "flex", justifyContent: "space-between" }}>
                    <strong style={{ color: "#FCA5A5" }}>{sp.user_name}</strong>
                    <span style={{ fontFamily: "monospace", color: "var(--text-muted)" }}>{sp.time}</span>
                  </div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 3 }}>
                    {sp.door_name} ({sp.camera_name}) · {sp.result} ({sp.confidence}%)
                  </div>
                </div>
              ))}
            </div>
          )
        )}

        {anomalyTab === "hardware" && (
          (insights?.hardware_blind_spots || []).length === 0 ? (
            <div style={{ fontSize: 12.5, color: "#00D4AA" }}>✓ Toàn bộ Camera AI và Cửa kiểm soát đang kết nối Online 100%.</div>
          ) : (
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 8 }}>
              {(insights?.hardware_blind_spots || []).map((hw, i) => (
                <div key={i} style={{ padding: "9px 12px", borderRadius: 9, background: "rgba(245,158,11,0.08)", border: "1px solid rgba(245,158,11,0.28)", fontSize: 12, display: "flex", justifyContent: "space-between", alignItems: "center" }}>
                  <div>
                    <strong style={{ color: "var(--text-primary)" }}>{hw.kind === "CAMERA" ? "📹" : "🚪"} {hw.name}</strong>
                    <div style={{ fontSize: 11, color: "var(--text-muted)" }}>{hw.location || "N/A"} · {hw.security_level}</div>
                  </div>
                  <span style={{ fontSize: 10.5, fontWeight: 800, color: "#FBBF24" }}>{hw.status}</span>
                </div>
              ))}
            </div>
          )
        )}
      </div>

      {/* Row 4: Top Risk Doors & Frequent Denied Users + Categories */}
      <div style={{ display: "grid", gridTemplateColumns: "1.3fr 1fr", gap: 16 }}>
        <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
          <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>
            🚪 Top Điểm Kiểm Soát Rủi Ro Cao Nhất
          </div>
          {(data?.top_risk_doors || []).length === 0 ? (
            <div style={{ color: "var(--text-muted)", fontSize: 13 }}>Không có điểm rủi ro trong kỳ lọc.</div>
          ) : (
            <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 12.5 }}>
              <thead>
                <tr style={{ borderBottom: "1px solid var(--border)", color: "var(--text-muted)", textAlign: "left" }}>
                  <th style={{ padding: "8px 10px" }}>Cửa / Vị trí</th>
                  <th style={{ padding: "8px 10px" }}>Zone</th>
                  <th style={{ padding: "8px 10px", textAlign: "center" }}>Cạy/Giữ</th>
                  <th style={{ padding: "8px 10px", textAlign: "center" }}>Từ chối/Lạ/Spoof</th>
                  <th style={{ padding: "8px 10px", textAlign: "right" }}>Điểm Rủi ro</th>
                </tr>
              </thead>
              <tbody>
                {(data?.top_risk_doors || []).map((d, idx) => (
                  <tr key={`${d.door_name}-${idx}`} style={{ borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
                    <td style={{ padding: "9px 10px", fontWeight: 600, color: "var(--text-primary)" }}>{d.door_name}</td>
                    <td style={{ padding: "9px 10px" }}>
                      <span style={{ fontSize: 10.5, fontWeight: 700, padding: "2px 7px", borderRadius: 999, background: d.security_level === "VAULT" || d.security_level === "HIGH_SECURITY" ? "rgba(239,68,68,0.16)" : "rgba(56,189,248,0.12)", color: d.security_level === "VAULT" || d.security_level === "HIGH_SECURITY" ? "#FCA5A5" : "#38BDF8" }}>
                        {d.security_level}
                      </span>
                    </td>
                    <td style={{ padding: "9px 10px", textAlign: "center", color: "#FCA5A5" }}>{d.forced_count} / {d.held_count}</td>
                    <td style={{ padding: "9px 10px", textAlign: "center", color: "var(--text-secondary)" }}>
                      {d.denied_count} / {d.unknown_count} / {d.spoof_count ?? 0}
                    </td>
                    <td style={{ padding: "9px 10px", textAlign: "right", fontWeight: 800, color: d.risk_score >= 15 ? "#EF4444" : "#F59E0B" }}>{d.risk_score}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>

        <div style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
            <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>
              👤 Nhân sự Bị Từ Chối Ra Vào Nhiều Nhất
            </div>
            {(data?.frequent_denied_users || []).length === 0 ? (
              <div style={{ fontSize: 12.5, color: "var(--text-muted)" }}>Chưa có nhân sự nào bị từ chối quyền trong kỳ.</div>
            ) : (
              <div style={{ display: "flex", flexDirection: "column", gap: 7 }}>
                {(data?.frequent_denied_users || []).slice(0, 5).map((u) => (
                  <div key={u.employee_id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "7px 10px", borderRadius: 8, background: "rgba(255,255,255,0.025)", fontSize: 12 }}>
                    <span>
                      <strong style={{ color: "var(--text-primary)" }}>{u.user_name}</strong>{" "}
                      <span style={{ color: "var(--text-muted)" }}>({u.department})</span>
                    </span>
                    <span style={{ color: "#FCA5A5", fontWeight: 700 }}>{u.denied_count} lần</span>
                  </div>
                ))}
              </div>
            )}
          </div>

          <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
            <div style={{ fontSize: 14.5, fontWeight: 700, color: "var(--text-primary)", marginBottom: 10 }}>
              🏷️ Nhóm Mối Đe Dọa &amp; Kết Quả Xử Lý
            </div>
            <div style={{ display: "flex", flexWrap: "wrap", gap: 8 }}>
              {(data?.alerts_by_category || []).map((c) => (
                <span key={c.category} style={{ padding: "5px 10px", borderRadius: 8, background: "rgba(249,115,22,0.12)", border: "1px solid rgba(249,115,22,0.3)", color: "#FDBA74", fontSize: 12, fontWeight: 600 }}>
                  {c.category}: {c.count}
                </span>
              ))}
              {(data?.alerts_by_resolution || []).map((r) => (
                <span key={r.resolution_code} style={{ padding: "5px 10px", borderRadius: 8, background: "rgba(0,212,170,0.12)", border: "1px solid rgba(0,212,170,0.3)", color: "var(--accent-teal)", fontSize: 12, fontWeight: 600 }}>
                  {r.resolution_code}: {r.count}
                </span>
              ))}
            </div>
          </div>
        </div>
      </div>
    </>
  );
}
