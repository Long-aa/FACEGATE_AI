/**
 * Centralized API client for FaceGate AI.
 * Handles all REST communication with the FastAPI backend.
 * Automatically attaches JWT authentication tokens from session.
 */

const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000";

function getAuthHeader(): Record<string, string> {
  if (typeof window === "undefined") return {};
  try {
    const raw = localStorage.getItem("facegate_session");
    if (raw) {
      const session = JSON.parse(raw);
      if (session && session.token) {
        return { Authorization: `Bearer ${session.token}` };
      }
    }
  } catch {}
  return {};
}

export interface SiteZoneItem {
  id: string;
  site_id: string;
  code: string;
  name: string;
  security_level: string;
  door_count?: number;
}

export interface SiteHierarchyItem {
  id: string;
  code: string;
  name: string;
  address?: string | null;
  status: string;
  zone_count: number;
  door_count: number;
  zones?: SiteZoneItem[];
}

export interface ReportSummaryQuery {
  range_type?: string;
  start_date?: string;
  end_date?: string;
  site_id?: string;
  department?: string;
  door_id?: string;
}

export interface ReportTrafficPoint {
  label: string;
  value: number;
  granted?: number;
  denied?: number;
  unknown?: number;
}

export interface ReportDistribution {
  granted_count: number;
  denied_count: number;
  unknown_count: number;
  granted_pct: number;
  denied_pct: number;
  unknown_pct: number;
  unauthorized_count?: number;
  spoof_count?: number;
}

export interface ReportTopUser {
  employee_id: string;
  full_name: string;
  department: string;
  access_count: number;
  granted_count?: number;
  denied_count?: number;
  last_access?: string | null;
}

export interface ReportEntityStat {
  name: string;
  count: number;
  granted?: number;
  denied?: number;
  unknown?: number;
  pass_rate?: number;
}

export interface ReportSiteStat {
  site_id: string;
  code: string;
  name: string;
  count: number;
  granted: number;
  denied: number;
}

export interface ReportZoneStat {
  zone_id: string;
  code: string;
  name: string;
  security_level: string;
  count: number;
  granted: number;
  denied: number;
}

export interface ReportSummaryResponse {
  range: string;
  start_date?: string | null;
  end_date?: string | null;
  total_access: number;
  previous_total_access?: number;
  growth_pct?: number;
  unique_employees?: number;
  peak_label?: string;
  peak_count?: number;
  traffic: ReportTrafficPoint[];
  distribution: ReportDistribution;
  top_users: ReportTopUser[];
  by_door: ReportEntityStat[];
  by_camera: ReportEntityStat[];
  by_department?: ReportEntityStat[];
  by_site?: ReportSiteStat[];
  by_zone?: ReportZoneStat[];
  ai_performance?: {
    avg_confidence?: number;
    avg_latency_ms?: number;
    liveness_pass_rate?: number;
    liveness_checked?: number;
    spoof_blocked?: number;
    low_conf_count?: number;
  };
  security_snapshot?: {
    total_alerts?: number;
    open_alerts?: number;
    p1_alerts?: number;
    p2_alerts?: number;
    escalated_alerts?: number;
  };
  device_health?: {
    online_doors?: number;
    total_doors?: number;
    online_cameras?: number;
    total_cameras?: number;
  };
}

export interface HrShiftPolicy {
  shift_name: string;
  work_start: string;
  work_end: string;
  grace_minutes: number;
  lunch_start: string;
  lunch_end: string;
  lunch_deduct_minutes: number;
  full_day_min_hours: number;
  half_day_min_hours: number;
  overtime_threshold_hours: number;
  work_days: number[];
}

export interface DepartmentAttendanceStat {
  department: string;
  employees: number;
  present_count: number;
  on_time_count: number;
  late_count: number;
  absent_count: number;
  work_credits: number;
  late_minutes: number;
  overtime_hours: number;
  attendance_rate: number;
  punctuality_rate: number;
}

export interface AttendanceDailyRecord {
  employee_id: string;
  name: string;
  department: string;
  position?: string;
  date: string;
  check_in?: string | null;
  check_out?: string | null;
  first_door?: string | null;
  last_door?: string | null;
  working_hours: number;
  net_working_hours?: number;
  work_credit?: number;
  punch_count?: number;
  avg_confidence?: number | null;
  shift_name?: string;
  status: string;
  status_label: string;
  late_minutes: number;
  early_minutes: number;
  adjustment_id?: string | null;
  adjustment_type?: string | null;
  adjustment_label?: string | null;
  adjustment_reason?: string | null;
  approved_by?: string | null;
}

export interface AttendanceDailyResponse {
  date: string;
  is_weekend?: boolean;
  policy?: HrShiftPolicy;
  summary: {
    total_employees: number;
    present_count: number;
    on_time_count: number;
    late_count: number;
    absent_count?: number;
    leave_or_excused_count?: number;
    single_punch_count?: number;
    total_work_credits?: number;
    avg_working_hours: number;
    punctuality_rate?: number;
    shift_name?: string;
    work_start?: string;
    work_end?: string;
    grace_minutes?: number;
  };
  department_breakdown?: DepartmentAttendanceStat[];
  records: AttendanceDailyRecord[];
}

