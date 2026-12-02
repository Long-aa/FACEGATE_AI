"use client";

import React, { useState, useEffect, useCallback, useRef } from "react";
import { Sidebar } from "@/components/navigation/Sidebar";
import { TopBar } from "@/components/layout/TopBar";
import { toast } from "@/components/ui/ToastNotification";
import { HrAttendanceSection } from "@/components/reports/HrAttendanceSection";
import { SecurityRiskSection } from "@/components/reports/SecurityRiskSection";
import {
  api,
  ReportSummaryResponse,
  SiteHierarchyItem,
  SlaComplianceResponse,
} from "@/lib/api";

interface TrafficPoint {
  hour: string;
  val: number;
  granted?: number;
  denied?: number;
  unknown?: number;
}

const DARK_OPTION_STYLE: React.CSSProperties = {
  background: "#0D1526",
  color: "#F8FAFC",
};

function MultiSeriesLineChart({ data }: { data: TrafficPoint[] }) {
  const chartData: TrafficPoint[] =
    data && data.length > 0
      ? data
      : [
          { hour: "00:00", val: 0, granted: 0, denied: 0 },
          { hour: "04:00", val: 0, granted: 0, denied: 0 },
          { hour: "08:00", val: 0, granted: 0, denied: 0 },
          { hour: "12:00", val: 0, granted: 0, denied: 0 },
          { hour: "16:00", val: 0, granted: 0, denied: 0 },
          { hour: "20:00", val: 0, granted: 0, denied: 0 },
        ];
  const W = 600,
    H = 220,
    PL = 44,
    PR = 20,
    PT = 22,
    PB = 34;
  const cW = W - PL - PR,
    cH = H - PT - PB;
  const maxV = Math.max(...chartData.map((d) => d.val), 5);
  const pts = chartData.map((d, i) => ({
    x: PL + (i / Math.max(chartData.length - 1, 1)) * cW,
    y: PT + cH - (d.val / maxV) * cH,
    yDenied: PT + cH - ((d.denied || 0) / maxV) * cH,
    hour: d.hour,
    val: d.val,
    granted: d.granted ?? d.val,
    denied: d.denied ?? 0,
    unknown: d.unknown ?? 0,
  }));

  const buildSmoothPath = (getter: (p: (typeof pts)[0]) => number) =>
    pts
      .map((p, i) =>
        i === 0
          ? `M ${p.x} ${getter(p)}`
          : `C ${(pts[i - 1].x + p.x) / 2} ${getter(pts[i - 1])}, ${(pts[i - 1].x + p.x) / 2} ${getter(p)}, ${p.x} ${getter(p)}`
      )
      .join(" ");

  const pathD = buildSmoothPath((p) => p.y);
  const areaD = pathD + ` L ${pts[pts.length - 1].x} ${PT + cH} L ${pts[0].x} ${PT + cH} Z`;
  const deniedPathD = buildSmoothPath((p) => p.yDenied);
  const gridYVals = [0, Math.round(maxV * 0.33), Math.round(maxV * 0.66), maxV];
  const maxPt = pts.reduce((prev, curr) => (curr.val > prev.val ? curr : prev), pts[0]);

  return (
    <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ overflow: "visible" }}>
      <defs>
        <linearGradient id="lineGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#00D4AA" stopOpacity="0.28" />
          <stop offset="100%" stopColor="#00D4AA" stopOpacity="0.0" />
        </linearGradient>
        <linearGradient id="lineStroke" x1="0" y1="0" x2="1" y2="0">
          <stop offset="0%" stopColor="#00D4AA" />
          <stop offset="100%" stopColor="#3B82F6" />
        </linearGradient>
      </defs>
      {gridYVals.map((v, idx) => {
        const y = PT + cH - (v / maxV) * cH;
        return (
          <g key={`${v}-${idx}`}>
            <line x1={PL} y1={y} x2={W - PR} y2={y} stroke="rgba(255,255,255,0.06)" strokeWidth="1" strokeDasharray="3 3" />
            <text x={PL - 8} y={y + 4} fill="rgba(255,255,255,0.35)" fontSize="10" textAnchor="end">
              {v}
            </text>
          </g>
        );
      })}
      <path d={areaD} fill="url(#lineGrad)" />
      <path d={pathD} fill="none" stroke="url(#lineStroke)" strokeWidth="2.5" strokeLinecap="round" />
      <path d={deniedPathD} fill="none" stroke="#EF4444" strokeWidth="1.8" strokeDasharray="4 3" strokeLinecap="round" />
      {pts.map((p, i) => (
        <g key={i}>
          <title>{`${p.hour}: Tổng ${p.val} (Hợp lệ ${p.granted} • Từ chối ${p.denied} • Lạ ${p.unknown})`}</title>
          <circle
            cx={p.x}
            cy={p.y}
            r={p === maxPt && p.val > 0 ? "5" : "3.5"}
            fill="#0d1321"
            stroke={p === maxPt && p.val > 0 ? "#F59E0B" : "#00D4AA"}
            strokeWidth="2.5"
            style={{ cursor: "pointer" }}
          />
          {p.denied > 0 && <circle cx={p.x} cy={p.yDenied} r="2.8" fill="#EF4444" />}
          {p === maxPt && p.val > 0 && (
            <text x={p.x} y={p.y - 9} fill="#F59E0B" fontSize="10" fontWeight="700" textAnchor="middle">
              {p.val} (đỉnh)
            </text>
          )}
        </g>
      ))}
      {chartData.map((d, i) => (
        <text key={d.hour + i} x={pts[i]?.x || 0} y={H - 6} fill="rgba(255,255,255,0.45)" fontSize="10" fontWeight="500" textAnchor="middle">
          {d.hour}
        </text>
      ))}
    </svg>
  );
}

