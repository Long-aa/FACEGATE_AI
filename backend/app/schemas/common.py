"""
Common Pydantic request and response schemas for FaceGate AI.
"""
from datetime import datetime
from typing import Any, Dict, List, Optional
from pydantic import BaseModel, Field, field_validator


# ─────────────────────────────────────────────────────────────────────────────
# Auth Schemas
# ─────────────────────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username_or_email: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: Dict[str, Any]
    expires_at: int


class UserProfileResponse(BaseModel):
    id: str
    employee_id: str
    full_name: str
    email: Optional[str]
    phone: Optional[str]
    department: Optional[str]
    position: Optional[str]
    role: str
    status: str
    is_superuser: bool
    avatar_url: Optional[str] = None
    has_face_registration: bool
    permissions: List[str] = []


class ChangePasswordRequest(BaseModel):
    current_password: str = Field(..., min_length=1)
    new_password: str = Field(..., min_length=6)

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, v: str) -> str:
        if len(v) < 6:
            raise ValueError("Mật khẩu mới phải có ít nhất 6 ký tự")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Mật khẩu mới không được vượt quá 72 byte")
        return v


# ─────────────────────────────────────────────────────────────────────────────
# User Schemas
# ─────────────────────────────────────────────────────────────────────────────

class UserCreate(BaseModel):
    employee_id: Optional[str] = Field(None, max_length=50)
    full_name: str = Field(..., min_length=2, max_length=255)
    email: Optional[str] = None
    phone: Optional[str] = None
    department: Optional[str] = None
    position: Optional[str] = None
    role: str = "STAFF"
    status: str = "WAITING"
    password: Optional[str] = None
    card_number: Optional[str] = None
    access_areas: Optional[List[str]] = None
    avatar_url: Optional[str] = None

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return v
        if len(v) < 6:
            raise ValueError("Mật khẩu phải có ít nhất 6 ký tự")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Mật khẩu không được vượt quá 72 byte")
        return v


class UserUpdate(BaseModel):
    full_name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    department: Optional[str] = None
    position: Optional[str] = None
    role: Optional[str] = None
    status: Optional[str] = None
    password: Optional[str] = None
    card_number: Optional[str] = None
    access_areas: Optional[List[str]] = None
    avatar_url: Optional[str] = None

    @field_validator("password")
    @classmethod
    def validate_password(cls, v: Optional[str]) -> Optional[str]:
        if v is None or v == "":
            return v
        if len(v) < 6:
            raise ValueError("Mật khẩu phải có ít nhất 6 ký tự")
        if len(v.encode("utf-8")) > 72:
            raise ValueError("Mật khẩu không được vượt quá 72 byte")
        return v


class UserStatusUpdate(BaseModel):
    status: str  # ACTIVE, LOCKED, WAITING, DRAFT, INACTIVE


class UserOut(BaseModel):
    id: str
    employee_id: str
    full_name: str
    email: Optional[str]
    phone: Optional[str]
    department: Optional[str]
    position: Optional[str]
    role: str
    status: str
    card_number: Optional[str]
    avatar_url: Optional[str] = None
    access_areas: Optional[List[str]] = None
    has_face_profile: bool = False
    face_status: str = "missing"
    registered_date: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class UserListResponse(BaseModel):
    items: List[UserOut]
    total: int
    page: int
    limit: int
    total_pages: int


# ─────────────────────────────────────────────────────────────────────────────
# Door Schemas
# ─────────────────────────────────────────────────────────────────────────────

class DoorCreate(BaseModel):
    door_code: str = Field(..., min_length=2, max_length=50)
    name: str = Field(..., min_length=2, max_length=255)
    location: str
    door_type: str = "entrance"
    unlock_duration: int = 5
    relay_pin: Optional[int] = None
    controller_ip: Optional[str] = None


class DoorUpdate(BaseModel):
    name: Optional[str] = None
    location: Optional[str] = None
    door_type: Optional[str] = None
    status: Optional[str] = None
    unlock_duration: Optional[int] = None
    relay_pin: Optional[int] = None
    controller_ip: Optional[str] = None


class DoorOut(BaseModel):
    id: str
    door_code: str
    name: str
    location: str
    door_type: str
    status: str
    lock_status: str
    unlock_duration: int
    last_activity: Optional[datetime] = None
    last_user_name: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class DoorActionResponse(BaseModel):
    success: bool
    door_id: str
    lock_status: str
    message: str