export interface AttendancePeriodRecord {
  employee_id: string;
  name: string;
  department: string;
  position?: string;
  standard_work_days: number;
  present_days: number;
  total_work_credits?: number;
  on_time_days: number;
  late_days: number;
  total_late_minutes: number;
  early_leave_days: number;
  total_early_minutes: number;
  overtime_days: number;
  single_punch_days: number;
  leave_days?: number;
  absent_days: number;
  total_working_hours: number;
  net_working_hours?: number;
  overtime_hours: number;
  punctuality_rate?: number;
  attendance_rate: number;
}

export interface AttendancePeriodResponse {
  start_date: string;
  end_date: string;
  standard_work_days: number;
  policy?: HrShiftPolicy;
  summary: {
    total_employees: number;
    total_present_days: number;
    total_work_credits?: number;
    total_late_days: number;
    total_leave_days?: number;
    total_single_punch_days?: number;
    total_working_hours: number;
    total_net_working_hours?: number;
    total_overtime_hours?: number;
    overall_attendance_rate: number;
    overall_punctuality_rate?: number;
  };
  department_breakdown?: DepartmentAttendanceStat[];
  attention_watchlist?: Array<{
    employee_id: string;
    name: string;
    department: string;
    late_days: number;
    total_late_minutes: number;
    single_punch_days: number;
  }>;
  records: AttendancePeriodRecord[];
}

export interface AttendanceMatrixResponse {
  month: string;
  start_date: string;
  end_date: string;
  days_in_month: number;
  standard_work_days: number;
  policy: HrShiftPolicy;
  day_headers: Array<{
    day: number;
    iso_date: string;
    weekday: string;
    is_weekend: boolean;
    is_future: boolean;
  }>;
  rows: Array<{
    employee_id: string;
    name: string;
    department: string;
    position?: string;
    standard_work_days: number;
    total_work_credits: number;
    late_days: number;
    leave_days: number;
    absent_days: number;
    overtime_hours: number;
    cells: Array<{
      day: number;
      iso_date: string;
      code: string;
      status: string;
      work_credit: number;
      check_in?: string | null;
      check_out?: string | null;
      note?: string | null;
      adjustment_type?: string | null;
    }>;
  }>;
}

export interface EmployeeDailyTimelineResponse {
  employee: {
    employee_id: string;
    name: string;
    department: string;
    position: string;
  };
  date: string;
  policy: HrShiftPolicy;
  evaluation: {
    check_in?: string | null;
    check_out?: string | null;
    gross_hours: number;
    net_hours: number;
    overtime_hours: number;
    work_credit: number;
    status: string;
    status_label: string;
    late_minutes: number;
    early_minutes: number;
  };
  adjustment?: {
    id: string;
    adjustment_type: string;
    adjustment_label: string;
    work_credit_override?: number | null;
    custom_check_in?: string | null;
    custom_check_out?: string | null;
    reason?: string | null;
    approved_by?: string | null;
  } | null;
  punches: Array<{
    id: string;
    time: string;
    door_name: string;
    camera_name: string;
    result: string;
    confidence: number;
    liveness_passed?: boolean | null;
    latency_ms?: number | null;
    relay_status?: string | null;
  }>;
}

export interface AttendanceAdjustmentPayload {
  employee_id: string;
  work_date: string;
  adjustment_type: string;
  work_credit_override?: number | null;
  custom_check_in?: string | null;
  custom_check_out?: string | null;
  reason?: string;
}

export interface SecurityRiskQuery {
  range_type?: string;
  start_date?: string;
  end_date?: string;
  site_id?: string;
}

export interface SecurityRiskResponse {
  range: string;
  start_date: string;
  end_date: string;
  security_posture?: {
    score: number;
    grade: string;
    risk_level: "LOW" | "MODERATE" | "HIGH" | "CRITICAL";
    status_label: string;
    deductions: Array<{ label: string; count: number; points: number }>;
  };
  summary: {
    total_alerts: number;
    unresolved_alerts?: number;
    resolution_rate?: number;
    sla_breached_count?: number;
    p1_count: number;
    p2_count: number;
    forced_entries: number;
    held_open_events: number;
    spoof_attempts: number;
    unauthorized_attempts: number;
    unknown_detections: number;
    after_hours_events?: number;
    brute_force_count?: number;
    hardware_offline_count?: number;
  };
  top_risk_doors: Array<{
    door_name: string;
    security_level: string;
    alerts_count: number;
    forced_count: number;
    held_count: number;
    denied_count: number;
    unknown_count: number;
    spoof_count?: number;
    risk_score: number;
  }>;
  alerts_by_category: Array<{ category: string; count: number }>;
  alerts_by_resolution: Array<{ resolution_code: string; count: number }>;
  zone_risk_matrix: Array<{
    zone_id: string;
    zone_name: string;
    security_level: string;
    alerts_count: number;
    p1_count: number;
    denied_count: number;
    spoof_count: number;
  }>;
  frequent_denied_users: Array<{
    employee_id: string;
    user_name: string;
    department: string;
    denied_count: number;
    last_attempt?: string | null;
  }>;
  risk_trend_by_hour?: Array<{
    label: string;
    alerts: number;
    denied: number;
    spoof: number;
    forced: number;
    total: number;
  }>;
  risk_trend_timeline?: Array<{
    date: string;
    alerts: number;
    denied: number;
    spoof: number;
    critical: number;
  }>;
  anomaly_insights?: {
    after_hours_events: Array<{
      time: string;
      timestamp: string;
      user_name: string;
      employee_id?: string | null;
      door_name: string;
      security_level: string;
      result: string;
    }>;
    brute_force_suspects: Array<{
      target: string;
      kind: string;
      attempts: number;
      last_time?: string | null;
    }>;
    spoofing_events: Array<{
      time: string;
      door_name: string;
      camera_name: string;
      user_name: string;
      confidence: number;
      result: string;
    }>;
    hardware_blind_spots: Array<{
      kind: "DOOR" | "CAMERA";
      name: string;
      location?: string;
      security_level: string;
      status: string;
    }>;
    unresolved_critical_incidents: Array<{
      id: string;
      alert_type: string;
      priority: string;
      door_name: string;
      location: string;
      status: string;
      age_minutes: number;
      sla_breached: boolean;
      assigned_to: string;
      snapshot_url?: string | null;
      timestamp?: string | null;
    }>;
  };
  recommendations?: Array<{
    priority: "HIGH" | "MEDIUM" | "LOW";
    title: string;
    detail: string;
    action_path: string;
    action_label: string;
  }>;
}