function DonutChart({ success = 0, failed = 0, unauth = 0 }: { success?: number; failed?: number; unauth?: number }) {
  const r = 60,
    cx = 80,
    cy = 80;
  const total = 359.5;
  const s = (Math.min(success, 100) / 100) * total;
  const f = (Math.min(failed, 100) / 100) * total;
  const u = (Math.min(unauth, 100) / 100) * total;
  const toRad = (deg: number) => (deg * Math.PI) / 180;
  const arc = (startDeg: number, endDeg: number, color: string) => {
    if (endDeg - startDeg <= 0.5) return null;
    const start = toRad(startDeg - 90);
    const end = toRad(endDeg - 90);
    const x1 = cx + r * Math.cos(start),
      y1 = cy + r * Math.sin(start);
    const x2 = cx + r * Math.cos(end),
      y2 = cy + r * Math.sin(end);
    const large = endDeg - startDeg > 180 ? 1 : 0;
    return <path d={`M ${x1} ${y1} A ${r} ${r} 0 ${large} 1 ${x2} ${y2}`} fill="none" stroke={color} strokeWidth="14" strokeLinecap="round" />;
  };
  return (
    <svg width="160" height="160" viewBox="0 0 160 160">
      <circle cx={cx} cy={cy} r={r} fill="none" stroke="rgba(255,255,255,0.06)" strokeWidth="14" />
      {arc(0, s, "#00D4AA")}
      {arc(s, s + f, "#EF4444")}
      {arc(s + f, s + f + u, "#F97316")}
      <text x={cx} y={cy - 6} fill="white" fontSize="22" fontWeight="800" textAnchor="middle">
        {success.toFixed(1)}%
      </text>
      <text x={cx} y={cy + 14} fill="rgba(255,255,255,0.4)" fontSize="10" fontWeight="600" textAnchor="middle">
        TỶ LỆ HỢP LỆ
      </text>
    </svg>
  );
}

function RotatedColumnChart({ items }: { items: { label: string; count: number }[] }) {
  const chartItems = items && items.length > 0 ? items : [{ label: "Chưa có dữ liệu", count: 0 }];
  const W = Math.max(680, chartItems.length * 75);
  const H = 240,
    PL = 50,
    PR = 25,
    PT = 25,
    PB = 85;
  const cW = W - PL - PR,
    cH = H - PT - PB;
  const maxV = Math.max(...chartItems.map((d) => d.count), 10);
  const barW = cW / chartItems.length;
  const gridVals = [0, Math.round(maxV * 0.5), maxV];

  return (
    <svg width="100%" viewBox={`0 0 ${W} ${H}`} style={{ overflow: "visible", minWidth: 600 }}>
      <defs>
        <linearGradient id="colBarGrad" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stopColor="#00D4AA" stopOpacity="0.95" />
          <stop offset="100%" stopColor="#3B82F6" stopOpacity="0.65" />
        </linearGradient>
      </defs>

      {gridVals.map((v, idx) => {
        const y = PT + cH - (v / maxV) * cH;
        return (
          <g key={`${v}-${idx}`}>
            <line x1={PL} y1={y} x2={W - PR} y2={y} stroke="rgba(255,255,255,0.06)" strokeWidth="1" />
            <text x={PL - 8} y={y + 4} fill="rgba(255,255,255,0.4)" fontSize="10" textAnchor="end">
              {v}
            </text>
          </g>
        );
      })}

      {chartItems.map((item, i) => {
        const bw = Math.min(barW * 0.6, 42);
        const x = PL + i * barW + (barW - bw) / 2;
        const h = Math.max((item.count / maxV) * cH, item.count > 0 ? 4 : 0);
        const y = PT + cH - h;
        const shortLabel = item.label.length > 22 ? item.label.slice(0, 20) + "…" : item.label;

        return (
          <g key={item.label + i}>
            <title>{`${item.label}: ${item.count.toLocaleString("vi-VN")} lượt`}</title>
            <rect x={x} y={y} width={bw} height={h} rx={4} fill="url(#colBarGrad)" style={{ cursor: "pointer" }} />
            {item.count > 0 && (
              <text x={x + bw / 2} y={y - 6} fill="rgba(255,255,255,0.85)" fontSize="10" fontWeight="700" textAnchor="middle">
                {item.count}
              </text>
            )}
            <g transform={`translate(${x + bw / 2}, ${PT + cH + 12}) rotate(-32)`}>
              <text x={0} y={0} fill="rgba(255,255,255,0.65)" fontSize="10.5" fontWeight="500" textAnchor="end" style={{ cursor: "default" }}>
                {shortLabel}
              </text>
            </g>
          </g>
        );
      })}
    </svg>
  );
}