# ─────────────────────────────────────────────────────────────────────────────
# Camera Schemas
# ─────────────────────────────────────────────────────────────────────────────

class CameraCreate(BaseModel):
    camera_code: str = Field(..., min_length=2, max_length=50)
    name: str = Field(..., min_length=2, max_length=255)
    location: str
    camera_type: str = "entrance"
    rtsp_url: Optional[str] = None
    ip_address: Optional[str] = None
    port: int = 554
    fps: int = 30
    resolution: str = "1920x1080"
    res_label: str = "1080p"
    door_id: Optional[str] = None


class CameraUpdate(BaseModel):
    name: Optional[str] = None
    location: Optional[str] = None
    camera_type: Optional[str] = None
    status: Optional[str] = None
    rtsp_url: Optional[str] = None
    ip_address: Optional[str] = None
    fps: Optional[int] = None
    resolution: Optional[str] = None
    door_id: Optional[str] = None


class CameraOut(BaseModel):
    id: str
    camera_code: str
    name: str
    location: str
    camera_type: str
    status: str
    rtsp_url: Optional[str]
    ip_address: Optional[str]
    fps: int
    latency: int
    resolution: str
    res_label: str
    door_id: Optional[str]
    door_name: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class CameraTestResponse(BaseModel):
    success: bool
    status: str
    latency_ms: int
    message: str


# ─────────────────────────────────────────────────────────────────────────────
# Access Log Schemas
# ─────────────────────────────────────────────────────────────────────────────

class AccessLogOut(BaseModel):
    id: str
    log_number: int
    timestamp: datetime
    time: str
    date: str
    full_timestamp: str
    user_id: Optional[str]
    employee_id: Optional[str]
    user_name: Optional[str]
    department: Optional[str]
    door_id: Optional[str]
    door_name: Optional[str]
    camera_id: Optional[str]
    camera_name: Optional[str]
    result: str  # GRANTED, DENIED, LOW CONF, UNKNOWN
    confidence: float
    cosine_score: Optional[float] = None
    face_distance: Optional[float] = None
    liveness_passed: Optional[bool] = None
    liveness_score: Optional[float] = None
    latency_ms: Optional[int] = None
    ai_model: Optional[str] = None
    relay_status: Optional[str] = None
    is_unknown: bool = False
    is_masked: bool = False

    class Config:
        from_attributes = True


class AccessLogListResponse(BaseModel):
    items: List[AccessLogOut]
    total: int
    page: int
    limit: int
    total_pages: int


# ─────────────────────────────────────────────────────────────────────────────
# Alert Schemas
# ─────────────────────────────────────────────────────────────────────────────

class AlertResolveRequest(BaseModel):
    notes: Optional[str] = None
    resolution_code: Optional[str] = None


class AlertAssignRequest(BaseModel):
    assigned_to_id: str


class AlertNoteRequest(BaseModel):
    note: str = Field(..., min_length=1, max_length=2000)


class AlertTimelineOut(BaseModel):
    id: str
    alert_id: str
    event_type: str
    actor_id: Optional[str] = None
    actor_name: Optional[str] = None
    message: str
    details: Optional[Any] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AlertOut(BaseModel):
    id: str
    alert_type: str
    description: str
    location: str
    camera_id: Optional[str]
    camera_name: Optional[str]
    door_id: Optional[str]
    door_name: Optional[str]
    access_log_id: Optional[str] = None
    severity: str  # CRITICAL, WARNING, INFO
    priority: str = "P3"  # P1, P2, P3, P4
    category: str = "ACCESS_VIOLATION"
    status: str  # UNRESOLVED, INVESTIGATING, ESCALATED, PENDING, RESOLVED, FALSE_POSITIVE
    timestamp: datetime
    time_str: str
    last_seen_at: Optional[datetime] = None
    occurrence_count: int = 1
    snapshot_url: Optional[str] = None
    assigned_to_id: Optional[str] = None
    assigned_to: Optional[str] = None
    ack_due_at: Optional[datetime] = None
    resolve_due_at: Optional[datetime] = None
    escalation_level: int = 0
    escalated_at: Optional[datetime] = None
    acknowledged_by: Optional[str] = None
    acknowledged_at: Optional[datetime] = None
    resolved_at: Optional[datetime] = None
    resolution_code: Optional[str] = None
    resolution_note: Optional[str] = None
    mtta_seconds: Optional[int] = None
    mttr_seconds: Optional[int] = None
    playbook_steps: List[str] = []

    class Config:
        from_attributes = True