export interface SlaComplianceTier {
  priority: string;
  total: number;
  open: number;
  resolved: number;
  escalated: number;
  sla_compliant: number;
  compliance_rate: number;
  avg_mtta_seconds: number | null;
  avg_mttr_seconds: number | null;
}

export interface SlaComplianceResponse {
  range: string;
  generated_at: string;
  total_incidents: number;
  total_resolved: number;
  total_escalated: number;
  overall_compliance_rate: number;
  tiers: SlaComplianceTier[];
}

function buildReportSummaryQuery(arg: string | ReportSummaryQuery = "today"): string {
  const sp = new URLSearchParams();
  if (typeof arg === "string") {
    sp.append("range_type", arg);
  } else {
    if (arg.range_type) sp.append("range_type", arg.range_type);
    if (arg.start_date) sp.append("start_date", arg.start_date);
    if (arg.end_date) sp.append("end_date", arg.end_date);
    if (arg.site_id && arg.site_id !== "ALL") sp.append("site_id", arg.site_id);
    if (arg.department && arg.department.trim()) sp.append("department", arg.department.trim());
    if (arg.door_id && arg.door_id !== "ALL") sp.append("door_id", arg.door_id);
  }
  return sp.toString();
}

function buildSecurityRiskQuery(params: SecurityRiskQuery = {}): string {
  const sp = new URLSearchParams();
  if (params.range_type) sp.append("range_type", params.range_type);
  if (params.start_date) sp.append("start_date", params.start_date);
  if (params.end_date) sp.append("end_date", params.end_date);
  if (params.site_id && params.site_id !== "ALL") sp.append("site_id", params.site_id);
  return sp.toString();
}

async function downloadAuthenticatedFile(endpoint: string, fallbackFilename: string): Promise<void> {
  const url = `${API_BASE_URL}${endpoint}`;
  const response = await fetch(url, {
    method: "GET",
    credentials: "include",
    headers: {
      ...getAuthHeader(),
    },
  });
  if (!response.ok) {
    let detail = `Không thể tải tệp (${response.status})`;
    try {
      const json = await response.json();
      if (typeof json?.detail === "string") detail = json.detail;
    } catch {}
    throw new Error(detail);
  }
  const blob = await response.blob();
  const cd = response.headers.get("Content-Disposition") || "";
  const match = cd.match(/filename="?([^";\n]+)"?/i);
  const filename = match?.[1] || fallbackFilename;
  const blobUrl = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = blobUrl;
  anchor.download = filename;
  document.body.appendChild(anchor);
  anchor.click();
  anchor.remove();
  URL.revokeObjectURL(blobUrl);
}

async function request<T>(
  endpoint: string,
  options: RequestInit = {}
): Promise<T> {
  const url = `${API_BASE_URL}${endpoint}`;
  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  const headers: Record<string, string> = {
    ...(isFormData ? {} : { "Content-Type": "application/json" }),
    ...getAuthHeader(),
    ...(options.headers as Record<string, string> | undefined),
  };

  let response: Response;
  try {
    response = await fetch(url, {
      credentials: "include",
      ...options,
      headers,
    });
  } catch (netErr: unknown) {
    console.warn(`[API Network Error] ${options.method || "GET"} ${url}:`, netErr);
    throw new Error(
      `Không thể kết nối đến máy chủ (${url}). Vui lòng kiểm tra dịch vụ backend hoặc thử lại.`
    );
  }

  if (!response.ok) {
    if (response.status === 401 && typeof window !== "undefined" && !endpoint.includes("/auth/login")) {
      localStorage.removeItem("facegate_session");
      if (window.location.pathname !== "/login") {
        window.location.assign("/login");
      }
    }
    let errorDetail = `Lỗi hệ thống (${response.status})`;
    try {
      const errorJson = await response.json();
      if (errorJson.detail) {
        errorDetail = typeof errorJson.detail === "string"
          ? errorJson.detail
          : JSON.stringify(errorJson.detail);
      }
    } catch {}
    throw new Error(errorDetail);
  }

  if (response.status === 204) {
    return {} as T;
  }
  const rawText = await response.text();
  return rawText ? (JSON.parse(rawText) as T) : ({} as T);
}