function TrafficDistributionSection({
  doorItems,
  cameraItems,
}: {
  doorItems: { label: string; count: number; granted?: number; denied?: number; pass_rate?: number }[];
  cameraItems: { label: string; count: number; granted?: number; denied?: number }[];
}) {
  const [activeEntity, setActiveEntity] = useState<"door" | "camera">("door");
  const [viewMode, setViewMode] = useState<"ranking" | "chart">("ranking");

  const rawItems = activeEntity === "door" ? doorItems : cameraItems;
  const sortedItems = [...rawItems].sort((a, b) => b.count - a.count);
  const totalCount = sortedItems.reduce((sum, item) => sum + item.count, 0);
  const maxCount = Math.max(...sortedItems.map((i) => i.count), 1);

  return (
    <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "20px", display: "flex", flexDirection: "column", gap: 16 }}>
      <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
        <div>
          <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
            Phân bổ Lưu lượng Theo Điểm Kiểm Soát ({activeEntity === "door" ? "Cửa ra vào" : "Camera AI"})
          </div>
          <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
            Xếp hạng mật độ truy cập & tỷ lệ thành công theo từng điểm kiểm soát trong kỳ lọc
          </div>
        </div>

        <div className="no-print" style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
          <div style={{ display: "flex", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 8, padding: 2 }}>
            <button
              onClick={() => setActiveEntity("door")}
              style={{
                padding: "5px 12px",
                border: "none",
                borderRadius: 6,
                fontSize: 12,
                fontWeight: 600,
                cursor: "pointer",
                background: activeEntity === "door" ? "rgba(0,212,170,0.16)" : "transparent",
                color: activeEntity === "door" ? "var(--accent-teal)" : "var(--text-secondary)",
              }}
            >
              🚪 Theo Cửa ({doorItems.length})
            </button>
            <button
              onClick={() => setActiveEntity("camera")}
              style={{
                padding: "5px 12px",
                border: "none",
                borderRadius: 6,
                fontSize: 12,
                fontWeight: 600,
                cursor: "pointer",
                background: activeEntity === "camera" ? "rgba(59,130,246,0.18)" : "transparent",
                color: activeEntity === "camera" ? "var(--accent-blue)" : "var(--text-secondary)",
              }}
            >
              📹 Theo Camera ({cameraItems.length})
            </button>
          </div>

          <div style={{ display: "flex", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 8, padding: 2 }}>
            <button
              onClick={() => setViewMode("ranking")}
              style={{
                padding: "5px 10px",
                border: "none",
                borderRadius: 6,
                fontSize: 12,
                fontWeight: 600,
                cursor: "pointer",
                background: viewMode === "ranking" ? "rgba(255,255,255,0.12)" : "transparent",
                color: viewMode === "ranking" ? "var(--text-primary)" : "var(--text-muted)",
              }}
            >
              📋 Xếp hạng
            </button>
            <button
              onClick={() => setViewMode("chart")}
              style={{
                padding: "5px 10px",
                border: "none",
                borderRadius: 6,
                fontSize: 12,
                fontWeight: 600,
                cursor: "pointer",
                background: viewMode === "chart" ? "rgba(255,255,255,0.12)" : "transparent",
                color: viewMode === "chart" ? "var(--text-primary)" : "var(--text-muted)",
              }}
            >
              📊 Biểu đồ cột
            </button>
          </div>
        </div>
      </div>

      {sortedItems.length === 0 ? (
        <div style={{ padding: "36px 20px", textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>
          Chưa ghi nhận lượt quét nào cho bộ lọc hiện tại.
        </div>
      ) : viewMode === "ranking" ? (
        <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
          {sortedItems.map((item, idx) => {
            const percentOfTotal = totalCount > 0 ? (item.count / totalCount) * 100 : 0;
            const barWidth = (item.count / maxCount) * 100;
            const rankColor = idx === 0 ? "#00D4AA" : idx === 1 ? "#38BDF8" : idx === 2 ? "#818CF8" : "var(--text-muted)";
            const rankBg = idx === 0 ? "rgba(0,212,170,0.15)" : idx === 1 ? "rgba(56,189,248,0.15)" : idx === 2 ? "rgba(129,140,248,0.15)" : "rgba(255,255,255,0.04)";
            return (
              <div
                key={item.label + idx}
                style={{
                  display: "grid",
                  gridTemplateColumns: "36px minmax(160px, 240px) 1fr 195px",
                  alignItems: "center",
                  gap: 14,
                  padding: "10px 14px",
                  borderRadius: 10,
                  background: idx % 2 === 0 ? "rgba(255,255,255,0.02)" : "transparent",
                  border: "1px solid rgba(255,255,255,0.04)",
                }}
              >
                <div style={{ width: 28, height: 28, borderRadius: 8, background: rankBg, color: rankColor, display: "flex", alignItems: "center", justifyContent: "center", fontSize: 12, fontWeight: 700 }}>
                  #{idx + 1}
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: 8, overflow: "hidden" }}>
                  <span style={{ fontSize: 15, flexShrink: 0 }}>{activeEntity === "door" ? "🚪" : "📹"}</span>
                  <span title={item.label} style={{ fontSize: 13, fontWeight: 600, color: "var(--text-primary)", whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
                    {item.label}
                  </span>
                </div>
                <div style={{ width: "100%", height: 10, borderRadius: 6, background: "rgba(255,255,255,0.05)", overflow: "hidden" }}>
                  <div style={{ width: `${barWidth}%`, height: "100%", borderRadius: 6, background: "linear-gradient(90deg, #00D4AA, #3B82F6)", transition: "width 0.5s ease" }} />
                </div>
                <div style={{ display: "flex", alignItems: "center", justifyContent: "flex-end", gap: 8 }}>
                  <span style={{ fontSize: 13, fontWeight: 700, color: "var(--text-primary)" }}>{item.count.toLocaleString("vi-VN")} lượt</span>
                  {(item.denied ?? 0) > 0 && (
                    <span style={{ fontSize: 10.5, fontWeight: 600, color: "#FCA5A5", background: "rgba(239,68,68,0.14)", padding: "2px 6px", borderRadius: 5 }}>
                      {item.denied} lỗi
                    </span>
                  )}
                  <span style={{ fontSize: 11, fontWeight: 600, color: "var(--text-secondary)", background: "rgba(255,255,255,0.06)", padding: "2px 6px", borderRadius: 6, minWidth: 42, textAlign: "center" }}>
                    {percentOfTotal.toFixed(1)}%
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      ) : (
        <div style={{ width: "100%", overflowX: "auto", paddingBottom: 10 }}>
          <RotatedColumnChart items={sortedItems} />
        </div>
      )}
    </div>
  );
}

type PeriodOption = "today" | "7days" | "30days" | "all" | "custom";
type SimpleRangeOption = "today" | "7days" | "30days" | "all";

export default function ReportsPage() {
  const todayStr = (() => {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  })();
  const monthStartStr = (() => {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-01`;
  })();

  const [activeTab, setActiveTab] = useState<"traffic" | "attendance" | "security" | "sla">("traffic");
  const [sites, setSites] = useState<SiteHierarchyItem[]>([]);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);

  // Tab 1: Traffic & BI report state
  const [period, setPeriod] = useState<PeriodOption>("today");
  const [customStart, setCustomStart] = useState<string>(monthStartStr);
  const [customEnd, setCustomEnd] = useState<string>(todayStr);
  const [filterSiteId, setFilterSiteId] = useState<string>("ALL");
  const [filterDeptInput, setFilterDeptInput] = useState<string>("");
  const [filterDept, setFilterDept] = useState<string>("");
  const [loading, setLoading] = useState(true);
  const [reportData, setReportData] = useState<ReportSummaryResponse | null>(null);

  // Tab 4: SLA Compliance state
  const [slaRange, setSlaRange] = useState<SimpleRangeOption>("7days");
  const [slaData, setSlaData] = useState<SlaComplianceResponse | null>(null);
  const [slaLoading, setSlaLoading] = useState(false);

  const reqSeqRef = useRef(0);

  // Debounce department text filter cleanly (300ms)
  useEffect(() => {
    const timer = setTimeout(() => setFilterDept(filterDeptInput.trim()), 300);
    return () => clearTimeout(timer);
  }, [filterDeptInput]);

  useEffect(() => {
    let cancelled = false;
    api.sites
      .list()
      .then((res) => {
        if (!cancelled && Array.isArray(res)) {
          setSites(res as SiteHierarchyItem[]);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, []);

  const fetchActiveTab = useCallback(async () => {
    if (activeTab === "attendance" || activeTab === "security") return;
    const seq = ++reqSeqRef.current;
    setErrorMsg(null);
    if (activeTab === "traffic") {
      setLoading(true);
      try {
        const data = await api.reports.getSummary({
          range_type: period,
          start_date: period === "custom" ? customStart : undefined,
          end_date: period === "custom" ? customEnd : undefined,
          site_id: filterSiteId,
          department: filterDept,
        });
        if (reqSeqRef.current === seq) {
          setReportData(data);
        }
      } catch (err: unknown) {
        if (reqSeqRef.current === seq) {
          setErrorMsg(err instanceof Error ? err.message : "Không thể tải dữ liệu báo cáo lưu lượng.");
        }
      } finally {
        if (reqSeqRef.current === seq) setLoading(false);
      }
    } else if (activeTab === "sla") {
      setSlaLoading(true);
      try {
        const data = await api.reports.getSlaCompliance(slaRange);
        if (reqSeqRef.current === seq) setSlaData(data);
      } catch (err: unknown) {
        if (reqSeqRef.current === seq) {
          setErrorMsg(err instanceof Error ? err.message : "Không thể tải dữ liệu tuân thủ SLA.");
        }
      } finally {
        if (reqSeqRef.current === seq) setSlaLoading(false);
      }
    }
  }, [activeTab, period, customStart, customEnd, filterSiteId, filterDept, slaRange]);

  // Schedule async fetch cleanly without synchronous setState inside effect body
  useEffect(() => {
    const timer = setTimeout(() => {
      void fetchActiveTab();
    }, 0);
    return () => clearTimeout(timer);
  }, [fetchActiveTab]);

  const handleDownloadCsv = useCallback(async (action: () => Promise<void>, label: string) => {
    if (exporting) return;
    setExporting(true);
    try {
      await action();
      toast.success(`Đã xuất tệp ${label} thành công!`, "XUẤT BÁO CÁO EXCEL");
    } catch (err: unknown) {
      toast.error(err instanceof Error ? err.message : "Lỗi khi xuất tệp CSV.", "XUẤT THẤT BẠI");
    } finally {
      setExporting(false);
    }
  }, [exporting]);

  const totalAccess = reportData?.total_access ?? 0;
  const dist = reportData?.distribution || {
    granted_count: 0,
    denied_count: 0,
    unknown_count: 0,
    granted_pct: 0,
    denied_pct: 0,
    unknown_pct: 0,
    unauthorized_count: 0,
    spoof_count: 0,
  };
  const aiPerf = reportData?.ai_performance || { avg_confidence: 0, avg_latency_ms: 0, liveness_pass_rate: 100, spoof_blocked: 0 };
  const secSnap = reportData?.security_snapshot || { total_alerts: 0, open_alerts: 0, p1_alerts: 0 };
  const devHealth = reportData?.device_health || { online_doors: 0, total_doors: 0, online_cameras: 0, total_cameras: 0 };
  const growthPct = reportData?.growth_pct ?? 0;

  return (
    <div style={{ display: "flex", height: "100vh", background: "var(--bg-primary)", overflow: "hidden" }}>
      <style jsx global>{`
        @media print {
          .no-print,
          aside,
          header {
            display: none !important;
          }
          body,
          main {
            background: #ffffff !important;
            color: #0f172a !important;
            overflow: visible !important;
            height: auto !important;
            padding: 0 !important;
          }
        }
      `}</style>
      <div className="no-print">
        <Sidebar />
      </div>
      <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
        <div className="no-print">
          <TopBar />
        </div>
        <main style={{ flex: 1, overflowY: "auto", padding: "24px", display: "flex", flexDirection: "column", gap: 18 }}>
          {/* Header & 4-Tab Selector */}
          <div style={{ display: "flex", alignItems: "flex-start", justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
            <div>
              <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
                <h1 style={{ fontSize: 22, fontWeight: 700, color: "var(--text-primary)" }}>Trung tâm Báo cáo & Phân tích BI</h1>
                <span style={{ fontSize: 11, padding: "3px 8px", borderRadius: 6, background: "rgba(0, 212, 170, 0.15)", color: "var(--accent-teal)", border: "1px solid rgba(0, 212, 170, 0.3)", fontWeight: 600 }}>
                  Enterprise Analytics (UTC+7)
                </span>
              </div>
              <p style={{ color: "var(--text-muted)", marginTop: 4, fontSize: 13 }}>
                Lưu lượng đa chiều, hiệu năng AI, chấm công HR theo ngày/kỳ, phân tích rủi ro an ninh & tuân thủ SLA.
              </p>
            </div>

            <div className="no-print" style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <button
                onClick={() => window.print()}
                style={{ padding: "8px 12px", borderRadius: 9, border: "1px solid var(--border)", background: "rgba(255,255,255,0.04)", color: "var(--text-secondary)", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
              >
                🖨️ In / Lưu PDF
              </button>
              <div style={{ display: "flex", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 10, padding: 3, gap: 4, flexWrap: "wrap" }}>
                {(
                  [
                    { id: "traffic", label: "📊 Lưu lượng & AI", color: "var(--accent-teal)", bg: "rgba(0,212,170,0.18)" },
                    { id: "attendance", label: "🕒 Chấm công HR", color: "var(--accent-blue)", bg: "rgba(59,130,246,0.18)" },
                    { id: "security", label: "🚨 Rủi ro & An ninh", color: "#F87171", bg: "rgba(239,68,68,0.18)" },
                    { id: "sla", label: "🛡️ Tuân thủ SLA", color: "#F97316", bg: "rgba(249,115,22,0.18)" },
                  ] as const
                ).map((t) => (
                  <button
                    key={t.id}
                    onClick={() => setActiveTab(t.id)}
                    style={{
                      padding: "8px 14px",
                      border: "none",
                      borderRadius: 8,
                      cursor: "pointer",
                      fontSize: 12.5,
                      fontWeight: 600,
                      background: activeTab === t.id ? t.bg : "transparent",
                      color: activeTab === t.id ? t.color : "var(--text-secondary)",
                    }}
                  >
                    {t.label}
                  </button>
                ))}
              </div>
            </div>
          </div>

          {errorMsg && (
            <div className="no-print" style={{ padding: "12px 16px", borderRadius: 10, background: "rgba(239,68,68,0.14)", border: "1px solid rgba(239,68,68,0.35)", color: "#FCA5A5", fontSize: 13, display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12 }}>
              <span>⚠️ {errorMsg}</span>
              <button
                onClick={() => void fetchActiveTab()}
                style={{ padding: "5px 12px", borderRadius: 7, border: "1px solid rgba(255,255,255,0.2)", background: "rgba(255,255,255,0.08)", color: "#FFFFFF", fontSize: 12, fontWeight: 600, cursor: "pointer" }}
              >
                🔄 Thử lại
              </button>
            </div>
          )}

          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {/* TAB 1: TRAFFIC, AI PERFORMANCE & MULTI-SITE ANALYTICS */}
          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {activeTab === "traffic" && (
            <>
              <div className="no-print" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10, background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 12, padding: "12px 16px" }}>
                <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
                  <div style={{ display: "flex", background: "rgba(255,255,255,0.04)", border: "1px solid var(--border)", borderRadius: 9, overflow: "hidden" }}>
                    {[
                      { id: "today", label: "Hôm nay" },
                      { id: "7days", label: "7 ngày" },
                      { id: "30days", label: "30 ngày" },
                      { id: "all", label: "Toàn bộ" },
                      { id: "custom", label: "Tùy chỉnh" },
                    ].map((p) => (
                      <button
                        key={p.id}
                        onClick={() => setPeriod(p.id as PeriodOption)}
                        style={{
                          padding: "7px 12px",
                          border: "none",
                          background: period === p.id ? "rgba(0,212,170,0.18)" : "transparent",
                          color: period === p.id ? "var(--accent-teal)" : "var(--text-secondary)",
                          fontSize: 12,
                          fontWeight: period === p.id ? 700 : 500,
                          cursor: "pointer",
                        }}
                      >
                        {p.label}
                      </button>
                    ))}
                  </div>

                  {period === "custom" && (
                    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
                      <input type="date" value={customStart} onChange={(e) => setCustomStart(e.target.value)} style={{ padding: "6px 8px", borderRadius: 7, border: "1px solid var(--border)", background: "var(--bg-primary)", color: "var(--text-primary)", fontSize: 12, colorScheme: "dark" }} />
                      <span style={{ color: "var(--text-muted)", fontSize: 12 }}>→</span>
                      <input type="date" value={customEnd} onChange={(e) => setCustomEnd(e.target.value)} style={{ padding: "6px 8px", borderRadius: 7, border: "1px solid var(--border)", background: "var(--bg-primary)", color: "var(--text-primary)", fontSize: 12, colorScheme: "dark" }} />
                    </div>
                  )}

                  <select
                    value={filterSiteId}
                    onChange={(e) => setFilterSiteId(e.target.value)}
                    style={{ padding: "7px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "#0D1526", color: "#F8FAFC", fontSize: 12 }}
                  >
                    <option value="ALL" style={DARK_OPTION_STYLE}>Tất cả Cơ sở (Site)</option>
                    {sites.map((s) => (
                      <option key={s.id} value={s.id} style={DARK_OPTION_STYLE}>
                        {s.code} - {s.name}
                      </option>
                    ))}
                  </select>

                  <input
                    type="text"
                    value={filterDeptInput}
                    onChange={(e) => setFilterDeptInput(e.target.value)}
                    placeholder="Lọc phòng ban..."
                    style={{ padding: "7px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "var(--bg-primary)", color: "var(--text-primary)", fontSize: 12, width: 150 }}
                  />

                  {(filterSiteId !== "ALL" || filterDeptInput !== "" || period !== "today") && (
                    <button
                      onClick={() => {
                        setPeriod("today");
                        setFilterSiteId("ALL");
                        setFilterDeptInput("");
                        setFilterDept("");
                      }}
                      style={{ padding: "6px 10px", borderRadius: 8, border: "1px solid var(--border)", background: "rgba(255,255,255,0.04)", color: "var(--text-muted)", fontSize: 11.5, cursor: "pointer" }}
                    >
                      ↺ Đặt lại
                    </button>
                  )}
                </div>

                <button
                  disabled={exporting}
                  onClick={() =>
                    void handleDownloadCsv(
                      () =>
                        api.reports.downloadSummaryCsv({
                          range_type: period,
                          start_date: period === "custom" ? customStart : undefined,
                          end_date: period === "custom" ? customEnd : undefined,
                          site_id: filterSiteId,
                          department: filterDept,
                        }),
                      "Báo cáo Tổng hợp CSV"
                    )
                  }
                  style={{ display: "flex", alignItems: "center", gap: 6, padding: "8px 14px", background: "rgba(0,212,170,0.12)", border: "1px solid rgba(0,212,170,0.3)", borderRadius: 9, color: "var(--accent-teal)", fontSize: 12, fontWeight: 600, cursor: exporting ? "wait" : "pointer" }}
                >
                  ⬇ {exporting ? "Đang xuất..." : "Xuất CSV (Excel)"}
                </button>
              </div>

              {/* 5 Executive KPI Cards */}
              <div style={{ display: "grid", gridTemplateColumns: "repeat(5, minmax(0, 1fr))", gap: 12 }}>
                <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
                  <div style={{ fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.08em" }}>TỔNG LƯỢT TRUY CẬP</div>
                  <div style={{ fontSize: 28, fontWeight: 800, color: "var(--text-primary)", marginTop: 6 }}>{loading ? "..." : totalAccess.toLocaleString("vi-VN")}</div>
                  <div style={{ fontSize: 11, marginTop: 4, color: growthPct >= 0 ? "#00D4AA" : "#F59E0B", fontWeight: 600 }}>
                    {growthPct >= 0 ? `+${growthPct}%` : `${growthPct}%`} vs kỳ trước · Đỉnh: {reportData?.peak_label || "--"}
                  </div>
                </div>

                <div style={{ background: "var(--bg-card)", border: "1px solid rgba(0,212,170,0.25)", borderRadius: 14, padding: "16px 18px" }}>
                  <div style={{ fontSize: 10, fontWeight: 700, color: "#00D4AA", letterSpacing: "0.08em" }}>HỢP LỆ (GRANTED)</div>
                  <div style={{ fontSize: 28, fontWeight: 800, color: "#00D4AA", marginTop: 6 }}>{dist.granted_pct}%</div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    {dist.granted_count.toLocaleString("vi-VN")} lượt · {reportData?.unique_employees ?? 0} NV duy nhất
                  </div>
                </div>

                <div style={{ background: "var(--bg-card)", border: "1px solid rgba(239,68,68,0.3)", borderRadius: 14, padding: "16px 18px" }}>
                  <div style={{ fontSize: 10, fontWeight: 700, color: "#FCA5A5", letterSpacing: "0.08em" }}>TỪ CHỐI / TRÁI PHÉP</div>
                  <div style={{ fontSize: 28, fontWeight: 800, color: "#EF4444", marginTop: 6 }}>{dist.denied_count.toLocaleString("vi-VN")}</div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    {dist.denied_pct}% · Không quyền: {dist.unauthorized_count || 0} · Spoof: {dist.spoof_count || 0}
                  </div>
                </div>

                <div style={{ background: "var(--bg-card)", border: "1px solid rgba(249,115,22,0.3)", borderRadius: 14, padding: "16px 18px" }}>
                  <div style={{ fontSize: 10, fontWeight: 700, color: "#FDBA74", letterSpacing: "0.08em" }}>NGƯỜI LẠ &amp; CẢNH BÁO</div>
                  <div style={{ fontSize: 28, fontWeight: 800, color: "#F97316", marginTop: 6 }}>{dist.unknown_count.toLocaleString("vi-VN")}</div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    {secSnap.total_alerts ?? 0} cảnh báo trong kỳ ({secSnap.p1_alerts ?? 0} P1)
                  </div>
                </div>

                <div style={{ background: "var(--bg-card)", border: "1px solid rgba(56,189,248,0.3)", borderRadius: 14, padding: "16px 18px" }}>
                  <div style={{ fontSize: 10, fontWeight: 700, color: "#38BDF8", letterSpacing: "0.08em" }}>CHẤT LƯỢNG AI &amp; HỆ THỐNG</div>
                  <div style={{ fontSize: 28, fontWeight: 800, color: "#38BDF8", marginTop: 6 }}>{aiPerf.avg_confidence ?? 0}%</div>
                  <div style={{ fontSize: 11, color: "var(--text-muted)", marginTop: 4 }}>
                    Độ trễ {aiPerf.avg_latency_ms ?? 0}ms · Liveness {aiPerf.liveness_pass_rate ?? 100}%
                  </div>
                </div>
              </div>

              {/* Row 1: Multi-series Traffic + Donut */}
              <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 16 }}>
                <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "20px" }}>
                  <div style={{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 14 }}>
                    <div>
                      <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
                        Lưu lượng ra vào theo thời gian ({reportData?.start_date || "--"} → {reportData?.end_date || "--"})
                      </div>
                      <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>
                        Đường xanh: Tổng lượt • Đường nét đứt đỏ: Lượt từ chối / Bất thường (Giờ Việt Nam UTC+7)
                      </div>
                    </div>
                  </div>
                  <MultiSeriesLineChart
                    data={
                      reportData?.traffic?.map((t) => ({
                        hour: t.label,
                        val: t.value,
                        granted: t.granted,
                        denied: t.denied,
                        unknown: t.unknown,
                      })) || []
                    }
                  />
                </div>

                <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "20px", display: "flex", flexDirection: "column" }}>
                  <div style={{ marginBottom: 10 }}>
                    <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>Cơ cấu Kết quả &amp; Hạ tầng</div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>Phân tích xác thực &amp; trạng thái thiết bị</div>
                  </div>
                  <div style={{ display: "flex", justifyContent: "center" }}>
                    <DonutChart success={dist.granted_pct || 0} failed={dist.denied_pct || 0} unauth={dist.unknown_pct || 0} />
                  </div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 8, fontSize: 12 }}>
                    <div style={{ display: "flex", justifyContent: "space-between", color: "var(--text-secondary)" }}>
                      <span>🟢 Hợp lệ (GRANTED)</span>
                      <strong style={{ color: "#00D4AA" }}>{dist.granted_count} ({dist.granted_pct}%)</strong>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between", color: "var(--text-secondary)" }}>
                      <span>🔴 Từ chối / Trái phép</span>
                      <strong style={{ color: "#EF4444" }}>{dist.denied_count} ({dist.denied_pct}%)</strong>
                    </div>
                    <div style={{ display: "flex", justifyContent: "space-between", color: "var(--text-secondary)" }}>
                      <span>🟠 Người lạ / Cận ngưỡng</span>
                      <strong style={{ color: "#F97316" }}>{dist.unknown_count} ({dist.unknown_pct}%)</strong>
                    </div>
                    <div style={{ borderTop: "1px solid var(--border)", marginTop: 6, paddingTop: 8, display: "flex", justifyContent: "space-between", fontSize: 11.5, color: "var(--text-muted)" }}>
                      <span>🚪 Cửa Online: <strong style={{ color: "var(--text-primary)" }}>{devHealth.online_doors ?? 0}/{devHealth.total_doors ?? 0}</strong></span>
                      <span>📹 Cam Online: <strong style={{ color: "var(--text-primary)" }}>{devHealth.online_cameras ?? 0}/{devHealth.total_cameras ?? 0}</strong></span>
                    </div>
                  </div>
                </div>
              </div>

              {/* Row 2: Department & Multi-Site/Zone Breakdowns */}
              <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 16 }}>
                <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
                  <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)", marginBottom: 12 }}>Thống kê Truy cập Theo Phòng Ban</div>
                  {(reportData?.by_department || []).length === 0 ? (
                    <div style={{ color: "var(--text-muted)", fontSize: 13 }}>Chưa có dữ liệu phòng ban trong kỳ lọc.</div>
                  ) : (
                    <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                      {(reportData?.by_department || []).slice(0, 8).map((dp) => (
                        <div key={dp.name} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 10px", borderRadius: 8, background: "rgba(255,255,255,0.02)", border: "1px solid rgba(255,255,255,0.04)", fontSize: 12.5 }}>
                          <span style={{ fontWeight: 600, color: "var(--text-primary)" }}>🏢 {dp.name}</span>
                          <div style={{ display: "flex", gap: 10, alignItems: "center" }}>
                            <span style={{ color: "var(--text-secondary)" }}>{dp.count} lượt</span>
                            <span style={{ color: "#00D4AA", fontWeight: 700 }}>{dp.pass_rate ?? 0}% đạt</span>
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>

                <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "18px 20px" }}>
                  <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)", marginBottom: 12 }}>Phân bố Theo Cơ sở (Site) &amp; Security Zones</div>
                  <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
                    {(reportData?.by_site || []).map((s) => (
                      <div key={s.site_id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "8px 10px", borderRadius: 8, background: "rgba(0,212,170,0.06)", border: "1px solid rgba(0,212,170,0.2)", fontSize: 12.5 }}>
                        <span style={{ fontWeight: 700, color: "var(--accent-teal)" }}>🏛️ {s.code} · {s.name}</span>
                        <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>{s.count} lượt ({s.denied} lỗi)</span>
                      </div>
                    ))}
                    {(reportData?.by_zone || []).slice(0, 6).map((z) => (
                      <div key={z.zone_id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", padding: "7px 10px", borderRadius: 8, background: "rgba(255,255,255,0.02)", fontSize: 12 }}>
                        <span style={{ color: "var(--text-secondary)" }}>
                          {z.name}{" "}
                          <span style={{ fontSize: 10, fontWeight: 700, padding: "2px 6px", borderRadius: 999, marginLeft: 4, background: z.security_level === "VAULT" || z.security_level === "HIGH_SECURITY" ? "rgba(239,68,68,0.16)" : "rgba(56,189,248,0.12)", color: z.security_level === "VAULT" || z.security_level === "HIGH_SECURITY" ? "#FCA5A5" : "#38BDF8" }}>
                            {z.security_level}
                          </span>
                        </span>
                        <span style={{ color: "var(--text-primary)", fontWeight: 600 }}>{z.count} lượt</span>
                      </div>
                    ))}
                  </div>
                </div>
              </div>

              {/* Row 3: Door & Camera Ranking */}
              <TrafficDistributionSection
                doorItems={reportData?.by_door?.map((d) => ({ label: d.name || "Cửa", count: d.count, granted: d.granted, denied: d.denied, pass_rate: d.pass_rate })) || []}
                cameraItems={reportData?.by_camera?.map((c) => ({ label: c.name || "Camera", count: c.count, granted: c.granted, denied: c.denied })) || []}
              />

              {/* Top Frequent Users */}
              {reportData?.top_users && reportData.top_users.length > 0 && (
                <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "20px" }}>
                  <div style={{ marginBottom: 14 }}>
                    <div style={{ fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>Top Nhân viên có Tần suất Ra vào Cao nhất</div>
                    <div style={{ fontSize: 12, color: "var(--text-muted)", marginTop: 2 }}>Tổng hợp chính xác theo kỳ &amp; bộ lọc đang chọn</div>
                  </div>
                  <div style={{ overflowX: "auto" }}>
                    <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                      <thead>
                        <tr style={{ borderBottom: "1px solid var(--border)", color: "var(--text-muted)", textAlign: "left" }}>
                          <th style={{ padding: "8px 12px" }}>Mã NV</th>
                          <th style={{ padding: "8px 12px" }}>Họ và tên</th>
                          <th style={{ padding: "8px 12px" }}>Phòng ban</th>
                          <th style={{ padding: "8px 12px", textAlign: "right" }}>Tổng lượt</th>
                          <th style={{ padding: "8px 12px", textAlign: "right" }}>Hợp lệ / Từ chối</th>
                          <th style={{ padding: "8px 12px", textAlign: "right" }}>Lần gần nhất</th>
                        </tr>
                      </thead>
                      <tbody>
                        {reportData.top_users.map((u, idx) => (
                          <tr key={`${u.employee_id}-${idx}`} style={{ borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
                            <td style={{ padding: "10px 12px", fontFamily: "monospace", color: "#00D4AA", fontWeight: 600 }}>{u.employee_id}</td>
                            <td style={{ padding: "10px 12px", color: "var(--text-primary)", fontWeight: 600 }}>{u.full_name}</td>
                            <td style={{ padding: "10px 12px", color: "var(--text-secondary)" }}>{u.department}</td>
                            <td style={{ padding: "10px 12px", textAlign: "right", color: "var(--text-primary)", fontWeight: 700 }}>{u.access_count}</td>
                            <td style={{ padding: "10px 12px", textAlign: "right" }}>
                              <span style={{ color: "#00D4AA", fontWeight: 600 }}>{u.granted_count ?? u.access_count}</span>
                              <span style={{ color: "var(--text-muted)" }}> / </span>
                              <span style={{ color: (u.denied_count ?? 0) > 0 ? "#EF4444" : "var(--text-muted)" }}>{u.denied_count ?? 0}</span>
                            </td>
                            <td style={{ padding: "10px 12px", textAlign: "right", color: "var(--text-muted)", fontSize: 12 }}>
                              {u.last_access ? new Date(u.last_access).toLocaleString("vi-VN") : "--"}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}
            </>
          )}

          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {/* TAB 2: ENTERPRISE HR TIME ATTENDANCE (DAILY, PERIOD SUMMARY, D1-D31 MATRIX) */}
          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {activeTab === "attendance" && (
            <HrAttendanceSection
              todayStr={todayStr}
              monthStartStr={monthStartStr}
              exporting={exporting}
              onDownloadCsv={handleDownloadCsv}
              onError={setErrorMsg}
            />
          )}

          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {/* TAB 3: DEEP SOC SECURITY POSTURE & THREAT RISK INTELLIGENCE */}
          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {activeTab === "security" && (
            <SecurityRiskSection
              sites={sites}
              exporting={exporting}
              onDownloadCsv={handleDownloadCsv}
              onError={setErrorMsg}
            />
          )}

          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {/* TAB 4: SLA COMPLIANCE GOVERNANCE REPORT */}
          {/* ════════════════════════════════════════════════════════════════════════════════ */}
          {activeTab === "sla" && (
            <>
              <div className="no-print" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: 10 }}>
                <div style={{ display: "flex", gap: 8 }}>
                  {(["today", "7days", "30days", "all"] as const).map((r) => (
                    <button
                      key={r}
                      onClick={() => setSlaRange(r)}
                      style={{
                        padding: "7px 14px",
                        borderRadius: 8,
                        border: slaRange === r ? "1px solid rgba(249,115,22,0.45)" : "1px solid var(--border)",
                        background: slaRange === r ? "rgba(249,115,22,0.16)" : "rgba(255,255,255,0.03)",
                        color: slaRange === r ? "#F97316" : "var(--text-secondary)",
                        fontSize: 12,
                        fontWeight: 600,
                        cursor: "pointer",
                      }}
                    >
                      {r === "today" ? "24h" : r === "7days" ? "7 ngày" : r === "30days" ? "30 ngày" : "Tất cả"}
                    </button>
                  ))}
                </div>
                <button
                  disabled={exporting}
                  onClick={() => void handleDownloadCsv(() => api.reports.downloadSlaComplianceCsv(slaRange), "Tuân thủ SLA CSV")}
                  style={{ padding: "8px 14px", borderRadius: 10, background: "rgba(0,212,170,0.12)", border: "1px solid rgba(0,212,170,0.3)", color: "var(--accent-teal)", fontSize: 12, fontWeight: 600, cursor: exporting ? "wait" : "pointer" }}
                >
                  ⬇ {exporting ? "Đang xuất..." : "Xuất CSV Tuân thủ SLA"}
                </button>
              </div>

              <div style={{ display: "grid", gridTemplateColumns: "repeat(4, 1fr)", gap: 12 }}>
                {[
                  { label: "TỔNG SỰ CỐ", val: slaData?.total_incidents ?? 0, color: "var(--text-primary)" },
                  { label: "ĐÃ ĐÓNG (RESOLVED)", val: slaData?.total_resolved ?? 0, color: "#22C55E" },
                  { label: "QUÁ HẠN / LEO THANG", val: slaData?.total_escalated ?? 0, color: "#EF4444" },
                  { label: "TỶ LỆ ĐẠT SLA", val: `${slaData?.overall_compliance_rate ?? 100}%`, color: "var(--accent-teal)" },
                ].map((c) => (
                  <div key={c.label} style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, padding: "16px 18px" }}>
                    <div style={{ fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.08em" }}>{c.label}</div>
                    <div style={{ fontSize: 28, fontWeight: 800, color: c.color, marginTop: 6 }}>{c.val}</div>
                  </div>
                ))}
              </div>

              <div style={{ background: "var(--bg-card)", border: "1px solid var(--border)", borderRadius: 14, overflow: "hidden" }}>
                <div style={{ padding: "14px 18px", borderBottom: "1px solid var(--border)", fontSize: 15, fontWeight: 700, color: "var(--text-primary)" }}>
                  Chi tiết Tuân thủ SLA theo Mức độ Cảnh báo (P1–P4)
                </div>
                {slaLoading ? (
                  <div style={{ padding: 30, textAlign: "center", color: "var(--text-muted)", fontSize: 13 }}>Đang tổng hợp dữ liệu SLA...</div>
                ) : (
                  <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
                    <thead>
                      <tr style={{ borderBottom: "1px solid var(--border)" }}>
                        {["MỨC ĐỘ", "TỔNG", "ĐANG MỞ", "ĐÃ ĐÓNG", "LEO THANG", "ĐẠT SLA", "TỶ LỆ (%)", "MTTA TB", "MTTR TB"].map((h) => (
                          <th key={h} style={{ padding: "11px 14px", textAlign: "left", fontSize: 10, fontWeight: 700, color: "var(--text-muted)", letterSpacing: "0.08em" }}>
                            {h}
                          </th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {(slaData?.tiers || []).map((t) => (
                        <tr key={t.priority} style={{ borderBottom: "1px solid rgba(255,255,255,0.04)" }}>
                          <td style={{ padding: "12px 14px", fontWeight: 800, color: t.priority === "P1" ? "#EF4444" : t.priority === "P2" ? "#F97316" : t.priority === "P3" ? "#EAB308" : "#3B82F6" }}>{t.priority}</td>
                          <td style={{ padding: "12px 14px", color: "var(--text-primary)" }}>{t.total}</td>
                          <td style={{ padding: "12px 14px", color: "var(--text-secondary)" }}>{t.open}</td>
                          <td style={{ padding: "12px 14px", color: "#22C55E", fontWeight: 600 }}>{t.resolved}</td>
                          <td style={{ padding: "12px 14px", color: t.escalated > 0 ? "#EF4444" : "var(--text-muted)" }}>{t.escalated}</td>
                          <td style={{ padding: "12px 14px", color: "var(--text-primary)" }}>{t.sla_compliant}</td>
                          <td style={{ padding: "12px 14px", fontWeight: 700, color: "var(--accent-teal)" }}>{t.compliance_rate}%</td>
                          <td style={{ padding: "12px 14px", color: "var(--text-secondary)" }}>{t.avg_mtta_seconds !== null ? `${t.avg_mtta_seconds}s` : "--"}</td>
                          <td style={{ padding: "12px 14px", color: "var(--text-secondary)" }}>{t.avg_mttr_seconds !== null ? `${t.avg_mttr_seconds}s` : "--"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                )}
              </div>
            </>
          )}
        </main>
      </div>
    </div>
  );
}