class AlertDetailOut(AlertOut):
    timelines: List[AlertTimelineOut] = []


class AlertListResponse(BaseModel):
    items: List[AlertOut]
    total: int
    unresolved_count: int
    critical_count: int
    warning_count: int
    info_count: int
    p1_count: int = 0
    p2_count: int = 0
    p3_count: int = 0
    p4_count: int = 0
    escalated_count: int = 0
    sla_breached_count: int = 0


class EscalationPolicyOut(BaseModel):
    id: str
    priority: str
    name: str
    ack_sla_seconds: int
    resolve_sla_seconds: int
    escalate_l1_role: str
    escalate_l2_role: str
    channels: List[str]
    playbook_steps: List[str]
    is_active: bool

    class Config:
        from_attributes = True


class EscalationPolicyUpdate(BaseModel):
    name: Optional[str] = None
    ack_sla_seconds: Optional[int] = Field(None, ge=5, le=86400)
    resolve_sla_seconds: Optional[int] = Field(None, ge=15, le=604800)
    escalate_l1_role: Optional[str] = None
    escalate_l2_role: Optional[str] = None
    channels: Optional[List[str]] = None
    playbook_steps: Optional[List[str]] = None
    is_active: Optional[bool] = None


class AlertSlaMetricsOut(BaseModel):
    total_alerts: int
    open_alerts: int
    escalated_alerts: int
    resolved_alerts: int
    avg_mtta_seconds: Optional[float] = None
    avg_mttr_seconds: Optional[float] = None
    sla_compliance_rate: float
    by_priority: Dict[str, int]


# ─────────────────────────────────────────────────────────────────────────────
# Dashboard & Analytics Schemas
# ─────────────────────────────────────────────────────────────────────────────

class DashboardStatsOut(BaseModel):
    total_users: int
    today_entries: int
    success_recognitions: int
    denied_access: int
    active_cameras: int
    total_cameras: int
    unresolved_alerts: int
    total_alerts: int
    recognition_rate: float
    today_access_count: Optional[int] = None
    granted_count: Optional[int] = None
    denied_count: Optional[int] = None
    success_rate: Optional[float] = None


class AiEngineStatusOut(BaseModel):
    model_name: str
    detector_name: str
    status: str
    latency_ms: Optional[int]
    processing_fps: Optional[int]
    avg_confidence: Optional[float]
    inference_load: Optional[int]
    frame_buffer_load: Optional[int]
    is_live_service_connected: bool


class DashboardAnalyticsOut(BaseModel):
    range: str
    total_access: int
    granted_count: int
    denied_count: int
    success_rate: float
    peak_label: str
    peak_count: int
    peak_rate: float
    labels: List[str]
    series_granted: List[int]
    series_denied: List[int]


# ─────────────────────────────────────────────────────────────────────────────
# Report Schemas
# ─────────────────────────────────────────────────────────────────────────────

class TrafficDataPoint(BaseModel):
    label: str
    value: int
    granted: int = 0
    denied: int = 0
    unknown: int = 0


class DistributionData(BaseModel):
    granted_count: int
    denied_count: int
    unknown_count: int
    granted_pct: float
    denied_pct: float
    unknown_pct: float
    unauthorized_count: int = 0
    spoof_count: int = 0


class TopUserItem(BaseModel):
    employee_id: str
    full_name: str
    department: str
    access_count: int
    last_access: Optional[datetime]
    granted_count: int = 0
    denied_count: int = 0


class ReportSummaryOut(BaseModel):
    range: str
    total_access: int
    traffic: List[TrafficDataPoint]
    distribution: DistributionData
    top_users: List[TopUserItem]
    by_door: List[Dict[str, Any]]
    by_camera: List[Dict[str, Any]]
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    previous_total_access: int = 0
    growth_pct: float = 0.0
    unique_employees: int = 0
    peak_label: str = "--"
    peak_count: int = 0
    by_department: List[Dict[str, Any]] = Field(default_factory=list)
    by_site: List[Dict[str, Any]] = Field(default_factory=list)
    by_zone: List[Dict[str, Any]] = Field(default_factory=list)
    ai_performance: Dict[str, Any] = Field(default_factory=dict)
    security_snapshot: Dict[str, Any] = Field(default_factory=dict)
    device_health: Dict[str, Any] = Field(default_factory=dict)