export const api = {
  // ── 1. Dashboard ──────────────────────────────────────────────
  dashboard: {
    getStats: () => request<any>("/api/v1/dashboard/stats"),
    getRecentLogs: (limit = 10) =>
      request<any[]>(`/api/v1/dashboard/recent-logs?limit=${limit}`),
    getAiEngine: () => request<any>("/api/v1/dashboard/ai-engine"),
    getAnalytics: (params?: { range?: string; start_date?: string; end_date?: string } | string) => {
      if (typeof params === "string") {
        return request<any>(`/api/v1/dashboard/analytics?range=${params}`);
      }
      const sp = new URLSearchParams();
      if (params?.range) sp.append("range", params.range);
      if (params?.start_date) sp.append("start_date", params.start_date);
      if (params?.end_date) sp.append("end_date", params.end_date);
      const qs = sp.toString();
      return request<any>(`/api/v1/dashboard/analytics${qs ? `?${qs}` : ""}`);
    },
  },

  // ── 2. Users ──────────────────────────────────────────────────
  users: {
    list: (params: { q?: string; search?: string; department?: string; status?: string; role?: string; page?: number; limit?: number } = {}) => {
      const sp = new URLSearchParams();
      const query = params.search || params.q;
      if (query) sp.append("q", query);
      if (params.department) sp.append("department", params.department);
      if (params.status) sp.append("status", params.status);
      if (params.page) sp.append("page", String(params.page));
      if (params.limit) sp.append("limit", String(params.limit));
      return request<any>(`/api/v1/users?${sp.toString()}`);
    },
    get: (id: string) => request<any>(`/api/v1/users/${id}`),
    create: (data: any) =>
      request<any>("/api/v1/users", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    update: (id: string, data: any) =>
      request<any>(`/api/v1/users/${id}`, {
        method: "PUT",
        body: JSON.stringify(data),
      }),
    delete: (id: string) =>
      request<any>(`/api/v1/users/${id}`, {
        method: "DELETE",
      }),
    toggleStatus: (id: string, status: string) =>
      request<any>(`/api/v1/users/${id}/status`, {
        method: "PUT",
        body: JSON.stringify({ status }),
      }),
    getAccessHistory: (id: string, limit = 10) =>
      request<any[]>(`/api/v1/users/${id}/access-history?limit=${limit}`),
    getHistory: (id: string, limit = 10) =>
      request<any[]>(`/api/v1/users/${id}/access-history?limit=${limit}`),
    nextEmployeeId: () =>
      request<{ employee_id: string; locked: boolean }>("/api/v1/users/next-employee-id"),
  },

  // ── 2b. Departments ──────────────────────────────────────────
  departments: {
    list: (params: { q?: string; search?: string; access_level?: string; status?: string } = {}) => {
      const sp = new URLSearchParams();
      const query = params.search || params.q;
      if (query) sp.append("q", query);
      if (params.access_level && params.access_level !== "all") sp.append("access_level", params.access_level);
      if (params.status && params.status !== "all") sp.append("status", params.status);
      return request<{ items: any[]; total: number }>(`/api/v1/departments?${sp.toString()}`);
    },
    get: (id: string) => request<any>(`/api/v1/departments/${id}`),
    create: (data: any) =>
      request<any>("/api/v1/departments", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    update: (id: string, data: any) =>
      request<any>(`/api/v1/departments/${id}`, {
        method: "PUT",
        body: JSON.stringify(data),
      }),
    delete: (id: string, force = false) =>
      request<void>(`/api/v1/departments/${id}?force=${force}`, {
        method: "DELETE",
      }),
  },

  // ── 3. Access Logs ────────────────────────────────────────────
  accessLogs: {
    list: (params: {
      q?: string;
      search?: string;
      user_id?: string;
      user_type?: string;
      camera_id?: string;
      door_id?: string;
      result?: string;
      status?: string;
      confidence_min?: number;
      confidence_max?: number;
      date_from?: string;
      date_to?: string;
      page?: number;
      limit?: number;
    } = {}) => {
      const sp = new URLSearchParams();
      const query = params.search || params.q;
      if (query) sp.append("q", query);
      if (params.user_id && params.user_id !== "all") sp.append("user_id", params.user_id);
      if (params.user_type && params.user_type !== "all") sp.append("user_type", params.user_type);
      if (params.camera_id && params.camera_id !== "all") sp.append("camera_id", params.camera_id);
      if (params.door_id && params.door_id !== "all") sp.append("door_id", params.door_id);
      const res = params.result || params.status;
      if (res && res !== "all") sp.append("result", res);
      if (params.confidence_min != null) sp.append("confidence_min", String(params.confidence_min));
      if (params.confidence_max != null) sp.append("confidence_max", String(params.confidence_max));
      if (params.date_from) sp.append("date_from", params.date_from);
      if (params.date_to) sp.append("date_to", params.date_to);
      if (params.page) sp.append("page", String(params.page));
      if (params.limit) sp.append("limit", String(params.limit));
      return request<any>(`/api/v1/access-logs?${sp.toString()}`);
    },
    get: (id: string) => request<any>(`/api/v1/access-logs/${id}`),
    /** Lấy lịch sử chấm công của chính nhân viên đang đăng nhập */
    myLogs: (params: { date_from?: string; date_to?: string; page?: number; limit?: number } = {}) => {
      const sp = new URLSearchParams();
      if (params.date_from) sp.append("date_from", params.date_from);
      if (params.date_to)   sp.append("date_to", params.date_to);
      sp.append("page",  String(params.page  ?? 1));
      sp.append("limit", String(params.limit ?? 100));
      return request<any>(`/api/v1/access-logs/my?${sp.toString()}`);
    },
    getExportUrl: (params?: { status?: string; format?: string; search?: string }) => {
      const sp = new URLSearchParams();
      if (params?.status) sp.append("result", params.status);
      if (params?.search) sp.append("q", params.search);
      const qs = sp.toString();
      return `${API_BASE_URL}/api/v1/access-logs/export${qs ? `?${qs}` : ""}`;
    },
  },

  // ── 4. Cameras ────────────────────────────────────────────────
  cameras: {
    list: (params: { q?: string; status?: string } = {}) => {
      const sp = new URLSearchParams();
      if (params.q) sp.append("q", params.q);
      if (params.status) sp.append("status", params.status);
      return request<any[]>(`/api/v1/cameras?${sp.toString()}`);
    },
    get: (id: string) => request<any>(`/api/v1/cameras/${id}`),
    create: (data: any) =>
      request<any>("/api/v1/cameras", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    update: (id: string, data: any) =>
      request<any>(`/api/v1/cameras/${id}`, {
        method: "PUT",
        body: JSON.stringify(data),
      }),
    delete: (id: string) =>
      request<any>(`/api/v1/cameras/${id}`, {
        method: "DELETE",
      }),
    test: (id: string) =>
      request<any>(`/api/v1/cameras/${id}/test`, {
        method: "POST",
      }),
    toggleStatus: (id: string) =>
      request<any>(`/api/v1/cameras/${id}/toggle-status`, {
        method: "POST",
      }),
    getStreamStatuses: () =>
      request<{ streams: Record<string, any> }>("/api/v1/cameras/streams/status"),
    startStream: (id: string, fps = 2.0) =>
      request<any>(`/api/v1/cameras/${id}/stream/start?fps=${fps}`, {
        method: "POST",
      }),
    stopStream: (id: string) =>
      request<any>(`/api/v1/cameras/${id}/stream/stop`, {
        method: "POST",
      }),
  },

  // ── 5. Doors ──────────────────────────────────────────────────
  doors: {
    list: (params: { q?: string; status?: string } = {}) => {
      const sp = new URLSearchParams();
      if (params.q) sp.append("q", params.q);
      if (params.status) sp.append("status", params.status);
      return request<any[]>(`/api/v1/doors?${sp.toString()}`);
    },
    get: (id: string) => request<any>(`/api/v1/doors/${id}`),
    create: (data: any) =>
      request<any>("/api/v1/doors", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    update: (id: string, data: any) =>
      request<any>(`/api/v1/doors/${id}`, {
        method: "PUT",
        body: JSON.stringify(data),
      }),
    delete: (id: string) =>
      request<any>(`/api/v1/doors/${id}`, {
        method: "DELETE",
      }),
    unlock: (id: string, duration?: number) =>
      request<any>(`/api/v1/doors/${id}/unlock`, {
        method: "POST",
      }),
    lock: (id: string) =>
      request<any>(`/api/v1/doors/${id}/lock`, {
        method: "POST",
      }),
    // Virtual Door State Machine & Hardware Bridge (Phase 3)
    getHardwareHealth: () =>
      request<any>("/api/v1/doors/hardware-health"),
    getVirtualStates: () =>
      request<Record<string, any>>("/api/v1/doors/virtual-states"),
    getVirtualState: (id: string) =>
      request<any>(`/api/v1/doors/${id}/virtual-state`),
    simulate: (id: string, event: string) =>
      request<any>(`/api/v1/doors/${id}/simulate`, {
        method: "POST",
        body: JSON.stringify({ event }),
      }),
    emergencyEvacuate: () =>
      request<any>("/api/v1/doors/emergency/evacuate", {
        method: "POST",
      }),
    emergencyLockdown: () =>
      request<any>("/api/v1/doors/emergency/lockdown", {
        method: "POST",
      }),
    emergencyReset: () =>
      request<any>("/api/v1/doors/emergency/reset", {
        method: "POST",
      }),
  },

  // ── 6. Reports ────────────────────────────────────────────────
  reports: {
    getSummary: (arg: string | ReportSummaryQuery = "today") =>
      request<ReportSummaryResponse>(`/api/v1/reports/summary?${buildReportSummaryQuery(arg)}`),
    getExportUrl: (arg: string | ReportSummaryQuery = "today") =>
      `${API_BASE_URL}/api/v1/reports/export?${buildReportSummaryQuery(arg)}`,
    downloadSummaryCsv: (arg: string | ReportSummaryQuery = "today") =>
      downloadAuthenticatedFile(`/api/v1/reports/export?${buildReportSummaryQuery(arg)}`, "facegate_report.csv"),
    getAttendance: (date?: string, department?: string, status?: string, search?: string) => {
      const sp = new URLSearchParams();
      if (date) sp.append("date", date);
      if (department && department.trim()) sp.append("department", department.trim());
      if (status && status !== "ALL") sp.append("status", status);
      if (search && search.trim()) sp.append("search", search.trim());
      return request<AttendanceDailyResponse>(`/api/v1/reports/attendance?${sp.toString()}`);
    },
    getAttendanceExportUrl: (date?: string, department?: string, status?: string) => {
      const sp = new URLSearchParams();
      if (date) sp.append("date", date);
      if (department && department.trim()) sp.append("department", department.trim());
      if (status && status !== "ALL") sp.append("status", status);
      return `${API_BASE_URL}/api/v1/reports/attendance/export?${sp.toString()}`;
    },
    downloadAttendanceCsv: (date?: string, department?: string, status?: string, search?: string) => {
      const sp = new URLSearchParams();
      if (date) sp.append("date", date);
      if (department && department.trim()) sp.append("department", department.trim());
      if (status && status !== "ALL") sp.append("status", status);
      if (search && search.trim()) sp.append("search", search.trim());
      return downloadAuthenticatedFile(`/api/v1/reports/attendance/export?${sp.toString()}`, `cham_cong_${date || "today"}.csv`);
    },
    getAttendanceSummary: (startDate?: string, endDate?: string, department?: string) => {
      const sp = new URLSearchParams();
      if (startDate) sp.append("start_date", startDate);
      if (endDate) sp.append("end_date", endDate);
      if (department && department.trim()) sp.append("department", department.trim());
      return request<AttendancePeriodResponse>(`/api/v1/reports/attendance/summary?${sp.toString()}`);
    },
    getAttendanceSummaryExportUrl: (startDate?: string, endDate?: string, department?: string) => {
      const sp = new URLSearchParams();
      if (startDate) sp.append("start_date", startDate);
      if (endDate) sp.append("end_date", endDate);
      if (department && department.trim()) sp.append("department", department.trim());
      return `${API_BASE_URL}/api/v1/reports/attendance/summary/export?${sp.toString()}`;
    },
    downloadAttendanceSummaryCsv: (startDate?: string, endDate?: string, department?: string) => {
      const sp = new URLSearchParams();
      if (startDate) sp.append("start_date", startDate);
      if (endDate) sp.append("end_date", endDate);
      if (department && department.trim()) sp.append("department", department.trim());
      return downloadAuthenticatedFile(`/api/v1/reports/attendance/summary/export?${sp.toString()}`, "bang_cong_ky.csv");
    },
    getAttendanceMatrix: (month: string, department?: string) => {
      const sp = new URLSearchParams();
      if (month) sp.append("month", month);
      if (department && department.trim()) sp.append("department", department.trim());
      return request<AttendanceMatrixResponse>(`/api/v1/reports/attendance/matrix?${sp.toString()}`);
    },
    downloadAttendanceMatrixCsv: (month: string, department?: string) => {
      const sp = new URLSearchParams();
      if (month) sp.append("month", month);
      if (department && department.trim()) sp.append("department", department.trim());
      return downloadAuthenticatedFile(`/api/v1/reports/attendance/matrix/export?${sp.toString()}`, `ma_tran_cong_${month}.csv`);
    },
    getAttendancePolicy: () => request<HrShiftPolicy>("/api/v1/reports/attendance/policy"),
    updateAttendancePolicy: (policy: Partial<HrShiftPolicy>) =>
      request<HrShiftPolicy>("/api/v1/reports/attendance/policy", {
        method: "PUT",
        body: JSON.stringify(policy),
      }),
    getEmployeeAttendanceTimeline: (employeeId: string, date: string) =>
      request<EmployeeDailyTimelineResponse>(`/api/v1/reports/attendance/employee/${encodeURIComponent(employeeId)}?date=${encodeURIComponent(date)}`),
    saveAttendanceAdjustment: (payload: AttendanceAdjustmentPayload) =>
      request<any>("/api/v1/reports/attendance/adjustments", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    deleteAttendanceAdjustment: (adjId: string) =>
      request<any>(`/api/v1/reports/attendance/adjustments/${encodeURIComponent(adjId)}`, {
        method: "DELETE",
      }),
    getSecurityRisk: (params: SecurityRiskQuery = {}) =>
      request<SecurityRiskResponse>(`/api/v1/reports/security-risk?${buildSecurityRiskQuery(params)}`),
    getSecurityRiskExportUrl: (params: SecurityRiskQuery = {}) =>
      `${API_BASE_URL}/api/v1/reports/security-risk/export?${buildSecurityRiskQuery(params)}`,
    downloadSecurityRiskCsv: (params: SecurityRiskQuery = {}) =>
      downloadAuthenticatedFile(`/api/v1/reports/security-risk/export?${buildSecurityRiskQuery(params)}`, "bao_cao_rui_ro.csv"),
    getSlaCompliance: (rangeType = "7days") =>
      request<SlaComplianceResponse>(`/api/v1/reports/sla-compliance?range_type=${rangeType}`),
    getSlaComplianceExportUrl: (rangeType = "7days") =>
      `${API_BASE_URL}/api/v1/reports/sla-compliance/export?range_type=${rangeType}`,
    downloadSlaComplianceCsv: (rangeType = "7days") =>
      downloadAuthenticatedFile(`/api/v1/reports/sla-compliance/export?range_type=${rangeType}`, `sla_compliance_${rangeType}.csv`),
  },

  // ── 7. Alerts & SOC Incident Engine ───────────────────────────
  alerts: {
    list: (params: {
      severity?: string;
      priority?: string;
      category?: string;
      status?: string;
      time_range?: string;
      limit?: number;
    } = {}) => {
      const sp = new URLSearchParams();
      if (params.severity) sp.append("severity", params.severity);
      if (params.priority) sp.append("priority", params.priority);
      if (params.category) sp.append("category", params.category);
      if (params.status) sp.append("status", params.status);
      if (params.time_range) sp.append("time_range", params.time_range);
      if (params.limit) sp.append("limit", String(params.limit));
      return request<any>(`/api/v1/alerts?${sp.toString()}`);
    },
    get: (id: string) => request<any>(`/api/v1/alerts/${id}`),
    getUnresolvedCount: () =>
      request<{ count: number }>("/api/v1/alerts/unresolved-count"),
    getSlaMetrics: (timeRange = "7d") =>
      request<any>(`/api/v1/alerts/sla-metrics?time_range=${timeRange}`),
    getPolicies: () => request<any[]>("/api/v1/alerts/policies"),
    updatePolicy: (priority: string, data: {
      name?: string;
      ack_sla_seconds?: number;
      resolve_sla_seconds?: number;
      channels?: string[];
      playbook_steps?: string[];
      is_active?: boolean;
    }) =>
      request<any>(`/api/v1/alerts/policies/${priority}`, {
        method: "PUT",
        body: JSON.stringify(data),
      }),
    getOperators: () => request<any[]>("/api/v1/alerts/operators"),
    acknowledge: (id: string) =>
      request<any>(`/api/v1/alerts/${id}/acknowledge`, {
        method: "PUT",
      }),
    assign: (id: string, assigned_to_id: string) =>
      request<any>(`/api/v1/alerts/${id}/assign`, {
        method: "PUT",
        body: JSON.stringify({ assigned_to_id }),
      }),
    addNote: (id: string, note: string) =>
      request<any>(`/api/v1/alerts/${id}/notes`, {
        method: "POST",
        body: JSON.stringify({ note }),
      }),
    resolve: (id: string, notes?: string, resolution_code?: string) => {
      const bodyObj: Record<string, string> = {};
      if (notes !== undefined) bodyObj.notes = notes;
      if (resolution_code !== undefined) bodyObj.resolution_code = resolution_code;
      return request<any>(`/api/v1/alerts/${id}/resolve`, {
        method: "PUT",
        body: Object.keys(bodyObj).length > 0 ? JSON.stringify(bodyObj) : undefined,
      });
    },
    acknowledgeAll: () =>
      request<any>("/api/v1/alerts/acknowledge-all", {
        method: "PUT",
      }),
    delete: (id: string) =>
      request<any>(`/api/v1/alerts/${id}`, {
        method: "DELETE",
      }),
  },

  // ── 8. Settings ───────────────────────────────────────────────
  settings: {
    get: () => request<{ settings: Record<string, any> }>("/api/v1/settings"),
    update: (settings: Record<string, any>) =>
      request<{ settings: Record<string, any> }>("/api/v1/settings", {
        method: "PUT",
        body: JSON.stringify({ settings }),
      }),
  },

  // ── 8b. Audit Logs (Nhật ký hệ thống) ─────────────────────────
  audit: {
    list: (params: {
      q?: string;
      action?: string;
      entity_type?: string;
      user_name?: string;
      date_from?: string;
      date_to?: string;
      page?: number;
      limit?: number;
    } = {}) => {
      const sp = new URLSearchParams();
      if (params.q) sp.append("q", params.q);
      if (params.action && params.action !== "ALL") sp.append("action", params.action);
      if (params.entity_type && params.entity_type !== "ALL") sp.append("entity_type", params.entity_type);
      if (params.user_name) sp.append("user_name", params.user_name);
      if (params.date_from) sp.append("date_from", params.date_from);
      if (params.date_to) sp.append("date_to", params.date_to);
      if (params.page) sp.append("page", String(params.page));
      if (params.limit) sp.append("limit", String(params.limit));
      return request<{ items: any[]; total: number; page: number; limit: number; total_pages: number }>(`/api/v1/audit?${sp.toString()}`);
    },
    getExportUrl: (params?: { action?: string; entity_type?: string; q?: string }) => {
      const sp = new URLSearchParams();
      if (params?.action && params.action !== "ALL") sp.append("action", params.action);
      if (params?.entity_type && params.entity_type !== "ALL") sp.append("entity_type", params.entity_type);
      if (params?.q) sp.append("q", params.q);
      const qs = sp.toString();
      return `${API_BASE_URL}/api/v1/audit/export${qs ? `?${qs}` : ""}`;
    },
    exportSigned: (params?: { action?: string; entity_type?: string; q?: string }) => {
      const sp = new URLSearchParams();
      if (params?.action && params.action !== "ALL") sp.append("action", params.action);
      if (params?.entity_type && params.entity_type !== "ALL") sp.append("entity_type", params.entity_type);
      if (params?.q) sp.append("q", params.q);
      const qs = sp.toString();
      return request<any>(`/api/v1/audit/export-signed${qs ? `?${qs}` : ""}`);
    },
  },

  // ── 9. Recognition ────────────────────────────────────────────
  recognition: {
    verify: (data: {
      camera_id?: string;
      door_id?: string;
      employee_id?: string;
      face_vector?: number[];
      image_base64?: string;
      liveness_score?: number;
      liveness_passed?: boolean;
      threshold?: number;
      multi_frame_count?: number;
      face_count?: number;
      is_uploaded_photo?: boolean;
      simulated_confidence?: number;
      confidence_threshold?: number;
    }) =>
      request<any>("/api/v1/recognition/verify", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    getLogs: (limit = 10) =>
      request<any[]>(`/api/v1/recognition/logs?limit=${limit}`),
  },

  // ── 9b. Face Profiles ─────────────────────────────────────────
  faces: {
    preCheck: (employeeId: string) => {
      const encoded = encodeURIComponent(employeeId ?? "");
      return request<any>(`/api/v1/faces/pre-check?employee_id=${encoded}`);
    },
    verifyCamera: (data: {
      camera_index?: number;
      device_id?: string;
      width?: number;
      height?: number;
      is_opened?: boolean;
      permission_granted?: boolean;
      frame_empty?: boolean;
    }) =>
      request<any>("/api/v1/faces/verify-camera", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    list: (status?: string) =>
      request<any[]>(`/api/v1/faces${status ? `?status=${status}` : ""}`),
    get: (employeeId: string) =>
      request<any>(`/api/v1/faces/${employeeId}`),
    enroll: (data: {
      employee_id: string;
      encoding_vector: number[];
      quality_score?: number;
      samples_count?: number;
      master_photo_url?: string;
      image_base64?: string;
      pose_images_base64?: string[];
      pose_vectors?: number[][];
      overwrite?: boolean;
    }) =>
      request<any>("/api/v1/faces/enroll", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    delete: (employeeId: string) =>
      request<any>(`/api/v1/faces/${employeeId}`, {
        method: "DELETE",
      }),
  },

  // ── 10. Auth ──────────────────────────────────────────────────
  auth: {
    login: (username_or_email: string, password: string) =>
      request<any>("/api/v1/auth/login", {
        method: "POST",
        body: JSON.stringify({ username_or_email, password }),
      }),
    logout: () =>
      request<any>("/api/v1/auth/logout", {
        method: "POST",
      }),
    me: () => request<any>("/api/v1/auth/me"),
  },

  // ── 11. Access Rules ──────────────────────────────────────────
  accessRules: {
    list: (params?: { door_id?: string; department?: string; is_active?: boolean }) => {
      const q = new URLSearchParams();
      if (params?.door_id) q.set("door_id", params.door_id);
      if (params?.department) q.set("department", params.department);
      if (params?.is_active !== undefined) q.set("is_active", String(params.is_active));
      const qs = q.toString();
      return request<any[]>(`/api/v1/access-rules${qs ? `?${qs}` : ""}`);
    },
    get: (id: string) => request<any>(`/api/v1/access-rules/${id}`),
    create: (data: any) =>
      request<any>("/api/v1/access-rules", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    update: (id: string, data: any) =>
      request<any>(`/api/v1/access-rules/${id}`, {
        method: "PUT",
        body: JSON.stringify(data),
      }),
    delete: (id: string) =>
      request<any>(`/api/v1/access-rules/${id}`, {
        method: "DELETE",
      }),
  },

  // ── 12. Roles ─────────────────────────────────────────────────
  roles: {
    list: () => request<any[]>("/api/v1/roles"),
    get: (code: string) => request<any>(`/api/v1/roles/${code}`),
    getAvailablePermissions: () => request<any[]>("/api/v1/roles/permissions/available"),
    updatePermissions: (code: string, permissions: string[]) =>
      request<any>(`/api/v1/roles/${code}/permissions`, {
        method: "PUT",
        body: JSON.stringify({ permissions }),
      }),
  },

  // ── 13. Notifications ─────────────────────────────────────────
  notifications: {
    list: (params?: { unread_only?: boolean; limit?: number; offset?: number }) => {
      const q = new URLSearchParams();
      if (params?.unread_only) q.set("unread_only", "true");
      if (params?.limit) q.set("limit", String(params.limit));
      if (params?.offset) q.set("offset", String(params.offset));
      const qs = q.toString();
      return request<any>(`/api/v1/notifications${qs ? `?${qs}` : ""}`);
    },
    create: (data: { title: string; message: string; type?: string; user_id?: string }) =>
      request<any>("/api/v1/notifications", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    markRead: (id: string) =>
      request<any>(`/api/v1/notifications/${id}/read`, {
        method: "POST",
      }),
    markAllRead: () =>
      request<any>("/api/v1/notifications/read-all", {
        method: "POST",
      }),
    delete: (id: string) =>
      request<any>(`/api/v1/notifications/${id}`, {
        method: "DELETE",
      }),
  },

  // ── 14. System Logs & Diagnostics ─────────────────────────────
  systemLogs: {
    get: (params?: { level?: string; limit?: number; offset?: number }) => {
      const q = new URLSearchParams();
      if (params?.level) q.set("level", params.level);
      if (params?.limit) q.set("limit", String(params.limit));
      if (params?.offset) q.set("offset", String(params.offset));
      const qs = q.toString();
      return request<any>(`/api/v1/system-logs${qs ? `?${qs}` : ""}`);
    },
    getDiagnostics: () => request<any>("/api/v1/system-logs/diagnostics"),
    getRetentionStats: () => request<any>("/api/v1/system-logs/retention/stats"),
    runRetentionPurge: (retentionDays?: number) =>
      request<any>(`/api/v1/system-logs/retention/run${retentionDays ? `?retention_days=${retentionDays}` : ""}`, {
        method: "POST",
      }),
  },

  // ── 15. Enterprise Sites & Security Zones (Phase 4) ───────────
  sites: {
    list: () => request<any[]>("/api/v1/sites"),
    create: (data: { code: string; name: string; address?: string; timezone?: string }) =>
      request<any>("/api/v1/sites", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    listZones: (siteId?: string) =>
      request<any[]>(`/api/v1/sites/zones${siteId ? `?site_id=${siteId}` : ""}`),
    createZone: (data: { site_id: string; code: string; name: string; security_level: string; floor_label?: string }) =>
      request<any>("/api/v1/sites/zones", {
        method: "POST",
        body: JSON.stringify(data),
      }),
    assignDoor: (zoneId: string, doorId: string) =>
      request<any>(`/api/v1/sites/zones/${zoneId}/assign-door/${doorId}`, {
        method: "POST",
      }),
    getSummary: (siteId: string) => request<any>(`/api/v1/sites/${siteId}/summary`),
  },
};