class AttendanceRecord(BaseModel):
    employee_id: str
    name: str
    department: str
    position: Optional[str] = None
    date: str
    check_in: Optional[str] = None
    check_out: Optional[str] = None
    first_door: Optional[str] = None
    last_door: Optional[str] = None
    working_hours: float
    net_working_hours: float = 0.0
    work_credit: float = 0.0
    punch_count: int = 0
    avg_confidence: Optional[float] = None
    shift_name: Optional[str] = "Ca Hành chính chuẩn"
    status: str
    status_label: str
    late_minutes: int
    early_minutes: int
    adjustment_id: Optional[str] = None
    adjustment_type: Optional[str] = None
    adjustment_label: Optional[str] = None
    adjustment_reason: Optional[str] = None
    approved_by: Optional[str] = None


class AttendanceSummary(BaseModel):
    total_employees: int
    present_count: int
    on_time_count: int
    late_count: int
    absent_count: int = 0
    leave_or_excused_count: int = 0
    single_punch_count: int = 0
    total_work_credits: float = 0.0
    avg_working_hours: float
    punctuality_rate: float = 0.0
    shift_name: str = "Ca Hành chính chuẩn"
    work_start: str = "08:30"
    work_end: str = "17:30"
    grace_minutes: int = 0


class AttendanceReportOut(BaseModel):
    date: str
    is_weekend: bool = False
    policy: Optional[Dict[str, Any]] = None
    summary: AttendanceSummary
    department_breakdown: List[Dict[str, Any]] = []
    records: List[AttendanceRecord]


# ─────────────────────────────────────────────────────────────────────────────
# Settings Schemas
# ─────────────────────────────────────────────────────────────────────────────

class SystemSettingsOut(BaseModel):
    settings: Dict[str, Any]


class SystemSettingsUpdate(BaseModel):
    settings: Dict[str, Any]


# ─────────────────────────────────────────────────────────────────────────────
# Audit Log Schemas
# ─────────────────────────────────────────────────────────────────────────────

class AuditLogOut(BaseModel):
    id: str
    action: str
    user_id: Optional[str] = None
    user_name: Optional[str] = None
    entity_type: Optional[str] = None
    entity_id: Optional[str] = None
    details: Optional[Dict[str, Any]] = None
    ip_address: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class AuditLogListResponse(BaseModel):
    items: List[AuditLogOut]
    total: int
    page: int
    limit: int
    total_pages: int


# ─────────────────────────────────────────────────────────────────────────────
# Access Rule Schemas
# ─────────────────────────────────────────────────────────────────────────────

class AccessRuleBase(BaseModel):
    name: str
    description: Optional[str] = None
    door_id: str
    user_id: Optional[str] = None
    department: Optional[str] = None
    start_time: str = "00:00:00"
    end_time: str = "23:59:59"
    allowed_days: List[int] = [1, 2, 3, 4, 5, 6, 7]
    is_active: bool = True


class AccessRuleCreate(AccessRuleBase):
    pass


class AccessRuleUpdate(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    door_id: Optional[str] = None
    user_id: Optional[str] = None
    department: Optional[str] = None
    start_time: Optional[str] = None
    end_time: Optional[str] = None
    allowed_days: Optional[List[int]] = None
    is_active: Optional[bool] = None


class AccessRuleOut(AccessRuleBase):
    id: str
    door_name: Optional[str] = None
    user_name: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# ─────────────────────────────────────────────────────────────────────────────
# Role Schemas
# ─────────────────────────────────────────────────────────────────────────────

class RoleOut(BaseModel):
    id: str
    code: str
    name: str
    description: Optional[str] = None
    permissions: List[str] = []
    user_count: Optional[int] = 0
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class RoleUpdatePermissions(BaseModel):
    permissions: List[str]


# ─────────────────────────────────────────────────────────────────────────────
# Notification Schemas
# ─────────────────────────────────────────────────────────────────────────────

class NotificationCreate(BaseModel):
    title: str
    message: str
    type: str = "info"  # info, warning, error, success
    user_id: Optional[str] = None


class NotificationOut(BaseModel):
    id: str
    title: str
    message: str
    type: str
    is_read: bool
    user_id: Optional[str] = None
    created_at: Optional[datetime] = None

    class Config:
        from_attributes = True


class NotificationListResponse(BaseModel):
    items: List[NotificationOut]
    total: int
    unread_count: int

